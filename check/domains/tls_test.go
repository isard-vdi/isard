package domains

import (
	"context"
	"crypto/ecdsa"
	"crypto/elliptic"
	"crypto/rand"
	"crypto/tls"
	"crypto/x509"
	"crypto/x509/pkix"
	"math/big"
	"net"
	"net/http"
	"net/http/httptest"
	"testing"
	"time"

	"github.com/stretchr/testify/assert"
	"github.com/stretchr/testify/require"
)

type testCA struct {
	cert *x509.Certificate
	key  *ecdsa.PrivateKey
}

func newTestCA(t *testing.T) *testCA {
	t.Helper()

	key, err := ecdsa.GenerateKey(elliptic.P256(), rand.Reader)
	require.NoError(t, err)

	tmpl := &x509.Certificate{
		SerialNumber:          big.NewInt(1),
		Subject:               pkix.Name{CommonName: "test ca"},
		NotBefore:             time.Now().Add(-time.Hour),
		NotAfter:              time.Now().Add(10 * 365 * 24 * time.Hour),
		IsCA:                  true,
		KeyUsage:              x509.KeyUsageCertSign,
		BasicConstraintsValid: true,
	}

	der, err := x509.CreateCertificate(rand.Reader, tmpl, tmpl, &key.PublicKey, key)
	require.NoError(t, err)

	cert, err := x509.ParseCertificate(der)
	require.NoError(t, err)

	return &testCA{cert: cert, key: key}
}

func (ca *testCA) pool() *x509.CertPool {
	p := x509.NewCertPool()
	p.AddCert(ca.cert)
	return p
}

func (ca *testCA) issue(t *testing.T, notAfter time.Time, names ...string) tls.Certificate {
	t.Helper()

	key, err := ecdsa.GenerateKey(elliptic.P256(), rand.Reader)
	require.NoError(t, err)

	tmpl := &x509.Certificate{
		SerialNumber: big.NewInt(time.Now().UnixNano()),
		Subject:      pkix.Name{CommonName: names[0]},
		DNSNames:     names,
		NotBefore:    notAfter.Add(-90 * 24 * time.Hour),
		NotAfter:     notAfter,
		KeyUsage:     x509.KeyUsageDigitalSignature,
		ExtKeyUsage:  []x509.ExtKeyUsage{x509.ExtKeyUsageServerAuth},
	}

	der, err := x509.CreateCertificate(rand.Reader, tmpl, ca.cert, &key.PublicKey, ca.key)
	require.NoError(t, err)

	return tls.Certificate{Certificate: [][]byte{der}, PrivateKey: key}
}

// dialTo sends every connection to addr, whatever the name
func dialTo(addr string) func(ctx context.Context, network, _ string) (net.Conn, error) {
	return func(ctx context.Context, network, _ string) (net.Conn, error) {
		var d net.Dialer
		return d.DialContext(ctx, network, addr)
	}
}

func TestProbeTLS(t *testing.T) {
	ca := newTestCA(t)
	now := time.Now()
	validUntil := now.Add(60 * 24 * time.Hour).Truncate(time.Second)
	expiredAt := now.Add(-24 * time.Hour).Truncate(time.Second)

	cases := map[string]struct {
		Cert   tls.Certificate
		Roots  *x509.CertPool
		Status TLSStatus
		Expiry time.Time
	}{
		"should be ok with a valid certificate for the name": {
			Cert:   ca.issue(t, validUntil, "desk.client.example.com"),
			Roots:  ca.pool(),
			Status: TLSOk,
			Expiry: validUntil,
		},
		"should report a name mismatch and still give the expiry": {
			Cert:   ca.issue(t, validUntil, "other.example.com"),
			Roots:  ca.pool(),
			Status: TLSNameMismatch,
			Expiry: validUntil,
		},
		"should report an expired certificate": {
			Cert:   ca.issue(t, expiredAt, "desk.client.example.com"),
			Roots:  ca.pool(),
			Status: TLSExpired,
			Expiry: expiredAt,
		},
		"should report an untrusted certificate": {
			Cert:   ca.issue(t, validUntil, "desk.client.example.com"),
			Roots:  x509.NewCertPool(),
			Status: TLSUntrusted,
			Expiry: validUntil,
		},
	}

	for name, tc := range cases {
		t.Run(name, func(t *testing.T) {
			srv := httptest.NewUnstartedServer(http.HandlerFunc(func(http.ResponseWriter, *http.Request) {}))
			srv.TLS = &tls.Config{Certificates: []tls.Certificate{tc.Cert}}
			srv.StartTLS()
			defer srv.Close()

			p := &Prober{Timeout: 2 * time.Second, Dial: dialTo(srv.Listener.Addr().String()), RootCAs: tc.Roots, Now: time.Now}

			r := p.probeTLS(context.Background(), "desk.client.example.com", 443)

			assert.Equal(t, tc.Status, r.Status, r.Err)
			assert.True(t, tc.Expiry.Equal(r.NotAfter), "expiry %s, got %s", tc.Expiry, r.NotAfter)
		})
	}
}

func TestProbeTLSConnectAndHandshakeErrors(t *testing.T) {
	// Nothing listening
	l, err := net.Listen("tcp", "127.0.0.1:0")
	require.NoError(t, err)
	closedAddr := l.Addr().String()
	l.Close()

	p := &Prober{Timeout: time.Second, Dial: dialTo(closedAddr), Now: time.Now}
	r := p.probeTLS(context.Background(), "desk.client.example.com", 443)
	assert.Equal(t, TLSConnectError, r.Status)
	assert.True(t, r.NotAfter.IsZero())

	// Something that is not TLS
	plain := httptest.NewServer(http.HandlerFunc(func(http.ResponseWriter, *http.Request) {}))
	defer plain.Close()

	p.Dial = dialTo(plain.Listener.Addr().String())
	r = p.probeTLS(context.Background(), "desk.client.example.com", 443)
	assert.Equal(t, TLSHandshakeError, r.Status)
}

func TestProbeTCP(t *testing.T) {
	l, err := net.Listen("tcp", "127.0.0.1:0")
	require.NoError(t, err)
	defer l.Close()

	p := &Prober{Timeout: time.Second, Dial: dialTo(l.Addr().String())}
	assert.Equal(t, TCPResult{Port: 22, Up: true}, p.probeTCP(context.Background(), "bastion.example.com", 22))

	l2, err := net.Listen("tcp", "127.0.0.1:0")
	require.NoError(t, err)
	closedAddr := l2.Addr().String()
	l2.Close()

	p.Dial = dialTo(closedAddr)
	assert.Equal(t, TCPResult{Port: 22}, p.probeTCP(context.Background(), "bastion.example.com", 22))
}
