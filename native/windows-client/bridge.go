package main

import (
	"bytes"
	"context"
	"crypto/sha256"
	"crypto/tls"
	"crypto/x509"
	"encoding/base64"
	"encoding/hex"
	"encoding/json"
	"errors"
	"io"
	"net"
	"net/http"
	"net/url"
	"os"
	"strings"
	"sync"
	"time"
)

// Bridge implements the window.fd* functions the app calls (see shared-app/js/api.js).
type Bridge struct {
	Pins    *Pins
	Version string
	Open    func(string) error

	mu      sync.Mutex
	clients map[string]*http.Client // per host, so certificate checks know the name/IP we dialled
}

type httpReq struct {
	Method    string            `json:"method"`
	URL       string            `json:"url"`
	Headers   map[string]string `json:"headers"`
	Body      *string           `json:"body"`
	BodyB64   string            `json:"body_b64"`
	TimeoutMS int               `json:"timeout_ms"`
	Response  string            `json:"response"` // text | base64
}

type certErr struct{ host, fp string }

func (e *certErr) Error() string { return "untrusted certificate for " + e.host }

type httpResp struct {
	Status  int               `json:"status"`
	Headers map[string]string `json:"headers,omitempty"`
	Body    string            `json:"body,omitempty"`
	BodyB64 string            `json:"body_b64,omitempty"`
	Error   string            `json:"error,omitempty"`
	Cert    *struct {
		Untrusted   bool   `json:"untrusted"`
		Fingerprint string `json:"fingerprint"`
		Host        string `json:"host"`
	} `json:"cert,omitempty"`
}

// verify accepts certificates the system trusts, or ones the user pinned
// ("trust this server") the first time they connected - typical for a
// self-signed FlipDesk Server on the home network.
func (b *Bridge) verify(host string, cs tls.ConnectionState) error {
	if len(cs.PeerCertificates) == 0 {
		return errors.New("no certificate")
	}
	leaf := cs.PeerCertificates[0]
	inter := x509.NewCertPool()
	for _, c := range cs.PeerCertificates[1:] {
		inter.AddCert(c)
	}
	_, sysErr := leaf.Verify(x509.VerifyOptions{DNSName: host, Intermediates: inter})
	if sysErr == nil {
		return nil
	}
	sum := sha256.Sum256(leaf.Raw)
	fp := strings.ToUpper(hex.EncodeToString(sum[:]))
	if b.Pins.Trusted(host, fp) {
		return nil
	}
	return &certErr{host: host, fp: fp}
}

func (b *Bridge) httpClient(host string) *http.Client {
	b.mu.Lock()
	defer b.mu.Unlock()
	if c := b.clients[host]; c != nil {
		return c
	}
	if b.clients == nil {
		b.clients = map[string]*http.Client{}
	}
	tr := http.DefaultTransport.(*http.Transport).Clone()
	tr.TLSClientConfig = &tls.Config{InsecureSkipVerify: true, //nolint:gosec // verified in VerifyConnection
		VerifyConnection: func(cs tls.ConnectionState) error { return b.verify(host, cs) }}
	tr.ResponseHeaderTimeout = 60 * time.Second
	c := &http.Client{Transport: tr, CheckRedirect: func(r *http.Request, via []*http.Request) error {
		if len(via) > 5 {
			return errors.New("too many redirects")
		}
		if r.URL.Hostname() != host {
			return errors.New("the server redirected to a different address")
		}
		return nil
	}}
	b.clients[host] = c
	return c
}

func (b *Bridge) HTTP(reqJSON string) string {
	out := b.doHTTP(reqJSON)
	j, _ := json.Marshal(out)
	return string(j)
}

func (b *Bridge) doHTTP(reqJSON string) httpResp {
	var r httpReq
	if err := json.Unmarshal([]byte(reqJSON), &r); err != nil {
		return httpResp{Error: "bad request"}
	}
	u, err := url.Parse(r.URL)
	if err != nil || (u.Scheme != "http" && u.Scheme != "https") || u.Host == "" {
		return httpResp{Error: "invalid server address"}
	}
	var body io.Reader
	if r.BodyB64 != "" {
		raw, err := base64.StdEncoding.DecodeString(r.BodyB64)
		if err != nil {
			return httpResp{Error: "bad upload"}
		}
		body = bytes.NewReader(raw)
	} else if r.Body != nil {
		body = strings.NewReader(*r.Body)
	}
	timeout := time.Duration(r.TimeoutMS) * time.Millisecond
	if timeout <= 0 || timeout > 10*time.Minute {
		timeout = 30 * time.Second
	}
	ctx, cancel := context.WithTimeout(context.Background(), timeout)
	defer cancel()
	req, err := http.NewRequestWithContext(ctx, r.Method, u.String(), body)
	if err != nil {
		return httpResp{Error: err.Error()}
	}
	for k, v := range r.Headers {
		req.Header.Set(k, v)
	}
	req.Header.Set("User-Agent", "FlipDesk-Windows/"+b.Version)
	resp, err := b.httpClient(strings.ToLower(u.Hostname())).Do(req)
	if err != nil {
		var ce *certErr
		if errors.As(err, &ce) {
			out := httpResp{}
			out.Cert = &struct {
				Untrusted   bool   `json:"untrusted"`
				Fingerprint string `json:"fingerprint"`
				Host        string `json:"host"`
			}{true, ce.fp, ce.host}
			return out
		}
		return httpResp{Error: friendlyNetErr(err)}
	}
	defer resp.Body.Close()
	data, err := io.ReadAll(io.LimitReader(resp.Body, 64<<20))
	if err != nil {
		return httpResp{Error: friendlyNetErr(err)}
	}
	out := httpResp{Status: resp.StatusCode, Headers: map[string]string{"content-type": resp.Header.Get("Content-Type")}}
	if r.Response == "base64" {
		out.BodyB64 = base64.StdEncoding.EncodeToString(data)
	} else {
		out.Body = string(data)
	}
	return out
}

func friendlyNetErr(err error) string {
	var dns *net.DNSError
	switch {
	case errors.As(err, &dns):
		return "Can't find that server name (" + dns.Name + ")"
	case errors.Is(err, context.DeadlineExceeded) || os.IsTimeout(err):
		return "The server didn't answer in time"
	case strings.Contains(err.Error(), "refused"):
		return "The server refused the connection (is FlipDesk running?)"
	}
	return err.Error()
}

func (b *Bridge) Info() string {
	h, _ := os.Hostname()
	j, _ := json.Marshal(map[string]string{"platform": "windows", "app_version": b.Version, "device_name": h})
	return string(j)
}

func (b *Bridge) Trust(host, fp string) bool {
	return b.Pins.Add(host, fp) == nil
}

func (b *Bridge) OpenExternal(u string) bool {
	if !strings.HasPrefix(u, "http://") && !strings.HasPrefix(u, "https://") {
		return false
	}
	if b.Open != nil {
		return b.Open(u) == nil
	}
	return false
}

// ------------------------------------------------------------------ pinned certificates
type Pins struct {
	path string
	mu   sync.Mutex
	m    map[string][]string // host -> sha256 fingerprints
}

func LoadPins(path string) *Pins {
	p := &Pins{path: path, m: map[string][]string{}}
	if b, err := os.ReadFile(path); err == nil {
		_ = json.Unmarshal(b, &p.m)
	}
	return p
}

func (p *Pins) Trusted(host, fp string) bool {
	p.mu.Lock()
	defer p.mu.Unlock()
	for _, f := range p.m[strings.ToLower(host)] {
		if strings.EqualFold(f, fp) {
			return true
		}
	}
	return false
}

func (p *Pins) Add(host, fp string) error {
	p.mu.Lock()
	defer p.mu.Unlock()
	h := strings.ToLower(host)
	for _, f := range p.m[h] {
		if strings.EqualFold(f, fp) {
			return nil
		}
	}
	p.m[h] = append(p.m[h], strings.ToUpper(fp))
	b, _ := json.MarshalIndent(p.m, "", "  ")
	return os.WriteFile(p.path, b, 0o600)
}
