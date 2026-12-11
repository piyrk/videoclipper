@echo off
title Universal Clipper Launcher
cd /d "C:\Users\Piyush Kumar\Desktop\aads"

echo ============================================
echo   Universal Clipper starting...
echo   Backend : http://localhost:8000
echo   Frontend: http://localhost:5173
echo ============================================
echo.

set PYTHONUTF8=1
rem Your private API keys live in clipper-keys.bat next to this file.
rem That file is gitignored - it never goes to GitHub.
if exist "%~dp0clipper-keys.bat" call "%~dp0clipper-keys.bat"
rem GPU libraries for Whisper (installed via pip into the backend venv).
rem Harmless if absent - transcription then falls back to CPU automatically.
set "PATH=C:\Users\Piyush Kumar\Desktop\aads\web\backend\.venv\Lib\site-packages\nvidia\cublas\bin;C:\Users\Piyush Kumar\Desktop\aads\web\backend\.venv\Lib\site-packages\nvidia\cudnn\bin;%PATH%"

echo Starting backend...
start "Clipper Backend" cmd /k "cd /d ""C:\Users\Piyush Kumar\Desktop\aads\web\backend"" && set "PYTHONUTF8=1" && .venv\Scripts\python -m uvicorn app:app --port 8000"

echo Starting frontend...
start "Clipper Frontend" cmd /k "cd /d ""C:\Users\Piyush Kumar\Desktop\aads\web\frontend"" && npm run dev"

echo Waiting for servers to wake up...
timeout /t 6 /nobreak >nul

echo Opening browser...
start http://localhost:5173

echo.
echo Done! Two windows are running the servers.
echo To STOP: close the "Clipper Backend" and "Clipper Frontend" windows.
echo.
pause
