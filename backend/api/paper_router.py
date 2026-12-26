"""
智能组卷 & Word 导出 API 路由
支持：智能组卷配置、AI 选题、Word 试卷导出、答案卷导出
"""
import asyncio
import json
import re
from datetime import datetime
from typing import Any

from fastapi import APIRouter, HTTPException, Request, Query
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

from backend.api.dependencies import get_current_user
from backend.ai_budget import budget
from backend.auth import is_admin
from backend.ai_task_manager import task_manager
from backend.logger import logger
from backend.question_db import (
    execute_query,
    execute_query_one,
    execute_update,
)
from backend import exam_scoring
# 组卷选题引擎（题型配额 + 难度配比 + 分层召回 + AI 择优）已抽成共享模块，
# 三个入口（智能组卷 / 管理题目-自动选题 / 管理题目-AI 生成）共用这一份实现。
from backend.question_select import family_members, split_tags, subject_family
from backend.paper_compose import (
    TYPE_LABELS,
    ai_fill_gap,
    gap_by_type,
    ComposeRequest,
    ComposeResponse,
    get_question_pool,
    select_questions_by_ai,
    select_questions_by_rules,
    split_count_by_types,
    TypeConfigItem,
    validate_compose_config,
)
from backend.subject_config import require_subject

router = APIRouter()


# ═══════════════════════════════════════════════════════════════
# 辅助函数
# ═══════════════════════════════════════════════════════════════

def _can_manage_exam(username: str, exam: dict[str, Any] | None = None) -> bool:
    """检查是否有管理考试的权限"""
    if is_admin(username):
        return True
    if exam and exam.get("creator_username") == username:
        return True
    return False


def exam_scoring_guard(exam: dict[str, Any], action: str) -> dict[str, Any]:
    """试卷可编辑守卫（与 exam_router._require_paper_editable 同一口径，单独导出给组卷用）。"""
    lock = exam_scoring.paper_edit_lock_detail(exam, action)
    if lock:
        raise HTTPException(status_code=409, detail=lock)
    live = exam_scoring.live_attempts(exam)
    if live:
        raise HTTPException(
            status_code=409,
            detail=f"该考试有 {len(live)} 份答卷正在作答中，{action}会影响他们的判分；"
                   f"请等学生交卷或先结束考试后再改",
        )
    return {"submitted_attempts": exam_scoring.submitted_count(int(exam["id"]))}

# API 端点
# ═══════════════════════════════════════════════════════════════

def _dominant_ratio(req) -> str:
    """三档难度配比里取占比最高的一档，作为 AI 补题的难度倾向。

    组卷配置给的是 easy/medium/hard 的比例，而补题要的是单个档位；比例相同按
    medium > easy > hard 的稳定顺序（默认配比 20:50:30 就是 medium）。
    """
    pairs = [("medium", req.difficulty_medium_ratio), ("easy", req.difficulty_easy_ratio),
             ("hard", req.difficulty_hard_ratio)]
    return max(pairs, key=lambda x: (int(x[1] or 0), x[0] == "medium"))[0]


@router.post("/{exam_id}/compose", summary="智能组卷")
async def compose_exam_paper(exam_id: int, req: ComposeRequest, request: Request):
    """智能组卷：根据题型/难度/知识点配置，从题库智能选题并添加到考试"""
    user = get_current_user(request)
    username = user["username"]
    role = user.get("role", 2)

    if role not in (0, 1):
        raise HTTPException(status_code=403, detail="权限不足：需要教师或管理员权限")

    # ── 校验考试 ──
    exam = execute_query_one("SELECT * FROM exams WHERE id = ?", (exam_id,))
    if not exam:
        raise HTTPException(status_code=404, detail="考试不存在")
    if not _can_manage_exam(username, exam):
        raise HTTPException(status_code=403, detail="无权操作此考试")

    # ── 有人在作答时不许动这张卷子（与「管理题目」六个端点同一道闸）──
    impact = exam_scoring_guard(exam, "智能组卷")

    # ── 校验配置 ──
    config_total, err_msg = validate_compose_config(req)
    if err_msg:
        raise HTTPException(status_code=400, detail=err_msg)

    # ── 确定目标总分 ──
    # 旧写法把"老师填的总分"和"配置算出的合计"当成两个数各用一半：响应回前者、
    # 写库用后者，试卷上印的又是第三个数（实测 响应 999 / 库里 60 / 卷面 60）。
    # 现在只有一个事实源：目标总分决定一切，每题分值按配置比例缩放到位。
    target_total = float(req.total_score or 0) or float(exam["total_score"] or 0) \
        or round(float(config_total), 1)
    if target_total <= 0:
        raise HTTPException(status_code=400, detail="目标总分必须大于 0，请先设定总分")

    # ── 获取候选题目 ──
    existing_qs = execute_query(
        "SELECT question_id FROM exam_questions WHERE exam_id = ?", (exam_id,)
    )
    existing_ids = {q["question_id"] for q in existing_qs}

    # 如果不替换已有题目，排除它们
    exclude_ids = set() if req.replace_existing else existing_ids

    pool = get_question_pool(
        subject=exam["subject"],
        exclude_ids=exclude_ids,
        knowledge_points=req.knowledge_points if req.knowledge_points else None,
    )

    if not pool and not req.fill_by_ai:
        raise HTTPException(
            status_code=400,
            detail="题库中没有符合条件的题目，请先导入试题或调整筛选条件；"
                   "或勾选「题库不足时用 AI 补差」由 AI 按知识点出题")

    # ── 选题 ──
    if req.use_ai and pool:
        selected_questions, reason = await select_questions_by_ai(
            pool=pool,
            type_configs=req.type_configs,
            easy_ratio=req.difficulty_easy_ratio,
            medium_ratio=req.difficulty_medium_ratio,
            hard_ratio=req.difficulty_hard_ratio,
            knowledge_points=req.knowledge_points,
            exam_info={**exam, "target_grade": req.target_grade},
            username=username,
        )
    else:
        selected_questions, reason = select_questions_by_rules(
            pool=pool,
            type_configs=req.type_configs,
            easy_ratio=req.difficulty_easy_ratio,
            medium_ratio=req.difficulty_medium_ratio,
            hard_ratio=req.difficulty_hard_ratio,
        )

    # ── 可选：题库凑不够配额时按题型缺口让 AI 补差（默认关，保持"只报缺口"的老行为）──
    filled_by_ai = 0
    ai_notes: list[str] = []
    if req.fill_by_ai:
        gap_types = gap_by_type(req.type_configs, selected_questions)
        if gap_types:
            more, ai_notes = await ai_fill_gap(
                gap_types,
                subject=str(exam.get("subject") or ""),
                difficulty=_dominant_ratio(req),
                knowledge_points=list(req.knowledge_points or []),
                username=username,
            )
            selected_questions.extend(more)
            filled_by_ai = len(more)
            if more:
                reason = (reason + "；" if reason else "") + \
                    f"题库缺 {sum(gap_types.values())} 道，AI 补入 {len(more)} 道"

    if not selected_questions:
        raise HTTPException(status_code=400, detail=reason or "未能选出合适的题目，请调整配置后重试")

    # 组卷可能 await AI 选题/补题；等待期间考试可能已发布或结束，写卷前复验状态
    latest_exam = execute_query_one("SELECT * FROM exams WHERE id = ?", (exam_id,))
    if not latest_exam:
        raise HTTPException(status_code=404, detail="考试不存在")
    lock = exam_scoring.paper_edit_lock_detail(latest_exam, "智能组卷")
    if lock:
        raise HTTPException(status_code=409, detail=f"{lock}；本次组卷结果未写入")

    # ── 如果替换已有题目，先删除旧的 ──
    if req.replace_existing and existing_ids:
        execute_update("DELETE FROM exam_questions WHERE exam_id = ?", (exam_id,))
        logger.info(f"智能组卷：已清除考试 {exam_id} 的 {len(existing_ids)} 道旧题目")

    # ── 添加题目到考试 ──
    # 配置里的"每题分值"当作**权重**先写进去（体现"多选比判断贵"的意图），
    # 再交给 rebalance_paper 按权重把整份卷子配平到目标总分：
    #   · 替换模式 → 新题按比例精确凑成目标总分；
    #   · 追加模式 → 存量题保持原有相对比例，新题按权重挤进同一量纲，
    #                目标总分不动（旧写法是"新题按配置分值直接叠上去"，
    #                实测把总分从 60 顶到 160，而及格线仍是 60）。
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    type_score_map = {tc.type: tc.score_per_question for tc in req.type_configs}
    inserted = exam_scoring.insert_paper_questions(
        exam_id,
        [(int(q["id"]), float(type_score_map.get(q["type"], 5.0) or 5.0))
         for q in selected_questions],
    )
    added = len(inserted)
    if not inserted:
        raise HTTPException(status_code=400, detail="所选试题都已在试卷中，请调整配置或改用替换模式")
    gap = exam_scoring.rebalance_paper(exam_id, target_total)

    # ── 更新考试信息 ──
    # 总分不再由"实算合计"反向覆盖：配平已经保证 Σ == target_total，
    # 总分只能由老师显式设定（编辑考试 / 本向导的"设定总分"）。
    _actual_total = exam_scoring.paper_total(exam_id)
    if abs(_actual_total - target_total) > 0.05:
        logger.warning(f"智能组卷配平后卷面 {_actual_total} 仍不等于目标 {target_total}，请检查")
    # 抬头信息随组卷配置一起落库：老师填一次，之后从页面顶部"快捷导出"也能拿到
    _sets = ["total_score = ?", "updated_at = ?"]
    _args: list[Any] = [round(target_total, 1), now]
    if (req.school_name or "").strip():
        _sets.append("school_name = ?")
        _args.append(req.school_name.strip())
    if (req.semester or "").strip():
        _sets.append("semester = ?")
        _args.append(req.semester.strip())
    _args.append(exam_id)
    execute_update(f"UPDATE exams SET {', '.join(_sets)} WHERE id = ?", tuple(_args))

    # ── 统计 ──
    type_stats: dict[str, int] = {}
    difficulty_stats: dict[str, int] = {"easy": 0, "medium": 0, "hard": 0}
    for q in selected_questions:
        q_type = q["type"]
        type_stats[q_type] = type_stats.get(q_type, 0) + 1
        q_diff = q["difficulty"]
        if q_diff in difficulty_stats:
            difficulty_stats[q_diff] += 1

    # 配平后各题型每题的真实分值（让界面显示"实际落到卷面上的数"，而不是配置值）
    type_scores = exam_scoring.type_scores_of(exam_id, inserted)

    warnings: list[str] = []
    if abs(gap) > 0.05:
        warnings.append(f"卷面合计 {round(_actual_total, 1)} 分与目标总分 {round(target_total, 1)} 分不一致")
    if req.replace_existing and existing_ids:
        warnings.append(f"已删除原有 {len(existing_ids)} 道题目")
    _pass = float(exam["pass_score"] or 0)
    if _pass > target_total:
        warnings.append(f"及格分 {_pass} 高于新的目标总分 {round(target_total, 1)}，没人能及格，"
                        f"请到「编辑考试」调整及格分")
    elif abs(float(exam["total_score"] or 0) - target_total) > 0.05 and _pass > 0:
        warnings.append(f"目标总分已变为 {round(target_total, 1)}，及格分 {_pass} 相当于 "
                        f"{round(_pass / target_total * 100)}%，请确认是否合适")

    parts = [f"智能组卷完成，共添加 {added} 道试题，卷面合计 {round(_actual_total, 1)} 分"]
    if filled_by_ai:
        parts.append(f"其中 {filled_by_ai} 道是题库不足时由 AI 补的题（已入题库，下次可直接复用）")
    if abs(float(exam["total_score"] or 0) - target_total) > 0.05:
        parts.append(f"目标总分 {exam['total_score']} → {round(target_total, 1)}")
    if abs(config_total - target_total) > 0.05:
        parts.append(f"配置的每题分值已按比例配平（配置合计 {round(config_total, 1)}）")
    if warnings:
        parts.append("；".join(warnings))

    logger.info(
        f"智能组卷完成: 考试{exam_id} by {username}, 选题{added}道, "
        f"目标总分={round(target_total, 1)}, 题型={type_stats}, 难度={difficulty_stats}"
    )

    return ComposeResponse(
        message="，".join(parts),
        added=added,
        total_questions=len(selected_questions),
        type_stats=type_stats,
        difficulty_stats=difficulty_stats,
        total_score=round(_actual_total, 1),
        reason=reason,
        submitted_attempts=int(impact.get("submitted_attempts") or 0),
        score_gap=gap,
        config_total=round(float(config_total), 1),
        target_total=round(target_total, 1),
        type_scores=type_scores,
        warnings=warnings,
        ai_filled=filled_by_ai,
        ai_fill_notes=ai_notes,
    )


def _load_paper_for_export(exam_id: int, user: dict[str, Any],
                           school_name: str = "", semester: str = ""):
    """导出用的统一取数：权限校验 + 题目加载 + JSON 解析 + 抬头回落。
    三个导出端点此前各自复制同一段 SQL 与同一段 options/media_files 解析，
    而且三份并不一致（答题卡漏了 correct_answer/explanation）—— 改一处忘两处
    是迟早的事。
    school_name / semester 的回落顺序：请求参数 → 考试上存的值 → 空。
    这样页面顶部的"快捷导出"（不传参数）也能拿到老师在组卷向导里填过的抬头。
    """
    role = user.get("role", 2)
    if role not in (0, 1):
        raise HTTPException(status_code=403, detail="权限不足：需要教师或管理员权限")
    exam = execute_query_one("SELECT * FROM exams WHERE id = ?", (exam_id,))
    if not exam:
        raise HTTPException(status_code=404, detail="考试不存在")
    if not _can_manage_exam(user.get("username", ""), exam):
        raise HTTPException(status_code=403, detail="无权操作此考试")
    questions = execute_query(
        """SELECT q.id, q.type, q.question_text, q.options, q.correct_answer,
                  q.explanation, q.difficulty, q.knowledge_points,
                  q.svg_content, q.has_svg, q.media_files,
                  eq.score as question_score
           FROM exam_questions eq
           JOIN question_bank q ON q.id = eq.question_id
           WHERE eq.exam_id = ? AND q.status = 'active'
           ORDER BY eq.sort_order, eq.id""",
        (exam_id,),
    ) or []
    if not questions:
        raise HTTPException(status_code=400, detail="考试中没有任何试题，请先添加试题")
    for q in questions:
        for field in ("options", "media_files"):
            raw = q.get(field)
            if raw and isinstance(raw, str):
                try:
                    q[field] = json.loads(raw)
                except (json.JSONDecodeError, TypeError):
                    q[field] = None if field == "options" else raw
    exam_info = dict(exam)
    # 绕过 FastAPI 直接调用端点函数时（测试、内部复用），参数会是需要求值的 Query 对象
    # 而不是默认值 ""；只认 str，否则它的 repr 是真值，会把"回落到考试上存的抬头"整条兜底吃掉
    def _pick(pushed: object, stored: object) -> str:
        got = pushed.strip() if isinstance(pushed, str) else ""
        return got or (str(stored) if stored else "")
    school = _pick(school_name, exam.get("school_name"))
    term = _pick(semester, exam.get("semester"))
    exam_info["school_name"] = school
    return exam, exam_info, questions, school, term
def _docx_response(buf, exam, suffix: str):
    """三份 Word 文档一样的下载响应头。"""
    filename = _safe_filename(f"{exam['title']}_{suffix}.docx")
    return StreamingResponse(
        buf,
        media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        headers={
            "Content-Disposition": f"attachment; filename*=UTF-8''{filename}",
            "Access-Control-Expose-Headers": "Content-Disposition",
        },
    )


@router.get("/{exam_id}/export-paper", summary="导出 Word 试卷")
async def export_exam_paper(
    exam_id: int,
    request: Request,
    school_name: str = Query("", description="学校名称（留空则用考试上存的值）"),
    semester: str = Query("", description="学年学期（留空则用考试上存的值）"),
):
    """导出排版规范的 Word 试卷文档（学生用）"""
    exam, exam_info, questions, school, term = _load_paper_for_export(
        exam_id, get_current_user(request), school_name, semester)

    try:
        # 导入也放 try 里：可选依赖若在 import 期抛错（2026-12-23 部署机就是 cairosvg 缺
        # libcairo-2.dll 抛 OSError），应回一条可读的
        # 500 JSON（前端能提示），而不是裸异常冒到 ASGI 变成无 detail 的 Internal Server Error
        from backend.paper_generator import generate_exam_paper
        # S-REDOS：docx 生成是纯同步 CPU/IO 活（python-docx + 逐题 LaTeX 降级），
        # 直接在 async def 里跑会把整个 uvicorn 事件循环占住几十秒，必须挪进线程池
        buf = await asyncio.to_thread(
            generate_exam_paper, exam_info=exam_info, questions=questions,
            school_name=school, semester=term, show_answer_key=False)
    except Exception as e:
        logger.error(f"生成 Word 试卷失败: {e}")
        raise HTTPException(status_code=500, detail=f"生成 Word 文档失败: {str(e)}")
    return _docx_response(buf, exam, "试卷")


@router.get("/{exam_id}/export-answer-key", summary="导出 Word 答案卷")
async def export_exam_answer_key(
    exam_id: int,
    request: Request,
    school_name: str = Query("", description="学校名称（留空则用考试上存的值）"),
    semester: str = Query("", description="学年学期（留空则用考试上存的值）"),
):
    """导出 Word 答案卷（教师用，含答案和解析）"""
    exam, exam_info, questions, school, term = _load_paper_for_export(
        exam_id, get_current_user(request), school_name, semester)

    try:
        from backend.paper_generator import generate_answer_key
        # S-REDOS：同上，同步 docx 生成不得占用事件循环
        buf = await asyncio.to_thread(
            generate_answer_key, exam_info=exam_info, questions=questions,
            school_name=school, semester=term)
    except Exception as e:
        logger.error(f"生成 Word 答案卷失败: {e}")
        raise HTTPException(status_code=500, detail=f"生成 Word 文档失败: {str(e)}")
    return _docx_response(buf, exam, "答案卷")


@router.get("/{exam_id}/export-answer-sheet", summary="导出 Word 答题卡")
async def export_exam_answer_sheet(
    exam_id: int,
    request: Request,
    school_name: str = Query("", description="学校名称（留空则用考试上存的值）"),
    semester: str = Query("", description="学年学期（留空则用考试上存的值）"),
):
    """导出答题卡（选择题填涂区域 + 简答题作答区）

    此前不收学校名与学期，答题卡页眉和试卷/答案卷对不上。
    """
    exam, exam_info, questions, school, term = _load_paper_for_export(
        exam_id, get_current_user(request), school_name, semester)

    try:
        from backend.paper_generator import generate_answer_sheet
        # S-REDOS：同上，同步 docx 生成不得占用事件循环
        buf = await asyncio.to_thread(
            generate_answer_sheet, exam_info=exam_info, questions=questions,
            school_name=school, semester=term)
    except Exception as e:
        logger.error(f"生成答题卡失败: {e}")
        raise HTTPException(status_code=500, detail=f"生成答题卡失败: {str(e)}")
    return _docx_response(buf, exam, "答题卡")


@router.get("/knowledge-points/list", summary="获取所有知识点标签")
async def list_knowledge_points(request: Request, subject: str = Query("", description="按学科过滤（含学科族归一）")):
    """获取题库中的知识点标签（供组卷配置选择）

    旧写法全库无过滤 + 自己一套分隔符逻辑：通用技术/生物/人工智能的标签会混进
    信息科技的考卷配置里，且与 defaults 端点切出来的结果不一致。现在两处都走
    question_select.split_tags，并支持按学科（含学科族）过滤。
    """
    user = get_current_user(request)
    username = user["username"]
    role = user.get("role", 2)

    if role not in (0, 1):
        raise HTTPException(status_code=403, detail="权限不足")

    where = "status = 'active' AND knowledge_points IS NOT NULL AND knowledge_points != ''"
    params: tuple = ()
    writes = family_members(subject) if subject else []
    if writes:
        where += " AND subject IN (%s)" % ",".join("?" * len(writes))
        params = tuple(writes)
    rows = execute_query(
        f"SELECT knowledge_points, COUNT(*) AS n FROM question_bank WHERE {where}"
        " GROUP BY knowledge_points", params) or []

    counts: dict[str, int] = {}
    for row in rows:
        for tag in split_tags(row["knowledge_points"]):
            tag = tag.strip()
            if tag and len(tag) <= 50:          # 过长的整段题干不是知识点标签
                counts[tag] = counts.get(tag, 0) + int(row["n"])

    sorted_kps = [k for k, _n in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))]
    return {
        "knowledge_points": sorted_kps,
        "total": len(sorted_kps),
    }


def _safe_filename(name: str) -> str:
    """生成安全的文件名（URL 编码）"""
    from urllib.parse import quote
    return quote(name, safe='')


@router.get("/compose-config/defaults", summary="获取默认组卷配置")
async def get_default_compose_config(
    request: Request,
    exam_id: int = Query(..., description="考试ID"),
):
    """根据考试学科和题库情况，返回推荐组卷配置"""
    user = get_current_user(request)
    username = user["username"]
    role = user.get("role", 2)

    if role not in (0, 1):
        raise HTTPException(status_code=403, detail="权限不足")

    exam = execute_query_one("SELECT * FROM exams WHERE id = ?", (exam_id,))
    if not exam:
        raise HTTPException(status_code=404, detail="考试不存在")

    subject = str(exam.get("subject") or "")

    # 供给量必须与组卷引擎**同一个口径**：走 get_question_pool（学科族归一 + 分层召回
    # + 近重复折叠 + 排除已在卷子里的题）。旧写法自己写 SQL 且 subject 精确等值 ——
    # 实测对"信息科技"的考试报 96 道，而组卷实际能召回 248 道（信息技术 154 +
    # 信息科技 94），老师照这个数配题量只会得出"题库不足"的错误结论。
    existing_ids = {int(r["question_id"]) for r in execute_query(
        "SELECT question_id FROM exam_questions WHERE exam_id = ?", (exam_id,)) or []}
    pool = get_question_pool(
        subject=subject, exclude_ids=existing_ids,
        types=exam_scoring.GRADABLE_TYPES, seed="defaults",
    )

    stats: list[dict[str, Any]] = []
    by_type: dict[str, int] = {}
    by_difficulty: dict[str, int] = {"easy": 0, "medium": 0, "hard": 0}
    for qtype in exam_scoring.GRADABLE_TYPES:
        rows_t = [q for q in pool if str(q.get("type") or "") == qtype]
        if not rows_t:
            continue
        by_type[qtype] = len(rows_t)
        for d in ("easy", "medium", "hard"):
            n = sum(1 for q in rows_t if str(q.get("difficulty") or "") == d)
            if n:
                stats.append({"type": qtype, "difficulty": d, "cnt": n})
                by_difficulty[d] += n

    kp_counts: dict[str, int] = {}
    for q in pool:
        for tag in split_tags(q.get("knowledge_points")):
            tag = tag.strip()
            if tag and len(tag) <= 50:
                kp_counts[tag] = kp_counts.get(tag, 0) + 1
    # 按"本学科有几道题挂着这个标签"排序，而不是字母序：排在前面的才是真出得了卷的知识点
    ranked_kps = [k for k, _n in sorted(kp_counts.items(), key=lambda kv: (-kv[1], kv[0]))]

    return {
        "subject": subject,
        "subject_family": subject_family(subject),
        "subject_writes": family_members(subject),        # 让老师看见"信息技术≡信息科技"
        "pool_size": len(pool),
        "already_in_paper": len(existing_ids),
        "available_by_type": by_type,
        "available_by_difficulty": by_difficulty,
        "question_stats": stats,
        "available_knowledge_points": ranked_kps[:80],
        "knowledge_point_total": len(ranked_kps),
        "default_config": {
            "type_configs": [
                {"type": "single", "count": 10, "score_per_question": 3},
                {"type": "multiple", "count": 5, "score_per_question": 4},
                {"type": "true_false", "count": 5, "score_per_question": 2},
                {"type": "short", "count": 3, "score_per_question": 10},
            ],
            "difficulty_easy_ratio": 20,
            "difficulty_medium_ratio": 50,
            "difficulty_hard_ratio": 30,
        },
    }


# ═══════════════════════════════════════════════════════════════
# AI 创建考试：生成可编辑的考试模板（不直接出题）
# ═══════════════════════════════════════════════════════════════

class ExamPlanRequest(BaseModel):
    """AI 创建考试的输入：学科 + 知识点为主，其余条件均可选。"""
    subject: str = ""
    knowledge_points: list[str] = []
    grade: str = ""
    exam_type: str = ""
    duration: int | None = None
    total_score: float | None = None
    question_count: int | None = None
    difficulty: str = ""
    extra_requirements: str = ""


_DEFAULT_TYPE_WEIGHT = {
    "single": 1.0,
    "multiple": 1.5,
    "true_false": 0.7,
    "short": 5.0,
    "fill": 1.5,
    "essay": 8.0,
    "subjective": 6.0,
}


def _plan_clamp_int(value: Any, low: int, high: int, default: int) -> int:
    try:
        n = int(float(value))
    except (TypeError, ValueError):
        n = default
    return max(low, min(high, n))


def _plan_clamp_float(value: Any, low: float, high: float, default: float) -> float:
    try:
        n = float(value)
    except (TypeError, ValueError):
        n = default
    return max(low, min(high, n))


_PLAN_EXAM_TYPE_LABELS = {
    "unit": "单元测验",
    "mid": "期中考试",
    "final": "期末考试",
    "quiz": "随堂小测",
    "custom": "自定义考试",
}


def _plan_exam_type_label(raw: Any) -> str:
    value = str(raw or "").strip()
    return _PLAN_EXAM_TYPE_LABELS.get(value, value) or "考试"


def _plan_exam_defaults(exam_type: str) -> tuple[int, float, int]:
    """按考试类型给一组保守默认值（AI 不可用时也能生成可用模板）。"""
    et = _plan_exam_type_label(exam_type).lower()
    if any(k in et for k in ("随堂", "小测", "quiz")):
        return 15, 50.0, 10
    if any(k in et for k in ("期中", "mid")):
        return 90, 100.0, 25
    if any(k in et for k in ("期末", "final")):
        return 120, 100.0, 30
    return 45, 100.0, 20


def _plan_difficulty_defaults(pref: str) -> tuple[int, int, int]:
    p = (pref or "").strip().lower()
    if p in ("easy", "基础", "简单"):
        return 40, 50, 10
    if p in ("hard", "进阶", "困难"):
        return 10, 40, 50
    if p in ("medium", "中等"):
        return 20, 60, 20
    return 20, 50, 30


def _plan_clean_kps(raw: Any) -> list[str]:
    """整理知识点名称。

    只拆分“整串手输”的字符串；列表里的每一项都原样保留 —— 知识点名本身可能含顿号
    （如「算法的描述方式（自然语言、流程图、伪代码）」），再拆一次会切碎。
    与前端 KnowledgePointSelect 的口径保持一致。
    """
    if isinstance(raw, str):
        parts = re.split(r"[,，、;；/|\s]+", raw)
    elif isinstance(raw, (list, tuple, set)):
        parts = [str(x) for x in raw]
    else:
        parts = []
    out: list[str] = []
    seen: set[str] = set()
    for item in parts:
        name = str(item).strip()
        if name and name not in seen:
            seen.add(name)
            out.append(name)
    return out[:20]


def _plan_supply(pool: list[dict[str, Any]], audit: dict[str, Any] | None = None) -> dict[str, Any]:
    by_type: dict[str, int] = {}
    by_diff = {"easy": 0, "medium": 0, "hard": 0}
    kp_counts: dict[str, int] = {}
    for q in pool:
        q_type = str(q.get("type") or "").strip()
        if q_type:
            by_type[q_type] = by_type.get(q_type, 0) + 1
        diff = str(q.get("difficulty") or "medium").strip().lower()
        if diff in by_diff:
            by_diff[diff] += 1
        for tag in split_tags(q.get("knowledge_points")):
            tag = tag.strip()
            if tag and len(tag) <= 50:
                kp_counts[tag] = kp_counts.get(tag, 0) + 1
    ranked_kps = [k for k, _n in sorted(kp_counts.items(), key=lambda kv: (-kv[1], kv[0]))]
    tiers = (audit or {}).get("tiers") or {}
    relevant = sum(int(tiers.get(f"T{i}", 0) or 0) for i in range(0, 5))
    fallback = int(tiers.get("T5", 0) or 0)
    return {
        "pool_size": len(pool),
        "available_by_type": by_type,
        "available_by_difficulty": by_diff,
        "available_knowledge_points": ranked_kps[:50],
        "tiers": tiers,
        "relevant_count": relevant,
        "fallback_count": fallback,
    }


def _plan_supply_text(supply: dict[str, Any]) -> str:
    by_type = supply.get("available_by_type") or {}
    type_bits = [f"{TYPE_LABELS.get(t, t)} {n} 道"
                 for t, n in sorted(by_type.items(), key=lambda kv: (-kv[1], kv[0])) if n]
    by_diff = supply.get("available_by_difficulty") or {}
    diff_label = {"easy": "简单", "medium": "中等", "hard": "困难"}
    diff_bits = [f"{diff_label.get(k, k)} {v} 道" for k, v in by_diff.items()]
    if not type_bits:
        return "题库暂无可选题目，模板必须依赖 AI 补题；请尽量把题量控制在 20 道以内。"
    parts = ["题型供给：" + "、".join(type_bits)]
    relevant = int(supply.get("relevant_count") or 0)
    fallback = int(supply.get("fallback_count") or 0)
    if fallback > 0:
        parts.append(f"知识点直接相关约 {relevant} 道，另有 {fallback} 道为同学科兜底")
    if diff_bits:
        parts.append("难度供给：" + "、".join(diff_bits))
    return "；".join(parts)


def _plan_parse_json(text: Any) -> dict[str, Any] | None:
    raw = str(text or "").strip()
    if not raw:
        return None
    m = re.search(r"```(?:json)?\s*([\s\S]*?)```", raw)
    if m:
        raw = m.group(1).strip()
    from backend import ai_json
    obj = ai_json.try_parse(raw)
    if isinstance(obj, dict):
        return obj
    start, end = raw.find("{"), raw.rfind("}")
    if start >= 0 and end > start:
        obj = ai_json.try_parse(raw[start:end + 1])
        if isinstance(obj, dict):
            return obj
    return None


def _plan_rescale_counts(configs: list[TypeConfigItem], target: int) -> list[TypeConfigItem]:
    """把题型题量调整到 target 道；保留 AI 的相对配比，最小每型 1 道。"""
    target = max(1, min(int(target), 100))
    if not configs:
        return configs
    if target < len(configs):
        configs = sorted(configs, key=lambda c: c.count, reverse=True)[:target]
    total = sum(max(1, int(c.count)) for c in configs)
    if total <= 0:
        for c in configs:
            c.count = 1
        return configs
    raw = [max(1, int(c.count)) * target / total for c in configs]
    counts = [max(1, int(x)) for x in raw]
    while sum(counts) > target:
        idx = max(range(len(counts)), key=lambda i: counts[i])
        if counts[idx] <= 1:
            break
        counts[idx] -= 1
    order = sorted(range(len(configs)), key=lambda i: (raw[i] - int(raw[i])), reverse=True)
    need = target - sum(counts)
    for i in order:
        if need <= 0:
            break
        counts[i] += 1
        need -= 1
    for c, n in zip(configs, counts):
        c.count = max(1, int(n))
    return configs


def _plan_normalize_scores(configs: list[TypeConfigItem], total_score: float) -> None:
    """按目标总分归一每题分值；保留题型之间的相对贵贱。"""
    if not configs:
        return
    total_score = max(1.0, float(total_score or 0))
    config_total = sum(float(c.count) * float(c.score_per_question or 0) for c in configs)
    if config_total <= 0:
        for c in configs:
            c.score_per_question = round(total_score / max(1, sum(x.count for x in configs)), 1)
        return
    scale = total_score / config_total
    for c in configs:
        c.score_per_question = max(0.5, round(float(c.score_per_question) * scale * 10) / 10)
    gap = total_score - sum(float(c.count) * float(c.score_per_question) for c in configs)
    if abs(gap) > 0.05:
        last = configs[-1]
        last.score_per_question = max(
            0.5, round((float(last.score_per_question) + gap / max(1, last.count)) * 10) / 10)


def _plan_normalize_type_configs(raw: Any) -> list[TypeConfigItem]:
    items: list[TypeConfigItem] = []
    seen: set[str] = set()
    for item in raw if isinstance(raw, list) else []:
        if not isinstance(item, dict):
            continue
        q_type = str(item.get("type") or "").strip()
        if q_type not in exam_scoring.GRADABLE_TYPES or q_type in seen:
            continue
        count = _plan_clamp_int(item.get("count"), 0, 100, 0)
        if count <= 0:
            continue
        score = _plan_clamp_float(item.get("score_per_question"), 0.5, 100.0, 5.0)
        seen.add(q_type)
        items.append(TypeConfigItem(type=q_type, count=count, score_per_question=score))
    return items


def _plan_default_type_configs(question_count: int, total_score: float,
                              pool: list[dict[str, Any]]) -> list[TypeConfigItem]:
    """AI 不可用时的规则模板：从题库真实有题的题型里均匀分题，再按题型权重配分。"""
    present = []
    for q_type in ("single", "multiple", "true_false", "short", "fill", "essay", "subjective"):
        if any(str(q.get("type") or "") == q_type for q in pool):
            present.append(q_type)
    if not present:
        present = ["single", "true_false", "short"]
    configs = split_count_by_types(question_count, present, 1.0,
                                   pool=pool if pool else None)
    if not configs:
        configs = [TypeConfigItem(type=present[0], count=question_count, score_per_question=1.0)]
    total_weight = sum(c.count * _DEFAULT_TYPE_WEIGHT.get(c.type, 1.0) for c in configs) or 1.0
    for c in configs:
        c.score_per_question = round(
            total_score * (_DEFAULT_TYPE_WEIGHT.get(c.type, 1.0) * c.count) / total_weight / c.count,
            1,
        )
    _plan_normalize_scores(configs, total_score)
    return configs


def _plan_normalize_ratios(raw: Any, fallback: tuple[int, int, int]) -> tuple[int, int, int]:
    values: list[int] = []
    if isinstance(raw, dict):
        values = [_plan_clamp_int(raw.get(k), 0, 100, 0) for k in ("easy", "medium", "hard")]
    elif isinstance(raw, (list, tuple)) and len(raw) == 3:
        values = [_plan_clamp_int(x, 0, 100, 0) for x in raw]
    if not values or sum(values) <= 0:
        values = list(fallback)
    total = sum(values)
    if total != 100:
        values = [round(v * 100 / total) for v in values]
        diff = 100 - sum(values)
        if diff:
            idx = 1 if len(values) > 1 else 0
            values[idx] = max(0, values[idx] + diff)
    return int(values[0]), int(values[1]), int(values[2])


def _plan_normalize(raw: dict[str, Any], req: ExamPlanRequest, subject: str,
                    supply: dict[str, Any], defaults: tuple[int, float, int],
                    engine: str, warnings: list[str],
                    pool: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    d_duration, d_total, d_count = defaults
    duration = _plan_clamp_int(raw.get("duration") or req.duration, 5, 180, d_duration)
    total_score = _plan_clamp_float(raw.get("total_score") or req.total_score, 1.0, 1000.0, d_total)
    question_count = _plan_clamp_int(
        req.question_count or raw.get("question_count") or raw.get("target_count"),
        1, 100, d_count,
    )
    pass_score = _plan_clamp_float(raw.get("pass_score") or round(total_score * 0.6, 1),
                                   0.0, total_score, round(total_score * 0.6, 1))

    configs = _plan_normalize_type_configs(raw.get("type_configs"))
    if not configs:
        configs = _plan_default_type_configs(question_count, total_score, pool or [])
        warnings.append("AI 未给出有效的题型配置，已按默认题型生成")
    configs = _plan_rescale_counts(configs, question_count)
    _plan_normalize_scores(configs, total_score)
    actual_count = sum(c.count for c in configs)

    # 教师明确选的知识点必须保留；AI 补充的关联知识点追加在后面
    user_kps = _plan_clean_kps(req.knowledge_points)
    ai_kps = _plan_clean_kps(raw.get("knowledge_points"))
    kps = list(dict.fromkeys([*user_kps, *ai_kps]))[:20]

    fallback_ratios = _plan_difficulty_defaults(req.difficulty)
    easy_r, medium_r, hard_r = _plan_normalize_ratios(raw.get("difficulty"), fallback_ratios)

    grade = str(req.grade or "").strip()
    exam_type = _plan_exam_type_label(req.exam_type)
    title = str(raw.get("title") or "").strip()[:60]
    if not title:
        title = f"{grade + ' ' if grade else ''}{subject} · {exam_type}"
        if kps:
            title += f"（{'、'.join(kps[:2])}）"
        title = title[:60]
    description = str(raw.get("description") or "").strip()[:300]
    if not description:
        description = (f"覆盖{'、'.join(kps) if kps else '本学科核心内容'}，"
                       f"共 {actual_count} 题，满分 {total_score:g} 分。")

    # 题库供给提示：让老师在预览页就知道哪些题型要减少或交给 AI 补题
    fallback = int(supply.get("fallback_count") or 0)
    relevant = int(supply.get("relevant_count") or 0)
    if fallback > 0:
        tip = "需要更贴题可勾选 AI 补题" if engine == "ai" else "建议补充题库或减少题量"
        warnings.append(
            f"题库中与所选知识点直接相关的题约 {relevant} 道，另有 {fallback} 道为同学科兜底；"
            f"组卷会优先使用相关题，{tip}"
        )
    by_type = supply.get("available_by_type") or {}
    for c in configs:
        avail = int(by_type.get(c.type, 0) or 0)
        label = TYPE_LABELS.get(c.type, c.type)
        if avail <= 0:
            warnings.append(f"{label}题库暂无题目，模板需要 {c.count} 道，组卷时需勾选 AI 补题或减少题量")
        elif c.count > avail:
            warnings.append(f"{label}题库仅 {avail} 道，模板需要 {c.count} 道，组卷时会缺 {c.count - avail} 道")

    raw_warnings = raw.get("warnings")
    if isinstance(raw_warnings, list):
        warnings.extend(str(x).strip() for x in raw_warnings if str(x).strip())
    warnings = list(dict.fromkeys([w for w in warnings if w]))

    return {
        "title": title,
        "description": description,
        "subject": subject,
        "grade": grade,
        "exam_type": exam_type,
        "duration": duration,
        "total_score": round(total_score, 1),
        "pass_score": round(pass_score, 1),
        "type_configs": [
            {"type": c.type, "count": c.count, "score_per_question": c.score_per_question}
            for c in configs
        ],
        "difficulty_easy_ratio": easy_r,
        "difficulty_medium_ratio": medium_r,
        "difficulty_hard_ratio": hard_r,
        "knowledge_points": kps,
        "question_count": actual_count,
        "supply": supply,
        "engine": engine,
        "warnings": warnings,
        "reason": str(raw.get("reason") or "").strip()[:200],
    }


async def _build_exam_plan(req: ExamPlanRequest, subject: str, username: str) -> dict[str, Any]:
    defaults = _plan_exam_defaults(req.exam_type)
    kps = _plan_clean_kps(req.knowledge_points)
    pool, _audit = get_question_pool(
        subject=subject,
        exclude_ids=set(),
        knowledge_points=kps or None,
        types=exam_scoring.GRADABLE_TYPES,
        seed=f"exam-plan:{subject}",
        with_audit=True,
    )
    supply = _plan_supply(pool, _audit)
    warnings: list[str] = []
    raw: dict[str, Any] | None = None
    engine = "rules"

    api_key = ""
    try:
        from backend.api.chat_router import get_api_keys
        keys = get_api_keys(username)
        api_key = keys[0] if keys and keys[0] else ""
    except Exception:
        api_key = ""

    if api_key:
        try:
            from backend.api.ai_service import call_ai_async
            from backend.prompts import build_ai_role
            from backend.prompts.exam import EXAM_TEMPLATE_PROMPT

            def _safe(v: Any) -> str:
                return str(v or "").replace("{", "{{").replace("}", "}}")

            prompt = f"{build_ai_role(subject=subject, grade=req.grade)}\n" + EXAM_TEMPLATE_PROMPT.format(
                subject=_safe(req.subject or subject),
                grade=_safe((req.grade or "不限")[:30]),
                exam_type=_safe(_plan_exam_type_label(req.exam_type)[:30]),
                duration=_plan_clamp_int(req.duration, 5, 180, defaults[0]),
                total_score=_plan_clamp_float(req.total_score, 1.0, 1000.0, defaults[1]),
                question_count=_plan_clamp_int(req.question_count, 1, 100, defaults[2]),
                difficulty=_safe(req.difficulty or "均衡"),
                knowledge_points=_safe("、".join(kps) or "不限"),
                extra_requirements=_safe((req.extra_requirements or "无")[:500]),
                supply_text=_safe(_plan_supply_text(supply)),
            )
            text = await call_ai_async(
                prompt, api_key, json_mode=True,
                kb_query=f"{subject} {'、'.join(kps)}".strip() or subject,
                max_tokens=budget("exam_plan_template"),
            )
            raw = _plan_parse_json(text)
            if raw:
                engine = "ai"
            else:
                warnings.append("AI 未返回可解析的模板，已按默认规则生成")
        except Exception as e:  # noqa: BLE001 - 模板生成失败要能兜底
            logger.warning(f"[AI 创建考试] 生成模板失败: {e}")
            warnings.append("AI 生成模板失败，已按默认规则生成")
    else:
        warnings.append("未配置 API Key，已按默认规则生成模板")

    if raw is None:
        # 兜底也要用题库真实供给：没有题的题型不安排，避免生成一张注定组不出来的卷
        raw = {"type_configs": [
            {"type": c.type, "count": c.count, "score_per_question": c.score_per_question}
            for c in _plan_default_type_configs(
                _plan_clamp_int(req.question_count, 1, 100, defaults[2]),
                _plan_clamp_float(req.total_score, 1.0, 1000.0, defaults[1]),
                pool,
            )
        ]}
    return _plan_normalize(raw, req, subject, supply, defaults, engine, warnings, pool=pool)


@router.post("/ai-plan", summary="AI 生成考试模板（创建考试前预览）")
async def ai_plan_exam(req: ExamPlanRequest, request: Request):
    """根据学科 + 知识点生成可编辑的考试模板，供「AI 创建考试」预览。

    这一步只生成配置（标题/时长/分值与题型配比），不写任何考试或题目；
    老师确认后再走 POST /api/exams 创建，并由前端调用 ai-compose 组卷。
    """
    user = get_current_user(request)
    username = user["username"]
    role = user.get("role", 2)
    if role not in (0, 1):
        raise HTTPException(status_code=403, detail="权限不足：需要教师或管理员权限")

    try:
        subject = require_subject(req.subject)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))

    kps = _plan_clean_kps(req.knowledge_points)
    dedupe = ":".join([
        "exam-plan", username, subject, ",".join(kps)[:80],
        str(req.grade), str(req.exam_type), str(req.duration), str(req.total_score),
        str(req.question_count), str(req.difficulty), str(req.extra_requirements)[:80],
    ])
    task_id = await task_manager.create_task(
        description=f"AI 生成考试模板：{subject}",
        coro_factory=lambda: _build_exam_plan(req, subject, username),
        owner_username=username,
        dedupe_key=dedupe,
        max_concurrent=4,
        reuse_completed=False,
    )
    return {"task_id": task_id, "accepted": True, "message": "AI 正在设计考试模板…"}

# ═══════════════════════════════════════════════════════════════
# AI 创建考试：生成「附加要求」文案
# ═══════════════════════════════════════════════════════════════

class ExamRequirementRequest(BaseModel):
    subject: str = ""
    knowledge_points: list[str] = []
    grade: str = ""
    exam_type: str = ""
    duration: int | None = None
    total_score: float | None = None
    question_count: int | None = None
    difficulty: str = ""


def _requirements_clean(text: Any) -> str:
    """把模型返回的附加要求压成一段可直接填进输入框的中文。"""
    s = str(text or "").strip()
    if not s:
        return ""
    s = re.sub(r"^```(?:json|text)?\s*|\s*```$", "", s, flags=re.IGNORECASE).strip()
    if s.startswith("{") and s.endswith("}"):
        from backend import ai_json
        obj = ai_json.try_parse(s)
        if isinstance(obj, dict):
            s = str(obj.get("requirements") or obj.get("text") or "").strip()
    s = s.strip("“”\"'` \n\t")
    s = re.sub(r"^(附加要求|出题要求|要求)[:：]\s*", "", s)
    s = re.sub(r"[ \t]+", " ", s)
    s = re.sub(r"\n{2,}", "\n", s).strip()
    return s[:300]


def _requirements_fallback(req: ExamRequirementRequest, kps: list[str]) -> str:
    kp_text = "、".join(kps[:3]) if kps else "本学科核心内容"
    easy, medium, hard = _plan_difficulty_defaults(req.difficulty)
    return (f"侧重{kp_text}的理解与应用，减少纯记忆题；"
            f"难度按简单{easy}%、中等{medium}%、困难{hard}%搭配，注意覆盖所选知识点。")


async def _build_exam_requirements(req: ExamRequirementRequest, subject: str,
                                   username: str) -> dict[str, Any]:
    kps = _plan_clean_kps(req.knowledge_points)
    fallback = _requirements_fallback(req, kps)
    api_key = ""
    try:
        from backend.api.chat_router import get_api_keys
        keys = get_api_keys(username)
        api_key = keys[0] if keys and keys[0] else ""
    except Exception:
        api_key = ""
    if not api_key:
        return {"requirements": fallback, "engine": "rules",
                "message": "未配置 API Key，已按学科与知识点生成默认要求"}

    try:
        from backend.api.ai_service import call_ai_async
        from backend.prompts import build_ai_role
        from backend.prompts.exam import EXAM_REQUIREMENTS_PROMPT

        def _safe(v: Any) -> str:
            return str(v or "").replace("{", "{{").replace("}", "}}")

        prompt = f"{build_ai_role(subject=subject, grade=req.grade)}\n" + EXAM_REQUIREMENTS_PROMPT.format(
            subject=_safe(req.subject or subject),
            grade=_safe((req.grade or "不限")[:30]),
            exam_type=_safe(_plan_exam_type_label(req.exam_type)[:30]),
            duration=_plan_clamp_int(req.duration, 5, 180, 45),
            knowledge_points=_safe("、".join(kps) or "不限"),
            question_count=_plan_clamp_int(req.question_count, 1, 100, 20),
            total_score=_plan_clamp_float(req.total_score, 1.0, 1000.0, 100.0),
            difficulty=_safe(req.difficulty or "均衡"),
        )
        text = await call_ai_async(
            prompt, api_key, json_mode=False,
            kb_query=f"{subject} {'、'.join(kps)}".strip() or subject,
            max_tokens=budget("exam_requirements"),
        )
        cleaned = _requirements_clean(text)
        if cleaned:
            return {"requirements": cleaned, "engine": "ai"}
    except Exception as e:  # noqa: BLE001 - 附加要求失败不能卡住创建流程
        logger.warning(f"[AI 创建考试] 生成附加要求失败: {e}")
    return {"requirements": fallback, "engine": "rules",
            "message": "AI 生成附加要求失败，已按学科与知识点生成默认要求"}


@router.post("/ai-requirements", summary="AI 生成考试附加要求")
async def ai_generate_requirements(req: ExamRequirementRequest, request: Request):
    """根据学科、知识点与考试条件，生成一段可编辑的「附加要求」。"""
    user = get_current_user(request)
    username = user["username"]
    role = user.get("role", 2)
    if role not in (0, 1):
        raise HTTPException(status_code=403, detail="权限不足：需要教师或管理员权限")

    try:
        subject = require_subject(req.subject)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))

    kps = _plan_clean_kps(req.knowledge_points)
    if not kps:
        raise HTTPException(status_code=400, detail="请先选择至少一个知识点")

    dedupe = ":".join([
        "exam-req", username, subject, ",".join(kps)[:80],
        str(req.grade), str(req.exam_type), str(req.duration),
        str(req.total_score), str(req.question_count), str(req.difficulty),
    ])
    task_id = await task_manager.create_task(
        description=f"AI 生成考试附加要求：{subject}",
        coro_factory=lambda: _build_exam_requirements(req, subject, username),
        owner_username=username,
        dedupe_key=dedupe,
        max_concurrent=4,
        reuse_completed=False,
    )
    return {"task_id": task_id, "accepted": True, "message": "AI 正在生成附加要求…"}
