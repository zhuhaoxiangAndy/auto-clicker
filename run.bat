@echo off
setlocal
cd /d "%~dp0"

where pyw >nul 2>nul
if not errorlevel 1 (
    start "" pyw -3.14 "%~dp0auto_clicker.pyw"
    exit /b 0
)

where pythonw >nul 2>nul
if not errorlevel 1 (
    start "" pythonw "%~dp0auto_clicker.pyw"
    exit /b 0
)

echo.
echo Python 3.14 with tkinter was not found.
echo Install Python 3.14, then double-click this file again.
echo.
pause