# Relatório Técnico — Visão Clássica Local (`vision_router.py`) + Auditoria

**Alvo:** Windows 10 (i3 4ª gen, 8 GB DDR3, sem GPU dedicada, foco 100% gratuito, sem erros `429`)  
**Compatibilidade preservada:** `backups/` intacto e lançadores `.bat`/`.vbs` originais preservados byte a byte (`instalar_e_iniciar.bat`, `iniciar_jarvis_oculto.vbs`, `configurar_chaves_env.bat`, `diagnosticar_jarvis.bat`).

---

## 1. Bugs e Riscos Reais Confirmados na Auditoria

| Arquivo | Função / Linha | Bug / Risco confirmado | Status |
| --- | --- | --- | --- |
| `jarvis_chrome_agent.py` | `ask_gemini_next_step` (11045, 11106, 11130, 11153) | `_compress_image_for_vision` gera **JPEG** (`img_mime`), mas `client.interactions.create` enviava `"mime_type": "image/png"` fixo e o fallback REST (`401`) omitia `mime_type=img_mime`. | **CORRIGIDO** |
| `jarvis_core/hybrid_vision.py` vs `server/hybrid-vision.ts` | `parse_agent_desktop_envelope` (213, 232) | Divergência de schema `agent-desktop` v2.7: TypeScript usava `ref_id` e `window_title`; Python lia apenas `ref`/`id` e `window`, descartando referências válidas. | **CORRIGIDO** |
| `jarvis_core/hybrid_vision.py` | `update_config` (598) | Nomes de chaves divergentes entre UI TS (`agentDesktopHeadedFallback`, `playwrightFirstForWeb`, `moondreamOllamaUrl`, `cloudVisionFallbackEnabled`, `maxStaleRefRetries`) e Python. | **CORRIGIDO** (aliases aceitos) |
| `jarvis_core/hybrid_vision.py` | `resolve_desktop_action` (1134) & `_try_pywinauto_action` (876) | Falsos positivos de verificação: sem `verify_fn`, assumia `(True, "agent_desktop_ok")`; `pywinauto` marcava `verified = True` em `click`/`toggle`/`focus` sem checar estado real. | **CORRIGIDO** (`unverified` explícito + confirmação cruzada em `close`/`focus`) |
| `jarvis_chrome_agent.py` | `close_windows_app` (8031) | Anunciava `"Fechei {raw}."` olhando apenas enumeração de títulos, sem confirmar ausência do processo/foco (falso positivo quando resta diálogo `"Deseja salvar?"` ou processo ativo). | **CORRIGIDO** (`verify_window_closed_cross_confirmed`, >= 2 sinais) |
| `jarvis_chrome_agent.py` | `execute_direct_media_action` (7103–7107) | `pause` e `play` anunciavam sucesso apenas por invocar `v.pause()`/`v.play()` sem reler `v.paused`. | **CORRIGIDO** (lê `v.paused` real pós-ação) |
| `jarvis_chrome_agent.py` | `_ensure_youtube_playing_healthy` (7073–7074) | `except Exception: return True` mascarava erro de avaliação JS como player saudável. | **CORRIGIDO** (loga aviso e retorna `False`) |
| `jarvis_chrome_agent.py` | `set_youtube_fullscreen` (6952–6960) | Risco residual: usa `force=True` e fallback JS `b.click()` em `.ytp-fullscreen-button`. | **DOCUMENTADO** (mantido por compatibilidade com overlays do YouTube) |
| `jarvis_chrome_agent.py` | `ActionLoopDetector` (9988) & loops (11227, 11481) | Usa MD5 do PNG inteiro (sensível a relógio/1 pixel) e não deduplica ROI com TTL; histórico textual (`history[-8:]`) é seguro, mas screenshots inteiros ainda são enviados ao VLM se a camada local não resolver. | **MITIGADO** via `ROICache` + `aHash` 8×8 em `vision_router.py` |

---

## 2. Entregáveis Implementados

- **`jarvis_core/vision_router.py`**:
  - `ROIBox` (coordenadas pixel e normalizadas `0..1000` com clamp seguro).
  - `compute_roi_hash` (`aHash` 8×8 tolerante a ruído de pixel/JPEG via Pillow ou OpenCV, fallback SHA-256) + `ROICache` LRU com TTL e invalidação.
  - `match_template_multiscale` (OpenCV grayscale, escalas `(0.75, 0.85, 1.0, 1.15, 1.25, 1.5)` para DPI 100%/125%/150% e zoom, `Canny` opcional, retorna `low_confidence` abaixo de `0.78`).
  - `preprocess_roi_for_ocr` (grayscale → CLAHE/autocontrast → Otsu/threshold + inversão opcional para tema escuro) + `read_roi_text` (**RapidOCR/ONNX** → **Tesseract local** → callback externo).
  - `cross_confirm_signals` (`>= 2` sinais independentes para confirmar fechamento/ação crítica; detecta contradição explícita).
  - `ProviderCooldown` (cooldown em `429`/erro/timeout).
  - `VisionRouter.resolve(...)`: `[UI/Window State]` → `[Cache/Hash TTL]` → `[OpenCV + OCR local ROI]` → `[Fallback VLM opcional: Gemini -> OpenRouter :free -> Moondream local]`, retornando `status: "low_confidence"` em vez de adivinhar.
- **`jarvis_core/windows_helpers.py`**: adicionados `get_foreground_window_title`, `list_matching_windows`, `is_process_running_windows`, `verify_window_closed_cross_confirmed` e `verify_window_focused_cross_confirmed`.
- **`jarvis_core/hybrid_vision.py`**: paridade com `server/hybrid-vision.ts`, fim dos falsos positivos `verified=True`, acoplamento com `VisionRouter`.
- **`jarvis_chrome_agent.py`**: delegação fina para `jarvis_core.vision_router` e `verify_window_closed_cross_confirmed`, correção de MIME JPEG/PNG e checagens de `pause`/`play`/saúde do YouTube.
- **`requirements_visao_hibrida.txt`**: `opencv-python-headless`, `numpy`, `pywinauto`/`uiautomation` (Windows), `psutil` e nota opcional para `rapidocr-onnxruntime`.
- **`diagnosticar_visao_hibrida.py`**: sonda camada clássica local + executa autoteste offline do `VisionRouter` com **0 chamadas de API**.

---

## 3. Resultados dos Testes

- **Ambiente executado:** `Linux 4.19.0-gvisor x86_64`, `Python 3.11.2` (`isRealWindows: false`, sem OpenCV/RapidOCR/Tesseract/chaves neste container).
- **APROVADOS (Linux/Python):**
  - `py_compile` em todos os módulos `.py` (`jarvis_chrome_agent.py`, `diagnosticar_visao_hibrida.py`, `jarvis_core/*.py`).
  - `diagnosticar_visao_hibrida.py`: **0 chamadas de API**, `29.73 MB` RSS, **6/6** autotestes offline OK (`crossConfirm2Signals`, `crossConfirmBlocks1Signal`, `crossConfirmDetectsContradiction`, `cooldownBlocks429`, `returnsLowConfidenceInsteadOfGuessing`).
  - Regressão completa: **7/7 APROVADO** (`modules_registered=8`, `roi_hash_and_ttl_cache`, `cross_confirm_window_helpers`, `vision_router_full_cascade`, `opencv_optional_graceful`, `hybrid_vision_ts_parity_fixes`, `jarvis_chrome_agent_bugfixes`).
  - Build Node complementar (`tsc --noEmit`): aprovado.
- **PENDENTES (Windows 10 real):** validação física de `EnumWindows`/`tasklist`, OpenCV multi-escala real com DPI 125%/150%, OCR RapidOCR/Tesseract em capturas reais, e cooldown em `429` real de API.

---

## 4. Plano de Rollback

1. **Rollback apenas de configuração da Visão Híbrida:** use `HybridVisionEngine.rollback(backup_id)` ou `POST /api/hybrid-vision/rollback` (backups automáticos SHA-256 em `.jarvis_self_manage/hybrid_vision_backups/`).
2. **Rollback completo ao código original (`66dcfa1f`):**
   - Preserve seus dados pessoais (`.env`, `jarvis_memoria.db`, `jarvis_ferramentas.json`).
   - Confira a integridade: `sha256sum backups/jarvis-original-66dcfa1f.tar.gz` (esperado: `3138a2b52ede7b01c14792dd64ecef5970ad2fb85ee68c3153c97f0d638617b8`).
   - Extraia `backups/jarvis-original-66dcfa1f.tar.gz` sobre a pasta do projeto.
   - Remova `jarvis_core/vision_router.py` e `jarvis_core/hybrid_vision.py` somente se desejar voltar ao estado puro original.

---

## 5. Checklist de Teste Manual no Windows 10 (i3 4ª gen, 8 GB DDR3)

1. **Instalação leve:** rodar `instalar_visao_hibrida.bat` (instala `opencv-python-headless`, `numpy`, `pywinauto`, `uiautomation`, `psutil`; se quiser OCR sem instalar Tesseract, instale também `pip install rapidocr-onnxruntime`).
2. **Diagnóstico zero-cota:** rodar `diagnosticar_visao_hibrida.bat` e confirmar `apiCallsUsed: 0` e quais motores apareceram como `DISPONIVEL` em `diagnostico_visao_hibrida_python.json`.
3. **Fechar janela com diálogo aberto (sem falso positivo):**
   - Abra o Bloco de Notas, digite algo e peça *"Jarvis, fecha o bloco de notas"*.
   - Esperado: como o diálogo `"Salvar?"` mantém janela/processo vivo, a confirmação cruzada **não** deve anunciar fechamento concluído.
   - Descarte/salve e feche normalmente; repita o teste em uma janela vazia → deve confirmar fechamento por `>= 2` sinais.
4. **Achar ícone com DPI/zoom diferente:**
   - Salve um recorte PNG pequeno de um botão (ex.: ícone `Play` ou `Fechar`).
   - Teste em zoom `100%`, `125%` e `150%` via `match_template_multiscale(...)`.
   - Esperado: `status="matched"` com `confidence >= 0.78` e `scale` correspondente; ao esconder o ícone, deve retornar `status="low_confidence"` (sem clique cego).
5. **Ler texto de status em ROI:**
   - Recorte uma região pequena (ex.: barra de status do player ou diálogo `"Salvar como"`) e chame `read_roi_text(img, roi=..., invert_dark_ui=True)` em tema escuro.
   - Esperado: leitura local sem rede e cache hit (`cacheHit=True`) na 2ª consulta idêntica dentro do TTL.
6. **Simular falha `429` de API:**
   - Chame `VisionRouter.resolve(..., allow_vlm_fallback=True, vlm_providers=[("gemini", fn_429), ("openrouter", fn_ok)])`.
   - Esperado: 1ª chamada entra em cooldown para `gemini` e faz fallback para `openrouter`; 2ª chamada pula `gemini` direto sem repetir `429`.
7. **Lançadores preservados:** abrir `diagnosticar_jarvis.bat` e `iniciar_jarvis_oculto.vbs` e confirmar inicialização normal mesmo sem `agent-desktop` ou chaves.
