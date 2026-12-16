@echo off
chcp 65001 >nul
setlocal

echo ====================================================================
echo   Installation de CamerounMaison Amenities Extractor (Windows)
echo ====================================================================
echo.

cd /d "%~dp0"

where python >nul 2>&1
if errorlevel 1 (
    echo [ERREUR] Python 3.10+ n'est pas detecte dans le PATH.
    echo Veuillez installer Python depuis https://www.python.org/downloads/
    pause
    exit /b 1
)

echo [1/4] Creation de l'environnement virtuel local (.venv)...
if not exist ".venv\Scripts\python.exe" (
    python -m venv .venv
    if errorlevel 1 (
        echo [ERREUR] Impossible de creer .venv.
        pause
        exit /b 1
    )
) else (
    echo       .venv existe deja, conservation de l'environnement.
)

echo [2/4] Mise a jour de pip...
".venv\Scripts\python.exe" -m pip install --upgrade pip

echo [3/4] Installation des dependances Python (requirements.txt)...
".venv\Scripts\python.exe" -m pip install -r requirements.txt
if errorlevel 1 (
    echo [ERREUR] Echec de l'installation des dependances Python.
    pause
    exit /b 1
)

echo [4/4] Installation du navigateur Chromium pour Playwright...
".venv\Scripts\python.exe" -m playwright install chromium
if errorlevel 1 (
    echo [ERREUR] Echec de l'installation de Playwright Chromium.
    pause
    exit /b 1
)

echo.
echo ====================================================================
echo   Installation terminee avec succes !
echo   Double-cliquez sur run.bat pour lancer l'application.
echo ====================================================================
pause
endlocal
