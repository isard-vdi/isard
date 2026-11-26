package domains

import (
	"context"
	"errors"
	"net"
	"slices"
	"sort"
	"time"

	"github.com/miekg/dns"
)

type DNSStatus string

const (
	DNSOk       DNSStatus = "ok"
	DNSMismatch DNSStatus = "mismatch"
	DNSNoAnswer DNSStatus = "noanswer"
	DNSNXDomain DNSStatus = "nxdomain"
	DNSServFail DNSStatus = "servfail"
	DNSRefused  DNSStatus = "refused"
	DNSTimeout  DNSStatus = "timeout"
	DNSError    DNSStatus = "error"
)

type DNSResult struct {
	Resolver string
	Status   DNSStatus
	IPs      []string
}

type dnsExchanger func(ctx context.Context, msg *dns.Msg, server string) (*dns.Msg, error)

func newDNSExchanger(timeout time.Duration) dnsExchanger {
	c := &dns.Client{Net: "udp", Timeout: timeout}
	tcp := &dns.Client{Net: "tcp", Timeout: timeout}

	return func(ctx context.Context, msg *dns.Msg, server string) (*dns.Msg, error) {
		rsp, _, err := c.ExchangeContext(ctx, msg, server)
		if err == nil && rsp.Truncated {
			rsp, _, err = tcp.ExchangeContext(ctx, msg, server)
		}

		return rsp, err
	}
}

func (p *Prober) probeDNS(ctx context.Context, resolver, name string, expected []string) DNSResult {
	r := DNSResult{Resolver: resolver}

	msg := new(dns.Msg)
	msg.SetQuestion(dns.Fqdn(name), dns.TypeA)
	msg.RecursionDesired = true

	rsp, err := p.DNSExchange(ctx, msg, resolver)
	if err != nil {
		var netErr net.Error
		if (errors.As(err, &netErr) && netErr.Timeout()) || errors.Is(err, context.DeadlineExceeded) {
			r.Status = DNSTimeout
		} else {
			r.Status = DNSError
		}

		return r
	}

	switch rsp.Rcode {
	case dns.RcodeSuccess:
	case dns.RcodeNameError:
		r.Status = DNSNXDomain
		return r
	case dns.RcodeServerFailure:
		r.Status = DNSServFail
		return r
	case dns.RcodeRefused:
		r.Status = DNSRefused
		return r
	default:
		r.Status = DNSError
		return r
	}

	for _, rr := range rsp.Answer {
		if a, ok := rr.(*dns.A); ok {
			r.IPs = append(r.IPs, a.A.String())
		}
	}
	sort.Strings(r.IPs)
	r.IPs = slices.Compact(r.IPs)

	if len(r.IPs) == 0 {
		r.Status = DNSNoAnswer
		return r
	}

	if len(expected) != 0 {
		for _, ip := range r.IPs {
			if !slices.Contains(expected, ip) {
				r.Status = DNSMismatch
				return r
			}
		}
	}

	r.Status = DNSOk

	return r
}

func consistent(results []DNSResult) bool {
	var ref []string
	for _, r := range results {
		if r.Status != DNSOk && r.Status != DNSMismatch {
			continue
		}

		if ref == nil {
			ref = r.IPs
			continue
		}

		if !slices.Equal(ref, r.IPs) {
			return false
		}
	}

	return true
}
