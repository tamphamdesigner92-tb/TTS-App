#!/usr/bin/env bash
set -e

echo "============================================================"
echo "  Vi-TTS Studio - Local Web App"
echo "============================================================"

APP_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT_DIR="$(cd "$APP_DIR/.." && pwd)"

mkdir -p "$APP_DIR/models" "$APP_DIR/reference"

if [ -f "$ROOT_DIR/venv/bin/activate" ]; then
    echo "[INFO] Kich hoat virtualenv..."
    # shellcheck source=/dev/null
    source "$ROOT_DIR/venv/bin/activate"
else
    echo "[WARN] Khong tim thay virtualenv tai ../venv"
    echo "       Khuyen nghi: python3 -m venv ../venv"
fi

cd "$APP_DIR/backend"

echo ""
echo "[INFO] Khoi dong server tai http://localhost:5000"
echo "[INFO] Nhan Ctrl+C de dung"
echo ""

(sleep 3 && python3 -c "import webbrowser; webbrowser.open('http://localhost:5000')" 2>/dev/null || true) &

python3 app.py
