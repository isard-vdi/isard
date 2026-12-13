package main

import (
	"bytes"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
	"time"

	"gitlab.com/isard/isardvdi/pkg/rttstats"

	"github.com/gorilla/websocket"
	"github.com/prometheus/client_golang/prometheus"
	"github.com/prometheus/client_golang/prometheus/testutil"
	dto "github.com/prometheus/client_model/go"
	"github.com/rs/zerolog"
	"github.com/stretchr/testify/assert"
	"github.com/stretchr/testify/require"
)

func TestValidSession(t *testing.T) {
	t.Parallel()

	assert := assert.New(t)

	cases := map[string]struct {
		Session  string
		Expected string
	}{
		"should work as expected": {
			Session:  "3f1c2a9e-7b4d-4c1a-9e2f-0a1b2c3d4e5f",
			Expected: "3f1c2a9e-7b4d-4c1a-9e2f-0a1b2c3d4e5f",
		},
		"should drop it if empty": {
			Session:  "",
			Expected: "",
		},
		"should drop it if it has unexpected characters": {
			Session:  "abc\" injected=\"1",
			Expected: "",
		},
		"should drop it if it is too long": {
			Session:  strings.Repeat("a", 65),
			Expected: "",
		},
	}

	for name, tc := range cases {
		t.Run(name, func(t *testing.T) {
			t.Parallel()

			assert.Equal(tc.Expected, validSession(tc.Session))
		})
	}
}

func TestQualityProbeAck(t *testing.T) {
	t.Parallel()

	assert := assert.New(t)

	sent := time.Date(2026, 12, 13, 10, 0, 0, 0, time.UTC)

	cases := map[string]struct {
		Echo             func(int64) any
		AckAt            time.Time
		ExpectedRTT      time.Duration
		ExpectedOK       bool
		ExpectedAccepted float64
		ExpectedRejected float64
		ExpectedObserved int
	}{
		"should work as expected": {
			Echo: func(ts int64) any {
				return float64(ts)
			},
			AckAt:            sent.Add(150 * time.Millisecond),
			ExpectedRTT:      150 * time.Millisecond,
			ExpectedOK:       true,
			ExpectedAccepted: 1,
			ExpectedObserved: 1,
		},
		"should reject if the echo is not a number": {
			Echo: func(ts int64) any {
				return "1"
			},
			AckAt:            sent.Add(150 * time.Millisecond),
			ExpectedRejected: 1,
		},
		"should reject if the echo was not issued by the server": {
			Echo: func(ts int64) any {
				return float64(ts - 5_000_000)
			},
			AckAt:            sent.Add(150 * time.Millisecond),
			ExpectedRejected: 1,
		},
		"should reject if the rtt is negative": {
			Echo: func(ts int64) any {
				return float64(ts)
			},
			AckAt:            sent.Add(-time.Second),
			ExpectedRejected: 1,
		},
		"should reject if the rtt is above one minute": {
			Echo: func(ts int64) any {
				return float64(ts)
			},
			AckAt:            sent.Add(61 * time.Second),
			ExpectedRejected: 1,
		},
	}

	for name, tc := range cases {
		t.Run(name, func(t *testing.T) {
			t.Parallel()

			hist := prometheus.NewHistogram(prometheus.HistogramOpts{Name: "rtt", Buckets: rttstats.Buckets()})
			samples := prometheus.NewCounterVec(prometheus.CounterOpts{Name: "samples"}, []string{"result"})

			p := newQualityProbe(hist, samples)
			ts := p.start(sent)

			rtt, ok := p.ack(tc.Echo(ts), tc.AckAt)

			assert.Equal(tc.ExpectedRTT, rtt)
			assert.Equal(tc.ExpectedOK, ok)
			assert.Equal(tc.ExpectedAccepted, testutil.ToFloat64(samples.WithLabelValues("accepted")))
			assert.Equal(tc.ExpectedRejected, testutil.ToFloat64(samples.WithLabelValues("rejected")))
			m := &dto.Metric{}
			assert.NoError(hist.Write(m))
			assert.Equal(uint64(tc.ExpectedObserved), m.GetHistogram().GetSampleCount())
			assert.InDelta(tc.ExpectedRTT.Seconds(), m.GetHistogram().GetSampleSum(), 1e-9)
		})
	}
}

func TestQualityProbeStart(t *testing.T) {
	t.Parallel()

	assert := assert.New(t)

	hist := prometheus.NewHistogram(prometheus.HistogramOpts{Name: "rtt"})
	samples := prometheus.NewCounterVec(prometheus.CounterOpts{Name: "samples"}, []string{"result"})
	now := time.Date(2026, 12, 13, 10, 0, 0, 0, time.UTC)

	p := newQualityProbe(hist, samples)

	first := p.start(now)
	second := p.start(now)
	assert.NotEqual(first, second)

	for i := range maxPending {
		p.start(now.Add(time.Duration(i+1) * time.Second))
	}
	assert.Len(p.pending, maxPending)
	assert.Len(p.order, maxPending)

	_, ok := p.ack(float64(first), now.Add(time.Millisecond))
	assert.False(ok)
}

func TestQualityProbeLogSummary(t *testing.T) {
	t.Parallel()

	assert := assert.New(t)

	cases := map[string]struct {
		Session  any
		RTTs     []time.Duration
		Expected map[string]any
	}{
		"should work as expected": {
			Session: "tab-1",
			RTTs:    []time.Duration{150 * time.Millisecond, 170 * time.Millisecond, 160 * time.Millisecond},
			Expected: map[string]any{
				"level":         "info",
				"client_ip":     "198.51.100.7",
				"duration":      float64(30000),
				"samples":       float64(3),
				"rejected":      float64(0),
				"session":       "tab-1",
				"rtt_min_ms":    float64(150),
				"rtt_median_ms": float64(160),
				"rtt_max_ms":    float64(170),
				"message":       "Connection quality summary",
			},
		},
		"should omit the rtt fields if there are no samples and skip a malformed session": {
			Session: "bad session",
			Expected: map[string]any{
				"level":     "info",
				"client_ip": "198.51.100.7",
				"duration":  float64(30000),
				"samples":   float64(0),
				"rejected":  float64(0),
				"session":   "later-session",
				"message":   "Connection quality summary",
			},
		},
	}

	for name, tc := range cases {
		t.Run(name, func(t *testing.T) {
			t.Parallel()

			hist := prometheus.NewHistogram(prometheus.HistogramOpts{Name: "rtt"})
			samples := prometheus.NewCounterVec(prometheus.CounterOpts{Name: "samples"}, []string{"result"})
			now := time.Date(2026, 12, 13, 10, 0, 0, 0, time.UTC)

			p := newQualityProbe(hist, samples)
			p.setSession(tc.Session)
			p.setSession("later-session")
			for _, rtt := range tc.RTTs {
				ts := p.start(now)
				p.ack(float64(ts), now.Add(rtt))
			}

			buf := &bytes.Buffer{}
			log := zerolog.New(buf)
			p.logSummary(&log, "198.51.100.7", 30*time.Second)

			got := map[string]any{}
			assert.NoError(json.Unmarshal(buf.Bytes(), &got))
			assert.Equal(tc.Expected, got)
		})
	}
}

func TestConnQuality(t *testing.T) {
	assert := assert.New(t)

	lines := lineWriter(make(chan []byte, 64))
	prev := logger
	l := zerolog.New(lines)
	logger = &l
	t.Cleanup(func() {
		logger = prev
	})

	before := testutil.ToFloat64(connQualitySamples.WithLabelValues("accepted"))

	srv := httptest.NewServer(http.HandlerFunc(connQuality))
	defer srv.Close()

	conn, _, err := websocket.DefaultDialer.Dial("ws"+strings.TrimPrefix(srv.URL, "http"), nil)
	require.NoError(t, err)

	require.NoError(t, conn.WriteJSON(map[string]any{"type": "start", "session": "tab-1"}))
	started := map[string]any{}
	require.NoError(t, conn.ReadJSON(&started))
	assert.Equal("start", started["type"])
	assert.IsType(float64(0), started["server_ts"])

	require.NoError(t, conn.WriteJSON(map[string]any{"type": "ack", "server_ts": started["server_ts"], "client_ts": 1.5, "session": "tab-1"}))
	acked := map[string]any{}
	require.NoError(t, conn.ReadJSON(&acked))
	assert.Equal("ack", acked["type"])
	assert.Equal(started["server_ts"], acked["server_ts"])
	assert.IsType(float64(0), acked["server_ack_ts"])

	require.NoError(t, conn.WriteJSON(map[string]any{"type": "ack", "server_ts": started["server_ts"]}))
	replayed := map[string]any{}
	require.NoError(t, conn.ReadJSON(&replayed))

	require.NoError(t, conn.WriteMessage(websocket.CloseMessage, websocket.FormatCloseMessage(websocket.CloseNormalClosure, "")))
	conn.Close()

	var summary map[string]any
	timeout := time.After(5 * time.Second)
	for summary["message"] != "Connection quality summary" {
		select {
		case line := <-lines:
			summary = map[string]any{}
			require.NoError(t, json.Unmarshal(line, &summary))
		case <-timeout:
			t.Fatal("no connection quality summary logged")
		}
	}
	assert.Equal(float64(1), summary["samples"])
	assert.Equal(float64(1), summary["rejected"])
	assert.Equal("tab-1", summary["session"])
	assert.Contains(summary, "rtt_median_ms")
	assert.Equal(before+1, testutil.ToFloat64(connQualitySamples.WithLabelValues("accepted")))

	rec := httptest.NewRecorder()
	metricsHandler().ServeHTTP(rec, httptest.NewRequest(http.MethodGet, "/metrics", nil))
	assert.Contains(rec.Body.String(), `websockify_conn_quality_rtt_seconds_bucket{le="0.02"}`)
	assert.Contains(rec.Body.String(), `websockify_conn_quality_rtt_seconds_bucket{le="0.06"}`)
	assert.Contains(rec.Body.String(), `websockify_conn_quality_rtt_seconds_bucket{le="1"}`)
	assert.Contains(rec.Body.String(), `websockify_conn_quality_samples_total{result="rejected"}`)
	assert.NotContains(rec.Body.String(), "client_ip")
}

type lineWriter chan []byte

func (w lineWriter) Write(p []byte) (int, error) {
	w <- append([]byte(nil), p...)
	return len(p), nil
}
