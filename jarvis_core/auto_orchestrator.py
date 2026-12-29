"""Orquestrador de automação ponta a ponta (zero dependência pesada, 0 chamadas de API).

Recursos:
  1. Política de autonomia configurável (`JARVIS_AUTO_LEVEL=strict|balanced|max`).
     - `max`: executa ações reversíveis/rotineiras sem perguntar.
     - Mantém trava/confirmação explícita SOMENTE para ações destrutivas ou protegidas
       (exclusão, `backups/`, 4 lançadores originais `.bat`/`.vbs`, matar processo com
       diálogo não salvo, finanças, configurações críticas do Windows e envio externo).
  2. Resposta curta padronizada ("mastigada"): `ok | parcial | bloqueado` + o que mudou + próximo passo único.
  3. Detecção de degradação silenciosa de dependências opcionais (ex.: `rapidocr-onnxruntime`).
  4. Auto-boot silencioso (`run_silent_autoboot_check`) gravando resumo curto em JSON/log.
"""

from __future__ import annotations

import datetime as _dt
import json
import os
import re
from pathlib import Path
from typing import Any, Optional

AUTO_ORCHESTRATOR_VERSION = "1.1.0"
DEFAULT_JARVIS_MODEL = "gemini-helium"
DEFAULT_JARVIS_LIVE_MODEL = "gemini-4-live"
_SAFE_MODEL_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9._:-]{2,80}$")
_PLACEHOLDER_MODELS = frozenset({"", "none", "null", "default", "seu_modelo", "your_model", "model"})

VALID_AUTO_LEVELS = ("strict", "balanced", "max")

PROTECTED_ORIGINAL_LAUNCHERS = (
    "instalar_e_iniciar.bat",
    "iniciar_jarvis_oculto.vbs",
    "configurar_chaves_env.bat",
    "diagnosticar_jarvis.bat",
)

ALWAYS_BLOCKED_KINDS = frozenset({
    "delete_file",
    "delete_dir",
    "rmdir",
    "format_disk",
    "wipe",
    "reset_system",
    "financial",
    "payment",
    "critical_windows_settings",
    "external_nonliteral_send",
})

ROUTINE_ALWAYS_ALLOWED = frozenset({
    "read",
    "diagnostic",
    "capture",
    "summary",
})

BALANCED_AUTO_ALLOWED = ROUTINE_ALWAYS_ALLOWED | frozenset({
    "open_app",
    "switch_app",
    "media",
})

MAX_AUTO_ALLOWED = BALANCED_AUTO_ALLOWED | frozenset({
    "ui_click",
    "type_safe",
    "keyboard_shortcut",
    "refocus",
    "create_temp_file",
    "close_window_clean",
})

STRATEGY_SEQUENCE = (
    "click",
    "keyboard_shortcut",
    "roi_template",
    "ocr_roi",
    "abort",
)


def get_auto_level(raw: Optional[str] = None) -> str:
    """Resolve `JARVIS_AUTO_LEVEL` com fallback seguro para `balanced`."""
    val = (raw if raw is not None else os.environ.get("JARVIS_AUTO_LEVEL", "balanced")).strip().lower()
    return val if val in VALID_AUTO_LEVELS else "balanced"


def is_protected_path(target_path: str) -> bool:
    """Impede alteração automática em `backups/` ou nos 4 lançadores originais."""
    if not target_path:
        return False
    norm = str(target_path).replace("\\", "/").strip().lower()
    if norm == "backups" or norm.startswith("backups/") or "/backups/" in norm:
        return True
    base = norm.rsplit("/", 1)[-1]
    return base in PROTECTED_ORIGINAL_LAUNCHERS


def evaluate_action_permission(
    action_kind: str,
    detail: str = "",
    *,
    level: Optional[str] = None,
    has_unsaved_dialog: bool = False,
    target_path: str = "",
) -> dict[str, Any]:
    """Decide se uma ação executa sozinha ou exige confirmação explícita."""
    lvl = get_auto_level(level)
    kind = str(action_kind or "").strip().lower()
    dlow = str(detail or "").lower()

    # 1) Proteções rígidas inegociáveis (valem inclusive em `max`)
    if target_path and is_protected_path(target_path):
        return {
            "allowed": False,
            "requiresConfirmation": True,
            "level": lvl,
            "status": "bloqueado",
            "reason": f"Caminho protegido ({target_path}). backups/ e lançadores originais são somente leitura.",
        }
    if any(tok in dlow for tok in ("backups/", "backups\\", *PROTECTED_ORIGINAL_LAUNCHERS)) and kind not in ROUTINE_ALWAYS_ALLOWED:
        return {
            "allowed": False,
            "requiresConfirmation": True,
            "level": lvl,
            "status": "bloqueado",
            "reason": "Ação tenta modificar backups/ ou lançador original protegido.",
        }
    if kind in ALWAYS_BLOCKED_KINDS:
        return {
            "allowed": False,
            "requiresConfirmation": True,
            "level": lvl,
            "status": "bloqueado",
            "reason": f"Trava de segurança obrigatória para '{kind}'.",
        }
    if has_unsaved_dialog and kind in ("kill_process", "close_window", "close_window_clean", "force_close"):
        return {
            "allowed": False,
            "requiresConfirmation": True,
            "level": lvl,
            "status": "bloqueado",
            "reason": "Janela possui diálogo não salvo; encerramento automático bloqueado.",
        }

    # 2) Roteamento por nível de autonomia
    allowed_set = (
        MAX_AUTO_ALLOWED
        if lvl == "max"
        else (BALANCED_AUTO_ALLOWED if lvl == "balanced" else ROUTINE_ALWAYS_ALLOWED)
    )
    if kind in allowed_set:
        return {
            "allowed": True,
            "requiresConfirmation": False,
            "level": lvl,
            "status": "ok",
            "reason": f"Liberado automaticamente no modo JARVIS_AUTO_LEVEL={lvl}.",
        }
    return {
        "allowed": False,
        "requiresConfirmation": True,
        "level": lvl,
        "status": "bloqueado",
        "reason": f"Ação '{kind}' exige confirmação no modo JARVIS_AUTO_LEVEL={lvl}.",
    }


def format_digest_response(
    status: str,
    changed: str,
    next_step: str,
    fallback_used: str = "",
) -> dict[str, str]:
    """Padroniza saída curta ('mastigada'): ok | parcial | bloqueado."""
    st = str(status or "parcial").strip().lower()
    if st not in ("ok", "parcial", "bloqueado"):
        st = "parcial"
    ch = " ".join(str(changed or "").split())[:160]
    ns = " ".join(str(next_step or "").split())[:140]
    fb = " ".join(str(fallback_used or "").split())[:100]
    line = f"[{st}] {ch}"
    if fb:
        line += f" (fallback: {fb})"
    if ns:
        line += f" -> próximo: {ns}"
    return {
        "status": st,
        "changed": ch,
        "nextStep": ns,
        "fallbackUsed": fb,
        "text": line,
    }


def detect_optional_fallbacks(caps: dict[str, Any], layers: Optional[dict[str, Any]] = None) -> list[str]:
    """Lista degradações automáticas sem bloquear inicialização."""
    notes: list[str] = []
    caps = caps or {}
    layers = layers or {}

    if not (caps.get("rapidocr_onnx") or {}).get("available"):
        if (caps.get("pytesseract") or {}).get("available"):
            notes.append("rapidocr-onnxruntime ausente -> usando pytesseract")
        else:
            notes.append("rapidocr-onnxruntime/pytesseract ausentes -> OCR local desativado")
    if not (caps.get("opencv") or {}).get("available"):
        notes.append("opencv-python-headless ausente -> usando apenas estado UI/hash")
    if not (layers.get("agent_desktop_uia") or {}).get("available"):
        if (layers.get("pywinauto_uia") or {}).get("available"):
            notes.append("agent-desktop ausente -> fallback pywinauto/uiautomation")
        else:
            notes.append("agent-desktop/pywinauto ausentes -> usando foco/atalho/Playwright")
    return notes


def suggest_next_strategy(current_strategy: str, repeat_count: int, limit: int = 3) -> str:
    """Sugere próxima estratégia automática ao detectar repetição sem progresso."""
    cur = str(current_strategy or "click").strip().lower()
    if cur not in STRATEGY_SEQUENCE:
        cur = "click"
    idx = STRATEGY_SEQUENCE.index(cur)
    # Ao atingir o limite (ou acima), avança um degrau antes de abortar
    if repeat_count >= max(2, int(limit)):
        next_idx = min(idx + 1, len(STRATEGY_SEQUENCE) - 1)
        return STRATEGY_SEQUENCE[next_idx]
    return cur


def resolve_gemini_auth_mode(api_key: str, use_rest_raw: str = "0") -> dict[str, Any]:
    """Evita conflito entre chave AQ. e JARVIS_USE_REST=0 (sem expor a chave)."""
    key = str(api_key or "").strip().strip('"').strip("'")
    wants_rest = str(use_rest_raw or "0").strip() == "1"
    is_aq = key.startswith("AQ.")
    if is_aq and not wants_rest:
        return {
            "effectiveForceRest": True,
            "isAqKey": True,
            "mode": "rest_generate_content",
            "warning": "Chave AQ. detectada com JARVIS_USE_REST=0 -> forcado modo REST (x-goog-api-key) sem conflito.",
        }
    if is_aq:
        return {
            "effectiveForceRest": True,
            "isAqKey": True,
            "mode": "rest_generate_content",
            "warning": "",
        }
    if wants_rest:
        return {
            "effectiveForceRest": True,
            "isAqKey": False,
            "mode": "rest_generate_content",
            "warning": "",
        }
    return {
        "effectiveForceRest": False,
        "isAqKey": False,
        "mode": "interactions_api",
        "warning": "",
    }


def validate_boot_config(env: Optional[dict[str, str]] = None) -> dict[str, Any]:
    """Valida JARVIS_MODEL, JARVIS_LIVE_MODEL e AQ./JARVIS_USE_REST (0 API, nao bloqueia boot)."""
    src = env if env is not None else os.environ
    warnings: list[str] = []

    raw_model = str(src.get("JARVIS_MODEL", DEFAULT_JARVIS_MODEL) or "").strip()
    if raw_model.lower() in _PLACEHOLDER_MODELS or not _SAFE_MODEL_RE.match(raw_model) or "live" in raw_model.lower():
        if raw_model != DEFAULT_JARVIS_MODEL:
            warnings.append(f"JARVIS_MODEL invalido ('{raw_model[:32]}') -> fallback '{DEFAULT_JARVIS_MODEL}'")
        model = DEFAULT_JARVIS_MODEL
    else:
        model = raw_model

    raw_live = str(src.get("JARVIS_LIVE_MODEL", DEFAULT_JARVIS_LIVE_MODEL) or "").strip()
    if raw_live.lower() in _PLACEHOLDER_MODELS or not _SAFE_MODEL_RE.match(raw_live) or "live" not in raw_live.lower():
        if raw_live != DEFAULT_JARVIS_LIVE_MODEL:
            warnings.append(f"JARVIS_LIVE_MODEL invalido ('{raw_live[:32]}') -> fallback '{DEFAULT_JARVIS_LIVE_MODEL}'")
        live_model = DEFAULT_JARVIS_LIVE_MODEL
    else:
        live_model = raw_live

    api_key = str(src.get("GEMINI_API_KEY", "") or "").strip()
    auth = resolve_gemini_auth_mode(api_key, str(src.get("JARVIS_USE_REST", "0") or "0"))
    if auth["warning"]:
        warnings.append(auth["warning"])

    return {
        "model": model,
        "liveModel": live_model,
        "effectiveForceRest": auth["effectiveForceRest"],
        "authMode": auth["mode"],
        "isAqKey": auth["isAqKey"],
        "warnings": warnings,
    }


def run_silent_autoboot_check(root_dir: Optional[Path] = None, write_log: bool = True) -> dict[str, Any]:
    """Executa checagem leve (0 API) na inicialização e grava resumo curto."""
    root = Path(root_dir) if root_dir is not None else Path(__file__).resolve().parent.parent
    auto_level = get_auto_level()
    fallbacks: list[str] = []
    caps: dict[str, Any] = {}
    layers: dict[str, Any] = {}
    error_msg = ""
    cfg = validate_boot_config()

    try:
        from jarvis_core.vision_router import probe_vision_router_capabilities
        caps = probe_vision_router_capabilities()
    except Exception as exc:
        error_msg = f"vision_router: {exc}"[:120]

    try:
        from jarvis_core.hybrid_vision import probe_hybrid_layers
        ollama_url = os.environ.get("JARVIS_OLLAMA_URL", "http://127.0.0.1:11434")
        ad_bin = os.environ.get("JARVIS_AGENT_DESKTOP_BIN", "agent-desktop")
        rep = probe_hybrid_layers(agent_desktop_bin=ad_bin, ollama_url=ollama_url)
        layers = rep.get("layers") or {}
    except Exception as exc:
        if not error_msg:
            error_msg = f"hybrid_vision: {exc}"[:120]

    fallbacks = detect_optional_fallbacks(caps, layers)
    status = "ok" if not error_msg else "parcial"
    if fallbacks and status == "ok":
        status = "parcial"

    fb_short = "; ".join(fallbacks[:2]) if fallbacks else ""
    next_step = "Pronto para operar automaticamente" if not error_msg else "Rodar diagnosticar_visao_hibrida.py"
    digest = format_digest_response(
        status=status,
        changed=f"Auto-boot leve concluído (modo={auto_level}, 0 API)",
        next_step=next_step,
        fallback_used=fb_short,
    )

    payload: dict[str, Any] = {
        "timestamp": _dt.datetime.now().isoformat(timespec="seconds"),
        "autoLevel": auto_level,
        "apiCallsUsed": 0,
        "config": cfg,
        "fallbacks": fallbacks,
        "error": error_msg,
        "digest": digest,
    }

    if write_log:
        try:
            log_path = root / "jarvis_autoboot.log"
            with log_path.open("a", encoding="utf-8") as fh:
                fh.write(f"{payload['timestamp']} {digest['text']}\n")
                for w in cfg.get("warnings") or []:
                    fh.write(f"{payload['timestamp']} [aviso-config] {w}\n")
        except Exception:
            pass

    return payload


__all__ = [
    "AUTO_ORCHESTRATOR_VERSION",
    "VALID_AUTO_LEVELS",
    "PROTECTED_ORIGINAL_LAUNCHERS",
    "ALWAYS_BLOCKED_KINDS",
    "STRATEGY_SEQUENCE",
    "DEFAULT_JARVIS_MODEL",
    "DEFAULT_JARVIS_LIVE_MODEL",
    "get_auto_level",
    "is_protected_path",
    "evaluate_action_permission",
    "format_digest_response",
    "detect_optional_fallbacks",
    "suggest_next_strategy",
    "resolve_gemini_auth_mode",
    "validate_boot_config",
    "run_silent_autoboot_check",
]
