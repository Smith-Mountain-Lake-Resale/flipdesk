//go:build windows

// FlipDesk installers. One program, built twice:
//
//	-ldflags "-X main.Product=server"  → FlipDesk-Server-Setup.exe (all users, Windows service)
//	-ldflags "-X main.Product=client"  → FlipDesk-Setup.exe        (current user, no admin needed)
//
// The files to install are embedded as payload.zip (see build/build-windows.sh).
package main

import (
	_ "embed"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"time"

	"golang.org/x/sys/windows/svc"
	"golang.org/x/sys/windows/svc/mgr"

	"github.com/Smith-Mountain-Lake-Resale/flipdesk/native/internal/winsetup"
)

var (
	Product = "client"
	Version = "1.9.0"
)

//go:embed payload.zip
var payload []byte

func main() {
	silent := false
	for _, a := range os.Args[1:] {
		switch strings.ToLower(a) {
		case "/s", "/silent", "/quiet", "--silent", "-s":
			silent = true
		}
	}
	var err error
	if Product == "server" {
		err = installServer(silent)
	} else {
		err = installClient(silent)
	}
	if err != nil {
		if !silent {
			winsetup.MessageBox(title(), "Setup failed:\n\n"+err.Error(), winsetup.MBIconErr)
		}
		fmt.Fprintln(os.Stderr, err)
		os.Exit(1)
	}
}

func title() string {
	if Product == "server" {
		return "FlipDesk Server " + Version + " Setup"
	}
	return "FlipDesk " + Version + " Setup"
}

func ask(silent bool, text string) bool {
	return silent || winsetup.MessageBox(title(), text, winsetup.MBYesNo|winsetup.MBIconQ) == winsetup.IDYes
}

// ------------------------------------------------------------------ server
func stopService() {
	m, err := mgr.Connect()
	if err != nil {
		return
	}
	defer m.Disconnect()
	s, err := m.OpenService("FlipDeskServer")
	if err != nil {
		return
	}
	defer s.Close()
	_, _ = s.Control(svc.Stop)
	for i := 0; i < 60; i++ {
		q, err := s.Query()
		if err != nil || q.State == svc.Stopped {
			break
		}
		time.Sleep(500 * time.Millisecond)
	}
	time.Sleep(time.Second) // let Python release its files
}

func installServer(silent bool) error {
	if !winsetup.IsAdmin() {
		return fmt.Errorf("right-click the installer and choose \"Run as administrator\"")
	}
	dir := filepath.Join(os.Getenv("ProgramFiles"), "FlipDesk Server")
	root := filepath.Join(os.Getenv("ProgramData"), "FlipDesk Server")
	upgrade := fileExists(filepath.Join(dir, "flipdesk-server.exe"))
	msg := fmt.Sprintf("Install FlipDesk Server %s?\n\nFlipDesk runs in the background as a Windows service and opens at http://localhost:8080 on this PC (and on your network).\n\nProgram: %s\nYour data: %s", Version, dir, root)
	if upgrade {
		msg = fmt.Sprintf("Update FlipDesk Server to %s?\n\nThe server restarts; your data in %s is kept.", Version, root)
	}
	if !ask(silent, msg) {
		return nil
	}
	stopService()
	size, err := winsetup.Extract(payload, dir, "python", "app")
	if err != nil {
		return err
	}
	exe := filepath.Join(dir, "flipdesk-server.exe")
	cmd := winsetup.Hidden(exe, "install-service", "-root", root, "-install", dir)
	if out, err := cmd.CombinedOutput(); err != nil {
		return fmt.Errorf("registering the service failed: %v %s", err, strings.TrimSpace(string(out)))
	}
	sm := filepath.Join(winsetup.StartMenu(true), "FlipDesk")
	_ = winsetup.Shortcut(filepath.Join(sm, "FlipDesk Server.lnk"), exe, "", "Manage the FlipDesk server")
	_ = winsetup.URLShortcut(filepath.Join(sm, "FlipDesk (web app).url"), "http://localhost:8080/", exe)
	_ = winsetup.RegisterUninstall(winsetup.UninstallInfo{ID: "FlipDeskServer", Name: "FlipDesk Server", Version: Version,
		InstallDir: dir, Icon: exe, UninstallCmd: fmt.Sprintf(`"%s" uninstall`, exe), SizeKB: uint32(size / 1024), AllUsers: true})
	if !silent {
		_ = exec.Command(exe).Start() // open the manager so the user sees the addresses
	}
	return nil
}

// ------------------------------------------------------------------ client
func installClient(silent bool) error {
	dir := filepath.Join(os.Getenv("LOCALAPPDATA"), "Programs", "FlipDesk")
	exe := filepath.Join(dir, "flipdesk.exe")
	upgrade := fileExists(exe)
	msg := fmt.Sprintf("Install FlipDesk %s for Windows?\n\nIt connects to your FlipDesk server (Windows or Docker) and keeps working offline.\n\nInstall to: %s", Version, dir)
	if upgrade {
		msg = fmt.Sprintf("Update FlipDesk to %s?\n\nFlipDesk will close if it's open. Your offline data is kept.", Version)
	}
	if !ask(silent, msg) {
		return nil
	}
	_ = winsetup.Hidden("taskkill", "/IM", "flipdesk.exe").Run()
	time.Sleep(1500 * time.Millisecond)
	_ = winsetup.Hidden("taskkill", "/F", "/IM", "flipdesk.exe").Run()
	size, err := winsetup.Extract(payload, dir)
	if err != nil {
		return err
	}
	_ = winsetup.Shortcut(filepath.Join(winsetup.StartMenu(false), "FlipDesk.lnk"), exe, "", "FlipDesk for Windows")
	if !upgrade {
		_ = winsetup.Shortcut(filepath.Join(winsetup.Desktop(false), "FlipDesk.lnk"), exe, "", "FlipDesk for Windows")
	}
	_ = winsetup.RegisterProtocol("flipdesk", exe)
	_ = winsetup.RegisterUninstall(winsetup.UninstallInfo{ID: "FlipDeskClient", Name: "FlipDesk", Version: Version,
		InstallDir: dir, Icon: exe, UninstallCmd: fmt.Sprintf(`"%s" --uninstall`, exe), SizeKB: uint32(size / 1024)})
	if !silent {
		_ = exec.Command(exe).Start()
	}
	return nil
}

func fileExists(p string) bool { _, err := os.Stat(p); return err == nil }
