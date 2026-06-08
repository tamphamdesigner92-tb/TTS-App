#!/usr/bin/env bash
set -euo pipefail

APP_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
BACKEND_DIR="$APP_DIR/backend"
PID_FILE="$BACKEND_DIR/server.pid"
PORT="${PORT:-5000}"

echo "============================================================"
echo "  Stop Vi-TTS Studio"
echo "============================================================"

if [ -f "$PID_FILE" ]; then
    SERVER_PID="$(tr -d '[:space:]' < "$PID_FILE")"
    if [ -n "$SERVER_PID" ] && kill -0 "$SERVER_PID" 2>/dev/null; then
        echo "[INFO] Dang dung server PID $SERVER_PID..."
        kill "$SERVER_PID" 2>/dev/null || true
        sleep 1
        if kill -0 "$SERVER_PID" 2>/dev/null; then
            kill -9 "$SERVER_PID" 2>/dev/null || true
        fi
    fi
    rm -f "$PID_FILE"
fi

if command -v lsof >/dev/null 2>&1; then
    PORT_PID="$(lsof -tiTCP:"$PORT" -sTCP:LISTEN | head -n 1 || true)"
    if [ -z "$PORT_PID" ]; then
        echo "[OK] Port $PORT da duoc giai phong."
        exit 0
    fi

    CMD="$(ps -p "$PORT_PID" -o command= 2>/dev/null || true)"
    if [[ "$CMD" == *"vi-tts-app/backend/app.py"* ]]; then
        echo "[INFO] Port $PORT van do Vi-TTS giu, dung PID $PORT_PID..."
        kill "$PORT_PID" 2>/dev/null || true
        sleep 1
        if kill -0 "$PORT_PID" 2>/dev/null; then
            kill -9 "$PORT_PID" 2>/dev/null || true
        fi
        echo "[OK] Port $PORT da duoc giai phong."
    else
        echo "[WARN] Port $PORT dang duoc ung dung khac su dung, PID $PORT_PID. Khong dung tien trinh nay."
        exit 1
    fi
else
    echo "[INFO] Khong co lsof; da dung PID file neu co."
fi
