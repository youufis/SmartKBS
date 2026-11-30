"""研学伙伴 · 数据层（smartkb.db 内自管表，幂等建表）"""
from __future__ import annotations

import time
import uuid
from typing import Any

from backend.database import get_connection

_SCHEMA = """
CREATE TABLE IF NOT EXISTS dt_assignments (
    id TEXT PRIMARY KEY,
    topic TEXT NOT NULL,
    brief TEXT DEFAULT '',
    depth TEXT DEFAULT 'quick',
    target_grades TEXT DEFAULT '',
    target_classes TEXT DEFAULT '',
    deadline_at INTEGER,
    status TEXT DEFAULT 'active',            -- active|closed
    owner_user TEXT, owner_name TEXT,
    created_at INTEGER, updated_at INTEGER
);
CREATE TABLE IF NOT EXISTS dt_runs (
    id TEXT PRIMARY KEY,
    assignment_id TEXT DEFAULT '',
    kind TEXT NOT NULL,                      -- research|visualize
    topic TEXT NOT NULL,
    depth TEXT DEFAULT 'quick',
    status TEXT DEFAULT 'queued',            -- queued|running|done|failed|cancelled
    stage TEXT DEFAULT '',
    outline_count INTEGER DEFAULT 0,
    result_path TEXT DEFAULT '',
    result_len INTEGER DEFAULT 0,
    error TEXT DEFAULT '',
    owner_user TEXT, owner_name TEXT, owner_role INTEGER DEFAULT 1,
    created_at INTEGER, started_at INTEGER, finished_at INTEGER
);
CREATE INDEX IF NOT EXISTS idx_dt_runs_status ON dt_runs(status);
CREATE INDEX IF NOT EXISTS idx_dt_runs_owner ON dt_runs(owner_user);
CREATE INDEX IF NOT EXISTS idx_dt_runs_assign ON dt_runs(assignment_id);
"""

_UPD_RUN = {"status", "stage", "outline_count", "result_path", "result_len",
            "error", "started_at", "finished_at"}
_UPD_ASSIGN = {"topic", "brief", "depth", "target_grades", "target_classes",
               "deadline_at", "status", "target_scope", "target_users"}


def ensure_tables() -> None:
    with get_connection() as conn:
        conn.executescript(_SCHEMA)
        for col, ddl in (
            ("target_scope", "TEXT DEFAULT 'teacher_classes'"),
            ("target_users", "TEXT DEFAULT ''"),
        ):
            try:
                conn.execute(f"ALTER TABLE dt_assignments ADD COLUMN {col} {ddl}")
            except Exception:
                pass


def now_ms() -> int:
    return int(time.time() * 1000)


def _id(p: str) -> str:
    return p + "_" + uuid.uuid4().hex[:16]


# ── assignments ──

def create_assignment(topic: str, brief: str, depth: str, grades: str, classes: str,
                      deadline_at: int | None, owner_user: str, owner_name: str,
                      scope: str = "teacher_classes", users: str = "") -> str:
    aid = _id("dta")
    ts = now_ms()
    with get_connection() as conn:
        conn.execute(
            "INSERT INTO dt_assignments (id, topic, brief, depth, target_grades, target_classes,"
            " deadline_at, owner_user, owner_name, target_scope, target_users, created_at, updated_at)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (aid, topic, brief, depth, grades, classes, deadline_at, owner_user, owner_name,
             scope, users, ts, ts))
        conn.commit()
    return aid


def update_assignment(aid: str, **f: Any) -> None:
    f = {k: v for k, v in f.items() if k in _UPD_ASSIGN}
    if not f:
        return
    f["updated_at"] = now_ms()
    sets = ", ".join(f"{k}=?" for k in f)
    with get_connection() as conn:
        conn.execute(f"UPDATE dt_assignments SET {sets} WHERE id=?", (*f.values(), aid))
        conn.commit()


def get_assignment(aid: str) -> dict | None:
    with get_connection() as conn:
        conn.row_factory = _rf
        r = conn.execute("SELECT * FROM dt_assignments WHERE id=?", (aid,)).fetchone()
        return dict(r) if r else None


def _assign_where(owner_user, active_only) -> tuple[str, list]:
    conds, args = [], []
    if owner_user is not None:
        conds.append("owner_user=?"); args.append(owner_user)
    if active_only:
        conds.append("status='active'")
    return (" WHERE " + " AND ".join(conds)) if conds else "", args


def list_assignments(owner_user: str | None = None, active_only: bool = True,
                     limit: int = 200, offset: int = 0) -> list[dict]:
    w, args = _assign_where(owner_user, active_only)
    with get_connection() as conn:
        conn.row_factory = _rf
        return [dict(r) for r in conn.execute(
            "SELECT * FROM dt_assignments" + w + " ORDER BY created_at DESC LIMIT ? OFFSET ?",
            args + [limit, offset]).fetchall()]


def count_assignments(owner_user: str | None = None, active_only: bool = True) -> int:
    w, args = _assign_where(owner_user, active_only)
    with get_connection() as conn:
        r = conn.execute("SELECT COUNT(*) FROM dt_assignments" + w, args).fetchone()
        return int(r[0]) if r else 0


def delete_assignment(aid: str) -> None:
    with get_connection() as conn:
        conn.execute("DELETE FROM dt_assignments WHERE id=?", (aid,))
        conn.commit()


# ── runs ──

def create_run(kind: str, topic: str, depth: str, owner_user: str, owner_name: str,
               owner_role: int, assignment_id: str = "") -> str:
    rid = _id("dtr")
    ts = now_ms()
    with get_connection() as conn:
        conn.execute(
            "INSERT INTO dt_runs (id, assignment_id, kind, topic, depth, owner_user,"
            " owner_name, owner_role, created_at) VALUES (?,?,?,?,?,?,?,?,?)",
            (rid, assignment_id, kind, topic, depth, owner_user, owner_name, owner_role, ts))
        conn.commit()
    return rid


def update_run(rid: str, **f: Any) -> None:
    f = {k: v for k, v in f.items() if k in _UPD_RUN}
    if not f:
        return
    sets = ", ".join(f"{k}=?" for k in f)
    with get_connection() as conn:
        conn.execute(f"UPDATE dt_runs SET {sets} WHERE id=?", (*f.values(), rid))
        conn.commit()


def get_row_status(rid: str) -> str:
    with get_connection() as conn:
        r = conn.execute("SELECT status FROM dt_runs WHERE id=?", (rid,)).fetchone()
        return str(r[0]) if r else ""


def get_run(rid: str) -> dict | None:
    with get_connection() as conn:
        conn.row_factory = _rf
        r = conn.execute("SELECT * FROM dt_runs WHERE id=?", (rid,)).fetchone()
        return dict(r) if r else None


def _runs_where(owner_user, assignment_id, status) -> tuple[str, list]:
    conds, args = [], []
    if owner_user is not None:
        conds.append("owner_user=?"); args.append(owner_user)
    if assignment_id is not None:
        conds.append("assignment_id=?"); args.append(assignment_id)
    if status == "active":
        conds.append("status IN ('queued','running')")
    elif status in ("queued", "running", "done", "failed", "cancelled"):
        conds.append("status=?"); args.append(status)
    return (" WHERE " + " AND ".join(conds)) if conds else "", args


def list_runs(owner_user: str | None = None, assignment_id: str | None = None,
              limit: int = 200, offset: int = 0, status: str | None = None) -> list[dict]:
    w, args = _runs_where(owner_user, assignment_id, status)
    with get_connection() as conn:
        conn.row_factory = _rf
        return [dict(r) for r in conn.execute(
            "SELECT * FROM dt_runs" + w + " ORDER BY created_at DESC LIMIT ? OFFSET ?",
            args + [limit, offset]).fetchall()]


def count_runs(owner_user: str | None = None, assignment_id: str | None = None,
               status: str | None = None) -> int:
    w, args = _runs_where(owner_user, assignment_id, status)
    with get_connection() as conn:
        r = conn.execute("SELECT COUNT(*) FROM dt_runs" + w, args).fetchone()
        return int(r[0]) if r else 0


def fetch_status_in(statuses: tuple[str, ...]) -> list[dict]:
    marks = ",".join("?" for _ in statuses)
    with get_connection() as conn:
        conn.row_factory = _rf
        rows = conn.execute(
            f"SELECT * FROM dt_runs WHERE status IN ({marks}) ORDER BY created_at ASC",
            statuses).fetchall()
        return [dict(r) for r in rows]


def _rf(cursor, row):
    return {col[0]: row[i] for i, col in enumerate(cursor.description)}
