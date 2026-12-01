package db_test

import (
	"bufio"
	"crypto/hmac"
	"crypto/pbkdf2"
	"crypto/sha256"
	"encoding/base64"
	"encoding/json"
	"fmt"
	"io"
	"net"
	"strconv"
	"strings"
	"testing"

	"gitlab.com/isard/isardvdi/pkg/cfg"
	"gitlab.com/isard/isardvdi/pkg/db"

	"github.com/stretchr/testify/assert"
	"github.com/stretchr/testify/require"
)

// The fake server checks the SCRAM proof against its own password and never lets the client in.
func TestNew(t *testing.T) {
	t.Parallel()

	assert := assert.New(t)

	cases := map[string]struct {
		Listen                bool
		Usr                   string
		Pwd                   string
		ServerPassword        string
		ExpectedWireUser      string
		ExpectedProofMatches  bool
		ExpectedErrContains   []string
		ExpectedErrNotContain []string
	}{
		"should authenticate as the configured user with its password": {
			Listen:                true,
			Usr:                   "isard_bastion",
			Pwd:                   "bastion-secret-password",
			ServerPassword:        "bastion-secret-password",
			ExpectedWireUser:      "isard_bastion",
			ExpectedProofMatches:  true,
			ExpectedErrContains:   []string{"isard_bastion"},
			ExpectedErrNotContain: []string{"bastion-secret-password"},
		},
		"should authenticate as admin with an empty password if the configuration has no credential": {
			Listen:                true,
			Usr:                   "",
			Pwd:                   "",
			ServerPassword:        "",
			ExpectedWireUser:      "admin",
			ExpectedProofMatches:  true,
			ExpectedErrContains:   []string{},
			ExpectedErrNotContain: []string{},
		},
		"should name the user and not the password if the server refuses the password": {
			Listen:                true,
			Usr:                   "isard_bastion",
			Pwd:                   "bastion-secret-password",
			ServerPassword:        "the-password-the-server-knows",
			ExpectedWireUser:      "isard_bastion",
			ExpectedProofMatches:  false,
			ExpectedErrContains:   []string{"isard_bastion", "Wrong password"},
			ExpectedErrNotContain: []string{"bastion-secret-password"},
		},
		"should name the user and not the password if nothing listens": {
			Listen:                false,
			Usr:                   "isard_orchestrator",
			Pwd:                   "orchestrator-secret-password",
			ExpectedErrContains:   []string{"isard_orchestrator"},
			ExpectedErrNotContain: []string{"orchestrator-secret-password"},
		},
	}

	for name, tc := range cases {
		t.Run(name, func(t *testing.T) {
			t.Parallel()

			lis, err := net.Listen("tcp", "127.0.0.1:0")
			require.NoError(t, err)

			host, portStr, err := net.SplitHostPort(lis.Addr().String())
			require.NoError(t, err)

			port, err := strconv.Atoi(portStr)
			require.NoError(t, err)

			if !tc.Listen {
				lis.Close()
			}

			type handshake struct {
				User         string
				ProofMatches bool
			}

			handshakes := make(chan handshake, 16)

			if tc.Listen {
				t.Cleanup(func() {
					lis.Close()
				})

				go func() {
					for {
						conn, err := lis.Accept()
						if err != nil {
							return
						}

						go func() {
							defer conn.Close()

							rd := bufio.NewReader(conn)

							magic := make([]byte, 4)
							if _, err := io.ReadFull(rd, magic); err != nil {
								t.Error(err)
								return
							}

							raw, err := rd.ReadBytes(0)
							if err != nil {
								t.Error(err)
								return
							}

							first := struct {
								Authentication string `json:"authentication"`
							}{}
							if err := json.Unmarshal(raw[:len(raw)-1], &first); err != nil {
								t.Error(err)
								return
							}

							// "n,,n=<user>,r=<client nonce>"
							clientFirstBare := strings.TrimPrefix(first.Authentication, "n,,")
							fields := strings.SplitN(clientFirstBare, ",", 2)
							user := strings.TrimPrefix(fields[0], "n=")
							clientNonce := strings.TrimPrefix(fields[1], "r=")

							salt := []byte("isard-test-salt")
							serverFirst := fmt.Sprintf("r=%sservernonce,s=%s,i=4096", clientNonce, base64.StdEncoding.EncodeToString(salt))

							fmt.Fprintf(conn, `{"success":true,"min_protocol_version":0,"max_protocol_version":0,"server_version":"2.4.4"}`+"\x00")
							fmt.Fprintf(conn, `{"success":true,"authentication":"%s"}`+"\x00", serverFirst)

							raw, err = rd.ReadBytes(0)
							if err != nil {
								t.Error(err)
								return
							}

							final := struct {
								Authentication string `json:"authentication"`
							}{}
							if err := json.Unmarshal(raw[:len(raw)-1], &final); err != nil {
								t.Error(err)
								return
							}

							// "c=biws,r=<nonce>,p=<proof>"
							withoutProof, proof, _ := strings.Cut(final.Authentication, ",p=")

							salted, err := pbkdf2.Key(sha256.New, tc.ServerPassword, salt, 4096, sha256.Size)
							if err != nil {
								t.Error(err)
								return
							}

							keyMac := hmac.New(sha256.New, salted)
							keyMac.Write([]byte("Client Key"))
							clientKey := keyMac.Sum(nil)

							storedKey := sha256.Sum256(clientKey)

							sigMac := hmac.New(sha256.New, storedKey[:])
							sigMac.Write([]byte(clientFirstBare + "," + serverFirst + "," + withoutProof))
							clientSignature := sigMac.Sum(nil)

							expectedProof := make([]byte, len(clientKey))
							for i := range clientKey {
								expectedProof[i] = clientKey[i] ^ clientSignature[i]
							}

							matches := proof == base64.StdEncoding.EncodeToString(expectedProof)
							handshakes <- handshake{
								User:         user,
								ProofMatches: matches,
							}

							if !matches {
								fmt.Fprintf(conn, `{"success":false,"error":"Wrong password","error_code":12}`+"\x00")
								return
							}

							fmt.Fprintf(conn, `{"success":false,"error":"the test server lets nobody in","error_code":20}`+"\x00")
						}()
					}
				}()
			}

			_, err = db.New(cfg.DB{
				Host: host,
				Port: port,
				Usr:  tc.Usr,
				Pwd:  tc.Pwd,
				DB:   "isard",
			})

			assert.Error(err)

			if tc.Listen {
				select {
				case got := <-handshakes:
					assert.Equal(tc.ExpectedWireUser, got.User)
					assert.Equal(tc.ExpectedProofMatches, got.ProofMatches)

				default:
					assert.Fail("the client never completed the first round of the handshake")
				}
			}

			if err != nil {
				for _, s := range tc.ExpectedErrContains {
					assert.ErrorContains(err, s)
				}

				for _, s := range tc.ExpectedErrNotContain {
					assert.NotContains(err.Error(), s)
				}
			}
		})
	}
}
