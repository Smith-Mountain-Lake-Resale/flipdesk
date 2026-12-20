#!/usr/bin/env bash
# go.mod fetches golang.org/x/* from their GitHub mirrors (needed on networks that
# block go.dev). On a normal network - CI included - use the canonical modules.
set -euo pipefail
cd "$(dirname "$0")/.."
for m in crypto net sync sys text; do go mod edit -dropreplace "golang.org/x/$m"; done
go mod tidy
