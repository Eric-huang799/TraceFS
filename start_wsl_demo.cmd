@echo off
setlocal
cd /d "%~dp0"
python -B demo_wsl.py --distro Ubuntu-24.04
if errorlevel 1 echo Demo did not finish. Check Python and WSL. See README.md.
pause
