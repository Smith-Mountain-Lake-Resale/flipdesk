package main

import (
	"context"
	_ "embed"
	"encoding/json"
	"errors"
	"fmt"
	"net"
	"net/http"
	"path/filepath"
	"strings"
	"time"

	"github.com/Smith-Mountain-Lake-Resale/flipdesk/native/internal/srvcore"
)

//go:embed manager.html
var managerHTML string

// ServiceControl starts/stops the background server. On Windows it talks to the
// Service Control Manager; in dev mode it runs the engine in this process.
type ServiceControl interface {
	State() string // running | stopped | starting | stopping | not_installed
	Start() error
	Stop() error
}

// Manager implements every action the manager window can call.
type Manager struct {
	Paths   srvcore.Paths
	Svc     ServiceControl
	OpenURL func(string) error
}

type mgrState struct {
	Service   string          `json:"service"`
	Status    *srvcore.Status `json:"status"`
	StatusAge float64         `json:"status_age"`
	Config    srvcore.Config  `json:"config"`
	Root      string          `json:"root"`
	Version   string          `json:"version"`
	Hostname  string          `json:"hostname"`
	LANIPs    []string        `json:"lan_ips"`
}

func (m *Manager) GetState() (mgrState, error) {
	cfg, err := srvcore.LoadConfig(m.Paths)
	st := mgrState{Service: m.Svc.State(), Config: cfg, Root: m.Paths.Root, Version: srvcore.Version}
	if s, e := srvcore.ReadStatus(m.Paths); e == nil {
		st.Status = &s
		st.StatusAge = time.Since(s.Updated).Seconds()
	}
	st.Hostname = hostname()
	for _, ip := range srvcore.LANAddrs() {
		st.LANIPs = append(st.LANIPs, ip.String())
	}
	return st, err
}

func (m *Manager) SaveConfig(raw string) (string, error) {
	cfg := srvcore.Default()
	if err := json.Unmarshal([]byte(raw), &cfg); err != nil {
		return "", fmt.Errorf("invalid settings: %w", err)
	}
	if err := srvcore.SaveConfig(m.Paths, cfg); err != nil {
		return "", err
	}
	if m.Svc.State() == "running" {
		if err := m.restart(); err != nil {
			return "", fmt.Errorf("settings saved, but restarting the service failed: %w", err)
		}
		return "Saved. The server restarted with the new settings.", nil
	}
	return "Saved. Start the server to use them.", nil
}

func (m *Manager) restart() error {
	if err := m.Svc.Stop(); err != nil && !strings.Contains(err.Error(), "not started") {
		return err
	}
	for i := 0; i < 40 && m.Svc.State() != "stopped"; i++ {
		time.Sleep(250 * time.Millisecond)
	}
	return m.Svc.Start()
}

func (m *Manager) Service(action string) (string, error) {
	switch action {
	case "start":
		return "Starting…", m.Svc.Start()
	case "stop":
		return "Stopping…", m.Svc.Stop()
	case "restart":
		return "Restarting…", m.restart()
	}
	return "", errors.New("unknown action")
}

func (m *Manager) Logs(which string, lines int) string {
	name := "server.log"
	if which == "app" {
		name = "flipdesk.log"
	}
	if lines <= 0 || lines > 2000 {
		lines = 300
	}
	return srvcore.Tail(filepath.Join(m.Paths.Logs(), name), lines)
}

func (m *Manager) Action(name string) error {
	switch name {
	case "obtain-cert", "upnp-refresh", "ddns-refresh":
		return srvcore.RequestAction(m.Paths, name)
	case "open-data":
		return m.OpenURL(m.Paths.Root)
	case "open-logs":
		return m.OpenURL(m.Paths.Logs())
	}
	return errors.New("unknown action")
}

// CheckPort tries to reach this server's public address from here (best effort:
// many routers don't support "hairpin" connections, so a failure isn't proof).
func (m *Manager) CheckPublic() (string, error) {
	cfg, _ := srvcore.LoadConfig(m.Paths)
	base := cfg.PublicBase()
	if base == "" {
		return "", errors.New("set up HTTPS with a domain first")
	}
	ctx, cancel := context.WithTimeout(context.Background(), 12*time.Second)
	defer cancel()
	req, _ := http.NewRequestWithContext(ctx, "GET", base+"/ebay/account-deletion?challenge_code=flipdesk-check", nil)
	resp, err := http.DefaultClient.Do(req)
	if err != nil {
		var dns *net.DNSError
		if errors.As(err, &dns) {
			return "", fmt.Errorf("%s doesn't resolve yet (DNS): %v", cfg.HTTPS.Domain, err)
		}
		return "", fmt.Errorf("couldn't reach %s from this computer: %v — this can be normal if your router doesn't support hairpin connections; test from a phone on mobile data", base, err)
	}
	defer resp.Body.Close()
	if resp.StatusCode == 200 {
		return fmt.Sprintf("%s answered with a valid certificate. eBay can reach your notification endpoint.", base), nil
	}
	return fmt.Sprintf("%s answered (HTTP %d) with a valid certificate.", base, resp.StatusCode), nil
}

// ------------------------------------------------------------------ RPC dispatch (shared by WebView binds and dev HTTP)
func (m *Manager) Call(name string, args []json.RawMessage) (any, error) {
	str := func(i int) string {
		if i >= len(args) {
			return ""
		}
		var s string
		_ = json.Unmarshal(args[i], &s)
		return s
	}
	num := func(i int) int {
		if i >= len(args) {
			return 0
		}
		var n int
		_ = json.Unmarshal(args[i], &n)
		return n
	}
	switch name {
	case "state":
		return m.GetState()
	case "saveConfig":
		return m.SaveConfig(str(0))
	case "service":
		return m.Service(str(0))
	case "logs":
		return m.Logs(str(0), num(1)), nil
	case "action":
		return nil, m.Action(str(0))
	case "checkPublic":
		return m.CheckPublic()
	case "open":
		u := str(0)
		if !strings.HasPrefix(u, "http://") && !strings.HasPrefix(u, "https://") {
			return nil, errors.New("only web addresses can be opened")
		}
		return nil, m.OpenURL(u)
	}
	return nil, fmt.Errorf("unknown call %q", name)
}
