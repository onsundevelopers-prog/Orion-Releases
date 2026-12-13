"""Persistent scheduled and background work.

Schedules live in SQLite next to memory, so they survive a restart. The loop is
a single asyncio task started by the server; nothing claims a schedule will run
unless that loop is running.
"""

from __future__ import annotations

import asyncio
import json
import sqlite3
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Awaitable, Callable, Dict, List, Optional

SCHEMA = """
CREATE TABLE IF NOT EXISTS schedules (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    prompt TEXT NOT NULL,
    agent TEXT NOT NULL DEFAULT '',
    interval_s INTEGER NOT NULL,
    enabled INTEGER NOT NULL DEFAULT 1,
    next_run_at REAL NOT NULL,
    created_at REAL NOT NULL,
    last_run_at REAL,
    last_status TEXT NOT NULL DEFAULT '',
    last_error TEXT NOT NULL DEFAULT '',
    failures INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS schedule_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    schedule_id TEXT NOT NULL,
    started_at REAL NOT NULL,
    finished_at REAL,
    ok INTEGER,
    summary TEXT NOT NULL DEFAULT ''
);
"""

Runner = Callable[[str, str], Awaitable[Dict[str, Any]]]


class Scheduler:
    """Durable schedule store plus a single supervised loop."""

    def __init__(self, path: str | Path, tick_s: float = 5.0) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.tick_s = tick_s
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(str(self.path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.executescript(SCHEMA)
        self._conn.commit()
        self._runner: Optional[Runner] = None
        self._task: Optional[asyncio.Task] = None
        self._wake = asyncio.Event() if _loop_available() else None
        self.last_tick: Optional[float] = None

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    # -- CRUD ----------------------------------------------------------
    def add(self, name: str, prompt: str, interval_s: int, agent: str = "", start_in: Optional[int] = None) -> Dict[str, Any]:
        interval = max(30, int(interval_s or 0))
        now = time.time()
        identifier = uuid.uuid4().hex
        next_run = now + (int(start_in) if start_in is not None else interval)
        with self._lock:
            self._conn.execute(
                """INSERT INTO schedules (id, name, prompt, agent, interval_s, enabled, next_run_at, created_at)
                   VALUES (?, ?, ?, ?, ?, 1, ?, ?)""",
                (identifier, name.strip()[:120], prompt.strip(), agent.strip(), interval, next_run, now),
            )
            self._conn.commit()
        return self.get(identifier) or {}

    def get(self, schedule_id: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            row = self._conn.execute("SELECT * FROM schedules WHERE id = ?", (schedule_id,)).fetchone()
        return dict(row) if row else None

    def list(self) -> List[Dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute("SELECT * FROM schedules ORDER BY created_at DESC").fetchall()
        return [dict(row) for row in rows]

    def due(self, now: Optional[float] = None) -> List[Dict[str, Any]]:
        moment = now or time.time()
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM schedules WHERE enabled = 1 AND next_run_at <= ? ORDER BY next_run_at",
                (moment,),
            ).fetchall()
        return [dict(row) for row in rows]

    def remove(self, schedule_id: str) -> bool:
        with self._lock:
            cursor = self._conn.execute("DELETE FROM schedules WHERE id = ?", (schedule_id,))
            self._conn.commit()
        return cursor.rowcount > 0

    def set_enabled(self, schedule_id: str, enabled: bool) -> bool:
        with self._lock:
            cursor = self._conn.execute("UPDATE schedules SET enabled = ? WHERE id = ?", (1 if enabled else 0, schedule_id))
            self._conn.commit()
        return cursor.rowcount > 0

    def history(self, schedule_id: Optional[str] = None, limit: int = 20) -> List[Dict[str, Any]]:
        sql = "SELECT * FROM schedule_runs"
        params: list[Any] = []
        if schedule_id:
            sql += " WHERE schedule_id = ?"
            params.append(schedule_id)
        sql += " ORDER BY id DESC LIMIT ?"
        params.append(max(1, min(int(limit or 20), 200)))
        with self._lock:
            rows = self._conn.execute(sql, params).fetchall()
        return [dict(row) for row in rows]

    # -- execution -----------------------------------------------------
    async def run_once(self, schedule: Dict[str, Any]) -> Dict[str, Any]:
        if self._runner is None:
            return {"ok": False, "error": "no runner is attached to the scheduler"}
        started = time.time()
        with self._lock:
            cursor = self._conn.execute(
                "INSERT INTO schedule_runs (schedule_id, started_at) VALUES (?, ?)",
                (schedule["id"], started),
            )
            run_id = cursor.lastrowid
            self._conn.commit()
        try:
            result = await self._runner(str(schedule["prompt"]), str(schedule["agent"] or ""))
        except Exception as exc:  # noqa: BLE001 - recorded, not raised
            result = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
        finished = time.time()
        ok = bool(result.get("ok"))
        summary = str(result.get("text") or result.get("error") or "")[:1000]
        failures = 0 if ok else int(schedule.get("failures") or 0) + 1
        delay = int(schedule["interval_s"])
        if not ok:
            delay = min(delay * (2 ** min(failures, 4)), 3600)
        with self._lock:
            self._conn.execute(
                "UPDATE schedule_runs SET finished_at = ?, ok = ?, summary = ? WHERE id = ?",
                (finished, 1 if ok else 0, summary, run_id),
            )
            self._conn.execute(
                """UPDATE schedules SET last_run_at = ?, last_status = ?, last_error = ?,
                   failures = ?, next_run_at = ? WHERE id = ?""",
                (finished, "ok" if ok else "error", "" if ok else summary, failures,
                 finished + delay, schedule["id"]),
            )
            self._conn.commit()
        return {"ok": ok, "summary": summary, "next_run_at": finished + delay, "run_id": run_id}

    async def run_now(self, schedule_id: str) -> Dict[str, Any]:
        schedule = self.get(schedule_id)
        if schedule is None:
            return {"ok": False, "error": f"no schedule with id {schedule_id}"}
        return await self.run_once(schedule)

    async def _loop(self) -> None:
        while True:
            self.last_tick = time.time()
            for schedule in self.due():
                await self.run_once(schedule)
            try:
                await asyncio.wait_for(self._wake.wait(), timeout=self.tick_s)
            except asyncio.TimeoutError:
                pass
            self._wake.clear()

    def start(self, runner: Runner) -> None:
        if self._task is not None:
            raise RuntimeError("the scheduler is already running")
        self._runner = runner
        if self._wake is None:
            self._wake = asyncio.Event()
        self._task = asyncio.create_task(self._loop(), name="orion-scheduler")

    async def stop(self) -> None:
        if self._task is None:
            return
        self._task.cancel()
        try:
            await self._task
        except asyncio.CancelledError:
            pass
        self._task = None

    def wake(self) -> None:
        if self._wake is not None:
            self._wake.set()

    def status(self) -> Dict[str, Any]:
        schedules = self.list()
        return {
            "running": self._task is not None and not self._task.done(),
            "count": len(schedules),
            "enabled": sum(1 for item in schedules if item["enabled"]),
            "last_tick": self.last_tick,
        }


def _loop_available() -> bool:
    try:
        asyncio.get_running_loop()
        return True
    except RuntimeError:
        return False
