package domains

import (
	"context"
	"crypto/tls"
	"crypto/x509"
	"errors"
	"net"
	"strconv"
	"time"
)

type TLSStatus string

const (
	TLSOk             TLSStatus = "ok"
	TLSConnectError   TLSStatus = "connect_error"
	TLSHandshakeError TLSStatus = "handshake_error"
	TLSExpired        TLSStatus = "expired"
	TLSNameMismatch   TLSStatus = "name_mismatch"
	TLSUntrusted      TLSStatus = "untrusted"
	TLSInvalid        TLSStatus = "invalid"
)

type TLSResult struct {
	Status   TLSStatus
	NotAfter time.Time
	Err      string
}

func (p *Prober) probeTLS(ctx context.Context, name string, port int) TLSResult {
	ctx, cancel := context.WithTimeout(ctx, p.Timeout)
	defer cancel()

	conn, err := p.Dial(ctx, "tcp", net.JoinHostPort(name, strconv.Itoa(port)))
	if err != nil {
		return TLSResult{Status: TLSConnectError, Err: err.Error()}
	}
	defer conn.Close()

	if deadline, ok := ctx.Deadline(); ok {
		_ = conn.SetDeadline(deadline)
	}

	// verified afterwards, so an invalid certificate still reports its expiry
	c := tls.Client(conn, &tls.Config{
		ServerName:         name,
		InsecureSkipVerify: true, //nolint:gosec // verified below with x509.Verify
		MinVersion:         tls.VersionTLS12,
	})
	if err := c.HandshakeContext(ctx); err != nil {
		return TLSResult{Status: TLSHandshakeError, Err: err.Error()}
	}

	certs := c.ConnectionState().PeerCertificates
	if len(certs) == 0 {
		return TLSResult{Status: TLSHandshakeError, Err: "no certificate presented"}
	}

	leaf := certs[0]
	r := TLSResult{NotAfter: leaf.NotAfter}

	intermediates := x509.NewCertPool()
	for _, cert := range certs[1:] {
		intermediates.AddCert(cert)
	}

	_, err = leaf.Verify(x509.VerifyOptions{
		DNSName:       name,
		Roots:         p.RootCAs,
		Intermediates: intermediates,
		CurrentTime:   p.Now(),
	})
	r.Status = classifyVerifyError(err)
	if err != nil {
		r.Err = err.Error()
	}

	return r
}

func classifyVerifyError(err error) TLSStatus {
	if err == nil {
		return TLSOk
	}

	var hostErr x509.HostnameError
	if errors.As(err, &hostErr) {
		return TLSNameMismatch
	}

	var authErr x509.UnknownAuthorityError
	if errors.As(err, &authErr) {
		return TLSUntrusted
	}

	var invErr x509.CertificateInvalidError
	if errors.As(err, &invErr) && invErr.Reason == x509.Expired {
		return TLSExpired
	}

	return TLSInvalid
}

type TCPResult struct {
	Port int
	Up   bool
}

func (p *Prober) probeTCP(ctx context.Context, name string, port int) TCPResult {
	ctx, cancel := context.WithTimeout(ctx, p.Timeout)
	defer cancel()

	conn, err := p.Dial(ctx, "tcp", net.JoinHostPort(name, strconv.Itoa(port)))
	if err != nil {
		return TCPResult{Port: port}
	}
	conn.Close()

	return TCPResult{Port: port, Up: true}
}
