package domains

import (
	"context"
	"net"
	"testing"
	"time"

	"github.com/miekg/dns"
	"github.com/stretchr/testify/assert"
)

type timeoutErr struct{}

func (timeoutErr) Error() string   { return "i/o timeout" }
func (timeoutErr) Timeout() bool   { return true }
func (timeoutErr) Temporary() bool { return true }

func fakeDNS(rcode int, ips ...string) dnsExchanger {
	return func(_ context.Context, msg *dns.Msg, _ string) (*dns.Msg, error) {
		rsp := new(dns.Msg)
		rsp.SetRcode(msg, rcode)
		for _, ip := range ips {
			rsp.Answer = append(rsp.Answer, &dns.A{
				Hdr: dns.RR_Header{Name: msg.Question[0].Name, Rrtype: dns.TypeA, Class: dns.ClassINET, Ttl: 60},
				A:   net.ParseIP(ip),
			})
		}

		return rsp, nil
	}
}

func TestProbeDNS(t *testing.T) {
	cases := map[string]struct {
		Exchange dnsExchanger
		Expected []string
		Status   DNSStatus
		IPs      []string
	}{
		"should be ok when the name resolves": {
			Exchange: fakeDNS(dns.RcodeSuccess, "203.0.113.10", "203.0.113.10"),
			Status:   DNSOk,
			IPs:      []string{"203.0.113.10"},
		},
		"should be ok when the name resolves to the expected address": {
			Exchange: fakeDNS(dns.RcodeSuccess, "203.0.113.10"),
			Expected: []string{"203.0.113.10", "203.0.113.11"},
			Status:   DNSOk,
			IPs:      []string{"203.0.113.10"},
		},
		"should report a mismatch when the name resolves somewhere else": {
			Exchange: fakeDNS(dns.RcodeSuccess, "198.51.100.1"),
			Expected: []string{"203.0.113.10"},
			Status:   DNSMismatch,
			IPs:      []string{"198.51.100.1"},
		},
		"should report nxdomain when the zone is not published": {
			Exchange: fakeDNS(dns.RcodeNameError),
			Status:   DNSNXDomain,
		},
		"should report servfail when the resolver cannot reach the zone": {
			Exchange: fakeDNS(dns.RcodeServerFailure),
			Status:   DNSServFail,
		},
		"should report refused": {
			Exchange: fakeDNS(dns.RcodeRefused),
			Status:   DNSRefused,
		},
		"should report noanswer when the name has no A record": {
			Exchange: fakeDNS(dns.RcodeSuccess),
			Status:   DNSNoAnswer,
		},
		"should report a timeout": {
			Exchange: func(context.Context, *dns.Msg, string) (*dns.Msg, error) { return nil, timeoutErr{} },
			Status:   DNSTimeout,
		},
		"should report other errors": {
			Exchange: func(context.Context, *dns.Msg, string) (*dns.Msg, error) { return nil, assert.AnError },
			Status:   DNSError,
		},
	}

	for name, tc := range cases {
		t.Run(name, func(t *testing.T) {
			p := &Prober{DNSExchange: tc.Exchange, Timeout: time.Second}

			r := p.probeDNS(context.Background(), "1.1.1.1:53", "bastion.example.com", tc.Expected)

			assert.Equal(t, "1.1.1.1:53", r.Resolver)
			assert.Equal(t, tc.Status, r.Status)
			assert.Equal(t, tc.IPs, r.IPs)
		})
	}
}

func TestProbeDNSAgainstARealServer(t *testing.T) {
	pc, err := net.ListenPacket("udp", "127.0.0.1:0")
	if err != nil {
		t.Skip("cannot listen on udp:", err)
	}

	mux := dns.NewServeMux()
	mux.HandleFunc("example.com.", func(w dns.ResponseWriter, r *dns.Msg) {
		m := new(dns.Msg)
		switch r.Question[0].Name {
		case "ok.example.com.":
			m.SetReply(r)
			m.Answer = append(m.Answer, &dns.A{
				Hdr: dns.RR_Header{Name: r.Question[0].Name, Rrtype: dns.TypeA, Class: dns.ClassINET, Ttl: 60},
				A:   net.ParseIP("203.0.113.10"),
			})
		default:
			m.SetRcode(r, dns.RcodeNameError)
		}
		_ = w.WriteMsg(m)
	})

	srv := &dns.Server{PacketConn: pc, Handler: mux}
	go srv.ActivateAndServe() //nolint:errcheck
	defer srv.Shutdown()      //nolint:errcheck

	p := &Prober{DNSExchange: newDNSExchanger(2 * time.Second), Timeout: 2 * time.Second}

	ok := p.probeDNS(context.Background(), pc.LocalAddr().String(), "ok.example.com", nil)
	assert.Equal(t, DNSOk, ok.Status)
	assert.Equal(t, []string{"203.0.113.10"}, ok.IPs)

	nx := p.probeDNS(context.Background(), pc.LocalAddr().String(), "gone.example.com", nil)
	assert.Equal(t, DNSNXDomain, nx.Status)
}

func TestConsistent(t *testing.T) {
	assert.True(t, consistent([]DNSResult{
		{Status: DNSOk, IPs: []string{"203.0.113.10"}},
		{Status: DNSTimeout},
		{Status: DNSOk, IPs: []string{"203.0.113.10"}},
	}))

	assert.False(t, consistent([]DNSResult{
		{Status: DNSOk, IPs: []string{"203.0.113.10"}},
		{Status: DNSMismatch, IPs: []string{"198.51.100.1"}},
	}))

	assert.True(t, consistent([]DNSResult{{Status: DNSNXDomain}, {Status: DNSNXDomain}}))
}
