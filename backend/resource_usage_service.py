# -*- coding: utf-8 -*-
"""资源浏览使用快照：只读聚合共享资源、浏览日志与知识点绑定。

对外只暴露 build_resource_usage_snapshot()；不写业务表、不调用模型。
"""
from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from backend.database import execute_query_dict, execute_query_one
from backend.logger import logger

TYPE_LABELS = {"html": "HTML", "download": "文件"}
MAX_LIST = 12


def _short(text: Any, limit: int = 48) -> str:
    s = str(text or "").strip()
    return s if len(s) <= limit else s[:limit] + "…"


def _scope_text(course_id: int, kp_id: int) -> str:
    try:
        if kp_id:
            row = execute_query_one(
                """SELECT kp.name AS kp_name, c.name AS course_name
                   FROM knowledge_points kp
                   JOIN chapters ch ON ch.id = kp.chapter_id
                   JOIN courses c ON c.id = ch.course_id
                   WHERE kp.id=?""",
                (kp_id,),
            )
            if row:
                return f"{row['course_name']} · {row['kp_name']}"
        if course_id:
            row = execute_query_one("SELECT name FROM courses WHERE id=?", (course_id,))
            if row:
                return f"{row['name']}（全部知识点）"
    except Exception as e:  # noqa: BLE001
        logger.warning("[资源诊断] 解析范围失败: %s", e)
    return "全部共享资源"


def _role_scope(user: dict[str, Any]) -> tuple[str, list[Any]]:
    role = int(user.get("role", 2))
    username = str(user.get("username") or "")
    not_self = (
        "NOT (s.share_scope='teacher'"
        " AND COALESCE(s.target_grade,'')=''"
        " AND COALESCE(s.target_class,'')=''"
        " AND s.target_users = s.owner_username)"
    )
    if role == 0:
        return not_self, []
    return f"s.owner_username=? AND {not_self}", [username]


def _scope_clause(course_id: int, kp_id: int) -> tuple[str, list[Any]]:
    if kp_id:
        return (
            " AND EXISTS (SELECT 1 FROM curriculum_bindings cb"
            " WHERE cb.resource_type IN ('html','download') AND cb.resource_id=s.id"
            " AND cb.knowledge_point_id=?)",
            [kp_id],
        )
    if course_id:
        return (
            " AND EXISTS (SELECT 1 FROM curriculum_bindings cb"
            " JOIN knowledge_points kp ON kp.id=cb.knowledge_point_id"
            " JOIN chapters ch ON ch.id=kp.chapter_id"
            " WHERE cb.resource_type IN ('html','download') AND cb.resource_id=s.id"
            " AND ch.course_id=?)",
            [course_id],
        )
    return "", []


def _kp_gaps(course_id: int, kp_id: int, cutoff: str) -> list[dict[str, Any]]:
    if not course_id and not kp_id:
        return []
    where = ["cb.resource_type IN ('html','download')"]
    params: list[Any] = [cutoff]
    if kp_id:
        where.append("kp.id=?")
        params.append(kp_id)
    elif course_id:
        where.append("ch.course_id=?")
        params.append(course_id)
    sql = f"""SELECT kp.id, kp.name,
                     COUNT(DISTINCT cb.id) AS bindings,
                     COUNT(v.id) AS views,
                     COUNT(DISTINCT v.student_username) AS viewers
              FROM curriculum_bindings cb
              JOIN knowledge_points kp ON kp.id=cb.knowledge_point_id
              JOIN chapters ch ON ch.id=kp.chapter_id
              LEFT JOIN resource_view_logs v
                     ON v.resource_type=cb.resource_type AND v.resource_id=cb.resource_id
                    AND v.viewed_at>=?
              WHERE {' AND '.join(where)}
              GROUP BY kp.id, kp.name
              ORDER BY views ASC, bindings DESC, kp.name"""
    try:
        rows = execute_query_dict(sql, tuple(params))
    except Exception as e:  # noqa: BLE001
        logger.warning("[资源诊断] 查询知识点缺口失败: %s", e)
        return []
    return [r for r in rows if int(r.get("bindings") or 0) > 0 and int(r.get("views") or 0) == 0]


def build_resource_usage_snapshot(user: dict[str, Any], days: int,
                                  course_id: int = 0, kp_id: int = 0) -> dict[str, Any]:
    days = max(1, min(int(days or 30), 90))
    cutoff = (datetime.now() - timedelta(days=days)).strftime("%Y-%m-%d %H:%M:%S")
    stale_cutoff = (datetime.now() - timedelta(days=14)).strftime("%Y-%m-%d %H:%M:%S")
    scope_text = _scope_text(course_id, kp_id)
    perm_sql, perm_params = _role_scope(user)
    scope_sql, scope_params = _scope_clause(course_id, kp_id)

    sql = f"""SELECT s.id, s.resource_type, s.file_name, s.owner_username,
                     COUNT(v.id) AS total_views,
                     COUNT(DISTINCT v.student_username) AS viewers,
                     MAX(v.viewed_at) AS last_view
              FROM shared_resources s
              LEFT JOIN resource_view_logs v
                     ON v.resource_type=s.resource_type AND v.resource_id=s.id
                    AND v.viewed_at>=?
              WHERE {perm_sql}{scope_sql}
              GROUP BY s.id, s.resource_type, s.file_name, s.owner_username
              ORDER BY total_views DESC, s.id DESC"""
    try:
        rows = execute_query_dict(sql, tuple([cutoff, *perm_params, *scope_params]))
    except Exception as e:  # noqa: BLE001
        logger.warning("[资源诊断] 查询资源浏览失败: %s", e)
        rows = []

    active_row = execute_query_one(
        """SELECT COUNT(DISTINCT l.username) AS c
           FROM login_logs l JOIN users u ON u.username=l.username
           WHERE u.role=2 AND l.login_time>=?""",
        (cutoff,),
    )
    active_students = int((active_row or {}).get("c") or 0)

    resources: list[dict[str, Any]] = []
    for r in rows:
        typ = str(r.get("resource_type") or "")
        resources.append({
            "id": r.get("id"),
            "name": _short(r.get("file_name") or f"资源#{r.get('id')}"),
            "type": TYPE_LABELS.get(typ, typ or "其他"),
            "owner": str(r.get("owner_username") or ""),
            "views": int(r.get("total_views") or 0),
            "viewers": int(r.get("viewers") or 0),
            "last_view": str(r.get("last_view") or ""),
        })

    resource_count = len(resources)
    viewed_count = sum(1 for r in resources if r["views"] > 0)
    zero_count = resource_count - viewed_count
    total_views = sum(r["views"] for r in resources)
    per_capita = round(total_views / active_students, 1) if active_students else 0.0

    hot = sorted([r for r in resources if r["viewers"] > 0],
                 key=lambda r: (-r["viewers"], -r["views"], r["name"]))[:5]
    cold = sorted([r for r in resources if r["views"] == 0],
                  key=lambda r: (r["type"], r["name"]))[:MAX_LIST]
    low = sorted(
        [r for r in resources
         if r["viewers"] > 0 and active_students > 0
         and r["viewers"] * 100.0 / active_students <= 10],
        key=lambda r: (r["viewers"], r["name"]),
    )[:MAX_LIST]
    stale = sorted(
        [r for r in resources if r["last_view"] and r["last_view"] < stale_cutoff],
        key=lambda r: (r["last_view"], r["name"]),
    )[:MAX_LIST]
    gaps = _kp_gaps(course_id, kp_id, cutoff)[:MAX_LIST]

    quality_note = ""
    if active_students <= 0:
        quality_note = "同期没有学生登录记录，触达率没有参考意义；请换更长周期或确认学生账号是否活跃。"
    elif resource_count and zero_count * 3 >= resource_count:
        quality_note = (
            f"{zero_count}/{resource_count} 个资源无人浏览，"
            "可能为测试数据、共享范围设置过窄或资源刚上传；结论仅供参考。"
        )

    return {
        "scope_text": scope_text,
        "days": days,
        "resource_count": resource_count,
        "viewed_count": viewed_count,
        "zero_count": zero_count,
        "active_students": active_students,
        "total_views": total_views,
        "per_capita": per_capita,
        "hot": hot,
        "cold": cold,
        "low": low,
        "stale": stale,
        "gaps": gaps,
        "quality_note": quality_note,
        "sources": [
            {"name": "共享资源", "count": resource_count},
            {"name": "浏览记录", "count": total_views},
            {"name": "活跃学生", "count": active_students},
        ],
        "tables": [
            {
                "heading": "冷资源（零浏览）",
                "columns": ["资源", "类型", "所有者"],
                "rows": [[r["name"], r["type"], r["owner"] or "-"] for r in cold],
            },
            {
                "heading": "低触达资源",
                "columns": ["资源", "浏览人数", "触达率", "最近浏览"],
                "rows": [
                    [r["name"], r["viewers"],
                     f"{round(r['viewers'] * 100.0 / active_students, 1)}%" if active_students else "-",
                     r["last_view"] or "-"]
                    for r in low
                ],
            },
            {
                "heading": "知识点资源缺口",
                "columns": ["知识点", "绑定资源数", "浏览人次"],
                "rows": [[g["name"], g["bindings"], g["views"]] for g in gaps],
            },
        ],
    }