"""
自适应出题 API 路由
教师：AI 出题 → 布置到班级
学生：查看练习 → 答题 → 提交 → 看结果
"""
import json
import random
import re
import sqlite3
import asyncio
from collections import Counter
import traceback
from datetime import datetime
from typing import Optional, Any

from fastapi import APIRouter, HTTPException, Request, Query
from starlette.concurrency import run_in_threadpool
from pydantic import BaseModel

from backend.api.dependencies import get_current_user
from backend.question_db import execute_insert, execute_query, execute_query_one, execute_update
from backend.database import execute_query as db_execute_query, execute_insert_update as db_execute_update
from backend.api.chat_router import get_api_keys
from backend.ai_report_cache import get_latest_report, save_report
from backend.question_labels import question_type_label
from backend.api.ai_service import call_ai_async
from backend.utils import extract_json_from_text
from backend.api.config_router import get_config_value
from backend.logger import logger
from backend.sort_order import next_top_sort_order_question_db
# S-GRADING: 评分/出题 prompt 一律不注入技能(与 _build_generate_prompt 内注释同结论), 故不再 import apply_skills
from backend.prompts import build_ai_role
from backend.async_utils import spawn_bg as _spawn_bg
# S-GRADING: 主观题后台批量批改引擎
from backend.ai_grading import GradingJob, SourceAdapter, register_source, pending_keys
# S-GRADING(P3): 判分规则集中一处, 三个业务模块共用
from backend.grading_rules import (
    blank_zero_entry as _blank_zero,
    _ANS_SEP_RE, MAX_POINT_LEN,
    norm_text as _norm_text, num_tokens as _num_tokens, split_points as _split_points,
    point_hit as _point_hit, ratio_score as _ratio_score,
    grade_fill_by_rule as _grade_fill_by_rule, keyword_fallback as _keyword_rule,
)
from backend.question_db import get_connection

router = APIRouter()

TYPE_DESC_MAP = {
    "single": "单选题（4个选项）",
    "multiple": "多选题（多个正确选项）",
    "true_false": "判断题",
    "short": "简答题",
    "fill": "填空题",
    "essay": "作文",
    "subjective": "主观题",
    "mixed": "混合出题（AI 自动搭配单选/多选/判断/简答/填空等）",
}

#: 同步练习可用的题型（与 question_factory 的可入库题型一致，但排除 code）
PRACTICE_GRADABLE_TYPES = (
    "single", "multiple", "true_false", "short", "fill", "essay", "subjective",
)


# ── 请求模型 ──

class PracticeTypeQuota(BaseModel):
    """教师：单种题型的数量配额（自由组合出题用）"""
    type: str
    count: int


class PracticeGenerateRequest(BaseModel):
    """教师：AI 出题"""
    knowledge_points: str
    subject: str = ""
    question_type: str = "mixed"
    count: int = 5
    difficulty: str = "medium"
    # 题型组合（新）：如 [{"type":"single","count":3},{"type":"true_false","count":1}]
    # 存在时以它为准，count 必须等于各项之和；不存在时沿用旧 question_type 口径。
    type_plan: list[PracticeTypeQuota] | None = None
    # 题库优先(与随堂测验同口径): 先抽题库匹配题, 不足再 AI 补;
    # False = 全部 AI 新生成(旧行为)
    prefer_bank: bool = True


class PracticeCreateSession(BaseModel):
    """教师：创建练习任务"""
    title: str
    knowledge_points: str
    question_ids: list[int]
    scores: Optional[list[int]] = None
    target_grade: str = ""
    target_class: str = ""
    target_students: list[str] = []
    subject: str = ""
    # 统一活动范围体系(与随堂测验/投票/公告一致): teacher_classes|all|grade|class|individual
    target_scope: str = ""
    target_users: str = ""
    # 立即发布：默认 False=存为草稿（与考试「新建即草稿」一致），
    # 老师在列表里点「发布」才对学生开放；显式传 true 才会创建即进行中
    publish: bool = False
    # 来源：teacher(教师自建, 默认) / wrong_book(错题本一键布置)
    # 同步练习页按它把「错题巩固」单独分页签，不需要靠标题猜
    source: str = ""


class PracticeUpdate(BaseModel):
    """教师：修改练习基本信息（目前只放开名称 —— 改名不影响已收的答卷）"""
    title: str | None = None


class PracticeSubmitRequest(BaseModel):
    """学生：提交答案"""
    answers: dict[str, str]


class PracticeReviewRequest(BaseModel):
    """教师：复核/修改练习批改结果"""
    attempt_id: int
    # 逐题覆盖得分/评语(key = 题库题目 id), 越界会被夹到该题满分
    question_scores: Optional[dict[str, float]] = None
    question_comments: Optional[dict[str, str]] = None
    # 直接指定总分(留空则按逐题分自动重算)与整卷评语
    teacher_score: Optional[float] = None
    teacher_comment: Optional[str] = None


# ════════════════════════════════════════════
# 教师端
# ════════════════════════════════════════════

# ════════════════════════════════════════════
# 共用工具：权限 / 可见性 / 归一化 / 后台任务
# ════════════════════════════════════════════

# 走 AI 语义批改的题型(P5: 主观题必须有人批改, 不允许静默丢题)
# S-FILL: 填空题不再默认走 AI —— 先按「逐空精确比对」规则判分, 只有规则不可靠时才降级 AI
AI_GRADED_TYPES = ("short", "essay", "subjective")
FILL_TYPES = ("fill",)

# ── S-GRADING: 判分规则(要点切分/归一化/命中比例)已抽到 backend.grading_rules,
# 由同步练习、学习考试、随堂测验共用，避免三处各写一套兜底判分再各自漂移。

def _num_class(v: Any) -> str:
    """班级归一化: '高一1班' / '1班' / '01' / 1 -> '1'"""
    digits = re.sub(r"\D", "", str(v if v is not None else ""))
    return digits.lstrip("0")


def _normalize_objective_answer(v: Any) -> str:
    """P7: 客观题答案归一化(去分隔符/空白 + 大写 + 排序, 使多选 AC 与 CA 等价)"""
    return "".join(sorted(_ANS_SEP_RE.sub("", str(v if v is not None else "")).upper()))


def _opts_of(v: Any) -> Any:
    """options 可能是 dict 或 JSON 字符串"""
    if isinstance(v, (dict, list)):
        return v
    if isinstance(v, str) and v.strip():
        try:
            return json.loads(v)
        except (json.JSONDecodeError, TypeError):
            return None
    return None


def _is_correct_objective(student_ans: str, correct: str, options: Any = None, qtype: str = "") -> bool:
    """客观题判分：统一走 backend.answer_norm（含下标答案、多选乱序、判断词映射）"""
    from backend.answer_norm import answers_equal
    return answers_equal(student_ans, correct, options, qtype)


def _parse_target_students(raw: Any) -> list[str]:
    if not raw:
        return []
    if isinstance(raw, list):
        return [str(x) for x in raw]
    try:
        data = json.loads(raw)
    except (json.JSONDecodeError, TypeError):
        return []
    return [str(x) for x in data] if isinstance(data, list) else []


def _teacher_scope_students(username: str) -> set[str]:
    """教师任教范围内的学生用户名集合。

    错题巩固练习由系统按学生逐份推送（creator='system'），列表按创建者过滤的话
    教师永远看不到自己学生的那几份，所以这里要拿"任教范围"做可见性判断。
    """
    from backend.permission_service import get_students_in_scope
    try:
        return {s["username"] for s in (get_students_in_scope(username) or [])}
    except Exception as e:                      # 任教数据异常不该让列表整体 500
        logger.warning(f"[练习列表] 取任教学生名单失败 {username}: {e}")
        return set()


def _is_wrong_book_session(sess: dict) -> bool:
    return (sess.get("source") or "") == "wrong_book"


def _session_targets_in_teacher_scope(sess: dict, username: str) -> bool:
    """系统按人推送的错题巩固：目标学生里有任教学生，教师就该看得到"""
    if not _is_wrong_book_session(sess):
        return False
    targets = _parse_target_students(sess.get("target_students"))
    if not targets:
        return False
    return bool(set(targets) & _teacher_scope_students(username))


def _can_manage_session(sess: dict, username: str, role: int) -> bool:
    """能否管理这场练习：管理员全放行；创建者放行；任教学生的错题巩固放行"""
    if role == 0:
        return True
    if sess.get("creator_username") == username:
        return True
    return _session_targets_in_teacher_scope(sess, username)


def _student_scope(username: str) -> tuple[str, str]:
    """学生的年级与班级(users 在 smartkb.db)"""
    rows = db_execute_query("SELECT grade, class FROM users WHERE username=?", (username,))
    if not rows:
        return "", ""
    return (rows[0][0] or "").strip(), str(rows[0][1] or "").strip()


def _session_visible_to_student(sess: dict, username: str, grade: str, cls: str) -> bool:
    """P2/P9: 练习是否对该学生开放 —— 定向名单优先; 有统一 target_scope 时
    走共用可见性判断(支持 任教班级/全体/年级/班级/指定学生);
    老数据无 scope 时按年级+班级范围回退, 行为不变"""
    targets = _parse_target_students(sess.get("target_students"))
    if targets:
        return username in targets
    scope = (sess.get("target_scope") or "").strip()
    if scope:
        from backend.permission_service import check_activity_visibility
        return check_activity_visibility(
            student_username=username,
            student_grade=grade,
            student_class=cls,
            creator_username=sess.get("creator_username", "") or "",
            target_scope=scope,
            target_grade=sess.get("target_grade", "") or "",
            target_class=sess.get("target_class", "") or "",
            target_users=sess.get("target_users", "") or "",
        )
    sg = (sess.get("target_grade") or "").strip()
    if sg and sg != grade:
        return False
    sc = _num_class(sess.get("target_class"))
    if sc and sc != _num_class(cls):
        return False
    return True


def _assert_student_session(sess: dict, username: str) -> None:
    """学生取题/提交前的范围与状态校验"""
    # 只认 active：草稿/已结束都不许作答（旧写法只拒 ended，加草稿后必须收紧，
    # 否则学生猜到 id 就能提前看到还没发布的练习）
    status = (sess.get("status") or "").strip()
    if status != "active":
        raise HTTPException(
            status_code=400,
            detail="该练习已结束，无法继续作答或提交" if status in ("ended", "closed")
            else "该练习尚未发布",
        )
    grade, cls = _student_scope(username)
    if not _session_visible_to_student(sess, username, grade, cls):
        raise HTTPException(status_code=403, detail="该练习未分配给你")


def _user_info_map(usernames: set[str]) -> dict[str, dict[str, str]]:
    """批量取学生/教师姓名与班级(避免逐行查询)"""
    if not usernames:
        return {}
    ph = ",".join("?" for _ in usernames)
    rows = db_execute_query(
        f"SELECT username, name, grade, class FROM users WHERE username IN ({ph})",
        tuple(usernames),
    )
    out = {}
    for r in rows or []:
        out[r[0]] = {"name": (r[1] or r[0]), "grade": (r[2] or ""), "class": str(r[3] or "")}
    for u in usernames:
        out.setdefault(u, {"name": u, "grade": "", "class": ""})
    return out


# ════════════════════════════════════════════
# 教师端
# ════════════════════════════════════════════

def _validate_generate(req: PracticeGenerateRequest, user: dict) -> tuple[str, str]:
    username = user["username"]
    if user.get("role", 2) not in (0, 1):
        raise HTTPException(status_code=403, detail="仅教师和管理员可出题")
    if not req.knowledge_points.strip():
        raise HTTPException(status_code=400, detail="请输入知识点")
    if req.count < 1 or req.count > 20:
        raise HTTPException(status_code=400, detail="数量范围为 1-20")
    # 题库优先时允许没有 API Key：bank 能凑够就直接出题，缺口才由 gen_ai 抛
    # MissingApiKey 并在 question_fill 里降级。这里不再一刀切拒绝，避免题库有题却
    # 因为没配 Key 完全用不了同步练习（与随堂测验口径一致）。
    api_key, _ = get_api_keys(username)
    return username, api_key or ""


def _enabled_practice_types() -> set[str]:
    """系统配置里启用的题型 ∩ 同步练习可判分题型。

    管理员可以在系统配置里停用题型；前端会隐藏，但服务端也必须拒绝，
    否则旧页面/脚本仍能把停用题型塞进练习。
    """
    allowed = set(PRACTICE_GRADABLE_TYPES)
    try:
        from backend.api.config_router import get_config_value
        raw = get_config_value("QUESTION_TYPES", [])
        configured = {
            str(item.get("key") or "").strip()
            for item in (raw or [])
            if isinstance(item, dict) and str(item.get("key") or "").strip()
        }
        if configured:
            allowed &= configured
    except Exception:
        pass
    return allowed


def _resolve_type_plan(req: PracticeGenerateRequest) -> list[tuple[str, int]] | None:
    """把请求归一成 [(题型, 数量), ...]。

    返回 None 表示沿用旧的 question_type=mixed 全题型随机口径（兼容旧客户端）。
    """
    allowed = _enabled_practice_types()

    if req.type_plan is None:
        qtype = str(req.question_type or "single").strip().lower()
        if qtype == "mixed":
            return None
        if qtype not in allowed:
            raise HTTPException(status_code=400, detail=f"不支持的题型: {qtype}")
        return [(qtype, req.count)]

    plan: list[tuple[str, int]] = []
    seen: set[str] = set()
    for item in req.type_plan:
        qtype = str(item.type or "").strip().lower()
        try:
            count = int(item.count)
        except (TypeError, ValueError):
            raise HTTPException(status_code=400, detail=f"题型 {qtype or '?'} 的数量无效")
        if count <= 0:
            continue
        if qtype not in allowed:
            raise HTTPException(status_code=400, detail=f"不支持的题型: {qtype or '?'}")
        if qtype in seen:
            raise HTTPException(status_code=400, detail=f"题型重复: {qtype}")
        if count > 20:
            raise HTTPException(status_code=400, detail=f"题型 {qtype} 的数量不能超过 20")
        seen.add(qtype)
        plan.append((qtype, count))

    if not plan:
        raise HTTPException(status_code=400, detail="请至少选择一种题型并设置数量")
    total = sum(c for _, c in plan)
    if total < 1 or total > 20:
        raise HTTPException(status_code=400, detail="题目总数范围为 1-20")
    if total != req.count:
        raise HTTPException(
            status_code=400,
            detail=f"题目总数 {req.count} 与题型配比合计 {total} 不一致",
        )
    return plan


def _build_type_stats(req: PracticeGenerateRequest, questions: list[dict]) -> dict[str, dict[str, int]]:
    """返回请求配比与实际生成配比，供前端显示缺口。"""
    actual: Counter[str] = Counter(
        str(q.get("type") or "").strip() for q in questions
        if str(q.get("type") or "").strip()
    )
    try:
        plan = _resolve_type_plan(req)
    except HTTPException:
        plan = None
    requested = {t: c for t, c in (plan or [])}
    return {"requested": requested, "actual": dict(actual)}


def _norm_q_text(s: str) -> str:
    """题干归一化: 去空白/全角空格/末尾标点, 用于跨来源防重复比对"""
    import re as _re
    t = str(s or "").replace("\u3000", "")
    t = _re.sub(r"\s+", "", t)
    return t.rstrip("。．.！!？?；;，,")


def _build_generate_prompt(req: PracticeGenerateRequest, avoid_texts: list[str] | None = None,
                           *, qtype: str = "", count: int | None = None) -> str:
    from backend.prompts.practice import PRACTICE_GENERATE_PROMPT
    from backend.prompts.question_schema import render_question_prompt
    type_key = qtype or req.question_type
    type_desc = TYPE_DESC_MAP.get(type_key, "混合出题")
    want = req.count if count is None else count
    difficulty_desc = {"easy": "简单", "medium": "中等", "hard": "困难"}.get(req.difficulty, "中等")
    # 注意：不注入技能 —— 技能的结构化输出指令与 JSON 格式要求冲突
    prompt = f"{build_ai_role(subject=req.subject)}\n" + render_question_prompt(
        PRACTICE_GENERATE_PROMPT,
        subject=req.subject, knowledge_points=req.knowledge_points,
        type_desc=type_desc, count=want, difficulty_desc=difficulty_desc,
    )
    if qtype:
        prompt += (f"\n\n## 本次题型硬约束\n"
                   f"本次只生成 {type_desc}，共 {want} 道；不要输出其它题型。")
        if qtype == "multiple":
            prompt += ('\n多选题的 answer 必须至少包含两个正确字母（如 "A,C"），'
                       '不能只写一个字母，否则入库校验会拒收。')
        elif qtype == "true_false":
            prompt += '\n判断题的 options 固定写 {"A":"对","B":"错"}，answer 写 "对" 或 "错"。'
    if avoid_texts:
        lines = "\n".join(f"{i+1}. {str(t)[:40]}" for i, t in enumerate(avoid_texts[:10]))
        prompt += ("\n\n## 禁止重复的已有题目\n"
                   "以下题干已在题库中，**不要**输出与其相同或高度相似的题目"
                   "（换个角度、材料或考点侧重重新设计）：\n" + lines)
    return prompt


# 题库优先复用时的候选题型: mixed 只复用客观题+填空/简答,
# 作文/主观大题依赖上下文语境, 不做跨次随机复用
_BANK_REUSE_TYPES_MIXED = ("single", "multiple", "true_false", "short", "fill")


def _format_bank_row(r: dict) -> dict:
    """题库原始行 → 同步练习题目格式(与 AI 出题/persist 后的结构一致)"""
    qtype = r.get("type") or "single"
    answer = str(r.get("correct_answer") or "")
    if qtype in ("single", "multiple", "true_false"):
        answer = answer.strip().upper()
    opts = r.get("options") or {}
    if qtype == "true_false" and not isinstance(opts, dict):
        opts = {"A": "对", "B": "错"}
    return {
        "id": r.get("id"),
        "type": qtype,
        "question": r.get("question_text") or "",
        "options": opts if isinstance(opts, dict) else {},
        "answer": answer,
        "explanation": r.get("explanation") or "",
        "knowledge_point": r.get("knowledge_points") or "",
        "difficulty": r.get("difficulty") or "medium",
        "svg_content": r.get("svg_content") or "",
        "has_svg": r.get("has_svg") or 0,
        "media_files": r.get("media_files") or [],
        "media_placeholders": r.get("media_placeholders") or [],
        "_source": "bank",
    }


async def _compose_practice_questions(req: PracticeGenerateRequest,
                                      username: str, api_key: str) -> tuple[list[dict], str]:
    """题库优先 + AI 补足 的统一出题入口。

    - 新请求带 `type_plan`（或单一题型）→ 按题型分别走 `_compose_plan_practice_questions`；
    - 旧请求 `question_type="mixed"` 且没有 `type_plan` → 保持历史行为，走旧路径。
    """
    plan = _resolve_type_plan(req)
    if plan is None:
        return await _compose_legacy_practice_questions(req, username, api_key)
    return await _compose_plan_practice_questions(req, username, api_key, plan)


async def _compose_legacy_practice_questions(req: PracticeGenerateRequest,
                                             username: str, api_key: str) -> tuple[list[dict], str]:
    """旧口径：question_type=mixed 时把多种题型混在一起抽，不保证配比。

    保留它只为兼容旧前端/旧脚本；新前端一律传 `type_plan`，走下面的按题型配额路径。
    """
    from backend import question_fill
    from backend.question_search import query_bank_questions

    def _fetch_bank(need: int) -> list[dict]:
        """prefer_bank 时先抽题库题（题型限定与旧口径一致），命中数不超过 need。"""
        if not req.prefer_bank:
            return []
        types = _BANK_REUSE_TYPES_MIXED
        if req.question_type and req.question_type != "mixed":
            types = (req.question_type,) if req.question_type in _BANK_REUSE_TYPES_MIXED else ()
        if not types:
            return []
        # 知识点是用户可多选的拼串（"A、B"）：必须还原成数组走并集召回。
        # 直接把整串当 kp_name 会查不到 ID 关联 —— T0/T1 精确层全丢，只剩 T2/T3
        # 近似题，题库明明有精确匹配却被判「不够」转 AI（2026-11-17 核实同步练习）。
        # parse_kp_topics 只在「每段都是全库知识点名」时才拆，含顿号的全名不会被切碎。
        from backend.question_select import parse_kp_topics
        kp_names, _ = parse_kp_topics(req.knowledge_points)
        rows = query_bank_questions(
            topic=req.knowledge_points, subject=req.subject,
            question_type=req.question_type, count=need, types=types,
            kp_names=kp_names,
        )
        return [_format_bank_row(r) for r in rows][: need]

    async def _gen_ai(need: int, avoid: list[str]) -> list[dict]:
        """问模型要 need 道新题；avoid 是已抽到的题库题干，交给 prompt 做第一道防重。"""
        if not (api_key or "").strip():
            raise question_fill.MissingApiKey("未配置 API Key，仅返回题库匹配题")
        prompt = _build_generate_prompt(req, avoid_texts=avoid)
        text = await call_ai_async(prompt, api_key, json_mode=True,
                                   kb_query=f"{req.subject} {req.knowledge_points}")
        return _parse_ai_result(text)

    async def _persist(items: list[dict]) -> list[dict]:
        # 必须用返回值：入库会拒收不合格条目（答案越界、缺答案、题干过短），
        # 沿用"原地改 + 丢弃返回值"的写法会把没入库的题当作正常题返回给前端
        return await _persist_generated_questions(items, req, username)

    try:
        filled = await question_fill.fill_questions(
            count=req.count,
            fetch_bank=_fetch_bank,
            gen_ai=_gen_ai,
            persist=_persist,
        )
    except question_fill.FillUnavailable as e:
        raise HTTPException(status_code=e.status_code, detail=e.detail)
    notes = list(filled.notes)
    try:  # 提示不拦截：把"题库命中多少、为什么缺"直接告诉老师
        from backend.question_search import LAST_AUDIT, bank_notice_from_audit
        _notice = bank_notice_from_audit(LAST_AUDIT)
        if _notice:
            notes.append(_notice)
    except Exception:
        pass

    return filled.questions, "；".join(notes)


async def _compose_plan_practice_questions(req: PracticeGenerateRequest, username: str,
                                           api_key: str, plan: list[tuple[str, int]]) -> tuple[list[dict], str]:
    """按题型配额出题：每类独立「题库召回 → AI 补缺口 → 入库」，最后合并去重。

    这是本次「混合出题 / 自由组合」的核心。以前 `fill_questions(count=总数)` 只认一个
    总数量，题库哪类题多就多给哪类；现在每类单独要，单选题不会挤占判断题的名额。
    """
    from backend import question_fill
    from backend.question_search import LAST_AUDIT, bank_notice_from_audit, query_bank_questions
    from backend.question_select import parse_kp_topics

    kp_names, _ = parse_kp_topics(req.knowledge_points)
    all_questions: list[dict] = []
    note_parts: list[str] = []
    bank_notes: list[str] = []
    seen: set[str] = set()

    def _remember(q: dict) -> bool:
        key = _norm_q_text(q.get("question") or q.get("question_text") or "")
        if not key:
            return True
        if key in seen:
            return False
        seen.add(key)
        return True

    for qtype, need in plan:
        label = question_type_label(qtype) or qtype

        def _fetch_bank(want: int, t: str = qtype) -> list[dict]:
            # 作文/主观题依赖上下文，历史口径不做跨次题库复用；其它题型按类型精确召回。
            if not req.prefer_bank or t not in _BANK_REUSE_TYPES_MIXED:
                return []
            rows = query_bank_questions(
                topic=req.knowledge_points, subject=req.subject,
                question_type=t, count=want, types=(t,), kp_names=kp_names,
            )
            if rows:
                try:
                    notice = bank_notice_from_audit(LAST_AUDIT)
                    if notice:
                        bank_notes.append(f"【{label}】{notice}")
                except Exception:
                    pass
            return [_format_bank_row(r) for r in rows][:want]

        async def _gen_ai(want: int, avoid: list[str], t: str = qtype) -> list[dict]:
            if not (api_key or "").strip():
                raise question_fill.MissingApiKey("未配置 API Key，仅返回题库匹配题")
            prompt = _build_generate_prompt(
                req, avoid_texts=list(dict.fromkeys(list(seen) + list(avoid))),
                qtype=t, count=want,
            )
            text = await call_ai_async(prompt, api_key, json_mode=True,
                                       kb_query=f"{req.subject} {req.knowledge_points}")
            return _parse_ai_result(text)

        async def _persist(items: list[dict], t: str = qtype) -> list[dict]:
            return await _persist_generated_questions(items, req, username, force_type=t)

        try:
            filled = await question_fill.fill_questions(
                count=need,
                fetch_bank=_fetch_bank,
                gen_ai=_gen_ai,
                persist=_persist,
                detail_when_empty=f"{label}题库无匹配题，AI 补题也未成功",
            )
        except question_fill.FillUnavailable as e:
            # 某一类彻底失败不拖垮整张卷：继续出其它题型，最后在 note 里说明。
            note_parts.append(f"【{label}】{e.detail}")
            continue

        kept = [q for q in filled.questions if _remember(q)]
        all_questions.extend(kept)
        missing = max(need - len(kept), 0)
        if missing:
            note_parts.append(f"【{label}】计划 {need} 道，实得 {len(kept)} 道（还缺 {missing} 道）")
        for n in filled.notes:
            note_parts.append(f"【{label}】{n}")

    if not all_questions:
        detail = "；".join(dict.fromkeys(note_parts)) or "未能生成可用题目：题库无匹配题，AI 补题也未成功"
        raise HTTPException(status_code=400 if "API Key" in detail else 502, detail=detail)

    random.shuffle(all_questions)
    notes = list(dict.fromkeys(note_parts + bank_notes))
    return all_questions, "；".join(notes)


async def _persist_generated_questions(questions: list[dict], req: PracticeGenerateRequest,
                                       username: str, *, force_type: str = "") -> list[dict]:
    """同步/异步两个出题端点共用一套入库逻辑。

    入库本体已收敛到 backend/question_factory（校验 → 查重 → 整批一个事务 → 连边）。
    这里只保留本站点特有的两件事：

      1. **按 source_index 原地写回**输入对象（id / index / 旧题配图与媒体）。
         调用链与前端一直按"逐条对应输入"渲染，且 P10 就要求命中重复时把题库已有
         题的图带回来 —— 不回填的话老师会看到"新题有图、重复题没图"。
      2. **只给新入库的题生图**：命中重复的题沿用旧题已有的图，不再烧一次生图配额。

    返回**真正有 id 的条目**（顺序与输入一致）。被拒收的条目不在其中。
    不再写 creator_name 列：本站点历史上就没有写，保持原样（把 NULL 变成 '' 也是行为变化）。
    """
    from backend import question_factory

    outcome = question_factory.persist_questions(
        questions,
        subject=req.subject,
        source="ai",
        username=username,
        # 按题型配额出题时 force_type 指定本次入库题型；旧 mixed 路径才让模型决定。
        question_type=(force_type or (req.question_type if req.question_type and req.question_type != "mixed" else "")),
        difficulty=req.difficulty,
        knowledge_points=req.knowledge_points,
        write_creator_name=False,
    )
    stats = outcome["stats"]
    logger.info(f"[同步练习入库] 新入库={stats['saved']} 重复回填={stats['duplicated']} "
                f"不合格={stats['rejected']} 题型={stats['by_type']}")
    for r in outcome["rejected"][:5]:
        logger.info(f"[同步练习入库] 拒收 {r['type']}: {r['reason']} | {r['question_text']}")

    kept: list[dict] = []
    for e in sorted(outcome["saved"] + outcome["duplicated"],
                    key=lambda x: x.get("source_index", 0)):
        idx = e.get("source_index")
        if not isinstance(idx, int) or idx >= len(questions):
            continue
        target = questions[idx]
        target["id"] = e["id"]
        target["index"] = e["id"]
        target["question"] = e["question_text"]
        target["type"] = e["type"]
        target["answer"] = e["correct_answer"]
        target["options"] = e["options"]
        # 命中重复时用旧题的图与媒体覆盖（P10）
        target["svg_content"] = e.get("svg_content") or ""
        target["has_svg"] = e.get("has_svg") or 0
        target["media_files"] = e.get("media_files") or []
        target["media_placeholders"] = e.get("media_placeholders") or []
        kept.append(target)

    # ── 新题自动生图（重复题不再烧配额）──
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    for e in outcome["saved"]:
        idx = e.get("source_index")
        if not isinstance(idx, int) or idx >= len(questions):
            continue
        q = questions[idx]
        placeholders = e.get("media_raw") or []
        if not placeholders or not get_config_value("IMAGE_GEN_ENABLED", True):
            continue
        from backend.api.image_gen_service import generate_placeholders_batch
        from backend.question_media import SOURCE_BANK, ensure_media_dir
        media_dir = ensure_media_dir(SOURCE_BANK, e["id"])
        media_files: list = []
        try:
            media_files = await generate_placeholders_batch(
                placeholders=placeholders, subject=req.subject,
                media_dir=media_dir, qid=e["id"], now=now,
            ) or []
            execute_update(
                "UPDATE question_bank SET media_placeholders=?, media_files=? WHERE id=?",
                (json.dumps(placeholders, ensure_ascii=False),
                 json.dumps(media_files, ensure_ascii=False), e["id"]),
            )
        except Exception as gen_err:
            # 配图失败只降级为无图题, 不能让整次出题作废
            logger.warning(f"题目 {e['id']} 自动配图失败: {gen_err}")
        q["media_files"] = media_files
    return kept


@router.post("/generate")
async def generate_practice(req: PracticeGenerateRequest, request: Request):
    """[教师] AI 出题（同步版，仅预览不布置；建议用 /generate-async 避免长请求）"""
    user = get_current_user(request)
    username, api_key = _validate_generate(req, user)

    questions, note = await _compose_practice_questions(req, username, api_key)
    if not questions:
        raise HTTPException(status_code=502, detail="AI 返回格式异常，未能解析出题目")

    return {"questions": questions, "total": len(questions), "note": note,
            "type_stats": _build_type_stats(req, questions),
            "message": f"已生成 {len(questions)} 道题"}


@router.post("/generate-async")
async def generate_practice_async(req: PracticeGenerateRequest, request: Request):
    """[教师] AI 异步出题（后台任务，不阻塞）"""
    user = get_current_user(request)
    username, api_key = _validate_generate(req, user)

    from backend.ai_task_manager import task_manager

    async def _generate_and_save() -> dict[str, Any]:
        questions, note = await _compose_practice_questions(req, username, api_key)
        if not questions:
            raise ValueError("AI 返回格式异常，未能解析出题目")
        return {"questions": questions, "total": len(questions), "note": note,
                "type_stats": _build_type_stats(req, questions)}

    task_id = await task_manager.create_task(
        description=f"教师 {username} 出题：{req.knowledge_points}",
        coro_factory=_generate_and_save,
    )
    return {"task_id": task_id, "message": "AI 已开始出题，请稍候..."}


@router.post("/sessions")
async def create_session(req: PracticeCreateSession, request: Request):
    """[教师] 创建练习任务并布置到班级"""
    user = get_current_user(request)
    username = user["username"]
    role = user.get("role", 2)
    if role not in (0, 1):
        raise HTTPException(status_code=403, detail="仅教师和管理员可布置练习")

    if not req.title.strip():
        raise HTTPException(status_code=400, detail="请输入练习标题")
    if not req.question_ids:
        raise HTTPException(status_code=400, detail="请选择题目")

    # 题目必须存在且未被删除, 否则会布置出无法判分的练习
    qph = ",".join("?" for _ in req.question_ids)
    alive = {r["id"] for r in execute_query(
        f"SELECT id FROM question_bank WHERE id IN ({qph}) AND status='active'",
        tuple(req.question_ids),
    )}
    missing = [qid for qid in req.question_ids if qid not in alive]
    if missing:
        raise HTTPException(status_code=400, detail=f"部分题目不存在或已被删除: {missing}")

    # 分值归一, 避免 0/负分把得分率算成无穷大:
    # - 教师显式给了逐题分值 → 照用(缺的部分按 10 补, 与旧行为一致)
    # - 未指定分值 → 按题量折算, 总分恒为 100(旧实现固定每题 10 分,
    #   5 道题只有 50 分, 与考试/测验的百分制口径对不上)
    from backend.utils import distribute_scores
    if req.scores:
        scores: list[int] = []
        for i in range(len(req.question_ids)):
            raw = req.scores[i] if i < len(req.scores) else 10
            try:
                val = int(raw)
            except (TypeError, ValueError):
                val = 10
            scores.append(min(max(val, 1), 100))
    else:
        scores = distribute_scores(len(req.question_ids), 100)
    total = sum(scores)

    # 统一范围闸(与随堂测验/投票/公告共用): 教师发布范围必须落在本人任教内
    from backend.api.notification_router import validate_activity_scope
    validate_activity_scope(user, req.target_scope, req.target_grade, req.target_class,
                            req.target_users, what="同步练习")
    # 错题巩固等定向推送走 target_students 老通道, 同样校验任教范围
    if req.target_students and role != 0:
        from backend.permission_service import is_student_in_teacher_scope
        for stu in req.target_students:
            if not is_student_in_teacher_scope(stu, username):
                raise HTTPException(status_code=403, detail=f"学生 {stu} 不在您的任教范围内")

    target_students_str = json.dumps(req.target_students, ensure_ascii=False) if req.target_students else ""
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    # 状态：draft=草稿(学生看不到) / active=进行中 / ended=已结束
    status = "active" if req.publish else "draft"
    # 来源只认白名单两值，避免前端传脏值把列表分类搞乱
    source = (req.source or "").strip().lower()
    if source not in ("teacher", "wrong_book"):
        source = "teacher"
    # 新建即置顶：即使教师此前拖过顺序，新练习也排在最前
    top_sort = next_top_sort_order_question_db("practice_sessions")
    session_id = execute_insert(
        """INSERT INTO practice_sessions
           (title, knowledge_points, creator_username, subject, question_count,
            total_score, target_grade, target_class, target_students, source, status, created_at, updated_at,
            target_scope, target_users, sort_order)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (req.title.strip(), req.knowledge_points, username, req.subject,
         len(req.question_ids), total, req.target_grade, req.target_class,
         target_students_str, source, status, now, now,
         (req.target_scope or "").strip(), (req.target_users or "").strip(), top_sort),
    )

    for i, qid in enumerate(req.question_ids):
        execute_insert(
            "INSERT INTO practice_session_questions (session_id, question_id, sort_order, score) VALUES (?,?,?,?)",
            (session_id, qid, i, scores[i]),
        )

    logger.info(f"教师 {username} 创建练习任务 {session_id}({status}) → {req.target_grade or '全部年级'} {req.target_class or '全部班级'}")
    return {"session_id": session_id, "status": status, "total_score": total,
            "message": "练习任务已发布" if req.publish else "已存为草稿"}


@router.get("/sessions")
async def list_teacher_sessions(
    request: Request,
    sort: str = Query("latest", description="latest=创建时间倒序, custom=教师手动调整的顺序"),
):
    """[教师] 查看自己创建的练习任务（root 可查看全部）"""
    user = get_current_user(request)
    username = user["username"]
    role = user.get("role", 2)

    # 手动排序优先：sort_order 有值的按它排，没调过的按创建时间倒序（同秒用 id 倒序兜底）
    order_sql = ("ORDER BY (sort_order IS NULL), sort_order, created_at DESC, id DESC"
                 if sort == "custom" else "ORDER BY created_at DESC, id DESC")

    if role == 0:
        rows = execute_query(f'SELECT * FROM practice_sessions {order_sql}')
    else:
        # 自己创建的 + 系统推给自己任教学生的错题巩固（后者 creator='system'，按创建者查会漏）
        rows = execute_query(
            f"SELECT * FROM practice_sessions "
            f"WHERE creator_username=? OR source='wrong_book' {order_sql}",
            (username,),
        )
        scope_students = _teacher_scope_students(username)
        rows = [
            r for r in rows
            if r.get("creator_username") == username
            or (scope_students and _is_wrong_book_session(r)
                and bool(set(_parse_target_students(r.get("target_students"))) & scope_students))
        ]
    if not rows:
        return {"sessions": []}

    # P8: 提交数与姓名都改为批量查询(原来每行 3 次 SQL, 练习一多就卡)
    sids = [r["id"] for r in rows]
    sph = ",".join("?" for _ in sids)
    sub_map = {
        r["session_id"]: r["c"] for r in execute_query(
            f"SELECT session_id, COUNT(DISTINCT student_username) c FROM practice_attempts "
            f"WHERE session_id IN ({sph}) GROUP BY session_id",
            tuple(sids),
        )
    }
    creator_map = _user_info_map({r["creator_username"] for r in rows if r.get("creator_username")})
    # 定向学生姓名：错题巩固是"按人推送"，列表要能直接看出推给了谁（前端按学生筛选/分组）
    stu_name_map = _user_info_map({
        u for r in rows for u in _parse_target_students(r.get("target_students"))
    })

    # P3/P0-2: 目标人数与详情名册、学生可见性同一口径。
    # 旧写法在"任教班级"范围下用全校人数当分母（列表 1/1406 的来源）。
    from backend.permission_service import get_target_students
    _count_cache: dict[tuple, int] = {}

    def _target_count(r: dict) -> int:
        ts = _parse_target_students(r.get("target_students"))
        if ts:
            return len(ts)
        key = (r.get("creator_username") or "", (r.get("target_scope") or "").strip(),
               (r.get("target_grade") or "").strip(), str(r.get("target_class") or "").strip())
        if key not in _count_cache:
            _count_cache[key] = len(get_target_students(
                key[0], key[1], key[2], key[3], "", []))
        return _count_cache[key]

    sessions = []
    for r in rows:
        target_students = _parse_target_students(r.get("target_students"))
        student_count = _target_count(r)

        sessions.append({
            "id": r["id"], "title": r["title"],
            "knowledge_points": r["knowledge_points"],
            "subject": r["subject"], "question_count": r["question_count"],
            "total_score": r["total_score"],
            "target_grade": r["target_grade"], "target_class": r["target_class"],
            "target_scope": (r.get("target_scope") or "").strip(),
            "target_students": target_students,
            "target_student_names": {
                u: (stu_name_map.get(u) or {}).get("name") or u for u in target_students
            },
            "status": r["status"],
            "source": r.get("source") or "teacher",
            "creator_username": r.get("creator_username", "") or "",
            "creator_name": creator_map.get(r.get("creator_username", ""), {}).get("name") or r.get("creator_username", ""),
            "student_count": student_count,
            "submitted_count": sub_map.get(r["id"], 0),
            "created_at": r["created_at"],
        })

    return {"sessions": sessions}


class ReorderIdsRequest(BaseModel):
    ids: list[int] = []


@router.post("/sessions/reorder", summary="手动调整同步练习列表顺序")
async def reorder_practice_sessions(req: ReorderIdsRequest, request: Request):
    user = get_current_user(request)
    if user.get("role", 2) not in (0, 1):
        raise HTTPException(status_code=403, detail="仅教师/管理员可调整顺序")
    ids = [int(i) for i in req.ids]
    if not ids:
        return {"updated": 0}
    if len(set(ids)) != len(ids):
        raise HTTPException(status_code=400, detail="排序列表中存在重复 id")
    with get_connection() as conn:
        c = conn.cursor()
        c.executemany(
            "UPDATE practice_sessions SET sort_order=? WHERE id=?",
            [(idx + 1, sid) for idx, sid in enumerate(ids)],
        )
        conn.commit()
    logger.info("用户 %s 调整同步练习顺序：%s 条", user["username"], len(ids))
    return {"updated": len(ids)}


@router.get("/sessions/{session_id}")
async def get_session_detail(session_id: int, request: Request):
    """[教师] 查看练习详情（含提交情况与未交名单）"""
    user = get_current_user(request)
    username = user["username"]
    role = user.get("role", 2)

    # P1: 本端点含正确答案与其他学生成绩, 学生账号一律拒绝
    if role not in (0, 1):
        raise HTTPException(status_code=403, detail="仅教师和管理员可查看练习详情")

    sess = execute_query_one("SELECT * FROM practice_sessions WHERE id=?", (session_id,))
    if not sess:
        raise HTTPException(status_code=404, detail="练习不存在")

    # 「绑定即授权」：非创建者教师若该练习已绑定到课程知识点，放行只读预览
    # （题目内容可见；学生作答与成绩属创建教师的教学数据，下方剥离）。
    # 错题巩固是按人推送的，任教该学生的教师视同创建者（要看答卷与成绩）。
    is_owner = _can_manage_session(sess, username, role)
    if not is_owner:
        from backend.permission_service import can_view_bound_resource
        if not can_view_bound_resource("practice", session_id, role):
            raise HTTPException(status_code=403, detail="只能查看自己创建的练习（该练习未被绑定到课程知识点）")

    questions = execute_query(
        """SELECT psq.*, qb.question_text, qb.type, qb.options, qb.correct_answer,
                  qb.explanation, qb.knowledge_points,
                  qb.svg_content, qb.has_svg, qb.media_files, qb.media_placeholders
           FROM practice_session_questions psq
           JOIN question_bank qb ON qb.id = psq.question_id
           WHERE psq.session_id=? ORDER BY psq.sort_order""",
        (session_id,),
    )
    for q in questions:
        for field in ("options", "media_files", "media_placeholders"):
            if isinstance(q.get(field), str) and q.get(field):
                try:
                    q[field] = json.loads(q[field])
                except (json.JSONDecodeError, TypeError):
                    q[field] = None

    # 只读预览：非创建者教师可看题目内容，但学生作答/成绩/统计不下发
    if not is_owner:
        sess_dict = dict(sess)
        sess_dict["target_students"] = _parse_target_students(sess.get("target_students"))
        return {
            "session": sess_dict,
            "questions": questions,
            "attempts": [],
            "students": [],
            "question_stats": [],
            "stats": {
                "student_count": 0, "submitted_count": 0, "graded_count": 0,
                "participation_rate": 0, "total_score": float(sess.get("total_score") or 0),
                "avg_score": 0, "avg_rate": None, "high_rate": None,
                "low_rate": None, "pass_rate": None,
            },
            "pending_ai_total": 0,
            "pending_review_total": 0,
            "is_owner": False,
        }

    attempts = execute_query(
        'SELECT * FROM practice_attempts WHERE session_id=? ORDER BY score DESC',
        (session_id,),
    )
    target_students = _parse_target_students(sess.get("target_students"))

    # 目标学生名单：与学生端可见性同一口径（P0-2）。
    # 旧实现在 scope=teacher_classes 且没填年级/班级时直接查"全部 role=2"——
    # 名册 1406 人、参与率 0.1%、「提醒未交」推给全校，都是这一个回退造成的。
    from backend.permission_service import get_target_students
    _roster = get_target_students(
        sess.get("creator_username") or username,
        sess.get("target_scope") or "", sess.get("target_grade") or "",
        sess.get("target_class") or "", "", target_students,
    ) or []
    urows = [(r["username"], r.get("name"), r.get("class")) for r in _roster]

    info = _user_info_map({a["student_username"] for a in attempts} | {r[0] for r in urows})
    for a in attempts:
        meta = info.get(a["student_username"], {})
        a["student_name"] = meta.get("name") or a["student_username"]
        a["student_class"] = meta.get("class") or ""
        a["student_grade"] = meta.get("grade") or ""
        # S-GRADE: 把批改明细解析成结构化对象下发, 教师端才能直接渲染答卷与逐题改分
        raw = a.get("answers")
        try:
            graded = json.loads(raw) if isinstance(raw, str) else (raw or {})
        except (json.JSONDecodeError, TypeError):
            graded = {}
        if not isinstance(graded, dict):
            graded = {}
        a["graded"] = graded
        a["pending_review"] = sum(
            1 for v in graded.values() if isinstance(v, dict) and v.get("needs_review")
        )
        a["pending_ai"] = len(_pending_keys(graded))

    att_map = {a["student_username"]: a for a in attempts}
    students = [{
        "username": r[0],
        "name": r[1] or r[0],
        "grade": info.get(r[0], {}).get("grade", ""),   # S-GRADE: 教师端名册补年级
        "class": str(r[2] or ""),
        "submitted": r[0] in att_map,
        "score": att_map[r[0]]["score"] if r[0] in att_map else None,
        "total_score": att_map[r[0]]["total_score"] if r[0] in att_map else None,
        "submitted_at": att_map[r[0]]["submitted_at"] if r[0] in att_map else None,
    } for r in urows]
    students.sort(key=lambda x: (bool(x["submitted"]), _num_class(x["class"]), x["name"]))

    # ── R1: 每题正确率 + 班级统计(与随堂测验同一口径) ──
    paper_total = float(sess.get("total_score") or 0) or sum(
        float(q.get("score") or 0) for q in questions)
    question_stats = []
    for i, q in enumerate(questions):
        qid = str(q.get("question_id") or q.get("id"))
        graded_vals = [a["graded"].get(qid) for a in attempts
                       if isinstance(a.get("graded"), dict)]
        graded_vals = [g for g in graded_vals if isinstance(g, dict)]
        # 对错以批改留痕为准; 分母只算已判分人数(批改中的主观题不拉低正确率)
        judged = [g for g in graded_vals if g.get("grading") != "pending"]
        correct = sum(1 for g in judged if g.get("is_correct"))
        question_stats.append({
            "question_id": q.get("question_id"),
            "index": i,
            "type": q.get("type"),
            "score": q.get("score"),
            "correct_answer": q.get("correct_answer"),
            "correct_count": correct,
            "total_count": len(judged),
            "submitted_count": len(graded_vals),
            "pending_count": len(graded_vals) - len(judged),
            "correct_rate": round(correct / max(len(judged), 1) * 100, 1),
        })

    rates = []
    for a in attempts:
        if a.get("pending_ai"):
            continue
        try:
            rates.append(round(float(a.get("score") or 0) / max(paper_total, 1) * 100, 1))
        except (TypeError, ValueError):
            continue
    class_stats = {
        "student_count": len(urows),
        "submitted_count": len(attempts),
        "graded_count": sum(1 for a in attempts if not a.get("pending_ai")),
        "participation_rate": round(len(attempts) / max(len(urows), 1) * 100, 1),
        "total_score": paper_total,
        "avg_score": round(sum(float(a.get("score") or 0) for a in attempts)
                           / max(len(attempts), 1), 1),
        "avg_rate": round(sum(rates) / len(rates), 1) if rates else None,
        "high_rate": max(rates) if rates else None,
        "low_rate": min(rates) if rates else None,
        "pass_rate": round(sum(1 for r in rates if r >= 60) / len(rates) * 100, 1) if rates else None,
    }

    sess_dict = dict(sess)
    sess_dict["target_students"] = target_students

    return {
        "session": sess_dict,
        "questions": questions,
        "attempts": attempts,
        "students": students,
        "question_stats": question_stats,      # R1: 每题正确率
        "stats": class_stats,                  # R1: 班级总体统计
        # S-GRADING: 整场练习还有多少题在后台批改 / 待人工批改
        "pending_ai_total": sum(a.get("pending_ai") or 0 for a in attempts),
        "pending_review_total": sum(a.get("pending_review") or 0 for a in attempts),
        "is_owner": is_owner,
    }


@router.get("/sessions/{session_id}/ai-analysis", summary="AI 分析同步练习答题数据")
async def practice_ai_analysis(session_id: int, request: Request):
    """R1: 同步练习的 AI 学情分析(与随堂测验 /quizzes/{id}/ai-analysis 同构)。

    统计口径直接复用 get_session_detail 里算好的 question_stats / stats —— 那里已经是
    "以批改留痕为准、分母只算已判分人数"的唯一口径, 不再另写一套匹配逻辑。
    """
    user = get_current_user(request)
    role = user.get("role", 2)
    if role not in (0, 1):
        raise HTTPException(status_code=403, detail="仅教师和管理员可查看")

    detail = await get_session_detail(session_id, request)   # 内部已校验创建者/管理员
    sess = detail.get("session") or {}
    questions = detail.get("questions") or []
    stats_by_q = {q["question_id"]: q for q in (detail.get("question_stats") or [])}
    lines = []
    for i, q in enumerate(questions):
        qs = stats_by_q.get(q.get("question_id")) or {}
        lines.append(
            f"第{i + 1}题 ({q.get('type')}): 正确率{qs.get('correct_rate', 0)}% "
            f"({qs.get('correct_count', 0)}/{qs.get('total_count', 0)}人) 满分{q.get('score')}分\n"
            f"  题目：{str(q.get('question_text') or '')[:100]}\n"
        )
    stats_text = "\n".join(lines) or "（暂无作答数据）"

    from backend.ai_task_manager import task_manager

    async def _do_analysis() -> dict[str, Any]:
        from backend.prompts.practice import PRACTICE_ANALYSIS_PROMPT
        from backend.prompts import apply_skills

        keys = get_api_keys(user["username"])
        api_key = keys[0] if keys and keys[0] else ""
        if not api_key:
            raise HTTPException(status_code=400, detail="未配置 API Key")

        def _safe(s):
            return str(s).replace('{', '{{').replace('}', '}}')

        cs = detail.get("stats") or {}
        prompt = f"{build_ai_role()}" + PRACTICE_ANALYSIS_PROMPT.format(
            practice_title=_safe(sess.get("title") or ""),
            subject=_safe(sess.get("subject") or ""),
            knowledge_points=_safe(sess.get("knowledge_points") or ""),
            expected_count=cs.get("student_count", 0),
            submitted_count=cs.get("submitted_count", 0),
            participation_rate=cs.get("participation_rate", 0),
            avg_rate=cs.get("avg_rate") if cs.get("avg_rate") is not None else "-",
            question_stats=_safe(stats_text),
        )
        prompt = apply_skills(prompt, "practice")
        analysis = await call_ai_async(prompt, api_key, use_kb=False)
        # 落库缓存：Word 导出只读这一份，不再二次调用模型（与考试分析报告同一套做法）
        try:
            save_report("practice_report", f"pa:{session_id}", analysis or "",
                        user.get("username", ""),
                        {"session_id": session_id, "title": sess.get("title") or ""})
        except Exception as e:  # 缓存失败不影响分析本身
            logger.warning("[practice] 学情分析入缓存失败 session=%s: %s", session_id, e)
        return {
            "analysis": analysis,
            "question_stats": detail.get("question_stats") or [],
            "class_stats": cs,
        }

    task_id = await task_manager.create_task(
        description=f"练习 #{session_id} AI 学情分析",
        coro_factory=_do_analysis,
        dedupe_key=f"practice-ai:{session_id}", max_concurrent=4,
    )
    return {"task_id": task_id, "message": "AI 分析已提交，请稍后查询结果"}


@router.get("/sessions/{session_id}/ai-analysis/export", summary="导出同步练习 AI 学情分析为 Word 文档")
async def export_practice_ai_analysis(session_id: int, request: Request):
    """只读已生成的分析缓存（页面点过「AI 分析」才有），不再重复调用模型"""
    user = get_current_user(request)
    if user.get("role", 2) == 2:
        raise HTTPException(status_code=403, detail="仅教师和管理员可导出")
    detail = await get_session_detail(session_id, request)   # 内部已校验创建者/管理员
    sess = detail.get("session") or {}

    report = get_latest_report("practice_report", f"pa:{session_id}")
    if not report or not (report.get("content") or "").strip():
        raise HTTPException(status_code=409, detail="请先在页面点「AI 分析」生成学情分析，再导出")

    title = sess.get("title") or f"练习 #{session_id}"
    from backend.ai_report_cache import docx_response
    cs = detail.get("stats") or {}
    qs = detail.get("question_stats") or []
    tables = []
    if cs:
        tables.append({"heading": "附录一：完成概览", "columns": ["指标", "数值"], "rows": [
            ["应完成人数", cs.get("student_count")],
            ["已提交", cs.get("submitted_count")],
            ["已判分", cs.get("graded_count")],
            ["提交率", f"{cs.get('participation_rate')}%"],
            ["平均得分率", f"{cs.get('avg_rate')}%" if cs.get("avg_rate") is not None else "-"],
        ]})
    if qs:
        tables.append({"heading": "附录二：每题正确率",
                       "columns": ["题号", "题型", "分值", "正确率%", "答对/已判", "本题批改中"],
                       "rows": [[i + 1, question_type_label(q.get("type")), q.get("score"), q.get("correct_rate"),
                                 f"{q.get('correct_count')}/{q.get('total_count')}",
                                 q.get("pending_count")] for i, q in enumerate(qs)]})
    return docx_response(
        f"同步练习学情分析 - {title}",
        f"知识点：{sess.get('knowledge_points') or '-'}  生成时间：{report.get('created_at', '')}",
        report.get("content") or "",
        f"练习学情分析_{title}.docx",
        tables)


@router.post("/sessions/{session_id}/notify-unsubmitted", summary="一键提醒未提交学生")
async def notify_unsubmitted(session_id: int, request: Request):
    """P1-6: 教师一键提醒该练习尚未提交的学生(通知中心)"""
    user = get_current_user(request)
    role = user.get("role", 2)
    if role not in (0, 1):
        raise HTTPException(status_code=403, detail="权限不足")

    detail = await get_session_detail(session_id, request)   # 权限与名单口径共用
    sess = detail.get("session") or {}
    # 二轮审查：草稿练习学生端根本看不到，"提醒未交"只会把没发布的活动推给全任教范围
    if (sess.get("status") or "").strip() == "draft":
        raise HTTPException(status_code=400, detail="该练习还是草稿（学生看不到），请先发布再提醒")
    todo = [s["username"] for s in (detail.get("students") or []) if not s.get("submitted")]
    if not todo:
        return {"message": "所有学生都已提交，无需提醒", "notified": 0}

    from backend.api.notification_router import notify_users
    from backend.text_utils import clip
    notify_users(
        todo, "info",
        f"请完成同步练习「{clip(sess.get('title') or '', 30)}」",
        f"知识点：{sess.get('knowledge_points') or '-'}，共 {sess.get('question_count') or 0} 题。",
        "/practice",
        source_type="practice", source_id=str(session_id),
    )
    logger.info(f"教师 {user['username']} 提醒练习 {session_id} 未提交学生 {len(todo)} 人")
    return {"message": f"已提醒 {len(todo)} 名学生", "notified": len(todo)}


@router.delete("/sessions/{session_id}")
async def delete_session(session_id: int, request: Request):
    """[教师] 删除练习任务"""
    user = get_current_user(request)
    username = user["username"]
    role = user.get("role", 2)
    if role not in (0, 1):
        raise HTTPException(status_code=403, detail="权限不足")

    sess = execute_query_one("SELECT * FROM practice_sessions WHERE id=?", (session_id,))
    if not sess:
        raise HTTPException(status_code=404, detail="练习不存在")
    if not _can_manage_session(sess, username, role):
        raise HTTPException(status_code=403, detail="只能删除自己的练习")

    left = execute_query_one("SELECT COUNT(*) c FROM practice_attempts WHERE session_id=?", (session_id,))
    logger.info(f"删除练习 {session_id}(操作者 {username}): 连带清除 {left['c'] if left else 0} 条学生提交记录")
    execute_update("DELETE FROM practice_attempts WHERE session_id=?", (session_id,))
    execute_update("DELETE FROM practice_session_questions WHERE session_id=?", (session_id,))
    from backend.review_cleanup import delete_reviews_for_source
    delete_reviews_for_source("practice", session_id)
    # 清理关联的积分奖励(P14: 原来用只读 helper 执行 DELETE, 事务不提交被静默回滚, 奖励记录永久残留)
    from backend.reward_engine import activity_reward_students, recompute_students
    _affected = activity_reward_students([("practice", session_id)])
    db_execute_update(
        "DELETE FROM activity_rewards WHERE activity_type='practice' AND activity_id=?",
        (str(session_id),),
    )
    execute_update("DELETE FROM practice_sessions WHERE id=?", (session_id,))
    recompute_students(_affected)          # 缺陷A：删流水必须就地重算总分
    return {"message": "已删除"}


@router.put("/sessions/{session_id}")
async def update_session(session_id: int, req: PracticeUpdate, request: Request):
    """[教师] 修改练习名称（草稿/进行中/已结束都可改，不影响已收的答卷）"""
    user = get_current_user(request)
    username = user["username"]
    role = user.get("role", 2)
    if role not in (0, 1):
        raise HTTPException(status_code=403, detail="权限不足")

    sess = execute_query_one("SELECT * FROM practice_sessions WHERE id=?", (session_id,))
    if not sess:
        raise HTTPException(status_code=404, detail="练习不存在")
    if not _can_manage_session(sess, username, role):
        raise HTTPException(status_code=403, detail="只能修改自己的练习")

    updates: list[str] = []
    params: list[Any] = []
    if req.title is not None:
        title = req.title.strip()
        if not title:
            raise HTTPException(status_code=400, detail="练习名称不能为空")
        if len(title) > 100:
            raise HTTPException(status_code=400, detail="练习名称过长（最多 100 字）")
        updates.append("title = ?")
        params.append(title)
    if not updates:
        return {"message": "没有需要修改的内容"}

    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    updates.append("updated_at = ?")
    params.append(now)
    params.append(session_id)
    execute_update(f"UPDATE practice_sessions SET {', '.join(updates)} WHERE id=?", tuple(params))
    return {"message": "已更新", "title": req.title.strip() if req.title is not None else ""}


@router.put("/sessions/{session_id}/end")
async def end_session(session_id: int, request: Request):
    """[教师] 结束练习任务（学生不可再进入/提交；已提交的成绩与记录保留）"""
    user = get_current_user(request)
    username = user["username"]
    role = user.get("role", 2)
    if role not in (0, 1):
        raise HTTPException(status_code=403, detail="权限不足")

    sess = execute_query_one("SELECT * FROM practice_sessions WHERE id=?", (session_id,))
    if not sess:
        raise HTTPException(status_code=404, detail="练习不存在")
    if not _can_manage_session(sess, username, role):
        raise HTTPException(status_code=403, detail="只能结束自己的练习")

    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    execute_update("UPDATE practice_sessions SET status='ended', updated_at=? WHERE id=?", (now, session_id))
    return {"message": "已结束"}


def _practice_question_stats(session_id: int) -> tuple[int, int]:
    """发布前的硬指标：题目数、分值合计（都不达标不许放给学生）"""
    row = execute_query_one(
        "SELECT COUNT(*) AS n, COALESCE(SUM(score), 0) AS total "
        "FROM practice_session_questions WHERE session_id=?",
        (session_id,),
    ) or {}
    return int(row.get("n") or 0), int(row.get("total") or 0)


@router.post("/sessions/{session_id}/publish")
async def publish_session(session_id: int, request: Request):
    """[教师] 发布草稿（draft → active）：发布后学生才看得到、才能作答"""
    user = get_current_user(request)
    username = user["username"]
    role = user.get("role", 2)
    if role not in (0, 1):
        raise HTTPException(status_code=403, detail="权限不足")
    sess = execute_query_one("SELECT * FROM practice_sessions WHERE id=?", (session_id,))
    if not sess:
        raise HTTPException(status_code=404, detail="练习不存在")
    if not _can_manage_session(sess, username, role):
        raise HTTPException(status_code=403, detail="只能发布自己的练习")

    status = (sess.get("status") or "").strip()
    if status == "active":
        return {"message": "该练习已在进行中", "status": "active"}
    if status in ("ended", "closed"):
        raise HTTPException(status_code=400, detail="已结束的练习请用「重新开启」")
    n, total = _practice_question_stats(session_id)
    if n <= 0:
        raise HTTPException(status_code=400, detail="练习里还没有题目，无法发布")
    if total <= 0:
        raise HTTPException(status_code=400, detail="题目分值合计为 0，无法发布")

    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    execute_update("UPDATE practice_sessions SET status='active', updated_at=? WHERE id=?", (now, session_id))
    logger.info(f"教师 {username} 发布练习 {session_id}（{n} 题 / {total} 分）")
    return {"message": "已发布", "status": "active"}


@router.post("/sessions/{session_id}/reopen")
async def reopen_session(session_id: int, request: Request):
    """[教师] 重新开启（ended → active）：已交的答卷与积分都不动"""
    user = get_current_user(request)
    username = user["username"]
    role = user.get("role", 2)
    if role not in (0, 1):
        raise HTTPException(status_code=403, detail="权限不足")
    sess = execute_query_one("SELECT * FROM practice_sessions WHERE id=?", (session_id,))
    if not sess:
        raise HTTPException(status_code=404, detail="练习不存在")
    if not _can_manage_session(sess, username, role):
        raise HTTPException(status_code=403, detail="只能开启自己的练习")

    status = (sess.get("status") or "").strip()
    if status == "active":
        return {"message": "该练习已在进行中", "status": "active"}
    if status not in ("ended", "closed"):
        raise HTTPException(status_code=400, detail="只有已结束的练习才能重新开启")

    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    execute_update("UPDATE practice_sessions SET status='active', updated_at=? WHERE id=?", (now, session_id))
    logger.info(f"教师 {username} 重新开启练习 {session_id}")
    return {"message": "已重新开启", "status": "active"}


@router.post("/sessions/{session_id}/grade-now")
async def grade_practice_now(session_id: int, request: Request):
    """[教师] 立刻批改该练习的主观题，不等后台轮次(S-GRADING)

    走 ai_task_manager，前端用 pollAiTask 看进度；dedupe_key 保证连点/刷新不会重复评。
    """
    user = get_current_user(request)
    username = user["username"]
    role = user.get("role", 2)
    if role not in (0, 1):
        raise HTTPException(status_code=403, detail="仅教师和管理员可发起批改")
    sess = execute_query_one("SELECT * FROM practice_sessions WHERE id=?", (session_id,))
    if not sess:
        raise HTTPException(status_code=404, detail="练习不存在")
    if not _can_manage_session(sess, username, role):
        raise HTTPException(status_code=403, detail="只能批改自己布置的练习")

    pend = execute_query(
        "SELECT COUNT(*) c FROM practice_attempts WHERE session_id=? AND ai_pending=1",
        (session_id,),
    )
    if not pend or not pend[0]["c"]:
        return {"task_id": "", "message": "没有待批改的主观题", "pending_sessions": 0}

    from backend.ai_grading import drain_async
    from backend.ai_task_manager import task_manager

    task_id = await task_manager.create_task(
        description=f"同步练习 #{session_id} 主观题批改",
        coro_factory=lambda: drain_async(only_source="practice", only_activity=str(session_id)),
        owner_username=username,
        dedupe_key=f"practice-grade:{session_id}",
        reuse_completed=False,   # 再点一次就得真再批一轮
    )
    return {"task_id": task_id, "message": "批改已开始", "pending_sessions": pend[0]["c"]}


@router.post("/review")
async def review_practice_attempt(req: PracticeReviewRequest, request: Request):
    """[教师] 复核练习批改结果：逐题改分/补评语，或直接改总分(S-GRADE)

    练习此前「AI 判完即定稿」，误判无人可纠；本接口对齐考试模块的复核链路
    (exam_router: POST /review)。改分后逐题 score 覆盖、graded_by 记为 teacher、
    该题撤销 needs_review，attempt.score 按新逐题分重算；学生端刷新即见最终分。

    S-GRADING(B4)：复核后判定翻转的题会同步错题本（改对→标掌握，改错→入本），
    并按终评分重发等级积分（award_grade 自带档位幂等，同档不重发）。
    """
    user = get_current_user(request)
    username = user["username"]
    role = user.get("role", 2)
    if role not in (0, 1):
        raise HTTPException(status_code=403, detail="仅教师和管理员可复核批改")

    attempt = execute_query_one("SELECT * FROM practice_attempts WHERE id=?", (req.attempt_id,))
    if not attempt:
        raise HTTPException(status_code=404, detail="答题记录不存在")
    sess = execute_query_one("SELECT * FROM practice_sessions WHERE id=?", (attempt["session_id"],))
    if not sess:
        raise HTTPException(status_code=404, detail="练习不存在")
    if not _can_manage_session(sess, username, role):
        raise HTTPException(status_code=403, detail="只能复核自己布置的练习")

    answers = attempt.get("answers")
    if isinstance(answers, str):
        try:
            answers = json.loads(answers)
        except (json.JSONDecodeError, TypeError):
            answers = {}
    if not isinstance(answers, dict):
        answers = {}
    from copy import deepcopy
    before_answers = deepcopy(answers)   # B4: 错题本回滚以复核前判定为基准

    touched = False
    touched_keys: set[str] = set()
    for qid, new_score in (req.question_scores or {}).items():
        one = answers.get(str(qid))
        if not isinstance(one, dict):
            continue
        try:
            val = max(0.0, float(new_score))
        except (TypeError, ValueError):
            continue
        mx = float(one.get("max_score") or 0)
        if mx:
            val = min(val, mx)                      # 逐题改分不得越过该题满分
        one["score"] = round(val, 1)
        one["is_correct"] = one["score"] >= mx * 0.6
        one["teacher_adjusted"] = True
        one["graded_by"] = "teacher"
        one["grading"] = "graded"          # 教师已定分, 不再进后台批改队列
        one.pop("needs_review", None)
        touched = True
        touched_keys.add(str(qid))

    for qid, comment in (req.question_comments or {}).items():
        one = answers.get(str(qid))
        if isinstance(one, dict):
            one["teacher_comment"] = str(comment or "").strip()[:1000]
            touched = True

    if not touched and req.teacher_score is None and not (req.teacher_comment or "").strip():
        raise HTTPException(status_code=400, detail="没有需要保存的修改")

    final_score = attempt.get("score") or 0
    if touched:
        final_score = round(sum(
            float(v.get("score") or 0) for v in answers.values() if isinstance(v, dict)
        ), 1)
    if req.teacher_score is not None:
        final_score = round(max(float(req.teacher_score), 0), 1)

    # S-GRADING: 本次复核前该答卷是否还有题在后台队列里(决定要不要补结算)
    was_pending = bool(attempt.get("ai_pending"))

    # status 保持 submitted 不动：活动监测/仪表盘的参与人数按 status='submitted' 统计
    updates = ["teacher_reviewed = 1", "graded_by = ?", "ai_pending = ?"]
    params: list[Any] = [username, 1 if _pending_keys(answers) else 0]
    if req.teacher_score is not None:
        updates.append("teacher_score = ?")
        params.append(final_score)
    if req.teacher_comment is not None:
        updates.append("teacher_comment = ?")
        params.append(req.teacher_comment.strip()[:2000])
    if touched or req.teacher_score is not None:
        updates += ["score = ?", "answers = ?"]
        params += [final_score, json.dumps(answers, ensure_ascii=False)]
    params.append(attempt["id"])
    execute_update(f"UPDATE practice_attempts SET {', '.join(updates)} WHERE id=?", tuple(params))

    # 教师把最后一题定分时, 补做积分与错题本结算(与后台批改器同一入口)。
    # 只在「原本挂在后台待批改」时补一次; 平时改分不再重复结算, 免得错题次数与积分重复累加。
    if was_pending and not _pending_keys(answers):
        try:
            again = execute_query_one("SELECT * FROM practice_attempts WHERE id=?", (attempt["id"],))
            if again:
                _settle_practice_attempt(again, wrong_only_keys=touched_keys)
        except Exception as settle_err:
            logger.warning(f"练习结算失败 attempt={req.attempt_id}: {settle_err}")

    # S-GRADING(B4): 常规改判(不在收尾路径上)时回写错题本
    if touched_keys and not (was_pending and not _pending_keys(answers)):
        try:
            from backend.grading_state import diff_bookkeeping
            from backend.api.wrong_book_router import record_wrong_answers, mark_wrong_mastered
            newly_correct, newly_wrong = diff_bookkeeping(before_answers, answers)
            if newly_correct:
                mark_wrong_mastered(attempt["student_username"], newly_correct)
            if newly_wrong:
                record_wrong_answers(attempt["student_username"], attempt["session_id"],
                                     newly_wrong, source="practice")
        except Exception as bk_err:
            logger.warning(f"练习复核账目回写失败 attempt={req.attempt_id}: {bk_err}")

    # S2: 只改总分(未动逐题判定)也要按新分补高档; was_pending 刚收尾过的不重复发
    if not was_pending and (touched_keys or req.teacher_score is not None) and not _pending_keys(answers):
        try:
            from backend.reward_engine import award_grade
            award_grade(attempt["student_username"], "practice", str(attempt["session_id"]),
                        float(final_score or 0), float(attempt.get("total_score") or 0),
                        sess.get("title") or f"练习#{attempt['session_id']}")
        except Exception as rw_err:
            logger.warning(f"练习复核补档失败 attempt={req.attempt_id}: {rw_err}")

    logger.info(f"教师 {username} 复核练习成绩 attempt={req.attempt_id}: "
                f"{attempt.get('score')} → {final_score}")
    return {
        "message": "已保存批改",
        "attempt_id": attempt["id"],
        "score": final_score,
        "total_score": attempt.get("total_score") or 0,
        "teacher_reviewed": 1,
        "results": answers,
    }


# ════════════════════════════════════════════
# 学生端
# ════════════════════════════════════════════

# ════════════════════════════════════════════
# 学生端
# ════════════════════════════════════════════

@router.get("/my-sessions")
async def list_my_practices(request: Request):
    """[学生] 查看分配给自己的练习任务"""
    user = get_current_user(request)
    if user.get("role", 2) != 2:
        # 教师/管理员查看自己布置的练习
        return await list_teacher_sessions(request)
    # A2: 学生分支全是同步 SQLite 调用 —— 丢 anyio 线程池，别占事件循环（响应逐字段不变）
    return await run_in_threadpool(_list_student_practices, user)


def _list_student_practices(user: dict[str, Any]) -> dict[str, Any]:
    """[学生] 练习列表的同步实现（只由 list_my_practices 丢线程池调用）。"""
    username = user["username"]
    grade, cls = _student_scope(username)

    # P9: 可见性只由 target_* 决定。旧实现额外要求"发布者必须是本班教师或管理员",
    #     导致①任教该课程但未列该班的教师发的年级练习学生永远看不到;
    #     ②系统自动生成的错题巩固练习(creator=system)学生看不到。
    # 学生可见：进行中的 + **自己已交过的已结束练习**。
    # 旧写法只放 active，老师一点「结束」，学生连自己交过的记录都看不到了
    # （加了发布开关后老师会频繁结束，必须把这条补上）。
    rows = execute_query(
        """SELECT ps.*,
                  (SELECT COUNT(*) FROM practice_attempts pa
                    WHERE pa.session_id = ps.id AND pa.student_username = ?) AS attempted
                  ,(SELECT pa.score FROM practice_attempts pa
                     WHERE pa.session_id = ps.id AND pa.student_username = ?) AS my_score
           FROM practice_sessions ps
           WHERE (
                   ps.status = 'active'
                   OR (
                     ps.status IN ('ended', 'closed')
                     AND EXISTS (SELECT 1 FROM practice_attempts pa2
                                  WHERE pa2.session_id = ps.id AND pa2.student_username = ?)
                   )
                 )
             AND (
               (COALESCE(ps.target_students, '') <> '' AND ps.target_students LIKE ?)
               OR
               (COALESCE(ps.target_students, '') = ''
                 AND (
                   COALESCE(ps.target_scope, '') <> ''
                   OR COALESCE(ps.target_grade, '') = ''
                   OR ps.target_grade = ?
                   OR ps.target_grade LIKE ?
                 ))
             )
           ORDER BY CASE WHEN ps.status = 'active' THEN 0 ELSE 1 END, ps.created_at DESC""",
        (username, username, username, f'%"{username}"%', grade, f"%{grade}%"),
    )
    # 精确判定(班级归一化 + 定向名单成员), SQL 只做粗筛
    # A3: 请求级 memo —— 同一 creator 的管辖范围只判一次（退出 with 即丢）
    from backend.permission_service import visibility_memo_scope
    with visibility_memo_scope():
        visible = [r for r in rows if _session_visible_to_student(r, username, grade, cls)]
    creator_map = _user_info_map({r["creator_username"] for r in visible if r.get("creator_username")})

    result = []
    for s_ in visible:
        result.append({
            "id": s_["id"], "title": s_["title"],
            "knowledge_points": s_["knowledge_points"],
            "subject": s_["subject"], "question_count": s_["question_count"],
            "total_score": s_["total_score"],
            "creator_name": creator_map.get(s_.get("creator_username", ""), {}).get("name") or s_.get("creator_username", ""),
            "source": s_.get("source") or "teacher",
            "status": (s_.get("status") or "active"),
            "attempted": bool(s_["attempted"]),
            "score": s_.get("my_score"),
            "created_at": s_["created_at"],
        })

    return {"sessions": result}


def _existing_attempt_payload(existing: dict) -> dict:
    """已提交记录 → 与首次提交同构的返回体(避免并发时重复判分)"""
    raw = existing.get("answers")
    try:
        graded = json.loads(raw) if isinstance(raw, str) else (raw or {})
    except (json.JSONDecodeError, TypeError):
        graded = {}
    if not isinstance(graded, dict):
        graded = {}
    tot = max(existing.get("total_score") or 0, 1)
    pending = _pending_keys(graded)
    return {
        "score": existing.get("score") or 0,
        "total_score": existing.get("total_score") or 0,
        "accuracy": round((existing.get("score") or 0) / tot * 100, 1),
        "results": graded,
        "submitted_at": existing.get("submitted_at"),
        "pending_ai": len(pending),
        "note": "你已提交过此练习，以下是已有成绩",
        "reward_note": ("主观题批改中，成绩与积分稍后更新" if pending else "积分奖励已发放"),
    }


@router.get("/my-sessions/{session_id}")
async def get_my_practice(session_id: int, request: Request):
    """[学生] 获取练习题目（开始答题）"""
    user = get_current_user(request)
    username = user["username"]

    sess = execute_query_one("SELECT * FROM practice_sessions WHERE id=?", (session_id,))
    if not sess:
        raise HTTPException(status_code=404, detail="练习不存在")

    # 检查是否已提交
    existing = execute_query_one(
        "SELECT * FROM practice_attempts WHERE session_id=? AND student_username=?",
        (session_id, username),
    )
    if existing:
        # 已提交过 → 直接返回结果（练习结束后仍可查看成绩）
        return await _get_practice_result(session_id, username)

    # P2/P4: 未分配给该生或已结束的练习不允许再开始作答
    _assert_student_session(sess, username)

    questions = execute_query(
        """SELECT psq.id as eq_id, psq.sort_order, psq.score,
                  qb.id, qb.type, qb.question_text, qb.options, qb.difficulty,
                  qb.svg_content, qb.has_svg, qb.media_files
           FROM practice_session_questions psq
           JOIN question_bank qb ON qb.id = psq.question_id
           WHERE psq.session_id=? ORDER BY psq.sort_order""",
        (session_id,),
    )
    for q in questions:
        for field in ("options", "media_files"):
            raw = q.get(field)
            if isinstance(raw, str) and raw.strip():
                try:
                    q[field] = json.loads(raw)
                except (json.JSONDecodeError, TypeError):
                    q[field] = None
            elif not raw:
                q[field] = [] if field == "media_files" else None

    sess_dict = dict(sess)
    sess_dict.pop("target_students", None)  # 不把其他学生名单下发给个人

    return {"session": sess_dict, "questions": questions}


@router.post("/my-sessions/{session_id}/submit")
def submit_practice(session_id: int, req: PracticeSubmitRequest, request: Request):
    """[学生] 提交练习答案"""
    user = get_current_user(request)
    username = user["username"]
    role = user.get("role", 2)
    if role != 2:
        raise HTTPException(status_code=403, detail="仅学生可提交")

    sess = execute_query_one("SELECT * FROM practice_sessions WHERE id=?", (session_id,))
    if not sess:
        raise HTTPException(status_code=404, detail="练习不存在")

    # 防重复提交 — 如已提交，直接返回已有成绩
    existing = execute_query_one(
        "SELECT * FROM practice_attempts WHERE session_id=? AND student_username=?",
        (session_id, username),
    )
    if existing:
        return _existing_attempt_payload(existing)

    # P2/P4: 练习必须仍在进行且确实分配给了该生(否则可枚举 session 刷参与积分)
    _assert_student_session(sess, username)

    questions = execute_query(
        """SELECT qb.id, qb.type, qb.correct_answer, qb.question_text, psq.score
           FROM practice_session_questions psq
           JOIN question_bank qb ON qb.id = psq.question_id
           WHERE psq.session_id=? ORDER BY psq.sort_order""",
        (session_id,),
    )
    if not questions:
        raise HTTPException(status_code=400, detail="该练习没有可作答的题目")

    total = 0
    earned = 0.0
    graded: dict[str, Any] = {}
    student_answers = req.answers or {}

    def _ans_of(qid: Any) -> str:
        v = student_answers.get(str(qid), "")
        return "" if v is None else str(v)

    # P5: 主观题一律要有人批改; S-FILL: 填空题先走「逐空精确比对」, 判不准才降级 AI
    subj_questions = [q for q in questions if q["type"] in AI_GRADED_TYPES]
    fill_questions = [q for q in questions if q["type"] in FILL_TYPES]
    obj_questions = [q for q in questions
                     if q["type"] not in AI_GRADED_TYPES and q["type"] not in FILL_TYPES]

    def _keyword_fallback(q: dict, student_ans: str) -> dict:
        """AI 不可用/调用失败时的兜底判分（规则见 backend.grading_rules.keyword_fallback：
        按要点命中比例给分，切不出可比对要点则不猜分、标 needs_review 交教师）"""
        return _keyword_rule(q["correct_answer"], q["score"] or 10, student_ans)

    # 客观题：归一化后精确匹配(P7: 多选 AC 与 CA 等价)
    for q in obj_questions:
        qid = str(q["id"])
        student_ans = _ans_of(q["id"])
        correct = q["correct_answer"] or ""
        q_score = q["score"] or 10
        _qtype = str(q.get("type") or "")
        _opts = _opts_of(q.get("options"))
        is_correct = _is_correct_objective(student_ans, correct, _opts, _qtype)
        if _qtype == "multiple":
            from backend.answer_norm import score_multiple_choice
            q_earned = score_multiple_choice(student_ans, correct, _opts, q_score)
        else:
            q_earned = q_score if is_correct else 0
        earned += q_earned
        total += q_score
        graded[qid] = {
            "student_answer": student_ans, "correct_answer": correct,
            "score": q_earned, "max_score": q_score,
            "is_correct": is_correct, "graded_by": "exact",
        }

    # 填空题：规则判分优先, 判不准的并入 AI 批改队列
    ai_questions = list(subj_questions)
    for q in fill_questions:
        one = _grade_fill_by_rule(q, _ans_of(q["id"]))
        if one is None:
            ai_questions.append(q)
            continue
        graded[str(q["id"])] = one
        earned += one["score"]
        total += one["max_score"]

    # 主观题：S-GRADING —— 不在提交请求里等 AI，改由后台批改器按题合并批量评分
    pending_ai = 0
    if ai_questions:
        api_key, _ = get_api_keys(username)
        if (api_key or "").strip():
            queued = 0                   # R1: 只数真正入队的题(C6 空白当场定稿的不算)
            for q in ai_questions:
                qid = str(q["id"])
                q_max = float(q["score"] or 10)
                if not _ans_of(q["id"]).strip():
                    # C6: 空白当场定 0 分, 不占后台额度(进错题本, 教师复核可改)
                    graded[qid] = _blank_zero(q["correct_answer"], q_max, "")
                    total += q_max
                    continue
                graded[qid] = {
                    "student_answer": _ans_of(q["id"]),
                    "correct_answer": q["correct_answer"] or "",
                    "score": 0,
                    "max_score": q_max,
                    "is_correct": False,
                    "grading": "pending",       # 待后台批改
                    "graded_by": "queued",
                    "feedback": "",
                }
                total += q_max                  # 满分照常计入, 得分率才有意义
                queued += 1
            pending_ai = queued
        else:
            # 没配 AI Key: 当场按要点兜底并标「待教师批改」, 不占用后台队列
            for q in ai_questions:
                qid = str(q["id"])
                if not _ans_of(q["id"]).strip():
                    one = _blank_zero(q["correct_answer"], q["score"] or 10, "")   # C6
                else:
                    one = _keyword_fallback(q, _ans_of(q["id"]))
                graded[qid] = one
                earned += one["score"]
                total += one["max_score"]

    earned = round(earned, 2)
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    try:
        execute_insert(
            """INSERT INTO practice_attempts (session_id, student_username, answers, score, total_score,
                       status, submitted_at, ai_pending)
               VALUES (?,?,?,?,?,'submitted',?,?)""",
            (session_id, username, json.dumps(graded, ensure_ascii=False), earned, total, now,
             1 if pending_ai else 0),
        )
    except sqlite3.IntegrityError:
        # P6: 并发重复提交撞上唯一约束 → 返回既有成绩, 不再 500 丢学生答案
        again = execute_query_one(
            "SELECT * FROM practice_attempts WHERE session_id=? AND student_username=?",
            (session_id, username),
        )
        if again:
            logger.info(f"学生 {username} 重复提交练习 {session_id}, 返回既有成绩")
            return _existing_attempt_payload(again)
        raise

    # ── 结算：参与分与成绩无关, 当场发; 错题本与等级积分等判分完整再结算 ──
    if not pending_ai:
        # B1: 结算异步化 —— 判分 + 写 practice_attempts 已完成，学生立刻拿到分数；
        # 错题本 / 等级积分 / 参与分 走后台线程（_spawn_bg）。_settle_practice_attempt 与
        # reward_engine 的 award_* 均自带幂等（upsert / INSERT OR IGNORE + 去重），可安全重入。
        sess_title = sess.get("title", "") or f"练习#{session_id}"
        try:
            _spawn_bg(_settle_practice_after_submit, username, session_id, sess_title,
                      {"session_id": session_id, "student_username": username,
                       "answers": json.dumps(graded, ensure_ascii=False),
                       "score": earned, "total_score": total},
                      name=f"practice-settle-{session_id}-{username}")
        except Exception as wb_err:
            logger.warning(f"练习结算调度失败 (user={username}, session={session_id}): {wb_err}")
            logger.warning(traceback.format_exc())
    else:
        # 主观题还挂在后台批改队列里：先把已判完的客观题记进错题本。
        # 否则批改器一旦没跑（或跑得很慢），这份答卷的错题在错题本里会一直不出现。
        # 积分仍按原样等判完再发 —— 得分没定稿就发分会算错档。
        try:
            _settle_practice_wrong_book(username, session_id, graded)
        except Exception as wb_err:
            logger.warning(f"练习错题预记失败 (user={username}, session={session_id}): {wb_err}")
            logger.warning(traceback.format_exc())
        try:
            from backend.reward_engine import award_participation
            sess_title = sess.get("title", "") or f"练习#{session_id}"
            award_participation(username, "practice", str(session_id), sess_title)
        except Exception as rw_err:
            logger.warning(f"练习参与积分发放失败 (user={username}, session_id={session_id}): {rw_err}")

    logger.info(f"学生 {username} 提交练习 {session_id}: {earned}/{total}")
    return {
        "score": earned, "total_score": total,
        "accuracy": round(earned / max(total, 1) * 100, 1),
        "results": graded,
        "pending_ai": pending_ai,          # >0 表示还有主观题在后台批改
        "reward_note": ("主观题批改中，成绩与积分稍后更新" if pending_ai else "积分奖励已发放"),
    }


async def _get_practice_result(session_id: int, username: str) -> dict[str, Any]:
    """获取已提交的练习结果"""
    attempt = execute_query_one(
        "SELECT * FROM practice_attempts WHERE session_id=? AND student_username=?",
        (session_id, username),
    )
    sess = execute_query_one("SELECT * FROM practice_sessions WHERE id=?", (session_id,))
    if not attempt or not sess:
        raise HTTPException(status_code=404, detail="练习或提交记录不存在")

    answers_data = attempt["answers"]
    try:
        answers_data = json.loads(answers_data) if isinstance(answers_data, str) else (answers_data or {})
    except (json.JSONDecodeError, TypeError):
        answers_data = {}
    if not isinstance(answers_data, dict):
        answers_data = {}

    questions = execute_query(
        """SELECT qb.id, qb.question_text, qb.type, qb.explanation, psq.score,
                  qb.svg_content, qb.has_svg, qb.media_files
           FROM practice_session_questions psq
           JOIN question_bank qb ON qb.id = psq.question_id
           WHERE psq.session_id=? ORDER BY psq.sort_order""",
        (session_id,),
    )

    results = []
    for q in questions:
        qid = str(q["id"])
        ans = answers_data.get(qid)
        # 题目在练习中被删等异常情况下也要有完整字段, 避免前端渲染 undefined
        one = {
            "student_answer": "", "correct_answer": "",
            "score": 0, "max_score": q.get("score") or 0, "is_correct": False,
        }
        if isinstance(ans, dict):
            one.update(ans)
        media = q.get("media_files")
        if isinstance(media, str) and media:
            try:
                media = json.loads(media)
            except (json.JSONDecodeError, TypeError):
                media = []
        results.append({
            "question_id": q["id"],
            "question_text": q["question_text"],
            "type": q["type"],
            "explanation": q.get("explanation", ""),
            "svg_content": q.get("svg_content", ""),
            "has_svg": q.get("has_svg", 0),
            "media_files": media or [],
            **one,
        })

    sess_dict = dict(sess)
    sess_dict.pop("target_students", None)

    return {
        "session": sess_dict,
        "attempt": {
            "score": attempt["score"],
            "total_score": attempt["total_score"],
            "accuracy": round((attempt["score"] or 0) / max(attempt["total_score"] or 0, 1) * 100, 1),
            "submitted_at": attempt["submitted_at"],
            # S-GRADING: 还有几题在后台批改(前端据此显示「AI 批改中」并自动刷新)
            "pending_ai": len(_pending_keys(answers_data)),
            "teacher_reviewed": attempt.get("teacher_reviewed") or 0,
        },
        "results": results,
    }


# ── 共享工具 ──

def _parse_ai_result(text: str) -> list[dict[str, Any]]:
    """解析 AI 返回的 JSON 题目列表（统一容错解析 + 同步练习自己的可答性校验）。

    解析本体走 backend.question_parse（与试题管理同一份「快速三策略 + 8.2 容错层 +
    题干内嵌选项剥离」）；这里额外做同步练习特有的条目校验：截断挽救出来缺答案/
    缺选项的半道题必须丢弃，否则学生拿到一道判不了分的题。
    """
    from backend.question_parse import parse_question_array
    data = parse_question_array(text, scene="practice")
    if not data:
        # 兼容模型只回单个题目对象（统一解析只认数组 / {"questions": [...]} 包装）
        raw = extract_json_from_text(text)
        if isinstance(raw, dict) and "question" in raw:
            from backend.question_parse import repair_questions
            data = repair_questions([raw])   # 这条兜底路径同样要过公式还原
    valid: list[dict[str, Any]] = []
    for q in data:
        if not isinstance(q, dict):
            continue
        if not str(q.get("question") or "").strip():
            continue
        # 截断挽救出来的半道题可能缺 answer/options —— 缺了会判不了分, 丢弃
        if not str(q.get("answer") or "").strip():
            continue
        if q.get("type") in ("single", "multiple", "true_false") and not q.get("options"):
            continue
        valid.append(q)
    if not valid:
        head = (text or "")[:400].replace("\n", "⏎")
        logger.warning(f"[同步练习] AI 出题解析失败, 原始返回({len(text or '')}字符)头部: {head}")
    return valid


# ════════════════════════════════════════════════════════════
# S-GRADING: 主观题「后台批量批改」适配（引擎见 backend/ai_grading.py）
#   提交时: 客观题当场判, 主观题写 grading='pending' + ai_pending=1
#   引擎按题合并多份答案一次 AI 调用, 判完写回并补做积分/错题本结算
# ════════════════════════════════════════════════════════════

# _pending_keys 直接复用引擎里的 pending_keys(判据只有一份)
_pending_keys = pending_keys


def _settle_practice_wrong_book(username: str, sid: Any, graded: dict[str, Any],
                                only_keys: set[str] | None = None) -> None:
    """把这份答卷里"已判完"的题记进错题本（与积分结算分开）。

    only_keys 传集合时只记这批：提交时客观题已经先记过一次，批改完成后再全量记一遍
    会把同一道题的 wrong_count 重复累加，错题次数就失真了。
    """
    from backend.api.wrong_book_router import mark_wrong_mastered, record_wrong_answers

    items = {k: v for k, v in (graded or {}).items()
             if isinstance(v, dict) and v.get("grading") != "pending"
             # B4: 判不准(needs_review)的题不先进错题本 —— 教师复核判定后再回写
             and not v.get("needs_review")
             and (only_keys is None or k in only_keys)}
    correct = {k: v for k, v in items.items() if v.get("is_correct")}
    wrong = {k: v for k, v in items.items() if not v.get("is_correct")}
    if correct:
        mark_wrong_mastered(username, correct)
    if wrong:
        record_wrong_answers(username, sid, wrong, source="practice")


# 批改器本轮刚判完的题号（attempt_id -> keys）：finalize 只补记这批，避免与提交时重复
_PRACTICE_JUST_GRADED: dict[int, set[str]] = {}



def _settle_practice_after_submit(username: str, session_id: int, sess_title: str, attempt: dict) -> None:
    """B1: 练习提交后的结算重活（错题本 / 等级积分 / 参与分）在后台线程跑（逐行照搬改前同步版本）。"""
    try:
        _settle_practice_attempt(attempt)
    except Exception as wb_err:
        logger.warning(f"练习结算失败 (user={username}, session={session_id}): {wb_err}")
        logger.warning(traceback.format_exc())
    try:
        from backend.reward_engine import award_participation
        award_participation(username, "practice", str(session_id), sess_title)
    except Exception as rw_err:
        logger.warning(f"练习参与积分发放失败 (user={username}, session_id={session_id}): {rw_err}")

def _settle_practice_attempt(attempt: dict[str, Any],
                             wrong_only_keys: set[str] | None = None) -> dict[str, Any]:
    """一份练习答卷判分完毕后的结算：等级积分 + 错题本（幂等，可重复调用）

    有主观题待批改时不在提交请求里结算，否则会出现"按 0 分进错题本、少发一档积分，
    几十秒后又变了"的脏账。参与分(award_participation)与成绩无关，仍在提交当场发。
    """
    sid = attempt["session_id"]
    username = attempt["student_username"]
    try:
        graded = json.loads(attempt.get("answers") or "{}")
    except (json.JSONDecodeError, TypeError):
        graded = {}
    if not isinstance(graded, dict):
        graded = {}
    earned = float(attempt.get("score") or 0)
    total = float(attempt.get("total_score") or 0)
    sess = execute_query_one("SELECT title FROM practice_sessions WHERE id=?", (sid,))
    title = (sess or {}).get("title") or f"练习#{sid}"

    try:
        from backend.api.wrong_book_router import check_and_auto_generate_wrong_practice
        _settle_practice_wrong_book(username, sid, graded, wrong_only_keys)
        _spawn_bg(check_and_auto_generate_wrong_practice, username)
    except Exception as wb_err:
        logger.warning(f"练习错题本结算失败 (user={username}, session={sid}): {wb_err}")

    try:
        from backend.reward_engine import award_grade
        award_grade(username, "practice", str(sid), earned, total, title)
    except Exception as rw_err:
        logger.warning(f"练习等级积分结算失败 (user={username}, session={sid}): {rw_err}")
    return {"settled": True, "score": earned, "total": total}


def _practice_fetch_jobs(limit: int) -> list[GradingJob]:
    """取待批改的主观题作业（含题面/参考答案/满分，供批量评分拼 prompt）"""
    rows = execute_query(
        """SELECT id, session_id, student_username, answers
           FROM practice_attempts WHERE ai_pending=1 ORDER BY submitted_at LIMIT ?""",
        (limit,),
    )
    jobs: list[GradingJob] = []
    qcache: dict[int, dict[str, dict[str, Any]]] = {}
    for r in rows or []:
        aid, sid, stu, raw = r["id"], r["session_id"], r["student_username"], r["answers"]
        try:
            graded = json.loads(raw) if isinstance(raw, str) else (raw or {})
        except (json.JSONDecodeError, TypeError):
            graded = {}
        if not isinstance(graded, dict):
            graded = {}
        pend = _pending_keys(graded)
        if not pend:
            execute_update("UPDATE practice_attempts SET ai_pending=0 WHERE id=?", (aid,))
            continue
        if sid not in qcache:
            qcache[sid] = {
                str(q["id"]): q for q in execute_query(
                    """SELECT qb.id, qb.type, qb.question_text, qb.correct_answer,
                              qb.rubric, psq.score
                       FROM practice_session_questions psq
                       JOIN question_bank qb ON qb.id = psq.question_id
                       WHERE psq.session_id=?""",
                    (sid,),
                )
            }
        for key in pend:
            q = qcache[sid].get(str(key))
            if not q:      # 题目已被删, 直接转人工, 别在队列里空转
                _force_review_keys(aid, [key], "题目已从练习中移除，无法自动批改。")
                continue
            jobs.append(GradingJob(
                source="practice", attempt_id=aid, entry_key=str(key), student_username=stu,
                activity_id=str(sid),
                question_text=str(q.get("question_text") or ""),
                ref_answer=str(q.get("correct_answer") or ""),
                max_score=float(q.get("score") or 10),
                answer_text=str((graded.get(key) or {}).get("student_answer") or ""),
                mode="essay" if q.get("type") in ("essay", "subjective") else "short",
                rubric=str(q.get("rubric") or ""),   # C4
            ))
        if len(jobs) >= limit:
            break
    return jobs


def _force_review_keys(attempt_id: int, keys: list[str], reason: str) -> None:
    """判不了的题直接标记待教师批改（并清掉 pending，避免队列死循环）"""
    with get_connection() as conn:
        conn.isolation_level = None
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT answers FROM practice_attempts WHERE id=?", (attempt_id,)).fetchone()
        if not row:
            conn.execute("COMMIT")
            return
        try:
            graded = json.loads(row["answers"]) if isinstance(row["answers"], str) else (row["answers"] or {})
        except (json.JSONDecodeError, TypeError):
            graded = {}
        if not isinstance(graded, dict):
            graded = {}
        for k in keys:
            one = graded.get(k)
            if isinstance(one, dict):
                one["grading"] = "review"
                one["needs_review"] = True
                one["graded_by"] = "none"
                one["feedback"] = reason
        still = _pending_keys(graded)
        conn.execute("UPDATE practice_attempts SET answers=?, ai_pending=? WHERE id=?",
                     (json.dumps(graded, ensure_ascii=False), 1 if still else 0, attempt_id))
        conn.execute("COMMIT")


def _practice_save_batch(attempt_id: int, items: list[tuple[GradingJob, dict[str, Any]]]) -> None:
    """读-改-写一份答卷（BEGIN IMMEDIATE 与教师复核互斥；题态已变的条目不覆盖）"""
    with get_connection() as conn:
        conn.isolation_level = None
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute(
            "SELECT answers, total_score FROM practice_attempts WHERE id=?", (attempt_id,)
        ).fetchone()
        if not row:
            conn.execute("COMMIT")
            return
        try:
            graded = json.loads(row["answers"]) if isinstance(row["answers"], str) else (row["answers"] or {})
        except (json.JSONDecodeError, TypeError):
            graded = {}
        if not isinstance(graded, dict):
            graded = {}
        for job, res in items:
            one = graded.get(job.entry_key)
            if not isinstance(one, dict) or one.get("grading") != "pending":
                continue            # 教师已改/已被别的轮次写回 → 不覆盖
            review = bool(res.get("needs_review"))
            one["grading"] = "review" if review else "graded"
            one["score"] = float(res.get("score") or 0)
            one["max_score"] = job.max_score
            one["is_correct"] = bool(res.get("is_correct"))
            one["graded_by"] = str(res.get("graded_by") or "ai")
            _PRACTICE_JUST_GRADED.setdefault(int(attempt_id), set()).add(job.entry_key)
            note = str(res.get("feedback") or res.get("comment") or "")[:600]
            if note:
                one["feedback"] = note
            if res.get("comment"):
                one["comment"] = str(res["comment"])[:600]
            for extra in ("dimensions", "overall_comment", "improvement_suggestions",
                          "key_points_hit", "key_points_missed"):
                if res.get(extra):
                    one[extra] = res[extra]
            if res.get("grade_meta"):
                one["grade_meta"] = res["grade_meta"]   # C1
            if review:
                one["needs_review"] = True
            else:
                one.pop("needs_review", None)
        earned = round(sum(float(v.get("score") or 0) for v in graded.values() if isinstance(v, dict)), 1)
        still = _pending_keys(graded)
        conn.execute(
            "UPDATE practice_attempts SET answers=?, score=?, ai_pending=? WHERE id=?",
            (json.dumps(graded, ensure_ascii=False), earned, 1 if still else 0, attempt_id),
        )
        conn.execute("COMMIT")


def _practice_finalize_if_done(attempt_id: int) -> None:
    """该份答卷全部判完 → 补做积分，并只补记本轮刚判完的主观题错题。

    只补记这批而不是全量重记：客观题在学生提交时就已进错题本，
    再走一遍会把同一道题的 wrong_count 累加两次。
    """
    just_graded = _PRACTICE_JUST_GRADED.pop(int(attempt_id), None)
    attempt = execute_query_one("SELECT * FROM practice_attempts WHERE id=?", (attempt_id,))
    if not attempt or attempt.get("ai_pending"):
        return
    _settle_practice_attempt(attempt, wrong_only_keys=just_graded)


register_source(SourceAdapter(
    source="practice",
    label="同步练习",
    fetch_jobs=_practice_fetch_jobs,
    save_batch=_practice_save_batch,
    finalize_if_done=_practice_finalize_if_done,
))
