package main

import (
	"context"
	"errors"
	"net/http"
	"regexp"
	"time"

	"gitlab.com/isard/isardvdi/pkg/rttstats"

	"github.com/prometheus/client_golang/prometheus"
	"github.com/prometheus/client_golang/prometheus/promhttp"
	"github.com/rs/zerolog"
)

const (
	metricsAddr = ":9090"
	maxPending  = 16
)

var (
	sessionPattern = regexp.MustCompile(`^[A-Za-z0-9_-]{1,64}$`)

	metricsRegistry = prometheus.NewRegistry()

	connQualityRTT = prometheus.NewHistogram(prometheus.HistogramOpts{
		Name:    "websockify_conn_quality_rtt_seconds",
		Help:    "Round-trip time of the viewer conn-quality websocket, measured by the server between its start reply and the client ack.",
		Buckets: rttstats.Buckets(),
	})
	connQualitySamples = prometheus.NewCounterVec(prometheus.CounterOpts{
		Name: "websockify_conn_quality_samples_total",
		Help: "Conn-quality acks received, by whether they produced a valid round-trip time.",
	}, []string{"result"})
)

func init() {
	metricsRegistry.MustRegister(connQualityRTT, connQualitySamples)
	connQualitySamples.WithLabelValues("accepted")
	connQualitySamples.WithLabelValues("rejected")
}

// validSession returns s if it is a well-formed viewer session id, or an empty string.
func validSession(s string) string {
	if !sessionPattern.MatchString(s) {
		return ""
	}

	return s
}

// qualityProbe tracks the start timestamps the server has issued on a conn-quality websocket.
type qualityProbe struct {
	pending   map[int64]time.Time
	order     []int64
	unmatched int
	session   string
	summary   *rttstats.Summary
	rtt       prometheus.Observer
	samples   *prometheus.CounterVec
}

func newQualityProbe(rtt prometheus.Observer, samples *prometheus.CounterVec) *qualityProbe {
	return &qualityProbe{
		pending: map[int64]time.Time{},
		summary: rttstats.New(0),
		rtt:     rtt,
		samples: samples,
	}
}

// start returns the server_ts for a start message and remembers when it was issued.
func (p *qualityProbe) start(now time.Time) int64 {
	ts := now.UnixMicro()
	for {
		if _, ok := p.pending[ts]; !ok {
			break
		}
		ts += 1
	}

	p.pending[ts] = now
	p.order = append(p.order, ts)
	if len(p.order) > maxPending {
		delete(p.pending, p.order[0])
		p.order = p.order[1:]
	}

	return ts
}

// ack measures the round-trip time of an echoed server_ts; only timestamps this probe issued are trusted.
func (p *qualityProbe) ack(echo any, now time.Time) (time.Duration, bool) {
	f, ok := echo.(float64)
	if !ok {
		p.reject()
		return 0, false
	}

	ts := int64(f)
	sent, ok := p.pending[ts]
	if !ok {
		p.reject()
		return 0, false
	}

	delete(p.pending, ts)
	for i, o := range p.order {
		if o == ts {
			p.order = append(p.order[:i], p.order[i+1:]...)
			break
		}
	}

	rtt := now.Sub(sent)
	if !p.summary.Add(rtt) {
		p.samples.WithLabelValues("rejected").Inc()
		return 0, false
	}

	p.samples.WithLabelValues("accepted").Inc()
	p.rtt.Observe(rtt.Seconds())

	return rtt, true
}

func (p *qualityProbe) reject() {
	p.unmatched += 1
	p.samples.WithLabelValues("rejected").Inc()
}

// setSession keeps the first well-formed session id the client sends.
func (p *qualityProbe) setSession(v any) {
	if p.session != "" {
		return
	}

	if s, ok := v.(string); ok {
		p.session = validSession(s)
	}
}

// logSummary writes the per-connection summary line.
func (p *qualityProbe) logSummary(log *zerolog.Logger, clientIP string, duration time.Duration) {
	snap := p.summary.Snapshot()

	ev := log.Info().
		Str("client_ip", clientIP).
		Dur("duration", duration).
		Int("samples", snap.Count).
		Int("rejected", snap.Rejected+p.unmatched)
	if p.session != "" {
		ev = ev.Str("session", p.session)
	}
	if snap.Count > 0 {
		ev = ev.
			Float64("rtt_min_ms", rttstats.Ms(snap.Min)).
			Float64("rtt_median_ms", rttstats.Ms(snap.Median)).
			Float64("rtt_max_ms", rttstats.Ms(snap.Max))
	}

	ev.Msg("Connection quality summary")
}

func metricsHandler() http.Handler {
	return promhttp.HandlerFor(metricsRegistry, promhttp.HandlerOpts{
		ErrorHandling:       promhttp.ContinueOnError,
		MaxRequestsInFlight: 10,
	})
}

// serveMetrics exposes the Prometheus metrics on an internal port until ctx is done.
func serveMetrics(ctx context.Context, log *zerolog.Logger) {
	mux := http.NewServeMux()
	mux.Handle("/metrics", metricsHandler())

	srv := &http.Server{Addr: metricsAddr, Handler: mux, ReadHeaderTimeout: 10 * time.Second}

	go func() {
		<-ctx.Done()

		shutdownCtx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
		defer cancel()

		srv.Shutdown(shutdownCtx)
	}()

	if err := srv.ListenAndServe(); err != nil && !errors.Is(err, http.ErrServerClosed) {
		log.Error().Err(err).Str("addr", metricsAddr).Msg("serve metrics")
	}
}
