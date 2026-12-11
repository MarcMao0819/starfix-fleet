@echo off
setlocal
set "PATH=%~dp0;%PATH%"
if not defined FLEET_HOME set "FLEET_HOME=%LOCALAPPDATA%\Starfix\fleet"
python "%~dp0scripts\fleet-board\wezterm_members.py" --home "%FLEET_HOME%" join %*
