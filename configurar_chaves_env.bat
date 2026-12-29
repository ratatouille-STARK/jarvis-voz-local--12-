@echo off
setlocal EnableExtensions
title Jarvis - Configurar Chaves (.env)
cd /d "%~dp0"

set "ENV_PATH=%~dp0.env"
set "ENV_EXAMPLE=%~dp0.env.example"

if not exist "%ENV_PATH%" (
  if exist "%ENV_EXAMPLE%" (
    copy /Y "%ENV_EXAMPLE%" "%ENV_PATH%" >nul
    echo [OK] Arquivo .env criado a partir de .env.example.
  ) else (
    echo GEMINI_API_KEY=>"%ENV_PATH%"
    echo OPENROUTER_API_KEY=>>"%ENV_PATH%"
    echo [OK] Arquivo .env basico criado.
  )
) else (
  echo [OK] Arquivo .env existente preservado ^(nao foi sobrescrito^).
)

echo Abrindo o arquivo .env REAL no Bloco de Notas...
start "" notepad.exe "%ENV_PATH%"
exit /b 0
