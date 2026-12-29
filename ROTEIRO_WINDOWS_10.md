# Roteiro de Validação Real — Windows 10 (i3 4ª gen, 8 GB DDR3, CPU-only)

Todos os comandos abaixo devem ser executados na raiz do projeto extraído (`jarvis-python-original-visao-hibrida`) no **PowerShell** (ou CMD onde indicado).

## 0. Modo rápido Python-only e diagnóstico base (0 chamadas de API)
```powershell
python -m pip install -r requirements_visao_hibrida.txt
# Opcional (OCR ONNX leve em CPU, não bloqueia startup se ausente):
# python -m pip install rapidocr-onnxruntime
python diagnosticar_visao_hibrida.py
```
Para iniciar sem subir Node/TS/Bun:
```cmd
iniciar_python_rapido.bat
```

## 1. EnumWindows / tasklist + fechamento com diálogo aberto (sem falso positivo)
```powershell
# Abra o Bloco de Notas, digite algo sem salvar e clique em X deixando o diálogo "Deseja salvar?" aberto
Start-Process notepad.exe
Start-Sleep -Seconds 1
python -c "from jarvis_core.windows_helpers import list_matching_windows, is_process_running_windows, verify_window_closed_cross_confirmed; print('janelas:', list_matching_windows(('notepad','bloco de notas'))); print('tasklist:', is_process_running_windows(('notepad.exe',))); print('fechou?:', verify_window_closed_cross_confirmed(('notepad','bloco de notas'), ('notepad.exe',)))"
```
Esperado: enquanto o diálogo estiver aberto, `fechou?` deve retornar `'confirmed': False` (nunca falso positivo).

## 2. `match_template_multiscale` em DPI 100% / 125% / 150%
Ajuste a escala do Windows em **Configurações → Tela → Escala e layout** (100%, depois 125%, depois 150%) e execute:
```powershell
python -c "import cv2, numpy as np, time; from jarvis_core.vision_router import match_template_multiscale, ROIBox, DEFAULT_SCALES, EXTENDED_SCALES; img = np.zeros((720,1280,3), dtype=np.uint8); tpl = np.full((32,80,3), 220, dtype=np.uint8); img[100:132,200:280] = tpl; sb = cv2.imencode('.png', img)[1].tobytes(); tb = cv2.imencode('.png', tpl)[1].tobytes(); t0=time.perf_counter(); r=match_template_multiscale(sb, tb, roi=ROIBox(150,60,220,140)); print('scales:', DEFAULT_SCALES, 'ms:', round((time.perf_counter()-t0)*1000,2), 'res:', r)"
```
Para escalas extremas (ex.: DPI 150% fora das 3 escalas rápidas `(0.85, 1.0, 1.25)`), passe `scales=EXTENDED_SCALES`.

## 3. OCR local em captura real (ROI)
```powershell
python -c "import io, time; from PIL import ImageGrab; from jarvis_core.vision_router import VisionRouter, ROIBox; buf = io.BytesIO(); ImageGrab.grab(bbox=(0,0,500,200)).save(buf, format='PNG'); vr = VisionRouter(); t0=time.perf_counter(); res = vr.resolve(purpose='ocr_win10_check', screen_bytes=buf.getvalue(), roi=ROIBox(0,0,500,200), allow_vlm_fallback=False); print('ms:', round((time.perf_counter()-t0)*1000,2), 'res:', res)"
```
Confirme a engine local usada (`rapidocr_onnx` ou `pytesseract`), o status e a latência em `ms`.

## 4. `ProviderCooldown` em `429` real
```powershell
python -c "from jarvis_core.vision_router import ProviderCooldown; cd = ProviderCooldown(default_cooldown_s=30); cd.trip('gemini', seconds=30, reason='HTTP 429 real'); print('disponivel?:', cd.is_available('gemini')); print('snapshot:', cd.snapshot())"
```
Durante os 30s após um `429` real, novas chamadas ao mesmo provedor devem ser bloqueadas automaticamente.

## 5. Rollback rápido para o original (commit `66dcfa1f`)
No **PowerShell**:
```powershell
tar -xzf backups\jarvis-original-66dcfa1f.tar.gz -C .
Get-FileHash instalar_e_iniciar.bat, iniciar_jarvis_oculto.vbs, configurar_chaves_env.bat, diagnosticar_jarvis.bat -Algorithm SHA256
```
No **CMD**:
```cmd
tar -xzf backups\jarvis-original-66dcfa1f.tar.gz -C .
```
Os 4 arquivos originais acima preservam seus hashes byte-a-byte de `backups/original_files.sha256`.
