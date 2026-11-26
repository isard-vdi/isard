package domains

import (
	"bufio"
	"context"
	"fmt"
	"net"
	"net/http"
	"net/http/httptest"
	"path/filepath"
	"strings"
	"sync/atomic"
	"testing"
	"time"

	"github.com/rs/zerolog"
	"github.com/stretchr/testify/assert"
	"github.com/stretchr/testify/require"
)

// An answer of the .club registry while the domain was on hold, trimmed
const whoisClubHold = "Domain Name: example.club\r\n" +
	"Registry Domain ID: D0000000-CLUB\r\n" +
	"Updated Date: 2026-09-22T06:39:22Z\r\n" +
	"Creation Date: 2020-09-22T08:36:50Z\r\n" +
	"Registry Expiry Date: 2026-09-22T08:36:50Z\r\n" +
	"Registrar: Example Registrar\r\n" +
	"Domain Status: clientHold https://icann.org/epp#clientHold\r\n" +
	"Domain Status: clientTransferProhibited https://icann.org/epp#clientTransferProhibited\r\n" +
	"Registrar Registration Expiration Date:\r\n" +
	"Name Server: ns1.example.net\r\n"

const whoisIT = "Domain:             example.it\n" +
	"Status:             ok\n" +
	"Created:            2015-03-02 10:00:00\n" +
	"Expire Date:        2027-03-02\n"

const rdapBootstrap = `{"services":[
	[["com","net"],["%[1]s/com/"]],
	[["club"],["%[1]s/club/"]]
]}`

func rdapDomainJSON(expiry string, statuses ...string) string {
	return fmt.Sprintf(`{"objectClassName":"domain","ldhName":"x","status":[%s],"events":[
		{"eventAction":"registration","eventDate":"2020-09-22T08:36:50Z"},
		{"eventAction":"expiration","eventDate":%q}
	]}`, `"`+strings.Join(statuses, `","`)+`"`, expiry)
}

type fakeWhois struct {
	addr    string
	answers map[string]string
	queries atomic.Int32
}

func newFakeWhois(t *testing.T, answers map[string]string) *fakeWhois {
	t.Helper()

	l, err := net.Listen("tcp", "127.0.0.1:0")
	require.NoError(t, err)
	t.Cleanup(func() { l.Close() })

	f := &fakeWhois{addr: l.Addr().String(), answers: answers}
	go func() {
		for {
			conn, err := l.Accept()
			if err != nil {
				return
			}

			go func(conn net.Conn) {
				defer conn.Close()

				q, _ := bufio.NewReader(conn).ReadString('\n')
				f.queries.Add(1)
				fmt.Fprint(conn, f.answers[strings.TrimSpace(q)])
			}(conn)
		}
	}()

	return f
}

func newTestRegistry(t *testing.T, rdap http.Handler, whois *fakeWhois) *Registry {
	t.Helper()

	srv := httptest.NewTLSServer(rdap)
	t.Cleanup(srv.Close)

	r := NewRegistry(2 * time.Second)
	r.HTTP = srv.Client()
	r.BootstrapURL = srv.URL + "/bootstrap"
	r.WhoisIANA = "whois.iana.org:43"
	r.Dial = func(ctx context.Context, network, _ string) (net.Conn, error) {
		if whois == nil {
			return nil, assert.AnError
		}

		var d net.Dialer
		return d.DialContext(ctx, network, whois.addr)
	}
	r.LookupIP = func(context.Context, string) ([]net.IP, error) {
		return []net.IP{net.ParseIP("203.0.113.5")}, nil
	}

	// The bootstrap points to this same server
	rdap.(*http.ServeMux).HandleFunc("/bootstrap", func(w http.ResponseWriter, _ *http.Request) {
		fmt.Fprintf(w, rdapBootstrap, srv.URL)
	})

	return r
}

func TestRegistryLookupRDAP(t *testing.T) {
	mux := http.NewServeMux()
	mux.HandleFunc("/com/domain/example.com", func(w http.ResponseWriter, _ *http.Request) {
		fmt.Fprint(w, rdapDomainJSON("2027-05-01T00:00:00Z", "client transfer prohibited"))
	})
	mux.HandleFunc("/club/domain/example.club", func(w http.ResponseWriter, _ *http.Request) {
		fmt.Fprint(w, rdapDomainJSON("2026-09-22T08:36:50Z", "client hold", "client transfer prohibited"))
	})
	mux.HandleFunc("/com/domain/gone.com", http.NotFound)

	r := newTestRegistry(t, mux, nil)

	ok := r.Lookup(context.Background(), "example.com")
	assert.True(t, ok.LookupOK, ok.Err)
	assert.True(t, ok.Registered)
	assert.False(t, ok.Hold)
	assert.Equal(t, "rdap", ok.Source)
	assert.Equal(t, time.Date(2027, 5, 1, 0, 0, 0, 0, time.UTC), ok.Expiry)

	hold := r.Lookup(context.Background(), "example.club")
	assert.True(t, hold.LookupOK, hold.Err)
	assert.True(t, hold.Hold)
	assert.Equal(t, time.Date(2026, 9, 22, 8, 36, 50, 0, time.UTC), hold.Expiry)

	gone := r.Lookup(context.Background(), "gone.com")
	assert.True(t, gone.LookupOK, gone.Err)
	assert.False(t, gone.Registered)
}

func TestRegistryLookupFallsBackToWhois(t *testing.T) {
	whois := newFakeWhois(t, map[string]string{
		"it":         "refer:        whois.nic.it\n\ndomain:       IT\n",
		"example.it": whoisIT,
		"cat":        "% IANA WHOIS server\r\nwhois:        whois.nic.cat\r\n",
		"gone.cat":   "No match for \"gone.cat\".\r\n",
	})

	r := newTestRegistry(t, http.NewServeMux(), whois)

	it := r.Lookup(context.Background(), "example.it")
	assert.True(t, it.LookupOK, it.Err)
	assert.True(t, it.Registered)
	assert.Equal(t, "whois", it.Source)
	assert.Equal(t, time.Date(2027, 3, 2, 0, 0, 0, 0, time.UTC), it.Expiry)

	gone := r.Lookup(context.Background(), "gone.cat")
	assert.True(t, gone.LookupOK, gone.Err)
	assert.False(t, gone.Registered)
}

func TestRegistryLookupFails(t *testing.T) {
	// No RDAP for .es and the registry whois does not answer to us
	whois := newFakeWhois(t, map[string]string{
		"es":         "whois:        whois.nic.es\n",
		"example.es": "",
	})

	r := newTestRegistry(t, http.NewServeMux(), whois)

	reg := r.Lookup(context.Background(), "example.es")
	assert.False(t, reg.LookupOK)
	assert.Contains(t, reg.Err, "rdap")
	assert.Contains(t, reg.Err, "whois")
}

func TestParseWhois(t *testing.T) {
	reg, err := parseWhois("example.club", whoisClubHold)
	require.NoError(t, err)

	assert.True(t, reg.Registered)
	assert.True(t, reg.Hold)
	assert.Equal(t, []string{"clientHold", "clientTransferProhibited"}, reg.Statuses)
	assert.Equal(t, time.Date(2026, 9, 22, 8, 36, 50, 0, time.UTC), reg.Expiry)

	_, err = parseWhois("example.com", "Domain Name: example.com\n")
	assert.Error(t, err)
}

func TestIsHold(t *testing.T) {
	assert.True(t, isHold([]string{"active", "client hold"}))
	assert.True(t, isHold([]string{"serverHold"}))
	assert.True(t, isHold([]string{"redemption period"}))
	assert.True(t, isHold([]string{"pendingDelete"}))
	assert.False(t, isHold([]string{"active", "client transfer prohibited"}))
	assert.False(t, isHold(nil))
}

func TestRegistrationCache(t *testing.T) {
	var calls atomic.Int32
	expiry := "2027-05-01T00:00:00Z"
	fail := atomic.Bool{}

	mux := http.NewServeMux()
	mux.HandleFunc("/com/domain/example.com", func(w http.ResponseWriter, _ *http.Request) {
		calls.Add(1)
		if fail.Load() {
			w.WriteHeader(http.StatusServiceUnavailable)
			return
		}
		fmt.Fprint(w, rdapDomainJSON(expiry))
	})

	now := time.Date(2026, 11, 26, 12, 0, 0, 0, time.UTC)
	p := &Prober{Registry: newTestRegistry(t, mux, nil), Now: func() time.Time { return now }}
	log := zerolog.Nop()

	path := filepath.Join(t.TempDir(), "cache.json")
	cache, err := LoadCache(path)
	require.NoError(t, err)

	reg := p.registration(context.Background(), &log, cache, "example.com", 12*time.Hour)
	assert.True(t, reg.LookupOK)
	assert.Equal(t, int32(1), calls.Load())
	require.NoError(t, cache.Save())

	// within the interval, also after a restart
	cache, err = LoadCache(path)
	require.NoError(t, err)
	now = now.Add(time.Hour)
	reg = p.registration(context.Background(), &log, cache, "example.com", 12*time.Hour)
	assert.True(t, reg.LookupOK)
	assert.Equal(t, int32(1), calls.Load())

	// The registry fails: the last known expiry is kept
	fail.Store(true)
	now = now.Add(12 * time.Hour)
	reg = p.registration(context.Background(), &log, cache, "example.com", 12*time.Hour)
	assert.False(t, reg.LookupOK)
	assert.Equal(t, time.Date(2027, 5, 1, 0, 0, 0, 0, time.UTC), reg.Expiry)
	assert.Equal(t, time.Date(2026, 11, 26, 12, 0, 0, 0, time.UTC), reg.CheckedAt)
	assert.Equal(t, int32(2), calls.Load())

	// after a failure, only the retry interval
	now = now.Add(30 * time.Minute)
	p.registration(context.Background(), &log, cache, "example.com", 12*time.Hour)
	assert.Equal(t, int32(2), calls.Load())

	fail.Store(false)
	now = now.Add(31 * time.Minute)
	reg = p.registration(context.Background(), &log, cache, "example.com", 12*time.Hour)
	assert.True(t, reg.LookupOK)
	assert.Equal(t, int32(3), calls.Load())
}

func TestWhoisReferralIsRefused(t *testing.T) {
	cases := map[string]struct {
		Refer string
		IP    string
	}{
		"with a port":           {Refer: "whois.nic.example:8080", IP: "203.0.113.5"},
		"an ip literal":         {Refer: "203.0.113.5", IP: "203.0.113.5"},
		"a url":                 {Refer: "http://whois.nic.example/", IP: "203.0.113.5"},
		"resolving to private":  {Refer: "whois.nic.example", IP: "10.0.0.1"},
		"resolving to loopback": {Refer: "whois.nic.example", IP: "127.0.0.1"},
		"resolving to cgnat":    {Refer: "whois.nic.example", IP: "100.64.0.68"},
		"resolving link-local":  {Refer: "whois.nic.example", IP: "169.254.169.254"},
		"resolving to ula ipv6": {Refer: "whois.nic.example", IP: "fd00::1"},
	}

	for name, tc := range cases {
		t.Run(name, func(t *testing.T) {
			whois := newFakeWhois(t, map[string]string{
				"example":        "whois:        " + tc.Refer + "\n",
				"domain.example": whoisIT,
			})

			r := newTestRegistry(t, http.NewServeMux(), whois)
			r.LookupIP = func(context.Context, string) ([]net.IP, error) {
				return []net.IP{net.ParseIP(tc.IP)}, nil
			}

			reg := r.Lookup(context.Background(), "domain.example")
			assert.False(t, reg.LookupOK)
			assert.Equal(t, int32(1), whois.queries.Load(), "only iana is asked")
		})
	}
}

func TestWhoisReferralDialsPort43OfTheResolvedAddress(t *testing.T) {
	r := NewRegistry(time.Second)
	r.LookupIP = func(context.Context, string) ([]net.IP, error) {
		return []net.IP{net.ParseIP("203.0.113.5")}, nil
	}

	addr, err := r.whoisReferral(context.Background(), "Whois.NIC.example.")
	require.NoError(t, err)
	assert.Equal(t, "203.0.113.5:43", addr)
}

func TestPublicOnlyControl(t *testing.T) {
	for _, addr := range []string{"127.0.0.1:443", "10.0.0.1:443", "192.168.1.1:443", "100.64.0.68:443", "169.254.169.254:80", "[::1]:443", "[fd00::1]:443", "[fe80::1]:443"} {
		assert.Error(t, publicOnlyControl("tcp", addr, nil), addr)
	}

	assert.NoError(t, publicOnlyControl("tcp", "203.0.113.5:443", nil))
	assert.NoError(t, publicOnlyControl("tcp", "[2001:db8::1]:443", nil))
}

func TestRegistryHTTPRefusesNonPublicAddresses(t *testing.T) {
	srv := httptest.NewTLSServer(http.NotFoundHandler())
	defer srv.Close()

	r := NewRegistry(2 * time.Second)
	r.BootstrapURL = srv.URL + "/bootstrap"

	_, err := r.rdapBase(context.Background(), "example.com")
	require.Error(t, err)
	assert.Contains(t, err.Error(), "non public address")
}

func TestRDAPBootstrapIgnoresPlainHTTP(t *testing.T) {
	mux := http.NewServeMux()
	srv := httptest.NewTLSServer(mux)
	defer srv.Close()

	mux.HandleFunc("/bootstrap", func(w http.ResponseWriter, _ *http.Request) {
		fmt.Fprint(w, `{"services":[[["com"],["http://rdap.example.com/"]]]}`)
	})

	r := NewRegistry(2 * time.Second)
	r.HTTP = srv.Client()
	r.BootstrapURL = srv.URL + "/bootstrap"

	_, err := r.rdapBase(context.Background(), "example.com")
	assert.ErrorIs(t, err, errNoRDAP)
}

func TestRDAPRedirectsMustStayOnHTTPS(t *testing.T) {
	check := NewRegistry(time.Second).HTTP.CheckRedirect
	via := []*http.Request{httptest.NewRequest(http.MethodGet, "https://rdap.example.com/domain/example.com", nil)}

	assert.NoError(t, check(httptest.NewRequest(http.MethodGet, "https://rdap2.example.com/domain/example.com", nil), via))
	assert.Error(t, check(httptest.NewRequest(http.MethodGet, "http://rdap2.example.com/domain/example.com", nil), via))
	assert.Error(t, check(httptest.NewRequest(http.MethodGet, "https://rdap2.example.com/", nil), append(via, via[0], via[0], via[0])))
}
