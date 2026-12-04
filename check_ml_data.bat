@echo off
setlocal enabledelayedexpansion

echo ========================================================================
echo   University Timetabler - ML Dataset Discovery and Readiness Check
echo ========================================================================
echo.

cd /d "%~dp0"

set "PY=python"
if exist "venv\Scripts\python.exe" (
    "venv\Scripts\python.exe" --version >nul 2>&1
    if not errorlevel 1 set "PY=venv\Scripts\python.exe"
)

echo Using Python: %PY%
%PY% --version
if errorlevel 1 (
    echo [ERROR] Python was not found in PATH or venv\Scripts\python.exe.
    echo         Please install Python 3.10+ and run: pip install -r requirements.txt
    exit /b 1
)

set "EXTRA_FLAGS="
for %%A in (%*) do (
    if /I "%%~A"=="--real-only" set "EXTRA_FLAGS=--real-only"
    if /I "%%~A"=="--demo" set "EXTRA_FLAGS=--demo"
)

echo.
echo [1/3] Inspecting uploaded institutional dataset batches...
%PY% -m ml.cli inspect-uploads
if errorlevel 1 (
    echo [ERROR] Failed to inspect uploads.
    exit /b 1
)

echo.
echo [2/3] Validating dataset schemas, source provenance, and row counts...
%PY% -m ml.cli validate-data %EXTRA_FLAGS%
if errorlevel 1 (
    echo [WARNING] Validation reported issues. See details above.
)

echo.
echo [3/3] Checking per-model READY_TO_TRAIN status...
%PY% -m ml.cli readiness %EXTRA_FLAGS%
set "RC=%ERRORLEVEL%"

echo.
echo ========================================================================
echo   Readiness check finished. NO models were trained by this script.
echo   To train all READY_TO_TRAIN models locally in one command, run:
echo     train_ml.bat
echo ========================================================================
exit /b %RC%
