"""Limpeza segura de caches/logs temporarios do JARVIS (stdlib pura, 0 API).

Garantias rigidas:
  - NUNCA toca em backups/, .env, .env.example, *.bat, *.vbs, *.py, *.tar.gz, *.sha256.
  - Remove apenas __pycache__/, *.pyc, *.pyo, *.tmp e logs temporarios antigos
    (`jarvis_autoboot.log`, `jarvis_self_heal.log` acima de 512 KB ou truncados).
"""

from __future__ import annotations

import shutil
import sys
from pathlib import Path

SKIP_DIRS = frozenset({"backups", ".git", "node_modules", ".venv", "venv"})
TEMP_LOG_NAMES = frozenset({"jarvis_autoboot.log", "jarvis_self_heal.log"})
TEMP_SUFFIXES = frozenset({".pyc", ".pyo", ".tmp"})
PROTECTED_NAMES = frozenset({
    ".env",
    ".env.example",
    "instalar_e_iniciar.bat",
    "iniciar_jarvis_oculto.vbs",
    "configurar_chaves_env.bat",
    "diagnosticar_jarvis.bat",
    "iniciar_um_clique.bat",
    "iniciar_python_rapido.bat",
    "instalar_visao_hibrida.bat",
    "diagnosticar_visao_hibrida.bat",
})
MAX_TEMP_LOG_BYTES = 512 * 1024


def clean_safe_temps(root_dir: Path | None = None, *, dry_run: bool = False) -> dict[str, int]:
    """Remove somente caches Python e temporarios seguros dentro da raiz."""
    root = Path(root_dir).resolve() if root_dir is not None else Path(__file__).resolve().parent
    removed_dirs = 0
    removed_files = 0
    trimmed_logs = 0

    for item in list(root.rglob("*")):
        try:
            rel_parts = item.relative_to(root).parts
        except Exception:
            continue
        if not rel_parts or any(part.lower() in SKIP_DIRS for part in rel_parts):
            continue
        name_low = item.name.lower()
        if name_low in PROTECTED_NAMES:
            continue
        if name_low.endswith((".bat", ".vbs", ".env", ".sha256", ".gz")):
            continue

        if item.is_dir() and item.name == "__pycache__":
            if not dry_run:
                shutil.rmtree(item, ignore_errors=True)
            removed_dirs += 1
        elif item.is_file():
            if item.suffix.lower() in TEMP_SUFFIXES:
                if not dry_run:
                    try:
                        item.unlink(missing_ok=True)
                    except OSError:
                        continue
                removed_files += 1
            elif name_low in TEMP_LOG_NAMES:
                try:
                    size = item.stat().st_size
                except OSError:
                    continue
                if size > MAX_TEMP_LOG_BYTES:
                    if not dry_run:
                        try:
                            item.unlink(missing_ok=True)
                        except OSError:
                            continue
                    trimmed_logs += 1

    return {
        "removedDirs": removed_dirs,
        "removedFiles": removed_files,
        "trimmedLogs": trimmed_logs,
    }


def main() -> int:
    dry = "--dry-run" in sys.argv[1:]
    res = clean_safe_temps(Path(__file__).resolve().parent, dry_run=dry)
    total = res["removedDirs"] + res["removedFiles"] + res["trimmedLogs"]
    mode = "dry-run" if dry else "limpeza segura"
    print(f"[ok] {mode}: {total} itens ({res['removedDirs']} caches, {res['removedFiles']} temps, {res['trimmedLogs']} logs)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
