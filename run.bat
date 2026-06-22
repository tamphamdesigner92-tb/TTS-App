@echo off
chcp 65001 >nul
setlocal

echo ============================================================
echo   Vi-TTS Studio - Local Web App
echo ============================================================

set "APP_DIR=%~dp0"
set "ROOT_DIR=%APP_DIR%.."
set "VENV_PYTHON=%ROOT_DIR%\venv\Scripts\python.exe"

if not exist "%VENV_PYTHON%" (
    echo [LOI] Khong tim thay Python virtualenv:
    echo       %VENV_PYTHON%
    echo       Khong dung Python he thong vi se thieu VieNeu-TTS.
    pause
    exit /b 1
)

if not exist "%APP_DIR%models" mkdir "%APP_DIR%models"
if not exist "%APP_DIR%reference" mkdir "%APP_DIR%reference"

cd /d "%APP_DIR%backend"

echo.
echo [INFO] Khoi dong server tai http://localhost:5000
echo [INFO] Python: %VENV_PYTHON%
echo [INFO] Nhan Ctrl+C de dung
echo.

start /b cmd /c "timeout /t 3 >nul && start http://localhost:5000"

"%VENV_PYTHON%" app.py
pause
