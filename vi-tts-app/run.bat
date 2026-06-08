@echo off
chcp 65001 >nul
setlocal

echo ============================================================
echo   Vi-TTS Studio - Local Web App
echo ============================================================

set "APP_DIR=%~dp0"
set "ROOT_DIR=%APP_DIR%.."
set "VENV_ACTIVATE=%ROOT_DIR%\venv\Scripts\activate.bat"

where python >nul 2>&1
if errorlevel 1 (
    echo [LOI] Khong tim thay Python. Vui long cai dat Python 3.10+
    pause
    exit /b 1
)

if exist "%VENV_ACTIVATE%" (
    echo [INFO] Kich hoat virtualenv...
    call "%VENV_ACTIVATE%"
) else (
    echo [WARN] Khong tim thay virtualenv tai ..\venv
    echo        Khuyen nghi: python -m venv ..\venv
)

if not exist "%APP_DIR%models" mkdir "%APP_DIR%models"
if not exist "%APP_DIR%reference" mkdir "%APP_DIR%reference"

cd /d "%APP_DIR%backend"

echo.
echo [INFO] Khoi dong server tai http://localhost:5000
echo [INFO] Nhan Ctrl+C de dung
echo.

start /b cmd /c "timeout /t 3 >nul && start http://localhost:5000"

python app.py
pause
