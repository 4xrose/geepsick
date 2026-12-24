@echo off
cd /d "%~dp0"
if exist "geepsick.exe" (
  start "" "geepsick.exe"
) else (
  echo geepsick.exe not built yet. Run: python build_exe.py
  pause
)
