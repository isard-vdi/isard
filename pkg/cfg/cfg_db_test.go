package cfg_test

import (
	"os"
	"testing"

	"gitlab.com/isard/isardvdi/pkg/cfg"

	"github.com/spf13/viper"
	"github.com/stretchr/testify/assert"
)

// Not parallel: the configuration lives in the global viper and comes from the environment.
func TestSetDBDefaults(t *testing.T) {
	assert := assert.New(t)

	cases := map[string]struct {
		Env      map[string]string
		Expected cfg.DB
	}{
		"should keep the configuration every service had if no variable is set": {
			Env: map[string]string{},
			Expected: cfg.DB{
				Host: "isard-db",
				Port: 28015,
				Usr:  "",
				Pwd:  "",
				DB:   "isard",
			},
		},
		"should take every field from the variables every client shares": {
			Env: map[string]string{
				"RETHINKDB_HOST":     "db.example",
				"RETHINKDB_PORT":     "28016",
				"RETHINKDB_USER":     "isard_test",
				"RETHINKDB_PASSWORD": "shared-password",
				"RETHINKDB_DB":       "other",
			},
			Expected: cfg.DB{
				Host: "db.example",
				Port: 28016,
				Usr:  "isard_test",
				Pwd:  "shared-password",
				DB:   "other",
			},
		},
		"should take every field from the variables of the service": {
			Env: map[string]string{
				"ISARDTEST_DB_HOST": "own.example",
				"ISARDTEST_DB_PORT": "28017",
				"ISARDTEST_DB_USR":  "isard_own",
				"ISARDTEST_DB_PWD":  "own-password",
				"ISARDTEST_DB_DB":   "own",
			},
			Expected: cfg.DB{
				Host: "own.example",
				Port: 28017,
				Usr:  "isard_own",
				Pwd:  "own-password",
				DB:   "own",
			},
		},
		"should prefer the variables of the service if the shared ones are set too": {
			Env: map[string]string{
				"ISARDTEST_DB_HOST":  "own.example",
				"ISARDTEST_DB_PORT":  "28017",
				"ISARDTEST_DB_USR":   "isard_own",
				"ISARDTEST_DB_PWD":   "own-password",
				"ISARDTEST_DB_DB":    "own",
				"RETHINKDB_HOST":     "db.example",
				"RETHINKDB_PORT":     "28016",
				"RETHINKDB_USER":     "isard_test",
				"RETHINKDB_PASSWORD": "shared-password",
				"RETHINKDB_DB":       "other",
			},
			Expected: cfg.DB{
				Host: "own.example",
				Port: 28017,
				Usr:  "isard_own",
				Pwd:  "own-password",
				DB:   "own",
			},
		},
		"should fall back field by field on the shared variable and then on the default": {
			Env: map[string]string{
				"ISARDTEST_DB_USR":   "isard_own",
				"RETHINKDB_USER":     "isard_test",
				"RETHINKDB_PASSWORD": "shared-password",
				"RETHINKDB_HOST":     "db.example",
			},
			Expected: cfg.DB{
				Host: "db.example",
				Port: 28015,
				Usr:  "isard_own",
				Pwd:  "shared-password",
				DB:   "isard",
			},
		},
	}

	for name, tc := range cases {
		t.Run(name, func(t *testing.T) {
			for _, variable := range []string{
				"ISARDTEST_DB_HOST",
				"ISARDTEST_DB_PORT",
				"ISARDTEST_DB_USR",
				"ISARDTEST_DB_PWD",
				"ISARDTEST_DB_DB",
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

			target := struct {
				DB cfg.DB
			}{}
			cfg.New("isardtest", cfg.SetDBDefaults, &target)

			assert.Equal(tc.Expected, target.DB)
		})
	}
}
