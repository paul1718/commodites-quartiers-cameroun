@echo off
chcp 65001 >nul
setlocal

cd /d "%~dp0"

if not exist ".venv\Scripts\python.exe" (
    echo [INFO] Environnement virtuel introuvable. Lancement de install.bat...
    call "%~dp0install.bat"
    if errorlevel 1 exit /b 1
)

REM Selection instantanee d'un port libre a partir de 8502 (laisse 8501 libre)
for /f "usebackq delims=" %%P in (`".venv\Scripts\python.exe" -c "from core import find_free_port; print(find_free_port(8502))"`) do set "APP_PORT=%%P"

echo ====================================================================
echo   Lancement de CamerounMaison Amenities Extractor
echo   Interface web locale : http://localhost:%APP_PORT%
echo   (Port 8501 laisse libre pour votre autre application)
echo ====================================================================
echo.

".venv\Scripts\python.exe" -m streamlit run app.py --server.port %APP_PORT% --server.address localhost
endlocal
