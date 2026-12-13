package guac

import (
	"bytes"
	"net/http"
	"strconv"
	"sync"
	"time"

	"gitlab.com/isard/isardvdi/pkg/rttstats"

	"github.com/prometheus/client_golang/prometheus"
	"github.com/prometheus/client_golang/prometheus/promhttp"
	"github.com/sirupsen/logrus"
)

const maxPendingSyncs = 64

var (
	syncIns = []byte("4.sync,")

	metricsRegistry = prometheus.NewRegistry()

	syncRTT = prometheus.NewHistogram(prometheus.HistogramOpts{
		Name:    "guac_sync_rtt_seconds",
		Help:    "Time between relaying a guacd sync to the browser and receiving the browser's sync reply.",
		Buckets: rttstats.Buckets(),
	})
	syncSamples = prometheus.NewCounterVec(prometheus.CounterOpts{
		Name: "guac_sync_samples_total",
		Help: "Sync replies received from the browser, by whether they produced a valid round-trip time.",
	}, []string{"result"})
)

func init() {
	metricsRegistry.MustRegister(syncRTT, syncSamples)
	syncSamples.WithLabelValues("accepted")
	syncSamples.WithLabelValues("rejected")
}

// MetricsHandler serves the tunnel metrics in the Prometheus format.
func MetricsHandler() http.Handler {
	return promhttp.HandlerFor(metricsRegistry, promhttp.HandlerOpts{
		ErrorHandling:       promhttp.ContinueOnError,
		MaxRequestsInFlight: 10,
	})
}

// syncTimestamps returns the timestamp of every sync instruction in data.
func syncTimestamps(data []byte) []string {
	if !bytes.Contains(data, syncIns) {
		return nil
	}

	var found []string
	var elements [][]byte

	i := 0
	for i < len(data) {
		dot := bytes.IndexByte(data[i:], '.')
		if dot < 1 {
			return found
		}

		n, err := strconv.Atoi(string(data[i : i+dot]))
		end := i + dot + 1 + n
		if err != nil || n < 0 || end >= len(data) {
			return found
		}

		elements = append(elements, data[i+dot+1:end])
		i = end + 1

		switch data[end] {
		case ',':
		case ';':
			if len(elements) > 1 && string(elements[0]) == "sync" && isDigits(elements[1]) {
				found = append(found, string(elements[1]))
			}
			elements = elements[:0]
		default:
			return found
		}
	}

	return found
}

func isDigits(b []byte) bool {
	if len(b) == 0 || len(b) > 20 {
		return false
	}

	for _, c := range b {
		if c < '0' || c > '9' {
			return false
		}
	}

	return true
}

// syncTracker measures, per tunnel, the round trip of the sync instructions relayed to the browser.
type syncTracker struct {
	mu        sync.Mutex
	pending   map[string]time.Time
	order     []string
	unmatched int
	summary   *rttstats.Summary
	rtt       prometheus.Observer
	samples   *prometheus.CounterVec
}

func newSyncTracker(rtt prometheus.Observer, samples *prometheus.CounterVec) *syncTracker {
	return &syncTracker{
		pending: map[string]time.Time{},
		summary: rttstats.New(0),
		rtt:     rtt,
		samples: samples,
	}
}

// sent remembers when the sync with timestamp ts was relayed to the browser.
func (t *syncTracker) sent(ts string, at time.Time) {
	t.mu.Lock()
	defer t.mu.Unlock()

	if _, ok := t.pending[ts]; ok {
		return
	}

	t.pending[ts] = at
	t.order = append(t.order, ts)
	if len(t.order) > maxPendingSyncs {
		delete(t.pending, t.order[0])
		t.order = t.order[1:]
	}
}

// received measures the round trip of a sync reply; only timestamps relayed on this tunnel are trusted.
func (t *syncTracker) received(ts string, at time.Time) (time.Duration, bool) {
	t.mu.Lock()
	sentAt, ok := t.pending[ts]
	if !ok {
		t.unmatched += 1
		t.mu.Unlock()
		t.samples.WithLabelValues("rejected").Inc()
		return 0, false
	}

	delete(t.pending, ts)
	for i, o := range t.order {
		if o == ts {
			t.order = append(t.order[:i], t.order[i+1:]...)
			break
		}
	}
	t.mu.Unlock()

	rtt := at.Sub(sentAt)
	if !t.summary.Add(rtt) {
		t.samples.WithLabelValues("rejected").Inc()
		return 0, false
	}

	t.samples.WithLabelValues("accepted").Inc()
	t.rtt.Observe(rtt.Seconds())

	return rtt, true
}

// fields returns the per-tunnel summary as log fields.
func (t *syncTracker) fields() logrus.Fields {
	snap := t.summary.Snapshot()

	t.mu.Lock()
	unmatched := t.unmatched
	t.mu.Unlock()

	f := logrus.Fields{
		"samples":  snap.Count,
		"rejected": snap.Rejected + unmatched,
	}
	if snap.Count > 0 {
		f["rtt_min_ms"] = rttstats.Ms(snap.Min)
		f["rtt_median_ms"] = rttstats.Ms(snap.Median)
		f["rtt_max_ms"] = rttstats.Ms(snap.Max)
	}

	return f
}
