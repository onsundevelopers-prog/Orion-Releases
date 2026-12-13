"""Persistent memory and conversation storage.

Semantic-ish retrieval without a model dependency: BM25 over stored memories,
with an optional embedding column for when a provider exposes /embeddings. The
database is SQLite so a restart cannot lose it.

Secrets are redacted before they are written. The assistant must never keep a
password or an API token in memory, even if the user pastes one.
"""

from __future__ import annotations

import math
import re
import sqlite3
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

TOKEN_RE = re.compile(r"[a-z0-9_]{2,}")
STOPWORDS = {
    "the", "and", "for", "that", "this", "with", "from", "have", "has", "was", "were",
    "are", "you", "your", "our", "not", "but", "what", "when", "how", "why", "who",
    "will", "can", "could", "should", "would", "about", "into", "than", "then", "them",
    "they", "there", "here", "its", "it's", "also", "just", "like", "get", "got",
}
REDACTIONS = [
    (re.compile(r"\b(sk|rk)-[A-Za-z0-9_\-]{16,}\b"), "[redacted api key]"),
    (re.compile(r"\bghp_[A-Za-z0-9]{20,}\b"), "[redacted github token]"),
    (re.compile(r"\bBearer\s+[A-Za-z0-9._\-]{16,}", re.I), "Bearer [redacted]"),
    (re.compile(r"(?i)\b(api[_\- ]?key|password|passwd|secret|token)\s*[:=]\s*\S+"), r"\1: [redacted]"),
]

SCHEMA = """
CREATE TABLE IF NOT EXISTS memories (
    id TEXT PRIMARY KEY,
    kind TEXT NOT NULL DEFAULT 'fact',
    text TEXT NOT NULL,
    tags TEXT NOT NULL DEFAULT '',
    source TEXT NOT NULL DEFAULT '',
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS memories_kind ON memories(kind);
CREATE TABLE IF NOT EXISTS conversations (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL DEFAULT '',
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    conversation_id TEXT NOT NULL,
    role TEXT NOT NULL,
    text TEXT NOT NULL,
    created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS messages_conversation ON messages(conversation_id, id);
"""


def redact(text: str) -> str:
    value = str(text or "")
    for pattern, replacement in REDACTIONS:
        value = pattern.sub(replacement, value)
    return value


def tokenize(text: str) -> List[str]:
    return [token for token in TOKEN_RE.findall(str(text).lower()) if token not in STOPWORDS]


class MemoryStore:
    """Durable memories plus conversation history."""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(str(self.path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.executescript(SCHEMA)
        self._conn.commit()

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    # -- memories ------------------------------------------------------
    def save(
        self,
        text: str,
        kind: str = "fact",
        tags: Iterable[str] | str = (),
        source: str = "",
        memory_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        cleaned = redact(str(text or "")).strip()
        if not cleaned:
            raise ValueError("memory text is empty")
        tag_text = ",".join(sorted({str(tag).strip() for tag in _as_tags(tags) if str(tag).strip()}))
        now = time.time()
        identifier = memory_id or uuid.uuid4().hex
        with self._lock:
            self._conn.execute(
                """INSERT INTO memories (id, kind, text, tags, source, created_at, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT(id) DO UPDATE SET
                     kind=excluded.kind, text=excluded.text, tags=excluded.tags,
                     source=excluded.source, updated_at=excluded.updated_at""",
                (identifier, str(kind or "fact"), cleaned, tag_text, str(source or ""), now, now),
            )
            self._conn.commit()
        return self.get(identifier) or {}

    def get(self, memory_id: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            row = self._conn.execute("SELECT * FROM memories WHERE id = ?", (memory_id,)).fetchone()
        return _memory_row(row) if row else None

    def update(self, memory_id: str, **fields: Any) -> Dict[str, Any]:
        current = self.get(memory_id)
        if current is None:
            raise KeyError(f"no memory with id {memory_id}")
        merged = {
            "text": fields.get("text", current["text"]),
            "kind": fields.get("kind", current["kind"]),
            "tags": fields.get("tags", current["tags"]),
            "source": fields.get("source", current["source"]),
        }
        return self.save(merged["text"], merged["kind"], merged["tags"], merged["source"], memory_id)

    def delete(self, memory_id: str) -> bool:
        with self._lock:
            cursor = self._conn.execute("DELETE FROM memories WHERE id = ?", (memory_id,))
            self._conn.commit()
        return cursor.rowcount > 0

    def list(self, kind: Optional[str] = None, limit: int = 50) -> List[Dict[str, Any]]:
        sql = "SELECT * FROM memories"
        params: list[Any] = []
        if kind:
            sql += " WHERE kind = ?"
            params.append(kind)
        sql += " ORDER BY updated_at DESC LIMIT ?"
        params.append(max(1, min(int(limit or 50), 500)))
        with self._lock:
            rows = self._conn.execute(sql, params).fetchall()
        return [_memory_row(row) for row in rows]

    def search(self, query: str, limit: int = 6, kind: Optional[str] = None) -> List[Dict[str, Any]]:
        terms = tokenize(query)
        with self._lock:
            rows = self._conn.execute("SELECT * FROM memories").fetchall()
        if not rows:
            return []
        documents = [_memory_row(row) for row in rows]
        if not terms:
            return documents[:limit]

        tokenized = [tokenize(f"{item['text']} {item['tags']}") for item in documents]
        average = sum(len(tokens) for tokens in tokenized) / max(1, len(tokenized))
        frequencies: List[Dict[str, int]] = []
        for tokens in tokenized:
            counts: Dict[str, int] = {}
            for token in tokens:
                counts[token] = counts.get(token, 0) + 1
            frequencies.append(counts)
        document_frequency: Dict[str, int] = {}
        for counts in frequencies:
            for token in set(counts):
                if token in terms:
                    document_frequency[token] = document_frequency.get(token, 0) + 1

        total = len(documents)
        scored: list[tuple[float, Dict[str, Any]]] = []
        for document, counts in zip(documents, frequencies):
            if kind and document["kind"] != kind:
                continue
            score = 0.0
            length = sum(counts.values())
            for term in terms:
                frequency = counts.get(term, 0)
                if not frequency:
                    continue
                idf = math.log(1 + (total - document_frequency.get(term, 0) + 0.5) / (document_frequency.get(term, 0) + 0.5))
                score += idf * (frequency * 2.2) / (frequency + 1.2 * (0.25 + 0.75 * length / max(average, 1e-9)))
            if score > 0:
                age_days = max(0.0, (time.time() - float(document["updated_at"])) / 86400.0)
                score *= 1.0 + 0.15 / (1.0 + age_days)
                scored.append((score, document))
        scored.sort(key=lambda pair: pair[0], reverse=True)
        results = []
        for score, document in scored[: max(1, min(int(limit or 6), 50))]:
            enriched = dict(document)
            enriched["score"] = round(score, 4)
            results.append(enriched)
        return results

    # -- conversations -------------------------------------------------
    def ensure_conversation(self, conversation_id: str, title: str = "") -> str:
        now = time.time()
        with self._lock:
            self._conn.execute(
                "INSERT OR IGNORE INTO conversations (id, title, created_at, updated_at) VALUES (?, ?, ?, ?)",
                (conversation_id, title[:120], now, now),
            )
            self._conn.commit()
        return conversation_id

    def append_message(self, conversation_id: str, role: str, text: str) -> Dict[str, Any]:
        now = time.time()
        self.ensure_conversation(conversation_id)
        stored = redact(text)
        with self._lock:
            cursor = self._conn.execute(
                "INSERT INTO messages (conversation_id, role, text, created_at) VALUES (?, ?, ?, ?)",
                (conversation_id, role, stored, now),
            )
            self._conn.execute(
                "UPDATE conversations SET updated_at = ? WHERE id = ?", (now, conversation_id)
            )
            self._conn.commit()
        return {"id": cursor.lastrowid, "role": role, "text": stored, "at": now}

    def history(self, conversation_id: str, limit: int = 40) -> List[Dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT id, role, text, created_at FROM messages WHERE conversation_id = ? ORDER BY id DESC LIMIT ?",
                (conversation_id, max(1, min(int(limit or 40), 400))),
            ).fetchall()
        return [dict(row) for row in reversed(rows)]

    def clear_history(self, conversation_id: str) -> int:
        with self._lock:
            cursor = self._conn.execute("DELETE FROM messages WHERE conversation_id = ?", (conversation_id,))
            self._conn.commit()
        return cursor.rowcount


def _as_tags(tags: Iterable[str] | str) -> List[str]:
    if isinstance(tags, str):
        return [part for part in re.split(r"[,\s]+", tags) if part]
    return [str(tag) for tag in tags]


def _memory_row(row: sqlite3.Row) -> Dict[str, Any]:
    return {
        "id": row["id"],
        "kind": row["kind"],
        "text": row["text"],
        "tags": row["tags"],
        "source": row["source"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }
