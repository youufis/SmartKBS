"""OpenMAIC 插件 · 数据层（表在 smartkb.db，插件自管建表，幂等）"""
from __future__ import annotations

import json
import time
import uuid
from typing import Any

from backend.database import get_connection

_SCHEMA = """
CREATE TABLE IF NOT EXISTS openmaic_classrooms (
    id             TEXT PRIMARY KEY,
    job_id         TEXT DEFAULT '',
    run_id         TEXT DEFAULT '',
    stage_id       TEXT DEFAULT '',
    requirement    TEXT NOT NULL,
    material_refs  TEXT DEFAULT '',
    status         TEXT NOT NULL DEFAULT 'queued',  -- queued|running|succeeded|failed|deleted
    step           TEXT DEFAULT '',
    scenes_done    INTEGER DEFAULT 0,
    scenes_total   INTEGER DEFAULT 0,
    result_url     TEXT DEFAULT '',
    warning        TEXT DEFAULT '',
    error          TEXT DEFAULT '',
    retryable      INTEGER DEFAULT 0,
    archive_state  TEXT DEFAULT 'none',             -- none|doc_archived|failed
    archive_path   TEXT DEFAULT '',
    owner_user     TEXT DEFAULT '',
    owner_name     TEXT DEFAULT '',
    course_node_id INTEGER,
    last_error     TEXT DEFAULT '',                 -- 排队期间最近一次提交失败原因
    created_at     INTEGER,
    updated_at     INTEGER,
    finished_at    INTEGER
);
CREATE INDEX IF NOT EXISTS idx_openmaic_status  ON openmaic_classrooms(status);
CREATE INDEX IF NOT EXISTS idx_openmaic_owner   ON openmaic_classrooms(owner_user);
CREATE INDEX IF NOT EXISTS idx_openmaic_created ON openmaic_classrooms(created_at);
CREATE TABLE IF NOT EXISTS openmaic_quota (
    day  TEXT PRIMARY KEY,   -- YYYY-MM-DD（服务器本地日期）
    used INTEGER DEFAULT 0
);
"""


def ensure_tables() -> None:
    with get_connection() as conn:
        conn.executescript(_SCHEMA)
        # P3 发布链路列（幂等追加；老库升级零迁移成本）
        for col, ddl in (
            ("published", "INTEGER DEFAULT 0"),
            ("resource_id", "INTEGER DEFAULT 0"),
            ("share_desc", "TEXT DEFAULT ''"),
            ("title", "TEXT DEFAULT ''"),
            ("view_count", "INTEGER DEFAULT 0"),
            ("viewer_count", "INTEGER DEFAULT 0"),
            ("cloud_view_count", "INTEGER DEFAULT 0"),
            ("reconciled_at", "INTEGER DEFAULT 0"),
            # 知识库素材增强（kb_bridge.py）：状态 + 出处 + 正文规模 + 云端素材标识
            ("kb_state", "TEXT DEFAULT ''"),
            ("kb_refs", "TEXT DEFAULT ''"),
            ("kb_chars", "INTEGER DEFAULT 0"),
            ("kb_docs", "INTEGER DEFAULT 0"),
            ("kb_query", "TEXT DEFAULT ''"),
            ("kb_material_id", "TEXT DEFAULT ''"),
        ):
            try:
                conn.execute(f"ALTER TABLE openmaic_classrooms ADD COLUMN {col} {ddl}")
            except Exception:
                pass  # 列已存在


def now_ms() -> int:
    return int(time.time() * 1000)


def new_id() -> str:
    return "omc_" + uuid.uuid4().hex[:16]


def insert_row(requirement: str, owner_user: str, owner_name: str,
               course_node_id: int | None = None, material_refs: str = "",
               kb: dict | None = None, rid: str | None = None) -> str:
    """kb 非空时一并写入知识库素材列，任务"出生即完整"，不给轮询器留半态窗口。

    rid 由调用方预先生成时用之 —— 资料包正文按 row_id 定路径，必须先建好文件
    再让这行可见，否则轮询器可能撞上"kb_state=ready 但正文还在写"的窗口。
    """
    rid = rid or new_id()
    ts = now_ms()
    kb = kb or {}
    with get_connection() as conn:
        conn.execute(
            "INSERT INTO openmaic_classrooms (id, requirement, material_refs, owner_user,"
            " owner_name, course_node_id, created_at, updated_at,"
            " kb_state, kb_refs, kb_chars, kb_docs, kb_query) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (rid, requirement, material_refs, owner_user, owner_name, course_node_id, ts, ts,
             str(kb.get("state") or ""), json.dumps(kb.get("refs") or [], ensure_ascii=False),
             int(kb.get("chars") or 0), int(kb.get("docs") or 0), str(kb.get("query") or "")[:400]),
        )
        conn.commit()
    return rid


def insert_imported(requirement: str, owner_user: str, owner_name: str,
                    stage_id: str, title: str, result_url: str) -> str:
    """导入云端已有课程时用的入库：一步写成就绪态，不留 queued 中间态。"""
    rid = new_id()
    ts = now_ms()
    with get_connection() as conn:
        conn.execute(
            "INSERT INTO openmaic_classrooms (id, requirement, status, step, stage_id, title,"
            " result_url, finished_at, owner_user, owner_name, created_at, updated_at)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (rid, requirement, "succeeded", "completed", stage_id, title, result_url,
             ts, owner_user, owner_name, ts, ts),
        )
        conn.commit()
    return rid


def find_by_stage(stage_id: str) -> dict | None:
    with get_connection() as conn:
        conn.row_factory = _row_factory
        r = conn.execute(
            "SELECT * FROM openmaic_classrooms WHERE stage_id=? AND status!='deleted' LIMIT 1",
            (stage_id,)).fetchone()
        return dict(r) if r else None


def all_stage_ids() -> list[dict]:
    """全量 stage_id -> 行（导入选择器标注"已导入"用，不分属主）。"""
    with get_connection() as conn:
        conn.row_factory = _row_factory
        return [dict(r) for r in conn.execute(
            "SELECT id, stage_id, owner_name, title FROM openmaic_classrooms"
            " WHERE stage_id != '' AND status != 'deleted'").fetchall()]


_UPDATABLE = {"job_id", "run_id", "stage_id", "status", "step", "scenes_done", "scenes_total",
              "result_url", "warning", "error", "retryable", "archive_state", "archive_path",
              "last_error", "finished_at", "published", "resource_id", "share_desc", "title",
              "view_count", "viewer_count", "cloud_view_count", "reconciled_at",
              "kb_state", "kb_refs", "kb_chars", "kb_docs", "kb_query", "kb_material_id"}


def update_row(rid: str, **fields: Any) -> None:
    fields = {k: v for k, v in fields.items() if k in _UPDATABLE}
    if not fields:
        return
    fields["updated_at"] = now_ms()
    sets = ", ".join(f"{k}=?" for k in fields)
    with get_connection() as conn:
        conn.execute(f"UPDATE openmaic_classrooms SET {sets} WHERE id=?", (*fields.values(), rid))
        conn.commit()


def get_row(rid: str) -> dict | None:
    with get_connection() as conn:
        conn.row_factory = _row_factory
        r = conn.execute("SELECT * FROM openmaic_classrooms WHERE id=?", (rid,)).fetchone()
        return dict(r) if r else None


def _where(owner_user: str | None, status: str | None) -> tuple[str, list]:
    conds, args = [], []
    if owner_user is not None:
        conds.append("owner_user=?"); args.append(owner_user)
    if status == "active":
        conds.append("status IN ('queued','running')")
    elif status in ("queued", "running", "succeeded", "failed"):
        conds.append("status=?"); args.append(status)
    return (" WHERE " + " AND ".join(conds)) if conds else "", args


def list_rows(owner_user: str | None = None, limit: int = 100, offset: int = 0,
              status: str | None = None) -> list[dict]:
    w, args = _where(owner_user, status)
    sql = "SELECT * FROM openmaic_classrooms" + w + " ORDER BY created_at DESC LIMIT ? OFFSET ?"
    with get_connection() as conn:
        conn.row_factory = _row_factory
        return [dict(r) for r in conn.execute(sql, args + [limit, offset]).fetchall()]


def count_rows(owner_user: str | None = None, status: str | None = None) -> int:
    w, args = _where(owner_user, status)
    with get_connection() as conn:
        r = conn.execute("SELECT COUNT(*) FROM openmaic_classrooms" + w, args).fetchone()
        return int(r[0]) if r else 0


def fetch_status_in(statuses: tuple[str, ...]) -> list[dict]:
    marks = ",".join("?" for _ in statuses)
    with get_connection() as conn:
        conn.row_factory = _row_factory
        rows = conn.execute(
            f"SELECT * FROM openmaic_classrooms WHERE status IN ({marks}) ORDER BY created_at ASC",
            statuses).fetchall()
        return [dict(r) for r in rows]


def delete_row(rid: str) -> None:
    with get_connection() as conn:
        conn.execute("DELETE FROM openmaic_classrooms WHERE id=?", (rid,))
        conn.commit()


def _row_factory(cursor, row):
    return {col[0]: row[i] for i, col in enumerate(cursor.description)}


# ── 配额台账 ──

def quota_today(day: str) -> int:
    with get_connection() as conn:
        r = conn.execute("SELECT used FROM openmaic_quota WHERE day=?", (day,)).fetchone()
        return int(r[0]) if r else 0


def quota_incr(day: str) -> int:
    with get_connection() as conn:
        conn.execute(
            "INSERT INTO openmaic_quota(day, used) VALUES(?, 1)"
            " ON CONFLICT(day) DO UPDATE SET used = used + 1", (day,))
        conn.commit()
        r = conn.execute("SELECT used FROM openmaic_quota WHERE day=?", (day,)).fetchone()
        return int(r[0])
