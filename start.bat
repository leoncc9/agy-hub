@echo off
chcp 65001 >nul
cd /d "%~dp0"
if exist "dist\AntigravityProHub\AntigravityProHub.exe" (
    start "" "dist\AntigravityProHub\AntigravityProHub.exe"
    exit /b 0
)
if exist ".venv\Scripts\pythonw.exe" (
    start "" ".venv\Scripts\pythonw.exe" desktop_app.py
    exit /b 0
)
echo [Antigravity Pro Hub] Starting web server fallback at http://127.0.0.1:8787 ...
start "" http://127.0.0.1:8787
python server.py --host 127.0.0.1 --port 8787
