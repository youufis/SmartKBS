# -*- coding: utf-8 -*-
"""本地文库文档级 AI 摘要与标签：快照、存储、解析。

表建在 local_kb.db 的 kb_doc_ai，不改 kb_docs 核心结构。
"""
from __future__ import annotations

import json
from datetime import datetime
from typing import Any

from backend import local_kb
from backend.logger import logger

MAX_CHUNKS = 8
MAX_CHARS = 6000
MAX_TAGS = 8


def _ensure_table() -> None:
    c = local_kb._conn()
    try:
        c.execute(
            """CREATE TABLE IF NOT EXISTS kb_doc_ai (
                   doc_id INTEGER PRIMARY KEY,
                   summary TEXT DEFAULT '',
                   tags TEXT DEFAULT '',
                   model TEXT DEFAULT '',
                   created_by TEXT DEFAULT '',
                   created_at TEXT NOT NULL,
                   updated_at TEXT NOT NULL
               )"""
        )
        c.commit()
    finally:
        c.close()


def get_summary(doc_id: int) -> dict[str, Any]:
    _ensure_table()
    c = local_kb._conn()
    try:
        row = c.execute(
            "SELECT summary, tags, updated_at FROM kb_doc_ai WHERE doc_id=?",
            (doc_id,),
        ).fetchone()
    finally:
        c.close()
    if not row:
        return {"summary": "", "tags": [], "updated_at": ""}
    try:
        tags = json.loads(row["tags"] or "[]")
    except Exception:
        tags = []
    return {
        "summary": row["summary"] or "",
        "tags": [str(t) for t in tags if str(t).strip()][:MAX_TAGS],
        "updated_at": row["updated_at"] or "",
    }


def save_summary(doc_id: int, summary: str, tags: list[str], username: str,
                 model: str = "") -> dict[str, Any]:
    _ensure_table()
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    clean_tags = []
    for t in tags or []:
        s = str(t).strip()
        if s and s not in clean_tags:
            clean_tags.append(s[:24])
    clean_tags = clean_tags[:MAX_TAGS]
    c = local_kb._conn()
    try:
        c.execute(
            """INSERT INTO kb_doc_ai (doc_id, summary, tags, model, created_by, created_at, updated_at)
               VALUES (?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT(doc_id) DO UPDATE SET
                   summary=excluded.summary,
                   tags=excluded.tags,
                   model=excluded.model,
                   updated_at=excluded.updated_at""",
            (doc_id, summary.strip(), json.dumps(clean_tags, ensure_ascii=False),
             model or "", username or "", now, now),
        )
        c.commit()
    finally:
        c.close()
    return {"summary": summary.strip(), "tags": clean_tags, "updated_at": now}


def build_doc_snapshot(doc_id: int) -> dict[str, Any]:
    doc = local_kb.doc_detail(doc_id)
    if not doc:
        raise ValueError("文档不存在")
    c = local_kb._conn()
    try:
        rows = c.execute(
            "SELECT ord, title, text FROM kb_chunks WHERE doc_id=? ORDER BY ord LIMIT ?",
            (doc_id, MAX_CHUNKS),
        ).fetchall()
        total_chunks = int(
            c.execute("SELECT COUNT(*) FROM kb_chunks WHERE doc_id=?", (doc_id,)).fetchone()[0]
        )
    finally:
        c.close()

    parts = []
    used = 0
    for r in rows:
        text = str(r["text"] or "").strip()
        if not text:
            continue
        title = str(r["title"] or "").strip()
        piece = (f"【{title}】\n" if title else "") + text
        if sum(len(p) for p in parts) + len(piece) > MAX_CHARS:
            break
        parts.append(piece)
        used += 1

    return {
        "doc_id": doc_id,
        "name": str(doc.get("name") or f"文档#{doc_id}"),
        "owner": str(doc.get("owner") or ""),
        "chunk_count": total_chunks,
        "used_chunks": used,
        "text": "\n\n".join(parts) or "（文档暂无可读切片）",
    }


def parse_ai_summary(text: str) -> tuple[str, list[str]]:
    raw = str(text or "").strip()
    if raw.startswith("```"):
        raw = raw.strip("`")
        if raw.lower().startswith("json"):
            raw = raw[4:].strip()
    try:
        start, end = raw.find("{"), raw.rfind("}")
        if start >= 0 and end > start:
            data = json.loads(raw[start:end + 1])
            summary = str(data.get("summary") or "").strip()
            tags = data.get("tags") or []
            if isinstance(tags, str):
                tags = [x.strip() for x in tags.replace("，", ",").split(",")]
            tags = [str(x).strip() for x in tags if str(x).strip()]
            if summary:
                return summary, tags[:MAX_TAGS]
    except Exception as e:  # noqa: BLE001
        logger.warning("[文库摘要] JSON 解析失败: %s", e)

    # 兜底：按“摘要：/标签：”两行解析
    summary, tags = "", []
    for line in raw.splitlines():
        s = line.strip()
        if s.startswith("摘要"):
            summary = s.split("：", 1)[-1].split(":", 1)[-1].strip()
        elif s.startswith("标签"):
            part = s.split("：", 1)[-1].split(":", 1)[-1]
            tags = [x.strip() for x in part.replace("，", ",").split(",") if x.strip()]
    return summary, tags[:MAX_TAGS]