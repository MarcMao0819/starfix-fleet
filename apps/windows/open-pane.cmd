@echo off
setlocal
if not defined FLEET_HOME set "FLEET_HOME=%LOCALAPPDATA%\Starfix\fleet"
set "PATH=%~dp0;%PATH%"
if not defined FLEET_WEZTERM (
  set "FLEET_WEZTERM=wezterm.exe"
  where wezterm.exe >nul 2>&1
  if errorlevel 1 set "FLEET_WEZTERM=%ProgramFiles%\WezTerm\wezterm.exe"
)
"%FLEET_WEZTERM%" start --cwd "%USERPROFILE%" -- python "%~dp0scripts\fleet-board\wezterm_members.py" --home "%FLEET_HOME%"
if errorlevel 1 pause
