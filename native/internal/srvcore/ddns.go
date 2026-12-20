package srvcore

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net"
	"net/http"
	"net/url"
	"regexp"
	"strings"
	"sync"
	"time"
)

type DDNSStatus struct {
	Provider string    `json:"provider"`
	Name     string    `json:"name,omitempty"`
	IP       string    `json:"ip,omitempty"`
	Updated  time.Time `json:"updated,omitempty"`
	Error    string    `json:"error,omitempty"`
}

// DDNS keeps a DuckDNS or Cloudflare name pointed at this network's public IP.
type DDNS struct {
	Cfg        DDNSConfig
	ExternalIP func() string // from UPnP when available
	Log        func(string)
	Client     *http.Client
	// overridable for tests
	DuckURL, CloudflareAPI, IPEcho string

	mu sync.Mutex
	st DDNSStatus
}

func (d *DDNS) Status() DDNSStatus {
	d.mu.Lock()
	defer d.mu.Unlock()
	return d.st
}

func (d *DDNS) http() *http.Client {
	if d.Client != nil {
		return d.Client
	}
	return &http.Client{Timeout: 20 * time.Second}
}

func (d *DDNS) Run(ctx context.Context) {
	d.mu.Lock()
	d.st.Provider = d.Cfg.Provider
	d.st.Name = d.name()
	d.mu.Unlock()
	for {
		d.Once(ctx)
		select {
		case <-ctx.Done():
			return
		case <-time.After(5 * time.Minute):
		}
	}
}

func (d *DDNS) name() string {
	switch d.Cfg.Provider {
	case "duckdns":
		n := strings.TrimSuffix(strings.ToLower(d.Cfg.DuckDNSDomain), ".duckdns.org")
		return n + ".duckdns.org"
	case "cloudflare":
		return d.Cfg.CloudflareRecord
	}
	return ""
}

var ipv4RE = regexp.MustCompile(`\b\d{1,3}(?:\.\d{1,3}){3}\b`)

func (d *DDNS) publicIP(ctx context.Context) (string, error) {
	if d.ExternalIP != nil {
		if ip := net.ParseIP(d.ExternalIP()); ip != nil && ip.To4() != nil && !CGNAT(ip) {
			return ip.String(), nil
		}
	}
	echo := d.IPEcho
	if echo == "" {
		echo = "https://api.ipify.org"
	}
	req, _ := http.NewRequestWithContext(ctx, "GET", echo, nil)
	resp, err := d.http().Do(req)
	if err != nil {
		return "", fmt.Errorf("couldn't look up your internet address: %w", err)
	}
	defer resp.Body.Close()
	b, _ := io.ReadAll(io.LimitReader(resp.Body, 256))
	ip := ipv4RE.FindString(string(b))
	if net.ParseIP(ip) == nil {
		return "", errors.New("couldn't look up your internet address")
	}
	return ip, nil
}

// Once checks the address and updates the record if it changed.
func (d *DDNS) Once(ctx context.Context) {
	ip, err := d.publicIP(ctx)
	if err == nil {
		d.mu.Lock()
		same := d.st.IP == ip && d.st.Error == "" && time.Since(d.st.Updated) < 24*time.Hour
		d.mu.Unlock()
		if same {
			return
		}
		switch d.Cfg.Provider {
		case "duckdns":
			err = d.duck(ctx, ip)
		case "cloudflare":
			err = d.cloudflare(ctx, ip)
		default:
			return
		}
	}
	d.mu.Lock()
	defer d.mu.Unlock()
	if err != nil {
		d.st.Error = err.Error()
		if d.Log != nil {
			d.Log("[ddns] " + err.Error())
		}
		return
	}
	if d.Log != nil && d.st.IP != ip {
		d.Log(fmt.Sprintf("[ddns] %s → %s", d.name(), ip))
	}
	d.st.IP, d.st.Updated, d.st.Error = ip, time.Now(), ""
}

func (d *DDNS) duck(ctx context.Context, ip string) error {
	base := d.DuckURL
	if base == "" {
		base = "https://www.duckdns.org/update"
	}
	q := url.Values{"domains": {strings.TrimSuffix(strings.ToLower(d.Cfg.DuckDNSDomain), ".duckdns.org")}, "token": {d.Cfg.DuckDNSToken}, "ip": {ip}}
	req, _ := http.NewRequestWithContext(ctx, "GET", base+"?"+q.Encode(), nil)
	resp, err := d.http().Do(req)
	if err != nil {
		return fmt.Errorf("DuckDNS: %w", err)
	}
	defer resp.Body.Close()
	b, _ := io.ReadAll(io.LimitReader(resp.Body, 64))
	if strings.TrimSpace(string(b)) != "OK" {
		return errors.New("DuckDNS refused the update — check the subdomain and token")
	}
	return nil
}

func (d *DDNS) cf(ctx context.Context, method, path string, body any, out any) error {
	base := d.CloudflareAPI
	if base == "" {
		base = "https://api.cloudflare.com/client/v4"
	}
	var rdr io.Reader
	if body != nil {
		b, _ := json.Marshal(body)
		rdr = bytes.NewReader(b)
	}
	req, _ := http.NewRequestWithContext(ctx, method, base+path, rdr)
	req.Header.Set("Authorization", "Bearer "+d.Cfg.CloudflareToken)
	req.Header.Set("Content-Type", "application/json")
	resp, err := d.http().Do(req)
	if err != nil {
		return fmt.Errorf("Cloudflare: %w", err)
	}
	defer resp.Body.Close()
	var env struct {
		Success bool                       `json:"success"`
		Errors  []struct{ Message string } `json:"errors"`
		Result  json.RawMessage            `json:"result"`
	}
	if err := json.NewDecoder(io.LimitReader(resp.Body, 1<<20)).Decode(&env); err != nil {
		return fmt.Errorf("Cloudflare: unexpected reply (%d)", resp.StatusCode)
	}
	if !env.Success {
		msg := fmt.Sprintf("HTTP %d", resp.StatusCode)
		if len(env.Errors) > 0 {
			msg = env.Errors[0].Message
		}
		return fmt.Errorf("Cloudflare: %s", msg)
	}
	if out != nil {
		return json.Unmarshal(env.Result, out)
	}
	return nil
}

var hexID = regexp.MustCompile(`^[0-9a-f]{32}$`)

func (d *DDNS) cloudflare(ctx context.Context, ip string) error {
	zone := strings.TrimSpace(d.Cfg.CloudflareZone)
	if !hexID.MatchString(zone) {
		var zones []struct{ ID string }
		if err := d.cf(ctx, "GET", "/zones?name="+url.QueryEscape(zone), nil, &zones); err != nil {
			return err
		}
		if len(zones) == 0 {
			return fmt.Errorf("Cloudflare: zone %s not found (the token needs Zone:Read and DNS:Edit)", zone)
		}
		zone = zones[0].ID
	}
	name := strings.TrimSpace(d.Cfg.CloudflareRecord)
	var recs []struct {
		ID      string `json:"id"`
		Content string `json:"content"`
	}
	if err := d.cf(ctx, "GET", "/zones/"+zone+"/dns_records?type=A&name="+url.QueryEscape(name), nil, &recs); err != nil {
		return err
	}
	// Proxied (orange-cloud) records would hide the port from eBay/Let's Encrypt: keep it DNS-only.
	body := map[string]any{"type": "A", "name": name, "content": ip, "ttl": 120, "proxied": false}
	if len(recs) == 0 {
		return d.cf(ctx, "POST", "/zones/"+zone+"/dns_records", body, nil)
	}
	if recs[0].Content == ip {
		return nil
	}
	return d.cf(ctx, "PUT", "/zones/"+zone+"/dns_records/"+recs[0].ID, body, nil)
}
