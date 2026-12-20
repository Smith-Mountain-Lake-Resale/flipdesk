//go:build windows

package main

import (
	"encoding/json"
	"os"
	"path/filepath"
	"strings"
	"syscall"
	"unsafe"

	webview2 "github.com/jchv/go-webview2"
	"golang.org/x/sys/windows"
	"golang.org/x/sys/windows/registry"
)

var (
	user32           = windows.NewLazySystemDLL("user32.dll")
	procMessageBox   = user32.NewProc("MessageBoxW")
	procFindWindow   = user32.NewProc("FindWindowW")
	procSetFg        = user32.NewProc("SetForegroundWindow")
	procShowWindow   = user32.NewProc("ShowWindow")
	shell32          = windows.NewLazySystemDLL("shell32.dll")
	procShellExecute = shell32.NewProc("ShellExecuteW")
)

func showError(msg string) {
	t, _ := windows.UTF16PtrFromString("FlipDesk")
	m, _ := windows.UTF16PtrFromString(msg)
	procMessageBox.Call(0, uintptr(unsafe.Pointer(m)), uintptr(unsafe.Pointer(t)), 0x10)
}

func openURL(u string) error {
	verb, _ := windows.UTF16PtrFromString("open")
	file, _ := windows.UTF16PtrFromString(u)
	r, _, _ := procShellExecute.Call(0, uintptr(unsafe.Pointer(verb)), uintptr(unsafe.Pointer(file)), 0, 0, 1)
	if r <= 32 {
		return syscall.Errno(r)
	}
	return nil
}

func focusExisting() {
	title, _ := windows.UTF16PtrFromString("FlipDesk")
	h, _, _ := procFindWindow.Call(0, uintptr(unsafe.Pointer(title)))
	if h != 0 {
		procShowWindow.Call(h, 9) // SW_RESTORE
		procSetFg.Call(h)
	}
}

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

func run() error {
	if len(os.Args) > 1 && os.Args[1] == "--uninstall" {
		return uninstallClient()
	}
	name, _ := windows.UTF16PtrFromString(`Local\FlipDeskClient`)
	if _, err := windows.CreateMutex(nil, false, name); err == windows.ERROR_ALREADY_EXISTS {
		focusExisting()
		return errAlreadyRunning
	}
	if !webView2Installed() {
		showError("FlipDesk needs the Microsoft Edge WebView2 Runtime (included with Windows 11 and most Windows 10 PCs).\n\nThe download page will open now.")
		_ = openURL("https://developer.microsoft.com/microsoft-edge/webview2/")
		return errAlreadyRunning
	}
	url, err := serveUI(defaultPort)
	if err != nil {
		return err
	}
	b := newBridge()
	b.Open = openURL
	w := webview2.NewWithOptions(webview2.WebViewOptions{
		AutoFocus: true, DataPath: filepath.Join(dataDir(), "WebView"),
		WindowOptions: webview2.WindowOptions{Title: "FlipDesk", Width: 1280, Height: 860, IconId: 1, Center: true},
	})
	if w == nil {
		return errAlreadyRunning
	}
	defer w.Destroy()
	_ = w.Bind("fdHttp", b.HTTP)
	_ = w.Bind("fdInfo", b.Info)
	_ = w.Bind("fdTrust", b.Trust)
	_ = w.Bind("fdOpenExternal", b.OpenExternal)
	for _, a := range os.Args[1:] { // opened from a flipdesk://pair?... link
		if strings.HasPrefix(strings.ToLower(a), "flipdesk://") {
			j, _ := json.Marshal(a)
			w.Init("window.__fdPendingDeepLink = " + string(j) + ";")
		}
	}
	w.Navigate(url)
	w.Run()
	return nil
}
