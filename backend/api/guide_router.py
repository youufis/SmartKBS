# -*- coding: utf-8 -*-
"""平台向导 API：功能目录、问答、反馈与埋点。

设计约束
--------
· 目录与语料都在本地，问答默认零 token、零外网；
· 目录在后端按角色裁剪，前端拿不到无权角色的入口；
· 所有提问/点击落到 guide_events，用于补语料与评估效果；
· 总开关 GUIDE_ENABLED=false 时前端隐藏入口，接口仍可用（便于灰度回滚）。
"""
from __future__ import annotations

import json
import time
from typing import Any

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel, Field

from backend.api.config_router import get_config_value
from backend.api.dependencies import get_current_user
from backend.database import execute_insert_update, execute_query_dict, get_connection
from backend.guide_index import get_index, role_name
from backend.logger import logger

router = APIRouter()

_TABLE_READY = False
_RATE: dict[str, tuple[str, int]] = {}   # username -> (yyyymmdd, count)


def _ensure_table() -> None:
    global _TABLE_READY
    if _TABLE_READY:
        return
    with get_connection() as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS guide_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ts REAL NOT NULL,
                username TEXT NOT NULL,
                role TEXT NOT NULL,
                event TEXT NOT NULL,
                question TEXT NOT NULL DEFAULT '',
                path TEXT NOT NULL DEFAULT '',
                mode TEXT NOT NULL DEFAULT '',
                result_id TEXT NOT NULL DEFAULT '',
                confidence REAL NOT NULL DEFAULT 0,
                meta TEXT NOT NULL DEFAULT ''
            )
            """
        )
        conn.execute("CREATE INDEX IF NOT EXISTS idx_guide_events_ts ON guide_events(ts)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_guide_events_user ON guide_events(username, ts)")
        conn.commit()
    _TABLE_READY = True


def _event(username: str, role: str, event: str, **kw: Any) -> None:
    try:
        _ensure_table()
        execute_insert_update(
            """INSERT INTO guide_events
               (ts, username, role, event, question, path, mode, result_id, confidence, meta)
               VALUES (?,?,?,?,?,?,?,?,?,?)""",
            (
                time.time(), username, role, event,
                str(kw.get("question") or "")[:500],
                str(kw.get("path") or "")[:200],
                str(kw.get("mode") or "")[:32],
                str(kw.get("result_id") or "")[:120],
                float(kw.get("confidence") or 0),
                json.dumps(kw.get("meta") or {}, ensure_ascii=False)[:1000],
            ),
        )
    except Exception as exc:  # noqa: BLE001 - 埋点失败不能影响问答
        logger.warning(f"[guide] 事件写入失败 event={event}: {exc}")


def _today() -> str:
    return time.strftime("%Y%m%d")


def _flag(key: str, default: bool) -> bool:
    value = get_config_value(key, default)
    if isinstance(value, str):
        return value.strip().lower() not in ("0", "false", "no", "off", "")
    return bool(value)


def _enabled() -> bool:
    return _flag("GUIDE_ENABLED", True)


def _limit(role: str) -> int:
    default = 60 if role == "student" else 300
    key = "GUIDE_DAILY_LIMIT_STUDENT" if role == "student" else "GUIDE_DAILY_LIMIT_TEACHER"
    try:
        return int(get_config_value(key, default) or default)
    except (TypeError, ValueError):
        return default


def _rate_ok(username: str, role: str) -> bool:
    day = _today()
    cur_day, count = _RATE.get(username, (day, 0))
    if cur_day != day:
        count = 0
    if count >= _limit(role):
        return False
    _RATE[username] = (day, count + 1)
    if len(_RATE) > 5000:          # 防止长期运行内存无上限
        for k in list(_RATE)[:1000]:
            _RATE.pop(k, None)
    return True


class AskBody(BaseModel):
    question: str = Field(min_length=1, max_length=300)
    path: str = ""
    locale: str = "zh-CN"
    context_id: str = ""          # 上一轮结果 id，预留给追问


class FeedbackBody(BaseModel):
    event: str = "feedback"                 # click | navigate | feedback | open | handoff
    question: str = ""
    path: str = ""
    mode: str = ""
    result_id: str = ""
    confidence: float = 0
    rating: int | None = None               # 1 = 👍, -1 = 👎
    comment: str = ""


@router.get("/status", summary="向导开关与索引状态")
async def guide_status(request: Request):
    user = get_current_user(request)
    idx = get_index()
    return {
        "enabled": _enabled(),
        "llm_enabled": _flag("GUIDE_LLM_ENABLED", False),
        "features": len(idx.features),
        "docs": len(idx.docs),
        "loaded_at": idx.loaded_at,
        "role": role_name(user.get("role")),
    }


@router.get("/catalog", summary="按角色获取功能目录")
async def guide_catalog(request: Request):
    user = get_current_user(request)
    if not _enabled():
        raise HTTPException(status_code=404, detail="平台向导未启用")
    return get_index().catalog(user.get("role"))


@router.get("/suggest", summary="输入联想（本地检索，不写事件）")
async def guide_suggest(request: Request, q: str = Query(..., min_length=1, max_length=100)):
    user = get_current_user(request)
    if not _enabled():
        raise HTTPException(status_code=404, detail="平台向导未启用")
    idx = get_index()
    role = role_name(user.get("role"))
    res = idx.search(q, role, None, limit=6)
    return {
        "query": res.get("query", ""),
        "intent": res.get("intent", ""),
        "features": [idx._feature_payload(f, role, "zh-CN") for _, f in res["features"]],
        "docs": [{"id": d["id"], "title": d["title"], "feature": d.get("feature", ""),
                  "type": d.get("type", "")} for _, d in res["docs"]],
    }


@router.get("/suggestions", summary="按角色/当前页给热门问题与本页入口")
async def guide_suggestions(request: Request, path: str = ""):
    user = get_current_user(request)
    if not _enabled():
        raise HTTPException(status_code=404, detail="平台向导未启用")
    return get_index().suggestions(user.get("role"), path)


@router.post("/ask", summary="平台使用问答（本地检索，零 token）")
async def guide_ask(body: AskBody, request: Request):
    user = get_current_user(request)
    if not _enabled():
        raise HTTPException(status_code=404, detail="平台向导未启用")
    if not _rate_ok(str(user.get("username") or ""), role_name(user.get("role"))):
        raise HTTPException(status_code=429, detail="今天的提问次数已达上限，请明天再试或直接浏览菜单")

    started = time.perf_counter()
    try:
        result = get_index().answer(body.question, user.get("role"), body.path, body.locale)
    except Exception as exc:  # noqa: BLE001
        logger.exception(f"[guide] 问答失败: {exc}")
        raise HTTPException(status_code=500, detail="向导暂时不可用，请稍后再试") from exc

    elapsed = int((time.perf_counter() - started) * 1000)
    result["elapsed_ms"] = elapsed
    _event(
        str(user.get("username") or ""), role_name(user.get("role")), "ask",
        question=body.question, path=body.path, mode=result.get("mode"),
        result_id=(result.get("sources") or [{}])[0].get("id", "") if result.get("sources") else "",
        confidence=result.get("confidence"),
        meta={"intent": result.get("intent"), "ms": elapsed, "reason": result.get("reason", "")},
    )
    return result


@router.post("/feedback", summary="向导点击/反馈埋点")
async def guide_feedback(body: FeedbackBody, request: Request):
    user = get_current_user(request)
    _event(
        str(user.get("username") or ""), role_name(user.get("role")), body.event or "feedback",
        question=body.question, path=body.path, mode=body.mode,
        result_id=body.result_id, confidence=body.confidence,
        meta={"rating": body.rating, "comment": body.comment[:300]},
    )
    return {"ok": True}


@router.get("/admin/unanswered", summary="未命中的问题（内容运营用）")
async def guide_unanswered(request: Request, days: int = Query(7, ge=1, le=90),
                           limit: int = Query(50, ge=1, le=200)):
    user = get_current_user(request)
    if role_name(user.get("role")) != "admin":
        raise HTTPException(status_code=403, detail="仅管理员可查看")
    _ensure_table()
    since = time.time() - days * 86400
    rows = execute_query_dict(
        """SELECT question, role, COUNT(*) AS n, MAX(ts) AS last_ts, MAX(meta) AS meta
           FROM guide_events
           WHERE event='ask' AND (mode='none' OR mode='')
             AND ts >= ? AND question <> ''
           GROUP BY question, role
           ORDER BY n DESC, last_ts DESC
           LIMIT ?""",
        (since, limit * 3),
    )
    items = []
    idx = get_index()
    for row in rows:
        meta = str(row.pop("meta", "") or "")
        if '"reason": "permission"' in meta:
            continue  # 权限问题不是语料缺口，不进内容待办
        # 兼容旧事件：按提问角色重跑一次，权限不足的也不进内容待办
        try:
            probe = idx.answer(row.get("question", ""), row.get("role", ""))
            if probe.get("mode") == "none" and probe.get("reason") == "permission":
                continue
        except Exception:  # noqa: BLE001
            pass
        items.append(row)
        if len(items) >= limit:
            break
    return {"days": days, "items": items}