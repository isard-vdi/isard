// Package domains probes the public names of the installations and the registration of their domains.
package domains

import (
	"context"
	"crypto/x509"
	"fmt"
	"net"
	"sort"
	"strings"
	"sync"
	"time"

	"github.com/rs/zerolog"
	"golang.org/x/net/publicsuffix"
)

type Kind string

const (
	KindPortal        Kind = "portal"
	KindBastion       Kind = "bastion"
	KindBastionCustom Kind = "bastion_custom"
)

const (
	defaultTLSPort              = 443
	defaultTimeout              = 5 * time.Second
	defaultRegistrationInterval = 12 * time.Hour
	registrationRetryInterval   = time.Hour
	defaultConcurrency          = 8
)

var DefaultResolvers = []string{"1.1.1.1:53", "8.8.8.8:53", "9.9.9.9:53"}

type Target struct {
	Install     string   `json:"install"`
	Name        string   `json:"name"`
	Kind        Kind     `json:"kind"`
	ExpectedIPs []string `json:"expected_ips,omitempty"`
	// TLSPort 0 means 443; a negative value disables the TLS probe
	TLSPort  int   `json:"tls_port,omitempty"`
	TCPPorts []int `json:"tcp_ports,omitempty"`
}

type Config struct {
	MetricsFile               string   `json:"metrics_file"`
	CacheFile                 string   `json:"cache_file"`
	Resolvers                 []string `json:"resolvers,omitempty"`
	TimeoutSeconds            int      `json:"timeout_seconds,omitempty"`
	RegistrationIntervalHours int      `json:"registration_interval_hours,omitempty"`
	Domains                   []string `json:"domains,omitempty"`
	Targets                   []Target `json:"targets"`
}

type Prober struct {
	Resolvers   []string
	Timeout     time.Duration
	Concurrency int
	Dial        func(ctx context.Context, network, addr string) (net.Conn, error)
	DNSExchange dnsExchanger
	RootCAs     *x509.CertPool
	Registry    *Registry
	Now         func() time.Time
}

func NewProber(cfg Config) *Prober {
	timeout := defaultTimeout
	if cfg.TimeoutSeconds > 0 {
		timeout = time.Duration(cfg.TimeoutSeconds) * time.Second
	}

	resolvers := cfg.Resolvers
	if len(resolvers) == 0 {
		resolvers = DefaultResolvers
	}

	d := &net.Dialer{Timeout: timeout}

	return &Prober{
		Resolvers:   resolvers,
		Timeout:     timeout,
		Concurrency: defaultConcurrency,
		Dial: func(ctx context.Context, _, addr string) (net.Conn, error) {
			return d.DialContext(ctx, "tcp4", addr)
		},
		DNSExchange: newDNSExchanger(timeout),
		Registry:    NewRegistry(timeout),
		Now:         time.Now,
	}
}

type TargetResult struct {
	Target     Target
	Domain     string
	DNS        []DNSResult
	Consistent bool
	TLS        *TLSResult
	TCP        []TCPResult
}

type Result struct {
	Targets       []TargetResult
	Registrations []Registration
	FinishedAt    time.Time
}

func RegisteredDomain(name string) (string, error) {
	name = strings.TrimSuffix(strings.ToLower(strings.TrimSpace(name)), ".")
	if name == "" {
		return "", fmt.Errorf("empty name")
	}

	return publicsuffix.EffectiveTLDPlusOne(name)
}

func (p *Prober) Run(ctx context.Context, log *zerolog.Logger, cfg Config, cache *Cache) Result {
	res := Result{Targets: make([]TargetResult, len(cfg.Targets))}

	domains := map[string]struct{}{}
	for _, d := range cfg.Domains {
		if rd, err := RegisteredDomain(d); err == nil {
			domains[rd] = struct{}{}
		} else {
			log.Warn().Err(err).Str("domain", d).Msg("ignoring domain")
		}
	}

	concurrency := p.Concurrency
	if concurrency <= 0 {
		concurrency = 1
	}
	sem := make(chan struct{}, concurrency)

	var wg sync.WaitGroup
	for i, t := range cfg.Targets {
		t.Name = strings.TrimSuffix(strings.ToLower(strings.TrimSpace(t.Name)), ".")
		if t.Kind == "" {
			t.Kind = KindPortal
		}

		rd, err := RegisteredDomain(t.Name)
		if err != nil {
			log.Warn().Err(err).Str("name", t.Name).Msg("cannot derive the registered domain")
		} else {
			domains[rd] = struct{}{}
		}

		wg.Add(1)
		go func(i int, t Target, rd string) {
			defer wg.Done()
			sem <- struct{}{}
			defer func() { <-sem }()

			res.Targets[i] = p.probeTarget(ctx, t, rd)
		}(i, t, rd)
	}

	names := make([]string, 0, len(domains))
	for d := range domains {
		names = append(names, d)
	}
	sort.Strings(names)

	res.Registrations = make([]Registration, len(names))
	interval := defaultRegistrationInterval
	if cfg.RegistrationIntervalHours > 0 {
		interval = time.Duration(cfg.RegistrationIntervalHours) * time.Hour
	}

	for i, d := range names {
		wg.Add(1)
		go func(i int, d string) {
			defer wg.Done()
			sem <- struct{}{}
			defer func() { <-sem }()

			res.Registrations[i] = p.registration(ctx, log, cache, d, interval)
		}(i, d)
	}

	wg.Wait()
	res.FinishedAt = p.Now()

	return res
}

func (p *Prober) probeTarget(ctx context.Context, t Target, domain string) TargetResult {
	r := TargetResult{Target: t, Domain: domain}

	r.DNS = make([]DNSResult, len(p.Resolvers))
	for i, resolver := range p.Resolvers {
		r.DNS[i] = p.probeDNS(ctx, resolver, t.Name, t.ExpectedIPs)
	}
	r.Consistent = consistent(r.DNS)

	if t.TLSPort >= 0 {
		port := t.TLSPort
		if port == 0 {
			port = defaultTLSPort
		}
		tlsRes := p.probeTLS(ctx, t.Name, port)
		r.TLS = &tlsRes
	}

	for _, port := range t.TCPPorts {
		r.TCP = append(r.TCP, p.probeTCP(ctx, t.Name, port))
	}

	return r
}

func (p *Prober) registration(ctx context.Context, log *zerolog.Logger, cache *Cache, domain string, interval time.Duration) Registration {
	now := p.Now()

	prev, ok := cache.Get(domain)
	if ok {
		wait := interval
		if !prev.LookupOK {
			wait = registrationRetryInterval
		}

		if now.Sub(prev.AttemptedAt) < wait {
			return prev
		}
	}

	reg := p.Registry.Lookup(ctx, domain)
	reg.AttemptedAt = now

	if reg.LookupOK {
		reg.CheckedAt = now

	} else {
		log.Warn().Str("domain", domain).Str("err", reg.Err).Msg("registration lookup failed")

		// keep the last known expiry, so a registry outage does not hide it
		if ok {
			reg.Source = prev.Source
			reg.Registered = prev.Registered
			reg.Expiry = prev.Expiry
			reg.Hold = prev.Hold
			reg.Statuses = prev.Statuses
			reg.CheckedAt = prev.CheckedAt
		}
	}

	cache.Set(reg)

	return reg
}
