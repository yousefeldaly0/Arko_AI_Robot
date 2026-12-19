@echo off
setlocal
cd /d "%~dp0"

echo ========================================================
echo          Arko AI Robot - First-Time Auto Setup
echo ========================================================
echo.

REM 1. Find Python (prefer Python 3.11 if installed via py launcher, else default python)
set "PY_CMD="
where py >nul 2>&1 && (
    py -3.11 --version >nul 2>&1 && set "PY_CMD=py -3.11"
)
if "%PY_CMD%"=="" (
    where python >nul 2>&1 && set "PY_CMD=python"
)
if "%PY_CMD%"=="" (
    echo [ERROR] Python was not found in PATH.
    echo         Install Python 3.11+ from https://www.python.org/downloads/
    echo         ^(check "Add Python to PATH" during installation^), then re-run setup.bat.
    pause
    exit /b 1
)

echo [1/3] Creating virtual environment (.venv) if missing...
if not exist ".venv\Scripts\python.exe" (
    %PY_CMD% -m venv .venv
    if errorlevel 1 (
        echo [ERROR] Failed to create .venv.
        pause
        exit /b 1
    )
) else (
    echo       .venv already exists - reusing it.
)

echo.
echo [2/3] Installing Python packages from requirements.txt...
".venv\Scripts\python.exe" -m pip install --upgrade pip
".venv\Scripts\pip.exe" install -r requirements.txt
if errorlevel 1 (
    echo [ERROR] pip install failed. Check your internet connection and retry.
    pause
    exit /b 1
)

echo.
echo [3/3] Downloading AI models (Kokoro TTS, Whisper STT, Ollama gemma3:4b)...
".venv\Scripts\python.exe" setup.py
set "SETUP_RC=%ERRORLEVEL%"

echo.
echo ========================================================
if "%SETUP_RC%"=="0" (
    echo   Setup complete! Run Arko wirelessly with:
    echo   .\.venv\Scripts\python.exe main.py --wifi --language en --esp-mic --esp-speaker
    echo.
    echo   Or test without hardware:
    echo   .\.venv\Scripts\python.exe main.py --mock-serial --text
) else (
    echo   Python packages are installed, but one or more models could not be
    echo   downloaded yet ^(see warnings above, e.g. install/start Ollama from
    echo   https://ollama.com^). Re-run setup.bat anytime to finish!
)
echo ========================================================
pause
exit /b %SETUP_RC%
