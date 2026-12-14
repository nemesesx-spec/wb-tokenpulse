@echo off
setlocal EnableExtensions
title WB TokenPulse — Painel de Telemetria e Controle de Tokens
cd /d "%~dp0"

set "PORT=31420"
set "URL=http://127.0.0.1:%PORT%"

REM Check if server is already listening on port 31420
powershell -NoProfile -Command "try { $r = Invoke-WebRequest -Uri '%URL%/api/health' -TimeoutSec 1 -UseBasicParsing; if ($r.StatusCode -eq 200) { exit 0 } else { exit 1 } } catch { exit 1 }"
if %errorlevel%==0 (
    goto :OPEN_UI
)

REM Prefer project venv pythonw (sem janela de terminal), else system pythonw
set "PYW_EXE=%~dp0.venv\Scripts\pythonw.exe"
if not exist "%PYW_EXE%" set "PYW_EXE=pythonw"

start "" "%PYW_EXE%" "%~dp0app\run_server_silent.pyw"

REM Wait briefly for server boot
for /L %%i in (1,1,15) do (
    timeout /t 1 /nobreak >nul
    powershell -NoProfile -Command "try { $r = Invoke-WebRequest -Uri '%URL%/api/health' -TimeoutSec 1 -UseBasicParsing; if ($r.StatusCode -eq 200) { exit 0 } else { exit 1 } } catch { exit 1 }"
    if not errorlevel 1 goto :OPEN_UI
)

:OPEN_UI
REM Ensure Windows Tray Alert Sentinel (yellow/red token alarms near clock) is running
set "PYW_SYS=%LOCALAPPDATA%\Programs\Python\Python313\pythonw.exe"
if exist "%PYW_SYS%" (
    start "" "%PYW_SYS%" "%~dp0app\tray_alerts.pyw"
)

REM Open in crisp app-window mode via Edge if available, else default browser
if exist "%ProgramFiles(x86)%\Microsoft\Edge\Application\msedge.exe" (
    start "" "%ProgramFiles(x86)%\Microsoft\Edge\Application\msedge.exe" --app=%URL%
) else if exist "%ProgramFiles%\Microsoft\Edge\Application\msedge.exe" (
    start "" "%ProgramFiles%\Microsoft\Edge\Application\msedge.exe" --app=%URL%
) else (
    start "" "%URL%"
)
exit /b 0
