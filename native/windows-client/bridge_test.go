package main

import (
	"encoding/base64"
	"encoding/json"
	"io"
	"net/http"
	"net/http/httptest"
	"path/filepath"
	"strings"
	"testing"
)

func call(t *testing.T, b *Bridge, req map[string]any) httpResp {
	t.Helper()
	j, _ := json.Marshal(req)
	var out httpResp
	if err := json.Unmarshal([]byte(b.HTTP(string(j))), &out); err != nil {
		t.Fatal(err)
	}
	return out
}

func TestBridge(t *testing.T) {
	srv := httptest.NewTLSServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		switch r.URL.Path {
		case "/api/v1/server":
			w.Header().Set("Content-Type", "application/json")
			io.WriteString(w, `{"app":"FlipDesk","api":1,"auth":"`+r.Header.Get("Authorization")+`"}`)
		case "/upload":
			b, _ := io.ReadAll(r.Body)
			io.WriteString(w, r.Header.Get("Content-Type")+"|"+string(b))
		case "/bin":
			w.Write([]byte{0, 1, 2, 255})
		}
	}))
	defer srv.Close()

	dir := t.TempDir()
	b := &Bridge{Pins: LoadPins(filepath.Join(dir, "pins.json")), Version: "test"}

	// self-signed server: untrusted until the user trusts the fingerprint
	r := call(t, b, map[string]any{"method": "GET", "url": srv.URL + "/api/v1/server"})
	if r.Cert == nil || !r.Cert.Untrusted || len(r.Cert.Fingerprint) != 64 || r.Cert.Host != "127.0.0.1" {
		t.Fatalf("expected untrusted cert: %+v %+v", r, r.Cert)
	}
	if !b.Trust(r.Cert.Host, r.Cert.Fingerprint) {
		t.Fatal("trust failed")
	}
	r = call(t, b, map[string]any{"method": "GET", "url": srv.URL + "/api/v1/server", "headers": map[string]string{"Authorization": "Bearer abc"}})
	if r.Status != 200 || !strings.Contains(r.Body, `"auth":"Bearer abc"`) || r.Headers["content-type"] != "application/json" {
		t.Fatalf("trusted request: %+v", r)
	}
	// the pin survives a restart
	b2 := &Bridge{Pins: LoadPins(filepath.Join(dir, "pins.json")), Version: "test"}
	if r := call(t, b2, map[string]any{"method": "GET", "url": srv.URL + "/api/v1/server"}); r.Status != 200 {
		t.Fatalf("pin not persisted: %+v", r)
	}

	// binary upload and download
	payload := base64.StdEncoding.EncodeToString([]byte("PNGDATA"))
	r = call(t, b, map[string]any{"method": "PUT", "url": srv.URL + "/upload", "body_b64": payload,
		"headers": map[string]string{"Content-Type": "multipart/form-data; boundary=x"}})
	if r.Body != "multipart/form-data; boundary=x|PNGDATA" {
		t.Fatalf("upload: %+v", r)
	}
	r = call(t, b, map[string]any{"method": "GET", "url": srv.URL + "/bin", "response": "base64"})
	if raw, _ := base64.StdEncoding.DecodeString(r.BodyB64); string(raw) != string([]byte{0, 1, 2, 255}) {
		t.Fatalf("download: %+v", r)
	}

	// junk addresses and offline servers give readable errors
	if r := call(t, b, map[string]any{"method": "GET", "url": "file:///etc/passwd"}); r.Error != "invalid server address" {
		t.Fatalf("file url: %+v", r)
	}
	if r := call(t, b, map[string]any{"method": "GET", "url": "http://127.0.0.1:1/x"}); r.Status != 0 || !strings.Contains(r.Error, "refused") {
		t.Fatalf("offline: %+v", r)
	}
	if b.OpenExternal("javascript:alert(1)") {
		t.Fatal("non-web url opened")
	}
	var info map[string]string
	_ = json.Unmarshal([]byte(b.Info()), &info)
	if info["platform"] != "windows" || info["device_name"] == "" {
		t.Fatalf("info: %v", info)
	}
}

func TestServeUI(t *testing.T) {
	url, err := serveUI(0)
	if err != nil {
		t.Fatal(err)
	}
	base := strings.TrimSuffix(url, "index.html")
	for path, mime := range map[string]string{"index.html": "text/html", "js/ui.js": "javascript", "app.css": "text/css", "vendor/jsQR.js": "javascript"} {
		resp, err := http.Get(base + path)
		if err != nil || resp.StatusCode != 200 || !strings.Contains(resp.Header.Get("Content-Type"), mime) {
			t.Fatalf("%s: %v %v %s", path, err, resp.StatusCode, resp.Header.Get("Content-Type"))
		}
		resp.Body.Close()
	}
	resp, _ := http.Get(base + "embed.go")
	if resp.StatusCode != 404 {
		t.Fatal("source file served")
	}
	req, _ := http.NewRequest("GET", base+"index.html", nil)
	req.Host = "evil.example"
	resp, _ = http.DefaultClient.Do(req)
	if resp.StatusCode != 403 {
		t.Fatalf("foreign Host allowed: %d", resp.StatusCode)
	}
}
