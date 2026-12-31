@echo off
chcp 65001 > nul
setlocal EnableExtensions
cd /d "%~dp0"
set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"

title CAI DAT MOI TRUONG - TOOL ZALO CA NHAN

echo ======================================================================
echo            CAI DAT MOI TRUONG - TOOL ZALO CA NHAN
echo ======================================================================
echo  Thu muc cai dat: %~dp0
echo  Vui long giu ket noi Internet on dinh trong qua trinh cai dat...
echo ======================================================================
echo.

set "PY_EXE="
call :FIND_PYTHON
if defined PY_EXE goto :PYTHON_READY

echo [1/4] May tinh chua co Python 3.10-3.13. Dang tu dong tai va cai dat Python 3.11...
echo       Co the mat 1-3 phut tuy toc do mang, vui long khong tat cua so nay.
echo.

where winget > nul 2>&1
if not errorlevel 1 (
    echo   - Dang cai Python 3.11 qua winget...
    winget install -e --id Python.Python.3.11 --scope user --silent --accept-package-agreements --accept-source-agreements
    call :FIND_PYTHON
)
if defined PY_EXE goto :PYTHON_READY

echo   - Dang tai bo cai chinh thuc Python 3.11.9 64-bit tu python.org...
powershell -NoProfile -ExecutionPolicy Bypass -Command "[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12; Invoke-WebRequest -Uri 'https://www.python.org/ftp/python/3.11.9/python-3.11.9-amd64.exe' -OutFile (Join-Path $env:TEMP 'python-3.11.9-amd64.exe') -UseBasicParsing"
if exist "%TEMP%\python-3.11.9-amd64.exe" (
    echo   - Dang cai dat Python 3.11.9...
    "%TEMP%\python-3.11.9-amd64.exe" /quiet InstallAllUsers=0 PrependPath=1 Include_pip=1 Include_test=0
    del /f /q "%TEMP%\python-3.11.9-amd64.exe" > nul 2>&1
)
call :FIND_PYTHON
if defined PY_EXE goto :PYTHON_READY

echo.
echo [LOI] Khong tu dong cai duoc Python 3.11!
echo Hay cai thu cong Python 3.11 64-bit tai:
echo   https://www.python.org/downloads/release/python-3119/
echo Luu y tich chon "Add python.exe to PATH", sau do chay lai file nay!
echo.
pause
exit /b 1

:PYTHON_READY
echo [1/4] Da tim thay Python hop le:
echo       "%PY_EXE%"
"%PY_EXE%" --version
echo.

set "VENV_DIR=%~dp0.venv"
set "VENV_PY=%VENV_DIR%\Scripts\python.exe"

echo [2/4] Dang thiet lap moi truong ao rieng .venv ...
if exist "%VENV_PY%" (
    "%VENV_PY%" -c "import sys; assert sys.version_info.major == 3" > nul 2>&1
    if errorlevel 1 (
        echo   - Phat hien .venv cu khong tuong thich duong dan moi, dang tao lai...
        rmdir /s /q "%VENV_DIR%"
    )
)

if not exist "%VENV_PY%" (
    "%PY_EXE%" -m venv "%VENV_DIR%"
    if errorlevel 1 (
        echo [LOI] Khong tao duoc moi truong ao .venv!
        pause
        exit /b 1
    )
)

"%VENV_PY%" -m pip --version > nul 2>&1
if errorlevel 1 (
    echo   - Dang kich hoat pip trong .venv...
    "%VENV_PY%" -m ensurepip --upgrade
)
echo   [OK] Moi truong .venv da san sang.
echo.

echo [3/4] Dang cai dat cac thu vien can thiet PyQt6, openpyxl, xlrd, Pillow, uiautomation, comtypes...
"%VENV_PY%" -m pip install --upgrade pip --disable-pip-version-check
"%VENV_PY%" -m pip install --upgrade -r "%~dp0requirements.txt" --disable-pip-version-check
if errorlevel 1 (
    echo.
    echo   - Thu cai lai 1 lan nua khong dung cache...
    "%VENV_PY%" -m pip install --no-cache-dir --upgrade -r "%~dp0requirements.txt" --disable-pip-version-check
    if errorlevel 1 (
        echo.
        echo [LOI] Cai dat thu vien that bai! Hay kiem tra ket noi mang/Firewall va chay lai.
        pause
        exit /b 1
    )
)
echo.

echo [4/4] Dang kiem tra toan bo thu vien va module cua Tool...
"%VENV_PY%" -c "import PyQt6, openpyxl, xlrd, PIL, uiautomation, comtypes; import core.auth_manager, core.vn_parser, core.campaign_store, core.campaign_worker, core.exporter, core.win32_input, core.zalo_driver, ui.login_dialog, ui.main_window; print('  [OK] Tat ca thu vien va module cua TOOL ZALO CA NHAN da san sang 100%%!')"
if errorlevel 1 (
    echo.
    echo [LOI] Kiem tra module bi loi! Hay chup man hinh nay de ho tro.
    pause
    exit /b 1
)

echo.
set "ZALO_FOUND="
if exist "%LocalAppData%\Programs\Zalo\Zalo.exe" set "ZALO_FOUND=%LocalAppData%\Programs\Zalo\Zalo.exe"
if not defined ZALO_FOUND if exist "C:\Program Files (x86)\Zalo\Zalo.exe" set "ZALO_FOUND=C:\Program Files (x86)\Zalo\Zalo.exe"
if not defined ZALO_FOUND if exist "C:\Program Files\Zalo\Zalo.exe" set "ZALO_FOUND=C:\Program Files\Zalo\Zalo.exe"

if defined ZALO_FOUND (
    echo [OK] Da phat hien Zalo PC tren may:
    echo      "%ZALO_FOUND%"
) else (
    echo [LUU Y] Chua thay ung dung Zalo PC tren may nay!
    echo         Hay tai Zalo PC tai https://zalo.me/pc va dang nhap truoc khi chay Tool.
)

echo.
echo ======================================================================
echo       CAI DAT MOI TRUONG THANH CONG 100%%!
echo       Bay gio ban hay nhap dup file "2_Mo_Tool_Zalo.bat" de su dung!
echo ======================================================================
echo.
pause
exit /b 0

:FIND_PYTHON
call :CHECK_PY "%LocalAppData%\Programs\Python\Python311\python.exe"
if defined PY_EXE exit /b 0
call :CHECK_PY "%LocalAppData%\Programs\Python\Python312\python.exe"
if defined PY_EXE exit /b 0
call :CHECK_PY "%LocalAppData%\Programs\Python\Python313\python.exe"
if defined PY_EXE exit /b 0
call :CHECK_PY "%LocalAppData%\Programs\Python\Python310\python.exe"
if defined PY_EXE exit /b 0
call :CHECK_PY "C:\Program Files\Python311\python.exe"
if defined PY_EXE exit /b 0
call :CHECK_PY "C:\Program Files\Python312\python.exe"
if defined PY_EXE exit /b 0
call :CHECK_PY "C:\Program Files\Python313\python.exe"
if defined PY_EXE exit /b 0
call :CHECK_PY "C:\Python311\python.exe"
if defined PY_EXE exit /b 0
call :CHECK_PY "C:\Python312\python.exe"
if defined PY_EXE exit /b 0
call :CHECK_CMD py -3.11
if defined PY_EXE exit /b 0
call :CHECK_CMD py -3.12
if defined PY_EXE exit /b 0
call :CHECK_CMD py -3.13
if defined PY_EXE exit /b 0
call :CHECK_CMD py -3.10
if defined PY_EXE exit /b 0
call :CHECK_CMD python
exit /b 0

:CHECK_PY
if not exist "%~1" exit /b 1
"%~1" -c "import sys; v = sys.version_info; assert v.major == 3 and v.minor in [10, 11, 12, 13]" > nul 2>&1
if errorlevel 1 exit /b 1
set "PY_EXE=%~1"
exit /b 0

:CHECK_CMD
for /f "usebackq delims=" %%E in (`%* -c "import sys; v = sys.version_info; assert v.major == 3 and v.minor in [10, 11, 12, 13]; print(sys.executable)" 2^>nul`) do (
    if exist "%%E" set "PY_EXE=%%E"
)
exit /b 0
