@echo off
setlocal DisableDelayedExpansion
chcp 65001 >nul
cd /d "%~dp0"
if not exist "%~dp0maintenance.ps1" (
    echo [错误] 缺少文件：maintenance.ps1
    if /i not "%~1"=="-NoPause" pause
    exit /b 1
)
powershell.exe -NoLogo -NoProfile -ExecutionPolicy Bypass -File "%~dp0maintenance.ps1" -Mode Install %*
exit /b %ERRORLEVEL%
