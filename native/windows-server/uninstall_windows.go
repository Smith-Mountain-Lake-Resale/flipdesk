//go:build windows

package main

import (
	"os"
	"path/filepath"
	"strings"

	"github.com/Smith-Mountain-Lake-Resale/flipdesk/native/internal/winsetup"
)

// uninstall is what Settings → Apps → FlipDesk Server → Uninstall runs.
func uninstall(o opts, silent bool) error {
	if !silent && winsetup.MessageBox("Uninstall FlipDesk Server", "Remove FlipDesk Server from this computer?\n\nThe service stops and the router port forwards are removed.",
		winsetup.MBYesNo|winsetup.MBIconQ) != winsetup.IDYes {
		return nil
	}
	if err := uninstallService(o); err != nil && !silent {
		winsetup.MessageBox("Uninstall FlipDesk Server", "Couldn't remove the service: "+err.Error(), winsetup.MBIconWarn)
	}
	sm := filepath.Join(winsetup.StartMenu(true), "FlipDesk")
	_ = os.Remove(filepath.Join(sm, "FlipDesk Server.lnk"))
	_ = os.Remove(filepath.Join(sm, "FlipDesk (web app).url"))
	_ = os.Remove(sm) // only if empty (the client may share it)
	winsetup.RemoveUninstall("FlipDeskServer", true)
	if !silent && winsetup.MessageBox("Uninstall FlipDesk Server",
		"Also delete your FlipDesk data?\n\n"+o.paths.Root+"\n\nThis holds your database, photos, receipts, backups and settings. Choose No to keep it (you can reinstall later and pick up where you left off).",
		winsetup.MBYesNo|winsetup.MBIconWarn|0x100 /* default No */) == winsetup.IDYes {
		_ = os.RemoveAll(o.paths.Root)
	}
	if strings.Contains(strings.ToLower(o.paths.Install), "flipdesk") { // never delete an unexpected folder
		winsetup.ScheduleDelete(o.paths.Install)
	}
	return nil
}
