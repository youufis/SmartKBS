# -*- coding: utf-8 -*-
"""试卷评讲 API：一场考试/练习/测验一份，直接开讲。

路由前缀 /api/reviews。核心流程：
  POST /            点评讲 -> ensure + 自动选题 + 直接返回可讲数据
  GET  /{id}        大屏按题读
  PUT  /{id}        改模式/状态/题目 include/已讲/备注
  POST /{id}/reselect  重新按快速/完整模式选题（保留讲稿与备注）
  POST /{id}/ai     选中题异步生成 AI 讲评卡（按题缓存，跨班复用）
  GET  /{id}/export.docx  教师版讲评稿
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import re
from datetime import datetime
from typing import Any

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel

from backend.api.ai_service import call_ai_async
from backend.api.chat_router import get_api_keys
from backend.api.config_router import get_config_value
from backend.api.dependencies import get_current_user
from backend.ai_budget import budget
from backend.ai_json import try_parse
from backend.ai_report_cache import docx_response, get_latest_report, save_report
from backend.ai_task_manager import task_manager
from backend.database import (
    execute_insert_update,
    execute_query,
    execute_query_dict,
    execute_query_one,
)
from backend.logger import logger
from backend.prompts import apply_skills, build_ai_role
from backend.prompts.review import PAPER_REVIEW_CARD_PROMPT
from backend.question_labels import question_type_label
from backend.question_search import query_bank_questions
from backend import classroom_live as clive
from backend.review_source import (
    SOURCE_LABELS,
    build_review_items,
    load_review_paper,
    select_review_questions,
)

router = APIRouter()

_READY = False


# ── 表结构（懒建，兼容老库） ──────────────────────────────────────────────

def _ensure_table() -> None:
    global _READY
    if _READY:
        return
    execute_insert_update(
        """CREATE TABLE IF NOT EXISTS paper_reviews (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            source_type TEXT NOT NULL,
            source_id INTEGER NOT NULL,
            class_scope TEXT DEFAULT '',
            title TEXT NOT NULL,
            subject TEXT DEFAULT '',
            grade TEXT DEFAULT '',
            teacher_username TEXT NOT NULL,
            status TEXT DEFAULT 'draft',
            mode TEXT DEFAULT 'quick',
            items_json TEXT NOT NULL,
            meta_json TEXT DEFAULT '{}',
            summary_md TEXT DEFAULT '',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            started_at TEXT DEFAULT '',
            finished_at TEXT DEFAULT ''
        )"""
    )
    try:
        cols = {str(row[1]) for row in execute_query("PRAGMA table_info(paper_reviews)")}
        if "meta_json" not in cols:
            execute_insert_update("ALTER TABLE paper_reviews ADD COLUMN meta_json TEXT DEFAULT '{}'")
    except Exception:
        pass
    try:
        execute_insert_update("CREATE INDEX IF NOT EXISTS idx_pr_source ON paper_reviews(source_type, source_id)")
        execute_insert_update("CREATE INDEX IF NOT EXISTS idx_pr_teacher ON paper_reviews(teacher_username, updated_at)")
        execute_insert_update("CREATE INDEX IF NOT EXISTS idx_pr_updated ON paper_reviews(updated_at)")
    except Exception:
        pass
    _READY = True


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


# ── 基础读写 ──────────────────────────────────────────────────────────────

def _items(row: dict[str, Any]) -> list[dict[str, Any]]:
    try:
        data = json.loads(row.get("items_json") or "[]")
    except (json.JSONDecodeError, TypeError):
        data = []
    return data if isinstance(data, list) else []


def _meta(row: dict[str, Any]) -> dict[str, Any]:
    try:
        data = json.loads(row.get("meta_json") or "{}")
    except (json.JSONDecodeError, TypeError):
        data = {}
    return data if isinstance(data, dict) else {}


def _row(review_id: int) -> dict[str, Any]:
    _ensure_table()
    row = execute_query_one("SELECT * FROM paper_reviews WHERE id=?", (review_id,))
    if not row:
        raise HTTPException(status_code=404, detail="评讲不存在")
    return row


def _payload(row: dict[str, Any]) -> dict[str, Any]:
    items = _items(row)
    meta = _meta(row)
    return {
        "id": row.get("id"),
        "source_type": row.get("source_type"),
        "source_id": row.get("source_id"),
        "source_label": SOURCE_LABELS.get(row.get("source_type") or "", row.get("source_type") or ""),
        "class_scope": row.get("class_scope") or "",
        "title": row.get("title") or "",
        "subject": row.get("subject") or "",
        "grade": row.get("grade") or "",
        "status": row.get("status") or "draft",
        "mode": row.get("mode") or "quick",
        "teacher_username": row.get("teacher_username") or "",
        "created_at": row.get("created_at") or "",
        "updated_at": row.get("updated_at") or "",
        "started_at": row.get("started_at") or "",
        "finished_at": row.get("finished_at") or "",
        "summary_md": row.get("summary_md") or "",
        "items": items,
        "included_count": sum(1 for item in items if item.get("included")),
        "stats": meta.get("stats") or {},
        "weak_points": meta.get("weak_points") or [],
        "classes": meta.get("classes") or [],
        "total_score": meta.get("total_score") or 0,
        "pass_score": meta.get("pass_score") or 60,
    }


def _save(row: dict[str, Any], *, items: list[dict[str, Any]] | None = None,
          meta: dict[str, Any] | None = None, **fields: Any) -> None:
    values: dict[str, Any] = {
        "title": row.get("title") or "",
        "status": row.get("status") or "draft",
        "mode": row.get("mode") or "quick",
        "items_json": row.get("items_json") or "[]",
        "meta_json": row.get("meta_json") or "{}",
        "summary_md": row.get("summary_md") or "",
        "started_at": row.get("started_at") or "",
        "finished_at": row.get("finished_at") or "",
        "updated_at": _now(),
    }
    if items is not None:
        values["items_json"] = json.dumps(items, ensure_ascii=False)
    if meta is not None:
        values["meta_json"] = json.dumps(meta, ensure_ascii=False)
    for key in ("title", "status", "mode", "summary_md", "started_at", "finished_at"):
        if key in fields and fields[key] is not None:
            values[key] = fields[key]
    if values["status"] == "live" and not values["started_at"]:
        values["started_at"] = _now()
    if values["status"] == "done" and not values["finished_at"]:
        values["finished_at"] = _now()
    execute_insert_update(
        """UPDATE paper_reviews SET title=?, status=?, mode=?, items_json=?, meta_json=?,
               summary_md=?, started_at=?, finished_at=?, updated_at=? WHERE id=?""",
        (values["title"], values["status"], values["mode"], values["items_json"],
         values["meta_json"], values["summary_md"], values["started_at"], values["finished_at"],
         values["updated_at"], row["id"]),
    )


# ── 学生端课堂实况（只读）· 教师评讲直播快照 ───────────────────────────────
# 评讲大屏的本地揭示状态（看数据/公布答案/解析/变式/黑屏）由前端同步到频道；
# 学生端频道payload由这里统一按白名单构造，没点“公布答案”时答案/解析绝不下发。

_REVIEW_LETTERS = "ABCDEFGHIJKLMNOPQRSTUVWXYZ"


def _review_opt_text(value: Any) -> str:
    return re.sub(r"^[A-Za-z][.、．]\s*", "", str(value or "").strip())


def _review_option_entries(snap: dict[str, Any]) -> list[dict[str, str]]:
    raw = snap.get("options")
    if isinstance(raw, dict):
        return [{"key": str(k), "text": _review_opt_text(raw[k])}
                for k in sorted(raw.keys(), key=lambda x: str(x))]
    if isinstance(raw, list):
        return [{"key": _REVIEW_LETTERS[i] if i < len(_REVIEW_LETTERS) else str(i + 1),
                 "text": _review_opt_text(text)} for i, text in enumerate(raw)]
    return []


def _review_live_question(item: dict[str, Any]) -> dict[str, Any]:
    snap = item.get("snapshot") if isinstance(item.get("snapshot"), dict) else {}
    return {
        "question_key": str(item.get("question_key") or ""),
        "type": str(snap.get("type") or ""),
        "text": str(snap.get("text") or ""),
        "score": snap.get("score") if snap.get("score") is not None else 0,
        "options": _review_option_entries(snap),
        "knowledge_points": str(snap.get("knowledge_points") or ""),
        "difficulty": str(snap.get("difficulty") or ""),
        "svg_content": str(snap.get("svg_content") or ""),
        "has_svg": int(snap.get("has_svg") or 0),
        "media_files": snap.get("media_files") or "",
        "media_placeholders": snap.get("media_placeholders") or "",
    }


def _review_live_data(stats: Any) -> dict[str, Any]:
    st = stats if isinstance(stats, dict) else {}
    option_stats = st.get("option_stats") if isinstance(st.get("option_stats"), dict) else {}
    wrong_answers = []
    for w in (st.get("wrong_answers") if isinstance(st.get("wrong_answers"), list) else [])[:6]:
        if isinstance(w, dict):
            wrong_answers.append({"answer": str(w.get("answer") or ""), "count": int(w.get("count") or 0)})
    clusters = []
    for c in (st.get("answer_clusters") if isinstance(st.get("answer_clusters"), list) else [])[:8]:
        if isinstance(c, dict):
            clusters.append({"answer": str(c.get("answer") or ""), "count": int(c.get("count") or 0)})
    return {
        "correct_rate": float(st.get("correct_rate") or 0),
        "correct_count": int(st.get("correct_count") or 0),
        "total_count": int(st.get("total_count") or 0),
        "submitted_count": int(st.get("submitted_count") or 0),
        "pending_count": int(st.get("pending_count") or 0),
        "wrong_count": int(st.get("wrong_count") or 0),
        "option_stats": {str(k): int(v or 0) for k, v in option_stats.items()},
        "wrong_answers": wrong_answers,
        "answer_clusters": clusters,
    }


def _review_live_explain(item: dict[str, Any]) -> dict[str, Any]:
    snap = item.get("snapshot") if isinstance(item.get("snapshot"), dict) else {}
    ai_raw = item.get("ai") if isinstance(item.get("ai"), dict) else {}
    steps = ai_raw.get("teaching_steps") if isinstance(ai_raw.get("teaching_steps"), list) else []
    boards = ai_raw.get("board_notes") if isinstance(ai_raw.get("board_notes"), list) else []
    return {
        "explanation": str(snap.get("explanation") or ""),
        "ai": {
            "diagnosis": str(ai_raw.get("diagnosis") or ""),
            "teaching_steps": [str(x) for x in steps[:6] if str(x).strip()],
            "key_question": str(ai_raw.get("key_question") or ""),
            "board_notes": [str(x) for x in boards[:6] if str(x).strip()],
        },
        "teacher_note": str(item.get("teacher_note") or ""),
    }


def _review_live_variants(raw_variants: Any, revealed_map: Any) -> list[dict[str, Any]]:
    if not isinstance(raw_variants, list):
        return []
    revealed_map = revealed_map if isinstance(revealed_map, dict) else {}
    out: list[dict[str, Any]] = []
    for v in raw_variants[:8]:
        if not isinstance(v, dict):
            continue
        vid = str(v.get("id") or "").strip()
        if not vid:
            continue
        revealed = bool(revealed_map.get(vid))
        row = {
            "id": vid,
            "type": str(v.get("type") or ""),
            "knowledge_points": str(v.get("knowledge_points") or ""),
            "question_text": str(v.get("question_text") or ""),
            "revealed": revealed,
        }
        if revealed:
            row["correct_answer"] = str(v.get("correct_answer") or "")
        out.append(row)
    return out


def _build_review_live_state(
    row: dict[str, Any], *, current: int = 0, show_data: bool = False,
    show_answer: bool = False, show_explain: bool = False, show_variant: bool = False,
    blank: bool = False, variants: Any = None, revealed_variants: Any = None,
    ended: bool = False,
) -> dict[str, Any]:
    items = [x for x in _items(row) if x.get("included")]
    total = len(items)
    cur = max(0, min(int(current or 0), total - 1)) if total else 0
    item = items[cur] if total else None
    base: dict[str, Any] = {
        "review_id": int(row.get("id") or 0),
        "source_type": str(row.get("source_type") or ""),
        "source_label": str(SOURCE_LABELS.get(row.get("source_type") or "", row.get("source_type") or "")),
        "title": str(row.get("title") or ""),
        "subject": str(row.get("subject") or ""),
        "grade": str(row.get("grade") or ""),
        "class_scope": str(row.get("class_scope") or ""),
        "mode": str(row.get("mode") or "quick"),
        "teacher_name": clive.display_name(row.get("teacher_username") or ""),
        "current": cur,
        "total": total,
        "ended": bool(ended),
        "blank": bool(blank),
    }
    if ended or blank or not item:
        return {**base, "question": None, "taught": False, "show_data": False,
                "show_answer": False, "show_explain": False, "show_variant": False,
                "data": None, "answer": None, "explain": None, "variants": []}
    snap = item.get("snapshot") if isinstance(item.get("snapshot"), dict) else {}
    state: dict[str, Any] = {
        **base,
        "question": _review_live_question(item),
        "taught": bool(item.get("taught_at")),
        "show_data": bool(show_data),
        "show_answer": bool(show_answer),
        "show_explain": bool(show_explain),
        "show_variant": bool(show_variant),
        "data": None,
        "answer": None,
        "explain": None,
        "variants": [],
    }
    if show_data:
        state["data"] = _review_live_data(item.get("stats"))
    if show_answer:
        state["answer"] = str(snap.get("answer") or "")
    if show_explain:
        state["explain"] = _review_live_explain(item)
    if show_variant:
        state["variants"] = _review_live_variants(variants, revealed_variants)
    return state


def build_review_live_public_state(channel: dict[str, Any], raw: Any, now: float) -> dict[str, Any] | None:
    """频道里存的已经是白名单结构；结束态冻结快照直接原样返回。"""
    raw = raw if isinstance(raw, dict) else {}
    if raw.get("frozen") and isinstance(raw.get("state"), dict):
        return raw["state"]
    return raw if raw.get("source_type") or raw.get("title") else None


def classroom_live_start(review_id: int, user: dict[str, Any]) -> dict[str, Any] | None:
    row = _row(int(review_id))
    _assert_manage(row, user)
    cls = str(row.get("class_scope") or "").strip()
    if not cls:
        raise HTTPException(status_code=400, detail="请先按班级开始评讲")
    state = _build_review_live_state(row, current=0)
    return clive.publish_channel(
        clive.ACTIVITY_REVIEW, int(row["id"]),
        teacher_username=str(row.get("teacher_username") or ""),
        grade=str(row.get("grade") or ""), class_name=cls,
        subject=str(row.get("subject") or ""), topic=str(row.get("title") or ""),
        state=state,
    )


def classroom_live_sync(review_id: int, user: dict[str, Any], body: dict[str, Any]) -> bool:
    row = _row(int(review_id))
    _assert_manage(row, user)
    if not str(row.get("class_scope") or "").strip():
        return False
    try:
        current = int(body.get("current") or 0)
    except (TypeError, ValueError):
        current = 0
    state = _build_review_live_state(
        row, current=current,
        show_data=bool(body.get("show_data")),
        show_answer=bool(body.get("show_answer")),
        show_explain=bool(body.get("show_explain")),
        show_variant=bool(body.get("show_variant")),
        blank=bool(body.get("blank")),
        variants=body.get("variants"),
        revealed_variants=body.get("revealed_variants"),
    )
    return bool(clive.update_live_state(clive.ACTIVITY_REVIEW, int(row["id"]), state))


def classroom_live_finish(review_id: int, user: dict[str, Any]) -> bool:
    row = _row(int(review_id))
    _assert_manage(row, user)
    ch = clive.get_channel(clive.ACTIVITY_REVIEW, int(row["id"]))
    if not ch or ch.get("status") != clive.STATUS_LIVE:
        return False
    raw = clive.decode_json(ch.get("state_json"), {})
    public = build_review_live_public_state(ch, raw, clive.now_ts()) or {}
    final = {
        k: public.get(k) for k in (
            "review_id", "source_type", "source_label", "title", "subject", "grade",
            "class_scope", "mode", "teacher_name", "current", "total",
        )
    }
    final.update({
        "ended": True, "blank": False, "question": None, "taught": False,
        "show_data": False, "show_answer": False, "show_explain": False,
        "show_variant": False, "data": None, "answer": None, "explain": None,
        "variants": [],
    })
    return clive.finalize_channel(clive.ACTIVITY_REVIEW, int(row["id"]), final)


# ── 权限 ──────────────────────────────────────────────────────────────────

def _assert_manage(row: dict[str, Any], user: dict[str, Any]) -> None:
    if int(user.get("role", 2)) == 0:
        return
    if str(row.get("teacher_username") or "") != str(user.get("username") or ""):
        raise HTTPException(status_code=403, detail="只有评讲创建者或管理员可操作")


def _paper(source_type: str, source_id: int, class_scope: str = "") -> dict[str, Any]:
    try:
        return load_review_paper(source_type, source_id, class_scope)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


def _assert_source(paper: dict[str, Any], user: dict[str, Any]) -> None:
    if paper.get("source") == "wrong_book":
        raise HTTPException(status_code=400, detail="错题巩固练习不参与评讲")
    if int(user.get("role", 2)) == 0:
        return
    if str(paper.get("creator_username") or "") != str(user.get("username") or ""):
        raise HTTPException(status_code=403, detail="只能对自己创建的活动发起评讲")


def _enabled() -> bool:
    try:
        return bool(get_config_value("PAPER_REVIEW_ENABLED", True))
    except Exception:
        return True


def _counts() -> tuple[int, int, int, int]:
    try:
        quick = max(1, min(12, int(get_config_value("PAPER_REVIEW_QUICK_COUNT", 3) or 3)))
    except (TypeError, ValueError):
        quick = 3
    try:
        full = max(3, min(12, int(get_config_value("PAPER_REVIEW_FULL_COUNT", 8) or 8)))
    except (TypeError, ValueError):
        full = 8
    try:
        kp_cap = max(1, min(5, int(get_config_value("PAPER_REVIEW_KP_CAP", 2) or 2)))
    except (TypeError, ValueError):
        kp_cap = 2
    try:
        ai_max = max(1, min(30, int(get_config_value("PAPER_REVIEW_AI_MAX", 10) or 10)))
    except (TypeError, ValueError):
        ai_max = 10
    return quick, full, kp_cap, ai_max


def _mode_count(mode: str) -> int:
    quick, full, _kp, _ai = _counts()
    return full if (mode or "").strip() == "full" else quick


def _existing(source_type: str, source_id: int, class_scope: str, teacher: str) -> dict[str, Any] | None:
    _ensure_table()
    return execute_query_one(
        """SELECT * FROM paper_reviews
           WHERE source_type=? AND source_id=? AND class_scope=? AND teacher_username=?
           ORDER BY id DESC LIMIT 1""",
        (source_type, source_id, class_scope or "", teacher or ""),
    )


def _graded_signal(paper: dict[str, Any]) -> int:
    """可开讲信号：优先看逐题已判人数，避免主观题批改中把整场判成 0 样本。"""
    q_max = max((int((q.get("stats") or {}).get("total_count") or 0)
                 for q in (paper.get("questions") or [])), default=0)
    return max(int((paper.get("stats") or {}).get("graded_count") or 0), q_max)


def _meta_from_paper(paper: dict[str, Any]) -> dict[str, Any]:
    return {
        "stats": paper.get("stats") or {},
        "weak_points": paper.get("weak_points") or [],
        "classes": paper.get("classes") or [],
        "total_score": paper.get("total_score") or 0,
        "pass_score": paper.get("pass_score") or 60,
        "expected_count": paper.get("expected_count") or 0,
    }


def _display_class(grade_name: str, class_name: str, display_name: str = "") -> str:
    disp = str(display_name or "").strip()
    if disp:
        return disp
    name = str(class_name or "").strip()
    if not name:
        return ""
    if "班" not in name:
        name += "班"
    return f"{grade_name or ''}{name}"


def _scope_options(user: dict[str, Any]) -> list[dict[str, Any]]:
    """评讲班级的可选范围：教师按任教关系，管理员全部班级。"""
    role = int(user.get("role", 2))
    groups: dict[int, dict[str, Any]] = {}
    order: list[int] = []

    def add(grade_id: int, grade_name: str, class_name: str, display_name: str = "") -> None:
        cls = _display_class(grade_name, class_name, display_name)
        if not cls:
            return
        if grade_id not in groups:
            groups[grade_id] = {"grade_id": grade_id, "grade": grade_name or "", "classes": []}
            order.append(grade_id)
        if cls not in groups[grade_id]["classes"]:
            groups[grade_id]["classes"].append(cls)

    if role == 0:
        rows = execute_query_dict(
            """SELECT g.id AS grade_id, g.name AS grade_name,
                      c.id AS class_id, c.name AS class_name, c.display_name
               FROM grades g JOIN classes c ON c.grade_id = g.id
               ORDER BY g.sort_order, c.sort_order, c.id"""
        )
        for row in rows:
            add(int(row.get("grade_id") or 0), str(row.get("grade_name") or ""),
                str(row.get("class_name") or ""), str(row.get("display_name") or ""))
    else:
        from backend.permission_service import get_all_classes, get_teacher_assignments
        rows = get_teacher_assignments(str(user.get("username") or ""))
        for row in rows:
            gid = int(row.get("grade_id") or 0)
            gname = str(row.get("grade_name") or "")
            if row.get("class_id") is None:
                for cls in get_all_classes(gid):
                    add(gid, gname, str(cls.get("name") or ""), str(cls.get("display_name") or ""))
            else:
                add(gid, gname, str(row.get("class_name") or ""),
                    str(row.get("class_display_name") or ""))
        # 老账号可能只有 users.grade / users.class 两条竖线，没有 teacher_assignments
        if not order and (user.get("grade") or user.get("class")):
            gname = str(user.get("grade") or "")
            add(0, gname, str(user.get("class") or ""))
    return [groups[gid] for gid in order if groups[gid]["classes"]]


def _assert_scope_class(user: dict[str, Any], class_scope: str,
                        groups: list[dict[str, Any]] | None = None) -> None:
    """教师只能对自己任教范围内的班级发起/切换评讲；管理员不受限。"""
    if int(user.get("role", 2)) == 0 or not class_scope:
        return
    allowed = {c for group in (groups if groups is not None else _scope_options(user))
               for c in (group.get("classes") or [])}
    if class_scope not in allowed:
        raise HTTPException(status_code=403, detail="评讲班级不在你的任教范围内")


# ── 我的评讲：列表分页 / 筛选 / 排序的辅助 ────────────────────────────────

_REVIEW_STATUSES = ("draft", "ready", "live", "done")

#: 排序白名单（值是拼进 ORDER BY 的 SQL 片段，外部传的 sort 只能映射到这里）
_REVIEW_SORTS: dict[str, str] = {
    "updated_desc": "updated_at DESC, id DESC",
    "updated_asc": "updated_at ASC, id ASC",
    "created_desc": "created_at DESC, id DESC",
    "created_asc": "created_at ASC, id ASC",
}


def _like_escape(text: str) -> str:
    """LIKE 关键词里的 % _ \\ 当字面量（配合 SQL 的 ESCAPE '\\'）"""
    return text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _teacher_name_map(usernames: list[str]) -> dict[str, str]:
    """username -> 显示名（users.name，空则回落 username）；一次 IN 查完，不逐条查"""
    keys = sorted({str(u) for u in usernames if str(u or "").strip()})
    if not keys:
        return {}
    ph = ",".join("?" for _ in keys)
    rows = execute_query_dict(
        f"SELECT username, name FROM users WHERE username IN ({ph})", tuple(keys)) or []
    out: dict[str, str] = {}
    for row in rows:
        uname = str(row["username"])
        out[uname] = str(row["name"] or "").strip() or uname
    return out


def _review_scope(user: dict[str, Any]) -> tuple[list[str], list[Any]]:
    """列表与筛选的共同权限条件：教师只看自己创建的，管理员看全部"""
    if int(user.get("role", 2)) == 0:
        return ["1=1"], []
    return ["teacher_username=?"], [user.get("username", "")]


def _review_facets(scope_where: list[str], scope_params: list[Any]) -> dict[str, Any]:
    """筛选下拉的候选值：只按权限范围算，不受当前筛选影响（选项不会越选越少）"""
    where = " AND ".join(scope_where)
    subjects = [str(r["subject"]) for r in execute_query_dict(
        f"SELECT DISTINCT subject FROM paper_reviews WHERE {where} AND IFNULL(subject,'')<>'' "
        "ORDER BY subject", tuple(scope_params)) or []]
    grades = [str(r["grade"]) for r in execute_query_dict(
        f"SELECT DISTINCT grade FROM paper_reviews WHERE {where} AND IFNULL(grade,'')<>'' "
        "ORDER BY grade", tuple(scope_params)) or []]
    classes = [str(r["class_scope"]) for r in execute_query_dict(
        f"SELECT DISTINCT class_scope FROM paper_reviews WHERE {where} "
        "AND IFNULL(class_scope,'')<>'' ORDER BY class_scope", tuple(scope_params)) or []]
    trows = execute_query_dict(
        f"SELECT teacher_username, COUNT(*) AS n FROM paper_reviews WHERE {where} "
        "GROUP BY teacher_username ORDER BY n DESC, teacher_username",
        tuple(scope_params)) or []
    names = _teacher_name_map([str(r["teacher_username"] or "") for r in trows])
    teachers = [{"username": str(r["teacher_username"] or ""),
                 "name": names.get(str(r["teacher_username"] or ""), str(r["teacher_username"] or ""))}
                for r in trows]
    return {"subjects": subjects, "grades": grades, "classes": classes, "teachers": teachers}


# ── 请求模型 ──────────────────────────────────────────────────────────────

class ReviewCreate(BaseModel):
    source_type: str
    source_id: int
    class_scope: str = ""
    mode: str = "quick"


class ReviewUpdate(BaseModel):
    title: str | None = None
    mode: str | None = None
    status: str | None = None
    summary_md: str | None = None
    items: list[dict[str, Any]] | None = None


class ReviewReselect(BaseModel):
    mode: str = "quick"
    count: int | None = None


class ReviewAiRequest(BaseModel):
    question_key: str = ""
    force: bool = False


# ── 入口选项 ──────────────────────────────────────────────────────────────

@router.get("/options", summary="评讲入口：可选班级与默认模式")
async def review_options(source_type: str, source_id: int, request: Request, class_scope: str = ""):
    user = get_current_user(request)
    if not _enabled():
        raise HTTPException(status_code=403, detail="试卷评讲功能未开启")
    paper = _paper(source_type, source_id, "")
    _assert_source(paper, user)
    scope_groups = _scope_options(user)
    scope_classes = [c for group in scope_groups for c in (group.get("classes") or [])]
    paper_classes = paper.get("classes") or []
    classes = scope_classes or paper_classes
    _assert_scope_class(user, class_scope, scope_groups)
    default_class = ""
    teacher_class = f"{user.get('grade') or ''}{user.get('class') or ''}".strip()
    if teacher_class:
        for cls in classes:
            if str(cls).endswith(teacher_class) or teacher_class.endswith(str(cls)):
                default_class = str(cls)
                break
    if not default_class and paper_classes:
        default_class = next((str(c) for c in paper_classes if str(c) in classes), "")
    if not default_class and classes:
        default_class = str(classes[0])
    quick, full, _kp, _ai = _counts()
    effective_class = (class_scope or default_class or "").strip()
    existing = _existing(source_type, source_id, effective_class, user.get("username", ""))
    try:
        scoped_paper = _paper(source_type, source_id, effective_class) if effective_class else paper
    except ValueError:
        scoped_paper = paper
    st = scoped_paper.get("stats") or {}
    graded = _graded_signal(scoped_paper)
    submitted = int(st.get("submitted_count") or 0)
    pending = int(st.get("pending_count") or 0)
    expected = int(st.get("expected_count") or 0)
    participation = st.get("participation_rate")
    ratio = (graded / expected) if expected > 0 else None
    sample_low = bool(graded > 0 and (graded < 5 or (ratio is not None and ratio < 0.2)))
    return {
        "classes": classes,
        "grades": scope_groups,
        "default_class": default_class,
        "existing_class": effective_class,
        "quick_count": quick,
        "full_count": full,
        "existing_id": existing.get("id") if existing else None,
        "existing_status": existing.get("status") if existing else "",
        "existing_mode": (existing.get("mode") if existing else "") or "",
        "graded_count": graded,
        "submitted_count": submitted,
        "pending_count": pending,
        "expected_count": expected,
        "participation_rate": participation,
        "has_graded": graded > 0,
        "sample_low": sample_low,
    }


# ── 创建 / 读取 / 更新 ────────────────────────────────────────────────────

@router.post("", summary="ensure：没有就建评讲并自动选题，已有则直接返回")
async def create_review(req: ReviewCreate, request: Request):
    user = get_current_user(request)
    if not _enabled():
        raise HTTPException(status_code=403, detail="试卷评讲功能未开启")
    source_type = (req.source_type or "").strip().lower()
    if source_type not in ("exam", "practice", "quiz"):
        raise HTTPException(status_code=400, detail="source_type 仅支持 exam / practice / quiz")
    class_scope = (req.class_scope or "").strip()
    if int(user.get("role", 2)) != 0 and not class_scope:
        raise HTTPException(status_code=400, detail="请选择评讲班级")
    _assert_scope_class(user, class_scope)
    existing = _existing(source_type, req.source_id, class_scope, user.get("username", ""))
    if existing:
        want_mode = "full" if (req.mode or "").strip() == "full" else "quick"
        if (existing.get("mode") or "quick") != want_mode:
            return await reselect_review(
                int(existing["id"]), ReviewReselect(mode=want_mode), request
            )
        return _payload(existing)
    paper = _paper(source_type, req.source_id, class_scope)
    _assert_source(paper, user)
    _st = paper.get("stats") or {}
    if _graded_signal(paper) <= 0:
        if int(_st.get("submitted_count") or 0) > 0:
            raise HTTPException(status_code=409, detail="该班答卷尚未批改完成，请稍后再开始评讲")
        raise HTTPException(status_code=400, detail="该班暂无已提交答卷，不能开始评讲")
    quick, full, kp_cap, _ai = _counts()
    mode = "full" if (req.mode or "").strip() == "full" else "quick"
    count = full if mode == "full" else quick
    selected = select_review_questions(paper, count, kp_cap)
    items = build_review_items(paper, selected)
    now = _now()
    review_id = execute_insert_update(
        """INSERT INTO paper_reviews
           (source_type, source_id, class_scope, title, subject, grade, teacher_username,
            status, mode, items_json, meta_json, summary_md, created_at, updated_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, 'draft', ?, ?, ?, '', ?, ?)""",
        (source_type, req.source_id, class_scope, paper.get("title") or "",
         paper.get("subject") or "", paper.get("grade") or "", user.get("username", ""),
         mode, json.dumps(items, ensure_ascii=False),
         json.dumps(_meta_from_paper(paper), ensure_ascii=False), now, now),
    )
    return _payload(_row(int(review_id)))


class ReviewBatchDelete(BaseModel):
    ids: list[Any] = []


@router.get("", summary="按来源查已有评讲 / 我的评讲列表")
async def list_reviews(request: Request, source_type: str = "", source_id: int | None = None,
                       limit: int = Query(50, ge=1, le=200),
                       page: int | None = Query(None, ge=1),
                       page_size: int = Query(12, ge=1, le=48),
                       q: str = "", status: str = "", subject: str = "", grade: str = "",
                       class_scope: str = "", teacher: str = "", date_from: str = "",
                       date_to: str = "", sort: str = "updated_desc"):
    """我的评讲列表：分页 + 筛选 + 排序。

    - 传 page 走服务端分页（page_size 默认 12、上限 48），total 为当前筛选的命中总数；
      不传 page 兼容旧调用：按 limit 取前 N 条（入口状态查询等）。
    - 教师强制只看自己；管理员可看全部，支持 teacher 按教师筛。
    - 返回 facets（学科 / 年级 / 班级 / 教师的候选值）给前端下拉，只按权限范围算，
      不受当前筛选影响，免得选了一项后其余选项跟着消失。
    """
    user = get_current_user(request)
    _ensure_table()
    is_admin = int(user.get("role", 2)) == 0
    scope_where, scope_params = _review_scope(user)
    where: list[str] = list(scope_where)
    params: list[Any] = list(scope_params)

    if source_type:
        where.append("source_type=?")
        params.append(source_type.strip().lower())
    if source_id:
        where.append("source_id=?")
        params.append(int(source_id))
    if status:
        wanted = [s.strip().lower() for s in str(status).split(",")
                  if s.strip().lower() in _REVIEW_STATUSES]
        if wanted:
            where.append(f"status IN ({','.join('?' for _ in wanted)})")
            params.extend(wanted)
    if subject:
        where.append("subject=?")
        params.append(subject)
    if grade:
        where.append("grade=?")
        params.append(grade)
    if class_scope:
        if class_scope == "__none__":          # 「全部班级」那批（class_scope 为空）
            where.append("IFNULL(class_scope,'')=''")
        else:
            where.append("class_scope=?")
            params.append(class_scope)
    if teacher and is_admin:
        where.append("teacher_username=?")
        params.append(teacher)
    keyword = (q or "").strip()
    if keyword:
        like = f"%{_like_escape(keyword)}%"
        where.append("(title LIKE ? ESCAPE '\\' OR subject LIKE ? ESCAPE '\\' "
                     "OR class_scope LIKE ? ESCAPE '\\' OR grade LIKE ? ESCAPE '\\' "
                     "OR teacher_username LIKE ? ESCAPE '\\' "
                     "OR teacher_username IN (SELECT username FROM users WHERE name LIKE ? ESCAPE '\\'))")
        params.extend([like] * 6)
    if date_from:
        where.append("updated_at >= ?")
        start = str(date_from).strip().replace("T", " ")
        params.append(start if len(start) > 10 else f"{start} 00:00:00")
    if date_to:
        where.append("updated_at <= ?")
        end = str(date_to).strip().replace("T", " ")
        params.append(end if len(end) > 10 else f"{end} 23:59:59")

    clause = " AND ".join(where)
    order_sql = _REVIEW_SORTS.get((sort or "").strip(), _REVIEW_SORTS["updated_desc"])
    total_row = execute_query_one(f"SELECT COUNT(*) AS n FROM paper_reviews WHERE {clause}",
                                  tuple(params)) or {}
    total = int(total_row.get("n") or 0)

    select_cols = ("id, source_type, source_id, class_scope, title, subject, grade, "
                   "teacher_username, status, mode, created_at, started_at, finished_at, "
                   "updated_at, items_json")
    if page is not None:
        page_no, size = int(page), int(page_size)
        rows = execute_query_dict(
            f"SELECT {select_cols} FROM paper_reviews WHERE {clause} "
            f"ORDER BY {order_sql} LIMIT ? OFFSET ?",
            tuple(params + [size, (page_no - 1) * size]))
    else:
        page_no, size = 1, int(limit)
        rows = execute_query_dict(
            f"SELECT {select_cols} FROM paper_reviews WHERE {clause} "
            f"ORDER BY {order_sql} LIMIT ?",
            tuple(params + [size]))

    names = _teacher_name_map([str(r.get("teacher_username") or "") for r in rows])
    reviews = []
    for row in rows:
        items = _items(row)
        uname = str(row.get("teacher_username") or "")
        reviews.append({
            **{k: v for k, v in row.items() if k != "items_json"},
            "source_label": SOURCE_LABELS.get(row.get("source_type") or "", row.get("source_type") or ""),
            "teacher_name": names.get(uname, uname),
            "included_count": sum(1 for item in items if item.get("included")),
            "taught_count": sum(1 for item in items if item.get("included") and item.get("taught_at")),
        })
    return {"reviews": reviews, "total": total, "page": page_no, "page_size": size,
            "facets": _review_facets(scope_where, scope_params)}


@router.get("/{review_id}", summary="评讲详情")
async def get_review(review_id: int, request: Request):
    user = get_current_user(request)
    row = _row(review_id)
    _assert_manage(row, user)
    return _payload(row)


@router.put("/{review_id}", summary="更新评讲：模式/状态/已讲/备注/讲稿")
async def update_review(review_id: int, req: ReviewUpdate, request: Request):
    user = get_current_user(request)
    row = _row(review_id)
    _assert_manage(row, user)
    _assert_scope_class(user, row.get("class_scope") or "")
    items = _items(row)
    if req.items is not None:
        by_key = {str(item.get("question_key")): item for item in items}
        for patch in req.items:
            key = str((patch or {}).get("question_key") or "")
            item = by_key.get(key)
            if not item:
                continue
            for field in ("included", "must_teach", "sort_order", "teacher_note",
                          "taught_at", "taught_seconds"):
                if field in patch:
                    item[field] = patch[field]
            if isinstance(patch.get("ai"), dict):
                ai = item.setdefault("ai", {})
                for field in ("error_types", "diagnosis", "teaching_steps", "key_question",
                              "board_notes", "generated_at", "cached"):
                    if field in patch["ai"]:
                        ai[field] = patch["ai"][field]
        items = sorted(items, key=lambda x: (int(x.get("sort_order") or 0), str(x.get("question_key"))))
    status = (req.status or "").strip()
    if status and status not in ("draft", "ready", "live", "done"):
        raise HTTPException(status_code=400, detail="status 仅支持 draft/ready/live/done")
    _save(row, items=items, title=req.title, mode=req.mode, status=req.status,
          summary_md=req.summary_md)
    return _payload(_row(review_id))


@router.post("/{review_id}/reselect", summary="按快速/完整模式重新选题，保留讲稿与备注")
async def reselect_review(review_id: int, req: ReviewReselect, request: Request):
    user = get_current_user(request)
    row = _row(review_id)
    _assert_manage(row, user)
    _assert_scope_class(user, row.get("class_scope") or "")
    paper = _paper(row.get("source_type"), int(row.get("source_id")), row.get("class_scope") or "")
    _assert_source(paper, user)
    quick, full, kp_cap, _ai = _counts()
    mode = "full" if (req.mode or "").strip() == "full" else "quick"
    count = int(req.count or (full if mode == "full" else quick))
    count = max(1, min(12, count))
    selected = set(select_review_questions(paper, count, kp_cap))
    existing = {str(item.get("question_key")): item for item in _items(row)}
    merged: list[dict[str, Any]] = []
    for fresh in build_review_items(paper, list(selected)):
        key = str(fresh.get("question_key"))
        old = existing.get(key)
        if old:
            fresh["teacher_note"] = old.get("teacher_note") or ""
            fresh["taught_at"] = old.get("taught_at") or ""
            fresh["taught_seconds"] = old.get("taught_seconds") or 0
            fresh["must_teach"] = old.get("must_teach") or False
            if old.get("must_teach"):
                fresh["included"] = True
            fresh["ai"] = old.get("ai") or {}
        merged.append(fresh)
    _save(row, items=merged, meta=_meta_from_paper(paper), mode=mode)
    return _payload(_row(review_id))


@router.delete("/{review_id}", summary="删除评讲")
async def delete_review(review_id: int, request: Request):
    user = get_current_user(request)
    row = _row(review_id)
    _assert_manage(row, user)
    execute_insert_update("DELETE FROM paper_reviews WHERE id=?", (review_id,))
    return {"message": "已删除"}


@router.post("/batch-delete", summary="批量删除评讲（仅创建者或管理员，越权/不存在进 skipped）")
async def batch_delete_reviews(req: ReviewBatchDelete, request: Request):
    """一次删多条：逐条校验归属，教师只能删自己的、管理员任意。

    部分成功是常态（勾选里混了别人的或已删的），所以不整单回滚：能删的删掉、
    其余进 skipped 带原因，由前端提示「已删除 n 条，跳过 m 条」。
    只删 paper_reviews 行；review_card 的 AI 缓存跨评讲复用，刻意保留。
    """
    user = get_current_user(request)
    is_admin = int(user.get("role", 2)) == 0
    _ensure_table()
    ids: list[int] = []
    seen: set[int] = set()
    for raw in (req.ids or []):
        try:
            rid = int(raw)
        except (TypeError, ValueError):
            continue
        if rid > 0 and rid not in seen:
            seen.add(rid)
            ids.append(rid)
    if not ids:
        raise HTTPException(status_code=400, detail="请选择要删除的评讲")
    if len(ids) > 100:
        raise HTTPException(status_code=400, detail="一次最多删除 100 条评讲")

    ph = ",".join("?" for _ in ids)
    rows = execute_query_dict(
        f"SELECT id, teacher_username FROM paper_reviews WHERE id IN ({ph})", tuple(ids)) or []
    by_id = {int(r["id"]): r for r in rows}
    deleted_ids: list[int] = []
    skipped: list[dict[str, Any]] = []
    for rid in ids:
        row = by_id.get(rid)
        if not row:
            skipped.append({"id": rid, "reason": "not_found"})
        elif not is_admin and str(row.get("teacher_username") or "") != str(user.get("username") or ""):
            skipped.append({"id": rid, "reason": "forbidden"})
        else:
            deleted_ids.append(rid)
    if deleted_ids:
        ph2 = ",".join("?" for _ in deleted_ids)
        execute_insert_update(
            f"DELETE FROM paper_reviews WHERE id IN ({ph2})", tuple(deleted_ids))
    if skipped:
        logger.info(f"[review] 批量删除部分跳过 user={user.get('username')} "
                    f"deleted={deleted_ids} skipped={skipped}")
    return {"deleted": len(deleted_ids), "deleted_ids": deleted_ids, "skipped": skipped}


# ── AI 讲评卡 ─────────────────────────────────────────────────────────────

def _safe(text: Any) -> str:
    return str(text or "").replace("{", "{{").replace("}", "}}")


def _options_text(options: Any) -> str:
    if isinstance(options, dict):
        return "\n".join(f"{k}. {v}" for k, v in options.items()) or "（无选项）"
    if isinstance(options, list):
        return "\n".join(str(x) for x in options) or "（无选项）"
    return "（无选项）"


def _wrong_summary(stats: dict[str, Any]) -> str:
    lines = []
    if stats.get("correct_rate") is not None:
        lines.append(f"正确率 {stats.get('correct_rate')}%（{stats.get('correct_count', 0)}/{stats.get('total_count', 0)} 人）")
    wrong = stats.get("wrong_answers") or []
    for w in wrong[:4]:
        lines.append(f"- {w.get('answer')}：{w.get('count')} 人")
    return "\n".join(lines) or "暂无错答数据"


def _cache_key(item: dict[str, Any]) -> str:
    snap = item.get("snapshot") or {}
    text = str(snap.get("text") or "")
    answer = str(snap.get("answer") or "")
    explanation = str(snap.get("explanation") or "")
    qid = str(snap.get("qid") or "").strip()
    base = qid or hashlib.sha1(text.encode("utf-8")).hexdigest()[:16]
    stats = item.get("stats") or {}
    # 错答分布会进入 Prompt，必须纳入缓存键；否则跨班复用会拿 A 班的错因去讲 B 班。
    dist = json.dumps({
        "correct_rate": stats.get("correct_rate"),
        "total_count": stats.get("total_count"),
        "wrong_answers": stats.get("wrong_answers") or [],
    }, ensure_ascii=False, sort_keys=True)
    material = hashlib.sha1(f"{text}|{answer}|{explanation}|{dist}".encode("utf-8")).hexdigest()[:16]
    return f"rc:{base}:{material}"


async def _generate_one(item: dict[str, Any], paper: dict[str, Any], api_key: str) -> dict[str, Any]:
    cache_key = _cache_key(item)
    cached = get_latest_report("review_card", cache_key, max_age_hours=24 * 30)
    if cached and (cached.get("content") or "").strip():
        parsed = try_parse(cached.get("content") or "")
        if isinstance(parsed, dict):
            parsed["cached"] = True
            return parsed
    snap = item.get("snapshot") or {}
    stats = item.get("stats") or {}
    role = build_ai_role(paper.get("subject") or "", paper.get("grade") or "")
    prompt = PAPER_REVIEW_CARD_PROMPT.format(
        ai_role=role,
        question_type=question_type_label(snap.get("type") or ""),
        question_text=_safe(snap.get("text") or ""),
        options_text=_safe(_options_text(snap.get("options"))),
        correct_answer=_safe(snap.get("answer") or ""),
        explanation=_safe(snap.get("explanation") or "（题库未提供解析）"),
        knowledge_points=_safe(snap.get("knowledge_points") or ""),
        wrong_summary=_safe(_wrong_summary(stats)),
    )
    prompt = apply_skills(prompt, paper.get("source_type") or "exam")
    raw = await call_ai_async(prompt, api_key, max_tokens=budget("review_card"), json_mode=True,
                              use_kb=False, temperature=0.3)
    parsed = try_parse(raw or "")
    if not isinstance(parsed, dict):
        raise ValueError("AI 返回不是 JSON 对象")
    out = {
        "error_types": parsed.get("error_types") if isinstance(parsed.get("error_types"), list) else [],
        "diagnosis": str(parsed.get("diagnosis") or ""),
        "teaching_steps": [str(x) for x in (parsed.get("teaching_steps") or []) if str(x).strip()][:3],
        "key_question": str(parsed.get("key_question") or ""),
        "board_notes": [str(x) for x in (parsed.get("board_notes") or []) if str(x).strip()][:4],
        "generated_at": _now(),
        "cached": False,
    }
    save_report("review_card", cache_key, json.dumps(out, ensure_ascii=False),
                paper.get("creator_username") or "",
                {"question_key": item.get("question_key"), "qid": snap.get("qid")})
    return out


@router.post("/{review_id}/ai", summary="异步生成选中题的 AI 讲评卡")
async def generate_ai(review_id: int, req: ReviewAiRequest, request: Request):
    user = get_current_user(request)
    row = _row(review_id)
    _assert_manage(row, user)
    _assert_scope_class(user, row.get("class_scope") or "")
    paper = _paper(row.get("source_type"), int(row.get("source_id")), row.get("class_scope") or "")
    _assert_source(paper, user)
    items = _items(row)
    if req.question_key:
        targets = [item for item in items if str(item.get("question_key")) == str(req.question_key)]
    else:
        targets = [item for item in items if item.get("included") and (req.force or not (item.get("ai") or {}).get("diagnosis"))]
    _quick, _full, _kp, ai_max = _counts()
    targets = targets[:ai_max]
    if not targets:
        return {"message": "没有需要生成的题目", "task_id": ""}
    keys = get_api_keys(user.get("username", ""))
    api_key = keys[0] if keys and keys[0] else ""
    if not api_key:
        raise HTTPException(status_code=400, detail="未配置 API Key，可先使用手动讲稿")

    async def _do() -> dict[str, Any]:
        sem = asyncio.Semaphore(3)
        async def one(item: dict[str, Any]) -> tuple[str, dict[str, Any] | Exception]:
            async with sem:
                try:
                    return str(item.get("question_key")), await _generate_one(item, paper, api_key)
                except Exception as exc:  # noqa: BLE001 - 单题失败不影响其他题
                    logger.warning("[review] AI 生成失败 review=%s q=%s: %s",
                                   review_id, item.get("question_key"), exc)
                    return str(item.get("question_key")), exc
        results = await asyncio.gather(*(one(item) for item in targets))
        fresh = _row(review_id)
        fresh_items = _items(fresh)
        by_key = {str(item.get("question_key")): item for item in fresh_items}
        ok = 0
        failed = 0
        for key, result in results:
            if isinstance(result, Exception):
                failed += 1
                continue
            if key in by_key:
                by_key[key]["ai"] = result
                ok += 1
        _save(fresh, items=fresh_items)
        return {"generated": ok, "failed": failed, "total": len(targets)}

    task_id = await task_manager.create_task(
        description=f"试卷评讲 AI（评讲 #{review_id}）",
        coro_factory=_do,
        owner_username=user.get("username", ""),
        dedupe_key=f"review-ai:{review_id}:{req.question_key or 'all'}",
        max_concurrent=3,
    )
    return {"task_id": task_id, "message": "AI 讲评建议已提交"}


# ── 变式题候选 ────────────────────────────────────────────────────────────

@router.get("/{review_id}/variant-candidates", summary="按知识点找题库变式题")
async def variant_candidates(review_id: int, request: Request,
                             question_key: str = Query(...), limit: int = Query(5, ge=1, le=10)):
    user = get_current_user(request)
    row = _row(review_id)
    _assert_manage(row, user)
    paper = _paper(row.get("source_type"), int(row.get("source_id")), row.get("class_scope") or "")
    item = next((x for x in _items(row) if str(x.get("question_key")) == str(question_key)), None)
    if not item:
        raise HTTPException(status_code=404, detail="题目不存在")
    snap = item.get("snapshot") or {}
    kps = [s.strip() for s in re.split(r"[,，、;；]", str(snap.get("knowledge_points") or "")) if s.strip()]
    qid = str(snap.get("qid") or "").strip()
    exclude = (int(qid),) if qid.isdigit() else ()
    try:
        rows = query_bank_questions(
            kps[0] if kps else "", paper.get("subject") or "", snap.get("type") or "single",
            int(limit), kp_names=kps or None, scene="paper_review",
            exclude_ids=exclude, difficulty=snap.get("difficulty") or "",
            allow_family_fallback=False,
        )
    except Exception as exc:  # noqa: BLE001 - 题库检索失败只返回空，不挡评讲
        logger.warning("[review] 变式题检索失败 review=%s q=%s: %s", review_id, question_key, exc)
        rows = []
    return {"questions": [{
        "id": r.get("id"), "type": r.get("type"), "question_text": r.get("question_text"),
        "options": r.get("options"), "correct_answer": r.get("correct_answer"),
        "explanation": r.get("explanation"), "knowledge_points": r.get("knowledge_points"),
        "difficulty": r.get("difficulty"),
    } for r in rows]}


# ── 刷新统计 / 导出 ───────────────────────────────────────────────────────

@router.post("/{review_id}/refresh-stats", summary="批改完成后刷新评讲统计")
async def refresh_stats(review_id: int, request: Request):
    user = get_current_user(request)
    row = _row(review_id)
    _assert_manage(row, user)
    _assert_scope_class(user, row.get("class_scope") or "")
    paper = _paper(row.get("source_type"), int(row.get("source_id")), row.get("class_scope") or "")
    _assert_source(paper, user)
    fresh_by_key = {str(q.get("question_key")): q for q in paper.get("questions") or []}
    items = _items(row)
    for item in items:
        fresh = fresh_by_key.get(str(item.get("question_key")))
        if fresh:
            item["stats"] = fresh.get("stats") or {}
            item["review_value"] = fresh.get("review_value") or 0
    _save(row, items=items, meta=_meta_from_paper(paper))
    return _payload(_row(review_id))


def _build_markdown(review: dict[str, Any]) -> str:
    items = [x for x in (review.get("items") or []) if x.get("included")]
    stats = review.get("stats") or {}
    lines = [
        f"# {review.get('title')} · 评讲稿",
        "",
        f"- 来源：{SOURCE_LABELS.get(review.get('source_type') or '', '')}",
        f"- 班级：{review.get('class_scope') or '全部参与班级'}",
        f"- 参考人数：{stats.get('submitted_count', 0)}（已判 {stats.get('graded_count', 0)}）",
        f"- 平均得分率：{stats.get('avg_rate') if stats.get('avg_rate') is not None else '-'}%",
        "",
    ]
    for i, item in enumerate(items, 1):
        snap = item.get("snapshot") or {}
        st = item.get("stats") or {}
        ai = item.get("ai") or {}
        lines.append(f"## 第{i}题（{question_type_label(snap.get('type') or '')}，{snap.get('score')} 分）")
        lines.append(f"**题目**：{str(snap.get('text') or '').strip()}")
        opts = snap.get("options")
        if isinstance(opts, dict) and opts:
            lines.append("**选项**：" + "；".join(f"{k}. {v}" for k, v in opts.items()))
        lines.append(f"**数据**：正确率 {st.get('correct_rate', 0)}%（{st.get('correct_count', 0)}/{st.get('total_count', 0)}），"
                     f"典型错答：" + ("；".join(f"{w.get('answer')}×{w.get('count')}" for w in (st.get("wrong_answers") or [])[:3]) or "-"))
        lines.append(f"**答案**：{snap.get('answer') or '-'}")
        if snap.get("explanation"):
            lines.append(f"**解析**：{snap.get('explanation')}")
        if ai.get("diagnosis"):
            lines.append(f"**错因**：{ai.get('diagnosis')}")
        if ai.get("teaching_steps"):
            lines.append("**讲法**：")
            for step in ai.get("teaching_steps") or []:
                lines.append(f"1. {step}")
        if ai.get("key_question"):
            lines.append(f"**追问**：{ai.get('key_question')}")
        if ai.get("board_notes"):
            lines.append("**板书**：" + "；".join(str(x) for x in ai.get("board_notes") or []))
        if item.get("teacher_note"):
            lines.append(f"**教师备注**：{item.get('teacher_note')}")
        lines.append("")
    return "\n".join(lines)


@router.get("/{review_id}/export.docx", summary="导出教师版讲评稿")
async def export_review(review_id: int, request: Request):
    user = get_current_user(request)
    row = _row(review_id)
    _assert_manage(row, user)
    review = _payload(row)
    stats = review.get("stats") or {}
    subtitle = (f"{review.get('source_label')}｜{review.get('class_scope') or '全部参与班级'}｜"
                f"平均得分率 {stats.get('avg_rate') if stats.get('avg_rate') is not None else '-'}%")
    rows = [[i + 1, question_type_label((x.get("snapshot") or {}).get("type") or ""),
             (x.get("stats") or {}).get("correct_rate", 0),
             f"{(x.get('stats') or {}).get('correct_count', 0)}/{(x.get('stats') or {}).get('total_count', 0)}",
             "；".join(f"{w.get('answer')}×{w.get('count')}" for w in ((x.get("stats") or {}).get("wrong_answers") or [])[:2]),
             "已讲" if x.get("taught_at") else "未讲"]
            for i, x in enumerate([x for x in review.get("items") or [] if x.get("included")])]
    tables = [{"heading": "附录：评讲题目数据", "columns": ["题号", "题型", "正确率%", "答对/已判", "典型错答", "状态"], "rows": rows}]
    return docx_response(
        f"评讲稿 - {review.get('title')}",
        subtitle,
        _build_markdown(review),
        f"评讲稿_{review.get('title')}.docx",
        tables,
    )

