@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"

echo ========================================================
echo   JARVIS - Instalar Camadas Opcionais da Visao Hibrida
echo ========================================================
echo.
echo [1/2] Instalando dependencias leves CPU (opencv-python-headless, numpy, pywinauto, uiautomation, psutil)...
if exist ".venv\Scripts\python.exe" (
  ".venv\Scripts\python.exe" -m pip install -r requirements_visao_hibrida.txt
) else (
  python -m pip install -r requirements_visao_hibrida.txt
)

echo.
echo [2/2] Camadas opcionais (NAO bloqueiam o startup se ausentes):
echo   Opcional - RapidOCR ONNX leve em CPU (~15 MB):
echo     pip install rapidocr-onnxruntime
echo   Opcional - agent-desktop (se tiver Node.js):
echo     npm install -g @vercel-labs/agent-desktop
echo   Opcional - Playwright Chromium:
echo     python -m playwright install chromium
echo   Opcional - Tesseract OCR (por+eng):
echo     https://github.com/UB-Mannheim/tesseract/wiki
echo   Opcional - Ollama + Moondream (sob demanda, keep_alive=0):
echo     ollama pull moondream
echo.
echo Rodando diagnostico...
if exist ".venv\Scripts\python.exe" (
  ".venv\Scripts\python.exe" diagnosticar_visao_hibrida.py
) else (
  python diagnosticar_visao_hibrida.py
)
echo.
pause
