"""
考试发布 API 路由
创建/发布/答题/批改/查分
"""
import asyncio
import json
import traceback
import math
import random
import re
from datetime import datetime
from typing import Any

from fastapi import APIRouter, HTTPException, Request, Query
from pydantic import BaseModel, Field

from backend.grading_state import pending_grading_by_exam, review_suffix
from backend.question_db import (
    execute_query,
    execute_query_one,
    execute_insert,
    execute_update,
)
from backend.api.dependencies import get_current_user
from backend.api.config_router import get_config_value
from backend.auth import is_admin
from backend.database import execute_query as user_query, execute_insert_update as db_update
from backend.logger import logger
from backend.ai_budget import budget

from backend.ai_report_cache import save_report
from backend.question_labels import question_type_label
from backend.api.ai_service import call_ai_async
from backend.prompts import apply_skills, build_ai_role
from backend.async_utils import spawn_bg
from backend.permission_service import check_activity_visibility
# S-GRADING(P2): 主观题后台批量批改引擎(与同步练习/随堂测验共用)
from backend.ai_grading import (GradingJob, SourceAdapter, register_source, pending_keys,
                                clip_answer,
                                GRADING_TEMPERATURE, grading_reference)
# S-GRADING(A2): 考试现场兜底与练习/测验共用 grading_rules 口径(按要点比例给分+待复核)
from backend.grading_rules import (grade_fill_by_rule as _fill_rule,
                                keyword_fallback as _keyword_rule, blank_zero_entry)
from backend.question_db import get_connection
# E1: 考试成绩口径的唯一实现（结果页 / 学情分析 / Excel 导出三处共用）
from backend.exam_stats import (
    exam_graded,
    is_pending as exam_is_pending,
    is_question_correct as exam_is_correct,
    pending_keys as exam_pending_keys,
    question_stats as exam_question_stats,
    score_stats as exam_score_stats,
    attempt_percentage as exam_attempt_percentage,
)
# 2026-10 走查: 分值分配 / 卷面守卫 / 原子写入统一收敛到 backend/exam_scoring.py
from backend import exam_scoring
from backend.sort_order import next_top_sort_order_question_db
# 2026-10 走查第二批: 选题能力统一收敛到 backend/paper_compose.py（与智能组卷页同一引擎）
from backend.paper_compose import (
    difficulty_split,
    get_question_pool,
    ai_fill_gap,
    gap_by_type,
    select_questions_by_ai,
    select_questions_by_rules,
    split_count_by_types,
    stats_of,
    TypeConfigItem,
)

router = APIRouter()


# ── 请求/响应模型 ──

class ExamCreate(BaseModel):
    """创建考试请求"""
    title: str
    description: str = ""
    subject: str = ""  # 默认值由前端传递
    duration: int = 45
    total_score: float = 100
    pass_score: float = 60
    shuffle_questions: bool = True
    shuffle_options: bool = True
    show_result_immediately: bool = False
    max_attempts: int = 1
    start_time: str | None = None
    end_time: str | None = None
    # 目标范围字段
    target_scope: str = "teacher_classes"
    target_grade: str = ""
    target_class: str = ""
    target_users: str = ""


class ExamUpdate(BaseModel):
    """更新考试请求"""
    title: str | None = None
    description: str | None = None
    subject: str | None = None
    duration: int | None = None
    total_score: float | None = None
    pass_score: float | None = None
    shuffle_questions: bool | None = None
    shuffle_options: bool | None = None
    show_result_immediately: bool | None = None
    max_attempts: int | None = None
    start_time: str | None = None
    end_time: str | None = None
    target_scope: str | None = None
    target_grade: str | None = None
    target_class: str | None = None
    target_users: str | None = None


class ExamQuestionAdd(BaseModel):
    """添加试题到考试请求"""
    question_ids: list[int]
    scores: list[float] | None = None  # 每道题的分值，不传则使用默认值


class ExamSubmit(BaseModel):
    """学生提交答案请求"""
    answers: dict[str, Any]  # {question_id: answer}


class AutoSelectRequest(BaseModel):
    """智能选题请求"""
    subject: str | None = None
    question_types: list[str] | None = None
    difficulty: str | None = None
    knowledge_keyword: str | None = None
    # 知识点数组（优先于 knowledge_keyword；名称含顿号时不会被拆碎）
    knowledge_points: list[str] | None = None
    # 旧写法是 `class Config: validate_schema`（Pydantic v1 风格），v2 下永不执行 —— 假校验
    count: int = Field(default=10, ge=1, le=200)
    exclude_existing: bool = True
    # 题库凑不够配额时是否让 AI 补差（默认关：保持"只报缺口、不动判分链路"的老行为）
    fill_by_ai: bool = False


# ── 辅助函数 ──

def _can_manage_exam(username: str, exam: dict[str, Any] | None = None) -> bool:
    """检查是否有管理考试的权限"""
    if is_admin(username):
        return True
    if exam and exam.get("creator_username") == username:
        return True
    return False


def _avg_score(target_total: Any, count: int) -> float:
    """目标总分 / 题量 —— 只用来给组卷 prompt 显示"每题大约几分"。"""
    try:
        n = max(int(count), 1)
        return round(max(float(target_total or 0) / n, exam_scoring.MIN_SCORE), 1)
    except (TypeError, ValueError):
        return 5.0


def _pool_notice(audit: dict[str, Any]) -> str:
    """把候选池的审计翻成给老师看的一句"题从哪来"。

    注意 audit 描述的是**候选池**（一次取满 1000 题），不是本次入卷的那几题，
    所以这里只说池子的构成，不写成"本次有 N 题是兜底题"那种假精确。
    """
    _tiers = (audit or {}).get("tiers") or {}
    _skip = (audit or {}).get("skipped") or {}
    pool_n = int((audit or {}).get("pool") or 0)
    t5_n = int(_tiers.get("T5") or 0)
    bits = []
    if pool_n and t5_n:
        if t5_n >= pool_n:
            bits.append("题库里没有命中该知识点的题，本次全部取自本学科其它内容")
        else:
            bits.append(f"题库中命中该知识点的题只有 {pool_n - t5_n} 道，不足部分取自本学科其它内容")
    if _skip.get("family"):
        bits.append("未限定学科，已放开到全部学科")
    if (audit or {}).get("folded_duplicates"):
        bits.append(f"已折叠 {audit['folded_duplicates']} 道重复题")
    return "；".join(bits)


def _gap_text(gap: float) -> str:
    """委托给 exam_scoring.gap_text —— 发布拦截、存量扫描、选题回报必须说同一套话。"""
    return exam_scoring.gap_text(gap)


def _require_paper_editable(exam: dict[str, Any], action: str) -> dict[str, Any]:
    """改题/改分前的状态与在途答卷守卫，返回影响面供前端二次确认。

    先看考试状态：只有草稿允许管理题目；已发布/已结束一律 409。
    草稿内再挡在线作答（处理历史脏数据），并返回 submitted_attempts 供提示。
    """
    lock = exam_scoring.paper_edit_lock_detail(exam, action)
    if lock:
        raise HTTPException(status_code=409, detail=lock)
    live = exam_scoring.live_attempts(exam)
    if live:
        who = "、".join(str(r.get("student_username") or "") for r in live[:3])
        raise HTTPException(
            status_code=409,
            detail=f"该考试有 {len(live)} 份答卷正在作答中（{who}），{action}会影响他们的判分；"
                   f"请等学生交卷或先结束考试后再改",
        )
    return {"submitted_attempts": exam_scoring.submitted_count(int(exam["id"]))}


def _assert_exam_still_draft(exam_id: int, action: str) -> None:
    """异步组卷/选题在真正写库前复验考试状态，堵住出题期间被发布的竞态。"""
    latest = execute_query_one("SELECT * FROM exams WHERE id = ?", (exam_id,))
    if not latest:
        raise HTTPException(status_code=404, detail="考试不存在")
    lock = exam_scoring.paper_edit_lock_detail(latest, action)
    if lock:
        raise HTTPException(status_code=409, detail=f"{lock}；本次结果未写入")


def _paper_preflight(exam: dict[str, Any]) -> list[str]:
    """发布前体检：卷面必须自洽，否则学生的满分不可达或能超过 100%。

    判定复用 exam_scoring.diagnose —— 与"存量脏数据扫描/修复"是同一份规则，
    不会出现"这里能发布、扫描里却报问题"的两套口径。
    """
    out: list[str] = []
    for issue in exam_scoring.diagnose(exam):
        msg = str(issue["message"])
        if issue["code"] == "total_mismatch":
            msg += "，可在「管理题目」点「自动均分」一键对齐，或在「编辑考试」里改目标总分"
        out.append(msg)
    return out


def _exam_manage_scope(user: dict[str, Any]) -> tuple[bool, str]:
    """(是否管理员, 当前用户名)"""
    return (user.get("role") == 0, str(user.get("username") or ""))


@router.get("/paper-health", summary="扫描存量卷子的结构问题（只读）")
async def scan_paper_health(request: Request):
    """全站扫描每份卷子的"卷面合计 == 目标总分"等不变量，只报告不改数据。

    为什么需要：发布前体检只能拦住新提交，历史上被旧选题逻辑改坏的卷子（实测
    考试 #8 目标 100 / 卷面 12）还静静躺在库里，老师只有发布那一刻才会撞上。
    """
    user = get_current_user(request)
    role = user.get("role", 2)
    if role == 2:
        raise HTTPException(status_code=403, detail="仅教师和管理员可用")
    is_admin, username = _exam_manage_scope(user)

    rows = execute_query(
        """SELECT e.id, e.title, e.status, e.creator_username, e.total_score, e.pass_score,
                  COUNT(eq.id) AS n,
                  ROUND(COALESCE(SUM(CASE WHEN q.status = 'active' THEN eq.score ELSE 0 END), 0), 1) AS paper_sum
           FROM exams e
           LEFT JOIN exam_questions eq ON eq.exam_id = e.id
           LEFT JOIN question_bank q ON q.id = eq.question_id
           GROUP BY e.id
           ORDER BY e.id DESC""") or []

    out = []
    for r in rows:
        if not is_admin and r["creator_username"] != username:
            continue
        issues = exam_scoring.diagnose(dict(r), exam_scoring.paper_rows(int(r["id"])))
        if not issues:
            continue
        out.append({
            "exam_id": int(r["id"]), "title": r["title"], "status": r["status"],
            "question_count": int(r["n"] or 0), "target_total": float(r["total_score"] or 0),
            "paper_total": float(r["paper_sum"] or 0),
            "fixable": any(i["code"] in exam_scoring.REPAIRABLE for i in issues),
            "problems": [{"code": i["code"], "message": i["message"], "fixable": i["fixable"]}
                         for i in issues],
        })
    return {"total_scanned": len(rows), "flagged": len(out),
            "fixable_count": sum(1 for o in out if o["fixable"]), "exams": out}


class PaperRepairRequest(BaseModel):
    """存量卷面修复请求"""
    exam_ids: list[int] | None = None
    dry_run: bool = True          # 默认只试算不写库：改的是老师卷子上的分值


@router.post("/paper-health/repair", summary="修复存量卷面（默认 dry-run 试算）")
async def repair_paper_health(request: Request, req: PaperRepairRequest):
    """删重复题 + 按题型权重把卷面配平回目标总分。

    dry_run 默认 True：先让老师看见"要改哪些卷子、改成什么分值"，确认了再真写。
    有人在作答的考试一律跳过（与题目管理同一道闸）；删题、改及格线不自动做。
    """
    user = get_current_user(request)
    role = user.get("role", 2)
    if role == 2:
        raise HTTPException(status_code=403, detail="仅教师和管理员可用")
    is_admin, username = _exam_manage_scope(user)

    sql = "SELECT * FROM exams"
    args: tuple = ()
    if req.exam_ids:
        ids = [int(x) for x in req.exam_ids][:200]
        sql += " WHERE id IN (%s)" % ",".join("?" * len(ids))
        args = tuple(ids)
    exams = execute_query(sql + " ORDER BY id DESC", args) or []

    results, skipped = [], []
    for exam in exams:
        if not is_admin and exam.get("creator_username") != username:
            continue
        issues = exam_scoring.diagnose(dict(exam))
        if not any(i["code"] in exam_scoring.REPAIRABLE for i in issues):
            continue
        live = exam_scoring.live_attempts(dict(exam))
        if live:
            skipped.append({"exam_id": int(exam["id"]), "title": exam["title"],
                            "reason": f"有 {len(live)} 份答卷正在作答中"})
            continue
        results.append(exam_scoring.repair(dict(exam), dry_run=req.dry_run))

    return {
        "dry_run": req.dry_run,
        "repaired": len(results) if not req.dry_run else 0,
        "planned": len(results),
        "removed_duplicates": sum(r["removed_duplicates"] for r in results),
        "results": results,
        "skipped": skipped,
        "message": ("试算完成：%d 份卷子可修复（未写库）" % len(results)) if req.dry_run
                   else ("已修复 %d 份卷子" % len(results)),
    }


# 选项乱序保护名单：文本命中"以上/都不/都对/A和B"类引用时，乱序会破坏选项语义，整题保持原序。
_OPTION_REF_RE = re.compile(r'以上|上面|都不|均不|都对|全对|都正确|均正确|[A-D]\s*[和与、]\s*[A-D]')


def _shuffle_student_options(question: dict[str, Any], exam_id: Any, username: str) -> None:
    """按 (考试, 学生, 题目) 确定性重排选项的显示顺序；字母键永远跟着自己的内容走。

    只换位置、不换字母：前端用 Object.entries 渲染、提交值就是原始字母键，
    所以 submit / 草稿保存 / 判分 / 答题详情 / 错题讲解 全部零改动 ——
    与题序乱序是同一个模式，不需要任何字母重映射。

    跳过条件：非单选/多选；选项不是 dict 形态（历史下标数据，重排会错位）；少于 2 个选项；
    任一选项文本命中 _OPTION_REF_RE（"以上都对/A和B"类）——宁可漏防不可错位。
    """
    if question.get("type") not in ("single", "multiple"):
        return
    options = question.get("options")
    if not isinstance(options, dict) or len(options) < 2:
        return
    if any(_OPTION_REF_RE.search(str(v)) for v in options.values()):
        return
    items = list(options.items())
    random.Random("exam-opt:%s:%s:%s" % (exam_id, username or "", question.get("id"))).shuffle(items)
    question["options"] = dict(items)


def _ordered_for_student(questions: list[dict[str, Any]], exam: dict[str, Any],
                         username: str) -> list[dict[str, Any]]:
    """学生端显示序：题序 + 选项序，均按 (考试, 学生) 确定性打乱。

    为什么确定性而不是每次随机：学生刷新页面、换设备、交卷前回看，看到的必须是
    同一套序，否则答题卡题号会错位。为什么按学生而不是按答卷：get_exam 在 start
    之前也可能被调用，种子要始终可得。

    判分与草稿都以 question_id 为键、选项提交值以原始字母为键，打乱显示顺序不动成绩。
    这是 exams.shuffle_questions / exams.shuffle_options 两个开关唯一真正生效的地方。
    """
    try:
        q_enabled = int(exam.get("shuffle_questions") or 0)
    except (TypeError, ValueError):
        q_enabled = 0
    try:
        o_enabled = int(exam.get("shuffle_options") or 0)
    except (TypeError, ValueError):
        o_enabled = 0
    ordered = list(questions)
    if q_enabled and len(ordered) >= 2:
        random.Random("exam-order:%s:%s" % (exam.get("id"), username or "")).shuffle(ordered)
    if o_enabled:
        for q in ordered:
            _shuffle_student_options(q, exam.get("id"), username)
    return ordered


def _get_teacher_name(username: str) -> str:
    """获取用户姓名"""
    rows = user_query("SELECT name FROM users WHERE username=?", (username,))
    return rows[0][0] if rows and rows[0][0] else username


# ── 考试 CRUD ──

@router.post("")
async def create_exam(req: ExamCreate, request: Request):
    """创建考试（教师/管理员）"""
    user = get_current_user(request)
    username = user["username"]
    role = user.get("role", 2)

    if role not in (0, 1):
        raise HTTPException(status_code=403, detail="权限不足：需要教师或管理员权限")

    if not req.title.strip():
        raise HTTPException(status_code=400, detail="请输入考试标题")

    creator_name = _get_teacher_name(username)
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    # 新建即置顶：比当前最小手动序号再小 1，已有手动排序项相对顺序不变
    top_sort = next_top_sort_order_question_db("exams")

    exam_id = execute_insert(
        """INSERT INTO exams
           (title, description, subject, duration, total_score, pass_score,
            shuffle_questions, shuffle_options, show_result_immediately,
            max_attempts, start_time, end_time, status,
            creator_username, creator_name, created_at, updated_at,
            target_scope, target_grade, target_class, target_users, sort_order)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'draft', ?, ?, ?, ?,
                   ?, ?, ?, ?, ?)""",
        (
            req.title, req.description, req.subject, req.duration,
            req.total_score, req.pass_score,
            1 if req.shuffle_questions else 0,
            1 if req.shuffle_options else 0,
            1 if req.show_result_immediately else 0,
            req.max_attempts, req.start_time, req.end_time,
            username, creator_name, now, now,
            req.target_scope, req.target_grade, req.target_class, req.target_users,
            top_sort,
        ),
    )

    logger.info(f"用户 {username} 创建考试: {req.title} (id={exam_id})")
    return {
        "message": f"考试「{req.title}」创建成功",
        "exam_id": exam_id,
    }


@router.get("")
async def list_exams(
    request: Request,
    status: str = Query(None, description="筛选状态"),
    subject: str = Query(None, description="筛选学科"),
    keyword: str = Query(None, description="搜索标题"),
    pending_grading: int = Query(0, description="1=仅看仍有待批改答卷的考试"),
    scope: str = Query("all", description="all/my"),
    my_status: str = Query("", description="学生专用: todo=只看我还没参加的, done=只看我已交卷的"),
    sort: str = Query("latest", description="latest=创建时间倒序, custom=教师手动调整的顺序"),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
):
    """查询考试列表"""
    user = get_current_user(request)
    username = user["username"]
    role = user.get("role", 2)

    conditions = []
    params = []
    pending_counts: dict[int, int] = {}

    # 权限控制
    if role == 2:  # 学生：只能看到已发布或已结束且是本班教师或管理员创建的考试
        conditions.append("e.status IN ('published', 'ended')")
    elif role == 1:  # 教师：只能看到自己创建的考试
        conditions.append("e.creator_username = ?")
        params.append(username)
    elif scope == "my":  # 管理员通过 scope=my 筛选自己的
        conditions.append("e.creator_username = ?")
        params.append(username)

    if status:
        conditions.append("e.status = ?")
        params.append(status)
    if subject:
        conditions.append("e.subject = ?")
        params.append(subject)
    if keyword:
        conditions.append("e.title LIKE ?")
        params.append(f"%{keyword}%")

    where = " AND ".join(conditions) if conditions else "1=1"
    # custom（教师端默认）：手动排序优先——排过序的按 sort_order，未手动排的按创建时间倒序；
    # latest（学生端默认）：完全按创建时间倒序。同一秒创建时用自增 id 倒序兜底。
    exam_order = ("(e.sort_order IS NULL), e.sort_order, e.created_at DESC, e.id DESC"
                  if sort == "custom" else "e.created_at DESC, e.id DESC")

    # ── 学生特殊处理：按班级匹配教师 ──
    if role == 2:
        # 先获取学生自己的年级和班级信息
        student_rows = user_query(
            "SELECT grade, class FROM users WHERE username=?", (username,)
        )
        student_grade = (student_rows[0][0] or "").strip() if student_rows else ""
        student_class = str(student_rows[0][1] or "").strip() if student_rows else ""

        # 不分页获取所有已发布的考试（数据量不会很大）
        all_rows = execute_query(
            f"""SELECT e.*,
                (SELECT COUNT(*) FROM exam_questions eq WHERE eq.exam_id = e.id) as question_count
                FROM exams e
                WHERE {where}
                ORDER BY {exam_order}""",
            tuple(params),
        )

        # 逐条判断学生是否有权限看到该考试（使用统一的活动范围检查）
        filtered = []
        for exam in all_rows:
            if check_activity_visibility(
                student_username=username,
                student_grade=student_grade,
                student_class=student_class,
                creator_username=exam["creator_username"],
                target_scope=exam.get("target_scope", "teacher_classes"),
                target_grade=exam.get("target_grade", ""),
                target_class=exam.get("target_class", ""),
                target_users=exam.get("target_users", ""),
            ):
                filtered.append(exam)

        # 学生端「待参加 / 已参加」筛选：必须在分页之前过滤，否则筛出来的是空页
        # （看 / 不看已交卷只依赖有没有有效答题记录，量级很小，一次查完）
        if my_status in ("todo", "done"):
            done_ids = {
                # 注意: exam_router 里的 execute_query 是 question_db 那份，
                # 返回的是字典行（sqlite3.Row → dict），按位置下标取会 KeyError → 500
                int(row["exam_id"]) for row in execute_query(
                    """SELECT DISTINCT exam_id FROM exam_attempts
                       WHERE student_username = ? AND status <> 'expired'""",
                    (username,),
                )
            }
            want_done = my_status == "done"
            filtered = [e for e in filtered if (int(e["id"]) in done_ids) == want_done]

        # 重新分页
        total = len(filtered)
        offset = (page - 1) * page_size
        rows = filtered[offset:offset + page_size]

        # 补充答题状态
        for row in rows:
            attempt = execute_query_one(
                """SELECT id, exam_id, status, score, total_score
                   FROM exam_attempts
                   WHERE exam_id = ? AND student_username = ? AND status <> 'expired'
                   ORDER BY id DESC LIMIT 1""",
                (row["id"], username),
            )
            row["my_attempt"] = _normalize_client_attempt(attempt)
    else:
        # 待批改判定要看 ai_pending / grading_details（JSON），SQL 里近似判断会算错，
        # 所以带该筛选时先全量取、Python 侧筛完再分页（考试量级很小）
        if pending_grading:
            pending_counts, _ = pending_grading_by_exam()
            all_rows = execute_query(
                f"""SELECT e.*,
                    (SELECT COUNT(*) FROM exam_questions eq WHERE eq.exam_id = e.id) as question_count
                    FROM exams e WHERE {where} ORDER BY {exam_order}""",
                tuple(params),
            )
            kept = [r for r in (all_rows or []) if pending_counts.get(int(r["id"]), 0) > 0]
            total = len(kept)
            start = (page - 1) * page_size
            rows = kept[start:start + page_size]
        else:
            count_row = execute_query_one(
                f"SELECT COUNT(*) as total FROM exams e WHERE {where}", tuple(params)
            )
            total = count_row["total"] if count_row else 0

            offset = (page - 1) * page_size
            rows = execute_query(
                f"""SELECT e.*,
                    (SELECT COUNT(*) FROM exam_questions eq WHERE eq.exam_id = e.id) as question_count
                    FROM exams e
                    WHERE {where}
                    ORDER BY {exam_order}
                    LIMIT ? OFFSET ?""",
                tuple(params) + (page_size, offset),
            )

    # 每场的待批改份数：与首页「待处理批阅」共用 grading_state 口径
    if role != 2:
        _pc = pending_counts if pending_grading else pending_grading_by_exam()[0]
        for row in rows:
            try:
                row["pending_grading"] = _pc.get(int(row["id"]), 0)
            except (TypeError, ValueError, KeyError):
                row["pending_grading"] = 0

    # 补充 creator_name
    for row in rows:
        creator = row.get("creator_username", "")
        if creator and not row.get("creator_name"):
            name_rows = user_query(
                "SELECT COALESCE(NULLIF(name, ''), username) FROM users WHERE username = ?",
                (creator,),
            )
            row["creator_name"] = name_rows[0][0] if name_rows and name_rows[0] else creator

    return {
        "exams": rows,
        "total": total,
        "page": page,
        "page_size": page_size,
    }


class ReorderIdsRequest(BaseModel):
    ids: list[int] = Field(default_factory=list, description="按目标顺序排列的 id")


@router.post("/reorder", summary="手动调整考试列表顺序")
async def reorder_exams(req: ReorderIdsRequest, request: Request):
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
            "UPDATE exams SET sort_order=? WHERE id=?",
            [(idx + 1, eid) for idx, eid in enumerate(ids)],
        )
        conn.commit()
    logger.info("用户 %s 调整考试列表顺序：%s 条", user["username"], len(ids))
    return {"updated": len(ids)}


@router.get("/{exam_id}")
async def get_exam(exam_id: int, request: Request):
    """获取考试详情（含题目列表）"""
    user = get_current_user(request)
    username = user["username"]
    role = user.get("role", 2)

    exam = execute_query_one("SELECT * FROM exams WHERE id = ?", (exam_id,))
    if not exam:
        raise HTTPException(status_code=404, detail="考试不存在")

    # 权限控制
    if role == 2:
        if exam["status"] != "published":
            raise HTTPException(status_code=403, detail="考试未发布")
        # 学生还需检查活动范围
        student_rows = user_query(
            "SELECT grade, class FROM users WHERE username=?", (username,)
        )
        s_grade = str(student_rows[0][0] or "").strip() if student_rows else ""
        s_class = str(student_rows[0][1] or "").strip() if student_rows else ""
        if not check_activity_visibility(
            student_username=username,
            student_grade=s_grade,
            student_class=s_class,
            creator_username=exam["creator_username"],
            target_scope=exam.get("target_scope", "teacher_classes"),
            target_grade=exam.get("target_grade", ""),
            target_class=exam.get("target_class", ""),
            target_users=exam.get("target_users", ""),
        ):
            raise HTTPException(status_code=403, detail="无权查看该考试")
    # 「绑定即授权」：非创建者教师若该考试已绑定到课程知识点，放行只读预览
    # （题目内容可见；成绩/管理走 /{exam_id}/results 等端点，仍保持创建者限定）。
    is_owner = role == 0 or exam["creator_username"] == username
    if role == 1 and not is_owner:
        from backend.permission_service import can_view_bound_resource
        if not can_view_bound_resource("exam", exam_id, role):
            raise HTTPException(status_code=403, detail="无权查看其他教师的考试（该考试未被绑定到课程知识点）")

    # 获取题目列表
    questions = execute_query(
        """SELECT eq.id as eq_id, eq.sort_order, eq.score as question_score,
                  q.id, q.type, q.question_text, q.options, q.correct_answer,
                  q.explanation, q.difficulty, q.knowledge_points,
                  q.svg_content, q.has_svg, q.media_files
           FROM exam_questions eq
           JOIN question_bank q ON q.id = eq.question_id
           WHERE eq.exam_id = ? AND q.status = 'active'
           ORDER BY eq.sort_order, eq.id""",
        (exam_id,),
    )

    # 解析选项 JSON
    for q in questions:
        if q.get("options"):
            try:
                q["options"] = json.loads(q["options"])
            except (json.JSONDecodeError, TypeError):
                q["options"] = None
        else:
            q["options"] = None
        # 学生不返回正确答案与解析（解析里通常直接写着「X 项正确」= 答案；2026-12-31 审查补漏）
        if role == 2:
            q.pop("correct_answer", None)
            q.pop("explanation", None)

    if role == 2:
        questions = _ordered_for_student(questions, exam, username)

    exam["questions"] = questions
    exam["is_owner"] = is_owner   # 非创建者教师为只读预览，前端据此隐藏管理入口

    # 获取我的答题记录（学生）
    if role == 2:
        attempt = execute_query_one(
            """SELECT * FROM exam_attempts
               WHERE exam_id = ? AND student_username = ? AND status <> 'expired'
               ORDER BY id DESC LIMIT 1""",
            (exam_id, username),
        )
        exam["my_attempt"] = _normalize_client_attempt(attempt)

    return exam


@router.put("/{exam_id}")
async def update_exam(exam_id: int, req: ExamUpdate, request: Request):
    """更新考试信息"""
    user = get_current_user(request)
    username = user["username"]
    role = user.get("role", 2)

    exam = execute_query_one("SELECT * FROM exams WHERE id = ?", (exam_id,))
    if not exam:
        raise HTTPException(status_code=404, detail="考试不存在")

    if not _can_manage_exam(username, exam):
        raise HTTPException(status_code=403, detail="无权修改此考试")

    updates = []
    params = []
    for field in ["title", "description", "subject", "duration",
                   "total_score", "pass_score", "start_time", "end_time",
                   "max_attempts", "target_scope", "target_grade",
                   "target_class", "target_users"]:
        val = getattr(req, field, None)
        if val is not None:
            updates.append(f"{field} = ?")
            params.append(val)

    for field in ["shuffle_questions", "shuffle_options", "show_result_immediately"]:
        val = getattr(req, field, None)
        if val is not None:
            updates.append(f"{field} = ?")
            params.append(1 if val else 0)

    if not updates:
        raise HTTPException(status_code=400, detail="没有需要更新的字段")

    updates.append("updated_at = ?")
    params.append(datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
    params.append(exam_id)

    execute_update(
        f"UPDATE exams SET {', '.join(updates)} WHERE id = ?",
        tuple(params),
    )

    # ── 如果考试已发布且有重要字段变更，异步通知学生（不阻塞更新操作） ──
    if exam["status"] == "published":
        key_notify_fields = {"title", "duration", "total_score", "pass_score", "start_time", "end_time"}
        changed = [f for f in key_notify_fields if getattr(req, f, None) is not None]
        if changed:
            async def _notify_update():
                try:
                    from backend.api.notification_router import notify_users_by_scope
                    notify_users_by_scope(
                        creator_username=exam["creator_username"],
                        type_="exam",
                        title=f"考试「{exam['title']}」信息已更新",
                        content=f"涉及字段：{'、'.join(changed)}，请重新查看考试详情",
                        related_link="/exam",
                        target_scope=exam.get("target_scope", "teacher_classes"),
                        target_grade=exam.get("target_grade", ""),
                        target_class=exam.get("target_class", ""),
                        target_users=exam.get("target_users", ""),
                        source_type="exam",
                        source_id=str(exam_id),
                    )
                except Exception as notify_err:
                    logger.warning(f"发送考试更新通知失败: {notify_err}")
            asyncio.create_task(_notify_update())

    return {"message": "更新成功"}


@router.delete("/{exam_id}")
async def delete_exam(exam_id: int, request: Request):
    """删除考试"""
    user = get_current_user(request)
    username = user["username"]
    role = user.get("role", 2)

    exam = execute_query_one("SELECT * FROM exams WHERE id = ?", (exam_id,))
    if not exam:
        raise HTTPException(status_code=404, detail="考试不存在")

    if not _can_manage_exam(username, exam):
        raise HTTPException(status_code=403, detail="无权删除此考试")

    # ── 异步发送考试取消通知（在删除前查出受影响的学生，不阻塞删除操作） ──
    if exam["status"] == "published":
        async def _notify_delete():
            try:
                from backend.api.notification_router import notify_users
                affected = execute_query(
                    """SELECT DISTINCT student_username FROM exam_attempts
                       WHERE exam_id = ?""",
                    (exam_id,),
                )
                if affected:
                    notify_users(
                        [r["student_username"] for r in affected], "exam",
                        f"考试「{exam['title']}」已取消",
                        f"教师已删除该考试",
                        "/exam",
                        source_type="exam",
                        source_id=str(exam_id),
                    )
            except Exception as notify_err:
                logger.warning(f"发送考试取消通知失败: {notify_err}")
        asyncio.create_task(_notify_delete())

    # 删除关联数据
    execute_update("DELETE FROM exam_questions WHERE exam_id = ?", (exam_id,))
    execute_update("DELETE FROM exam_attempts WHERE exam_id = ?", (exam_id,))
    # activity_rewards 和 notifications 在 smartkb.db（使用主数据库连接）
    from backend.reward_engine import activity_reward_students, recompute_students
    _affected = activity_reward_students([("exam", exam_id)])
    db_update("DELETE FROM activity_rewards WHERE activity_type='exam' AND activity_id=?", (str(exam_id),))
    db_update("DELETE FROM notifications WHERE source_type='exam' AND source_id=?", (str(exam_id),))
    execute_update("DELETE FROM exams WHERE id = ?", (exam_id,))
    from backend.review_cleanup import delete_reviews_for_source
    delete_reviews_for_source("exam", exam_id)
    recompute_students(_affected)          # 缺陷A：删流水必须就地重算总分

    logger.info(f"用户 {username} 删除考试: {exam['title']} (id={exam_id})")
    return {"message": "已删除"}


# ── 考试发布/结束 ──

@router.put("/{exam_id}/publish")
async def publish_exam(exam_id: int, request: Request):
    """发布考试"""
    user = get_current_user(request)
    username = user["username"]

    exam = execute_query_one("SELECT * FROM exams WHERE id = ?", (exam_id,))
    if not exam:
        raise HTTPException(status_code=404, detail="考试不存在")

    if not _can_manage_exam(username, exam):
        raise HTTPException(status_code=403, detail="无权发布此考试")

    # ── 发布前体检：卷面自洽才允许发布 ──
    _issues = _paper_preflight(exam)
    if _issues:
        raise HTTPException(
            status_code=400,
            detail="发布前请先处理：" + "；".join(_issues),
        )

    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    execute_update(
        "UPDATE exams SET status = 'published', updated_at = ? WHERE id = ?",
        (now, exam_id),
    )

    logger.info(f"用户 {username} 发布考试: {exam['title']} (id={exam_id})")

    # ── 异步按目标范围发送通知（不阻塞发布操作） ──
    async def _notify_publish():
        try:
            from backend.api.notification_router import notify_users_by_scope
            notify_users_by_scope(
                creator_username=exam["creator_username"],
                type_="exam",
                title=f"新考试「{exam['title']}」已发布",
                content=f"时长 {exam['duration']} 分钟，满分 {exam['total_score']} 分",
                related_link="/exam",
                target_scope=exam.get("target_scope", "teacher_classes"),
                target_grade=exam.get("target_grade", ""),
                target_class=exam.get("target_class", ""),
                target_users=exam.get("target_users", ""),
                source_type="exam",
                source_id=str(exam_id),
            )
        except Exception as notify_err:
            logger.warning(f"发送考试通知失败: {notify_err}")
    asyncio.create_task(_notify_publish())

    return {"message": "考试已发布"}


# ══════════════════════════════════════════════════════════════
# S-EXAM: 发布前确认单 + 零答卷撤回
# ══════════════════════════════════════════════════════════════

def _publish_structure_summary(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """卷面题目行 →「题型×数量×分值」摘要，按卷面出现顺序。纯函数可直接单测。

    标签走 question_type_label —— 与 Word/Excel 导出同一口径，不再裸 key。
    """
    from backend.question_labels import question_type_label
    by_type: dict[str, dict[str, Any]] = {}
    for r in rows:
        tk = str(r.get("type") or "")
        if not tk:
            continue
        one = by_type.setdefault(tk, {"type": tk, "label": question_type_label(tk) or tk,
                                      "count": 0, "score_total": 0.0})
        one["count"] += 1
        one["score_total"] = round(one["score_total"] + float(r.get("score") or 0), 1)
    return list(by_type.values())


def _publish_window_advisories(exam: dict[str, Any],
                               now: datetime | None = None) -> tuple[list[str], list[str]]:
    """时间窗/时长体检 → (阻断, 提醒)。纯函数。

    旧流程里"发布时 end_time 早已过期"要等学生进不去、教师来回排查才发现；
    这里在发布确认单直接红字阻断。时长 <5 或 >300 分钟按疑似填错提醒。
    """
    blockers: list[str] = []
    warns: list[str] = []

    def _dt(v: Any) -> datetime | None:
        for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%dT%H:%M"):
            try:
                return datetime.strptime(str(v or "").strip(), fmt)
            except (TypeError, ValueError):
                continue
        return None

    st, et = _dt(exam.get("start_time")), _dt(exam.get("end_time"))
    now = now or datetime.now()
    if et and et <= now:
        blockers.append(f"考试结束时间（{et:%m-%d %H:%M}）已过，发布后没有学生能作答，请先在「编辑考试」里调整时间")
    if st and et and st >= et:
        blockers.append("开始时间不早于结束时间，时间窗口无效")
    try:
        dur = float(exam.get("duration") or 0)
    except (TypeError, ValueError):
        dur = 0
    if 0 < dur < 5:
        warns.append(f"考试时长仅 {dur:g} 分钟，疑似填错")
    elif dur > 300:
        warns.append(f"考试时长 {dur:g} 分钟（超过 5 小时），请确认是否填错")
    return blockers, warns


def _unpublish_block_reason(started: int) -> str:
    """撤回判定（纯函数）：任何答卷存在（含在动作答）即不可撤回。

    拍板：有人动过笔就不给撤——答卷/通知/积分账目都已挂上，那种场景走「结束考试」。
    """
    if started > 0:
        return f"已有 {started} 份答卷（含未交卷的在动作答），不能撤回发布，请改用「结束考试」"
    return ""


@router.get("/{exam_id}/publish-check", summary="发布前确认单：卷面体检 + 时间窗 + 通知对象人数")
async def publish_check(exam_id: int, request: Request):
    """把发布要用到的全部判定收进一张确认单（与 publish 端点同源，不会两套口径）：

    - 卷面体检复用 _paper_preflight（= publish 的拦截条件本身）；
    - 时间窗/时长走 _publish_window_advisories；
    - 卷面结构 = paper_rows 按题型汇总；
    - 通知人数 = permission_service.get_students_by_scope（学生真正会收到通知的那份名单）。
    """
    user = get_current_user(request)
    exam = execute_query_one("SELECT * FROM exams WHERE id = ?", (exam_id,))
    if not exam:
        raise HTTPException(status_code=404, detail="考试不存在")
    if not _can_manage_exam(user["username"], exam):
        raise HTTPException(status_code=403, detail="无权查看此考试")

    blockers = _paper_preflight(exam)
    win_b, win_w = _publish_window_advisories(exam)
    blockers += win_b
    warns = list(win_w)

    structure = _publish_structure_summary(exam_scoring.paper_rows(exam_id))
    paper_total = exam_scoring.paper_total(exam_id)

    target_count = -1
    try:
        from backend.permission_service import get_students_by_scope
        students = get_students_by_scope(
            exam.get("creator_username", "") or "",
            target_scope=exam.get("target_scope", "teacher_classes") or "teacher_classes",
            target_grade=exam.get("target_grade", "") or "",
            target_class=exam.get("target_class", "") or "",
            target_users=exam.get("target_users", "") or "",
        )
        target_count = len(students or [])
    except Exception as sc_err:
        logger.warning(f"[publish-check] 目标人数计算失败 exam={exam_id}: {sc_err}")
    if target_count == 0:
        warns.append("目标范围内没有学生，发布后不会有任何人收到通知，请检查「编辑考试」的目标范围")

    # 选项乱序覆盖面：卷面上多少题真正参与乱序、多少题自动保持原序（判断题/引用型选项/非字母选项）
    option_shuffle = None
    try:
        _o_enabled = int(exam.get("shuffle_options") or 0)
    except (TypeError, ValueError):
        _o_enabled = 0
    if _o_enabled:
        _os_rows = execute_query(
            """SELECT q.type, q.options FROM exam_questions eq
               JOIN question_bank q ON q.id = eq.question_id
               WHERE eq.exam_id = ? AND q.status = 'active'""",
            (exam_id,),
        )
        _shuffled = _kept = 0
        for _r in _os_rows:
            # 只统计带选项的题；填空/作文/口试等无选项题型不计入覆盖面。
            # 命中条件与 _shuffle_student_options 完全同判据（判断题恒为保持原序），
            # 避免确认单数字与学生实际所见两套口径。
            if _r["type"] not in ("single", "multiple", "true_false"):
                continue
            _opts = None
            if _r["type"] in ("single", "multiple"):
                try:
                    _opts = json.loads(_r["options"]) if isinstance(_r["options"], str) else _r["options"]
                except (json.JSONDecodeError, TypeError):
                    _opts = None
            if (isinstance(_opts, dict) and len(_opts) >= 2
                    and not any(_OPTION_REF_RE.search(str(v)) for v in _opts.values())):
                _shuffled += 1
            else:
                _kept += 1
        option_shuffle = {"shuffled": _shuffled, "kept": _kept}
        if _kept:
            warns.append(
                f"选项乱序：{_shuffled} 题参与，{_kept} 题保持原序"
                "（判断题/含「以上都对」类选项/非字母选项自动跳过）")

    return {
        "status": exam.get("status"),
        "title": exam.get("title"),
        "can_publish": exam.get("status") == "draft" and not blockers,
        "blockers": blockers,
        "warnings": warns,
        "structure": structure,
        "paper_total": paper_total,
        "target_total": round(float(exam.get("total_score") or 0), 1),
        "pass_score": round(float(exam.get("pass_score") or 0), 1),
        "duration": exam.get("duration"),
        "start_time": exam.get("start_time") or "",
        "end_time": exam.get("end_time") or "",
        "target_count": target_count,
        "option_shuffle": option_shuffle,
    }


@router.put("/{exam_id}/unpublish", summary="撤回已发布的考试（仅零答卷时允许）")
async def unpublish_exam(exam_id: int, request: Request):
    """误发布救急：已发布且没有任何答卷（含 in_progress/grading/submitted）才可撤回为草稿。

    零答卷意味着没有学生被打扰过 —— 不需要补发"取消"通知，学生端列表自然消失即可。
    有人动过笔时撤回会把答卷/成绩/通知变成无主数据，一律拒绝并引导走「结束考试」。
    """
    user = get_current_user(request)
    exam = execute_query_one("SELECT * FROM exams WHERE id = ?", (exam_id,))
    if not exam:
        raise HTTPException(status_code=404, detail="考试不存在")
    if not _can_manage_exam(user["username"], exam):
        raise HTTPException(status_code=403, detail="无权操作此考试")
    if exam.get("status") != "published":
        raise HTTPException(status_code=400, detail="只有已发布的考试可以撤回")

    started = execute_query_one(
        """SELECT COUNT(*) AS c FROM exam_attempts
           WHERE exam_id = ? AND status IN ('in_progress','grading','submitted')""",
        (exam_id,),
    )
    reason = _unpublish_block_reason(int((started or {}).get("c") or 0))
    if reason:
        raise HTTPException(status_code=409, detail=reason)

    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    # V2: "仍然零答卷"的判定并进 UPDATE 本身 —— 先查后改存在 TOCTOU 窗口：
    # 计数通过的瞬间恰好有学生开考，卷子会被撤成"有答卷的草稿"、答卷成孤儿。
    # SQLite 单语句原子，条件不满足即 0 行，如实拒绝。预检查仍保留：报错能报数。
    rows = execute_update(
        """UPDATE exams SET status = 'draft', updated_at = ?
           WHERE id = ? AND status = 'published'
             AND NOT EXISTS (
               SELECT 1 FROM exam_attempts ea
               WHERE ea.exam_id = exams.id
                 AND ea.status IN ('in_progress', 'grading', 'submitted'))""",
        (now, exam_id),
    )
    if not rows:
        raise HTTPException(status_code=409,
                            detail="状态已变化或有学生刚刚开始了作答，撤回未生效，请刷新后重试")
    logger.info(f"用户 {user['username']} 撤回考试发布: {exam['title']} (id={exam_id})")
    return {"message": "已撤回为草稿，学生端不再显示该考试", "status": "draft"}


@router.put("/{exam_id}/end")
async def end_exam(exam_id: int, request: Request):
    """结束考试"""
    user = get_current_user(request)
    username = user["username"]

    exam = execute_query_one("SELECT * FROM exams WHERE id = ?", (exam_id,))
    if not exam:
        raise HTTPException(status_code=404, detail="考试不存在")

    if not _can_manage_exam(username, exam):
        raise HTTPException(status_code=403, detail="无权结束此考试")

    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    execute_update(
        "UPDATE exams SET status = 'ended', updated_at = ? WHERE id = ?",
        (now, exam_id),
    )

    # ── 异步通知正在答题的学生（不阻塞结束操作） ──
    async def _notify_end():
        try:
            from backend.api.notification_router import notify_users
            in_progress = execute_query(
                """SELECT student_username FROM exam_attempts
                   WHERE exam_id = ? AND status = 'in_progress'""",
                (exam_id,),
            )
            if in_progress:
                notify_users(
                    [r["student_username"] for r in in_progress], "exam",
                    f"考试「{exam['title']}」已提前结束",
                    f"教师已结束考试，请查看成绩",
                    "/exam",
                    source_type="exam",
                    source_id=str(exam_id),
                )
        except Exception as notify_err:
            logger.warning(f"发送考试结束通知失败: {notify_err}")
    asyncio.create_task(_notify_end())

    return {"message": "考试已结束"}


# ── 考试题目管理 ──

@router.post("/{exam_id}/questions")
async def add_questions_to_exam(exam_id: int, req: ExamQuestionAdd, request: Request):
    """向考试添加试题"""
    user = get_current_user(request)
    username = user["username"]

    exam = execute_query_one("SELECT * FROM exams WHERE id = ?", (exam_id,))
    if not exam:
        raise HTTPException(status_code=404, detail="考试不存在")

    if not _can_manage_exam(username, exam):
        raise HTTPException(status_code=403, detail="无权操作此考试")

    if not req.question_ids:
        raise HTTPException(status_code=400, detail="请选择要添加的试题")
    if len(req.question_ids) > 500:
        raise HTTPException(status_code=400, detail="单次最多添加 500 道试题")

    impact = _require_paper_editable(exam, "添加试题")

    # 一次性把题型查回来（旧写法在循环里逐题 SELECT + 逐条 INSERT，30 题 = 90 次往返）
    ids = [int(x) for x in req.question_ids]
    by_id: dict[int, str] = {}
    for i in range(0, len(ids), 400):
        part = ids[i:i + 400]
        marks = ",".join("?" * len(part))
        for r in execute_query(
            f"SELECT id, type FROM question_bank WHERE status = 'active' AND id IN ({marks})",
            tuple(part),
        ) or []:
            by_id[int(r["id"])] = str(r.get("type") or "")

    already = {int(r["question_id"]) for r in execute_query(
        "SELECT question_id FROM exam_questions WHERE exam_id = ?", (exam_id,)) or []}

    to_add: list[int] = []
    skipped_existing = skipped_invalid = skipped_ungradable = 0
    seen: set[int] = set()
    for qid in ids:
        if qid in seen:
            skipped_existing += 1              # 本次提交里自带重复
            continue
        seen.add(qid)
        q_type = by_id.get(qid)
        if q_type is None:
            skipped_invalid += 1               # 不存在或已删除
            continue
        if not exam_scoring.is_gradable(q_type):
            skipped_ungradable += 1            # 没有判分分支的题型：入卷只会白占总分
            continue
        if qid in already:
            skipped_existing += 1
            continue
        to_add.append(qid)

    if not to_add:
        if skipped_ungradable and len(to_add) == 0 and skipped_invalid + skipped_existing == 0:
            raise HTTPException(
                status_code=400,
                detail="这些题型暂不支持考试判分（" + "、".join(sorted(
                    {t for t in by_id.values() if not exam_scoring.is_gradable(t)})) +
                       "），请改用单选/多选/判断/简答/填空",
            )
        raise HTTPException(status_code=400, detail="所选试题都已在试卷中或已失效，没有可添加的题目")

    # 分值：显式传的优先；没传的按"目标总分余额 + 题型权重"分配，不动已选题
    explicit: dict[int, float] = {}
    if req.scores:
        for qid, s in zip(ids, req.scores):
            if s is None:
                continue
            try:
                explicit[int(qid)] = round(float(s), 1)
            except (TypeError, ValueError):
                raise HTTPException(status_code=400, detail=f"题目 {qid} 的分值不是有效数字")
    # 显式传了分值就照老师说的来（不配平，只如实报缺口）；没传就先插 0 分占位，
    # 再由 rebalance_paper 按"原有比例 + 新题题型权重"把整份卷子配平回目标总分。
    explicit_only = all(q in explicit for q in to_add)
    if not explicit_only and float(exam["total_score"] or 0) <= 0:
        raise HTTPException(status_code=400, detail="请先在「编辑考试」里把目标总分设为大于 0 的数")

    inserted = exam_scoring.insert_paper_questions(
        exam_id, [(q, explicit.get(q, 0.0)) for q in to_add])
    added = len(inserted)

    rebalanced = False
    if explicit_only:
        gap = exam_scoring.paper_gap(exam_id, exam["total_score"])
    else:
        gap = exam_scoring.rebalance_paper(exam_id, exam["total_score"])
        rebalanced = True

    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    execute_update("UPDATE exams SET updated_at = ? WHERE id = ?", (now, exam_id))
    parts = [f"成功添加 {added} 道试题"]
    if skipped_existing:
        parts.append(f"{skipped_existing} 道重复已跳过")
    if skipped_invalid:
        parts.append(f"{skipped_invalid} 道不存在或已删除")
    if skipped_ungradable:
        parts.append(f"{skipped_ungradable} 道题型不支持考试判分")
    if rebalanced:
        parts.append(f"已按目标总分 {round(float(exam['total_score'] or 0), 1)} 分重新配平全卷分值")
    if abs(gap) > 0.05:
        parts.append(_gap_text(gap))
    message = "，".join(parts)

    return {
        "message": message,
        "added": added,
        "skipped_existing": skipped_existing,
        "skipped_invalid": skipped_invalid,
        "skipped_ungradable": skipped_ungradable,
        "rebalanced": rebalanced,
        "score_gap": gap,
        "target_total": exam["total_score"],
        **impact,
    }


@router.delete("/{exam_id}/questions")
async def remove_questions_from_exam(
    exam_id: int,
    request: Request,
    question_ids: str = Query(..., description="逗号分隔的题目ID列表"),
):
    """从考试中移除试题"""
    user = get_current_user(request)
    username = user["username"]

    exam = execute_query_one("SELECT * FROM exams WHERE id = ?", (exam_id,))
    if not exam:
        raise HTTPException(status_code=404, detail="考试不存在")

    if not _can_manage_exam(username, exam):
        raise HTTPException(status_code=403, detail="无权操作此考试")

    try:
        ids = [int(x.strip()) for x in question_ids.split(",") if x.strip()]
    except ValueError:
        raise HTTPException(status_code=400, detail="题目 ID 格式不正确")
    if not ids:
        raise HTTPException(status_code=400, detail="请指定要移除的试题")

    impact = _require_paper_editable(exam, "移除试题")

    placeholders = ",".join("?" * len(ids))
    params = [exam_id] + ids
    deleted = execute_update(
        f"DELETE FROM exam_questions WHERE exam_id = ? AND question_id IN ({placeholders})",
        tuple(params),
    )

    # 删题会在卷子上留一个洞（那部分分值凭空消失），按原比例配平回去
    rebalanced = False
    gap = exam_scoring.paper_gap(exam_id, exam["total_score"])
    if deleted and gap < -0.05 and float(exam["total_score"] or 0) > 0:
        gap = exam_scoring.rebalance_paper(exam_id, exam["total_score"])
        rebalanced = abs(gap) <= 0.05

    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    execute_update("UPDATE exams SET updated_at = ? WHERE id = ?", (now, exam_id))

    message = f"已移除 {deleted} 道试题"
    if rebalanced:
        message += "，剩余题目已配平回目标总分"
    elif abs(gap) > 0.05:
        message += "，" + _gap_text(gap)
    return {"message": message, "removed": deleted, "score_gap": gap,
            "rebalanced": rebalanced, "target_total": exam["total_score"], **impact}


class ExamQuestionOrder(BaseModel):
    """试卷题目顺序请求（按新顺序给出全部题号）"""
    question_ids: list[int]


class BatchScoresUpdate(BaseModel):
    """批量更新题目分值请求"""
    scores: dict[str, float]  # {exam_question_id: score}


@router.put("/{exam_id}/questions/order", summary="调整试卷题目顺序")
async def reorder_exam_questions(exam_id: int, req: ExamQuestionOrder, request: Request):
    """按提交的题号顺序重排 sort_order。

    只动 sort_order，不动任何分值 —— 所以不会破坏"卷面合计 == 目标总分"。
    但仍要走在途答卷守卫：学生看到的题序是按 (考试, 学生) 对**卷面顺序**做确定性
    打乱得到的，输入顺序一变，输出排列就跟着变，正在作答的学生会突然换题序。
    """
    user = get_current_user(request)
    username = user["username"]

    exam = execute_query_one("SELECT * FROM exams WHERE id = ?", (exam_id,))
    if not exam:
        raise HTTPException(status_code=404, detail="考试不存在")
    if not _can_manage_exam(username, exam):
        raise HTTPException(status_code=403, detail="无权操作此考试")
    impact = _require_paper_editable(exam, "调整题序")

    if not req.question_ids:
        raise HTTPException(status_code=400, detail="请提交完整的题目顺序")
    want = [int(x) for x in req.question_ids]
    if len(set(want)) != len(want):
        raise HTTPException(status_code=400, detail="提交的题序里有重复题目")
    current = [int(r["question_id"]) for r in execute_query(
        "SELECT question_id FROM exam_questions WHERE exam_id = ?", (exam_id,)) or []]
    if set(want) != set(current):
        missing = [x for x in current if x not in set(want)]
        extra = [x for x in want if x not in set(current)]
        raise HTTPException(
            status_code=400,
            detail="题序必须覆盖整份卷子（漏了 %d 道%s），请刷新后重试" % (
                len(missing), "、多了 %d 道" % len(extra) if extra else ""),
        )

    applied = exam_scoring.set_sort_order(exam_id, want)
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    execute_update("UPDATE exams SET updated_at = ? WHERE id = ?", (now, exam_id))
    logger.info(f"用户 {username} 调整考试{exam_id}题序: {want}")
    return {"message": "题序已更新", "ordered_question_ids": want,
            "applied": applied, "question_count": len(current), **impact}


@router.put("/{exam_id}/questions/batch-scores")
async def batch_update_scores(exam_id: int, req: BatchScoresUpdate, request: Request):
    """批量更新试题分值，并校验总分与考试设定总分一致"""
    user = get_current_user(request)
    username = user["username"]

    exam = execute_query_one("SELECT * FROM exams WHERE id = ?", (exam_id,))
    if not exam:
        raise HTTPException(status_code=404, detail="考试不存在")

    if not _can_manage_exam(username, exam):
        raise HTTPException(status_code=403, detail="无权操作此考试")

    if not req.scores:
        raise HTTPException(status_code=400, detail="请提供分值数据")

    impact = _require_paper_editable(exam, "改分")

    # 分值合法性：必须是大题 0 的有限数字。旧写法 max(score, 0) 把"清空输入框"
    # 静默变成 0 分题，0 分题白占总分（学生满分不可达）；NaN 会写成一读就炸的空分值。
    cleaned: dict[int, float] = {}
    bad: list[str] = []
    for eq_id, score in req.scores.items():
        try:
            val = round(float(score), 1)
        except (TypeError, ValueError):
            bad.append(str(eq_id))
            continue
        if not math.isfinite(val) or val <= 0:
            bad.append(str(eq_id))
            continue
        cleaned[int(eq_id)] = val
    if bad:
        raise HTTPException(status_code=400,
                            detail="以下题目的分值无效（必须是大于 0 的数字）：" + "、".join(bad[:10]))

    # 获取当前所有题目
    existing = execute_query(
        "SELECT id, question_id, score FROM exam_questions WHERE exam_id = ?",
        (exam_id,),
    )
    existing_ids = {int(row["id"]) for row in existing}

    # 校验提交的 ID 是否合法（弹窗开着时别人改过卷子就会走到这里，给可操作的提示）
    unknown = [str(k) for k in cleaned if int(k) not in existing_ids]
    if unknown:
        raise HTTPException(
            status_code=400,
            detail="试卷已经变了（题目 " + "、".join(unknown[:10]) +
                   " 不在本考试中），请关闭弹窗重新打开后再保存",
        )

    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    applied = exam_scoring.set_scores(exam_id, cleaned)
    execute_update("UPDATE exams SET updated_at = ? WHERE id = ?", (now, exam_id))

    # 总分以"库里实算的整份卷子"为准：旧写法只加本次提交的题，部分保存时报的是假总分
    actual = round(float(execute_query_one(
        "SELECT COALESCE(SUM(score), 0) AS s FROM exam_questions WHERE exam_id = ?",
        (exam_id,))["s"]), 1)
    expected = float(exam["total_score"] or 0)
    balanced = abs(actual - expected) <= 0.1
    msg = f"已更新 {applied} 道试题分值"
    if not balanced:
        msg += "，" + _gap_text(round(actual - expected, 1))

    logger.info(f"用户 {username} 批量更新考试{exam_id}分值: {cleaned}")
    return {
        "message": msg,
        "current_total": actual,
        "expected_total": expected,
        "balanced": balanced,
        "score_gap": round(actual - expected, 1),
        "updated": applied,
        **impact,
    }


@router.post("/{exam_id}/questions/auto-balance")
async def auto_balance_scores(exam_id: int, request: Request):
    """自动将考试总分均衡分配给所有题目"""
    user = get_current_user(request)
    username = user["username"]

    exam = execute_query_one("SELECT * FROM exams WHERE id = ?", (exam_id,))
    if not exam:
        raise HTTPException(status_code=404, detail="考试不存在")

    if not _can_manage_exam(username, exam):
        raise HTTPException(status_code=403, detail="无权操作此考试")

    impact = _require_paper_editable(exam, "重新分配分值")

    total_score = float(exam["total_score"] or 0)
    if total_score <= 0:
        raise HTTPException(status_code=400, detail="请先在「编辑考试」里把目标总分设为大于 0 的数")

    questions = execute_query(
        "SELECT id FROM exam_questions WHERE exam_id = ? ORDER BY sort_order, id",
        (exam_id,),
    )
    count = len(questions)
    if not count:
        raise HTTPException(status_code=400, detail="考试中没有任何试题")

    # 「自动均分」按名字保持每题等值，但余数用最大余数法摊开。
    # 旧写法 base + (remainder if i == 0 else 0) 把余数全压在第 1 题上，
    # 实测 108 分 25 题出现 4.8 / 4.3 / 4.3 …
    scores = exam_scoring.distribute_scores(total_score, [1.0] * count)
    exam_scoring.set_scores(exam_id, {int(q["id"]): s for q, s in zip(questions, scores)})

    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    execute_update("UPDATE exams SET updated_at = ? WHERE id = ?", (now, exam_id))

    gap = exam_scoring.paper_gap(exam_id, total_score)
    return {
        "message": f"已按目标总分 {round(total_score, 1)} 分重新分配 {count} 道试题",
        "count": count,
        "score_per_question": scores[0],
        "score_gap": gap,
        **impact,
    }


@router.post("/{exam_id}/auto-select-questions")
async def auto_select_questions(exam_id: int, req: AutoSelectRequest, request: Request):
    """智能选题：根据条件自动从题库选取试题添加到考试"""
    user = get_current_user(request)
    username = user["username"]

    exam = execute_query_one("SELECT * FROM exams WHERE id = ?", (exam_id,))
    if not exam:
        raise HTTPException(status_code=404, detail="考试不存在")

    if not _can_manage_exam(username, exam):
        raise HTTPException(status_code=403, detail="无权操作此考试")

    impact = _require_paper_editable(exam, "自动选题")

    # 与智能组卷页共用一套引擎：先出池（统一分层召回，学科严格限族），再按题型配额
    # + 难度配比拼卷。旧写法只给一个总数，题型分布全靠池子里的运气 —— 实测 10 道题
    # 能清一色是单选；而且"兜底了几题"只写进服务端 INFO 日志，界面上一字未提。
    existing_ids: list[int] = []
    if req.exclude_existing:
        existing_ids = [r["question_id"] for r in execute_query(
            "SELECT question_id FROM exam_questions WHERE exam_id = ?", (exam_id,)) or []]
    asked_types = tuple(req.question_types) if req.question_types else exam_scoring.GRADABLE_TYPES
    skipped_types = exam_scoring.ungradable_types(asked_types)     # 例如 code：进卷也没法判分
    q_types = tuple(x for x in asked_types if exam_scoring.is_gradable(x)) or exam_scoring.GRADABLE_TYPES
    want = max(1, min(req.count, 200))
    easy_r, medium_r, hard_r = difficulty_split(req.difficulty or "")
    # 合并卡知识点改多选串：优先用列表，名称含顿号时不会被拆碎
    if req.knowledge_points:
        kp_terms = list(dict.fromkeys(str(x).strip() for x in req.knowledge_points if str(x).strip()))
    else:
        kp_terms = [x for x in re.split(r"[,，、;；/|\s]+", req.knowledge_keyword or "") if x]
    pool, audit = get_question_pool(
        subject=req.subject or "",
        exclude_ids=set(existing_ids),
        knowledge_points=kp_terms or None,
        types=q_types, seed="exam:%s" % exam_id, with_audit=True,
    )
    if not pool and not req.fill_by_ai:
        raise HTTPException(
            status_code=404,
            detail="未找到符合条件的题目（学科/题型/知识点在题库里没有可用题）；"
                   "如需由 AI 按主题补题，请勾选「题库不足时用 AI 补差」")
    # 池子为空时不能再拿它做"按可用量封顶"的配额分配（那样会算出 0 道配额），
    # 改为在被请求的题型之间均匀摊派，缺的部分交给 AI 补。
    type_configs = split_count_by_types(want, q_types, _avg_score(exam["total_score"], want),
                                        pool=pool if pool else None)
    picked, reason = select_questions_by_rules(pool, type_configs, easy_r, medium_r, hard_r)
    # ── 可选：题库凑不够配额时按缺口让 AI 补差（默认关，见 ComposeRequest.fill_by_ai） ──
    filled_by_ai = 0
    ai_notes: list[str] = []
    if getattr(req, "fill_by_ai", False):
        gap_types = gap_by_type(type_configs, picked)
        if gap_types:
            more, ai_notes = await ai_fill_gap(
                gap_types,
                subject=str(req.subject or exam.get("subject") or ""),
                difficulty=str(req.difficulty or "medium"),
                knowledge_points=kp_terms,
                username=username,
            )
            picked.extend(more)
            filled_by_ai = len(more)
            if more:
                reason = (reason + "；" if reason else "") + f"题库缺 {sum(gap_types.values())} 道，AI 补入 {len(more)} 道"

    if not picked:
        raise HTTPException(status_code=400,
                            detail="；".join([x for x in [reason] + list(ai_notes) if x])
                                 or "符合条件的题目都已在试卷中，请调整筛选条件")

    # 分值：新题先插 0 分占位，再按"原有比例 + 题型权重"配平回目标总分，
    # **不改 exams.total_score**。旧写法用 total/新增题数 算分，还把 total_score
    # 覆盖成"新增批次之和"—— 连点两次卷子就变成 200 分对 100 分目标，
    # 及格线 60 的含义也被一起改掉（实测考试 #17 目标分被推到 108）。
    if float(exam["total_score"] or 0) <= 0:
        raise HTTPException(status_code=400, detail="请先在「编辑考试」里把目标总分设为大于 0 的数")
    # 智能选题里可能 await AI 补题；等待期间考试可能已被发布/结束，写卷前再验一次
    _assert_exam_still_draft(exam_id, "自动选题")
    inserted = exam_scoring.insert_paper_questions(
        exam_id, [(int(q["id"]), 0.0) for q in picked])

    added_map = {int(q["id"]): q for q in picked}
    added_questions = [{
        "id": qid,
        "type": added_map[qid]["type"],
        "question_text": added_map[qid]["question_text"],
        "difficulty": added_map[qid]["difficulty"],
        "knowledge_points": added_map[qid]["knowledge_points"],
    } for qid in inserted]

    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    execute_update("UPDATE exams SET updated_at = ? WHERE id = ?", (now, exam_id))

    gap = exam_scoring.rebalance_paper(exam_id, exam["total_score"])
    short = max(want - len(picked), 0)
    parts = [f"智能选题完成，共添加 {len(inserted)} 道试题"]
    if short:
        parts.append(f"目标 {want} 道，题库只凑到 {len(picked)} 道（还缺 {short} 道）")
    if abs(gap) > 0.05:
        parts.append(_gap_text(gap))
    else:
        parts.append(f"全卷分值已按目标总分 {round(float(exam['total_score'] or 0), 1)} 分配平")
    if skipped_types:
        parts.append("已忽略不支持判分的题型：" + "、".join(skipped_types))

    # 给老师看的"题从哪来"说明：兜底题、学科隔离、重复折叠
    notice = _pool_notice(audit)

    type_stats, diff_stats = stats_of(picked)
    logger.info(f"用户 {username} 智能选题: 考试{exam_id} 选取={len(inserted)}题 缺口={gap} "
                f"题型={type_stats} 难度={diff_stats} {notice} | {reason}")

    return {
        "message": "，".join(parts),
        "added": len(inserted),
        "questions": added_questions,
        "score_gap": gap,
        "target_total": exam["total_score"],
        "rebalanced": abs(gap) <= 0.05,
        "short_by": max(want - len(picked), 0),
        "ai_filled": filled_by_ai,
        "ai_fill_notes": ai_notes,
        "notice": "；".join([x for x in [notice] + list(ai_notes) if x]),
        "fallback_only": bool(audit.get("fallback_only")),
        "reason": reason,
        "type_stats": type_stats,
        "difficulty_stats": diff_stats,
        "type_scores": exam_scoring.type_scores_of(exam_id, inserted),
        **impact,
    }


# ── 学生答题 ──

def _attempt_deadline(attempt: dict, exam: dict):
    """X1: 个人作答截止时间 = 开始时间 + 考试时长(+3 分钟宽限)；未设时长返回 None(仅受考试起止窗约束)

    实现挪到 exam_scoring.attempt_deadline —— "还有没有人正在作答"的守卫必须与计时器
    用同一个超时口径，否则会出现"计时说他早超时了、守卫却说他在答"的死锁式互斥。
    """
    return exam_scoring.attempt_deadline(attempt, exam)


def _remaining_seconds(exam: dict, attempt: dict | None) -> int | None:
    """服务端裁决的剩余作答秒数（倒计时以服务端为准，刷新不再从头计）

    未设时长返回 None（只受考试起止窗约束）。这里给的是「到个人时长结束」的秒数，
    归零后前端自动交卷；真正拒绝提交的硬截止在 _attempt_deadline（含 +3 分钟宽限）。
    """
    if not attempt:
        return None
    try:
        dur = float(exam.get("duration") or 0)
    except (TypeError, ValueError):
        dur = 0
    if dur <= 0:
        return None
    try:
        started = datetime.strptime(str(attempt.get("started_at") or ""), "%Y-%m-%d %H:%M:%S")
    except (TypeError, ValueError):
        return None
    left = int(dur * 60 - (datetime.now() - started).total_seconds())
    return max(0, left)


def _normalize_client_attempt(attempt):
    """客户端只识别 in_progress/submitted: 过期记录不返回, 批改中短暂表现为进行中

    2026-10 补 grading 标记: 'grading' 是"已交卷、后台正在判主观题"的过渡态,
    归一成 in_progress 之后, 学生考试列表会把刚交的卷子显示成「进行中」并给出
    「继续考试」按钮(点进去还能接着答)。加一个布尔位让前端能区分这两种"进行中"。
    """
    if attempt and attempt.get("status") == "grading":
        attempt = dict(attempt)
        attempt["status"] = "in_progress"
        attempt["grading"] = True
    return attempt


@router.post("/{exam_id}/start")
def start_exam(exam_id: int, request: Request):
    """学生开始考试（创建答题记录）"""
    user = get_current_user(request)
    username = user["username"]
    role = user.get("role", 2)

    if role != 2:
        raise HTTPException(status_code=403, detail="仅学生可以参加考试")

    exam = execute_query_one("SELECT * FROM exams WHERE id = ?", (exam_id,))
    if not exam:
        raise HTTPException(status_code=404, detail="考试不存在")

    if exam["status"] != "published":
        raise HTTPException(status_code=400, detail="考试未发布或已结束")

    # 检查活动范围
    student_rows = user_query(
        "SELECT grade, class FROM users WHERE username=?", (username,)
    )
    s_grade = str(student_rows[0][0] or "").strip() if student_rows else ""
    s_class = str(student_rows[0][1] or "").strip() if student_rows else ""
    if not check_activity_visibility(
        student_username=username,
        student_grade=s_grade,
        student_class=s_class,
        creator_username=exam["creator_username"],
        target_scope=exam.get("target_scope", "teacher_classes"),
        target_grade=exam.get("target_grade", ""),
        target_class=exam.get("target_class", ""),
        target_users=exam.get("target_users", ""),
    ):
        raise HTTPException(status_code=403, detail="无权参加该考试")

    # 检查考试时间范围
    now = datetime.now()
    if exam.get("start_time"):
        try:
            start_time = datetime.strptime(exam["start_time"], "%Y-%m-%d %H:%M:%S")
            if now < start_time:
                raise HTTPException(status_code=400, detail="考试尚未开始")
        except ValueError:
            pass
    if exam.get("end_time"):
        try:
            end_time = datetime.strptime(exam["end_time"], "%Y-%m-%d %H:%M:%S")
            if now > end_time:
                raise HTTPException(status_code=400, detail="考试已结束")
        except ValueError:
            pass

    # 检查答题次数
    attempts = execute_query(
        """SELECT * FROM exam_attempts
           WHERE exam_id = ? AND student_username = ? AND status = 'submitted'""",
        (exam_id, username),
    )
    if len(attempts) >= exam["max_attempts"]:
        raise HTTPException(status_code=400,
                            detail=f"已达到最大答题次数 ({exam['max_attempts']}次)")

    # 检查是否有进行中的答题（X1: 超时未交的旧尝试置为 expired, 允许重新开始）
    in_progress = execute_query_one(
        """SELECT * FROM exam_attempts
           WHERE exam_id = ? AND student_username = ? AND status IN ('in_progress','grading')
           ORDER BY id DESC LIMIT 1""",
        (exam_id, username),
    )
    if in_progress:
        _dl = _attempt_deadline(in_progress, exam)
        if _dl is None or now <= _dl:
            return {
                "message": "检测到进行中的答题，继续作答",
                "attempt_id": in_progress["id"],
                "existing": True,
                # 倒计时以服务端 started_at 为准，刷新/换设备不再重置
                "remaining_seconds": _remaining_seconds(exam, in_progress),
            }
        execute_update(
            "UPDATE exam_attempts SET status='expired' WHERE id=? AND status IN ('in_progress','grading')",
            (in_progress["id"],),
        )

    # 获取学生姓名
    name_rows = user_query("SELECT name FROM users WHERE username=?", (username,))
    student_name = name_rows[0][0] if name_rows and name_rows[0][0] else username

    now_str = now.strftime("%Y-%m-%d %H:%M:%S")
    try:
        attempt_id = execute_insert(
            """INSERT INTO exam_attempts
               (exam_id, student_username, student_name, started_at, status, total_score)
               VALUES (?, ?, ?, ?, 'in_progress', ?)""",
            (exam_id, username, student_name, now_str, exam["total_score"]),
        )
    except Exception:
        # X4: 并发下另一请求已创建进行中记录(唯一索引拦截), 复用既有记录
        _active = execute_query_one(
            """SELECT id FROM exam_attempts
               WHERE exam_id = ? AND student_username = ? AND status IN ('in_progress','grading')
               ORDER BY id DESC LIMIT 1""",
            (exam_id, username),
        )
        if _active:
            return {
                "message": "检测到进行中的答题，继续作答",
                "attempt_id": _active["id"],
                "existing": True,
                "remaining_seconds": _remaining_seconds(exam, _active),
            }
        raise

    return {
        "message": "考试开始",
        "attempt_id": attempt_id,
        "existing": False,
        "remaining_seconds": _remaining_seconds(exam, {"started_at": now_str}),
    }


class ExamDraftSave(BaseModel):
    """学生中途保存的答题草稿（不判分、不改状态）"""
    answers: dict[str, Any]


_DRAFT_MAX_ITEMS = 500      # 一份卷子不可能有这么多题，超出即视为异常请求
_DRAFT_MAX_BYTES = 200_000  # 草稿 JSON 上限 200KB


@router.post("/{exam_id}/save")
def save_exam_draft(exam_id: int, req: ExamDraftSave, request: Request):
    """答题中途保存草稿：刷新、误关、断网后不再整卷重做。

    只允许本人、只允许 in_progress、只允许在个人时限内；
    题号一律过滤成本卷真实题目，避免把垃圾键写进草稿。
    """
    user = get_current_user(request)
    username = user["username"]
    if user.get("role", 2) != 2:
        raise HTTPException(status_code=403, detail="仅学生可以保存答题草稿")

    exam = execute_query_one("SELECT * FROM exams WHERE id = ?", (exam_id,))
    if not exam:
        raise HTTPException(status_code=404, detail="考试不存在")

    attempt = execute_query_one(
        """SELECT id, started_at FROM exam_attempts
           WHERE exam_id = ? AND student_username = ? AND status = 'in_progress'
           ORDER BY id DESC LIMIT 1""",
        (exam_id, username),
    )
    if not attempt:
        raise HTTPException(status_code=400, detail="没有进行中的答题记录")

    _dl = _attempt_deadline(attempt, exam)
    if _dl is not None and datetime.now() > _dl:
        raise HTTPException(status_code=400, detail="答题已超出考试时长限制")

    if len(req.answers) > _DRAFT_MAX_ITEMS:
        raise HTTPException(status_code=400, detail="草稿内容异常（题目数超限）")

    # question_db.execute_query 返回的是字典行（不是元组），必须按列名取
    valid_ids = {str(r["question_id"]) for r in (execute_query(
        "SELECT question_id FROM exam_questions WHERE exam_id = ?", (exam_id,)
    ) or [])}
    cleaned = {k: v for k, v in req.answers.items() if str(k) in valid_ids}
    payload = json.dumps(cleaned, ensure_ascii=False)
    if len(payload.encode("utf-8")) > _DRAFT_MAX_BYTES:
        raise HTTPException(status_code=400, detail="草稿内容过大，请缩短作答文本")

    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    execute_update(
        "UPDATE exam_attempts SET draft_answers = ?, draft_saved_at = ? WHERE id = ? AND status = 'in_progress'",
        (payload, now_str, attempt["id"]),
    )
    return {
        "message": "草稿已保存",
        "saved_at": now_str,
        "remaining_seconds": _remaining_seconds(exam, attempt),
    }


# ── AI 批改辅助函数 ──

def _extract_json_from_ai_response(text: str) -> dict[str, Any] | None:
    """从 AI 响应中提取 JSON 对象（支持嵌套 {}）"""
    if not text:
        return None
    text = text.strip()
    # 尝试直接解析整段文本
    try:
        return json.loads(text)
    except (json.JSONDecodeError, TypeError):
        pass
    # 尝试提取被 ```json ... ``` 包裹的代码块
    code_match = re.search(r'```(?:json)?\s*\n?([\s\S]*?)\n?```', text)
    if code_match:
        try:
            return json.loads(code_match.group(1).strip())
        except (json.JSONDecodeError, TypeError):
            pass
    # 用栈匹配法提取最外层的完整 JSON 对象（支持嵌套）
    i = text.find('{')
    if i < 0:
        return None
    depth = 0
    in_str = False
    escape = False
    for j in range(i, len(text)):
        ch = text[j]
        if escape:
            escape = False
            continue
        if ch == '\\' and in_str:
            escape = True
            continue
        if ch == '"':
            in_str = not in_str
            continue
        if in_str:
            continue
        if ch == '{':
            depth += 1
        elif ch == '}':
            depth -= 1
            if depth == 0:
                try:
                    return json.loads(text[i:j + 1])
                except (json.JSONDecodeError, TypeError):
                    break
    # 最后兜底：统一容错层（全角定界/冒号漂移/非法转义/尾逗号）
    from backend import ai_json
    parsed = ai_json.try_parse(text)
    if isinstance(parsed, dict):
        return parsed
    i0, j0 = text.find("{"), text.rfind("}")
    if 0 <= i0 < j0:
        parsed = ai_json.try_parse(text[i0:j0 + 1])
        if isinstance(parsed, dict):
            return parsed
    return None


async def _grade_short_with_ai(q: dict[str, Any], student_answer: str, api_key: str, sem: asyncio.Semaphore) -> dict[str, Any]:
    """AI 批改简答题，返回含评语的详细批改结果"""
    qid = str(q["id"])
    correct_answer = q["correct_answer"]
    q_score = q["score"] or 10
    async with sem:
        try:
            from backend.prompts.exam import SHORT_ANSWER_GRADING_PROMPT
            question_text = str(q.get("question_text", "") or "")
            prompt = SHORT_ANSWER_GRADING_PROMPT.format(
                question_text=question_text.replace('{', '{{').replace('}', '}}'),
                correct_answer=str(correct_answer or "").replace('{', '{{').replace('}', '}}'),
                max_score=str(q_score),
                half_score=str(q_score * 0.5),
                near_full=str(q_score * 0.8),
                half_minus=str(q_score * 0.4),
                student_answer=clip_answer(student_answer, "short").replace('{', '{{').replace('}', '}}'),
            )
            # S-GRADING: 评分 prompt 不注入技能 —— 技能段会多塞约 1900 字教学指令
            # (「禁止直接给出最终答案、要展示推导过程」等), 与「只输出 JSON」冲突,
            # 返回变成散文 → 解析失败 → 静默退回关键词判 0 分。与练习侧同一结论。
            ai_resp = await call_ai_async(prompt, api_key, json_mode=True, use_kb=False,
                                          max_tokens=budget("grading_short"),
                                          temperature=GRADING_TEMPERATURE)
            result = _extract_json_from_ai_response(ai_resp)
            if result:
                ai_score = float(result.get("score", 0))
                ai_score = max(0, min(ai_score, q_score))
                return {
                    "student_answer": student_answer,
                    "correct_answer": correct_answer,
                    "score": ai_score,
                    "max_score": q_score,
                    "is_correct": ai_score >= q_score * 0.6,
                    "comment": result.get("comment", ""),
                    "feedback": result.get("feedback", ""),
                    "key_points_hit": result.get("key_points_hit", []),
                    "key_points_missed": result.get("key_points_missed", []),
                    # S-GRADING: 标明这份结果是谁给的, 后台批改器据此判断要不要转人工
                    "graded_by": "ai",
                }
        except Exception as e:
            logger.warning(f"AI 批改简答题 {qid} 失败: {e}")
    # AI 失败回退到关键词匹配
    is_correct = _check_short_answer(student_answer, correct_answer)
    return {
        "student_answer": student_answer,
        "correct_answer": correct_answer,
        "score": q_score if is_correct else 0,
        "max_score": q_score,
        "is_correct": is_correct,
        "comment": "",
        "feedback": "",
        "key_points_hit": [],
        "key_points_missed": [],
        "graded_by": "keyword",     # S-GRADING: 没走成 AI, 关键词兜底
    }


async def _grade_essay_with_ai(q: dict[str, Any], student_answer: str, api_key: str, sem: asyncio.Semaphore,
                                 subject: str = "") -> dict[str, Any]:
    """AI 多维批改主观题/作文，返回含维度评分的详细批改结果"""
    qid = str(q["id"])
    correct_answer = q["correct_answer"]
    q_score = q["score"] or 20
    async with sem:
        try:
            from backend.prompts.exam import ESSAY_GRADING_PROMPT
            question_text = str(q.get("question_text", "") or "")
            # S-GRADING: 这里只加学科角色, 不再 apply_skills(理由同上)
            ai_role = build_ai_role(subject=subject)
            prompt = f"{ai_role}" + ESSAY_GRADING_PROMPT.format(
                subject=subject.replace('{', '{{').replace('}', '}}'),
                question_text=question_text.replace('{', '{{').replace('}', '}}'),
                correct_answer=str(correct_answer or "").replace('{', '{{').replace('}', '}}'),
                max_score=str(q_score),
                student_answer=clip_answer(student_answer, "essay").replace('{', '{{').replace('}', '}}'),
            )
            ai_resp = await call_ai_async(prompt, api_key, json_mode=True, use_kb=False,
                                          max_tokens=budget("grading_essay"),
                                          temperature=GRADING_TEMPERATURE)
            result = _extract_json_from_ai_response(ai_resp)
            if result:
                ai_score = float(result.get("score", 0))
                ai_score = max(0, min(ai_score, q_score))
                dims = result.get("dimensions", {})
                return {
                    "student_answer": student_answer,
                    "correct_answer": correct_answer,
                    "score": ai_score,
                    "max_score": q_score,
                    "is_correct": ai_score >= q_score * 0.6,
                    "grading_type": "essay",
                    "dimensions": {
                        "content": dims.get("content", {}),
                        "structure": dims.get("structure", {}),
                        "language": dims.get("language", {}),
                    },
                    "overall_comment": result.get("overall_comment", ""),
                    "improvement_suggestions": result.get("improvement_suggestions", []),
                    "key_points_hit": result.get("key_points_hit", []),
                    "key_points_missed": result.get("key_points_missed", []),
                    "graded_by": "ai",         # S-GRADING: AI 多维评分成功
                }
        except Exception as e:
            logger.warning(f"AI 批改主观题 {qid} 失败: {e}")
    # AI 失败回退到关键词匹配
    is_correct = _check_short_answer(student_answer, correct_answer)
    return {
        "student_answer": student_answer,
        "correct_answer": correct_answer,
        "score": q_score if is_correct else 0,
        "max_score": q_score,
        "is_correct": is_correct,
        "grading_type": "essay",
        "dimensions": {},
        "overall_comment": "AI 批改失败，使用关键词匹配评分",
        "improvement_suggestions": [],
        "key_points_hit": [],
        "key_points_missed": [],
        "graded_by": "keyword",     # S-GRADING: 没走成 AI, 关键词兜底
    }


def _claim_settlement(attempt_id: Any) -> bool:
    """抢占本份答卷的"结算权"：抢到才发通知/进错题本/发积分/推学伴。

    settled_at 为空 → 写入当前时间戳, rowcount=1 即抢占成功; 已被别人占过则返回 False。
    列还没补上(极老库未跑过启动期迁移)时**放行而不是拦死** —— 宁可不幂等, 也不能因为
    缺列就一条通知都不发。
    """
    if not attempt_id:
        return True
    stamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    try:
        changed = execute_update(
            "UPDATE exam_attempts SET settled_at = ? WHERE id = ? AND ifnull(settled_at, '') = ''",
            (stamp, attempt_id),
        )
    except Exception as e:
        logger.warning(f"[结算抢占] settled_at 不可用, 按原逻辑继续结算: {e}")
        return True
    if not changed:
        logger.info(f"[结算抢占] 答卷 {attempt_id} 已结算过, 跳过重复的通知/错题本/积分")
    return bool(changed)



def _settle_exam_after_submit(username: str, exam_id: int, exam_title: str, attempt: dict,
                              exam: dict | None = None) -> None:
    """B1: 交卷后的结算重活（参与分 / 通知 / 错题本 / 等级积分 / 学伴推送）在后台线程跑。

    与改前同步版本做的事完全一致，只是不在请求线程上；幂等由 _settle_exam_attempt
    内部的 _claim_settlement(attempt_id) 保证（抢到 settled_at 才发，重复调用不重发）。
    exam 传的是交卷那一瞬间读到的 exam 快照（与改前同步版本传入的同一个对象），
    这样后台也按"交卷时"的标题/及格线/教师结算，不受交卷后教师改卷的影响。
    """
    try:
        from backend.reward_engine import award_participation
        award_participation(username, "exam", str(exam_id), exam_title)
    except Exception as rw_err:
        logger.warning(f"考试参与积分发放失败 (user={username}, exam_id={exam_id}): {rw_err}")
    try:
        _settle_exam_attempt(attempt, exam)
    except Exception as st_err:
        logger.warning(f"考试结算失败 (user={username}, exam_id={exam_id}): {st_err}")
        logger.warning(traceback.format_exc())

def _settle_exam_attempt(attempt: dict, exam: dict | None = None) -> dict:
    """一份考试答卷判分完毕后的收尾：成绩通知 + 教师通知 + 错题本 + 等级积分 + 学伴推送

    有主观题挂在后台批改队列时，提交请求里一律不做这些动作 —— 否则会拿
    "只算了客观分的临时成绩"去发通知、进错题本、按低档发等级积分，几十秒后又变了。
    参与分与成绩无关，仍在提交当场发。可重复调用（award_*/错题本自身都做了去重）。
    """
    exam_id = attempt["exam_id"]
    username = attempt["student_username"]
    earned = round(float(attempt.get("score") or 0), 1)
    if not exam:
        exam = execute_query_one("SELECT * FROM exams WHERE id = ?", (exam_id,))
    if not exam:
        return {"settled": False, "reason": "考试不存在"}
    if not _claim_settlement(attempt.get("id")):
        return {"settled": False, "reason": "已结算过(重复收敛), 本次不再重发通知"}
    total = float(attempt.get("total_score") or exam.get("total_score") or 0)
    try:
        graded = json.loads(attempt.get("answers") or "{}") if isinstance(attempt.get("answers"), str) \
            else (attempt.get("answers") or {})
    except (json.JSONDecodeError, TypeError):
        graded = {}
    if not isinstance(graded, dict):
        graded = {}
    title = exam.get("title") or f"考试#{exam_id}"

    # ── 学生成绩通知 ──
    try:
        from backend.api.notification_router import create_notification
        passed_str = "通过" if earned >= (exam.get("pass_score") or 0) else "未通过"
        create_notification(
            username, "exam", f"考试「{title}」成绩已出",
            f"得分 {earned}/{total}（{passed_str}）{review_suffix(graded)}", "/exam",
            source_type="exam", source_id=str(exam_id),
        )
    except Exception as notify_err:
        logger.warning(f"发送考试结果通知失败: {notify_err}")

    # ── 通知教师 ──
    try:
        from backend.api.notification_router import create_notification
        teacher_username = exam.get("creator_username", "")
        if teacher_username and teacher_username != username:
            name_rows = user_query("SELECT name FROM users WHERE username=?", (username,))
            student_display = name_rows[0][0] if name_rows and name_rows[0][0] else username
            create_notification(
                teacher_username, "exam", f"学生提交答卷: {student_display}",
                f"已提交考试「{title}」，得分 {earned}/{total}{review_suffix(graded)}",
                f"/exam/{exam_id}/results",
                source_type="exam", source_id=str(exam_id),
            )
    except Exception as notify_err:
        logger.warning(f"发送教师通知失败: {notify_err}")

    # ── 错题本 ──
    try:
        from backend.api.wrong_book_router import (
            record_wrong_answers, mark_wrong_mastered, check_and_auto_generate_wrong_practice,
        )
        # B4: 判不准(needs_review)的题不算定稿, 不先进错题本 —— 教师复核判定后再回写,
        # 避免"AI 没把握 → 学生先背一条错账"
        # R3: teacher_adjusted 的题由复核端点记账(_upsert_wrong 对已 pending 行会
        # wrong_count+1, 两处都记=同一次判错数两次), 结算统一跳过。
        recordable = {k: v for k, v in graded.items()
                      if isinstance(v, dict) and not v.get("needs_review")
                      and not v.get("teacher_adjusted")}
        record_wrong_answers(username, exam_id, recordable)
        correct_graded = {k: v for k, v in graded.items()
                          if isinstance(v, dict) and v.get("is_correct", False)
                          and not v.get("needs_review")}
        if correct_graded:
            mark_wrong_mastered(username, correct_graded)
        # W10: 阈值检查与练习生成放后台线程, 不拖慢请求
        spawn_bg(check_and_auto_generate_wrong_practice, username,
                 name=f"错题巩固练习检查({username})")
    except Exception as wb_err:
        logger.warning(f"记录错题失败 (user={username}, exam_id={exam_id}): {wb_err}")
        logger.warning(traceback.format_exc())

    # ── 等级积分(得分率) ──
    try:
        from backend.reward_engine import award_grade
        award_grade(username, "exam", str(exam_id), earned, total, title)
    except Exception as rw_err:
        logger.warning(f"考试等级积分结算失败 (user={username}, exam_id={exam_id}): {rw_err}")

    # ── AI 学伴考试结果推送 ──
    try:
        from backend.companion_push import push_exam_result
        push_exam_result(username, title, earned, total, earned >= (exam.get("pass_score") or 0))
    except Exception as cp_err:
        logger.warning(f"学伴推送失败: {cp_err}")

    return {"settled": True, "score": earned, "total": total}


def _submitted_receipt(attempt_row: dict, exam: dict) -> dict:
    """X5: 重复提交时幂等返回既有批改结果。

    AI 批改(简答/作文)可能超过前端超时, 学生端显示"提交失败"但服务端仍在
    正常完成; 学生再次点击提交时旧实现一律 400("没有进行中的答题记录"/
    "该考试已提交"), 造成"明明有成绩却提示失败"的错觉。这里直接返回已存的
    得分与结果, 让第二次点击变成"看到成绩"而不是报错。
    """
    graded: dict = {}
    raw = attempt_row.get("answers")
    try:
        if isinstance(raw, str) and raw:
            graded = json.loads(raw)
        elif isinstance(raw, dict):
            graded = raw
    except (json.JSONDecodeError, TypeError):
        graded = {}
    earned = attempt_row.get("score") or 0.0
    pass_score = exam.get("pass_score") or 0
    pend = len(pending_keys(graded if isinstance(graded, dict) else {}))
    # 满分以"提交时写进答卷的那个数"为准（判分已改为按卷面实算）；
    # 只有改规则之前提交的老答卷没写下 total_score，才回退到考试的设定总分
    receipt_total = attempt_row.get("total_score") or exam["total_score"]
    if pend:
        # 主观题还在后台批改: 再次点击提交时看到的是临时分, 说清楚免得被当成判错
        return {
            "message": f"已提交，{pend} 道主观题正在批改中，成绩稍后自动更新",
            "attempt_id": attempt_row["id"],
            "score": earned,
            "total_score": receipt_total,
            "passed": earned >= pass_score,
            "details": graded if exam.get("show_result_immediately") else None,
            "pending_ai": pend,
        }
    return {
        "message": "已提交，请勿重复提交",
        "attempt_id": attempt_row["id"],
        "score": earned,
        "total_score": receipt_total,
        "passed": earned >= pass_score,
        "details": graded if exam.get("show_result_immediately") else None,
        "pending_ai": 0,
    }



def _exam_blank_entry(q: dict[str, Any], q_max: float, mode: str) -> dict[str, Any]:
    """C6: 空白主观题当场定 0 分(结构字段齐全, 学生端/复核端点都能直接渲染)。"""
    one = blank_zero_entry(q.get("correct_answer"), q_max, "")
    one.update({"comment": "", "key_points_hit": [], "key_points_missed": []})
    if mode == "essay":
        one.update({"grading_type": "essay", "dimensions": {},
                    "overall_comment": "", "improvement_suggestions": []})
    return one


# ── S-GRADING(A2): 考试现场判分/兜底的两个可测单元 ──
def _exam_fill_rule_entry(q: dict[str, Any], student_answer: str) -> dict[str, Any] | None:
    """填空题当场规则判分（与同步练习 S-FILL 同一口径：逐空比对、按命中空数比例给分）。

    返回 None = 参考答案切不出可比对要点 → 交回调用方走 AI 队列。
    """
    one = _fill_rule(q, str(student_answer or ""))
    if one is None:
        return None
    one.setdefault("comment", "")
    one.setdefault("feedback", "")
    one["key_points_hit"] = []
    one["key_points_missed"] = []
    return one


def _exam_nokey_entry(q: dict[str, Any], mode: str, student_answer: str) -> dict[str, Any]:
    """没配 API Key 时的当场兜底 —— 与练习/测验同一口径(grading_rules.keyword_fallback)。

    旧实现走 _check_short_answer：逗号切词、任一命中即给满分，且不打任何待复核标记；
    这正是练习侧实测误判后退役掉的旧口径。现在 fill 先逐空规则，其余按要点命中比例给分，
    切不出要点给 0 分并标 needs_review（判不准 ≠ 判错，进"待批改"待办而不是定稿成错卷）。
    """
    one: dict[str, Any] | None = _fill_rule(q, student_answer) if q.get("type") == "fill" else None
    if one is None:
        one = _keyword_rule(q.get("correct_answer"), float(q.get("score") or 10), student_answer)
    one.setdefault("comment", "")
    one.setdefault("key_points_hit", [])
    one.setdefault("key_points_missed", [])
    if one.get("needs_review"):
        one["grading"] = "review"
    if mode == "essay":
        one.update({
            "grading_type": "essay",
            "dimensions": {},
            "overall_comment": "当前为要点规则兜底评分，配置 API Key 后开启 AI 多维评分",
            "improvement_suggestions": [],
        })
    return one


@router.post("/{exam_id}/submit")
def submit_exam(exam_id: int, req: ExamSubmit, request: Request):
    """学生提交答案并自动批改（支持简答题 AI 语义批改 + 主观题/作文 AI 多维评分）"""
    user = get_current_user(request)
    username = user["username"]
    role = user.get("role", 2)

    if role != 2:
        raise HTTPException(status_code=403, detail="仅学生可以提交答案")

    exam = execute_query_one("SELECT * FROM exams WHERE id = ?", (exam_id,))
    if not exam:
        raise HTTPException(status_code=404, detail="考试不存在")

    # 获取进行中的答题记录
    attempt = execute_query_one(
        """SELECT id, started_at FROM exam_attempts
           WHERE exam_id = ? AND student_username = ? AND status = 'in_progress'
           ORDER BY id DESC LIMIT 1""",
        (exam_id, username),
    )
    if not attempt:
        # X5: 可能首单已提交成功(前端超时误报失败)或仍在 AI 批改中
        last = execute_query_one(
            """SELECT id, status, score, answers FROM exam_attempts
               WHERE exam_id = ? AND student_username = ?
               ORDER BY id DESC LIMIT 1""",
            (exam_id, username),
        )
        if last and last["status"] == "submitted":
            return _submitted_receipt(last, exam)
        if last and last["status"] == "grading":
            raise HTTPException(status_code=400,
                                detail="答卷已收到，AI 正在批改中，请勿重复提交，稍后刷新即可查看成绩")
        raise HTTPException(status_code=400, detail="没有进行中的答题记录")

    attempt_id = attempt["id"]

    # X2: 原子占坑 in_progress→grading, 并发重复提交只放行第一个(避免 AI 批改重复计费)
    claimed = execute_update(
        "UPDATE exam_attempts SET status='grading' WHERE id=? AND status='in_progress'",
        (attempt_id,),
    )
    if claimed == 0:
        _st = execute_query_one("SELECT id, status, score, answers FROM exam_attempts WHERE id=?", (attempt_id,))
        if _st and _st["status"] == "submitted":
            # X5: 并发重复提交 → 幂等返回既有结果, 不再误报失败
            return _submitted_receipt(_st, exam)
        if _st and _st["status"] == "grading":
            raise HTTPException(status_code=400,
                                detail="答卷已收到，AI 正在批改中，请勿重复提交，稍后刷新即可查看成绩")
        raise HTTPException(status_code=400, detail="答题记录状态已变化(批改中或已过期), 请刷新后查看结果")

    # X1: 个人时长校验(开始时间+时长+宽限)
    _dl = _attempt_deadline(attempt, exam)
    if _dl is not None and datetime.now() > _dl:
        execute_update("UPDATE exam_attempts SET status='expired' WHERE id=? AND status='grading'", (attempt_id,))
        raise HTTPException(status_code=400, detail="答题已超出考试时长限制, 请重新进入考试页面开始作答")

    # 校验考试是否已过期
    now_dt = datetime.now()
    if exam.get("end_time"):
        try:
            end_dt = datetime.strptime(exam["end_time"], "%Y-%m-%d %H:%M:%S")
            if now_dt > end_dt:
                raise HTTPException(status_code=400, detail="考试已结束，无法提交")
        except ValueError:
            pass

    # 获取所有题目信息（含 question_text 用于 AI 批改）
    questions = execute_query(
        """SELECT q.id, q.type, q.question_text, q.correct_answer, q.options, eq.score
           FROM exam_questions eq
           JOIN question_bank q ON q.id = eq.question_id
           WHERE eq.exam_id = ? AND q.status = 'active'""",
        (exam_id,),
    )

    # 检测是否有题目已被删除
    total_in_exam = execute_query_one(
        "SELECT COUNT(*) as cnt FROM exam_questions WHERE exam_id = ?",
        (exam_id,),
    )
    if total_in_exam and len(questions) < total_in_exam["cnt"]:
        deleted_count = total_in_exam["cnt"] - len(questions)
        logger.warning(f"考试 {exam_id} 有 {deleted_count} 道题已被删除，跳过评分")

    # 满分以"卷面实算"为准：exams.total_score 只是教师设的目标值，一旦与 Σ每题分值不一致
    # （历史上选题路径会打破它），拿它当分母就让学生满分不可达、或得分超过 100%。
    paper_total = round(sum(float(q["score"] or 0) for q in questions), 1)
    total_score = paper_total if paper_total > 0 else float(exam["total_score"] or 0)
    if paper_total > 0 and abs(paper_total - float(exam["total_score"] or 0)) > 0.5:
        logger.warning(f"考试 {exam_id} 卷面合计 {paper_total} 与目标总分 "
                       f"{exam['total_score']} 不一致，判分已按卷面实算")
    earned_score = 0.0
    graded_answers = {}       # 批改结果（含评语）
    grading_details = {}      # AI 详细批改数据（多维评分等，仅主观题/作文）

    # 按题型分组
    objective_qs = [q for q in questions if q["type"] in ("single", "multiple", "true_false")]
    short_qs = [q for q in questions if q["type"] in ("short", "fill")]  # 简答+填空：AI语义批改
    essay_qs = [q for q in questions if q["type"] in ("essay", "subjective")]

    # ── 客观题（单选/多选/判断）：精确匹配 ──
    for q in objective_qs:
        qid = str(q["id"])
        student_answer = req.answers.get(qid, "")
        correct_answer = q["correct_answer"]
        q_score = q["score"] or (total_score / max(len(questions), 1))
        _opts = _exam_opts_of(q.get("options"))
        is_correct = _check_choice_answer(student_answer, correct_answer, q["type"], _opts)
        if q["type"] == "multiple":
            from backend.answer_norm import score_multiple_choice
            q_earned = score_multiple_choice(student_answer, correct_answer, _opts, q_score)
        else:
            q_earned = q_score if is_correct else 0
        earned_score += q_earned
        graded_answers[qid] = {
            "student_answer": student_answer,
            "correct_answer": correct_answer,
            "score": q_earned,
            "max_score": q_score,
            "is_correct": is_correct,
        }

    # ── 获取 API Key（所有 AI 批改共享） ──
    try:
        from backend.api.chat_router import get_api_keys
        api_key, _ = get_api_keys(username)
    except Exception:
        api_key = ""
    if not api_key or not api_key.strip():
        api_key = ""  # 统一处理

    # ── 主观题（简答/填空/作文）：S-GRADING(P2) 一律交给后台批改器 ──
    # 提交请求里不再等 AI：一个班 40 人 × 5 道主观题 = 200 次调用，既慢又费 token。
    # 这里只写 grading='pending' 占位并把整行标记 ai_pending=1，由后台按「同一道题」
    # 合并多份答案批量评分，判完再补成绩通知/错题本/等级积分/学伴推送。
    pending_ai = 0
    subjective = [(q, "short") for q in short_qs] + [(q, "essay") for q in essay_qs]
    # [S-GRADING(A2)] fill 先逐空规则当场判(与练习同口径)，判不准才入队；判不准的兜底
    # 统一走 grading_rules（要点比例给分 + needs_review），不再是"任一关键词命中即满分"。
    if subjective and api_key:
        for q, mode in subjective:
            qid = str(q["id"])
            q_max = float(q["score"] or (total_score / max(len(questions), 1)))
            student_answer = req.answers.get(qid, "")
            if not str(student_answer or "").strip():
                # C6: 空白=确定 0 分, 不占后台额度也不劳教师复核
                graded_answers[qid] = _exam_blank_entry(q, q_max, mode)
                continue
            if mode == "short" and q["type"] == "fill":
                rule = _exam_fill_rule_entry({**q, "score": q_max}, student_answer)
                if rule is not None:      # 规则判得准 → 当场定稿，不占后台额度
                    graded_answers[qid] = rule
                    earned_score += float(rule.get("score") or 0)
                    continue
            one = {
                "student_answer": student_answer,
                "correct_answer": q["correct_answer"] or "",
                "score": 0,
                "max_score": q_max,
                "is_correct": False,
                "grading": "pending",
                "graded_by": "queued",
                "comment": "",
                "feedback": "",
                "key_points_hit": [],
                "key_points_missed": [],
            }
            if mode == "essay":
                # 作文/主观题的多维评分结构先占位, 判完由批改器回填(前端按空数组渲染不报错)
                one.update({
                    "grading_type": "essay",
                    "dimensions": {},
                    "overall_comment": "",
                    "improvement_suggestions": [],
                })
                grading_details[qid] = {
                    "dimensions": {}, "overall_comment": "", "improvement_suggestions": [],
                }
            graded_answers[qid] = one
            pending_ai += 1

    # 没配 API Key 时才走当场兜底(不占后台队列), 与同步练习/随堂测验同一口径
    if subjective and not api_key:
        for q, mode in subjective:
            qid = str(q["id"])
            q_max = float(q["score"] or (total_score / max(len(questions), 1)))
            if not str(req.answers.get(qid, "") or "").strip():
                graded_answers[qid] = _exam_blank_entry(q, q_max, mode)   # C6
                continue
            one = _exam_nokey_entry({**q, "score": q_max}, mode, req.answers.get(qid, ""))
            graded_answers[qid] = one
            earned_score += float(one.get("score") or 0)
            if one.get("needs_review"):
                # 判不准 ≠ 判错：同步标进 grading_details，让首页/考试中心"待批改"能数到这份卷子
                grading_details[qid] = {
                    "needs_review": True,
                    "graded_by": one.get("graded_by") or "keyword",
                    "note": str(one.get("feedback") or "")[:200],
                }

    earned_score = round(earned_score, 1)
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    # 原子更新
    rows = execute_update(
        """UPDATE exam_attempts
           SET status = 'submitted', submitted_at = ?, score = ?, answers = ?,
               auto_graded = 1, graded_by = ?,
               grading_details = ?, ai_pending = ?, total_score = ?,
               settled_at = '', draft_answers = '', draft_saved_at = ''
            WHERE id = ? AND status = 'grading'""",
        (now, earned_score,
         json.dumps(graded_answers, ensure_ascii=False),
         # 待批改的题也先占好 grading_details 的位, 多维评分判完直接回填
         json.dumps(grading_details, ensure_ascii=False) if grading_details else '',
         '' if pending_ai else 'ai',        # 还没判完就别先声称是 AI 定的分
         1 if pending_ai else 0,
         # 满分以提交时实算的卷面为准，后台批改器与成绩通知都读这个数
         total_score,
         attempt_id),
    )
    if rows == 0:
        logger.warning(f"学生 {username} 重复提交考试 {exam_id}，已忽略")
        raise HTTPException(status_code=400, detail="该考试已提交，请勿重复提交")

    logger.info(f"学生 {username} 提交考试 {exam_id}，得分 {earned_score}/{total_score}")

    # ── 判分后续动作：S-GRADING(P2) ──
    # 参与分与成绩无关，当场发；成绩通知/教师通知/错题本/等级积分/学伴推送
    # 都必须等主观题判完，否则发出去的就是"只含客观分的临时成绩"。
    if not pending_ai:
        # B1: 结算异步化 —— 上面判分 + 写 attempt（score 已落库）已完成，学生立刻拿到分数；
        # 参与分 / 通知×2 / 错题本 / 等级积分 / 学伴推送 丢后台线程（spawn_bg），响应先回。
        # 幂等：_settle_exam_attempt 内部 _claim_settlement 抢占 settled_at，重复调用只生效一次；
        # 内容的等价性：_settle_exam_after_submit 逐行照搬改前同步版本。
        try:
            spawn_bg(
                _settle_exam_after_submit, username, exam_id, exam["title"],
                {"id": attempt_id, "exam_id": exam_id, "student_username": username,
                 "score": earned_score, "total_score": total_score,
                 "answers": json.dumps(graded_answers, ensure_ascii=False)},
                exam,
                name=f"exam-settle-{attempt_id}",
            )
        except Exception as st_err:
            logger.warning(f"考试结算调度失败 (user={username}, exam_id={exam_id}): {st_err}")
            logger.warning(traceback.format_exc())
    else:
        # 有主观题待后台批改：参与分照旧当场发（与改前一致），其余留给后台批改器结算
        try:
            from backend.reward_engine import award_participation
            award_participation(username, "exam", str(exam_id), exam["title"])
        except Exception as rw_err:
            logger.warning(f"考试参与积分发放失败 (user={username}, exam_id={exam_id}): {rw_err}")
        logger.info(f"考试 {exam_id} 答卷 {attempt_id} 已提交, {pending_ai} 道主观题转入后台批改队列")

    result = {
        "message": ("提交成功，主观题批改中，成绩稍后自动更新" if pending_ai else "提交成功"),
        "attempt_id": attempt["id"],
        "score": earned_score,
        "total_score": total_score,
        "passed": earned_score >= exam["pass_score"],   # 待批改时是临时判定, 前端按 pending_ai 覆盖显示
        "details": graded_answers if exam["show_result_immediately"] else None,
        # S-GRADING(P2): >0 表示还有主观题在后台批改, 前端据此显示「AI 批改中」并自动刷新
        "pending_ai": pending_ai,
    }

    if exam["show_result_immediately"]:
        result["details"] = graded_answers

    return result


# ═══════════════════════════════════════════════════════════
# 教师复核 AI 批改
# ═══════════════════════════════════════════════════════════

class TeacherReviewRequest(BaseModel):
    """教师复核/手动批改请求"""
    attempt_id: int
    teacher_score: float | None = None          # 手工调整的总分（null 表示不改动总分）
    teacher_comment: str | None = None           # 教师评语
    question_scores: dict[str, float] | None = None  # {question_id: 调整后的分数}
    question_comments: dict[str, str] | None = None  # {question_id: 教师针对该题的评语}


@router.post("/review", summary="教师复核/手动批改 AI 评分")
async def teacher_review_grading(req: TeacherReviewRequest, request: Request):
    """教师复核 AI 批改结果，可手动调整分数和添加评语"""
    user = get_current_user(request)
    username = user["username"]
    role = user.get("role", 2)
    if role == 2:
        raise HTTPException(status_code=403, detail="仅教师和管理员可复核批改")

    attempt = execute_query_one("SELECT * FROM exam_attempts WHERE id = ?", (req.attempt_id,))
    if not attempt:
        raise HTTPException(status_code=404, detail="答题记录不存在")

    exam = execute_query_one("SELECT * FROM exams WHERE id = ?", (attempt["exam_id"],))
    if not exam:
        raise HTTPException(status_code=404, detail="考试不存在")

    if not _can_manage_exam(username, exam):
        raise HTTPException(status_code=403, detail="无权复核此考试的成绩")

    # S-GRADING(P2): 本次复核前是否还挂着后台批改(决定要不要补结算)
    was_pending = bool(attempt.get("ai_pending"))

    updates = ["teacher_reviewed = 1", "graded_by = ?"]
    params = [username]

    # 更新总分
    final_score = attempt["score"]
    # S-GRADING(P2)修正: 只逐题改分而未显式给总分时, 总分按改后的逐题分重算
    # (见下方 answers 分支; 旧实现总分一直留在提交时的旧值, 教师补分看不到效果)
    if req.teacher_score is not None:
        final_score = round(max(float(req.teacher_score), 0), 1)
        updates.append("teacher_score = ?")
        params.append(final_score)
        updates.append("score = ?")
        params.append(final_score)

    # 更新教师评语
    if req.teacher_comment is not None:
        updates.append("teacher_comment = ?")
        params.append(req.teacher_comment)

    # 更新单题分数/评语（需要解析现有的 answers JSON）
    answers_data: dict = {}
    if req.question_scores or req.question_comments:
        answers_data = attempt.get("answers")
        if isinstance(answers_data, str):
            try:
                answers_data = json.loads(answers_data)
            except (json.JSONDecodeError, TypeError):
                answers_data = {}
        if not isinstance(answers_data, dict):
            answers_data = {}
        from copy import deepcopy
        before_answers = deepcopy(answers_data)   # B4: 错题本回滚以复核前判定为基准

        modified = False
        for qid, new_score in (req.question_scores or {}).items():
            if qid in answers_data:
                answers_data[qid]["score"] = round(max(float(new_score), 0), 1)
                answers_data[qid]["is_correct"] = answers_data[qid]["score"] >= (answers_data[qid].get("max_score", 1) * 0.6)
                answers_data[qid]["teacher_adjusted"] = True
                # S-GRADING(P2): 教师定分即视为判完, 该题退出后台批改队列(否则批改器还会来评)
                answers_data[qid]["grading"] = "graded"
                answers_data[qid].pop("needs_review", None)
                modified = True

        for qid, comment in (req.question_comments or {}).items():
            if qid in answers_data:
                answers_data[qid]["teacher_comment"] = comment
                modified = True

        if modified:
            answers_json = json.dumps(answers_data, ensure_ascii=False)
            updates.append("answers = ?")
            params.append(answers_json)
            # 逐题分已在上面改过, 总分按改后的题面重算(教师显式给总分时下面会覆盖)
            if req.teacher_score is None:
                _sum = round(sum(float(v.get("score") or 0) for v in answers_data.values()
                                 if isinstance(v, dict)), 1)
                _total = float(attempt["total_score"] or 0)
                final_score = min(_sum, _total) if _total > 0 else _sum
                updates.append("score = ?")
                params.append(final_score)

    # S-GRADING(P2): 只有逐题改分才需要重算队列标记(只改总分时题态没变, 别把 pending 抹掉)
    if answers_data:
        updates.append("ai_pending = ?")
        params.append(1 if pending_keys(answers_data) else 0)
        # 教师逐题定分=有新结果要告知, 放开结算标记, 允许再通知一次
        updates.append("settled_at = ''")

    params.append(attempt["id"])
    execute_update(
        f"UPDATE exam_attempts SET {', '.join(updates)} WHERE id = ?",
        tuple(params),
    )

    # 教师把最后一道主观题定分时, 补做考试收尾(与后台批改器同一个入口)
    if was_pending:
        try:
            again = execute_query_one("SELECT * FROM exam_attempts WHERE id = ?", (attempt["id"],))
            if again and not again.get("ai_pending"):
                _settle_exam_attempt(again, exam)
        except Exception as settle_err:
            logger.warning(f"考试结算失败 attempt={req.attempt_id}: {settle_err}")

    # S-GRADING(B4/R3): 复核改分要落账 —— 判定翻转的题回写错题本(改对→标掌握, 改错→入本),
    # 并按终评分补档。教师定过的题只由这里记账(_settle_exam_attempt 跳过 teacher_adjusted),
    # 所以无论收尾分支是否跑过都不会重复计数, 这里不再按 was_pending 跳过。
    if answers_data:
        try:
            from backend.grading_state import diff_bookkeeping
            from backend.api.wrong_book_router import record_wrong_answers, mark_wrong_mastered
            newly_correct, newly_wrong = diff_bookkeeping(before_answers, answers_data)
            if newly_correct:
                mark_wrong_mastered(attempt["student_username"], newly_correct)
            if newly_wrong:
                record_wrong_answers(attempt["student_username"], attempt["exam_id"], newly_wrong)
        except Exception as bk_err:
            logger.warning(f"考试复核账目回写失败 attempt={req.attempt_id}: {bk_err}")

    # S2: 补档不只发生在"改了逐题"时 —— 只改总分同样要按新分补高档;
    # was_pending 分支刚整体收尾过(结算内含发档)则不重复。
    if not was_pending and (answers_data or req.teacher_score is not None):
        try:
            if not pending_keys(answers_data):
                from backend.reward_engine import award_grade
                award_grade(attempt["student_username"], "exam", str(attempt["exam_id"]),
                            float(final_score or 0), float(attempt.get("total_score") or 0),
                            exam.get("title") or "")
        except Exception as rw_err:
            logger.warning(f"考试复核补档失败 attempt={req.attempt_id}: {rw_err}")

    logger.info(f"教师 {username} 复核批改 attempt_id={req.attempt_id}, score={final_score}")
    return {
        "message": "复核完成",
        "attempt_id": req.attempt_id,
        "score": final_score,
        "total_score": attempt["total_score"],
    }


@router.get("/review/{attempt_id}", summary="获取 AI 批改详情与复核信息")
async def get_grading_review_detail(attempt_id: int, request: Request):
    """获取 AI 批改详情（含多维评分明细），供教师复核参考"""
    user = get_current_user(request)
    username = user["username"]
    role = user.get("role", 2)
    if role == 2:
        raise HTTPException(status_code=403, detail="仅教师和管理员可查看批改详情")

    attempt = execute_query_one("SELECT * FROM exam_attempts WHERE id = ?", (attempt_id,))
    if not attempt:
        raise HTTPException(status_code=404, detail="答题记录不存在")

    exam = execute_query_one("SELECT * FROM exams WHERE id = ?", (attempt["exam_id"],))
    if not exam:
        raise HTTPException(status_code=404, detail="考试不存在")

    if not _can_manage_exam(username, exam):
        raise HTTPException(status_code=403, detail="无权查看")

    # 解析 answers
    answers_data = attempt.get("answers")
    if isinstance(answers_data, str):
        try:
            answers_data = json.loads(answers_data)
        except (json.JSONDecodeError, TypeError):
            answers_data = {}
    if not isinstance(answers_data, dict):
        answers_data = {}

    # 解析 grading_details（多维评分明细）
    grading_details = attempt.get("grading_details")
    if isinstance(grading_details, str):
        try:
            grading_details = json.loads(grading_details)
        except (json.JSONDecodeError, TypeError):
            grading_details = {}
    if not grading_details:
        grading_details = {}

    # 获取题目信息
    questions = execute_query(
        """SELECT q.id, q.type, q.question_text, q.correct_answer, q.options,
                  q.explanation, q.knowledge_points, eq.score as question_score,
                  q.svg_content, q.has_svg, q.media_files
           FROM exam_questions eq
           JOIN question_bank q ON q.id = eq.question_id
           WHERE eq.exam_id = ? AND q.status = 'active'
           ORDER BY eq.sort_order""",
        (attempt["exam_id"],),
    )
    for q in questions:
        if q.get("options"):
            try:
                q["options"] = json.loads(q["options"])
            except (json.JSONDecodeError, TypeError):
                q["options"] = None
        else:
            q["options"] = None

    # 为每个题目补充批改信息
    question_results = []
    for q in questions:
        qid = str(q["id"])
        ans_info = answers_data.get(qid, {})
        grading_info = grading_details.get(qid, {})
        question_results.append({
            **q,
            "student_answer": ans_info.get("student_answer", ""),
            "score": ans_info.get("score", 0),
            "max_score": ans_info.get("max_score", q.get("question_score", 0)),
            "is_correct": ans_info.get("is_correct", False),
            "comment": ans_info.get("comment", ""),
            "feedback": ans_info.get("feedback", ""),
            "teacher_comment": ans_info.get("teacher_comment", ""),
            "teacher_adjusted": ans_info.get("teacher_adjusted", False),
            "key_points_hit": ans_info.get("key_points_hit", []),
            "key_points_missed": ans_info.get("key_points_missed", []),
            # 多维评分明细（主观题/作文）
            "dimensions": grading_info.get("dimensions", ans_info.get("dimensions", {})),
            "overall_comment": grading_info.get("overall_comment", ans_info.get("overall_comment", "")),
            "improvement_suggestions": grading_info.get("improvement_suggestions", ans_info.get("improvement_suggestions", [])),
        })

    return {
        "exam": {
            "id": exam["id"],
            "title": exam["title"],
            "subject": exam["subject"],
        },
        "student": {
            "username": attempt["student_username"],
            "name": attempt["student_name"] or attempt["student_username"],
        },
        "attempt": {
            "id": attempt["id"],
            "score": attempt["score"],
            "total_score": attempt["total_score"],
            "teacher_score": attempt.get("teacher_score", -1),
            "teacher_comment": attempt.get("teacher_comment", ""),
            "teacher_reviewed": attempt.get("teacher_reviewed", 0),
            "graded_by": attempt.get("graded_by", "ai"),
            "submitted_at": attempt["submitted_at"],
            "auto_graded": attempt["auto_graded"],
        },
        "questions": question_results,
    }


def _exam_opts_of(v: Any) -> Any:
    """题目 options 可能是 dict 或 JSON 字符串。"""
    if isinstance(v, (dict, list)):
        return v
    if isinstance(v, str) and v.strip():
        try:
            return json.loads(v)
        except (json.JSONDecodeError, TypeError):
            return None
    return None


def _check_choice_answer(student: str, correct: str, q_type: str, options: Any = None) -> bool:
    """选择题/判断题判分：统一走 backend.answer_norm。

    兼容历史与导入数据里的多种写法：选项下标('0')、多选 'ABC'/'A、B、C'、
    判断题 '对/错/正确'，避免「学生选 A、库里存 0」被判错。
    """
    from backend.answer_norm import answers_equal
    return answers_equal(student, correct, options, q_type)


def _check_short_answer(student: str, correct: str) -> bool:
    """简答题检查：包含关键词"""
    if not student or not correct:
        return False
    # 如果参考答案是逗号分隔的关键词，匹配任意一个即可
    keywords = [k.strip() for k in correct.replace("，", ",").split(",") if k.strip()]
    if not keywords:
        return False
    student_clean = student.strip().lower()
    # 如果学生回答和参考答案相似度较高（简单包含判断）
    for kw in keywords:
        if kw.lower() in student_clean:
            return True
    return False


# ── 学生查看自己的答题详情（增强版：含 AI 评语和多维评分） ──

@router.get("/attempt/{attempt_id}/exam/{exam_id}")
async def get_my_attempt_detail(exam_id: int, attempt_id: int, request: Request):
    """获取学生自己的答题详情（学生可查看自己的，教师/管理员可查看任何）"""
    user = get_current_user(request)
    username = user["username"]
    role = user.get("role", 2)

    attempt = execute_query_one("SELECT * FROM exam_attempts WHERE id = ? AND exam_id = ?",
                                 (attempt_id, exam_id))
    if not attempt:
        raise HTTPException(status_code=404, detail="答题记录不存在")

    # 权限检查：学生只能看自己的；教师/管理员限本考试管理范围(X3, 与复核端点一致)
    if role == 2:
        if attempt["student_username"] != username:
            raise HTTPException(status_code=403, detail="无权查看他人的答题详情")
    else:
        _exam_row = execute_query_one("SELECT * FROM exams WHERE id = ?", (exam_id,))
        if not _exam_row or not _can_manage_exam(username, _exam_row):
            raise HTTPException(status_code=403, detail="无权查看该考试的答题详情")

    # 2027-01-02 安全补漏（riki13371337 报告的「考试解析泄漏」旁路）：
    # 学生只能看【已交卷】答卷的详情。此前这里不校验 attempt 状态 —— 学生 start 拿到
    # attempt_id 后（status='in_progress'）调本接口，就能拿到全卷 correct_answer + explanation，
    # 等于绕开 get_exam 里「学生不下发答案与解析」的脱敏，考试进行中照样泄题。
    # grading（AI 批改中）前端本来就不给入口，这里一并拒掉；教师/管理员不受影响。
    if role == 2 and attempt.get("status") != "submitted":
        raise HTTPException(status_code=403, detail="答卷尚未提交，暂不能查看答题详情")

    # 解析答案
    answers = attempt.get("answers")
    if isinstance(answers, str):
        try:
            answers = json.loads(answers)
        except (json.JSONDecodeError, TypeError):
            answers = {}
    if not isinstance(answers, dict):
        answers = {}

    # 解析 AI 详细批改数据
    grading_details = attempt.get("grading_details")
    if isinstance(grading_details, str):
        try:
            grading_details = json.loads(grading_details)
        except (json.JSONDecodeError, TypeError):
            grading_details = {}
    if not grading_details:
        grading_details = {}

    # 获取题目信息
    questions = execute_query(
        """SELECT q.id, q.type, q.question_text, q.options, q.correct_answer,
                  q.explanation, q.knowledge_points, eq.score as question_score,
                  q.svg_content, q.has_svg, q.media_files
           FROM exam_questions eq
           JOIN question_bank q ON q.id = eq.question_id
           WHERE eq.exam_id = ? AND q.status = 'active'
           ORDER BY eq.sort_order""",
        (exam_id,),
    )

    # 解析 options JSON
    for q in questions:
        if q.get("options"):
            try:
                q["options"] = json.loads(q["options"])
            except (json.JSONDecodeError, TypeError):
                q["options"] = None
        else:
            q["options"] = None

    # 学生回看自己的答卷时，题序与考试当时保持一致（教师/管理员仍按卷面顺序看）
    if role == 2:
        _ex = execute_query_one("SELECT * FROM exams WHERE id = ?", (exam_id,)) or {}
        questions = _ordered_for_student(questions, _ex, attempt["student_username"])

    # 为每题补充 AI 批改详情
    enriched_questions = []
    for q in questions:
        qid = str(q["id"])
        ans = answers.get(qid, {})
        gd = grading_details.get(qid, {})
        enriched_questions.append({
            **q,
            "student_answer": ans.get("student_answer", ""),
            "student_score": ans.get("score", 0),
            "max_score": ans.get("max_score", q.get("question_score", 0)),
            "is_correct": ans.get("is_correct", False),
            # S-GRADING(P2): 题态与判分来源 —— 前端据此显示「AI 批改中」而不是误显示 0 分
            "grading": ans.get("grading", ""),
            "graded_by": ans.get("graded_by", ""),
            "needs_review": bool(ans.get("needs_review")),
            # AI 简答评语
            "comment": ans.get("comment", ""),
            "feedback": ans.get("feedback", ""),
            # AI 主观题多维评分
            "dimensions": gd.get("dimensions", ans.get("dimensions", {})),
            "overall_comment": gd.get("overall_comment", ans.get("overall_comment", "")),
            "improvement_suggestions": gd.get("improvement_suggestions", ans.get("improvement_suggestions", [])),
            "key_points_hit": ans.get("key_points_hit", []),
            "key_points_missed": ans.get("key_points_missed", []),
            # 教师复核
            "teacher_comment": ans.get("teacher_comment", ""),
            "teacher_adjusted": ans.get("teacher_adjusted", False),
        })

    return {
        "attempt": {
            "id": attempt["id"],
            "score": attempt["score"],
            "total_score": attempt["total_score"],
            "submitted_at": attempt["submitted_at"],
            "teacher_score": attempt.get("teacher_score", -1),
            "teacher_comment": attempt.get("teacher_comment", ""),
            "teacher_reviewed": attempt.get("teacher_reviewed", 0),
            # S-GRADING(P2): 还有几道主观题在后台批改(前端据此轮询刷新)
            "pending_ai": len(pending_keys(answers)),
            "answers": answers,
        },
        "questions": enriched_questions,
    }


@router.get("/attempt/{attempt_id}/grading-status", summary="批改进度轮询（不含题目与参考答案）")
def get_attempt_grading_status(attempt_id: int, request: Request):
    """S-GRADING(P2): 前端在主观题后台批改期间轮询这个轻量接口拿最终分数。

    刻意不下发题面/参考答案：考试可能设置「不立即公布结果」，
    轮询接口不能变成绕过该设置的口子。逐题明细只在允许公布时给。
    """
    user = get_current_user(request)
    username = user["username"]
    role = user.get("role", 2)

    attempt = execute_query_one("SELECT * FROM exam_attempts WHERE id = ?", (attempt_id,))
    if not attempt:
        raise HTTPException(status_code=404, detail="答题记录不存在")
    exam = execute_query_one("SELECT * FROM exams WHERE id = ?", (attempt["exam_id"],))
    if not exam:
        raise HTTPException(status_code=404, detail="考试不存在")
    if role == 2:
        if attempt["student_username"] != username:
            raise HTTPException(status_code=403, detail="无权查看他人的答题进度")
    elif not _can_manage_exam(username, exam):
        raise HTTPException(status_code=403, detail="无权查看该考试的答题进度")

    graded = _exam_json_dict(attempt.get("answers"))
    pend = pending_keys(graded)
    out = {
        "attempt_id": attempt_id,
        "score": attempt.get("score") or 0,
        "total_score": attempt.get("total_score") or exam.get("total_score") or 0,
        "passed": bool((attempt.get("score") or 0) >= (exam.get("pass_score") or 0)),
        "pending_ai": len(pend),
        "pending_review": sum(1 for v in graded.values() if isinstance(v, dict) and v.get("needs_review")),
        "teacher_reviewed": attempt.get("teacher_reviewed") or 0,
        "graded_by": attempt.get("graded_by") or "",
        "show_details": bool(exam.get("show_result_immediately")),
        "items": {},
    }
    if out["show_details"]:
        # 只回判分结果, 不回 correct_answer / question_text
        for k, v in graded.items():
            if isinstance(v, dict):
                out["items"][k] = {kk: v.get(kk) for kk in (
                    "score", "max_score", "is_correct", "grading", "graded_by", "needs_review",
                    "comment", "feedback", "grading_type", "dimensions", "overall_comment",
                    "improvement_suggestions", "key_points_hit", "key_points_missed",
                    "teacher_adjusted",
                ) if v.get(kk) is not None}
    return out


# ── 成绩与统计 ──

# 注意：/student/results 必须定义在 /{exam_id}/results 之前，避免路由冲突

@router.get("/student/results")
async def get_my_results(request: Request):
    """获取当前学生的考试成绩列表"""
    user = get_current_user(request)
    username = user["username"]
    role = user.get("role", 2)

    if role != 2:
        # 教师和管理员可以看所有自己的考试结果
        pass

    if role == 2:
        rows = execute_query(
            """SELECT ea.*, e.title as exam_title, e.subject as exam_subject,
                      e.pass_score, e.creator_username
               FROM exam_attempts ea
               JOIN exams e ON e.id = ea.exam_id
               WHERE ea.student_username = ? AND ea.status = 'submitted'
               ORDER BY ea.submitted_at DESC""",
            (username,),
        )
    else:
        # 教师和管理员查看自己创建的考试的结果
        rows = execute_query(
            """SELECT ea.*, e.title as exam_title, e.subject as exam_subject,
                      e.pass_score, e.creator_username
               FROM exam_attempts ea
               JOIN exams e ON e.id = ea.exam_id
               WHERE (e.creator_username = ? OR ? = 'root') AND ea.status = 'submitted'
               ORDER BY ea.submitted_at DESC""",
            (username, username),
        )

    # 补充 creator_name（从 smartkb.db 查询）
    for r in rows:
        creator = r.get("creator_username", "")
        if creator:
            name_rows = user_query(
                "SELECT COALESCE(NULLIF(name, ''), username) FROM users WHERE username = ?",
                (creator,),
            )
            r["creator_name"] = name_rows[0][0] if name_rows and name_rows[0] else creator
        else:
            r["creator_name"] = ""

    return {"results": rows}


@router.get("/{exam_id}/results")
def get_exam_results(exam_id: int, request: Request):
    """获取考试成绩统计（教师/管理员）"""
    user = get_current_user(request)
    username = user["username"]
    role = user.get("role", 2)

    if role == 2:
        raise HTTPException(status_code=403, detail="无权查看考试成绩统计")

    exam = execute_query_one("SELECT * FROM exams WHERE id = ?", (exam_id,))
    if not exam:
        raise HTTPException(status_code=404, detail="考试不存在")

    if not _can_manage_exam(username, exam):
        raise HTTPException(status_code=403, detail="无权查看此考试的结果")

    # 获取所有提交记录（不包含 answers 明细，展开时再按学生加载）
    # E1: 筛选条件与导出/学情分析统一（原先只有本端点用 status='submitted'，另两处是 IN (…,'graded')）
    attempts = execute_query(
        """SELECT id, exam_id, student_username, student_name, score, total_score,
                  submitted_at, status, auto_graded, ai_pending, teacher_reviewed, answers
           FROM exam_attempts
           WHERE exam_id = ? AND status IN ('submitted', 'graded')
           ORDER BY score DESC""",
        (exam_id,),
    )
    # E1: 逐份答卷挂上「还在批改中 / 待人工」与百分制得分率；answers 明细不下发（体积）
    parsed: list[tuple[str, dict[str, Any], dict[str, Any]]] = []
    stat_attempts: list[dict[str, Any]] = []
    for a in attempts:
        _g = _exam_json_dict(a.get("answers"))
        a["pending_ai"] = len(exam_pending_keys(_g))
        a["pending_review"] = sum(1 for v in _g.values() if isinstance(v, dict) and v.get("needs_review"))
        # 单份答卷是否还有题没判完（决定这一行显示分数还是"批改中"）
        a["grading_pending"] = bool(a["pending_ai"] or a["pending_review"])
        a["percentage"] = exam_attempt_percentage(a.get("score"), a.get("total_score") or exam["total_score"])
        # 逐题统计要用题号→学生答案，先在这里取出来（下面 pop 掉 answers）
        ans_map = {}
        for k, v in _g.items():
            if isinstance(v, dict):
                ans_map[str(k)] = v.get("student_answer", "")
        parsed.append((a.get("student_username", ""), ans_map, _g))
        # 统计要用判分明细判断"这份还在批改吗"；下面会 pop 掉 answers（响应不下发明细）
        stat_attempts.append({"score": a.get("score"), "graded": _g})
        a.pop("answers", None)
    pending_ai_total = sum(a.get("pending_ai") or 0 for a in attempts)
    pending_review_total = sum(a.get("pending_review") or 0 for a in attempts)

    # E1: 统计数据走公共口径 —— 批改中的答卷不计入平均分/及格率/最高最低，并单独下发份数
    stats = exam_score_stats(stat_attempts, exam["total_score"], exam["pass_score"])
    stats["pending_ai_total"] = pending_ai_total
    stats["pending_review_total"] = pending_review_total
    # 兼容旧字段名（前端与其它调用方仍在读 total_students / max_score）
    stats["total_students"] = stats["submitted_count"]

    # E2: 每题正确率（与学情分析、Excel 导出共用同一份实现）
    questions = execute_query(
        """SELECT eq.score as question_score, qb.id as qid, qb.type, qb.question_text,
                  qb.options, qb.correct_answer, qb.knowledge_points, qb.difficulty
           FROM exam_questions eq
           JOIN question_bank qb ON eq.question_id = qb.id
           WHERE eq.exam_id = ?
           ORDER BY eq.sort_order""",
        (exam_id,),
    )
    for q in questions:
        raw = q.get("options")
        if isinstance(raw, str) and raw.strip():
            try:
                q["options"] = json.loads(raw)
            except (json.JSONDecodeError, TypeError):
                q["options"] = {}
    q_stats = exam_question_stats(questions, parsed)

    # E2: 缺考名单（按考试的目标范围算应交，未交的单独一组）
    absent: list[dict[str, Any]] = []
    expected_count = 0
    try:
        from backend.permission_service import get_students_by_scope
        expected = get_students_by_scope(
            exam.get("creator_username", ""),
            target_scope=exam.get("target_scope", "") or "teacher_classes",
            target_grade=exam.get("target_grade", "") or "",
            target_class=exam.get("target_class", "") or "",
            target_users=exam.get("target_users", "") or "",
        ) or []
        expected_count = len(expected)
        submitted = {a.get("student_username") for a in attempts}
        for s in expected:
            if s.get("username") not in submitted:
                absent.append({
                    "student_username": s.get("username", ""),
                    "student_name": s.get("name") or s.get("username", ""),
                    "grade": s.get("grade", ""),
                    "class_name": s.get("class_name") or s.get("class") or "",
                })
    except Exception as e:
        logger.warning(f"计算缺考名单失败(exam={exam_id}): {e}")

    # 补充学生年级/班级（users/classes 在主库，批量查询；班级优先 classes.display_name）
    try:
        sus = [a["student_username"] for a in attempts if a.get("student_username")]
        if sus:
            _ph = ",".join("?" * len(sus))
            urows = user_query(
                f"SELECT username, grade, class, class_id FROM users WHERE username IN ({_ph})",
                tuple(sus),
            )
            cids = sorted({r[3] for r in urows if r[3]})
            cdisp = {}
            if cids:
                _cph = ",".join("?" * len(cids))
                for cid, dname in user_query(f"SELECT id, display_name FROM classes WHERE id IN ({_cph})", tuple(cids)):
                    cdisp[cid] = dname
            umap = {r[0]: r for r in urows}
            for a in attempts:
                u = umap.get(a.get("student_username"))
                cls_v = ""
                if u:
                    cls_v = cdisp.get(u[3], "") if u[3] else ""
                    if not cls_v:
                        raw = str(u[2] or "").strip()
                        if raw:
                            cls_v = raw if ("班" in raw or not raw.isdigit()) else f"{raw}班"
                a["grade"] = str((u[1] if u else "") or "")
                a["class_name"] = cls_v.strip()
    except Exception:
        pass

    return {
        "exam": exam,
        "attempts": attempts,
        # E1: 统一口径（批改中的答卷不计入平均分/及格率/最高最低，另给已判份数）
        "statistics": stats,
        # E2: 每题正确率 + 缺考名单（应交人数按考试的目标范围算）
        "question_stats": q_stats,
        "absent": absent,
        "expected_count": expected_count,
    }


@router.get("/{exam_id}/attempt/{attempt_id}/detail", summary="获取学生答题详情（教师展开时按需加载）")
async def get_student_attempt_detail(exam_id: int, attempt_id: int, request: Request):
    """教师/管理员展开学生成绩时，按需加载该学生的答题详情"""
    user = get_current_user(request)
    role = user.get("role", 2)
    if role == 2:
        raise HTTPException(status_code=403, detail="无权查看")

    exam = execute_query_one("SELECT * FROM exams WHERE id = ?", (exam_id,))
    if not exam:
        raise HTTPException(status_code=404, detail="考试不存在")

    attempt = execute_query_one("SELECT * FROM exam_attempts WHERE id = ? AND exam_id = ?",
                                 (attempt_id, exam_id))
    if not attempt:
        raise HTTPException(status_code=404, detail="答题记录不存在")

    # 解析答案
    answers = attempt.get("answers")
    if isinstance(answers, str):
        try:
            answers = json.loads(answers)
        except (json.JSONDecodeError, TypeError):
            answers = {}

    # 获取题目信息（含选项和解析、配图）
    questions = execute_query(
        """SELECT q.id, q.type, q.question_text, q.options, q.correct_answer,
                  q.explanation, q.knowledge_points, eq.score as question_score,
                  q.svg_content, q.has_svg, q.media_files
           FROM exam_questions eq
           JOIN question_bank q ON q.id = eq.question_id
           WHERE eq.exam_id = ? AND q.status = 'active'
           ORDER BY eq.sort_order""",
        (exam_id,),
    )

    # 解析 options JSON
    for q in questions:
        if q.get("options"):
            try:
                q["options"] = json.loads(q["options"])
            except (json.JSONDecodeError, TypeError):
                q["options"] = None
        else:
            q["options"] = None

    return {
        "attempt": {
            "id": attempt["id"],
            "score": attempt["score"],
            "total_score": attempt["total_score"],
            "submitted_at": attempt["submitted_at"],
            "teacher_reviewed": attempt.get("teacher_reviewed", 0),
            # S-GRADING(P2): 该份答卷的批改进度
            "pending_ai": len(pending_keys(answers if isinstance(answers, dict) else {})),
            "pending_review": sum(1 for v in (answers or {}).values()
                                  if isinstance(v, dict) and v.get("needs_review")),
            "answers": answers,
        },
        "questions": questions,
    }


# ═══════════════════════════════════════════════════════════
# V3.1 新增：AI 知识点讲解 & AI 简答题评分
# ═══════════════════════════════════════════════════════════

@router.get("/{exam_id}/explain-wrong")
async def get_wrong_answer_explanation(exam_id: int, request: Request):
    """AI 讲解错题：根据学生的错误答案生成知识点讲解"""
    user = get_current_user(request)
    username = user["username"]

    exam = execute_query_one("SELECT * FROM exams WHERE id = ?", (exam_id,))
    if not exam:
        raise HTTPException(status_code=404, detail="考试不存在")

    # 获取该学生的答题记录
    attempt = execute_query_one(
        """SELECT * FROM exam_attempts
           WHERE exam_id = ? AND student_username = ? AND status = 'submitted'
           ORDER BY submitted_at DESC LIMIT 1""",
        (exam_id, username),
    )
    if not attempt:
        raise HTTPException(status_code=404, detail="未找到答题记录")

    answers_data = attempt.get("answers")
    if isinstance(answers_data, str):
        answers_data = json.loads(answers_data)

    if not answers_data:
        raise HTTPException(status_code=404, detail="无答题数据")

    # 获取所有题目
    questions = execute_query(
        """SELECT q.id, q.type, q.question_text, q.correct_answer,
                  q.knowledge_points, q.options, q.explanation,
                  q.svg_content, q.has_svg, q.media_files
           FROM exam_questions eq
           JOIN question_bank q ON q.id = eq.question_id
           WHERE eq.exam_id = ? AND q.status = 'active'""",
        (exam_id,),
    )

    from backend.ai_task_manager import task_manager

    async def _do_explain() -> dict[str, Any]:
        from backend.prompts.teaching import KNOWLEDGE_EXPLAIN_PROMPT
        from backend.api.chat_router import get_api_keys
        from backend.api.ai_service import call_ai_async
        import asyncio

        keys = get_api_keys(username)
        api_key = keys[0] if keys and keys[0] else ""
        if not api_key:
            return {
                "exam_title": exam["title"],
                "explanations": [{"error": "未配置 API Key"}],
                "total_wrong": 0,
            }

        async def _call_ai_for_question(q, ans):
            def _safe(s):
                return str(s).replace('{', '{{').replace('}', '}}')
            prompt = KNOWLEDGE_EXPLAIN_PROMPT.format(
                question_text=_safe(q["question_text"]),
                question_type=_safe(q["type"]),
                correct_answer=_safe(q["correct_answer"]),
                student_answer=_safe(ans.get("student_answer", "")),
                knowledge_points=_safe(q.get("knowledge_points", "")),
            )
            prompt = apply_skills(prompt, "exam")
            ai_response = await call_ai_async(prompt, api_key)
            return {
                "question_id": q["id"],
                "question_text": q["question_text"],
                "question_type": q["type"],
                "knowledge_points": q.get("knowledge_points", ""),
                "explanation": ai_response,
                "student_answer": ans.get("student_answer", ""),
                "correct_answer": q["correct_answer"],
            }

        wrong_questions = []
        for q in questions:
            qid = str(q["id"])
            if qid not in answers_data:
                continue
            ans = answers_data[qid]
            if not ans.get("is_correct", False):
                wrong_questions.append((q, ans))

        explanations = []
        if wrong_questions:
            sem = asyncio.Semaphore(5)
            async def _limited(q, ans):
                async with sem:
                    return await _call_ai_for_question(q, ans)
            tasks = [_limited(q, ans) for q, ans in wrong_questions]
            results = await asyncio.gather(*tasks, return_exceptions=True)
            for r in results:
                if isinstance(r, Exception):
                    logger.error(f"AI 讲解生成失败: {r}")
                    explanations.append({"error": f"AI 讲解生成失败: {str(r)}"})
                else:
                    explanations.append(r)

        # 落库缓存：导出 Word 只读这一份，不再二次调用模型（与教师端讲评同一套做法）
        try:
            md, rows = _explain_markdown(exam["title"], explanations)
            save_report("exam_wrong_explain", f"ewc:{exam_id}:{username}", md, username,
                        {"exam_id": exam_id, "exam_title": exam["title"],
                         "rows": rows, "total_wrong": len(explanations)})
        except Exception as e:  # noqa: BLE001 - 缓存失败不影响讲解本身
            logger.warning("[exam] 错题讲解入缓存失败 exam=%s user=%s: %s", exam_id, username, e)
        return {
            "exam_title": exam["title"],
            "explanations": explanations,
            "total_wrong": len(explanations),
        }

    task_id = await task_manager.create_task(description="AI 错题讲解", coro_factory=_do_explain,
                                          dedupe_key=f"explain-wrong:{exam_id}", max_concurrent=4)
    return {"task_id": task_id, "message": "AI 讲解已提交，请稍后查询结果"}


def _explain_markdown(exam_title: str, explanations: list[dict[str, Any]]) -> tuple[str, list[list[Any]]]:
    """学生本人错题讲解 → Markdown 正文 + 附表行（Word 导出用）"""
    parts = [f"# {exam_title} 错题讲解", ""]
    rows: list[list[Any]] = []
    for i, e in enumerate(explanations):
        if e.get("error"):
            parts.append(f"- 第{i + 1}题：{e['error']}")
            continue
        parts.append(f"## 第{i + 1}题（{question_type_label(e.get('question_type'))}）")
        parts.append(f"**题目**：{str(e.get('question_text') or '')[:200]}")
        parts.append(f"**我的答案**：{str(e.get('student_answer') or '（空白）')[:80]}"
                     f"　**正确答案**：{str(e.get('correct_answer') or '')[:80]}")
        if e.get("knowledge_points"):
            parts.append(f"**知识点**：{e['knowledge_points']}")
        parts.append("")
        parts.append(str(e.get("explanation") or ""))
        parts.append("")
        rows.append([i + 1, question_type_label(e.get("question_type")),
                     str(e.get("student_answer") or "（空白）")[:40],
                     str(e.get("correct_answer") or "")[:40]])
    return "\n".join(parts), rows


@router.get("/{exam_id}/explain-wrong/export", summary="导出我的错题讲解为 Word 文档")
async def export_wrong_explain(exam_id: int, request: Request):
    """只读本人已生成的讲解缓存；不看他人数据，也不重复调用模型"""
    user = get_current_user(request)
    username = user.get("username", "")
    from backend.ai_report_cache import docx_response, get_latest_report
    report = get_latest_report("exam_wrong_explain", f"ewc:{exam_id}:{username}")
    if not report or not (report.get("content") or "").strip():
        raise HTTPException(status_code=409, detail="请先点「AI 解析」生成本次错题讲解，再导出")

    meta = report.get("meta") or {}
    exam_title = meta.get("exam_title") or f"考试 #{exam_id}"
    rows = meta.get("rows") or []
    # 旧缓存可能仍存原始题型 key：导出时统一转标签，历史文档不再漏 single/true_false
    rows = [[r[0], question_type_label(r[1]), *r[2:]] if isinstance(r, (list, tuple)) and len(r) >= 2 else r for r in rows]
    tables = [{"heading": "附录：错题一览",
               "columns": ["题号", "题型", "我的答案", "正确答案"], "rows": rows}] if rows else []
    return docx_response(
        f"错题讲解 - {exam_title}",
        f"本人错题讲解  生成时间：{report.get('created_at', '')}",
        report.get("content") or "",
        f"错题讲解_{exam_title}.docx",
        tables)


# ═══════════════════════════════════════════════════════════
# 全班错因讲评（教师端）：按每题错误率挑高错题 → 一次 AI 调用出讲评 → 可导出 Word。
# 上面的 /explain-wrong 只查「点击者本人」的答卷（学生看自己的错题），
# 教师没有答卷，从成绩弹窗点它必然 404 —— 教师端改用这一组端点。
# ═══════════════════════════════════════════════════════════

WA_KIND = "exam_wrong_analysis"       # ai_reports 缓存类型：导出只读缓存，不再二次调用模型
WA_MAX_QUESTIONS_DEFAULT = 8          # 一次讲评最多挑几道题（系统配置 EXAM_WA_MAX_QUESTIONS）
WA_RATE_CEILING_DEFAULT = 90          # 正确率低于此百分比的题才进讲评（EXAM_WA_RATE_CEILING）


def _wa_limits() -> tuple[int, float]:
    """题数上限与正确率阈值走系统配置：改完即生效，不用重启，也不用再改代码。"""
    try:
        cap = int(get_config_value("EXAM_WA_MAX_QUESTIONS", WA_MAX_QUESTIONS_DEFAULT) or WA_MAX_QUESTIONS_DEFAULT)
    except (TypeError, ValueError):
        cap = WA_MAX_QUESTIONS_DEFAULT
    try:
        ceil_ = float(get_config_value("EXAM_WA_RATE_CEILING", WA_RATE_CEILING_DEFAULT) or WA_RATE_CEILING_DEFAULT)
    except (TypeError, ValueError):
        ceil_ = WA_RATE_CEILING_DEFAULT
    return max(1, min(30, cap)), max(10.0, min(100.0, ceil_))


def _wa_scope_key(exam_id: int, class_scope: str = "") -> str:
    text = (class_scope or "").strip()
    if not text:
        return f"ewa:{exam_id}"
    import hashlib
    return f"ewa:{exam_id}:{hashlib.sha1(text.encode('utf-8')).hexdigest()[:10]}"


def _wrong_analysis_focus(exam_id: int, class_scope: str = "") -> tuple[dict[str, Any], list[dict[str, Any]], dict[str, Any]]:
    """挑出该讲评的题目，并给每题带上「典型错答 + 人数」——生成与导出共用同一份口径。"""
    exam = execute_query_one("SELECT * FROM exams WHERE id = ?", (exam_id,))
    if not exam:
        raise HTTPException(status_code=404, detail="考试不存在")
    attempts = execute_query(
        "SELECT * FROM exam_attempts WHERE exam_id = ? AND status IN ('submitted', 'graded')",
        (exam_id,))
    scope = (class_scope or "").strip()
    if scope:
        # 评讲按班进行时，总体分析也必须只看该班；否则多班考试会拿全年级错因误导班级讲评。
        from backend.review_source import _same_scope, _student_map
        stu_map = _student_map([str(a.get("student_username") or "") for a in attempts])
        attempts = [
            a for a in attempts
            if _same_scope((stu_map.get(str(a.get("student_username") or "")) or {}).get("grade"),
                           (stu_map.get(str(a.get("student_username") or "")) or {}).get("class_name"), scope)
        ]
    questions = execute_query(
        """SELECT qb.id as qid, qb.type, qb.question_text, qb.correct_answer, qb.difficulty,
                  qb.knowledge_points, qb.options, eq.score as question_score
           FROM exam_questions eq
           JOIN question_bank qb ON eq.question_id = qb.id
           WHERE eq.exam_id = ? ORDER BY eq.sort_order""",
        (exam_id,))

    parsed = []
    for a in attempts:
        graded = exam_graded(a.get("answers"))
        ans_map = {str(k): (v.get("student_answer", "") if isinstance(v, dict) else str(v or ""))
                   for k, v in (graded or {}).items()}
        parsed.append((a.get("student_username", ""), ans_map, graded))

    cap, ceiling = _wa_limits()
    graded_n = sum(1 for _u, _a, g in parsed if g)
    if graded_n == 0:
        raise HTTPException(status_code=400, detail="还没有已判分的答卷，无法生成错因讲评")

    focus: list[dict[str, Any]] = []
    for q in exam_question_stats(questions, parsed):
        if q["total_count"] <= 0 or q["correct_rate"] >= ceiling:
            continue
        qid = str(q["qid"])
        wrong_map: dict[str, int] = {}
        for _u, ans_map, graded in parsed:
            entry = (graded or {}).get(qid)
            if entry is None or exam_is_pending(entry):
                continue
            stu_ans = str(ans_map.get(qid, "") or "")
            if exam_is_correct(entry, stu_ans, str(q["correct_answer"] or ""), q["type"], q["options"]):
                continue
            key = stu_ans.strip()[:60] or "（空白未答）"
            wrong_map[key] = wrong_map.get(key, 0) + 1
        top_wrong = sorted(wrong_map.items(), key=lambda kv: -kv[1])[:3]
        focus.append({**q, "wrong_answers": [{"answer": k, "count": v} for k, v in top_wrong]})

    focus.sort(key=lambda x: x["correct_rate"])
    return dict(exam), focus[:cap], {"graded_count": graded_n, "submitted_count": len(parsed),
                                     "ceiling": ceiling}


@router.get("/{exam_id}/wrong-analysis", summary="全班错因讲评（教师/管理员）")
async def get_wrong_analysis(exam_id: int, request: Request, class_scope: str = ""):
    """按每题错误率挑高错题，AI 产出「典型错答 → 错因 → 讲法 → 跟进练习」的讲评稿"""
    user = get_current_user(request)
    if int(user.get("role", 2)) == 2:
        raise HTTPException(status_code=403, detail="仅教师和管理员可使用")
    class_scope = (class_scope or "").strip()
    exam, focus, meta = _wrong_analysis_focus(exam_id, class_scope)
    from backend.api.export_router import _assert_can_view_exam
    _assert_can_view_exam(user, exam)

    if not focus:
        return {"report": "本场考试各题正确率都在 %g%% 以上，暂无需要集体讲评的错题。" % meta["ceiling"],
                "question_count": 0}

    lines = []
    for q in focus:
        wrong = "；".join(f"「{w['answer']}」{w['count']} 人" for w in q["wrong_answers"]) or "（未取到错答明细）"
        lines.append(
            f"- 第{int(q['index']) + 1}题（{q['type']}，正确率 {q['correct_rate']}%，"
            f"答错 {q['total_count'] - q['correct_count']}/{q['total_count']} 人）"
            f"正确答案：{q['correct_answer']}｜典型错答：{wrong}"
            + (f"｜知识点：{q['knowledge_points']}" if q.get("knowledge_points") else "")
            + f"\n  题干摘要：{str(q['question_text'] or '')[:160]}"
        )

    role_hint = build_ai_role(subject=exam.get("subject", ""), grade=exam.get("grade", ""))
    prompt = f"""{role_hint}下面是这场考试里**全班错误率最高**的题目与真实错答分布，请写一份可直接拿去备课讲评的「错因讲评」。

考试：{exam['title']}（{exam.get('subject', '')}），已判分 {meta['graded_count']} 份。

{chr(10).join(lines)}

要求（Markdown，逐题输出，最后一节给共性建议）：
### 第N题 <一句话题目要点>
- **典型错答**：<最常见的错答，以及它反映的理解偏差>
- **错因判断**：<概念不清 / 审题偏差 / 方法错误 / 表达不全，落到这道题具体说明>
- **讲法建议**：<课堂上三步以内怎么讲，可换一个更贴切的例子>
- **跟进练习**：<一道同类变式题的题干要点，不要长篇>

结尾加一节 **共性薄弱点与下一步**（不超过 150 字）。不要整段复述题干原文。"""

    from backend.api.analytics_router import _call_ai_task
    scope_key = _wa_scope_key(exam_id, class_scope)
    task_id = await _call_ai_task(
        "全班错因讲评", prompt,
        dedupe_key=scope_key, max_concurrent=4,
        cache_kind=WA_KIND, cache_scope=scope_key,
        created_by=user.get("username", ""),
        cache_meta={"exam_id": exam_id, "class_scope": class_scope,
                    "qids": [int(q["qid"]) if str(q["qid"]).isdigit() else q["qid"] for q in focus]})
    return {"task_id": task_id, "question_count": len(focus)}


@router.get("/{exam_id}/wrong-analysis/export", summary="导出全班错因讲评为 Word 文档")
async def export_wrong_analysis(exam_id: int, request: Request, class_scope: str = ""):
    """只读已生成的讲评缓存，不再重复调用模型（与考试分析报告导出同一套做法）"""
    user = get_current_user(request)
    class_scope = (class_scope or "").strip()
    if int(user.get("role", 2)) == 2:
        raise HTTPException(status_code=403, detail="仅教师和管理员可导出")
    exam = execute_query_one("SELECT * FROM exams WHERE id = ?", (exam_id,))
    if not exam:
        raise HTTPException(status_code=404, detail="考试不存在")
    from backend.api.export_router import _assert_can_view_exam
    _assert_can_view_exam(user, dict(exam))

    from backend.ai_report_cache import docx_response, get_latest_report
    report = get_latest_report(WA_KIND, _wa_scope_key(exam_id, class_scope))
    if not report or not (report.get("content") or "").strip():
        raise HTTPException(status_code=409, detail="请先在页面生成「全班错因讲评」，再导出")

    # 附页数据表：讲评覆盖题目的正确率与典型错答，正文之外给一份可核对的底稿
    tables: list[dict[str, Any]] = []
    try:
        _, focus, _meta = _wrong_analysis_focus(exam_id, class_scope)
        if focus:
            tables = [{
                "heading": "附录：错因数据表",
                "columns": ["题号", "题型", "正确率%", "答错/已判", "正确答案", "典型错答"],
                "rows": [[int(q["index"]) + 1, question_type_label(q["type"]), q["correct_rate"],
                          f"{q['total_count'] - q['correct_count']}/{q['total_count']}",
                          str(q["correct_answer"])[:30],
                          "；".join(f"{w['answer']}×{w['count']}" for w in q["wrong_answers"])[:70]]
                         for q in focus],
            }]
    except Exception as e:  # noqa: BLE001 - 附表失败不影响导出正文
        logger.warning("[exam] 错因讲评附表生成失败 exam=%s: %s", exam_id, e)

    return docx_response(
        f"错因讲评 - {exam['title']}",
        f"学科：{exam.get('subject', '')}  生成时间：{report.get('created_at', '')}",
        report.get("content") or "",
        f"错因讲评_{exam['title']}.docx",
        tables)


# ═══════════════════════════════════════════════════════════
# V3.3 新增：AI 智能组卷优化
# ═══════════════════════════════════════════════════════════

class AIComposeRequest(BaseModel):
    """AI 智能组卷请求（与「自动选题」同一套筛选条件，只是最后一步多让模型挑一遍）"""
    target_count: int = Field(default=10, ge=1, le=100)
    knowledge_focus: str = ""
    # 优先用列表：知识点名称本身可能含顿号/逗号，按分隔符拆会把名称切碎
    knowledge_points: list[str] | None = None
    question_types: list[str] | None = None
    difficulty: str | None = None
    # 合并卡带入的学科；留空=跟随考试学科（与规则选题口径对齐，旧实现只能用考试学科）
    subject: str = ""
    # AI 创建考试带入的年级；留空=沿用考试记录里的 target_grade
    grade: str = ""
    # 题库凑不够配额时是否让 AI 补差（默认关，同 AutoSelectRequest.fill_by_ai）
    fill_by_ai: bool = False
    # AI 创建考试生成的精确题型配额；传了它就不再按 target_count 平均分题型
    type_configs: list[TypeConfigItem] | None = None
    # AI 创建考试的难度配比；不传则回落到 difficulty 单档偏好
    difficulty_easy_ratio: int | None = None
    difficulty_medium_ratio: int | None = None
    difficulty_hard_ratio: int | None = None
    # 旧字段 difficulty_distribution: str = "easy:medium:hard = 2:5:3" 声明了却从没被读过
    # （死参数）。现在由 difficulty 单档偏好 + 引擎默认 20:50:30 取代。


@router.post("/{exam_id}/ai-compose", summary="AI 智能组卷（后台任务）")
async def ai_compose_exam(exam_id: int, req: AIComposeRequest, request: Request):
    """提交后台任务并返回 task_id，前端用 pollAiTaskWithProgress 看进度。

    为什么改异步：这一步要过一遍大模型，旧实现同步 await，前端只能把超时拉到 300 秒
    挂着长连接干等，而站内其它 AI 功能（错题讲解、生图、补配图）早就统一走
    ai_task_manager + 进度轮询了。dedupe_key 挡住连点与刷新重试，不重复烧 token；
    reuse_completed=False 保证"再生成一次"是真的再跑一遍，而不是拿上一轮的回执。
    """
    user = get_current_user(request)
    username = user["username"]
    role = user.get("role", 2)

    if role == 2:
        raise HTTPException(status_code=403, detail="仅教师和管理员可操作")

    exam = execute_query_one("SELECT * FROM exams WHERE id = ?", (exam_id,))
    if not exam:
        raise HTTPException(status_code=404, detail="考试不存在")

    if not _can_manage_exam(username, exam):
        raise HTTPException(status_code=403, detail="无权操作此考试")

    # 提交前判得出来的问题一律当场报，别让老师等一个注定失败的任务
    impact = _require_paper_editable(exam, "进行 AI 组卷")
    if float(exam["total_score"] or 0) <= 0:
        raise HTTPException(status_code=400, detail="请先在「编辑考试」里把目标总分设为大于 0 的数")
    from backend.api.chat_router import get_api_keys
    try:
        _keys = get_api_keys(username)
    except Exception:
        _keys = []
    if not (_keys and _keys[0]):
        raise HTTPException(status_code=400, detail="未配置 API Key，无法使用 AI 生成；可改用「自动选题」")

    from backend.ai_task_manager import task_manager

    async def _do_compose() -> dict[str, Any]:
        return await _run_ai_compose(exam_id, req, exam, username, impact)

    task_id = await task_manager.create_task(
        description=f"AI 组卷：{exam['title']}", coro_factory=_do_compose,
        owner_username=username, dedupe_key=f"ai-compose:{exam_id}",
        max_concurrent=4, reuse_completed=False,
    )
    return {"task_id": task_id, "accepted": True,
            "message": "AI 组卷已开始，正在从题库选题…", **impact}


def _compose_difficulty_ratios(req: AIComposeRequest) -> tuple[int, int, int]:
    """AI 组卷的难度配比：模板给了三档就用模板，否则回落到 difficulty 单档偏好。"""
    if all(x is not None for x in (req.difficulty_easy_ratio,
                                   req.difficulty_medium_ratio,
                                   req.difficulty_hard_ratio)):
        easy = max(0, min(100, int(req.difficulty_easy_ratio or 0)))
        medium = max(0, min(100, int(req.difficulty_medium_ratio or 0)))
        hard = max(0, min(100, int(req.difficulty_hard_ratio or 0)))
        total = easy + medium + hard
        if total > 0:
            if total != 100:
                easy = round(easy * 100 / total)
                medium = round(medium * 100 / total)
                hard = 100 - easy - medium
            return easy, medium, hard
    return difficulty_split(req.difficulty or "")


def _compose_insert_scores(selected_questions: list[dict[str, Any]],
                           type_configs: list[TypeConfigItem],
                           provided_configs: bool) -> list[tuple[int, float]]:
    """入卷分值：模板路径按题型权重插入；旧路径仍插 0 分占位。

    旧路径（管理题目里的「AI 智能组卷」）没有模板分值，过去一直插 0.0，
    再由 rebalance_paper 按题型默认权重配平。AI 创建考试带了 type_configs，
    才按模板里的每题分值当权重；不能把旧路径也改成 0 以外的值，否则
    「单选/多选/判断/简答」的默认贵贱关系会被平均化。
    """
    if not provided_configs:
        return [(int(q["id"]), 0.0) for q in selected_questions]
    type_score_map = {tc.type: float(tc.score_per_question or 5.0) for tc in type_configs}
    return [(int(q["id"]), type_score_map.get(str(q.get("type") or ""), 5.0))
            for q in selected_questions]


async def _run_ai_compose(exam_id: int, req: AIComposeRequest, exam: dict[str, Any],
                          username: str, impact: dict[str, Any]) -> dict[str, Any]:
    """真正干活的部分：让模型在候选池里挑题，但结果不原样入库（配额校验 + 缺额补齐）。

    与「自动选题」共用 backend/paper_compose 引擎，区别只在最后一步由谁选题。
    旧实现自带一套候选池 SQL：subject 精确等值（库里 信息技术 154 / 信息科技 96 题，
    互相看不见）、ORDER BY difficulty LIMIT 50 —— 老师填的"知识点重点"对候选池零影响，
    模型只能在"最容易的 50 道题"里挑，想挑相关题也没素材。
    """
    provided_configs: list[TypeConfigItem] = []
    _seen_types: set[str] = set()
    for tc in (req.type_configs or []):
        if tc.count > 0 and exam_scoring.is_gradable(tc.type) and tc.type not in _seen_types:
            _seen_types.add(tc.type)
            provided_configs.append(tc)
    if provided_configs:
        asked_types = tuple(tc.type for tc in provided_configs)
    else:
        asked_types = tuple(req.question_types) if req.question_types else exam_scoring.GRADABLE_TYPES
    skipped_types = exam_scoring.ungradable_types(asked_types)
    q_types = tuple(x for x in asked_types if exam_scoring.is_gradable(x)) or exam_scoring.GRADABLE_TYPES
    if provided_configs:
        wanted_total = sum(int(tc.count) for tc in provided_configs)
        if wanted_total > 100:
            raise HTTPException(status_code=400, detail="单次 AI 组卷题量不能超过 100 道")
        want = max(1, wanted_total)
    else:
        want = max(1, min(int(req.target_count or 10), 100))
    if req.knowledge_points:
        focus = list(dict.fromkeys(str(x).strip() for x in req.knowledge_points if str(x).strip()))
    else:
        focus = [x for x in re.split(r"[,，、;；/|\s]+", req.knowledge_focus or "") if x]
    easy_r, medium_r, hard_r = _compose_difficulty_ratios(req)

    # 任务真正开跑时再确认一次 Key：没配就明确失败，而不是悄悄退化成规则选题 ——
    # 按钮写的是「AI 生成」，静默降级会让老师以为这套卷是模型挑的
    from backend.api.chat_router import get_api_keys
    try:
        _keys = get_api_keys(username)
    except Exception:
        _keys = []
    if not (_keys and _keys[0]):
        raise HTTPException(status_code=400, detail="未配置 API Key，无法使用 AI 生成；可改用「自动选题」")

    pool, audit = get_question_pool(
        subject=str(req.subject or exam.get("subject") or ""),
        exclude_ids={r["question_id"] for r in execute_query(
            "SELECT question_id FROM exam_questions WHERE exam_id = ?", (exam_id,)) or []},
        knowledge_points=focus or None,
        types=q_types, seed="exam_ai:%s" % exam_id, with_audit=True,
    )
    if not pool and not req.fill_by_ai:
        raise HTTPException(
            status_code=400,
            detail="题库里没有该学科的可用题目，请先在题库补题或调整考试学科"
                   "（题目标签与考试学科写法不一致时，题会互相看不见）；"
                   "或勾选「题库不足时用 AI 补差」由 AI 按主题出题")

    if provided_configs:
        type_configs = provided_configs
    else:
        type_configs = split_count_by_types(want, q_types, _avg_score(exam["total_score"], want),
                                            pool=pool if pool else None)
    exam_info = {**exam, "target_grade": req.grade} if req.grade else exam
    selected_questions, reason = await select_questions_by_ai(
        pool=pool, type_configs=type_configs,
        easy_ratio=easy_r, medium_ratio=medium_r, hard_ratio=hard_r,
        knowledge_points=focus, exam_info=exam_info, username=username,
    )
    # ── 可选：AI 选题也只是"在候选池里挑"，池子不够时按缺口让 AI 出新题（默认关）──
    filled_by_ai = 0
    ai_notes: list[str] = []
    if req.fill_by_ai:
        gap_types = gap_by_type(type_configs, selected_questions)
        if gap_types:
            more, ai_notes = await ai_fill_gap(
                gap_types,
                subject=str(req.subject or exam.get("subject") or ""),
                difficulty=str(req.difficulty or "medium"),
                knowledge_points=list(focus or []),
                username=username,
            )
            selected_questions.extend(more)
            filled_by_ai = len(more)
            if more:
                reason = (reason + "；" if reason else "") + \
                    f"题库缺 {sum(gap_types.values())} 道，AI 补入 {len(more)} 道"
    if not selected_questions:
        raise HTTPException(status_code=400, detail=reason or "AI 未能选出合适的题目，请调整条件后重试")

    # AI 组卷是后台任务：模型调用期间老师可能已发布/结束考试，真正入卷前再验状态
    _assert_exam_still_draft(exam_id, "进行 AI 组卷")
    # 模板路径按模板分值当权重；旧路径仍插 0 分占位，保持原有题型权重配平口径
    inserted = exam_scoring.insert_paper_questions(
        exam_id, _compose_insert_scores(selected_questions, type_configs, bool(provided_configs)))
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    execute_update("UPDATE exams SET updated_at = ? WHERE id = ?", (now, exam_id))
    # 与其它选题入口同一口径：按模板分值权重插入后配平回目标总分，不改 exams.total_score
    gap = exam_scoring.rebalance_paper(exam_id, exam["total_score"])

    type_stats, diff_stats = stats_of(selected_questions)
    short = max(want - len(inserted), 0)
    parts = [f"AI 组卷完成，共添加 {len(inserted)} 道试题"]
    if filled_by_ai:
        parts.append(f"其中 {filled_by_ai} 道由 AI 按缺口新出并已入题库，下次组卷可直接复用")
    if short:
        parts.append(f"目标 {want} 道，实际凑到 {len(inserted)} 道（还缺 {short} 道）")
    if skipped_types:
        parts.append("已忽略不支持判分的题型：" + "、".join(skipped_types))
    if abs(gap) > 0.05:
        parts.append(_gap_text(gap))
    else:
        parts.append(f"全卷分值已按目标总分 {round(float(exam['total_score'] or 0), 1)} 分配平")

    logger.info(f"AI 组卷: 考试{exam_id} by {username}, 入卷={len(inserted)}题, "
                f"题型={type_stats} 难度={diff_stats}, 缺口={gap} | {reason}")

    return {
        "message": "，".join(parts),
        "added": len(inserted),
        "recommended": len(selected_questions),
        "reason": reason,
        "score_gap": gap,
        "target_total": exam["total_score"],
        "rebalanced": abs(gap) <= 0.05,
        "type_stats": type_stats,
        "difficulty_stats": diff_stats,
        "type_scores": exam_scoring.type_scores_of(exam_id, inserted),
        "notice": _pool_notice(audit),
        **impact,
    }


# ════════════════════════════════════════════════════════════
# S-GRADING(P2): 考试主观题「后台批量批改」适配（引擎见 backend/ai_grading.py）
#   提交时：客观题当场判，主观题写 grading='pending' + 整行 ai_pending=1
#   引擎：同题多份答案合并成 1 次 AI 调用；作文/主观题按多维评分逐条批（仍不占提交请求）
#   判完：写回分数 → 若整份判完则补做成绩通知/错题本/等级积分/学伴推送
# ════════════════════════════════════════════════════════════

_ESSAY_TYPES = ("essay", "subjective")


def _exam_json_dict(raw: Any) -> dict[str, Any]:
    try:
        data = json.loads(raw) if isinstance(raw, str) else (raw or {})
    except (json.JSONDecodeError, TypeError):
        data = {}
    return data if isinstance(data, dict) else {}


@router.post("/{exam_id}/grade-now", summary="教师：立即批改该考试待判的主观题")
async def grade_exam_now(exam_id: int, request: Request):
    """不等后台轮次，立刻把这份试卷待判的主观题批量批改掉

    走 ai_task_manager，前端用 pollAiTask 看进度；dedupe_key 保证连点/刷新不重复评。
    """
    user = get_current_user(request)
    username = user["username"]
    role = user.get("role", 2)
    if role == 2:
        raise HTTPException(status_code=403, detail="仅教师和管理员可发起批改")
    exam = execute_query_one("SELECT * FROM exams WHERE id = ?", (exam_id,))
    if not exam:
        raise HTTPException(status_code=404, detail="考试不存在")
    if not _can_manage_exam(username, exam):
        raise HTTPException(status_code=403, detail="无权批改此考试")

    pend = execute_query_one(
        "SELECT COUNT(*) c FROM exam_attempts WHERE exam_id=? AND ai_pending=1", (exam_id,)
    )
    cnt = int((pend or {}).get("c") or 0)
    if not cnt:
        return {"task_id": "", "message": "没有待批改的主观题", "pending_attempts": 0}

    from backend.ai_grading import drain_async
    from backend.ai_task_manager import task_manager

    task_id = await task_manager.create_task(
        description=f"学习考试 #{exam_id} 主观题批改",
        coro_factory=lambda: drain_async(only_source="exam", only_activity=str(exam_id)),
        owner_username=username,
        dedupe_key=f"exam-grade:{exam_id}",
        reuse_completed=False,   # 再点一次就得真再批一轮
    )
    return {"task_id": task_id, "message": "批改已开始", "pending_attempts": cnt}


def _exam_force_review(attempt_id: int, keys: list[str], reason: str) -> None:
    """判不了的题直接转教师批改（并清掉 pending，避免队列里空转）"""
    with get_connection() as conn:
        conn.isolation_level = None
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT answers, grading_details FROM exam_attempts WHERE id=?",
                           (attempt_id,)).fetchone()
        if not row:
            conn.execute("COMMIT")
            return
        graded = _exam_json_dict(row["answers"])
        details = _exam_json_dict(row["grading_details"])   # T1: 与 _exam_save_batch 同口径
        for k in keys:
            one = graded.get(str(k))
            if isinstance(one, dict):
                one["grading"] = "review"
                one["needs_review"] = True
                one["graded_by"] = "none"
                one["comment"] = ""
                one["feedback"] = reason
            # T1: 考试"待批改"统计(首页待办/考试中心筛选)只看 grading_details 列 ——
            # 这条旁路只写 answers 的话, 卷子会清掉 ai_pending 又进不了待办, 彻底隐身。
            details[str(k)] = {
                **(details.get(str(k)) or {}),
                "needs_review": True,
                "graded_by": "none",
                "note": reason[:200],
            }
        still = pending_keys(graded)
        conn.execute("UPDATE exam_attempts SET answers=?, grading_details=?, ai_pending=? WHERE id=?",
                     (json.dumps(graded, ensure_ascii=False),
                      json.dumps(details, ensure_ascii=False) if details else "",
                      1 if still else 0, attempt_id))
        conn.execute("COMMIT")


def _exam_fetch_jobs(limit: int) -> list[GradingJob]:
    """取待批改的考试主观题作业（题面/参考答案/满分供拼批量评分 prompt）"""
    rows = execute_query(
        """SELECT id, exam_id, student_username, answers FROM exam_attempts
           WHERE ai_pending=1 ORDER BY submitted_at LIMIT ?""",
        (limit,),
    )
    jobs: list[GradingJob] = []
    qcache: dict[int, dict[str, dict[str, Any]]] = {}
    subj_cache: dict[int, str] = {}
    for r in rows or []:
        aid, eid, stu = r["id"], r["exam_id"], r["student_username"]
        graded = _exam_json_dict(r["answers"])
        pend = pending_keys(graded)
        if not pend:
            execute_update("UPDATE exam_attempts SET ai_pending=0 WHERE id=?", (aid,))
            continue
        if eid not in qcache:
            qcache[eid] = {
                str(q["id"]): q for q in execute_query(
                    """SELECT q.id, q.type, q.question_text, q.correct_answer, q.options,
                              q.rubric, eq.score
                       FROM exam_questions eq
                       JOIN question_bank q ON q.id = eq.question_id
                       WHERE eq.exam_id=?""",
                    (eid,),
                )
            }
            erow = execute_query_one("SELECT subject FROM exams WHERE id=?", (eid,))
            subj_cache[eid] = str((erow or {}).get("subject") or "")
        for key in pend:
            q = qcache[eid].get(str(key))
            if not q:      # 题目已从试卷里删掉: 直接转人工, 别在队列里回炉
                _exam_force_review(aid, [key], "题目已从试卷中移除，无法自动批改。")
                continue
            one = graded.get(key) or {}
            jobs.append(GradingJob(
                source="exam", attempt_id=aid, entry_key=str(key), student_username=stu,
                activity_id=str(eid),
                question_text=str(q.get("question_text") or ""),
                ref_answer=str(q.get("correct_answer") or ""),
                # 满分以提交时写下的为准, 保证与 total_score 口径一致
                max_score=float(one.get("max_score") or q.get("score") or 10),
                answer_text=str(one.get("student_answer") or ""),
                mode="essay" if q.get("type") in _ESSAY_TYPES else "short",
                rubric=str(q.get("rubric") or ""),   # C4: 评分细则(可空)
                meta={"subject": subj_cache.get(eid, ""), "type": str(q.get("type") or "")},
            ))
        if len(jobs) >= limit:
            break
    return jobs


async def _exam_grade_single(job: GradingJob, api_key: str) -> dict[str, Any]:
    """单条批改复用考试自己的 prompt(简答带要点命中, 作文带多维评分)"""
    from backend.ai_grading import review_result
    q = {
        "id": job.entry_key,
        "type": str(job.meta.get("type") or "short"),
        "question_text": job.question_text,
        # C4: 有评分细则时并入批改依据, 单条路径同样按细则逐条给分
        "correct_answer": grading_reference(job),
        "score": job.max_score,
    }
    sem = asyncio.Semaphore(1)
    if job.mode == "essay":
        r = await _grade_essay_with_ai(q, job.answer_text, api_key, sem, str(job.meta.get("subject") or ""))
    else:
        r = await _grade_short_with_ai(q, job.answer_text, api_key, sem)
    if str(r.get("graded_by") or "") != "ai":
        # 没真走成 AI 就不采信关键词的 0 分/满分, 直接交回教师
        return review_result("AI 批改未成功，已转教师批改。")
    out = {
        "score": float(r.get("score") or 0),
        "is_correct": bool(r.get("is_correct")),
        "graded_by": "ai",
        "needs_review": False,
        "comment": str(r.get("comment") or "")[:600],
        "feedback": str(r.get("feedback") or "")[:600],
        "key_points_hit": r.get("key_points_hit") or [],
        "key_points_missed": r.get("key_points_missed") or [],
    }
    if job.mode == "essay":
        out.update({
            "dimensions": r.get("dimensions") or {},
            "overall_comment": str(r.get("overall_comment") or "")[:600],
            "improvement_suggestions": r.get("improvement_suggestions") or [],
            "grading_type": "essay",
        })
    return out


def _exam_save_batch(attempt_id: int, items: list[tuple[GradingJob, dict[str, Any]]]) -> int:
    """读-改-写一份考试答卷（BEGIN IMMEDIATE 与教师复核互斥；题态已变的条目不覆盖）

    返回本轮**真正写入**的题数: 0 表示这份答卷没被改动(题态已被别的轮次或教师改过),
    调用方据此决定要不要再收尾结算 —— 空写回不该再发一遍通知。
    """
    with get_connection() as conn:
        conn.isolation_level = None
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT answers, grading_details, score FROM exam_attempts WHERE id=?",
                           (attempt_id,)).fetchone()
        if not row:
            conn.execute("COMMIT")
            return 0
        graded = _exam_json_dict(row["answers"])
        details = _exam_json_dict(row["grading_details"])
        applied = 0
        for job, res in items:
            one = graded.get(str(job.entry_key))
            if not isinstance(one, dict) or one.get("grading") != "pending":
                continue            # 教师已定分/已被别的轮次写回 → 不覆盖
            applied += 1
            review = bool(res.get("needs_review"))
            one["grading"] = "review" if review else "graded"
            one["score"] = round(float(res.get("score") or 0), 1)
            one["max_score"] = job.max_score
            one["is_correct"] = False if review else bool(res.get("is_correct"))
            one["graded_by"] = str(res.get("graded_by") or "ai")
            if res.get("comment"):
                one["comment"] = str(res["comment"])[:600]
            note = str(res.get("feedback") or res.get("comment") or "")[:600]
            if note:
                one["feedback"] = note
            if review:
                one["needs_review"] = True
                # B4: needs_review 同步进 grading_details —— grading_state 的"待批改"份数
                # 只看这列, 只写在 answers 里的话首页待办/筛选会漏掉这些卷子
                # R3: 合并而非覆写 —— 作文题这条上挂着提交时种的多维占位
                # (dimensions/overall_comment/improvement_suggestions), 前端按那套形状渲染。
                details[str(job.entry_key)] = {
                    **(details.get(str(job.entry_key)) or {}),
                    "needs_review": True,
                    "graded_by": str(res.get("graded_by") or "none"),
                    "note": str(res.get("feedback") or "")[:200],
                }
            else:
                one.pop("needs_review", None)
                details.pop(str(job.entry_key), None)   # 清掉上一轮的转人工镜像
            for k in ("key_points_hit", "key_points_missed"):
                if res.get(k):
                    one[k] = res[k]
            if res.get("grade_meta"):
                one["grade_meta"] = res["grade_meta"]   # C1: 模型/prompt 版本/时间留痕
            if job.mode == "essay":
                one["grading_type"] = "essay"
                one["dimensions"] = res.get("dimensions") or {}
                one["overall_comment"] = str(res.get("overall_comment") or "")[:600]
                one["improvement_suggestions"] = res.get("improvement_suggestions") or []
                if not review:
                    # 多维评分明细同步进 grading_details(学生详情/教师复核都读这里)
                    details[str(job.entry_key)] = {
                        "dimensions": one["dimensions"],
                        "overall_comment": one["overall_comment"],
                        "improvement_suggestions": one["improvement_suggestions"],
                    }
        earned = round(sum(float(v.get("score") or 0) for v in graded.values() if isinstance(v, dict)), 1)
        still = pending_keys(graded)
        # 只有分数真的变了(如教师改判后重批)才放开结算标记; 空写回与同分重批不再重发通知
        score_changed = abs(earned - float(row["score"] or 0)) > 0.01
        conn.execute(
            """UPDATE exam_attempts SET answers=?, score=?, grading_details=?, ai_pending=?,
                      settled_at = CASE WHEN ? THEN '' ELSE settled_at END
               WHERE id=?""",
            (json.dumps(graded, ensure_ascii=False), earned,
             json.dumps(details, ensure_ascii=False) if details else "",
             1 if still else 0, 1 if score_changed else 0, attempt_id),
        )
        conn.execute("COMMIT")
        return applied


def _exam_finalize_if_done(attempt_id: int) -> None:
    """整份答卷判完 → 标明分数出自 AI, 并补做考试收尾(通知/错题本/等级积分/学伴推送)"""
    attempt = execute_query_one("SELECT * FROM exam_attempts WHERE id=?", (attempt_id,))
    if not attempt or attempt.get("ai_pending"):
        return
    if not str(attempt.get("graded_by") or "").strip():
        execute_update("UPDATE exam_attempts SET graded_by='ai', auto_graded=1 WHERE id=?", (attempt_id,))
        attempt["graded_by"] = "ai"
    _settle_exam_attempt(attempt)


register_source(SourceAdapter(
    source="exam",
    label="学习考试",
    fetch_jobs=_exam_fetch_jobs,
    save_batch=_exam_save_batch,
    finalize_if_done=_exam_finalize_if_done,
    grade_single=_exam_grade_single,
))
