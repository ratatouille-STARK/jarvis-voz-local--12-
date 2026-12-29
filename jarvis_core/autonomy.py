"""Motor de autonomia: decomposição em subtarefas, checkpoints e retomada segura."""

from __future__ import annotations

import re
import uuid
from typing import Any, Callable, Optional

from .memory import JarvisMemoryDB

_SPLIT_RE = re.compile(
    r"\s*(?:;|\be\s+depois\b|\bdepois\b|\bem\s+seguida\b|\blogo\s+ap[oó]s\b|\be\s+ent[aã]o\b|\bent[aã]o\b|\be\s+(?:tamb[eé]m|coloca|abre|fecha|pesquisa|busca|verifica|salva))\s*",
    flags=re.IGNORECASE,
)


def decompose_goal(goal: str) -> list[dict[str, Any]]:
    """Divide um objetivo complexo em subtarefas sequenciais claras."""
    raw = str(goal or "").strip()
    if not raw:
        return []
    parts = [p.strip(" .,;:") for p in _SPLIT_RE.split(raw) if p and p.strip(" .,;:")]
    if len(parts) <= 1:
        parts = [raw]
    steps: list[dict[str, Any]] = []
    for idx, part in enumerate(parts[:12], start=1):
        steps.append({
            "index": idx,
            "title": part[:160],
            "status": "pending",
            "result": "",
            "attempts": 0,
        })
    return steps


class AutonomousTaskManager:
    """Persiste planos em subtarefas e permite pausar/retomar após falhas ou reinício."""

    def __init__(self, memory: JarvisMemoryDB) -> None:
        self.memory = memory

    def create_task(self, goal: str, custom_steps: Optional[list[str]] = None) -> dict[str, Any]:
        task_id = f"task_{uuid.uuid4().hex[:10]}"
        if custom_steps:
            steps = [
                {"index": i + 1, "title": str(s).strip()[:160], "status": "pending", "result": "", "attempts": 0}
                for i, s in enumerate(custom_steps[:12])
                if str(s).strip()
            ]
        else:
            steps = decompose_goal(goal)
        return self.memory.save_checkpoint(
            task_id=task_id,
            goal=goal,
            steps=steps,
            current_step=0,
            status="pending",
            last_note=f"Plano criado com {len(steps)} subtarefa(s).",
        )

    def pause_task(self, task_id: str, note: str = "Pausada pelo usuário.") -> Optional[dict[str, Any]]:
        cp = self.memory.get_checkpoint(task_id)
        if not cp:
            return None
        return self.memory.save_checkpoint(
            task_id=task_id,
            goal=cp["goal"],
            steps=cp["steps"],
            current_step=cp["currentStep"],
            status="paused",
            last_note=note,
        )

    def run_or_resume(
        self,
        task_id: str,
        executor: Callable[[str, dict[str, Any]], tuple[bool, str]],
        should_cancel: Optional[Callable[[], bool]] = None,
    ) -> dict[str, Any]:
        cp = self.memory.get_checkpoint(task_id)
        if not cp:
            return {"ok": False, "error": "Tarefa não encontrada."}
        steps = list(cp["steps"])
        start_idx = max(0, int(cp["currentStep"]))

        for idx in range(start_idx, len(steps)):
            if should_cancel and should_cancel():
                return self.memory.save_checkpoint(
                    task_id=task_id,
                    goal=cp["goal"],
                    steps=steps,
                    current_step=idx,
                    status="paused",
                    last_note=f"Interrompida antes da etapa {idx + 1}.",
                )
            st = steps[idx]
            if st.get("status") == "done":
                continue
            st["status"] = "running"
            st["attempts"] = int(st.get("attempts") or 0) + 1
            self.memory.save_checkpoint(
                task_id=task_id,
                goal=cp["goal"],
                steps=steps,
                current_step=idx,
                status="running",
                last_note=f"Executando etapa {idx + 1}/{len(steps)}: {st['title']}",
            )
            ok, msg = executor(st["title"], st)
            st["result"] = str(msg or "")[:300]
            st["status"] = "done" if ok else "failed"
            self.memory.record_experience(
                context=st["title"],
                action="autonomous_step",
                outcome=st["result"],
                ok=ok,
                lesson="" if ok else f"Falha na etapa '{st['title']}': {st['result']}",
            )
            if not ok:
                res_cp = self.memory.save_checkpoint(
                    task_id=task_id,
                    goal=cp["goal"],
                    steps=steps,
                    current_step=idx,
                    status="paused",
                    last_note=f"Falha na etapa {idx + 1}: {st['result']}. Pronta para retomada.",
                )
                return {"ok": False, "task": res_cp}

        done_cp = self.memory.save_checkpoint(
            task_id=task_id,
            goal=cp["goal"],
            steps=steps,
            current_step=len(steps),
            status="completed",
            last_note=f"Todas as {len(steps)} subtarefas concluídas.",
        )
        return {"ok": True, "task": done_cp}

    def list_tasks(self, limit: int = 20) -> list[dict[str, Any]]:
        return self.memory.list_checkpoints(limit=limit)
