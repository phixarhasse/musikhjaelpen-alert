#!/usr/bin/env bash
# Builds dist/mh-alert (Linux/macOS): frontend -> Python package -> single executable.
set -euo pipefail
root="$(cd "$(dirname "$0")/.." && pwd)"

(cd "$root/frontend" && npm ci && npm run build)

cd "$root/backend"
[ -d .venv ] || python3 -m venv .venv
.venv/bin/python -m pip install -e ".[dev]"
.venv/bin/python -m PyInstaller --noconfirm --clean mh-alert.spec

mkdir -p "$root/dist"
cp dist/mh-alert "$root/dist/mh-alert"
echo "Done: $root/dist/mh-alert"
