package domains

import (
	"bufio"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net"
	"net/http"
	"os"
	"path/filepath"
	"regexp"
	"strings"
	"sync"
	"syscall"
	"time"
)

const (
	defaultRDAPBootstrapURL = "https://data.iana.org/rdap/dns.json"
	defaultWhoisIANA        = "whois.iana.org:43"
	maxResponseSize         = 1 << 20
)

type Registration struct {
	Domain      string    `json:"domain"`
	Source      string    `json:"source,omitempty"`
	LookupOK    bool      `json:"lookup_ok"`
	Registered  bool      `json:"registered"`
	Expiry      time.Time `json:"expiry,omitempty"`
	Hold        bool      `json:"hold"`
	Statuses    []string  `json:"statuses,omitempty"`
	Err         string    `json:"err,omitempty"`
	CheckedAt   time.Time `json:"checked_at,omitempty"`
	AttemptedAt time.Time `json:"attempted_at,omitempty"`
}

type Registry struct {
	HTTP         *http.Client
	BootstrapURL string
	WhoisIANA    string
	Dial         func(ctx context.Context, network, addr string) (net.Conn, error)
	LookupIP     func(ctx context.Context, host string) ([]net.IP, error)
	Timeout      time.Duration

	bootstrapMux sync.Mutex
	bootstrap    map[string]string
}

func NewRegistry(timeout time.Duration) *Registry {
	d := &net.Dialer{Timeout: timeout, Control: publicOnlyControl}

	return &Registry{
		HTTP: &http.Client{
			Timeout:   timeout,
			Transport: &http.Transport{DialContext: d.DialContext, TLSHandshakeTimeout: timeout},
			CheckRedirect: func(req *http.Request, via []*http.Request) error {
				if req.URL.Scheme != "https" || len(via) > 3 {
					return fmt.Errorf("refused rdap redirect to %s", req.URL.Redacted())
				}
				return nil
			},
		},
		BootstrapURL: defaultRDAPBootstrapURL,
		WhoisIANA:    defaultWhoisIANA,
		Dial:         d.DialContext,
		LookupIP: func(ctx context.Context, host string) ([]net.IP, error) {
			return net.DefaultResolver.LookupIP(ctx, "ip", host)
		},
		Timeout: timeout,
	}
}

func (r *Registry) Lookup(ctx context.Context, domain string) Registration {
	domain = strings.ToLower(strings.TrimSuffix(domain, "."))

	reg, rdapErr := r.lookupRDAP(ctx, domain)
	if rdapErr == nil {
		return reg
	}

	reg, whoisErr := r.lookupWhois(ctx, domain)
	if whoisErr == nil {
		return reg
	}

	return Registration{
		Domain: domain,
		Err:    fmt.Sprintf("rdap: %s; whois: %s", rdapErr, whoisErr),
	}
}

var errNoRDAP = errors.New("the tld has no rdap service")

func tld(domain string) string {
	return domain[strings.LastIndex(domain, ".")+1:]
}

func (r *Registry) rdapBase(ctx context.Context, domain string) (string, error) {
	r.bootstrapMux.Lock()
	defer r.bootstrapMux.Unlock()

	if r.bootstrap == nil {
		var b struct {
			Services [][][]string `json:"services"`
		}
		if err := r.getJSON(ctx, r.BootstrapURL, &b); err != nil {
			return "", fmt.Errorf("rdap bootstrap: %w", err)
		}

		r.bootstrap = map[string]string{}
		for _, svc := range b.Services {
			if len(svc) != 2 {
				continue
			}

			var base string
			for _, u := range svc[1] {
				if strings.HasPrefix(u, "https://") {
					base = u
					break
				}
			}
			if base == "" {
				continue
			}

			for _, t := range svc[0] {
				r.bootstrap[strings.ToLower(t)] = base
			}
		}
	}

	base, ok := r.bootstrap[tld(domain)]
	if !ok {
		return "", errNoRDAP
	}

	return base, nil
}

type rdapDomain struct {
	Status []string `json:"status"`
	Events []struct {
		Action string    `json:"eventAction"`
		Date   time.Time `json:"eventDate"`
	} `json:"events"`
}

func (r *Registry) lookupRDAP(ctx context.Context, domain string) (Registration, error) {
	base, err := r.rdapBase(ctx, domain)
	if err != nil {
		return Registration{}, err
	}

	u := strings.TrimSuffix(base, "/") + "/domain/" + domain

	var d rdapDomain
	err = r.getJSON(ctx, u, &d)
	if errors.Is(err, errNotFound) {
		return Registration{Domain: domain, Source: "rdap", LookupOK: true}, nil
	}
	if err != nil {
		return Registration{}, err
	}

	reg := Registration{
		Domain:     domain,
		Source:     "rdap",
		LookupOK:   true,
		Registered: true,
		Statuses:   d.Status,
		Hold:       isHold(d.Status),
	}

	for _, e := range d.Events {
		if e.Action == "expiration" {
			reg.Expiry = e.Date.UTC()
		}
	}

	if reg.Expiry.IsZero() {
		return Registration{}, errors.New("rdap: the answer has no expiration date")
	}

	return reg, nil
}

var errNotFound = errors.New("not found")

func (r *Registry) getJSON(ctx context.Context, u string, v any) error {
	req, err := http.NewRequestWithContext(ctx, http.MethodGet, u, nil)
	if err != nil {
		return err
	}
	req.Header.Set("Accept", "application/rdap+json, application/json")

	rsp, err := r.HTTP.Do(req)
	if err != nil {
		return err
	}
	defer rsp.Body.Close()

	if rsp.StatusCode == http.StatusNotFound {
		return errNotFound
	}
	if rsp.StatusCode != http.StatusOK {
		return fmt.Errorf("unexpected http status %d from %s", rsp.StatusCode, u)
	}

	return json.NewDecoder(io.LimitReader(rsp.Body, maxResponseSize)).Decode(v)
}

func isHold(statuses []string) bool {
	for _, s := range statuses {
		// RDAP uses "client hold", WHOIS uses "clientHold"
		norm := strings.ToLower(strings.NewReplacer(" ", "", "_", "").Replace(s))
		switch norm {
		case "clienthold", "serverhold", "redemptionperiod", "pendingdelete":
			return true
		}
	}

	return false
}

func (r *Registry) whois(ctx context.Context, server, query string) (string, error) {
	ctx, cancel := context.WithTimeout(ctx, r.Timeout)
	defer cancel()

	conn, err := r.Dial(ctx, "tcp", server)
	if err != nil {
		return "", err
	}
	defer conn.Close()

	if deadline, ok := ctx.Deadline(); ok {
		_ = conn.SetDeadline(deadline)
	}

	if _, err := io.WriteString(conn, query+"\r\n"); err != nil {
		return "", err
	}

	b, err := io.ReadAll(io.LimitReader(conn, maxResponseSize))
	if err != nil && len(b) == 0 {
		return "", err
	}

	return strings.ReplaceAll(string(b), "\r", ""), nil
}

var (
	whoisReferRe    = regexp.MustCompile(`(?im)^[ \t]*(?:whois|refer):[ \t]*(\S+)[ \t]*$`)
	whoisExpiryRe   = regexp.MustCompile(`(?im)^[ \t]*(?:registry expiry date|registrar registration expiration date|expiration date|expiry date|expire date|expires on|expires|expiration time|paid-till|expire)[ \t]*:[ \t]*(.+?)[ \t]*$`)
	whoisStatusRe   = regexp.MustCompile(`(?im)^[ \t]*(?:domain )?status[ \t]*:[ \t]*([A-Za-z ]+?)(?:[ \t]+https?://\S*)?[ \t]*$`)
	whoisNotFoundRe = regexp.MustCompile(`(?im)^[ \t]*(?:no match|not found|no data found|no entries found|domain not found|status:[ \t]*(?:free|available))`)
)

var whoisDateLayouts = []string{
	time.RFC3339,
	"2006-01-02T15:04:05",
	"2006-01-02T15:04:05-0700",
	"2006-01-02 15:04:05 MST",
	"2006-01-02 15:04:05",
	"2006-01-02",
	"2006.01.02",
	"2006/01/02",
	"02-Jan-2006",
	"02.01.2006",
}

func parseWhoisDate(s string) (time.Time, error) {
	s = strings.TrimSpace(s)
	for _, l := range whoisDateLayouts {
		if t, err := time.Parse(l, s); err == nil {
			return t.UTC(), nil
		}
	}

	return time.Time{}, fmt.Errorf("unknown date format %q", s)
}

func (r *Registry) lookupWhois(ctx context.Context, domain string) (Registration, error) {
	iana, err := r.whois(ctx, r.WhoisIANA, tld(domain))
	if err != nil {
		return Registration{}, fmt.Errorf("iana: %w", err)
	}

	m := whoisReferRe.FindStringSubmatch(iana)
	if m == nil {
		return Registration{}, errors.New("iana: no whois server for the tld")
	}

	addr, err := r.whoisReferral(ctx, m[1])
	if err != nil {
		return Registration{}, fmt.Errorf("iana: %w", err)
	}

	out, err := r.whois(ctx, addr, domain)
	if err != nil {
		return Registration{}, fmt.Errorf("%s: %w", m[1], err)
	}

	return parseWhois(domain, out)
}

var (
	errBadReferral = errors.New("refused whois referral")
	hostnameRe     = regexp.MustCompile(`^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?(\.[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?)+$`)
	cgnat          = &net.IPNet{IP: net.IPv4(100, 64, 0, 0), Mask: net.CIDRMask(10, 32)}
)

// whoisReferral only lets the referral answer reach a public host on port 43
func (r *Registry) whoisReferral(ctx context.Context, host string) (string, error) {
	host = strings.ToLower(strings.TrimSuffix(host, "."))
	if !hostnameRe.MatchString(host) || net.ParseIP(host) != nil {
		return "", fmt.Errorf("%w: %q is not a plain host name", errBadReferral, host)
	}

	ips, err := r.LookupIP(ctx, host)
	if err != nil {
		return "", fmt.Errorf("resolve %s: %w", host, err)
	}
	if len(ips) == 0 {
		return "", fmt.Errorf("resolve %s: no address", host)
	}

	for _, ip := range ips {
		if !isPublicIP(ip) {
			return "", fmt.Errorf("%w: %s resolves to %s", errBadReferral, host, ip)
		}
	}

	return net.JoinHostPort(ips[0].String(), "43"), nil
}

// publicOnlyControl checks the address actually dialed, so redirects and dns rebinding are covered too
func publicOnlyControl(_, address string, _ syscall.RawConn) error {
	host, _, err := net.SplitHostPort(address)
	if err != nil {
		return err
	}

	ip := net.ParseIP(host)
	if ip == nil || !isPublicIP(ip) {
		return fmt.Errorf("refused connection to non public address %s", address)
	}

	return nil
}

func isPublicIP(ip net.IP) bool {
	return !(ip.IsLoopback() || ip.IsPrivate() || ip.IsLinkLocalUnicast() || ip.IsLinkLocalMulticast() ||
		ip.IsInterfaceLocalMulticast() || ip.IsMulticast() || ip.IsUnspecified() || cgnat.Contains(ip))
}

func parseWhois(domain, out string) (Registration, error) {
	reg := Registration{Domain: domain, Source: "whois"}
	out = strings.ReplaceAll(out, "\r", "")

	if whoisNotFoundRe.MatchString(out) {
		reg.LookupOK = true
		return reg, nil
	}

	m := whoisExpiryRe.FindStringSubmatch(out)
	if m == nil {
		return Registration{}, errors.New("whois: the answer has no expiration date")
	}

	expiry, err := parseWhoisDate(m[1])
	if err != nil {
		return Registration{}, fmt.Errorf("whois: %w", err)
	}

	sc := bufio.NewScanner(strings.NewReader(out))
	for sc.Scan() {
		if s := whoisStatusRe.FindStringSubmatch(sc.Text()); s != nil {
			reg.Statuses = append(reg.Statuses, strings.TrimSpace(s[1]))
		}
	}

	reg.LookupOK = true
	reg.Registered = true
	reg.Expiry = expiry
	reg.Hold = isHold(reg.Statuses)

	return reg, nil
}

type Cache struct {
	mux  sync.Mutex
	path string
	regs map[string]Registration
}

func LoadCache(path string) (*Cache, error) {
	c := &Cache{path: path, regs: map[string]Registration{}}
	if path == "" {
		return c, nil
	}

	b, err := os.ReadFile(path)
	if err != nil {
		if errors.Is(err, os.ErrNotExist) {
			return c, nil
		}

		return c, err
	}

	if err := json.Unmarshal(b, &c.regs); err != nil {
		return &Cache{path: path, regs: map[string]Registration{}}, fmt.Errorf("unmarshal cache: %w", err)
	}

	return c, nil
}

func (c *Cache) Get(domain string) (Registration, bool) {
	c.mux.Lock()
	defer c.mux.Unlock()

	r, ok := c.regs[domain]
	return r, ok
}

func (c *Cache) Set(r Registration) {
	c.mux.Lock()
	defer c.mux.Unlock()

	c.regs[r.Domain] = r
}

func (c *Cache) Save() error {
	if c.path == "" {
		return nil
	}

	c.mux.Lock()
	b, err := json.MarshalIndent(c.regs, "", "  ")
	c.mux.Unlock()
	if err != nil {
		return err
	}

	return writeFileAtomic(c.path, b)
}

func writeFileAtomic(path string, b []byte) error {
	tmp, err := os.CreateTemp(filepath.Dir(path), "."+filepath.Base(path)+".*")
	if err != nil {
		return err
	}
	defer os.Remove(tmp.Name())

	if _, err := tmp.Write(b); err != nil {
		tmp.Close()
		return err
	}
	if err := tmp.Chmod(0o644); err != nil {
		tmp.Close()
		return err
	}
	if err := tmp.Close(); err != nil {
		return err
	}

	return os.Rename(tmp.Name(), path)
}
