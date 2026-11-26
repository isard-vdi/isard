package domains

import (
	"bytes"
	"context"
	"net"
	"os"
	"path/filepath"
	"testing"
	"time"

	"github.com/miekg/dns"
	"github.com/rs/zerolog"
	"github.com/stretchr/testify/assert"
	"github.com/stretchr/testify/require"
)

func TestWriteMetrics(t *testing.T) {
	checked := time.Date(2026, 11, 26, 12, 0, 0, 0, time.UTC)

	res := Result{
		Targets: []TargetResult{{
			Target:     Target{Install: `cli"ent`, Name: "desk.client.example.com", Kind: KindBastionCustom},
			Domain:     "example.com",
			DNS:        []DNSResult{{Resolver: "1.1.1.1:53", Status: DNSOk, IPs: []string{"203.0.113.10"}}, {Resolver: "8.8.8.8:53", Status: DNSTimeout}},
			Consistent: true,
			TLS:        &TLSResult{Status: TLSOk, NotAfter: time.Unix(1800000000, 0)},
			TCP:        []TCPResult{{Port: 22, Up: false}},
		}},
		Registrations: []Registration{
			{Domain: "example.com", Source: "rdap", LookupOK: true, Registered: true, Expiry: time.Unix(1900000000, 0), CheckedAt: checked},
			{Domain: "example.es", Err: "no data"},
		},
		FinishedAt: time.Unix(1795694400, 0),
	}

	var buf bytes.Buffer
	require.NoError(t, WriteMetrics(&buf, res))

	l := `install="cli\"ent",name="desk.client.example.com",kind="bastion_custom"`
	expected := `# HELP isardcheck_domain_probe_info Public name probed, with the registered domain it belongs to.
# TYPE isardcheck_domain_probe_info gauge
isardcheck_domain_probe_info{` + l + `,domain="example.com"} 1
# HELP isardcheck_domain_dns_status Answer of each resolver to the A query of the name, as the status label (ok, mismatch, noanswer, nxdomain, servfail, refused, timeout, error).
# TYPE isardcheck_domain_dns_status gauge
isardcheck_domain_dns_status{` + l + `,resolver="1.1.1.1:53",status="ok"} 1
isardcheck_domain_dns_status{` + l + `,resolver="8.8.8.8:53",status="timeout"} 1
# HELP isardcheck_domain_dns_consistent 1 if all the resolvers that answered gave the same addresses.
# TYPE isardcheck_domain_dns_consistent gauge
isardcheck_domain_dns_consistent{` + l + `} 1
# HELP isardcheck_domain_tls_status Outcome of the TLS handshake against the name, as the status label (ok, connect_error, handshake_error, expired, name_mismatch, untrusted, invalid).
# TYPE isardcheck_domain_tls_status gauge
isardcheck_domain_tls_status{` + l + `,status="ok"} 1
# HELP isardcheck_domain_tls_expiry_timestamp_seconds Expiration of the certificate the name presents.
# TYPE isardcheck_domain_tls_expiry_timestamp_seconds gauge
isardcheck_domain_tls_expiry_timestamp_seconds{` + l + `} 1800000000
# HELP isardcheck_domain_tcp_up 1 if the port of the name accepts connections.
# TYPE isardcheck_domain_tcp_up gauge
isardcheck_domain_tcp_up{` + l + `,port="22"} 0
# HELP isardcheck_domain_registration_lookup_ok 1 if the last RDAP or WHOIS lookup of the registered domain worked.
# TYPE isardcheck_domain_registration_lookup_ok gauge
isardcheck_domain_registration_lookup_ok{domain="example.com"} 1
isardcheck_domain_registration_lookup_ok{domain="example.es"} 0
# HELP isardcheck_domain_registration_registered 1 if the registry knows the domain.
# TYPE isardcheck_domain_registration_registered gauge
isardcheck_domain_registration_registered{domain="example.com"} 1
# HELP isardcheck_domain_registration_hold 1 if the registry has taken the domain out of the DNS or is deleting it (client or server hold, redemption, pending delete).
# TYPE isardcheck_domain_registration_hold gauge
isardcheck_domain_registration_hold{domain="example.com"} 0
# HELP isardcheck_domain_registration_expiry_timestamp_seconds Expiration of the registration of the domain.
# TYPE isardcheck_domain_registration_expiry_timestamp_seconds gauge
isardcheck_domain_registration_expiry_timestamp_seconds{domain="example.com"} 1900000000
# HELP isardcheck_domain_registration_checked_timestamp_seconds Time of the last successful lookup of the registration.
# TYPE isardcheck_domain_registration_checked_timestamp_seconds gauge
isardcheck_domain_registration_checked_timestamp_seconds{domain="example.com",source="rdap"} 1795694400
# HELP isardcheck_domain_last_run_timestamp_seconds End of the last run of the domain probes.
# TYPE isardcheck_domain_last_run_timestamp_seconds gauge
isardcheck_domain_last_run_timestamp_seconds 1795694400
`

	assert.Equal(t, expected, buf.String())
}

func TestRegisteredDomain(t *testing.T) {
	cases := map[string]string{
		"desk.client.example.com":  "example.com",
		"Bastion.Example.club.":    "example.club",
		"vdi.escola.example.cat":   "example.cat",
		"portal.uni.example.co.uk": "example.co.uk",
		"management.example.club":  "example.club",
	}

	for name, expected := range cases {
		d, err := RegisteredDomain(name)
		require.NoError(t, err, name)
		assert.Equal(t, expected, d, name)
	}

	_, err := RegisteredDomain("")
	assert.Error(t, err)
}

func TestRunZoneNotPublished(t *testing.T) {
	log := zerolog.Nop()

	p := &Prober{
		Resolvers:   []string{"1.1.1.1:53", "8.8.8.8:53"},
		Timeout:     time.Second,
		Concurrency: 4,
		DNSExchange: func(_ context.Context, msg *dns.Msg, _ string) (*dns.Msg, error) {
			if msg.Question[0].Name == "desk.example.club." {
				return fakeDNS(dns.RcodeNameError)(context.Background(), msg, "")
			}
			return fakeDNS(dns.RcodeSuccess, "203.0.113.10")(context.Background(), msg, "")
		},
		Dial: func(ctx context.Context, network, addr string) (net.Conn, error) {
			return nil, &net.OpError{Op: "dial", Err: assert.AnError}
		},
		Registry: &Registry{},
		Now:      time.Now,
	}

	cache, err := LoadCache("")
	require.NoError(t, err)
	// Fresh registration data, so the run does not go to the registries
	cache.Set(Registration{Domain: "example.club", Source: "rdap", LookupOK: true, Registered: true, Hold: true, Expiry: time.Date(2026, 9, 22, 8, 36, 50, 0, time.UTC), CheckedAt: time.Now(), AttemptedAt: time.Now()})
	cache.Set(Registration{Domain: "example.com", Source: "rdap", LookupOK: true, Registered: true, Expiry: time.Date(2027, 5, 1, 0, 0, 0, 0, time.UTC), CheckedAt: time.Now(), AttemptedAt: time.Now()})

	res := p.Run(context.Background(), &log, Config{Targets: []Target{
		{Install: "acme", Name: "desk.example.club", Kind: KindBastionCustom, TLSPort: -1},
		{Install: "acme", Name: "portal.example.com", TLSPort: -1},
	}}, cache)

	require.Len(t, res.Targets, 2)
	for _, d := range res.Targets[0].DNS {
		assert.Equal(t, DNSNXDomain, d.Status)
	}
	assert.Nil(t, res.Targets[0].TLS)
	assert.Equal(t, KindPortal, res.Targets[1].Target.Kind)
	assert.Equal(t, DNSOk, res.Targets[1].DNS[0].Status)

	require.Len(t, res.Registrations, 2)
	assert.Equal(t, "example.club", res.Registrations[0].Domain)
	assert.True(t, res.Registrations[0].Hold)
	assert.Equal(t, "example.com", res.Registrations[1].Domain)
	assert.False(t, res.Registrations[1].Hold)
}

func TestRunWritesFiles(t *testing.T) {
	dir := t.TempDir()
	log := zerolog.Nop()

	_, err := Run(context.Background(), &log, Config{
		MetricsFile: filepath.Join(dir, "domains.prom"),
		CacheFile:   filepath.Join(dir, "cache.json"),
	})
	require.NoError(t, err)

	b, err := os.ReadFile(filepath.Join(dir, "domains.prom"))
	require.NoError(t, err)
	assert.Contains(t, string(b), "isardcheck_domain_last_run_timestamp_seconds ")

	_, err = os.Stat(filepath.Join(dir, "cache.json"))
	assert.NoError(t, err)
}
