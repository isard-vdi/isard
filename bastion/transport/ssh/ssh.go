package ssh

import (
	"bytes"
	"context"
	"errors"
	"fmt"
	"io"
	"net"
	"regexp"
	"slices"
	"strconv"
	"sync"
	"time"

	"gitlab.com/isard/isardvdi/bastion/cfg"
	"gitlab.com/isard/isardvdi/bastion/model"
	"gitlab.com/isard/isardvdi/pkg/db"

	"github.com/pires/go-proxyproto"
	"github.com/rs/zerolog"
	"golang.org/x/crypto/ssh"
	r "gopkg.in/rethinkdb/rethinkdb-go.v6"
)

// basic UUID regex: xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx
var uuidRegex = regexp.MustCompile("^[a-fA-F0-9]{8}-[a-fA-F0-9]{4}-[a-fA-F0-9]{4}-[a-fA-F0-9]{4}-[a-fA-F0-9]{12}$")

const ExtensionTargetID = "target_id"
const ExtensionDesktopID = "desktop_id"

type bastion struct {
	log        *zerolog.Logger
	db         r.QueryExecutor
	cfgWatcher *db.Watcher[model.Config]
	privKey    ssh.Signer
}

type conn struct {
	tcpConn    net.Conn
	srvConn    *ssh.ServerConn
	targetConn *ssh.Client
}

func Serve(ctx context.Context, log *zerolog.Logger, db r.QueryExecutor, cfgWatcher *db.Watcher[model.Config], cfg cfg.SSH) {
	// Get the SSH private key
	privKey, err := initKey(cfg.PrivateKeyPath, cfg.PrivateKeySize)
	if err != nil {
		log.Fatal().Err(err).Msg("initialize SSH private key")
	}

	b := &bastion{
		log:        log,
		db:         db,
		cfgWatcher: cfgWatcher,
		privKey:    privKey,
	}

	log.Info().Str("addr", cfg.Addr()).Msg("listening for SSH connections")

	// Create standard TCP listener
	standardListener, err := net.Listen("tcp", cfg.Addr())
	if err != nil {
		log.Fatal().Str("addr", cfg.Addr()).Msg("serve SSH")
	}

	// Wrap with proxy protocol listener
	lis := &proxyproto.Listener{
		Listener: standardListener,
		// Optional: you can restrict which source IPs can send proxy headers:
		// Policy: func(upstream net.Addr) (proxyproto.Policy, error) {
		//     // Only allow proxy protocol from your HAProxy servers
		//     if strings.HasPrefix(upstream.String(), "10.0.0.") {
		//         return proxyproto.USE, nil
		//     }
		//     return proxyproto.IGNORE, nil
		// },
	}

	// Start accepting connections
	go func() {
		for {
			conn, err := lis.Accept()
			if err != nil {
				log.Error().Err(err).Msg("accept incoming connection")
				continue
			}

			// Now conn.RemoteAddr() will be the original client's address
			go b.handleConn(ctx, log, conn)
		}
	}()

	<-ctx.Done()

	lis.Close()
}

func (b *bastion) handleAuth(ctx context.Context, conn ssh.ConnMetadata, key ssh.PublicKey) (*ssh.Permissions, error) {
	// Check if targetID looks like a UUID
	if !uuidRegex.MatchString(conn.User()) {
		b.log.Warn().Str("target_id", conn.User()).Str("remote_addr", conn.RemoteAddr().String()).Msg("bannerCallback: non-UUID username received, applying delay")

		// Tarpit for non-UUID usernames
		time.Sleep(10 * time.Second) // Tarpit delay (e.g., 10 seconds)

		// Return a generic, non-informative banner after the delay.
		return nil, &ssh.BannerError{
			Message: "authentication failed.\n",
		}
	}

	// The HTTP transport refuses when the bastion is switched off; the admin
	// switch means nothing if the SSH side keeps serving.
	currentConfig := b.cfgWatcher.Current()
	if !currentConfig.Bastion.Enabled {
		b.log.Warn().Str("target", conn.User()).Msg("bastion is disabled")

		return nil, &ssh.BannerError{
			Message: "authentication failed\n",
		}
	}

	// Get the target ID from the SSH user
	target := &model.Target{
		ID: conn.User(),
	}

	// Get the target from the DB and ensure is enabled
	if err := target.Load(ctx, b.db); err != nil {
		if errors.Is(err, db.ErrNotFound) {
			b.log.Error().Str("target", target.ID).Msg("target not found")
			return nil, &ssh.BannerError{
				Message: "authentication failed\n",
			}
		}

		b.log.Error().Str("target", target.ID).Err(err).Msg("load target from DB")
		return nil, &ssh.BannerError{
			Message: "service not available\n",
		}
	}

	if !target.SSH.Enabled {
		b.log.Error().Str("target", target.ID).Str("desktop", target.DesktopID).Msg("ssh transport disabled for target")

		return nil, &ssh.BannerError{
			Message: "SSH is not enabled for this target\n",
		}
	}

	usr := &model.User{ID: target.UserID}
	if err := usr.Load(ctx, b.db); err != nil {
		if errors.Is(err, db.ErrNotFound) {
			b.log.Error().Str("target", target.ID).Str("user", usr.ID).Msg("target user not found")
			return nil, &ssh.BannerError{
				Message: "authentication failed\n",
			}
		}

		b.log.Error().Str("target", target.ID).Str("user", usr.ID).Err(err).Msg("load target user from DB")
		return nil, &ssh.BannerError{
			Message: "service not available\n",
		}
	}

	if !usr.Active {
		b.log.Debug().Str("target", target.ID).Str("user", usr.ID).Msg("target user is not active")
		return nil, &ssh.BannerError{
			Message: "authentication failed\n",
		}
	}

	category := &model.Category{ID: usr.CategoryID}
	if err := category.Load(ctx, b.db); err != nil {
		if errors.Is(err, db.ErrNotFound) {
			b.log.Error().Str("target", target.ID).Str("category", category.ID).Msg("target user category not found")
			return nil, &ssh.BannerError{
				Message: "authentication failed\n",
			}
		}

		b.log.Error().Str("target", target.ID).Str("category", category.ID).Err(err).Msg("load target user category from DB")
		return nil, &ssh.BannerError{
			Message: "service not available\n",
		}
	}

	if category.BastionDomain == "0" {
		b.log.Debug().Str("target", target.ID).Str("category", category.ID).Msg("bastion disabled in category")
		return nil, &ssh.BannerError{
			Message: "authentication failed\n",
		}
	}

	ok, err := b.checkAuthorizedKeys(ctx, target, key)
	if err != nil {
		b.log.Error().Str("target", target.ID).Str("desktop", target.DesktopID).Err(err).Msg("check the target authorized keys")

		return nil, &ssh.BannerError{
			Message: "service not available\n",
		}
	}

	if !ok {
		b.log.Error().Str("target", target.ID).Str("desktop", target.DesktopID).Msg("key authentication failed, no matching valid keys")

		return nil, &ssh.BannerError{
			Message: "key authentication failed. Ensure you've correctly added your authorized_key(s) to this desktop bastion in IsardVDI\n",
		}
	}

	// Load the desktop
	dktp := &model.Desktop{
		ID: target.DesktopID,
	}

	if err := dktp.Load(ctx, b.db); err != nil {
		if errors.Is(err, db.ErrNotFound) {
			b.log.Error().Str("target", target.ID).Str("desktop", dktp.ID).Msg("desktop not found")
			return nil, &ssh.BannerError{
				Message: "destkop not found\n",
			}
		}

		b.log.Error().Str("target", target.ID).Str("desktop", dktp.ID).Err(err).Msg("load desktop from DB")
		return nil, &ssh.BannerError{
			Message: "service not available\n",
		}
	}

	// Ensure the desktop is in a valid state
	if dktp.Status != "Started" {
		b.log.Error().Str("target", target.ID).Str("desktop", dktp.ID).Msg("desktop not started")
		return nil, &ssh.BannerError{
			Message: "Desktop not started. Ensure it's started in IsardVDI\n",
		}
	}

	// Ensure the desktop has credentials
	if dktp.GuestProperties.Credentials.Username == "" || dktp.GuestProperties.Credentials.Password == "" {
		b.log.Error().Str("target", target.ID).Str("desktop", dktp.ID).Msg("desktop has no credentials")
		return nil, &ssh.BannerError{
			Message: "Desktop has no credentials set. Ensure desktop user/password was set for this desktop\n",
		}
	}

	// Get the desktop IP
	if dktp.Viewer == nil || dktp.Viewer.GuestIP == nil {
		b.log.Error().Str("target", target.ID).Str("desktop", dktp.ID).Msg("desktop has no ip")
		return nil, &ssh.BannerError{
			Message: "Desktop has no IP assigned yet. Ensure it has the WireGuard interface and wait till it's being assigned\n",
		}
	}

	return &ssh.Permissions{
		Extensions: map[string]string{
			ExtensionRemoteUsr:        dktp.GuestProperties.Credentials.Username,
			ExtensionRemotePwd:        dktp.GuestProperties.Credentials.Password,
			ExtensionRemoteTargetHost: *dktp.Viewer.GuestIP,
			ExtensionRemoteTargetPort: strconv.Itoa(target.SSH.Port),
			ExtensionTargetID:         target.ID,
			ExtensionDesktopID:        dktp.ID,
		},
	}, nil
}

func (b *bastion) handleConn(ctx context.Context, log *zerolog.Logger, tcpConn net.Conn) {
	defer tcpConn.Close()

	cfg := &ssh.ServerConfig{
		PublicKeyCallback: func(conn ssh.ConnMetadata, key ssh.PublicKey) (*ssh.Permissions, error) {
			return b.handleAuth(ctx, conn, key)
		},
		BannerCallback: b.bannerCallback,
	}
	cfg.AddHostKey(b.privKey)

	// Accept the incoming SSH connection
	srvConn, chans, reqs, err := ssh.NewServerConn(tcpConn, cfg)
	if err != nil {
		// log.Error().Err(err).Msg("create ssh connection")
		return
	}
	defer srvConn.Close()

	// Never assign through the pointer: it is the logger shared by every connection.
	connLog := log.With().Str("remote_addr", srvConn.RemoteAddr().String()).Logger()
	log = &connLog
	log.Debug().Msg("accepted SSH connection")

	targetAddr := fmt.Sprintf("%s:%s",
		srvConn.Permissions.Extensions[ExtensionRemoteTargetHost],
		srvConn.Permissions.Extensions[ExtensionRemoteTargetPort],
	)

	targetLog := log.With().Str("target_addr", targetAddr).Logger()
	log = &targetLog

	// Create the target SSH connection
	targetConn, err := ssh.Dial("tcp", targetAddr, &ssh.ClientConfig{
		User:            srvConn.Permissions.Extensions[ExtensionRemoteUsr],
		Auth:            []ssh.AuthMethod{ssh.Password(srvConn.Permissions.Extensions[ExtensionRemotePwd])},
		HostKeyCallback: ssh.InsecureIgnoreHostKey(),
		Timeout:         5 * time.Second,
	})

	if err != nil {
		log.Error().Err(err).Msg("establish SSH proxy client connection")

		// Handle connection channels specifically for sending error messages
		go b.handleErrorChannels(ctx, log, chans, fmt.Sprintf(
			"Error connecting to target host: %s\r\n\r\nPlease check if the target VM is running and has SSH enabled.\r\n",
			err.Error(),
		))

		// Handle global requests to prevent client from hanging
		go b.handleEmptyRequests(ctx, reqs)

		// Wait a moment to ensure error message gets sent before connection closes
		select {
		case <-time.After(2 * time.Second):
		case <-ctx.Done():
		}

		return
	}
	defer targetConn.Close()

	targetID := srvConn.Permissions.Extensions[ExtensionTargetID]
	desktopID := srvConn.Permissions.Extensions[ExtensionDesktopID]
	log.Info().Str("target", targetID).Str("desktop", desktopID).Msg("connection stablished")

	// Start proxying
	go b.handleRequests(ctx, log, targetConn, reqs)
	b.handleChannels(ctx, log, targetConn, chans)
}

// handleErrorChannels accepts channels but only to display an error message
func (b *bastion) handleErrorChannels(ctx context.Context, log *zerolog.Logger, chans <-chan ssh.NewChannel, errorMsg string) {
	for {
		select {
		case newChan := <-chans:
			if newChan == nil {
				return
			}

			if newChan.ChannelType() != "session" {
				newChan.Reject(ssh.UnknownChannelType, "only session channels are supported")
				continue
			}

			// Accept the channel
			channel, requests, err := newChan.Accept()
			if err != nil {
				log.Error().Err(err).Msg("accept error notification channel")
				return
			}
			defer channel.Close()

			// Send the error message
			_, err = channel.Write([]byte(errorMsg))
			if err != nil {
				log.Error().Err(err).Msg("write error message to channel")
			}

			// Handle requests to prevent client hanging
			go func() {
				for req := range requests {
					if req.WantReply {
						req.Reply(false, nil)
					}
				}
			}()

			// Send exit status after showing the message
			_, err = channel.SendRequest("exit-status", false, ssh.Marshal(struct{ Status uint32 }{Status: 1}))
			if err != nil {
				log.Error().Err(err).Msg("send exit status")
			}

			return

		case <-ctx.Done():
			return
		}
	}
}

// handleEmptyRequests responds to SSH requests with failure to prevent client from hanging
func (b *bastion) handleEmptyRequests(ctx context.Context, reqs <-chan *ssh.Request) {
	for {
		select {
		case req := <-reqs:
			if req == nil {
				return
			}
			if req.WantReply {
				req.Reply(false, nil)
			}
		case <-ctx.Done():
			return
		}
	}
}

func (b *bastion) handleRequests(ctx context.Context, log *zerolog.Logger, targetConn *ssh.Client, reqs <-chan *ssh.Request) {
	for {
		select {
		case req := <-reqs:
			if req == nil {
				return
			}

			ok, payload, err := targetConn.SendRequest(req.Type, req.WantReply, req.Payload)
			if err != nil {
				log.Error().Err(err).Msg("send client request")
				return
			}

			if err := req.Reply(ok, payload); err != nil {
				log.Error().Err(err).Msg("reply client request")
				return
			}

		case <-ctx.Done():
			return
		}
	}
}

func (b *bastion) handleChannels(ctx context.Context, log *zerolog.Logger, targetConn *ssh.Client, chans <-chan ssh.NewChannel) {
	for {
		select {
		case newChan := <-chans:
			if newChan == nil {
				return
			}

			go b.handleChannel(ctx, log, targetConn, newChan)

		case <-ctx.Done():
			return
		}
	}
}

func (b *bastion) handleChannel(ctx context.Context, log *zerolog.Logger, targetConn *ssh.Client, newChan ssh.NewChannel) {
	// Accept the channel creation
	cliChan, cliReq, err := newChan.Accept()
	if err != nil {
		log.Error().Err(err).Msg("accept SSH server session")
		return
	}
	defer cliChan.Close()

	// Create the channel on the target
	targetChan, targetReq, err := targetConn.OpenChannel(newChan.ChannelType(), newChan.ExtraData())
	if err != nil {
		log.Error().Err(err).Msg("open SSH client channel")
		return
	}
	defer targetChan.Close()

	// Bidirectional binary copy with half-close semantics.
	//
	// The session ends when the TARGET side is fully done — its output copied
	// AND its channel requests (crucially the final exit-status/exit-signal)
	// drained — NOT when the client closes its stdin. A non-interactive client
	// (`ssh host 'cmd'`, piped stdin, legacy scp) sends EOF on its stdin almost
	// immediately; tearing the whole channel down on that first EOF killed the
	// command before it ran and dropped its exit-status, so `ssh host 'cmd'`
	// returned 255 with no output. Interactive PTY sessions and the sftp
	// subsystem keep stdin open, which is why they still worked. Here we only
	// propagate the half-close (CloseWrite) on the client→target direction.
	go func() {
		io.Copy(targetChan, cliChan)
		targetChan.CloseWrite() // half-close: remote gets stdin EOF, keeps running
	}()

	// Copy the target's stdout AND stderr to the client, then signal EOF once.
	// io.Copy over the channel itself only carries the main data stream, so
	// stderr (SSH extended data) needs its own copy or a non-PTY
	// `ssh host 'cmd 1>&2'` silently drops it. CloseWrite sends channel EOF for
	// the WHOLE channel (main + extended), so it must come only AFTER both
	// copies drain — otherwise trailing stderr sent after EOF is lost.
	outDone := make(chan struct{})
	go func() {
		var iowg sync.WaitGroup
		iowg.Add(2)
		go func() { defer iowg.Done(); io.Copy(cliChan, targetChan) }()
		go func() { defer iowg.Done(); io.Copy(cliChan.Stderr(), targetChan.Stderr()) }()
		iowg.Wait()
		cliChan.CloseWrite()
		close(outDone)
	}()

	// Forward channel requests both ways. Requests carry
	// pty-req/shell/exec/subsystem/window-change/env and, at the end, the
	// target's exit-status/exit-signal. A closed request channel yields nil
	// forever (would busy-loop), so we nil it out instead of returning. The
	// loop runs until the target's output is fully copied (outDone) AND its
	// requests are drained (targetReq closed) — that ordering guarantees
	// exit-status and all stdout/stderr reach the client before the deferred
	// channel Close.
	for targetReq != nil || outDone != nil {
		select {
		case req, ok := <-cliReq:
			if !ok {
				cliReq = nil
				continue
			}

			replied, err := targetChan.SendRequest(req.Type, req.WantReply, req.Payload)
			if err != nil {
				log.Error().Err(err).Msg("send client channel request")
				return
			}

			if req.WantReply {
				if err := req.Reply(replied, nil); err != nil {
					log.Error().Err(err).Msg("reply client channel request")
				}
			}

		case req, ok := <-targetReq:
			if !ok {
				targetReq = nil
				continue
			}

			replied, err := cliChan.SendRequest(req.Type, req.WantReply, req.Payload)
			if err != nil {
				log.Error().Err(err).Msg("send target channel request")
				return
			}

			if req.WantReply {
				if err := req.Reply(replied, nil); err != nil {
					log.Error().Err(err).Msg("reply target channel request")
				}
			}

		case <-outDone:
			outDone = nil

		case <-ctx.Done():
			return
		}
	}
}

func (b *bastion) checkAuthorizedKeys(ctx context.Context, target *model.Target, key ssh.PublicKey) (bool, error) {
	b.log.Debug().Str("target", target.ID).Str("offered_key", string(bytes.TrimSpace(ssh.MarshalAuthorizedKey(key)))).Msg("checking the authorized keys")

	// Check the target's own authorized keys.
	for _, a := range target.SSH.AuthorizedKeys {
		aKey, _, _, _, err := ssh.ParseAuthorizedKey([]byte(a))
		if err != nil {
			// b.log.Warn().Str("target", target.ID).Str("desktop", target.DesktopID).Err(err).Msg("parse target authorized key")
			continue
		}

		if bytes.Equal(ssh.MarshalAuthorizedKey(key), ssh.MarshalAuthorizedKey(aKey)) {
			return true, nil
		}
	}

	// Check the target user's bastion SSH key.
	ok, err := b.checkUserAuthorizedKey(ctx, target.UserID, key)
	if err != nil {
		return false, fmt.Errorf("check the target user SSH key: %w", err)
	}

	if ok {
		return true, nil
	}

	// Check the bastion SSH keys of the deployment owner and co-owners.
	ok, err = b.checkDeploymentAuthorizedKeys(ctx, target.DesktopID, key)
	if err != nil {
		return false, fmt.Errorf("check the deployment users SSH keys: %w", err)
	}

	return ok, nil
}

func (b *bastion) checkUserAuthorizedKey(ctx context.Context, userID string, key ssh.PublicKey) (bool, error) {
	if userID == "" {
		return false, nil
	}

	usr := &model.User{ID: userID}
	if err := usr.Load(ctx, b.db); err != nil {
		if errors.Is(err, db.ErrNotFound) {
			return false, nil
		}

		return false, fmt.Errorf("load user from DB: %w", err)
	}

	// A deactivated user is cut off everywhere else, and their key is resolved
	// live now, so this is the only place left that can end their SSH.
	if !usr.Active {
		return false, nil
	}

	if usr.SSHKey == "" {
		return false, nil
	}

	usrKey, _, _, _, err := ssh.ParseAuthorizedKey([]byte(usr.SSHKey))
	if err != nil {
		// b.log.Warn().Str("user", userID).Err(err).Msg("parse user SSH key")
		return false, nil
	}

	return bytes.Equal(ssh.MarshalAuthorizedKey(key), ssh.MarshalAuthorizedKey(usrKey)), nil
}

func (b *bastion) checkDeploymentAuthorizedKeys(ctx context.Context, desktopID string, key ssh.PublicKey) (bool, error) {
	dktp := &model.Desktop{ID: desktopID}
	if err := dktp.Load(ctx, b.db); err != nil {
		if errors.Is(err, db.ErrNotFound) {
			return false, nil
		}

		return false, fmt.Errorf("load desktop from DB: %w", err)
	}

	if dktp.Tag == "" || dktp.Tag == "0" {
		return false, nil
	}

	deployment := &model.Deployment{ID: dktp.Tag}
	if err := deployment.Load(ctx, b.db); err != nil {
		if errors.Is(err, db.ErrNotFound) {
			return false, nil
		}

		return false, fmt.Errorf("load deployment from DB: %w", err)
	}

	for _, usrID := range slices.Concat([]string{deployment.UserID}, deployment.CoOwners) {
		ok, err := b.checkUserAuthorizedKey(ctx, usrID, key)
		if err != nil {
			return false, fmt.Errorf("check the deployment user %q SSH key: %w", usrID, err)
		}

		if ok {
			return true, nil
		}
	}

	return false, nil
}

func (b *bastion) bannerCallback(_ ssh.ConnMetadata) string {
	return `
You are using IsardVDI.

(_(
/_/'_____/)
"  |      |
   |""""""|
   
Enjoy.

`
}
