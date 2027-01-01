@echo off
setlocal EnableExtensions

set "REPO_ROOT=%~dp0"
if "%REPO_ROOT:~-1%"=="\" set "REPO_ROOT=%REPO_ROOT:~0,-1%"

set "UNPACKED_EXE=%REPO_ROOT%\desktop\dist\win-unpacked\Council.exe"
if exist "%UNPACKED_EXE%" (
    start "" "%UNPACKED_EXE%"
    exit /b 0
)

for %%F in ("%REPO_ROOT%\desktop\dist\Council-*.exe") do (
    if exist "%%~fF" (
        start "" "%%~fF"
        exit /b 0
    )
)

set "ELECTRON_EXE=%REPO_ROOT%\desktop\node_modules\electron\dist\electron.exe"
if exist "%ELECTRON_EXE%" (
    start "" "%ELECTRON_EXE%" "%REPO_ROOT%\desktop"
    exit /b 0
)

set "ELECTRON_CMD=%REPO_ROOT%\desktop\node_modules\.bin\electron.cmd"
if exist "%ELECTRON_CMD%" (
    start "" "%ELECTRON_CMD%" "%REPO_ROOT%\desktop"
    exit /b 0
)

echo Council Desktop is not installed or packaged yet.
echo Please run:
echo   cd /d "%REPO_ROOT%\desktop" ^&^& npm install
echo Or build a standalone package:
echo   python "%REPO_ROOT%\scripts\build_desktop.py"
echo.
pause
exit /b 1
