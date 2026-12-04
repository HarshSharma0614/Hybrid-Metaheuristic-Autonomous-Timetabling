@echo off
setlocal enabledelayedexpansion

echo ========================================================================
echo   University Timetabler - Local ML Training Runner (All 4 Models)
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
    echo [ERROR] Python was not found. Install Python 3.10+ and run: pip install -r requirements.txt
    exit /b 1
)

set "EXTRA_FLAGS="
set "MODEL_ARG=--all-ready"
set "CUTOFF=14"
set "NEXT_IS="

for %%A in (%*) do (
    if "!NEXT_IS!"=="model" (
        set "MODEL_ARG=--model %%~A"
        set "NEXT_IS="
    ) else if "!NEXT_IS!"=="cutoff" (
        set "CUTOFF=%%~A"
        set "NEXT_IS="
    ) else if /I "%%~A"=="--real-only" (
        set "EXTRA_FLAGS=--real-only"
    ) else if /I "%%~A"=="--demo" (
        set "EXTRA_FLAGS=--demo"
    ) else if /I "%%~A"=="--model" (
        set "NEXT_IS=model"
    ) else if /I "%%~A"=="--cutoff-days" (
        set "NEXT_IS=cutoff"
    )
)

echo Checking required ML libraries ^(scikit-learn, joblib, matplotlib^)...
%PY% -c "import sklearn, joblib, matplotlib, pandas, numpy" 2>nul
if errorlevel 1 (
    echo [ERROR] Missing ML dependencies. Please install them first:
    echo         %PY% -m pip install -r requirements.txt
    exit /b 1
)

echo.
echo [Step 1/3] Checking dataset readiness before training...
%PY% -m ml.cli readiness %EXTRA_FLAGS% --cutoff-days %CUTOFF%
echo.

echo [Step 2/3] Training all READY_TO_TRAIN models independently ^(OULAD cutoff=%CUTOFF% days^)...
%PY% -m ml.cli train %MODEL_ARG% %EXTRA_FLAGS% --cutoff-days %CUTOFF%
set "TRAIN_RC=%ERRORLEVEL%"

echo.
echo [Step 3/3] Post-training status summary:
%PY% -m ml.cli status %EXTRA_FLAGS% --cutoff-days %CUTOFF%

echo.
if not "%TRAIN_RC%"=="0" (
    echo [WARNING] One or more models were skipped or failed. Review the output above.
    echo           Successful artifacts from other models were preserved safely.
    exit /b %TRAIN_RC%
)

echo ========================================================================
echo   Local training run complete!
echo   Artifacts saved under ml\artifacts\^<model_key^>\ with source provenance.
echo   Start the website and open Admin -^> ML Intelligence ^(/admin/ml^).
echo ========================================================================
exit /b 0
