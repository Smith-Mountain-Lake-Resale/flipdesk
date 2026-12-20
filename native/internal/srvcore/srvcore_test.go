package srvcore

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"sync"
	"testing"

	"github.com/huin/goupnp"
)

func TestConfigValidation(t *testing.T) {
	c := Default()
	if err := c.Validate(); err != nil {
		t.Fatalf("defaults invalid: %v", err)
	}
	c.UPnP.Enabled = true
	if err := c.Validate(); err == nil || !strings.Contains(err.Error(), "HTTPS") {
		t.Fatalf("UPnP without HTTPS accepted: %v", err)
	}
	c.HTTPS.Mode = "acme"
	if err := c.Validate(); err == nil {
		t.Fatal("ACME without domain accepted")
	}
	c.HTTPS.Domain = " HTTPS://Flip.Example.com/ "
	if err := c.Validate(); err != nil {
		t.Fatal(err)
	}
	if c.HTTPS.Domain != "flip.example.com" {
		t.Fatalf("domain not normalised: %q", c.HTTPS.Domain)
	}
	if got := c.PublicBase(); got != "https://flip.example.com" {
		t.Fatalf("public base %q", got)
	}
	c.UPnP.ExternalPort = 8443
	if got := c.PublicBase(); got != "https://flip.example.com:8443" {
		t.Fatalf("public base with external port %q", got)
	}
	c.HTTPS.Port = c.LANPort
	if err := c.Validate(); err == nil {
		t.Fatal("port clash accepted")
	}
	c = Default()
	c.DDNS.Provider = "duckdns"
	if err := c.Validate(); err == nil {
		t.Fatal("duckdns without token accepted")
	}
}

func TestConfigRoundTrip(t *testing.T) {
	p := Paths{Root: t.TempDir()}
	_ = p.Ensure()
	c := Default()
	c.Timezone = "America/New_York"
	c.Env["DB_TYPE"] = "postgres"
	if err := SaveConfig(p, c); err != nil {
		t.Fatal(err)
	}
	back, err := LoadConfig(p)
	if err != nil || back.Timezone != "America/New_York" || back.Env["DB_TYPE"] != "postgres" {
		t.Fatalf("round trip: %v %+v", err, back)
	}
	_ = os.WriteFile(p.ConfigFile(), []byte("{nope"), 0o600)
	if _, err := LoadConfig(p); err == nil {
		t.Fatal("broken config not reported")
	}
}

func req(remote, path string) *http.Request {
	r := httptest.NewRequest("GET", path, nil)
	r.RemoteAddr = remote
	return r
}

func TestExposureFilter(t *testing.T) {
	pub := "203.0.113.9:5555"
	cases := []struct {
		exp, remote, path string
		want              bool
	}{
		{"ebay", pub, "/ebay/account-deletion", true},
		{"ebay", pub, "/ebay/account-deletion?challenge_code=x", true},
		{"ebay", pub, "/ebay/callback?code=1", true},
		{"ebay", pub, "/privacy", true},
		{"ebay", pub, "/static/app.css", true},
		{"ebay", pub, "/", false},
		{"ebay", pub, "/login", false},
		{"ebay", pub, "/ebay/connect", false},
		{"ebay", pub, "/settings/ebay", false},
		{"ebay", pub, "/api/v1/sync/state", false},
		{"apps", pub, "/api/v1/sync/state", true},
		{"apps", pub, "/inventory", false},
		{"all", pub, "/inventory", true},
		{"ebay", "192.168.1.20:4000", "/inventory", true},
		{"ebay", "127.0.0.1:4000", "/settings", true},
		{"ebay", "[::1]:4000", "/", true},
		{"ebay", "100.64.1.2:4000", "/", false}, // CGNAT range isn't "your network"
	}
	for _, c := range cases {
		if got := Allowed(c.exp, req(c.remote, c.path)); got != c.want {
			t.Errorf("Allowed(%s, %s, %s) = %v, want %v", c.exp, c.remote, c.path, got, c.want)
		}
	}
}

func TestCGNAT(t *testing.T) {
	for ip, want := range map[string]bool{"100.72.1.1": true, "10.0.0.1": true, "8.8.8.8": false, "73.12.4.5": false} {
		if got := CGNAT(parseIP(ip)); got != want {
			t.Errorf("CGNAT(%s)=%v", ip, got)
		}
	}
}

// ------------------------------------------------------------------ DDNS
func TestDuckDNS(t *testing.T) {
	var got string
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		switch r.URL.Path {
		case "/ip":
			io.WriteString(w, "198.51.100.7\n")
		case "/update":
			got = r.URL.RawQuery
			if r.URL.Query().Get("token") != "tok" {
				io.WriteString(w, "KO")
				return
			}
			io.WriteString(w, "OK")
		}
	}))
	defer srv.Close()
	d := &DDNS{Cfg: DDNSConfig{Provider: "duckdns", DuckDNSDomain: "myflip.duckdns.org", DuckDNSToken: "tok"},
		DuckURL: srv.URL + "/update", IPEcho: srv.URL + "/ip"}
	d.Once(context.Background())
	st := d.Status()
	if st.Error != "" || st.IP != "198.51.100.7" || !strings.Contains(got, "domains=myflip") || !strings.Contains(got, "ip=198.51.100.7") {
		t.Fatalf("duckdns: %+v %s", st, got)
	}
	d.Cfg.DuckDNSToken = "bad"
	d.st = DDNSStatus{}
	d.Once(context.Background())
	if d.Status().Error == "" {
		t.Fatal("bad token not reported")
	}
	// UPnP-provided address wins over the echo service; CGNAT addresses are ignored.
	d.Cfg.DuckDNSToken = "tok"
	d.st = DDNSStatus{}
	d.ExternalIP = func() string { return "203.0.113.50" }
	d.Once(context.Background())
	if d.Status().IP != "203.0.113.50" {
		t.Fatalf("external ip from upnp not used: %+v", d.Status())
	}
	d.st = DDNSStatus{}
	d.ExternalIP = func() string { return "100.64.3.3" }
	d.Once(context.Background())
	if d.Status().IP != "198.51.100.7" {
		t.Fatalf("cgnat ip used: %+v", d.Status())
	}
}

func TestCloudflare(t *testing.T) {
	var mu sync.Mutex
	records := map[string]string{} // id -> ip
	var lastBody map[string]any
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		mu.Lock()
		defer mu.Unlock()
		if r.Header.Get("Authorization") != "Bearer cft" {
			w.WriteHeader(403)
			io.WriteString(w, `{"success":false,"errors":[{"message":"Invalid API Token"}]}`)
			return
		}
		ok := func(v any) { b, _ := json.Marshal(map[string]any{"success": true, "result": v}); w.Write(b) }
		switch {
		case r.URL.Path == "/zones" && r.URL.Query().Get("name") == "example.com":
			ok([]map[string]string{{"id": strings.Repeat("a", 32)}})
		case strings.HasSuffix(r.URL.Path, "/dns_records") && r.Method == "GET":
			var out []map[string]string
			for id, ip := range records {
				out = append(out, map[string]string{"id": id, "content": ip})
			}
			ok(out)
		case strings.HasSuffix(r.URL.Path, "/dns_records") && r.Method == "POST":
			_ = json.NewDecoder(r.Body).Decode(&lastBody)
			records["rec1"] = lastBody["content"].(string)
			ok(map[string]string{"id": "rec1"})
		case strings.Contains(r.URL.Path, "/dns_records/rec1") && r.Method == "PUT":
			_ = json.NewDecoder(r.Body).Decode(&lastBody)
			records["rec1"] = lastBody["content"].(string)
			ok(map[string]string{"id": "rec1"})
		default:
			w.WriteHeader(404)
			io.WriteString(w, `{"success":false,"errors":[{"message":"nope"}]}`)
		}
	}))
	defer srv.Close()
	ip := "198.51.100.1"
	d := &DDNS{Cfg: DDNSConfig{Provider: "cloudflare", CloudflareToken: "cft", CloudflareZone: "example.com", CloudflareRecord: "flip.example.com"},
		CloudflareAPI: srv.URL, ExternalIP: func() string { return ip }}
	d.Once(context.Background())
	if d.Status().Error != "" || records["rec1"] != ip || lastBody["proxied"] != false {
		t.Fatalf("create: %+v %v %v", d.Status(), records, lastBody)
	}
	ip = "198.51.100.2"
	d.Once(context.Background())
	if records["rec1"] != "198.51.100.2" {
		t.Fatalf("update: %v", records)
	}
	d.Cfg.CloudflareToken = "wrong"
	d.st = DDNSStatus{}
	d.Once(context.Background())
	if !strings.Contains(d.Status().Error, "Invalid API Token") {
		t.Fatalf("token error: %+v", d.Status())
	}
}

// ------------------------------------------------------------------ UPnP mapping logic (fake router)
type fakeGW struct {
	mu        sync.Mutex
	maps      map[uint16]string
	reject    map[uint16]error
	permanent bool
	ext       string
}

func (f *fakeGW) AddPortMappingCtx(_ context.Context, _ string, ext uint16, _ string, in uint16, client string, _ bool, desc string, lease uint32) error {
	f.mu.Lock()
	defer f.mu.Unlock()
	if e := f.reject[ext]; e != nil {
		return e
	}
	if f.permanent && lease != 0 {
		return errors.New("SOAP fault: 725 OnlyPermanentLeasesSupported")
	}
	f.maps[ext] = fmt.Sprintf("%s:%d %s", client, in, desc)
	return nil
}
func (f *fakeGW) DeletePortMappingCtx(_ context.Context, _ string, ext uint16, _ string) error {
	f.mu.Lock()
	defer f.mu.Unlock()
	delete(f.maps, ext)
	return nil
}
func (f *fakeGW) GetExternalIPAddressCtx(context.Context) (string, error) { return f.ext, nil }
func (f *fakeGW) GetServiceClient() *goupnp.ServiceClient                 { return &goupnp.ServiceClient{} }

func TestUPnPMapping(t *testing.T) {
	gw := &fakeGW{maps: map[uint16]string{}, reject: map[uint16]error{80: errors.New("SOAP fault 718 ConflictInMappingEntry")}, permanent: true, ext: "73.1.2.3"}
	u := &UPnP{Want: []Mapping{{External: 443, Internal: 8443, Purpose: "HTTPS"}, {External: 80, Internal: 8080, Purpose: "HTTP"}}}
	u.gw = gw
	u.refresh(context.Background())
	st := u.Status()
	if st.State != "partial" || st.ExternalIP != "73.1.2.3" || st.CGNAT {
		t.Fatalf("status: %+v", st)
	}
	if !strings.Contains(gw.maps[443], ":8443 FlipDesk HTTPS") {
		t.Fatalf("443 not mapped (permanent-lease retry): %v", gw.maps)
	}
	if !strings.Contains(st.Mappings[1].Error, "already forwarded to another device") {
		t.Fatalf("friendly 718: %+v", st.Mappings[1])
	}
	u.unmapAll()
	if len(gw.maps) != 0 || u.Status().State != "off" {
		t.Fatalf("not cleaned up: %v", gw.maps)
	}
	gw.ext = "100.80.0.1"
	u.gw = gw
	u.refresh(context.Background())
	if !u.Status().CGNAT {
		t.Fatal("CGNAT not detected")
	}
}

// ------------------------------------------------------------------ logs & certs
func TestRotatingAndTail(t *testing.T) {
	dir := t.TempDir()
	p := filepath.Join(dir, "x.log")
	r := NewRotating(p, 200, 2)
	for i := 0; i < 40; i++ {
		fmt.Fprintf(r, "line %02d ................\n", i)
	}
	r.Close()
	if _, err := os.Stat(p + ".1"); err != nil {
		t.Fatal("no rotation")
	}
	if _, err := os.Stat(p + ".3"); err == nil {
		t.Fatal("kept too many")
	}
	if tail := Tail(p, 2); !strings.HasSuffix(tail, "line 39 ................") || strings.Count(tail, "\n") != 1 {
		t.Fatalf("tail: %q", tail)
	}
}

func TestSelfSigned(t *testing.T) {
	p := Paths{Root: t.TempDir()}
	_ = p.Ensure()
	cs, err := newCertSource(HTTPSConfig{Mode: "selfsigned", Domain: "flip.lan"}, p)
	if err != nil {
		t.Fatal(err)
	}
	info := cs.Info()
	if info.SHA256 == "" || !strings.HasPrefix(info.Subject, "FlipDesk Server") {
		t.Fatalf("info: %+v", info)
	}
	again, _ := newCertSource(HTTPSConfig{Mode: "selfsigned"}, p)
	if again.Info().SHA256 != info.SHA256 {
		t.Fatal("self-signed cert regenerated instead of reused")
	}
	if _, err := newCertSource(HTTPSConfig{Mode: "custom", CertFile: "/nope.pem", KeyFile: "/nope.key"}, p); err == nil {
		t.Fatal("missing custom cert accepted")
	}
}

func parseIP(s string) net.IP { return net.ParseIP(s) }
