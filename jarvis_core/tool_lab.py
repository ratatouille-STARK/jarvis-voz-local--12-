"""Laboratório de Autodesenvolvimento: ferramentas isoladas, versionadas, testadas e com aprovação humana."""

from __future__ import annotations

import ast
import json
import re
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from .sandbox import run_isolated_python

_FORBIDDEN_PATTERNS = (
    re.compile(r"\b(os\.remove|os\.unlink|shutil\.rmtree|winreg|ctypes\.windll)\b"),
    re.compile(r"\b(check_guardrails|handle_blocked_action|GUARDRAIL|PERMISSIONS_MANAGER)\b"),
    re.compile(r"\b(socket\.connect|urllib\.request|requests\.)\b"),
)


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _safe_tool_name(raw: str) -> str:
    clean = re.sub(r"[^a-zA-Z0-9_]+", "_", str(raw or "").strip().lower()).strip("_")
    return clean[:48] or "nova_ferramenta"


def static_safety_check(code: str) -> tuple[bool, list[str]]:
    issues: list[str] = []
    try:
        ast.parse(code)
    except SyntaxError as exc:
        return False, [f"Erro de sintaxe na linha {exc.lineno}: {exc.msg}"]
    for pat in _FORBIDDEN_PATTERNS:
        m = pat.search(code)
        if m:
            issues.append(f"Uso restrito detectado: {m.group(0)}")
    return len(issues) == 0, issues


class ToolLabManager:
    """Gerencia ciclo de vida: rascunho -> testada no sandbox -> aguardando aprovação -> aprovada/rejeitada/revertida."""

    def __init__(self, base_dir: Path) -> None:
        self.base_dir = Path(base_dir)
        self.staging_dir = self.base_dir / "staging"
        self.approved_dir = self.base_dir / "approved"
        self.registry_file = self.base_dir / "registry.json"
        self._lock = threading.RLock()
        self.staging_dir.mkdir(parents=True, exist_ok=True)
        self.approved_dir.mkdir(parents=True, exist_ok=True)
        self._registry: dict[str, Any] = self._load()

    def _load(self) -> dict[str, Any]:
        if self.registry_file.is_file():
            try:
                data = json.loads(self.registry_file.read_text(encoding="utf-8"))
                if isinstance(data, dict) and isinstance(data.get("tools"), list):
                    return data
            except Exception:
                pass
        return {"tools": []}

    def _save(self) -> None:
        tmp = self.registry_file.with_suffix(".tmp")
        tmp.write_text(json.dumps(self._registry, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(self.registry_file)

    def _next_version(self, safe_name: str) -> int:
        versions = [int(t.get("version") or 0) for t in self._registry["tools"] if t.get("name") == safe_name]
        return (max(versions) if versions else 0) + 1

    def propose_tool(
        self,
        name: str,
        description: str,
        code: str,
        test_code: str = "",
        author: str = "jarvis",
    ) -> dict[str, Any]:
        safe_name = _safe_tool_name(name)
        desc = str(description or "").strip()[:300]
        src = str(code or "").strip()
        if not src:
            return {"ok": False, "error": "Código da ferramenta vazio."}

        safe_ok, issues = static_safety_check(src)
        if not safe_ok:
            return {"ok": False, "error": "Ferramenta bloqueada na análise de segurança.", "issues": issues}

        with self._lock:
            ver = self._next_version(safe_name)
            tool_id = f"tool_{uuid.uuid4().hex[:8]}"
            stage_path = self.staging_dir / f"{safe_name}_v{ver}.py"
            stage_path.write_text(src, encoding="utf-8")
            entry: dict[str, Any] = {
                "id": tool_id,
                "name": safe_name,
                "version": ver,
                "description": desc or f"Ferramenta {safe_name} v{ver}",
                "author": author[:40],
                "status": "draft",
                "stagingPath": str(stage_path),
                "approvedPath": "",
                "testCode": str(test_code or "").strip()[:4000],
                "lastTest": None,
                "createdAt": _utc_now(),
                "updatedAt": _utc_now(),
            }
            self._registry["tools"].append(entry)
            self._save()
        return {"ok": True, "tool": entry}

    def test_tool_in_sandbox(self, tool_id: str, timeout_s: int = 10) -> dict[str, Any]:
        with self._lock:
            entry = self._find(tool_id)
            if not entry:
                return {"ok": False, "error": "Ferramenta não encontrada."}
            stage_path = Path(entry["stagingPath"])
            if not stage_path.is_file():
                return {"ok": False, "error": "Arquivo da ferramenta ausente no staging."}
            code = stage_path.read_text(encoding="utf-8")
            test_code = str(entry.get("testCode") or "").strip()

        combined = code
        if test_code:
            combined = code + "\n\n# --- Testes isolados ---\n" + test_code + "\nprint('TOOL_LAB_TESTS_OK')\n"
        else:
            combined = code + "\nprint('TOOL_LAB_IMPORT_OK')\n"

        res = run_isolated_python(
            combined,
            filename=f"{entry['name']}_v{entry['version']}_test.py",
            timeout_s=timeout_s,
            sandbox_root=self.base_dir / "runs",
        )
        with self._lock:
            entry = self._find(tool_id)
            if entry:
                entry["lastTest"] = {
                    "ok": bool(res.get("ok")),
                    "backend": res.get("backend"),
                    "stdout": str(res.get("stdout") or "")[:600],
                    "stderr": str(res.get("stderr") or "")[:600],
                    "ranAt": _utc_now(),
                }
                entry["status"] = "awaiting_approval" if res.get("ok") else "test_failed"
                entry["updatedAt"] = _utc_now()
                self._save()
        return {"ok": bool(res.get("ok")), "test": entry.get("lastTest") if entry else None, "tool": entry}

    def approve_tool(self, tool_id: str) -> dict[str, Any]:
        """Aprova manualmente a integração (somente após teste bem-sucedido no sandbox)."""
        with self._lock:
            entry = self._find(tool_id)
            if not entry:
                return {"ok": False, "error": "Ferramenta não encontrada."}
            if entry.get("status") != "awaiting_approval":
                return {
                    "ok": False,
                    "error": "Execute e aprove os testes em sandbox antes de integrar esta ferramenta.",
                }
            stage_path = Path(entry["stagingPath"])
            if not stage_path.is_file():
                return {"ok": False, "error": "Arquivo de staging ausente."}
            target = self.approved_dir / f"{entry['name']}.py"
            target.write_text(stage_path.read_text(encoding="utf-8"), encoding="utf-8")
            entry["approvedPath"] = str(target)
            entry["status"] = "approved"
            entry["updatedAt"] = _utc_now()
            self._save()
            return {"ok": True, "tool": dict(entry)}

    def reject_tool(self, tool_id: str, reason: str = "") -> dict[str, Any]:
        with self._lock:
            entry = self._find(tool_id)
            if not entry:
                return {"ok": False, "error": "Ferramenta não encontrada."}
            entry["status"] = "rejected"
            entry["rejectReason"] = str(reason or "Descartada pelo usuário.")[:240]
            entry["updatedAt"] = _utc_now()
            self._save()
            return {"ok": True, "tool": dict(entry)}

    def revert_tool(self, tool_id: str) -> dict[str, Any]:
        with self._lock:
            entry = self._find(tool_id)
            if not entry:
                return {"ok": False, "error": "Ferramenta não encontrada."}
            ap = entry.get("approvedPath")
            if ap and Path(ap).is_file():
                try:
                    Path(ap).unlink()
                except Exception:
                    pass
            entry["approvedPath"] = ""
            entry["status"] = "reverted"
            entry["updatedAt"] = _utc_now()
            self._save()
            return {"ok": True, "tool": dict(entry)}

    def list_tools(self) -> list[dict[str, Any]]:
        with self._lock:
            return [dict(t) for t in reversed(self._registry.get("tools", []))]

    def _find(self, tool_id: str) -> Optional[dict[str, Any]]:
        for t in self._registry.get("tools", []):
            if t.get("id") == tool_id:
                return t
        return None
