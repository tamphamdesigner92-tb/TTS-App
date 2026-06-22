#!/usr/bin/env bash
set -e

echo "============================================================"
echo "  Vi-TTS Studio - Local Web App"
echo "============================================================"

APP_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT_DIR="$(cd "$APP_DIR/.." && pwd)"

mkdir -p "$APP_DIR/models" "$APP_DIR/reference"

VENV_PYTHON="$ROOT_DIR/venv/bin/python"
if [ ! -x "$VENV_PYTHON" ]; then
    echo "[LOI] Khong tim thay Python virtualenv: $VENV_PYTHON"
    echo "      Khong dung Python he thong vi se thieu VieNeu-TTS."
    exit 1
fi

cd "$APP_DIR/backend"

echo ""
echo "[INFO] Khoi dong server tai http://localhost:5000"
echo "[INFO] Python: $VENV_PYTHON"
echo "[INFO] Nhan Ctrl+C de dung"
echo ""

(sleep 3 && python3 -c "import webbrowser; webbrowser.open('http://localhost:5000')" 2>/dev/null || true) &

"$VENV_PYTHON" app.py
