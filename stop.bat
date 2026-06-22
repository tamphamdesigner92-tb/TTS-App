@echo off
chcp 65001 >nul
setlocal EnableExtensions EnableDelayedExpansion

set "APP_DIR=%~dp0"
set "BACKEND_DIR=%APP_DIR%backend"
set "PID_FILE=%BACKEND_DIR%\server.pid"
set "PORT=5000"

echo ============================================================
echo   Stop Vi-TTS Studio
echo ============================================================

if exist "%PID_FILE%" (
    set /p SERVER_PID=<"%PID_FILE%"
    if not "!SERVER_PID!"=="" (
        echo [INFO] Dang dung server PID !SERVER_PID!...
        taskkill /PID !SERVER_PID! /T /F >nul 2>&1
    )
    del "%PID_FILE%" >nul 2>&1
)

powershell -NoProfile -ExecutionPolicy Bypass -Command ^
  "$conn = Get-NetTCPConnection -LocalPort %PORT% -State Listen -ErrorAction SilentlyContinue | Select-Object -First 1; " ^
  "if (-not $conn) { Write-Host '[OK] Port %PORT% da duoc giai phong.'; exit 0 }; " ^
  "$proc = Get-CimInstance Win32_Process -Filter \"ProcessId=$($conn.OwningProcess)\" -ErrorAction SilentlyContinue; " ^
  "$cmd = if ($proc) { $proc.CommandLine } else { '' }; " ^
  "if ($cmd -and $cmd -like '*vi-tts-app*backend*app.py*') { " ^
  "  Write-Host \"[INFO] Port %PORT% van do Vi-TTS giu, dung PID $($conn.OwningProcess)...\"; " ^
  "  Stop-Process -Id $conn.OwningProcess -Force; " ^
  "  Start-Sleep -Milliseconds 500; " ^
  "  if (Get-NetTCPConnection -LocalPort %PORT% -State Listen -ErrorAction SilentlyContinue) { Write-Host '[WARN] Port %PORT% van chua duoc giai phong.'; exit 1 } " ^
  "  else { Write-Host '[OK] Port %PORT% da duoc giai phong.'; exit 0 } " ^
  "} else { " ^
  "  Write-Host \"[WARN] Port %PORT% dang duoc ung dung khac su dung, PID $($conn.OwningProcess). Khong dung tien trinh nay.\"; exit 1 " ^
  "}"

endlocal
