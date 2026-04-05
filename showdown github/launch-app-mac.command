#!/bin/zsh
set -e

cd "$(dirname "$0")"

if ! command -v node >/dev/null 2>&1; then
  echo "[IAASUKA App] Missing requirement: node"
  echo "Install Node.js on macOS (example): brew install node"
  exit 1
fi

if [ ! -d node_modules ]; then
  echo "[IAASUKA App] Installing dependencies..."
  npm install
fi

if lsof -nP -iTCP:5177 -sTCP:LISTEN >/dev/null 2>&1; then
  echo "[IAASUKA App] Backend already running, opening desktop window..."
  npm run app:open
  exit 0
fi

echo "[IAASUKA App] Launching desktop app..."
npm run app:dev
