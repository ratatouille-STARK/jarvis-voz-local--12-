"""Diagnostico automatico da Visao Hibrida + VisionRouter classico local (zero cota de API).

Detecta automaticamente (sem expor segredos e SEM fazer chamadas a APIs pagas):
  - Camada classica local: OpenCV, NumPy, Pillow, RapidOCR/ONNX, pytesseract
  - Autoteste offline do VisionRouter: ROI cache/aHash TTL, cooldown 429, confirmacao cruzada >=2 sinais e low_confidence
  - agent-desktop, Playwright, pywinauto/uiautomation, Tesseract, Ollama/Moondream e status das chaves
  - Tempo (ms) e RSS atual/pico (MB) por etapa

Grava: diagnostico_visao_hibrida_python.json
"""

from __future__ import annotations

import json
import os
import sys
import time
import tracemalloc
from pathlib import Path
from typing import Callable, TypeVar

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# Carrega .env se existir sem imprimir valores
env_path = ROOT / ".env"
if env_path.is_file():
    for raw in env_path.read_text(encoding="utf-8", errors="ignore").splitlines():
        line = raw.lstrip("\ufeff").strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        k = k.replace("export ", "").strip()
        v = v.strip().strip('"').strip("'")
        if k and k not in os.environ:
            os.environ[k] = v

from jarvis_core.hybrid_vision import _extract_system_ram, probe_hybrid_layers  # noqa: E402
from jarvis_core.vision_router import (  # noqa: E402
    DEFAULT_SCALES,
    DEFAULT_TEMPLATE_TIMEOUT_MS,
    VerificationSignal,
    VisionRouter,
    cross_confirm_signals,
    probe_vision_router_capabilities,
)

T = TypeVar("T")


def _read_rss_mb() -> float:
    """Le o RSS do processo atual (MB) usando _extract_system_ram / fallback Linux /proc."""
    try:
        ram = _extract_system_ram() or {}
        rss = float(ram.get("processRssMb") or 0.0)
        if rss > 0:
            return round(rss, 2)
    except Exception:
        pass
    try:
        status_path = Path("/proc/self/status")
        if status_path.is_file():
            for line in status_path.read_text(encoding="utf-8", errors="ignore").splitlines():
                if line.startswith("VmRSS:"):
                    kb = float(line.split()[1])
                    return round(kb / 1024.0, 2)
    except Exception:
        pass
    return 0.0


def _read_peak_rss_mb() -> float:
    """Le pico de RSS do processo (MB) quando disponivel via resource (Unix) ou psutil/RSS atual."""
    try:
        import psutil  # type: ignore

        mi = psutil.Process(os.getpid()).memory_info()
        peak = getattr(mi, "peak_wset", 0) or mi.rss
        if peak:
            return round(float(peak) / (1024.0 * 1024.0), 2)
    except Exception:
        pass
    try:
        import resource

        ru_max = float(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss)
        if sys.platform == "darwin":
            return round(ru_max / (1024.0 * 1024.0), 2)
        return round(ru_max / 1024.0, 2)
    except Exception:
        pass
    return _read_rss_mb()


def _profile_stage(stage_name: str, fn: Callable[[], T], metrics: list[dict[str, object]]) -> T:
    rss_before = _read_rss_mb()
    tracemalloc.start()
    t0 = time.perf_counter()
    try:
        result = fn()
    finally:
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        _, py_peak_bytes = tracemalloc.get_traced_memory()
        tracemalloc.stop()
        rss_after = _read_rss_mb()
        peak_rss = _read_peak_rss_mb()
        metrics.append({
            "stage": stage_name,
            "durationMs": round(elapsed_ms, 2),
            "rssBeforeMb": rss_before,
            "rssAfterMb": rss_after,
            "peakRssMb": peak_rss,
            "pyPeakAllocMb": round(py_peak_bytes / (1024.0 * 1024.0), 3),
        })
    return result


def _run_offline_router_selftest() -> dict[str, object]:
    """Valida o pipeline local (confirmacao cruzada, cache TTL, cooldown, low_confidence) sem gastar API."""
    vr = VisionRouter(ttl_s=5.0, min_confidence=0.72, cooldown_s=30.0)
    cc_ok = cross_confirm_signals([
        VerificationSignal("window_enum", True, 0.95, "sem janela"),
        VerificationSignal("foreground_window", True, 0.80, "foco mudou"),
    ], required_signals=2)
    cc_single = cross_confirm_signals([
        VerificationSignal("window_enum", True, 0.95, "sem janela"),
    ], required_signals=2)
    cc_contra = cross_confirm_signals([
        VerificationSignal("window_enum", False, 0.95, "janela aberta"),
        VerificationSignal("foreground_window", False, 0.85, "ainda em foco"),
    ], required_signals=2)

    # Teste de cache ROI TTL (deduplicacao sem OCR)
    vr.cache.put("selftest:roi", "hash_abc", {"text": "Salvar", "confidence": 0.93})
    cached_hit = vr.cache.get("selftest:roi", "hash_abc")

    vr.cooldown.trip("gemini", seconds=15.0, reason="selftest_429")
    cd_ok, cd_rem, _ = vr.cooldown.is_available("gemini")
    low_res = vr.resolve(purpose="selftest_empty", allow_vlm_fallback=False)
    return {
        "apiCallsUsed": 0,
        "defaultScales": list(DEFAULT_SCALES),
        "defaultTemplateTimeoutMs": DEFAULT_TEMPLATE_TIMEOUT_MS,
        "fastPath3Scales": len(DEFAULT_SCALES) == 3,
        "roiCacheHit": cached_hit is not None and cached_hit.get("text") == "Salvar",
        "crossConfirm2Signals": cc_ok.confirmed,
        "crossConfirmBlocks1Signal": (not cc_single.confirmed) and cc_single.status == "low_confidence",
        "crossConfirmDetectsContradiction": (not cc_contra.confirmed) and cc_contra.status == "contradicted",
        "cooldownBlocks429": (not cd_ok) and cd_rem > 0,
        "returnsLowConfidenceInsteadOfGuessing": (not low_res["ok"]) and low_res["status"] == "low_confidence",
    }


def main() -> int:
    ollama_url = os.environ.get("JARVIS_OLLAMA_URL", "http://127.0.0.1:11434")
    ad_bin = os.environ.get("JARVIS_AGENT_DESKTOP_BIN", "agent-desktop")
    stage_metrics: list[dict[str, object]] = []
    t_total_0 = time.perf_counter()

    report = _profile_stage(
        "probe_hybrid_layers",
        lambda: probe_hybrid_layers(agent_desktop_bin=ad_bin, ollama_url=ollama_url),
        stage_metrics,
    )
    caps = _profile_stage(
        "probe_vision_router_capabilities",
        probe_vision_router_capabilities,
        stage_metrics,
    )
    selftest = _profile_stage(
        "offline_router_selftest",
        _run_offline_router_selftest,
        stage_metrics,
    )

    total_ms = round((time.perf_counter() - t_total_0) * 1000.0, 2)
    peak_rss_mb = max((float(m["peakRssMb"]) for m in stage_metrics), default=_read_peak_rss_mb())

    report["visionRouter"] = {
        "capabilities": caps,
        "offlineSelfTest": selftest,
    }
    report["performance"] = {
        "apiCallsUsed": 0,
        "pythonOnlyDefault": os.environ.get("JARVIS_ENABLE_NODE_UI", "0") != "1",
        "totalDurationMs": total_ms,
        "peakRssMb": round(peak_rss_mb, 2),
        "stages": stage_metrics,
    }
    env = report["environment"]
    layers = report["layers"]

    fallbacks: list[str] = []
    auto_level = os.environ.get("JARVIS_AUTO_LEVEL", "balanced").strip().lower() or "balanced"
    digest_obj: dict[str, str] = {}
    try:
        from jarvis_core.auto_orchestrator import (
            detect_optional_fallbacks,
            format_digest_response,
            get_auto_level,
        )
        auto_level = get_auto_level()
        fallbacks = detect_optional_fallbacks(caps, layers)
        fb_short = "; ".join(fallbacks[:2]) if fallbacks else ""
        st = "parcial" if fallbacks else "ok"
        digest_obj = format_digest_response(
            st,
            f"Diagnostico 0 API ({total_ms} ms, pico {round(peak_rss_mb, 2)} MB, modo={auto_level})",
            "Pronto para uso" if not fallbacks else "Opcional: instalar dependencias ausentes",
            fallback_used=fb_short,
        )
    except Exception:
        pass

    report["automation"] = {
        "autoLevel": auto_level,
        "fallbacks": fallbacks,
        "digest": digest_obj,
    }
    report["note"] = (
        "Executado em Windows real."
        if env["isRealWindows"]
        else "Executado em ambiente NAO-Windows. Testes nativos de UI Automation/Windows nao sao validados aqui."
    )

    out_path = ROOT / "diagnostico_visao_hibrida_python.json"
    out_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    if digest_obj:
        try:
            import datetime as _dt
            log_path = ROOT / "jarvis_autoboot.log"
            with log_path.open("a", encoding="utf-8") as fh:
                fh.write(f"{_dt.datetime.now().isoformat(timespec='seconds')} {digest_obj['text']}\n")
        except Exception:
            pass

    quiet = "--quiet" in sys.argv[1:]
    if quiet:
        if digest_obj:
            print(digest_obj["text"])
        return 0

    print("=== DIAGNOSTICO VISAO HIBRIDA + VISION ROUTER (ZERO COTA API) ===")
    print(f"Sistema: {env['system']} {env['release']} ({env['arch']}) | Python {env['python']}")
    print(f"Windows real: {'SIM' if env['isRealWindows'] else 'NAO'} | CPUs: {env['cpuCores']}")
    mem = env.get("memory") or {}
    print(
        f"RAM processo: {mem.get('processRssMb', 0)} MB | Pico RSS: {round(peak_rss_mb, 2)} MB | "
        f"Livre: {mem.get('systemFreeMb', 0)} / {mem.get('systemTotalMb', 0)} MB"
    )
    print(f"Modo rapido Python-only: {'SIM' if report['performance']['pythonOnlyDefault'] else 'NAO'} | Tempo total: {total_ms} ms")
    print(f"Autonomia (JARVIS_AUTO_LEVEL): {auto_level}")
    if fallbacks:
        print("\n[Degradacoes / Fallbacks Automaticos]")
        for fb in fallbacks:
            print(f"  - {fb}")

    print("\n[Desempenho por Etapa (ms / Pico RSS MB)]")
    for m in stage_metrics:
        print(
            f"  - {m['stage']:<34}: {m['durationMs']:>7.2f} ms | "
            f"RSS {m['rssAfterMb']:>6.2f} MB | Pico {m['peakRssMb']:>6.2f} MB | "
            f"PyAllocPico {m['pyPeakAllocMb']:>5.3f} MB"
        )

    print("\n[Camada Classica Local - CPU]")
    for cname in ("opencv", "numpy", "pillow", "rapidocr_onnx", "pytesseract"):
        cinfo = caps.get(cname) or {}
        print(f"  - {cname:<18}: {'DISPONIVEL' if cinfo.get('available') else 'AUSENTE'} {cinfo.get('version', '')}")

    print("\n[Camadas Hibridas & APIs]")
    for name, info in layers.items():
        status = "DISPONIVEL" if info.get("available") else "AUSENTE"
        detail = info.get("detail") or ""
        if name == "cloud_vision_ai":
            detail = f"gemini={info['gemini']['status']}, openrouter={info['openrouter']['status']}"
        print(f"  - {name:<22}: {status:<10} | {detail}")

    print("\n[Autoteste Offline VisionRouter (0 chamadas API)]")
    for k, v in selftest.items():
        ok_flag = v is True or (k == "apiCallsUsed" and v == 0) or k in ("defaultScales", "defaultTemplateTimeoutMs")
        print(f"  - {k}: {'OK' if ok_flag else 'FALHA'} ({v})")
    if digest_obj:
        print(f"\nResumo: {digest_obj['text']}")
    print(f"Relatorio salvo em: {out_path.name}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
