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
