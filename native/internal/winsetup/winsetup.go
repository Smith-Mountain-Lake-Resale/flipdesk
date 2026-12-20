//go:build windows

// Package winsetup has the small pieces the FlipDesk installers and
// uninstallers need: unpacking, shortcuts, Add/Remove Programs entries.
package winsetup

import (
	"archive/zip"
	"bytes"
	"fmt"
	"io"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"syscall"
	"unsafe"

	"golang.org/x/sys/windows"
	"golang.org/x/sys/windows/registry"
)

const Publisher = "Smith Mountain Lake Resale"

var (
	user32         = windows.NewLazySystemDLL("user32.dll")
	procMessageBox = user32.NewProc("MessageBoxW")
)

const (
	MBOK       = 0x0
	MBYesNo    = 0x4
	MBIconInfo = 0x40
	MBIconWarn = 0x30
	MBIconErr  = 0x10
	MBIconQ    = 0x20
	IDYes      = 6
)

func MessageBox(title, text string, flags uintptr) int {
	t, _ := windows.UTF16PtrFromString(title)
	m, _ := windows.UTF16PtrFromString(text)
	r, _, _ := procMessageBox.Call(0, uintptr(unsafe.Pointer(m)), uintptr(unsafe.Pointer(t)), flags|0x10000) // MB_SETFOREGROUND
	return int(r)
}

func Hidden(name string, args ...string) *exec.Cmd {
	c := exec.Command(name, args...)
	c.SysProcAttr = &syscall.SysProcAttr{HideWindow: true, CreationFlags: 0x08000000}
	return c
}

// Extract unpacks a zip into dir. Folders listed in `replace` are wiped first
// so an upgrade doesn't leave stale files (e.g. python\, app\).
func Extract(data []byte, dir string, replace ...string) (int64, error) {
	zr, err := zip.NewReader(bytes.NewReader(data), int64(len(data)))
	if err != nil {
		return 0, fmt.Errorf("the installer is damaged: %w", err)
	}
	for _, r := range replace {
		_ = os.RemoveAll(filepath.Join(dir, r))
	}
	var total int64
	for _, f := range zr.File {
		name := filepath.FromSlash(f.Name)
		if strings.Contains(name, "..") {
			continue
		}
		dst := filepath.Join(dir, name)
		if f.FileInfo().IsDir() {
			if err := os.MkdirAll(dst, 0o755); err != nil {
				return total, err
			}
			continue
		}
		if err := os.MkdirAll(filepath.Dir(dst), 0o755); err != nil {
			return total, err
		}
		if err := writeFile(f, dst); err != nil {
			// a running exe can't be overwritten but can be renamed out of the way
			_ = os.Rename(dst, dst+".old")
			if err2 := writeFile(f, dst); err2 != nil {
				return total, fmt.Errorf("couldn't write %s: %w", dst, err)
			}
		}
		total += int64(f.UncompressedSize64)
	}
	return total, nil
}

func writeFile(f *zip.File, dst string) error {
	rc, err := f.Open()
	if err != nil {
		return err
	}
	defer rc.Close()
	out, err := os.Create(dst)
	if err != nil {
		return err
	}
	if _, err := io.Copy(out, rc); err != nil {
		out.Close()
		return err
	}
	return out.Close()
}

func psQuote(s string) string { return "'" + strings.ReplaceAll(s, "'", "''") + "'" }

// Shortcut creates a .lnk file.
func Shortcut(lnk, target, args, desc string) error {
	_ = os.MkdirAll(filepath.Dir(lnk), 0o755)
	script := fmt.Sprintf(`$s=(New-Object -ComObject WScript.Shell).CreateShortcut(%s);$s.TargetPath=%s;$s.Arguments=%s;$s.WorkingDirectory=%s;$s.IconLocation=%s;$s.Description=%s;$s.Save()`,
		psQuote(lnk), psQuote(target), psQuote(args), psQuote(filepath.Dir(target)), psQuote(target+",0"), psQuote(desc))
	return Hidden("powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", script).Run()
}

// URLShortcut writes an Internet shortcut (.url) - no PowerShell needed.
func URLShortcut(path, url, icon string) error {
	_ = os.MkdirAll(filepath.Dir(path), 0o755)
	body := fmt.Sprintf("[InternetShortcut]\r\nURL=%s\r\nIconFile=%s\r\nIconIndex=0\r\n", url, icon)
	return os.WriteFile(path, []byte(body), 0o644)
}

// StartMenu returns the Programs folder for everyone (allUsers) or the current user.
func StartMenu(allUsers bool) string {
	if allUsers {
		return filepath.Join(os.Getenv("ProgramData"), `Microsoft\Windows\Start Menu\Programs`)
	}
	return filepath.Join(os.Getenv("APPDATA"), `Microsoft\Windows\Start Menu\Programs`)
}

func Desktop(allUsers bool) string {
	if allUsers {
		return filepath.Join(os.Getenv("PUBLIC"), "Desktop")
	}
	return filepath.Join(os.Getenv("USERPROFILE"), "Desktop")
}

type UninstallInfo struct {
	ID, Name, Version, InstallDir, Icon, UninstallCmd string
	SizeKB                                            uint32
	AllUsers                                          bool
}

func uninstallRoot(all bool) registry.Key {
	if all {
		return registry.LOCAL_MACHINE
	}
	return registry.CURRENT_USER
}

// RegisterUninstall adds the app to Settings → Apps / Add or Remove Programs.
func RegisterUninstall(u UninstallInfo) error {
	k, _, err := registry.CreateKey(uninstallRoot(u.AllUsers), `SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\`+u.ID, registry.SET_VALUE)
	if err != nil {
		return err
	}
	defer k.Close()
	_ = k.SetStringValue("DisplayName", u.Name)
	_ = k.SetStringValue("DisplayVersion", u.Version)
	_ = k.SetStringValue("Publisher", Publisher)
	_ = k.SetStringValue("InstallLocation", u.InstallDir)
	_ = k.SetStringValue("DisplayIcon", u.Icon)
	_ = k.SetStringValue("UninstallString", u.UninstallCmd)
	_ = k.SetStringValue("QuietUninstallString", u.UninstallCmd+" /S")
	_ = k.SetDWordValue("NoModify", 1)
	_ = k.SetDWordValue("NoRepair", 1)
	_ = k.SetDWordValue("EstimatedSize", u.SizeKB)
	return nil
}

func RemoveUninstall(id string, allUsers bool) {
	_ = registry.DeleteKey(uninstallRoot(allUsers), `SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\`+id)
}

// RegisterProtocol makes flipdesk:// links open the app (per user).
func RegisterProtocol(scheme, exe string) error {
	base := `SOFTWARE\Classes\` + scheme
	k, _, err := registry.CreateKey(registry.CURRENT_USER, base, registry.SET_VALUE)
	if err != nil {
		return err
	}
	_ = k.SetStringValue("", "URL:FlipDesk")
	_ = k.SetStringValue("URL Protocol", "")
	k.Close()
	c, _, err := registry.CreateKey(registry.CURRENT_USER, base+`\shell\open\command`, registry.SET_VALUE)
	if err != nil {
		return err
	}
	defer c.Close()
	return c.SetStringValue("", fmt.Sprintf(`"%s" "%%1"`, exe))
}

func RemoveProtocol(scheme string) {
	base := `SOFTWARE\Classes\` + scheme
	for _, p := range []string{base + `\shell\open\command`, base + `\shell\open`, base + `\shell`, base} {
		_ = registry.DeleteKey(registry.CURRENT_USER, p)
	}
}

// ScheduleDelete removes a folder a few seconds after this process exits
// (an exe can't delete the folder it's running from).
func ScheduleDelete(dir string) {
	c := Hidden("cmd", "/C", fmt.Sprintf(`ping 127.0.0.1 -n 4 > nul & rmdir /s /q "%s"`, dir))
	_ = c.Start()
}

// DirSizeKB is used for the "size" column in Settings → Apps.
func DirSizeKB(dir string) uint32 {
	var n int64
	_ = filepath.Walk(dir, func(_ string, info os.FileInfo, err error) error {
		if err == nil && !info.IsDir() {
			n += info.Size()
		}
		return nil
	})
	return uint32(n / 1024)
}

// IsAdmin reports whether we're elevated.
func IsAdmin() bool {
	return windows.GetCurrentProcessToken().IsElevated()
}
