@echo off
setlocal EnableExtensions
chcp 65001 >nul
set "PYTHONUTF8=1"
cd /d "%~dp0"

echo === Catalogue PDF Optimizer - Strict MozJPEG (Windows) ===
echo.

REM 1. Require Python 3 (ignores Windows Store stub)
set "SYS_PY="
py -3 -c "import sys" >nul 2>&1
if %errorlevel%==0 (
    set "SYS_PY=py -3"
) else (
    python -c "import sys" >nul 2>&1
    if %errorlevel%==0 set "SYS_PY=python"
)

if "%SYS_PY%"=="" (
    echo ERROR: Python 3 is not installed on this PC.
    echo Download it from: https://www.python.org/downloads/
    echo IMPORTANT: Check "Add python.exe to PATH" during installation.
    echo.
    pause
    exit /b 1
)

REM 2. One-time virtual environment & package install
set "VENV_PY=%~dp0.venv\Scripts\python.exe"
if not exist "%VENV_PY%" (
    echo First-time setup: installing Python libraries...
    %SYS_PY% -m venv "%~dp0.venv"
    if errorlevel 1 (
        echo ERROR: Failed to create Python environment.
        pause
        exit /b 1
    )
    "%VENV_PY%" -m pip install --upgrade pip >nul
    "%VENV_PY%" -m pip install pymupdf pillow numpy
    if errorlevel 1 (
        echo ERROR: Failed to install required packages. Check internet connection.
        pause
        exit /b 1
    )
    echo.
)

REM 3. Run on dragged files/args, or default to masters\ folder
if "%~1"=="" (
    if not exist "%~dp0masters" mkdir "%~dp0masters"
    if not exist "%~dp0masters\*.pdf" (
        echo Put your Canva Print ^(RGB^) PDFs inside:
        echo   %~dp0masters\
        echo Then double-click run_windows.bat again ^(or drag PDFs directly onto it^).
        echo.
        pause
        exit /b 0
    )
    "%VENV_PY%" "%~dp0build_catalogues.py" "%~dp0masters" --out-dir "%~dp0output"
) else (
    "%VENV_PY%" "%~dp0build_catalogues.py" %* --out-dir "%~dp0output"
)

if errorlevel 1 (
    echo.
    echo FAILED: One or more errors occurred. Review the message above before sending any files.
    echo.
    pause
    exit /b 1
)

echo.
echo SUCCESS! Outputs saved in: %~dp0output
echo.
pause
