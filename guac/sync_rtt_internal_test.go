package guac

import (
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
	"time"

	"gitlab.com/isard/isardvdi/pkg/rttstats"

	"github.com/prometheus/client_golang/prometheus"
	"github.com/prometheus/client_golang/prometheus/testutil"
	dto "github.com/prometheus/client_model/go"
	"github.com/sirupsen/logrus"
	"github.com/stretchr/testify/assert"
)

func TestSyncTimestamps(t *testing.T) {
	t.Parallel()

	assert := assert.New(t)

	cases := map[string]struct {
		Data     string
		Expected []string
	}{
		"should work as expected": {
			Data:     "4.sync,10.1702460000;",
			Expected: []string{"1702460000"},
		},
		"should read the timestamp if guacd also sends the frame count": {
			Data:     "4.sync,8.12345678,1.2;",
			Expected: []string{"12345678"},
		},
		"should find every sync among other instructions": {
			Data:     "5.mouse,2.10,2.20,1.0;4.sync,3.100;3.key,5.65307,1.1;4.sync,3.200;",
			Expected: []string{"100", "200"},
		},
		"should ignore other instructions": {
			Data: "4.size,1.0,4.1024,3.768;",
		},
		"should ignore an opcode that only contains sync": {
			Data: "5.syncx,3.100;",
		},
		"should ignore a sync without timestamp": {
			Data: "4.sync;",
		},
		"should ignore a non numeric timestamp": {
			Data: "4.sync,3.abc;",
		},
		"should stop if the instruction is truncated": {
			Data:     "4.sync,3.100;4.sync,3.20",
			Expected: []string{"100"},
		},
		"should stop if a length is not a number": {
			Data: "x.sync,3.100;",
		},
		"should stop if the terminator is unknown": {
			Data: "4.sync:3.100;",
		},
	}

	for name, tc := range cases {
		t.Run(name, func(t *testing.T) {
			t.Parallel()

			assert.Equal(tc.Expected, syncTimestamps([]byte(tc.Data)))
		})
	}
}

func TestSyncTrackerReceived(t *testing.T) {
	t.Parallel()

	assert := assert.New(t)

	sent := time.Date(2026, 12, 13, 10, 0, 0, 0, time.UTC)

	cases := map[string]struct {
		Reply            string
		At               time.Time
		ExpectedRTT      time.Duration
		ExpectedOK       bool
		ExpectedAccepted float64
		ExpectedRejected float64
		ExpectedFields   logrus.Fields
	}{
		"should work as expected": {
			Reply:            "100",
			At:               sent.Add(180 * time.Millisecond),
			ExpectedRTT:      180 * time.Millisecond,
			ExpectedOK:       true,
			ExpectedAccepted: 1,
			ExpectedFields: logrus.Fields{
				"samples":       1,
				"rejected":      0,
				"rtt_min_ms":    float64(180),
				"rtt_median_ms": float64(180),
				"rtt_max_ms":    float64(180),
			},
		},
		"should reject if the timestamp was never relayed": {
			Reply:            "999",
			At:               sent.Add(180 * time.Millisecond),
			ExpectedRejected: 1,
			ExpectedFields: logrus.Fields{
				"samples":  0,
				"rejected": 1,
			},
		},
		"should reject if the rtt is negative": {
			Reply:            "100",
			At:               sent.Add(-time.Second),
			ExpectedRejected: 1,
			ExpectedFields: logrus.Fields{
				"samples":  0,
				"rejected": 1,
			},
		},
		"should reject if the rtt is above one minute": {
			Reply:            "100",
			At:               sent.Add(2 * time.Minute),
			ExpectedRejected: 1,
			ExpectedFields: logrus.Fields{
				"samples":  0,
				"rejected": 1,
			},
		},
	}

	for name, tc := range cases {
		t.Run(name, func(t *testing.T) {
			t.Parallel()

			hist := prometheus.NewHistogram(prometheus.HistogramOpts{Name: "rtt", Buckets: rttstats.Buckets()})
			samples := prometheus.NewCounterVec(prometheus.CounterOpts{Name: "samples"}, []string{"result"})

			tr := newSyncTracker(hist, samples)
			tr.sent("100", sent)
			tr.sent("100", sent.Add(time.Second))

			rtt, ok := tr.received(tc.Reply, tc.At)

			assert.Equal(tc.ExpectedRTT, rtt)
			assert.Equal(tc.ExpectedOK, ok)
			assert.Equal(tc.ExpectedAccepted, testutil.ToFloat64(samples.WithLabelValues("accepted")))
			assert.Equal(tc.ExpectedRejected, testutil.ToFloat64(samples.WithLabelValues("rejected")))
			assert.Equal(tc.ExpectedFields, tr.fields())

			m := &dto.Metric{}
			assert.NoError(hist.Write(m))
			assert.Equal(uint64(tc.ExpectedAccepted), m.GetHistogram().GetSampleCount())
			assert.InDelta(tc.ExpectedRTT.Seconds(), m.GetHistogram().GetSampleSum(), 1e-9)
		})
	}
}

func TestSyncTrackerPendingBounded(t *testing.T) {
	t.Parallel()

	assert := assert.New(t)

	hist := prometheus.NewHistogram(prometheus.HistogramOpts{Name: "rtt"})
	samples := prometheus.NewCounterVec(prometheus.CounterOpts{Name: "samples"}, []string{"result"})
	now := time.Date(2026, 12, 13, 10, 0, 0, 0, time.UTC)

	tr := newSyncTracker(hist, samples)
	for i := range maxPendingSyncs + 1 {
		tr.sent(strings.Repeat("1", i+1), now)
	}

	assert.Len(tr.pending, maxPendingSyncs)
	assert.Len(tr.order, maxPendingSyncs)

	_, ok := tr.received("1", now.Add(time.Millisecond))
	assert.False(ok)

	_, ok = tr.received("11", now.Add(time.Millisecond))
	assert.True(ok)
}

func TestSyncRoundTripThroughTheRelay(t *testing.T) {
	t.Parallel()

	assert := assert.New(t)

	hist := prometheus.NewHistogram(prometheus.HistogramOpts{Name: "rtt", Buckets: rttstats.Buckets()})
	samples := prometheus.NewCounterVec(prometheus.CounterOpts{Name: "samples"}, []string{"result"})
	tr := newSyncTracker(hist, samples)

	conn := &fakeConn{ToRead: []byte("4.size,1.0,4.1024,3.768;4.sync,4.4242,1.1;")}
	writer := &fakeMessageWriter{Messages: [][]byte{}}
	guacdToWs(writer, NewStream(conn, time.Minute), nil, tr)

	assert.Equal([][]byte{[]byte("4.size,1.0,4.1024,3.768;4.sync,4.4242,1.1;")}, writer.Messages)
	assert.Contains(tr.pending, "4242")

	reader := &fakeMessageReader{Messages: [][]byte{[]byte("4.sync,4.4242;")}}
	guacd := &strings.Builder{}
	wsToGuacd(reader, guacd, tr)

	assert.Equal("4.sync,4.4242;", guacd.String())
	assert.Equal(float64(1), testutil.ToFloat64(samples.WithLabelValues("accepted")))
	assert.Empty(tr.pending)
}

func TestMetricsHandler(t *testing.T) {
	t.Parallel()

	assert := assert.New(t)

	rec := httptest.NewRecorder()
	MetricsHandler().ServeHTTP(rec, httptest.NewRequest(http.MethodGet, "/metrics", nil))

	assert.Equal(http.StatusOK, rec.Code)
	assert.Contains(rec.Body.String(), `guac_sync_rtt_seconds_bucket{le="0.02"}`)
	assert.Contains(rec.Body.String(), `guac_sync_rtt_seconds_bucket{le="0.06"}`)
	assert.Contains(rec.Body.String(), `guac_sync_rtt_seconds_bucket{le="1"}`)
	assert.Contains(rec.Body.String(), `guac_sync_samples_total{result="accepted"}`)
	assert.Contains(rec.Body.String(), `guac_sync_samples_total{result="rejected"}`)
}

type fakeMessageReader struct {
	Messages [][]byte
}

func (f *fakeMessageReader) ReadMessage() (int, []byte, error) {
	if len(f.Messages) == 0 {
		return 0, nil, ErrConnectionClosed.NewError("closed")
	}

	msg := f.Messages[0]
	f.Messages = f.Messages[1:]

	return 1, msg, nil
}
