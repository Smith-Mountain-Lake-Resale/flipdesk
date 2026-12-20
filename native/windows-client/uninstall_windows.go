//go:build windows

package main

import (
	"os"
	"path/filepath"
	"strings"

	"github.com/Smith-Mountain-Lake-Resale/flipdesk/native/internal/winsetup"
)

func uninstallClient() error {
	silent := len(os.Args) > 2 && strings.EqualFold(os.Args[2], "/S")
	if !silent && winsetup.MessageBox("Uninstall FlipDesk", "Remove FlipDesk from this computer?", winsetup.MBYesNo|winsetup.MBIconQ) != winsetup.IDYes {
		return nil
	}
	_ = winsetup.Hidden("taskkill", "/F", "/IM", "flipdesk.exe", "/FI", "PID ne "+itoa(os.Getpid())).Run()
	_ = os.Remove(filepath.Join(winsetup.StartMenu(false), "FlipDesk.lnk"))
	_ = os.Remove(filepath.Join(winsetup.Desktop(false), "FlipDesk.lnk"))
	winsetup.RemoveProtocol("flipdesk")
	winsetup.RemoveUninstall("FlipDeskClient", false)
	if !silent && winsetup.MessageBox("Uninstall FlipDesk",
		"Also delete FlipDesk's data on this computer (offline copy and settings)?\n\nAnything that hasn't synced to your server yet would be lost. Choose No to keep it.",
		winsetup.MBYesNo|winsetup.MBIconWarn|0x100) == winsetup.IDYes {
		_ = os.RemoveAll(dataDir())
	}
	exe, _ := os.Executable()
	dir := filepath.Dir(exe)
	if strings.Contains(strings.ToLower(dir), "flipdesk") {
		winsetup.ScheduleDelete(dir)
	}
	return errAlreadyRunning // exit quietly
}

func itoa(n int) string {
	if n == 0 {
		return "0"
	}
	var b []byte
	for n > 0 {
		b = append([]byte{byte('0' + n%10)}, b...)
		n /= 10
	}
	return string(b)
}
