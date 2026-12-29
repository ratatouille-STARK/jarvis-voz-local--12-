# Relatório de Restauração e Integração Real — JARVIS Python + Visão Híbrida

**Data:** 2026-12-29  
**Repositório original restaurado:** `https://github.com/ratatouille-STARK/jarvis-voz-local--12-`  
**Commit original preservado:** `66dcfa1f` (`first commit`, 15 arquivos Python/Windows)  
**Ambiente dos testes executados:** `Linux 4.19.0-gvisor x86_64` · `Python 3.11.2` · `4 CPUs` · `4096 MB RAM` (`3604.1 MB` livres)  
**Windows real neste ambiente?** **NÃO** (`isRealWindows: false`)

> **Compromisso de integridade:** Nenhum teste executado em Linux ou com *fixtures* é apresentado como teste real de Windows 10/11.

---

## 1. Backup Verificável e Rollback

Antes de qualquer modificação, o commit original `66dcfa1f` foi arquivado intacto:
- **Backup completo:** `backups/jarvis-original-66dcfa1f.tar.gz`
- **SHA-256 do backup:** `3138a2b52ede7b01c14792dd64ecef5970ad2fb85ee68c3153c97f0d638617b8`
- **Checksums individuais dos 15 arquivos originais:** `backups/original_files.sha256`

**Como fazer rollback:** extraia `backups/jarvis-original-66dcfa1f.tar.gz` sobre a pasta do projeto para voltar exatamente ao estado `66dcfa1f`. Para rollback apenas da configuração da Visão Híbrida, use `POST /api/hybrid-vision/rollback` ou `HybridVisionEngine.rollback(backup_id)`.

---

## 2. Arquivos Restaurados e Novos

### Originais restaurados integralmente (commit `66dcfa1f`)
- `jarvis_chrome_agent.py` (original 15.510 linhas → **15.653 linhas** após integração cirúrgica; **zero funcionalidades removidas**)
- `jarvis_core/__init__.py` (`hybrid_vision` adicionado a `MODULES`)
- `jarvis_core/autonomy.py` (preservado byte a byte)
- `jarvis_core/memory.py` (preservado byte a byte)
- `jarvis_core/sandbox.py` (preservado byte a byte)
- `jarvis_core/security.py` (preservado byte a byte)
- `jarvis_core/tool_lab.py` (preservado byte a byte)
- `jarvis_core/windows_helpers.py` (preservado byte a byte)
- `requirements_voz.txt` (preservado byte a byte)
- `configurar_chaves_env.bat` (preservado byte a byte)
- `diagnosticar_jarvis.bat` (preservado byte a byte)
- `iniciar_jarvis_oculto.vbs` (preservado byte a byte)
- `instalar_e_iniciar.bat` (preservado byte a byte)
- `LEIA-ME.txt` (preservado byte a byte)
- `.env.example` (89 linhas originais preservadas + 4 linhas opcionais de Visão Híbrida)

### Integração Real da Visão Híbrida em Python (novos)
- `jarvis_core/hybrid_vision.py` — `HybridVisionEngine`, contrato JSON v2.7 do `vercel-labs/agent-desktop` (refs qualificadas `@snapshot:el`, rejeição de refs nuas `@e1`, `STALE_REF` auto-refresh), **Playwright DOM** como 1ª camada web, **agent-desktop UIA** como 1ª camada desktop, fallback real para **pywinauto / uiautomation**, gancho para **Tesseract OCR local**, **Moondream/Ollama sob demanda** (`keep_alive: "0"`, desativado por padrão), cache LRU com TTL, verificação independente pós-ação, métricas de latência/RAM/CPU/API, backup/rollback SHA-256.
- `diagnosticar_visao_hibrida.py` — diagnóstico automático (grava `diagnostico_visao_hibrida_python.json`, sem expor segredos).
- `diagnosticar_visao_hibrida.bat` e `instalar_visao_hibrida.bat` — atalhos Windows 10/11 sem alterar os `.bat` originais.
- `requirements_visao_hibrida.txt` — dependências opcionais (`pywinauto`, `uiautomation`, `psutil` + guia externo).

### Pontos de acoplamento em `jarvis_chrome_agent.py`
1. Importação opcional de `jarvis_core.hybrid_vision` (`agent-desktop` **não** é obrigatório para inicializar).
2. `run_desktop_loop()`: tenta `HYBRID_VISION.resolve_desktop_action(...)` (`agent-desktop` → `pywinauto`/`uiautomation`) **antes** de screenshot e API paga Gemini/OpenRouter, respeitando `PERMISSIONS_MANAGER` e `classify_guardrail`.
3. `run_visual_loop()`: tenta `HYBRID_VISION.resolve_web_action(...)` (**Playwright DOM** → OCR local) **antes** de screenshot e API paga Gemini/OpenRouter.
4. `call_vision_with_auto_fallback()`: contabiliza chamadas reais a Gemini Vision e OpenRouter Vision nas métricas da Visão Híbrida.
5. `LocalUIServer`: expõe `GET /api/hybrid-vision/status` e `POST /api/hybrid-vision/{probe,config,cache/clear,backup,rollback,reset,resolve}`.

### Interface complementar Node.js (mantida sem substituir o Python)
- `server.ts`, `server/`, `public/index.html`, `package.json`, `tsconfig.json`, `metadata.json`, `bun.lock`, `scripts/diagnosticar_visao_hibrida.mjs`.

---

## 3. Funcionalidades Preservadas (Verificação AST)

**25/25 símbolos principais confirmados em `jarvis_chrome_agent.py`:**
`PermissionsManager`, `AgentState`, `LocalUIServer`, `SystemTrayController`, `VoiceSpeaker`, `ContinuousVoiceListener`, `GeminiLiveVoiceSession`, `DesktopExecutor`, `ToolMemoryStore`, `DreamMemoryManager`, `ConversationHistoryStore`, `BrowserSession`, `SelfManager`, `CentralModelRouter`, `run_desktop_loop`, `run_visual_loop`, `close_windows_app`, `open_windows_app`, `execute_direct_media_action`, `set_youtube_fullscreen`, `try_skip_youtube_ad`, `classify_guardrail`, `handle_blocked_action`, `call_vision_with_auto_fallback`, `main`.

**4/4 travas de segurança originais confirmadas em `classify_guardrail`:**
1. `Exclusão de arquivo/dados`
2. `Transação financeira`
3. `Configuração do sistema`
4. `Envio não ditado literalmente`

---

## 4. Resultados dos Testes

### APROVADOS neste ambiente Linux/Python (13/13)
| Teste | Escopo | Resultado | Detalhe |
| --- | --- | --- | --- |
| `py_compile` completo | `linux_python_runtime` | APROVADO | `jarvis_chrome_agent.py`, `diagnosticar_visao_hibrida.py`, `jarvis_core/*.py` |
| `diagnosticar_visao_hibrida.py` | `linux_python_runtime` | APROVADO | Gravou `diagnostico_visao_hibrida_python.json` (`30.29 MB` RSS) |
| `core_modules_loaded` | `linux_python_runtime` | APROVADO | `v2.0.0`, `7` módulos (`hybrid_vision` incluído) |
| `jarvis_chrome_agent_ast_integrity` | `linux_python_runtime` | APROVADO | `15653` linhas, `25/25` símbolos + hooks `HYBRID_VISION` |
| `jarvis_4_guardrails_source` | `linux_python_runtime` | APROVADO | 4/4 travas originais intactas |
| `security_core` | `linux_python_runtime` | APROVADO | token `200`, token inválido `401`, origin inválida `403`, redação OK |
| `memory_and_autonomy` | `linux_python_runtime` | APROVADO | `found=1`, `dedup=True`, `paused=paused` |
| `sandbox_isolation` | `linux_python_runtime` | APROVADO | `stdout=5`, `os.remove` bloqueado |
| `tool_lab_core` | `linux_python_runtime` | APROVADO | Proposta criada (`tool_b446e9d2`) |
| `windows_helpers_logic` | `linux_python_runtime` | APROVADO | YouTube error, `openwith.exe`, título de janela |
| `hv_agent_desktop_contract` | `fixture_pipeline_test` | APROVADO | Ref nua `@e1` rejeitada; `@s1:e4` aceita |
| `hv_6_scenarios_fixture` | `fixture_pipeline_test` | APROVADO | YouTube, Tela cheia, Fechar janela, Abas, Diálogo (`stale_ref_refresh=True`), Campo de texto |
| `hv_fallback_chain` | `linux_python_runtime` | APROVADO | Falha de `agent-desktop` acionou honestamente `pywinauto_uia` |
| `hv_cache_backup_rollback` | `linux_python_runtime` | APROVADO | `cache_hits=1`, backup e rollback (`moondreamEnabled: True→False`) |
| `hv_api_savings_metrics` | `linux_python_runtime` | APROVADO | `avoided=6`, `cloud_after_hook=1`, `rss=50.02 MB`, `cpu=0.47s`, `moondream_ram=0 MB`, `avg_ms=1.83 ms` |

### REPROVADOS
- **0** nos testes executados acima (após corrigir 2 assinaturas do script de teste inline; nenhum bug no código original do Jarvis).

### PENDENTES (Requerem Windows 10/11 real e/ou chaves de API)
- Execução real do binário `agent-desktop` lendo UI Automation de janelas Windows 10/11.
- Execução real do **Playwright** em Chromium Windows (YouTube, abas, tela cheia).
- Execução real do fallback **`pywinauto` / `uiautomation`** no Windows 10/11.
- OCR local real com **Tesseract** (`por+eng`).
- Inferência real sob demanda com **Ollama / Moondream** (`keep_alive: "0"`).
- Chamadas HTTP faturáveis reais às APIs **Gemini** e **OpenRouter** (chaves ausentes neste container).
- Microfone/áudio (`sounddevice`), `pystray` e inicializadores `.bat`/`.vbs` no Windows real.

---

## 5. Como Executar e Validar no Windows 10 / 11

1. Extraia `jarvis-python-original-visao-hibrida.zip`.
2. Execute `instalar_e_iniciar.bat` (instala o JARVIS original completo).
3. *(Opcional)* Execute `instalar_visao_hibrida.bat` para instalar `pywinauto`, `uiautomation` e `psutil` (`requirements_visao_hibrida.txt`) e ver instruções do `agent-desktop`.
4. Execute `diagnosticar_visao_hibrida.bat` para gerar `diagnostico_visao_hibrida_python.json` com o status real do seu Windows.
5. Configure suas chaves no `.env` (`GEMINI_API_KEY`, opcionalmente `OPENROUTER_API_KEY`).
