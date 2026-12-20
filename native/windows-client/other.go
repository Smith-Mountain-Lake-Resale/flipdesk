//go:build !windows

package main

import (
	"errors"
	"fmt"
	"os"
	"os/signal"
)

func showError(string) {}

// Development on Linux/macOS: serve the app and print its address. The native
// bridge isn't available here, so the app uses fetch() (needs CORS, which the
// FlipDesk server allows on /api/v1).
func run() error {
	url, err := serveUI(defaultPort)
	if err != nil {
		return err
	}
	fmt.Println("FlipDesk app (browser mode):", url)
	c := make(chan os.Signal, 1)
	signal.Notify(c, os.Interrupt)
	<-c
	return nil
}

func uninstallClient() error { return errors.New("only on Windows") }
