#!/bin/bash
set -u

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
cd "$SCRIPT_DIR" || exit 1

export PYTHONUTF8=1
export PYTHONIOENCODING=utf-8

VENV_PY="$SCRIPT_DIR/.venv/bin/python"

if [ ! -x "$VENV_PY" ] || ! "$VENV_PY" -c "import PyQt6, openpyxl, PIL, Quartz, ApplicationServices, AppKit" >/dev/null 2>&1; then
    echo "======================================================================"
    echo " Chua cai dat moi truong MacBook hoac thu muc vua duoc di chuyen."
    echo " Dang tu dong chay '1_Cai_Dat_Moi_Truong_MacBook.command' 1 lan..."
    echo "======================================================================"
    chmod +x "$SCRIPT_DIR/1_Cai_Dat_Moi_Truong_MacBook.command" 2>/dev/null || true
    "$SCRIPT_DIR/1_Cai_Dat_Moi_Truong_MacBook.command" || exit 1
fi

echo "Dang mo TOOL ZALO CA NHAN tren MacBook..."
nohup "$VENV_PY" "$SCRIPT_DIR/main.py" >/dev/null 2>&1 &
sleep 1
exit 0
