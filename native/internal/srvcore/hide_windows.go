//go:build windows

package srvcore

import (
	"os/exec"
	"syscall"
)

// hideWindow keeps the Python console from flashing up when the service starts it.
func hideWindow(cmd *exec.Cmd) {
	cmd.SysProcAttr = &syscall.SysProcAttr{HideWindow: true, CreationFlags: 0x08000000} // CREATE_NO_WINDOW
}
