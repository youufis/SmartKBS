# -*- coding: utf-8 -*-
"""课堂闯关（大屏版）· 单人阶梯闯关

用途：教师投屏用的「百万富翁」式闯关互动。老师选主题（或学科+知识点）→ 生成题池
→ 抽一名学生 → 该学生连打 15 关（每关可用 3 个锦囊之一）→ 答错/超时即止 → 结算上榜
→ 抽下一名学生开新局。

设计口径（与 docs/class-ladder/00-方案建议.md 一致）
------------------------------------------------------
1. **规则同口径**：15 关阶梯分值、3 个锦囊、折减系数、答错终止，全部对齐学生端
   「知识闯关」（backend/api/quest_router.py 的 SCORE_TABLE / LIFELINE_DISCOUNT），
   不产生第二套分值口径。
2. **复用不重写**：抽人（backend.pick_engine：同一套权重算法 + 同一份班级权重）、
   题库召回（question_select 分层+难度）、凑题策略（question_fill）、AI 题入库
   （question_factory）、课堂积分（score_utils）、锦囊提示词（prompts/quest.py）全部复用。
3. **状态共用、明细独立**：权重与本轮覆盖标记自 2026-10 起与「智能点名」「课堂抽问」
   共用一份（这节课在点名里被抽过两次的人，这里就该少抽到）；关卡轨迹与结算仍写
   class_ladder_runs，另在统一台账 pick_ledger 各落一行抽人记录，点名管理一条时间线看全。
4. **判定在服务端**：题面下发不含答案；学生所选项由服务端比对。
5. **AI 双层开关**：系统级 CLASS_LADDER_AI_ENABLED（管理员）+ 页面级 allow_ai（老师当堂）。
"""
from __future__ import annotations

import json
import math
import random
import time
from datetime import datetime
from typing import Any

from fastapi import APIRouter, HTTPException, Query, Request

from backend.api.dependencies import get_current_user
from backend.auth import ROLE_ADMIN
from backend.database import (
    execute_insert_update,
    execute_query,
    execute_query_dict,
    execute_query_one,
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
# 题面归一化复用课堂抽问（题库/AI 两种形状统一成前端可渲染形状）
from backend.api.class_drill_router import _normalize_client_question

router = APIRouter()

# ── 规则常量（与学生端「知识闯关」同口径）──
MAX_LEVELS = 15
#: 每关至少备几题 —— 同场次再开一局要能换题，池子不能"一关一道"。
#: 旧实现一关一道时，第 2 局起每关都只能取回同一道题（2026-11-18 复现）。
MIN_PER_LEVEL = 3
MAX_PER_LEVEL = 4
LEVEL_SCORES = {
    1: 10, 2: 15, 3: 15, 4: 20, 5: 20, 6: 20,
    7: 25, 8: 25, 9: 25, 10: 30, 11: 30, 12: 30,
    13: 50, 14: 50, 15: 50,
}
TOTAL_FULL_SCORE = sum(LEVEL_SCORES.values())          # 415
SAFE_LEVELS = (5, 10)                                  # 安全关（经典回落模式的落点）
LIFELINE_TYPES = ("remove_one", "phone_friend", "audience_vote")
LIFELINE_DISCOUNT = {"remove_one": 0.85, "phone_friend": 0.70, "audience_vote": 0.70}
# 大屏专属锦囊（可选替换）：现场表决（老师录入举手人数）/ 请军师（再抽一人当军师）
EXTRA_LIFELINE_DISCOUNT = {"class_vote": 0.70, "helper": 0.70}
_ALL_LIFELINE_DISCOUNT = {**LIFELINE_DISCOUNT, **EXTRA_LIFELINE_DISCOUNT}
LIFELINE_NAMES = {
    "remove_one": "去伪存真", "phone_friend": "远程连线", "audience_vote": "群策群力",
    "class_vote": "现场表决", "helper": "请军师",
}
#: 默认三件套（与学生端一致）；老师开场最多换 3 个
DEFAULT_LIFELINES = ("remove_one", "phone_friend", "audience_vote")
MAX_LIFELINES = 3
QUESTION_TYPES = ("single", "true_false")
DEFAULT_TIME_LIMIT = 0  # 0 = no countdown (default)
DEFAULT_POOL_SIZE = MAX_LEVELS * MIN_PER_LEVEL   # 45 = 每关 3 题，可撑 3 局不重复
SKINS = ("star", "cyber", "academy", "classic", "cloud", "sunrise", "mint")

#: 权重口径（抽中 -3、答对 +1、上限 10、覆盖 60% 开新轮）只在 pick_engine 定义一次，
#: 三个活动共用同一份状态，不该再有三份副本。


def _now() -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S")


def _as_time_limit(value: Any) -> int:
    """限时秒数：0 = 不限时。必须显式判 None，不能用 or 兜默认值（会把 0 吞掉）。"""
    try:
        n = int(value)
    except (TypeError, ValueError):
        return DEFAULT_TIME_LIMIT
    return max(0, n)


def _ai_enabled_by_admin() -> bool:
    try:
        from backend.api.config_router import get_config_value
        return bool(get_config_value("CLASS_LADDER_AI_ENABLED", True))
    except Exception:
        return True


def _sound_enabled_by_admin() -> bool:
    try:
        from backend.api.config_router import get_config_value
        return bool(get_config_value("CLASS_LADDER_SOUND_ENABLED", True))
    except Exception:
        return True


def _default_skin() -> str:
    try:
        from backend.api.config_router import get_config_value
        skin = str(get_config_value("CLASS_LADDER_DEFAULT_SKIN", "cloud") or "cloud")
        return skin if skin in SKINS else "cloud"
    except Exception:
        return "cloud"


def _as_text(value: Any) -> str:
    """把可能是 list/dict 的字段统一成入库用的文本（media_files 会被解析成数组）。"""
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, (list, dict)):
        return json.dumps(value, ensure_ascii=False)
    return str(value)


def _decode(value: Any, default: Any) -> Any:
    """把库里存的 JSON 文本解出来，并容忍双重编码（与课堂抽问同一处踩过的坑）。"""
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
    return json.dumps(_decode(value, default), ensure_ascii=False)


def _topics_of(session: dict) -> list[str]:
    """会话里的知识点列表（多选真源）；老会话只有 topic 串时按同一口径兜底解析。"""
    raw = _decode(session.get("topics"), [])
    items = [str(x).strip() for x in raw if str(x).strip()] if isinstance(raw, (list, tuple)) else []
    if items:
        return list(dict.fromkeys(items))
    return _norm_topics(session.get("topic") or "")

def _norm_lifelines(raw: Any) -> list[str]:
    """收敛成"合法的、最多 3 个"的锦囊集合；空/非法一律回默认三件套。"""
    if not isinstance(raw, list):
        return list(DEFAULT_LIFELINES)
    seen: list[str] = []
    for x in raw:
        k = str(x or "").strip()
        if k in _ALL_LIFELINE_DISCOUNT and k not in seen:
            seen.append(k)
    return seen[:MAX_LIFELINES] or list(DEFAULT_LIFELINES)


def _session_lifelines(session: dict) -> list[str]:
    return _norm_lifelines(_decode(session.get("lifelines"), list(DEFAULT_LIFELINES)))


def _difficulty_of_level(level: int) -> str:
    """关卡 → 难度档（1-5 易 / 6-10 中 / 11-15 难）。"""
    if level <= 5:
        return "easy"
    if level <= 10:
        return "medium"
    return "hard"


def _diff_cn(diff: str) -> str:
    return {"easy": "较易", "medium": "中等", "hard": "较难"}.get(diff, "中等")


def _level_score(level: int) -> int:
    return int(LEVEL_SCORES.get(int(level or 0), 10))


def _option_key(opt: str, idx: int, qtype: str) -> str:
    """取选项的作答键（与课堂抽问 / 学生端闯关同一口径）。"""
    if qtype == "true_false":
        return str(opt or "").strip()
    import re
    matched = re.match(r"^([A-Ha-h])[.、．]", str(opt or "").strip())
    return matched.group(1).upper() if matched else chr(65 + idx)


def _options_to_dict(options: list[str], qtype: str) -> dict[str, str]:
    """["A. 文本", ...] → {"A": "文本"}（锦囊提示词需要 dict 形状）。"""
    out: dict[str, str] = {}
    for i, opt in enumerate(options or []):
        key = _option_key(opt, i, qtype)
        text = str(opt or "").strip()
        if qtype != "true_false":
            text = text[2:].strip() if len(text) > 2 and text[1] in ".、．" else text
        out[key] = text
    return out


def _score_with_lifelines(level: int, lifelines: list[str]) -> int:
    """单关得分（含锦囊折减），与学生端 _calc_question_score 同口径。"""
    discount = 1.0
    for lf in lifelines or []:
        discount *= _ALL_LIFELINE_DISCOUNT.get(lf, 1.0)
    return max(1, round(_level_score(level) * discount))


# ── 会话读写 ──


def _load_active_session(teacher: str, grade: str, cls: str) -> dict | None:
    return execute_query_one(
        "SELECT * FROM class_ladder_sessions WHERE teacher_username=? AND grade=? AND class_name=? "
        "AND status='ready' ORDER BY id DESC LIMIT 1",
        (teacher, grade, cls),
    )


def _create_session(teacher: str, grade: str, cls: str, *, subject: str, topic: str,
                    ai_enabled: bool, question_type: str,
                    topics: list[str] | None = None,
                    time_limit_sec: int, pool_size: int, safe_mode: int, skin: str,
                    lifelines: list[str] | None = None) -> dict:
    now = _now()
    sid = execute_insert_update(
        "INSERT INTO class_ladder_sessions "
        "(teacher_username, grade, class_name, subject, topic, topics, ai_enabled, "
        " question_type, time_limit_sec, pool_size, safe_mode, skin, lifelines, status, weights, "
        " picked_in_round, last_time, build_note, created_at, updated_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'ready', '{}', '[]', ?, '', ?, ?)",
        (teacher, grade, cls, subject, topic, _encode(topics or [], []),
         1 if ai_enabled else 0, question_type, _as_time_limit(time_limit_sec),
         int(pool_size or DEFAULT_POOL_SIZE), int(safe_mode or 0), skin,
         _encode(_norm_lifelines(lifelines), list(DEFAULT_LIFELINES)),
         time.time(), now, now),
    )
    return execute_query_one("SELECT * FROM class_ladder_sessions WHERE id=?", (sid,)) or {}


def _save_session(session: dict) -> None:
    execute_insert_update(
        "UPDATE class_ladder_sessions SET subject=?, topic=?, topics=?, ai_enabled=?, "
        "question_type=?, time_limit_sec=?, pool_size=?, safe_mode=?, skin=?, lifelines=?, status=?, weights=?, "
        "picked_in_round=?, last_time=?, build_note=?, updated_at=? WHERE id=?",
        (
            session.get("subject") or "", session.get("topic") or "",
            _encode(_topics_of(session), []),
            1 if session.get("ai_enabled") else 0, session.get("question_type") or "single",
            _as_time_limit(session.get("time_limit_sec")),
            int(session.get("pool_size") or DEFAULT_POOL_SIZE),
            int(session.get("safe_mode") or 0), session.get("skin") or "",
            _encode(session.get("lifelines"), list(DEFAULT_LIFELINES)),
            session.get("status") or "ready",
            _encode(session.get("weights"), {}),
            _encode(session.get("picked_in_round"), []),
            session.get("last_time"), session.get("build_note") or "",
            _now(), session["id"],
        ),
    )


def _pool_stats(session_id: int) -> dict:
    rows = execute_query(
        "SELECT level, source, COUNT(*) FROM class_ladder_pool WHERE session_id=? GROUP BY level, source",
        (session_id,),
    ) or []
    by_level = {i: 0 for i in range(1, MAX_LEVELS + 1)}
    bank = ai = 0
    for level, source, cnt in rows:
        by_level[int(level)] = by_level.get(int(level), 0) + int(cnt)
        if source == "ai":
            ai += int(cnt)
        else:
            bank += int(cnt)
    return {"total": sum(by_level.values()), "bank": bank, "ai": ai, "by_level": by_level}


def _session_dict(session: dict, grade: str, cls: str) -> dict:
    students = _load_students(grade)
    names = [s["name"] for s in students if s.get("class") == cls]
    return {
        "session_id": session["id"],
        "grade": grade,
        "class": cls,
        "subject": session.get("subject") or "",
        "topic": session.get("topic") or "",
        "topics": _topics_of(session),
        "ai_enabled": bool(session.get("ai_enabled")),
        "question_type": session.get("question_type") or "single",
        "time_limit_sec": _as_time_limit(session.get("time_limit_sec")),
        "pool_size": int(session.get("pool_size") or DEFAULT_POOL_SIZE),
        "safe_mode": int(session.get("safe_mode") or 0),
        "skin": session.get("skin") or _default_skin(),
        "lifelines": _session_lifelines(session),
        "status": session.get("status") or "ready",
        "total_students": len(names),
        "pool": _pool_stats(session["id"]),
        "note": session.get("build_note") or "",
        "created_at": session.get("created_at") or "",
    }


# ── 权限：读 body / query 里的 (grade, class) 并校验 ──


def _scope_from_request(request: Request, user: dict, body: dict) -> tuple[str, str, str]:
    grade, cls = _normalize_grade_class(body.get("grade", ""), body.get("class", ""))
    teacher = _get_rollcall_teacher(request, user, body)
    if not grade or not cls:
        raise HTTPException(status_code=400, detail="请先选择年级和班级")
    if user.get("role") != ROLE_ADMIN and not _is_teacher_allowed(user["username"], grade, cls):
        raise HTTPException(status_code=403, detail="无权操作该班级")
    return teacher, grade, cls

# ── 题池构建：题库优先 → 缺口 AI 补 → AI 题必须入库 ──


def _levels_for_pool(pool_size: int) -> list[int]:
    """题池的关卡分布：循环铺满 1..15（pool_size=45 → 每关 3 题）。

    下限抬到 15×MIN_PER_LEVEL：老师把题池调到 15 题（正好一局）时，
    旧口径会变成"一关一道"，同场次第 2 局起每关只能取回同一道题。
    """
    target = int(pool_size or DEFAULT_POOL_SIZE)
    n = max(MAX_LEVELS * MIN_PER_LEVEL, min(target, MAX_LEVELS * MAX_PER_LEVEL))
    return [i % MAX_LEVELS + 1 for i in range(n)]


async def _build_pool(session: dict, *, username: str, grade: str, cls: str) -> dict:
    """补足题池：题库优先，缺口交 AI（AI 题走 question_factory 入库）。返回统计。"""
    from backend import question_fill
    from backend.api import interaction_router as ir
    from backend.api.ai_service import call_ai_async
    from backend.api.chat_router import get_api_keys
    from backend.prompts import build_ai_role
    from backend.prompts.quiz import QUIZ_GENERATE_PROMPT
    from backend.prompts.question_schema import render_question_prompt, schema_block
    from backend.question_search import query_bank_questions

    session_id = session["id"]
    topic = session.get("topic") or ""
    topics = _topics_of(session)          # 多选：按名称列表并集召回，topic 只作展示与 AI 主题
    subject = session.get("subject") or ""
    qtype = session.get("question_type") or "single"
    if qtype not in QUESTION_TYPES:
        qtype = "single"
    allow_ai = bool(session.get("ai_enabled")) and _ai_enabled_by_admin()

    row = execute_query_one("SELECT COUNT(*) AS n FROM class_ladder_pool WHERE session_id=?", (session_id,))
    have = int((row or {}).get("n") or 0)
    want_levels = _levels_for_pool(session.get("pool_size") or DEFAULT_POOL_SIZE)[have:]
    if not want_levels:
        return {"added": 0, "notes": ["题池已满"]}

    used_ids = [int(r[0]) for r in (execute_query(
        "SELECT question_id FROM class_ladder_pool WHERE session_id=? AND question_id IS NOT NULL",
        (session_id,)) or []) if r[0]]

    buckets: dict[str, list[int]] = {}
    for lv in want_levels:
        buckets.setdefault(_difficulty_of_level(lv), []).append(lv)

    notes: list[str] = []
    staged: list[tuple[int, dict]] = []

    for diff, levels in buckets.items():
        need = len(levels)

        def _fetch_bank(n: int, _diff: str = diff) -> list[dict]:
            try:
                rows = query_bank_questions(topic, subject, qtype, n, scene="class_ladder",
                                            exclude_ids=used_ids, difficulty=_diff,
                                            kp_names=topics)
            except Exception as e:  # 题库查不动不该阻断课堂
                logger.warning(f"[课堂闯关] 题库搜索异常，跳过: {e}")
                return []
            return [_normalize_client_question({**r, "_source": "bank"}) for r in rows or []]

        async def _gen_ai(n: int, avoid: list[str], _diff: str = diff) -> list[dict]:
            api_key, _ = get_api_keys(username)
            if not api_key:
                raise question_fill.MissingApiKey(question_fill.NOTE_NO_KEY)
            type_desc = "单选题（4 个选项）" if qtype == "single" else "判断题"
            # 不要求配图（with_media=False）：课中要的是"快"，生图会拖到几十秒
            prompt = f"{build_ai_role(subject=subject, grade=grade)}\n" + render_question_prompt(
                QUIZ_GENERATE_PROMPT,
                schema=schema_block("single/true_false", options_shape="list", with_media=False),
                subject=subject,
                topic=f"{topic}（本批难度要求：{_diff_cn(_diff)}）",
                type_desc=type_desc,
                count=n,
            )
            text = await call_ai_async(prompt, api_key, json_mode=True, kb_query=f"{subject} {topic}")
            return ir._parse_ai_generated(text)

        async def _persist(items: list[dict]) -> list[dict]:
            now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            for q in items:
                q["_source"] = "ai"
            return await ir._persist_quiz_ai_questions(
                items, topic=topic, subject=subject, username=username, now=now_str)

        try:
            filled = await question_fill.fill_questions(
                count=need,
                fetch_bank=_fetch_bank,
                gen_ai=_gen_ai if allow_ai else None,
                persist=_persist if allow_ai else None,
                detail_when_empty="未能取到可用题目：题库无匹配题，AI 补题也未成功，请重试或调整主题",
            )
        except question_fill.FillUnavailable as e:
            notes.append(str(getattr(e, "detail", "") or "取题失败")[:140])
            continue

        notes.extend(filled.notes)
        for i, q in enumerate(filled.questions[:need]):
            norm = _normalize_client_question(q)
            norm["source"] = "bank" if i < filled.bank_count else "ai"
            staged.append((levels[i], norm))
            if norm.get("id"):
                try:
                    used_ids.append(int(norm["id"]))
                except (TypeError, ValueError):
                    pass

    now = _now()
    from backend.question_media import polish_svg, resolve_svg

    for level, q in staged:
        # 新 AI 生成的题走完整质量闸；从题库复制的题只做无损排版改进 ——
        # 派生表把老师已认可的图拦掉，等于改了功能行为，不是修质量。
        _notes: list[str] = []
        if (q.get("source") or "bank") == "ai":
            q["svg_content"] = resolve_svg({
                "figure_spec": q.get("figure_spec"),
                "svg_code": q.get("svg_content") or q.get("svg_code"),
                "question": q.get("question") or "",
                "options": q.get("options") if isinstance(q.get("options"), dict) else {},
                "answer": q.get("answer") or "",
            }, notes=_notes)
            q["has_svg"] = 1 if q["svg_content"] else 0
        else:
            q["svg_content"] = polish_svg(q.get("svg_content") or q.get("svg_code"),
                                          notes=_notes)
            q["has_svg"] = 1 if q["svg_content"] else 0
        for _n in _notes:
            logger.info("课堂阶梯配图处理: %s", _n)
        execute_insert_update(
            "INSERT INTO class_ladder_pool "
            "(session_id, level, difficulty, question_id, question_text, question_type, options, "
            " correct_answer, explanation, source, svg_content, has_svg, media_files, "
            " media_placeholders, used_count, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?)",
            (
                session_id, level, _difficulty_of_level(level),
                q.get("id"), q.get("question") or "", q.get("type") or qtype,
                json.dumps(q.get("options") or [], ensure_ascii=False),
                q.get("answer") or "", q.get("explanation") or "", q.get("source") or "bank",
                q.get("svg_content") or "", int(q.get("has_svg") or 0),
                _as_text(q.get("media_files")), _as_text(q.get("media_placeholders")), now,
            ),
        )

    return {"added": len(staged), "notes": notes}


# ── 一局：抽人 + 从题池取 15 题 ──


def _pick_student_for(session: dict, names: list[str] | None = None,
                      exclude: str = "") -> dict[str, Any] | None:
    """按共用权重抽一名学生（可排除某人，用于"请军师"），返回引擎结果含 pick_id。

    权重与本轮覆盖标记不在会话里了：闯关、点名、抽问共用班级那一份，
    所以这里只负责"抽 + 落台账"，本局明细由调用方写 class_ladder_runs。
    """
    return pick_engine.pick_next(
        grade=session.get("grade") or "",
        cls=session.get("class_name") or "",
        activity=pick_engine.ACT_LADDER,
        teacher=session.get("teacher_username") or "",
        exclude=exclude,
    )


def _write_student_record(run: dict, session: dict) -> None:
    """把本局结果写进学生的 ChatHistory（复用点名同一写入口径）。"""
    student = run.get("student_name") or ""
    if not student:
        return
    from backend.api.rollcall_router import _save_to_student_chat
    answers = _decode(run.get("answers"), [])
    status = run.get("status") or ""
    verdict = {"win": "通关", "timeout": "超时结束"}.get(status, "止步")
    topic = session.get("topic") or session.get("subject") or "课堂闯关"
    lines = [
        f"【课堂闯关】{topic} · {verdict}第 {int(run.get('reached_level') or 0)} 关",
        f"答对 {int(run.get('correct_count') or 0)} 关，阶梯分 {int(run.get('ladder_score') or 0)}，课堂积分 +{int(run.get('points_awarded') or 0)}",
    ]
    for a in answers:
        mark = "✓" if a.get("correct") else ("⏱超时" if a.get("timeout") else "✗")
        lf = ("，用了" + "/".join(LIFELINE_NAMES.get(x, x) for x in (a.get("lifeline") or []))) if a.get("lifeline") else ""
        lines.append(f"第 {int(a.get('level') or 0)} 关 {mark}（选 {a.get('selected') or '—'} / 正确 {a.get('correct_answer') or '—'}）得分 {int(a.get('score') or 0)}{lf}")
    _save_to_student_chat(student, session.get("class_name") or "", "\n".join(lines),
                          grade=session.get("grade") or "",
                          actor=session.get("teacher_username") or "")


def _pool_row_for_level(session_id: int, level: int, diff: str,
                        used_in_run: set[int]) -> dict | None:
    """按"新鲜度"取一道题：本关未用 → 同难度其它关未用 → 本关最少用 → 全池。

    同难度借题是给"同场次再开一局"用的：每关只备 MIN_PER_LEVEL 道，几局之后就
    用完，旧实现会死磕本关那一道，导致每局题目完全不变。借来的题难度一致，
    关卡曲线不受影响。used_in_run 排除本局已选，避免同一道题发给两个关卡。
    """
    excl = ""
    tail: tuple[int, ...] = ()
    if used_in_run:
        excl = " AND id NOT IN (%s)" % ",".join("?" * len(used_in_run))
        tail = tuple(used_in_run)
    queries = (
        (f"SELECT * FROM class_ladder_pool WHERE session_id=? AND level=? AND used_count=0{excl} "
         f"ORDER BY RANDOM() LIMIT 1", (session_id, level, *tail)),
        (f"SELECT * FROM class_ladder_pool WHERE session_id=? AND difficulty=? AND used_count=0{excl} "
         f"ORDER BY RANDOM() LIMIT 1", (session_id, diff, *tail)),
        (f"SELECT * FROM class_ladder_pool WHERE session_id=? AND level=?{excl} "
         f"ORDER BY used_count ASC, RANDOM() LIMIT 1", (session_id, level, *tail)),
        (f"SELECT * FROM class_ladder_pool WHERE session_id=? AND difficulty=?{excl} "
         f"ORDER BY used_count ASC, RANDOM() LIMIT 1", (session_id, diff, *tail)),
        (f"SELECT * FROM class_ladder_pool WHERE session_id=?{excl} "
         f"ORDER BY used_count ASC, RANDOM() LIMIT 1", (session_id, *tail)),
    )
    for sql, params in queries:
        row = execute_query_one(sql, params)
        if row:
            return row
    return None


def _snapshot_questions(session_id: int) -> list[dict]:
    """为这一局每关取一题（优先没被用过的；本关用尽时向同难度其它关借）。

    先选满 15 关再统一落 used_count：中途某关无题时直接返回空，不会把已选题的
    used_count 白白 +1（那会让下一次开局更难取到题，池子不足时越试越糟）。
    """
    chosen: list[tuple[int, dict]] = []
    used_in_run: set[int] = set()
    for level in range(1, MAX_LEVELS + 1):
        row = _pool_row_for_level(session_id, level, _difficulty_of_level(level), used_in_run)
        if not row:
            return []
        used_in_run.add(int(row["id"]))
        chosen.append((level, row))

    picked: list[dict] = []
    for level, row in chosen:
        execute_insert_update("UPDATE class_ladder_pool SET used_count=used_count+1 WHERE id=?", (row["id"],))
        picked.append({
            "level": level,
            "pool_id": row["id"],
            "question_id": row.get("question_id"),
            "question_type": row.get("question_type") or "single",
            "question_text": row.get("question_text") or "",
            "options": _decode(row.get("options"), []),
            "correct_answer": row.get("correct_answer") or "",
            "explanation": row.get("explanation") or "",
            "source": row.get("source") or "bank",
            "svg_content": row.get("svg_content") or "",
            "has_svg": int(row.get("has_svg") or 0),
            "media_files": row.get("media_files") or "",
            "media_placeholders": row.get("media_placeholders") or "",
        })
    return picked


def _public_question(snap: dict, *, lifelines: list[str] | None = None) -> dict:
    """给前端的题面（**不含正确答案**）。"""
    out = {
        "level": snap.get("level"),
        "question_id": snap.get("question_id"),
        "type": snap.get("question_type") or "single",
        "question": snap.get("question_text") or "",
        "options": snap.get("options") or [],
        "source": snap.get("source") or "bank",
        "svg_content": snap.get("svg_content") or "",
        "has_svg": int(snap.get("has_svg") or 0),
        "media_files": snap.get("media_files") or "",
        "media_placeholders": snap.get("media_placeholders") or "",
        "score": _level_score(int(snap.get("level") or 1)),
        "difficulty": _difficulty_of_level(int(snap.get("level") or 1)),
        "lifelines": lifelines or [],
    }
    return out


def _get_run(run_id: int) -> dict | None:
    return execute_query_one("SELECT * FROM class_ladder_runs WHERE id=?", (int(run_id),))


def _run_and_session(run_id: int, user: dict) -> tuple[dict, dict]:
    run = _get_run(run_id)
    if not run:
        raise HTTPException(status_code=404, detail="本局不存在")
    session = execute_query_one("SELECT * FROM class_ladder_sessions WHERE id=?", (run["session_id"],))
    if not session:
        raise HTTPException(status_code=404, detail="该场次不存在")
    if user.get("role") != ROLE_ADMIN and session.get("teacher_username") != user["username"]:
        raise HTTPException(status_code=403, detail="无权操作该场次")
    return run, session


def _current_level(run: dict) -> int:
    answers = _decode(run.get("answers"), [])
    return len(answers) + 1


def _save_run(run: dict) -> None:
    execute_insert_update(
        "UPDATE class_ladder_runs SET status=?, reached_level=?, correct_count=?, ladder_score=?, "
        "points_awarded=?, lifelines_used=?, lifeline_by_level=?, questions=?, answers=?, ended_at=?, "
        "level_served_at=? "
        "WHERE id=?",
        (
            run.get("status") or "playing", int(run.get("reached_level") or 0),
            int(run.get("correct_count") or 0), int(run.get("ladder_score") or 0),
            int(run.get("points_awarded") or 0),
            _encode(run.get("lifelines_used"), []),
            _encode(run.get("lifeline_by_level"), {}),
            _encode(run.get("questions"), []),
            _encode(run.get("answers"), []),
            run.get("ended_at"),
            float(run.get("level_served_at") or 0),
            run["id"],
        ),
    )


def _settle_run(run: dict, session: dict) -> None:
    """终态结算：按口径算阶梯分、写入课堂积分（答对关数），只做一次。"""
    if run.get("_settled"):
        return
    answers = _decode(run.get("answers"), [])
    correct = sum(1 for a in answers if a.get("correct"))
    level = int(run.get("reached_level") or 0)
    full = sum(int(a.get("score") or 0) for a in answers if a.get("correct"))
    if int(session.get("safe_mode") or 0):
        # 经典回落：只保住最近一个安全关的分数
        safe = 0
        for s in SAFE_LEVELS:
            if level > s:
                safe = s
        ladder = sum(int(a.get("score") or 0) for a in answers
                     if a.get("correct") and int(a.get("level") or 0) <= safe)
    else:
        ladder = full
    run["correct_count"] = correct
    run["ladder_score"] = ladder
    run["points_awarded"] = correct
    run["_settled"] = True

    # 错题本：闯关答错的题入库（题池取自主题库，可按题号追溯；_settled 保证一次 run 只记一遍）
    stu = str(run.get("student_username") or "")
    if stu:
        try:
            from backend.api.wrong_book_router import mark_wrong_mastered, record_single_wrong
            right_map: dict[str, dict[str, Any]] = {}
            for a in answers:
                qid = str(a.get("question_id") or "")
                if not qid.isdigit():
                    continue            # AI 现场生成的题没有主题库题号，不追
                if a.get("correct"):
                    right_map[qid] = {"is_correct": True}
                else:
                    record_single_wrong(stu, int(qid), str(a.get("selected") or ""),
                                        "class_ladder", int(run.get("id") or 0))
            if right_map:
                mark_wrong_mastered(stu, right_map)
        except Exception as e:
            logger.warning(f"[课堂闯关] 错题本写入失败 run={run.get('id')}: {e}")

    # 结算结果回填到抽人台账（points 记实际入账的课堂积分，阶梯分留在明细里）。
    # 走 ref 指针而不是姓名：同班两个同名学生同时闯关时，按姓名反查会回填到错误那行。
    try:
        done = pick_engine.finish_by_ref(
            ref_table="class_ladder_runs", ref_id=int(run.get("id") or 0),
            result=run.get("status") or "ended", points=correct,
            note=f"第{level}关 · 阶梯{ladder}分")
        if not done:
            pick_engine.finish(
                grade=session.get("grade") or "", cls=session.get("class_name") or "",
                activity=pick_engine.ACT_LADDER, student=run.get("student_name") or "",
                result=run.get("status") or "ended", points=correct,
                ref_table="class_ladder_runs", ref_id=int(run.get("id") or 0),
                note=f"第{level}关 · 阶梯{ladder}分",
                teacher=session.get("teacher_username") or "")
    except Exception as e:
        logger.warning(f"[课堂闯关] 抽人台账回填失败: {e}")

    if correct:
        teacher = session.get("teacher_username") or ""
        grade = session.get("grade") or ""
        cls = session.get("class_name") or ""
        student = run.get("student_name") or ""
        key = teacher_score_key(teacher, grade, cls, student)
        scores = load_teacher_scores(teacher)
        scores[key] = scores.get(key, 0) + correct
        save_teacher_scores(scores, teacher)

        # 学生积分：课堂闯关以前也只进教师手动账，学生端看不到自己闯关的收获。
        # 与"知识闯关(quest)"分列两种活动：前者是课堂大屏接力、后者是个人题库闯关。
        _stu = str(run.get("student_username") or "").strip()
        if not _stu and student:
            _u = execute_query(
                "SELECT username FROM users WHERE role=2 AND IFNULL(status,'active')='active' "
                "AND name=? AND grade=? AND (class=? OR class=?)",
                (student, grade, cls, f"{cls}班"),
            )
            _stu = _u[0][0] if _u else ""
        if _stu:
            try:
                from backend.reward_engine import award_participation, award_grade
                _lid = str(run.get("id") or "")
                _ltitle = f"课堂闯关 第{level}关"
                award_participation(_stu, "class_ladder", _lid, _ltitle, teacher_username=teacher)
                # 等级奖按**阶梯得分率** = 实得阶梯分 / 满分 415，不按"答对数 / 已答数"。
                # 后者在这个玩法里几乎恒等于 1：闯关是"答错即止"，能撑到第 N 关就意味着
                # 前面 N-1 题全对，比率 = (N-1)/N —— 到第 10 关就有 90%，直接顶格优秀档，
                # 和 15 关全对拿一样的分，档位形同虚设。阶梯分本身是后段更值钱
                # （第 1 关 10 分、第 4~6 关 20 分、第 10~12 关 30 分、第 13~15 关 50 分），
                # 拿它当分子才拉得开差距。实测档位（满分 415）：
                #   撑到第 10 关 205/415=49%、第 11 关 235/415=57% → 无等级奖
                #   第 12 关 265/415=64% → 及格 +2
                #   第 13 关 315/415=76%、第 14 关 365/415=88% → 良好 +4
                #   15 关全对 415/415=100% → 优秀 +6
                # 经典回落（safe_mode）下 ladder 只保最近安全关之前的分，与"实际保住的分"
                # 一致，因此这里用的是回落后的值，不是原始 full。
                award_grade(_stu, "class_ladder", _lid, float(ladder),
                            float(TOTAL_FULL_SCORE), _ltitle, teacher_username=teacher)
            except Exception as e:
                logger.warning(f"[课堂闯关] 积分发放失败 {_stu}: {e}")

    # 给学生留一条记录（ChatHistory）——写失败不影响结算与积分
    try:
        _write_student_record(run, session)
    except Exception as e:
        logger.warning(f"[课堂闯关] 写学生记录失败: {e}")


def _run_public(run: dict, session: dict, *, with_question: bool = True) -> dict:
    answers = _decode(run.get("answers"), [])
    lifeline_by_level = _decode(run.get("lifeline_by_level"), {})
    level = _current_level(run) if run.get("status") == "playing" else int(run.get("reached_level") or 0)
    running_score = sum(int(a.get("score") or 0) for a in answers if a.get("correct"))
    out = {
        "run_id": run["id"],
        "session_id": run["session_id"],
        "student": run.get("student_name") or "",
        "status": run.get("status") or "playing",
        "reached_level": int(run.get("reached_level") or 0),
        "correct_count": int(run.get("correct_count") or 0),
        "ladder_score": (running_score if (run.get("status") or "playing") == "playing"
                         else int(run.get("ladder_score") or 0)),
        "points_awarded": int(run.get("points_awarded") or 0),
        "lifelines_used": _decode(run.get("lifelines_used"), []),
        "current_level": level,
        "time_limit_sec": _as_time_limit(session.get("time_limit_sec")),
        "answered": answers,
    }
    if out["status"] == "playing":
        # 页面刷新/断线重连后按服务端时间续表
        _tl = out["time_limit_sec"]
        _sv = float(run.get("level_served_at") or 0)
        out["remaining"] = (max(0.0, round(_tl - (time.time() - _sv), 1))
                            if (_tl > 0 and _sv > 0) else _tl)
    if with_question and run.get("status") == "playing":
        snaps = _decode(run.get("questions"), [])
        snap = next((s for s in snaps if int(s.get("level") or 0) == level), None)
        if snap:
            out["question"] = _public_question(snap, lifelines=lifeline_by_level.get(str(level), []))
    return out


# ── 学生端课堂实况（只读）· 直播快照 ─────────────────────────────────────
# 频道表只存 overlay（本关揭晓/结算），题面、倒计时、红榜每次从业务真源现算；
# 这样锦囊、换关、刷新恢复都不会出现第二份会漂移的状态。

def _ladder_live_session_info(session: dict) -> dict[str, Any]:
    return {
        "subject": str(session.get("subject") or ""),
        "topic": str(session.get("topic") or ""),
        "skin": str(session.get("skin") or ""),
        "question_type": str(session.get("question_type") or "single"),
        "time_limit_sec": _as_time_limit(session.get("time_limit_sec")),
        "max_levels": MAX_LEVELS,
        "safe_levels": list(SAFE_LEVELS),
        "score_table": [
            {"level": i, "score": _level_score(i), "safe": i in SAFE_LEVELS}
            for i in range(1, MAX_LEVELS + 1)
        ],
        "lifeline_names": {
            k: LIFELINE_NAMES.get(k, k) for k in _session_lifelines(session)
        },
        "teacher_name": clive.display_name(session.get("teacher_username") or ""),
    }


def _ladder_live_board(session_id: int) -> list[dict[str, Any]]:
    rows = execute_query_dict(
        "SELECT id, student_name, status, reached_level, correct_count, ladder_score "
        "FROM class_ladder_runs WHERE session_id=? "
        "ORDER BY ladder_score DESC, correct_count DESC, id ASC LIMIT 12",
        (int(session_id),),
    ) or []
    return [
        {
            "rank": i + 1,
            "student": str(r.get("student_name") or ""),
            "status": str(r.get("status") or ""),
            "reached_level": int(r.get("reached_level") or 0),
            "correct_count": int(r.get("correct_count") or 0),
            "score": int(r.get("ladder_score") or 0),
        }
        for i, r in enumerate(rows)
    ]


def _ladder_live_records(session_id: int) -> list[dict[str, Any]]:
    rows = execute_query_dict(
        "SELECT id, student_name, status, reached_level, ladder_score, created_at, ended_at "
        "FROM class_ladder_runs WHERE session_id=? ORDER BY id DESC LIMIT 8",
        (int(session_id),),
    ) or []
    return [
        {
            "student": str(r.get("student_name") or ""),
            "status": str(r.get("status") or ""),
            "reached_level": int(r.get("reached_level") or 0),
            "score": int(r.get("ladder_score") or 0),
            "created_at": str(r.get("created_at") or ""),
        }
        for r in rows
    ]


def _ladder_reveal_overlay(
    run: dict, session: dict, *, level: int, selected: str, correct_answer: str,
    correct: bool, score: int, timeout: bool, until: float | None,
) -> dict[str, Any]:
    snaps = _decode(run.get("questions"), [])
    snap = next((s for s in snaps if int(s.get("level") or 0) == int(level)), {}) or {}
    qpub = clive.sanitize_question({
        "level": level,
        "question_id": snap.get("question_id"),
        "type": snap.get("question_type") or "single",
        "question": snap.get("question_text") or "",
        "options": snap.get("options") or [],
        "source": snap.get("source") or "bank",
        "svg_content": snap.get("svg_content") or "",
        "has_svg": int(snap.get("has_svg") or 0),
        "media_files": snap.get("media_files") or "",
        "media_placeholders": snap.get("media_placeholders") or "",
        "level": level,
        "score": _level_score(level),
        "difficulty": _difficulty_of_level(level),
    }) or {}
    qpub["explanation"] = str(snap.get("explanation") or "")
    qpub["correct_answer"] = str(correct_answer or "")
    run_status = str(run.get("status") or "playing")
    finished = run_status != "playing"
    answers = _decode(run.get("answers"), [])
    running_score = sum(int(a.get("score") or 0) for a in answers if a.get("correct"))
    return {
        "run_id": int(run.get("id") or 0),
        "student": str(run.get("student_name") or ""),
        "level": int(level),
        "correct": bool(correct),
        "selected": "" if timeout else str(selected or ""),
        "correct_answer": str(correct_answer or ""),
        "score_added": int(score or 0),
        "timeout": bool(timeout),
        "finished": finished,
        "run_status": run_status,
        "reached_level": int(run.get("reached_level") or level),
        "ladder_score": int(run.get("ladder_score") or 0) if finished else running_score,
        "correct_count": int(run.get("correct_count") or 0),
        "points_awarded": int(run.get("points_awarded") or 0) if finished else 0,
        "next_level": (int(level) + 1) if not finished and int(level) < MAX_LEVELS else None,
        "until": until,
        "question": qpub,
    }


def _ladder_playing_view(playing: dict, session: dict) -> dict[str, Any]:
    rp = _run_public(playing, session)
    q = clive.sanitize_question(rp.get("question")) if rp.get("question") else None
    return {
        "student": str(rp.get("student") or ""),
        "status": str(rp.get("status") or "playing"),
        "reached_level": int(rp.get("reached_level") or 0),
        "correct_count": int(rp.get("correct_count") or 0),
        "ladder_score": int(rp.get("ladder_score") or 0),
        "points_awarded": int(rp.get("points_awarded") or 0),
        "lifelines_used": list(rp.get("lifelines_used") or []),
        "current_level": int(rp.get("current_level") or 1),
        "time_limit_sec": int(rp.get("time_limit_sec") or 0),
        "remaining": rp.get("remaining"),
        "question": q,
    }


def _build_ladder_live_state(session: dict, overlay: Any, now: float) -> dict[str, Any]:
    base = {
        **_ladder_live_session_info(session),
        "board": _ladder_live_board(int(session["id"])),
        "records": _ladder_live_records(int(session["id"])),
    }
    if isinstance(overlay, dict):
        if overlay.get("finished"):
            return {**base, "phase": "finished", "reveal": overlay, "run": None}
        if float(overlay.get("until") or 0) > now:
            return {**base, "phase": "revealed", "reveal": overlay, "run": None}
    playing = execute_query_one(
        "SELECT * FROM class_ladder_runs WHERE session_id=? AND status='playing' "
        "ORDER BY id DESC LIMIT 1",
        (int(session["id"]),),
    )
    if playing:
        return {**base, "phase": "playing", "run": _ladder_playing_view(playing, session), "reveal": None}
    return {**base, "phase": "idle", "run": None, "reveal": None}


def build_ladder_live_public_state(channel: dict, raw: dict, now: float) -> dict[str, Any] | None:
    """直播频道 → 学生端只读快照。结束态冻结快照直接原样返回。"""
    raw = raw if isinstance(raw, dict) else {}
    if raw.get("frozen") and isinstance(raw.get("state"), dict):
        return raw["state"]
    session = execute_query_one(
        "SELECT * FROM class_ladder_sessions WHERE id=?",
        (int(channel.get("session_id") or 0),),
    )
    if not session:
        return None
    return _build_ladder_live_state(session, raw.get("overlay"), now)


def classroom_live_start(teacher: str, grade: str, cls: str) -> dict[str, Any] | None:
    session = _load_active_session(teacher, grade, cls)
    if not session:
        raise HTTPException(status_code=404, detail="请先开始一场闯关")
    return clive.publish_channel(
        clive.ACTIVITY_LADDER, int(session["id"]),
        teacher_username=teacher, grade=grade, class_name=cls,
        subject=str(session.get("subject") or ""), topic=str(session.get("topic") or ""),
        state={"overlay": None},
    )


def classroom_live_advance(teacher: str, grade: str, cls: str) -> bool:
    """教师端推进到下一关/关闭结果层：清掉揭晓 overlay，让学端跟上当前题。"""
    session = _load_active_session(teacher, grade, cls)
    if not session:
        return False
    return bool(clive.update_live_state(clive.ACTIVITY_LADDER, int(session["id"]), {"overlay": None}))


def _ladder_end_frozen_state(session: dict) -> dict[str, Any]:
    """结束本场前冻结的画面：有最近一局就用它的结算；否则显示已结束待机。"""
    ch = clive.get_channel(clive.ACTIVITY_LADDER, int(session["id"]))
    overlay = None
    if ch:
        raw = clive.decode_json(ch.get("state_json"), {})
        overlay = raw.get("overlay") if isinstance(raw, dict) else None
    now = time.time()
    state = _build_ladder_live_state(session, overlay, now)
    if state.get("phase") == "playing":
        # 老师中途结束场次：学生端不能继续显示在途题，直接给已结束卡片。
        last = execute_query_one(
            "SELECT * FROM class_ladder_runs WHERE session_id=? AND status IN ('win','lost','timeout') "
            "ORDER BY id DESC LIMIT 1", (int(session["id"]),),
        )
        state = {**state, "phase": "ended", "run": None, "reveal": None}
        if last and isinstance(overlay, dict) and int(overlay.get("run_id") or 0) == int(last.get("id") or 0):
            state = {**state, "phase": "finished", "reveal": overlay}
    elif state.get("phase") == "idle":
        last = execute_query_one(
            "SELECT * FROM class_ladder_runs WHERE session_id=? AND status IN ('win','lost','timeout') "
            "ORDER BY id DESC LIMIT 1", (int(session["id"]),),
        )
        if last:
            last_answers = _decode(last.get("answers"), [])
            la = last_answers[-1] if last_answers else {}
            lv = int(la.get("level") or last.get("reached_level") or 0)
            fin = _ladder_reveal_overlay(
                last, session, level=lv, selected=str(la.get("selected") or ""),
                correct_answer=str(la.get("correct_answer") or ""),
                correct=bool(la.get("correct")), score=int(la.get("score") or 0),
                timeout=bool(la.get("timeout")), until=None,
            )
            state = {**state, "phase": "finished", "reveal": fin}
    state = {**state, "ended": True}
    return state


async def _ai_lifeline(kind: str, snap: dict, username: str) -> dict:
    """连线 / 群策群力：复用 prompts/quest.py 的锦囊提示词。"""
    from backend.api.ai_service import call_ai_async
    from backend.api.chat_router import get_api_keys
    from backend.prompts.quest import AUDIENCE_VOTE_PROMPT, PHONE_FRIEND_PROMPT

    api_key, _ = get_api_keys(username)
    if not api_key:
        raise HTTPException(status_code=400, detail="未配置 API Key，无法使用该锦囊")

    opts = _options_to_dict(snap.get("options") or [], snap.get("question_type") or "single")
    qtext = snap.get("question_text") or ""
    fill = dict(question=qtext, option_a=opts.get("A", ""), option_b=opts.get("B", ""),
                option_c=opts.get("C", ""), option_d=opts.get("D", ""))
    if kind == "phone_friend":
        text = await call_ai_async(PHONE_FRIEND_PROMPT.format(**fill), api_key)
        return {"advice": str(text or "").strip().strip('"').strip("'")[:200]}
    text = await call_ai_async(AUDIENCE_VOTE_PROMPT.format(**fill), api_key, json_mode=True)
    try:
        from backend.ai_json import try_parse
        data = try_parse(text) or {}
    except Exception:
        data = {}
    votes = data.get("votes") if isinstance(data, dict) else None
    if not isinstance(votes, dict) or not votes:
        votes = {"A": 25, "B": 25, "C": 25, "D": 25}
    out: dict[str, int] = {}
    for k in ("A", "B", "C", "D"):
        try:
            out[k] = max(0, int(votes.get(k, 0) or 0))
        except (TypeError, ValueError):
            out[k] = 0
    return {"votes": out}


def _norm_topics(raw: Any) -> list[str]:
    """知识点参数 → 名称列表。

    真源在 backend.question_select.parse_kp_topics：默认**整串当一个知识点名**
    （名称本身可以含顿号，全库 215 个里有 19 个），只有每一段都能在全库命中知识点名
    时，才认定那是多个名称拼起来的串。旧实现按 `[、,，;；\s]+` 无脑拆，
    会把「技术与人、社会、自然的关系」切成三段，名称在请求里就丢了。
    """
    from backend.question_select import parse_kp_topics
    return parse_kp_topics(raw)[0]


# ── API ──


@router.get("/config", summary="课堂闯关配置（阶梯/锦囊/皮肤/计时）")
async def ladder_config(request: Request):
    get_current_user(request)
    return {
        "ai_enabled": _ai_enabled_by_admin(),
        "default_skin": _default_skin(),
        "skins": [
            {"value": "star", "label": "星海紫金", "light": False},
            {"value": "cyber", "label": "赛博霓虹", "light": False},
            {"value": "academy", "label": "学院蓝", "light": False},
            {"value": "classic", "label": "复古金色", "light": False},
            {"value": "cloud", "label": "云白课堂", "light": True},
            {"value": "sunrise", "label": "暖阳米", "light": True},
            {"value": "mint", "label": "薄荷清", "light": True},
        ],
        "ladder": [
            {"level": i, "score": _level_score(i), "difficulty": _difficulty_of_level(i),
             "safe": i in SAFE_LEVELS}
            for i in range(1, MAX_LEVELS + 1)
        ],
        "full_score": TOTAL_FULL_SCORE,
        "max_levels": MAX_LEVELS,
        "safe_levels": list(SAFE_LEVELS),
        "lifelines": [
            {"type": k, "name": LIFELINE_NAMES[k], "discount": v,
             "default": k in DEFAULT_LIFELINES}
            for k, v in _ALL_LIFELINE_DISCOUNT.items()
        ],
        "default_lifelines": list(DEFAULT_LIFELINES),
        "max_lifelines": MAX_LIFELINES,
        "sound_enabled": _sound_enabled_by_admin(),
        "question_types": [
            {"value": "single", "label": "单选题"},
            {"value": "true_false", "label": "判断题"},
        ],
        "time_limits": [60, 90, 120],
        "default_time_limit": DEFAULT_TIME_LIMIT,
        "default_pool_size": DEFAULT_POOL_SIZE,
    }


@router.post("/session", summary="（重）开一场闯关")
async def open_session(request: Request):
    user = get_current_user(request)
    body = await request.json()
    teacher, grade, cls = _scope_from_request(request, user, body)

    subject = str(body.get("subject") or "").strip()
    topics = _norm_topics(body.get("topics") if body.get("topics") else body.get("topic"))
    topic = "、".join(topics)          # 展示串：投屏范围标签、战报标题都读它
    skin = str(body.get("skin") or "")

    # 结束上一场（同一老师同一班级）
    old = _load_active_session(teacher, grade, cls)
    if old:
        # 重开一场即旧场次下线：学生端不保留上一场直播（新场次也未自动开播）。
        clive.stop_session_channel(clive.ACTIVITY_LADDER, int(old["id"]))
        execute_insert_update("UPDATE class_ladder_sessions SET status='ended', updated_at=? WHERE id=?",
                              (_now(), old["id"]))

    # 学科、知识点都留空＝整库随机：题池按关卡难度分桶，走 question_select 的
    # no_kp_constraint 分支，关卡曲线不会塌。AI 补题则必须有主题——没主题无从下手，
    # 生成的题也挂不上知识点边（等于往题库塞脏数据），所以 ai_enabled 按 topic 兜住，
    # 不依赖前端把开关置灰。
    session = _create_session(
        teacher, grade, cls,
        subject=subject, topic=topic, topics=topics,
        ai_enabled=bool(body.get("allow_ai")) and bool(topic),
        question_type="true_false" if body.get("question_type") == "true_false" else "single",
        time_limit_sec=_as_time_limit(body.get("time_limit_sec")),
        pool_size=int(body.get("pool_size") or DEFAULT_POOL_SIZE),
        safe_mode=int(body.get("safe_mode") or 0),
        skin=skin or _default_skin(),
        lifelines=body.get("lifelines"),
    )
    return _session_dict(session, grade, cls)


@router.get("/session", summary="查看当前场次（无则 null）")
async def current_session(request: Request):
    user = get_current_user(request)
    teacher, grade, cls = _scope_from_request(request, user, dict(request.query_params))
    session = _load_active_session(teacher, grade, cls)
    return {"session": _session_dict(session, grade, cls) if session else None}


@router.post("/session/pool", summary="生成/补齐题池（题库优先，缺口 AI 补）")
async def build_pool(request: Request):
    user = get_current_user(request)
    body = await request.json()
    teacher, grade, cls = _scope_from_request(request, user, body)
    session = _load_active_session(teacher, grade, cls)
    if not session:
        raise HTTPException(status_code=404, detail="请先开一场")
    result = await _build_pool(session, username=user["username"], grade=grade, cls=cls)
    session["build_note"] = "；".join(result.get("notes") or [])[:300]
    _save_session(session)
    session = execute_query_one("SELECT * FROM class_ladder_sessions WHERE id=?", (session["id"],)) or session
    return {"added": result.get("added", 0), "notes": result.get("notes") or [],
            "session": _session_dict(session, grade, cls)}


@router.post("/session/end", summary="结束本场")
async def end_session(request: Request):
    user = get_current_user(request)
    body = await request.json()
    teacher, grade, cls = _scope_from_request(request, user, body)
    session = _load_active_session(teacher, grade, cls)
    if not session:
        return {"success": True, "session": None}
    # 若正在向学生端同步：冻结当前结果 45 秒给学生看完，再自动下线。
    _final = _ladder_end_frozen_state(session)
    clive.finalize_channel(clive.ACTIVITY_LADDER, int(session["id"]), _final)
    execute_insert_update("UPDATE class_ladder_sessions SET status='ended', updated_at=? WHERE id=?",
                          (_now(), session["id"]))
    return {"success": True, "session_id": session["id"]}


#: 终态局（参与「最高分 / 平均到达关卡 / 发放积分」等统计口径）—— 进行中(playing)、中断(aborted) 不算
_FINAL_RUN_STATUS = ("win", "lost", "timeout")


def _session_list_item(r: dict) -> dict:
    """历史场次列表的一行（老字段名一个不改，只新增）。"""
    return {
        "session_id": r.get("id"),
        "teacher": r.get("teacher_username") or "",
        "grade": r.get("grade") or "",
        "class": r.get("class_name") or "",
        "subject": r.get("subject") or "",
        "topic": r.get("topic") or "",
        "topics": _topics_of(r),
        "status": r.get("status") or "",
        "runs": int(r.get("runs") or 0),
        "participants": int(r.get("participants") or 0),
        "best_score": int(r.get("best_score") or 0),
        "avg_level": round(float(r.get("avg_level") or 0), 2),
        "points_total": int(r.get("points_total") or 0),
        "pool_total": int(r.get("pool_total") or 0),
        "created_at": r.get("created_at") or "",
        "updated_at": r.get("updated_at") or "",
    }


@router.get("/sessions", summary="历史场次列表（分页/筛选/排序；教师的看自己，管理员看全部）")
async def list_sessions(
    request: Request,
    limit: int = 0,
    page: int = 0,
    page_size: int = 20,
    grade: str = "",
    cls: str = Query("", alias="class"),
    subject: str = "",
    status: str = "",
    teacher: str = "",
    date_from: str = "",
    date_to: str = "",
    keyword: str = "",
    only_with_runs: int = 0,
    sort: str = "time_desc",
):
    """课堂闯关 · 活动记录列表（2026-12-25 起）。

    兼容旧口径：不传 page 时按老行为（limit≤200，total = 本页条数）。
    传 page 时服务端分页，返回 total。聚合改成一条 LEFT JOIN SQL，替掉原来每场一条的 N+1。
    """
    user = get_current_user(request)
    is_admin = user.get("role") == ROLE_ADMIN

    where = ["1=1"]
    params: list[Any] = []
    if not is_admin:
        # 教师只能看自己发起的场次（与删除权限同口径）；teacher 过滤只对管理员生效
        where.append("s.teacher_username=?")
        params.append(user["username"])
    elif teacher:
        where.append("s.teacher_username=?")
        params.append(teacher)
    if grade:
        where.append("s.grade=?")
        params.append(grade)
    if cls:
        where.append("s.class_name=?")
        params.append(cls)
    if subject:
        where.append("s.subject LIKE ?")
        params.append(f"%{subject}%")
    if status in ("ready", "ended"):
        where.append("s.status=?")
        params.append(status)
    if date_from:
        where.append("s.created_at>=?")
        params.append(f"{str(date_from)[:10]} 00:00:00")
    if date_to:
        where.append("s.created_at<=?")
        params.append(f"{str(date_to)[:10]} 23:59:59")
    if keyword:
        like = f"%{keyword}%"
        where.append("(s.topic LIKE ? OR s.subject LIKE ? OR s.class_name LIKE ? OR s.teacher_username LIKE ?"
                     " OR IFNULL(s.topics,'') LIKE ?)")
        params.extend([like, like, like, like, like])
    if only_with_runs:
        where.append("EXISTS (SELECT 1 FROM class_ladder_runs r WHERE r.session_id = s.id)")
    where_sql = " AND ".join(where)

    order_sql = {
        "score_desc": "best_score DESC, s.id DESC",
        "runs_desc": "runs DESC, s.id DESC",
    }.get(str(sort or ""), "s.id DESC")

    final_in = "','".join(_FINAL_RUN_STATUS)
    agg_sql = (
        "SELECT s.id, s.teacher_username, s.grade, s.class_name, s.subject, s.topic, s.topics, "
        "s.status, s.created_at, s.updated_at, "
        "COALESCE(a.runs, 0) AS runs, COALESCE(a.participants, 0) AS participants, "
        "COALESCE(a.best_score, 0) AS best_score, COALESCE(a.avg_level, 0) AS avg_level, "
        "COALESCE(a.points_total, 0) AS points_total, COALESCE(p.pool_total, 0) AS pool_total "
        "FROM class_ladder_sessions s "
        "LEFT JOIN ("
        "  SELECT session_id, COUNT(*) AS runs, "
        "   COUNT(DISTINCT CASE WHEN IFNULL(student_username,'')<>'' THEN student_username "
        "                       ELSE 'NAME:' || IFNULL(student_name,'') END) AS participants, "
        f"   COALESCE(MAX(CASE WHEN status IN ('{final_in}') THEN ladder_score END), 0) AS best_score, "
        f"   COALESCE(AVG(CASE WHEN status IN ('{final_in}') THEN reached_level END), 0) AS avg_level, "
        f"   COALESCE(SUM(CASE WHEN status IN ('{final_in}') THEN points_awarded END), 0) AS points_total "
        "  FROM class_ladder_runs GROUP BY session_id"
        ") a ON a.session_id = s.id "
        "LEFT JOIN (SELECT session_id, COUNT(*) AS pool_total FROM class_ladder_pool GROUP BY session_id) p "
        "  ON p.session_id = s.id "
        f"WHERE {where_sql} ORDER BY {order_sql} LIMIT ? OFFSET ?"
    )

    if not page:
        n = max(1, min(int(limit or 50), 200))
        rows = execute_query_dict(agg_sql, tuple(params) + (n, 0)) or []
        return {"sessions": [_session_list_item(r) for r in rows], "total": len(rows)}

    page = max(1, int(page))
    page_size = max(1, min(int(page_size or 20), 100))
    cnt = execute_query_one(
        f"SELECT COUNT(*) AS c FROM class_ladder_sessions s WHERE {where_sql}", tuple(params)) or {}
    total = int(cnt.get("c") or 0)
    rows = execute_query_dict(agg_sql, tuple(params) + (page_size, (page - 1) * page_size)) or []
    return {"sessions": [_session_list_item(r) for r in rows], "total": total,
            "page": page, "page_size": page_size}


def _delete_session_rows(session_id: int) -> tuple[int, int]:
    """删一场的四张表，返回 (局数, 题池数)。

    顺序有讲究：台账要排在删局之前清 —— 它的条件靠子查询 class_ladder_runs 找本场的局，
    局先没了就一行也匹配不上（与 activity_reset.py 的注释同一条经验）。
    """
    runs_n = int((execute_query_one(
        "SELECT COUNT(*) AS n FROM class_ladder_runs WHERE session_id=?", (session_id,)) or {}).get("n") or 0)
    pool_n = int((execute_query_one(
        "SELECT COUNT(*) AS n FROM class_ladder_pool WHERE session_id=?", (session_id,)) or {}).get("n") or 0)
    execute_insert_update("DELETE FROM class_ladder_pool WHERE session_id=?", (session_id,))
    execute_insert_update(
        "DELETE FROM pick_ledger WHERE activity='class_ladder' AND ref_table='class_ladder_runs'"
        " AND ref_id IN (SELECT id FROM class_ladder_runs WHERE session_id=?)", (session_id,))
    execute_insert_update("DELETE FROM class_ladder_runs WHERE session_id=?", (session_id,))
    execute_insert_update("DELETE FROM class_ladder_sessions WHERE id=?", (session_id,))
    return runs_n, pool_n


@router.delete("/session/{session_id}", summary="删除一场（连同题池与局）")
async def delete_session(session_id: int, request: Request):
    user = get_current_user(request)
    row = execute_query_one("SELECT * FROM class_ladder_sessions WHERE id=?", (session_id,))
    if not row:
        raise HTTPException(status_code=404, detail="场次不存在")
    if user.get("role") != ROLE_ADMIN and row.get("teacher_username") != user["username"]:
        raise HTTPException(status_code=403, detail="无权删除该场次")
    runs_n, pool_n = _delete_session_rows(int(session_id))
    logger.info(f"[课堂闯关] {user['username']} 删除场次 #{session_id}（{runs_n} 局 / {pool_n} 题池）")
    # deleted 为 2026-12-25 新增（只增不改）：口径 = 只删记录，已发课堂积分/参与分不撤回
    return {"success": True, "deleted": {"runs": runs_n, "pool": pool_n}}


@router.post("/sessions/batch-delete", summary="批量删除场次记录（连同题池、局与抽人台账；不回退积分）")
async def batch_delete_sessions(request: Request):
    """活动记录页多选批量删除。

    · 先把权限一次校验完再动库：非管理员只要选中了别人的场次，整单 403（不留「删了一半」）
    · 不存在 / 已被别人删掉的 id 跳过（幂等）；一次最多 200 场
    · 口径与单删一致：只删记录（场次 + 题池 + 局 + 台账行），已发课堂积分 / 参与分不撤回
    """
    user = get_current_user(request)
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001 — 非 JSON 请求体给 400，别冒 500
        raise HTTPException(status_code=400, detail="请选择要删除的场次")
    raw = body.get("session_ids") if isinstance(body, dict) else None
    if not isinstance(raw, (list, tuple)):
        raise HTTPException(status_code=400, detail="请选择要删除的场次")
    ids: list[int] = []
    for x in raw:
        try:
            v = int(x)
        except (TypeError, ValueError):
            continue
        if v > 0 and v not in ids:
            ids.append(v)
    if not ids:
        raise HTTPException(status_code=400, detail="请选择要删除的场次")
    if len(ids) > 200:
        raise HTTPException(status_code=400, detail="一次最多删除 200 场")

    ph = ",".join("?" for _ in ids)
    rows = execute_query_dict(
        f"SELECT id, teacher_username FROM class_ladder_sessions WHERE id IN ({ph})", tuple(ids)) or []
    found = {int(r["id"]): r for r in rows}
    if user.get("role") != ROLE_ADMIN:
        for r in rows:
            if r.get("teacher_username") != user.get("username"):
                raise HTTPException(status_code=403, detail="无权删除所选场次")

    runs_total = pool_total = 0
    for sid in ids:
        if sid in found:
            r_n, p_n = _delete_session_rows(sid)
            runs_total += r_n
            pool_total += p_n
    deleted = len(found)
    if deleted:
        logger.info(f"[课堂闯关] {user['username']} 批量删除 {deleted} 场（{runs_total} 局 / {pool_total} 题池）ids={ids}")
    return {"success": True, "deleted": {"sessions": deleted, "runs": runs_total, "pool": pool_total}}


@router.post("/run", summary="开新一局（抽人 + 取 15 题）")
async def open_run(request: Request):
    user = get_current_user(request)
    body = await request.json()
    teacher, grade, cls = _scope_from_request(request, user, body)
    session = _load_active_session(teacher, grade, cls)
    if not session:
        raise HTTPException(status_code=404, detail="请先开一场")

    stats = _pool_stats(session["id"])
    if stats["total"] <= 0:
        raise HTTPException(status_code=404, detail="题池为空，请先生成题目")

    students = _load_students(grade)
    names = [s["name"] for s in students if s.get("class") == cls]
    if not names:
        raise HTTPException(status_code=404, detail="该班级暂无学生名单")

    # 在途局守卫：默认拒绝重复抽取（409 结构化），前端弹窗选「继续旧局 / 终止再抽」；
    # force=true 时把旧局按已答内容结算（lost），保持与"结束本场终止在途局"同一口径。
    playing = execute_query_one(
        "SELECT * FROM class_ladder_runs WHERE session_id=? AND status='playing' "
        "ORDER BY id DESC LIMIT 1",
        (session["id"],),
    )
    if playing and not body.get("force"):
        raise HTTPException(status_code=409, detail={
            "code": "run_in_progress",
            "run_id": int(playing["id"]),
            "student": playing.get("student_name") or "",
            "level": _current_level(playing),
            "message": "已有进行中的一局",
        })
    if playing:
        playing["status"] = "lost"
        playing["ended_at"] = _now()
        _settle_run(playing, session)
        _save_run(playing)

    picked = _pick_student_for(session)
    if not picked:
        raise HTTPException(status_code=404, detail="没有可抽取的学生")

    snaps = _snapshot_questions(session["id"])
    if not snaps:
        raise HTTPException(status_code=404, detail="题池为空，请先生成题目")

    now = _now()
    run_id = execute_insert_update(
        "INSERT INTO class_ladder_runs "
        "(session_id, student_name, student_username, status, reached_level, correct_count, "
        " ladder_score, points_awarded, lifelines_used, lifeline_by_level, questions, answers, "
        " created_at, ended_at, level_served_at) "
        "VALUES (?, ?, ?, 'playing', 0, 0, 0, 0, '[]', '{}', ?, '[]', ?, NULL, ?)",
        (session["id"], picked["name"], picked["username"],
         json.dumps(snaps, ensure_ascii=False), now, time.time()),
    )
    # 台账那行指回本局，点名管理的抽人记录能一键跳到关卡明细
    pick_engine.attach_ref(pick_id=picked["pick_id"], ref_table="class_ladder_runs", ref_id=int(run_id or 0))
    # 新一局开始：清掉上一局的揭晓/结算 overlay；学端下一次轮询即可看到新选手与新题。
    clive.update_live_state(clive.ACTIVITY_LADDER, int(session["id"]), {"overlay": None})
    run = _get_run(run_id) or {}
    return {"run": _run_public(run, session),
            "covered": picked["covered"], "round_no": picked["round_no"],
            "total": picked["total"], "pick_id": picked["pick_id"]}


@router.get("/run/current", summary="当前在途局（页面刷新后恢复用）")
async def current_run(request: Request):
    user = get_current_user(request)
    teacher, grade, cls = _scope_from_request(request, user, dict(request.query_params))
    session = _load_active_session(teacher, grade, cls)
    if not session:
        return {"run": None}
    playing = execute_query_one(
        "SELECT * FROM class_ladder_runs WHERE session_id=? AND status='playing' "
        "ORDER BY id DESC LIMIT 1",
        (session["id"],),
    )
    if not playing:
        return {"run": None}
    return {"run": _run_public(playing, session)}


@router.get("/run/{run_id}", summary="本局状态（含当前关题面，不含答案）")
async def get_run(run_id: int, request: Request):
    user = get_current_user(request)
    run, session = _run_and_session(run_id, user)
    return {"run": _run_public(run, session)}


async def _apply_answer(run_id: int, user: dict, body: dict) -> dict:
    run, session = _run_and_session(run_id, user)
    if run.get("status") != "playing":
        raise HTTPException(status_code=400, detail="本局已结束")

    level = int(body.get("level") or 0)
    if level != _current_level(run):
        raise HTTPException(status_code=400, detail="关卡不匹配，请刷新后重试")
    snaps = _decode(run.get("questions"), [])
    snap = next((s for s in snaps if int(s.get("level") or 0) == level), None)
    if not snap:
        raise HTTPException(status_code=404, detail="题目不存在")

    selected = str(body.get("selected") or "").strip()
    correct_answer = str(snap.get("correct_answer") or "").strip()
    # 计时真值在服务器：超时提交/迟到作答一律以 level_served_at 为准（旧版计时全在浏览器，
    # 刷新即可无限续命，time_spent 也是客户端随口上报）。
    served = float(run.get("level_served_at") or 0)
    tlimit = _as_time_limit(session.get("time_limit_sec"))
    elapsed = round(max(0.0, time.time() - served), 1) if served > 0 else 0.0
    is_timeout = str(body.get("reason") or "") == "timeout"
    if served > 0 and tlimit > 0 and elapsed > tlimit + 3:
        is_timeout = True
    from backend.answer_norm import answers_equal  # 统一判分口径（判断题/字母选项）
    ok = (not is_timeout) and bool(selected) and answers_equal(
        selected, correct_answer, snap.get("options"), str(snap.get("question_type") or ""))
    lby = _decode(run.get("lifeline_by_level"), {})
    lifelines = list(lby.get(str(level), []))
    score = _score_with_lifelines(level, lifelines) if ok else 0

    answers = _decode(run.get("answers"), [])
    answers.append({"level": level, "selected": "" if is_timeout else selected,
                    "correct_answer": correct_answer, "correct": ok, "score": score,
                    "lifeline": lifelines,
                    "time_spent": min(elapsed, float(tlimit)) if tlimit > 0 else elapsed,
                    "timeout": is_timeout, "question_id": snap.get("question_id")})
    run["answers"] = answers
    run["reached_level"] = level

    if ok and level < MAX_LEVELS:
        run["level_served_at"] = time.time()
        run["correct_count"] = sum(1 for a in answers if a.get("correct"))
        if run.get("student_name"):
            # 过关回升权重（与点名标对、抽问答对加的是同一份班级权重）
            pick_engine.bonus_for_correct(grade=session.get("grade") or "",
                                          cls=session.get("class_name") or "",
                                          student=run["student_name"],
                                          student_key=str(run.get("student_username") or ""))
    else:
        run["status"] = "win" if ok else ("timeout" if is_timeout else "lost")
        run["ended_at"] = _now()
        _settle_run(run, session)
    _save_run(run)

    # 学生端直播：把本题揭晓推出去。答对且未结束 → overlay 只停留 reveal_ms；
    # 答错/超时/通关 → finished，保留到老师开下一局或结束本场。
    hold_ms = clive.clamp_int(body.get("reveal_ms"), 0, 600000, 2000)
    overlay_until = (time.time() + hold_ms / 1000.0) if run.get("status") == "playing" else None
    overlay = _ladder_reveal_overlay(
        run, session, level=level, selected=selected, correct_answer=correct_answer,
        correct=ok, score=score, timeout=is_timeout, until=overlay_until,
    )
    clive.update_live_state(clive.ACTIVITY_LADDER, int(session["id"]), {"overlay": overlay})

    return {
        "correct": ok,
        "correct_answer": correct_answer,
        "selected": "" if is_timeout else selected,
        "score_added": score,
        "run": _run_public(run, session),
    }


@router.post("/run/{run_id}/answer", summary="提交本关作答（服务端判定）")
async def answer_run(run_id: int, request: Request):
    user = get_current_user(request)
    body = await request.json()
    return await _apply_answer(run_id, user, body)


@router.post("/run/{run_id}/timeout", summary="超时提交（=答错终止）")
async def timeout_run(run_id: int, request: Request):
    user = get_current_user(request)
    body = await request.json()
    body["reason"] = "timeout"
    body["selected"] = ""
    return await _apply_answer(run_id, user, body)


@router.post("/run/{run_id}/lifeline", summary="使用锦囊")
async def use_lifeline(run_id: int, request: Request):
    user = get_current_user(request)
    body = await request.json()
    run, session = _run_and_session(run_id, user)
    if run.get("status") != "playing":
        raise HTTPException(status_code=400, detail="本局已结束")
    kind = str(body.get("type") or "")
    if kind not in _session_lifelines(session):
        raise HTTPException(status_code=400, detail="无效的锦囊类型")
    used = _decode(run.get("lifelines_used"), [])
    if kind in used:
        raise HTTPException(status_code=400, detail="该锦囊本局已使用过")

    level = _current_level(run)
    snaps = _decode(run.get("questions"), [])
    snap = next((s for s in snaps if int(s.get("level") or 0) == level), None)
    if not snap:
        raise HTTPException(status_code=404, detail="题目不存在")

    qtype = snap.get("question_type") or "single"
    opts = snap.get("options") or []
    keys = [_option_key(o, i, qtype) for i, o in enumerate(opts)]

    # 「现场表决」：老师录入各选项举手人数 —— 先校验，别把锦囊白烧掉
    counts: dict[str, int] = {}
    if kind == "class_vote":
        raw = body.get("votes") or {}
        for k in keys:
            try:
                counts[k] = max(0, int((raw or {}).get(k, 0) or 0))
            except (TypeError, ValueError):
                counts[k] = 0
        if sum(counts.values()) <= 0:
            raise HTTPException(status_code=400, detail="请先填写各选项的举手人数")

    lby = _decode(run.get("lifeline_by_level"), {})
    lby.setdefault(str(level), []).append(kind)
    run["lifeline_by_level"] = lby
    run["lifelines_used"] = used + [kind]
    _save_run(run)

    result: dict[str, Any] = {
        "type": kind, "success": True,
        "score_after": _score_with_lifelines(level, lby[str(level)]),
    }
    if kind == "remove_one":
        wrong = [k for k in keys if k.upper() != str(snap.get("correct_answer") or "").strip().upper()]
        if wrong:
            result["removed"] = random.choice(wrong)
    elif kind == "class_vote":
        total = sum(counts.values())
        result["counts"] = counts
        result["votes"] = {k: round(v * 100 / total) for k, v in counts.items()}
        result["total_voters"] = total
    elif kind == "helper":
        # 名册与权重都由引擎取，这里只需要"排除本局在台学生"
        helper = _pick_student_for(session, exclude=run.get("student_name") or "")
        if not helper:
            raise HTTPException(status_code=404, detail="该班级暂无学生名单")
        result["student"] = helper["name"]
        result["student_username"] = helper["username"]
        # 军师只是被叫起来帮忙，不答题：台账里当场定性，不留"待作答"的行
        pick_engine.finish(grade=session.get("grade") or "", cls=session.get("class_name") or "",
                           activity=pick_engine.ACT_LADDER, student=helper["name"],
                           result="helper", points=0, pick_id=helper["pick_id"],
                           ref_table="class_ladder_runs", ref_id=int(run.get("id") or 0),
                           note="请军师", teacher=session.get("teacher_username") or "")
    else:
        result.update(await _ai_lifeline(kind, snap, user["username"]))
    return result


# ── 活动记录（2026-12-25）：一场 = 摘要 + 统计 + 红榜 + 每局逐关 ──


def _duration_sec(start: Any, end: Any) -> int | None:
    """单局用时（秒）= ended_at - created_at；缺一端（进行中）返回 None。"""
    a, b = str(start or "").strip(), str(end or "").strip()
    if not a or not b:
        return None
    try:
        t0 = datetime.strptime(a[:19], "%Y-%m-%d %H:%M:%S")
        t1 = datetime.strptime(b[:19], "%Y-%m-%d %H:%M:%S")
    except ValueError:
        return None
    return max(0, int((t1 - t0).total_seconds()))


def _build_run_detail(run: dict) -> list[dict]:
    """一局的逐关明细。单局结算接口 / 本场战报 / 场次记录详情共用这一份，口径只有一处。"""
    snaps = {int(s.get("level") or 0): s for s in _decode(run.get("questions"), [])}
    detail = []
    for a in _decode(run.get("answers"), []):
        lv = int(a.get("level") or 0)
        s = snaps.get(lv, {})
        detail.append({
            "level": a.get("level"), "correct": bool(a.get("correct")),
            "timeout": bool(a.get("timeout")),
            "selected": a.get("selected") or "", "correct_answer": a.get("correct_answer") or "",
            "score": int(a.get("score") or 0), "lifeline": a.get("lifeline") or [],
            "time_spent": a.get("time_spent") or 0,
            "difficulty": _difficulty_of_level(lv) if lv else "",
            "question": s.get("question_text") or "", "options": s.get("options") or [],
            "explanation": s.get("explanation") or "", "source": s.get("source") or "",
            "svg_content": s.get("svg_content") or "", "has_svg": int(s.get("has_svg") or 0),
            "media_files": s.get("media_files") or "",
            "media_placeholders": s.get("media_placeholders") or "",
        })
    return detail


def _run_brief(run: dict) -> dict:
    """一局在记录页的摘要行（红榜 + 每局明细共用；红榜行沿用老字段名 student_name/id）。"""
    status = run.get("status") or "playing"
    answers = _decode(run.get("answers"), [])
    running = sum(int(a.get("score") or 0) for a in answers if a.get("correct"))
    finalized = status in _FINAL_RUN_STATUS          # 已结算：读库里的分；否则读当前累计分
    return {
        "id": int(run.get("id") or 0),
        "run_id": int(run.get("id") or 0),
        "student_name": run.get("student_name") or "",
        "student": run.get("student_name") or "",
        "student_username": run.get("student_username") or "",
        "status": status,
        "reached_level": int(run.get("reached_level") or 0),
        "correct_count": int(run.get("correct_count") or 0),
        "ladder_score": int(run.get("ladder_score") or 0) if finalized else running,
        "points_awarded": int(run.get("points_awarded") or 0) if finalized else 0,
        "lifelines_used": _decode(run.get("lifelines_used"), []),
        "answered": len(answers),
        "created_at": run.get("created_at") or "",
        "ended_at": run.get("ended_at") or "",
        "duration_sec": _duration_sec(run.get("created_at"), run.get("ended_at")),
    }


def _build_session_detail(session: dict, grade: str = "", cls: str = "") -> dict:
    """一场课堂闯关的全部记录。

    原先只给「在途场次」的 /session/report 也改调这里 —— 结束后的场次走
    GET /session/{id} 拿到的结构与战报完全一致，记录页与投屏页共用同一套渲染。
    """
    sid = int(session["id"])
    rows = execute_query_dict(
        "SELECT * FROM class_ladder_runs WHERE session_id=? ORDER BY id ASC", (sid,)) or []
    briefs = [_run_brief(r) for r in rows]
    # 场次已结束、可这局还停在 playing：不是「还在进行」，是老师关页/换场没结算的「中断」
    ended = (session.get("status") or "") != "ready"
    for b in briefs:
        b["is_stale"] = bool(ended and b["status"] == "playing")

    runs = []
    for r, b in zip(rows, briefs):
        item = dict(b)
        item["detail"] = _build_run_detail(r)
        runs.append(item)                                    # 每局明细：按时间先后

    board = []
    for i, b in enumerate(sorted(briefs, key=lambda x: (-x["ladder_score"], -x["correct_count"], x["run_id"]))):
        row = dict(b)
        row["rank"] = i + 1
        board.append(row)                                    # 红榜：按阶梯分→答对数→先后

    # 与列表 SQL 同一口径：只算已结算局（win/lost/timeout）；中断(aborted)与进行中(playing)不进平均/最高/积分
    final = [b for b in briefs if b["status"] in _FINAL_RUN_STATUS]
    answered = correct_n = 0
    for r in rows:
        for a in _decode(r.get("answers"), []):
            answered += 1
            if a.get("correct"):
                correct_n += 1

    stats = {
        "runs": len(briefs),
        "participants": len({(b["student_username"] or "").strip() or ("NAME:" + b["student_name"].strip())
                             for b in briefs}),
        "best_score": max([b["ladder_score"] for b in final], default=0),
        "avg_level": round(sum(b["reached_level"] for b in final) / len(final), 2) if final else 0,
        "points_total": sum(b["points_awarded"] for b in final),
        "answered": answered,
        "accuracy": round(correct_n / answered, 4) if answered else 0,
        "win": sum(1 for b in briefs if b["status"] == "win"),
        "aborted": sum(1 for b in briefs if b["status"] == "aborted"),
        "playing": sum(1 for b in briefs if b["status"] == "playing"),
    }
    session_view = _session_dict(session, grade or (session.get("grade") or ""),
                                 cls or (session.get("class_name") or ""))
    # 记录页要展示「谁发起的 / 最后更新时间」：_session_dict 本来是给投屏页用的没带，这里只补在详情视图上
    session_view["teacher"] = session.get("teacher_username") or ""
    session_view["updated_at"] = session.get("updated_at") or ""
    return {"session": session_view, "stats": stats, "board": board, "runs": runs}


@router.get("/run/{run_id}/result", summary="本局结算（逐关明细 + 解析复盘）")
async def run_result(run_id: int, request: Request):
    user = get_current_user(request)
    run, session = _run_and_session(run_id, user)
    if run.get("status") == "playing":
        raise HTTPException(status_code=400, detail="本局尚未结束")
    return {"run": _run_public(run, session, with_question=False), "detail": _build_run_detail(run)}


@router.get("/board", summary="本场红榜")
async def board(request: Request, limit: int = 20):
    user = get_current_user(request)
    teacher, grade, cls = _scope_from_request(request, user, dict(request.query_params))
    session = _load_active_session(teacher, grade, cls)
    if not session:
        return {"session": None, "rows": [], "best": None}
    rows = execute_query_dict(
        "SELECT id, student_name, status, reached_level, correct_count, ladder_score, created_at "
        "FROM class_ladder_runs WHERE session_id=? "
        "ORDER BY ladder_score DESC, correct_count DESC, id ASC LIMIT ?",
        (session["id"], max(1, min(int(limit or 20), 100))),
    )
    best = rows[0] if rows else None
    return {"session": _session_dict(session, grade, cls), "rows": rows, "best": best}


@router.get("/records", summary="本场流水（最近的在前）")
async def records(request: Request, limit: int = 50):
    user = get_current_user(request)
    teacher, grade, cls = _scope_from_request(request, user, dict(request.query_params))
    session = _load_active_session(teacher, grade, cls)
    if not session:
        return {"session": None, "records": []}
    rows = execute_query_dict(
        "SELECT id, student_name, status, reached_level, correct_count, ladder_score, "
        "points_awarded, lifelines_used, created_at, ended_at FROM class_ladder_runs "
        "WHERE session_id=? ORDER BY id DESC LIMIT ?",
        (session["id"], max(1, min(int(limit or 50), 200))),
    )
    for r in rows:
        r["lifelines_used"] = _decode(r.get("lifelines_used"), [])
    return {"session": _session_dict(session, grade, cls), "records": rows}

@router.post("/session/pool/async", summary="后台生成/补齐题池（带进度，AI 补题时不阻塞）")
async def build_pool_async(request: Request):
    """与 /session/pool 同一条取题链路，但放到后台任务里跑，前端轮询进度。

    题库充足时它和同步版一样快；只有 AI 补题时才体现出"页面不卡"的价值。
    """
    user = get_current_user(request)
    body = await request.json()
    teacher, grade, cls = _scope_from_request(request, user, body)
    session = _load_active_session(teacher, grade, cls)
    if not session:
        raise HTTPException(status_code=404, detail="请先开一场")
    sid = int(session["id"])

    async def _job() -> dict:
        from backend.ai_task_manager import report_progress
        cur = execute_query_one("SELECT * FROM class_ladder_sessions WHERE id=?", (sid,))
        if not cur:
            return {"added": 0, "notes": ["场次已不存在"]}
        report_progress(phase="pool", done=0, total=1, message="开始取题")
        res = await _build_pool(cur, username=user["username"], grade=grade, cls=cls)
        cur["build_note"] = "；".join(res.get("notes") or [])[:300]
        _save_session(cur)
        report_progress(phase="pool", done=1, total=1, message="取题完成")
        return {"added": res.get("added", 0), "notes": res.get("notes") or []}

    from backend.ai_task_manager import TooManyAITasks, task_manager
    try:
        task_id = await task_manager.create_task(
            description=f"课堂闯关 取题：{session.get('topic') or (grade + cls)}",
            coro_factory=_job, owner_username=user["username"],
            dedupe_key=f"class-ladder-pool:{sid}", reuse_completed=False, max_concurrent=3)
    except TooManyAITasks as e:
        raise HTTPException(status_code=429, detail=str(e)) from e
    return {"task_id": task_id, "accepted": True}


@router.get("/session/report", summary="本场战报（红榜 + 每局逐关明细）")
async def session_report(request: Request):
    user = get_current_user(request)
    teacher, grade, cls = _scope_from_request(request, user, dict(request.query_params))
    session = _load_active_session(teacher, grade, cls)
    if not session:
        return {"session": None, "stats": {}, "board": [], "runs": []}
    return _build_session_detail(session, grade, cls)


# ⚠ 下面这两个「带 {session_id}」的 GET/POST 必须留在 /session/report、/session/pool 之后：
#   FastAPI 按注册顺序匹配，先注册的静态段优先 —— 放到前面的话 "report" 会被当成 session_id。
@router.get("/session/{session_id}", summary="一场闯关的完整记录（摘要 + 统计 + 红榜 + 每局逐关）")
async def session_detail(session_id: int, request: Request):
    """活动记录页按场次 id 回看：教师只看自己发的，管理员看全部。"""
    user = get_current_user(request)
    session = execute_query_one("SELECT * FROM class_ladder_sessions WHERE id=?", (int(session_id),))
    if not session:
        raise HTTPException(status_code=404, detail="场次不存在")
    if user.get("role") != ROLE_ADMIN and session.get("teacher_username") != user.get("username"):
        raise HTTPException(status_code=403, detail="无权查看该场次")
    return _build_session_detail(session)


@router.post("/session/{session_id}/abort-stale", summary="清理中断局（在途局标为 aborted，不补分）")
async def abort_stale_runs(session_id: int, request: Request):
    """把这一场里还停在 playing 的局收尾成 aborted。

    实测库里大量「老师关页/直接开下一场没结算」的僵尸局（26/69）。这里**只改状态、不结算**：
    不调 _settle_run → 不补发课堂积分、不写错题本、不动 activity_rewards；同时把抽人台账里
    对应的 pending 行改成 aborted，台账不再挂着「待作答」。
    """
    user = get_current_user(request)
    session = execute_query_one("SELECT * FROM class_ladder_sessions WHERE id=?", (int(session_id),))
    if not session:
        raise HTTPException(status_code=404, detail="场次不存在")
    if user.get("role") != ROLE_ADMIN and session.get("teacher_username") != user.get("username"):
        raise HTTPException(status_code=403, detail="无权操作该场次")
    rows = execute_query_dict(
        "SELECT id FROM class_ladder_runs WHERE session_id=? AND status='playing'", (int(session_id),)) or []
    ids = [int(r["id"]) for r in rows]
    if ids:
        now = _now()
        for rid in ids:
            execute_insert_update(
                "UPDATE class_ladder_runs SET status='aborted', ended_at=? WHERE id=? AND status='playing'",
                (now, rid))
        ph = ",".join("?" for _ in ids)
        # 只动 pending 行：同一局上还可能有「请军师」的 helper 行（use_lifeline 里当场定性），别被顺手改掉
        execute_insert_update(
            "UPDATE pick_ledger SET result='aborted' WHERE activity='class_ladder'"
            f" AND ref_table='class_ladder_runs' AND result='pending' AND ref_id IN ({ph})", tuple(ids))
        logger.info(f"[课堂闯关] {user['username']} 清理中断局：场次 #{session_id} 共 {len(ids)} 局")
    return {"success": True, "aborted": len(ids)}
