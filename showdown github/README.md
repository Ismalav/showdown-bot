# IAASUKA Next (TypeScript Rewrite)

New project in a separate folder, written in TypeScript (not Python for the core app), with a web interface, Electron desktop app, and one-click launchers for Mac/Windows.

## What this project provides

- Robust TypeScript backend (Express)
- Web control interface (services + online + logs + stats)
- One-click Mac launch via `launch-mac.command`
- Integrated process management:
  - Pokemon Showdown
  - Legacy backend (`server.py`) to reuse `.pt` brains
- Clean API to control services and the bot

## Why keep the legacy backend

The `.pt` brains are PyTorch models. To keep your current performance without restarting inference from scratch, IAASUKA Next orchestrates the legacy Python backend instead of removing it.

## Getting Started (Mac)

Option 1 (one click):

1. Double-click `launch-mac.command`
2. Open `http://127.0.0.1:5177`

Option 2 (terminal):

```bash
cd iaasuka-next
npm install
npm run start:all
```

Desktop app (Electron):

1. Double-click `launch-app-mac.command`

## Getting Started (Windows)

Web app + services:

1. Double-click `launch-win.bat`

Desktop app (Electron):

1. Double-click `launch-app-win.bat`

## Main API

- `GET /api/health`
- `GET /api/next/state`
- `POST /api/next/services/start`
- `POST /api/next/services/stop`
- `GET /api/next/logs/showdown`
- `GET /api/next/logs/legacyBackend`
- `GET/POST /api/*` (full proxy to the legacy runtime)

## Build App

- macOS DMG: `npm run app:build`
- Windows NSIS: `npm run app:build:win`
- Windows portable (no installer): `npm run app:build:win:portable`
- both: `npm run app:build:all`

## Recommended next steps

- Add a desktop mode (Electron or Tauri) on top of this base
- Add Playwright E2E tests
- Gradually migrate the AI engine to Rust/C++ if you want zero Python
