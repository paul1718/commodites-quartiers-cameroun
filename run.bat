@echo off
chcp 65001 >nul
setlocal

cd /d "%~dp0"

if not exist ".venv\Scripts\python.exe" (
    echo [INFO] Environnement virtuel introuvable. Lancement de install.bat...
    call "%~dp0install.bat"
    if errorlevel 1 (
        pause
        exit /b 1
    )
)

".venv\Scripts\python.exe" launch.py
if errorlevel 1 (
    echo.
    echo [ERREUR] L'application s'est arretee avec une erreur.
    pause
    exit /b 1
)
endlocal
