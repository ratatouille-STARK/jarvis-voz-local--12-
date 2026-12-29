@echo off
setlocal
cd /d "%~dp0"

rem Modo rapido Python-only por padrao (NAO sobe Node/TS/Bun).
rem Mantem intactos os lancadores originais instalar_e_iniciar.bat / iniciar_jarvis_oculto.vbs.
if not defined JARVIS_ENABLE_NODE_UI set "JARVIS_ENABLE_NODE_UI=0"
if not defined JARVIS_HYBRID_MOONDREAM_ENABLED set "JARVIS_HYBRID_MOONDREAM_ENABLED=0"
if not defined JARVIS_AUTO_LEVEL set "JARVIS_AUTO_LEVEL=max"
if not defined JARVIS_AUTOBOOT_CHECK set "JARVIS_AUTOBOOT_CHECK=1"
if not defined JARVIS_SELF_HEAL set "JARVIS_SELF_HEAL=0"

if not exist ".env" (
    if exist ".env.example" (
        copy /y ".env.example" ".env" >nul
    ) else (
        echo GEMINI_API_KEY=>".env"
    )
)

set "PYBIN=python"
if exist ".venv\Scripts\python.exe" set "PYBIN=.venv\Scripts\python.exe"

rem Auto-boot silencioso (0 API): grava resumo curto em diagnostico_visao_hibrida_python.json e jarvis_autoboot.log
if "%JARVIS_AUTOBOOT_CHECK%"=="1" (
    "%PYBIN%" diagnosticar_visao_hibrida.py --quiet >nul 2>&1
)

"%PYBIN%" jarvis_chrome_agent.py %*
exit /b %errorlevel%
