# FlipDesk native apps

The Windows and Android apps for FlipDesk. They live in this folder of the main FlipDesk repo, next to the server (`../app`). They need a FlipDesk server **1.7.0 or newer** (Docker or Windows), which adds the apps API ([`../docs/APPS_API.md`](../docs/APPS_API.md)). With a **1.8.0** server, the apps also show sale tiers and Best Offer status, link eBay listings to inventory, and print labels and count sheets. With **1.9.0**, they show and edit the item fields that server plugins add (see [`../docs/PLUGINS.md`](../docs/PLUGINS.md)). Those features stay hidden when the server is older.

| Deliverable | What it is |
|---|---|
| **FlipDesk-Server-Setup-&lt;version&gt;.exe** | FlipDesk as a Windows service. Bundles its own Python and the server from `../app`, so nothing else to install. Includes a manager window (status, logs, settings), a **Let's Encrypt HTTPS** certificate, **UPnP** router port forwarding and **DuckDNS / Cloudflare** dynamic DNS, so eBay can deliver Marketplace Account Deletion notifications to a home PC. |
| **FlipDesk-Setup-&lt;version&gt;.exe** | FlipDesk for Windows: the offline-capable app in a native window (WebView2). Per-user install, no admin needed. |
| **FlipDesk-Android-&lt;version&gt;.apk** | The same app for Android: camera QR scanning of shelf labels, photos from the camera, pairing by scanning a QR code. |

## How the pieces fit

```
                 ┌────────────── FlipDesk server 1.7+ (Docker or Windows service) ──────────────┐
 eBay ──https──▶ │ Go front end (Windows only): HTTPS/ACME · exposure filter · UPnP · DDNS       │
                 │   └─▶ FastAPI app ─ /api/v1: pairing · snapshot · change feed · 3-way merge  │
                 └──────────────────────────────────────────────────────────────────────────────┘
                           ▲ bearer token, via the native bridge (no CORS/mixed-content issues)
     ┌─────────────────────┴───────────────────────┐
  Windows app (Go + WebView2)              Android app (Kotlin WebView)
     └──────── same offline app: shared-app/ (IndexedDB, sync engine, UI) ────────┘
```

* **shared-app/**: the shared app (plain ES modules, no build step). Its menu matches the web app's: grouped sections that fold away, an icon-only mode, **Ctrl K** / **/** search over everything on the device (works offline), **+ New** for quick adds, and Home · Inventory · Scan · Sales · More tabs on phones. Icons live in `js/icons.js`, the same set as the web app's `_icons.html`. PDFs (shelf labels, count sheet) come from the server: the app asks for a 5-minute link and opens it in the system browser. `store.js` is the local IndexedDB database, `sync.js` handles push, pull and snapshots (it rebases unsynced edits and handles conflicts and remaps), `model.js` mirrors the server's profit and status rules so numbers are right while offline, and `ui.js` holds the screens.
* **windows-server/ + internal/srvcore**: the Windows server engine. It supervises Python, runs the LAN and HTTPS listeners, and handles ACME (golang.org/x/crypto/acme/autocert, using both TLS-ALPN-01 and HTTP-01), UPnP (WANIPConnection1/2, WANPPPConnection1) and DDNS. The engine is platform-neutral and tested on Linux.
* **windows-client/**: the Windows app. It serves shared-app on `127.0.0.1:47811`, a fixed origin so the offline database persists. It also provides the native bridge, with trust-on-first-use for self-signed servers.
* **windows-installer/**: one installer program, built twice (server and client).
* **android/**: a WebView shell with no AndroidX dependency. `NativeBridge.kt` does HTTP and certificate pinning, and `CameraFileProvider.kt` handles camera photos.

## What the internet can reach (Windows server)

The HTTPS port forwarded by UPnP answers only what you allow. Requests from your own network are never filtered.

* **eBay notifications only** (default): `/ebay/account-deletion`, `/ebay/callback`, `/ebay/declined`, `/privacy`, `/static/`.
* **eBay + apps**: adds `/api/v1/`, so phones can sync over mobile data.
* **Everything**: the full web app. Sign-in and two-factor still apply.

If the router reports a carrier-grade-NAT address (100.64.0.0/10), the manager says port forwarding can't work and suggests a tunnel.

## Building

Windows (cross-compiles from Linux or macOS):

```bash
go install github.com/tc-hib/go-winres@latest
native/build/build-windows.sh                          # from the repo root → native/dist/
```

The script downloads a portable CPython 3.12 for Windows (python-build-standalone) and the `win_amd64` wheels, then copies the server's `app/` from this repo. It embeds icons, version info and manifests: the server requires administrator rights, the client runs as the user.

Android: open `android/` in Android Studio, or run `cd android && ./gradlew assembleRelease`. The `shared-app/` folder is copied into the APK's assets automatically. For release signing, set `FLIPDESK_KEYSTORE`, `FLIPDESK_KEYSTORE_PASSWORD`, `FLIPDESK_KEY_ALIAS` and `FLIPDESK_KEY_PASSWORD`; otherwise it's debug-signed.

**Keep one signing key.** Android only installs an update over an existing install when it is signed with the same key, and otherwise makes you uninstall first, which loses anything not yet synced. Use the same release keystore for every build: locally through the variables above, and in CI through the `ANDROID_KEYSTORE_BASE64`, `ANDROID_KEYSTORE_PASSWORD`, `ANDROID_KEY_ALIAS` and `ANDROID_KEY_PASSWORD` secrets (`base64 -w0 flipdesk-release.jks` gives the first one).

**Google Play.** `./gradlew bundleRelease` (and CI) also makes `FlipDesk-Android-<version>.aab`, the app bundle Play Console asks for. It's signed with the same keystore, which Play treats as your **upload key**. When you create the app in Play Console, Play App Signing offers to generate the key that signs what users download, or to use one you provide. If people already sideloaded the APK, choose **Use my own key** and supply `flipdesk-release.jks` (Play's PEPK tool exports it). Their installs can then update from Play without uninstalling. Play requires a new app or update to target Android 16 (API 36); the app targets 36.

**Without Gradle** (no access to Google's servers): `android/build-without-gradle.sh` builds the same APK and app bundle from Ubuntu packages (`android-framework-res zipalign apksigner dalvik-exchange`), bundletool (its `aapt2` is used), an android-36 `android.jar` for compiling, and the Kotlin **1.9** compiler. Kotlin 2's standard library uses invokedynamic lambdas, which need Gradle's desugaring step to run on Android. The script checks the bundle with `bundletool validate`; see its header for the variables.

CI (`.github/workflows/build.yml` at the repo root) runs the server and native tests, builds the Docker image, every installer and the APK, installs the server silently on a Windows runner, and attaches everything to a GitHub release when you push a `v*` tag. Optional secrets for Android release signing: `ANDROID_KEYSTORE_BASE64`, `ANDROID_KEYSTORE_PASSWORD`, `ANDROID_KEY_ALIAS`, `ANDROID_KEY_PASSWORD`.

## Developing

```bash
cd native && go test ./...                                        # server engine, client bridge
go run ./windows-server manager -browser -dev -root /tmp/fds \
   -install .. -python python3                           # whole server + manager UI, in your browser
cd shared-app && python3 -m http.server 8098                      # the app in a browser (talks to the server via CORS)
```

`native/go.mod` fetches `golang.org/x/*` from their GitHub mirrors. On a normal network, run `native/build/use-goproxy.sh` to switch to the canonical modules (CI does this).
