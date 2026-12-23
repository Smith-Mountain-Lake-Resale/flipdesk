// FlipDesk for Windows: the offline-capable FlipDesk app in a native window.
// The UI (shared-app) is served from a fixed loopback address so its local
// database (IndexedDB inside the app's own WebView2 profile) is stable; all
// requests to your FlipDesk server go through this process (see bridge.go).
package main

import (
	"crypto/rand"
	"encoding/hex"
	"errors"
	"fmt"
	"io/fs"
	"net"
	"net/http"
	"os"
	"path/filepath"
	"runtime"
	"strings"

	sharedapp "github.com/Smith-Mountain-Lake-Resale/flipdesk/native/shared-app"
)

var AppVersion = "1.9.0"

const defaultPort = 47811 // the app's origin - keep it stable or the local database looks empty

func dataDir() string {
	if runtime.GOOS == "windows" {
		if d := os.Getenv("LOCALAPPDATA"); d != "" {
			return filepath.Join(d, "FlipDesk")
		}
	}
	h, _ := os.UserHomeDir()
	return filepath.Join(h, ".flipdesk-client")
}

// serveUI starts the loopback web server for the embedded app.
func serveUI(port int) (string, error) {
	sub, _ := fs.Sub(sharedapp.FS, ".")
	files := http.FileServer(http.FS(sub))
	mux := http.NewServeMux()
	mux.Handle("/", http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		// Only our own window should load this; refuse other sites framing/fetching it.
		if h := r.Host; !strings.HasPrefix(h, "127.0.0.1:") {
			http.Error(w, "forbidden", 403)
			return
		}
		w.Header().Set("Cache-Control", "no-cache")
		w.Header().Set("X-Frame-Options", "DENY")
		w.Header().Set("Cross-Origin-Resource-Policy", "same-origin")
		files.ServeHTTP(w, r)
	}))
	ln, err := net.Listen("tcp", fmt.Sprintf("127.0.0.1:%d", port))
	if err != nil {
		return "", fmt.Errorf("port %d on this computer is used by another program, so FlipDesk can't open. Close that program and try again (%v)", port, err)
	}
	go func() { _ = http.Serve(ln, mux) }()
	return fmt.Sprintf("http://%s/index.html", ln.Addr().String()), nil
}

func newBridge() *Bridge {
	dir := dataDir()
	_ = os.MkdirAll(dir, 0o755)
	return &Bridge{
		Pins:    LoadPins(filepath.Join(dir, "trusted-servers.json")),
		Version: AppVersion,
	}
}

func randomHex(n int) string {
	b := make([]byte, n)
	_, _ = rand.Read(b)
	return hex.EncodeToString(b)
}

var errAlreadyRunning = errors.New("already running")

func main() {
	if err := run(); err != nil && !errors.Is(err, errAlreadyRunning) {
		fmt.Fprintln(os.Stderr, "FlipDesk:", err)
		showError(err.Error())
		os.Exit(1)
	}
}
