package main

import (
	"net/http"
	"net/http/httptest"
	"testing"
	"time"

	"github.com/grafana/loki/v3/pkg/logproto"
	"github.com/stretchr/testify/assert"
	"gitlab.com/isard/isardvdi/stats/cfg"
)

func TestLokiClientSendsTheReaderCredential(t *testing.T) {
	t.Parallel()

	loki := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if usr, pwd, ok := r.BasicAuth(); !ok || usr != "isard-reader" || pwd != "reader-password" {
			w.WriteHeader(http.StatusUnauthorized)
			return
		}

		w.Header().Set("Content-Type", "application/json")
		_, _ = w.Write([]byte(`{"status":"success","data":{"resultType":"streams","result":[]}}`))
	}))
	t.Cleanup(loki.Close)

	cases := map[string]struct {
		Username    string
		Password    string
		ExpectedErr bool
	}{
		"should query Loki with the reader credential": {
			Username: "isard-reader",
			Password: "reader-password",
		},
		"should be refused without a credential": {
			ExpectedErr: true,
		},
		"should be refused with a wrong password": {
			Username:    "isard-reader",
			Password:    "wrong",
			ExpectedErr: true,
		},
	}

	for name, tc := range cases {
		t.Run(name, func(t *testing.T) {
			t.Parallel()
			assert := assert.New(t)

			cli := newLokiClient(cfg.IsardvdiAuthentication{
				LokiAddress:  loki.URL,
				LokiUsername: tc.Username,
				LokiPassword: tc.Password,
			})

			_, err := cli.QueryRange(`{container_name="isard-authentication"}`, 10, time.Now().Add(-time.Minute), time.Now(), logproto.FORWARD, 0, 0, true)

			if tc.ExpectedErr {
				assert.Error(err)
			} else {
				assert.NoError(err)
			}
		})
	}
}
