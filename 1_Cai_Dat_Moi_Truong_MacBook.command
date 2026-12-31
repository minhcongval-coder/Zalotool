#!/bin/bash
set -u

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
cd "$SCRIPT_DIR" || exit 1

export PYTHONUTF8=1
export PYTHONIOENCODING=utf-8

echo "======================================================================"
echo "      CAI DAT MOI TRUONG MACBOOK (macOS) - TOOL ZALO CA NHAN"
echo "======================================================================"
echo " Thu muc cai dat: $SCRIPT_DIR"
echo " Ho tro: MacBook chip Apple Silicon (M1/M2/M3/M4) & Intel"
echo " Vui long giu ket noi Internet on dinh trong qua trinh cai dat..."
echo "======================================================================"
echo ""

# Go bo co quarantine macOS (neu giai nen tu file tai ve mang)
xattr -dr com.apple.quarantine "$SCRIPT_DIR" 2>/dev/null || true
chmod +x "$SCRIPT_DIR/1_Cai_Dat_Moi_Truong_MacBook.command" "$SCRIPT_DIR/2_Mo_Tool_Zalo_MacBook.command" 2>/dev/null || true

find_valid_python() {
    local candidates=(
        "/opt/homebrew/bin/python3.11"
        "/opt/homebrew/bin/python3.12"
        "/opt/homebrew/bin/python3.13"
        "/opt/homebrew/bin/python3"
        "/Library/Frameworks/Python.framework/Versions/3.11/bin/python3"
        "/Library/Frameworks/Python.framework/Versions/3.12/bin/python3"
        "/Library/Frameworks/Python.framework/Versions/3.13/bin/python3"
        "/usr/local/bin/python3.11"
        "/usr/local/bin/python3.12"
        "/usr/local/bin/python3"
        "$(command -v python3 2>/dev/null || true)"
    )
    for py in "${candidates[@]}"; do
        [ -n "$py" ] && [ -x "$py" ] || continue
        if "$py" -c "import sys; assert (3, 10) <= sys.version_info[:2] <= (3, 13)" >/dev/null 2>&1; then
            echo "$py"
            return 0
        fi
    done
    return 1
}

PY_EXE="$(find_valid_python || true)"

if [ -z "$PY_EXE" ]; then
    echo "[1/4] MacBook chua co Python 3.10-3.13. Dang tu dong cai dat Python 3.11..."
    if command -v brew >/dev/null 2>&1; then
        echo "  - Phat hien Homebrew -> dang cai python@3.11..."
        brew install python@3.11 || true
        PY_EXE="$(find_valid_python || true)"
    fi
fi

if [ -z "$PY_EXE" ]; then
    echo "  - Dang tai bo cai chinh thuc Python 3.11.9 Universal2 (M1/M2/M3/M4 & Intel) tu python.org..."
    PKG_TMP="/tmp/python-3.11.9-macos11.pkg"
    curl -fsSL "https://www.python.org/ftp/python/3.11.9/python-3.11.9-macos11.pkg" -o "$PKG_TMP" || true
    if [ -f "$PKG_TMP" ]; then
        echo "  - Dang mo trinh cai dat Python 3.11.9. Hay bam 'Continue / Tiep tuc' de cai xong, sau do bam ENTER tai cua so nay!"
        open -W "$PKG_TMP" || open "$PKG_TMP"
        read -r -p "  >>> Sau khi cai xong Python 3.11.9, bam phim ENTER de tiep tuc... " _
        rm -f "$PKG_TMP" 2>/dev/null || true
        PY_EXE="$(find_valid_python || true)"
    fi
fi

if [ -z "$PY_EXE" ]; then
    echo ""
    echo "[LOI] Khong tim thay Python 3.10-3.13 tren MacBook!"
    echo "Hay tai va cai thu cong tai: https://www.python.org/downloads/macos/"
    echo "Sau khi cai xong, bam dup lai file 1_Cai_Dat_Moi_Truong_MacBook.command!"
    read -r -p "Bam ENTER de dong cua so..." _
    exit 1
fi

echo "[1/4] Da tim thay Python hop le: $PY_EXE"
"$PY_EXE" --version
echo ""

VENV_DIR="$SCRIPT_DIR/.venv"
VENV_PY="$VENV_DIR/bin/python"

echo "[2/4] Dang thiet lap moi truong ao rieng .venv ..."
if [ -x "$VENV_PY" ]; then
    if ! "$VENV_PY" -c "import sys; assert sys.version_info.major == 3" >/dev/null 2>&1; then
        echo "  - Phat hien .venv cu khong tuong thich, dang tao lai..."
        rm -rf "$VENV_DIR"
    fi
fi

if [ ! -x "$VENV_PY" ]; then
    "$PY_EXE" -m venv "$VENV_DIR"
    if [ $? -ne 0 ]; then
        echo "[LOI] Khong tao duoc moi truong ao .venv!"
        read -r -p "Bam ENTER de dong cua so..." _
        exit 1
    fi
fi

"$VENV_PY" -m ensurepip --upgrade >/dev/null 2>&1 || true
echo "  [OK] Moi truong .venv da san sang."
echo ""

echo "[3/4] Dang cai dat cac thu vien cho MacBook (PyQt6, openpyxl, xlrd, Pillow, PyObjC Quartz/Cocoa)..."
"$VENV_PY" -m pip install --upgrade pip --disable-pip-version-check
if ! "$VENV_PY" -m pip install --upgrade -r "$SCRIPT_DIR/requirements.txt" --disable-pip-version-check; then
    echo "  - Thu cai lai 1 lan nua khong dung cache..."
    if ! "$VENV_PY" -m pip install --no-cache-dir --upgrade -r "$SCRIPT_DIR/requirements.txt" --disable-pip-version-check; then
        echo ""
        echo "[LOI] Cai dat thu vien that bai! Kiem tra ket noi mang va chay lai."
        read -r -p "Bam ENTER de dong cua so..." _
        exit 1
    fi
fi
echo ""

echo "[4/4] Dang kiem tra toan bo thu vien, module & quyen MacBook..."
if ! "$VENV_PY" -c "import PyQt6, openpyxl, xlrd, PIL, Quartz, ApplicationServices, AppKit; import core.auth_manager, core.vn_parser, core.campaign_store, core.campaign_worker, core.exporter, core.macos_input, core.macos_zalo_driver, core.zalo_driver, ui.login_dialog, ui.main_window; print('  [OK] Tat ca thu vien va module MacBook da san sang 100%!')" ; then
    echo "[LOI] Kiem tra module bi loi! Hay chup man hinh nay de duoc ho tro."
    read -r -p "Bam ENTER de dong cua so..." _
    exit 1
fi

echo ""
if [ -d "/Applications/Zalo.app" ] || [ -d "$HOME/Applications/Zalo.app" ]; then
    echo "[OK] Da phat hien ung dung Zalo tren MacBook."
else
    echo "[LUU Y] Chua thay Zalo trong /Applications/Zalo.app."
    echo "        Hay tai Zalo cho macOS tai: https://zalo.me/pc"
fi

# Kiem tra quyen Tro nang (Accessibility) bat buoc tren macOS de dieu khien Zalo
AX_OK="$("$VENV_PY" -c "from core.macos_input import is_accessibility_trusted; print('1' if is_accessibility_trusted(False) else '0')" 2>/dev/null || echo '0')"
if [ "$AX_OK" = "1" ]; then
    echo "[OK] Quyen Tro nang (Accessibility) tren MacBook da duoc cap!"
else
    echo ""
    echo "======================================================================"
    echo " [QUAN TRONG TREN MACBOOK] CAP QUYEN TRO NANG (ACCESSIBILITY) 1 LAN:"
    echo "  1. Mo: Cai dat he thong (System Settings)"
    echo "  2. Vao: Quyen rieng tu & Bao mat (Privacy & Security) -> Tro nang (Accessibility)"
    echo "  3. BAT cong tac cho 'Terminal' (va 'Python' neu co trong danh sach)"
    echo "======================================================================"
    open "x-apple.systempreferences:com.apple.preference.security?Privacy_Accessibility" 2>/dev/null || true
fi

echo ""
echo "======================================================================"
echo "  CAI DAT THANH CONG 100%! HAY BAM DUP '2_Mo_Tool_Zalo_MacBook.command'"
echo "  (Lan dau mo Tool se yeu cau nhap User & Mat khau, sau do tu luu lai)"
echo "======================================================================"
read -r -p "Bam ENTER de hoan tat..." _
exit 0
