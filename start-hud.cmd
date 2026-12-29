@echo off
setlocal
cd /d "%~dp0"

if not exist "config.json" (
  copy /Y "config.example.json" "config.json" >nul
  echo Created config.json from config.example.json.
)

where pythonw >nul 2>&1
if %ERRORLEVEL%==0 (
  start "" pythonw "%~dp0hud\hud_bar.pyw"
  exit /b 0
)

where python >nul 2>&1
if %ERRORLEVEL%==0 (
  start "" python "%~dp0hud\hud_bar.pyw"
  exit /b 0
)

echo Python 3.10+ was not found on PATH.
pause
exit /b 1
