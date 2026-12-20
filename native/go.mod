module github.com/Smith-Mountain-Lake-Resale/flipdesk/native

go 1.24.0

toolchain go1.24.7

// golang.org/x/* fetched from their official GitHub mirrors (works behind proxies that block go.dev).
replace (
	golang.org/x/crypto => github.com/golang/crypto v0.44.0
	golang.org/x/net => github.com/golang/net v0.47.0
	golang.org/x/sync => github.com/golang/sync v0.18.0
	golang.org/x/sys => github.com/golang/sys v0.38.0
	golang.org/x/text => github.com/golang/text v0.31.0
)

require (
	github.com/huin/goupnp v1.3.0
	github.com/jchv/go-webview2 v0.0.0-20260205173254-56598839c808
	golang.org/x/crypto v0.44.0
	golang.org/x/sys v0.38.0
)

require (
	github.com/jchv/go-winloader v0.0.0-20250406163304-c1995be93bd1 // indirect
	golang.org/x/net v0.46.0 // indirect
	golang.org/x/sync v0.18.0 // indirect
	golang.org/x/text v0.31.0 // indirect
)
