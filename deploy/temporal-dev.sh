#!/usr/bin/env bash
# Temporal dev server for local development and demos.
# State is kept in .temporal/dev.db so workflows survive a server restart.
# Web UI: http://localhost:8233
set -euo pipefail
cd "$(dirname "$0")/.."
mkdir -p .temporal
exec temporal server start-dev \
  --db-filename .temporal/dev.db \
  --namespace default
