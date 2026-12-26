@echo off
setlocal DisableDelayedExpansion
cd /d "%~dp0"
title cutout-lab

if exist "runtime\" goto run_runtime
if exist ".venv\Scripts\pythonw.exe" goto run_venv
call "%~dp0install.bat" %*
exit /b %ERRORLEVEL%

:run_runtime
if not exist "%~dp0maintenance.ps1" goto maintenance_missing
powershell.exe -NoLogo -NoProfile -ExecutionPolicy Bypass -File "%~dp0maintenance.ps1" -Mode Prepare -NoPause
if errorlevel 1 goto runtime_error
start "" "runtime\venv\Scripts\pythonw.exe" -B -X utf8 "gui\desktop.py"
exit /b 0

:run_venv
start "" ".venv\Scripts\pythonw.exe" -B -X utf8 "gui\desktop.py"
exit /b 0

:maintenance_missing
chcp 65001 >nul
echo [错误] 缺少文件：maintenance.ps1

:runtime_error
chcp 65001 >nul
echo 请双击「体检.bat」查看具体错误。
pause
exit /b 1
