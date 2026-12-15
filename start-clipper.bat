@echo off
title Universal Clipper Launcher
setlocal
cd /d "%~dp0"

rem Single-instance guard: if port 8000 or 5173 is already listening,
rem an old Clipper is still open. Starting again would create a second
rem backend/frontend pair and jobs would go to the wrong window - so
rem warn and stop. Nothing is closed automatically; closing the old
rem windows is always the user's own action.
set "CLIPPER_ALREADY_RUNNING="
netstat -ano | findstr /C:":8000 " | findstr /C:"LISTENING" >nul && set "CLIPPER_ALREADY_RUNNING=8000"
netstat -ano | findstr /C:":5173 " | findstr /C:"LISTENING" >nul && set "CLIPPER_ALREADY_RUNNING=5173"
if defined CLIPPER_ALREADY_RUNNING (
    echo ============================================
    echo   Clipper is already running!
    echo ============================================
    echo.
    echo Port %CLIPPER_ALREADY_RUNNING% is already in use, so an old
    echo Clipper window is still open. Starting again would create a
    echo second copy, and jobs would go to the wrong window.
    echo.
    echo Please close the "Clipper Backend" and "Clipper Frontend"
    echo windows first, then run start-clipper.bat again.
    echo.
    echo Nothing was started, and nothing was closed automatically.
    echo.
    pause
    exit /b 1
)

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
set "PATH=%~dp0web\backend\.venv\Lib\site-packages\nvidia\cublas\bin;%~dp0web\backend\.venv\Lib\site-packages\nvidia\cudnn\bin;%PATH%"

echo Starting backend...
start "Clipper Backend" /D "%~dp0web\backend" cmd /k ".venv\Scripts\python -m uvicorn app:app --port 8000"

echo Starting frontend...
start "Clipper Frontend" /D "%~dp0web\frontend" cmd /k "npm run dev -- --strictPort"

echo Waiting for servers to wake up...
timeout /t 6 /nobreak >nul

echo Opening browser...
start http://localhost:5173

echo.
echo Done! Two windows are running the servers.
echo To STOP: close the "Clipper Backend" and "Clipper Frontend" windows.
echo.
pause
