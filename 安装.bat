@echo off
setlocal DisableDelayedExpansion
call "%~dp0install.bat" %*
exit /b %ERRORLEVEL%
