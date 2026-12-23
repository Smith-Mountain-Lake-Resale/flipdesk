#!/usr/bin/env bash
# Builds the Windows deliverables into dist/:
#   FlipDesk-Server-Setup-<v>.exe   server installer (service, UPnP, HTTPS, manager)
#   FlipDesk-Setup-<v>.exe          Windows client installer
#
# Needs: Go 1.24+, Python 3 with pip, curl, zip, go-winres (go install github.com/tc-hib/go-winres@latest).
#   native/build/build-windows.sh            (bundles the FlipDesk app from this repo: ../app)
set -euo pipefail
cd "$(dirname "$0")/.."
ROOT=$PWD
VERSION=${VERSION:-$(tr -d '[:space:]' < "$ROOT/../VERSION")}   # one version for everything (repo VERSION file)
SERVER_VERSION=$VERSION
CLIENT_VERSION=$VERSION
FLIPDESK_APP=${FLIPDESK_APP:-$ROOT/..}
PY_RELEASE=${PY_RELEASE:-20251031}
PY_VERSION=${PY_VERSION:-3.12.12}
WINRES=${WINRES:-go-winres}
CACHE=$ROOT/build/.cache
DIST=$ROOT/dist
mkdir -p "$CACHE" "$DIST"
[ -d "$FLIPDESK_APP/app" ] || { echo "FLIPDESK_APP must point at the repo root (the folder with app/)"; exit 1; }
APP_VERSION=$(grep -Po 'APP_VERSION = "\K[^"]+' "$FLIPDESK_APP/app/config.py")
[ "$APP_VERSION" = "$VERSION" ] || { echo "app/config.py says $APP_VERSION but VERSION is $VERSION — run python tests/test_versions.py"; exit 1; }
export GOOS=windows GOARCH=amd64 CGO_ENABLED=0

res() { # dir name description level version
  python3 build/winres.py "$1/winres.json" "$2" "$3" "$5" "$4"
  (cd "$1" && rm -f rsrc_windows_*.syso && "$WINRES" make --in winres.json --arch amd64 --out rsrc >/dev/null && rm -f winres.json)
}

echo "==> programs"
res windows-server "FlipDesk Server" "FlipDesk Server" requireAdministrator "$SERVER_VERSION"
go build -trimpath -ldflags "-s -w -H windowsgui -X github.com/Smith-Mountain-Lake-Resale/flipdesk/native/internal/srvcore.Version=$SERVER_VERSION" -o "$CACHE/flipdesk-server.exe" ./windows-server
res windows-client "FlipDesk" "FlipDesk for Windows" asInvoker "$CLIENT_VERSION"
go build -trimpath -ldflags "-s -w -H windowsgui -X main.AppVersion=$CLIENT_VERSION" -o "$CACHE/flipdesk.exe" ./windows-client

echo "==> portable Python $PY_VERSION for Windows"
PYTGZ=$CACHE/cpython-$PY_VERSION-win.tar.gz
[ -s "$PYTGZ" ] || curl -fL -o "$PYTGZ" "https://github.com/astral-sh/python-build-standalone/releases/download/$PY_RELEASE/cpython-$PY_VERSION+$PY_RELEASE-x86_64-pc-windows-msvc-install_only.tar.gz"
STAGE=$CACHE/server-payload
rm -rf "$STAGE" && mkdir -p "$STAGE"
tar -xzf "$PYTGZ" -C "$STAGE"            # → python/
rm -rf "$STAGE"/python/Lib/test "$STAGE"/python/Lib/idlelib "$STAGE"/python/Lib/tkinter "$STAGE"/python/tcl "$STAGE"/python/include \
  "$STAGE"/python/Lib/ensurepip "$STAGE"/python/libs "$STAGE"/python/Lib/lib2to3 "$STAGE"/python/Lib/turtledemo
find "$STAGE/python" -name '*.pdb' -delete   # debug symbols: ~half the size, not needed to run
find "$STAGE/python" -name '__pycache__' -prune -exec rm -rf {} +

echo "==> FlipDesk $APP_VERSION dependencies (win_amd64 wheels)"
python3 -m pip install --quiet --disable-pip-version-check --no-compile --target "$STAGE/python/Lib/site-packages" \
  --platform win_amd64 --python-version 3.12 --implementation cp --abi cp312 --only-binary=:all: \
  -r build/requirements-windows.txt
find "$STAGE/python/Lib/site-packages" -name '__pycache__' -prune -exec rm -rf {} +

echo "==> FlipDesk app"
mkdir -p "$STAGE/app"
(cd "$FLIPDESK_APP" && tar --exclude='__pycache__' --exclude='*.pyc' --exclude='Dockerfile' --exclude='docker-compose*' -cf - app plugins) | tar -xf - -C "$STAGE"
cp "$CACHE/flipdesk-server.exe" "$STAGE/"
cp "$FLIPDESK_APP/LICENSE" "$STAGE/LICENSE.txt"
cp build/README-server.txt "$STAGE/README.txt"
cp "$FLIPDESK_APP/CHANGELOG.md" "$STAGE/CHANGELOG.txt"
cp "$FLIPDESK_APP/docs/PLUGINS.md" "$STAGE/PLUGINS.md"
rm -f windows-installer/payload.zip
(cd "$STAGE" && zip -qr -9 "$ROOT/windows-installer/payload.zip" .)
res windows-installer "FlipDesk Server Setup" "FlipDesk Server $SERVER_VERSION Setup" requireAdministrator "$SERVER_VERSION"
go build -trimpath -ldflags "-s -w -H windowsgui -X main.Product=server -X main.Version=$SERVER_VERSION" -o "$DIST/FlipDesk-Server-Setup-$SERVER_VERSION.exe" ./windows-installer

echo "==> client installer"
CSTAGE=$CACHE/client-payload
rm -rf "$CSTAGE" && mkdir -p "$CSTAGE"
cp "$CACHE/flipdesk.exe" "$CSTAGE/"
cp build/README-client.txt "$CSTAGE/README.txt"
cp "$FLIPDESK_APP/CHANGELOG.md" "$CSTAGE/CHANGELOG.txt"
cp "$FLIPDESK_APP/LICENSE" "$CSTAGE/LICENSE.txt"
cp shared-app/vendor/jsQR.LICENSE "$CSTAGE/THIRD-PARTY-jsQR.txt"
rm -f windows-installer/payload.zip
(cd "$CSTAGE" && zip -qr -9 "$ROOT/windows-installer/payload.zip" .)
res windows-installer "FlipDesk Setup" "FlipDesk $CLIENT_VERSION Setup" asInvoker "$CLIENT_VERSION"
go build -trimpath -ldflags "-s -w -H windowsgui -X main.Product=client -X main.Version=$CLIENT_VERSION" -o "$DIST/FlipDesk-Setup-$CLIENT_VERSION.exe" ./windows-installer

: > windows-installer/payload.zip   # keep the repo clean
rm -f windows-*/rsrc_windows_*.syso
(cd "$DIST" && sha256sum *.exe > SHA256SUMS.txt)
ls -lh "$DIST"
