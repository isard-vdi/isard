package cfg_test

import (
	"os"
	"testing"

	"gitlab.com/isard/isardvdi/authentication/cfg"
	pkgCfg "gitlab.com/isard/isardvdi/pkg/cfg"

	"github.com/spf13/viper"
	"github.com/stretchr/testify/assert"
)

// Not parallel: the configuration lives in the global viper and comes from the environment.
func TestNew(t *testing.T) {
	assert := assert.New(t)

	cases := map[string]struct {
		Env        map[string]string
		ExpectedDB pkgCfg.DB
	}{
		"should keep the database configuration it had if no variable is set": {
			Env: map[string]string{},
			ExpectedDB: pkgCfg.DB{
				Host: "isard-db",
				Port: 28015,
				Usr:  "",
				Pwd:  "",
				DB:   "isard",
			},
		},
		"should connect with the credential every client shares": {
			Env: map[string]string{
				"RETHINKDB_USER":     "isard_shared",
				"RETHINKDB_PASSWORD": "shared-password",
			},
			ExpectedDB: pkgCfg.DB{
				Host: "isard-db",
				Port: 28015,
				Usr:  "isard_shared",
				Pwd:  "shared-password",
				DB:   "isard",
			},
		},
		"should prefer its own credential if the shared one is set too": {
			Env: map[string]string{
				"AUTHENTICATION_DB_USR": "isard_authentication",
				"AUTHENTICATION_DB_PWD": "authentication-password",
				"RETHINKDB_USER":        "isard_shared",
				"RETHINKDB_PASSWORD":    "shared-password",
			},
			ExpectedDB: pkgCfg.DB{
				Host: "isard-db",
				Port: 28015,
				Usr:  "isard_authentication",
				Pwd:  "authentication-password",
				DB:   "isard",
			},
		},
	}

	for name, tc := range cases {
		t.Run(name, func(t *testing.T) {
			for _, variable := range []string{
				"AUTHENTICATION_DB_HOST",
				"AUTHENTICATION_DB_PORT",
				"AUTHENTICATION_DB_USR",
				"AUTHENTICATION_DB_PWD",
				"AUTHENTICATION_DB_DB",
				"RETHINKDB_HOST",
				"RETHINKDB_PORT",
				"RETHINKDB_USER",
				"RETHINKDB_PASSWORD",
				"RETHINKDB_DB",
			} {
				// t.Setenv gives the variable back when the test ends.
				t.Setenv(variable, "")
				os.Unsetenv(variable)
			}

			for variable, value := range tc.Env {
				t.Setenv(variable, value)
			}

			viper.Reset()
			t.Cleanup(viper.Reset)

			assert.Equal(tc.ExpectedDB, cfg.New().DB)
		})
	}
}
