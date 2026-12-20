//go:build windows

package main

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"syscall"
	"time"
	"unsafe"

	webview2 "github.com/jchv/go-webview2"
	"golang.org/x/sys/windows"
	"golang.org/x/sys/windows/registry"
	"golang.org/x/sys/windows/svc"
	"golang.org/x/sys/windows/svc/mgr"

	"github.com/Smith-Mountain-Lake-Resale/flipdesk/native/internal/srvcore"
)

// The exe is built as a GUI program (no console flashes for the manager or the
// service); for command-line use, borrow the console of the shell that ran us.
func init() {
	if len(os.Args) < 2 {
		return
	}
	switch os.Args[1] {
	case "run", "version", "install-service", "uninstall-service", "manager":
		const attachParent = ^uintptr(0) // ATTACH_PARENT_PROCESS (-1)
		if r, _, _ := windows.NewLazySystemDLL("kernel32.dll").NewProc("AttachConsole").Call(attachParent); r != 0 {
			if f, err := os.OpenFile("CONOUT$", os.O_WRONLY, 0); err == nil {
				os.Stdout, os.Stderr = f, f
			}
		}
	}
}

func isWindowsService() bool {
	ok, _ := svc.IsWindowsService()
	return ok
}

// ------------------------------------------------------------------ service
type handler struct{ o opts }

func (h handler) Execute(_ []string, req <-chan svc.ChangeRequest, s chan<- svc.Status) (bool, uint32) {
	s <- svc.Status{State: svc.StartPending}
	_ = h.o.paths.Ensure()
	logw := srvcore.NewRotating(filepath.Join(h.o.paths.Logs(), "server.log"), 5<<20, 3)
	defer logw.Close()
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	done := make(chan struct{})
	go func() { _ = newRunner(h.o, logw).Run(ctx); close(done) }()
	s <- svc.Status{State: svc.Running, Accepts: svc.AcceptStop | svc.AcceptShutdown}
	for {
		select {
		case c := <-req:
			switch c.Cmd {
			case svc.Interrogate:
				s <- c.CurrentStatus
			case svc.Stop, svc.Shutdown:
				s <- svc.Status{State: svc.StopPending}
				cancel()
				select {
				case <-done:
				case <-time.After(20 * time.Second):
				}
				return false, 0
			}
		case <-done:
			return false, 1
		}
	}
}

func runService(o opts) error { return svc.Run(serviceName, handler{o}) }

// ------------------------------------------------------------------ service control
type winService struct{}

func platformService(opts) ServiceControl { return winService{} }

func (winService) State() string {
	m, err := mgr.Connect()
	if err != nil {
		return "unknown"
	}
	defer m.Disconnect()
	s, err := m.OpenService(serviceName)
	if err != nil {
		return "not_installed"
	}
	defer s.Close()
	q, err := s.Query()
	if err != nil {
		return "unknown"
	}
	switch q.State {
	case svc.Running:
		return "running"
	case svc.Stopped:
		return "stopped"
	case svc.StartPending:
		return "starting"
	case svc.StopPending:
		return "stopping"
	}
	return "unknown"
}

func (winService) Start() error {
	m, err := mgr.Connect()
	if err != nil {
		return fmt.Errorf("can't reach Windows services (run as administrator): %w", err)
	}
	defer m.Disconnect()
	s, err := m.OpenService(serviceName)
	if err != nil {
		return errors.New("the FlipDesk service isn't installed — run the installer again")
	}
	defer s.Close()
	if err := s.Start("service"); err != nil && !strings.Contains(err.Error(), "already running") {
		return err
	}
	return nil
}

func (winService) Stop() error {
	m, err := mgr.Connect()
	if err != nil {
		return err
	}
	defer m.Disconnect()
	s, err := m.OpenService(serviceName)
	if err != nil {
		return nil
	}
	defer s.Close()
	_, err = s.Control(svc.Stop)
	if err != nil && strings.Contains(err.Error(), "not been started") {
		return nil
	}
	return err
}

func installService(o opts) error {
	exe, err := os.Executable()
	if err != nil {
		return err
	}
	_ = o.paths.Ensure()
	m, err := mgr.Connect()
	if err != nil {
		return fmt.Errorf("run as administrator: %w", err)
	}
	defer m.Disconnect()
	args := []string{"service", "-root", o.paths.Root, "-install", o.paths.Install}
	if s, err := m.OpenService(serviceName); err == nil { // upgrade: refresh the command line
		cfg, _ := s.Config()
		cfg.BinaryPathName = syscall.EscapeArg(exe) + " " + strings.Join(quoteAll(args), " ")
		_ = s.UpdateConfig(cfg)
		s.Close()
	} else {
		s, err = m.CreateService(serviceName, exe, mgr.Config{
			DisplayName: "FlipDesk Server", StartType: mgr.StartAutomatic, DelayedAutoStart: true,
			Description: "FlipDesk eBay reseller inventory and bookkeeping server (web app, apps sync, eBay notifications).",
		}, args...)
		if err != nil {
			return fmt.Errorf("couldn't create the service: %w", err)
		}
		_ = s.SetRecoveryActions([]mgr.RecoveryAction{
			{Type: mgr.ServiceRestart, Delay: 10 * time.Second},
			{Type: mgr.ServiceRestart, Delay: 30 * time.Second},
			{Type: mgr.ServiceRestart, Delay: 2 * time.Minute},
		}, 24*60*60)
		s.Close()
	}
	firewall(exe, true)
	return winService{}.Start()
}

func quoteAll(a []string) []string {
	out := make([]string, len(a))
	for i, s := range a {
		out[i] = syscall.EscapeArg(s)
	}
	return out
}

func uninstallService(o opts) error {
	_ = winService{}.Stop()
	for i := 0; i < 40 && (winService{}).State() == "stopping"; i++ {
		time.Sleep(250 * time.Millisecond)
	}
	m, err := mgr.Connect()
	if err != nil {
		return err
	}
	defer m.Disconnect()
	if s, err := m.OpenService(serviceName); err == nil {
		_ = s.Delete()
		s.Close()
	}
	exe, _ := os.Executable()
	firewall(exe, false)
	return nil
}

// firewall allows inbound connections to this program (LAN port, HTTPS, port 80).
func firewall(exe string, add bool) {
	_ = hidden("netsh", "advfirewall", "firewall", "delete", "rule", "name=FlipDesk Server").Run()
	if add {
		_ = hidden("netsh", "advfirewall", "firewall", "add", "rule", "name=FlipDesk Server", "dir=in", "action=allow",
			"program="+exe, "enable=yes", "profile=any", "description=FlipDesk web app, app sync and eBay notifications").Run()
	}
}

func hidden(name string, args ...string) *exec.Cmd {
	c := exec.Command(name, args...)
	c.SysProcAttr = &syscall.SysProcAttr{HideWindow: true, CreationFlags: 0x08000000}
	return c
}

// ------------------------------------------------------------------ manager window
func webView2Installed() bool {
	for _, root := range []registry.Key{registry.LOCAL_MACHINE, registry.CURRENT_USER} {
		for _, path := range []string{
			`SOFTWARE\WOW6432Node\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}`,
			`SOFTWARE\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}`,
		} {
			if k, err := registry.OpenKey(root, path, registry.QUERY_VALUE); err == nil {
				v, _, _ := k.GetStringValue("pv")
				k.Close()
				if v != "" && v != "0.0.0.0" {
					return true
				}
			}
		}
	}
	return false
}

func runManagerWindow(o opts) error {
	_ = o.paths.Ensure()
	if !singleInstance("FlipDeskServerManager") {
		return nil
	}
	if !webView2Installed() {
		if askYesNo("FlipDesk Server Manager", "The Microsoft Edge WebView2 Runtime is needed to show this window.\n\nOpen the download page now? (Choose No to use your web browser instead.)") {
			_ = openURL("https://developer.microsoft.com/microsoft-edge/webview2/")
			return nil
		}
		return runManagerBrowser(o, "127.0.0.1:0", false)
	}
	m := &Manager{Paths: o.paths, Svc: winService{}, OpenURL: openURL}
	dataPath := filepath.Join(os.Getenv("LOCALAPPDATA"), "FlipDesk Server", "Manager")
	w := webview2.NewWithOptions(webview2.WebViewOptions{
		AutoFocus: true, DataPath: dataPath,
		WindowOptions: webview2.WindowOptions{Title: "FlipDesk Server", Width: 1120, Height: 780, IconId: 1, Center: true},
	})
	if w == nil {
		return runManagerBrowser(o, "127.0.0.1:0", false)
	}
	defer w.Destroy()
	_ = w.Bind("mgrCall", func(name string, argsJSON string) (any, error) {
		var args []json.RawMessage
		_ = json.Unmarshal([]byte(argsJSON), &args)
		return m.Call(name, args)
	})
	w.SetHtml(managerHTML)
	w.Run()
	return nil
}

// ------------------------------------------------------------------ small Win32 helpers
var (
	user32         = windows.NewLazySystemDLL("user32.dll")
	procMessageBox = user32.NewProc("MessageBoxW")
)

func messageBox(title, text string, flags uintptr) int {
	t, _ := windows.UTF16PtrFromString(title)
	m, _ := windows.UTF16PtrFromString(text)
	r, _, _ := procMessageBox.Call(0, uintptr(unsafe.Pointer(m)), uintptr(unsafe.Pointer(t)), flags)
	return int(r)
}

func showError(msg string) {
	if isWindowsService() {
		return
	}
	messageBox("FlipDesk Server", msg, 0x10) // MB_ICONERROR
}

func askYesNo(title, text string) bool { return messageBox(title, text, 0x4|0x20) == 6 } // MB_YESNO|MB_ICONQUESTION → IDYES

func singleInstance(name string) bool {
	n, _ := windows.UTF16PtrFromString("Local\\" + name)
	_, err := windows.CreateMutex(nil, false, n)
	return err != windows.ERROR_ALREADY_EXISTS
}
