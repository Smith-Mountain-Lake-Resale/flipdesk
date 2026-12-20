package srvcore

import (
	"context"
	"crypto/ecdsa"
	"crypto/elliptic"
	"crypto/rand"
	"crypto/sha256"
	"crypto/tls"
	"crypto/x509"
	"crypto/x509/pkix"
	"encoding/hex"
	"encoding/json"
	"encoding/pem"
	"errors"
	"fmt"
	"io"
	"math/big"
	"net"
	"net/http"
	"net/http/httputil"
	"net/url"
	"os"
	"path/filepath"
	"strings"
	"sync"
	"time"

	"golang.org/x/crypto/acme"
	"golang.org/x/crypto/acme/autocert"
)

func jsonDecode(r io.Reader, v any) error { return json.NewDecoder(io.LimitReader(r, 1<<20)).Decode(v) }

// ------------------------------------------------------------------ exposure rules

// Paths the internet may reach for each exposure level. Requests from your own
// network (private/loopback addresses) are never filtered.
var exposurePrefixes = map[string][]string{
	"ebay": {"/ebay/account-deletion", "/ebay/callback", "/ebay/declined", "/privacy", "/static/", "/health", "/favicon"},
	"apps": {"/ebay/account-deletion", "/ebay/callback", "/ebay/declined", "/privacy", "/static/", "/health", "/favicon", "/api/v1/"},
}

func isPrivate(ip net.IP) bool {
	return ip != nil && (ip.IsLoopback() || ip.IsPrivate() || ip.IsLinkLocalUnicast())
}

func remoteIP(r *http.Request) net.IP {
	host, _, err := net.SplitHostPort(r.RemoteAddr)
	if err != nil {
		host = r.RemoteAddr
	}
	return net.ParseIP(host)
}

// Allowed reports whether a request on the internet-facing listener may pass.
func Allowed(exposure string, r *http.Request) bool {
	if exposure == "all" || isPrivate(remoteIP(r)) {
		return true
	}
	p := r.URL.Path
	for _, pre := range exposurePrefixes[exposure] {
		if p == pre || strings.HasPrefix(p, pre) {
			return true
		}
	}
	return false
}

const blockedPage = `<!doctype html><meta charset="utf-8"><title>FlipDesk</title>
<body style="font:16px system-ui;padding:40px;max-width:560px;margin:auto;color:#333">
<h2>FlipDesk</h2><p>This server only answers eBay notifications from the internet.</p>
<p class="small">Open FlipDesk from your own network, or ask the owner to allow remote access in FlipDesk Server Manager.</p></body>`

// ------------------------------------------------------------------ reverse proxy
func newProxy(appPort int, scheme string) *httputil.ReverseProxy {
	target := &url.URL{Scheme: "http", Host: fmt.Sprintf("127.0.0.1:%d", appPort)}
	return &httputil.ReverseProxy{
		Rewrite: func(pr *httputil.ProxyRequest) {
			pr.SetURL(target)
			pr.Out.Host = pr.In.Host // FlipDesk builds links from the Host header
			pr.SetXForwarded()
			pr.Out.Header.Set("X-Forwarded-Proto", scheme)
		},
		FlushInterval: 100 * time.Millisecond,
		ErrorHandler: func(w http.ResponseWriter, r *http.Request, err error) {
			w.Header().Set("Retry-After", "5")
			if strings.HasPrefix(r.URL.Path, "/api/") || strings.HasPrefix(r.URL.Path, "/ebay/account-deletion") {
				w.Header().Set("Content-Type", "application/json")
				w.WriteHeader(http.StatusServiceUnavailable)
				_, _ = io.WriteString(w, `{"error":"FlipDesk is starting, try again in a moment"}`)
				return
			}
			w.Header().Set("Content-Type", "text/html; charset=utf-8")
			w.WriteHeader(http.StatusServiceUnavailable)
			_, _ = io.WriteString(w, `<!doctype html><meta charset="utf-8"><meta http-equiv="refresh" content="5"><title>FlipDesk</title><body style="font:16px system-ui;padding:40px;text-align:center;color:#333"><h2>FlipDesk is starting…</h2><p>This page refreshes by itself.</p></body>`)
		},
	}
}

func securityHeaders(next http.Handler, hsts bool) http.Handler {
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if hsts {
			w.Header().Set("Strict-Transport-Security", "max-age=15552000")
		}
		next.ServeHTTP(w, r)
	})
}

// ------------------------------------------------------------------ certificates
type CertInfo struct {
	Mode      string    `json:"mode"`
	Subject   string    `json:"subject,omitempty"`
	Issuer    string    `json:"issuer,omitempty"`
	NotAfter  time.Time `json:"not_after,omitempty"`
	SHA256    string    `json:"sha256,omitempty"`
	Error     string    `json:"error,omitempty"`
	Obtaining bool      `json:"obtaining,omitempty"`
}

type certSource struct {
	cfg   HTTPSConfig
	paths Paths
	acme  *autocert.Manager

	mu     sync.Mutex
	static *tls.Certificate
	loaded time.Time
	info   CertInfo
}

func newCertSource(cfg HTTPSConfig, p Paths) (*certSource, error) {
	cs := &certSource{cfg: cfg, paths: p, info: CertInfo{Mode: cfg.Mode}}
	switch cfg.Mode {
	case "acme":
		m := &autocert.Manager{
			Prompt:     autocert.AcceptTOS,
			HostPolicy: autocert.HostWhitelist(cfg.Domain),
			Cache:      autocert.DirCache(filepath.Join(p.Certs(), "acme")),
			Email:      cfg.Email,
		}
		if cfg.Staging {
			m.Client = &acme.Client{DirectoryURL: "https://acme-staging-v02.api.letsencrypt.org/directory"}
		}
		if dir := os.Getenv("FLIPDESK_ACME_DIRECTORY"); dir != "" { // tests (Pebble) / private ACME CAs
			m.Client = &acme.Client{DirectoryURL: dir, HTTPClient: acmeHTTPClient()}
		}
		cs.acme = m
	case "selfsigned":
		if err := cs.loadSelfSigned(); err != nil {
			return nil, err
		}
	case "custom":
		if err := cs.loadCustom(); err != nil {
			return nil, err
		}
	}
	return cs, nil
}

func (cs *certSource) TLSConfig() *tls.Config {
	if cs.acme != nil {
		c := cs.acme.TLSConfig() // includes acme-tls/1 for TLS-ALPN-01 challenges on :443
		get := c.GetCertificate
		c.GetCertificate = func(h *tls.ClientHelloInfo) (*tls.Certificate, error) {
			if h.ServerName == "" { // LAN clients by IP: fall back to the real name's cert
				h.ServerName = cs.cfg.Domain
			}
			crt, err := get(h)
			cs.note(crt, err)
			return crt, err
		}
		c.MinVersion = tls.VersionTLS12
		return c
	}
	return &tls.Config{MinVersion: tls.VersionTLS12, NextProtos: []string{"h2", "http/1.1"},
		GetCertificate: func(*tls.ClientHelloInfo) (*tls.Certificate, error) {
			if cs.cfg.Mode == "custom" {
				cs.mu.Lock()
				stale := time.Since(cs.loaded) > time.Hour
				cs.mu.Unlock()
				if stale {
					_ = cs.loadCustom() // pick up renewed files
				}
			}
			cs.mu.Lock()
			defer cs.mu.Unlock()
			return cs.static, nil
		}}
}

// Obtain asks Let's Encrypt for the certificate now (instead of on first visit).
func (cs *certSource) Obtain(ctx context.Context) error {
	if cs.acme == nil {
		return nil
	}
	cs.mu.Lock()
	cs.info.Obtaining = true
	cs.mu.Unlock()
	type res struct {
		c   *tls.Certificate
		err error
	}
	ch := make(chan res, 1)
	go func() {
		c, err := cs.acme.GetCertificate(&tls.ClientHelloInfo{ServerName: cs.cfg.Domain,
			SupportedCurves: []tls.CurveID{tls.CurveP256}, CipherSuites: []uint16{tls.TLS_ECDHE_ECDSA_WITH_AES_128_GCM_SHA256},
			SignatureSchemes: []tls.SignatureScheme{tls.ECDSAWithP256AndSHA256}, SupportedVersions: []uint16{tls.VersionTLS13, tls.VersionTLS12}})
		ch <- res{c, err}
	}()
	select {
	case r := <-ch:
		cs.note(r.c, r.err)
		return r.err
	case <-ctx.Done():
		return ctx.Err()
	}
}

func (cs *certSource) note(c *tls.Certificate, err error) {
	cs.mu.Lock()
	defer cs.mu.Unlock()
	cs.info.Obtaining = false
	if err != nil {
		cs.info.Error = friendlyACME(err)
		return
	}
	if c != nil {
		cs.info.Error = ""
		fillInfo(&cs.info, c)
	}
}

func friendlyACME(err error) string {
	s := err.Error()
	switch {
	case strings.Contains(s, `Get "https://`) || strings.Contains(s, `Post "https://`) || strings.Contains(s, `Head "https://`):
		return "Couldn't contact Let's Encrypt. Check this computer's internet connection (and any firewall or proxy). Details: " + s
	case strings.Contains(s, "Timeout during connect") || strings.Contains(s, "Connection refused") || strings.Contains(s, "connection refused"):
		return "Let's Encrypt couldn't reach this computer on port 443/80. Check the port forwarding (UPnP) and that the domain points at your internet address. Details: " + s
	case strings.Contains(s, "NXDOMAIN") || strings.Contains(s, "no valid A records") || strings.Contains(s, "DNS problem"):
		return "The domain doesn't point at your internet address yet (DNS). Details: " + s
	case strings.Contains(s, "rateLimited"):
		return "Let's Encrypt rate limit reached — wait an hour and try again. Details: " + s
	}
	return s
}

func fillInfo(info *CertInfo, c *tls.Certificate) {
	leaf := c.Leaf
	if leaf == nil && len(c.Certificate) > 0 {
		leaf, _ = x509.ParseCertificate(c.Certificate[0])
	}
	if leaf == nil {
		return
	}
	info.Subject = leaf.Subject.CommonName
	if info.Subject == "" && len(leaf.DNSNames) > 0 {
		info.Subject = leaf.DNSNames[0]
	}
	info.Issuer = leaf.Issuer.CommonName
	info.NotAfter = leaf.NotAfter
	sum := sha256.Sum256(leaf.Raw)
	info.SHA256 = strings.ToUpper(hex.EncodeToString(sum[:]))
}

func (cs *certSource) Info() CertInfo {
	cs.mu.Lock()
	defer cs.mu.Unlock()
	return cs.info
}

func (cs *certSource) loadCustom() error {
	crt, err := tls.LoadX509KeyPair(cs.cfg.CertFile, cs.cfg.KeyFile)
	cs.mu.Lock()
	defer cs.mu.Unlock()
	cs.loaded = time.Now()
	if err != nil {
		cs.info.Error = "Couldn't load the certificate: " + err.Error()
		return errors.New(cs.info.Error)
	}
	cs.static = &crt
	cs.info.Error = ""
	fillInfo(&cs.info, &crt)
	return nil
}

func (cs *certSource) loadSelfSigned() error {
	certPath := filepath.Join(cs.paths.Certs(), "selfsigned.crt")
	keyPath := filepath.Join(cs.paths.Certs(), "selfsigned.key")
	crt, err := tls.LoadX509KeyPair(certPath, keyPath)
	if err == nil && crt.Leaf != nil && time.Until(crt.Leaf.NotAfter) > 30*24*time.Hour {
		cs.static = &crt
		fillInfo(&cs.info, &crt)
		return nil
	}
	if err := writeSelfSigned(certPath, keyPath, cs.cfg.Domain); err != nil {
		return err
	}
	crt, err = tls.LoadX509KeyPair(certPath, keyPath)
	if err != nil {
		return err
	}
	cs.static = &crt
	fillInfo(&cs.info, &crt)
	return nil
}

func writeSelfSigned(certPath, keyPath, domain string) error {
	key, err := ecdsa.GenerateKey(elliptic.P256(), rand.Reader)
	if err != nil {
		return err
	}
	host, _ := os.Hostname()
	names := []string{"localhost"}
	if host != "" {
		names = append(names, host, strings.ToLower(host)+".local")
	}
	if domain != "" {
		names = append(names, domain)
	}
	ips := []net.IP{net.ParseIP("127.0.0.1"), net.ParseIP("::1")}
	ips = append(ips, LANAddrs()...)
	serial, _ := rand.Int(rand.Reader, new(big.Int).Lsh(big.NewInt(1), 120))
	tpl := &x509.Certificate{
		SerialNumber: serial, Subject: pkix.Name{CommonName: "FlipDesk Server (" + host + ")", Organization: []string{"FlipDesk"}},
		NotBefore: time.Now().Add(-time.Hour), NotAfter: time.Now().AddDate(2, 0, 0),
		KeyUsage: x509.KeyUsageDigitalSignature, ExtKeyUsage: []x509.ExtKeyUsage{x509.ExtKeyUsageServerAuth},
		DNSNames: names, IPAddresses: ips, BasicConstraintsValid: true,
	}
	der, err := x509.CreateCertificate(rand.Reader, tpl, tpl, &key.PublicKey, key)
	if err != nil {
		return err
	}
	kb, _ := x509.MarshalECPrivateKey(key)
	if err := os.WriteFile(keyPath, pem.EncodeToMemory(&pem.Block{Type: "EC PRIVATE KEY", Bytes: kb}), 0o600); err != nil {
		return err
	}
	return os.WriteFile(certPath, pem.EncodeToMemory(&pem.Block{Type: "CERTIFICATE", Bytes: der}), 0o644)
}

func acmeHTTPClient() *http.Client {
	pool, _ := x509.SystemCertPool()
	if pool == nil {
		pool = x509.NewCertPool()
	}
	if f := os.Getenv("FLIPDESK_ACME_CA_FILE"); f != "" {
		if b, err := os.ReadFile(f); err == nil {
			pool.AppendCertsFromPEM(b)
		}
	}
	return &http.Client{Timeout: 60 * time.Second, Transport: &http.Transport{TLSClientConfig: &tls.Config{RootCAs: pool}}}
}

// LANAddrs lists this computer's private IPv4 addresses (for links and certificates).
func LANAddrs() []net.IP {
	var out []net.IP
	ifs, _ := net.Interfaces()
	for _, i := range ifs {
		if i.Flags&net.FlagUp == 0 || i.Flags&net.FlagLoopback != 0 {
			continue
		}
		addrs, _ := i.Addrs()
		for _, a := range addrs {
			if n, ok := a.(*net.IPNet); ok && n.IP.To4() != nil && n.IP.IsPrivate() {
				out = append(out, n.IP.To4())
			}
		}
	}
	return out
}
