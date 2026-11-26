package domains

import (
	"bytes"
	"context"
	"fmt"
	"io"
	"sort"
	"strconv"
	"strings"

	"github.com/rs/zerolog"
)

func Run(ctx context.Context, log *zerolog.Logger, cfg Config) (Result, error) {
	cache, err := LoadCache(cfg.CacheFile)
	if err != nil {
		log.Warn().Err(err).Str("path", cfg.CacheFile).Msg("ignoring the registration cache")
	}

	p := NewProber(cfg)
	res := p.Run(ctx, log, cfg, cache)

	if err := cache.Save(); err != nil {
		log.Error().Err(err).Str("path", cfg.CacheFile).Msg("save the registration cache")
	}

	var buf bytes.Buffer
	if err := WriteMetrics(&buf, res); err != nil {
		return res, fmt.Errorf("render metrics: %w", err)
	}

	if cfg.MetricsFile != "" {
		if err := writeFileAtomic(cfg.MetricsFile, buf.Bytes()); err != nil {
			return res, fmt.Errorf("write metrics file: %w", err)
		}
	}

	return res, nil
}

type metric struct {
	name, help string
	samples    []sample
}

type sample struct {
	labels [][2]string
	value  float64
}

func labelsOf(kv ...string) [][2]string {
	l := make([][2]string, 0, len(kv)/2)
	for i := 0; i+1 < len(kv); i += 2 {
		l = append(l, [2]string{kv[i], kv[i+1]})
	}

	return l
}

func boolValue(b bool) float64 {
	if b {
		return 1
	}

	return 0
}

var labelEscaper = strings.NewReplacer(`\`, `\\`, `"`, `\"`, "\n", `\n`)

func WriteMetrics(w io.Writer, res Result) error {
	info := &metric{name: "isardcheck_domain_probe_info", help: "Public name probed, with the registered domain it belongs to."}
	dnsStatus := &metric{name: "isardcheck_domain_dns_status", help: "Answer of each resolver to the A query of the name, as the status label (ok, mismatch, noanswer, nxdomain, servfail, refused, timeout, error)."}
	dnsConsistent := &metric{name: "isardcheck_domain_dns_consistent", help: "1 if all the resolvers that answered gave the same addresses."}
	tlsStatus := &metric{name: "isardcheck_domain_tls_status", help: "Outcome of the TLS handshake against the name, as the status label (ok, connect_error, handshake_error, expired, name_mismatch, untrusted, invalid)."}
	tlsExpiry := &metric{name: "isardcheck_domain_tls_expiry_timestamp_seconds", help: "Expiration of the certificate the name presents."}
	tcpUp := &metric{name: "isardcheck_domain_tcp_up", help: "1 if the port of the name accepts connections."}
	regLookup := &metric{name: "isardcheck_domain_registration_lookup_ok", help: "1 if the last RDAP or WHOIS lookup of the registered domain worked."}
	regRegistered := &metric{name: "isardcheck_domain_registration_registered", help: "1 if the registry knows the domain."}
	regHold := &metric{name: "isardcheck_domain_registration_hold", help: "1 if the registry has taken the domain out of the DNS or is deleting it (client or server hold, redemption, pending delete)."}
	regExpiry := &metric{name: "isardcheck_domain_registration_expiry_timestamp_seconds", help: "Expiration of the registration of the domain."}
	regChecked := &metric{name: "isardcheck_domain_registration_checked_timestamp_seconds", help: "Time of the last successful lookup of the registration."}
	lastRun := &metric{name: "isardcheck_domain_last_run_timestamp_seconds", help: "End of the last run of the domain probes."}

	for _, t := range res.Targets {
		base := []string{"install", t.Target.Install, "name", t.Target.Name, "kind", string(t.Target.Kind)}
		with := func(kv ...string) [][2]string {
			return labelsOf(append(append([]string{}, base...), kv...)...)
		}

		info.samples = append(info.samples, sample{with("domain", t.Domain), 1})

		for _, d := range t.DNS {
			dnsStatus.samples = append(dnsStatus.samples, sample{with("resolver", d.Resolver, "status", string(d.Status)), 1})
		}
		dnsConsistent.samples = append(dnsConsistent.samples, sample{with(), boolValue(t.Consistent)})

		if t.TLS != nil {
			tlsStatus.samples = append(tlsStatus.samples, sample{with("status", string(t.TLS.Status)), 1})
			if !t.TLS.NotAfter.IsZero() {
				tlsExpiry.samples = append(tlsExpiry.samples, sample{with(), float64(t.TLS.NotAfter.Unix())})
			}
		}

		for _, p := range t.TCP {
			tcpUp.samples = append(tcpUp.samples, sample{with("port", strconv.Itoa(p.Port)), boolValue(p.Up)})
		}
	}

	for _, r := range res.Registrations {
		l := labelsOf("domain", r.Domain)
		regLookup.samples = append(regLookup.samples, sample{l, boolValue(r.LookupOK)})

		if r.CheckedAt.IsZero() {
			continue
		}

		regRegistered.samples = append(regRegistered.samples, sample{l, boolValue(r.Registered)})
		regHold.samples = append(regHold.samples, sample{l, boolValue(r.Hold)})
		regChecked.samples = append(regChecked.samples, sample{labelsOf("domain", r.Domain, "source", r.Source), float64(r.CheckedAt.Unix())})
		if !r.Expiry.IsZero() {
			regExpiry.samples = append(regExpiry.samples, sample{l, float64(r.Expiry.Unix())})
		}
	}

	if !res.FinishedAt.IsZero() {
		lastRun.samples = append(lastRun.samples, sample{nil, float64(res.FinishedAt.Unix())})
	}

	for _, m := range []*metric{info, dnsStatus, dnsConsistent, tlsStatus, tlsExpiry, tcpUp, regLookup, regRegistered, regHold, regExpiry, regChecked, lastRun} {
		if len(m.samples) == 0 {
			continue
		}

		if _, err := fmt.Fprintf(w, "# HELP %s %s\n# TYPE %s gauge\n", m.name, m.help, m.name); err != nil {
			return err
		}

		lines := make([]string, 0, len(m.samples))
		for _, s := range m.samples {
			lines = append(lines, m.name+renderLabels(s.labels)+" "+strconv.FormatFloat(s.value, 'f', -1, 64))
		}
		sort.Strings(lines)

		if _, err := io.WriteString(w, strings.Join(lines, "\n")+"\n"); err != nil {
			return err
		}
	}

	return nil
}

func renderLabels(labels [][2]string) string {
	if len(labels) == 0 {
		return ""
	}

	parts := make([]string, len(labels))
	for i, l := range labels {
		parts[i] = l[0] + `="` + labelEscaper.Replace(l[1]) + `"`
	}

	return "{" + strings.Join(parts, ",") + "}"
}
