@echo off
rem SAX-CE Bridge: opens the bridge window (python\saxce.py).
cd /d "%~dp0python"
where python >nul 2>nul || (
  echo Python is needed: https://www.python.org/ ^(3.10 or newer^)
  pause
  exit /b 1
)
python -c "import serial" 2>nul || python -m pip install -r requirements.txt
python saxce.py
if errorlevel 1 pause
