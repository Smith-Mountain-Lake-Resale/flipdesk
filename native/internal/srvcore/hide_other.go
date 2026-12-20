//go:build !windows

package srvcore

import "os/exec"

func hideWindow(*exec.Cmd) {}
