package ssh

import (
	"context"
	"crypto/ed25519"
	"errors"
	"net"
	"sync"
	"testing"
	"time"

	"gitlab.com/isard/isardvdi/bastion/model"
	"gitlab.com/isard/isardvdi/pkg/db"
	"gitlab.com/isard/isardvdi/pkg/log"

	"github.com/stretchr/testify/assert"
	"github.com/stretchr/testify/require"
	"golang.org/x/crypto/ssh"
	r "gopkg.in/rethinkdb/rethinkdb-go.v6"
)

// testKey builds a deterministic ed25519 SSH key from a seed byte, and returns it both as a
// public key and in its authorized_keys representation.
func testKey(t *testing.T, seed byte) (ssh.PublicKey, string) {
	t.Helper()

	rawSeed := make([]byte, ed25519.SeedSize)
	for i := range rawSeed {
		rawSeed[i] = seed
	}

	key, err := ssh.NewPublicKey(ed25519.NewKeyFromSeed(rawSeed).Public())
	require.NoError(t, err)

	return key, string(ssh.MarshalAuthorizedKey(key))
}

func TestBastionCheckAuthorizedKeys(t *testing.T) {
	t.Parallel()

	assert := assert.New(t)

	key, authKey := testKey(t, 1)
	_, otherAuthKey := testKey(t, 2)

	cases := map[string]struct {
		PrepareDB   func(*r.Mock)
		Target      *model.Target
		Expected    bool
		ExpectedErr string
	}{
		"should work as expected": {
			PrepareDB: func(m *r.Mock) {},
			Target: &model.Target{
				ID:        "target-own-key",
				UserID:    "user-own-key",
				DesktopID: "desktop-own-key",
				SSH: model.TargetSSH{
					AuthorizedKeys: []string{otherAuthKey, authKey},
				},
			},
			Expected: true,
		},
		"should skip the target authorized keys that can't be parsed": {
			PrepareDB: func(m *r.Mock) {},
			Target: &model.Target{
				ID:        "target-unparseable-key",
				UserID:    "user-unparseable-key",
				DesktopID: "desktop-unparseable-key",
				SSH: model.TargetSSH{
					AuthorizedKeys: []string{"not an SSH key at all", authKey},
				},
			},
			Expected: true,
		},
		"should authorize the target user bastion ssh key": {
			PrepareDB: func(m *r.Mock) {
				m.On(r.Table("users").Get("user-with-key")).Once().Return([]any{
					map[string]any{
						"id":              "user-with-key",
						"active":          true,
						"bastion_ssh_key": authKey,
					},
				}, nil)
			},
			Target: &model.Target{
				ID:        "target-user-key",
				UserID:    "user-with-key",
				DesktopID: "desktop-user-key",
			},
			Expected: true,
		},
		"should authorize the deployment owner bastion ssh key": {
			PrepareDB: func(m *r.Mock) {
				m.On(r.Table("users").Get("user-without-key")).Once().Return([]any{
					map[string]any{
						"id":     "user-without-key",
						"active": true,
					},
				}, nil)

				m.On(r.Table("domains").Get("desktop-of-deployment")).Once().Return([]any{
					map[string]any{
						"id":  "desktop-of-deployment",
						"tag": "deployment-with-owner",
					},
				}, nil)

				m.On(r.Table("deployments").Get("deployment-with-owner")).Once().Return([]any{
					map[string]any{
						"id":   "deployment-with-owner",
						"user": "deployment-owner",
					},
				}, nil)

				m.On(r.Table("users").Get("deployment-owner")).Once().Return([]any{
					map[string]any{
						"id":              "deployment-owner",
						"active":          true,
						"bastion_ssh_key": authKey,
					},
				}, nil)
			},
			Target: &model.Target{
				ID:        "target-deployment-owner",
				UserID:    "user-without-key",
				DesktopID: "desktop-of-deployment",
			},
			Expected: true,
		},
		"should authorize a deployment co owner bastion ssh key": {
			PrepareDB: func(m *r.Mock) {
				m.On(r.Table("users").Get("user-without-key-2")).Once().Return([]any{
					map[string]any{
						"id":     "user-without-key-2",
						"active": true,
					},
				}, nil)

				m.On(r.Table("domains").Get("desktop-of-deployment-2")).Once().Return([]any{
					map[string]any{
						"id":  "desktop-of-deployment-2",
						"tag": "deployment-with-co-owners",
					},
				}, nil)

				m.On(r.Table("deployments").Get("deployment-with-co-owners")).Once().Return([]any{
					map[string]any{
						"id":        "deployment-with-co-owners",
						"user":      "deployment-owner-2",
						"co_owners": []string{"deployment-co-owner"},
					},
				}, nil)

				m.On(r.Table("users").Get("deployment-owner-2")).Once().Return([]any{
					map[string]any{
						"id":              "deployment-owner-2",
						"active":          true,
						"bastion_ssh_key": otherAuthKey,
					},
				}, nil)

				m.On(r.Table("users").Get("deployment-co-owner")).Once().Return([]any{
					map[string]any{
						"id":              "deployment-co-owner",
						"active":          true,
						"bastion_ssh_key": authKey,
					},
				}, nil)
			},
			Target: &model.Target{
				ID:        "target-deployment-co-owner",
				UserID:    "user-without-key-2",
				DesktopID: "desktop-of-deployment-2",
			},
			Expected: true,
		},
		"should not authorize if the desktop is not part of a deployment": {
			// The DB stores the tag of a desktop that isn't part of a deployment as false,
			// which decodes to "0". The deployments table must not be queried for it.
			PrepareDB: func(m *r.Mock) {
				m.On(r.Table("users").Get("user-without-key-3")).Once().Return([]any{
					map[string]any{
						"id":     "user-without-key-3",
						"active": true,
					},
				}, nil)

				m.On(r.Table("domains").Get("desktop-without-deployment")).Once().Return([]any{
					map[string]any{
						"id":  "desktop-without-deployment",
						"tag": false,
					},
				}, nil)
			},
			Target: &model.Target{
				ID:        "target-without-deployment",
				UserID:    "user-without-key-3",
				DesktopID: "desktop-without-deployment",
			},
			Expected: false,
		},
		"should not authorize if the desktop has no tag at all": {
			PrepareDB: func(m *r.Mock) {
				m.On(r.Table("users").Get("user-without-key-4")).Once().Return([]any{
					map[string]any{
						"id":     "user-without-key-4",
						"active": true,
					},
				}, nil)

				m.On(r.Table("domains").Get("desktop-without-tag")).Once().Return([]any{
					map[string]any{
						"id": "desktop-without-tag",
					},
				}, nil)
			},
			Target: &model.Target{
				ID:        "target-without-tag",
				UserID:    "user-without-key-4",
				DesktopID: "desktop-without-tag",
			},
			Expected: false,
		},
		"should not authorize if the target user doesn't exist": {
			PrepareDB: func(m *r.Mock) {
				m.On(r.Table("users").Get("user-missing")).Once().Return([]any{}, nil)

				m.On(r.Table("domains").Get("desktop-of-missing-user")).Once().Return([]any{
					map[string]any{
						"id":     "desktop-of-missing-user",
						"active": true,
					},
				}, nil)
			},
			Target: &model.Target{
				ID:        "target-missing-user",
				UserID:    "user-missing",
				DesktopID: "desktop-of-missing-user",
			},
			Expected: false,
		},
		"should not authorize if the target user bastion ssh key can't be parsed": {
			PrepareDB: func(m *r.Mock) {
				m.On(r.Table("users").Get("user-broken-key")).Once().Return([]any{
					map[string]any{
						"id":              "user-broken-key",
						"active":          true,
						"bastion_ssh_key": "not an SSH key at all",
					},
				}, nil)

				m.On(r.Table("domains").Get("desktop-of-broken-key")).Once().Return([]any{
					map[string]any{
						"id": "desktop-of-broken-key",
					},
				}, nil)
			},
			Target: &model.Target{
				ID:        "target-broken-key",
				UserID:    "user-broken-key",
				DesktopID: "desktop-of-broken-key",
			},
			Expected: false,
		},
		"should not authorize if the target has no user": {
			PrepareDB: func(m *r.Mock) {
				m.On(r.Table("domains").Get("desktop-without-user")).Once().Return([]any{
					map[string]any{
						"id": "desktop-without-user",
					},
				}, nil)
			},
			Target: &model.Target{
				ID:        "target-without-user",
				DesktopID: "desktop-without-user",
			},
			Expected: false,
		},
		"should not authorize if the desktop doesn't exist": {
			PrepareDB: func(m *r.Mock) {
				m.On(r.Table("users").Get("user-without-key-9")).Once().Return([]any{
					map[string]any{
						"id":     "user-without-key-9",
						"active": true,
					},
				}, nil)

				m.On(r.Table("domains").Get("desktop-missing")).Once().Return([]any{}, nil)
			},
			Target: &model.Target{
				ID:        "target-missing-desktop",
				UserID:    "user-without-key-9",
				DesktopID: "desktop-missing",
			},
			Expected: false,
		},
		"should not authorize if the deployment doesn't exist": {
			PrepareDB: func(m *r.Mock) {
				m.On(r.Table("users").Get("user-without-key-5")).Once().Return([]any{
					map[string]any{
						"id":     "user-without-key-5",
						"active": true,
					},
				}, nil)

				m.On(r.Table("domains").Get("desktop-of-missing-deployment")).Once().Return([]any{
					map[string]any{
						"id":  "desktop-of-missing-deployment",
						"tag": "deployment-missing",
					},
				}, nil)

				m.On(r.Table("deployments").Get("deployment-missing")).Once().Return([]any{}, nil)
			},
			Target: &model.Target{
				ID:        "target-missing-deployment",
				UserID:    "user-without-key-5",
				DesktopID: "desktop-of-missing-deployment",
			},
			Expected: false,
		},
		"should not authorize if no deployment user key matches": {
			PrepareDB: func(m *r.Mock) {
				m.On(r.Table("users").Get("user-without-key-10")).Once().Return([]any{
					map[string]any{
						"id":     "user-without-key-10",
						"active": true,
					},
				}, nil)

				m.On(r.Table("domains").Get("desktop-of-deployment-3")).Once().Return([]any{
					map[string]any{
						"id":  "desktop-of-deployment-3",
						"tag": "deployment-without-matches",
					},
				}, nil)

				m.On(r.Table("deployments").Get("deployment-without-matches")).Once().Return([]any{
					map[string]any{
						"id":   "deployment-without-matches",
						"user": "deployment-owner-3",
					},
				}, nil)

				m.On(r.Table("users").Get("deployment-owner-3")).Once().Return([]any{
					map[string]any{
						"id":              "deployment-owner-3",
						"active":          true,
						"bastion_ssh_key": otherAuthKey,
					},
				}, nil)
			},
			Target: &model.Target{
				ID:        "target-deployment-no-match",
				UserID:    "user-without-key-10",
				DesktopID: "desktop-of-deployment-3",
			},
			Expected: false,
		},
		"should not authorize if no key matches": {
			PrepareDB: func(m *r.Mock) {
				m.On(r.Table("users").Get("user-other-key")).Once().Return([]any{
					map[string]any{
						"id":              "user-other-key",
						"active":          true,
						"bastion_ssh_key": otherAuthKey,
					},
				}, nil)

				m.On(r.Table("domains").Get("desktop-of-other-key")).Once().Return([]any{
					map[string]any{
						"id": "desktop-of-other-key",
					},
				}, nil)
			},
			Target: &model.Target{
				ID:        "target-other-key",
				UserID:    "user-other-key",
				DesktopID: "desktop-of-other-key",
				SSH: model.TargetSSH{
					AuthorizedKeys: []string{otherAuthKey},
				},
			},
			Expected: false,
		},
		"should return an error if loading the target user fails": {
			PrepareDB: func(m *r.Mock) {
				m.On(r.Table("users").Get("user-db-error")).Once().Return(nil, errors.New("connection refused"))
			},
			Target: &model.Target{
				ID:        "target-user-db-error",
				UserID:    "user-db-error",
				DesktopID: "desktop-of-user-db-error",
			},
			ExpectedErr: "check the target user SSH key: load user from DB: connection refused",
		},
		"should return an error if loading the desktop fails": {
			PrepareDB: func(m *r.Mock) {
				m.On(r.Table("users").Get("user-without-key-6")).Once().Return([]any{
					map[string]any{
						"id":     "user-without-key-6",
						"active": true,
					},
				}, nil)

				m.On(r.Table("domains").Get("desktop-db-error")).Once().Return(nil, errors.New("connection refused"))
			},
			Target: &model.Target{
				ID:        "target-desktop-db-error",
				UserID:    "user-without-key-6",
				DesktopID: "desktop-db-error",
			},
			ExpectedErr: "check the deployment users SSH keys: load desktop from DB: connection refused",
		},
		"should return an error if loading the deployment fails": {
			PrepareDB: func(m *r.Mock) {
				m.On(r.Table("users").Get("user-without-key-7")).Once().Return([]any{
					map[string]any{
						"id":     "user-without-key-7",
						"active": true,
					},
				}, nil)

				m.On(r.Table("domains").Get("desktop-of-deployment-db-error")).Once().Return([]any{
					map[string]any{
						"id":  "desktop-of-deployment-db-error",
						"tag": "deployment-db-error",
					},
				}, nil)

				m.On(r.Table("deployments").Get("deployment-db-error")).Once().Return(nil, errors.New("connection refused"))
			},
			Target: &model.Target{
				ID:        "target-deployment-db-error",
				UserID:    "user-without-key-7",
				DesktopID: "desktop-of-deployment-db-error",
			},
			ExpectedErr: "check the deployment users SSH keys: load deployment from DB: connection refused",
		},
		"should return an error if loading a deployment co owner fails": {
			PrepareDB: func(m *r.Mock) {
				m.On(r.Table("users").Get("user-without-key-8")).Once().Return([]any{
					map[string]any{
						"id":     "user-without-key-8",
						"active": true,
					},
				}, nil)

				m.On(r.Table("domains").Get("desktop-of-co-owner-db-error")).Once().Return([]any{
					map[string]any{
						"id":  "desktop-of-co-owner-db-error",
						"tag": "deployment-co-owner-db-error",
					},
				}, nil)

				m.On(r.Table("deployments").Get("deployment-co-owner-db-error")).Once().Return([]any{
					map[string]any{
						"id":   "deployment-co-owner-db-error",
						"user": "deployment-owner-db-error",
					},
				}, nil)

				m.On(r.Table("users").Get("deployment-owner-db-error")).Once().Return(nil, errors.New("connection refused"))
			},
			Target: &model.Target{
				ID:        "target-co-owner-db-error",
				UserID:    "user-without-key-8",
				DesktopID: "desktop-of-co-owner-db-error",
			},
			ExpectedErr: `check the deployment users SSH keys: check the deployment user "deployment-owner-db-error" SSH key: load user from DB: connection refused`,
		},
		"should not authorize a deactivated user own bastion ssh key": {
			PrepareDB: func(m *r.Mock) {
				m.On(r.Table("users").Get("deactivated-owner")).Once().Return([]any{
					map[string]any{
						"id":              "deactivated-owner",
						"active":          false,
						"bastion_ssh_key": authKey,
					},
				}, nil)

				m.On(r.Table("domains").Get("desktop-of-deactivated")).Once().Return([]any{
					map[string]any{
						"id":  "desktop-of-deactivated",
						"tag": "",
					},
				}, nil)
			},
			Target: &model.Target{
				ID:        "target-deactivated-owner",
				UserID:    "deactivated-owner",
				DesktopID: "desktop-of-deactivated",
			},
			Expected: false,
		},
		"should not authorize a deactivated deployment co owner": {
			PrepareDB: func(m *r.Mock) {
				m.On(r.Table("users").Get("user-without-key-deact")).Once().Return([]any{
					map[string]any{
						"id":     "user-without-key-deact",
						"active": true,
					},
				}, nil)

				m.On(r.Table("domains").Get("desktop-of-deactivated-co-owner")).Once().Return([]any{
					map[string]any{
						"id":  "desktop-of-deactivated-co-owner",
						"tag": "deployment-with-deactivated-co-owner",
					},
				}, nil)

				m.On(r.Table("deployments").Get("deployment-with-deactivated-co-owner")).Once().Return([]any{
					map[string]any{
						"id":        "deployment-with-deactivated-co-owner",
						"user":      "some-owner",
						"co_owners": []any{"deactivated-co-owner"},
					},
				}, nil)

				m.On(r.Table("users").Get("some-owner")).Once().Return([]any{
					map[string]any{
						"id":     "some-owner",
						"active": true,
					},
				}, nil)

				m.On(r.Table("users").Get("deactivated-co-owner")).Once().Return([]any{
					map[string]any{
						"id":              "deactivated-co-owner",
						"active":          false,
						"bastion_ssh_key": authKey,
					},
				}, nil)
			},
			Target: &model.Target{
				ID:        "target-deactivated-co-owner",
				UserID:    "user-without-key-deact",
				DesktopID: "desktop-of-deactivated-co-owner",
			},
			Expected: false,
		},
		"should keep authorizing an active user, so the guard is not just always false": {
			PrepareDB: func(m *r.Mock) {
				m.On(r.Table("users").Get("active-owner")).Once().Return([]any{
					map[string]any{
						"id":              "active-owner",
						"active":          true,
						"bastion_ssh_key": authKey,
					},
				}, nil)
			},
			Target: &model.Target{
				ID:        "target-active-owner",
				UserID:    "active-owner",
				DesktopID: "desktop-of-active",
			},
			Expected: true,
		},
	}

	for name, tc := range cases {
		t.Run(name, func(t *testing.T) {
			t.Parallel()

			mock := r.NewMock()
			tc.PrepareDB(mock)

			b := &bastion{
				log: log.New("test", "debug"),
				db:  mock,
			}

			ok, err := b.checkAuthorizedKeys(t.Context(), tc.Target, key)

			if tc.ExpectedErr != "" {
				assert.EqualError(err, tc.ExpectedErr)
			} else {
				assert.NoError(err)
			}

			assert.Equal(tc.Expected, ok)

			mock.AssertExpectations(t)
		})
	}
}

// testConnMetadata is the minimum of ssh.ConnMetadata that handleAuth reads.
type testConnMetadata struct {
	user string
}

func (c testConnMetadata) User() string {
	return c.user
}

func (c testConnMetadata) SessionID() []byte {
	return nil
}

func (c testConnMetadata) ClientVersion() []byte {
	return nil
}

func (c testConnMetadata) ServerVersion() []byte {
	return nil
}

func (c testConnMetadata) RemoteAddr() net.Addr {
	return &net.TCPAddr{IP: net.IPv4(127, 0, 0, 1), Port: 2222}
}

func (c testConnMetadata) LocalAddr() net.Addr {
	return &net.TCPAddr{IP: net.IPv4(127, 0, 0, 1), Port: 2022}
}

func TestBastionHandleAuth(t *testing.T) {
	t.Parallel()

	assert := assert.New(t)

	key, authKey := testKey(t, 3)

	cases := map[string]struct {
		Enabled     bool
		PrepareDB   func(*r.Mock)
		Target      string
		ExpectedErr string
	}{
		"should refuse the authentication if the bastion is disabled": {
			PrepareDB:   func(m *r.Mock) {},
			Target:      "11111111-1111-1111-1111-111111111111",
			ExpectedErr: "authentication failed\n",
		},
		"should keep authenticating if the bastion is enabled, so the guard is not just always false": {
			Enabled: true,
			PrepareDB: func(m *r.Mock) {
				m.On(r.Table("targets").Get("22222222-2222-2222-2222-222222222222")).Once().Return([]any{
					map[string]any{
						"id":         "22222222-2222-2222-2222-222222222222",
						"desktop_id": "desktop-of-disabled-ssh",
						"ssh": map[string]any{
							"enabled": false,
						},
					},
				}, nil)
			},
			Target:      "22222222-2222-2222-2222-222222222222",
			ExpectedErr: "SSH is not enabled for this target\n",
		},
		"should refuse the authentication if the bastion is disabled in the target user category": {
			Enabled: true,
			PrepareDB: func(m *r.Mock) {
				m.On(r.Table("targets").Get("33333333-3333-3333-3333-333333333333")).Once().Return([]any{
					map[string]any{
						"id":         "33333333-3333-3333-3333-333333333333",
						"user_id":    "user-of-category-bastion-disabled",
						"desktop_id": "desktop-of-category-bastion-disabled",
						"ssh": map[string]any{
							"enabled":         true,
							"authorized_keys": []string{authKey},
						},
					},
				}, nil)

				m.On(r.Table("users").Get("user-of-category-bastion-disabled")).Once().Return([]any{
					map[string]any{
						"id":       "user-of-category-bastion-disabled",
						"active":   true,
						"category": "category-bastion-disabled",
					},
				}, nil)

				m.On(r.Table("categories").Get("category-bastion-disabled")).Once().Return([]any{
					map[string]any{
						"id":             "category-bastion-disabled",
						"bastion_domain": false,
					},
				}, nil)
			},
			Target:      "33333333-3333-3333-3333-333333333333",
			ExpectedErr: "authentication failed\n",
		},
		"should refuse the authentication if the target user is deactivated, even with a target authorized key": {
			Enabled: true,
			PrepareDB: func(m *r.Mock) {
				m.On(r.Table("targets").Get("44444444-4444-4444-4444-444444444444")).Once().Return([]any{
					map[string]any{
						"id":         "44444444-4444-4444-4444-444444444444",
						"user_id":    "deactivated-user",
						"desktop_id": "desktop-of-deactivated-user",
						"ssh": map[string]any{
							"enabled":         true,
							"authorized_keys": []string{authKey},
						},
					},
				}, nil)

				m.On(r.Table("users").Get("deactivated-user")).Once().Return([]any{
					map[string]any{
						"id":       "deactivated-user",
						"active":   false,
						"category": "category-of-deactivated-user",
					},
				}, nil)
			},
			Target:      "44444444-4444-4444-4444-444444444444",
			ExpectedErr: "authentication failed\n",
		},
		"should keep authenticating an active user in a category with the bastion enabled, so the guards are not just always false": {
			Enabled: true,
			PrepareDB: func(m *r.Mock) {
				m.On(r.Table("targets").Get("55555555-5555-5555-5555-555555555555")).Once().Return([]any{
					map[string]any{
						"id":         "55555555-5555-5555-5555-555555555555",
						"user_id":    "active-user",
						"desktop_id": "desktop-stopped",
						"ssh": map[string]any{
							"enabled":         true,
							"authorized_keys": []string{authKey},
						},
					},
				}, nil)

				m.On(r.Table("users").Get("active-user")).Once().Return([]any{
					map[string]any{
						"id":       "active-user",
						"active":   true,
						"category": "category-bastion-enabled",
					},
				}, nil)

				m.On(r.Table("categories").Get("category-bastion-enabled")).Once().Return([]any{
					map[string]any{
						"id": "category-bastion-enabled",
					},
				}, nil)

				m.On(r.Table("domains").Get("desktop-stopped")).Once().Return([]any{
					map[string]any{
						"id":     "desktop-stopped",
						"status": "Stopped",
					},
				}, nil)
			},
			Target:      "55555555-5555-5555-5555-555555555555",
			ExpectedErr: "Desktop not started. Ensure it's started in IsardVDI\n",
		},
	}

	for name, tc := range cases {
		t.Run(name, func(t *testing.T) {
			t.Parallel()

			mock := r.NewMock()
			tc.PrepareDB(mock)

			logger := log.New("test", "debug")

			var wg sync.WaitGroup

			cfgWatcher := db.NewWatcher(logger, time.Hour, 0, func(context.Context) (model.Config, error) {
				return model.Config{
					Bastion: model.Bastion{Enabled: tc.Enabled},
				}, nil
			})
			require.NoError(t, cfgWatcher.Start(t.Context(), &wg))

			b := &bastion{
				log:        logger,
				db:         mock,
				cfgWatcher: cfgWatcher,
			}

			perms, err := b.handleAuth(t.Context(), testConnMetadata{user: tc.Target}, key)

			assert.Nil(perms)
			assert.EqualError(err, tc.ExpectedErr)

			mock.AssertExpectations(t)
		})
	}
}
