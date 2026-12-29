@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"

echo ========================================================
echo   JARVIS - Diagnostico da Visao Hibrida (Windows 10/11)
echo ========================================================
echo.

if exist ".venv\Scripts\python.exe" (
  ".venv\Scripts\python.exe" diagnosticar_visao_hibrida.py
) else (
  python diagnosticar_visao_hibrida.py
)

echo.
pause
