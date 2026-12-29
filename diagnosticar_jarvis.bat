@echo off
setlocal EnableExtensions
title Jarvis - Diagnostico Automatico

set "SCRIPT_DIR=%~dp0"
set "AGENT_PATH=%SCRIPT_DIR%jarvis_chrome_agent.py"
set "REPORT_PATH=%SCRIPT_DIR%jarvis_diagnostico.txt"

echo ========================================================
echo   JARVIS - DIAGNOSTICO AUTOMATICO (WINDOWS 10/11)
echo ========================================================
echo.

if not exist "%AGENT_PATH%" (
  echo [FALHA] Arquivo jarvis_chrome_agent.py nao encontrado nesta pasta.
  echo Extraia novamente o jarvis-voz-local.zip completo.
  echo.
  pause
  exit /b 1
)
if not exist "%SCRIPT_DIR%jarvis_core\__init__.py" (
  echo [FALHA] Pasta modular jarvis_core\ ausente. Extraia o ZIP completo mantendo as subpastas.
  echo.
  pause
  exit /b 1
)

call :detect_python
if not defined PYTHON_EXE (
  echo [FALHA] Python 3.10+ nao encontrado neste computador.
  echo De dois cliques em instalar_e_iniciar.bat para instalar automaticamente.
  echo.
  pause
  exit /b 1
)

"%PYTHON_EXE%" -c "import sys; sys.exit(0 if sys.version_info >= (3,10) else 1)" >nul 2>&1
if errorlevel 1 (
  echo [FALHA] O Python encontrado e anterior ao 3.10.
  echo De dois cliques em instalar_e_iniciar.bat para instalar o Python 3.12.
  echo.
  pause
  exit /b 1
)

"%PYTHON_EXE%" -c "import google.genai, playwright, pydantic, PIL, pytesseract, pystray, sounddevice, numpy, websockets, pyautogui, mss, pyperclip" >nul 2>&1
if errorlevel 1 (
  echo [FALHA] Alguma biblioteca obrigatoria ainda nao foi instalada.
  echo De dois cliques em instalar_e_iniciar.bat primeiro para instalar tudo automaticamente.
  echo.
  pause
  exit /b 1
)

echo Executando autoteste completo ^(nenhuma chave sera exibida^)...
echo.
"%PYTHON_EXE%" "%AGENT_PATH%" --self-test
set "TEST_EXIT=%ERRORLEVEL%"

echo.
if exist "%REPORT_PATH%" (
  echo Abrindo relatorio legivel em jarvis_diagnostico.txt...
  start "" notepad.exe "%REPORT_PATH%"
)
if not "%TEST_EXIT%"=="0" (
  echo [AVISO] Alguma verificacao falhou. Veja os detalhes no Bloco de Notas.
  echo         Para reparar automaticamente, de dois cliques em instalar_e_iniciar.bat.
) else (
  echo [OK] Diagnostico concluido. Veja os detalhes no Bloco de Notas.
)
echo.
echo Pressione qualquer tecla para fechar esta janela.
pause >nul
exit /b %TEST_EXIT%

:detect_python
set "PYTHON_EXE="
for /f "delims=" %%I in ('where python.exe 2^>nul') do (
  echo "%%I" | find /i "WindowsApps" >nul
  if errorlevel 1 (
    if not defined PYTHON_EXE set "PYTHON_EXE=%%I"
  )
)
if defined PYTHON_EXE exit /b 0
for %%V in (Python313 Python312 Python311 Python310) do (
  if exist "%LOCALAPPDATA%\Programs\Python\%%V\python.exe" (
    set "PYTHON_EXE=%LOCALAPPDATA%\Programs\Python\%%V\python.exe"
    exit /b 0
  )
  if exist "%ProgramFiles%\%%V\python.exe" (
    set "PYTHON_EXE=%ProgramFiles%\%%V\python.exe"
    exit /b 0
  )
  if exist "%ProgramFiles(x86)%\%%V\python.exe" (
    set "PYTHON_EXE=%ProgramFiles(x86)%\%%V\python.exe"
    exit /b 0
  )
)
exit /b 1
