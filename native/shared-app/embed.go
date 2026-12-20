// Package sharedapp embeds the shared FlipDesk app (used by the Windows client;
// the Android build copies the same folder into its assets).
package sharedapp

import "embed"

//go:embed index.html app.css js vendor icons
var FS embed.FS
