package srvcore

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net"
	"net/http"
	"os"
	"path/filepath"
	"sort"
	"strings"
	"sync"
	"time"
)

// Status is written to status.json for the manager window.
type Status struct {
	Version   string     `json:"version"`
	Running   bool       `json:"running"`
	Started   time.Time  `json:"started"`
	Updated   time.Time  `json:"updated"`
	App       AppState   `json:"app"`
	LANURLs   []string   `json:"lan_urls"`
	PublicURL string     `json:"public_url,omitempty"`
	Listeners []Listener `json:"listeners"`
	Cert      *CertInfo  `json:"cert,omitempty"`
	UPnP      UPnPStatus `json:"upnp"`
	DDNS      DDNSStatus `json:"ddns"`
	Config    string     `json:"config_error,omitempty"`
}

type Listener struct {
	Addr    string `json:"addr"`
	Purpose string `json:"purpose"`
	Error   string `json:"error,omitempty"`
}

type Runner struct {
	Paths   Paths
	Python  string
	AppDir  string
	Logger  io.Writer
	certs   *certSource
	upnp    *UPnP
	ddns    *DDNS
	sup     *Supervisor
	started time.Time
	lmu     sync.Mutex
	lis     []Listener
	cfgErr  string
	cfg     Config
}

func (r *Runner) logf(format string, a ...any) {
	fmt.Fprintf(r.Logger, "%s %s\n", time.Now().Format(time.RFC3339), fmt.Sprintf(format, a...))
}

// Run serves until ctx is cancelled.
func (r *Runner) Run(ctx context.Context) error {
	if err := r.Paths.Ensure(); err != nil {
		return err
	}
	r.started = time.Now()
	cfg, err := LoadConfig(r.Paths)
	if err == nil {
		err = cfg.Validate()
	}
	if err != nil {
		r.cfgErr = err.Error()
		r.logf("[config] %s — using safe defaults (LAN only)", err)
		cfg = Default()
	}
	r.cfg = cfg
	appLog := NewRotating(filepath.Join(r.Paths.Logs(), "flipdesk.log"), 5<<20, 3)
	defer appLog.Close()
	r.sup = &Supervisor{Paths: r.Paths, Python: r.Python, AppDir: r.AppDir, Port: cfg.AppPort, Log: appLog,
		Env: func() []string { return r.appEnv(cfg) }}

	ctx, cancel := context.WithCancel(ctx)
	defer cancel()
	var wg sync.WaitGroup
	servers := r.listen(ctx, cfg)

	wg.Add(1)
	go func() { defer wg.Done(); r.sup.Run(ctx) }()

	if cfg.UPnP.Enabled && cfg.HTTPS.Mode != "off" {
		want := []Mapping{{External: cfg.UPnP.ExternalPort, Internal: cfg.HTTPS.Port, Purpose: "HTTPS"}}
		if cfg.UPnP.ForwardHTTP && cfg.HTTPS.HTTPPort > 0 {
			want = append(want, Mapping{External: 80, Internal: cfg.HTTPS.HTTPPort, Purpose: "HTTP (certificates)"})
		}
		r.upnp = &UPnP{Want: want, Log: func(s string) { r.logf("%s", s) }}
		wg.Add(1)
		go func() { defer wg.Done(); r.upnp.Run(ctx) }()
	}
	if cfg.DDNS.Provider != "none" {
		r.ddns = &DDNS{Cfg: cfg.DDNS, Log: func(s string) { r.logf("%s", s) }, ExternalIP: func() string {
			if r.upnp != nil {
				return r.upnp.Status().ExternalIP
			}
			return ""
		}}
		wg.Add(1)
		go func() { defer wg.Done(); time.Sleep(10 * time.Second); r.ddns.Run(ctx) }()
	}
	if r.certs != nil && cfg.HTTPS.Mode == "acme" {
		go func() { // get the certificate as soon as the ports and DNS are likely ready
			time.Sleep(30 * time.Second)
			for i := 0; ctx.Err() == nil; i++ {
				if r.certs.Info().NotAfter.After(time.Now().Add(24 * time.Hour)) {
					return
				}
				c, cancelOne := context.WithTimeout(ctx, 3*time.Minute)
				err := r.certs.Obtain(c)
				cancelOne()
				if err == nil {
					r.logf("[https] certificate ready for %s", cfg.HTTPS.Domain)
					return
				}
				r.logf("[https] %s", friendlyACME(err))
				sleep(ctx, time.Duration(min(60, 5*(i+1)))*time.Minute)
			}
		}()
	}
	wg.Add(1)
	go func() { defer wg.Done(); r.statusLoop(ctx) }()
	r.logf("[server] FlipDesk Server %s started (LAN port %d, HTTPS %s, UPnP %v)", Version, cfg.LANPort, cfg.HTTPS.Mode, cfg.UPnP.Enabled)

	<-ctx.Done()
	shut, c2 := context.WithTimeout(context.Background(), 5*time.Second)
	defer c2()
	for _, s := range servers {
		_ = s.Shutdown(shut)
	}
	wg.Wait()
	r.writeStatus(false)
	r.logf("[server] stopped")
	return nil
}

func (r *Runner) appEnv(cfg Config) []string {
	env := os.Environ()
	set := map[string]string{
		"DATA_DIR": r.Paths.Data(), "CONFIG_DIR": r.Paths.AppConfig(), "PYTHONUTF8": "1",
		"PYTHONDONTWRITEBYTECODE": "1", "PYTHONUNBUFFERED": "1", "FLIPDESK_HOST": "windows-server",
	}
	if cfg.Timezone != "" {
		set["TZ"] = cfg.Timezone
	}
	if pub := cfg.PublicBase(); pub != "" {
		set["PUBLIC_URL"] = pub
	}
	for k, v := range cfg.Env {
		set[strings.ToUpper(k)] = v
	}
	out := env[:0:0]
	for _, kv := range env {
		k := strings.SplitN(kv, "=", 2)[0]
		if _, over := set[strings.ToUpper(k)]; !over {
			out = append(out, kv)
		}
	}
	keys := make([]string, 0, len(set))
	for k := range set {
		keys = append(keys, k)
	}
	sort.Strings(keys)
	for _, k := range keys {
		out = append(out, k+"="+set[k])
	}
	return out
}

func (r *Runner) addListener(l Listener) {
	r.lmu.Lock()
	defer r.lmu.Unlock()
	r.lis = append(r.lis, l)
}

func (r *Runner) serve(ctx context.Context, addr, purpose string, h http.Handler, tlsCfg func() *http.Server) *http.Server {
	srv := &http.Server{Addr: addr, Handler: h, ReadHeaderTimeout: 15 * time.Second, IdleTimeout: 120 * time.Second}
	if tlsCfg != nil {
		srv = tlsCfg()
	}
	ln, err := net.Listen("tcp", addr)
	if err != nil {
		msg := err.Error()
		if strings.Contains(msg, "address already in use") || strings.Contains(msg, "Only one usage") {
			msg = fmt.Sprintf("Port %s is used by another program (IIS, Skype, another web server…). Stop it or pick another port.", addr)
		}
		r.addListener(Listener{Addr: addr, Purpose: purpose, Error: msg})
		r.logf("[listen] %s: %s", addr, msg)
		return srv
	}
	r.addListener(Listener{Addr: addr, Purpose: purpose})
	go func() {
		var err error
		if srv.TLSConfig != nil {
			err = srv.ServeTLS(ln, "", "")
		} else {
			err = srv.Serve(ln)
		}
		if err != nil && !errors.Is(err, http.ErrServerClosed) {
			r.logf("[listen] %s stopped: %s", addr, err)
		}
	}()
	return srv
}

func (r *Runner) listen(ctx context.Context, cfg Config) []*http.Server {
	var servers []*http.Server
	lanProxy := newProxy(cfg.AppPort, "http")
	servers = append(servers, r.serve(ctx, fmt.Sprintf("%s:%d", cfg.BindLAN, cfg.LANPort), "LAN (http)", lanProxy, nil))
	if cfg.HTTPS.Mode == "off" {
		return servers
	}
	cs, err := newCertSource(cfg.HTTPS, r.Paths)
	if err != nil {
		r.addListener(Listener{Addr: fmt.Sprintf(":%d", cfg.HTTPS.Port), Purpose: "HTTPS", Error: err.Error()})
		r.logf("[https] %s", err)
		return servers
	}
	r.certs = cs
	pub := newProxy(cfg.AppPort, "https")
	filtered := http.HandlerFunc(func(w http.ResponseWriter, req *http.Request) {
		if !Allowed(cfg.Exposure, req) {
			w.Header().Set("Content-Type", "text/html; charset=utf-8")
			w.WriteHeader(http.StatusForbidden)
			_, _ = io.WriteString(w, blockedPage)
			return
		}
		pub.ServeHTTP(w, req)
	})
	servers = append(servers, r.serve(ctx, fmt.Sprintf(":%d", cfg.HTTPS.Port), "HTTPS (internet)", nil, func() *http.Server {
		return &http.Server{Addr: fmt.Sprintf(":%d", cfg.HTTPS.Port), Handler: securityHeaders(filtered, cfg.HTTPS.Mode == "acme"),
			TLSConfig: cs.TLSConfig(), ReadHeaderTimeout: 15 * time.Second, IdleTimeout: 120 * time.Second}
	}))
	if cfg.HTTPS.HTTPPort > 0 {
		redirect := http.HandlerFunc(func(w http.ResponseWriter, req *http.Request) {
			host := req.Host
			if h, _, err := net.SplitHostPort(host); err == nil {
				host = h
			}
			if cfg.HTTPS.Domain != "" {
				host = cfg.HTTPS.Domain
			}
			target := "https://" + host
			if p := cfg.HTTPS.Port; p != 443 && !cfg.UPnP.Enabled {
				target += fmt.Sprintf(":%d", p)
			} else if cfg.UPnP.Enabled && cfg.UPnP.ExternalPort != 443 {
				target += fmt.Sprintf(":%d", cfg.UPnP.ExternalPort)
			}
			http.Redirect(w, req, target+req.URL.RequestURI(), http.StatusMovedPermanently)
		})
		var h http.Handler = redirect
		if cs.acme != nil {
			h = cs.acme.HTTPHandler(redirect) // answers /.well-known/acme-challenge/
		}
		servers = append(servers, r.serve(ctx, fmt.Sprintf(":%d", cfg.HTTPS.HTTPPort), "HTTP → HTTPS", h, nil))
	}
	return servers
}

// ObtainCertificate is used by the manager's "Get certificate now" button (via the control file).
func (r *Runner) ObtainCertificate(ctx context.Context) error {
	if r.certs == nil {
		return errors.New("HTTPS isn't on")
	}
	return r.certs.Obtain(ctx)
}

func (r *Runner) statusLoop(ctx context.Context) {
	t := time.NewTicker(3 * time.Second)
	defer t.Stop()
	for {
		r.writeStatus(true)
		r.checkControl(ctx)
		select {
		case <-ctx.Done():
			return
		case <-t.C:
		}
	}
}

// checkControl lets the manager ask the service for one-off actions without a
// network API: it drops a file named control.json into the data root.
func (r *Runner) checkControl(ctx context.Context) {
	p := filepath.Join(r.Paths.Root, "control.json")
	b, err := os.ReadFile(p)
	if err != nil {
		return
	}
	_ = os.Remove(p)
	var c struct{ Action string }
	_ = json.Unmarshal(b, &c)
	switch c.Action {
	case "obtain-cert":
		go func() {
			cc, cancel := context.WithTimeout(ctx, 3*time.Minute)
			defer cancel()
			if err := r.ObtainCertificate(cc); err != nil {
				r.logf("[https] %s", friendlyACME(err))
			} else {
				r.logf("[https] certificate ready")
			}
		}()
	case "upnp-refresh":
		if r.upnp != nil {
			go r.upnp.refresh(ctx)
		}
	case "ddns-refresh":
		if r.ddns != nil {
			go r.ddns.Once(ctx)
		}
	}
}

func (r *Runner) Snapshot(running bool) Status {
	st := Status{Version: Version, Running: running, Started: r.started, Updated: time.Now(), Config: r.cfgErr}
	if r.sup != nil {
		st.App = r.sup.State()
	}
	for _, ip := range LANAddrs() {
		st.LANURLs = append(st.LANURLs, fmt.Sprintf("http://%s:%d", ip, r.cfg.LANPort))
	}
	if h, err := os.Hostname(); err == nil {
		st.LANURLs = append(st.LANURLs, fmt.Sprintf("http://%s:%d", strings.ToLower(h), r.cfg.LANPort))
	}
	st.PublicURL = r.cfg.PublicBase()
	r.lmu.Lock()
	st.Listeners = append([]Listener(nil), r.lis...)
	r.lmu.Unlock()
	if r.certs != nil {
		ci := r.certs.Info()
		st.Cert = &ci
	}
	if r.upnp != nil {
		st.UPnP = r.upnp.Status()
	} else {
		st.UPnP = UPnPStatus{State: "off"}
	}
	if r.ddns != nil {
		st.DDNS = r.ddns.Status()
	} else {
		st.DDNS = DDNSStatus{Provider: "none"}
	}
	return st
}

func (r *Runner) writeStatus(running bool) {
	b, _ := json.MarshalIndent(r.Snapshot(running), "", "  ")
	tmp := r.Paths.StatusFile() + ".tmp"
	if os.WriteFile(tmp, b, 0o644) == nil {
		_ = os.Rename(tmp, r.Paths.StatusFile())
	}
}

// ReadStatus is used by the manager.
func ReadStatus(p Paths) (Status, error) {
	var st Status
	b, err := os.ReadFile(p.StatusFile())
	if err != nil {
		return st, err
	}
	err = json.Unmarshal(b, &st)
	return st, err
}

// RequestAction asks the running service to do something (see checkControl).
func RequestAction(p Paths, action string) error {
	b, _ := json.Marshal(map[string]string{"Action": action})
	return os.WriteFile(filepath.Join(p.Root, "control.json"), b, 0o644)
}

// ------------------------------------------------------------------ logs

// Rotating is a small size-based rotating log file.
type Rotating struct {
	path string
	max  int64
	keep int
	mu   sync.Mutex
	f    *os.File
	size int64
}

func NewRotating(path string, max int64, keep int) *Rotating {
	r := &Rotating{path: path, max: max, keep: keep}
	r.open()
	return r
}

func (r *Rotating) open() {
	f, err := os.OpenFile(r.path, os.O_CREATE|os.O_APPEND|os.O_WRONLY, 0o644)
	if err != nil {
		return
	}
	r.f = f
	if st, err := f.Stat(); err == nil {
		r.size = st.Size()
	}
}

func (r *Rotating) Write(p []byte) (int, error) {
	r.mu.Lock()
	defer r.mu.Unlock()
	if r.f == nil {
		return len(p), nil
	}
	if r.size+int64(len(p)) > r.max {
		r.f.Close()
		for i := r.keep - 1; i >= 1; i-- {
			_ = os.Rename(fmt.Sprintf("%s.%d", r.path, i), fmt.Sprintf("%s.%d", r.path, i+1))
		}
		_ = os.Rename(r.path, r.path+".1")
		r.size = 0
		r.open()
		if r.f == nil {
			return len(p), nil
		}
	}
	n, err := r.f.Write(p)
	r.size += int64(n)
	return n, err
}

func (r *Rotating) Close() error {
	r.mu.Lock()
	defer r.mu.Unlock()
	if r.f != nil {
		return r.f.Close()
	}
	return nil
}

// Tail returns the last n lines of a log file.
func Tail(path string, n int) string {
	f, err := os.Open(path)
	if err != nil {
		return ""
	}
	defer f.Close()
	st, _ := f.Stat()
	size := st.Size()
	start := size - 256*1024
	if start < 0 {
		start = 0
	}
	_, _ = f.Seek(start, io.SeekStart)
	b, _ := io.ReadAll(f)
	lines := strings.Split(strings.TrimRight(string(b), "\n"), "\n")
	if len(lines) > n {
		lines = lines[len(lines)-n:]
	}
	return strings.Join(lines, "\n")
}
