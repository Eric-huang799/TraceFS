@echo off
setlocal
cd /d "%~dp0"
if exist "TraceFS.exe" (
    start "" "%~dp0TraceFS.exe"
    exit /b
)
if exist "work\studio\TraceFS.exe" (
    start "" "%~dp0work\studio\TraceFS.exe"
    exit /b
)
if not exist "work\studio\host\TraceFS.Host.exe" (
    python -B -m winbuild.compile_ui --host-only
    if errorlevel 1 (
        pause
        exit /b 1
    )
)
python -B -m winbuild.studio
if errorlevel 1 pause
