#!/bin/sh
# Runs every automated check. Usage: tests/run_all.sh   (from anywhere)
# PYTHON must be an interpreter; PYTHON_API must additionally have fastapi + httpx (optional).
set -e
cd "$(dirname "$0")/.."
PYTHON="${PYTHON:-$HOME/.hermes/tools/python-3.14.9+20261021-linux-x64/bin/python3}"
echo "== backend store tests (stdlib; also reads your real kejar-orchestrator store, read-only)"
"$PYTHON" -m unittest discover -s tests -v 2>&1 | tail -n 12
if [ -n "$PYTHON_API" ]; then echo "== router tests"; "$PYTHON_API" -m unittest tests.test_api -v 2>&1 | tail -n 8; else echo "== router tests skipped (set PYTHON_API to an interpreter with fastapi+httpx)"; fi
echo "== Hermes plugin validator"; hermes plugins validate . | tail -n 3
echo "== browser checks"; (cd tests/e2e && { [ -d node_modules ] || npm install --silent; } && node run.mjs | tail -n 25)
