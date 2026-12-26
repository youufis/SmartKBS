# -*- coding: utf-8 -*-
"""课堂抽问（随机抽问）· 出题 → 抽人 → 判分

用途：课前热身、课中提问互动。老师选年级/班级，选知识点（下拉或手输），
系统从题库抽题（或按开关让 AI 生题），再用与「智能点名」同一套公平算法抽一名学生作答，
答对 +5 / 答错 +2 / 跳过 0，可无限循环。

设计口径（与 docs/class-question/00-方案建议.md 一致）
------------------------------------------------------
1. **底层共用、明细独立**：抽人算法与**权重状态**自 2026-10 起统一由 backend.pick_engine
   保管（点名/抽问/闯关共用同一份班级权重与同一份本轮覆盖标记），权限判定、学生名单、
   积分键仍复用 rollcall_router 与 score_utils。抽问的题目快照与判定明细仍写自己的
   class_drill_records；同时每次抽人在统一台账 pick_ledger 落一行，点名管理能一条时间线
   看完三个活动抽了谁 —— 明细不混、账能看到全。
2. **出题只有一条路**：题库优先 → 缺口交 AI → AI 题必须先入库（backend.question_fill）。
   与随堂测验/同步练习完全相同，不另写一套抽题逻辑。
3. **大屏课堂用**：学生不使用自己设备，本模块没有学生端接口。
4. **AI 开关双层**：系统级 CLASS_DRILL_AI_ENABLED（管理员）+ 页面级 allow_ai（老师当堂）。
   系统关掉时页面开关无效，只走题库。
"""
from __future__ import annotations

import json
import time
from datetime import datetime
from typing import Any

from fastapi import APIRouter, HTTPException, Request

from backend.api.dependencies import get_current_user
from backend.auth import ROLE_ADMIN
from backend.database import (
    execute_insert_update,
    execute_query,
    execute_query_dict,
    execute_query_one,
    get_connection,
)
from backend.logger import logger
from backend.score_utils import load_teacher_scores, save_teacher_scores, teacher_score_key

# 权限判定与年级班级归一复用点名（同一份实现，避免两套口径各改各的）
from backend.api.rollcall_router import (
    _get_rollcall_teacher,
    _is_teacher_allowed,
    _load_students,
    _normalize_grade_class,
)
# 抽人：算法 + 权重 + 本轮覆盖 + 台账都在这一处（点名/抽问/闯关共用）
from backend import pick_engine
from backend import classroom_live as clive

router = APIRouter()

#: 计分口径（与「智能点名」mark 的默认值一致）
POINTS_CORRECT = 5
POINTS_INCORRECT = 2
POINTS_SKIP = 0

#: 出题题型：课堂抽问只要选择题与判断题
QUESTION_TYPES = ("single", "true_false")

#: 权重口径（抽中 -3、答对 +1、上限 10、覆盖 60% 开新轮）只在 pick_engine 定义一次，
#: 三个活动共用同一份状态，就不该再有三个副本各调各的数。


def _now() -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S")


def _ai_enabled_by_admin() -> bool:
    try:
        from backend.api.config_router import get_config_value
        return bool(get_config_value("CLASS_DRILL_AI_ENABLED", True))
    except Exception:
        return True


def _decode(value: Any, default: Any) -> Any:
    """把库里存的 JSON 文本解出来，并容忍**双重编码**。

    历史坑：`_save_session` 曾经对已经是字符串的 weights 又 json.dumps 了一次，库里于是
    存成 "\\"{...}\\""（字符串里再套一层 JSON）。读回来 json.loads 得到的是 str 而不是 dict，
    调用方按 dict 用就静默丢掉了全部权重 —— 表现为"抽过的学生下一轮又被抽"。
    这里连续解到不再是字符串为止（最多两层），旧的脏数据也能自愈。
    """
    if value is None or value == "":
        return default
    parsed = value
    for _ in range(2):
        if not isinstance(parsed, str):
            break
        try:
            parsed = json.loads(parsed)
        except (json.JSONDecodeError, TypeError, ValueError):
            return default
    if not isinstance(parsed, type(default)):
        return default
    return parsed


def _encode(value: Any, default: Any) -> str:
    """存库前统一编码：先解开可能存在的双重编码，再 dumps 一次，保证库里只有一层。"""
    return json.dumps(_decode(value, default), ensure_ascii=False)


def _topics_of(session: dict) -> list[str]:
    """会话里的知识点列表（多选真源）。

    老会话只有 topic 串时交给 parse_kp_topics 兜底：它默认**整串当一个名称**
    （知识点名本身可以含顿号，全库 215 个里有 19 个），只有每一段都能在全库命中
    知识点名时才认定那是多个名称拼起来的串。
    """
    from backend.question_select import parse_kp_topics
    raw = _decode(session.get("topics"), [])
    items = [str(x).strip() for x in raw if str(x).strip()] if isinstance(raw, (list, tuple)) else []
    if items:
        return list(dict.fromkeys(items))
    return parse_kp_topics(session.get("topic") or "")[0]


def _topics_from_body(body: dict) -> tuple[list[str], str]:
    """接口参数 → (知识点列表, 展示串)。topics 数组是多选的正式口径。"""
    from backend.question_select import parse_kp_topics
    raw = body.get("topics") if body.get("topics") else body.get("topic")
    return parse_kp_topics(raw)


# ── 会话读写 ──


def _load_active_session(teacher: str, grade: str, cls: str) -> dict | None:
    return execute_query_one(
        "SELECT * FROM class_drill_sessions WHERE teacher_username=? AND grade=? AND class_name=? "
        "AND status='active' ORDER BY id DESC LIMIT 1",
        (teacher, grade, cls),
    )


def _create_session(teacher: str, grade: str, cls: str, subject: str, topic: str,
                    ai_enabled: bool, topics: list[str] | None = None) -> dict:
    now = _now()
    sid = execute_insert_update(
        "INSERT INTO class_drill_sessions "
        "(teacher_username, grade, class_name, subject, topic, topics, ai_enabled, status, "
        " weights, picked_in_round, last_time, current_question, "
        " correct_count, incorrect_count, skip_count, created_at, updated_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, 'active', '{}', '[]', ?, '', 0, 0, 0, ?, ?)",
        (teacher, grade, cls, subject, topic, _encode(topics or [], []),
         1 if ai_enabled else 0, time.time(), now, now),
    )
    return execute_query_one("SELECT * FROM class_drill_sessions WHERE id=?", (sid,)) or {}


def _ensure_session(teacher: str, grade: str, cls: str, *, subject: str = "", topic: str = "",
                    ai_enabled: bool | None = None, topics: list[str] | None = None) -> dict:
    """取当前进行中的会话；没有就新建一个（老师点进页面即可用，无需先"开始活动"）。"""
    row = _load_active_session(teacher, grade, cls)
    if row:
        updates: list[str] = []
        params: list[Any] = []
        if subject and subject != (row.get("subject") or ""):
            updates.append("subject=?")
            params.append(subject)
        if topics is not None:
            # topics 是多选的真源：给了（**包括空数组**）就以它为准，并把展示串 topic 一起改掉。
            # 少了这一步，"清空知识点"只清了数组、库里旧主题串还在 —— _topics_of 读回来
            # 又会按 topic 兜底解析出旧知识点，等于清空失败（实测过）。
            want_topic = "、".join([str(x).strip() for x in topics if str(x).strip()])
            if list(topics) != _topics_of(row):
                updates.append("topics=?")
                params.append(_encode(list(topics), []))
            if want_topic != (row.get("topic") or ""):
                updates.append("topic=?")
                params.append(want_topic)
        elif topic and topic != (row.get("topic") or ""):
            updates.append("topic=?")
            params.append(topic)
        if ai_enabled is not None and int(ai_enabled) != int(row.get("ai_enabled") or 0):
            updates.append("ai_enabled=?")
            params.append(1 if ai_enabled else 0)
        if updates:
            updates.append("updated_at=?")
            params.extend([_now(), row["id"]])
            execute_insert_update(
                f"UPDATE class_drill_sessions SET {', '.join(updates)} WHERE id=?", tuple(params))
            row = execute_query_one("SELECT * FROM class_drill_sessions WHERE id=?", (row["id"],)) or row
        return row
    return _create_session(teacher, grade, cls, subject, topic, bool(ai_enabled), topics or [])


def _save_session(session: dict) -> None:
    execute_insert_update(
        "UPDATE class_drill_sessions SET subject=?, topic=?, topics=?, ai_enabled=?, status=?, "
        "weights=?, picked_in_round=?, last_time=?, current_question=?, "
        "correct_count=?, incorrect_count=?, skip_count=?, updated_at=? WHERE id=?",
        (
            session.get("subject") or "", session.get("topic") or "",
            _encode(_topics_of(session), []),
            1 if session.get("ai_enabled") else 0, session.get("status") or "active",
            _encode(session.get("weights"), {}),
            _encode(session.get("picked_in_round"), []),
            session.get("last_time"), session.get("current_question") or "",
            int(session.get("correct_count") or 0), int(session.get("incorrect_count") or 0),
            int(session.get("skip_count") or 0), _now(), session["id"],
        ),
    )


# ── 学生端课堂实况（只读）· 直播快照 ─────────────────────────────────────
# 直播频道只记录「大屏现在演到哪一步」，抽中谁/是否公布答案不再只放在教师浏览器里。
# 全部字段都经 build_drill_live_public_state 显式白名单，未公布的答案/解析不会出现在响应中。

def _current_question(session: dict) -> dict[str, Any]:
    raw_q = session.get("current_question")
    if isinstance(raw_q, str) and raw_q:
        try:
            parsed = json.loads(raw_q)
            if isinstance(parsed, dict):
                return parsed
        except (json.JSONDecodeError, TypeError):
            return {}
    return raw_q if isinstance(raw_q, dict) else {}


def _drill_live_base(session: dict) -> dict[str, Any]:
    """直播快照的稳定部分：教师/范围/统计/最近流水（流水不含正确答案字段）。"""
    grade = str(session.get("grade") or "")
    cls = str(session.get("class_name") or "")
    try:
        students = _load_students(grade)
        total = len([s for s in students if s.get("class") == cls])
    except Exception:
        total = 0
    try:
        cov_rows = execute_query(
            "SELECT COUNT(DISTINCT student_name) FROM class_drill_records WHERE session_id=?",
            (session["id"],),
        )
        covered = int((cov_rows[0][0] if cov_rows else 0) or 0)
        recent = execute_query_dict(
            "SELECT student_name, question_type, result, points, created_at "
            "FROM class_drill_records WHERE session_id=? ORDER BY id DESC LIMIT 8",
            (session["id"],),
        ) or []
    except Exception:
        covered, recent = 0, []
    return {
        "subject": session.get("subject") or "",
        "topic": session.get("topic") or "",
        "teacher_name": clive.display_name(session.get("teacher_username") or ""),
        "stats": {
            "total_students": total,
            "covered": covered,
            "correct_count": int(session.get("correct_count") or 0),
            "incorrect_count": int(session.get("incorrect_count") or 0),
            "skip_count": int(session.get("skip_count") or 0),
        },
        "recent": recent,
    }


def _drill_live_blank_base(session: dict) -> dict[str, Any]:
    """刚开播/出题中：不把上一轮残留题目、流水和统计当成当前画面。"""
    return {
        "subject": session.get("subject") or "",
        "topic": session.get("topic") or "",
        "teacher_name": clive.display_name(session.get("teacher_username") or ""),
        "stats": {"total_students": 0, "covered": 0, "correct_count": 0,
                  "incorrect_count": 0, "skip_count": 0},
        "recent": [],
    }


def _drill_live_state(session: dict, *, stage: str, question: dict | None = None,
                      include_question: bool = True, pick: dict | None = None,
                      result: dict | None = None, answer_revealed: bool = False,
                      blank: bool = False) -> dict[str, Any]:
    q = question if question is not None else (_current_question(session) if include_question else None)
    return {
        **(_drill_live_blank_base(session) if blank else _drill_live_base(session)),
        "stage": stage,
        "question": clive.sanitize_question(q) if q else None,
        "pick": pick,
        "result": result,
        "answer_revealed": bool(answer_revealed),
    }


def _drill_live_channel_question(session_id: int) -> dict | None:
    """直播频道里当前已公布的题面：抽人/判分沿用它在频道里的题，不回头读会话里的旧题。"""
    row = clive.get_channel(clive.ACTIVITY_DRILL, int(session_id))
    if not row:
        return None
    raw = clive.decode_json(row.get("state_json"), {})
    q = raw.get("question") if isinstance(raw, dict) else None
    return q if isinstance(q, dict) else None


def build_drill_live_public_state(raw: dict[str, Any], now: float) -> dict[str, Any]:
    """把频道里存的原始直播态投影成学生端可读快照（纯函数，便于测试）。"""
    raw = raw if isinstance(raw, dict) else {}
    stage = str(raw.get("stage") or "idle")
    pick = raw.get("pick") if isinstance(raw.get("pick"), dict) else None
    pick_out: dict[str, Any] | None = None

    # 抽人滚动动画期间不提前下发姓名：等 reveal_at 到了再投影为 picked。
    if stage == "rolling":
        if pick and float(pick.get("reveal_at") or 0) > now:
            pick_out = None
        else:
            stage = "picked"
            pick_out = {"name": str(pick.get("name") or "")} if pick else None
    elif stage == "picked" and pick:
        pick_out = {"name": str(pick.get("name") or "")}

    result_out: dict[str, Any] | None = None
    if stage == "judged" and isinstance(raw.get("result"), dict):
        r = raw["result"]
        result_out = {
            "student": str(r.get("student") or ""),
            "result": str(r.get("result") or ""),
            "student_answer": str(r.get("student_answer") or ""),
            "points": int(r.get("points") or 0),
            "created_at": str(r.get("created_at") or ""),
        }
        if raw.get("answer_revealed"):
            result_out["correct_answer"] = str(r.get("correct_answer") or "")
            result_out["explanation"] = str(r.get("explanation") or "")

    stats_raw = raw.get("stats") if isinstance(raw.get("stats"), dict) else {}
    stats = {k: int(stats_raw.get(k) or 0) for k in
             ("total_students", "covered", "correct_count", "incorrect_count", "skip_count")}
    recent = []
    for r in (raw.get("recent") if isinstance(raw.get("recent"), list) else [])[:8]:
        if not isinstance(r, dict):
            continue
        recent.append({
            "student_name": str(r.get("student_name") or ""),
            "question_type": str(r.get("question_type") or ""),
            "result": str(r.get("result") or ""),
            "points": int(r.get("points") or 0),
            "created_at": str(r.get("created_at") or ""),
        })
    return {
        "stage": stage,
        "question": clive.sanitize_question(raw.get("question")) if raw.get("question") else None,
        "pick": pick_out,
        "result": result_out,
        "answer_revealed": bool(stage == "judged" and raw.get("answer_revealed")),
        "stats": stats,
        "recent": recent,
        "subject": str(raw.get("subject") or ""),
        "topic": str(raw.get("topic") or ""),
        "teacher_name": str(raw.get("teacher_name") or ""),
    }


def classroom_live_start(teacher: str, grade: str, cls: str) -> dict[str, Any] | None:
    """学生端课堂实况频道开播：空白待出题，绝不复用会话里上一次留下的旧题。"""
    session = _ensure_session(teacher, grade, cls)
    state = _drill_live_state(session, stage="idle", include_question=False, blank=True)
    return clive.publish_channel(
        clive.ACTIVITY_DRILL, int(session["id"]),
        teacher_username=teacher, grade=grade, class_name=cls,
        subject=str(session.get("subject") or ""), topic=str(session.get("topic") or ""),
        state=state,
    )


def _session_dict(session: dict, grade: str, cls: str) -> dict:
    """会话对外形状（含公平度统计，供页面顶部展示"已抽/覆盖"）。"""
    students = _load_students(grade)
    names = [s["name"] for s in students if s.get("class") == cls]
    records = execute_query(
        "SELECT student_name FROM class_drill_records WHERE session_id=?", (session["id"],)
    )
    covered = len({r[0] for r in records if r[0]})
    # 本轮覆盖与权重人数改读共用引擎（会话表里的 weights/picked_in_round 已不再是真源）
    est = pick_engine.stats(grade=grade, cls=cls)
    return {
        "session_id": session["id"],
        "grade": grade,
        "class": cls,
        "subject": session.get("subject") or "",
        "topic": session.get("topic") or "",
        "topics": _topics_of(session),
        "ai_enabled": bool(session.get("ai_enabled")),
        "status": session.get("status") or "active",
        "total_students": len(names),
        "covered": covered,
        "round_covered": est["covered"],
        "round_no": est["round_no"],
        "picked_in_round": est["covered"],
        "weights_count": len(est["weights"]),
        "correct_count": int(session.get("correct_count") or 0),
        "incorrect_count": int(session.get("incorrect_count") or 0),
        "skip_count": int(session.get("skip_count") or 0),
        "created_at": session.get("created_at") or "",
    }


# ── 权限：读 body / query 里的 (grade, class) 并校验 ──


def _scope_from_request(request: Request, user: dict, body: dict) -> tuple[str, str, str]:
    """返回 (teacher, grade, class)；教师只能操作自己任教的班级。"""
    grade, cls = _normalize_grade_class(body.get("grade", ""), body.get("class", ""))
    teacher = _get_rollcall_teacher(request, user, body)
    if not grade or not cls:
        raise HTTPException(status_code=400, detail="请先选择年级和班级")
    if user.get("role") != ROLE_ADMIN and not _is_teacher_allowed(user["username"], grade, cls):
        raise HTTPException(status_code=403, detail="无权操作该班级")
    return teacher, grade, cls


# ── 出题 ──


def _normalize_client_question(item: dict[str, Any]) -> dict[str, Any]:
    """把题库/AI 两种形状统一成前端可直接渲染的题目对象。"""
    qtype = str(item.get("type") or "single")
    opts = item.get("options")
    out_opts: list[str] = []
    if isinstance(opts, dict):
        for key in sorted(opts.keys()):
            label = str(key).strip().upper()
            text = str(opts[key]).strip()
            if text.startswith(f"{label}.") or text.startswith(f"{label}、"):
                out_opts.append(text)
            else:
                out_opts.append(f"{label}. {text}")
    elif isinstance(opts, (list, tuple)):
        out_opts = [str(o) for o in opts]
    if qtype == "true_false":
        # 判断题统一两选项，答案仍是"对/错"（入库时已归一，见 question_factory）
        out_opts = ["对", "错"]
    answer = str(item.get("answer") or item.get("correct_answer") or "").strip()
    letters = ("A", "B", "C", "D", "E", "F")
    # 配图必须一起下发：题库里 1/8 的选择题带图（SVG 流程图/电路图，或万相生图 + 上传图），
    # 页面按"如右图所示"出题却没图，老师只能干瞪眼。三个字段与 MediaDisplay 的入参一一对应。
    svg_content = item.get("svg_content") or item.get("svg_code") or ""
    media_files = item.get("media_files") or ""
    has_svg = item.get("has_svg")
    if has_svg is None:
        has_svg = 1 if svg_content else 0
    return {
        "id": item.get("id"),
        "type": qtype,
        "question": item.get("question") or item.get("question_text") or "",
        "options": out_opts,
        "answer": answer.upper() if answer.upper() in letters else answer,
        "explanation": item.get("explanation") or "",
        "source": item.get("_source") or "bank",
        "svg_content": svg_content,
        # 把 figure_spec 一并带过去：AI 题如果只给了结构化规格而没有 svg_code，
        # 这里丢掉就等于"进闸时既没图也没规格"，只能报"未生成"。
        "figure_spec": item.get("figure_spec"),
        "has_svg": int(has_svg or 0),
        "media_files": media_files,
        "media_placeholders": item.get("media_placeholders") or "",
    }


async def _draw_question(*, teacher: str, username: str, grade: str, cls: str, subject: str,
                         topic: str, question_type: str, allow_ai: bool,
                         topics: list[str] | None = None,
                         exclude_ids: list) -> tuple[dict[str, Any], str, bool]:
    """抽 1 道题：题库优先，allow_ai 时缺口交 AI。返回 (题目, 提示文案, 是否用了 AI)。"""
    from backend import question_fill
    from backend.api import interaction_router as ir
    from backend.api.ai_service import call_ai_async
    from backend.api.chat_router import get_api_keys
    from backend.prompts import build_ai_role

    qtype = question_type if question_type in QUESTION_TYPES else "mixed"
    exclude: list[int] = []
    for i in exclude_ids or []:
        try:
            exclude.append(int(i))
        except (TypeError, ValueError):
            continue

    def _fetch_bank(need: int) -> list[dict[str, Any]]:
        try:
            rows = ir._search_questions_from_bank(topic, subject, qtype, need,
                                        exclude_ids=exclude, kp_names=topics or [])
        except Exception as e:  # 题库查不动不该阻断课堂
            logger.warning(f"[课堂抽问] 题库搜索异常，跳过: {e}")
            return []
        return rows or []

    async def _gen_ai(need: int, avoid: list[str]) -> list[dict[str, Any]]:
        api_key, _ = get_api_keys(username)
        if not api_key:
            raise question_fill.MissingApiKey(question_fill.NOTE_NO_KEY)
        type_desc = {
            "single": "单选题（4 个选项）",
            "true_false": "判断题",
            "mixed": "混合出题（AI 自动搭配单选/判断）",
        }[qtype]
        from backend.prompts.question_schema import render_question_prompt, schema_block
        from backend.prompts.quiz import QUIZ_GENERATE_PROMPT
        # 不要求配图（with_media=False）：课中抽问要的是"快"，生图会拖到几十秒
        prompt = f"{build_ai_role(subject=subject, grade=grade)}\n" + render_question_prompt(
            QUIZ_GENERATE_PROMPT,
            schema=schema_block("single/true_false", options_shape="list", with_media=False),
            subject=subject,
            topic=topic,
            type_desc=type_desc,
            count=need,
        )
        text = await call_ai_async(prompt, api_key, json_mode=True, kb_query=f"{subject} {topic}")
        return ir._parse_ai_generated(text)

    async def _persist(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
        now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        for q in items:
            q["_source"] = "ai"
        # 复用随堂测验的入库口（question_factory 统一出口）：体检 → 查重 → 单事务 → 连知识点边
        return await ir._persist_quiz_ai_questions(
            items, topic=topic, subject=subject, username=username, now=now_str
        )

    try:
        filled = await question_fill.fill_questions(
            count=1,
            fetch_bank=_fetch_bank,
            gen_ai=_gen_ai if allow_ai else None,
            persist=_persist if allow_ai else None,
            detail_when_empty="未能取到可用题目：题库无匹配题，AI 补题也未成功，请重试或调整知识点",
        )
    except question_fill.FillUnavailable as e:
        raise HTTPException(status_code=e.status_code, detail=e.detail) from e

    if not filled.questions:
        reason = "；".join(filled.notes) if filled.notes else ""
        # 不限知识点时不能说"匹配该知识点"——池子就是整库，空了就是题库真没可用题
        reason = reason or ("题库中没有可用题目" if not topic else "题库中暂无匹配该知识点的题目")
        if not allow_ai:
            reason += ("。可指定知识点后开启「AI 生题」现出，或先往题库入库"
                       if not topic else "。可开启「AI 生题」让系统即时生成，或更换知识点")
        raise HTTPException(status_code=404, detail=reason)

    used_ai = filled.ai_count > 0
    return _normalize_client_question(filled.questions[0]), "；".join(filled.notes), used_ai


# ── API ──


@router.get("/config", summary="课堂抽问配置（AI 总开关与计分口径）")
async def drill_config(request: Request):
    get_current_user(request)
    return {
        "ai_enabled": _ai_enabled_by_admin(),
        "points": {"correct": POINTS_CORRECT, "incorrect": POINTS_INCORRECT, "skip": POINTS_SKIP},
        "question_types": [
            {"value": "single", "label": "单选题"},
            {"value": "true_false", "label": "判断题"},
            {"value": "mixed", "label": "混合（单选+判断）"},
        ],
    }


@router.post("/session", summary="开始/继续本次抽问会话")
async def open_session(request: Request):
    user = get_current_user(request)
    body = await request.json()
    teacher, grade, cls = _scope_from_request(request, user, body)
    topics, topic = _topics_from_body(body)
    session = _ensure_session(
        teacher, grade, cls,
        subject=str(body.get("subject") or "").strip(),
        topic=topic, topics=topics,
        ai_enabled=bool(body.get("allow_ai")),
    )
    return _session_dict(session, grade, cls)


@router.get("/session", summary="查看当前抽问会话（无则返回 null）")
async def current_session(request: Request):
    user = get_current_user(request)
    teacher, grade, cls = _scope_from_request(request, user, dict(request.query_params))
    session = _load_active_session(teacher, grade, cls)
    if not session:
        return {"session": None}
    return {"session": _session_dict(session, grade, cls)}


@router.post("/session/reset", summary="结束本次会话并重新开始（清空权重与流水）")
async def reset_session(request: Request):
    user = get_current_user(request)
    body = await request.json()
    teacher, grade, cls = _scope_from_request(request, user, body)
    old = _load_active_session(teacher, grade, cls)
    if old:
        execute_insert_update(
            "UPDATE class_drill_sessions SET status='ended', updated_at=? WHERE id=?",
            (_now(), old["id"]),
        )
        clive.stop_session_channel(clive.ACTIVITY_DRILL, int(old["id"]))
    topics, topic = _topics_from_body(body)
    if old and body.get("topics") is None and not str(body.get("topic") or "").strip():
        # 只有客户端"没表态"才沿用上一轮；明确传了空数组＝老师就是要清空，不许复活旧知识点
        topics, topic = _topics_of(old), (old.get("topic") or "")
    session = _create_session(
        teacher, grade, cls,
        str(body.get("subject") or (old or {}).get("subject") or "").strip(),
        topic,
        bool(body.get("allow_ai")),
        topics,
    )
    # 旧实现是"清空权重"，共享之后不能那么干：那会把点名/闯关攒下的公平性一起抹掉。
    # 老师要的其实是"本轮重新数一遍"，所以开新一轮、权重保留。
    pick_engine.new_round(grade=grade, cls=cls)
    # 重置等于结束本次：旧频道已下线，新会话不自动开播（等老师下一次真正抽题/抽人再开）。
    return _session_dict(session, grade, cls)


@router.post("/draw", summary="抽一道题（题库优先，按开关交 AI 生成）")
async def draw_question(request: Request):
    user = get_current_user(request)
    body = await request.json()
    teacher, grade, cls = _scope_from_request(request, user, body)

    # 知识点留空＝「不限知识点」：整池随机（走 question_select 的 no_kp_constraint 分支，
    # 给了学科就按学科族隔离，没给就全库）。这时 AI 没有主题可依，出回来的题也挂不上
    # 知识点边，等于往题库塞脏数据，所以后端一并兜住，不依赖前端把开关置灰。
    topics, topic = _topics_from_body(body)   # 多选：topics 是名称列表，topic 只作展示与 AI 主题
    subject = str(body.get("subject") or "").strip()
    raw_type = str(body.get("question_type") or "mixed").strip()
    allow_ai = bool(body.get("allow_ai")) and _ai_enabled_by_admin() and bool(topic)
    exclude_ids = body.get("exclude_ids") or []
    if not isinstance(exclude_ids, list):
        exclude_ids = []

    # AI 生题可能等几十秒：直播开着时先让学生端看到「正在出题」，别停在上一题。
    _live_before = _load_active_session(teacher, grade, cls)
    if _live_before:
        clive.update_live_state(
            clive.ACTIVITY_DRILL, int(_live_before["id"]),
            _drill_live_state(_live_before, stage="drawing", include_question=False, blank=True),
        )

    question, note, used_ai = await _draw_question(
        teacher=teacher, username=user["username"], grade=grade, cls=cls, subject=subject,
        topic=topic, topics=topics, question_type=raw_type, allow_ai=allow_ai, exclude_ids=exclude_ids,
    )

    session = _ensure_session(teacher, grade, cls, subject=subject, topic=topic,
                              topics=topics, ai_enabled=allow_ai)
    session["current_question"] = json.dumps(question, ensure_ascii=False)
    _save_session(session)
    clive.update_live_state(
        clive.ACTIVITY_DRILL, int(session["id"]),
        _drill_live_state(session, stage="question", question=question),
    )

    return {
        "question": question,
        "source": "ai" if used_ai else "bank",
        "note": note,
        "session": _session_dict(session, grade, cls),
    }


@router.post("/pick", summary="公平抽取一名学生（与点名共用一份班级权重，返回 pick_id 供判定回填台账）")
async def pick_student(request: Request):
    user = get_current_user(request)
    body = await request.json()
    teacher, grade, cls = _scope_from_request(request, user, body)

    session = _ensure_session(teacher, grade, cls)
    if not pick_engine.roster(grade, cls):
        raise HTTPException(status_code=404, detail="该班级暂无学生名单")

    # 与点名共用一份班级权重：这节课在点名里被抽过的人，这里抽中概率就该降低，
    # 反过来也一样。旧实现各存一份 weights，两边互不知情。
    picked = pick_engine.pick_next(grade=grade, cls=cls,
                                   activity=pick_engine.ACT_DRILL, teacher=teacher)
    if not picked:
        raise HTTPException(status_code=404, detail="没有可抽取的学生")

    rows = execute_query(
        "SELECT student_name, result, points FROM class_drill_records "
        "WHERE session_id=? ORDER BY id DESC LIMIT 1",
        (session["id"],),
    )
    covered_rows = execute_query(
        "SELECT student_name FROM class_drill_records WHERE session_id=?", (session["id"],)
    )
    reveal_ms = clive.clamp_int(body.get("reveal_ms"), 0, 10000, 3000)
    clive.update_live_state(
        clive.ACTIVITY_DRILL, int(session["id"]),
        _drill_live_state(
            session, stage="rolling", question=_drill_live_channel_question(int(session["id"])),
            include_question=False,
            pick={"name": picked["name"], "reveal_at": time.time() + reveal_ms / 1000.0},
        ),
    )
    return {
        "student": picked["name"],
        "student_username": picked["username"],
        "pick_id": picked["pick_id"],
        "covered": len({r[0] for r in covered_rows if r[0]}),
        "round_covered": picked["covered"],
        "round_no": picked["round_no"],
        "total": picked["total"],
        "last_record": (
            {"student": rows[0][0], "result": rows[0][1], "points": rows[0][2]} if rows else None
        ),
    }


@router.post("/judge", summary="判定作答结果并计分（答对 +5 / 答错 +2 / 跳过 0）")
async def judge(request: Request):
    user = get_current_user(request)
    body = await request.json()
    teacher, grade, cls = _scope_from_request(request, user, body)

    student = str(body.get("student") or "").strip()
    result = str(body.get("result") or "").strip()
    if not student:
        raise HTTPException(status_code=400, detail="请先抽取学生")

    session = _ensure_session(teacher, grade, cls)
    # 题目快照以服务端会话为准（老师可能连抽两人答同一题）
    question: dict[str, Any] = {}
    raw_q = session.get("current_question")
    if isinstance(raw_q, str) and raw_q:
        try:
            parsed = json.loads(raw_q)
            if isinstance(parsed, dict):
                question = parsed
        except (json.JSONDecodeError, TypeError):
            question = {}

    # 学生所选项（字母或「对/错」）：给了它就由**服务端**判定对错，客户端不必自己比答案
    student_answer = str(body.get("selected") or "").strip()
    if student_answer and result not in ("correct", "incorrect", "skip"):
        correct_answer = str(question.get("answer") or "").strip()
        if not correct_answer:
            raise HTTPException(status_code=400, detail="当前题目没有答案，无法自动判定")
        from backend.answer_norm import answers_equal  # 统一判分口径（判断题/字母/下标/多选等价）
        result = ("correct" if answers_equal(student_answer, correct_answer,
                                             question.get("options"),
                                             str(question.get("type") or ""))
                  else "incorrect")
    if result not in ("correct", "incorrect", "skip"):
        raise HTTPException(status_code=400, detail="判定结果不合法")

    points = {"correct": POINTS_CORRECT, "incorrect": POINTS_INCORRECT, "skip": POINTS_SKIP}[result]
    key = teacher_score_key(teacher, grade, cls, student)
    if points:
        scores = load_teacher_scores(teacher)
        scores[key] = scores.get(key, 0) + points
        save_teacher_scores(scores, teacher)

    _pid = int(body.get("pick_id") or 0) or None
    # 同班同名两个人时以台账行为准，姓名只在没有 pick_id 时兜底
    _led = pick_engine.resolve_pick(grade, cls, pick_engine.ACT_DRILL, student, pick_id=_pid)
    _key, stu_username = _led["student_key"], _led["student_username"]
    if result == "correct":
        # 答对回升权重（与点名标对、闯关过关加的是同一份班级权重）
        pick_engine.bonus_for_correct(grade=grade, cls=cls, student=student, student_key=_key)

    counter_key = {"correct": "correct_count", "incorrect": "incorrect_count",
                   "skip": "skip_count"}[result]
    session[counter_key] = int(session.get(counter_key) or 0) + 1
    _save_session(session)

    rec_id = execute_insert_update(
        "INSERT INTO class_drill_records "
        "(session_id, teacher_username, grade, class_name, student_name, student_username, question_id, "
        " question_text, question_type, options, correct_answer, student_answer, explanation, source, "
        " result, points, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            session["id"], teacher, grade, cls, student, stu_username, question.get("id"),
            question.get("question") or "", question.get("type") or "",
            json.dumps(question.get("options") or [], ensure_ascii=False),
            question.get("answer") or "", student_answer, question.get("explanation") or "",
            question.get("source") or "bank", result, points, _now(),
        ),
    )
    # 错题本：抽问答错也记账（受系统配置「错题本接入范围」闸门管；AI 现场生成的题不追）
    _q_src = str(question.get("source") or "bank")
    if stu_username and _q_src == "bank" and result in ("correct", "incorrect") and question.get("id"):
        try:
            from backend.api.wrong_book_router import mark_wrong_mastered, record_single_wrong
            if result == "incorrect":
                record_single_wrong(stu_username, question["id"], student_answer,
                                    "class_drill", session["id"])
            else:
                mark_wrong_mastered(stu_username, {str(question["id"]): {"is_correct": True}})
        except Exception as e:
            logger.warning(f"[课堂抽问] 错题本写入失败 {stu_username} q={question.get('id')}: {e}")

    # 统一台账：把刚才那次抽人的结果与明细指针补上（同班同名靠学号区分）
    try:
        pick_engine.finish(grade=grade, cls=cls, activity=pick_engine.ACT_DRILL,
                           student=student, result=result, points=points,
                           pick_id=int(body.get("pick_id") or 0) or None,
                           ref_table="class_drill_records", ref_id=int(rec_id or 0),
                           teacher=teacher)
    except Exception as e:
        logger.warning(f"[课堂抽问] 抽人台账回填失败 {grade}/{cls}/{student}: {e}")

    # 学生积分：课堂抽问以前只进教师手动账，荣誉体系里等于没发生。
    # 与点名同口径"每人每天计一次"，答对再拿良好档；上限由引擎按池封。
    if stu_username and result in ("correct", "incorrect"):
        try:
            from backend.reward_engine import award_participation, award_bonus
            _day = _now()[:10]
            _key = f"{grade}_{cls}_{stu_username}_{_day}"
            _title = f"课堂抽问-{student}"
            award_participation(stu_username, "class_drill", _key, _title, teacher_username=teacher)
            if result == "correct":
                award_bonus(stu_username, "class_drill", _key, "good", activity_title=_title,
                            teacher_username=teacher)
        except Exception as e:
            logger.warning(f"[课堂抽问] 积分发放失败 {stu_username}: {e}")

    # 学生端直播：把判定结果推出去；正确答案/解析只在老师提交了答案（大屏将自动公布）时下发。
    live_q = _drill_live_channel_question(int(session["id"]))
    answer_revealed = bool(live_q) and bool(student_answer) and result in ("correct", "incorrect")
    clive.update_live_state(
        clive.ACTIVITY_DRILL, int(session["id"]),
        _drill_live_state(
            session, stage="judged", question=live_q, include_question=False,
            answer_revealed=answer_revealed,
            result={
                "student": student, "result": result,
                "student_answer": student_answer, "points": points,
                "created_at": _now(),
                "correct_answer": question.get("answer") or "",
                "explanation": question.get("explanation") or "",
            },
        ),
    )

    scores = load_teacher_scores(teacher)
    return {
        "success": True,
        "student": student,
        "result": result,
        "correct_answer": question.get("answer") or "",
        "student_answer": student_answer,
        "points_added": points,
        "total_score": scores.get(key, 0),
        "session": _session_dict(session, grade, cls),
    }


@router.get("/records", summary="本次抽问流水（最近的在前）")
async def records(request: Request):
    user = get_current_user(request)
    teacher, grade, cls = _scope_from_request(request, user, dict(request.query_params))
    session = _load_active_session(teacher, grade, cls)
    if not session:
        return {"session": None, "records": []}
    rows = execute_query_dict(
        "SELECT id, student_name, question_id, question_type, question_text, options, "
        "       correct_answer, student_answer, source, result, points, created_at "
        "FROM class_drill_records WHERE session_id=? ORDER BY id DESC LIMIT 200",
        (session["id"],),
    )
    for r in rows:
        try:
            r["options"] = json.loads(r.get("options") or "[]")
        except (json.JSONDecodeError, TypeError):
            r["options"] = []
    return {"session": _session_dict(session, grade, cls), "records": rows}


@router.get("/sessions", summary="抽问会话历史（本教师的，管理员可看全部）")
async def list_sessions(request: Request, limit: int = 50):
    user = get_current_user(request)
    limit = max(1, min(int(limit or 50), 200))
    if user.get("role") == ROLE_ADMIN:
        rows = execute_query_dict(
            "SELECT * FROM class_drill_sessions ORDER BY id DESC LIMIT ?", (limit,))
    else:
        rows = execute_query_dict(
            "SELECT * FROM class_drill_sessions WHERE teacher_username=? ORDER BY id DESC LIMIT ?",
            (user["username"], limit),
        )
    out = []
    for r in rows:
        total = (int(r.get("correct_count") or 0) + int(r.get("incorrect_count") or 0)
                 + int(r.get("skip_count") or 0))
        out.append({
            "session_id": r["id"],
            "teacher": r.get("teacher_username") or "",
            "grade": r.get("grade") or "",
            "class": r.get("class_name") or "",
            "subject": r.get("subject") or "",
            "topic": r.get("topic") or "",
            "status": r.get("status") or "",
            "ai_enabled": bool(r.get("ai_enabled")),
            "correct_count": int(r.get("correct_count") or 0),
            "incorrect_count": int(r.get("incorrect_count") or 0),
            "skip_count": int(r.get("skip_count") or 0),
            "total_count": total,
            "created_at": r.get("created_at") or "",
            "ended_at": (r.get("updated_at") or "") if r.get("status") == "ended" else "",
        })
    return {"sessions": out, "total": len(out)}


@router.delete("/session/{session_id}", summary="删除一条抽问会话（连同流水）")
async def delete_session(session_id: int, request: Request):
    user = get_current_user(request)
    row = execute_query_one("SELECT * FROM class_drill_sessions WHERE id=?", (session_id,))
    if not row:
        raise HTTPException(status_code=404, detail="会话不存在")
    if user.get("role") != ROLE_ADMIN and row.get("teacher_username") != user["username"]:
        raise HTTPException(status_code=403, detail="无权删除该会话")
    with get_connection() as conn:
        c = conn.cursor()
        # 台账先按"这场会话的明细"清掉，否则抽人记录里会留下指向已删明细的幽灵行
        c.execute(
            "DELETE FROM pick_ledger WHERE activity='class_drill' AND ref_table='class_drill_records'"
            " AND ref_id IN (SELECT id FROM class_drill_records WHERE session_id=?)", (session_id,))
        c.execute("DELETE FROM class_drill_records WHERE session_id=?", (session_id,))
        c.execute("DELETE FROM class_drill_sessions WHERE id=?", (session_id,))
        conn.commit()
    logger.info(f"[课堂抽问] {user['username']} 删除会话 #{session_id}")
    return {"success": True}
