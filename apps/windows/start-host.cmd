@echo off
setlocal
if not defined FLEET_HOME set "FLEET_HOME=%LOCALAPPDATA%\Starfix\fleet"
python -c "import sys; sys.exit(sys.version_info < (3, 9))"
if errorlevel 1 (
  echo Install Python 3.9 or newer and enable PATH. See the HTML guide.
  pause
  exit /b 1
)
"%~dp0Starfix.exe" -host -wezterm -fleet-home "%FLEET_HOME%"
if errorlevel 1 pause
