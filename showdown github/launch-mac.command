#!/bin/zsh
set -e

cd "$(dirname "$0")"

APP_URL="http://127.0.0.1:5177"

if ! command -v node >/dev/null 2>&1; then
  echo "[IAASUKA Next] Missing requirement: node"
  echo "Install Node.js on macOS (example): brew install node"
  exit 1
fi

if ! command -v npm >/dev/null 2>&1; then
  echo "[IAASUKA Next] Missing requirement: npm"
  echo "Install Node.js/npm on macOS (example): brew install node"
  exit 1
fi

if command -v python3 >/dev/null 2>&1; then
  BASE_PYTHON="python3"
elif command -v python >/dev/null 2>&1; then
  BASE_PYTHON="python"
else
  echo "[IAASUKA Next] Missing requirement: Python"
  echo "Install Python on macOS (example): brew install python"
  exit 1
fi

if [ ! -x .venv/bin/python ]; then
  echo "[IAASUKA Next] Creating local Python venv..."
  "$BASE_PYTHON" -m venv .venv
fi

PYTHON_CMD="${PYTHON_CMD:-./.venv/bin/python}"

if [ ! -d runtime/pokemon-showdown/node_modules ]; then
  echo "[IAASUKA Next] Installing Showdown dependencies..."
  cd runtime/pokemon-showdown
  npm install
  cd - >/dev/null
fi

if ! "$PYTHON_CMD" -c "import flask, flask_cors, requests, poke_env, torch" >/dev/null 2>&1; then
  echo "[IAASUKA Next] Installing Python dependencies for legacy backend..."
  "$PYTHON_CMD" -m pip install -r runtime/requirements.txt
fi

if lsof -nP -iTCP:5177 -sTCP:LISTEN >/dev/null 2>&1; then
  echo "[IAASUKA Next] App already running on :5177"
  curl -s -X POST "$APP_URL/api/next/services/start" -H "Content-Type: application/json" -d '{}' >/dev/null || true
  open "$APP_URL"
  exit 0
fi

if [ ! -d node_modules ]; then
  echo "[IAASUKA Next] Installing dependencies..."
  npm install
fi

echo "[IAASUKA Next] Starting app..."
(sleep 2; open "$APP_URL") >/dev/null 2>&1 &
npm run start:all
