@echo off
chcp 65001 > nul
setlocal EnableExtensions
cd /d "%~dp0"
set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"

set "LAUNCHED="
call :TRY_PY "%~dp0.venv\Scripts\python.exe"
if defined LAUNCHED exit /b 0

call :TRY_PY "%LocalAppData%\Programs\Python\Python311\python.exe"
if defined LAUNCHED exit /b 0
call :TRY_PY "%LocalAppData%\Programs\Python\Python312\python.exe"
if defined LAUNCHED exit /b 0
call :TRY_PY "%LocalAppData%\Programs\Python\Python313\python.exe"
if defined LAUNCHED exit /b 0
call :TRY_PY "C:\Program Files\Python311\python.exe"
if defined LAUNCHED exit /b 0
call :TRY_PY "C:\Program Files\Python312\python.exe"
if defined LAUNCHED exit /b 0

for /f "usebackq delims=" %%E in (`python -c "import sys, PyQt6, openpyxl, PIL, uiautomation, comtypes; print(sys.executable)" 2^>nul`) do (
    if not defined LAUNCHED if exist "%%E" (
        call :LAUNCH_EXE "%%E"
    )
)
if defined LAUNCHED exit /b 0

echo ======================================================================
echo  Chua cai dat moi truong hoac thu muc vua duoc di chuyen.
echo  Dang tu dong chay "1_Cai_Dat_Moi_Truong.bat" de cai dat 1 lan...
echo ======================================================================
echo.
call "%~dp01_Cai_Dat_Moi_Truong.bat"
if errorlevel 1 exit /b 1

call :TRY_PY "%~dp0.venv\Scripts\python.exe"
if defined LAUNCHED exit /b 0
pause
exit /b 1

:TRY_PY
if not exist "%~1" exit /b 1
"%~1" -c "import PyQt6, openpyxl, PIL, uiautomation, comtypes" > nul 2>&1
if errorlevel 1 exit /b 1
call :LAUNCH_EXE "%~1"
exit /b 0

:LAUNCH_EXE
if exist "%~dp1pythonw.exe" (
    start "" "%~dp1pythonw.exe" "%~dp0main.py"
) else (
    start "" "%~1" "%~dp0main.py"
)
set "LAUNCHED=1"
exit /b 0
