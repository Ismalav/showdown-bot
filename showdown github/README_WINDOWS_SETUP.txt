IAASUKA NEXT - WINDOWS INSTALLATION (QUICK GUIDE)

This folder is ready for Windows.

==================================================
1) PREREQUISITES
==================================================
You must install the following on the Windows PC:

- Node.js LTS (includes npm)
  https://nodejs.org/

- Python 3.11+ (check "Add Python to PATH")
  https://www.python.org/downloads/windows/

Verification (Command Prompt):
- node --version
- npm --version
- py -3 --version   (or python --version)

==================================================
2) START THE WEB VERSION (simple)
==================================================
Option A (double-click):
- launch-win.bat

This script will:
- create a local .venv if missing
- install Python runtime dependencies
- install Node dependencies
- launch the full app

Then open:
http://127.0.0.1:5177

==================================================
3) START THE DESKTOP APP VERSION (Electron)
==================================================
Option B (double-click):
- launch-app-win.bat

This script starts the desktop window.

==================================================
4) BUILD A WINDOWS INSTALLER (.exe)
==================================================
In a terminal opened in this folder:

- npm install
- npm run app:build:win

Output:
- dist-app/
  - setup NSIS (.exe)
  - portable version (if configured)

==================================================
5) IF IT DOES NOT START
==================================================
- Check the ports:
  - 5177 (app)
  - 50562 (backend legacy runtime)

- If antivirus blocks Python/Node, allow this folder.

- If npm/pip fails:
  - reopen the terminal as administrator
  - rerun launch-win.bat

==================================================
6) WHAT IS INCLUDED
==================================================
- runtime/ with server.py, train_local.py, models, pokemon-showdown
- Windows launch scripts
- Electron desktop app
- Quagsire icon (mac + windows)

==================================================
7) SHARING
==================================================
You can share this folder as-is:
- IAASUKA_NEXT_WINDOWS

On the target Windows machine:
- unzip
- double-click launch-win.bat (or launch-app-win.bat)
