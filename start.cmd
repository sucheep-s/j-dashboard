@echo off
setlocal
title J-INVESTECH Dashboard

set "DashboardPython=%USERPROFILE%\.cache\codex-runtimes\codex-primary-runtime\dependencies\python\python.exe"
if exist "%DashboardPython%" (
    "%DashboardPython%" -c "import sqlite3, sys; sys.exit(sys.version_info < (3, 10))" >nul 2>&1
    if not errorlevel 1 goto bundled
)

py.exe -3 -c "import sqlite3, sys; sys.exit(sys.version_info < (3, 10))" >nul 2>&1
if not errorlevel 1 goto launcher

python.exe -c "import sqlite3, sys; sys.exit(sys.version_info < (3, 10))" >nul 2>&1
if not errorlevel 1 goto system

echo Python 3.10 or newer with SQLite is required to start the Dashboard.
pause
exit /b 1

:bundled
"%DashboardPython%" "%~dp0app.py" %*
goto finish

:launcher
py.exe -3 "%~dp0app.py" %*
goto finish

:system
python.exe "%~dp0app.py" %*

:finish
set "DashboardExitCode=%ERRORLEVEL%"
if not "%DashboardExitCode%"=="0" (
    echo.
    echo Dashboard stopped with exit code %DashboardExitCode%.
    pause
)
exit /b %DashboardExitCode%
