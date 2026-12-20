package main

import (
	"crypto/rand"
	"encoding/hex"
	"fmt"
	"os"
)

func randomToken() string {
	b := make([]byte, 18)
	_, _ = rand.Read(b)
	return hex.EncodeToString(b)
}

func fatal(err error) {
	fmt.Fprintln(os.Stderr, "error:", err)
	showError(err.Error())
	os.Exit(1)
}
