// flipdesk-server runs FlipDesk on Windows.
//
//	flipdesk-server                       open FlipDesk Server Manager (Windows)
//	flipdesk-server service               (used by Windows to run the background service)
//	flipdesk-server install-service       register + start the service, add firewall rule
//	flipdesk-server uninstall-service     stop + remove the service and firewall rule
//	flipdesk-server run                   run in the foreground (console / development)
//	flipdesk-server manager -browser      manager in your browser instead of a window
package main

import (
	"context"
	"encoding/json"
	"flag"
	"fmt"
	"io"
	"net"
	"net/http"
	"os"
	"os/exec"
	"os/signal"
	"path/filepath"
	"runtime"
	"strings"
	"sync"

	"github.com/Smith-Mountain-Lake-Resale/flipdesk/native/internal/srvcore"
)

const serviceName = "FlipDeskServer"

func exeDir() string {
	exe, err := os.Executable()
	if err != nil {
		return "."
	}
	exe, _ = filepath.EvalSymlinks(exe)
	return filepath.Dir(exe)
}

func defaultRoot() string {
	if runtime.GOOS == "windows" {
		pd := os.Getenv("ProgramData")
		if pd == "" {
			pd = `C:\ProgramData`
		}
		return filepath.Join(pd, "FlipDesk Server")
	}
	if h, err := os.UserHomeDir(); err == nil {
		return filepath.Join(h, ".flipdesk-server")
	}
	return ".flipdesk-server"
}

func hostname() string { h, _ := os.Hostname(); return h }

type opts struct {
	paths  srvcore.Paths
	python string
	appDir string
}

func parseCommon(fs *flag.FlagSet, args []string) opts {
	root := fs.String("root", envOr("FLIPDESK_SERVER_ROOT", defaultRoot()), "data folder (database, settings, certificates, logs)")
	install := fs.String("install", exeDir(), "install folder (contains python\\ and app\\)")
	python := fs.String("python", "", "Python interpreter (default: bundled)")
	appDir := fs.String("appdir", "", "folder containing the FlipDesk `app` package (default: install folder)")
	_ = fs.Parse(args)
	o := opts{paths: srvcore.Paths{Install: *install, Root: *root}, python: *python, appDir: *appDir}
	if o.python == "" {
		o.python = srvcore.DefaultPython(*install)
	}
	if o.appDir == "" {
		o.appDir = *install
	}
	return o
}

func envOr(k, d string) string {
	if v := os.Getenv(k); v != "" {
		return v
	}
	return d
}

func newRunner(o opts, logw io.Writer) *srvcore.Runner {
	return &srvcore.Runner{Paths: o.paths, Python: o.python, AppDir: o.appDir, Logger: logw}
}

func main() {
	args := os.Args[1:]
	cmd := ""
	if len(args) > 0 && !strings.HasPrefix(args[0], "-") {
		cmd, args = args[0], args[1:]
	}
	var err error
	switch cmd {
	case "":
		if runtime.GOOS == "windows" && !isWindowsService() {
			err = runManagerWindow(parseCommon(flag.NewFlagSet("manager", flag.ExitOnError), args))
		} else if isWindowsService() {
			err = runService(parseCommon(flag.NewFlagSet("service", flag.ExitOnError), args))
		} else {
			fmt.Println("usage: flipdesk-server run | manager -browser")
		}
	case "service":
		err = runService(parseCommon(flag.NewFlagSet("service", flag.ExitOnError), args))
	case "run":
		err = runForeground(parseCommon(flag.NewFlagSet("run", flag.ExitOnError), args))
	case "manager":
		fs := flag.NewFlagSet("manager", flag.ExitOnError)
		browser := fs.Bool("browser", runtime.GOOS != "windows", "open the manager in a web browser")
		addr := fs.String("addr", "127.0.0.1:0", "listen address for -browser")
		dev := fs.Bool("dev", false, "dev mode: run the server inside this process instead of a Windows service")
		o := parseCommon(fs, args)
		if *browser {
			err = runManagerBrowser(o, *addr, *dev)
		} else {
			err = runManagerWindow(o)
		}
	case "install-service":
		err = installService(parseCommon(flag.NewFlagSet("install-service", flag.ExitOnError), args))
	case "uninstall-service":
		err = uninstallService(parseCommon(flag.NewFlagSet("uninstall-service", flag.ExitOnError), args))
	case "uninstall":
		silent := len(args) > 0 && strings.EqualFold(args[0], "/S")
		if silent {
			args = args[1:]
		}
		err = uninstall(parseCommon(flag.NewFlagSet("uninstall", flag.ExitOnError), args), silent)
	case "version":
		fmt.Println("FlipDesk Server", srvcore.Version)
	default:
		err = fmt.Errorf("unknown command %q", cmd)
	}
	if err != nil {
		fatal(err)
	}
}

func runForeground(o opts) error {
	if err := o.paths.Ensure(); err != nil {
		return err
	}
	logw := io.MultiWriter(os.Stdout, srvcore.NewRotating(filepath.Join(o.paths.Logs(), "server.log"), 5<<20, 3))
	ctx, cancel := signal.NotifyContext(context.Background(), os.Interrupt)
	defer cancel()
	return newRunner(o, logw).Run(ctx)
}

// ------------------------------------------------------------------ manager in a browser (dev / headless)
type devService struct {
	o      opts
	mu     sync.Mutex
	cancel context.CancelFunc
	done   chan struct{}
	logw   io.Writer
}

func (d *devService) State() string {
	d.mu.Lock()
	defer d.mu.Unlock()
	if d.cancel == nil {
		return "stopped"
	}
	return "running"
}

func (d *devService) Start() error {
	d.mu.Lock()
	defer d.mu.Unlock()
	if d.cancel != nil {
		return nil
	}
	ctx, cancel := context.WithCancel(context.Background())
	d.cancel, d.done = cancel, make(chan struct{})
	go func(done chan struct{}) { _ = newRunner(d.o, d.logw).Run(ctx); close(done) }(d.done)
	return nil
}

func (d *devService) Stop() error {
	d.mu.Lock()
	cancel, done := d.cancel, d.done
	d.cancel = nil
	d.mu.Unlock()
	if cancel != nil {
		cancel()
		<-done
	}
	return nil
}

type externalService struct{} // a service runs elsewhere (Windows service) - read-only state from status.json

func runManagerBrowser(o opts, addr string, dev bool) error {
	if err := o.paths.Ensure(); err != nil {
		return err
	}
	var svc ServiceControl
	if dev {
		svc = &devService{o: o, logw: srvcore.NewRotating(filepath.Join(o.paths.Logs(), "server.log"), 5<<20, 3)}
	} else {
		svc = platformService(o)
	}
	m := &Manager{Paths: o.paths, Svc: svc, OpenURL: openURL}
	token := randomToken()
	mux := http.NewServeMux()
	mux.HandleFunc("/", func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Query().Get("t") != token {
			http.Error(w, "open the address printed by flipdesk-server", 403)
			return
		}
		w.Header().Set("Content-Type", "text/html; charset=utf-8")
		w.Header().Set("Cache-Control", "no-store")
		_, _ = io.WriteString(w, strings.Replace(managerHTML, "/*RPC_TOKEN*/", fmt.Sprintf("window.__rpcToken=%q;", token), 1))
	})
	mux.HandleFunc("/rpc", func(w http.ResponseWriter, r *http.Request) {
		if r.Method != http.MethodPost || r.Header.Get("X-Token") != token {
			http.Error(w, "forbidden", 403)
			return
		}
		var req struct {
			Name string            `json:"name"`
			Args []json.RawMessage `json:"args"`
		}
		if err := json.NewDecoder(io.LimitReader(r.Body, 1<<20)).Decode(&req); err != nil {
			http.Error(w, "bad request", 400)
			return
		}
		res, err := m.Call(req.Name, req.Args)
		w.Header().Set("Content-Type", "application/json")
		if err != nil {
			_ = json.NewEncoder(w).Encode(map[string]string{"error": err.Error()})
			return
		}
		_ = json.NewEncoder(w).Encode(map[string]any{"result": res})
	})
	ln, err := net.Listen("tcp", addr)
	if err != nil {
		return err
	}
	url := fmt.Sprintf("http://%s/?t=%s", ln.Addr(), token)
	fmt.Println("FlipDesk Server Manager:", url)
	if dev {
		_ = svc.Start()
		defer svc.Stop()
	}
	go func() { _ = openURL(url) }()
	srv := &http.Server{Handler: mux}
	ctx, cancel := signal.NotifyContext(context.Background(), os.Interrupt)
	defer cancel()
	go func() { <-ctx.Done(); _ = srv.Close() }()
	if err := srv.Serve(ln); err != nil && err != http.ErrServerClosed {
		return err
	}
	return nil
}

func openURL(u string) error {
	var c *exec.Cmd
	switch runtime.GOOS {
	case "windows":
		c = exec.Command("rundll32", "url.dll,FileProtocolHandler", u)
	case "darwin":
		c = exec.Command("open", u)
	default:
		c = exec.Command("xdg-open", u)
	}
	return c.Start()
}
