@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo ============================================================
echo   Stock Alert Monitor
echo   Keep this window open while monitoring.
echo   Logs are saved in the logs folder.
echo ============================================================
echo.

where python >nul 2>nul
if exist "%~dp0python\python.exe" (
    "%~dp0python\python.exe" stock_alert.py
    goto end
)
if %errorlevel%==0 (
    python stock_alert.py
    goto end
)

where py >nul 2>nul
if %errorlevel%==0 (
    py -3 stock_alert.py
    goto end
)

echo [ERROR] Python was not found.
echo Please install Python 3.8+ from https://www.python.org/downloads/
echo and tick "Add python.exe to PATH" during installation.

:end
echo.
echo Program exited. Press any key to close this window.
pause >nul
