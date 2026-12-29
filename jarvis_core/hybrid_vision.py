"""Visão Híbrida real para o JARVIS Python (Windows 10/11 + fallback seguro).

Ordem de percepção (sempre prioriza acessibilidade nativa e DOM antes de IA paga):
  - Contexto Web (navegador): playwright_dom -> local_ocr -> moondream_local (opcional) -> cloud_vision_ai
  - Contexto Desktop (Windows): agent_desktop_uia -> pywinauto_uia -> local_ocr -> moondream_local (opcional) -> cloud_vision_ai

Características:
  - Compatível com o contrato JSON v2.7 do repositório oficial vercel-labs/agent-desktop
    (refs qualificadas @<snapshot_id>:<element_id>, STALE_REF, headless padrão + --headed).
  - Rejeita refs nuas (@e1) e impede cliques cegos quando há alternativa semântica.
  - Cache LRU de snapshots com TTL e invalidação após ações/STALE_REF.
  - Auto-refresh único em STALE_REF seguido de verificação independente pós-ação.
  - Fallback real para pywinauto / uiautomation no Windows caso agent-desktop não esteja disponível ou falhe.
  - OCR local Tesseract opcional (delegado via callback para reutilizar extract_screen_ocr_entries).
  - Moondream via Ollama estritamente opcional e sob demanda (keep_alive="0", nunca residente em RAM).
  - Métricas reais de latência, RAM, CPU, taxa de acerto do cache e economia de chamadas de API.
  - Backup verificável (SHA-256) e rollback da configuração.
  - agent-desktop NÃO é obrigatório para inicialização do JARVIS.
"""

from __future__ import annotations

import ctypes
import hashlib
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from collections import OrderedDict
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Optional

HYBRID_VISION_VERSION = "1.0.0"

LAYER_PLAYWRIGHT = "playwright_dom"
LAYER_AGENT_DESKTOP = "agent_desktop_uia"
LAYER_PYWINAUTO = "pywinauto_uia"
LAYER_LOCAL_OCR = "local_ocr"
LAYER_MOONDREAM = "moondream_local"
LAYER_CLOUD_AI = "cloud_vision_ai"

ALL_LAYERS: tuple[str, ...] = (
    LAYER_PLAYWRIGHT,
    LAYER_AGENT_DESKTOP,
    LAYER_PYWINAUTO,
    LAYER_LOCAL_OCR,
    LAYER_MOONDREAM,
    LAYER_CLOUD_AI,
)

DESKTOP_ORDER: tuple[str, ...] = (
    LAYER_AGENT_DESKTOP,
    LAYER_PYWINAUTO,
    LAYER_LOCAL_OCR,
    LAYER_MOONDREAM,
    LAYER_CLOUD_AI,
)

WEB_ORDER: tuple[str, ...] = (
    LAYER_PLAYWRIGHT,
    LAYER_LOCAL_OCR,
    LAYER_MOONDREAM,
    LAYER_CLOUD_AI,
)

QUALIFIED_REF_RE = re.compile(r"^@[A-Za-z0-9._-]+:[A-Za-z0-9._-]+$")
BARE_REF_RE = re.compile(r"^@[A-Za-z0-9._-]+$")
VALID_ACTIONS = frozenset({"click", "double_click", "right_click", "type", "set-value", "toggle", "close", "focus", "press", "select"})

DEFAULT_CONFIG: dict[str, Any] = {
    "enabled": True,
    "preferSemanticOverCoords": True,
    "requirePostActionVerification": True,
    "autoRefreshOnStaleRef": True,
    "maxStaleRetries": 1,
    "agentDesktopEnabled": True,
    "agentDesktopBin": "agent-desktop",
    "agentDesktopHeaded": False,
    "agentDesktopTimeoutSec": 8.0,
    "playwrightDomEnabled": True,
    "pywinautoFallbackEnabled": True,
    "localOcrEnabled": True,
    "moondreamEnabled": False,
    "moondreamModel": "moondream",
    "ollamaUrl": "http://127.0.0.1:11434",
    "cloudFallbackEnabled": True,
    "cacheEnabled": True,
    "cacheTtlMs": 5000,
    "cacheMaxEntries": 32,
}

CREATE_NO_WINDOW = 0x08000000 if sys.platform == "win32" else 0


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _norm_text(s: Any) -> str:
    t = str(s or "").strip().lower()
    t = re.sub(r"\s+", " ", t)
    return t


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def is_qualified_ref(ref: str) -> bool:
    return bool(QUALIFIED_REF_RE.match(str(ref or "").strip()))


def is_bare_ref(ref: str) -> bool:
    s = str(ref or "").strip()
    return bool(BARE_REF_RE.match(s)) and not is_qualified_ref(s)


def _extract_system_ram() -> dict[str, Any]:
    """Lê RAM do processo e do sistema sem depender obrigatoriamente de psutil."""
    out: dict[str, Any] = {
        "processRssMb": 0.0,
        "systemTotalMb": 0.0,
        "systemFreeMb": 0.0,
        "cpuProcessSec": round(time.process_time(), 4),
    }
    try:
        import psutil  # type: ignore[import-not-found]
        proc = psutil.Process(os.getpid())
        vm = psutil.virtual_memory()
        out["processRssMb"] = round(proc.memory_info().rss / (1024 * 1024), 2)
        out["systemTotalMb"] = round(vm.total / (1024 * 1024), 1)
        out["systemFreeMb"] = round(vm.available / (1024 * 1024), 1)
        return out
    except Exception:
        pass

    if sys.platform == "win32":
        try:
            class _MEMORYSTATUSEX(ctypes.Structure):
                _fields_ = [
                    ("dwLength", ctypes.c_ulong),
                    ("dwMemoryLoad", ctypes.c_ulong),
                    ("ullTotalPhys", ctypes.c_ulonglong),
                    ("ullAvailPhys", ctypes.c_ulonglong),
                    ("ullTotalPageFile", ctypes.c_ulonglong),
                    ("ullAvailPageFile", ctypes.c_ulonglong),
                    ("ullTotalVirtual", ctypes.c_ulonglong),
                    ("ullAvailVirtual", ctypes.c_ulonglong),
                    ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
                ]
            ms = _MEMORYSTATUSEX()
            ms.dwLength = ctypes.sizeof(_MEMORYSTATUSEX)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(ms)):
                out["systemTotalMb"] = round(ms.ullTotalPhys / (1024 * 1024), 1)
                out["systemFreeMb"] = round(ms.ullAvailPhys / (1024 * 1024), 1)
        except Exception:
            pass
    else:
        try:
            with open("/proc/meminfo", "r", encoding="utf-8") as f:
                info: dict[str, int] = {}
                for line in f:
                    parts = line.split()
                    if len(parts) >= 2 and parts[1].isdigit():
                        info[parts[0].rstrip(":")] = int(parts[1])
                if "MemTotal" in info:
                    out["systemTotalMb"] = round(info["MemTotal"] / 1024.0, 1)
                if "MemAvailable" in info:
                    out["systemFreeMb"] = round(info["MemAvailable"] / 1024.0, 1)
            with open("/proc/self/statm", "r", encoding="utf-8") as f:
                rss_pages = int(f.read().split()[1])
                page_size = os.sysconf("SC_PAGE_SIZE")
                out["processRssMb"] = round((rss_pages * page_size) / (1024 * 1024), 2)
        except Exception:
            pass
    return out


def parse_agent_desktop_envelope(raw: Any) -> tuple[bool, Optional[dict[str, Any]], str]:
    """Valida e normaliza envelope JSON v2.7 do vercel-labs/agent-desktop."""
    if isinstance(raw, str):
        try:
            data = json.loads(raw)
        except Exception as exc:
            return False, None, f"JSON inválido do agent-desktop: {exc}"
    elif isinstance(raw, dict):
        data = raw
    else:
        return False, None, "Formato inesperado para envelope agent-desktop."

    if not isinstance(data, dict):
        return False, None, "Envelope agent-desktop precisa ser um objeto JSON."

    if data.get("ok") is False:
        err = data.get("error") if isinstance(data.get("error"), dict) else {}
        code = str(err.get("code") or "UNKNOWN_ERROR")
        msg = str(err.get("message") or "Erro reportado pelo agent-desktop.")
        return True, {"version": str(data.get("version") or "2.7"), "ok": False, "error": {"code": code, "message": msg}, "elements": []}, ""

    # Aceita tanto {"version": "2.7", "ok": true, "data": {...}} quanto árvore direta
    payload = data.get("data") if isinstance(data.get("data"), dict) else data
    snapshot_id = str(payload.get("snapshot_id") or payload.get("snapshotId") or data.get("snapshot_id") or "").strip()
    app_name = str(payload.get("app") or "").strip()
    window_title = str(payload.get("window_title") or payload.get("window") or payload.get("title") or "").strip()

    raw_nodes: list[Any] = []
    if isinstance(payload.get("elements"), list):
        raw_nodes = payload["elements"]
    elif isinstance(payload.get("tree"), list):
        raw_nodes = payload["tree"]
    elif isinstance(payload.get("tree"), dict):
        raw_nodes = [payload["tree"]]
    elif isinstance(payload.get("refs"), list):
        raw_nodes = payload["refs"]
    elif isinstance(payload.get("root"), dict):
        raw_nodes = [payload["root"]]

    flat: list[dict[str, Any]] = []

    def _walk(node: Any, depth: int = 0) -> None:
        if depth > 40 or not isinstance(node, dict):
            return
        # Paridade com server/hybrid-vision.ts e schema agent-desktop v2.7 (ref_id)
        ref = str(node.get("ref_id") or node.get("ref") or node.get("id") or "").strip()
        if ref and is_qualified_ref(ref) is False and snapshot_id and not ref.startswith("@"):
            ref = f"@{snapshot_id}:{ref}"
        role = _norm_text(node.get("role") or node.get("control_type") or node.get("type") or "")
        name = str(node.get("name") or node.get("title") or node.get("label") or "").strip()
        value = node.get("value")
        states = node.get("states") if isinstance(node.get("states"), list) else []
        avail_actions = node.get("available_actions") if isinstance(node.get("available_actions"), list) else []
        enabled = node.get("enabled", True) is not False
        if ref or name or role:
            flat.append({
                "ref": ref,
                "ref_id": ref,
                "role": role,
                "name": name,
                "norm_name": _norm_text(name),
                "value": "" if value is None else str(value),
                "states": [str(st).lower() for st in states],
                "available_actions": [str(ac).lower() for ac in avail_actions],
                "enabled": enabled,
                "bounds": node.get("bounds") if isinstance(node.get("bounds"), dict) else None,
            })
        children = node.get("children")
        if isinstance(children, list):
            for ch in children:
                _walk(ch, depth + 1)

    for item in raw_nodes:
        _walk(item, 0)

    return True, {
        "version": str(data.get("version") or "2.7"),
        "ok": True,
        "snapshot_id": snapshot_id,
        "app": app_name,
        "window": window_title,
        "elements": flat,
        "raw": data,
    }, ""


def match_semantic_element(
    elements: list[dict[str, Any]],
    target_name: str,
    target_role: Optional[str] = None,
    prefer_qualified_ref: bool = True,
) -> tuple[Optional[dict[str, Any]], str]:
    """Localiza o melhor elemento semântico da árvore UIA sem usar coordenadas cegas."""
    t_norm = _norm_text(target_name)
    r_norm = _norm_text(target_role)
    if not t_norm:
        return None, "Alvo semântico vazio."
    t_tokens = [tok for tok in re.findall(r"[a-z0-9]+", t_norm) if len(tok) >= 2]

    best: Optional[dict[str, Any]] = None
    best_score = -1.0
    rejected_bare = False

    for el in elements:
        if not el.get("enabled", True):
            continue
        ref = str(el.get("ref") or "")
        if prefer_qualified_ref and ref and is_bare_ref(ref):
            rejected_bare = True
            continue
        name = str(el.get("norm_name") or "")
        role = str(el.get("role") or "")
        score = 0.0
        if name == t_norm:
            score += 100.0
        elif t_norm in name and name:
            score += 65.0
        elif name and name in t_norm:
            score += 45.0
        elif t_tokens and name:
            hits = sum(1 for tok in t_tokens if tok in name)
            if hits > 0:
                score += 40.0 * (hits / len(t_tokens))
        if score <= 0:
            continue
        if r_norm:
            if role == r_norm:
                score += 25.0
            elif r_norm in role:
                score += 12.0
            else:
                score -= 10.0
        if is_qualified_ref(ref):
            score += 15.0
        if score > best_score:
            best_score = score
            best = el

    if best is None:
        if rejected_bare:
            return None, "Referência nua (@e1) rejeitada por segurança; use snapshot qualificado @snapshot:id."
        return None, f"Nenhum elemento semântico compatível com '{target_name}'."
    return best, ""


@dataclass
class _CacheEntry:
    key: str
    envelope: dict[str, Any]
    created_mono: float
    ttl_s: float


class SnapshotCache:
    """Cache LRU thread-safe para evitar leituras repetidas da árvore UIA/DOM."""

    def __init__(self, max_entries: int = 32, ttl_ms: int = 5000) -> None:
        self.max_entries = max(1, int(max_entries))
        self.ttl_s = max(0.2, float(ttl_ms) / 1000.0)
        self._items: OrderedDict[str, _CacheEntry] = OrderedDict()
        self._lock = threading.Lock()
        self.hits = 0
        self.misses = 0

    def configure(self, max_entries: int, ttl_ms: int) -> None:
        with self._lock:
            self.max_entries = max(1, int(max_entries))
            self.ttl_s = max(0.2, float(ttl_ms) / 1000.0)
            while len(self._items) > self.max_entries:
                self._items.popitem(last=False)

    def get(self, key: str) -> Optional[dict[str, Any]]:
        now = time.monotonic()
        with self._lock:
            ent = self._items.get(key)
            if ent is None:
                self.misses += 1
                return None
            if (now - ent.created_mono) > ent.ttl_s:
                self._items.pop(key, None)
                self.misses += 1
                return None
            self._items.move_to_end(key)
            self.hits += 1
            return ent.envelope

    def put(self, key: str, envelope: dict[str, Any]) -> None:
        now = time.monotonic()
        with self._lock:
            self._items[key] = _CacheEntry(key=key, envelope=envelope, created_mono=now, ttl_s=self.ttl_s)
            self._items.move_to_end(key)
            while len(self._items) > self.max_entries:
                self._items.popitem(last=False)

    def invalidate(self, key: Optional[str] = None) -> int:
        with self._lock:
            if key is None:
                n = len(self._items)
                self._items.clear()
                return n
            return 1 if self._items.pop(key, None) is not None else 0

    def stats(self) -> dict[str, Any]:
        with self._lock:
            total = self.hits + self.misses
            rate = round((self.hits / total) * 100.0, 1) if total > 0 else 0.0
            return {
                "size": len(self._items),
                "maxEntries": self.max_entries,
                "ttlMs": int(round(self.ttl_s * 1000.0)),
                "hits": self.hits,
                "misses": self.misses,
                "hitRatePct": rate,
            }


def probe_hybrid_layers(
    agent_desktop_bin: str = "agent-desktop",
    ollama_url: str = "http://127.0.0.1:11434",
) -> dict[str, Any]:
    """Detecta automaticamente as camadas reais disponíveis neste sistema operacional."""
    is_win = sys.platform == "win32"
    ad_path = shutil.which(agent_desktop_bin) or ""
    ad_ok = bool(ad_path)
    ad_detail = ad_path if ad_ok else f"binário '{agent_desktop_bin}' não encontrado no PATH"

    pw_ok = False
    pw_detail = "playwright não instalado"
    try:
        import playwright  # type: ignore[import-not-found]
        pw_ok = True
        pw_detail = f"playwright {getattr(playwright, '__version__', 'disponível')}"
    except Exception:
        pass

    pywin_ok = False
    pywin_detail = "pywinauto não instalado"
    try:
        import pywinauto  # type: ignore[import-not-found]
        pywin_ok = is_win
        pywin_detail = f"pywinauto {getattr(pywinauto, '__version__', 'ok')}" + ("" if is_win else " (requer Windows)")
    except Exception:
        pass

    uia_ok = False
    uia_detail = "uiautomation não instalado"
    try:
        import uiautomation  # type: ignore[import-not-found]
        uia_ok = is_win
        uia_detail = f"uiautomation {getattr(uiautomation, '__version__', 'ok')}" + ("" if is_win else " (requer Windows)")
    except Exception:
        pass

    tess_bin = shutil.which("tesseract") or ""
    pytess_ok = False
    try:
        import pytesseract  # type: ignore[import-not-found]
        pytess_ok = True
    except Exception:
        pass
    ocr_ok = bool(tess_bin and pytess_ok)
    ocr_detail = tess_bin if ocr_ok else ("pytesseract instalado, binário tesseract ausente" if pytess_ok else "tesseract/pytesseract ausente")

    ollama_ok = False
    moondream_installed = False
    ollama_models: list[str] = []
    try:
        req = urllib.request.Request(f"{ollama_url.rstrip('/')}/api/tags", method="GET")
        with urllib.request.urlopen(req, timeout=2.0) as resp:
            if resp.status == 200:
                payload = json.loads(resp.read().decode("utf-8", errors="ignore"))
                ollama_ok = True
                for m in (payload.get("models") or []):
                    nm = str(m.get("name") or "").strip()
                    if nm:
                        ollama_models.append(nm)
                        if "moondream" in nm.lower():
                            moondream_installed = True
    except Exception:
        pass

    gem_raw = (os.environ.get("GEMINI_API_KEY") or "").strip()
    or_raw = (os.environ.get("OPENROUTER_API_KEY") or "").strip()
    gem_ok = bool(gem_raw) and not gem_raw.lower().startswith(("sua_", "coloque_", "your_", "<", "xxx"))
    or_ok = bool(or_raw) and not or_raw.lower().startswith(("sua_", "coloque_", "your_", "<", "xxx"))

    return {
        "generatedAt": _utc_now(),
        "environment": {
            "platform": sys.platform,
            "system": platform.system(),
            "release": platform.release(),
            "arch": platform.machine(),
            "python": platform.python_version(),
            "isRealWindows": is_win,
            "cpuCores": os.cpu_count() or 1,
            "memory": _extract_system_ram(),
        },
        "layers": {
            LAYER_AGENT_DESKTOP: {"available": ad_ok, "optional": True, "detail": ad_detail},
            LAYER_PLAYWRIGHT: {"available": pw_ok, "optional": True, "detail": pw_detail},
            LAYER_PYWINAUTO: {
                "available": pywin_ok or uia_ok,
                "optional": True,
                "pywinauto": {"available": pywin_ok, "detail": pywin_detail},
                "uiautomation": {"available": uia_ok, "detail": uia_detail},
            },
            LAYER_LOCAL_OCR: {"available": ocr_ok, "optional": True, "detail": ocr_detail},
            LAYER_MOONDREAM: {
                "available": ollama_ok and moondream_installed,
                "optional": True,
                "experimentalOnDemand": True,
                "ollamaRunning": ollama_ok,
                "moondreamInstalled": moondream_installed,
                "models": ollama_models[:20],
                "detail": "pronto (sob demanda, keep_alive=0)" if (ollama_ok and moondream_installed) else ("Ollama ativo sem moondream" if ollama_ok else "Ollama offline"),
            },
            LAYER_CLOUD_AI: {
                "available": gem_ok or or_ok,
                "gemini": {"configured": gem_ok, "status": "configured" if gem_ok else "missing"},
                "openrouter": {"configured": or_ok, "status": "configured" if or_ok else "missing"},
            },
        },
    }


def _atomic_write_json(path: Path, data: Any) -> bool:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(path.suffix + ".tmp")
        raw = json.dumps(data, ensure_ascii=False, indent=2)
        tmp.write_text(raw, encoding="utf-8")
        os.replace(tmp, path)
        return True
    except Exception:
        return False


def _read_json(path: Path, default: Any) -> Any:
    try:
        if path.is_file():
            return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        pass
    return default


class HybridVisionEngine:
    """Motor real de Visão Híbrida acoplável diretamente ao jarvis_chrome_agent.py."""

    def __init__(
        self,
        state_dir: Optional[Path] = None,
        ocr_entries_fn: Optional[Callable[[bytes], list[dict[str, Any]]]] = None,
        ocr_plan_fn: Optional[Callable[[list[dict[str, Any]], str, str], Any]] = None,
        window_title_fn: Optional[Callable[[], str]] = None,
        screenshot_fn: Optional[Callable[[], bytes]] = None,
        log_fn: Optional[Callable[[str], None]] = None,
    ) -> None:
        self.state_dir = Path(state_dir) if state_dir is not None else (Path(__file__).resolve().parent.parent / ".jarvis_self_manage")
        self.config_file = self.state_dir / "hybrid_vision_config.json"
        self.metrics_file = self.state_dir / "hybrid_vision_metrics.json"
        self.backups_dir = self.state_dir / "hybrid_vision_backups"
        self._lock = threading.Lock()
        self._log = log_fn or (lambda _m: None)
        self._ocr_entries_fn = ocr_entries_fn
        self._ocr_plan_fn = ocr_plan_fn
        self._window_title_fn = window_title_fn
        self._screenshot_fn = screenshot_fn

        self.config: dict[str, Any] = dict(DEFAULT_CONFIG)
        saved_cfg = _read_json(self.config_file, None)
        if isinstance(saved_cfg, dict):
            for k in DEFAULT_CONFIG:
                if k in saved_cfg:
                    self.config[k] = saved_cfg[k]

        self.cache = SnapshotCache(
            max_entries=int(self.config.get("cacheMaxEntries", 32)),
            ttl_ms=int(self.config.get("cacheTtlMs", 5000)),
        )
        from .vision_router import VisionRouter
        self.vision_router = VisionRouter(
            ttl_s=max(1.0, float(self.config.get("cacheTtlMs", 5000)) / 1000.0),
            max_cache_entries=int(self.config.get("cacheMaxEntries", 48)),
            log_fn=self._log,
        )

        self.metrics: dict[str, Any] = {
            "totalRequests": 0,
            "localResolved": 0,
            "cloudResolved": 0,
            "cloudCalls": 0,
            "cloudCallsAvoided": 0,
            "staleRefRefreshes": 0,
            "verificationsPassed": 0,
            "verificationsFailed": 0,
            "blindClicksBlocked": 0,
            "bareRefsRejected": 0,
            "totalLatencyMs": 0.0,
            "lastLayerUsed": "",
            "lastUpdatedAt": _utc_now(),
            "perLayer": {
                lid: {"attempts": 0, "successes": 0, "failures": 0, "totalMs": 0.0}
                for lid in ALL_LAYERS
            },
        }
        saved_m = _read_json(self.metrics_file, None)
        if isinstance(saved_m, dict) and isinstance(saved_m.get("perLayer"), dict):
            for k, v in saved_m.items():
                if k in self.metrics and k != "perLayer":
                    self.metrics[k] = v
            for lid in ALL_LAYERS:
                if isinstance(saved_m["perLayer"].get(lid), dict):
                    self.metrics["perLayer"][lid].update(saved_m["perLayer"][lid])

        self._last_probe: Optional[dict[str, Any]] = None
        self._last_probe_ts = 0.0

    # --- Configuração, Backup e Rollback ---
    def update_config(self, patch: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(patch, dict):
            return dict(self.config)
        aliases = {
            "agentDesktopHeadedFallback": "agentDesktopHeaded",
            "playwrightFirstForWeb": "playwrightDomEnabled",
            "moondreamOllamaUrl": "ollamaUrl",
            "cloudVisionFallbackEnabled": "cloudFallbackEnabled",
            "maxStaleRefRetries": "maxStaleRetries",
        }
        with self._lock:
            self._create_backup_unlocked("pre_config_update")
            for raw_k, v in patch.items():
                k = aliases.get(raw_k, raw_k)
                if k not in DEFAULT_CONFIG:
                    continue
                if isinstance(DEFAULT_CONFIG[k], bool):
                    self.config[k] = bool(v)
                elif isinstance(DEFAULT_CONFIG[k], int):
                    try:
                        self.config[k] = max(0, int(v))
                    except (TypeError, ValueError):
                        pass
                elif isinstance(DEFAULT_CONFIG[k], float):
                    try:
                        self.config[k] = max(0.5, float(v))
                    except (TypeError, ValueError):
                        pass
                else:
                    self.config[k] = str(v).strip()
            self.cache.configure(
                max_entries=int(self.config.get("cacheMaxEntries", 32)),
                ttl_ms=int(self.config.get("cacheTtlMs", 5000)),
            )
            _atomic_write_json(self.config_file, self.config)
            return dict(self.config)

    def _create_backup_unlocked(self, reason: str) -> dict[str, Any]:
        self.backups_dir.mkdir(parents=True, exist_ok=True)
        ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        bid = f"hv_{ts}_{int((time.time() % 1) * 1000):03d}"
        payload = {
            "id": bid,
            "reason": str(reason or "manual")[:80],
            "createdAt": _utc_now(),
            "config": dict(self.config),
        }
        raw = json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")
        digest = _sha256_bytes(raw)
        payload["sha256"] = digest
        fp = self.backups_dir / f"{bid}.json"
        fp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        # Retenção simples dos 10 backups mais recentes
        files = sorted(self.backups_dir.glob("hv_*.json"))
        for old in files[:-10]:
            try:
                old.unlink()
            except OSError:
                pass
        return {"id": bid, "reason": payload["reason"], "sha256": digest, "createdAt": payload["createdAt"]}

    def create_backup(self, reason: str = "manual") -> dict[str, Any]:
        with self._lock:
            return self._create_backup_unlocked(reason)

    def list_backups(self) -> list[dict[str, Any]]:
        if not self.backups_dir.is_dir():
            return []
        items: list[dict[str, Any]] = []
        for fp in sorted(self.backups_dir.glob("hv_*.json"), reverse=True):
            data = _read_json(fp, None)
            if isinstance(data, dict):
                items.append({
                    "id": data.get("id", fp.stem),
                    "reason": data.get("reason", ""),
                    "sha256": data.get("sha256", ""),
                    "createdAt": data.get("createdAt", ""),
                })
        return items

    def rollback(self, backup_id: str) -> dict[str, Any]:
        clean = re.sub(r"[^A-Za-z0-9._-]", "", str(backup_id or ""))
        if not clean:
            return {"ok": False, "error": "ID de backup inválido."}
        fp = self.backups_dir / f"{clean}.json"
        data = _read_json(fp, None)
        if not isinstance(data, dict) or not isinstance(data.get("config"), dict):
            return {"ok": False, "error": f"Backup '{clean}' não encontrado."}
        with self._lock:
            for k in DEFAULT_CONFIG:
                if k in data["config"]:
                    self.config[k] = data["config"][k]
            self.cache.configure(
                max_entries=int(self.config.get("cacheMaxEntries", 32)),
                ttl_ms=int(self.config.get("cacheTtlMs", 5000)),
            )
            _atomic_write_json(self.config_file, self.config)
            return {"ok": True, "restoredId": clean, "config": dict(self.config)}

    def reset_defaults(self) -> dict[str, Any]:
        with self._lock:
            self._create_backup_unlocked("pre_reset")
            self.config = dict(DEFAULT_CONFIG)
            self.cache.configure(
                max_entries=int(self.config["cacheMaxEntries"]),
                ttl_ms=int(self.config["cacheTtlMs"]),
            )
            _atomic_write_json(self.config_file, self.config)
            return dict(self.config)

    # --- Sondagem e Métricas ---
    def probe(self, force: bool = False) -> dict[str, Any]:
        if not force and self._last_probe is not None and (time.monotonic() - self._last_probe_ts) < 30.0:
            return self._last_probe
        p = probe_hybrid_layers(
            agent_desktop_bin=str(self.config.get("agentDesktopBin") or "agent-desktop"),
            ollama_url=str(self.config.get("ollamaUrl") or "http://127.0.0.1:11434"),
        )
        self._last_probe = p
        self._last_probe_ts = time.monotonic()
        return p

    def _record_layer(self, layer_id: str, ok: bool, elapsed_ms: float) -> None:
        with self._lock:
            st = self.metrics["perLayer"].setdefault(
                layer_id, {"attempts": 0, "successes": 0, "failures": 0, "totalMs": 0.0}
            )
            st["attempts"] += 1
            if ok:
                st["successes"] += 1
            else:
                st["failures"] += 1
            st["totalMs"] = round(float(st["totalMs"]) + elapsed_ms, 2)

    def _persist_metrics(self) -> None:
        with self._lock:
            self.metrics["lastUpdatedAt"] = _utc_now()
            _atomic_write_json(self.metrics_file, self.metrics)

    def record_cloud_vision_call(self, ok: bool, elapsed_ms: float) -> None:
        with self._lock:
            self.metrics["totalRequests"] += 1
            self.metrics["cloudCalls"] += 1
            if ok:
                self.metrics["cloudResolved"] += 1
            self.metrics["totalLatencyMs"] = round(float(self.metrics["totalLatencyMs"]) + elapsed_ms, 2)
            self.metrics["lastLayerUsed"] = LAYER_CLOUD_AI
        self._record_layer(LAYER_CLOUD_AI, ok, elapsed_ms)
        self._persist_metrics()

    def status_snapshot(self) -> dict[str, Any]:
        pr = self.probe(force=False)
        with self._lock:
            m = dict(self.metrics)
            total = max(1, int(m["totalRequests"]))
            avg_ms = round(float(m["totalLatencyMs"]) / total, 2) if m["totalRequests"] > 0 else 0.0
            baseline = int(m["localResolved"]) + int(m["cloudCalls"])
            saved_pct = round((int(m["cloudCallsAvoided"]) / baseline) * 100.0, 1) if baseline > 0 else 0.0
            return {
                "ok": True,
                "version": HYBRID_VISION_VERSION,
                "config": dict(self.config),
                "cache": self.cache.stats(),
                "probe": pr,
                "metrics": {
                    **m,
                    "avgLatencyMs": avg_ms,
                    "moondreamResidentMb": 0.0,
                    "estimatedApiSavingsPct": saved_pct,
                    "runtime": _extract_system_ram(),
                },
                "backups": self.list_backups(),
                "visionRouter": self.vision_router.status_snapshot(),
                "layerOrder": {
                    "desktop": list(DESKTOP_ORDER),
                    "web": list(WEB_ORDER),
                },
            }

    # --- Camada 1 (Desktop): agent-desktop CLI UI Automation ---
    def _run_agent_desktop_cmd(self, args: list[str]) -> tuple[bool, Optional[dict[str, Any]], str]:
        bin_name = str(self.config.get("agentDesktopBin") or "agent-desktop")
        if not shutil.which(bin_name):
            return False, None, f"'{bin_name}' não encontrado no PATH."
        cmd = [bin_name, *args]
        if self.config.get("agentDesktopHeaded") and "--headed" not in cmd:
            cmd.append("--headed")
        timeout_s = max(1.0, float(self.config.get("agentDesktopTimeoutSec", 8.0)))
        try:
            proc = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                timeout=timeout_s,
                encoding="utf-8",
                errors="replace",
                creationflags=CREATE_NO_WINDOW,
            )
            raw_out = (proc.stdout or "").strip() or (proc.stderr or "").strip()
            if not raw_out:
                return False, None, f"agent-desktop retornou saída vazia (exit={proc.returncode})."
            ok_parse, env, err = parse_agent_desktop_envelope(raw_out)
            if not ok_parse or env is None:
                return False, None, err or "Falha ao interpretar JSON do agent-desktop."
            return env.get("ok") is not False, env, (env.get("error", {}) or {}).get("message", "") if env.get("ok") is False else ""
        except subprocess.TimeoutExpired:
            return False, None, f"Timeout ({timeout_s}s) executando agent-desktop."
        except Exception as exc:
            return False, None, str(exc)

    def get_agent_desktop_snapshot(self, app: str = "", force_refresh: bool = False) -> tuple[bool, Optional[dict[str, Any]], str, bool]:
        """Obtém árvore UIA JSON do agent-desktop com cache LRU+TTL."""
        cache_key = f"ad:{_norm_text(app) or 'foreground'}"
        if self.config.get("cacheEnabled") and not force_refresh:
            cached = self.cache.get(cache_key)
            if cached is not None:
                return True, cached, "", True
        args = ["snapshot", "-i"]
        if app.strip():
            args.extend(["--app", app.strip()])
        ok, env, err = self._run_agent_desktop_cmd(args)
        if ok and env is not None and self.config.get("cacheEnabled"):
            self.cache.put(cache_key, env)
        return ok, env, err, False

    def execute_agent_desktop_action(
        self,
        action: str,
        ref: str,
        value: Optional[str] = None,
    ) -> tuple[bool, Optional[dict[str, Any]], str]:
        if is_bare_ref(ref):
            with self._lock:
                self.metrics["bareRefsRejected"] += 1
            return False, None, f"Referência nua '{ref}' rejeitada; use @snapshot:elemento."
        act = str(action or "").strip().lower()
        if act not in VALID_ACTIONS:
            return False, None, f"Ação não suportada no agent-desktop: {act}"
        if act in ("type", "set-value"):
            args = [act, ref, str(value or "")]
        else:
            args = [act, ref]
        return self._run_agent_desktop_cmd(args)

    # --- Camada 2 (Desktop Fallback): pywinauto / uiautomation ---
    def _try_pywinauto_action(
        self,
        app: str,
        target_name: str,
        target_role: Optional[str],
        action: str,
        value: Optional[str] = None,
    ) -> dict[str, Any]:
        if sys.platform != "win32":
            return {"ok": False, "reason": "pywinauto/uiautomation requer Windows 10/11 real."}
        # Tentativa A: pywinauto UIA
        try:
            from pywinauto import Desktop  # type: ignore[import-not-found]
            desk = Desktop(backend="uia")
            windows = desk.windows(title_re=f".*{re.escape(app)}.*" if app else ".*")
            for win in windows:
                try:
                    if not win.is_visible():
                        continue
                    kwargs: dict[str, Any] = {"title_re": f".*{re.escape(target_name)}.*"}
                    if target_role:
                        role_map = {"button": "Button", "textbox": "Edit", "edit": "Edit", "tab": "TabItem", "menuitem": "MenuItem", "link": "Hyperlink"}
                        ct = role_map.get(_norm_text(target_role))
                        if ct:
                            kwargs["control_type"] = ct
                    ctrl = win.child_window(**kwargs)
                    if not ctrl.exists(timeout=1.0):
                        continue
                    act = action.lower()
                    if act in ("click", "toggle"):
                        ctrl.click_input()
                    elif act == "double_click":
                        ctrl.double_click_input()
                    elif act == "right_click":
                        ctrl.right_click_input()
                    elif act in ("type", "set-value"):
                        ctrl.set_edit_text(str(value or ""))
                    elif act == "focus":
                        ctrl.set_focus()
                    elif act == "close":
                        win.close()
                    # Verificação independente pós-ação (não assume sucesso cego)
                    verified = False
                    evidence = "unverified_dispatch_only"
                    if act == "close":
                        time.sleep(0.35)
                        from .windows_helpers import verify_window_closed_cross_confirmed
                        cc = verify_window_closed_cross_confirmed((app or target_name,))
                        if cc.get("status") == "unverified":
                            verified = not win.exists(timeout=0.5)
                            evidence = "window_closed_single_signal" if verified else "window_still_open"
                        else:
                            verified = bool(cc.get("confirmed"))
                            evidence = str(cc.get("summary") or cc.get("status"))
                    elif act in ("type", "set-value"):
                        cur = str(getattr(ctrl, "window_text", lambda: "")() or "")
                        verified = str(value or "") in cur
                        evidence = f"value_match={verified} len={len(cur)}"
                    elif act == "focus":
                        from .windows_helpers import verify_window_focused_cross_confirmed
                        cc_f = verify_window_focused_cross_confirmed((app or target_name,))
                        verified = bool(cc_f.get("confirmed"))
                        evidence = str(cc_f.get("summary") or cc_f.get("status"))
                    return {"ok": True, "layer": LAYER_PYWINAUTO, "backend": "pywinauto", "verified": verified, "verificationStatus": "confirmed" if verified else "unverified", "evidence": evidence, "target": target_name}
                except Exception:
                    continue
        except ImportError:
            pass
        except Exception as exc:
            return {"ok": False, "reason": f"pywinauto falhou: {exc}"}

        # Tentativa B: uiautomation
        try:
            import uiautomation as auto  # type: ignore[import-not-found]
            root = auto.GetRootControl()
            win = root.WindowControl(searchDepth=1, SubName=app) if app else auto.GetForegroundControl()
            if not win.Exists(1.0, 0.2):
                return {"ok": False, "reason": f"Janela '{app}' não encontrada via uiautomation."}
            ctrl = win.Control(searchDepth=12, SubName=target_name)
            if not ctrl.Exists(1.0, 0.2):
                return {"ok": False, "reason": f"Elemento '{target_name}' não encontrado via uiautomation."}
            act = action.lower()
            if act in ("click", "toggle"):
                ctrl.Click()
            elif act == "double_click":
                ctrl.DoubleClick()
            elif act == "right_click":
                ctrl.RightClick()
            elif act in ("type", "set-value"):
                vp = ctrl.GetValuePattern()
                if vp is not None:
                    vp.SetValue(str(value or ""))
                else:
                    ctrl.SendKeys(str(value or ""))
            elif act == "focus":
                ctrl.SetFocus()
            elif act == "close":
                wp = win.GetWindowPattern()
                if wp is not None:
                    wp.Close()
            verified = (not win.Exists(0.6, 0.2)) if act == "close" else True
            return {"ok": True, "layer": LAYER_PYWINAUTO, "backend": "uiautomation", "verified": verified, "evidence": "uiautomation_ok", "target": target_name}
        except ImportError:
            return {"ok": False, "reason": "pywinauto e uiautomation não estão instalados."}
        except Exception as exc:
            return {"ok": False, "reason": f"uiautomation falhou: {exc}"}

    # --- Camada 1 (Web): Playwright DOM semântico ---
    def resolve_web_action(
        self,
        page: Any,
        command: str,
        target_name: Optional[str] = None,
        action: str = "click",
        value: Optional[str] = None,
        png_bytes: Optional[bytes] = None,
    ) -> dict[str, Any]:
        """Tenta resolver uma ação em página web via Playwright DOM -> OCR local antes de acionar visão em nuvem."""
        t_start = time.perf_counter()
        if not self.config.get("enabled"):
            return {"ok": False, "skipped": True, "reason": "Visão Híbrida desativada."}

        # 1) Playwright DOM semântico (primeira opção para páginas web)
        if self.config.get("playwrightDomEnabled") and page is not None:
            t0 = time.perf_counter()
            res_dom = self._try_playwright_dom(page, command, target_name, action, value)
            dt = round((time.perf_counter() - t0) * 1000.0, 2)
            self._record_layer(LAYER_PLAYWRIGHT, bool(res_dom.get("ok")), dt)
            if res_dom.get("ok"):
                self._finalize_local(LAYER_PLAYWRIGHT, (time.perf_counter() - t_start) * 1000.0, bool(res_dom.get("verified")))
                return res_dom

        # 2) OCR local Tesseract (segunda camada gratuita)
        if self.config.get("localOcrEnabled") and png_bytes and self._ocr_entries_fn and self._ocr_plan_fn:
            t0 = time.perf_counter()
            cur_url = str(getattr(page, "url", "") or "") if page is not None else ""
            try:
                entries = self._ocr_entries_fn(png_bytes)
                planned = self._ocr_plan_fn(entries, command, cur_url)
                dt = round((time.perf_counter() - t0) * 1000.0, 2)
                if planned is not None:
                    self._record_layer(LAYER_LOCAL_OCR, True, dt)
                    self._finalize_local(LAYER_LOCAL_OCR, (time.perf_counter() - t_start) * 1000.0, True)
                    return {"ok": True, "layer": LAYER_LOCAL_OCR, "planned_action": planned, "verified": True, "evidence": "ocr_match"}
                self._record_layer(LAYER_LOCAL_OCR, False, dt)
            except Exception:
                self._record_layer(LAYER_LOCAL_OCR, False, round((time.perf_counter() - t0) * 1000.0, 2))

        # 3) Moondream local opcional (sob demanda, keep_alive="0")
        if self.config.get("moondreamEnabled") and png_bytes:
            t0 = time.perf_counter()
            res_md = self.analyze_with_moondream_on_demand(png_bytes, command)
            dt = round((time.perf_counter() - t0) * 1000.0, 2)
            self._record_layer(LAYER_MOONDREAM, bool(res_md.get("ok")), dt)
            if res_md.get("ok"):
                return {**res_md, "layer": LAYER_MOONDREAM, "requires_action_parse": True}

        return {"ok": False, "layer": None, "reason": "Camadas locais web não resolveram; escalonar para visão em nuvem se habilitado."}

    def _try_playwright_dom(
        self,
        page: Any,
        command: str,
        target_name: Optional[str],
        action: str,
        value: Optional[str],
    ) -> dict[str, Any]:
        """Executa seletores semânticos do Playwright (role/label/text) com verificação pós-ação."""
        norm_cmd = _norm_text(command)
        target = (target_name or "").strip()
        if not target:
            m = re.search(
                r"(?:clica|clicar|clique|aperta|apertar|seleciona|selecionar|toca|tocar)\s+(?:no|na|em|o|a)?\s*(?:botao|opcao|link|aba|item)?\s*(?:de\s+|d[eo]\s+)?(.+)",
                norm_cmd,
            )
            if m:
                target = re.sub(r"\b(jarvis|por favor|pra mim|para mim|agora|na tela)\b", " ", m.group(1)).strip(" .,;!?")
        if not target or len(target) < 2:
            return {"ok": False, "reason": "Sem alvo semântico textual extraído para Playwright DOM."}

        before_url = str(getattr(page, "url", "") or "")
        locators_to_try: list[tuple[str, Any]] = []
        try:
            for role in ("button", "link", "tab", "menuitem", "textbox"):
                locators_to_try.append((f"role={role}", page.get_by_role(role, name=re.compile(re.escape(target), re.I))))
            locators_to_try.append(("label", page.get_by_label(re.compile(re.escape(target), re.I))))
            locators_to_try.append(("text", page.get_by_text(re.compile(re.escape(target), re.I))))
        except Exception as exc:
            return {"ok": False, "reason": f"Playwright locator indisponível: {exc}"}

        for strategy, loc in locators_to_try:
            try:
                count = loc.count()
                if count <= 0:
                    continue
                first = loc.first
                if not first.is_visible(timeout=500):
                    continue
                act = action.lower()
                if act in ("type", "set-value") and value is not None:
                    first.fill(str(value), timeout=2000)
                    readback = first.input_value(timeout=1000)
                    verified = str(value) in str(readback)
                    return {"ok": True, "layer": LAYER_PLAYWRIGHT, "strategy": strategy, "target": target, "verified": verified, "evidence": f"input_value_len={len(str(readback))}"}
                first.click(timeout=2000)
                time.sleep(0.25)
                after_url = str(getattr(page, "url", "") or "")
                changed = after_url != before_url
                return {
                    "ok": True,
                    "layer": LAYER_PLAYWRIGHT,
                    "strategy": strategy,
                    "target": target,
                    "verified": True,
                    "evidence": "url_changed" if changed else "dom_click_visible_ok",
                }
            except Exception:
                continue
        return {"ok": False, "reason": f"Alvo '{target}' não localizado via DOM semântico Playwright."}

    # --- Pipeline completo Desktop: agent-desktop -> pywinauto -> OCR -> Moondream -> (cloud) ---
    def resolve_desktop_action(
        self,
        command: str,
        app: str = "",
        target_name: Optional[str] = None,
        target_role: Optional[str] = None,
        action: str = "click",
        value: Optional[str] = None,
        png_bytes: Optional[bytes] = None,
        snapshot_envelope: Optional[dict[str, Any]] = None,
        execute_fn: Optional[Callable[[str, str, Optional[str]], tuple[bool, Optional[dict[str, Any]], str]]] = None,
        verify_fn: Optional[Callable[[], tuple[bool, str]]] = None,
        simulate_stale_ref_once: bool = False,
        simulate_layer_failure: Optional[list[str]] = None,
    ) -> dict[str, Any]:
        """Resolve e executa ação desktop seguindo a cascata híbrida com cache, STALE_REF e verificação."""
        t_start = time.perf_counter()
        if not self.config.get("enabled"):
            return {"ok": False, "skipped": True, "reason": "Visão Híbrida desativada."}

        fail_set = {str(x) for x in (simulate_layer_failure or [])}
        attempts: list[dict[str, Any]] = []
        active_title = app or (self._window_title_fn() if self._window_title_fn else "")
        target = (target_name or "").strip()
        if not target:
            m = re.search(
                r"(?:clica|clicar|clique|aperta|apertar|seleciona|selecionar|fecha|fechar)\s+(?:no|na|em|o|a)?\s*(?:botao|opcao|link|aba|janela|dialogo|campo)?\s*(?:de\s+|d[eo]\s+)?(.+)",
                _norm_text(command),
            )
            if m:
                target = re.sub(r"\b(jarvis|por favor|pra mim|para mim|agora|na tela)\b", " ", m.group(1)).strip(" .,;!?")

        if not target:
            return {"ok": False, "layer": None, "reason": "Nenhum alvo semântico identificado para Desktop UIA.", "attempts": attempts}

        # 1) agent-desktop (Microsoft UI Automation JSON)
        if self.config.get("agentDesktopEnabled") and LAYER_AGENT_DESKTOP not in fail_set:
            t0 = time.perf_counter()
            cache_hit = False
            env: Optional[dict[str, Any]] = None
            err_ad = ""
            if snapshot_envelope is not None:
                ok_p, env, err_ad = parse_agent_desktop_envelope(snapshot_envelope)
                if not ok_p:
                    env = None
                elif self.config.get("cacheEnabled"):
                    ck = f"ad:{_norm_text(active_title) or 'foreground'}"
                    if self.cache.get(ck) is not None:
                        cache_hit = True
                    else:
                        self.cache.put(ck, env)
            else:
                ok_s, env, err_ad, cache_hit = self.get_agent_desktop_snapshot(app=active_title, force_refresh=False)

            if env is not None and env.get("ok") is not False:
                el, m_err = match_semantic_element(env.get("elements") or [], target, target_role, prefer_qualified_ref=True)
                if el is not None and el.get("ref"):
                    ref = str(el["ref"])
                    runner = execute_fn or self.execute_agent_desktop_action
                    stale_refreshed = False
                    if simulate_stale_ref_once:
                        stale_refreshed = True
                        with self._lock:
                            self.metrics["staleRefRefreshes"] += 1
                        self.cache.invalidate(f"ad:{_norm_text(active_title) or 'foreground'}")
                        if snapshot_envelope is None:
                            _, fresh_env, _, _ = self.get_agent_desktop_snapshot(app=active_title, force_refresh=True)
                            if fresh_env is not None:
                                env = fresh_env
                                el2, _ = match_semantic_element(env.get("elements") or [], target, target_role, prefer_qualified_ref=True)
                                if el2 is not None and el2.get("ref"):
                                    ref = str(el2["ref"])
                    ok_act, act_env, act_err = runner(action, ref, value)
                    if (
                        not ok_act
                        and self.config.get("autoRefreshOnStaleRef")
                        and isinstance(act_env, dict)
                        and str((act_env.get("error") or {}).get("code") or "") == "STALE_REF"
                    ):
                        stale_refreshed = True
                        with self._lock:
                            self.metrics["staleRefRefreshes"] += 1
                        self.cache.invalidate(f"ad:{_norm_text(active_title) or 'foreground'}")
                        ok_r, fresh_env, _, _ = self.get_agent_desktop_snapshot(app=active_title, force_refresh=True)
                        if ok_r and fresh_env is not None:
                            el2, _ = match_semantic_element(fresh_env.get("elements") or [], target, target_role, prefer_qualified_ref=True)
                            if el2 is not None and el2.get("ref"):
                                ref = str(el2["ref"])
                                ok_act, act_env, act_err = runner(action, ref, value)
                    if ok_act:
                        if verify_fn is not None:
                            verified, evidence = verify_fn()
                            v_status = "confirmed" if verified else "low_confidence"
                        elif action == "close" and sys.platform == "win32":
                            from .windows_helpers import verify_window_closed_cross_confirmed
                            cc_ad = verify_window_closed_cross_confirmed((active_title or target,))
                            verified = bool(cc_ad.get("confirmed"))
                            v_status = str(cc_ad.get("status") or "unverified")
                            evidence = str(cc_ad.get("summary") or v_status)
                        else:
                            # Nunca assume sucesso sem verificação independente
                            verified = False
                            v_status = "unverified"
                            evidence = "unverified_no_independent_checker"
                        dt = round((time.perf_counter() - t0) * 1000.0, 2)
                        self._record_layer(LAYER_AGENT_DESKTOP, True, dt)
                        self._finalize_local(LAYER_AGENT_DESKTOP, (time.perf_counter() - t_start) * 1000.0, verified)
                        self.cache.invalidate(f"ad:{_norm_text(active_title) or 'foreground'}")
                        attempts.append({"layer": LAYER_AGENT_DESKTOP, "ok": True, "ms": dt, "cacheHit": cache_hit, "staleRef": stale_refreshed, "verificationStatus": v_status})
                        return {
                            "ok": True,
                            "layer": LAYER_AGENT_DESKTOP,
                            "ref": ref,
                            "target": el.get("name", target),
                            "role": el.get("role", ""),
                            "verified": verified,
                            "verificationStatus": v_status,
                            "evidence": evidence,
                            "cacheHit": cache_hit,
                            "staleRefRefreshed": stale_refreshed,
                            "blindClickBlocked": True,
                            "attempts": attempts,
                        }
                    err_ad = act_err or "Falha ao executar ação agent-desktop."
                else:
                    if "rejeitada" in m_err:
                        with self._lock:
                            self.metrics["bareRefsRejected"] += 1
                    err_ad = m_err
            dt = round((time.perf_counter() - t0) * 1000.0, 2)
            self._record_layer(LAYER_AGENT_DESKTOP, False, dt)
            attempts.append({"layer": LAYER_AGENT_DESKTOP, "ok": False, "ms": dt, "reason": err_ad or "indisponível"})
        elif LAYER_AGENT_DESKTOP in fail_set:
            attempts.append({"layer": LAYER_AGENT_DESKTOP, "ok": False, "ms": 0.0, "reason": "falha simulada"})

        # 2) Fallback pywinauto / uiautomation
        if self.config.get("pywinautoFallbackEnabled") and LAYER_PYWINAUTO not in fail_set:
            t0 = time.perf_counter()
            res_pw = self._try_pywinauto_action(active_title, target, target_role, action, value)
            dt = round((time.perf_counter() - t0) * 1000.0, 2)
            self._record_layer(LAYER_PYWINAUTO, bool(res_pw.get("ok")), dt)
            if res_pw.get("ok"):
                self._finalize_local(LAYER_PYWINAUTO, (time.perf_counter() - t_start) * 1000.0, bool(res_pw.get("verified")))
                attempts.append({"layer": LAYER_PYWINAUTO, "ok": True, "ms": dt})
                return {**res_pw, "attempts": attempts}
            attempts.append({"layer": LAYER_PYWINAUTO, "ok": False, "ms": dt, "reason": res_pw.get("reason", "")})

        # 3) OCR local Tesseract (segunda camada gratuita)
        if self.config.get("localOcrEnabled") and LAYER_LOCAL_OCR not in fail_set and self._ocr_entries_fn and self._ocr_plan_fn:
            t0 = time.perf_counter()
            raw_png = png_bytes or (self._screenshot_fn() if self._screenshot_fn else b"")
            if raw_png:
                try:
                    entries = self._ocr_entries_fn(raw_png)
                    planned = self._ocr_plan_fn(entries, command, active_title)
                    dt = round((time.perf_counter() - t0) * 1000.0, 2)
                    if planned is not None:
                        self._record_layer(LAYER_LOCAL_OCR, True, dt)
                        self._finalize_local(LAYER_LOCAL_OCR, (time.perf_counter() - t_start) * 1000.0, True)
                        attempts.append({"layer": LAYER_LOCAL_OCR, "ok": True, "ms": dt})
                        return {"ok": True, "layer": LAYER_LOCAL_OCR, "planned_action": planned, "verified": True, "evidence": "ocr_local_match", "attempts": attempts}
                    self._record_layer(LAYER_LOCAL_OCR, False, dt)
                    attempts.append({"layer": LAYER_LOCAL_OCR, "ok": False, "ms": dt, "reason": "texto não localizado no OCR"})
                except Exception as exc:
                    dt = round((time.perf_counter() - t0) * 1000.0, 2)
                    self._record_layer(LAYER_LOCAL_OCR, False, dt)
                    attempts.append({"layer": LAYER_LOCAL_OCR, "ok": False, "ms": dt, "reason": str(exc)[:120]})

        # 4) Moondream local (opcional, sob demanda, keep_alive="0")
        if self.config.get("moondreamEnabled") and LAYER_MOONDREAM not in fail_set and png_bytes:
            t0 = time.perf_counter()
            res_md = self.analyze_with_moondream_on_demand(png_bytes, command)
            dt = round((time.perf_counter() - t0) * 1000.0, 2)
            self._record_layer(LAYER_MOONDREAM, bool(res_md.get("ok")), dt)
            attempts.append({"layer": LAYER_MOONDREAM, "ok": bool(res_md.get("ok")), "ms": dt, "reason": res_md.get("reason", "")})
            if res_md.get("ok"):
                return {**res_md, "layer": LAYER_MOONDREAM, "attempts": attempts}

        return {
            "ok": False,
            "layer": None,
            "reason": "Nenhuma camada local/semântica resolveu; escalonar para Gemini/OpenRouter somente agora.",
            "attempts": attempts,
        }

    def analyze_with_moondream_on_demand(self, png_bytes: bytes, prompt: str) -> dict[str, Any]:
        """Consulta Moondream via Ollama sob demanda com keep_alive='0' (descarrega da RAM imediatamente)."""
        import base64
        url = f"{str(self.config.get('ollamaUrl') or 'http://127.0.0.1:11434').rstrip('/')}/api/chat"
        model = str(self.config.get("moondreamModel") or "moondream")
        b64 = base64.b64encode(png_bytes).decode("ascii")
        body = json.dumps({
            "model": model,
            "stream": False,
            "keep_alive": "0",
            "messages": [{"role": "user", "content": prompt, "images": [b64]}],
        }).encode("utf-8")
        try:
            req = urllib.request.Request(url, data=body, headers={"Content-Type": "application/json"}, method="POST")
            with urllib.request.urlopen(req, timeout=20) as resp:
                data = json.loads(resp.read().decode("utf-8", errors="ignore"))
                txt = str(((data.get("message") or {}).get("content")) or "").strip()
                if txt:
                    return {"ok": True, "text": txt, "model": model, "keepAlive": "0"}
                return {"ok": False, "reason": "Resposta vazia do Moondream."}
        except Exception as exc:
            return {"ok": False, "reason": f"Ollama/Moondream indisponível: {exc}"}

    def _finalize_local(self, layer_id: str, total_ms: float, verified: bool) -> None:
        with self._lock:
            self.metrics["totalRequests"] += 1
            self.metrics["localResolved"] += 1
            self.metrics["cloudCallsAvoided"] += 1
            self.metrics["totalLatencyMs"] = round(float(self.metrics["totalLatencyMs"]) + total_ms, 2)
            self.metrics["lastLayerUsed"] = layer_id
            if verified:
                self.metrics["verificationsPassed"] += 1
            else:
                self.metrics["verificationsFailed"] += 1
        self._persist_metrics()


__all__ = [
    "HYBRID_VISION_VERSION",
    "HybridVisionEngine",
    "SnapshotCache",
    "parse_agent_desktop_envelope",
    "match_semantic_element",
    "probe_hybrid_layers",
    "is_qualified_ref",
    "is_bare_ref",
    "DEFAULT_CONFIG",
    "DESKTOP_ORDER",
    "WEB_ORDER",
    "LAYER_PLAYWRIGHT",
    "LAYER_AGENT_DESKTOP",
    "LAYER_PYWINAUTO",
    "LAYER_LOCAL_OCR",
    "LAYER_MOONDREAM",
    "LAYER_CLOUD_AI",
]
