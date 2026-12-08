# -*- coding: utf-8 -*-
"""本节课学习清单 API（LessonList）

教师按班级编排一节「教学流程」：环节(lesson_stages) + 条目(lesson_list_items)。
- 条目只引用资源（resource_type + resource_id）；外链/便签/现场活动存 payload(JSON)。
- 发布后需「开始上课」学生才可见；下课后自动归档并开放补学窗口。
- 完成度读取时按各业务表现算（task_submissions / exam_attempts / practice_attempts /
  resource_view_logs / learning_progress / discussion_messages / lesson_list_done）。

设计见 docs/lesson-list/00-方案建议.md（v2）。
"""
from __future__ import annotations

import csv
import io
import json
import re
import time
import html as html_lib
from datetime import datetime, timedelta
import uuid
from typing import Any

from fastapi import APIRouter, HTTPException, Query, Request, Response
from pydantic import BaseModel

from backend import resource_registry as rr
from backend.config import STORAGE_DIR
from backend.api.dependencies import get_current_user
from backend.database import (
    execute_insert_update,
    execute_query,
    execute_query_dict,
    get_transaction,
)
from backend.logger import logger
from backend.permission_service import check_activity_visibility, get_students_by_scope

router = APIRouter()

LIST_TITLE_MAX = 60
LIST_NOTE_MAX = 2000
STAGE_MAX = 20
ITEM_MAX = 100
ITEM_TITLE_MAX = 120
ITEM_INSTR_MAX = 500
TARGET_SCOPES = {"all", "teacher_classes", "grade", "class", "individual"}
LOCAL_TYPES = {"link", "note", "activity", "pending"}
ALLOWED_TYPES = set(rr.BINDABLE_KEYS) | LOCAL_TYPES
STAGE_TYPES = {"intro", "teach", "practice", "interact", "discuss", "summary", "homework", "custom"}
DONE_KINDS = {"auto", "manual", "none"}
#: 暂无系统完成信号、默认按“学生自查”计的类型（热点/画布/白板等）
MANUAL_FALLBACK = {"news", "canvas", "whiteboard", "quest"}
#: 结束后允许补学的天数（0=关闭补学，统一按只读处理）
MAKEUP_DAYS = 30


def _now() -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S")


def _audit(list_id: str, title: str, user: dict[str, Any], action: str, detail: str = "") -> None:
    """写一条清单操作记录（失败不影响主流程）。"""
    try:
        execute_insert_update(
            "INSERT INTO lesson_list_audit (list_id, list_title, actor, actor_name, action, detail, created_at) "
            "VALUES (?,?,?,?,?,?,?)",
            (str(list_id), str(title or "")[:120], str(user.get("username") or ""),
             str(user.get("name") or ""), str(action), str(detail or "")[:500], _now()))
    except Exception as e:
        logger.warning(f"[lesson-list] 审计写入失败: {e}")


def _compress_class_nums(tokens: list[str]) -> str:
    """["1","2","3","5"] -> "1-3,5"；非数字 token 原样保留"""
    nums = sorted({int(t) for t in tokens if str(t).isdigit()})
    if not nums:
        return ",".join(str(t) for t in tokens)
    parts: list[str] = []
    start = prev = nums[0]
    for n in nums[1:]:
        if n == prev + 1:
            prev = n
            continue
        parts.append(str(start) if start == prev else f"{start}-{prev}")
        start = prev = n
    parts.append(str(start) if start == prev else f"{start}-{prev}")
    return ",".join(parts)


def _scope_text_of(row: dict[str, Any], teacher_scope: list[dict[str, Any]]) -> str:
    """清单的授课范围一句话：全校 / 高一 / 高一7班 / 高一1-7班，高二1-8班"""
    scope = str(row.get("target_scope") or "teacher_classes")
    if scope == "all":
        return "全校"
    if scope == "grade":
        return str(row.get("target_grade") or "指定年级")
    if scope == "class":
        g = str(row.get("target_grade") or "")
        c = str(row.get("target_class") or "")
        return f"{g}{c}班" if (g or c) else "指定班级"
    if scope == "individual":
        n = len([u for u in str(row.get("target_users") or "").split(",") if u.strip()])
        return f"{n} 名学生" if n else "指定学生"
    parts: list[str] = []
    for group in teacher_scope or []:
        for gr in group.get("grades") or []:
            name = str(gr.get("grade_name") or "")
            cls = [str(c) for c in (gr.get("classes") or [])]
            if gr.get("all_classes") or not cls:
                text = f"{name}全部班级" if name else "全部班级"
            else:
                text = f"{name}{_compress_class_nums(cls)}班" if name else f"{_compress_class_nums(cls)}班"
            if text not in parts:
                parts.append(text)
    return "，".join(parts)


def _row_to_list(row: dict[str, Any]) -> dict[str, Any]:
    out = dict(row)
    for k in ("course_id", "current_stage_id", "version", "sort_order"):
        try:
            out[k] = int(out.get(k) or 0)
        except (TypeError, ValueError):
            out[k] = 0
    return out


def _load_list(list_id: str) -> dict[str, Any] | None:
    rows = execute_query_dict("SELECT * FROM lesson_lists WHERE id=?", (list_id,))
    return _row_to_list(rows[0]) if rows else None


def _can_manage(user: dict[str, Any]) -> bool:
    return int(user.get("role", 2)) in (0, 1)


def _is_admin(user: dict[str, Any]) -> bool:
    return int(user.get("role", 2)) == 0


def _assert_owner(row: dict[str, Any], user: dict[str, Any]) -> None:
    if _is_admin(user) or row.get("creator_username") == user.get("username"):
        return
    raise HTTPException(status_code=403, detail="无权操作该清单")


def _assert_target_scope(user: dict[str, Any], scope: str, grade: str, cls: str, users: str) -> None:
    """教师只能把清单发到自己任教范围内（与 tasks_router 的同一口径）"""
    if _is_admin(user):
        return
    if scope == "all":
        raise HTTPException(status_code=403, detail="面向全体学生的清单仅管理员可创建")
    if scope not in TARGET_SCOPES:
        raise HTTPException(status_code=400, detail="目标范围无效")
    from backend.permission_service import (
        get_grade_by_name,
        get_teacher_classes,
        get_teacher_grades,
        is_student_in_teacher_scope,
    )
    teacher = str(user.get("username") or "")
    grades = {g["name"] for g in (get_teacher_grades(teacher) or [])}
    want_grades = [x.strip() for x in str(grade or "").replace("，", ",").split(",") if x.strip()]
    if want_grades and grades and not set(want_grades) <= grades:
        raise HTTPException(status_code=403, detail="只能面向自己任教的年级发布清单")
    if scope == "class" and cls:
        gname = want_grades[0] if want_grades else (next(iter(grades)) if grades else "")
        gi = get_grade_by_name(gname) if gname else None
        allowed = {str(c["name"]).replace("班", "").strip()
                   for c in (get_teacher_classes(teacher, gi["id"]) if gi else [])}
        want_cls = {x.strip().replace("班", "") for x in str(cls).replace("，", ",").split(",") if x.strip()}
        if allowed and not want_cls <= allowed:
            raise HTTPException(status_code=403, detail="只能面向自己任教的班级发布清单")
    if scope == "individual" and users:
        for stu in [x.strip() for x in str(users).replace("，", ",").split(",") if x.strip()]:
            if not is_student_in_teacher_scope(stu, teacher):
                raise HTTPException(status_code=403, detail=f"学生 {stu} 不在您的任教范围内")


def _visibility_ok(row: dict[str, Any], username: str, s_grade: str, s_class: str) -> bool:
    return check_activity_visibility(
        student_username=username,
        student_grade=s_grade,
        student_class=s_class,
        creator_username=str(row.get("creator_username") or ""),
        target_scope=str(row.get("target_scope") or "teacher_classes"),
        target_grade=str(row.get("target_grade") or ""),
        target_class=str(row.get("target_class") or ""),
        target_users=str(row.get("target_users") or ""),
    )


def _parse_payload(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        return raw
    try:
        v = json.loads(str(raw or "{}"))
        return v if isinstance(v, dict) else {}
    except (ValueError, TypeError):
        return {}


def _default_done_rule(resource_type: str) -> dict[str, Any]:
    """按资源类型给出完成规则默认值；教师可在条目设置里覆盖。"""
    rt = str(resource_type or "")
    if rt == "html":
        return {"v": 1, "mode": "read", "min_seconds": 60, "min_scroll_pct": 80,
                "respect_minutes": True, "media_pct": 80}
    if rt in ("download", "link", "note"):
        return {"v": 1, "mode": "confirm", "min_seconds": 0, "min_scroll_pct": 0}
    return {"v": 1, "mode": "auto"}


def _norm_done_rule(raw: Any, resource_type: str) -> dict[str, Any]:
    """容错读取/规范化 done_rule；坏 JSON 不让整张清单判定失败。"""
    rule = _parse_payload(raw) if not isinstance(raw, dict) else dict(raw)
    base = _default_done_rule(resource_type)
    if not rule.get("mode"):
        return base
    mode = str(rule.get("mode") or "auto")
    if mode not in {"auto", "confirm", "read", "media", "none"}:
        mode = "auto"
    out = {**base, **rule, "v": 1, "mode": mode}
    for key, lo, hi in (("min_seconds", 0, 3600), ("min_scroll_pct", 0, 100),
                        ("media_pct", 0, 100)):
        try:
            out[key] = max(lo, min(hi, float(out.get(key) or 0)))
        except (TypeError, ValueError):
            out[key] = base.get(key, 0)
    out["respect_minutes"] = bool(out.get("respect_minutes", False))
    out["require_checkpoint"] = bool(out.get("require_checkpoint", False))
    gate = str(out.get("checkpoint_gate") or "attempt")
    out["checkpoint_gate"] = gate if gate in ("attempt", "pass") else "attempt"
    return out


def _done_rule_of(item: dict[str, Any]) -> dict[str, Any]:
    return _norm_done_rule(item.get("done_rule"), str(item.get("resource_type") or ""))


def _min_seconds_of(item: dict[str, Any], rule: dict[str, Any] | None = None) -> int:
    rule = rule or _done_rule_of(item)
    sec = float(rule.get("min_seconds") or 0)
    if rule.get("respect_minutes") and int(item.get("minutes") or 0) > 0:
        sec = max(sec, float(item.get("minutes") or 0) * 60.0 * 0.6)
    return int(max(0, sec))


def _engagement_percent(pr: dict[str, Any] | None, item: dict[str, Any],
                        rule: dict[str, Any] | None = None) -> int:
    """学习进度百分比（用于学生端/教师端展示，不代表已完成）。"""
    if not pr:
        return 0
    rule = rule or _done_rule_of(item)
    try:
        active = float(pr.get("active_seconds") or 0)
        scroll = float(pr.get("max_scroll_pct") or 0)
        media = float(pr.get("media_pct") or 0)
        has_media = bool(int(pr.get("has_media") or 0))
    except (TypeError, ValueError):
        return 0
    need = max(1, _min_seconds_of(item, rule))
    time_pct = min(100.0, active / need * 100.0)
    read_pct = min(time_pct, scroll) if need > 0 else scroll
    if has_media and media > 0:
        return int(max(0, min(100, max(media, read_pct))))
    return int(max(0, min(100, read_pct)))


def _check_rating(score: Any) -> str:
    """检测评价：低于 80 分=待巩固，80-99=良好，100=优秀。"""
    if score is None:
        return ""
    try:
        v = float(score)
    except (TypeError, ValueError):
        return ""
    if v >= 100:
        return "优秀"
    if v >= 80:
        return "良好"
    return "待巩固"


def _reading_done(pr: dict[str, Any] | None, item: dict[str, Any],
                  rule: dict[str, Any] | None = None) -> bool:
    """阅读/播放条件是否已达标（不含检测题）。"""
    if not pr:
        return False
    rule = rule or _done_rule_of(item)
    try:
        active = float(pr.get("active_seconds") or 0)
        scroll = float(pr.get("max_scroll_pct") or 0)
        media = float(pr.get("media_pct") or 0)
        has_media = bool(int(pr.get("has_media") or 0))
    except (TypeError, ValueError):
        return False
    mode = str(rule.get("mode") or "read")
    if has_media and media >= float(rule.get("media_pct") or 80):
        return True
    if mode == "media" and has_media:
        return False
    need = _min_seconds_of(item, rule)
    return active >= need and scroll >= float(rule.get("min_scroll_pct") or 80)


def _engagement_done(pr: dict[str, Any] | None, item: dict[str, Any],
                     rule: dict[str, Any] | None = None) -> bool:
    if not pr:
        return False
    rule = rule or _done_rule_of(item)
    if str(pr.get("state") or "") == "done":
        return True
    if not _reading_done(pr, item, rule):
        return False
    if rule.get("require_checkpoint"):
        # 选了检测题但尚未生成：不能按普通阅读直接完成，避免“深度学习”名不副实
        if int(item.get("checkpoint_count") or 0) <= 0:
            return False
        if str(rule.get("checkpoint_gate") or "attempt") == "pass":
            if not int(pr.get("check_passed") or 0):
                return False
        elif pr.get("check_score") is None:
            return False
    return True


def _parse_dt(raw: Any) -> datetime | None:
    val = str(raw or "").strip()
    if not val:
        return None
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S"):
        try:
            return datetime.strptime(val[:19], fmt)
        except ValueError:
            continue
    return None


def _closed_dt(row: dict[str, Any]) -> datetime | None:
    return _parse_dt(row.get("closed_at"))


def _row_end_dt(row: dict[str, Any]) -> datetime | None:
    """清单“结束时刻”：已归档用 closed_at；历史遗留的 active+ended 用 updated_at。"""
    status = str(row.get("status") or "")
    if status == "closed":
        return _closed_dt(row)
    if status == "active" and str(row.get("live_status") or "") == "ended":
        return _parse_dt(row.get("updated_at"))
    return None


def _makeup_until(row: dict[str, Any]) -> str:
    if MAKEUP_DAYS <= 0:
        return ""
    dt = _row_end_dt(row)
    if not dt:
        return ""
    return (dt + timedelta(days=MAKEUP_DAYS)).strftime("%Y-%m-%d %H:%M:%S")


def _student_can_act(row: dict[str, Any]) -> bool:
    """学生能否写入完成/学习证据：授课中，或下课后 MAKEUP_DAYS 天内。"""
    if str(row.get("status") or "") == "active" and str(row.get("live_status") or "") == "running":
        return True
    if MAKEUP_DAYS <= 0:
        return False
    dt = _row_end_dt(row)
    return bool(dt and datetime.now() - dt <= timedelta(days=MAKEUP_DAYS))


def _stage_rows(list_id: str) -> list[dict[str, Any]]:
    rows = execute_query_dict(
        "SELECT id, list_id, seq, type, name, minutes, note FROM lesson_stages "
        "WHERE list_id=? ORDER BY seq, id", (list_id,))
    return rows


def _item_rows(list_id: str) -> list[dict[str, Any]]:
    rows = execute_query_dict(
        "SELECT id, list_id, stage_id, seq, resource_type, resource_id, payload, title, "
        "instruction, minutes, required, done_kind, done_rule FROM lesson_list_items "
        "WHERE list_id=? ORDER BY seq, id", (list_id,))
    out = []
    for r in rows:
        d = dict(r)
        d["payload"] = _parse_payload(d.get("payload"))
        d["done_rule"] = _norm_done_rule(d.get("done_rule"), str(d.get("resource_type") or ""))
        d["required"] = int(d.get("required") if d.get("required") is not None else 1)
        d["minutes"] = int(d.get("minutes") or 0)
        d["checkpoint_count"] = 0
        out.append(d)
    if out:
        try:
            ids = [int(x["id"]) for x in out]
            ph = ",".join("?" for _ in ids)
            for r in execute_query(
                    f"SELECT item_id, COUNT(*) FROM lesson_item_checks WHERE item_id IN ({ph}) GROUP BY item_id",
                    tuple(ids)):
                for d in out:
                    if int(d["id"]) == int(r[0]):
                        d["checkpoint_count"] = int(r[1])
                        break
        except Exception as e:
            logger.debug(f"[lesson-list] 检测题数量读取失败: {e}")
    return out


# ── 完成判定（读取时现算，全部批量查询，避免逐条 N+1）──

def _pct(score: Any, total: Any) -> float | None:
    """原始分 → 百分制（保留 1 位小数）；满分非法/为 0 时返回 None。

    与前端 utils/score.ts 的 toPercent 同口径：练习/考试满分是折算后的 100，
    随堂测验是各题分值之和，清单里统一折算成「xx/100」才不会三种口径打架。
    """
    if score is None:
        return None          # 未交/未批改：不要折算成 0 分
    try:
        sc, tot = float(score), float(total or 0)
    except (TypeError, ValueError):
        return None
    if tot <= 0:
        return None
    return round(max(0.0, min(100.0, sc / tot * 100.0)) * 10) / 10


_COLS_CACHE: dict[tuple[str, bool], set[str]] = {}


def _cols_of(table: str, qdb: bool = False) -> set[str]:
    """表字段探测（进程内缓存）：给完成判定做老库兜底，字段没迁移完也不至于整块判定失败。

    学生端清单是 20s 轮询的，PRAGMA 每次都要开一次连接，缓存后只在首次付出成本；
    失败结果不缓存，下次请求还会再试。
    """
    key = (table, bool(qdb))
    hit = _COLS_CACHE.get(key)
    if hit is not None:
        return hit
    try:
        if qdb:
            from backend.question_db import execute_query as _q
            cols = {str(r.get("name") or "") for r in _q(f"PRAGMA table_info({table})")}
        else:
            # 主库 execute_query 返回元组行: (cid, name, type, ...)
            cols = {str(r[1]) for r in execute_query(f"PRAGMA table_info({table})")}
    except Exception:
        return set()
    _COLS_CACHE[key] = cols
    return cols


def _done_map(list_row: dict[str, Any], items: list[dict[str, Any]], username: str) -> dict[int, dict[str, Any]]:
    """返回 {item_id: {done, text, score, pct}}：score 是原始分，pct 是百分制（无分/未批改为 None）。

    未知类型一律未完成（不阻塞展示）。
    """
    result: dict[int, dict[str, Any]] = {}
    by_type: dict[str, list[dict[str, Any]]] = {}
    for it in items:
        by_type.setdefault(str(it.get("resource_type") or ""), []).append(it)
        result[int(it["id"])] = {"done": False, "text": "未完成", "score": None,
                                 "state": "", "percent": None, "check_rating": ""}

    def _ph(n: int) -> str:
        return ",".join("?" for _ in range(n))

    # 作业
    try:
        rows = by_type.get("task") or []
        ids = [str(x["resource_id"]) for x in rows if str(x["resource_id"] or "")]
        if ids:
            ph = _ph(len(ids))
            submitted = {r[0] for r in execute_query(
                f"SELECT task_id FROM task_submissions WHERE student_username=? AND task_id IN ({ph})",
                tuple([username] + ids))}
            scores = {}
            for r in execute_query(
                f"""SELECT task_id, COALESCE(teacher_score, ai_score) FROM task_grades
                    WHERE student_username=? AND task_id IN ({ph})
                      AND COALESCE(teacher_score, ai_score) IS NOT NULL""",
                tuple([username] + ids)):
                scores[r[0]] = float(r[1])
            # 作业满分：用于给「已批改 xx分」按百分比着色（满分不同不误判红/绿）
            totals: dict[str, float] = {}
            try:
                for r in execute_query(f"SELECT id, total_score FROM tasks WHERE id IN ({ph})", tuple(ids)):
                    totals[str(r[0])] = float(r[1] or 0)
            except Exception as e:
                logger.warning(f"[lesson-list] 作业满分读取失败: {e}")
            for it in rows:
                rid = str(it["resource_id"] or "")
                done = rid in submitted
                sc = scores.get(rid)
                text = (f"已批改 {sc:.0f}分" if sc is not None else "已交 · 等批改") if done else "未交"
                result[int(it["id"])] = {"done": done, "text": text, "score": sc,
                                         "pct": _pct(sc, totals.get(rid))}
    except Exception as e:
        logger.warning(f"[lesson-list] 作业完成判定失败: {e}")

    # 考试 / 练习（questions.db）——回显得分，主观题还在后台批改时显示「等批改」
    try:
        from backend.question_db import execute_query as q_query
        for rt, table, col, no_text in (
            ("exam", "exam_attempts", "exam_id", "未考"),
            ("practice", "practice_attempts", "session_id", "未做"),
        ):
            rows = by_type.get(rt) or []
            ids = [int(x["resource_id"]) for x in rows if str(x["resource_id"] or "").isdigit()]
            if not ids:
                continue
            cols = _cols_of(table, qdb=True)
            sel = [col, "score", "total_score"]
            if "teacher_score" in cols:
                sel.append("teacher_score")
            if "ai_pending" in cols:
                sel.append("ai_pending")
            ph = _ph(len(ids))
            # 重考取最高分（同分优先已判完的那次）；status<>'expired' 与考试结果页同口径
            extra = (" AND submitted_at IS NOT NULL AND COALESCE(status,'') <> 'expired'"
                     if table == "exam_attempts" else "")
            got: dict[int, list] = {}   # rid -> [raw, total, pending, 次数]
            for r in q_query(
                    f"SELECT {', '.join(sel)} FROM {table} "
                    f"WHERE student_username=? AND {col} IN ({ph}){extra} ORDER BY id",
                    tuple([username] + ids)):
                raw = float(r.get("score") or 0)
                ts = r.get("teacher_score")
                if ts is not None and float(ts) >= 0:   # -1 = 教师未调整
                    raw = float(ts)
                total, pending = float(r.get("total_score") or 0), bool(r.get("ai_pending"))
                rid = int(r.get(col) or 0)
                hit = got.get(rid)
                if hit is None:
                    got[rid] = [raw, total, pending, 1]
                else:
                    hit[3] += 1
                    if raw > hit[0] or (raw == hit[0] and hit[2] and not pending):
                        hit[0], hit[1], hit[2] = raw, total, pending
            for it in rows:
                rid = int(it["resource_id"]) if str(it["resource_id"] or "").isdigit() else -1
                hit = got.get(rid)
                if not hit:
                    result[int(it["id"])] = {"done": False, "text": no_text, "score": None, "pct": None}
                    continue
                raw, total, pending, tries = hit
                pct = None if pending else _pct(raw, total)
                label = "最高" if tries > 1 else "得分"
                text = ("已交 · 等批改" if pending else
                        f"{label} {pct:g}/100" if pct is not None else f"{label} {raw:g}")
                result[int(it["id"])] = {"done": True, "text": text, "score": raw, "pct": pct}
    except Exception as e:
        logger.warning(f"[lesson-list] 考试/练习完成判定失败: {e}")

    # 课堂测——满分取各题分值之和，回显时同样折算成百分制
    try:
        rows = by_type.get("interaction_quiz") or []
        ids = [int(x["resource_id"]) for x in rows if str(x["resource_id"] or "").isdigit()]
        if ids:
            ph = _ph(len(ids))
            totals: dict[int, float] = {}
            for r in execute_query(
                    f"SELECT id, questions FROM interaction_quizzes WHERE id IN ({ph})", tuple(ids)):
                try:
                    qs = json.loads(r[1] or "[]")
                except (TypeError, ValueError):
                    qs = []
                totals[int(r[0])] = sum(float(q.get("score", 1) or 0)
                                        for q in qs if isinstance(q, dict))
            qcols = _cols_of("interaction_quiz_answers")
            sel = ["quiz_id", "score"] + (["ai_pending"] if "ai_pending" in qcols else [])
            answered: dict[int, tuple[float, bool]] = {}
            for r in execute_query(
                    f"SELECT {', '.join(sel)} FROM interaction_quiz_answers "
                    f"WHERE student_username=? AND quiz_id IN ({ph})",
                    tuple([username] + ids)):
                answered[int(r[0])] = (float(r[1] or 0), bool(r[2]) if len(sel) > 2 else False)
            for it in rows:
                rid = int(it["resource_id"]) if str(it["resource_id"] or "").isdigit() else -1
                hit = answered.get(rid)
                if not hit:
                    result[int(it["id"])] = {"done": False, "text": "未做", "score": None, "pct": None}
                    continue
                raw, pending = hit
                pct = None if pending else _pct(raw, totals.get(rid, 0))
                text = ("已交 · 等批改" if pending else
                        f"得分 {pct:g}/100" if pct is not None else f"得分 {raw:g}")
                result[int(it["id"])] = {"done": True, "text": text, "score": raw, "pct": pct}
    except Exception as e:
        logger.warning(f"[lesson-list] 课堂测完成判定失败: {e}")

    # 课件 / 文件：不再“打开即完成”；按 done_rule + lesson_item_progress 判定
    try:
        html_dl_items = [it for it in items if str(it.get("resource_type") or "") in ("html", "download")]
        html_dl_ids = [int(it["id"]) for it in html_dl_items]
        progress_map: dict[int, dict[str, Any]] = {}
        if html_dl_ids:
            phh = _ph(len(html_dl_ids))
            for r in execute_query_dict(
                    f"""SELECT * FROM lesson_item_progress
                        WHERE student_username=? AND item_id IN ({phh})""",
                    tuple([username] + html_dl_ids)):
                progress_map[int(r["item_id"])] = dict(r)

        for rt in ("html", "download"):
            rows = by_type.get(rt) or []
            ids = [int(x["resource_id"]) for x in rows if str(x["resource_id"] or "").isdigit()]
            if not ids:
                continue
            ph = _ph(len(ids))
            paths: dict[int, str] = {}
            podcast: set[int] = set()
            if rt == "html":
                paths = {int(r[0]): str(r[1] or "") for r in execute_query(
                    f"SELECT id, file_path FROM shared_resources WHERE id IN ({ph})", tuple(ids))}
                podcast = {rid for rid, fp in paths.items() if fp.endswith("_播客.html")}
            listened: set[str] = set()
            if podcast:
                fps = [paths[r] for r in podcast if paths.get(r)]
                if fps:
                    phf = _ph(len(fps))
                    listened = {str(r[0]) for r in execute_query(
                        f"""SELECT file_path FROM resource_listen_progress
                            WHERE student_username=? AND completed=1 AND file_path IN ({phf})""",
                        tuple([username] + fps))}
            for it in rows:
                iid = int(it["id"])
                rid = int(it["resource_id"]) if str(it["resource_id"] or "").isdigit() else -1
                rule = _done_rule_of(it)
                mode = str(rule.get("mode") or "read")
                pr = progress_map.get(iid)
                if rid in podcast and mode != "confirm":
                    ok = paths.get(rid, "") in listened
                    if not ok and pr and _engagement_done(pr, it, rule):
                        ok = True
                    text = "已听完" if ok else ("未听完" if pr and int(pr.get("active_seconds") or 0) > 0 else "未听")
                    result[iid] = {"done": ok, "text": text, "score": None,
                                   "state": "done" if ok else ("learning" if pr else ""),
                                   "percent": 100 if ok else (_engagement_percent(pr, it, rule) if pr else 0)}
                    continue
                if mode == "confirm":
                    # 打开/确认类：打开状态来自 progress，完成状态来自 lesson_list_done（下面 local 块统一处理）
                    if pr and str(pr.get("state") or "") in ("opened", "learning", "done"):
                        result[iid] = {"done": False, "text": "已打开 · 待确认", "score": None,
                                       "state": "opened", "percent": _engagement_percent(pr, it, rule)}
                    else:
                        result[iid] = {"done": False, "text": "未打开", "score": None,
                                       "state": "", "percent": 0}
                    continue
                if _engagement_done(pr, it, rule):
                    ck = pr.get("check_score") if pr else None
                    txt = (f"已学完 · 检测 {int(float(ck))}分"
                           if ck is not None else "已学完")
                    result[iid] = {"done": True, "text": txt, "score": None,
                                   "state": "done", "percent": 100,
                                   "check_rating": _check_rating(ck)}
                elif _reading_done(pr, it, rule) and rule.get("require_checkpoint"):
                    ck = pr.get("check_score") if pr else None
                    txt = "检测未通过 · 可重试" if ck is not None else "阅读完成 · 待检测"
                    result[iid] = {"done": False, "text": txt, "score": None,
                                   "state": "check", "percent": 100}
                elif pr and int(pr.get("active_seconds") or 0) <= 0 and float(pr.get("max_scroll_pct") or 0) <= 0:
                    result[iid] = {"done": False, "text": "已打开 · 未开始计时", "score": None,
                                   "state": "opened", "percent": 0}
                elif pr and (int(pr.get("active_seconds") or 0) > 0 or float(pr.get("max_scroll_pct") or 0) > 0
                             or str(pr.get("state") or "") in ("opened", "learning")):
                    pct = _engagement_percent(pr, it, rule)
                    result[iid] = {"done": False, "text": f"学习中 {pct}%", "score": None,
                                   "state": "learning" if pct > 0 else "opened", "percent": pct}
                else:
                    result[iid] = {"done": False, "text": "未打开", "score": None,
                                   "state": "", "percent": 0}
    except Exception as e:
        logger.warning(f"[lesson-list] 课件学习判定失败: {e}")

    # AI 讲演（看完 80% 已回写 learning_progress）
    try:
        rows = by_type.get("lesson_cast") or []
        ids = [int(x["resource_id"]) for x in rows if str(x["resource_id"] or "").isdigit()]
        if ids:
            ph = _ph(len(ids))
            cast_kp = {int(r[0]): int(r[1]) for r in execute_query(
                f"SELECT id, kp_id FROM lesson_casts WHERE id IN ({ph})", tuple(ids))}
            kps = sorted(set(cast_kp.values()))
            completed = set()
            if kps:
                ph2 = _ph(len(kps))
                completed = {int(r[0]) for r in execute_query(
                    f"""SELECT knowledge_point_id FROM learning_progress
                        WHERE student_username=? AND status='completed' AND knowledge_point_id IN ({ph2})""",
                    tuple([username] + kps))}
            for it in rows:
                rid = int(it["resource_id"]) if str(it["resource_id"] or "").isdigit() else -1
                ok = cast_kp.get(rid) in completed
                result[int(it["id"])] = {"done": ok, "text": "已听完" if ok else "未听", "score": None}
    except Exception as e:
        logger.warning(f"[lesson-list] 讲演完成判定失败: {e}")

    # 讨论（本人在该讨论的任一分组发过言）
    try:
        rows = by_type.get("discussion") or []
        ids = [int(x["resource_id"]) for x in rows if str(x["resource_id"] or "").isdigit()]
        if ids:
            ph = _ph(len(ids))
            spoke = {int(r[0]) for r in execute_query(
                f"""SELECT DISTINCT dg.discussion_id FROM discussion_messages dm
                    JOIN discussion_groups dg ON dg.id = dm.group_id
                    WHERE dm.username=? AND dg.discussion_id IN ({ph})""",
                tuple([username] + ids))}
            for it in rows:
                rid = int(it["resource_id"]) if str(it["resource_id"] or "").isdigit() else -1
                result[int(it["id"])] = {"done": rid in spoke,
                                         "text": "已发言" if rid in spoke else "未发言", "score": None}
    except Exception as e:
        logger.warning(f"[lesson-list] 讨论完成判定失败: {e}")

    # 外链 / 便签 / 自查（lesson_list_done）——含其它类型中 done_kind=manual 的条目
    try:
        def _needs_confirm(it: dict[str, Any]) -> bool:
            rt = str(it.get("resource_type") or "")
            return (rt in ("link", "note") or str(it.get("done_kind") or "") == "manual"
                    or str(_done_rule_of(it).get("mode") or "") == "confirm")

        local_ids = [int(it["id"]) for it in items if _needs_confirm(it)]
        if local_ids:
            ph = _ph(len(local_ids))
            done = {int(r[0]) for r in execute_query(
                f"SELECT item_id FROM lesson_list_done WHERE student_username=? AND item_id IN ({ph})",
                tuple([username] + local_ids))}
            local_progress: dict[int, dict[str, Any]] = {}
            for r in execute_query_dict(
                    f"""SELECT item_id, state, active_seconds, max_scroll_pct, media_pct, has_media
                       FROM lesson_item_progress
                       WHERE student_username=? AND item_id IN ({ph})""",
                    tuple([username] + local_ids)):
                local_progress[int(r["item_id"])] = dict(r)
            for it in items:
                if not _needs_confirm(it):
                    continue
                iid = int(it["id"])
                if iid in done:
                    result[iid] = {"done": True, "text": "已完成", "score": None,
                                   "state": "done", "percent": 100}
                    continue
                # 保留前面已经写入的“已打开 · 待确认”；没有打开记录才显示未打开/未读
                if not result.get(iid, {}).get("state"):
                    rt = str(it.get("resource_type") or "")
                    pr = local_progress.get(iid)
                    if pr:
                        result[iid] = {"done": False, "text": "已打开 · 待确认", "score": None,
                                       "state": "opened", "percent": _engagement_percent(pr, it, _done_rule_of(it))}
                    else:
                        result[iid] = {"done": False, "text": "未打开" if rt != "note" else "未读",
                                       "score": None, "state": "", "percent": 0}
    except Exception as e:
        logger.warning(f"[lesson-list] 自查完成判定失败: {e}")

    # 抢答 / 投票 / 代码练习
    try:
        rows = by_type.get("quick_quiz") or []
        ids = [int(x["resource_id"]) for x in rows if str(x["resource_id"] or "").isdigit()]
        if ids:
            ph = _ph(len(ids))
            played = {int(r[0]) for r in execute_query(
                f"SELECT room_id FROM quick_quiz_players WHERE student_username=? AND room_id IN ({ph})",
                tuple([username] + ids))}
            for it in rows:
                rid = int(it["resource_id"]) if str(it["resource_id"] or "").isdigit() else -1
                result[int(it["id"])] = {"done": rid in played,
                                         "text": "已参与" if rid in played else "待开始", "score": None}
        rows = by_type.get("poll") or []
        ids = [int(x["resource_id"]) for x in rows if str(x["resource_id"] or "").isdigit()]
        if ids:
            ph = _ph(len(ids))
            voted = {int(r[0]) for r in execute_query(
                f"SELECT poll_id FROM interaction_poll_votes WHERE student_username=? AND poll_id IN ({ph})",
                tuple([username] + ids))}
            for it in rows:
                rid = int(it["resource_id"]) if str(it["resource_id"] or "").isdigit() else -1
                result[int(it["id"])] = {"done": rid in voted,
                                         "text": "已投票" if rid in voted else "待开始", "score": None}
        from backend.question_db import execute_query as q_query2
        rows = by_type.get("code") or []
        ids = [int(x["resource_id"]) for x in rows if str(x["resource_id"] or "").isdigit()]
        if ids:
            ph = _ph(len(ids))
            passed = {int(r[0]) for r in q_query2(
                f"SELECT problem_id FROM code_submissions WHERE student_username=? AND problem_id IN ({ph})",
                tuple([username] + ids))}
            for it in rows:
                rid = int(it["resource_id"]) if str(it["resource_id"] or "").isdigit() else -1
                result[int(it["id"])] = {"done": rid in passed,
                                         "text": "已提交" if rid in passed else "未做", "score": None}
    except Exception as e:
        logger.warning(f"[lesson-list] 互动/代码完成判定失败: {e}")

    # 活动：由活动模块自己记录参与，清单只展示（不计入必做进度）
    for it in (by_type.get("activity") or []):
        result[int(it["id"])] = {"done": False, "text": "待开始", "score": None}
    # 待选资源：AI 草稿没匹配到资源时的占位，草稿可见、发布前必须替换
    for it in (by_type.get("pending") or []):
        result[int(it["id"])] = {"done": False, "text": "待选资源", "score": None}

    return result


def _done_map_batch(list_row: dict[str, Any], items: list[dict[str, Any]],
                     usernames: list[str]) -> dict[str, dict[int, dict[str, Any]]]:
    """整班完成度批量计算：按类型分块 IN 查询，859 人也能在 1 秒级完成。

    与 _done_map 同一套判定口径，只是把「逐学生」换成「按类型批量」。
    """
    users = [str(u) for u in usernames if str(u or "")]
    res: dict[str, dict[int, dict[str, Any]]] = {
        u: {int(it["id"]): {"done": False, "text": "未完成", "score": None,
                            "state": "", "percent": None, "check_rating": ""} for it in items}
        for u in users
    }
    if not users or not items:
        return res

    by_type: dict[str, list[dict[str, Any]]] = {}
    for it in items:
        by_type.setdefault(str(it.get("resource_type") or ""), []).append(it)

    def _ph(n: int) -> str:
        return ",".join("?" for _ in range(n))

    def _chunks(lst: list[Any], n: int = 400):
        for i in range(0, len(lst), n):
            yield lst[i:i + n]

    def _rid_items(rt: str) -> tuple[list[str], dict[str, list[int]]]:
        m: dict[str, list[int]] = {}
        for x in (by_type.get(rt) or []):
            rid = str(x.get("resource_id") or "")
            m.setdefault(rid, []).append(int(x["id"]))
        return [k for k in m if k], m

    def _set(u: str, iid: int, done: bool, text: str,
             score: float | None = None, pct: float | None = None,
             state: str = "", percent: int | None = None,
             check_rating: str = "") -> None:
        row = res.get(u)
        if row is not None and iid in row:
            row[iid] = {"done": done, "text": text, "score": score, "pct": pct,
                        "state": state or ("done" if done else ""), "percent": percent,
                        "check_rating": check_rating}

    # 作业
    try:
        ids, ridmap = _rid_items("task")
        if ids:
            totals: dict[str, float] = {}
            try:
                ph_ids = _ph(len(ids))
                for r in execute_query(f"SELECT id, total_score FROM tasks WHERE id IN ({ph_ids})", tuple(ids)):
                    totals[str(r[0])] = float(r[1] or 0)
            except Exception as e:
                logger.warning(f"[lesson-list] 批量作业满分读取失败: {e}")
            for part in _chunks(users):
                phu, phi = _ph(len(part)), _ph(len(ids))
                for r in execute_query(
                        f"SELECT student_username, task_id FROM task_submissions "
                        f"WHERE student_username IN ({phu}) AND task_id IN ({phi})",
                        tuple(part + ids)):
                    for iid in ridmap.get(str(r[1]), []):
                        _set(str(r[0]), iid, True, "已交 · 等批改")
                for r in execute_query(
                        f"SELECT student_username, task_id, COALESCE(teacher_score, ai_score) FROM task_grades "
                        f"WHERE student_username IN ({phu}) AND task_id IN ({phi}) "
                        f"AND COALESCE(teacher_score, ai_score) IS NOT NULL",
                        tuple(part + ids)):
                    sc = float(r[2])
                    pct = _pct(sc, totals.get(str(r[1])))
                    for iid in ridmap.get(str(r[1]), []):
                        _set(str(r[0]), iid, True, f"已批改 {sc:.0f}分", sc, pct)
    except Exception as e:
        logger.warning(f"[lesson-list] 批量作业判定失败: {e}")

    # 考试 / 练习（questions.db）——与 _done_map 同口径：重考取最高分
    try:
        from backend.question_db import execute_query as qq
        for rt, table, col in (("exam", "exam_attempts", "exam_id"),
                               ("practice", "practice_attempts", "session_id")):
            ids, ridmap = _rid_items(rt)
            if not ids:
                continue
            ids_i = [int(x) for x in ids if x.isdigit()]
            if not ids_i:
                continue
            cols = _cols_of(table, qdb=True)
            sel = ["student_username", col, "score", "total_score"]
            if "teacher_score" in cols:
                sel.append("teacher_score")
            if "ai_pending" in cols:
                sel.append("ai_pending")
            extra = (" AND submitted_at IS NOT NULL AND COALESCE(status,'') <> 'expired'"
                     if table == "exam_attempts" else "")
            best: dict[tuple[str, int], list] = {}   # (user, rid) -> [raw, total, pending, 次数]
            for part in _chunks(users):
                phu, phi = _ph(len(part)), _ph(len(ids_i))
                for r in qq(
                        f"SELECT {', '.join(sel)} FROM {table} "
                        f"WHERE student_username IN ({phu}) AND {col} IN ({phi}){extra}",
                        tuple(part + ids_i)):
                    u = str(r.get("student_username") or "")
                    rid = int(r.get(col) or 0)
                    raw = float(r.get("score") or 0)
                    ts = r.get("teacher_score")
                    if ts is not None and float(ts) >= 0:
                        raw = float(ts)
                    total, pending = float(r.get("total_score") or 0), bool(r.get("ai_pending"))
                    hit = best.get((u, rid))
                    if hit is None:
                        best[(u, rid)] = [raw, total, pending, 1]
                    else:
                        hit[3] += 1
                        if raw > hit[0] or (raw == hit[0] and hit[2] and not pending):
                            hit[0], hit[1], hit[2] = raw, total, pending
            for (u, rid), (raw, total, pending, tries) in best.items():
                pct = None if pending else _pct(raw, total)
                label = "最高" if tries > 1 else "得分"
                text = ("已交 · 等批改" if pending else
                        f"{label} {pct:g}/100" if pct is not None else f"{label} {raw:g}")
                for iid in ridmap.get(str(rid), []):
                    _set(u, iid, True, text, raw, pct)
    except Exception as e:
        logger.warning(f"[lesson-list] 批量考试/练习判定失败: {e}")

    # 代码练习（无分数）
    try:
        from backend.question_db import execute_query as qq2
        ids, ridmap = _rid_items("code")
        ids_i = [int(x) for x in ids if x.isdigit()]
        if ids_i:
            for part in _chunks(users):
                phu, phi = _ph(len(part)), _ph(len(ids_i))
                for r in qq2(
                        f"SELECT student_username, problem_id FROM code_submissions "
                        f"WHERE student_username IN ({phu}) AND problem_id IN ({phi})",
                        tuple(part + ids_i)):
                    u = str(r[0]); rid = str(int(r[1]))
                    for iid in ridmap.get(rid, []):
                        _set(u, iid, True, "已提交")
    except Exception as e:
        logger.warning(f"[lesson-list] 批量代码练习判定失败: {e}")

    # 课堂测（满分=各题分值之和，折算百分制）
    try:
        ids, ridmap = _rid_items("interaction_quiz")
        ids_i = [int(x) for x in ids if x.isdigit()]
        if ids_i:
            totals: dict[int, float] = {}
            for r in execute_query(
                    f"SELECT id, questions FROM interaction_quizzes WHERE id IN ({_ph(len(ids_i))})",
                    tuple(ids_i)):
                try:
                    qs = json.loads(r[1] or "[]")
                except (TypeError, ValueError):
                    qs = []
                totals[int(r[0])] = sum(float(q.get("score", 1) or 0)
                                        for q in qs if isinstance(q, dict))
            qcols = _cols_of("interaction_quiz_answers")
            sel = ["student_username", "quiz_id", "score"] + (["ai_pending"] if "ai_pending" in qcols else [])
            for part in _chunks(users):
                phu, phi = _ph(len(part)), _ph(len(ids_i))
                for r in execute_query(
                        f"SELECT {', '.join(sel)} FROM interaction_quiz_answers "
                        f"WHERE student_username IN ({phu}) AND quiz_id IN ({phi})",
                        tuple(part + ids_i)):
                    u = str(r[0]); rid = str(int(r[1]))
                    raw = float(r[2] or 0)
                    pending = bool(r[3]) if len(sel) > 3 else False
                    pct = None if pending else _pct(raw, totals.get(int(r[1]), 0))
                    text = ("已交 · 等批改" if pending else
                            f"得分 {pct:g}/100" if pct is not None else f"得分 {raw:g}")
                    for iid in ridmap.get(rid, []):
                        _set(u, iid, True, text, raw, pct)
    except Exception as e:
        logger.warning(f"[lesson-list] 批量课堂测判定失败: {e}")

    # 课件 / 文件：done_rule + lesson_item_progress（不再打开即完成）
    item_by_id = {int(it["id"]): it for it in items}
    rules = {int(it["id"]): _done_rule_of(it) for it in items}
    try:
        html_dl_items = [it for it in items if str(it.get("resource_type") or "") in ("html", "download")]
        html_dl_ids = [int(it["id"]) for it in html_dl_items]
        progress: dict[tuple[str, int], dict[str, Any]] = {}
        if html_dl_ids:
            for part in _chunks(users):
                phu, phi = _ph(len(part)), _ph(len(html_dl_ids))
                for r in execute_query(
                        f"""SELECT student_username, item_id, state, active_seconds,
                                  max_scroll_pct, media_pct, has_media,
                                  check_score, check_passed
                           FROM lesson_item_progress
                           WHERE student_username IN ({phu}) AND item_id IN ({phi})""",
                        tuple(part + html_dl_ids)):
                    progress[(str(r[0]), int(r[1]))] = {
                        "state": str(r[2] or ""), "active_seconds": float(r[3] or 0),
                        "max_scroll_pct": float(r[4] or 0), "media_pct": float(r[5] or 0),
                        "has_media": int(r[6] or 0),
                        "check_score": (float(r[7]) if r[7] is not None else None),
                        "check_passed": int(r[8] or 0),
                    }
        for rt in ("html", "download"):
            ids, ridmap = _rid_items(rt)
            ids_i = [int(x) for x in ids if x.isdigit()]
            if not ids_i:
                continue
            paths: dict[int, str] = {}
            podcast: set[int] = set()
            if rt == "html":
                phx = _ph(len(ids_i))
                paths = {int(r[0]): str(r[1] or "") for r in execute_query(
                    f"SELECT id, file_path FROM shared_resources WHERE id IN ({phx})", tuple(ids_i))}
                podcast = {rid for rid, fp in paths.items() if fp.endswith("_播客.html")}
            # 播客完成状态（按批查一次）
            listen_done: dict[tuple[str, int], bool] = {}
            if podcast:
                fps = [paths[q] for q in podcast if paths.get(q)]
                if fps:
                    phf = _ph(len(fps))
                    rp = {fp: rid for rid, fp in paths.items() if rid in podcast}
                    for part in _chunks(users):
                        phu = _ph(len(part))
                        for r in execute_query(
                                f"""SELECT student_username, file_path FROM resource_listen_progress
                                    WHERE student_username IN ({phu}) AND completed=1
                                      AND file_path IN ({phf})""",
                                tuple(part + fps)):
                            listen_done[(str(r[0]), int(rp.get(str(r[1]), 0)))] = True
            for part in _chunks(users):
                for u in part:
                    for rid in ids_i:
                        for iid in ridmap.get(str(rid), []):
                            it = item_by_id.get(iid) or {}
                            rule = rules.get(iid) or _done_rule_of(it)
                            mode = str(rule.get("mode") or "read")
                            pr = progress.get((u, iid))
                            if rid in podcast and mode != "confirm":
                                ok = bool(listen_done.get((u, rid))) or _engagement_done(pr, it, rule)
                                pct = 100 if ok else (_engagement_percent(pr, it, rule) if pr else 0)
                                _set(u, iid, ok, "已听完" if ok else ("未听完" if pr else "未听"),
                                     state="done" if ok else ("learning" if pr else ""), percent=pct)
                                continue
                            if mode == "confirm":
                                if pr and str(pr.get("state") or "") in ("opened", "learning", "done"):
                                    _set(u, iid, False, "已打开 · 待确认",
                                         state="opened", percent=_engagement_percent(pr, it, rule))
                                else:
                                    _set(u, iid, False, "未打开", state="", percent=0)
                                continue
                            if _engagement_done(pr, it, rule):
                                ck = pr.get("check_score") if pr else None
                                txt = (f"已学完 · 检测 {int(float(ck))}分"
                                       if ck is not None else "已学完")
                                _set(u, iid, True, txt, state="done", percent=100,
                                     check_rating=_check_rating(ck))
                            elif _reading_done(pr, it, rule) and rule.get("require_checkpoint"):
                                ck = pr.get("check_score") if pr else None
                                if int(it.get("checkpoint_count") or 0) <= 0:
                                    txt = "阅读完成 · 待教师生成检测题"
                                else:
                                    txt = "检测未通过 · 可重试" if ck is not None else "阅读完成 · 待检测"
                                _set(u, iid, False, txt, state="check", percent=100)
                            elif pr and int(pr.get("active_seconds") or 0) <= 0 and float(pr.get("max_scroll_pct") or 0) <= 0:
                                _set(u, iid, False, "已打开 · 未开始计时", state="opened", percent=0)
                            elif pr and (float(pr.get("active_seconds") or 0) > 0
                                         or float(pr.get("max_scroll_pct") or 0) > 0
                                         or str(pr.get("state") or "") in ("opened", "learning")):
                                pct = _engagement_percent(pr, it, rule)
                                _set(u, iid, False, f"学习中 {pct}%",
                                     state="learning" if pct > 0 else "opened", percent=pct)
                            else:
                                _set(u, iid, False, "未打开", state="", percent=0)
    except Exception as e:
        logger.warning(f"[lesson-list] 批量课件学习判定失败: {e}")

    # AI 讲演（learning_progress 完成）
    try:
        ids, ridmap = _rid_items("lesson_cast")
        ids_i = [int(x) for x in ids if x.isdigit()]
        if ids_i:
            phc = _ph(len(ids_i))
            cast_kp = {str(int(r[0])): int(r[1]) for r in execute_query(
                f"SELECT id, kp_id FROM lesson_casts WHERE id IN ({phc})", tuple(ids_i))}
            kps = sorted(set(cast_kp.values()))
            if kps:
                phk = _ph(len(kps))
                for part in _chunks(users):
                    phu = _ph(len(part))
                    for r in execute_query(
                            f"SELECT student_username, knowledge_point_id FROM learning_progress "
                            f"WHERE student_username IN ({phu}) AND status='completed' "
                            f"AND knowledge_point_id IN ({phk})",
                            tuple(part + kps)):
                        u = str(r[0]); kp = str(int(r[1]))
                        for cast_id, ckp in cast_kp.items():
                            if str(ckp) == kp:
                                for iid in ridmap.get(cast_id, []):
                                    _set(u, iid, True, "已听完")
    except Exception as e:
        logger.warning(f"[lesson-list] 批量讲演判定失败: {e}")

    # 讨论（本人发过言）
    try:
        ids, ridmap = _rid_items("discussion")
        ids_i = [int(x) for x in ids if x.isdigit()]
        if ids_i:
            for part in _chunks(users):
                phu, phi = _ph(len(part)), _ph(len(ids_i))
                for r in execute_query(
                        f"SELECT DISTINCT dm.username, dg.discussion_id FROM discussion_messages dm "
                        f"JOIN discussion_groups dg ON dg.id = dm.group_id "
                        f"WHERE dm.username IN ({phu}) AND dg.discussion_id IN ({phi})",
                        tuple(part + ids_i)):
                    u = str(r[0]); rid = str(int(r[1]))
                    for iid in ridmap.get(rid, []):
                        _set(u, iid, True, "已发言")
    except Exception as e:
        logger.warning(f"[lesson-list] 批量讨论判定失败: {e}")

# 抢答 / 投票（与 _done_map 同口径，否则 /current 与进度矩阵会不一致）
    try:
        ids, ridmap = _rid_items("quick_quiz")
        ids_i = [int(x) for x in ids if x.isdigit()]
        if ids_i:
            for part in _chunks(users):
                phu, phi = _ph(len(part)), _ph(len(ids_i))
                for r in execute_query(
                        f"SELECT student_username, room_id FROM quick_quiz_players "
                        f"WHERE student_username IN ({phu}) AND room_id IN ({phi})",
                        tuple(part + ids_i)):
                    u = str(r[0]); rid = str(int(r[1]))
                    for iid in ridmap.get(rid, []):
                        _set(u, iid, True, "已参与")
        ids, ridmap = _rid_items("poll")
        ids_i = [int(x) for x in ids if x.isdigit()]
        if ids_i:
            for part in _chunks(users):
                phu, phi = _ph(len(part)), _ph(len(ids_i))
                for r in execute_query(
                        f"SELECT student_username, poll_id FROM interaction_poll_votes "
                        f"WHERE student_username IN ({phu}) AND poll_id IN ({phi})",
                        tuple(part + ids_i)):
                    u = str(r[0]); rid = str(int(r[1]))
                    for iid in ridmap.get(rid, []):
                        _set(u, iid, True, "已投票")
    except Exception as e:
        logger.warning(f"[lesson-list] 批量抢答/投票判定失败: {e}")

    # 外链 / 便签 / 确认类（lesson_list_done）+ 打开状态（lesson_item_progress）
    try:
        local_items = [it for it in items
                       if it.get("resource_type") in ("link", "note")
                       or str(it.get("done_kind") or "") == "manual"
                       or str(_done_rule_of(it).get("mode") or "") == "confirm"]
        if local_items:
            iid_rt = {int(it["id"]): str(it.get("resource_type") or "") for it in local_items}
            ids_i = list(iid_rt)
            phi = _ph(len(ids_i))
            done_pairs: set[tuple[str, int]] = set()
            for part in _chunks(users):
                phu = _ph(len(part))
                for r in execute_query(
                        f"SELECT student_username, item_id FROM lesson_list_done "
                        f"WHERE student_username IN ({phu}) AND item_id IN ({phi})",
                        tuple(part + ids_i)):
                    done_pairs.add((str(r[0]), int(r[1])))
            opened_pairs: dict[tuple[str, int], dict[str, Any]] = {}
            for part in _chunks(users):
                phu = _ph(len(part))
                for r in execute_query(
                        f"""SELECT student_username, item_id, state, active_seconds,
                                  max_scroll_pct, media_pct, has_media
                           FROM lesson_item_progress
                           WHERE student_username IN ({phu}) AND item_id IN ({phi})""",
                        tuple(part + ids_i)):
                    opened_pairs[(str(r[0]), int(r[1]))] = {
                        "state": str(r[2] or ""), "active_seconds": float(r[3] or 0),
                        "max_scroll_pct": float(r[4] or 0), "media_pct": float(r[5] or 0),
                        "has_media": int(r[6] or 0),
                    }
            for u in users:
                for iid in ids_i:
                    if (u, iid) in done_pairs:
                        _set(u, iid, True, "已完成", state="done", percent=100)
                        continue
                    pr = opened_pairs.get((u, iid))
                    if pr and str(pr.get("state") or "") in ("opened", "learning", "done"):
                        _set(u, iid, False, "已打开 · 待确认",
                             state="opened", percent=_engagement_percent(pr, item_by_id.get(iid) or {}, rules.get(iid)))
    except Exception as e:
        logger.warning(f"[lesson-list] 批量自查判定失败: {e}")

    return res


def _award_lesson_if_done(row: dict[str, Any], items: list[dict[str, Any]],
                          username: str, dm: dict[int, dict[str, Any]]) -> int:
    """整节课必做条目全部完成时发一次参与奖（按 list_id 幂等）。"""
    req = [it for it in items if int(it.get("required") or 0) == 1
           and it.get("resource_type") != "activity"]
    if not req:
        return 0
    if not all(dm.get(int(it["id"]), {}).get("done") for it in req):
        return 0
    try:
        from backend.reward_engine import award_participation
        return award_participation(username, "lesson", str(row["id"]),
                                   str(row.get("title") or "课堂清单"),
                                   str(row.get("creator_username") or ""))
    except Exception as e:
        logger.warning(f"[lesson-list] 清单完成奖励失败: {e}")
        return 0


def _item_url(list_id: str, item: dict[str, Any]) -> str:
    """条目深链：registry 类型取深链模板，外链取 payload.url；统一追加 from=lesson 参数"""
    rt = str(item.get("resource_type") or "")
    rid = str(item.get("resource_id") or "")
    url = ""
    try:
        if rt == "link":
            url = str(_parse_payload(item.get("payload")).get("url") or "")
        elif rt in ("html", "download"):
            from backend.api.curriculum_router import _get_resource_info
            info = _get_resource_info(rt, rid)
            url = str(info.get("url") or "")
        elif rt == "lesson_cast" and rid.isdigit():
            row = execute_query("SELECT kp_id FROM lesson_casts WHERE id=?", (int(rid),))
            if row:
                url = f"/learn/{int(row[0][0])}"
        elif rt in ("note", "activity", "pending"):
            url = ""
        else:
            spec = rr.spec_of(rt)
            if spec and spec.url and rid:
                url = rr.open_url(spec, rid)
    except Exception as e:
        logger.warning(f"[lesson-list] 条目链接解析失败 {rt}:{rid}: {e}")
    if url:
        sep = "&" if "?" in url else "?"
        url = f"{url}{sep}from=lesson&lesson={list_id}&item={item.get('id')}"
    return url


def _item_field(it: Any, key: str, default: Any = None) -> Any:
    if isinstance(it, dict):
        return it.get(key, default)
    return getattr(it, key, default)


def _missing_resource_items(items: list[Any]) -> list[Any]:
    """发布/开课前预检：HTML/下载资源是否还在，外链是否为空。

    只做“能确定失效”的检查，避免把跨模块资源误判为坏数据：
    - html/download：shared_resources 行是否存在 + 物理文件是否存在
    - link：payload.url 是否为空
    其它类型（作业/考试/练习/讲演等）由各自模块保证，不在此处扩展。
    """
    missing: list[Any] = []
    for it in items:
        rt = str(_item_field(it, "resource_type") or "")
        rid = str(_item_field(it, "resource_id") or "")
        if rt in ("html", "download"):
            if not rid.isdigit():
                missing.append(it)
                continue
            try:
                from backend.api.curriculum_router import _get_resource_info
                info = _get_resource_info(rt, int(rid)) or {}
                url = str(info.get("url") or "")
            except Exception:
                url = ""
            if not url:
                missing.append(it)
                continue
            rel = url[len("/api/files/"):] if url.startswith("/api/files/") else ""
            try:
                ok = bool(rel) and (STORAGE_DIR / rel).exists()
            except Exception:
                ok = False
            if not ok:
                missing.append(it)
        elif rt == "link":
            payload = _parse_payload(_item_field(it, "payload"))
            if not str(payload.get("url") or "").strip():
                missing.append(it)
    return missing


def _missing_names(items: list[Any]) -> str:
    names = []
    for it in items[:6]:
        title = str(_item_field(it, "title") or "").strip()
        rt = str(_item_field(it, "resource_type") or "")
        names.append(title or rt or "未命名条目")
    tail = " 等" if len(items) > 6 else ""
    return "、".join(names) + tail


def _pending_items(list_id: str) -> list[dict[str, Any]]:
    return [it for it in _item_rows(list_id) if str(it.get("resource_type") or "") == "pending"]


def _assert_no_pending(list_id: str) -> None:
    pending = _pending_items(list_id)
    if pending:
        raise HTTPException(
            status_code=400,
            detail=f"有 {len(pending)} 个待选资源未替换：{_missing_names(pending)}。请先选择资源或删除条目。",
        )


def _assert_resources_ready(list_id: str) -> None:
    missing = _missing_resource_items(_item_rows(list_id))
    if missing:
        raise HTTPException(
            status_code=400,
            detail=f"有 {len(missing)} 个资源已失效或不可用：{_missing_names(missing)}。请替换或删除后再继续。",
        )


def _list_participants(list_id: str) -> list[str]:
    """本节课真正产生过学习/完成记录的学生（用于下课通知，避免给全年级 859 人刷公告）。"""
    try:
        rows = execute_query(
            """SELECT DISTINCT student_username FROM lesson_item_progress WHERE list_id=?
               UNION
               SELECT DISTINCT student_username FROM lesson_list_done
               WHERE item_id IN (SELECT id FROM lesson_list_items WHERE list_id=?)""",
            (list_id, list_id),
        )
        return [str(r[0]) for r in rows if r and r[0]]
    except Exception as e:
        logger.warning(f"[lesson-list] 读取参与学生失败: {e}")
        return []


def _teacher_names(usernames: set[str]) -> dict[str, str]:
    if not usernames:
        return {}
    ph = ",".join("?" for _ in usernames)
    return {str(r[0]): str(r[1] or r[0])
            for r in execute_query(f"SELECT username, name FROM users WHERE username IN ({ph})",
                                   tuple(usernames))}


def _progress_of(items: list[dict[str, Any]], done: dict[int, dict[str, Any]]) -> dict[str, int]:
    req = [it for it in items if int(it.get("required") or 0) == 1 and it.get("resource_type") != "activity"]
    ext = [it for it in items if int(it.get("required") or 0) == 0 and it.get("resource_type") != "activity"]
    d = sum(1 for it in req if done.get(int(it["id"]), {}).get("done"))
    e = sum(1 for it in ext if done.get(int(it["id"]), {}).get("done"))
    return {"done": d, "total": len(req), "extra_done": e, "extra_total": len(ext)}


def _build_student_list(row: dict[str, Any], stages: list[dict[str, Any]],
                        items: list[dict[str, Any]], done: dict[int, dict[str, Any]],
                        names: dict[str, str]) -> dict[str, Any]:
    live = {"status": str(row.get("live_status") or ""),
            "stage_id": int(row.get("current_stage_id") or 0),
            "started_at": str(row.get("live_started_at") or "")}
    cur_stage = None
    if live["status"] == "running":
        for s in stages:
            if int(s["id"]) == live["stage_id"]:
                cur_stage = s
                break
        if cur_stage is None and stages:
            cur_stage = stages[0]
    # 学生端只按“解析不出 URL”判断不可用，不额外做文件系统检查（发布/开课前才做完整预检）
    item_urls: dict[int, str] = {}
    missing_ids: set[int] = set()
    for _it in items:
        _iid = int(_it["id"])
        _rt = str(_it.get("resource_type") or "")
        _url = (
            f"/exam-take/{_it['resource_id']}?from=lesson&lesson={row['id']}&item={_it['id']}"
            if _rt == "exam" and str(_it.get("resource_id") or "").isdigit()
            else _item_url(str(row["id"]), _it)
        )
        item_urls[_iid] = _url
        if _rt in ("html", "download", "link") and not _url:
            missing_ids.add(_iid)
    out_stages = []
    passed_now = False
    for s in stages:
        st_items = [it for it in items if int(it.get("stage_id") or 0) == int(s["id"])]
        stage_done = bool(st_items) and all(done.get(int(it["id"]), {}).get("done")
                                            for it in st_items
                                            if int(it.get("required") or 0) == 1 and it.get("resource_type") != "activity")
        # 整节课为单位：环节只表示“完成/未完成”，没有“当前环节”概念
        state = "done" if stage_done else "todo"
        out_stages.append({
            "id": int(s["id"]), "seq": int(s.get("seq") or 0), "type": s.get("type") or "custom",
            "name": s.get("name") or "", "minutes": int(s.get("minutes") or 0),
            "note": s.get("note") or "", "state": state, "done": stage_done,
            "items": [{
                "item_id": int(it["id"]), "type": it.get("resource_type"),
                "title": it.get("title") or "",
                "instruction": it.get("instruction") or "",
                "minutes": int(it.get("minutes") or 0),
                "required": bool(int(it.get("required") or 0)),
                "done": bool(done.get(int(it["id"]), {}).get("done")),
                "status_text": str(done.get(int(it["id"]), {}).get("text") or ""),
                "state": str(done.get(int(it["id"]), {}).get("state") or ""),
                "percent": done.get(int(it["id"]), {}).get("percent"),
                "check_rating": str(done.get(int(it["id"]), {}).get("check_rating") or ""),
                "done_mode": str(_done_rule_of(it).get("mode") or "auto"),
                "done_rule": _done_rule_of(it),
                "score": done.get(int(it["id"]), {}).get("score"),
                "score_pct": done.get(int(it["id"]), {}).get("pct"),
                "unavailable": int(it["id"]) in missing_ids,
                "payload": _parse_payload(it.get("payload")),
                "url": item_urls[int(it["id"])],
            } for it in st_items],
        })
    try:
        from backend.reward_engine import REWARD_CONFIG as _RC
        reward_points = int(_RC.get("lesson", {}).get("participation") or 0)
    except Exception:
        reward_points = 0
    return {
        "id": row["id"],
        "reward_points": reward_points,
        "subject": row.get("subject") or "",
        "title": row.get("title") or "",
        "note": row.get("note") or "",
        "teacher": {"username": row.get("creator_username") or "",
                    "name": names.get(str(row.get("creator_username") or ""), "")},
        "target_scope": row.get("target_scope") or "teacher_classes",
        "published_at": row.get("published_at") or "",
        "closed_at": row.get("closed_at") or "",
        "version": int(row.get("version") or 1),
        "live": live,
        "can_makeup": bool(_row_end_dt(row) and _student_can_act(row)),
        "makeup_until": _makeup_until(row),
        "progress": _progress_of(items, done),
        "stages": out_stages,
    }


# ── 请求模型 ──

class StageIn(BaseModel):
    id: int | None = None
    type: str = "custom"
    name: str
    minutes: int = 0
    note: str = ""


class ItemIn(BaseModel):
    id: int | None = None
    stage_idx: int = 0
    resource_type: str
    resource_id: str = ""
    payload: dict | None = None
    title: str = ""
    instruction: str = ""
    minutes: int = 0
    required: int = 1
    done_kind: str = "auto"
    done_rule: dict | None = None
    checkpoint_count: int = 0


class SaveListRequest(BaseModel):
    version: int | None = None
    subject: str = ""
    title: str
    note: str = ""
    course_id: int = 0
    kp_ids: str = ""
    target_scope: str = "teacher_classes"
    target_grade: str = ""
    target_class: str = ""
    target_users: str = ""
    target_minutes: int = 40
    stages: list[StageIn] = []
    items: list[ItemIn] = []
    publish: bool = False


class PublishBody(BaseModel):
    confirm_replace: bool = False


class CloneBody(BaseModel):
    title: str | None = None
    target_scope: str | None = None
    target_grade: str | None = None
    target_class: str | None = None
    target_users: str | None = None


class DoneBody(BaseModel):
    done: bool = True


class RemindBody(BaseModel):
    """可选：只提醒当前筛选出的学生；不传则提醒全部未完成。"""
    usernames: list[str] = []


class HeartbeatBody(BaseModel):
    active_seconds: float = 0
    scroll_pct: float = 0
    media_pct: float = 0
    has_media: bool = False
    interactions: int = 0
    visible: bool = True


# /manage 卡片用的完成人数缓存：(list_id, version) -> (ts, finished, expected)
_MANAGE_PROGRESS_CACHE: dict[tuple[str, int], tuple[float, int, int]] = {}
_PROGRESS_CACHE: dict[tuple[str, int], tuple[float, dict[str, Any]]] = {}
_PROGRESS_TTL = 60


def _invalidate_progress(list_id: str) -> None:
    for k in [k for k in _PROGRESS_CACHE if k[0] == str(list_id)]:
        _PROGRESS_CACHE.pop(k, None)


async def _broadcast_live(list_id: str, stage_id: int = 0, version: int = 0, event: str = "") -> None:
    """向 /api/ws/lesson 广播课堂事件（学生端收到后刷新 /current）。"""
    try:
        from backend.api.lesson_live_ws import hub
        await hub.broadcast({"type": "lesson_live", "list_id": list_id,
                             "stage_id": int(stage_id or 0), "version": int(version or 0),
                             "event": event})
    except Exception as e:
        logger.debug(f"[lesson-list] 实时广播失败: {e}")


# ── 教师端 ──

@router.get("/manage", summary="我的清单（active/draft/history）")
async def manage_lists(request: Request, progress: int = 0):
    """progress=1 时顺带算"授课中"清单的完成人数（首页卡专用，最多 3 条，60 秒缓存）。"""
    user = get_current_user(request)
    if not _can_manage(user):
        raise HTTPException(status_code=403, detail="仅教师和管理员可管理清单")
    if _is_admin(user):
        rows = execute_query_dict(
            """SELECT * FROM lesson_lists
               ORDER BY CASE status WHEN 'active' THEN 0 WHEN 'draft' THEN 1 ELSE 2 END,
                        COALESCE(sort_order,0) ASC, updated_at DESC, created_at DESC LIMIT 100""")
    else:
        rows = execute_query_dict(
            """SELECT * FROM lesson_lists WHERE creator_username=?
               ORDER BY CASE status WHEN 'active' THEN 0 WHEN 'draft' THEN 1 ELSE 2 END,
                        COALESCE(sort_order,0) ASC, updated_at DESC, created_at DESC LIMIT 100""",
            (user["username"],))
    rows = [_row_to_list(r) for r in rows]
    ids = [r["id"] for r in rows]
    names = _teacher_names({str(r.get("creator_username") or "") for r in rows})
    _scope_cache: dict[str, list[dict[str, Any]]] = {}
    _progress_budget = 3
    course_ids = sorted({int(r.get("course_id") or 0) for r in rows} - {0})
    course_names: dict[int, str] = {}
    if course_ids:
        _phc = ",".join("?" for _ in course_ids)
        course_names = {int(x[0]): str(x[1] or "")
                        for x in execute_query(f"SELECT id, name FROM courses WHERE id IN ({_phc})",
                                               tuple(course_ids))}
    stage_counts: dict[str, int] = {}
    item_counts: dict[str, tuple[int, int]] = {}
    if ids:
        ph = ",".join("?" for _ in ids)
        for r in execute_query(
                f"SELECT list_id, COUNT(*) FROM lesson_stages WHERE list_id IN ({ph}) GROUP BY list_id",
                tuple(ids)):
            stage_counts[str(r[0])] = int(r[1])
        for r in execute_query(
                f"""SELECT list_id, COUNT(*), SUM(CASE WHEN required=1 THEN 1 ELSE 0 END)
                    FROM lesson_list_items WHERE list_id IN ({ph}) GROUP BY list_id""",
                tuple(ids)):
            item_counts[str(r[0])] = (int(r[1]), int(r[2] or 0))
    out = []
    _roster_cache: dict[tuple[str, str, str, str, str], list[dict[str, Any]]] = {}
    for r in rows:
        d = dict(r)
        d["stage_count"] = stage_counts.get(r["id"], 0)
        d["item_count"] = item_counts.get(r["id"], (0, 0))[0]
        d["required_count"] = item_counts.get(r["id"], (0, 0))[1]
        roster: list[dict[str, Any]] = []
        if r["status"] == "active":
            _rkey = (str(r["creator_username"]), str(r["target_scope"] or ""),
                     str(r["target_grade"] or ""), str(r["target_class"] or ""),
                     str(r["target_users"] or ""))
            if _rkey not in _roster_cache:
                try:
                    _roster_cache[_rkey] = get_students_by_scope(
                        r["creator_username"], target_scope=r["target_scope"],
                        target_grade=r["target_grade"], target_class=r["target_class"],
                        target_users=r["target_users"]) or []
                except Exception:
                    _roster_cache[_rkey] = []
            roster = _roster_cache[_rkey]
            d["student_count"] = len(roster)
        else:
            d["student_count"] = 0
        # 完成人数：只算授课中的清单（首页卡最多显示 3 条）；859 人实测 0.1s 以内
        if roster and progress and d.get("live_status") == "running" and _progress_budget > 0:
            _progress_budget -= 1
            _key = (str(r["id"]), int(d.get("version") or 0))
            _hit = _MANAGE_PROGRESS_CACHE.get(_key)
            _now_ts = time.time()
            if _hit and _now_ts - _hit[0] < 60:
                d["finished_count"], d["expected_count"] = _hit[1], _hit[2]
            else:
                try:
                    _req, _students, _ic, _dm = _progress_compute(d, _item_rows(str(r["id"])), roster)
                    _fin, _exp = sum(1 for x in _students if x["finished"]), len(_students)
                except Exception as e:
                    logger.warning(f"[lesson-list] 卡片完成人数计算失败: {e}")
                    _fin, _exp = 0, d["student_count"]
                d["finished_count"], d["expected_count"] = _fin, _exp
                _MANAGE_PROGRESS_CACHE[_key] = (_now_ts, _fin, _exp)
                if len(_MANAGE_PROGRESS_CACHE) > 300:
                    _cut_ts = _now_ts - 600
                    for _k in [k for k, v in _MANAGE_PROGRESS_CACHE.items() if v[0] < _cut_ts]:
                        _MANAGE_PROGRESS_CACHE.pop(_k, None)
        d["teacher_name"] = names.get(str(d.get("creator_username") or ""),
                                      str(d.get("creator_username") or ""))
        d["course_name"] = course_names.get(int(d.get("course_id") or 0), "")
        _creator = str(d.get("creator_username") or "")
        if _creator not in _scope_cache:
            try:
                from backend.permission_service import get_teacher_scope
                _scope_cache[_creator] = get_teacher_scope(_creator)
            except Exception:
                _scope_cache[_creator] = []
        d["scope_text"] = _scope_text_of(d, _scope_cache[_creator])
        out.append(d)
    return {"lists": out}


class ReorderBody(BaseModel):
    ids: list[str] = []


@router.post("/manage/reorder", summary="清单拖拽排序（按传入顺序写 sort_order）")
async def reorder_lists(body: ReorderBody, request: Request):
    """教师/管理员拖动卡片后调用；只改展示顺序，不动 updated_at（避免排序后卡片显示"刚更新"）。"""
    user = get_current_user(request)
    if not _can_manage(user):
        raise HTTPException(status_code=403, detail="仅教师和管理员可调整顺序")
    ids = [str(x) for x in (body.ids or [])]
    if not ids:
        return {"ok": True, "n": 0}
    if len(ids) > 200:
        raise HTTPException(status_code=400, detail="一次最多调整 200 条")
    uniq = list(dict.fromkeys(ids))
    ph = ",".join("?" for _ in uniq)
    rows = execute_query_dict(
        f"SELECT id, creator_username FROM lesson_lists WHERE id IN ({ph})", tuple(uniq))
    by_id = {str(r["id"]): r for r in rows}
    if len(by_id) != len(uniq):
        raise HTTPException(status_code=400, detail="包含不存在或不可见的清单")
    if not _is_admin(user):
        if any(str(r["creator_username"]) != user["username"] for r in rows):
            raise HTTPException(status_code=403, detail="只能调整自己的清单顺序")
    with get_transaction() as conn:
        c = conn.cursor()
        for i, lid in enumerate(uniq):
            c.execute("UPDATE lesson_lists SET sort_order=? WHERE id=?", ((i + 1) * 10, lid))
    return {"ok": True, "n": len(uniq)}


@router.post("", summary="创建清单（整单保存）")
async def create_list(req: SaveListRequest, request: Request):
    user = get_current_user(request)
    if not _can_manage(user):
        raise HTTPException(status_code=403, detail="仅教师和管理员可创建清单")
    list_id = _save(None, req, user)
    _audit(list_id, req.title, user, "create", f"环节 {len(req.stages)} · 条目 {len(req.items)}")
    if req.publish:
        _audit(list_id, req.title, user, "publish", "创建时发布")
        await _broadcast_live(list_id, 0, 0, "publish")
    return {"id": list_id, "message": "已保存"}


@router.get("/detail/{list_id}", summary="读取清单（编辑回填）")
async def get_list(list_id: str, request: Request):
    user = get_current_user(request)
    row = _load_list(list_id)
    if not row:
        raise HTTPException(status_code=404, detail="清单不存在")
    _assert_owner(row, user)
    return {"list": {**row,
                     "stages": _stage_rows(list_id),
                     "items": _item_rows(list_id)}}


# 学生视角预览用的「假学号」：库里不存在这个用户，完成判定必然全部落到「未开始」，
# 于是既能拿到各类型贴合学生端的占位文案（未考/未做/未看/未听…），又不读取任何真实学生数据。
PREVIEW_FRESH_USER = "__lesson_preview__"


@router.get("/preview/{list_id}", summary="学生视角预览（只读，不读取任何学生数据）")
async def preview_list(list_id: str, request: Request):
    user = get_current_user(request)
    if not _can_manage(user):
        raise HTTPException(status_code=403, detail="仅教师或管理员可预览")
    row = _load_list(list_id)
    if not row:
        raise HTTPException(status_code=404, detail="清单不存在")
    _assert_owner(row, user)
    items = _item_rows(list_id)
    stages = _stage_rows(list_id)
    done = _done_map(row, items, PREVIEW_FRESH_USER)
    names = _teacher_names({str(row.get("creator_username") or "")})
    return {"list": _build_student_list(row, stages, items, done, names), "preview": True}


@router.put("/{list_id}", summary="全量保存（环节/条目整组替换，保留已存在 id）")
async def update_list(list_id: str, req: SaveListRequest, request: Request):
    user = get_current_user(request)
    row = _load_list(list_id)
    if not row:
        raise HTTPException(status_code=404, detail="清单不存在")
    _assert_owner(row, user)
    if row["status"] == "closed":
        raise HTTPException(status_code=400, detail="已结束的清单不可编辑，请克隆后再改")
    if req.version is not None and int(req.version) != int(row["version"]):
        raise HTTPException(status_code=409, detail="清单已被更新，请刷新后重试")
    _save(list_id, req, user)
    _audit(list_id, req.title, user, "update",
           f"环节 {len(req.stages)} · 条目 {len(req.items)}" + (" · 同时发布" if req.publish else ""))
    if req.publish:
        _audit(list_id, req.title, user, "publish", "保存并发布")
        await _broadcast_live(list_id, 0, 0, "publish")
    elif row.get("status") == "active":
        # 进行中的清单保存后静默广播，让学生端尽快看到内容更新（不发通知）
        await _broadcast_live(list_id, 0, 0, "update")
    return {"id": list_id, "message": "已保存"}


def _save(list_id: str | None, req: SaveListRequest, user: dict[str, Any]) -> str:
    title = str(req.title or "").strip()
    if not title:
        raise HTTPException(status_code=400, detail="清单标题不能为空")
    if len(title) > LIST_TITLE_MAX:
        raise HTTPException(status_code=400, detail=f"标题最长 {LIST_TITLE_MAX} 字")
    if len(str(req.note or "")) > LIST_NOTE_MAX:
        raise HTTPException(status_code=400, detail=f"开场语最长 {LIST_NOTE_MAX} 字")
    if not req.stages:
        raise HTTPException(status_code=400, detail="至少需要一个环节")
    if len(req.stages) > STAGE_MAX:
        raise HTTPException(status_code=400, detail=f"环节最多 {STAGE_MAX} 个")
    if len(req.items) > ITEM_MAX:
        raise HTTPException(status_code=400, detail=f"条目最多 {ITEM_MAX} 个")
    for s in req.stages:
        nm = str(s.name or "").strip()
        if not nm:
            raise HTTPException(status_code=400, detail="环节名称不能为空")
        if len(nm) > 30:
            raise HTTPException(status_code=400, detail="环节名称最长 30 字")
        if s.type not in STAGE_TYPES:
            raise HTTPException(status_code=400, detail="环节类型无效")
        if not (0 <= int(s.minutes) <= 180):
            raise HTTPException(status_code=400, detail="环节时长需在 0-180 分钟")
    for it in req.items:
        rt = str(it.resource_type or "")
        if rt not in ALLOWED_TYPES:
            raise HTTPException(status_code=400, detail=f"不支持的资源类型: {rt}")
        if len(str(it.title or "")) > ITEM_TITLE_MAX:
            raise HTTPException(status_code=400, detail=f"条目标题最长 {ITEM_TITLE_MAX} 字")
        if len(str(it.instruction or "")) > ITEM_INSTR_MAX:
            raise HTTPException(status_code=400, detail=f"要求说明最长 {ITEM_INSTR_MAX} 字")
        if not (0 <= int(it.minutes) <= 180):
            raise HTTPException(status_code=400, detail="条目时长需在 0-180 分钟")
        if int(it.required) not in (0, 1):
            raise HTTPException(status_code=400, detail="必做标记无效")
        dk = str(it.done_kind or "auto")
        if dk not in DONE_KINDS:
            raise HTTPException(status_code=400, detail="完成方式无效")
        rule = _norm_done_rule(it.done_rule, rt) if it.done_rule else _default_done_rule(rt)
        mode = str(rule.get("mode") or "auto")
        if mode in ("read", "media", "auto"):
            dk = "auto"
        elif mode == "confirm":
            dk = "manual"
        elif mode == "none":
            dk = "none"
        if dk == "auto" and rt in MANUAL_FALLBACK:
            dk, rule["mode"] = "manual", "confirm"
        it.done_kind = dk
        it.done_rule = rule
    _assert_target_scope(user, req.target_scope, req.target_grade, req.target_class, req.target_users)

    now = _now()
    removed_info: list[str] = []
    with get_transaction() as conn:
        c = conn.cursor()
        if list_id is None:
            list_id = f"ll_{user['username']}_{int(time.time())}_{uuid.uuid4().hex[:8]}"
            c.execute("SELECT COALESCE(MAX(sort_order),0)+1 FROM lesson_lists WHERE creator_username=?",
                      (user["username"],))
            next_order = int(c.fetchone()[0] or 1)
            c.execute(
                """INSERT INTO lesson_lists
                   (id, creator_username, subject, title, note, course_id, kp_ids,
                    target_scope, target_grade, target_class, target_users, auto_minutes,
                    status, version, sort_order, created_at, updated_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,'draft',1,?,?,?)""",
                (list_id, user["username"], str(req.subject or "").strip(), title,
                 str(req.note or ""), int(req.course_id or 0), str(req.kp_ids or ""),
                 req.target_scope, req.target_grade, req.target_class, req.target_users,
                 max(1, min(180, int(req.target_minutes or 40))),
                 next_order, now, now))
        else:
            c.execute(
                """UPDATE lesson_lists SET subject=?, title=?, note=?, course_id=?, kp_ids=?,
                   target_scope=?, target_grade=?, target_class=?, target_users=?, auto_minutes=?,
                   version=version+1, updated_at=? WHERE id=?""",
                (str(req.subject or "").strip(), title, str(req.note or ""),
                 int(req.course_id or 0), str(req.kp_ids or ""),
                 req.target_scope, req.target_grade, req.target_class, req.target_users,
                 max(1, min(180, int(req.target_minutes or 40))),
                 now, list_id))

        # 环节：保留已有 id（自查记录挂在条目 id 上，不能整组重建）
        c.execute("SELECT id FROM lesson_stages WHERE list_id=?", (list_id,))
        old_stage_ids = {int(r[0]) for r in c.fetchall()}
        stage_ids: list[int] = []
        for idx, s in enumerate(req.stages):
            sid = int(s.id) if (s.id and int(s.id) in old_stage_ids) else None
            if sid:
                c.execute(
                    "UPDATE lesson_stages SET seq=?, type=?, name=?, minutes=?, note=? WHERE id=?",
                    (idx, s.type, str(s.name).strip(), int(s.minutes), str(s.note or ""), sid))
            else:
                c.execute(
                    """INSERT INTO lesson_stages (list_id, seq, type, name, minutes, note, created_at)
                       VALUES (?,?,?,?,?,?,?)""",
                    (list_id, idx, s.type, str(s.name).strip(), int(s.minutes), str(s.note or ""), now))
                sid = int(c.lastrowid)
            stage_ids.append(sid)

        # 条目：同样按 id 增量更新；stage_idx → 实际 stage_id
        c.execute("SELECT id FROM lesson_list_items WHERE list_id=?", (list_id,))
        old_item_ids = {int(r[0]) for r in c.fetchall()}
        kept_items: list[int] = []
        for idx, it in enumerate(req.items):
            stage_idx = int(it.stage_idx) if 0 <= int(it.stage_idx) < len(stage_ids) else 0
            sid = stage_ids[stage_idx] if stage_ids else 0
            payload = json.dumps(it.payload or {}, ensure_ascii=False)
            rule_json = json.dumps(it.done_rule or _default_done_rule(rt), ensure_ascii=False)
            iid = int(it.id) if (it.id and int(it.id) in old_item_ids) else None
            if iid:
                c.execute(
                    """UPDATE lesson_list_items SET stage_id=?, seq=?, resource_type=?, resource_id=?,
                       payload=?, title=?, instruction=?, minutes=?, required=?, done_kind=?,
                       done_rule=? WHERE id=?""",
                    (sid, idx, it.resource_type, str(it.resource_id or ""), payload,
                     str(it.title or ""), str(it.instruction or ""), int(it.minutes),
                     int(it.required), str(it.done_kind or "auto"), rule_json, iid))
            else:
                c.execute(
                    """INSERT INTO lesson_list_items
                       (list_id, stage_id, seq, resource_type, resource_id, payload, title,
                        instruction, minutes, required, done_kind, done_rule, created_at)
                       VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (list_id, sid, idx, it.resource_type, str(it.resource_id or ""), payload,
                     str(it.title or ""), str(it.instruction or ""), int(it.minutes),
                     int(it.required), str(it.done_kind or "auto"), rule_json, now))
                iid = int(c.lastrowid)
            kept_items.append(iid)

        # 清理被移除条目的自查记录（避免孤儿数据）
        removed_items = list(old_item_ids - set(kept_items))
        if removed_items:
            phd = ",".join("?" for _ in removed_items)
            try:
                for rr in c.execute(
                        f"SELECT id, title, resource_type FROM lesson_list_items WHERE id IN ({phd})",
                        tuple(removed_items)).fetchall():
                    removed_info.append(f"{rr[1] or rr[2]}(id={rr[0]})")
            except Exception:
                pass
            c.execute(f"DELETE FROM lesson_list_done WHERE item_id IN ({phd})", tuple(removed_items))
            c.execute(f"DELETE FROM lesson_item_progress WHERE item_id IN ({phd})", tuple(removed_items))
            c.execute(f"DELETE FROM lesson_item_checks WHERE item_id IN ({phd})", tuple(removed_items))

        # 清理被移除的条目与环节
        if kept_items:
            ph = ",".join("?" for _ in kept_items)
            c.execute(f"DELETE FROM lesson_list_items WHERE list_id=? AND id NOT IN ({ph})",
                      tuple([list_id] + kept_items))
        else:
            c.execute("DELETE FROM lesson_list_items WHERE list_id=?", (list_id,))
        if stage_ids:
            ph = ",".join("?" for _ in stage_ids)
            c.execute(f"DELETE FROM lesson_stages WHERE list_id=? AND id NOT IN ({ph})",
                      tuple([list_id] + stage_ids))
        else:
            c.execute("DELETE FROM lesson_stages WHERE list_id=?", (list_id,))

    if removed_info:
        _audit(list_id, title, user, "update", "删除条目：" + "；".join(removed_info)[:450])
    if req.publish:
        _do_publish(list_id, user, notify=True)
    return list_id


def _do_publish(list_id: str, user: dict[str, Any], notify: bool = True) -> dict[str, Any]:
    row = _load_list(list_id)
    if not row:
        raise HTTPException(status_code=404, detail="清单不存在")
    _assert_owner(row, user)
    if row["status"] == "closed":
        raise HTTPException(status_code=400, detail="已结束的清单不能重新发布，请克隆后再用")
    item_count = execute_query("SELECT COUNT(*) FROM lesson_list_items WHERE list_id=?", (list_id,))[0][0]
    if not item_count:
        raise HTTPException(status_code=400, detail="清单还没有条目，不能发布")
    _assert_no_pending(list_id)
    _assert_resources_ready(list_id)
    now = _now()
    # 周计划多单并存（拍板 2026-12-03）：发布不再自动结课同学科旧单；
    # 学生端按 live > published_at 排序展示，教师仍可手动「结课」。
    others = execute_query(
        """SELECT COUNT(*) FROM lesson_lists
           WHERE creator_username=? AND subject=? AND status='active' AND id<>?""",
        (row["creator_username"], row["subject"], list_id))[0][0]
    execute_insert_update(
        """UPDATE lesson_lists SET status='active',
           published_at=CASE WHEN IFNULL(published_at,'')='' THEN ? ELSE published_at END,
           version=version+1, updated_at=? WHERE id=?""",
        (now, now, list_id))
    # 2026-12-03 起：发布不再通知学生（此时学生尚不可见，通知会落到空页面）；
    # 主通知改到「开始上课」（见 start_live）。
    return {"ok": True, "other_active": int(others)}


@router.post("/{list_id}/publish", summary="发布（进入待开课）")
async def publish_list(list_id: str, body: PublishBody, request: Request):
    user = get_current_user(request)
    res = _do_publish(list_id, user, notify=True)
    row = _load_list(list_id)
    _audit(list_id, (row or {}).get("title") or "", user, "publish",
           f"同学科其他进行中 {int(res.get('other_active') or 0)} 张")
    return res


@router.post("/{list_id}/start", summary="开始上课")
async def start_live(list_id: str, request: Request):
    user = get_current_user(request)
    row = _load_list(list_id)
    if not row:
        raise HTTPException(status_code=404, detail="清单不存在")
    _assert_owner(row, user)
    if row["status"] not in ("active", "closed"):
        raise HTTPException(status_code=400, detail="请先发布再开始上课")
    _assert_no_pending(list_id)
    _assert_resources_ready(list_id)
    stages = _stage_rows(list_id)
    if not stages:
        raise HTTPException(status_code=400, detail="清单没有环节")
    was_closed = row["status"] == "closed"
    now = _now()
    new_version = int(row.get("version") or 0) + 1
    execute_insert_update(
        """UPDATE lesson_lists SET status='active', closed_at=NULL, live_status='running',
           current_stage_id=?, live_started_at=?, version=?, updated_at=? WHERE id=?""",
        (int(stages[0]["id"]), now, new_version, now, list_id))
    try:
        from backend.api.notification_router import notify_users_by_scope
        notify_users_by_scope(
            row["creator_username"], "lesson",
            f"课堂清单已开始：{row['title']}",
            f"老师已开始上课（{now[11:19]}），点击进入课堂清单，按自己的节奏完成即可。",
            related_link=f"/lesson-list?open={list_id}",
            target_scope=row["target_scope"], target_grade=row["target_grade"],
            target_class=row["target_class"], target_users=row["target_users"],
            source_type="lesson", source_id=list_id, merge_unread=True)
    except Exception as e:
        logger.warning(f"[lesson-list] 开课通知失败: {e}")
    _audit(list_id, row["title"], user, "start",
           "重新开始授课（原已结束）" if was_closed else "开始授课")
    await _broadcast_live(list_id, int(stages[0]["id"]), new_version, "start")
    return {"ok": True, "current_stage_id": int(stages[0]["id"])}


@router.post("/{list_id}/end", summary="下课（清单保持可补学）")
async def end_live(list_id: str, request: Request):
    user = get_current_user(request)
    row = _load_list(list_id)
    if not row:
        raise HTTPException(status_code=404, detail="清单不存在")
    _assert_owner(row, user)
    if row["status"] == "closed":
        return {"ok": True, "already": True}
    now = _now()
    new_version = int(row.get("version") or 0) + 1
    until = ((datetime.now() + timedelta(days=MAKEUP_DAYS)).strftime("%Y-%m-%d %H:%M")
             if MAKEUP_DAYS > 0 else "")
    # 下课时直接归档：学生端立刻进入「已结束/补学」，不再需要老师第二次点「归档」
    execute_insert_update(
        """UPDATE lesson_lists SET status='closed', live_status='', closed_at=?, updated_at=?,
           version=? WHERE id=?""",
        (now, now, new_version, list_id))
    participants = _list_participants(list_id)
    if participants:
        try:
            from backend.api.notification_router import notify_users
            notify_users(
                participants, "lesson", f"课堂已结束：{row['title']}",
                (f"老师已结束本节课，可在 {until} 前补学。" if until else "老师已结束本节课。"),
                related_link=f"/lesson-list?open={list_id}",
                source_type="lesson", source_id=list_id, merge_unread=True)
        except Exception as e:
            logger.warning(f"[lesson-list] 下课通知失败: {e}")
    _audit(list_id, row["title"], user, "end",
           f"结束授课并归档{('（补学至 ' + until + '）') if until else ''}")
    await _broadcast_live(list_id, 0, new_version, "close")
    return {"ok": True, "closed": True, "makeup_until": until}


@router.post("/{list_id}/close", summary="归档（学生转入已结束）")
async def close_list(list_id: str, request: Request):
    user = get_current_user(request)
    row = _load_list(list_id)
    if not row:
        raise HTTPException(status_code=404, detail="清单不存在")
    _assert_owner(row, user)
    if row["status"] == "closed":
        return {"ok": True, "already": True}
    now = _now()
    new_version = int(row.get("version") or 0) + 1
    execute_insert_update(
        """UPDATE lesson_lists SET status='closed', live_status='', closed_at=?, updated_at=?,
           version=? WHERE id=?""", (now, now, new_version, list_id))
    if str(row.get("live_started_at") or ""):
        participants = _list_participants(list_id)
        if participants:
            until = ((datetime.now() + timedelta(days=MAKEUP_DAYS)).strftime("%Y-%m-%d %H:%M")
                     if MAKEUP_DAYS > 0 else "")
            try:
                from backend.api.notification_router import notify_users
                notify_users(
                    participants, "lesson", f"课堂已结束：{row['title']}",
                    (f"老师已结束本节课，可在 {until} 前补学。" if until else "老师已结束本节课。"),
                    related_link=f"/lesson-list?open={list_id}",
                    source_type="lesson", source_id=list_id, merge_unread=True)
            except Exception as e:
                logger.warning(f"[lesson-list] 归档通知失败: {e}")
    _audit(list_id, row["title"], user, "close", "归档")
    await _broadcast_live(list_id, 0, new_version, "close")
    return {"ok": True}


@router.post("/{list_id}/clone", summary="克隆为新课草稿（可换班级）")
async def clone_list(list_id: str, body: CloneBody, request: Request):
    user = get_current_user(request)
    row = _load_list(list_id)
    if not row:
        raise HTTPException(status_code=404, detail="清单不存在")
    _assert_owner(row, user)
    now = _now()
    new_id = f"ll_{row['creator_username']}_{int(time.time())}_{uuid.uuid4().hex[:8]}"
    scope = body.target_scope or row["target_scope"]
    grade = body.target_grade if body.target_grade is not None else row["target_grade"]
    cls = body.target_class if body.target_class is not None else row["target_class"]
    users = body.target_users if body.target_users is not None else row["target_users"]
    _assert_target_scope(user, scope, grade, cls, users)
    title = (body.title or f"{row['title']}（副本）").strip()[:LIST_TITLE_MAX]
    with get_transaction() as conn:
        c = conn.cursor()
        c.execute("SELECT COALESCE(MAX(sort_order),0)+1 FROM lesson_lists WHERE creator_username=?",
                  (row["creator_username"],))
        next_order = int(c.fetchone()[0] or 1)
        c.execute(
            """INSERT INTO lesson_lists
               (id, creator_username, subject, title, note, course_id, kp_ids,
                target_scope, target_grade, target_class, target_users, auto_minutes,
                status, version, sort_order, created_at, updated_at)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,'draft',1,?,?,?)""",
            (new_id, row["creator_username"], row["subject"], title, row["note"],
             row["course_id"], row["kp_ids"], scope, grade, cls, users,
             int(row.get("auto_minutes") or 40), next_order, now, now))
        stage_map: dict[int, int] = {}
        for s in _stage_rows(list_id):
            c.execute(
                """INSERT INTO lesson_stages (list_id, seq, type, name, minutes, note, created_at)
                   VALUES (?,?,?,?,?,?,?)""",
                (new_id, s["seq"], s["type"], s["name"], s["minutes"], s["note"], now))
            stage_map[int(s["id"])] = int(c.lastrowid)
        for it in _item_rows(list_id):
            c.execute(
                """INSERT INTO lesson_list_items
                   (list_id, stage_id, seq, resource_type, resource_id, payload, title,
                    instruction, minutes, required, done_kind, done_rule, created_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (new_id, stage_map.get(int(it["stage_id"] or 0), 0), it["seq"],
                 it["resource_type"], it["resource_id"],
                 json.dumps(it["payload"], ensure_ascii=False),
                 it["title"], it["instruction"], it["minutes"], it["required"],
                 it["done_kind"], json.dumps(it.get("done_rule") or _default_done_rule(it["resource_type"]), ensure_ascii=False), now))
    _audit(new_id, title, user, "clone", f"克隆自 {list_id}")
    return {"id": new_id, "message": "已克隆为草稿"}


@router.delete("/{list_id}", summary="删除清单（仅草稿/已结束）")
async def delete_list(list_id: str, request: Request):
    user = get_current_user(request)
    row = _load_list(list_id)
    if not row:
        raise HTTPException(status_code=404, detail="清单不存在")
    _assert_owner(row, user)
    _audit(list_id, row["title"], user, "delete", f"状态 {row.get('status')} / 授课 {row.get('live_status') or '未开始'}")
    # 进行中的清单允许删除；若学生可能已看到，先发“已取消”通知
    if row.get("status") == "active" and str(row.get("live_started_at") or ""):
        try:
            from backend.api.notification_router import notify_users_by_scope
            notify_users_by_scope(
                row["creator_username"], "lesson",
                f"课堂清单已取消：{row['title']}",
                "老师撤回了本节课的课堂清单。",
                related_link="/lesson-list",
                target_scope=row["target_scope"], target_grade=row["target_grade"],
                target_class=row["target_class"], target_users=row["target_users"],
                source_type="lesson_cancel", source_id=list_id)
        except Exception as e:
            logger.warning(f"[lesson-list] 取消通知失败: {e}")
    with get_transaction() as conn:
        c = conn.cursor()
        c.execute("SELECT id FROM lesson_list_items WHERE list_id=?", (list_id,))
        ids = [int(r[0]) for r in c.fetchall()]
        if ids:
            ph = ",".join("?" for _ in ids)
            c.execute(f"DELETE FROM lesson_list_done WHERE item_id IN ({ph})", tuple(ids))
            c.execute(f"DELETE FROM lesson_item_progress WHERE item_id IN ({ph})", tuple(ids))
            c.execute(f"DELETE FROM lesson_item_checks WHERE item_id IN ({ph})", tuple(ids))
        c.execute("DELETE FROM lesson_list_items WHERE list_id=?", (list_id,))
        c.execute("DELETE FROM lesson_stages WHERE list_id=?", (list_id,))
        c.execute("DELETE FROM notifications WHERE source_type='lesson' AND source_id=?", (list_id,))
        c.execute("DELETE FROM lesson_lists WHERE id=?", (list_id,))
    _invalidate_progress(list_id)
    await _broadcast_live(list_id, 0, 0, "delete")
    return {"ok": True}


def _avg_pct(students: list[dict[str, Any]], item_id: int) -> float | None:
    """条目级班级均分（百分制，保留 1 位小数）；无人有分返回 None。"""
    vals = [s["scores"][str(item_id)] for s in students
            if (s.get("scores") or {}).get(str(item_id)) is not None]
    if not vals:
        return None
    return round(sum(vals) / len(vals), 1)


def _progress_compute(row: dict[str, Any], items: list[dict[str, Any]], roster: list[dict[str, Any]]):
    """进度/导出共用：返回 (req_total, students, item_done_count, dm_all)"""
    req_total = sum(1 for it in items if int(it.get("required") or 0) == 1
                    and it.get("resource_type") != "activity")
    unames = [str(x.get("username") or "") for x in roster if x.get("username")]
    dm_all = _done_map_batch(row, items, unames)
    # 条目级证据：进度弹窗抽屉/导出用；一次查询整张清单，不按学生循环
    evid_by_user: dict[str, dict[str, dict[str, Any]]] = {}
    try:
        for r in execute_query_dict(
                """SELECT student_username, item_id, state, active_seconds, max_scroll_pct,
                          media_pct, check_score, last_heartbeat_at
                   FROM lesson_item_progress WHERE list_id=?""", (str(row["id"]),)):
            u = str(r.get("student_username") or "")
            if not u:
                continue
            evid_by_user.setdefault(u, {})[str(r.get("item_id"))] = {
                "state": str(r.get("state") or ""),
                "active_seconds": round(float(r.get("active_seconds") or 0), 1),
                "scroll_pct": round(float(r.get("max_scroll_pct") or 0), 1),
                "media_pct": round(float(r.get("media_pct") or 0), 1),
                "check_score": (float(r["check_score"]) if r.get("check_score") is not None else None),
                "last_heartbeat_at": str(r.get("last_heartbeat_at") or ""),
            }
    except Exception as e:
        logger.warning(f"[lesson-list] 读取学习证据失败: {e}")
    students = []
    item_done_count = {int(it["id"]): 0 for it in items}
    for stu in roster:
        uname = str(stu.get("username") or "")
        if not uname:
            continue
        dm = dm_all.get(uname, {})
        dcount = sum(1 for it in items
                     if int(it.get("required") or 0) == 1
                     and it.get("resource_type") != "activity"
                     and dm.get(int(it["id"]), {}).get("done"))
        ok = bool(req_total) and dcount >= req_total
        scores: dict[str, float] = {}
        done_items: list[int] = []
        learning_items: dict[str, int] = {}
        check_items: list[int] = []
        check_ratings: dict[str, str] = {}
        states: dict[str, str] = {}
        for it in items:
            iid = int(it["id"])
            cell = dm.get(iid, {})
            if cell.get("done"):
                item_done_count[iid] += 1
                done_items.append(iid)
            if cell.get("pct") is not None:
                scores[str(iid)] = float(cell["pct"])
            if cell.get("state"):
                states[str(iid)] = str(cell["state"])
            if str(cell.get("state") or "") == "learning" and cell.get("percent") is not None:
                learning_items[str(iid)] = int(cell.get("percent") or 0)
            if str(cell.get("state") or "") == "check":
                check_items.append(iid)
            if cell.get("check_rating"):
                check_ratings[str(iid)] = str(cell.get("check_rating"))
        started = dcount > 0 or any(
            st in ("opened", "learning", "check", "done") for st in states.values())
        students.append({"username": uname, "name": stu.get("name") or "",
                         "grade": str(stu.get("grade") or ""),
                         "class_name": str(stu.get("class") or ""),
                         "done": dcount, "total": req_total, "finished": ok,
                         "started": started,
                         "scores": scores, "done_items": done_items,
                         "learning_items": learning_items, "check_items": check_items,
                         "check_ratings": check_ratings, "states": states,
                         "evidence": evid_by_user.get(uname, {})})
    return req_total, students, item_done_count, dm_all


@router.get("/{list_id}/progress", summary="完成矩阵（条目×学生）")
async def list_progress(list_id: str, request: Request):
    user = get_current_user(request)
    row = _load_list(list_id)
    if not row:
        raise HTTPException(status_code=404, detail="清单不存在")
    _assert_owner(row, user)
    items = _item_rows(list_id)
    roster = get_students_by_scope(
        row["creator_username"], target_scope=row["target_scope"],
        target_grade=row["target_grade"], target_class=row["target_class"],
        target_users=row["target_users"]) or []
    cache_key = (list_id, int(row.get("version") or 0))
    now_ts = time.time()
    cached = _PROGRESS_CACHE.get(cache_key)
    if cached and now_ts - cached[0] < _PROGRESS_TTL:
        return cached[1]

    req_total, students, item_done_count, _dm = _progress_compute(row, items, roster)
    rewarded_set: set[str] = set()
    try:
        for r in execute_query(
                "SELECT DISTINCT student_username FROM activity_rewards "
                "WHERE activity_type='lesson' AND activity_id=?", (list_id,)):
            if r and r[0]:
                rewarded_set.add(str(r[0]))
    except Exception as e:
        logger.warning(f"[lesson-list] 读取发奖名单失败: {e}")
    for x in students:
        x["rewarded"] = x["username"] in rewarded_set
    progress_items = [it for it in items
                      if str(it.get("resource_type") or "") not in ("activity", "pending")]
    payload = {
        "list_id": list_id,
        "status": str(row.get("status") or ""),
        "live_status": str(row.get("live_status") or ""),
        "can_makeup": bool(_student_can_act(row)),
        "makeup_until": _makeup_until(row),
        "expected_count": len(students),
        "truncated": False,
        "started_count": sum(1 for x in students if x.get("started")),
        "finished_count": sum(1 for x in students if x["finished"]),
        "rewarded_count": len(rewarded_set),
        "items": [{"item_id": int(it["id"]), "title": it.get("title") or "",
                   "resource_type": it.get("resource_type") or "",
                   "required": bool(int(it.get("required") or 0)),
                   "done_count": item_done_count.get(int(it["id"]), 0),
                   "avg_score": _avg_pct(students, int(it["id"]))} for it in progress_items],
        "students": students,
    }
    # 只保留该清单最新版本的缓存，避免版本递增后堆积
    for k in [k for k in _PROGRESS_CACHE if k[0] == list_id and k != cache_key]:
        _PROGRESS_CACHE.pop(k, None)
    _PROGRESS_CACHE[cache_key] = (now_ts, payload)
    return payload


@router.get("/{list_id}/progress/export", summary="导出进度 CSV")
async def export_progress(list_id: str, request: Request,
                          grade: str = Query(""), cls: str = Query("", alias="class"),
                          status: str = Query("all")):
    user = get_current_user(request)
    row = _load_list(list_id)
    if not row:
        raise HTTPException(status_code=404, detail="清单不存在")
    _assert_owner(row, user)
    items = _item_rows(list_id)
    roster = get_students_by_scope(
        row["creator_username"], target_scope=row["target_scope"],
        target_grade=row["target_grade"], target_class=row["target_class"],
        target_users=row["target_users"]) or []
    req_total, students, _cnt, dm_all = _progress_compute(row, items, roster)
    if grade:
        students = [x for x in students if x["grade"] == grade]
    if cls:
        students = [x for x in students if x["class_name"] == cls]
    if status == "done":
        students = [x for x in students if x["finished"]]
    elif status == "undone":
        students = [x for x in students if not x["finished"]]
    export_items = [it for it in items
                    if str(it.get("resource_type") or "") not in ("activity", "pending")]

    buf = io.StringIO()
    w = csv.writer(buf)
    head = ["学号", "姓名", "年级", "班级", "必做完成", "必做总数", "是否完成",
            "已打开条目", "有效学习时长(分钟)"]
    for it in export_items:
        tag = "必做" if int(it.get("required") or 0) == 1 else "选做"
        head.append(f"[{tag}] {it.get('title') or it.get('resource_type')}")
    w.writerow(head)
    for stu in students:
        dm = dm_all.get(stu["username"], {})
        evid = stu.get("evidence") or {}
        opened = len(evid)
        active_min = round(sum(float(v.get("active_seconds") or 0) for v in evid.values()) / 60, 1)
        line = [stu["username"], stu["name"], stu["grade"], stu["class_name"],
                stu["done"], stu["total"], "是" if stu["finished"] else "否",
                opened, active_min]
        for it in export_items:
            iid = int(it["id"])
            if it.get("resource_type") == "activity":
                line.append("—")
            else:
                cell = dm.get(iid, {})
                pct = cell.get("pct")
                if pct is not None:
                    line.append(f"{pct:g}/100")
                else:
                    line.append("已完成" if cell.get("done") else "未完成")
        w.writerow(line)

    content = "﻿" + buf.getvalue()
    return Response(
        content=content,
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="progress_{list_id}.csv"'},
    )


@router.post("/{list_id}/remind", summary="一键提醒未完成学生")
async def remind_unfinished(list_id: str, request: Request, body: RemindBody | None = None):
    user = get_current_user(request)
    row = _load_list(list_id)
    if not row:
        raise HTTPException(status_code=404, detail="清单不存在")
    _assert_owner(row, user)
    is_running = row["status"] == "active" and str(row.get("live_status") or "") == "running"
    is_makeup = row["status"] == "closed" and _student_can_act(row)
    if not (is_running or is_makeup):
        raise HTTPException(status_code=400, detail="仅授课中或补学窗口内的清单可提醒")
    items = _item_rows(list_id)
    req_total = sum(1 for it in items if int(it.get("required") or 0) == 1
                    and it.get("resource_type") != "activity")
    roster = get_students_by_scope(
        row["creator_username"], target_scope=row["target_scope"],
        target_grade=row["target_grade"], target_class=row["target_class"],
        target_users=row["target_users"]) or []
    missing: list[str] = []
    unames = [str(s.get("username") or "") for s in roster if s.get("username")]
    dm_all = _done_map_batch(row, items, unames)
    for stu in roster:
        uname = str(stu.get("username") or "")
        if not uname:
            continue
        dm = dm_all.get(uname, {})
        dcount = sum(1 for it in items
                     if int(it.get("required") or 0) == 1
                     and it.get("resource_type") != "activity"
                     and dm.get(int(it["id"]), {}).get("done"))
        if not req_total or dcount < req_total:
            missing.append(uname)
    if body and body.usernames:
        wanted = set(str(x) for x in body.usernames)
        missing = [u for u in missing if u in wanted]
    if missing:
        try:
            from backend.api.notification_router import notify_users
            if is_makeup:
                until = _makeup_until(row)
                notify_users(missing, "lesson", f"补学提醒：{row['title']}",
                             (f"本节课还有未完成条目，请在 {until[:16]} 前完成补学。"
                              if until else "本节课还有未完成条目，请尽快完成补学。"),
                             related_link=f"/lesson-list?open={list_id}",
                             source_type="lesson", source_id=list_id, merge_unread=True)
            else:
                notify_users(missing, "lesson", f"请完成课堂清单：{row['title']}",
                             "还有未完成的条目，完成后进度会自动更新。",
                             related_link=f"/lesson-list?open={list_id}",
                             source_type="lesson", source_id=list_id, merge_unread=True)
        except Exception as e:
            logger.warning(f"[lesson-list] 催办通知失败: {e}")
    return {"ok": True, "notified": len(missing)}


@router.get("/{list_id}/audit", summary="清单操作记录（编辑审计）")
async def list_audit(list_id: str, request: Request):
    user = get_current_user(request)
    row = _load_list(list_id)
    if not row:
        raise HTTPException(status_code=404, detail="清单不存在")
    _assert_owner(row, user)
    rows = execute_query_dict(
        "SELECT actor, actor_name, action, detail, created_at FROM lesson_list_audit "
        "WHERE list_id=? ORDER BY id DESC LIMIT 100", (list_id,))
    return {"list_id": list_id, "audit": rows}


class TemplateBody(BaseModel):
    stages: list[StageIn] = []


@router.get("/templates", summary="学科环节模板（后台维护）")
async def list_templates(request: Request):
    user = get_current_user(request)
    rows = execute_query_dict(
        "SELECT owner_username, subject, stages_json, updated_at FROM lesson_stage_templates "
        "WHERE owner_username='' OR owner_username=? ORDER BY subject",
        (user["username"],))
    merged: dict[str, dict[str, Any]] = {}
    for r in rows:
        try:
            stages = json.loads(r.get("stages_json") or "[]")
        except (ValueError, TypeError):
            stages = []
        personal = bool(r.get("owner_username"))
        item = {"subject": r["subject"], "stages": stages,
                "updated_at": r.get("updated_at") or "", "personal": personal}
        # 个人模板覆盖同科全局模板
        if r["subject"] not in merged or personal:
            merged[r["subject"]] = item
    return {"templates": list(merged.values())}


@router.put("/templates/{subject}", summary="保存学科模板（个人 / 全局）")
async def save_template(subject: str, body: TemplateBody, request: Request, scope: str = "personal"):
    user = get_current_user(request)
    if scope == "global" and not _is_admin(user):
        raise HTTPException(status_code=403, detail="仅管理员可维护全局模板")
    owner = "" if scope == "global" else str(user["username"])
    subj = str(subject or "").strip()[:30]
    if not subj:
        raise HTTPException(status_code=400, detail="学科不能为空")
    stages = body.stages[:10]
    if not stages:
        raise HTTPException(status_code=400, detail="至少一个环节")
    clean = []
    for s in stages:
        nm = str(s.name or "").strip()[:30]
        if not nm:
            raise HTTPException(status_code=400, detail="环节名称不能为空")
        tp = s.type if s.type in STAGE_TYPES else "custom"
        clean.append({"type": tp, "name": nm, "minutes": max(0, min(180, int(s.minutes or 0)))})
    now = _now()
    execute_insert_update(
        """INSERT INTO lesson_stage_templates (owner_username, subject, stages_json, updated_by, updated_at)
           VALUES (?,?,?,?,?)
           ON CONFLICT(owner_username, subject) DO UPDATE SET
             stages_json=excluded.stages_json, updated_by=excluded.updated_by, updated_at=excluded.updated_at""",
        (owner, subj, json.dumps(clean, ensure_ascii=False), user["username"], now))
    return {"ok": True, "subject": subj, "stages": clean, "scope": scope}


@router.delete("/templates/{subject}", summary="删除模板（个人 / 全局）")
async def reset_template(subject: str, request: Request, scope: str = "personal"):
    user = get_current_user(request)
    if scope == "global" and not _is_admin(user):
        raise HTTPException(status_code=403, detail="仅管理员可维护全局模板")
    owner = "" if scope == "global" else str(user["username"])
    execute_insert_update(
        "DELETE FROM lesson_stage_templates WHERE owner_username=? AND subject=?",
        (owner, str(subject or "").strip()))
    return {"ok": True}


@router.get("/types", summary="可用资源类型目录（选择器页签）")
async def list_types(request: Request):
    user = get_current_user(request)
    if not _can_manage(user):
        raise HTTPException(status_code=403, detail="仅教师和管理员可用")
    labels = {
        "html": "课件", "download": "文件", "task": "作业", "practice": "练习",
        "interaction_quiz": "课堂测", "exam": "考试", "discussion": "讨论",
        "lesson_cast": "AI讲演", "quick_quiz": "抢答", "poll": "投票",
        "whiteboard": "白板", "code": "代码练习", "news": "热点文章", "canvas": "画布分享",
    }
    group_labels = {"courseware": "课件", "practice": "练习", "assessment": "考核",
                    "interaction": "互动", "extend": "拓展"}
    return {
        "groups": [{"key": g, "label": group_labels.get(g, g)} for g in rr.GROUP_ORDER],
        "types": [{"key": s.key, "label": labels.get(s.key, s.key), "group": s.group}
                  for s in sorted((x for x in rr.SPECS if x.on_shelf and x.bindable), key=lambda x: x.order)],
        # 外链/便签是「清单自有内容」，不是可选资源：选择器里点击即打开新建弹窗；
        # 现场活动占位已按 2026-12-03 晚方案移除——抢答/投票/讨论/白板/课堂测走互动资源。
        "local": [{"key": "link", "label": "外链", "group": "extend"},
                  {"key": "note", "label": "便签", "group": "extend"}],
    }


@router.get("/pick", summary="资源检索（教师可调用的一切资源）")
async def pick_resources(request: Request, type: str = "", group: str = "", subkind: str = "",
                         kw: str = Query("", max_length=50), days: int = Query(0, ge=0, le=3650),
                         scope: str = "", sort: str = "recent",
                         page: int = Query(1, ge=1), page_size: int = Query(10, ge=5, le=50)):
    """统一资源检索：按 registry 各表查教师可用资源（课件/文件含共享给全体教师的）。

    2026-12-03 修复：html/download 共用 shared_resources，必须带 resource_type 约束，
    否则「课件」和「文件」会互相混入（用户实测发现）。
    返回分页信息与细分小类；html 用 sub_kind_of 判小类，download 按扩展名判。
    """
    user = get_current_user(request)
    if not _can_manage(user):
        raise HTTPException(status_code=403, detail="仅教师和管理员可检索")
    out: list[dict[str, Any]] = []
    specs = [s for s in rr.SPECS if s.on_shelf and s.bindable
             and (not type or s.key == type) and (not group or s.group == group)]
    for spec in specs:
        try:
            q = rr.query_fn(spec)
            where = "1=1"
            params: list[Any] = []
            if spec.key in ("html", "download"):
                if scope == "me":
                    where += " AND resource_type=? AND owner_username=?"
                    params.extend([spec.key, user["username"]])
                elif scope == "shared":
                    where += " AND resource_type=? AND IFNULL(share_scope,'') IN ('all','staff')"
                    params.append(spec.key)
                else:
                    where += " AND resource_type=? AND (owner_username=? OR IFNULL(share_scope,'') IN ('all','staff'))"
                    params.extend([spec.key, user["username"]])
            elif spec.owner_col:
                where += f" AND {spec.owner_col}=?"
                params.append(user["username"])
            if kw:
                where += f" AND {spec.name_col} LIKE ?"
                params.append(f"%{kw}%")
            if days > 0:
                cutoff = (datetime.now() - timedelta(days=days)).strftime("%Y-%m-%d")
                where += f" AND {spec.created_col} >= ?"
                params.append(cutoff)
            st_sql, st_params = rr.status_filter(spec)
            where += st_sql
            params.extend(st_params)
            order = f"{spec.name_col} ASC" if sort == "name" else f"{spec.created_col} DESC"
            cols = f"{spec.id_col} AS id, {spec.name_col} AS name"
            if spec.key in ("html", "download"):
                cols += ", owner_username, share_scope"
            rows = q(
                f"SELECT {cols} FROM {spec.table} "
                f"WHERE {where} ORDER BY {order} LIMIT 200",
                tuple(params))
            for r in rows:
                nm = rr.display_name(spec, r.get("name"))
                if not nm:
                    continue
                sub = ""
                if spec.key == "html":
                    sub = rr.sub_kind_of(nm)
                elif spec.key == "download":
                    sub = _file_kind(nm)
                if subkind and sub != subkind:
                    continue
                out.append({"resource_type": spec.key, "resource_id": str(r.get("id")),
                            "title": nm, "url": rr.open_url(spec, r.get("id")),
                            "subkind": sub,
                            "owner_username": str(r.get("owner_username") or ""),
                            "share_scope": str(r.get("share_scope") or "")})
        except Exception as e:
            logger.warning(f"[lesson-list] 检索 {spec.key} 失败: {e}")
    # 去重：同一文件可能被多人各共享一份（shared_resources 两行同名），
    # 选择器按「类型+标题」保留一条，避免重复展示（2026-12-03 用户实测反馈）。
    def _pref(it: dict[str, Any]) -> int:
        if str(it.get("owner_username") or "") == user["username"]:
            return 0
        sc = str(it.get("share_scope") or "")
        return 1 if sc == "all" else 2 if sc == "staff" else 3

    best: dict[tuple[str, str], tuple[int, dict[str, Any]]] = {}
    for it in out:
        key = (str(it.get("resource_type") or ""), str(it.get("title") or ""))
        sc = _pref(it)
        if key not in best or sc < best[key][0]:
            best[key] = (sc, it)
    uniq = [v[1] for v in best.values()]

    # 共享来源名称：一次性解析（“来自 X 的共享”展示用）
    names: dict[str, str] = {}
    owners = {str(x.get("owner_username") or "") for x in uniq if x.get("owner_username")}
    if owners:
        ph = ",".join("?" for _ in owners)
        for r in execute_query(f"SELECT username, name FROM users WHERE username IN ({ph})",
                               tuple(owners)):
            names[str(r[0])] = str(r[1] or r[0])
    for x in uniq:
        ou = str(x.get("owner_username") or "")
        if ou:
            x["owner_name"] = names.get(ou, ou)

    total = len(uniq)
    start_i = (page - 1) * page_size
    return {"items": uniq[start_i:start_i + page_size], "total": total,
            "page": page, "page_size": page_size}


def _file_kind(name: str) -> str:
    """下载文件按扩展名分小类（与资源中心 kind.* 文案同口径的粗分）"""
    n = str(name or "").lower()
    table = (
        ("img", (".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp", ".svg", ".ico")),
        ("video", (".mp4", ".webm", ".mov", ".avi", ".mkv", ".flv")),
        ("audio", (".mp3", ".wav", ".m4a", ".flac", ".ogg", ".aac")),
        ("pdf", (".pdf",)),
        ("word", (".doc", ".docx")),
        ("excel", (".xls", ".xlsx", ".csv")),
        ("ppt", (".ppt", ".pptx")),
        ("zip", (".zip", ".rar", ".7z", ".tar", ".gz")),
        ("text", (".txt", ".md", ".py", ".js", ".ts", ".html", ".css", ".json", ".xml")),
    )
    for kind, exts in table:
        if n.endswith(exts):
            return kind
    return "other"


@router.get("/kp-candidates", summary="知识点已绑资源（导入用）")
async def kp_candidates(request: Request, kp_id: int | None = None, kp_name: str = Query("", max_length=80)):
    user = get_current_user(request)
    if not _can_manage(user):
        raise HTTPException(status_code=403, detail="仅教师和管理员可用")
    if not kp_id and kp_name:
        row = execute_query("SELECT id FROM knowledge_points WHERE name=? AND status='active' ORDER BY id LIMIT 1", (kp_name,))
        kp_id = int(row[0][0]) if row else None
    if not kp_id:
        raise HTTPException(status_code=404, detail="知识点不存在")
    bindings = execute_query_dict(
        "SELECT resource_type, resource_id FROM curriculum_bindings "
        "WHERE knowledge_point_id=? ORDER BY sort_order, id", (kp_id,))
    from backend.api.curriculum_router import _get_resource_info
    items = []
    for b in bindings:
        rt = str(b.get("resource_type") or "")
        if rt not in rr.BINDABLE_KEYS:
            continue
        info = _get_resource_info(rt, b.get("resource_id"))
        name = str(info.get("name") or "")
        if not name or name.startswith(f"[{rt}:"):
            continue
        sub = rr.sub_kind_of(name) if rt == "html" else (_file_kind(name) if rt == "download" else "")
        items.append({"resource_type": rt, "resource_id": str(b.get("resource_id")),
                      "title": name, "url": info.get("url") or "", "subkind": sub})
    return {"items": items}


# ── AI 辅助：资源推荐 / 流程草拟 ──

class AiDraftBody(BaseModel):
    idea: str = ""
    subject: str = ""
    grade: str = ""
    klass: str = ""
    minutes: int = 40


def _strip_fence(text: str) -> str:
    cleaned = (text or "").strip()
    if cleaned.startswith("```"):
        cleaned = cleaned.split("\n", 1)[-1]
        if "```" in cleaned:
            cleaned = cleaned.rsplit("```", 1)[0]
    return cleaned.strip()


@router.get("/recommend", summary="资源推荐（关键词/学科召回）")
async def recommend_resources(request: Request, subject: str = "", kp: str = "",
                              q: str = Query("", max_length=60), limit: int = Query(24, ge=1, le=60)):
    """跨类型召回教师可用资源：作业/练习等本人创建；课件/文件含共享给全体教师的。

    AI 辅助用它把「建议条目」落到真实资源上；教师手动检索也用它。
    """
    user = get_current_user(request)
    if not _can_manage(user):
        raise HTTPException(status_code=403, detail="仅教师和管理员可用")
    kw = (q or kp or "").strip()
    out: list[dict[str, Any]] = []
    for spec in [s for s in rr.SPECS if s.on_shelf and s.bindable]:
        try:
            qfn = rr.query_fn(spec)
            where = ["1=1"]
            params: list[Any] = []
            if spec.key in ("html", "download"):
                where.append("resource_type=? AND (owner_username=? OR IFNULL(share_scope,'') IN ('all','staff'))")
                params.extend([spec.key, user["username"]])
            elif spec.owner_col:
                where.append(f"{spec.owner_col}=?")
                params.append(user["username"])
            if kw:
                where.append(f"{spec.name_col} LIKE ?")
                params.append(f"%{kw}%")
            if subject and spec.subject_col:
                where.append(f"{spec.subject_col}=?")
                params.append(subject)
            st_sql, st_params = rr.status_filter(spec)
            if st_sql:
                where.append(st_sql[5:] if st_sql.startswith(" AND ") else st_sql)
                params.extend(st_params)
            rows = qfn(
                f"SELECT {spec.id_col} AS id, {spec.name_col} AS name FROM {spec.table} "
                f"WHERE {' AND '.join(where)} ORDER BY {spec.created_col} DESC LIMIT 8",
                tuple(params))
            for r in rows:
                nm = rr.display_name(spec, r.get("name"))
                if nm:
                    out.append({"resource_type": spec.key, "resource_id": str(r.get("id")),
                                "title": nm, "url": rr.open_url(spec, r.get("id"))})
        except Exception as e:
            logger.warning(f"[lesson-list] 推荐 {spec.key} 失败: {e}")
    seen: set[tuple[str, str]] = set()
    uniq: list[dict[str, Any]] = []
    for it in out:
        key = (str(it.get("resource_type") or ""), str(it.get("title") or ""))
        if key in seen:
            continue
        seen.add(key)
        uniq.append(it)
    return {"items": uniq[:limit], "keyword": kw}



class AiRuleBody(BaseModel):
    resource_type: str
    resource_id: str = ""
    title: str = ""
    minutes: int = 0
    subject: str = ""


def _html_reading_stats(file_path: str) -> dict[str, Any]:
    """粗略提取 HTML 正文，返回字数/阅读时长/媒体数；文件不存在返回空统计。"""
    out = {"chars": 0, "minutes": 0, "media": 0, "images": [], "text": ""}
    try:
        from backend.config import STORAGE_DIR
        from backend.utils import path_within
        p = (STORAGE_DIR / str(file_path or "").replace("\\", "/")).resolve()
        if not path_within(str(STORAGE_DIR), str(p)) or not p.exists():
            return out
        raw = p.read_text(encoding="utf-8", errors="replace")
    except Exception:
        return out
    try:
        media = len(re.findall(r"<(?:video|audio)\b", raw, flags=re.I))
        imgs = []
        for src in re.findall(r"""<img[^>]+src=["']([^"']+)["']""", raw, flags=re.I):
            src = str(src or "").strip()
            if not src or src.startswith("data:image/svg"):
                continue
            if src.startswith(("http://", "https://", "/api/")):
                if src not in imgs:
                    imgs.append(src)
            if len(imgs) >= 8:
                break
        text = re.sub(r"(?is)<(script|style|noscript)[^>]*>.*?</\1>", " ", raw)
        text = re.sub(r"(?is)<[^>]+>", " ", text)
        text = html_lib.unescape(text)
        text = re.sub(r"\s+", " ", text).strip()
        cn = len(re.findall(r"[\u4e00-\u9fff]", text))
        en = len(re.findall(r"[A-Za-z][A-Za-z0-9_-]*", text))
        minutes = max(1, round(cn / 350.0 + en / 200.0)) if (cn or en) else 0
        return {"chars": cn + en, "minutes": int(minutes), "media": media,
                "images": imgs, "text": text[:6000]}
    except Exception:
        return out


def _fallback_rule_for_html(stats: dict[str, Any], item_minutes: int) -> tuple[int, dict[str, Any]]:
    minutes = int(item_minutes or stats.get("minutes") or 1)
    minutes = max(1, min(180, minutes))
    sec = max(60, int(minutes * 60 * 0.6))
    if stats.get("media"):
        sec = max(sec, 60)
    return minutes, {"v": 1, "mode": "read", "min_seconds": sec,
                     "min_scroll_pct": 80, "respect_minutes": True, "media_pct": 80}


@router.post("/ai-completion-rule", summary="按资源内容推荐完成标准")
async def ai_completion_rule(body: AiRuleBody, request: Request):
    user = get_current_user(request)
    if not _can_manage(user):
        raise HTTPException(status_code=403, detail="仅教师和管理员可用")
    rt = str(body.resource_type or "")
    if rt not in ALLOWED_TYPES:
        raise HTTPException(status_code=400, detail="资源类型无效")
    if rt in ("link", "note", "download"):
        return {"resource_type": rt, "mode": "confirm", "ai_used": False,
                "minutes": int(body.minutes or 0),
                "rule": {**_default_done_rule(rt), "mode": "confirm"},
                "reason": "外链/文件无法被系统直接验证，建议打开后由学生确认完成。" if rt != "note"
                          else "便签建议阅读后由学生确认完成。"}
    if rt != "html":
        return {"resource_type": rt, "mode": "auto", "ai_used": False,
                "minutes": int(body.minutes or 0), "rule": _default_done_rule(rt),
                "reason": "该类型有客观业务记录，系统自动判定即可。"}

    file_path = ""
    try:
        rid = int(body.resource_id or 0)
        rows = execute_query(
            "SELECT file_path FROM shared_resources WHERE id=? AND resource_type='html'", (rid,))
        if rows:
            file_path = str(rows[0][0] or "")
    except Exception:
        file_path = ""
    stats = _html_reading_stats(file_path) if file_path else {"chars": 0, "minutes": 0, "media": 0, "images": [], "text": ""}
    minutes, rule = _fallback_rule_for_html(stats, int(body.minutes or 0))
    reason = f"正文约 {stats.get('chars', 0):,} 字，预计 {minutes} 分钟"
    if stats.get("media"):
        reason += f"；检测到 {stats['media']} 个音视频"
    reason += "。建议至少有效阅读 60% 时长，并读到页面 80% 深度。"
    ai_used = False
    if stats.get("text"):
        try:
            from backend.api.chat_router import get_api_keys
            api_key, _ = get_api_keys(user["username"])
        except Exception:
            api_key = ""
        if api_key:
            prompt = (
                "你是教学设计助手。根据下面这份网页课件正文，估计学生完整学习所需分钟数，"
                "并给出完成标准建议。只输出严格 JSON，不要代码围栏：\n"
                '{"minutes":5,"min_seconds":180,"min_scroll_pct":80,"reason":"不超过60字"}\n'
                f"学科：{body.subject or ''}；标题：{body.title or ''}；教师已填预计用时：{body.minutes or 0} 分钟。\n"
                f"正文节选：\n{stats.get('text', '')[:6000]}"
            )
            try:
                from backend.api.ai_service import call_ai_async
                from backend.ai_budget import budget
                ai_text = await call_ai_async(prompt, api_key, json_mode=True, use_kb=False,
                                              max_tokens=budget("lesson_note"))
                from backend import ai_json
                d = ai_json.try_parse(_strip_fence(ai_text))
                if isinstance(d, dict):
                    base_min = max(1, int(stats.get("minutes") or minutes or 1))
                    lo = max(1, int(base_min * 0.75))
                    hi = max(lo, min(20, int(base_min * 2.5 + int(stats.get("media") or 0) * 2)))
                    m0 = int(float(d.get("minutes") or base_min))
                    m = max(lo, min(hi, m0))
                    sec0 = float(d.get("min_seconds") or rule["min_seconds"])
                    # 有效时长不超过估算时长的 60%，防止模型把 2 分钟的短文建议成 12 分钟
                    sec = max(30, min(int(m * 60 * 0.6), int(sec0)))
                    scroll = max(0, min(100, int(float(d.get("min_scroll_pct") or 80))))
                    rule = {**rule, "min_seconds": sec, "min_scroll_pct": scroll}
                    minutes = m
                    reason = str(d.get("reason") or reason)[:120]
                    if m != m0:
                        reason += f"（按正文规模收敛为 {m} 分钟）"
                    ai_used = True
            except Exception as e:
                logger.debug(f"[lesson-list] AI 完成标准建议失败，回退规则: {e}")
    return {"resource_type": "html", "mode": "read", "ai_used": ai_used,
            "minutes": minutes, "rule": rule, "reason": reason,
            "stats": {"chars": int(stats.get("chars") or 0), "media": int(stats.get("media") or 0)}}



class CheckpointBody(BaseModel):
    count: int = 2


class CheckpointSubmitBody(BaseModel):
    answers: list[int] = []


def _norm_check_questions(raw: Any) -> list[dict[str, Any]]:
    """把 AI 返回的题目数组收敛成 q/options/answer/explain 四项。"""
    data = raw
    if isinstance(raw, str):
        try:
            data = json.loads(raw)
        except (ValueError, TypeError):
            data = []
    if isinstance(data, dict):
        data = data.get("questions") or data.get("items") or []
    if not isinstance(data, list):
        return []
    out: list[dict[str, Any]] = []
    for q in data:
        if not isinstance(q, dict):
            continue
        stem = str(q.get("q") or q.get("question") or "").strip()
        opts = q.get("options") or []
        if not stem or not isinstance(opts, list) or len(opts) < 2:
            continue
        opts = [str(x).strip() for x in opts if str(x).strip()][:4]
        if len(opts) < 2:
            continue
        try:
            ans = int(q.get("answer"))
        except (TypeError, ValueError):
            continue
        if not (0 <= ans < len(opts)):
            continue
        img = q.get("image") or q.get("image_url") or ""
        if not img and isinstance(q.get("images"), list) and q.get("images"):
            img = q.get("images")[0]
        out.append({"q": stem[:300], "options": opts,
                    "answer": ans, "explain": str(q.get("explain") or q.get("explanation") or "")[:300],
                    "image": str(img or "")[:500]})
        if len(out) >= 3:
            break
    return out


@router.post("/item/{item_id}/ai-checkpoint", summary="AI 生成条目检测题（教师）")
async def ai_generate_checkpoint(item_id: int, body: CheckpointBody, request: Request):
    user = get_current_user(request)
    if not _can_manage(user):
        raise HTTPException(status_code=403, detail="仅教师和管理员可用")
    rows = execute_query_dict("SELECT * FROM lesson_list_items WHERE id=?", (item_id,))
    if not rows:
        raise HTTPException(status_code=404, detail="条目不存在")
    item = rows[0]
    row = _load_list(str(item["list_id"]))
    if not row:
        raise HTTPException(status_code=404, detail="清单不存在")
    _assert_owner(row, user)
    if str(item.get("resource_type") or "") != "html":
        raise HTTPException(status_code=400, detail="只有 HTML 课件支持生成检测题")
    file_path = ""
    try:
        rid = int(item.get("resource_id") or 0)
        rr0 = execute_query(
            "SELECT file_path FROM shared_resources WHERE id=? AND resource_type='html'", (rid,))
        if rr0:
            file_path = str(rr0[0][0] or "")
    except Exception:
        file_path = ""
    stats = _html_reading_stats(file_path)
    if not stats.get("text"):
        raise HTTPException(status_code=400, detail="读不到课件正文，无法生成检测题")
    try:
        from backend.api.chat_router import get_api_keys
        api_key, _ = get_api_keys(user["username"])
    except Exception:
        api_key = ""
    if not api_key:
        raise HTTPException(status_code=400, detail="API Key 未配置，无法生成检测题")
    n = max(1, min(3, int(body.count or 2)))
    prompt = (
        f"你是学科命题助手。根据下面的网页课件正文，出 {n} 道单选题，考查核心理解与实际应用。"
        "题干必须能在正文中找到依据，四个选项，只有一个正确答案。"
        "数学/化学公式用 $...$（如 $x^2$、$H_2O$）。"
        "如果题目需要配图，可从下面的图片URL里选择一个，用 Markdown ![说明](url) 放进题干；不要编造图片。"
        "只输出严格 JSON 数组，不要代码围栏：\n"
        '[{"q":"题干","options":["A","B","C","D"],"answer":0,"explain":"一句解析","image":""}]\n'
        f"标题：{item.get('title') or ''}\n图片URL：{stats.get('images') or []}\n正文：\n{stats['text'][:6000]}"
    )
    try:
        from backend.api.ai_service import call_ai_async
        from backend.ai_budget import budget
        ai_text = await call_ai_async(prompt, api_key, json_mode=True, use_kb=False,
                                      max_tokens=budget("question_per_item", units=n))
    except Exception as e:
        logger.error(f"[lesson-list] AI 检测题生成失败 item={item_id}: {e}")
        raise HTTPException(status_code=502, detail=f"AI 生成失败: {e}")
    from backend import ai_json
    questions = _norm_check_questions(ai_json.try_parse(_strip_fence(ai_text)))
    if not questions:
        raise HTTPException(status_code=502, detail="AI 返回的题目格式不正确，请重试")
    now = _now()
    execute_insert_update(
        """INSERT INTO lesson_item_checks (item_id, questions_json, pass_score, created_by, created_at)
           VALUES (?,?,?,?,?)
           ON CONFLICT(item_id) DO UPDATE SET questions_json=excluded.questions_json,
             pass_score=excluded.pass_score, created_by=excluded.created_by, created_at=excluded.created_at""",
        (item_id, json.dumps(questions, ensure_ascii=False), 80, str(user["username"]), now))
    # 重新生成题目后，未完成学生的旧检测结果重置；已完成状态不回退
    execute_insert_update(
        "UPDATE lesson_item_progress SET check_score=NULL, check_passed=0 "
        "WHERE item_id=? AND IFNULL(state,'')<>'done'", (item_id,))
    _invalidate_progress(str(item["list_id"]))
    return {"ok": True, "item_id": item_id, "count": len(questions),
            "questions": [{"q": x["q"], "options": x["options"], "image": x.get("image") or ""} for x in questions]}


@router.get("/item/{item_id}/checkpoint", summary="读取检测题（学生）")
async def student_checkpoint(item_id: int, request: Request):
    user = get_current_user(request)
    item, row, username = _student_item_and_row(item_id, user)
    rule = _done_rule_of(item)
    if not rule.get("require_checkpoint"):
        return {"required": False, "questions": [], "passed": False}
    rows = execute_query_dict("SELECT * FROM lesson_item_checks WHERE item_id=?", (item_id,))
    if not rows:
        return {"required": True, "questions": [], "passed": False, "error": "检测题尚未生成"}
    try:
        questions = _norm_check_questions(rows[0].get("questions_json"))
    except Exception:
        questions = []
    pr = execute_query_dict(
        "SELECT check_score, check_passed FROM lesson_item_progress WHERE item_id=? AND student_username=?",
        (item_id, username))
    return {"required": True, "pass_score": int(rows[0].get("pass_score") or 80),
            "gate": str(rule.get("checkpoint_gate") or "attempt"),
            "questions": [{"q": x["q"], "options": x["options"], "image": x.get("image") or ""} for x in questions],
            "score": (pr[0].get("check_score") if pr else None),
            "rating": _check_rating(pr[0].get("check_score") if pr else None),
            "passed": bool(int(pr[0].get("check_passed") or 0)) if pr else False}


@router.post("/item/{item_id}/checkpoint-submit", summary="提交检测题")
async def submit_checkpoint(item_id: int, body: CheckpointSubmitBody, request: Request):
    user = get_current_user(request)
    item, row, username = _student_item_and_row(item_id, user)
    rule = _done_rule_of(item)
    rows = execute_query_dict("SELECT * FROM lesson_item_checks WHERE item_id=?", (item_id,))
    if not rows:
        raise HTTPException(status_code=404, detail="检测题尚未生成")
    questions = _norm_check_questions(rows[0].get("questions_json"))
    if not questions:
        raise HTTPException(status_code=400, detail="检测题不可用")
    answers = [int(x) for x in (body.answers or [])]
    if len(answers) < len(questions):
        answers += [-1] * (len(questions) - len(answers))
    correct = 0
    results = []
    for i, q in enumerate(questions):
        ok = i < len(answers) and answers[i] == int(q["answer"])
        if ok:
            correct += 1
        results.append({"correct": ok, "answer": int(q["answer"]), "explain": q.get("explain") or ""})
    score = round(correct * 100 / len(questions))
    pass_score = int(rows[0].get("pass_score") or 80)
    passed = score >= pass_score
    now = _now()
    existing = execute_query_dict(
        "SELECT * FROM lesson_item_progress WHERE item_id=? AND student_username=?",
        (item_id, username))
    if existing:
        execute_insert_update(
            """UPDATE lesson_item_progress SET check_score=MAX(IFNULL(check_score,0), ?),
               check_passed=MAX(IFNULL(check_passed,0), ?), last_heartbeat_at=?
               WHERE item_id=? AND student_username=?""",
            (score, 1 if passed else 0, now, item_id, username))
    else:
        execute_insert_update(
            """INSERT INTO lesson_item_progress
               (item_id, student_username, list_id, state, check_score, check_passed,
                first_opened_at, last_heartbeat_at, evidence)
               VALUES (?,?,?,?,?,?,?,?, '{}')""",
            (item_id, username, str(item["list_id"]), "opened", score, 1 if passed else 0, now, now))
    pr = execute_query_dict(
        "SELECT * FROM lesson_item_progress WHERE item_id=? AND student_username=?",
        (item_id, username))
    pr0 = pr[0] if pr else {}
    completed = _engagement_done(pr0, item, rule)
    _invalidate_progress(str(item["list_id"]))
    if completed:
        execute_insert_update(
            "UPDATE lesson_item_progress SET state='done', completed_at=COALESCE(completed_at,?) "
            "WHERE item_id=? AND student_username=?", (now, item_id, username))
        _items = _item_rows(str(item["list_id"]))
        _award_lesson_if_done(row, _items, username, _done_map(row, _items, username))
        _invalidate_progress(str(item["list_id"]))
    return {"ok": True, "score": score, "passed": passed, "pass_score": pass_score,
            "gate": str(rule.get("checkpoint_gate") or "attempt"),
            "rating": _check_rating(score),
            "correct": correct, "total": len(questions), "completed": completed,
            "results": results}


class ReviewBody(BaseModel):
    subject: str = ""
    title: str = ""
    target_minutes: int = 40
    stages: list[StageIn] = []
    items: list[ItemIn] = []


@router.post("/review", summary="清单体检（时长/类型/完成标准）")
async def review_list(body: ReviewBody, request: Request):
    user = get_current_user(request)
    if not _can_manage(user):
        raise HTTPException(status_code=403, detail="仅教师和管理员可用")
    findings: list[dict[str, Any]] = []
    target = max(10, min(180, int(body.target_minutes or 40)))
    total = sum(max(0, int(s.minutes or 0)) for s in body.stages)
    items = list(body.items or [])
    req = [it for it in items if int(it.required or 0) == 1]
    types = [str(it.resource_type or "") for it in items]
    note_count = sum(1 for t in types if t == "note")
    has_practice = any(t in {"task", "practice", "exam", "interaction_quiz", "code", "quest"} for t in types)
    if not body.stages:
        findings.append({"level": "bad", "title": "没有环节", "detail": "清单至少需要 1 个教学环节。"})
    if not items:
        findings.append({"level": "bad", "title": "没有条目", "detail": "清单至少需要 1 个学生可执行条目。"})
    if total > target + 15:
        findings.append({"level": "bad", "title": f"预计 {total} 分钟，明显超过 {target} 分钟", "detail": "建议压缩环节或把部分内容改为选做。"})
    elif total > target:
        findings.append({"level": "warn", "title": f"预计 {total} 分钟，略超 {target} 分钟", "detail": "课堂容易拖堂，建议留 3-5 分钟弹性。"})
    if len(req) > 9:
        findings.append({"level": "warn", "title": f"必做 {len(req)} 项偏多", "detail": "建议把复习/拓展改为选做，保留 6-8 项核心任务。"})
    if items and note_count / len(items) >= 0.6:
        findings.append({"level": "warn", "title": f"便签占 {note_count}/{len(items)}", "detail": "便签通常靠学生自查，建议至少配一个客观资源（练习/课件/讨论）。"})
    if items and not has_practice:
        findings.append({"level": "warn", "title": "没有练习或考核", "detail": "建议加入 1 个练习/随堂测验/考试，便于检验学习效果。"})
    links = sum(1 for t in types if t == "link")
    if links:
        findings.append({"level": "info", "title": f"含 {links} 个外链", "detail": "外部页面无法被系统验证，已按「打开 + 学生确认」处理，建议配一句思考题。"})
    missing_instr = sum(1 for it in items if not str(it.instruction or "").strip())
    if missing_instr:
        findings.append({"level": "info", "title": f"{missing_instr} 个条目没写学习要求", "detail": "学生不知道做到什么程度算完成，建议补一句可执行要求。"})
    html_no_minutes = sum(1 for it in items if it.resource_type == "html" and int(it.minutes or 0) <= 0)
    if html_no_minutes:
        findings.append({"level": "info", "title": f"{html_no_minutes} 个 HTML 未填预计用时", "detail": "对 HTML 点条目设置里的「智能推荐」可自动估算阅读时长和完成标准。"})
    pending_cnt = sum(1 for it in items if str(it.resource_type or "") == "pending")
    if pending_cnt:
        findings.append({
            "level": "bad",
            "title": f"{pending_cnt} 个条目还是待选资源",
            "detail": "AI 草稿没匹配到资源。请逐条选择资源或删除，否则不能发布。",
            "item_ids": [int(_item_field(x, "id", 0) or 0) for x in items
                         if str(_item_field(x, "resource_type") or "") == "pending"],
        })
    missing_res = _missing_resource_items(items)
    if missing_res:
        findings.append({
            "level": "bad",
            "title": f"{len(missing_res)} 个资源已失效或不可用",
            "detail": f"发布/开课前必须处理：{_missing_names(missing_res)}。请替换资源或删除条目。",
            "item_ids": [int(_item_field(x, "id", 0) or 0) for x in missing_res],
        })
    need_check_no_q = 0
    for it in items:
        try:
            rr0 = _norm_done_rule(it.done_rule, it.resource_type) if it.done_rule else _default_done_rule(it.resource_type)
            if rr0.get("require_checkpoint") and int(getattr(it, "checkpoint_count", 0) or 0) <= 0:
                need_check_no_q += 1
        except Exception:
            pass
    if need_check_no_q:
        findings.append({"level": "warn", "title": f"{need_check_no_q} 个条目选了检测题但尚未生成", "detail": "未生成时学生按普通阅读完成，建议在条目设置里点「AI 生成 2 道」。"})
    seen: set[tuple[str, str]] = set()
    dup = 0
    for it in items:
        if not it.resource_id:
            continue
        key = (str(it.resource_type or ""), str(it.resource_id))
        if key in seen:
            dup += 1
        seen.add(key)
    if dup:
        findings.append({"level": "info", "title": f"{dup} 个资源重复出现", "detail": "同一资源可在不同环节重复使用，但请确认不是误加。"})
    penalty = sum({"bad": 25, "warn": 10, "info": 2}.get(str(f["level"]), 0) for f in findings)
    score = max(0, 100 - penalty)
    level = "bad" if score < 60 else ("warn" if score < 85 else "ok")
    if not findings:
        findings.append({"level": "ok", "title": "清单结构完整", "detail": "时长、类型和完成标准没有发现明显问题。"})
    return {"score": score, "level": level,
            "stats": {"total_minutes": total, "target_minutes": target,
                      "items": len(items), "required": len(req), "notes": note_count},
            "findings": findings}


@router.post("/ai-draft", summary="AI 生成课堂流程与条目建议")
async def ai_draft(body: AiDraftBody, request: Request):
    """教师给一句课题/想法 → 返回环节 + 条目建议（不落库，教师确认后再应用）。"""
    user = get_current_user(request)
    if not _can_manage(user):
        raise HTTPException(status_code=403, detail="仅教师和管理员可用")
    idea = str(body.idea or "").strip()[:300]
    if not idea:
        raise HTTPException(status_code=400, detail="请先填写课题或想法")
    try:
        from backend.api.chat_router import get_api_keys
        api_key, _ = get_api_keys(user["username"])
    except Exception:
        api_key = ""
    if not api_key:
        raise HTTPException(status_code=400, detail="API Key 未配置，请在系统配置中设置")
    audience = "、".join([x for x in (body.grade.strip(), body.klass.strip()) if x]) or "全班学生"
    minutes = max(15, min(90, int(body.minutes or 40)))
    prompt = (
        f"你是{body.subject or ''}教师的教学设计助手。授课对象：{audience}，一节课约 {minutes} 分钟。\n"
        f"课题/想法：{idea}\n"
        "请输出严格 JSON（不要任何多余文字、不要代码围栏）：\n"
        '{"title":"清单标题","note":"一句话开场语",'
        '"stages":[{"type":"intro|teach|practice|interact|discuss|summary|homework|custom","name":"环节名","minutes":5}],'
        '"items":[{"stage":0,"title":"条目标题","instruction":"一句要求（写到什么程度）","minutes":5,"required":true,"hint":"2-4个资源检索关键词"}]}\n'
        "要求：stages 4-6 个，覆盖导入-学习-练习-小结-作业；items 6-10 条，具体可执行；hint 用知识点关键词，便于检索已有资源。"
    )
    try:
        from backend.api.ai_service import call_ai_async
        from backend.ai_budget import budget
        ai_text = await call_ai_async(prompt, api_key, json_mode=True, use_kb=False,
                                      max_tokens=budget("lesson_plan"))
    except Exception as e:
        logger.error(f"[lesson-list] AI 草拟失败 by={user.get('username')}: {e}")
        raise HTTPException(status_code=502, detail=f"AI 生成失败: {e}")
    from backend import ai_json
    draft = ai_json.try_parse(_strip_fence(ai_text))
    if not isinstance(draft, dict):
        raise HTTPException(status_code=502, detail="AI 返回格式异常，请重试")

    stages: list[dict[str, Any]] = []
    for s in (draft.get("stages") or [])[:8]:
        if not isinstance(s, dict):
            continue
        st = str(s.get("type") or "custom")
        if st not in STAGE_TYPES:
            st = "custom"
        nm = str(s.get("name") or "").strip()[:30]
        if not nm:
            continue
        try:
            mi = int(s.get("minutes") or 0)
        except (TypeError, ValueError):
            mi = 0
        stages.append({"type": st, "name": nm, "minutes": max(0, min(180, mi))})
    if not stages:
        raise HTTPException(status_code=502, detail="AI 未生成有效环节，请换个说法再试")

    items: list[dict[str, Any]] = []
    for it in (draft.get("items") or [])[:12]:
        if not isinstance(it, dict):
            continue
        title = str(it.get("title") or "").strip()[:120]
        if not title:
            continue
        try:
            idx = int(it.get("stage") or 0)
        except (TypeError, ValueError):
            idx = 0
        try:
            mi = int(it.get("minutes") or 0)
        except (TypeError, ValueError):
            mi = 0
        items.append({
            "stage": max(0, min(len(stages) - 1, idx)),
            "title": title,
            "instruction": str(it.get("instruction") or "").strip()[:500],
            "minutes": max(0, min(180, mi)),
            "required": bool(it.get("required", True)),
            "hint": str(it.get("hint") or "").strip()[:40],
        })
    return {
        "title": str(draft.get("title") or "").strip()[:LIST_TITLE_MAX],
        "note": str(draft.get("note") or "").strip()[:LIST_NOTE_MAX],
        "stages": stages,
        "items": items,
    }


class AiInstructionReq(BaseModel):
    title: str = ""
    subject: str = ""
    resource_type: str = ""


@router.post("/ai-instruction", summary="AI 生成条目要求")
async def ai_instruction(body: AiInstructionReq, request: Request):
    user = get_current_user(request)
    if not _can_manage(user):
        raise HTTPException(status_code=403, detail="仅教师和管理员可用")
    title = str(body.title or "").strip()[:120]
    if not title:
        raise HTTPException(status_code=400, detail="先填写条目标题")
    try:
        from backend.api.chat_router import get_api_keys
        api_key, _ = get_api_keys(user["username"])
    except Exception:
        api_key = ""
    if not api_key:
        raise HTTPException(status_code=400, detail="API Key 未配置，请在系统配置中设置")
    prompt = (
        f"你是{body.subject or ''}教师。请为下面课堂清单条目写一句具体要求（面向学生，20-40 字，"
        f"具体可执行，只输出这一句，不要客套）：条目：{title}。"
        + (f"类型：{body.resource_type}。" if body.resource_type else "")
    )
    try:
        from backend.api.ai_service import call_ai_async
        from backend.ai_budget import budget
        ai_text = await call_ai_async(prompt, api_key, use_kb=False, max_tokens=budget("lesson_note"))
    except Exception as e:
        logger.error(f"[lesson-list] AI 要求生成失败 by={user.get('username')}: {e}")
        raise HTTPException(status_code=502, detail=f"AI 生成失败: {e}")
    text = (ai_text or "").strip().strip('"“”')[:200]
    if not text:
        raise HTTPException(status_code=502, detail="AI 未生成有效内容，请重试")
    return {"text": text}


class AiNoteBodyReq(BaseModel):
    idea: str = ""
    subject: str = ""
    hint: str = ""


@router.post("/ai-note-body", summary="AI 生成便签内容")
async def ai_note_body(body: AiNoteBodyReq, request: Request):
    user = get_current_user(request)
    if not _can_manage(user):
        raise HTTPException(status_code=403, detail="仅教师和管理员可用")
    idea = str(body.idea or "").strip()[:200]
    if not idea:
        raise HTTPException(status_code=400, detail="先填写便签标题或主题")
    try:
        from backend.api.chat_router import get_api_keys
        api_key, _ = get_api_keys(user["username"])
    except Exception:
        api_key = ""
    if not api_key:
        raise HTTPException(status_code=400, detail="API Key 未配置，请在系统配置中设置")
    hint = str(body.hint or "").strip()[:30]
    prompt = (
        f"你是{body.subject or ''}教师。请为课堂便签写内容（Markdown，3-6 条要点，每条一句、"
        f"面向学生、具体可执行，不要标题、不要客套）。主题：{idea}。"
        + (f"便签类型：{hint}。" if hint else "")
    )
    try:
        from backend.api.ai_service import call_ai_async
        from backend.ai_budget import budget
        ai_text = await call_ai_async(prompt, api_key, use_kb=False, max_tokens=budget("lesson_note"))
    except Exception as e:
        logger.error(f"[lesson-list] AI 便签生成失败 by={user.get('username')}: {e}")
        raise HTTPException(status_code=502, detail=f"AI 生成失败: {e}")
    text = (ai_text or "").strip()
    if not text:
        raise HTTPException(status_code=502, detail="AI 未生成有效内容，请重试")
    return {"text": text[:2000]}


class AiNoteBody(BaseModel):
    idea: str = ""
    subject: str = ""


@router.post("/ai-note", summary="AI 生成开场语")
async def ai_note(body: AiNoteBody, request: Request):
    user = get_current_user(request)
    if not _can_manage(user):
        raise HTTPException(status_code=403, detail="仅教师和管理员可用")
    idea = str(body.idea or "").strip()[:200]
    if not idea:
        raise HTTPException(status_code=400, detail="先填写标题或课题，AI 才好据此写开场语")
    try:
        from backend.api.chat_router import get_api_keys
        api_key, _ = get_api_keys(user["username"])
    except Exception:
        api_key = ""
    if not api_key:
        raise HTTPException(status_code=400, detail="API Key 未配置，请在系统配置中设置")
    prompt = (
        f"你是{body.subject or ''}教师。为这节课写一句课堂开场语：1-2 句、30-60 字、面向学生、"
        f"具体明确、点出本节课要解决什么问题，不要客套。课题：{idea}。只输出开场语本身。"
    )
    try:
        from backend.api.ai_service import call_ai_async
        from backend.ai_budget import budget
        ai_text = await call_ai_async(prompt, api_key, use_kb=False, max_tokens=budget("lesson_note"))
    except Exception as e:
        logger.error(f"[lesson-list] AI 开场语失败 by={user.get('username')}: {e}")
        raise HTTPException(status_code=502, detail=f"AI 生成失败: {e}")
    note = (ai_text or "").strip().strip('"“”').strip()[:200]
    if not note:
        raise HTTPException(status_code=502, detail="AI 未生成有效开场语，请重试")
    return {"note": note}


# ── 学生端 ──

def _student_ctx(username: str) -> tuple[str, str]:
    rows = execute_query("SELECT grade, class FROM users WHERE username=?", (username,))
    if not rows:
        return "", ""
    return str(rows[0][0] or "").strip(), str(rows[0][1] or "").strip()


def _visible_lists(username: str) -> list[dict[str, Any]]:
    s_grade, s_class = _student_ctx(username)
    rows = execute_query_dict(
        "SELECT * FROM lesson_lists WHERE status IN ('active','closed') "
        "ORDER BY published_at DESC, updated_at DESC LIMIT 200")
    out = []
    for r in rows:
        row = _row_to_list(r)
        if _visibility_ok(row, username, s_grade, s_class):
            out.append(row)
    return out


@router.get("/current/version", summary="学生可见清单的轻量版本号")
async def current_versions(request: Request):
    user = get_current_user(request)
    if int(user.get("role", 2)) != 2:
        return {"versions": {}}
    username = user["username"]
    s_grade, s_class = _student_ctx(username)
    rows = execute_query_dict(
        "SELECT * FROM lesson_lists WHERE status='active' AND live_status='running' LIMIT 200")
    out: dict[str, int] = {}
    for r in rows:
        row = _row_to_list(r)
        if _visibility_ok(row, username, s_grade, s_class):
            out[row["id"]] = int(row.get("version") or 0)
    return {"versions": out}


@router.get("/current", summary="课堂清单（多学科，含我的完成状态）")
async def current_lists(request: Request):
    user = get_current_user(request)
    if int(user.get("role", 2)) != 2:
        return {"lists": [], "server_time": _now()}
    username = user["username"]
    # 学生端只看到「教师已开始上课」的清单（live_started_at 非空）；
    # 仅发布未开课 -> 学生不可见（2026-12-03 用户要求）。
    # 学生端仅在「授课中」可见；未开课 / 已结束授课均不可见（结束后进历史供补学）。
    rows = [r for r in _visible_lists(username)
            if r["status"] == "active" and str(r.get("live_status") or "") == "running"]
    names = _teacher_names({str(r["creator_username"]) for r in rows})
    lists = []
    for row in rows[:20]:
        items = _item_rows(row["id"])
        stages = _stage_rows(row["id"])
        dm = _done_map(row, items, username)
        _award_lesson_if_done(row, items, username, dm)
        lists.append(_build_student_list(row, stages, items, dm, names))
    return {"lists": lists, "server_time": _now()}


@router.get("/history", summary="已结束清单（补学）")
async def history_lists(request: Request, limit: int = Query(20, ge=1, le=50)):
    user = get_current_user(request)
    if int(user.get("role", 2)) != 2:
        return {"lists": []}
    username = user["username"]
    rows = [r for r in _visible_lists(username)
            if (r["status"] == "closed"
                or (r["status"] == "active" and str(r.get("live_status") or "") == "ended"))
            and str(r.get("live_started_at") or "")][:limit]
    names = _teacher_names({str(r["creator_username"]) for r in rows})
    lists = []
    for row in rows:
        items = _item_rows(row["id"])
        stages = _stage_rows(row["id"])
        dm = _done_map(row, items, username)
        lists.append(_build_student_list(row, stages, items, dm, names))
    return {"lists": lists}


def _student_item_and_row(item_id: int, user: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any], str]:
    if int(user.get("role", 2)) != 2:
        raise HTTPException(status_code=403, detail="仅学生可操作")
    rows = execute_query_dict("SELECT * FROM lesson_list_items WHERE id=?", (item_id,))
    if not rows:
        raise HTTPException(status_code=404, detail="条目不存在")
    item = rows[0]
    try:
        ck = execute_query("SELECT COUNT(*) FROM lesson_item_checks WHERE item_id=?", (item_id,))
        item["checkpoint_count"] = int(ck[0][0] or 0) if ck else 0
    except Exception:
        item["checkpoint_count"] = 0
    row = _load_list(str(item["list_id"]))
    if not row:
        raise HTTPException(status_code=404, detail="清单不存在")
    username = str(user.get("username") or "")
    s_grade, s_class = _student_ctx(username)
    if not _visibility_ok(row, username, s_grade, s_class):
        raise HTTPException(status_code=403, detail="无权操作该清单")
    if not _student_can_act(row):
        raise HTTPException(status_code=403, detail="当前不在授课中或补学窗口内")
    return item, row, username


@router.post("/item/{item_id}/opened", summary="记录学生已打开（不等于完成）")
async def mark_item_opened(item_id: int, request: Request):
    user = get_current_user(request)
    item, row, username = _student_item_and_row(item_id, user)
    now = _now()
    execute_insert_update(
        """INSERT INTO lesson_item_progress
           (item_id, student_username, list_id, state, first_opened_at, last_heartbeat_at, evidence)
           VALUES (?,?,?, 'opened', ?, ?, '{}')
           ON CONFLICT(item_id, student_username) DO UPDATE SET
             state=CASE WHEN lesson_item_progress.state='done' THEN 'done' ELSE 'opened' END,
             last_heartbeat_at=excluded.last_heartbeat_at""",
        (item_id, username, str(item["list_id"]), now, now))
    return {"ok": True, "state": "opened"}


@router.post("/item/{item_id}/done", summary="自查/确认完成")
async def mark_item_done(item_id: int, body: DoneBody, request: Request):
    user = get_current_user(request)
    item, row, username = _student_item_and_row(item_id, user)
    rule = _done_rule_of(item)
    mode = str(rule.get("mode") or "auto")
    now = _now()
    if body.done:
        if mode in ("read", "media"):
            raise HTTPException(status_code=400, detail="该条目需完成学习后自动判定，不能手动打勾")
        execute_insert_update(
            """INSERT INTO lesson_list_done (item_id, student_username, done_at)
               VALUES (?,?,?)
               ON CONFLICT(item_id, student_username) DO UPDATE SET done_at=excluded.done_at""",
            (item_id, username, now))
        execute_insert_update(
            """INSERT INTO lesson_item_progress
               (item_id, student_username, list_id, state, completed_at, last_heartbeat_at, evidence)
               VALUES (?,?,?, 'done', ?, ?, '{}')
               ON CONFLICT(item_id, student_username) DO UPDATE SET
                 state='done', completed_at=excluded.completed_at,
                 last_heartbeat_at=excluded.last_heartbeat_at""",
            (item_id, username, str(item["list_id"]), now, now))
        _items = _item_rows(str(item["list_id"]))
        _award_lesson_if_done(row, _items, username, _done_map(row, _items, username))
    else:
        execute_insert_update(
            "DELETE FROM lesson_list_done WHERE item_id=? AND student_username=?",
            (item_id, username))
        execute_insert_update(
            """UPDATE lesson_item_progress
               SET state=CASE WHEN active_seconds>0 THEN 'learning' ELSE 'opened' END,
                   completed_at=NULL, last_heartbeat_at=?
               WHERE item_id=? AND student_username=?""",
            (now, item_id, username))
    _invalidate_progress(str(item["list_id"]))
    return {"ok": True, "done": bool(body.done)}


@router.post("/item/{item_id}/heartbeat", summary="HTML/文件学习心跳（有效时长+阅读深度）")
async def lesson_item_heartbeat(item_id: int, body: HeartbeatBody, request: Request):
    user = get_current_user(request)
    item, row, username = _student_item_and_row(item_id, user)
    rule = _done_rule_of(item)
    now_dt = datetime.now()
    now = now_dt.strftime("%Y-%m-%d %H:%M:%S")
    existing = execute_query_dict(
        "SELECT * FROM lesson_item_progress WHERE item_id=? AND student_username=?",
        (item_id, username))
    old = existing[0] if existing else {}
    # 服务端限速：一次心跳最多记“距上次心跳的真实时间 + 3 秒”，且单次不超过 60 秒
    elapsed = 0.0
    if old.get("last_heartbeat_at"):
        try:
            prev = datetime.strptime(str(old["last_heartbeat_at"])[:19], "%Y-%m-%d %H:%M:%S")
            elapsed = max(0.0, (now_dt - prev).total_seconds())
        except ValueError:
            elapsed = 0.0
    try:
        delta = max(0.0, float(body.active_seconds or 0))
    except (TypeError, ValueError):
        delta = 0.0
    if body.visible:
        delta = min(delta, min(60.0, elapsed + 3.0))
    else:
        delta = 0.0
    old_active = float(old.get("active_seconds") or 0)
    active = old_active + delta
    scroll = max(float(old.get("max_scroll_pct") or 0), max(0.0, min(100.0, float(body.scroll_pct or 0))))
    media = max(float(old.get("media_pct") or 0), max(0.0, min(100.0, float(body.media_pct or 0))))
    has_media = bool(int(old.get("has_media") or 0)) or bool(body.has_media)
    interactions = max(int(old.get("interactions") or 0), max(0, int(body.interactions or 0)))
    probe = {"state": str(old.get("state") or ""), "active_seconds": active,
             "max_scroll_pct": scroll, "media_pct": media, "has_media": 1 if has_media else 0}
    newly_done = _engagement_done(probe, item, rule)
    state = "done" if newly_done else ("learning" if (active > 0 or scroll > 0) else "opened")
    completed_at = str(old.get("completed_at") or "") or (now if newly_done else "")
    evidence = json.dumps({"rule": rule, "min_seconds": _min_seconds_of(item, rule),
                           "last_active": round(delta, 1), "has_media": has_media},
                          ensure_ascii=False)
    execute_insert_update(
        """INSERT INTO lesson_item_progress
           (item_id, student_username, list_id, state, active_seconds, max_scroll_pct,
            media_pct, has_media, interactions, first_opened_at, last_heartbeat_at,
            completed_at, evidence)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)
           ON CONFLICT(item_id, student_username) DO UPDATE SET
             state=excluded.state, active_seconds=excluded.active_seconds,
             max_scroll_pct=excluded.max_scroll_pct, media_pct=excluded.media_pct,
             has_media=excluded.has_media, interactions=excluded.interactions,
             last_heartbeat_at=excluded.last_heartbeat_at,
             completed_at=CASE WHEN IFNULL(lesson_item_progress.completed_at,'')=''
                               THEN excluded.completed_at ELSE lesson_item_progress.completed_at END,
             evidence=excluded.evidence""",
        (item_id, username, str(item["list_id"]), state, int(active), scroll, media,
         1 if has_media else 0, interactions, now, now, completed_at, evidence))
    was_done = str(old.get("state") or "") == "done" or bool(old.get("completed_at"))
    if newly_done and not was_done:
        _items = _item_rows(str(item["list_id"]))
        _award_lesson_if_done(row, _items, username, _done_map(row, _items, username))
        _invalidate_progress(str(item["list_id"]))
    pct = 100 if newly_done else _engagement_percent(probe, item, rule)
    need = _min_seconds_of(item, rule)
    return {"ok": True, "state": state, "percent": pct, "completed": newly_done or was_done,
            "remaining_seconds": int(max(0, need - active))}
