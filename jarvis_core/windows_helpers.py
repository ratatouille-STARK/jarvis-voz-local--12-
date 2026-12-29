"""Helpers reforçados para Windows 10/11, WhatsApp sem popup e recuperação do YouTube."""

from __future__ import annotations

import ctypes
import os
import re
import shlex
import sys
import time
from typing import Any, Optional

_INVALID_PROTOCOL_HANDLERS = ("openwith.exe", "url.dll", "rundll32.exe", "system32\\openwith")

_POPUP_NEW_APP_MARKERS = (
    "voce precisa de um novo app",
    "você precisa de um novo app",
    "abrir este link",
    "you'll need a new app",
    "new app to open this",
)


def command_points_to_real_executable(raw_cmd: str) -> bool:
    """Confirma se o comando de protocolo no registro aponta para um handler real (não OpenWith)."""
    s = str(raw_cmd or "").strip()
    if not s:
        return False
    low = s.lower()
    if any(bad in low for bad in _INVALID_PROTOCOL_HANDLERS):
        return False
    if sys.platform != "win32":
        return True
    try:
        # Extrai executável entre aspas ou primeiro token
        if s.startswith('"'):
            end = s.find('"', 1)
            exe = s[1:end] if end > 1 else ""
        else:
            parts = shlex.split(s, posix=False)
            exe = parts[0] if parts else ""
        exe = os.path.expandvars(exe).strip()
        if exe and ("\\" in exe or "/" in exe):
            return os.path.isfile(exe)
        return bool(exe)
    except Exception:
        return False


def strict_uri_scheme_registered(scheme: str) -> bool:
    """Verifica no Registro do Windows se um protocolo (ex: whatsapp) possui executável real."""
    if sys.platform != "win32":
        return False
    clean = str(scheme or "").strip().rstrip(":").lower()
    if not clean:
        return False
    try:
        import winreg  # type: ignore[import-not-found]
        subpaths = [
            (winreg.HKEY_CURRENT_USER, f"Software\\Classes\\{clean}\\shell\\open\\command"),
            (winreg.HKEY_CLASSES_ROOT, f"{clean}\\shell\\open\\command"),
        ]
        for hive, path in subpaths:
            try:
                with winreg.OpenKey(hive, path) as key:
                    val, _ = winreg.QueryValueEx(key, "")
                    if command_points_to_real_executable(str(val or "")):
                        return True
            except OSError:
                continue
    except Exception:
        pass
    return False


def dismiss_new_app_link_popup(timeout_s: float = 0.6) -> bool:
    """Detecta e fecha o diálogo do Windows 'Você precisa de um novo app para abrir este link'."""
    if sys.platform != "win32":
        return False
    deadline = time.monotonic() + max(0.1, timeout_s)
    user32 = ctypes.windll.user32
    WM_CLOSE = 0x0010
    WNDENUMPROC = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
    closed = False
    while time.monotonic() < deadline:
        hits: list[int] = []

        def _cb(hwnd, _lp):
            try:
                if not user32.IsWindowVisible(hwnd):
                    return True
                ln = user32.GetWindowTextLengthW(hwnd)
                if ln <= 0:
                    return True
                buf = ctypes.create_unicode_buffer(ln + 1)
                user32.GetWindowTextW(hwnd, buf, ln + 1)
                title_low = buf.value.strip().lower()
                if any(m in title_low for m in _POPUP_NEW_APP_MARKERS):
                    hits.append(int(hwnd))
            except Exception:
                pass
            return True

        user32.EnumWindows(WNDENUMPROC(_cb), 0)
        if hits:
            for hwnd in hits:
                try:
                    user32.PostMessageW(hwnd, WM_CLOSE, 0, 0)
                    closed = True
                except Exception:
                    pass
            return closed
        time.sleep(0.15)
    return closed


def classify_youtube_player_error(body_text: str, has_error_el: bool = False) -> Optional[str]:
    """Identifica falhas conhecidas do player do YouTube para acionar recarga/troca automática."""
    if has_error_el:
        return "yt_error_element"
    low = str(body_text or "").lower()
    if "algo deu errado. atualize" in low or "something went wrong. refresh" in low:
        return "algo_deu_errado"
    if "ocorreu um erro. tente novamente" in low or "an error occurred. please try again" in low:
        return "erro_generico"
    if "video indisponivel" in low or "vídeo indisponível" in low or "video unavailable" in low:
        return "video_indisponivel"
    return None


def verify_window_title_matches(actual_title: str, expected_keywords: tuple[str, ...]) -> bool:
    low = re.sub(r"\s+", " ", str(actual_title or "").lower()).strip()
    if not low or "jarvis" in low:
        return False
    return any(str(k).lower() in low for k in expected_keywords if k)


def get_foreground_window_title() -> str:
    """Retorna o título real da janela em foco no Windows 10/11 (vazio em não-Windows)."""
    if sys.platform != "win32":
        return ""
    try:
        user32 = ctypes.windll.user32
        hwnd = user32.GetForegroundWindow()
        if not hwnd:
            return ""
        ln = user32.GetWindowTextLengthW(hwnd)
        if ln <= 0:
            return ""
        buf = ctypes.create_unicode_buffer(ln + 1)
        user32.GetWindowTextW(hwnd, buf, ln + 1)
        return str(buf.value or "").strip()
    except Exception:
        return ""


def list_matching_windows(
    expected_keywords: tuple[str, ...],
    exclude_keywords: tuple[str, ...] = ("jarvis",),
) -> list[tuple[int, str]]:
    """Lista janelas visíveis no Windows cujos títulos batem com expected_keywords."""
    if sys.platform != "win32":
        return []
    hits: list[tuple[int, str]] = []
    keys = tuple(str(k).lower() for k in expected_keywords if k)
    excludes = tuple(str(e).lower() for e in exclude_keywords if e)
    try:
        user32 = ctypes.windll.user32
        WNDENUMPROC = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)

        def _cb(hwnd: Any, _lp: Any) -> bool:
            try:
                if not user32.IsWindowVisible(hwnd):
                    return True
                ln = user32.GetWindowTextLengthW(hwnd)
                if ln <= 0:
                    return True
                buf = ctypes.create_unicode_buffer(ln + 1)
                user32.GetWindowTextW(hwnd, buf, ln + 1)
                title = str(buf.value or "").strip()
                low = re.sub(r"\s+", " ", title.lower()).strip()
                if low and not any(e in low for e in excludes) and any(k in low for k in keys):
                    hits.append((int(hwnd), title))
            except Exception:
                pass
            return True

        user32.EnumWindows(WNDENUMPROC(_cb), 0)
    except Exception:
        pass
    return hits


def is_process_running_windows(exe_names: tuple[str, ...]) -> Optional[bool]:
    """Verifica via tasklist se algum executável informado está ativo no Windows (None fora do Windows)."""
    if sys.platform != "win32":
        return None
    import subprocess
    clean = [str(e).strip().lower() for e in exe_names if str(e).strip()]
    if not clean:
        return None
    try:
        proc = subprocess.run(
            ["tasklist", "/FO", "CSV", "/NH"],
            capture_output=True,
            text=True,
            timeout=4,
            encoding="utf-8",
            errors="replace",
            creationflags=0x08000000,
        )
        out = (proc.stdout or "").lower()
        return any(f'"{exe}"' in out or f"{exe}" in out for exe in clean)
    except Exception:
        return None


def verify_window_closed_cross_confirmed(
    expected_keywords: tuple[str, ...],
    exe_names: tuple[str, ...] = (),
    hwnd_list_fn: Optional[Any] = None,
    foreground_fn: Optional[Any] = None,
    process_running_fn: Optional[Any] = None,
    required_signals: int = 2,
) -> dict[str, Any]:
    """Confirmação cruzada (>= 2 sinais) antes de anunciar por voz que uma janela/app fechou."""
    from .vision_router import VerificationSignal, cross_confirm_signals

    if sys.platform != "win32" and hwnd_list_fn is None and foreground_fn is None and process_running_fn is None:
        return {
            "ok": False,
            "status": "unverified",
            "confirmed": False,
            "summary": "Verificação nativa de janela requer Windows 10/11.",
            "signals": [],
        }

    signals: list[VerificationSignal] = []

    # Sinal 1: enumeração de janelas visíveis
    wins = hwnd_list_fn(expected_keywords) if hwnd_list_fn is not None else list_matching_windows(expected_keywords)
    signals.append(VerificationSignal(
        source="window_enum",
        ok=len(wins) == 0,
        confidence=0.95,
        detail="nenhuma janela visível restante" if not wins else f"{len(wins)} janela(s) ainda aberta(s): {wins[0][1][:40]}",
    ))

    # Sinal 2: janela em foco não corresponde mais ao app
    fg = foreground_fn() if foreground_fn is not None else get_foreground_window_title()
    fg_matches = verify_window_title_matches(str(fg or ""), expected_keywords)
    signals.append(VerificationSignal(
        source="foreground_window",
        ok=not fg_matches,
        confidence=0.80,
        detail=f"foco atual='{str(fg or '')[:40]}'" if not fg_matches else f"ainda em foco: '{str(fg)[:40]}'",
    ))

    # Sinal 3 (opcional): verificação de processo via tasklist
    if exe_names or process_running_fn is not None:
        proc_alive = process_running_fn(exe_names) if process_running_fn is not None else is_process_running_windows(exe_names)
        if proc_alive is not None:
            signals.append(VerificationSignal(
                source="process_check",
                ok=not bool(proc_alive),
                confidence=0.92,
                detail="processo encerrado" if not proc_alive else f"processo ainda ativo ({', '.join(exe_names)})",
            ))

    res = cross_confirm_signals(signals, required_signals=required_signals)
    d = res.to_dict()
    d["ok"] = res.confirmed
    return d


def verify_window_focused_cross_confirmed(
    expected_keywords: tuple[str, ...],
    hwnd_list_fn: Optional[Any] = None,
    foreground_fn: Optional[Any] = None,
    required_signals: int = 2,
) -> dict[str, Any]:
    """Confirmação cruzada (>= 2 sinais) de que o app/aba realmente ganhou foco e está visível."""
    from .vision_router import VerificationSignal, cross_confirm_signals

    if sys.platform != "win32" and hwnd_list_fn is None and foreground_fn is None:
        return {
            "ok": False,
            "status": "unverified",
            "confirmed": False,
            "summary": "Verificação nativa de foco requer Windows 10/11.",
            "signals": [],
        }

    signals: list[VerificationSignal] = []
    wins = hwnd_list_fn(expected_keywords) if hwnd_list_fn is not None else list_matching_windows(expected_keywords)
    signals.append(VerificationSignal(
        source="window_enum",
        ok=len(wins) > 0,
        confidence=0.88,
        detail=f"visível: '{wins[0][1][:40]}'" if wins else "janela não encontrada na enumeração",
    ))

    fg = foreground_fn() if foreground_fn is not None else get_foreground_window_title()
    fg_ok = verify_window_title_matches(str(fg or ""), expected_keywords)
    signals.append(VerificationSignal(
        source="foreground_window",
        ok=fg_ok,
        confidence=0.95,
        detail=f"em foco: '{str(fg)[:40]}'" if fg_ok else f"foco em outra janela: '{str(fg or '')[:40]}'",
    ))

    res = cross_confirm_signals(signals, required_signals=required_signals)
    d = res.to_dict()
    d["ok"] = res.confirmed
    return d
