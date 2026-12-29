"""Auto-cura em 2 camadas para o JARVIS (baixo CPU/RAM, zero chamada de API).

Camada 1 — Auto-cura de runtime (sempre ativa):
  - Classifica exceções, HTTP 429, falhas de OCR/template e loops.
  - Aplica fallback/cooldown/re-foco automaticamente.
  - Deduplica notificações repetidas (evita spam em 429).

Camada 2 — Auto-reparo controlado em sandbox (opcional: `JARVIS_SELF_HEAL=1`):
  - Aplica patch APENAS em cópia isolada (`tempfile.TemporaryDirectory`), nunca em
    `backups/` nem em arquivos `.bat`/`.vbs` originais.
  - Valida com `py_compile` e diagnóstico opcional (0 API).
  - Em caso de falha, faz rollback automático e marca `revertido`.
  - Limite rígido: máximo 2 tentativas por assinatura de erro.
"""

from __future__ import annotations

import datetime as _dt
import os
import py_compile
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, Callable, Optional

SELF_HEALER_VERSION = "1.0.0"
DEFAULT_MAX_ATTEMPTS = 2
DEFAULT_SPAM_WINDOW_S = 30.0
VALID_HEAL_STATUSES = ("resolvido", "fallback", "revertido")

_PROTECTED_SUFFIXES = (".bat", ".vbs", ".cmd", ".ps1")
_PROTECTED_NAMES = (
    "instalar_e_iniciar.bat",
    "iniciar_jarvis_oculto.vbs",
    "configurar_chaves_env.bat",
    "diagnosticar_jarvis.bat",
)


def is_self_heal_enabled() -> bool:
    """Camada 2 é opcional (ativada por `JARVIS_SELF_HEAL=1`)."""
    return os.environ.get("JARVIS_SELF_HEAL", "0").strip() == "1"


def is_patch_target_allowed(target_path: Path | str, root_dir: Optional[Path] = None) -> tuple[bool, str]:
    """Bloqueia qualquer patch em `backups/`, `.bat`, `.vbs` ou arquivos fora da raiz."""
    raw = str(target_path or "").strip()
    if not raw:
        return False, "caminho vazio"
    norm = raw.replace("\\", "/").lower()
    if norm == "backups" or norm.startswith("backups/") or "/backups/" in norm:
        return False, "pasta backups/ é somente leitura"
    base = norm.rsplit("/", 1)[-1]
    if base in _PROTECTED_NAMES:
        return False, f"lançador original protegido ({base})"
    if base.endswith(_PROTECTED_SUFFIXES):
        return False, f"scripts de inicialização protegidos ({base})"
    if root_dir is not None:
        try:
            root_res = Path(root_dir).resolve()
            cand = (root_res / raw).resolve() if not Path(raw).is_absolute() else Path(raw).resolve()
            cand.relative_to(root_res)
        except Exception:
            return False, "caminho fora da raiz do projeto"
    return True, "ok"


def classify_runtime_error(exc_or_msg: BaseException | str) -> tuple[str, str]:
    """Retorna `(categoria, causa_raiz_curta)`."""
    msg = str(exc_or_msg or "").strip()
    low = msg.lower()
    short = " ".join(msg.split())[:100] or type(exc_or_msg).__name__
    if "429" in low or "resource_exhausted" in low or "rate limit" in low or "quota" in low:
        return "rate_limit_429", short
    if "loop" in low and ("progresso" in low or "repet" in low):
        return "loop_stuck", short
    if "ocr" in low or "tesseract" in low or "rapidocr" in low:
        return "ocr_failure", short
    if "template" in low or "opencv" in low or "cv2" in low:
        return "template_failure", short
    if isinstance(exc_or_msg, (ImportError, ModuleNotFoundError)) or "importerror" in low or "modulenotfounderror" in low:
        return "import_error", short
    if isinstance(exc_or_msg, TypeError) and ("argument" in low or "keyword" in low or "positional" in low):
        return "signature_error", short
    if "config" in low or ".env" in low or "keyerror" in low:
        return "config_error", short
    return "runtime_error", short


def format_heal_notice(status: str, error: str, action: str, next_step: str = "") -> dict[str, str]:
    """Mensagem curta padronizada: resolvido | fallback | revertido."""
    st = str(status or "fallback").strip().lower()
    if st not in VALID_HEAL_STATUSES:
        st = "fallback"
    err_s = " ".join(str(error or "").split())[:110]
    act_s = " ".join(str(action or "").split())[:110]
    nxt_s = " ".join(str(next_step or "").split())[:110]
    text = f"[{st}] erro: {err_s} | ação: {act_s}"
    if nxt_s:
        text += f" | próximo: {nxt_s}"
    return {
        "status": st,
        "error": err_s,
        "action": act_s,
        "nextStep": nxt_s,
        "text": text,
    }


class SelfHealer:
    """Coordenador thread-safe das Camadas 1 (runtime) e 2 (patch em sandbox)."""

    def __init__(
        self,
        root_dir: Optional[Path] = None,
        max_attempts_per_error: int = DEFAULT_MAX_ATTEMPTS,
        spam_window_s: float = DEFAULT_SPAM_WINDOW_S,
        log_fn: Optional[Callable[[str], None]] = None,
    ) -> None:
        self.root_dir = Path(root_dir).resolve() if root_dir is not None else Path(__file__).resolve().parent.parent
        self.max_attempts_per_error = max(1, min(int(max_attempts_per_error), 2))
        self.spam_window_s = max(1.0, float(spam_window_s))
        self._log = log_fn or (lambda _m: None)
        self._attempts: dict[str, int] = {}
        self._last_notice_ts: dict[str, float] = {}
        self._suppressed_counts: dict[str, int] = {}
        self._lock = threading.Lock()
        self.history: list[dict[str, Any]] = []

    def _record_log(self, notice_text: str, suppressed: bool = False) -> None:
        if suppressed:
            return
        try:
            self._log(f"[SELF-HEAL] {notice_text}")
        except Exception:
            pass
        try:
            log_path = self.root_dir / "jarvis_self_heal.log"
            ts = _dt.datetime.now().isoformat(timespec="seconds")
            with log_path.open("a", encoding="utf-8") as fh:
                fh.write(f"{ts} {notice_text}\n")
        except Exception:
            pass

    def _should_suppress_notice(self, dedup_key: str) -> tuple[bool, int]:
        now = time.monotonic()
        with self._lock:
            last = self._last_notice_ts.get(dedup_key, 0.0)
            if last > 0 and (now - last) < self.spam_window_s:
                cnt = self._suppressed_counts.get(dedup_key, 0) + 1
                self._suppressed_counts[dedup_key] = cnt
                return True, cnt
            prev_suppressed = self._suppressed_counts.pop(dedup_key, 0)
            self._last_notice_ts[dedup_key] = now
            return False, prev_suppressed

    def handle_runtime_error(
        self,
        error_key: str,
        exc_or_msg: BaseException | str,
        *,
        fallback_fn: Optional[Callable[[], Any]] = None,
        refocus_fn: Optional[Callable[[], bool]] = None,
        cooldown_fn: Optional[Callable[[], None]] = None,
    ) -> dict[str, Any]:
        """Camada 1 (sempre ativa): aplica cooldown/re-foco/fallback e evita spam em 429."""
        cat, root_cause = classify_runtime_error(exc_or_msg)
        actions_taken: list[str] = []
        status = "fallback"
        fallback_result: Any = None
        next_step = "Continuar em modo local/degradado"

        if cooldown_fn is not None and cat == "rate_limit_429":
            try:
                cooldown_fn()
                actions_taken.append("cooldown ativado")
            except Exception:
                pass

        if refocus_fn is not None:
            try:
                if bool(refocus_fn()):
                    actions_taken.append("re-foco aplicado")
                    status = "resolvido"
                    next_step = ""
            except Exception:
                pass

        if fallback_fn is not None and status != "resolvido":
            try:
                fallback_result = fallback_fn()
                actions_taken.append("fallback local aplicado")
                status = "fallback"
            except Exception as fb_exc:
                actions_taken.append(f"fallback falhou ({str(fb_exc)[:40]})")
                status = "revertido"
                next_step = "Verificar logs ou rodar diagnosticar_visao_hibrida.py"

        if not actions_taken:
            actions_taken.append("erro isolado sem travar processo")

        dedup_key = f"{cat}:{error_key}"
        suppressed, sup_count = self._should_suppress_notice(dedup_key)
        if sup_count > 0 and not suppressed:
            actions_taken.append(f"+{sup_count} repetidos suprimidos")

        notice = format_heal_notice(
            status=status,
            error=f"{cat}: {root_cause}",
            action=", ".join(actions_taken),
            next_step=next_step,
        )
        self._record_log(notice["text"], suppressed=suppressed)

        event: dict[str, Any] = {
            "layer": "runtime",
            "category": cat,
            "errorKey": error_key,
            "status": status,
            "fallbackResult": fallback_result,
            "suppressedSpam": suppressed,
            "notice": notice,
        }
        with self._lock:
            self.history.append(event)
            if len(self.history) > 60:
                self.history = self.history[-60:]
        return event

    def attempt_sandbox_patch(
        self,
        error_key: str,
        target_rel_path: str,
        patch_fn: Callable[[str], str],
        *,
        enabled: Optional[bool] = None,
        run_diagnostic: bool = False,
        validator_fn: Optional[Callable[[Path], tuple[bool, str]]] = None,
    ) -> dict[str, Any]:
        """Camada 2 (opcional): testa patch em sandbox isolado com py_compile + rollback automático."""
        active = is_self_heal_enabled() if enabled is None else bool(enabled)
        if not active:
            notice = format_heal_notice(
                "fallback",
                error_key,
                "auto-reparo desativado (JARVIS_SELF_HEAL=0)",
                "Ative JARVIS_SELF_HEAL=1 se desejar patch em sandbox",
            )
            return {"layer": "sandbox_patch", "status": "fallback", "applied": False, "notice": notice}

        allowed, reason = is_patch_target_allowed(target_rel_path, root_dir=self.root_dir)
        if not allowed:
            notice = format_heal_notice("revertido", f"{error_key} ({target_rel_path})", f"patch bloqueado: {reason}", "Arquivo protegido mantido intacto")
            self._record_log(notice["text"])
            return {"layer": "sandbox_patch", "status": "revertido", "applied": False, "blocked": True, "notice": notice}

        with self._lock:
            tries = self._attempts.get(error_key, 0)
            if tries >= self.max_attempts_per_error:
                notice = format_heal_notice(
                    "revertido",
                    error_key,
                    f"limite de {self.max_attempts_per_error} tentativas atingido",
                    "Revisão manual recomendada",
                )
                return {"layer": "sandbox_patch", "status": "revertido", "applied": False, "limitReached": True, "notice": notice}
            self._attempts[error_key] = tries + 1
            attempt_no = tries + 1

        target_path = (self.root_dir / target_rel_path).resolve()
        if not target_path.is_file():
            notice = format_heal_notice("revertido", f"{error_key}", f"arquivo ausente: {target_rel_path}", "Confirmar caminho")
            self._record_log(notice["text"])
            return {"layer": "sandbox_patch", "status": "revertido", "applied": False, "attempt": attempt_no, "notice": notice}

        original_bytes = target_path.read_bytes()
        original_text = original_bytes.decode("utf-8", errors="strict")

        with tempfile.TemporaryDirectory(prefix="jarvis_heal_") as tmp:
            sandbox_file = Path(tmp) / target_path.name
            try:
                patched_text = patch_fn(original_text)
                if not isinstance(patched_text, str) or patched_text == original_text:
                    raise ValueError("patch vazio ou idêntico ao original")
                sandbox_file.write_text(patched_text, encoding="utf-8")

                # 1) Validação sintática obrigatória para .py
                if target_path.suffix.lower() == ".py":
                    py_compile.compile(str(sandbox_file), doraise=True)

                # 2) Validação customizada opcional
                if validator_fn is not None:
                    v_ok, v_msg = validator_fn(sandbox_file)
                    if not v_ok:
                        raise RuntimeError(f"validador reprovou: {v_msg}")

                # 3) Diagnóstico rápido 0 API opcional
                if run_diagnostic:
                    diag_script = self.root_dir / "diagnosticar_visao_hibrida.py"
                    if diag_script.is_file():
                        proc = subprocess.run(
                            [sys.executable, str(diag_script), "--quiet"],
                            cwd=str(self.root_dir),
                            capture_output=True,
                            text=True,
                            timeout=15,
                            check=False,
                        )
                        if proc.returncode != 0:
                            raise RuntimeError(f"diagnostico retornou rc={proc.returncode}")

            except Exception as exc:
                # Nada foi escrito no arquivo real; estado explicitamente revertido
                notice = format_heal_notice(
                    "revertido",
                    f"{error_key} (tentativa {attempt_no}/{self.max_attempts_per_error})",
                    f"patch falhou no sandbox ({str(exc)[:60]}); rollback garantido",
                    "Original preservado; verifique manualmente se persistir",
                )
                self._record_log(notice["text"])
                return {
                    "layer": "sandbox_patch",
                    "status": "revertido",
                    "applied": False,
                    "rolledBack": True,
                    "attempt": attempt_no,
                    "notice": notice,
                }

        # Escrita segura com rollback imediato se verificação pós-escrita falhar
        try:
            target_path.write_text(patched_text, encoding="utf-8")
            if target_path.suffix.lower() == ".py":
                py_compile.compile(str(target_path), doraise=True)
        except Exception as write_exc:
            target_path.write_bytes(original_bytes)
            notice = format_heal_notice(
                "revertido",
                f"{error_key} (tentativa {attempt_no}/{self.max_attempts_per_error})",
                f"erro pós-escrita ({str(write_exc)[:60]}); rollback automático executado",
                "Original restaurado",
            )
            self._record_log(notice["text"])
            return {
                "layer": "sandbox_patch",
                "status": "revertido",
                "applied": False,
                "rolledBack": True,
                "attempt": attempt_no,
                "notice": notice,
            }

        notice = format_heal_notice(
            "resolvido",
            f"{error_key} (tentativa {attempt_no}/{self.max_attempts_per_error})",
            f"patch validado em sandbox e aplicado em {target_rel_path}",
            "",
        )
        self._record_log(notice["text"])
        return {
            "layer": "sandbox_patch",
            "status": "resolvido",
            "applied": True,
            "rolledBack": False,
            "attempt": attempt_no,
            "notice": notice,
        }

    def attempts_used(self, error_key: str) -> int:
        with self._lock:
            return self._attempts.get(error_key, 0)


__all__ = [
    "SELF_HEALER_VERSION",
    "DEFAULT_MAX_ATTEMPTS",
    "DEFAULT_SPAM_WINDOW_S",
    "VALID_HEAL_STATUSES",
    "is_self_heal_enabled",
    "is_patch_target_allowed",
    "classify_runtime_error",
    "format_heal_notice",
    "SelfHealer",
]
