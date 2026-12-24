@echo off
cd /d "%~dp0"
if exist "gagaa.exe" (
  start "" "gagaa.exe"
) else (
  echo gagaa.exe not built yet. Run: python build_exe.py
  pause
)
