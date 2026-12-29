"""Roteador de visão computacional clássica + verificação de estado 100% local (CPU-safe).

Projetado para hardware modesto (Windows 10, i3 4ª geração, 8 GB DDR3, sem GPU dedicada):
  - Prioriza custo zero, baixa RAM e ausência de erros HTTP 429.
  - Todas as dependências pesadas (OpenCV, RapidOCR/ONNX, Tesseract, NumPy, Pillow) são opcionais.

Cascata unificada (sempre antes de qualquer VLM pago):
  1. Estado real de UI / Janela / Aba (windows_helpers.py)
  2. Cache / Deduplicação por hash de ROI + TTL
  3. OpenCV template matching multi-escala em ROI + OCR local em ROI (pré-processado)
  4. Fallback VLM opcional (respeitando cooldown): Gemini -> OpenRouter :free -> Moondream local

Regra de segurança:
  - Ações destrutivas / fechamento exigem confirmação cruzada (>= 2 sinais independentes).
  - Quando a confiança fica abaixo do limiar, retorna status explícito 'low_confidence' em vez de adivinhar.
"""

from __future__ import annotations

import hashlib
import io
import os
import re
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass, field
from typing import Any, Callable, Optional, Sequence

VISION_ROUTER_VERSION = "1.0.0"

# Fast-path CPU (i3 4ª gen): 3 escalas-chave cobrindo DPI 100%/125% e zoom leve sem varredura pesada
DEFAULT_SCALES: tuple[float, ...] = (0.85, 1.0, 1.25)
EXTENDED_SCALES: tuple[float, ...] = (0.75, 0.85, 1.0, 1.15, 1.25, 1.5)
DEFAULT_TEMPLATE_THRESHOLD = 0.78
DEFAULT_TEMPLATE_TIMEOUT_MS = 250.0
DEFAULT_MIN_CONFIDENCE = 0.72
DEFAULT_ROI_TTL_S = 8.0
DEFAULT_COOLDOWN_S = 60.0


def _try_import_cv2() -> Any:
    try:
        import cv2  # type: ignore[import-not-found]
        return cv2
    except Exception:
        return None


def _try_import_np() -> Any:
    try:
        import numpy as np  # type: ignore[import-not-found]
        return np
    except Exception:
        return None


def _try_import_pil() -> tuple[Any, Any]:
    try:
        from PIL import Image, ImageOps  # type: ignore[import-not-found]
        return Image, ImageOps
    except Exception:
        return None, None


def _try_import_rapidocr() -> Any:
    try:
        from rapidocr_onnxruntime import RapidOCR  # type: ignore[import-not-found]
        return RapidOCR
    except Exception:
        return None


def _try_import_pytesseract() -> Any:
    try:
        import pytesseract  # type: ignore[import-not-found]
        return pytesseract
    except Exception:
        return None


@dataclass(frozen=True)
class ROIBox:
    """Região de interesse (ROI) em pixels, com clamp automático aos limites da imagem."""

    x: int
    y: int
    width: int
    height: int

    def clamp(self, img_w: int, img_h: int) -> "ROIBox":
        w_lim = max(1, int(img_w))
        h_lim = max(1, int(img_h))
        x0 = max(0, min(w_lim - 1, int(self.x)))
        y0 = max(0, min(h_lim - 1, int(self.y)))
        w = max(1, min(w_lim - x0, int(self.width)))
        h = max(1, min(h_lim - y0, int(self.height)))
        return ROIBox(x0, y0, w, h)

    @classmethod
    def from_normalized(cls, x0: int, y0: int, x1: int, y1: int, img_w: int, img_h: int) -> "ROIBox":
        px0 = int(round(max(0, min(1000, x0)) / 1000.0 * img_w))
        py0 = int(round(max(0, min(1000, y0)) / 1000.0 * img_h))
        px1 = int(round(max(0, min(1000, x1)) / 1000.0 * img_w))
        py1 = int(round(max(0, min(1000, y1)) / 1000.0 * img_h))
        if px1 <= px0:
            px1 = min(img_w, px0 + 1)
        if py1 <= py0:
            py1 = min(img_h, py0 + 1)
        return cls(px0, py0, px1 - px0, py1 - py0).clamp(img_w, img_h)


@dataclass
class VerificationSignal:
    """Um sinal independente de verificação (janela, processo, OCR, template ou DOM)."""

    source: str
    ok: bool
    confidence: float = 1.0
    detail: str = ""


@dataclass
class CrossConfirmResult:
    status: str  # "confirmed" | "contradicted" | "low_confidence" | "unverified"
    confirmed: bool
    agreeing_signals: int
    contradicting_signals: int
    required_signals: int
    confidence: float
    signals: list[VerificationSignal] = field(default_factory=list)
    summary: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "confirmed": self.confirmed,
            "agreeingSignals": self.agreeing_signals,
            "contradictingSignals": self.contradicting_signals,
            "requiredSignals": self.required_signals,
            "confidence": round(self.confidence, 3),
            "summary": self.summary,
            "signals": [
                {"source": s.source, "ok": s.ok, "confidence": round(s.confidence, 3), "detail": s.detail}
                for s in self.signals
            ],
        }


def cross_confirm_signals(
    signals: Sequence[VerificationSignal],
    required_signals: int = 2,
    min_avg_confidence: float = 0.65,
) -> CrossConfirmResult:
    """Exige >= N sinais independentes concordando para confirmar ação crítica ou fechamento."""
    req = max(1, int(required_signals))
    unique_by_src: dict[str, VerificationSignal] = {}
    for sig in signals:
        src_key = str(sig.source or "").strip().lower()
        if not src_key:
            continue
        prev = unique_by_src.get(src_key)
        if prev is None or sig.confidence > prev.confidence:
            unique_by_src[src_key] = sig

    uniq = list(unique_by_src.values())
    if not uniq:
        return CrossConfirmResult(
            status="unverified",
            confirmed=False,
            agreeing_signals=0,
            contradicting_signals=0,
            required_signals=req,
            confidence=0.0,
            signals=[],
            summary="Nenhum sinal independente coletado.",
        )

    agree = [s for s in uniq if s.ok and s.confidence >= 0.5]
    contra = [s for s in uniq if (not s.ok) and s.confidence >= 0.5]

    if contra and not agree:
        avg_c = sum(s.confidence for s in contra) / len(contra)
        return CrossConfirmResult(
            status="contradicted",
            confirmed=False,
            agreeing_signals=0,
            contradicting_signals=len(contra),
            required_signals=req,
            confidence=avg_c,
            signals=uniq,
            summary=f"Contradição detectada por {len(contra)} sinal(is): " + "; ".join(s.detail or s.source for s in contra),
        )

    if contra and len(agree) <= len(contra):
        avg_a = sum(s.confidence for s in agree) / len(agree)
        return CrossConfirmResult(
            status="low_confidence",
            confirmed=False,
            agreeing_signals=len(agree),
            contradicting_signals=len(contra),
            required_signals=req,
            confidence=avg_a * 0.6,
            signals=uniq,
            summary=f"Sinais divergentes ({len(agree)} a favor vs {len(contra)} contra); não confirmar sem checagem extra.",
        )

    if len(agree) >= req:
        avg_a = sum(s.confidence for s in agree) / len(agree)
        if avg_a >= min_avg_confidence:
            return CrossConfirmResult(
                status="confirmed",
                confirmed=True,
                agreeing_signals=len(agree),
                contradicting_signals=len(contra),
                required_signals=req,
                confidence=avg_a,
                signals=uniq,
                summary=f"Confirmado por {len(agree)} sinal(is) independente(s) (confiança={avg_a:.2f}).",
            )
        return CrossConfirmResult(
            status="low_confidence",
            confirmed=False,
            agreeing_signals=len(agree),
            contradicting_signals=len(contra),
            required_signals=req,
            confidence=avg_a,
            signals=uniq,
            summary=f"Confiança média insuficiente ({avg_a:.2f} < {min_avg_confidence:.2f}).",
        )

    avg_a = (sum(s.confidence for s in agree) / len(agree)) if agree else 0.0
    return CrossConfirmResult(
        status="low_confidence",
        confirmed=False,
        agreeing_signals=len(agree),
        contradicting_signals=len(contra),
        required_signals=req,
        confidence=avg_a,
        signals=uniq,
        summary=f"Apenas {len(agree)}/{req} sinal(is) independente(s) confirmaram.",
    )


def crop_roi_bytes(image_bytes: bytes, roi: Optional[ROIBox]) -> tuple[bytes, tuple[int, int, int, int]]:
    """Recorta ROI da imagem retornando (png_bytes, (offset_x, offset_y, w, h))."""
    if not image_bytes:
        return b"", (0, 0, 0, 0)
    Image, _ = _try_import_pil()
    if Image is not None:
        try:
            with Image.open(io.BytesIO(image_bytes)) as img:
                w, h = img.size
                if roi is None:
                    return image_bytes, (0, 0, w, h)
                c = roi.clamp(w, h)
                cropped = img.crop((c.x, c.y, c.x + c.width, c.y + c.height))
                buf = io.BytesIO()
                cropped.save(buf, format="PNG")
                return buf.getvalue(), (c.x, c.y, c.width, c.height)
        except Exception:
            pass
    cv2 = _try_import_cv2()
    np = _try_import_np()
    if cv2 is not None and np is not None:
        try:
            arr = np.frombuffer(image_bytes, dtype=np.uint8)
            mat = cv2.imdecode(arr, cv2.IMREAD_COLOR)
            if mat is not None:
                h, w = mat.shape[:2]
                if roi is None:
                    return image_bytes, (0, 0, w, h)
                c = roi.clamp(w, h)
                sub = mat[c.y : c.y + c.height, c.x : c.x + c.width]
                ok, enc = cv2.imencode(".png", sub)
                if ok:
                    return enc.tobytes(), (c.x, c.y, c.width, c.height)
        except Exception:
            pass
    return image_bytes, (0, 0, 0, 0)


def compute_roi_hash(image_bytes: bytes, roi: Optional[ROIBox] = None) -> str:
    """Calcula hash rápido (aHash 8x8 quando Pillow/OpenCV disponível; senão SHA-256) para dedup de ROI."""
    cropped, _ = crop_roi_bytes(image_bytes, roi)
    if not cropped:
        return ""
    Image, _ = _try_import_pil()
    if Image is not None:
        try:
            with Image.open(io.BytesIO(cropped)) as img:
                small = img.convert("L").resize((8, 8))
                pixels = list(small.getdata())
                avg = sum(pixels) / 64.0
                bits = "".join("1" if p >= avg else "0" for p in pixels)
                return f"ahash:{int(bits, 2):016x}"
        except Exception:
            pass
    cv2 = _try_import_cv2()
    np = _try_import_np()
    if cv2 is not None and np is not None:
        try:
            arr = np.frombuffer(cropped, dtype=np.uint8)
            mat = cv2.imdecode(arr, cv2.IMREAD_GRAYSCALE)
            if mat is not None:
                small = cv2.resize(mat, (8, 8))
                avg = float(small.mean())
                bits = "".join("1" if float(v) >= avg else "0" for v in small.flatten())
                return f"ahash:{int(bits, 2):016x}"
        except Exception:
            pass
    return f"sha256:{hashlib.sha256(cropped).hexdigest()[:24]}"


def hamming_distance_ahash(h1: str, h2: str) -> Optional[int]:
    if not (h1.startswith("ahash:") and h2.startswith("ahash:")):
        return None
    try:
        v1 = int(h1.split(":", 1)[1], 16)
        v2 = int(h2.split(":", 1)[1], 16)
        return (v1 ^ v2).bit_count()
    except Exception:
        return None


def preprocess_roi_for_ocr(
    image_bytes: bytes,
    roi: Optional[ROIBox] = None,
    upscale: float = 1.5,
    invert_dark_ui: bool = False,
) -> tuple[bytes, str]:
    """Pré-processa ROI (grayscale -> contraste -> binarização) para melhorar OCR local em CPU."""
    cropped, _ = crop_roi_bytes(image_bytes, roi)
    if not cropped:
        return b"", "empty"
    cv2 = _try_import_cv2()
    np = _try_import_np()
    if cv2 is not None and np is not None:
        try:
            arr = np.frombuffer(cropped, dtype=np.uint8)
            gray = cv2.imdecode(arr, cv2.IMREAD_GRAYSCALE)
            if gray is not None:
                if upscale > 1.01 and gray.shape[1] < 900:
                    gray = cv2.resize(gray, None, fx=upscale, fy=upscale, interpolation=cv2.INTER_CUBIC)
                # Contraste adaptativo leve (CLAHE) — muito rápido no i3
                clahe = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8, 8))
                enhanced = clahe.apply(gray)
                if invert_dark_ui:
                    enhanced = cv2.bitwise_not(enhanced)
                _, binary = cv2.threshold(enhanced, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
                ok, enc = cv2.imencode(".png", binary)
                if ok:
                    return enc.tobytes(), "opencv_clahe_otsu"
        except Exception:
            pass
    Image, ImageOps = _try_import_pil()
    if Image is not None and ImageOps is not None:
        try:
            with Image.open(io.BytesIO(cropped)) as img:
                gray = ImageOps.grayscale(img)
                if upscale > 1.01 and gray.width < 900:
                    gray = gray.resize((int(gray.width * upscale), int(gray.height * upscale)))
                enhanced = ImageOps.autocontrast(gray)
                if invert_dark_ui:
                    enhanced = ImageOps.invert(enhanced)
                # Binarização simples por limiar médio
                mean_l = sum(enhanced.getdata()) / max(1, enhanced.width * enhanced.height)
                binary = enhanced.point(lambda p: 255 if p >= mean_l else 0)
                buf = io.BytesIO()
                binary.save(buf, format="PNG")
                return buf.getvalue(), "pil_autocontrast_thresh"
        except Exception:
            pass
    return cropped, "raw_passthrough"


def match_template_multiscale(
    screen_bytes: bytes,
    template_bytes: bytes,
    roi: Optional[ROIBox] = None,
    scales: Sequence[float] = DEFAULT_SCALES,
    threshold: float = DEFAULT_TEMPLATE_THRESHOLD,
    use_edges: bool = False,
    timeout_ms: float = DEFAULT_TEMPLATE_TIMEOUT_MS,
    early_exit_conf: float = 0.90,
) -> dict[str, Any]:
    """Template matching multi-escala em ROI via OpenCV (fast-path CPU, timeout e early-exit).

    Usa 3 escalas-chave por padrão (0.85, 1.0, 1.25) para baixa latência em i3 4ª gen;
    passe scales=EXTENDED_SCALES caso precise varrer 75%..150%.
    """
    cv2 = _try_import_cv2()
    np = _try_import_np()
    if cv2 is None or np is None:
        return {
            "ok": False,
            "status": "unavailable",
            "confidence": 0.0,
            "reason": "OpenCV (opencv-python-headless) ou NumPy não instalado.",
        }
    if not screen_bytes or not template_bytes:
        return {"ok": False, "status": "invalid_input", "confidence": 0.0, "reason": "Imagem ou template vazio."}

    t0 = time.perf_counter()
    deadline = t0 + max(0.05, float(timeout_ms) / 1000.0)
    try:
        scr_mat = cv2.imdecode(np.frombuffer(screen_bytes, dtype=np.uint8), cv2.IMREAD_GRAYSCALE)
        tpl_mat = cv2.imdecode(np.frombuffer(template_bytes, dtype=np.uint8), cv2.IMREAD_GRAYSCALE)
        if scr_mat is None or tpl_mat is None:
            return {"ok": False, "status": "decode_error", "confidence": 0.0, "reason": "Falha ao decodificar imagem/template."}

        sh, sw = scr_mat.shape[:2]
        off_x, off_y = 0, 0
        if roi is not None:
            c = roi.clamp(sw, sh)
            scr_mat = scr_mat[c.y : c.y + c.height, c.x : c.x + c.width]
            off_x, off_y = c.x, c.y

        scr_work = cv2.Canny(scr_mat, 50, 150) if use_edges else scr_mat

        best_val = -1.0
        best_loc = (0, 0)
        best_size = (0, 0)
        best_scale = 1.0
        timed_out = False
        early_exit = False
        rh, rw = scr_work.shape[:2]
        exit_target = max(float(threshold) + 0.12, float(early_exit_conf))

        for sc in scales:
            if time.perf_counter() >= deadline:
                timed_out = True
                break
            s = float(sc)
            if s <= 0.1:
                continue
            tw = max(4, int(round(tpl_mat.shape[1] * s)))
            th = max(4, int(round(tpl_mat.shape[0] * s)))
            if tw >= rw or th >= rh:
                continue
            interp = cv2.INTER_AREA if s < 1.0 else cv2.INTER_LINEAR
            tpl_s = cv2.resize(tpl_mat, (tw, th), interpolation=interp)
            tpl_work = cv2.Canny(tpl_s, 50, 150) if use_edges else tpl_s
            res = cv2.matchTemplate(scr_work, tpl_work, cv2.TM_CCOEFF_NORMED)
            _, max_val, _, max_loc = cv2.minMaxLoc(res)
            if float(max_val) > best_val:
                best_val = float(max_val)
                best_loc = (int(max_loc[0]), int(max_loc[1]))
                best_size = (tw, th)
                best_scale = s
                if best_val >= exit_target:
                    early_exit = True
                    break

        dt_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        if best_val < 0:
            return {
                "ok": False,
                "status": "timeout" if timed_out else "template_larger_than_roi",
                "confidence": 0.0,
                "latencyMs": dt_ms,
                "timedOut": timed_out,
                "reason": "Timeout atingido antes de concluir escala." if timed_out else "Template maior que a ROI em todas as escalas testadas.",
            }

        cx = off_x + best_loc[0] + best_size[0] // 2
        cy = off_y + best_loc[1] + best_size[1] // 2
        bbox = (off_x + best_loc[0], off_y + best_loc[1], best_size[0], best_size[1])
        ok = best_val >= float(threshold)
        return {
            "ok": ok,
            "status": "matched" if ok else ("timeout_low_confidence" if timed_out else "low_confidence"),
            "confidence": round(max(0.0, min(1.0, best_val)), 4),
            "threshold": float(threshold),
            "scale": best_scale,
            "center": (cx, cy),
            "bbox": bbox,
            "useEdges": use_edges,
            "earlyExit": early_exit,
            "timedOut": timed_out,
            "latencyMs": dt_ms,
            "reason": "Match confiável." if ok else f"Melhor confiança ({best_val:.3f}) abaixo do limiar ({threshold:.2f}).",
        }
    except Exception as exc:
        return {"ok": False, "status": "error", "confidence": 0.0, "reason": f"Erro OpenCV: {exc}"}


class ROICache:
    """Cache LRU thread-safe com TTL e deduplicação por hash de ROI."""

    def __init__(self, max_entries: int = 48, ttl_s: float = DEFAULT_ROI_TTL_S) -> None:
        self.max_entries = max(1, int(max_entries))
        self.ttl_s = max(0.2, float(ttl_s))
        self._items: OrderedDict[str, tuple[str, float, dict[str, Any]]] = OrderedDict()
        self._lock = threading.Lock()
        self.hits = 0
        self.misses = 0

    def get(self, key: str, roi_hash: str = "", max_hamming: int = 2) -> Optional[dict[str, Any]]:
        now = time.monotonic()
        with self._lock:
            entry = self._items.get(key)
            if entry is None:
                self.misses += 1
                return None
            stored_hash, ts, val = entry
            if (now - ts) > self.ttl_s:
                self._items.pop(key, None)
                self.misses += 1
                return None
            if roi_hash and stored_hash:
                if roi_hash != stored_hash:
                    dist = hamming_distance_ahash(roi_hash, stored_hash)
                    if dist is None or dist > max_hamming:
                        self.misses += 1
                        return None
            self._items.move_to_end(key)
            self.hits += 1
            return dict(val)

    def put(self, key: str, roi_hash: str, value: dict[str, Any]) -> None:
        with self._lock:
            self._items[key] = (roi_hash, time.monotonic(), dict(value))
            self._items.move_to_end(key)
            while len(self._items) > self.max_entries:
                self._items.popitem(last=False)

    def invalidate(self, prefix: Optional[str] = None) -> int:
        with self._lock:
            if prefix is None:
                n = len(self._items)
                self._items.clear()
                return n
            keys = [k for k in self._items if k.startswith(prefix)]
            for k in keys:
                self._items.pop(k, None)
            return len(keys)

    def stats(self) -> dict[str, Any]:
        with self._lock:
            total = self.hits + self.misses
            return {
                "size": len(self._items),
                "maxEntries": self.max_entries,
                "ttlSec": self.ttl_s,
                "hits": self.hits,
                "misses": self.misses,
                "hitRatePct": round((self.hits / total) * 100.0, 1) if total > 0 else 0.0,
            }


class ProviderCooldown:
    """Evita rajadas de erro/429 aplicando cooldown temporário por provedor ou camada."""

    def __init__(self, default_cooldown_s: float = DEFAULT_COOLDOWN_S) -> None:
        self.default_cooldown_s = max(1.0, float(default_cooldown_s))
        self._until: dict[str, float] = {}
        self._reasons: dict[str, str] = {}
        self._lock = threading.Lock()

    def is_available(self, name: str) -> tuple[bool, float, str]:
        now = time.monotonic()
        with self._lock:
            until = self._until.get(name, 0.0)
            if now < until:
                return False, round(until - now, 1), self._reasons.get(name, "cooldown")
            return True, 0.0, ""

    def trip(self, name: str, seconds: Optional[float] = None, reason: str = "error") -> None:
        dur = self.default_cooldown_s if seconds is None else max(1.0, float(seconds))
        with self._lock:
            self._until[name] = time.monotonic() + dur
            self._reasons[name] = str(reason or "error")[:120]

    def clear(self, name: Optional[str] = None) -> None:
        with self._lock:
            if name is None:
                self._until.clear()
                self._reasons.clear()
            else:
                self._until.pop(name, None)
                self._reasons.pop(name, None)

    def snapshot(self) -> dict[str, Any]:
        now = time.monotonic()
        with self._lock:
            out: dict[str, Any] = {}
            for k, until in self._until.items():
                if until > now:
                    out[k] = {"remainingSec": round(until - now, 1), "reason": self._reasons.get(k, "")}
            return out


def read_roi_text(
    image_bytes: bytes,
    roi: Optional[ROIBox] = None,
    ocr_lang: str = "por+eng",
    invert_dark_ui: bool = False,
    external_ocr_fn: Optional[Callable[[bytes], str]] = None,
    rapidocr_instance: Any = None,
) -> dict[str, Any]:
    """Lê texto de ROI usando pré-processamento local + RapidOCR/ONNX -> Tesseract -> callback externo."""
    t0 = time.perf_counter()
    prep_bytes, prep_mode = preprocess_roi_for_ocr(image_bytes, roi=roi, invert_dark_ui=invert_dark_ui)
    if not prep_bytes:
        return {"ok": False, "status": "empty", "text": "", "confidence": 0.0, "backend": "none", "prep": prep_mode}

    # 1) RapidOCR / ONNX (opcional, excelente em CPU sem servidor)
    if rapidocr_instance is None:
        RapidCls = _try_import_rapidocr()
        if RapidCls is not None:
            try:
                rapidocr_instance = RapidCls()
            except Exception:
                rapidocr_instance = None
    if rapidocr_instance is not None:
        try:
            res, _ = rapidocr_instance(prep_bytes)
            lines: list[str] = []
            confs: list[float] = []
            for item in (res or []):
                if len(item) >= 3:
                    lines.append(str(item[1]).strip())
                    try:
                        confs.append(float(item[2]))
                    except (TypeError, ValueError):
                        pass
            text = " ".join(x for x in lines if x).strip()
            avg_c = (sum(confs) / len(confs)) if confs else 0.0
            dt = round((time.perf_counter() - t0) * 1000.0, 2)
            return {
                "ok": bool(text),
                "status": "ok" if text else "empty_text",
                "text": text,
                "confidence": round(avg_c, 3),
                "backend": "rapidocr_onnx",
                "prep": prep_mode,
                "latencyMs": dt,
            }
        except Exception:
            pass

    # 2) Tesseract local (pytesseract + Pillow)
    pytess = _try_import_pytesseract()
    Image, _ = _try_import_pil()
    if pytess is not None and Image is not None:
        try:
            with Image.open(io.BytesIO(prep_bytes)) as img:
                data = pytess.image_to_data(img, lang=ocr_lang, output_type=pytess.Output.DICT)
                words: list[str] = []
                confs_t: list[float] = []
                for w, c in zip(data.get("text", []), data.get("conf", [])):
                    ws = str(w or "").strip()
                    try:
                        cv = float(c)
                    except (TypeError, ValueError):
                        cv = -1.0
                    if ws and cv >= 25.0:
                        words.append(ws)
                        confs_t.append(cv / 100.0)
                text = " ".join(words).strip()
                avg_c = (sum(confs_t) / len(confs_t)) if confs_t else 0.0
                dt = round((time.perf_counter() - t0) * 1000.0, 2)
                return {
                    "ok": bool(text),
                    "status": "ok" if text else "empty_text",
                    "text": text,
                    "confidence": round(avg_c, 3),
                    "backend": "tesseract_local",
                    "prep": prep_mode,
                    "latencyMs": dt,
                }
        except Exception:
            pass

    # 3) Callback externo (ex.: extract_screen_ocr_entries do jarvis_chrome_agent.py)
    if external_ocr_fn is not None:
        try:
            text = str(external_ocr_fn(prep_bytes) or "").strip()
            dt = round((time.perf_counter() - t0) * 1000.0, 2)
            return {
                "ok": bool(text),
                "status": "ok" if text else "empty_text",
                "text": text,
                "confidence": 0.72 if text else 0.0,
                "backend": "external_ocr_hook",
                "prep": prep_mode,
                "latencyMs": dt,
            }
        except Exception as exc:
            return {"ok": False, "status": "error", "text": "", "confidence": 0.0, "backend": "external_ocr_hook", "prep": prep_mode, "reason": str(exc)[:120]}

    return {
        "ok": False,
        "status": "unavailable",
        "text": "",
        "confidence": 0.0,
        "backend": "none",
        "prep": prep_mode,
        "reason": "Nenhum motor OCR local instalado (RapidOCR/ONNX ou Tesseract).",
    }


def probe_vision_router_capabilities() -> dict[str, Any]:
    """Inspeciona dependências locais da camada clássica sem gastar cota de API."""
    cv2 = _try_import_cv2()
    np = _try_import_np()
    pil_img, _ = _try_import_pil()
    rapid = _try_import_rapidocr()
    pytess = _try_import_pytesseract()
    return {
        "version": VISION_ROUTER_VERSION,
        "opencv": {"available": cv2 is not None, "version": getattr(cv2, "__version__", "") if cv2 is not None else ""},
        "numpy": {"available": np is not None, "version": getattr(np, "__version__", "") if np is not None else ""},
        "pillow": {"available": pil_img is not None},
        "rapidocr_onnx": {"available": rapid is not None},
        "pytesseract": {"available": pytess is not None},
        "defaultScales": list(DEFAULT_SCALES),
        "defaultTemplateThreshold": DEFAULT_TEMPLATE_THRESHOLD,
        "defaultMinConfidence": DEFAULT_MIN_CONFIDENCE,
    }


class VisionRouter:
    """Roteador unificado: [UI/Window] -> [Cache/Hash TTL] -> [OpenCV + OCR ROI] -> [VLM opcional]."""

    def __init__(
        self,
        ttl_s: float = DEFAULT_ROI_TTL_S,
        max_cache_entries: int = 48,
        min_confidence: float = DEFAULT_MIN_CONFIDENCE,
        template_threshold: float = DEFAULT_TEMPLATE_THRESHOLD,
        cooldown_s: float = DEFAULT_COOLDOWN_S,
        ocr_lang: str = "por+eng",
        external_ocr_fn: Optional[Callable[[bytes], str]] = None,
        log_fn: Optional[Callable[[str], None]] = None,
    ) -> None:
        self.cache = ROICache(max_entries=max_cache_entries, ttl_s=ttl_s)
        self.cooldown = ProviderCooldown(default_cooldown_s=cooldown_s)
        self.min_confidence = float(min_confidence)
        self.template_threshold = float(template_threshold)
        self.ocr_lang = ocr_lang
        self._external_ocr_fn = external_ocr_fn
        self._log = log_fn or (lambda _m: None)
        self._rapidocr: Any = None
        self._lock = threading.Lock()
        self.metrics: dict[str, Any] = {
            "totalRoutes": 0,
            "windowStateHits": 0,
            "cacheHits": 0,
            "opencvHits": 0,
            "ocrRoiHits": 0,
            "vlmFallbackCalls": 0,
            "lowConfidenceAborts": 0,
            "cooldownSkips": 0,
            "refocusAttempts": 0,
            "refocusRecoveries": 0,
            "totalLatencyMs": 0.0,
        }

    def _inc(self, key: str, delta: float = 1.0) -> None:
        with self._lock:
            self.metrics[key] = self.metrics.get(key, 0) + delta

    def status_snapshot(self) -> dict[str, Any]:
        with self._lock:
            m = dict(self.metrics)
            total = max(1, int(m["totalRoutes"]))
            m["avgLatencyMs"] = round(float(m["totalLatencyMs"]) / total, 2) if m["totalRoutes"] > 0 else 0.0
        return {
            "version": VISION_ROUTER_VERSION,
            "capabilities": probe_vision_router_capabilities(),
            "cache": self.cache.stats(),
            "cooldowns": self.cooldown.snapshot(),
            "metrics": m,
        }

    def resolve(
        self,
        purpose: str,
        window_state_fn: Optional[Callable[[], list[VerificationSignal]]] = None,
        screen_bytes: Optional[bytes] = None,
        roi: Optional[ROIBox] = None,
        template_bytes: Optional[bytes] = None,
        expected_text: Optional[str] = None,
        use_edges: bool = False,
        invert_dark_ui: bool = False,
        require_cross_confirm: bool = False,
        min_signals: int = 2,
        allow_vlm_fallback: bool = False,
        vlm_providers: Optional[Sequence[tuple[str, Callable[[bytes], dict[str, Any]]]]] = None,
        refocus_fn: Optional[Callable[[], bool]] = None,
        verify_fn: Optional[Callable[[], list[VerificationSignal]]] = None,
        auto_recover: bool = True,
    ) -> dict[str, Any]:
        """Executa a cascata completa com auto-recuperação (re-foco + verificação) e estado explícito."""
        t0 = time.perf_counter()
        self._inc("totalRoutes")
        trace: list[dict[str, Any]] = []
        fallbacks_used: list[str] = []
        signals: list[VerificationSignal] = []
        best_conf = 0.0

        def _attach_digest(payload: dict[str, Any]) -> dict[str, Any]:
            if fallbacks_used:
                payload.setdefault("fallbacksUsed", list(fallbacks_used))
            st_map = {
                "confirmed": "ok",
                "matched": "ok",
                "contradicted": "bloqueado",
                "low_confidence": "parcial",
            }
            dst = st_map.get(str(payload.get("status") or ""), "parcial")
            stage_label = str(payload.get("stage") or "nenhuma")
            next_s = (
                "Prosseguir"
                if payload.get("ok")
                else ("Confirmar ou checar janela manualmente" if dst == "bloqueado" else "Trocar estratégia (atalho/ROI) ou re-focar")
            )
            fb_str = "; ".join(fallbacks_used[:2]) if fallbacks_used else ""
            try:
                from jarvis_core.auto_orchestrator import format_digest_response
                payload["digest"] = format_digest_response(
                    dst,
                    f"{purpose}: {payload.get('status')} via {stage_label} (conf={payload.get('confidence', 0)})",
                    next_s,
                    fallback_used=fb_str,
                )
            except Exception:
                pass
            return payload

        # 1) Estado real de UI / Janela / Aba (windows_helpers.py)
        if window_state_fn is not None:
            try:
                ws = window_state_fn() or []
                signals.extend(ws)
                if ws:
                    if require_cross_confirm:
                        cc = cross_confirm_signals(ws, required_signals=min_signals)
                        trace.append({"stage": "window_state", "status": cc.status, "confidence": round(cc.confidence, 3), "summary": cc.summary})
                        best_conf = max(best_conf, cc.confidence)
                        if cc.confirmed:
                            self._inc("windowStateHits")
                            dt = round((time.perf_counter() - t0) * 1000.0, 2)
                            self._inc("totalLatencyMs", dt)
                            return {
                                "ok": True,
                                "status": "confirmed",
                                "stage": "window_state",
                                "confidence": round(cc.confidence, 3),
                                "crossConfirm": cc.to_dict(),
                                "vlmCallsUsed": 0,
                                "latencyMs": dt,
                                "trace": trace,
                            }
                        if cc.status == "contradicted":
                            dt = round((time.perf_counter() - t0) * 1000.0, 2)
                            self._inc("totalLatencyMs", dt)
                            return {
                                "ok": False,
                                "status": "contradicted",
                                "stage": "window_state",
                                "confidence": round(cc.confidence, 3),
                                "crossConfirm": cc.to_dict(),
                                "vlmCallsUsed": 0,
                                "latencyMs": dt,
                                "trace": trace,
                            }
                    else:
                        strong = [s for s in ws if s.ok and s.confidence >= self.min_confidence]
                        if strong:
                            self._inc("windowStateHits")
                            dt = round((time.perf_counter() - t0) * 1000.0, 2)
                            self._inc("totalLatencyMs", dt)
                            return {
                                "ok": True,
                                "status": "confirmed",
                                "stage": "window_state",
                                "confidence": round(max(s.confidence for s in strong), 3),
                                "signals": [{"source": s.source, "ok": s.ok, "detail": s.detail} for s in strong],
                                "vlmCallsUsed": 0,
                                "latencyMs": dt,
                                "trace": trace,
                            }
            except Exception as exc:
                trace.append({"stage": "window_state", "status": "error", "detail": str(exc)[:120]})

        # 2) Cache / Deduplicação por hash de ROI + TTL
        roi_key = f"{purpose}:{roi.x if roi else 0},{roi.y if roi else 0},{roi.width if roi else 0},{roi.height if roi else 0}:{expected_text or ''}"
        roi_hash = compute_roi_hash(screen_bytes, roi) if screen_bytes else ""
        if screen_bytes and roi_hash and not require_cross_confirm:
            cached = self.cache.get(roi_key, roi_hash=roi_hash)
            if cached is not None:
                self._inc("cacheHits")
                dt = round((time.perf_counter() - t0) * 1000.0, 2)
                self._inc("totalLatencyMs", dt)
                return {**cached, "cacheHit": True, "roiHash": roi_hash, "vlmCallsUsed": 0, "latencyMs": dt, "trace": trace + [{"stage": "cache_roi", "status": "hit"}]}

        # 3a) OpenCV template matching multi-escala em ROI
        if screen_bytes and template_bytes:
            ok_cd, rem, _ = self.cooldown.is_available("opencv_template")
            if ok_cd:
                tm = match_template_multiscale(
                    screen_bytes=screen_bytes,
                    template_bytes=template_bytes,
                    roi=roi,
                    threshold=self.template_threshold,
                    use_edges=use_edges,
                )
                trace.append({"stage": "opencv_template", "status": tm.get("status"), "confidence": tm.get("confidence", 0.0), "scale": tm.get("scale")})
                best_conf = max(best_conf, float(tm.get("confidence", 0.0)))
                if tm.get("status") == "unavailable":
                    self.cooldown.trip("opencv_template", seconds=120.0, reason="unavailable")
                    fallbacks_used.append("opencv indisponivel -> hash/OCR")
                elif tm.get("ok"):
                    signals.append(VerificationSignal("opencv_template", True, float(tm["confidence"]), f"scale={tm.get('scale')} center={tm.get('center')}"))
                    if not require_cross_confirm:
                        self._inc("opencvHits")
                        dt = round((time.perf_counter() - t0) * 1000.0, 2)
                        self._inc("totalLatencyMs", dt)
                        out = {
                            "ok": True,
                            "status": "matched",
                            "stage": "opencv_template",
                            "confidence": tm["confidence"],
                            "center": tm["center"],
                            "bbox": tm["bbox"],
                            "scale": tm["scale"],
                            "roiHash": roi_hash,
                            "cacheHit": False,
                            "vlmCallsUsed": 0,
                            "latencyMs": dt,
                            "trace": trace,
                        }
                        if roi_hash:
                            self.cache.put(roi_key, roi_hash, out)
                        return out
            else:
                self._inc("cooldownSkips")
                trace.append({"stage": "opencv_template", "status": "cooldown", "remainingSec": rem})

        # 3b) OCR local em ROI com pré-processamento
        if screen_bytes and expected_text is not None:
            ok_cd, rem, _ = self.cooldown.is_available("local_ocr_roi")
            if ok_cd:
                ocr_res = read_roi_text(
                    image_bytes=screen_bytes,
                    roi=roi,
                    ocr_lang=self.ocr_lang,
                    invert_dark_ui=invert_dark_ui,
                    external_ocr_fn=self._external_ocr_fn,
                    rapidocr_instance=self._rapidocr,
                )
                txt_low = re.sub(r"\s+", " ", str(ocr_res.get("text") or "").lower()).strip()
                exp_low = re.sub(r"\s+", " ", str(expected_text or "").lower()).strip()
                matched_txt = bool(exp_low and exp_low in txt_low)
                conf_ocr = float(ocr_res.get("confidence", 0.0)) if matched_txt else 0.0
                trace.append({"stage": "local_ocr_roi", "backend": ocr_res.get("backend"), "status": "matched" if matched_txt else ocr_res.get("status"), "confidence": round(conf_ocr, 3)})
                best_conf = max(best_conf, conf_ocr)
                if ocr_res.get("status") == "unavailable":
                    self.cooldown.trip("local_ocr_roi", seconds=120.0, reason="unavailable")
                    fallbacks_used.append("OCR local indisponivel")
                elif matched_txt and conf_ocr >= 0.5:
                    signals.append(VerificationSignal("local_ocr_roi", True, conf_ocr, f"text='{txt_low[:60]}' backend={ocr_res.get('backend')}"))
                    if not require_cross_confirm and conf_ocr >= self.min_confidence:
                        self._inc("ocrRoiHits")
                        dt = round((time.perf_counter() - t0) * 1000.0, 2)
                        self._inc("totalLatencyMs", dt)
                        out = {
                            "ok": True,
                            "status": "matched",
                            "stage": "local_ocr_roi",
                            "backend": ocr_res.get("backend"),
                            "text": ocr_res.get("text"),
                            "confidence": round(conf_ocr, 3),
                            "roiHash": roi_hash,
                            "cacheHit": False,
                            "vlmCallsUsed": 0,
                            "latencyMs": dt,
                            "trace": trace,
                        }
                        if roi_hash:
                            self.cache.put(roi_key, roi_hash, out)
                        return out
            else:
                self._inc("cooldownSkips")
                trace.append({"stage": "local_ocr_roi", "status": "cooldown", "remainingSec": rem})

        # Se exigiu confirmação cruzada, checa agora combinando janela + OpenCV + OCR
        if require_cross_confirm and signals:
            cc_all = cross_confirm_signals(signals, required_signals=min_signals)
            best_conf = max(best_conf, cc_all.confidence)
            if cc_all.confirmed:
                dt = round((time.perf_counter() - t0) * 1000.0, 2)
                self._inc("totalLatencyMs", dt)
                return {
                    "ok": True,
                    "status": "confirmed",
                    "stage": "cross_confirm",
                    "confidence": round(cc_all.confidence, 3),
                    "crossConfirm": cc_all.to_dict(),
                    "vlmCallsUsed": 0,
                    "latencyMs": dt,
                    "trace": trace,
                }
            trace.append({"stage": "cross_confirm", "status": cc_all.status, "summary": cc_all.summary})

        # 3c) Auto-recuperação antes de escalar para VLM: re-foco + re-verificação de estado
        if auto_recover and refocus_fn is not None:
            self._inc("refocusAttempts")
            try:
                refocused = bool(refocus_fn())
                trace.append({"stage": "auto_refocus", "status": "ok" if refocused else "noop"})
                if refocused:
                    fallbacks_used.append("auto_refocus")
                    recheck_fn = verify_fn or window_state_fn
                    if recheck_fn is not None:
                        rs = recheck_fn() or []
                        if rs:
                            if require_cross_confirm:
                                cc_r = cross_confirm_signals(rs, required_signals=min_signals)
                                trace.append({"stage": "refocus_verify", "status": cc_r.status, "confidence": round(cc_r.confidence, 3)})
                                best_conf = max(best_conf, cc_r.confidence)
                                if cc_r.confirmed:
                                    self._inc("refocusRecoveries")
                                    self._inc("windowStateHits")
                                    dt = round((time.perf_counter() - t0) * 1000.0, 2)
                                    self._inc("totalLatencyMs", dt)
                                    return _attach_digest({
                                        "ok": True,
                                        "status": "confirmed",
                                        "stage": "refocus_verify",
                                        "confidence": round(cc_r.confidence, 3),
                                        "crossConfirm": cc_r.to_dict(),
                                        "recoveredByRefocus": True,
                                        "vlmCallsUsed": 0,
                                        "latencyMs": dt,
                                        "trace": trace,
                                    })
                            else:
                                strong_r = [s for s in rs if s.ok and s.confidence >= self.min_confidence]
                                if strong_r:
                                    self._inc("refocusRecoveries")
                                    self._inc("windowStateHits")
                                    dt = round((time.perf_counter() - t0) * 1000.0, 2)
                                    self._inc("totalLatencyMs", dt)
                                    return _attach_digest({
                                        "ok": True,
                                        "status": "confirmed",
                                        "stage": "refocus_verify",
                                        "confidence": round(max(s.confidence for s in strong_r), 3),
                                        "signals": [{"source": s.source, "ok": s.ok, "detail": s.detail} for s in strong_r],
                                        "recoveredByRefocus": True,
                                        "vlmCallsUsed": 0,
                                        "latencyMs": dt,
                                        "trace": trace,
                                    })
            except Exception as exc:
                trace.append({"stage": "auto_refocus", "status": "error", "detail": str(exc)[:120]})

        # 4) Fallback VLM opcional (respeitando cooldown: Gemini -> OpenRouter :free -> Moondream local)
        vlm_calls = 0
        if allow_vlm_fallback and screen_bytes and vlm_providers:
            for prov_name, prov_fn in vlm_providers:
                ok_cd, rem, _ = self.cooldown.is_available(prov_name)
                if not ok_cd:
                    self._inc("cooldownSkips")
                    trace.append({"stage": f"vlm:{prov_name}", "status": "cooldown", "remainingSec": rem})
                    continue
                vlm_calls += 1
                self._inc("vlmFallbackCalls")
                try:
                    vr = prov_fn(screen_bytes) or {}
                    if vr.get("ok"):
                        conf_v = float(vr.get("confidence", 0.78))
                        dt = round((time.perf_counter() - t0) * 1000.0, 2)
                        self._inc("totalLatencyMs", dt)
                        return {
                            "ok": conf_v >= self.min_confidence,
                            "status": "matched" if conf_v >= self.min_confidence else "low_confidence",
                            "stage": f"vlm:{prov_name}",
                            "confidence": round(conf_v, 3),
                            "result": vr,
                            "roiHash": roi_hash,
                            "cacheHit": False,
                            "vlmCallsUsed": vlm_calls,
                            "latencyMs": dt,
                            "trace": trace + [{"stage": f"vlm:{prov_name}", "status": "ok"}],
                        }
                    code = int(vr.get("httpCode") or 0)
                    cd_s = float(vr.get("retryAfterSec") or (90.0 if code == 429 else 45.0))
                    self.cooldown.trip(prov_name, seconds=cd_s, reason=str(vr.get("reason") or f"http_{code}"))
                    trace.append({"stage": f"vlm:{prov_name}", "status": "failed", "httpCode": code, "cooldownSec": cd_s})
                except Exception as exc:
                    msg = str(exc)
                    cd_s = 90.0 if ("429" in msg or "RESOURCE_EXHAUSTED" in msg) else 45.0
                    self.cooldown.trip(prov_name, seconds=cd_s, reason=msg[:100])
                    trace.append({"stage": f"vlm:{prov_name}", "status": "error", "reason": msg[:120]})

        # Nunca adivinhar quando abaixo do limiar de confiança
        self._inc("lowConfidenceAborts")
        dt = round((time.perf_counter() - t0) * 1000.0, 2)
        self._inc("totalLatencyMs", dt)
        return _attach_digest({
            "ok": False,
            "status": "low_confidence",
            "stage": None,
            "confidence": round(best_conf, 3),
            "reason": "Evidência local insuficiente para confirmar ou localizar com segurança (não vou adivinhar).",
            "roiHash": roi_hash,
            "cacheHit": False,
            "vlmCallsUsed": vlm_calls,
            "latencyMs": dt,
            "trace": trace,
        })


__all__ = [
    "VISION_ROUTER_VERSION",
    "DEFAULT_SCALES",
    "EXTENDED_SCALES",
    "DEFAULT_TEMPLATE_THRESHOLD",
    "DEFAULT_TEMPLATE_TIMEOUT_MS",
    "DEFAULT_MIN_CONFIDENCE",
    "DEFAULT_ROI_TTL_S",
    "DEFAULT_COOLDOWN_S",
    "ROIBox",
    "VerificationSignal",
    "CrossConfirmResult",
    "ROICache",
    "ProviderCooldown",
    "VisionRouter",
    "cross_confirm_signals",
    "crop_roi_bytes",
    "compute_roi_hash",
    "hamming_distance_ahash",
    "preprocess_roi_for_ocr",
    "match_template_multiscale",
    "read_roi_text",
    "probe_vision_router_capabilities",
]
