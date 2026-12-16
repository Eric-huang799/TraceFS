@echo off
setlocal
cd /d "%~dp0"
python -B demo.py
if errorlevel 1 echo Demo did not finish. Check the messages above.
pause
