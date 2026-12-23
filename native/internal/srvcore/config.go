// Package srvcore is the FlipDesk Windows server engine: it supervises the
// bundled Python app, fronts it with HTTP/HTTPS (Let's Encrypt, self-signed or
// your own certificate), forwards router ports with UPnP so eBay can reach the
// notification endpoint, and keeps a dynamic-DNS name pointed at you.
//
// The engine is platform-neutral (it runs on Linux for development and tests);
// windows-server adds the Windows service, manager window and installer.
package srvcore

import (
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"strings"
)

// Version is the FlipDesk release (repo VERSION file); the build sets it with -ldflags -X.
var Version = "1.9.0"

type HTTPSConfig struct {
	Mode     string `json:"mode"`      // off | acme | selfsigned | custom
	Domain   string `json:"domain"`    // public name, e.g. flip.example.com or me.duckdns.org
	Email    string `json:"email"`     // Let's Encrypt account email (expiry notices)
	Port     int    `json:"port"`      // HTTPS listen port (443)
	HTTPPort int    `json:"http_port"` // port 80 listener: ACME HTTP-01 + redirect to HTTPS (0 = off)
	CertFile string `json:"cert_file"` // custom mode
	KeyFile  string `json:"key_file"`  // custom mode
	Staging  bool   `json:"staging"`   // use Let's Encrypt staging (testing)
}

type UPnPConfig struct {
	Enabled      bool `json:"enabled"`
	ExternalPort int  `json:"external_port"` // router port forwarded to the HTTPS port (443)
	ForwardHTTP  bool `json:"forward_http"`  // also forward 80 (ACME HTTP-01 + redirect)
}

type DDNSConfig struct {
	Provider         string `json:"provider"` // none | duckdns | cloudflare
	DuckDNSDomain    string `json:"duckdns_domain"`
	DuckDNSToken     string `json:"duckdns_token"`
	CloudflareToken  string `json:"cloudflare_token"`
	CloudflareZone   string `json:"cloudflare_zone"`   // zone name (example.com) or id
	CloudflareRecord string `json:"cloudflare_record"` // full name (flip.example.com)
}

type Config struct {
	LANPort   int               `json:"lan_port"`   // plain HTTP for your network and the apps (8080)
	BindLAN   string            `json:"bind_lan"`   // 0.0.0.0 = every network adapter
	AppPort   int               `json:"app_port"`   // internal port of the Python app (loopback only)
	Timezone  string            `json:"timezone"`   // IANA name, e.g. America/New_York
	PublicURL string            `json:"public_url"` // override; normally derived from the HTTPS domain
	Exposure  string            `json:"exposure"`   // what the internet may reach: ebay | apps | all
	HTTPS     HTTPSConfig       `json:"https"`
	UPnP      UPnPConfig        `json:"upnp"`
	DDNS      DDNSConfig        `json:"ddns"`
	Env       map[string]string `json:"env"` // extra FlipDesk settings (DB_TYPE, …)
}

func Default() Config {
	return Config{
		LANPort: 8080, BindLAN: "0.0.0.0", AppPort: 18080, Timezone: "", Exposure: "ebay",
		HTTPS: HTTPSConfig{Mode: "off", Port: 443, HTTPPort: 80},
		UPnP:  UPnPConfig{Enabled: false, ExternalPort: 443, ForwardHTTP: true},
		DDNS:  DDNSConfig{Provider: "none"},
		Env:   map[string]string{},
	}
}

// Paths describes where things live. On Windows:
//
//	Install  C:\Program Files\FlipDesk Server       (exe, python\, app\)
//	Root     C:\ProgramData\FlipDesk Server         (data\, config\, certs\, logs\, server.json)
type Paths struct {
	Install string
	Root    string
}

func (p Paths) Data() string       { return filepath.Join(p.Root, "data") }
func (p Paths) AppConfig() string  { return filepath.Join(p.Root, "config") }
func (p Paths) Certs() string      { return filepath.Join(p.Root, "certs") }
func (p Paths) Logs() string       { return filepath.Join(p.Root, "logs") }
func (p Paths) ConfigFile() string { return filepath.Join(p.Root, "server.json") }
func (p Paths) StatusFile() string { return filepath.Join(p.Root, "status.json") }

func (p Paths) Ensure() error {
	for _, d := range []string{p.Root, p.Data(), p.AppConfig(), p.Certs(), p.Logs()} {
		if err := os.MkdirAll(d, 0o755); err != nil {
			return err
		}
	}
	return nil
}

func LoadConfig(p Paths) (Config, error) {
	c := Default()
	b, err := os.ReadFile(p.ConfigFile())
	if errors.Is(err, os.ErrNotExist) {
		return c, nil
	}
	if err != nil {
		return c, err
	}
	if err := json.Unmarshal(b, &c); err != nil {
		return Default(), fmt.Errorf("server.json is invalid: %w", err)
	}
	if c.Env == nil {
		c.Env = map[string]string{}
	}
	return c, nil
}

func SaveConfig(p Paths, c Config) error {
	if err := c.Validate(); err != nil {
		return err
	}
	b, _ := json.MarshalIndent(c, "", "  ")
	tmp := p.ConfigFile() + ".tmp"
	if err := os.WriteFile(tmp, b, 0o600); err != nil {
		return err
	}
	return os.Rename(tmp, p.ConfigFile())
}

func validPort(n int) bool { return n > 0 && n < 65536 }

func (c *Config) Validate() error {
	d := strings.ToLower(strings.TrimSpace(c.HTTPS.Domain))
	d = strings.TrimPrefix(strings.TrimPrefix(d, "https://"), "http://")
	c.HTTPS.Domain = strings.TrimRight(d, "/")
	if !validPort(c.LANPort) || !validPort(c.AppPort) {
		return errors.New("ports must be between 1 and 65535")
	}
	if c.LANPort == c.AppPort {
		return errors.New("the LAN port and the internal app port must differ")
	}
	switch c.Exposure {
	case "ebay", "apps", "all":
	default:
		return errors.New("exposure must be ebay, apps or all")
	}
	switch c.HTTPS.Mode {
	case "off", "selfsigned":
	case "acme":
		if c.HTTPS.Domain == "" || strings.ContainsAny(c.HTTPS.Domain, " /:") || !strings.Contains(c.HTTPS.Domain, ".") {
			return errors.New("Let's Encrypt needs a domain name (like flip.example.com) that points at your internet address")
		}
	case "custom":
		if c.HTTPS.CertFile == "" || c.HTTPS.KeyFile == "" {
			return errors.New("choose the certificate and key files")
		}
	default:
		return errors.New("unknown HTTPS mode")
	}
	if c.HTTPS.Mode != "off" {
		if !validPort(c.HTTPS.Port) || c.HTTPS.Port == c.LANPort || c.HTTPS.Port == c.AppPort {
			return errors.New("pick a free HTTPS port (normally 443)")
		}
		if c.HTTPS.HTTPPort != 0 && (!validPort(c.HTTPS.HTTPPort) || c.HTTPS.HTTPPort == c.LANPort || c.HTTPS.HTTPPort == c.HTTPS.Port) {
			return errors.New("pick a free port for HTTP redirects (normally 80) or 0 to turn it off")
		}
	}
	if c.UPnP.Enabled {
		if c.HTTPS.Mode == "off" {
			return errors.New("turn on HTTPS before forwarding ports: eBay only talks to HTTPS addresses")
		}
		if !validPort(c.UPnP.ExternalPort) {
			return errors.New("invalid external port")
		}
	}
	switch c.DDNS.Provider {
	case "none", "":
		c.DDNS.Provider = "none"
	case "duckdns":
		if c.DDNS.DuckDNSDomain == "" || c.DDNS.DuckDNSToken == "" {
			return errors.New("DuckDNS needs your subdomain and token")
		}
	case "cloudflare":
		if c.DDNS.CloudflareToken == "" || c.DDNS.CloudflareZone == "" || c.DDNS.CloudflareRecord == "" {
			return errors.New("Cloudflare needs an API token, the zone and the record name")
		}
	default:
		return errors.New("unknown dynamic DNS provider")
	}
	return nil
}

// PublicBase is the https address eBay and remote apps use ("" if none).
func (c Config) PublicBase() string {
	if c.PublicURL != "" {
		return strings.TrimRight(c.PublicURL, "/")
	}
	if c.HTTPS.Mode == "off" || c.HTTPS.Domain == "" {
		return ""
	}
	port := c.HTTPS.Port
	if c.UPnP.Enabled {
		port = c.UPnP.ExternalPort
	}
	if port == 443 {
		return "https://" + c.HTTPS.Domain
	}
	return fmt.Sprintf("https://%s:%d", c.HTTPS.Domain, port)
}
