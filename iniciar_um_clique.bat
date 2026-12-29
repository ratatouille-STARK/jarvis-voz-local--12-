@echo off
setlocal EnableExtensions
cd /d "%~dp0"

rem Fluxo de um clique — Windows 10 (i3 4a gen, 8 GB DDR3, Python-only por padrao)
rem NAO sobe Node/TS/Bun e preserva backups/, .env e lancadores originais.
set "JARVIS_ENABLE_NODE_UI=0"
set "JARVIS_AUTO_LEVEL=max"
set "JARVIS_AUTOBOOT_CHECK=1"
set "JARVIS_SELF_HEAL=0"
if not defined JARVIS_HYBRID_MOONDREAM_ENABLED set "JARVIS_HYBRID_MOONDREAM_ENABLED=0"

rem 0) Garante .env sem sobrescrever chaves ja preenchidas
if not exist ".env" (
    if exist ".env.example" (
        copy /y ".env.example" ".env" >nul
        echo [0/4] Arquivo .env criado a partir de .env.example.
    ) else (
        echo GEMINI_API_KEY=>".env"
        echo [0/4] Arquivo .env basico criado.
    )
)

set "PYBIN=%JARVIS_PYTHON_EXE%"
if not defined PYBIN (
    if exist ".venv\Scripts\python.exe" (
        set "PYBIN=.venv\Scripts\python.exe"
    ) else (
        set "PYBIN=python"
    )
)

rem 1) Checagem/instalacao leve de requirements_visao_hibrida.txt (opcionais NAO bloqueiam)
if exist "requirements_visao_hibrida.txt" (
    "%PYBIN%" -c "import cv2, numpy" >nul 2>&1
    if errorlevel 1 (
        echo [1/4] Instalando dependencias leves CPU ^(requirements_visao_hibrida.txt^)...
        "%PYBIN%" -m pip install --disable-pip-version-check -r requirements_visao_hibrida.txt >nul 2>&1
        if errorlevel 1 (
            echo [AVISO] Dependencia opcional ausente ^(ex.: rapidocr-onnxruntime^) - seguindo com fallback local.
        )
    ) else (
        echo [1/4] Dependencias leves CPU ja presentes.
    )
)

rem 2) Limpeza segura de caches/logs temporarios (NUNCA backups/, .env ou lancadores)
if exist "limpar_temp_seguro.py" (
    echo [2/4] Executando limpeza segura de temporarios...
    "%PYBIN%" limpar_temp_seguro.py
)

rem 3) Diagnostico rapido offline (0 API)
if "%JARVIS_AUTOBOOT_CHECK%"=="1" if exist "diagnosticar_visao_hibrida.py" (
    echo [3/4] Rodando diagnostico rapido offline ^(0 API^)...
    "%PYBIN%" diagnosticar_visao_hibrida.py --quiet
)

rem 4) Abertura direta do Jarvis em Python (sem Node/TS/Bun)
echo [4/4] Iniciando Jarvis em modo rapido Python-only ^(AUTO_LEVEL=%JARVIS_AUTO_LEVEL%^)...
"%PYBIN%" jarvis_chrome_agent.py %*
exit /b %errorlevel%
