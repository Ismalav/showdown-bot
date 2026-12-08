@echo off
setlocal ENABLEDELAYEDEXPANSION
cd /d "%~dp0"

where node >nul 2>&1
if errorlevel 1 (
  echo [IAASUKA Next] Missing requirement: node
  echo Install Node.js from https://nodejs.org/
  exit /b 1
)

where npm >nul 2>&1
if errorlevel 1 (
  echo [IAASUKA Next] Missing requirement: npm
  echo Install Node.js from https://nodejs.org/
  exit /b 1
)

set "BASE_PYTHON="
where py >nul 2>&1 && set "BASE_PYTHON=py -3"
if not defined BASE_PYTHON (
  where python >nul 2>&1 && set "BASE_PYTHON=python"
)
if not defined BASE_PYTHON (
  echo [IAASUKA Next] Missing requirement: Python 3
  echo Install Python from https://www.python.org/downloads/windows/
  exit /b 1
)

if not exist .venv\Scripts\python.exe (
  echo [IAASUKA Next] Creating local Python venv...
  %BASE_PYTHON% -m venv .venv
  if errorlevel 1 exit /b 1
)

if not exist runtime\pokemon-showdown\node_modules (
  echo [IAASUKA Next] Installing Showdown dependencies...
  pushd runtime\pokemon-showdown
  call npm install
  if errorlevel 1 (
    popd
    exit /b 1
  )
  popd
)

set "PYTHON_CMD=.venv\Scripts\python.exe"
%PYTHON_CMD% -c "import flask, flask_cors, requests, poke_env, torch" >nul 2>&1
if errorlevel 1 (
  echo [IAASUKA Next] Installing Python dependencies for legacy backend...
  %PYTHON_CMD% -m pip install -r runtime\requirements.txt
  if errorlevel 1 exit /b 1
)

if not exist node_modules (
  echo [IAASUKA Next] Installing dependencies...
  call npm install
  if errorlevel 1 exit /b 1
)

echo [IAASUKA Next] Starting app...
start "" "http://127.0.0.1:5177"
call npm run start:all
exit /b %errorlevel%
