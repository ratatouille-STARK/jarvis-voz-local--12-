"""Memória persistente inteligente em SQLite FTS5 com deduplicação, aprendizado e checkpoints."""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import threading
import time
import unicodedata
from collections import OrderedDict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

VALID_KINDS = ("conversa", "preferencia", "experiencia", "tarefa", "ferramenta")


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _norm_text(text: str) -> str:
    raw = unicodedata.normalize("NFKD", str(text or ""))
    raw = "".join(ch for ch in raw if not unicodedata.combining(ch))
    raw = raw.lower()
    raw = re.sub(r"\s+", " ", raw).strip()
    return raw


def _tokens(text: str) -> set[str]:
    return {t for t in re.findall(r"[a-z0-9]{2,}", _norm_text(text)) if len(t) >= 2}


def _content_hash(kind: str, content: str) -> str:
    payload = f"{kind}|{_norm_text(content)}"
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _jaccard(a: set[str], b: set[str]) -> float:
    if not a or not b:
        return 0.0
    inter = len(a & b)
    if inter == 0:
        return 0.0
    return inter / float(len(a | b))


class ScreenHashCache:
    """Cache LRU compacto por hash de tela/prompt para evitar chamadas redundantes de visão."""

    def __init__(self, max_items: int = 48, ttl_s: float = 20.0) -> None:
        self.max_items = max(8, int(max_items))
        self.ttl_s = max(1.0, float(ttl_s))
        self._lock = threading.Lock()
        self._store: "OrderedDict[str, tuple[float, Any]]" = OrderedDict()
        self.hits = 0
        self.misses = 0

    @staticmethod
    def make_key(image_bytes: bytes, context: str = "") -> str:
        h = hashlib.blake2b(digest_size=16)
        h.update(image_bytes[:262144])
        h.update(b"|")
        h.update(_norm_text(context).encode("utf-8"))
        return h.hexdigest()

    def get(self, key: str) -> Optional[Any]:
        now = time.monotonic()
        with self._lock:
            entry = self._store.get(key)
            if entry is None:
                self.misses += 1
                return None
            ts, val = entry
            if (now - ts) > self.ttl_s:
                del self._store[key]
                self.misses += 1
                return None
            self._store.move_to_end(key)
            self.hits += 1
            return val

    def put(self, key: str, value: Any) -> None:
        with self._lock:
            self._store[key] = (time.monotonic(), value)
            self._store.move_to_end(key)
            while len(self._store) > self.max_items:
                self._store.popitem(last=False)

    def stats(self) -> dict[str, Any]:
        with self._lock:
            return {
                "size": len(self._store),
                "maxItems": self.max_items,
                "hits": self.hits,
                "misses": self.misses,
            }


class JarvisMemoryDB:
    """Banco local leve SQLite + índice textual FTS5 com fallback LIKE automático."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self.fts_enabled = False
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=10.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        return conn

    def _init_schema(self) -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS memories (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    kind TEXT NOT NULL DEFAULT 'conversa',
                    content TEXT NOT NULL,
                    content_norm TEXT NOT NULL,
                    content_hash TEXT NOT NULL UNIQUE,
                    tags TEXT NOT NULL DEFAULT '',
                    source TEXT NOT NULL DEFAULT 'jarvis',
                    weight REAL NOT NULL DEFAULT 1.0,
                    pinned INTEGER NOT NULL DEFAULT 0,
                    hit_count INTEGER NOT NULL DEFAULT 1,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
                """
            )
            conn.execute("CREATE INDEX IF NOT EXISTS idx_memories_kind ON memories(kind)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_memories_updated ON memories(updated_at DESC)")

            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS experiences (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    context_norm TEXT NOT NULL,
                    action TEXT NOT NULL,
                    outcome TEXT NOT NULL,
                    ok INTEGER NOT NULL DEFAULT 1,
                    lesson TEXT NOT NULL DEFAULT '',
                    hits INTEGER NOT NULL DEFAULT 1,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
                """
            )
            conn.execute("CREATE INDEX IF NOT EXISTS idx_exp_context ON experiences(context_norm)")

            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS task_checkpoints (
                    task_id TEXT PRIMARY KEY,
                    goal TEXT NOT NULL,
                    steps_json TEXT NOT NULL,
                    current_step INTEGER NOT NULL DEFAULT 0,
                    status TEXT NOT NULL DEFAULT 'paused',
                    last_note TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
                """
            )

            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS migrations (
                    name TEXT PRIMARY KEY,
                    imported_count INTEGER NOT NULL DEFAULT 0,
                    ran_at TEXT NOT NULL
                )
                """
            )

            try:
                conn.execute(
                    """
                    CREATE VIRTUAL TABLE IF NOT EXISTS memories_fts USING fts5(
                        content, tags, kind,
                        content='memories',
                        content_rowid='id'
                    )
                    """
                )
                conn.execute(
                    """
                    CREATE TRIGGER IF NOT EXISTS memories_ai AFTER INSERT ON memories BEGIN
                        INSERT INTO memories_fts(rowid, content, tags, kind)
                        VALUES (new.id, new.content, new.tags, new.kind);
                    END
                    """
                )
                conn.execute(
                    """
                    CREATE TRIGGER IF NOT EXISTS memories_ad AFTER DELETE ON memories BEGIN
                        INSERT INTO memories_fts(memories_fts, rowid, content, tags, kind)
                        VALUES('delete', old.id, old.content, old.tags, old.kind);
                    END
                    """
                )
                conn.execute(
                    """
                    CREATE TRIGGER IF NOT EXISTS memories_au AFTER UPDATE ON memories BEGIN
                        INSERT INTO memories_fts(memories_fts, rowid, content, tags, kind)
                        VALUES('delete', old.id, old.content, old.tags, old.kind);
                        INSERT INTO memories_fts(rowid, content, tags, kind)
                        VALUES (new.id, new.content, new.tags, new.kind);
                    END
                    """
                )
                self.fts_enabled = True
            except sqlite3.OperationalError:
                self.fts_enabled = False
            conn.commit()

    def add_memory(
        self,
        content: str,
        kind: str = "conversa",
        tags: Optional[list[str]] = None,
        source: str = "jarvis",
        weight: float = 1.0,
        pinned: bool = False,
        dedup_threshold: float = 0.88,
    ) -> dict[str, Any]:
        clean = str(content or "").strip()
        if not clean:
            return {"ok": False, "error": "Conteúdo vazio."}
        k = kind if kind in VALID_KINDS else "conversa"
        norm = _norm_text(clean)
        chash = _content_hash(k, clean)
        tags_str = ", ".join(sorted({t.strip() for t in (tags or []) if str(t).strip()}))
        now = _utc_now()

        with self._lock, self._connect() as conn:
            # 1) Deduplicação exata por hash
            row = conn.execute("SELECT id, hit_count, tags FROM memories WHERE content_hash = ?", (chash,)).fetchone()
            if row:
                merged_tags = ", ".join(sorted({t.strip() for t in (str(row["tags"]) + "," + tags_str).split(",") if t.strip()}))
                conn.execute(
                    "UPDATE memories SET hit_count = hit_count + 1, updated_at = ?, tags = ?, weight = MAX(weight, ?) WHERE id = ?",
                    (now, merged_tags, float(weight), int(row["id"])),
                )
                conn.commit()
                return {"ok": True, "id": int(row["id"]), "deduplicated": True, "reason": "exact_hash"}

            # 2) Prevenção de quase-duplicata recente do mesmo tipo
            if dedup_threshold < 1.0 and len(norm) >= 18:
                cand_tokens = _tokens(clean)
                recent = conn.execute(
                    "SELECT id, content_norm FROM memories WHERE kind = ? ORDER BY updated_at DESC LIMIT 80",
                    (k,),
                ).fetchall()
                for r in recent:
                    if _jaccard(cand_tokens, _tokens(str(r["content_norm"]))) >= dedup_threshold:
                        conn.execute(
                            "UPDATE memories SET hit_count = hit_count + 1, updated_at = ?, weight = MAX(weight, ?) WHERE id = ?",
                            (now, float(weight), int(r["id"])),
                        )
                        conn.commit()
                        return {"ok": True, "id": int(r["id"]), "deduplicated": True, "reason": "near_duplicate"}

            cur = conn.execute(
                """
                INSERT INTO memories(kind, content, content_norm, content_hash, tags, source, weight, pinned, hit_count, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?)
                """,
                (k, clean[:4000], norm[:4000], chash, tags_str, source[:80], float(weight), 1 if pinned else 0, now, now),
            )
            conn.commit()
            return {"ok": True, "id": int(cur.lastrowid), "deduplicated": False}

    def search(self, query: str = "", kind: str = "", limit: int = 25) -> list[dict[str, Any]]:
        lim = max(1, min(100, int(limit)))
        q = str(query or "").strip()
        k = kind if kind in VALID_KINDS else ""

        with self._lock, self._connect() as conn:
            if not q:
                if k:
                    rows = conn.execute(
                        "SELECT * FROM memories WHERE kind = ? ORDER BY pinned DESC, updated_at DESC LIMIT ?",
                        (k, lim),
                    ).fetchall()
                else:
                    rows = conn.execute(
                        "SELECT * FROM memories ORDER BY pinned DESC, updated_at DESC LIMIT ?",
                        (lim,),
                    ).fetchall()
                return [self._row_to_dict(r) for r in rows]

            if self.fts_enabled:
                safe_terms = [re.sub(r"[^a-zA-Z0-9_]", "", t) for t in _norm_text(q).split()]
                safe_terms = [t for t in safe_terms if len(t) >= 2]
                if safe_terms:
                    fts_q = " OR ".join(f"{t}*" for t in safe_terms[:8])
                    try:
                        if k:
                            rows = conn.execute(
                                """
                                SELECT m.*, bm25(memories_fts) AS rank
                                FROM memories_fts f
                                JOIN memories m ON m.id = f.rowid
                                WHERE memories_fts MATCH ? AND m.kind = ?
                                ORDER BY m.pinned DESC, rank ASC, m.hit_count DESC
                                LIMIT ?
                                """,
                                (fts_q, k, lim),
                            ).fetchall()
                        else:
                            rows = conn.execute(
                                """
                                SELECT m.*, bm25(memories_fts) AS rank
                                FROM memories_fts f
                                JOIN memories m ON m.id = f.rowid
                                WHERE memories_fts MATCH ?
                                ORDER BY m.pinned DESC, rank ASC, m.hit_count DESC
                                LIMIT ?
                                """,
                                (fts_q, lim),
                            ).fetchall()
                        if rows:
                            return [self._row_to_dict(r) for r in rows]
                    except sqlite3.OperationalError:
                        pass

            like_q = f"%{_norm_text(q)}%"
            if k:
                rows = conn.execute(
                    "SELECT * FROM memories WHERE kind = ? AND (content_norm LIKE ? OR tags LIKE ?) ORDER BY pinned DESC, hit_count DESC, updated_at DESC LIMIT ?",
                    (k, like_q, like_q, lim),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM memories WHERE (content_norm LIKE ? OR tags LIKE ?) ORDER BY pinned DESC, hit_count DESC, updated_at DESC LIMIT ?",
                    (like_q, like_q, lim),
                ).fetchall()
            return [self._row_to_dict(r) for r in rows]

    def set_pinned(self, mem_id: int, pinned: bool) -> bool:
        with self._lock, self._connect() as conn:
            cur = conn.execute(
                "UPDATE memories SET pinned = ?, updated_at = ? WHERE id = ?",
                (1 if pinned else 0, _utc_now(), int(mem_id)),
            )
            conn.commit()
            return cur.rowcount > 0

    def delete_memory(self, mem_id: int) -> bool:
        with self._lock, self._connect() as conn:
            cur = conn.execute("DELETE FROM memories WHERE id = ?", (int(mem_id),))
            conn.commit()
            return cur.rowcount > 0

    def record_experience(self, context: str, action: str, outcome: str, ok: bool, lesson: str = "") -> int:
        ctx_n = _norm_text(context)[:300]
        act = str(action or "").strip()[:200]
        out = str(outcome or "").strip()[:500]
        les = str(lesson or "").strip()[:500]
        now = _utc_now()
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT id FROM experiences WHERE context_norm = ? AND action = ? AND ok = ?",
                (ctx_n, act, 1 if ok else 0),
            ).fetchone()
            if row:
                conn.execute(
                    "UPDATE experiences SET hits = hits + 1, outcome = ?, lesson = ?, updated_at = ? WHERE id = ?",
                    (out, les or "", now, int(row["id"])),
                )
                conn.commit()
                return int(row["id"])
            cur = conn.execute(
                "INSERT INTO experiences(context_norm, action, outcome, ok, lesson, hits, created_at, updated_at) VALUES (?, ?, ?, ?, ?, 1, ?, ?)",
                (ctx_n, act, out, 1 if ok else 0, les, now, now),
            )
            conn.commit()
            return int(cur.lastrowid)

    def recall_experiences(self, context: str, limit: int = 5) -> list[dict[str, Any]]:
        toks = _tokens(context)
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM experiences ORDER BY updated_at DESC LIMIT 100"
            ).fetchall()
        scored: list[tuple[float, dict[str, Any]]] = []
        for r in rows:
            d = dict(r)
            sim = _jaccard(toks, _tokens(d["context_norm"]))
            if sim > 0.12 or not toks:
                d["ok"] = bool(d["ok"])
                d["score"] = round(sim, 3)
                scored.append((sim, d))
        scored.sort(key=lambda x: (x[0], int(x[1]["hits"])), reverse=True)
        return [item[1] for item in scored[:max(1, int(limit))]]

    def save_checkpoint(
        self,
        task_id: str,
        goal: str,
        steps: list[dict[str, Any]],
        current_step: int,
        status: str,
        last_note: str = "",
    ) -> dict[str, Any]:
        now = _utc_now()
        steps_json = json.dumps(steps, ensure_ascii=False)
        with self._lock, self._connect() as conn:
            exists = conn.execute("SELECT task_id FROM task_checkpoints WHERE task_id = ?", (task_id,)).fetchone()
            if exists:
                conn.execute(
                    """
                    UPDATE task_checkpoints
                    SET goal = ?, steps_json = ?, current_step = ?, status = ?, last_note = ?, updated_at = ?
                    WHERE task_id = ?
                    """,
                    (goal[:600], steps_json, int(current_step), status[:40], last_note[:500], now, task_id),
                )
            else:
                conn.execute(
                    """
                    INSERT INTO task_checkpoints(task_id, goal, steps_json, current_step, status, last_note, created_at, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (task_id, goal[:600], steps_json, int(current_step), status[:40], last_note[:500], now, now),
                )
            conn.commit()
        return {
            "taskId": task_id,
            "goal": goal,
            "steps": steps,
            "currentStep": int(current_step),
            "status": status,
            "lastNote": last_note,
            "updatedAt": now,
        }

    def list_checkpoints(self, limit: int = 30) -> list[dict[str, Any]]:
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM task_checkpoints ORDER BY updated_at DESC LIMIT ?",
                (max(1, int(limit)),),
            ).fetchall()
        out = []
        for r in rows:
            try:
                steps = json.loads(r["steps_json"])
            except Exception:
                steps = []
            out.append({
                "taskId": r["task_id"],
                "goal": r["goal"],
                "steps": steps,
                "currentStep": int(r["current_step"]),
                "status": r["status"],
                "lastNote": r["last_note"],
                "createdAt": r["created_at"],
                "updatedAt": r["updated_at"],
            })
        return out

    def get_checkpoint(self, task_id: str) -> Optional[dict[str, Any]]:
        with self._lock, self._connect() as conn:
            r = conn.execute("SELECT * FROM task_checkpoints WHERE task_id = ?", (task_id,)).fetchone()
        if not r:
            return None
        try:
            steps = json.loads(r["steps_json"])
        except Exception:
            steps = []
        return {
            "taskId": r["task_id"],
            "goal": r["goal"],
            "steps": steps,
            "currentStep": int(r["current_step"]),
            "status": r["status"],
            "lastNote": r["last_note"],
            "createdAt": r["created_at"],
            "updatedAt": r["updated_at"],
        }

    def migrate_legacy_json(self, root_dir: Path) -> dict[str, int]:
        """Importa memórias antigas JSON/JSONL sem apagar nem modificar os arquivos originais."""
        imported: dict[str, int] = {"conversas": 0, "ferramentas": 0, "dream": 0}
        root = Path(root_dir)

        with self._lock, self._connect() as conn:
            done = {r["name"] for r in conn.execute("SELECT name FROM migrations").fetchall()}

        # 1) Histórico de conversas (JSONL) — suporta nome atual e legado
        for conv_name in ("jarvis_historico_conversas.jsonl", "jarvis_conversas.jsonl"):
            conv_file = root / conv_name
            mig_key = f"legacy_{conv_name}"
            if mig_key not in done and conv_file.is_file():
                count = 0
                try:
                    for line in conv_file.read_text(encoding="utf-8", errors="replace").splitlines()[-800:]:
                        if not line.strip():
                            continue
                        try:
                            obj = json.loads(line)
                            txt = str(obj.get("text") or "").strip()
                            role = str(obj.get("role") or "user")
                            if txt and role in ("user", "assistant"):
                                res = self.add_memory(txt, kind="conversa", tags=[role, "migrado"], source="legacy_jsonl")
                                if res.get("ok") and not res.get("deduplicated"):
                                    count += 1
                        except Exception:
                            continue
                    self._mark_migration(mig_key, count)
                    imported["conversas"] += count
                except Exception:
                    pass

        # 2) Memória de ferramentas (JSON)
        tools_file = root / "jarvis_ferramentas.json"
        if "legacy_ferramentas" not in done and tools_file.is_file():
            count = 0
            try:
                data = json.loads(tools_file.read_text(encoding="utf-8", errors="replace"))
                tasks = data.get("tasks", {}) if isinstance(data, dict) else {}
                for tkey, info in tasks.items():
                    if isinstance(info, dict):
                        txt = f"{info.get('label') or tkey}: ferramenta preferida {info.get('preferred') or ''}"
                        res = self.add_memory(txt.strip(), kind="ferramenta", tags=["migrado"], source="legacy_tools")
                        if res.get("ok") and not res.get("deduplicated"):
                            count += 1
                self._mark_migration("legacy_ferramentas", count)
                imported["ferramentas"] = count
            except Exception:
                pass

        # 3) Resumos Dream Memory (JSON) — suporta nome atual e legado
        for dream_name in ("jarvis_memoria_dream.json", "jarvis_dream_memory.json"):
            dream_file = root / dream_name
            mig_key = f"legacy_{dream_name}"
            if mig_key not in done and dream_file.is_file():
                count = 0
                try:
                    data = json.loads(dream_file.read_text(encoding="utf-8", errors="replace"))
                    items = data if isinstance(data, list) else (data.get("summaries") or [])
                    for item in items:
                        txt = item.get("summary") if isinstance(item, dict) else str(item)
                        if txt and str(txt).strip():
                            res = self.add_memory(str(txt).strip(), kind="experiencia", tags=["resumo", "migrado"], source="legacy_dream")
                            if res.get("ok") and not res.get("deduplicated"):
                                count += 1
                    self._mark_migration(mig_key, count)
                    imported["dream"] += count
                except Exception:
                    pass

        return imported

    def _mark_migration(self, name: str, count: int) -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO migrations(name, imported_count, ran_at) VALUES (?, ?, ?)",
                (name, int(count), _utc_now()),
            )
            conn.commit()

    def stats(self) -> dict[str, Any]:
        with self._lock, self._connect() as conn:
            total = conn.execute("SELECT COUNT(*) FROM memories").fetchone()[0]
            pinned = conn.execute("SELECT COUNT(*) FROM memories WHERE pinned = 1").fetchone()[0]
            exps = conn.execute("SELECT COUNT(*) FROM experiences").fetchone()[0]
            tasks = conn.execute("SELECT COUNT(*) FROM task_checkpoints").fetchone()[0]
            by_kind_rows = conn.execute("SELECT kind, COUNT(*) AS c FROM memories GROUP BY kind").fetchall()
        return {
            "total": int(total),
            "pinned": int(pinned),
            "experiences": int(exps),
            "checkpoints": int(tasks),
            "ftsEnabled": self.fts_enabled,
            "byKind": {r["kind"]: int(r["c"]) for r in by_kind_rows},
            "dbPath": str(self.db_path),
        }

    @staticmethod
    def _row_to_dict(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "id": int(row["id"]),
            "kind": row["kind"],
            "content": row["content"],
            "tags": [t.strip() for t in str(row["tags"] or "").split(",") if t.strip()],
            "source": row["source"],
            "weight": float(row["weight"]),
            "pinned": bool(row["pinned"]),
            "hitCount": int(row["hit_count"]),
            "createdAt": row["created_at"],
            "updatedAt": row["updated_at"],
        }
