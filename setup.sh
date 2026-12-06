#!/usr/bin/env bash
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
echo "Setting up Roshi's Tyler Tech MCP..."
if [ ! -d "$ROOT/.venv" ]; then
  python3 -m venv "$ROOT/.venv"
fi
"$ROOT/.venv/bin/python" -m pip install --upgrade pip
"$ROOT/.venv/bin/python" -m pip install -e "$ROOT"
echo "Registering & self-healing https://roshi.tyler.local/ with Roshi Server Manager..."
"$ROOT/.venv/bin/python" -m tyler_tech_mcp.cli heal-host || true
echo "Roshi's Tyler Tech MCP installed! Checking Tyler Tech account setup..."
"$ROOT/.venv/bin/python" -m tyler_tech_mcp.cli ensure-setup || true
echo "Ready! Run: $ROOT/.venv/bin/roshi-tyler-tech-cli doctor"
