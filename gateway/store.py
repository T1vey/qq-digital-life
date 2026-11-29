"""SQLite job store and local-worker presence.

Job lifecycle:
    queued -> dispatched -> running -> succeeded | failed | timeout
    queued  -> expired   (nobody picked it up within queue_ttl_sec)
    dispatched/running -> lost (worker vanished past timeout + grace)
Concurrency is 1 per worker: a worker gets a new job only when it has none in flight.
"""

from __future__ import annotations

import json
import secrets
import sqlite3
import threading
import time
from dataclasses import dataclass
from typing import Any, Callable

TERMINAL = {"succeeded", "failed", "timeout", "expired", "lost"}
IN_FLIGHT = ("dispatched", "running")

SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
  id TEXT PRIMARY KEY,
  instruction TEXT NOT NULL,
  workspace TEXT NOT NULL,
  chat_id TEXT NOT NULL DEFAULT '',
  status TEXT NOT NULL,
  timeout_sec INTEGER NOT NULL,
  worker_id TEXT NOT NULL DEFAULT '',
  worker_boot TEXT NOT NULL DEFAULT '',
  created_at REAL NOT NULL,
  dispatched_at REAL,
  finished_at REAL,
  exit_code INTEGER,
  summary TEXT NOT NULL DEFAULT '',
  output TEXT NOT NULL DEFAULT '',
  error TEXT NOT NULL DEFAULT '',
  delivered_at REAL,
  delivery TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS jobs_status ON jobs(status, created_at);
CREATE TABLE IF NOT EXISTS workers (
  id TEXT PRIMARY KEY,
  last_seen REAL NOT NULL,
  active_jobs INTEGER NOT NULL DEFAULT 0,
  workspaces TEXT NOT NULL DEFAULT '[]'
);
-- Outbox of "tell him about this job" notices. MaiBot's plugin pulls and acks them, so a notice
-- survives a MaiBot restart and nothing has to listen inside MaiBot. One notice per job.
CREATE TABLE IF NOT EXISTS events (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  job_id TEXT NOT NULL UNIQUE,
  chat_id TEXT NOT NULL DEFAULT '',
  payload TEXT NOT NULL,
  created_at REAL NOT NULL,
  acked_at REAL
);
"""


@dataclass
class WorkerState:
    worker_id: str
    online: bool
    last_seen: float | None
    active_jobs: int
    workspaces: list[str]


class Store:
    def __init__(self, path: str, clock: Callable[[], float] = time.time) -> None:
        self.clock = clock
        self.lock = threading.RLock()
        self.db = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA)
        columns = {row["name"] for row in self.db.execute("PRAGMA table_info(jobs)")}
        if "worker_boot" not in columns:  # databases created before boot ids existed
            self.db.execute("ALTER TABLE jobs ADD COLUMN worker_boot TEXT NOT NULL DEFAULT ''")

    # ── workers ────────────────────────────────────────────────────────────
    def heartbeat(self, worker_id: str, active_jobs: int, workspaces: list[str]) -> None:
        with self.lock:
            self.db.execute(
                "INSERT INTO workers(id, last_seen, active_jobs, workspaces) VALUES(?,?,?,?) "
                "ON CONFLICT(id) DO UPDATE SET last_seen=excluded.last_seen, active_jobs=excluded.active_jobs, workspaces=excluded.workspaces",
                (worker_id, self.clock(), int(active_jobs), json.dumps(list(workspaces))),
            )

    def worker(self, heartbeat_timeout: float) -> WorkerState:
        """The most recently seen worker (single local PC for now)."""
        with self.lock:
            row = self.db.execute("SELECT * FROM workers ORDER BY last_seen DESC LIMIT 1").fetchone()
        if row is None:
            return WorkerState("", False, None, 0, [])
        online = self.clock() - row["last_seen"] <= heartbeat_timeout
        return WorkerState(row["id"], online, row["last_seen"], row["active_jobs"], json.loads(row["workspaces"]))

    # ── jobs ───────────────────────────────────────────────────────────────
    def new_job(self, instruction: str, workspace: str, chat_id: str, timeout_sec: int) -> str:
        now = self.clock()
        job_id = "job_" + time.strftime("%Y%m%d", time.localtime(now)) + "_" + secrets.token_hex(3)
        with self.lock:
            self.db.execute(
                "INSERT INTO jobs(id, instruction, workspace, chat_id, status, timeout_sec, created_at) VALUES(?,?,?,?,?,?,?)",
                (job_id, instruction, workspace, chat_id, "queued", int(timeout_sec), now),
            )
        return job_id

    def get(self, job_id: str) -> dict[str, Any] | None:
        with self.lock:
            row = self.db.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
        return dict(row) if row else None

    def release_abandoned(self, worker_id: str, boot: str) -> list[str]:
        """Each worker process sends a random boot id. Jobs this worker holds under an earlier boot id
        were abandoned when that process died (or restarted mid-job); mark them lost so the restarted
        worker is not blocked by the concurrency gate forever."""
        if not boot:
            return []
        with self.lock:
            rows = self.db.execute(
                "SELECT id FROM jobs WHERE worker_id=? AND status IN (?,?) AND worker_boot != ?", (worker_id, *IN_FLIGHT, boot)
            ).fetchall()
            for row in rows:
                self.db.execute(
                    "UPDATE jobs SET status='lost', error='本地 worker 中途重启，任务没有跑完', finished_at=? WHERE id=?",
                    (self.clock(), row["id"]),
                )
        return [row["id"] for row in rows]

    def claim_next(self, worker_id: str, workspaces: list[str], boot: str = "") -> dict[str, Any] | None:
        """Hand the oldest queued job to this worker, unless it already has one in flight."""
        with self.lock:
            busy = self.db.execute(
                "SELECT COUNT(*) FROM jobs WHERE worker_id=? AND status IN (?,?)", (worker_id, *IN_FLIGHT)
            ).fetchone()[0]
            if busy:
                return None
            marks = ",".join("?" * len(workspaces)) or "''"
            row = self.db.execute(
                f"SELECT * FROM jobs WHERE status='queued' AND workspace IN ({marks}) ORDER BY created_at LIMIT 1",
                tuple(workspaces),
            ).fetchone()
            if row is None:
                return None
            self.db.execute(
                "UPDATE jobs SET status='dispatched', worker_id=?, worker_boot=?, dispatched_at=? WHERE id=? AND status='queued'",
                (worker_id, boot, self.clock(), row["id"]),
            )
            return self.get(row["id"])

    def mark_running(self, job_id: str, worker_id: str) -> bool:
        with self.lock:
            cur = self.db.execute(
                "UPDATE jobs SET status='running' WHERE id=? AND worker_id=? AND status='dispatched'", (job_id, worker_id)
            )
            return cur.rowcount == 1

    def finish(self, job_id: str, worker_id: str, status: str, exit_code: int | None, summary: str, output: str, error: str) -> bool:
        if status not in {"succeeded", "failed", "timeout"}:
            raise ValueError("bad final status: " + status)
        with self.lock:
            cur = self.db.execute(
                "UPDATE jobs SET status=?, exit_code=?, summary=?, output=?, error=?, finished_at=? "
                "WHERE id=? AND worker_id=? AND status IN (?,?)",
                (status, exit_code, summary, output, error, self.clock(), job_id, worker_id, *IN_FLIGHT),
            )
            return cur.rowcount == 1

    def mark_delivered(self, job_id: str, how: str) -> None:
        with self.lock:
            self.db.execute("UPDATE jobs SET delivered_at=?, delivery=? WHERE id=?", (self.clock(), how, job_id))

    # ── outbox ─────────────────────────────────────────────────────────────
    def add_event(self, job_id: str, chat_id: str, payload: dict[str, Any]) -> None:
        with self.lock:
            self.db.execute(
                "INSERT OR IGNORE INTO events(job_id, chat_id, payload, created_at) VALUES(?,?,?,?)",
                (job_id, chat_id, json.dumps(payload, ensure_ascii=False), self.clock()),
            )

    def pending_events(self, limit: int = 10) -> list[dict[str, Any]]:
        with self.lock:
            rows = self.db.execute(
                "SELECT id, payload FROM events WHERE acked_at IS NULL ORDER BY id LIMIT ?", (int(limit),)
            ).fetchall()
        return [{"event_id": row["id"], **json.loads(row["payload"])} for row in rows]

    def ack_event(self, event_id: int) -> bool:
        with self.lock:
            cur = self.db.execute("UPDATE events SET acked_at=? WHERE id=? AND acked_at IS NULL", (self.clock(), int(event_id)))
            return cur.rowcount == 1

    def undelivered_terminal(self) -> list[str]:
        """Finished jobs that never got a notice queued (e.g. the gateway restarted mid-delivery)."""
        marks = ",".join("?" * len(TERMINAL))
        with self.lock:
            rows = self.db.execute(
                f"SELECT j.id FROM jobs j LEFT JOIN events e ON e.job_id=j.id "
                f"WHERE j.status IN ({marks}) AND j.delivered_at IS NULL AND e.id IS NULL",
                tuple(sorted(TERMINAL)),
            ).fetchall()
        return [row["id"] for row in rows]

    def sweep(self, queue_ttl: float, heartbeat_timeout: float, grace: float = 30.0) -> list[str]:
        """Expire stale queued jobs and give up on in-flight jobs whose worker went silent."""
        now = self.clock()
        changed: list[str] = []
        with self.lock:
            for row in self.db.execute(
                "SELECT id FROM jobs WHERE status='queued' AND created_at < ?", (now - queue_ttl,)
            ).fetchall():
                self.db.execute(
                    "UPDATE jobs SET status='expired', error='本地电脑一直没上线，任务没有执行', finished_at=? WHERE id=?",
                    (now, row["id"]),
                )
                changed.append(row["id"])
            for row in self.db.execute(
                "SELECT j.id, j.dispatched_at, j.timeout_sec, w.last_seen FROM jobs j LEFT JOIN workers w ON w.id=j.worker_id "
                "WHERE j.status IN (?,?)",
                IN_FLIGHT,
            ).fetchall():
                overdue = now - (row["dispatched_at"] or now) > row["timeout_sec"] + grace
                silent = row["last_seen"] is None or now - row["last_seen"] > heartbeat_timeout
                if overdue and silent:
                    self.db.execute(
                        "UPDATE jobs SET status='lost', error='本地电脑执行到一半断线了', finished_at=? WHERE id=?",
                        (now, row["id"]),
                    )
                    changed.append(row["id"])
        return changed
