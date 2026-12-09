# -*- coding: utf-8 -*-
"""通知摘要快照：只读聚合当前用户的通知，不改变已读状态。"""
from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from backend.database import execute_query_dict
from backend.logger import logger

TYPE_LABELS = {
    "exam": "考试",
    "score": "成绩/积分",
    "task": "任务",
    "success": "教师认可",
    "rollcall": "点名",
    "share": "资源共享",
    "info": "系统消息",
    "lesson": "课堂清单",
    "badge_unlock": "徽章解锁",
    "title_upgrade": "称号升级",
    "care": "关怀提醒",
    "system": "系统",
}

MAX_ITEMS = 40


def _short(text: Any, limit: int) -> str:
    s = str(text or "").replace("\n", " ").strip()
    return s if len(s) <= limit else s[:limit] + "…"


def build_notification_snapshot(username: str, days: int = 7,
                                unread_only: bool = False) -> dict[str, Any]:
    days = max(1, min(int(days or 7), 30))
    cutoff = (datetime.now() - timedelta(days=days)).strftime("%Y-%m-%d %H:%M:%S")
    conds = ["recipient_username=?", "created_at>=?"]
    params: list[Any] = [username, cutoff]
    if unread_only:
        conds.append("is_read=0")
    where = " AND ".join(conds)

    try:
        count_rows = execute_query_dict(
            f"""SELECT type, COUNT(*) AS c,
                       SUM(CASE WHEN is_read=0 THEN 1 ELSE 0 END) AS unread
                FROM notifications WHERE {where}
                GROUP BY type ORDER BY c DESC""",
            tuple(params),
        )
    except Exception as e:  # noqa: BLE001
        logger.warning("[通知摘要] 统计失败: %s", e)
        count_rows = []

    total = sum(int(r.get("c") or 0) for r in count_rows)
    unread = sum(int(r.get("unread") or 0) for r in count_rows)

    try:
        rows = execute_query_dict(
            f"""SELECT id, type, title, content, is_read, created_at
                FROM notifications WHERE {where}
                ORDER BY is_read ASC, created_at DESC LIMIT ?""",
            tuple(params + [MAX_ITEMS]),
        )
    except Exception as e:  # noqa: BLE001
        logger.warning("[通知摘要] 查询列表失败: %s", e)
        rows = []

    items = []
    for r in rows:
        typ = str(r.get("type") or "")
        items.append({
            "type": typ,
            "type_label": TYPE_LABELS.get(typ, typ or "其他"),
            "title": _short(r.get("title"), 80),
            "content": _short(r.get("content"), 160),
            "is_read": bool(r.get("is_read")),
            "created_at": str(r.get("created_at") or ""),
        })

    return {
        "days": days,
        "unread_only": bool(unread_only),
        "total": total,
        "unread": unread,
        "by_type": [
            {"type": r.get("type") or "", "label": TYPE_LABELS.get(str(r.get("type") or ""), str(r.get("type") or "")),
             "count": int(r.get("c") or 0), "unread": int(r.get("unread") or 0)}
            for r in count_rows
        ],
        "items": items,
        "sources": [{"name": "通知", "count": total}, {"name": "未读", "count": unread}],
    }