//go:build !windows

package main

import "errors"

func isWindowsService() bool { return false }

func runService(o opts) error { return runForeground(o) }

func runManagerWindow(o opts) error { return runManagerBrowser(o, "127.0.0.1:0", true) }

func installService(opts) error {
	return errors.New("the Windows service can only be installed on Windows")
}
func uninstallService(opts) error {
	return errors.New("the Windows service can only be removed on Windows")
}

func platformService(o opts) ServiceControl { return &devService{o: o} }

func showError(string) {}

func uninstall(opts, bool) error { return errors.New("only on Windows") }
