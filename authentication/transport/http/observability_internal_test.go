package http

import (
	"bytes"
	"context"
	"net/http/httptest"
	"testing"

	"github.com/ogen-go/ogen/middleware"
	"github.com/ogen-go/ogen/openapi"
	"github.com/rs/zerolog"
	"github.com/stretchr/testify/assert"
)

const secretValue = "s3cr3t-value-that-must-not-be-logged"

type testHeadersResponse struct {
	Authorization string
	SetCookie     string
	Location      string
}

func TestLoggingMasksCredentials(t *testing.T) {
	cases := map[string]struct {
		Params middleware.Parameters
		Body   any
		Rsp    any
		Keep   string
	}{
		"api key response": {
			Rsp: map[string]any{"api_key": secretValue},
		},
		"renew and migrate token response": {
			Rsp: map[string]any{"token": secretValue},
		},
		"impersonate jwt response": {
			Rsp: map[string]any{"jwt": secretValue},
		},
		"login and callback headers": {
			Rsp:  testHeadersResponse{Authorization: "Bearer " + secretValue, SetCookie: "isardvdi_session=" + secretValue, Location: "/desktops"},
			Keep: "/desktops",
		},
		"token cookie parameter": {
			Params: middleware.Parameters{
				{Name: "token", In: openapi.LocationCookie}:   secretValue,
				{Name: "provider", In: openapi.LocationQuery}: "local",
			},
			Rsp:  map[string]any{},
			Keep: "local",
		},
		"password in a nested request body": {
			Body: map[string]any{"credentials": map[string]any{"username": "alice", "Password": secretValue}},
			Rsp:  map[string]any{},
			Keep: "alice",
		},
	}

	for name, tc := range cases {
		t.Run(name, func(t *testing.T) {
			var buf bytes.Buffer
			log := zerolog.New(&buf).Level(zerolog.DebugLevel)

			params := tc.Params
			if params == nil {
				params = middleware.Parameters{}
			}

			req := middleware.Request{
				Context:       context.WithValue(context.Background(), requestMetadataRemoteAddrCtxKey, "127.0.0.1"),
				OperationID:   "Test",
				OperationName: "Test",
				Body:          tc.Body,
				Params:        params,
				Raw:           httptest.NewRequest("PUT", "/api-key", nil),
			}

			_, err := Logging(&log)(req, func(middleware.Request) (middleware.Response, error) {
				return middleware.Response{Type: tc.Rsp}, nil
			})
			assert.NoError(t, err)

			out := buf.String()
			assert.Contains(t, out, "response served")
			assert.NotContains(t, out, secretValue)
			assert.Contains(t, out, "[[masked]]")
			if tc.Keep != "" {
				assert.Contains(t, out, tc.Keep)
			}
		})
	}
}
