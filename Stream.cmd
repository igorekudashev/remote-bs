@echo off
setlocal
cd /d "%~dp0"
if exist "dist\PixelStream\PixelStream.exe" (
  start "" "%~dp0dist\PixelStream\PixelStream.exe"
) else (
  python stream\desktop.py
  if errorlevel 1 pause
)
endlocal
