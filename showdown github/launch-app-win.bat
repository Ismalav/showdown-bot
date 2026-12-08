@echo off
setlocal ENABLEDELAYEDEXPANSION
cd /d "%~dp0"

where node >nul 2>&1
if errorlevel 1 (
  echo [IAASUKA App] Missing requirement: node
  echo Install Node.js from https://nodejs.org/
  exit /b 1
)

where npm >nul 2>&1
if errorlevel 1 (
  echo [IAASUKA App] Missing requirement: npm
  echo Install Node.js from https://nodejs.org/
  exit /b 1
)

set "BASE_PYTHON="
where py >nul 2>&1 && set "BASE_PYTHON=py -3"
if not defined BASE_PYTHON (
  where python >nul 2>&1 && set "BASE_PYTHON=python"
)
if not defined BASE_PYTHON (
  echo [IAASUKA App] Missing requirement: Python 3
  echo Install Python from https://www.python.org/downloads/windows/
  exit /b 1
)

if not exist .venv\Scripts\python.exe (
  echo [IAASUKA App] Creating local Python venv...
  %BASE_PYTHON% -m venv .venv
  if errorlevel 1 exit /b 1
)

if not exist runtime\pokemon-showdown\node_modules (
  echo [IAASUKA App] Installing Showdown dependencies...
  pushd runtime\pokemon-showdown
  call npm install
  if errorlevel 1 (
    popd
    exit /b 1
  )
  popd
)

pushd runtime\pokemon-showdown
node -e "require.resolve('pg')" >nul 2>&1
if errorlevel 1 (
  echo [IAASUKA App] Installing missing Showdown dependency: pg...
  call npm install pg
  if errorlevel 1 (
    popd
    exit /b 1
  )
)
popd

set "PYTHON_CMD=.venv\Scripts\python.exe"
%PYTHON_CMD% -c "import flask, flask_cors, requests, poke_env, torch" >nul 2>&1
if errorlevel 1 (
  echo [IAASUKA App] Installing Python dependencies for legacy backend...
  %PYTHON_CMD% -m pip install -r runtime\requirements.txt
  if errorlevel 1 exit /b 1
)

if not exist node_modules (
  echo [IAASUKA App] Installing dependencies...
  call npm install
  if errorlevel 1 exit /b 1
)

echo [IAASUKA App] Launching desktop app...
call npm run app:dev
set "EXIT_CODE=%errorlevel%"

if not "%EXIT_CODE%"=="0" (
  echo.
  echo [IAASUKA App] Desktop app stopped with error code: %EXIT_CODE%
  echo [IAASUKA App] Keep this window open and copy the error above.
  pause
  exit /b %EXIT_CODE%
)

echo.
echo [IAASUKA App] Desktop app closed.
pause
exit /b 0
