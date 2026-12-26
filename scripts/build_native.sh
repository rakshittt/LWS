#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."

mkdir -p .local/bin
go build -mod=readonly -o .local/bin/lws-gateway ./cmd/gateway
echo "Go gateway built: .local/bin/lws-gateway"
go build -mod=readonly -o .local/bin/lws-replay ./cmd/replay
go build -mod=readonly -o .local/bin/lws-collector ./cmd/collector
echo "Private usage collector built: .local/bin/lws-collector"
PYTHONPYCACHEPREFIX="$PWD/.local/pycache" uv run --locked --extra admin python -m compileall -q lws workers
echo "Python ledger, billing, console, and compatibility shims compiled"
for asset in lws/console/static/*.js; do
  node --check "$asset"
done
echo "Console JavaScript syntax checked"
