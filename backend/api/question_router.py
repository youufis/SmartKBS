"""
试题库 API 路由
AI 生成试题 + 题库 CRUD
"""
import asyncio
import json
import os
import io
import time
import re
import uuid
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Literal

from fastapi import APIRouter, Body, HTTPException, Request, Query, UploadFile, File, Form
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from backend.config import ai_api_base
from backend.model_catalog import resolve_vl_model
from backend.api.config_router import get_config_value
from backend.question_db import (
    execute_query,
    execute_query_one,
    execute_insert,
    execute_update,
    get_connection,
)
from backend.api.dependencies import get_current_user
from backend.auth import can_manage_html_files
from backend.logger import logger
from backend.image_orientation import normalize_image_bytes, prepare_image_bytes, rotate_image_file
from backend.ai_budget import budget

# 出题入库统一走 question_factory（校验 → 查重 → 事务插入 → 连边）
from backend import question_factory
from backend.question_media import (
    SOURCE_BANK,
    archive_bank_dir,
    attach_media,
    bank_media_footprint,
    delete_media_file,
    dump_json,
    ensure_media_dir,
    infer_status,
    purge_bank_dir,
    restore_bank_dir,
    media_columns_for_insert,
    media_summary,
    resolve_svg,
    normalize_media_files,
    resolve_media_path,
    url_for,
    versioned_url,
)
from backend.svg_safety import extract_svg
from backend.subject_config import get_default_subject, require_subject

# 复用聊天模块的 API Key 获取函数
from backend.api.chat_router import get_api_keys
# 注：本模块不再注入技能 —— 出题要求纯 JSON、SVG 要求纯代码，技能段的"结构化输出"指令会破坏这两种格式

router = APIRouter()


def _question_subject(subject: str) -> str:
    """题库学科只允许学科配置（SUBJECTS）中的取值（兼容历史别名）。"""
    try:
        return require_subject(subject)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


# ── 请求/响应模型 ──

class GenerateRequest(BaseModel):
    """AI 生成试题请求"""
    subject: str = Field("", max_length=100)  # 学科（由前端传递）
    knowledge_points: str = Field("", max_length=2000)         # 知识点
    question_type: str = "single"      # single | multiple | true_false | short
    count: int = 5                     # 生成数量
    difficulty: str = "medium"         # easy | medium | hard


class QuestionUpdate(BaseModel):
    """更新题目请求"""
    question_text: str | None = Field(None, max_length=20000)
    options: str | dict[str, Any] | list[Any] | None = None
    correct_answer: str | None = Field(None, max_length=5000)
    explanation: str | None = Field(None, max_length=20000)
    knowledge_points: str | None = Field(None, max_length=2000)
    difficulty: str | None = Field(None, max_length=20)
    type: str | None = Field(None, max_length=20)          # Q8: 题型录错应可修正
    subject: str | None = Field(None, max_length=100)       # Q8: 学科挂错应可修正
    rubric: str | None = Field(None, max_length=5000)       # S-GRADING(C4): 评分要点/给分分配


class CreatorTransferRequest(BaseModel):
    from_username: str
    to_username: str
    question_ids: list[int] | None = None


class CreatorArchiveRequest(BaseModel):
    from_username: str
    question_ids: list[int] | None = None


_VALID_SOURCES = {"manual", "ai", "quiz_import", "batch_import", "exam_import"}


class ImportQuestion(BaseModel):
    """导入题目到题库请求"""
    type: str = Field("single", max_length=20)
    subject: str = Field("", max_length=100)
    question_text: str = Field(..., max_length=20000)
    options: str | list[Any] | dict[str, Any] | None = None
    correct_answer: str = Field("", max_length=5000)
    explanation: str = Field("", max_length=20000)
    knowledge_points: str = Field("", max_length=2000)
    difficulty: str = Field("medium", max_length=20)
    source: str = Field("manual", max_length=20)
    svg_content: str | None = None
    has_svg: int = 0
    media_placeholders: str | list[Any] | None = None
    media_files: str | list[Any] | None = None


# ── 题型配置 ──

QUESTION_TYPE_MAP = {
    "single": "单选题（4个选项，唯一正确答案）",
    "multiple": "多选题（4-5个选项，至少2个正确答案）",
    "true_false": "判断题（回答「对」或「错」）",
    "short": "简答题（写出参考答案）",
    "fill": "填空题（填写正确内容）",
    "essay": "作文题（完整文章）",
    "subjective": "主观题（开放性问题）",
    "code": "编程题（Python 代码实现，需提供测试用例）",
}

TYPE_DESC = {
    "single": "单选题",
    "multiple": "多选题",
    "true_false": "判断题",
    "code": "编程题",
    "short": "简答题",
    "fill": "填空题",
    "essay": "作文",
    "subjective": "主观题",
}

# 编程题的模板代码与测试用例由「代码练习」模块（backend/api/code_router.py）独占管理：
# code_problems 已改版为独立表，与 question_bank 之间没有任何关联字段，
# 题库里的 code 题只能存题干与解析，既不能运行也不参与判分。
# 与其照旧往一张已经没有 question_id 列的表里 INSERT（必然失败、又被 except 吞掉），
# 不如在入口处就把话说清楚。
CODE_BANK_NOTE = (
    "题库中的「编程题」只保留题干与解析，不能运行、不参与判分；"
    "需要可运行的代码题（含模板代码与测试用例）请在「代码练习」中创建。"
)


# ── 导入题目到题库（用于随堂测验题目复用） ──

def _validate_question_state(qtype: str, opts_str: str, answer: str, *, require_answer: bool = True) -> None:
    """M1: 题目合并态校验 —— update / import 同口径, 杜绝"永远判错"的题入库。

    选择题: ≥2 选项、答案字母数与题型匹配、字母必须在选项内;
    判断题: 答案枚举; 主观/填空: 参考答案必填(require_answer 控制部分更新场景)。
    """
    if qtype in ("single", "multiple"):
        try:
            opt_map = json.loads(opts_str) if opts_str else {}
        except json.JSONDecodeError:
            opt_map = {}
        keys = {str(k) for k in (opt_map or {}).keys()}
        if len(keys) < 2:
            raise HTTPException(status_code=400, detail="选择题至少需要 2 个选项, 请补全后再保存")
        letters = re.sub(r"[^A-Za-z]", "", answer).upper()
        if qtype == "multiple" and len(letters) < 2:
            raise HTTPException(status_code=400, detail="多选题的正确答案至少 2 个字母")
        if qtype == "single" and len(letters) != 1:
            raise HTTPException(status_code=400, detail="单选题的正确答案只能是 1 个字母")
        bad = sorted({ch for ch in letters if ch not in keys})
        if bad:
            raise HTTPException(
                status_code=400,
                detail="正确答案包含不在选项中的字母: %s（现有选项: %s）" % ("".join(bad), "".join(sorted(keys))),
            )
    elif qtype == "true_false":
        if (answer or "").strip() not in ("对", "错", "T", "F", "true", "false", "TRUE", "FALSE"):
            raise HTTPException(status_code=400, detail="判断题的正确答案只能是「对」或「错」")
    elif qtype in ("short", "fill", "essay", "subjective") and require_answer \
            and not (answer or "").strip():
        raise HTTPException(status_code=400, detail="主观题/填空题必须填写参考答案, 否则无法批改")


@router.post("/import", summary="导入题目到题库")
async def import_question(req: ImportQuestion, request: Request):
    """将题目导入 question_bank，返回新题目的 ID"""
    user = get_current_user(request)
    username = user["username"]
    role = user.get("role", 2)
    if role not in (0, 1):
        raise HTTPException(status_code=403, detail="仅教师和管理员可导入题目")

    # 校验 source 字段
    if req.source not in _VALID_SOURCES:
        raise HTTPException(status_code=400, detail=f"无效的 source 值: {req.source}，允许值: {', '.join(sorted(_VALID_SOURCES))}")
    subject = _question_subject(req.subject or get_default_subject(username))

    # 获取用户姓名
    from backend.database import execute_query as user_query
    user_row = user_query("SELECT name FROM users WHERE username=?", (username,))
    creator_name = user_row[0][0] if user_row and user_row[0][0] else username

    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    options_str = ""
    if req.options:
        if isinstance(req.options, (dict, list)):
            options_str = json.dumps(req.options, ensure_ascii=False)
        else:
            options_str = req.options

    # M1: 与 update 同口径 —— 题型/难度枚举、题干非空、合并态校验, 畸形题不得入库
    if req.type not in QUESTION_TYPE_MAP:
        raise HTTPException(status_code=400, detail=f"未知题型: {req.type}")
    if req.difficulty not in ("easy", "medium", "hard"):
        raise HTTPException(status_code=400, detail=f"未知难度: {req.difficulty}")
    if not str(req.question_text or "").strip():
        raise HTTPException(status_code=400, detail="题干不能为空")
    _validate_question_state(req.type, options_str, req.correct_answer or "", require_answer=True)

    # 处理配图字段（外部导入按不可信输入处理：SVG 清洗、占位符与清单规整）
    # 导入不限占位符数量（教师可能一次搬 3 个描述进来），只有"自动生图"才受上限约束
    _import_notes: list[str] = []
    svg_content, has_svg_computed, media_placeholders_str = _media_columns(
        {"svg_code": req.svg_content, "media_placeholders": req.media_placeholders,
         "question": req.question_text, "options": req.options,
         "answer": req.correct_answer},
        placeholder_limit=0,
        notes=_import_notes,
    )
    for _note in _import_notes:
        logger.info("导入配图处理: %s", _note)
    # has_svg 的含义是"svg_content 里有可用图"，所以只能跟着内容走。
    # 原先写成 req.has_svg or computed：图被质量闸拦下后 req.has_svg 仍是 1，
    # 于是库里出现 has_svg=1 + svg_content='' —— 正是"提示有图、渲染出来是空白"那一类。
    has_svg = 1 if svg_content else 0
    media_files_list = normalize_media_files(req.media_files)
    media_files_str = dump_json(media_files_list) if media_files_list else ""

    qid = execute_insert(
        """INSERT INTO question_bank
           (type, question_text, options, correct_answer, explanation,
            knowledge_points, subject, difficulty, creator_username, creator_name,
            source, status, created_at, updated_at,
            svg_content, has_svg, media_placeholders, media_files)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'active', ?, ?,
                   ?, ?, ?, ?)""",
        (req.type, req.question_text, options_str, req.correct_answer,
         req.explanation, req.knowledge_points, subject, req.difficulty,
         username, creator_name, req.source, now, now,
         svg_content, has_svg, media_placeholders_str, media_files_str),
    )
    return {"id": qid, "message": "导入成功"}


# ── 公共辅助函数 ──

# 配图目录命名空间与归档规则统一在 backend/question_media.py，不在这里重复定义

_LIKE_ESCAPE = "!"


def _esc_like(v: str) -> str:
    """转义 LIKE 通配符, 避免用户输入的 % 与 _ 改变搜索语义(Q11)。

    用 ! 作为 ESCAPE 字符而不是反斜杠: SQL 字面量里不需要二次转义, 不会踩
    "ESCAPE '\\'" 变成两个字符而被 SQLite 拒绝的坑。
    """
    return re.sub(r"([%_!])", "!\\1", v or "")


def _kp_blank_sql(alias: str = "") -> str:
    """未标注知识点的 SQL 口径：列表筛选、统计页筛选、顶部角标计数三处必须同一个口径。

    知识点是自由文本，只判空会漏掉"只有分隔符/空白"的脏值（批量导入与 AI 补标都可能留下），
    所以先把全角逗号/顿号/分号统一成半角逗号，再剥掉逗号与空白，压成空串才算没标注。
    """
    col = f"{alias}.knowledge_points" if alias else "knowledge_points"
    return ("TRIM(REPLACE(REPLACE(REPLACE(REPLACE(COALESCE(%s, ''), "
            "'，', ','), '、', ','), ';', ','), ',', ''))" % col)


def _question_refs(question_id: int) -> tuple[list, list]:
    """Q2: 返回引用该题的(考试, 同步练习)。

    practice_* 表与题库同在 questions.db。旧实现从 backend.database(主库 smartkb.db)
    查同名空表, 且外层 except: pass, 导致"正在使用中"保护恒判定为无引用。
    """
    exam_refs = execute_query(
        """SELECT DISTINCT e.id, e.title, e.status FROM exams e
           JOIN exam_questions eq ON eq.exam_id = e.id
           WHERE eq.question_id = ?""",
        (question_id,),
    )
    practice_refs = execute_query(
        """SELECT DISTINCT ps.id, ps.title, ps.status FROM practice_sessions ps
           JOIN practice_session_questions psq ON psq.session_id = ps.id
           WHERE psq.question_id = ?""",
        (question_id,),
    )
    return exam_refs, practice_refs


def _format_refs(exam_refs: list, practice_refs: list) -> str:
    parts = []
    if exam_refs:
        parts.append("考试(%d个)：%s" % (len(exam_refs), "、".join("「%s」" % r["title"] for r in exam_refs)))
    if practice_refs:
        parts.append("同步练习(%d个)：%s" % (len(practice_refs), "、".join("「%s」" % r["title"] for r in practice_refs)))
    return "；".join(parts)


def _archive_media_dir(question_id: int) -> None:
    """Q6: 题目软删时归档配图目录(可完整恢复), 由日志保留任务到期清理

    只搬本题自己的目录；闯关（quest/）与白板（whiteboard_ai/）在同一根目录下，
    它们的归属由 backend.question_media 判断，这里绝不越界。
    """
    try:
        moved = archive_bank_dir(question_id)
        if moved:
            logger.info(f"试题配图已归档: {moved}")
    except Exception as e:
        logger.warning(f"归档试题配图目录失败 (id={question_id}): {e}")


async def _verify_question_owner(
    question_id: int, username: str, role: int,
) -> dict[str, Any]:
    """校验试题存在性 + 操作权限，返回题目行数据"""
    row = execute_query_one("SELECT * FROM question_bank WHERE id=?", (question_id,))
    if not row:
        raise HTTPException(status_code=404, detail="试题不存在")
    if row["creator_username"] != username and role != 0:
        raise HTTPException(status_code=403, detail="无权操作")
    return row


def _delete_physical_media(
    question_id: int, url: str | None,
) -> bool:
    """删除指定 URL 对应的物理图片文件（静默忽略不存在的情况）

    URL 可能来自教师导入的数据，按不可信输入处理：只取最后一段文件名，
    并且只在配图根目录内删除，``/../`` 之类的值一律拒绝。
    """
    try:
        return delete_media_file(url, SOURCE_BANK, question_id)
    except Exception as e:
        logger.warning(f"删除配图文件失败 (id={question_id}, url={str(url)[:60]}): {e}")
        return False


def _hydrate_media_state(row: dict[str, Any]) -> None:
    """给读接口补上配图状态（不改数据库，只在返回前推断一次）

    两类历史脏数据都要能看出来，否则教师只能"删图重来"：
    - 占位符没有 status（出题自动生图当年只回写了 media_files）→ 按 manifest 推断；
    - manifest 有记录但磁盘上文件已不在（早年的覆盖写/目录回收）→ 标 missing，
      前端显示"图片已丢失"并给出「重试」，而不是摆一张破图。
    """
    placeholders = row.get("media_placeholders")
    files = row.get("media_files")
    if not isinstance(placeholders, list):
        return

    alive_keys: set[Any] = set()
    if isinstance(files, list):
        for item in files:
            if not isinstance(item, dict):
                continue
            url = item.get("url")
            if not url:
                continue
            # 本题目录找不到时再按 URL 自带的 id 找一次：跨题引用/共享素材不该被标成「图片已丢失」
            exists = resolve_media_path(url, row.get("id")) or resolve_media_path(url, None)
            item["exists"] = bool(exists)
            if exists:
                alive_keys.add(item.get("key"))

    for ph in placeholders:
        if not isinstance(ph, dict):
            continue
        status = infer_status(ph, files)
        if status in ("generated", "uploaded") and ph.get("key") not in alive_keys:
            status = "missing"
        ph["status"] = status


def _media_columns(q_data: dict[str, Any], placeholder_limit: int | None = 2,
                   notes: list[str] | None = None, *,
                   strict: bool = False) -> tuple[str, int, str]:
    """配图字段入库前的统一清洗、质量闸与规整（实现见 backend.question_media.resolve_svg）

    strict 默认 False：这个入口是教师导入/粘贴，图是他自己给的，只能提示不能丢弃；
    AI 批量出题那条走 question_factory，用的是默认的严格口径。
    """
    return media_columns_for_insert(q_data, placeholder_limit=placeholder_limit,
                                    notes=notes, strict=strict)


def _question_media_rows(row) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """从数据库行里取出（占位符, 媒体清单）两份列表，缺字段/坏 JSON 都不会抛"""
    placeholders = [p for p in normalize_media_rows(row["media_placeholders"])
                    if isinstance(p, dict)]
    files = normalize_media_files(row["media_files"])
    return placeholders, files


def normalize_media_rows(raw: Any) -> list[dict[str, Any]]:
    """读取历史占位符列表：保留原有条目（含状态），只丢掉非 dict 的脏数据

    注意与 ``normalize_placeholders`` 的区别：这个用于"读已有数据"，不做数量截断，
    否则老题里第 3、4 个占位符会在下次保存时被静默删掉。
    """
    from backend.question_media import _as_list
    return [item for item in _as_list(raw) if isinstance(item, dict)]


class _InternalRequest:
    """在后台任务里复用端点实现。

    这些出题/生成端点只通过 request 读取登录用户(request.state.user),
    因此用一个最小替身即可把同一份实现挂到 ai_task_manager 上跑,
    避免长 AI 调用占住一条 HTTP 连接(Q7)。
    """

    def __init__(self, user: dict[str, Any]):
        self.state = type("_State", (), {"user": user})()
        self.query_params: dict[str, str] = {}
        self.headers: dict[str, str] = {}
        self.cookies: dict[str, str] = {}
        self.client = None


async def _submit_ai_task(corps, description: str, owner: str | None = None,
                          dedupe_key: str | None = None,
                          reuse_completed: bool = True) -> str:
    """提交 AI 后台任务。

    新增的两个可选参数只在配图类端点使用，默认值保持旧行为：
    - owner: 明确任务归属（后台执行时 request 上下文已经不在了）
    - dedupe_key + reuse_completed=False: 同一个题目的同一个动作，进行中直接复用
      同一个 task（挡住连点造成的重复生图计费），但已完成的旧任务不复用
      —— 否则「再点一次重新生成」会拿到上一轮的回执，看起来生成了、实际没跑。
    """
    from backend.ai_task_manager import task_manager
    return await task_manager.create_task(
        description=description, coro_factory=corps,
        owner_username=owner, dedupe_key=dedupe_key, reuse_completed=reuse_completed,
    )


def _precheck_media_action(question_id: int, username: str, role: int, kind: str,
                           placeholder_key: str | None = None) -> None:
    """异步端点的提交前校验：能在 HTTP 阶段判定的一律当场返回

    异步化最容易制造的新问题就是把"参数错/权限错/功能没开"塞进后台任务里，
    教师只能看到一条含义不明的「任务失败」。这里把可预判的分支前移：
    题目归属、生图开关、占位符是否存在且描述完整、题干是否够长、API Key 是否配置。
    """
    row = execute_query_one("SELECT * FROM question_bank WHERE id=?", (question_id,))
    if not row:
        raise HTTPException(status_code=404, detail="试题不存在")
    if row["creator_username"] != username and role != 0:
        raise HTTPException(status_code=403, detail="无权操作")

    if kind == "svg":
        api_key, _ = get_api_keys(username)
        if not api_key:
            raise HTTPException(status_code=400, detail="API Key 未配置")
        return

    if not get_config_value("IMAGE_GEN_ENABLED", True):
        raise HTTPException(status_code=400,
                            detail="系统未开启 AI 生图功能（系统配置 → IMAGE_GEN_ENABLED）")

    if kind == "image":
        if len((row["question_text"] or "")[:200]) < 10:
            raise HTTPException(status_code=400, detail="题干过短，无法生成配图")
        return

    if kind == "media":
        placeholders, _files = _question_media_rows(row)
        target = next((ph for ph in placeholders if ph.get("key") == placeholder_key), None)
        if not target:
            raise HTTPException(status_code=404, detail="占位符不存在")
        if not str(target.get("description") or "").strip():
            raise HTTPException(status_code=400,
                                detail="该占位符缺少图片描述，请改用「万相生图」或直接上传图片")


def _as_media_task(factory):
    """把配图动作包成后台任务体：HTTPException 转成可读的失败原因

    后台任务的 error 字段是直接展示给教师的，带 "502: " 这种状态码前缀既难读
    也没法本地化，所以在这里统一降级成纯文案。
    """
    async def _run():
        try:
            return await factory()
        except HTTPException as e:
            raise RuntimeError(str(e.detail)) from None
    return _run


# ── AI 生成试题 ──

@router.post("/generate")
async def generate_questions(req: GenerateRequest, request: Request):
    """AI 生成试题并直接入库"""
    user = get_current_user(request)
    username = user["username"]
    role = user.get("role", 2)

    if not can_manage_html_files(username):
        raise HTTPException(status_code=403, detail="权限不足：需要教师或管理员权限")
    subject = _question_subject(req.subject)

    if not req.knowledge_points.strip():
        raise HTTPException(status_code=400, detail="请输入知识点")

    if req.count < 1 or req.count > 50:
        raise HTTPException(status_code=400, detail="生成数量范围为 1-50")

    if req.question_type == "code":
        # 编程题的模板代码/测试用例只有「代码练习」能落库与判分，题库侧没有这条链路
        raise HTTPException(status_code=400, detail=CODE_BANK_NOTE)

    # 获取 API Key
    api_key, _ = get_api_keys(username)
    if not api_key:
        raise HTTPException(status_code=400, detail="未配置 API Key，请先在系统配置中设置")

    # 构造 Prompt
    type_desc = QUESTION_TYPE_MAP.get(req.question_type, "单选题")
    prompt = _build_generate_prompt(subject, req.knowledge_points, type_desc, req.count, req.difficulty, username)
    # 注意：不注入技能 — 技能的结构化输出指令与纯 JSON 输出要求冲突
    logger.info(f"开始调用AI生成试题: subject={subject}, type={req.question_type}, count={req.count}")

    # 调用 AI
    try:
        result_text = await _call_dashscope_agent(prompt, api_key, json_mode=True,
                                              kb_query=f"{subject} {req.knowledge_points}",
                                              max_tokens=_estimate_generate_max_tokens(req.count))
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"AI 生成试题失败: user={username} count={req.count} {_ai_fail_detail(e)}")
        raise HTTPException(status_code=502, detail=_ai_fail_detail(e))

    # 解析 JSON
    questions = _parse_ai_response(result_text)
    if not questions:
        logger.error(f"AI 返回无法解析: {result_text[:500]}")
        raise HTTPException(status_code=502, detail="AI 返回格式异常，未能解析出试题，请重试")

    # 获取用户姓名（database.execute_query 返回 tuple 列表）
    from backend.database import execute_query as user_query
    user_row = user_query("SELECT name FROM users WHERE username=?", (username,))
    creator_name = user_row[0][0] if user_row and user_row[0][0] else username

    # 入库统一走 question_factory（与含配图版同一口径、同一实现，见其注释）
    outcome = question_factory.persist_questions(
        questions[:req.count],
        subject=subject,
        source="ai",
        username=username,
        creator_name=creator_name,
        question_type=req.question_type,
        difficulty=req.difficulty,
        knowledge_points=req.knowledge_points,
    )
    stats = outcome["stats"]

    saved_questions = [
        {
            "id": n["id"],
            "type": n["type"],
            "question_text": n["question_text"],
            "options": n["options"],
            "correct_answer": n["correct_answer"],
            "explanation": n["explanation"],
            "knowledge_points": n["knowledge_points"],
            "difficulty": n["difficulty"],
        }
        for n in outcome["saved"]
    ]
    for d in outcome["duplicated"]:
        saved_questions.append({
            "id": d["id"], "type": d["type"], "question_text": d["question_text"],
            "options": d["options"], "correct_answer": d["correct_answer"],
            "explanation": d["explanation"], "knowledge_points": d["knowledge_points"],
            "difficulty": d["difficulty"], "duplicated": True,
        })

    note = _generation_note(outcome, [], asked=req.count, parsed=len(questions))
    logger.info(f"用户 {username} AI 出题 入库={stats['saved']} 重复={stats['duplicated']} "
                f"拒绝={stats['rejected']} 题型={stats['by_type']}")
    return {
        "message": f"成功生成 {stats['saved']} 道{TYPE_DESC.get(req.question_type, '')}题",
        "questions": saved_questions,
        "total": len(saved_questions),
        "requested": req.count,
        "saved": stats["saved"],
        "duplicated": stats["duplicated"],
        "rejected": stats["rejected"],
        "stats": stats,
        "note": note,
    }


@router.post("/generate-async", summary="AI 生成试题(异步任务版)")
async def generate_questions_async(req: GenerateRequest, request: Request):
    """与 /generate 相同, 但放到后台任务里跑, 前端用 pollAiTask 轮询(Q7)"""
    user = get_current_user(request)
    username = user["username"]
    if not can_manage_html_files(username):
        raise HTTPException(status_code=403, detail="权限不足：需要教师或管理员权限")
    _question_subject(req.subject)
    if not req.knowledge_points.strip():
        raise HTTPException(status_code=400, detail="请输入知识点")
    if req.count < 1 or req.count > 50:
        raise HTTPException(status_code=400, detail="生成数量范围为 1-50")

    if req.question_type == "code":
        # 丢进后台任务后再抛 HTTPException 只会变成"任务失败"，这里先给出明确指引
        raise HTTPException(status_code=400, detail=CODE_BANK_NOTE)

    task_id = await _submit_ai_task(
        lambda: generate_questions(req, _InternalRequest(user)),
        f"教师 {username} AI 出题：{req.knowledge_points}({req.count}题)",
        dedupe_key=f"qgen:{username}:{req.question_type}:{req.knowledge_points[:40]}:{req.count}",
        reuse_completed=False,
    )
    return {"task_id": task_id, "message": "AI 已开始出题，请稍候..."}


def _generation_note(outcome: dict[str, Any], media_notes: list[str], *,
                     asked: int = 0, parsed: int = 0) -> str:
    """把 factory 回报的"哪些没入库、为什么"拼成给老师看的一句话。

    只报"成功生成 N 道"是不够的：模型返回的题型与指定不符、答案落在选项外、
    题干与题库已有题重复、模型少给或多给被截断 —— 过去全部被静默吞掉，
    老师以为 5 道都出题成功了。

    三个数量必须分清：asked=老师要几道，parsed=模型实际返回几道，
    saved/duplicated/rejected=factory 处置结果。stats["requested"] 是 parsed，
    拿它跟 saved 比永远相等，所以缺口要用 asked 来算。
    """
    stats = outcome.get("stats") or {}
    bits: list[str] = []
    rejected = stats.get("rejected") or 0
    if rejected:
        reasons = "；".join(f"{r['question_text'][:18]}…：{r['reason']}"
                            for r in (outcome.get("rejected") or [])[:3])
        bits.append(f"{rejected} 道未入库（{reasons}）")
    dup = stats.get("duplicated") or 0
    if dup:
        kind = "与本批重复" if (stats.get("in_batch_duplicates") or 0) == dup else "题库里已有"
        bits.append(f"{dup} 道{kind}，未重复入库")
    if asked and parsed and parsed < asked:
        bits.append(f"模型只返回 {parsed} 道（要求 {asked} 道），可重试或减少数量")
    elif asked and parsed > asked:
        bits.append(f"模型返回 {parsed} 道，已按要求只取前 {asked} 道")
    fixed = [n for n in (stats.get("normalize_notes") or []) if n]
    if fixed:
        bits.append("已自动纠正：" + "；".join(fixed[:4]))
    if media_notes:
        bits.append("配图情况：" + "；".join(media_notes[:3]))
    return "。".join(bits)


def _build_generate_prompt(subject: str, knowledge_points: str, type_desc: str, count: int, difficulty: str, username: str = "") -> str:
    """构建 AI 生成试题的 Prompt（使用集中化模板）"""
    from backend.prompts.chat import QUESTION_GENERATE_PROMPT
    from backend.prompts import build_ai_role
    from backend.prompts.question_schema import render_question_prompt
    difficulty_desc = {"easy": "简单", "medium": "中等", "hard": "困难"}.get(difficulty, "中等")
    ai_role = build_ai_role(subject=subject)
    return f"{ai_role}\n" + render_question_prompt(QUESTION_GENERATE_PROMPT, 
        subject=subject,
        knowledge_points=knowledge_points,
        type_desc=type_desc,
        count=count,
        difficulty_desc=difficulty_desc,
    )


async def _call_dashscope_agent(prompt: str, api_key: str, json_mode: bool = False,
                                kb_query: str = "", max_tokens: int | None = None,
                                temperature: float | None = None) -> str:
    """调用 AI（异步）- 检索增强 + 直连生成；json_mode 由网关保证输出合法 JSON

    max_tokens 一律由调用点显式给（见 _estimate_generate_max_tokens）：非流式请求不给上限，
    等于把生成长度交给服务商默认值 —— 既会被静默截断，也可能一直生成到读超时、整批题目作废。
    """
    from backend.api.ai_service import call_ai_async
    return await call_ai_async(prompt, api_key, json_mode=json_mode, kb_query=kb_query,
                               max_tokens=max_tokens, temperature=temperature)


def _estimate_generate_max_tokens(count: int, with_media: bool = False) -> int:
    """按题量估输出上限（统一实现见 ai_service.estimate_question_tokens，参数在系统配置里调）。"""
    from backend.api.ai_service import estimate_question_tokens
    return estimate_question_tokens(count, with_media=with_media)


def _ai_fail_detail(exc: Exception, prefix: str = "AI 生成失败") -> str:
    """把异常压成一句人话给前端：httpx 的超时异常 str() 是空的，直接用会显示成"AI 生成失败: "。"""
    try:
        from backend.api.ai_service import ai_error_brief
        reason = ai_error_brief(exc)
    except Exception:
        reason = " ".join(str(exc or "").split()) or type(exc).__name__
    return f"{prefix}：{reason}"


def _parse_ai_response(text: str) -> list[dict[str, Any]]:
    """解析 AI 返回的 JSON 试题列表（统一实现见 backend/question_parse）。

    保留本函数名：quick_quiz_router、含配图出题等多处按此名引用；内部委托给公共
    解析，避免同一份「快速三策略 + 8.2 容错层 + 题干选项剥离」在各入口反复漂移。
    """
    from backend.question_parse import parse_question_array
    return parse_question_array(text, scene="questions")


# ── 题库 CRUD ──


# ── 题库筛选/排序的唯一口径（列表、导出、计数共用） ──

def _build_question_where(
    *,
    type: str | None = None,
    keyword: str | None = None,
    creator: str | None = None,
    difficulty: str | None = None,
    subject: str | None = None,
    knowledge_points: str | None = None,
    kp_state: str | None = None,
    quality: str = "",
    status: str = "active",
    start_date: str = "",
    end_date: str = "",
) -> tuple[str, list[Any]]:
    """题库筛选条件的唯一构造口径：列表、导出、计数全部走这里。

    导出接口如果自己拼 SQL，最容易出现"列表 37 道、导出 41 道"的口径漂移。
    """
    status_filter = (status or "active").strip().lower()
    if status_filter not in ("active", "deleted", "all"):
        raise HTTPException(status_code=400, detail="status 只能是 active / deleted / all")

    conditions, params = [], []
    if status_filter != "all":
        conditions.append("q.status = ?")
        params.append(status_filter)

    if type:
        conditions.append("q.type = ?")
        params.append(type)
    if keyword:
        # Q11: 转义 LIKE 通配符, 用户输入 % 或 _ 时按字面量搜索
        conditions.append("(q.question_text LIKE ? ESCAPE '!' OR q.knowledge_points LIKE ? ESCAPE '!')")
        kw = f"%{_esc_like(keyword)}%"
        params.extend([kw, kw])
    if creator:
        conditions.append("q.creator_username = ?")
        params.append(creator)
    if difficulty:
        conditions.append("q.difficulty = ?")
        params.append(difficulty)
    if subject:
        conditions.append("q.subject = ?")
        params.append(subject)
    if knowledge_points:
        from backend.question_select import split_tags
        kps = split_tags(knowledge_points)
        if kps:
            conditions.append(
                "(" + " OR ".join("q.knowledge_points LIKE ? ESCAPE '!'" for _ in kps) + ")"
            )
            params.extend(f"%{_esc_like(kp)}%" for kp in kps)
    if kp_state in ("none", "tagged"):
        conditions.append(f"{_kp_blank_sql('q')} {'=' if kp_state == 'none' else '<>'} ''")
    if quality:
        # 与统计页 quality 口径逐项对齐：统计页是 json.loads 后判空，这里用 JSON1 函数
        # 表达同一语义（空串 / JSON null / 空数组 / 非法 JSON 都算"无配图"）。
        _media_empty = (
            "(q.media_files IS NULL OR TRIM(q.media_files) = '' OR ("
            "CASE WHEN json_valid(q.media_files) = 0 THEN 1 "
            "WHEN json_type(q.media_files) = 'null' THEN 1 "
            "WHEN json_type(q.media_files) = 'array' THEN json_array_length(q.media_files) = 0 "
            "ELSE 0 END) = 1)"
        )
        _no_media = "COALESCE(q.has_svg, 0) = 0 AND " + _media_empty
        _has_placeholders = (
            "(q.media_placeholders IS NOT NULL AND "
            "CASE WHEN json_valid(q.media_placeholders) = 0 THEN 0 "
            "WHEN json_type(q.media_placeholders) = 'null' THEN 0 "
            "WHEN json_type(q.media_placeholders) = 'array' THEN json_array_length(q.media_placeholders) > 0 "
            "ELSE 1 END = 1)"
        )
        quality_map = {
            "no_explanation": "TRIM(COALESCE(q.explanation, '')) = ''",
            "no_media": _no_media,
            "pending_media": _no_media + " AND " + _has_placeholders,
        }
        if quality not in quality_map:
            raise HTTPException(status_code=400, detail="quality 只能是 no_explanation / no_media / pending_media")
        conditions.append(f"({quality_map[quality]})")
    if start_date:
        try:
            datetime.strptime(start_date, "%Y-%m-%d")
        except ValueError:
            raise HTTPException(status_code=400, detail="开始日期格式应为 YYYY-MM-DD")
        conditions.append("q.created_at >= ?")
        params.append(f"{start_date} 00:00:00")
    if end_date:
        try:
            end_dt = datetime.strptime(end_date, "%Y-%m-%d") + timedelta(days=1)
        except ValueError:
            raise HTTPException(status_code=400, detail="结束日期格式应为 YYYY-MM-DD")
        conditions.append("q.created_at < ?")
        params.append(end_dt.strftime("%Y-%m-%d 00:00:00"))

    # status=all 且没别的筛选时不能留空 WHERE
    return (" AND ".join(conditions) or "1=1"), params


def _question_sort_sql(sort: str | None, order: str | None) -> str:
    """排序字段白名单：拼进 SQL 的只有下面四个常量表达式。"""
    sort_map = {
        "created_at": "q.created_at",
        "updated_at": "q.updated_at",
        "id": "q.id",
        # 难度按 easy < medium < hard 的语义排，而不是按字母
        "difficulty": (
            "CASE q.difficulty WHEN 'easy' THEN 1 WHEN 'medium' THEN 2 "
            "WHEN 'hard' THEN 3 ELSE 4 END"
        ),
    }
    sort_by = (sort or "created_at").strip().lower()
    if sort_by not in sort_map:
        raise HTTPException(status_code=400, detail="sort 只能是 created_at / updated_at / id / difficulty")
    order_by = (order or "desc").strip().lower()
    if order_by not in ("asc", "desc"):
        raise HTTPException(status_code=400, detail="order 只能是 asc / desc")
    direction = order_by.upper()
    order_sql = f"{sort_map[sort_by]} {direction}"
    # created_at 只到秒：同批 AI 生成的题时间戳完全相同，必须用 id 兜底，
    # 否则 OFFSET 翻页在并列值上的顺序不稳定，会重复或漏题
    if sort_by != "id":
        order_sql += " , q.id DESC"
    return order_sql


def _parse_question_rows(rows: list[dict[str, Any]]) -> None:
    """把数据库行的 JSON 字段解析成前端/导出需要的结构（列表与导出共用）。"""
    for row in rows:
        for field in ["options", "media_placeholders", "media_files"]:
            val = row.get(field)
            if val:
                try:
                    parsed = json.loads(val)
                    row[field] = parsed if isinstance(parsed, (dict, list)) else val
                except (json.JSONDecodeError, TypeError):
                    pass
            elif field == "options":
                row[field] = None
            else:
                row[field] = [] if field != "options" else None
        _hydrate_media_state(row)


@router.get("")
def list_questions(
    request: Request,
    type: str = Query(None, description="筛选题型"),
    keyword: str = Query(None, description="关键词搜索(题目/知识点)"),
    creator: str = Query(None, description="筛选创建者"),
    difficulty: str = Query(None, description="筛选难度"),
    subject: str = Query(None, description="筛选学科"),
    knowledge_points: str = Query(None, description="筛选知识点（多个用逗号/顿号分隔）"),
    kp_state: str = Query(None, description="筛选知识点标注状态：none=未标注、tagged=已标注"),
    quality: str = Query("", description="质量筛选：no_explanation=缺解析 / no_media=缺配图 / pending_media=待配图"),
    status: str = Query("active", description="筛选状态：active=在用（默认）、deleted=回收站、all=全部"),
    start_date: str = Query("", description="开始日期 YYYY-MM-DD"),
    end_date: str = Query("", description="结束日期 YYYY-MM-DD"),
    sort: str = Query("created_at", description="排序字段：created_at|updated_at|id|difficulty"),
    order: str = Query("desc", description="排序方向：asc|desc"),
    include_refs: int = Query(0, ge=0, le=1, description="1=附带每道题被考试/练习引用的次数"),
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=100),
):
    """查询题库列表（支持筛选、搜索、分页）"""
    user = get_current_user(request)
    username = user["username"]
    role = user.get("role", 2)

    # 学生只能查看（后续阶段学生可见范围会有更细控制）
    # 目前教师和管理员可管理题库，学生不可见（等考试功能上线后学生通过考试看到题目）
    if role == 2:  # student
        raise HTTPException(status_code=403, detail="学生无权访问题库")

    where, params = _build_question_where(
        type=type, keyword=keyword, creator=creator, difficulty=difficulty,
        subject=subject, knowledge_points=knowledge_points, kp_state=kp_state,
        quality=quality, status=status, start_date=start_date, end_date=end_date,
    )

    # 统计总数
    count_row = execute_query_one(f"SELECT COUNT(*) as total FROM question_bank q WHERE {where}", tuple(params))
    total = count_row["total"] if count_row else 0

    order_sql = _question_sort_sql(sort, order)

    # 分页查询
    offset = (page - 1) * page_size
    rows = execute_query(
        f"""SELECT q.* FROM question_bank q
            WHERE {where}
            ORDER BY {order_sql}
            LIMIT ? OFFSET ?""",
        tuple(params) + (page_size, offset),
    )

    _parse_question_rows(rows)

    # 被考试/练习引用的次数：前端据此在删除前就给出"正在使用"的信号，
    # 不用等到点了删除被 409 弹回来。一次查询覆盖整页，不逐条查。
    if include_refs and rows:
        refs = _questions_refs_map([int(r["id"]) for r in rows])
        for row in rows:
            exam_refs, practice_refs = refs.get(int(row["id"]), ([], []))
            row["ref_count"] = len(exam_refs) + len(practice_refs)
            # 明细一起返回：前端把引用数字做成可点的 popover，直接跳到考试/练习。
            # 数据本来就在这两条查询里，不增加查询次数。
            row["refs"] = {
                "exams": [{k: v for k, v in r.items() if k != "question_id"} for r in exam_refs],
                "practices": [{k: v for k, v in r.items() if k != "question_id"} for r in practice_refs],
            }

    return {
        "questions": rows,
        "total": total,
        "page": page,
        "page_size": page_size,
    }


# ── 题目导出（Word） ──

# 含图导出要逐张栅格化 SVG/读图，体积和耗时都随题数线性涨：
# 实测 300 道含图题约 29 秒 / 64MB，所以含图场景单独收紧上限。
MAX_EXPORT_ROWS_NO_IMAGE = 2000
MAX_EXPORT_ROWS_WITH_IMAGE = 300


class QuestionExportFilters(BaseModel):
    """与列表筛选同名同义；导出只允许在用题目，因此不含 status。"""
    type: str | None = None
    keyword: str | None = None
    creator: str | None = None
    difficulty: str | None = None
    subject: str | None = None
    knowledge_points: str | None = None
    kp_state: str | None = None
    quality: str = ""
    start_date: str = ""
    end_date: str = ""


class QuestionExportRequest(BaseModel):
    scope: Literal["filtered", "ids"] = "filtered"
    ids: list[int] = Field(default_factory=list, max_length=5000)
    filters: QuestionExportFilters = Field(default_factory=QuestionExportFilters)
    sort: str = "created_at"
    order: str = "desc"
    layout: Literal["paper", "teacher", "detail"] = "paper"
    include_answer: bool = True
    include_explanation: bool = True
    answer_position: Literal["inline", "end", "none"] = "inline"
    include_images: bool = True
    include_meta: bool = False
    include_student_info: bool = False
    include_filter_summary: bool = True
    title: str = Field("", max_length=100)


def _clip_text(text: str, limit: int) -> str:
    text = str(text or "").strip()
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _question_export_summary(req: QuestionExportRequest, count: int) -> str:
    """文档标题下的筛选摘要：文件发出去后仍知道是按什么条件导的。"""
    from backend.question_labels import question_type_label

    f = req.filters
    parts: list[str] = []
    if req.scope == "ids":
        parts.append("手动选择")
    else:
        if f.subject:
            parts.append(f"学科：{f.subject}")
        if f.type:
            parts.append(f"题型：{question_type_label(f.type) or f.type}")
        diff_labels = {"easy": "简单", "medium": "中等", "hard": "困难"}
        if f.difficulty:
            parts.append(f"难度：{diff_labels.get(f.difficulty, f.difficulty)}")
        if f.knowledge_points:
            parts.append(f"知识点：{_clip_text(f.knowledge_points, 40)}")
        if f.keyword:
            parts.append(f"关键词：{_clip_text(f.keyword, 30)}")
        if f.creator:
            parts.append(f"创建人：{f.creator}")
        if f.kp_state:
            parts.append("知识点：" + ("未标注" if f.kp_state == "none" else "已标注"))
        if f.quality:
            qlabels = {"no_explanation": "缺解析", "no_media": "缺配图", "pending_media": "待配图"}
            parts.append("质量：" + qlabels.get(f.quality, f.quality))
        if f.start_date or f.end_date:
            parts.append(f"日期：{f.start_date or '…'} ~ {f.end_date or '…'}")
    parts.append(f"共 {count} 道")
    parts.append(f"导出时间：{datetime.now().strftime('%Y-%m-%d %H:%M')}")
    return " ｜ ".join(parts)


def _export_filename(req: QuestionExportRequest) -> str:
    """文件名：题库导出_学科_题型_时间.docx（URL 编码，兼容中文）。"""
    from urllib.parse import quote
    from backend.question_labels import question_type_label

    parts = ["题库导出"]
    if req.scope == "ids":
        parts.append("已选")
    else:
        if req.filters.subject:
            parts.append(req.filters.subject)
        if req.filters.type:
            parts.append(question_type_label(req.filters.type) or req.filters.type)
    # 文件名带版式：教师版含答案，发出去之前一眼能看出不能直接给学生
    if req.layout == "teacher":
        parts.append("教师版")
    elif req.layout == "detail":
        parts.append("题库清单")
    parts.append(datetime.now().strftime("%Y%m%d_%H%M"))
    raw = re.sub(r'[\\/:*?"<>|\r\n]+', "_", "_".join(parts) + ".docx")
    return quote(raw, safe="")


@router.post("/export/docx", summary="导出题目为 Word 文档")
def export_questions_docx(req: QuestionExportRequest, request: Request):
    """按当前筛选或手动勾选导出 Word。

    与列表共用 _build_question_where / _question_sort_sql：
    导出数量必须与列表 total 完全一致，避免"列表 37、导出 41"。
    """
    user = get_current_user(request)
    role = user.get("role", 2)
    if role not in (0, 1):
        raise HTTPException(status_code=403, detail="权限不足：需要教师或管理员权限")

    max_rows = MAX_EXPORT_ROWS_WITH_IMAGE if req.include_images else MAX_EXPORT_ROWS_NO_IMAGE
    limit_hint = f"单次最多导出 {max_rows} 道题"
    limit_hint += "（含配图），可关闭配图后导出更多" if req.include_images else "，请缩小筛选范围"

    if req.scope == "ids":
        ids: list[int] = []
        for raw_id in req.ids:
            try:
                qid = int(raw_id)
            except (TypeError, ValueError):
                continue
            if qid > 0 and qid not in ids:
                ids.append(qid)
        if not ids:
            raise HTTPException(status_code=400, detail="没有勾选任何题目")
        if len(ids) > max_rows:
            raise HTTPException(status_code=400, detail=limit_hint)

        # json_each 用单个参数承载任意数量的 id，避开 SQLite 变量数上限
        where = "q.status = 'active' AND q.id IN (SELECT value FROM json_each(?))"
        params: list[Any] = [json.dumps(ids)]
        count_row = execute_query_one(
            f"SELECT COUNT(*) as total FROM question_bank q WHERE {where}", (params[0],)
        )
        total = count_row["total"] if count_row else 0
    else:
        f = req.filters
        where, params = _build_question_where(
            type=f.type, keyword=f.keyword, creator=f.creator, difficulty=f.difficulty,
            subject=f.subject, knowledge_points=f.knowledge_points, kp_state=f.kp_state,
            quality=f.quality, status="active", start_date=f.start_date, end_date=f.end_date,
        )
        count_row = execute_query_one(
            f"SELECT COUNT(*) as total FROM question_bank q WHERE {where}", tuple(params)
        )
        total = count_row["total"] if count_row else 0
        if total > max_rows:
            raise HTTPException(status_code=400, detail=limit_hint)

    if total == 0:
        raise HTTPException(status_code=400, detail="没有符合条件的题目")

    order_sql = _question_sort_sql(req.sort, req.order)
    rows = execute_query(
        f"SELECT q.* FROM question_bank q WHERE {where} ORDER BY {order_sql}",
        tuple(params),
    )
    _parse_question_rows(rows)
    if not rows:
        raise HTTPException(status_code=400, detail="没有符合条件的题目")

    summary = _question_export_summary(req, len(rows)) if req.include_filter_summary else ""

    try:
        from backend.question_export import build_question_docx
        buf = build_question_docx(
            rows,
            layout=req.layout,
            title=req.title.strip(),
            summary=summary,
            include_answer=req.include_answer,
            include_explanation=req.include_explanation,
            answer_position=req.answer_position,
            include_images=req.include_images,
            include_meta=req.include_meta,
            include_student_info=req.include_student_info,
        )
    except Exception as e:
        logger.error(f"题库导出 Word 失败: {e}")
        raise HTTPException(status_code=500, detail=f"生成 Word 文档失败: {e}")

    logger.info(
        f"题库导出: scope={req.scope} rows={len(rows)} layout={req.layout} "
        f"images={req.include_images} by={user.get('username', '')}"
    )
    filename = _export_filename(req)
    return StreamingResponse(
        buf,
        media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        headers={
            "Content-Disposition": f"attachment; filename*=UTF-8''{filename}",
            "Access-Control-Expose-Headers": "Content-Disposition",
        },
    )


def _question_analytics_meta() -> dict[str, Any]:
    """题库统计页的筛选元数据（学科/创建者/题型/时间范围）。"""
    from backend.question_select import subject_family
    from backend.database import execute_query_dict as main_query_dict

    subject_rows = execute_query(
        "SELECT DISTINCT subject FROM question_bank WHERE status='active'"
    )
    subject_labels = []
    for r in subject_rows:
        raw = str((r or {}).get("subject") or "").strip()
        if raw.isdigit():
            raw = ""
        fam = subject_family(raw)
        label = "信息科技" if fam == "信息" else (fam or "未分类")
        if label not in subject_labels:
            subject_labels.append(label)

    creator_rows = execute_query(
        "SELECT creator_username, MAX(COALESCE(creator_name,'')) AS creator_name, COUNT(*) AS cnt "
        "FROM question_bank WHERE status='active' GROUP BY creator_username"
    )
    usernames = [str(r.get("creator_username") or "") for r in creator_rows if r.get("creator_username")]
    names: dict[str, str] = {}
    roles: dict[str, int] = {}
    if usernames:
        ph = ",".join("?" for _ in usernames)
        for u in main_query_dict(
            f"SELECT username, COALESCE(NULLIF(name,''), username) AS display_name, role "
            f"FROM users WHERE username IN ({ph})",
            tuple(usernames),
        ):
            names[str(u["username"])] = str(u.get("display_name") or u["username"])
            try:
                roles[str(u["username"])] = int(u.get("role") or 0)
            except (TypeError, ValueError):
                roles[str(u["username"])] = 2
    creators = [
        {
            "username": str(r.get("creator_username") or ""),
            "name": names.get(str(r.get("creator_username") or ""))
                    or str(r.get("creator_name") or r.get("creator_username") or ""),
            "role": roles.get(str(r.get("creator_username") or ""), 2),
            "count": int(r.get("cnt") or 0),
        }
        for r in creator_rows
    ]
    creators.sort(key=lambda x: (-x["count"], x["name"]))

    type_rows = execute_query(
        "SELECT DISTINCT type FROM question_bank WHERE status='active'"
    )
    date_row = execute_query_one(
        "SELECT MIN(created_at) AS min_date, MAX(created_at) AS max_date "
        "FROM question_bank WHERE status='active'"
    ) or {}
    untagged_row = execute_query_one(
        f"SELECT COUNT(*) AS n FROM question_bank WHERE status='active' AND {_kp_blank_sql()} = ''"
    ) or {}
    return {
        "subjects": sorted(subject_labels),
        "creators": creators,
        "types": sorted(str(r.get("type") or "") for r in type_rows if r.get("type")),
        "min_date": str(date_row.get("min_date") or "")[:10],
        "max_date": str(date_row.get("max_date") or "")[:10],
        # 与列表 kp_state=none 同一口径：角标数字和点进去看到的"共 N 道题"永远对得上
        "untagged_count": int(untagged_row.get("n") or 0),
    }


@router.get("/analytics/meta", summary="题库统计筛选元数据")
def question_analytics_meta(request: Request):
    user = get_current_user(request)
    if user.get("role", 2) == 2:
        raise HTTPException(status_code=403, detail="学生无权访问题库统计")
    return _question_analytics_meta()


@router.get("/analytics", summary="题库统计分析")
def question_analytics(
    request: Request,
    subject: str = Query("", description="学科"),
    type: str = Query("", description="题型"),
    difficulty: str = Query("", description="难度"),
    creator: str = Query("", description="创建者用户名"),
    knowledge_points: str = Query("", description="知识点（多个用逗号/顿号分隔）"),
    kp_state: str = Query("", description="筛选知识点标注状态：none=未标注、tagged=已标注"),
    keyword: str = Query("", description="题干/知识点关键词"),
    start_date: str = Query("", description="开始日期 YYYY-MM-DD"),
    end_date: str = Query("", description="结束日期 YYYY-MM-DD"),
):
    """题库结构统计：题型、难度、学科、知识点、创建者与质量检查。"""
    user = get_current_user(request)
    if user.get("role", 2) == 2:
        raise HTTPException(status_code=403, detail="学生无权访问题库统计")

    from backend.question_select import family_members, split_tags, subject_family, norm as norm_question
    from backend.subject_config import normalize_subject

    conds = ["status='active'"]
    params: list[Any] = []
    if subject:
        if subject == "未分类":
            # 统计侧把空学科（含历史脏数据里的纯数字 subject）归到"未分类"，
            # 筛选时必须按同一口径召回，否则点它会查出 0 道题。
            conds.append("(subject IS NULL OR TRIM(subject)='' OR subject GLOB '[0-9]*')")
        else:
            members = family_members(subject)
            if members:
                conds.append(f"subject IN ({','.join('?' for _ in members)})")
                params.extend(members)
            else:
                conds.append("subject=?")
                params.append(subject)
    if type:
        conds.append("type=?")
        params.append(type)
    if difficulty:
        conds.append("difficulty=?")
        params.append(difficulty)
    if creator:
        conds.append("creator_username=?")
        params.append(creator)
    if keyword:
        kw = f"%{_esc_like(keyword)}%"
        conds.append("(question_text LIKE ? ESCAPE '!' OR knowledge_points LIKE ? ESCAPE '!')")
        params.extend([kw, kw])
    if kp_state in ("none", "tagged"):
        conds.append(f"{_kp_blank_sql()} {'=' if kp_state == 'none' else '<>'} ''")
    if start_date:
        try:
            datetime.strptime(start_date, "%Y-%m-%d")
        except ValueError:
            raise HTTPException(status_code=400, detail="开始日期格式应为 YYYY-MM-DD")
        conds.append("created_at >= ?")
        params.append(f"{start_date} 00:00:00")
    if end_date:
        try:
            end_dt = datetime.strptime(end_date, "%Y-%m-%d") + timedelta(days=1)
        except ValueError:
            raise HTTPException(status_code=400, detail="结束日期格式应为 YYYY-MM-DD")
        conds.append("created_at < ?")
        params.append(end_dt.strftime("%Y-%m-%d 00:00:00"))

    rows = execute_query(
        "SELECT id, type, question_text, options, correct_answer, explanation, "
        "knowledge_points, subject, difficulty, creator_username, creator_name, "
        "source, has_svg, media_placeholders, media_files, created_at "
        f"FROM question_bank WHERE {' AND '.join(conds)}",
        tuple(params),
    )

    wanted_kps = {t.strip() for t in split_tags(knowledge_points) if t.strip()}
    if wanted_kps:
        rows = [
            row for row in rows
            if wanted_kps.intersection(set(split_tags(row.get("knowledge_points"))))
        ]
    total = len(rows)
    type_counts: dict[str, int] = {}
    difficulty_counts: dict[str, int] = {}
    subject_counts: dict[str, int] = {}
    creator_stats: dict[str, dict[str, Any]] = {}
    kp_counts: dict[str, int] = {}
    timeline_counts: dict[str, int] = {}
    quality = {
        "no_knowledge_point": 0, "no_explanation": 0, "no_media": 0,
        "pending_media": 0, "no_answer": 0, "option_issues": 0,
        "duplicate_groups": 0, "duplicate_questions": 0, "invalid_subject": 0,
    }
    with_kp = with_explanation = with_media = 0
    ai_count = manual_count = 0
    text_groups: dict[tuple[str, str, str], int] = {}

    def _json_value(v: Any) -> Any:
        if isinstance(v, str):
            try:
                return json.loads(v) if v else None
            except (json.JSONDecodeError, TypeError):
                return None
        return v

    for row in rows:
        qtype = str(row.get("type") or "unknown")
        type_counts[qtype] = type_counts.get(qtype, 0) + 1
        diff = str(row.get("difficulty") or "unknown")
        difficulty_counts[diff] = difficulty_counts.get(diff, 0) + 1

        raw_subject = str(row.get("subject") or "").strip()
        if raw_subject.isdigit():
            raw_subject = ""
        if not normalize_subject(raw_subject):
            quality["invalid_subject"] += 1
        fam = subject_family(raw_subject)
        subject_label = "信息科技" if fam == "信息" else (fam or "未分类")
        subject_counts[subject_label] = subject_counts.get(subject_label, 0) + 1

        creator = str(row.get("creator_username") or "unknown")
        cs = creator_stats.setdefault(creator, {
            "username": creator,
            "name": str(row.get("creator_name") or creator),
            "count": 0, "types": {}, "subjects": {},
            "last_created_at": "",
        })
        cs["count"] += 1
        cs["types"][qtype] = cs["types"].get(qtype, 0) + 1
        cs["subjects"][subject_label] = cs["subjects"].get(subject_label, 0) + 1
        created = str(row.get("created_at") or "")
        if created > cs["last_created_at"]:
            cs["last_created_at"] = created

        tags = {
            t.strip() for t in split_tags(row.get("knowledge_points"))
            if t.strip() and len(t.strip()) <= 50
        }
        if tags:
            with_kp += 1
            for tag in tags:
                kp_counts[tag] = kp_counts.get(tag, 0) + 1
        else:
            quality["no_knowledge_point"] += 1

        if str(row.get("explanation") or "").strip():
            with_explanation += 1
        else:
            quality["no_explanation"] += 1
        if not str(row.get("correct_answer") or "").strip():
            quality["no_answer"] += 1

        media = _json_value(row.get("media_files")) or []
        placeholders = _json_value(row.get("media_placeholders")) or []
        has_media = bool(int(row.get("has_svg") or 0)) or bool(media)
        if has_media:
            with_media += 1
        else:
            quality["no_media"] += 1
            if placeholders:
                quality["pending_media"] += 1

        if qtype in ("single", "multiple", "true_false"):
            options = _json_value(row.get("options"))
            if not isinstance(options, (dict, list)) or len(options) < 2:
                quality["option_issues"] += 1

        source = str(row.get("source") or "")
        if source == "ai":
            ai_count += 1
        elif source == "manual":
            manual_count += 1

        day = created[:10] if re.match(r"^\d{4}-\d{2}-\d{2}", created) else "unknown"
        timeline_counts[day] = timeline_counts.get(day, 0) + 1
        norm_text = norm_question(row.get("question_text"))
        if norm_text:
            key = (qtype, norm_text, str(row.get("correct_answer") or ""))
            text_groups[key] = text_groups.get(key, 0) + 1

    duplicate_groups = [n for n in text_groups.values() if n > 1]
    quality["duplicate_groups"] = len(duplicate_groups)
    quality["duplicate_questions"] = sum(n - 1 for n in duplicate_groups)

    def _pct(n: int) -> float:
        return round(n / total * 100, 1) if total else 0.0

    by_type = [
        {"type": k, "count": v, "percent": _pct(v)}
        for k, v in sorted(type_counts.items(), key=lambda kv: (-kv[1], kv[0]))
    ]
    by_difficulty = [
        {"difficulty": k, "count": v, "percent": _pct(v)}
        for k, v in sorted(difficulty_counts.items(), key=lambda kv: (-kv[1], kv[0]))
    ]
    by_subject = [
        {"subject": k, "count": v, "percent": _pct(v)}
        for k, v in sorted(subject_counts.items(), key=lambda kv: (-kv[1], kv[0]))
    ]
    kp_sorted = sorted(kp_counts.items(), key=lambda kv: (-kv[1], kv[0]))
    knowledge_points = [
        {"name": k, "count": v, "percent": _pct(v)}
        for k, v in kp_sorted[:300]
    ]
    by_creator = sorted(
        creator_stats.values(),
        key=lambda x: (-x["count"], x["name"], x["username"]),
    )
    timeline = [
        {"date": k, "count": v}
        for k, v in sorted(timeline_counts.items())
    ]
    meta = _question_analytics_meta()
    name_by_user = {c["username"]: c["name"] for c in meta.get("creators", [])}
    role_by_user = {c["username"]: int(c.get("role", 2)) for c in meta.get("creators", [])}
    non_teacher_created = 0
    for c in by_creator:
        c["name"] = name_by_user.get(c["username"], c["name"])
        c["role"] = role_by_user.get(c["username"], 2)
        if c["role"] not in (0, 1):
            non_teacher_created += int(c["count"] or 0)
    quality["non_teacher_created"] = non_teacher_created

    return {
        "summary": {
            "total": total,
            "type_count": len(type_counts),
            "knowledge_point_count": len(kp_counts),
            "creator_count": len(creator_stats),
            "with_knowledge_point": with_kp,
            "knowledge_point_coverage": _pct(with_kp),
            "with_explanation": with_explanation,
            "with_media": with_media,
            "media_coverage": _pct(with_media),
            "ai_count": ai_count,
            "manual_count": manual_count,
            "non_teacher_created": non_teacher_created,
            "invalid_subject": quality["invalid_subject"],
        },
        "by_type": by_type,
        "by_difficulty": by_difficulty,
        "by_subject": by_subject,
        "by_creator": by_creator,
        "knowledge_points": knowledge_points,
        "knowledge_point_total": len(kp_counts),
        "timeline": timeline,
        "quality": quality,
        "meta": meta,
    }


@router.get("/creator-audit", summary="题库创建者归属审计")
async def question_creator_audit(
    request: Request,
    creator: str = Query("", description="查看指定创建者的题目"),
):
    """管理员查看创建者当前角色与异常归属；可按创建者展开题目。"""
    user = get_current_user(request)
    if user.get("role", 2) != 0:
        raise HTTPException(status_code=403, detail="仅管理员可查看创建者审计")

    from backend.database import execute_query_dict as main_query_dict
    meta = _question_analytics_meta()
    anomalies = [c for c in meta.get("creators", []) if int(c.get("role", 2)) not in (0, 1)]
    targets = [
        {"username": r["username"], "name": r["display_name"] or r["username"],
         "role": int(r["role"] or 0)}
        for r in main_query_dict(
            "SELECT username, COALESCE(NULLIF(name,''), username) AS display_name, role "
            "FROM users WHERE role IN (0,1) AND IFNULL(status,'active')='active' "
            "ORDER BY role, username"
        )
    ]
    questions = []
    if creator:
        questions = execute_query(
            "SELECT id, type, subject, status, created_at, substr(question_text,1,120) AS question_text "
            "FROM question_bank WHERE creator_username=? ORDER BY id DESC",
            (creator,),
        )
    return {
        "creators": meta.get("creators", []),
        "anomalies": anomalies,
        "targets": targets,
        "questions": questions,
    }


def _assert_admin_operator(user: dict, action: str = "操作") -> None:
    if user.get("role", 2) != 0:
        raise HTTPException(status_code=403, detail=f"仅管理员可{action}题库创建者归属")


def _audit_question_scope(from_username: str, question_ids: list[int] | None) -> list[dict]:
    conds = ["creator_username=?", "status='active'"]
    params: list[Any] = [from_username]
    if question_ids:
        ids = list(dict.fromkeys(int(x) for x in question_ids if int(x) > 0))[:1000]
        if not ids:
            return []
        conds.append(f"id IN ({','.join('?' for _ in ids)})")
        params.extend(ids)
    return execute_query(
        "SELECT id FROM question_bank WHERE " + " AND ".join(conds),
        tuple(params),
    )


@router.post("/creator-audit/transfer", summary="转移题库题目归属")
async def transfer_question_creator(req: CreatorTransferRequest, request: Request):
    """管理员把某创建者的有效题目转移给教师/管理员，并留痕。"""
    user = get_current_user(request)
    _assert_admin_operator(user, "转移")
    from_username = req.from_username.strip()
    to_username = req.to_username.strip()
    if not from_username or not to_username:
        raise HTTPException(status_code=400, detail="请指定原创建者和目标创建者")
    if from_username == to_username:
        raise HTTPException(status_code=400, detail="原创建者和目标创建者不能相同")

    from backend.database import execute_query as main_query
    target = main_query(
        "SELECT name FROM users WHERE username=? AND role IN (0,1) "
        "AND IFNULL(status,'active')='active'",
        (to_username,),
    )
    if not target:
        raise HTTPException(status_code=400, detail="目标创建者不是有效的教师或管理员")
    target_name = str(target[0][0] or to_username)

    rows = _audit_question_scope(from_username, req.question_ids)
    ids = [int(r["id"]) for r in rows]
    if not ids:
        return {"success": True, "transferred": 0, "message": "没有需要转移的有效题目"}

    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    ph = ",".join("?" for _ in ids)
    execute_update(
        f"UPDATE question_bank SET creator_username=?, creator_name=?, updated_at=? "
        f"WHERE id IN ({ph}) AND status='active'",
        (to_username, target_name, now) + tuple(ids),
    )
    execute_insert(
        "INSERT INTO question_bank_audit "
        "(action, from_username, to_username, question_ids, affected_count, operator, created_at) "
        "VALUES ('transfer', ?, ?, ?, ?, ?, ?)",
        (from_username, to_username, ",".join(str(i) for i in ids), len(ids),
         user.get("username", ""), now),
    )
    logger.info(
        f"[题库审计] 管理员 {user.get('username')} 将 {from_username} 的 "
        f"{len(ids)} 道题转移给 {to_username}"
    )
    return {"success": True, "transferred": len(ids), "target": to_username}


@router.post("/creator-audit/archive", summary="归档异常创建者题目")
async def archive_question_creator(req: CreatorArchiveRequest, request: Request):
    """管理员归档某创建者的有效题目（逻辑删除，保留审计记录）。"""
    user = get_current_user(request)
    _assert_admin_operator(user, "归档")
    from_username = req.from_username.strip()
    if not from_username:
        raise HTTPException(status_code=400, detail="请指定原创建者")
    rows = _audit_question_scope(from_username, req.question_ids)
    ids = [int(r["id"]) for r in rows]
    if not ids:
        return {"success": True, "archived": 0, "message": "没有需要归档的有效题目"}

    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    ph = ",".join("?" for _ in ids)
    execute_update(
        f"UPDATE question_bank SET status='deleted', updated_at=? "
        f"WHERE id IN ({ph}) AND status='active'",
        (now,) + tuple(ids),
    )
    execute_insert(
        "INSERT INTO question_bank_audit "
        "(action, from_username, to_username, question_ids, affected_count, operator, created_at) "
        "VALUES ('archive', ?, '', ?, ?, ?, ?)",
        (from_username, ",".join(str(i) for i in ids), len(ids),
         user.get("username", ""), now),
    )
    logger.info(f"[题库审计] 管理员 {user.get('username')} 归档 {from_username} 的 {len(ids)} 道题")
    return {"success": True, "archived": len(ids)}


def _media_upload_limits() -> tuple[int, int, int]:
    """(一批最多传几张, 单张字节上限, 长边像素上限)。配图面板据此切批与决定是否先压缩。"""
    def _int(key: str, default: int, lo: int, hi: int) -> int:
        try:
            val = int(get_config_value(key, default))
        except (TypeError, ValueError):
            val = default
        return max(lo, min(hi, val))

    max_batch = _int("MAX_MEDIA_UPLOAD_BATCH", 10, 1, 30)
    max_mb = _int("MAX_IMAGE_SIZE_MB", 5, 1, 200)
    max_edge = _int("MEDIA_UPLOAD_MAX_EDGE", 2400, 600, 6000)
    return max_batch, max_mb * 1024 * 1024, max_edge


@router.get("/media-upload-limits", summary="配图上传的一批张数与单张大小上限")
async def get_media_upload_limits(request: Request):
    """配图面板用：一次最多传几张、单张多大。

    与 `/extract-image-limits` 一样必须声明在 `/{question_id}` 之前。
    """
    get_current_user(request)
    max_batch, max_bytes, max_edge = _media_upload_limits()
    return {"max_batch": max_batch, "max_bytes": max_bytes,
            "max_mb": max_bytes // (1024 * 1024), "max_edge": max_edge}


@router.get("/extract-image-limits", summary="图片提取的张数/并发上限（前端据此渲染）")
async def get_extract_image_limits(request: Request):
    """把系统配置里的张数上限与并发路数下发给前端。

    token 预算（IMAGE_EXTRACT_MAX_TOKENS）不在这里下发：它是系统配置页的项，
    提取页不再重复暴露，避免两个地方都能改同一个值。

    必须声明在 `/{question_id}` **之前**：FastAPI 按声明顺序匹配，
    先命中 `/{question_id}` 时这条字面路径会被当成 int 解析而报 422。
    """
    get_current_user(request)          # 登录即可，值本身不敏感
    max_images, concurrency = _extract_image_limits()
    return {"max_images": max_images, "concurrency": concurrency}


@router.get("/{question_id}")
async def get_question(question_id: int, request: Request):
    """获取单道试题详情（含参考答案与解析, 学生不可访问）"""
    user = get_current_user(request)
    if user.get("role", 2) == 2:
        # 列表端点已禁止学生, 详情不校验就会被连续 id 枚举出整库答案(Q1)
        raise HTTPException(status_code=403, detail="学生无权访问题库")

    row = execute_query_one("SELECT * FROM question_bank WHERE id = ?", (question_id,))
    if not row:
        raise HTTPException(status_code=404, detail="试题不存在")

    for field in ["options", "media_placeholders", "media_files"]:
        val = row.get(field)
        if val:
            try:
                parsed = json.loads(val)
                row[field] = parsed if isinstance(parsed, (dict, list)) else val
            except (json.JSONDecodeError, TypeError):
                pass
        elif field == "options":
            row[field] = None
        else:
            row[field] = []
    _hydrate_media_state(row)

    return row


def _prune_dead_image_refs(value: str, question_id: int) -> tuple[str, int]:
    """去掉正文里指向「已经不存在的本题配图」的 Markdown 图片语法，返回 (清洗后的文本, 去掉的条数)。

    典型场景：在配图面板删掉一张历史内嵌图后，编辑弹窗里的题干文案还是旧的，
    老师直接点保存就会把已经删掉的引用写回去 —— 卷面上留下永远点不亮的破图。
    只动 /api/files/question_media/ 前缀（我们自己发的图），其它外链一律原样保留。
    """
    if not value or "![" not in value:
        return value, 0
    urls = {m.group(1) for m in _INLINE_IMG_RE.finditer(value)}
    dead: set[str] = set()
    for url in urls:
        # 先按本题目录找，再按 URL 自带的 id 找：教师把别的题/共享素材的图写进正文时，
        # 文件其实存在，不能当死引用删掉
        found = resolve_media_path(url, question_id) or resolve_media_path(url, None)
        if not found or not found.exists():
            dead.add(url)
    if not dead:
        return value, 0
    return _drop_inline_refs(value, dead), len(dead)


@router.put("/{question_id}")
async def update_question(question_id: int, req: QuestionUpdate, request: Request):
    """更新试题（仅创建者和管理员可操作）"""
    user = get_current_user(request)
    username = user["username"]
    role = user.get("role", 2)

    row = execute_query_one("SELECT * FROM question_bank WHERE id = ?", (question_id,))
    if not row:
        raise HTTPException(status_code=404, detail="试题不存在")

    # 权限：管理员可编辑全部，教师只能编辑自己的
    if role != 0 and row["creator_username"] != username:
        raise HTTPException(status_code=403, detail="只能编辑自己创建的试题")

    provided = set(req.model_fields_set)
    if not provided:
        raise HTTPException(status_code=400, detail="没有需要更新的字段")

    if "type" in provided and req.type not in QUESTION_TYPE_MAP:
        raise HTTPException(status_code=400, detail=f"未知题型: {req.type}")
    if "difficulty" in provided and req.difficulty not in ("easy", "medium", "hard"):
        raise HTTPException(status_code=400, detail=f"未知难度: {req.difficulty}")
    if "subject" in provided:
        req.subject = _question_subject(req.subject or "")

    def _options_to_str(val: Any) -> str:
        # Q8: 显式传 options=null/"" 表示清空选项(旧实现 if val is not None + 前端 if(optionsStr) 双重导致清不掉)
        if val is None:
            return ""
        if isinstance(val, (dict, list)):
            return json.dumps(val, ensure_ascii=False)
        text = str(val).strip()
        if not text:
            return ""
        try:
            json.loads(text)
        except json.JSONDecodeError:
            raise HTTPException(status_code=400, detail="options 必须是合法的 JSON 字符串")
        return text

    opts_str = _options_to_str(req.options) if "options" in provided else (row.get("options") or "")

    # 保存前清掉指向已删除配图的死引用（见 _prune_dead_image_refs）
    pruned_fields: list[str] = []
    for field in ("question_text", "correct_answer", "explanation"):
        if field not in provided:
            continue
        val = getattr(req, field, None)
        if isinstance(val, str) and val:
            cleaned, dropped = _prune_dead_image_refs(val, question_id)
            if dropped:
                setattr(req, field, cleaned)
                pruned_fields.append(field)
    if "options" in provided and opts_str:
        try:
            opts_obj = json.loads(opts_str)
        except (TypeError, ValueError):
            opts_obj = None
        if isinstance(opts_obj, dict):
            dropped_total = 0
            new_opts: dict[str, Any] = {}
            for k, v in opts_obj.items():
                if isinstance(v, str) and v:
                    cleaned_opt, dropped_opt = _prune_dead_image_refs(v, question_id)
                    dropped_total += dropped_opt
                    new_opts[k] = cleaned_opt
                else:
                    new_opts[k] = v
            if dropped_total:
                opts_str = json.dumps(new_opts, ensure_ascii=False)
                pruned_fields.append("options")

    # 校验合并后的最终状态, 避免保存出"永远判错"的题（M1: 与 import 共用同一校验）
    final_type = req.type if "type" in provided else (row.get("type") or "single")
    final_ans = (req.correct_answer if "correct_answer" in provided else row.get("correct_answer")) or ""
    _validate_question_state(final_type, opts_str, final_ans,
                             require_answer="correct_answer" in provided)

    updates, params = [], []
    for field in ("question_text", "options", "correct_answer", "explanation",
                  "knowledge_points", "difficulty", "type", "subject", "rubric"):
        if field not in provided:
            continue
        if field == "options":
            updates.append("options = ?")
            params.append(opts_str)
            continue
        val = getattr(req, field, None)
        if field == "question_text" and not str(val or "").strip():
            raise HTTPException(status_code=400, detail="题干不能为空")
        updates.append(f"{field} = ?")
        params.append(val)

    updates.append("updated_at = ?")
    params.append(datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
    params.append(question_id)

    execute_update(
        f"UPDATE question_bank SET {', '.join(updates)} WHERE id = ?",
        tuple(params),
    )

    # 题库审计: 关键字段变更留痕, 误改时可以从日志里回查原值(避免"改完找不回")
    _audit_fields = ("question_text", "correct_answer", "type", "options", "subject", "difficulty", "explanation")
    changes = {}
    for field in _audit_fields:
        if field not in provided:
            continue
        old_val = str(row.get(field) or "")
        new_val = str(opts_str if field == "options" else (getattr(req, field, None) or ""))
        if old_val != new_val:
            changes[field] = {"from": old_val[:200], "to": new_val[:200]}
    if changes:
        logger.info("题库变更 id=%s by=%s: %s" % (question_id, username, json.dumps(changes, ensure_ascii=False)))

    # 该题正被哪些活动使用: 修改会立即影响未开始的考试/练习, 给教师明确提示
    try:
        exam_refs, practice_refs = _question_refs(question_id)
    except Exception as ref_err:
        logger.warning(f"查询试题引用失败 (id={question_id}): {ref_err}")
        exam_refs, practice_refs = [], []
    warnings = []
    if pruned_fields:
        warnings.append(
            "已自动移除指向被删除配图的图片引用（%s）；如需重新配图，请在「配图」页签里上传"
            % "、".join(pruned_fields)
        )
    if exam_refs or practice_refs:
        warnings.append("该题正被以下活动使用（%s），修改会立即生效于尚未作答的考试/练习" % _format_refs(exam_refs, practice_refs))
    if row.get("status") != "active":
        warnings.append("该题当前处于已删除状态, 本次修改不会让它自动重新出现在题库列表中")

    return {"message": "更新成功", "warnings": warnings}


@router.delete("/{question_id}")
async def delete_question(question_id: int, request: Request):
    """软删除试题（仅创建者和管理员可操作）"""
    user = get_current_user(request)
    username = user["username"]
    role = user.get("role", 2)

    row = execute_query_one("SELECT * FROM question_bank WHERE id = ?", (question_id,))
    if not row:
        raise HTTPException(status_code=404, detail="试题不存在")

    if role != 0 and row["creator_username"] != username:
        raise HTTPException(status_code=403, detail="只能删除自己创建的试题")

    # Q2: 题库与 practice_* 同在 questions.db, 统一走 _question_refs
    #     (旧实现去主库查同名空表 + except pass, 保护恒失效)
    exam_refs, practice_refs = _question_refs(question_id)
    if exam_refs or practice_refs:
        # Q11: 被占用用 409 表达, 不再返回 HTTP 200 + status="error"
        raise HTTPException(
            status_code=409,
            detail="该试题正在被使用中，无法删除。请先在相关活动中移除该题后再试。（%s）"
                   % _format_refs(exam_refs, practice_refs),
        )

    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    logger.info(
        "题目软删 id=%s by=%s: 题型=%s 答案=%s 题干=%s"
        % (question_id, username, row.get("type"), str(row.get("correct_answer"))[:40],
           str(row.get("question_text"))[:60].replace("\n", " "))
    )
    execute_update(
        "UPDATE question_bank SET status = 'deleted', updated_at = ? WHERE id = ?",
        (now, question_id),
    )

    # Q6: 配图目录归档而非物理删除, 保证以后"恢复题目"不会丢图
    _archive_media_dir(question_id)

    return {"message": "删除成功"}


class BatchDeleteRequest(BaseModel):
    """批量删除试题请求（试题管理页多选批量删除）"""
    ids: list[int]


def _questions_refs_map(ids: list[int]) -> dict[int, tuple[list, list]]:
    """批量查引用：一次拿到每道题各自被哪些考试/同步练习引用。

    判定口径与单题删除的 _question_refs 完全一致，只是把 2N 次查询压成 2 次
    —— 勾选几十上百道题时，逐题查引用会让接口明显变慢。
    """
    ph = ",".join("?" for _ in ids)
    params = tuple(ids)
    exam_rows = execute_query(
        f"""SELECT DISTINCT eq.question_id, e.id, e.title, e.status, e.creator_username
            FROM exams e
            JOIN exam_questions eq ON eq.exam_id = e.id
            WHERE eq.question_id IN ({ph})""",
        params,
    )
    prac_rows = execute_query(
        f"""SELECT DISTINCT psq.question_id, ps.id, ps.title, ps.status, ps.creator_username
            FROM practice_sessions ps
            JOIN practice_session_questions psq ON psq.session_id = ps.id
            WHERE psq.question_id IN ({ph})""",
        params,
    )
    refs: dict[int, tuple[list, list]] = {qid: ([], []) for qid in ids}
    for row in exam_rows or []:
        qid = int(row["question_id"])
        if qid in refs:
            refs[qid][0].append({k: v for k, v in row.items() if k != "question_id"})
    for row in prac_rows or []:
        qid = int(row["question_id"])
        if qid in refs:
            refs[qid][1].append({k: v for k, v in row.items() if k != "question_id"})
    return refs


@router.post("/batch-delete", summary="批量删除试题(多选, 软删除)")
async def batch_delete_questions(req: BatchDeleteRequest, request: Request):
    """多选批量删除题库试题，规则与单题删除完全一致：

      1. 只有创建者本人和管理员能删（教师删别人创建的题会被跳过）；
      2. 被考试/同步练习引用的题不删（"正在使用中"保护和单删同口径）。

    批量场景里"整批回滚"的体验最差：勾了 50 道、只因 1 道被引用就一道都删不掉。
    因此逐条判定，能删的全删，不能删的把原因结构化返回（kind + 活动名），
    由前端按语种汇总提示，不在这里拼中文句子。
    """
    user = get_current_user(request)
    username = user["username"]
    role = user.get("role", 2)
    if not can_manage_html_files(username):
        raise HTTPException(status_code=403, detail="权限不足：需要教师或管理员权限")

    ids = list(dict.fromkeys(int(x) for x in (req.ids or []) if int(x) > 0))
    if not ids:
        raise HTTPException(status_code=400, detail="请先勾选要删除的试题")
    if len(ids) > 500:
        # 既是 SQLite 变量上限的保护，也防一次误删几千道（一屏 50 条，500 已够用）
        raise HTTPException(status_code=400, detail="一次最多删除 500 道试题，请分批操作")

    idph = ",".join("?" for _ in ids)
    rows = {
        int(r["id"]): r for r in (execute_query(
            f"SELECT id, creator_username, status, type, question_text, correct_answer "
            f"FROM question_bank WHERE id IN ({idph})",
            tuple(ids),
        ) or [])
    }
    refs_map = _questions_refs_map(ids)

    deletable: list[int] = []
    skipped: list[dict[str, Any]] = []
    for qid in ids:
        row = rows.get(qid)
        if not row:
            skipped.append({"id": qid, "kind": "not_found"})
            continue
        if (row.get("status") or "active") != "active":
            skipped.append({"id": qid, "kind": "already_deleted"})
            continue
        if role != 0 and (row.get("creator_username") or "") != username:
            skipped.append({"id": qid, "kind": "not_owner"})
            continue
        exam_refs, practice_refs = refs_map.get(qid, ([], []))
        if exam_refs or practice_refs:
            skipped.append({
                "id": qid,
                "kind": "in_use",
                "exams": [str(r.get("title") or r.get("id")) for r in exam_refs],
                "practices": [str(r.get("title") or r.get("id")) for r in practice_refs],
            })
            continue
        deletable.append(qid)

    if deletable:
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        delph = ",".join("?" for _ in deletable)
        execute_update(
            f"UPDATE question_bank SET status = 'deleted', updated_at = ? "
            f"WHERE id IN ({delph}) AND status = 'active'",
            (now,) + tuple(deletable),
        )
        for qid in deletable:
            row = rows[qid]
            logger.info(
                "题目软删 id=%s by=%s(批量): 题型=%s 答案=%s 题干=%s"
                % (qid, username, row.get("type"), str(row.get("correct_answer"))[:40],
                   str(row.get("question_text"))[:60].replace("\n", " "))
            )
            # Q6: 配图目录归档而非物理删除, 保证以后"恢复题目"不会丢图
            _archive_media_dir(qid)

    logger.info(f"[题库] 批量删除 by={username}: 已删 {len(deletable)} 道, 跳过 {len(skipped)} 道")
    return {"success": True, "deleted": len(deletable), "skipped": skipped}


# ══════════════════════════════════════════════════════════════
# 彻底删除（回收站 → 物理删除）
# ══════════════════════════════════════════════════════════════

class QuestionPurgeRequest(BaseModel):
    """彻底删除请求：必须显式确认，且只接受回收站里的题"""
    ids: list[int]
    confirm: bool = False


_PURGE_MAX = 200


def _wrong_book_refs(ids: list[int]) -> dict[int, dict[str, int]]:
    """错题本引用统计。

    wrong_book 只存 question_id 与学生的错答，题干/答案是运行时 JOIN 题库取的
    （见 wrong_book_router 的取题 SQL）。题目一旦被物理删除，学生的错题条目就变成
    空白条目 —— 这是真正的数据损失，必须拦，不能只提示。
    """
    out: dict[int, dict[str, int]] = {}
    if not ids:
        return out
    ph = ",".join("?" for _ in ids)
    try:
        from backend.database import execute_query_dict as main_query
        for r in main_query(
                f"""SELECT question_id, COUNT(*) AS n,
                           COUNT(DISTINCT student_username) AS students
                    FROM wrong_book WHERE question_id IN ({ph}) GROUP BY question_id""",
                tuple(ids)) or []:
            out[int(r["question_id"])] = {"entries": int(r["n"] or 0),
                                          "students": int(r["students"] or 0)}
    except Exception as e:
        logger.warning(f"[彻底删除] 错题本引用查询失败，本次按未知处理: {e}")
    return out


def _purge_impact(ids: list[int], username: str, role: int) -> list[dict[str, Any]]:
    """逐题算清"能不能删 + 删了会连带清掉什么"。

    预览与执行共用这一份判定：分叉两次实现，迟早会出现"预览说能删、点执行又被拒"，
    而老师是在预览的数字化下才按确认的。
    """
    idph = ",".join("?" for _ in ids)
    rows = {int(r["id"]): r for r in (execute_query(
        f"""SELECT id, type, subject, status, creator_username, question_text, updated_at
            FROM question_bank WHERE id IN ({idph})""", tuple(ids)) or [])}
    refs_map = _questions_refs_map(ids)
    wb = _wrong_book_refs(ids)
    edges = {int(r["question_id"]): int(r["n"]) for r in (execute_query(
        f"SELECT question_id, COUNT(*) AS n FROM question_kp_map WHERE question_id IN ({idph})"
        " GROUP BY question_id", tuple(ids)) or [])}

    empty_clean = {"kp_edges": 0, "live_files": 0, "archived_dirs": 0, "archived_files": 0}
    items: list[dict[str, Any]] = []
    for qid in ids:
        row = rows.get(qid)
        if not row:
            items.append({"id": qid, "title": "", "purgeable": False,
                          "blockers": [{"kind": "not_found"}], "cleanup": dict(empty_clean)})
            continue
        exam_refs, practice_refs = refs_map.get(qid, ([], []))
        blockers: list[dict[str, Any]] = []
        if (row.get("status") or "active") == "active":
            # 在用题请先走「删除」（软删进回收站），保留误删可恢复这条路
            blockers.append({"kind": "not_in_recycle_bin"})
        if role != 0 and (row.get("creator_username") or "") != username:
            blockers.append({"kind": "not_owner"})
        if exam_refs or practice_refs:
            blockers.append({
                "kind": "in_use",
                "exams": [str(r.get("title") or r.get("id")) for r in exam_refs],
                "practices": [str(r.get("title") or r.get("id")) for r in practice_refs],
            })
        w = wb.get(qid)
        if w:
            blockers.append({"kind": "in_wrong_book", **w})
        head = re.sub(r"\s+", " ", str(row.get("question_text") or "")).strip()
        items.append({
            "id": qid,
            "type": row.get("type"),
            "subject": row.get("subject") or "",
            "status": row.get("status") or "active",
            "creator_username": row.get("creator_username") or "",
            "updated_at": row.get("updated_at") or "",
            "title": head[:60],
            "purgeable": not blockers,
            "blockers": blockers,
            "cleanup": {"kp_edges": edges.get(qid, 0), **bank_media_footprint(qid)},
        })
    return items


def _purge_ids(raw_ids: list[int]) -> list[int]:
    ids = list(dict.fromkeys(int(x) for x in (raw_ids or []) if int(x) > 0))
    if not ids:
        raise HTTPException(status_code=400, detail="请先勾选要彻底删除的试题")
    if len(ids) > _PURGE_MAX:
        # 物理删除不可撤销，上限比软删(500)收紧一档；一屏 50 条，200 已够一次清理
        raise HTTPException(status_code=400,
                            detail=f"一次最多彻底删除 {_PURGE_MAX} 道试题，请分批操作")
    return ids


class QuestionRestoreRequest(BaseModel):
    """还原请求：把回收站里的题放回题库"""
    ids: list[int]


@router.post("/restore", summary="从回收站还原试题")
async def restore_questions(req: QuestionRestoreRequest, request: Request):
    """把回收站里的题目还原回题库（``status`` 改回 active）。

    还原不是只改一个状态位，被软删时一起"收走"的东西也得跟着回来，否则题回来了但残缺：

      1. 配图目录：软删时 ``archive_bank_dir`` 把 ``question_media/<id>`` 搬进了
         ``.archived/<id>__<时间戳>``，这里搬回来；本题目录已存在则不动（可能是删除后
         又生成过新图，覆盖会把新图弄丢）；
      2. 知识点连边：软删不动 ``question_kp_map``，但彻底删除会清掉它。这里用
         ``link_question_kp`` 按题目自带的知识点标签重新连边（幂等，只认确定关系，
         不会为了"有边"去猜一个知识点）。

    与批量删除同口径：逐条判定、结构化返回原因，能还原的全还原。
    """
    user = get_current_user(request)
    username = user["username"]
    role = user.get("role", 2)
    if role not in (0, 1):
        raise HTTPException(status_code=403, detail="权限不足：需要教师或管理员权限")

    ids = list(dict.fromkeys(int(x) for x in (req.ids or []) if int(x) > 0))
    if not ids:
        raise HTTPException(status_code=400, detail="请先勾选要还原的试题")
    if len(ids) > 500:
        raise HTTPException(status_code=400, detail="一次最多还原 500 道试题，请分批操作")

    idph = ",".join("?" for _ in ids)
    rows = {
        int(r["id"]): r for r in (execute_query(
            f"SELECT id, status, creator_username, knowledge_points, question_text "
            f"FROM question_bank WHERE id IN ({idph})", tuple(ids)) or [])
    }

    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    restored: list[int] = []
    skipped: list[dict[str, Any]] = []
    media_back = 0
    edges_back = 0
    for qid in ids:
        row = rows.get(qid)
        if not row:
            skipped.append({"id": qid, "kind": "not_found"})
            continue
        if (row.get("status") or "active") == "active":
            skipped.append({"id": qid, "kind": "already_active"})
            continue
        if role != 0 and (row.get("creator_username") or "") != username:
            skipped.append({"id": qid, "kind": "not_owner"})
            continue
        execute_update(
            "UPDATE question_bank SET status = 'active', updated_at = ? WHERE id = ?",
            (now, qid),
        )
        m = restore_bank_dir(qid)
        media_back += int(m.get("restored") or 0)
        if m.get("errors"):
            logger.warning(f"[还原] 配图目录搬回失败 id={qid}: {m['errors']}")
        try:
            from backend.question_select import link_question_kp
            if link_question_kp(qid, kp_name=row.get("knowledge_points") or ""):
                edges_back += 1
        except Exception as e:
            logger.debug(f"[还原] 重新连边失败 id={qid}: {e}")
        restored.append(qid)
        logger.info(
            "题目还原 id=%s by=%s: 题型原状态=deleted 配图目录搬回=%d 知识点标签=%s 题干=%s"
            % (qid, username, int(m.get("restored") or 0),
               str(row.get("knowledge_points") or "")[:40],
               re.sub(r"\s+", " ", str(row.get("question_text") or ""))[:40])
        )

    logger.info(f"[题库] 还原 by={username}: 已还原 {len(restored)} 道, 跳过 {len(skipped)} 道")
    return {"success": True, "restored": len(restored), "restored_ids": restored,
            "skipped": skipped, "media_dirs_restored": media_back,
            "kp_relinked": edges_back}


@router.post("/purge/preview", summary="彻底删除预览（回收站题目的连带清理清单）")
async def purge_questions_preview(req: BatchDeleteRequest, request: Request):
    """把"能删哪些、哪些删不掉、删掉会连带清什么"摊开，确认框才有依据。"""
    user = get_current_user(request)
    username = user["username"]
    role = user.get("role", 2)
    if role not in (0, 1):
        raise HTTPException(status_code=403, detail="权限不足：仅教师和管理员可以彻底删除试题")
    ids = _purge_ids(req.ids)
    items = _purge_impact(ids, username, role)
    return {
        "items": items,
        "purgeable": sum(1 for x in items if x["purgeable"]),
        "blocked": sum(1 for x in items if not x["purgeable"]),
    }


@router.post("/purge", summary="彻底删除试题（不可撤销）")
async def purge_questions(req: QuestionPurgeRequest, request: Request):
    """物理删除回收站里的试题，并连带清理知识点连边与配图。

    与软删的三点差别都是刻意的：
      1. 只接受回收站里的题（status='deleted'）—— 在用题走软删，保留可恢复路径；
      2. 错题本还在引用的题不删：wrong_book 靠 JOIN 题库取题干，删了就剩空白错题；
      3. 必须 confirm=true，且判定与预览共用 _purge_impact。
    逐条判定、结构化返回原因（kind），能删的全删 —— 批量场景"一道被拦就整批回滚"体验最差。
    """
    user = get_current_user(request)
    username = user["username"]
    role = user.get("role", 2)
    if role not in (0, 1):
        raise HTTPException(status_code=403, detail="权限不足：仅教师和管理员可以彻底删除试题")
    if not req.confirm:
        raise HTTPException(status_code=400, detail="彻底删除不可撤销，请显式确认（confirm=true）")
    ids = _purge_ids(req.ids)

    items = _purge_impact(ids, username, role)
    deleted: list[int] = []
    skipped: list[dict[str, Any]] = []
    media_stats = {"live_removed": 0, "archived_removed": 0, "files": 0}
    for it in items:
        if not it["purgeable"]:
            skipped.append({"id": it["id"], "kind": str(it["blockers"][0]["kind"]),
                            "blockers": it["blockers"]})
            continue
        qid = int(it["id"])
        with get_connection() as conn:
            cur = conn.cursor()
            cur.execute("DELETE FROM question_kp_map WHERE question_id=?", (qid,))
            cur.execute("DELETE FROM question_bank WHERE id=?", (qid,))
            conn.commit()
        m = purge_bank_dir(qid)
        media_stats["live_removed"] += int(m.get("live_removed") or 0)
        media_stats["archived_removed"] += int(m.get("archived_removed") or 0)
        media_stats["files"] += int(m.get("files") or 0)
        deleted.append(qid)
        logger.info(
            "题目彻底删除 id=%s by=%s: 题型=%s 学科=%s 连边=%d 配图=%d张/归档%d个 题干=%s"
            % (qid, username, it.get("type"), it.get("subject"), it["cleanup"]["kp_edges"],
               m.get("files", 0), m.get("archived_removed", 0), str(it.get("title") or "")[:60])
        )

    logger.info(f"[题库] 彻底删除 by={username}: 已删 {len(deleted)} 道, 跳过 {len(skipped)} 道")
    return {"success": True, "deleted": len(deleted), "deleted_ids": deleted,
            "skipped": skipped, "media": media_stats}


class DedupRequest(BaseModel):
    """题库去重请求(Q4: 默认只做预览)"""
    confirm: bool = False
    include_all_creators: bool = False


def _group_duplicate_questions(rows_all: list[dict]) -> list[dict]:
    """按 (题型, 规范化题干, 参考答案) 分组出重复候选。

    题干比较与入库查重(B)同用 question_select.norm 口径：空格/全半角标点变体
    也能归到一组；题型与答案仍要求精确一致，保持"同题干不同答案不误删"的旧保护。
    """
    from backend.question_select import norm as _norm_q
    grouped: dict[tuple, list[int]] = {}
    sample: dict[tuple, str] = {}
    for r in rows_all:
        key = (r["type"], _norm_q(r["question_text"]), r["ans"])
        grouped.setdefault(key, []).append(r["id"])
        sample.setdefault(key, r["question_text"])
    groups = [{"question_text": sample[k], "type": k[0], "ans": k[2],
               "ids": ",".join(str(i) for i in v), "cnt": len(v)}
              for k, v in grouped.items() if len(v) > 1]
    groups.sort(key=lambda g: (-g["cnt"], int(g["ids"].split(",")[0])))
    return groups


def _dedup_keep_rank(row: dict[str, Any], ref_ids: set[int]) -> tuple:
    """重复组里保留哪一条：被引用必留 > 信息更全 > id 更小。

    旧实现固定保留 id 最小（最早创建）的那条，但带 SVG / 配图 / 解析的往往是
    后来补的那条 —— 按 id 保最早等于把信息最全的那份删掉。
    """
    qid = int(row.get("id") or 0)
    score = 0
    if int(row.get("has_svg") or 0):
        score += 8
    for field, weight in (("media_files", 4), ("media_placeholders", 2),
                          ("explanation", 2), ("knowledge_points", 1)):
        val = row.get(field)
        if isinstance(val, str) and val.strip() and val.strip() not in ("[]", "{}"):
            score += weight
    return (0 if qid in ref_ids else 1, -score, qid)


@router.post("/dedup", summary="查找/清理重复试题(默认仅预览)")
async def dedup_questions(req: DedupRequest | None = Body(default=None), request: Request = None):
    """查找重复试题; `confirm=false` 只返回清单, `confirm=true` 才执行软删除。

    重复判定 = 题干 + 题型 + 参考答案 三者完全一致
    (旧实现只比 question_text, 同题干不同题型/答案的题会被误删)。
    """
    req = req or DedupRequest()   # 兼容旧调用(不带 body 即预览模式)
    user = get_current_user(request)
    username = user["username"]
    role = user.get("role", 2)

    if not can_manage_html_files(username):
        raise HTTPException(status_code=403, detail="权限不足：需要教师或管理员权限")
    # M2: 跨创建者清理是管理员特权, 教师不得借该标志删他人的题
    if req.include_all_creators and role != 0:
        raise HTTPException(status_code=403, detail="仅管理员可跨创建者清理重复题")

    rows_all = [dict(r) for r in (execute_query(
        """SELECT id, question_text, type, IFNULL(correct_answer, '') AS ans,
                  COALESCE(explanation, '') AS explanation,
                  COALESCE(knowledge_points, '') AS knowledge_points,
                  COALESCE(has_svg, 0) AS has_svg,
                  COALESCE(media_files, '') AS media_files,
                  COALESCE(media_placeholders, '') AS media_placeholders
           FROM question_bank WHERE status = 'active' ORDER BY id ASC""") or [])]
    groups = _group_duplicate_questions(rows_all)
    candidate_ids: list[int] = []
    for g in groups:
        candidate_ids.extend(int(x) for x in (g["ids"] or "").split(",") if x)

    owners: dict[int, str] = {}
    exam_ref_ids: set[int] = set()
    prac_ref_ids: set[int] = set()
    if candidate_ids:
        idph = ",".join("?" for _ in candidate_ids)
        params = tuple(candidate_ids)
        owners = {r["id"]: (r["creator_username"] or "") for r in execute_query(
            f"SELECT id, creator_username FROM question_bank WHERE id IN ({idph})", params)}
        exam_ref_ids = {r["question_id"] for r in execute_query(
            f"SELECT DISTINCT question_id FROM exam_questions WHERE question_id IN ({idph})", params)}
        prac_ref_ids = {r["question_id"] for r in execute_query(
            f"SELECT DISTINCT question_id FROM practice_session_questions WHERE question_id IN ({idph})", params)}

    results = []
    delete_ids: list[int] = []
    total_skipped_owner = 0
    total_skipped_ref = 0

    rows_by_id = {int(r["id"]): r for r in rows_all}
    ref_ids_all = exam_ref_ids | prac_ref_ids
    for g in groups:
        ids = sorted(int(x) for x in (g["ids"] or "").split(",") if x)
        ordered_ids = sorted(ids, key=lambda qid: _dedup_keep_rank(rows_by_id.get(qid, {"id": qid}), ref_ids_all))
        keep_id = ordered_ids[0]
        dup_ids = [qid for qid in ids if qid != keep_id]
        allowed, skipped_owner, skipped_ref = [], 0, 0
        for did in dup_ids:
            owner = owners.get(did, "")
            if role != 0 and owner != username and not req.include_all_creators:
                skipped_owner += 1
                continue
            if did in exam_ref_ids or did in prac_ref_ids:
                skipped_ref += 1
                continue
            allowed.append(did)
        delete_ids.extend(allowed)
        total_skipped_owner += skipped_owner
        total_skipped_ref += skipped_ref
        if allowed or skipped_owner or skipped_ref:
            text = g["question_text"] or ""
            results.append({
                "question_text": text[:60] + ("..." if len(text) > 60 else ""),
                "type": g["type"],
                "correct_answer": g["ans"],
                "keep_id": keep_id,
                "deleted_ids": allowed,
                "count": len(allowed),
                "skipped_owner": skipped_owner,
                "skipped_ref": skipped_ref,
            })

    if not req.confirm:
        # Q4: 预览模式, 不做任何写入
        parts = []
        if delete_ids:
            parts.append("可删除 %d 条重复试题(每组保留信息最全的一条)" % len(delete_ids))
        if total_skipped_ref:
            parts.append("%d 条因被考试/练习引用而保留" % total_skipped_ref)
        if total_skipped_owner:
            parts.append("%d 条因不属于当前教师而跳过" % total_skipped_owner)
        return {
            "dry_run": True,
            "total_deleted": 0,
            "deletable_count": len(delete_ids),
            "total_skipped_owner": total_skipped_owner,
            "total_skipped_ref": total_skipped_ref,
            "groups": results,
            "message": ("；".join(parts) if parts else "未发现可清理的重复试题"),
        }

    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    for did in delete_ids:
        execute_update(
            "UPDATE question_bank SET status = 'deleted', updated_at = ? WHERE id = ?",
            (now, did),
        )
        _archive_media_dir(did)   # Q6: 归档而不是物理删除

    parts = []
    if delete_ids:
        parts.append("删除 %d 条" % len(delete_ids))
    if total_skipped_owner:
        parts.append("%d 条因权限不足跳过" % total_skipped_owner)
    if total_skipped_ref:
        parts.append("%d 条因被活动引用跳过" % total_skipped_ref)
    msg = "，".join(parts) if parts else "未发现重复试题"
    logger.info(f"去重完成: {msg}, by={username}")
    return {
        "dry_run": False,
        "total_deleted": len(delete_ids),
        "deletable_count": len(delete_ids),
        "total_skipped_owner": total_skipped_owner,
        "total_skipped_ref": total_skipped_ref,
        "groups": results,
        "message": msg,
    }


# ── 去题号（题库治理：清存量；入库链路不自动剥 —— 老师审核题目还要靠题号对回原卷） ──

class StripNumberingRequest(BaseModel):
    """去题号请求：confirm=False 只预览；confirm=True 按前端勾选后的 ids 写入。"""
    confirm: bool = False
    ids: list[int] | None = None
    include_all_creators: bool = False   # 管理员：把范围从「自己的题」扩到全库


_STRIP_NUM_LIST_LIMIT = 200    # 预览最多回传多少条（防超大 JSON），total 仍是全量
_STRIP_NUM_MAX_IDS = 5000      # 一次确认最多处理多少条


def _write_numbering_backup(username: str, rows: list[dict[str, Any]]) -> str:
    """去题号前留底：db_backups/numbering_<时间戳>.json（id + 去号前后原文）。

    题号一旦去掉，想按题号对回原卷就没了依据；这份留底是回滚的唯一凭据，所以默认必写。
    """
    if not rows:
        return ""
    try:
        from backend.config import DATA_DIR
        backup_dir = DATA_DIR / "db_backups"
        backup_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        path = backup_dir / f"numbering_{stamp}.json"
        path.write_text(json.dumps(
            {"by": username, "at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"), "items": rows},
            ensure_ascii=False, indent=2), encoding="utf-8")
        return str(path)
    except Exception as e:   # 留底失败不能吞掉「已经改库」这个事实
        logger.warning(f"[去题号] 留底文件写入失败（已改库，无备份）: {e}")
        return ""


@router.post("/strip-numbering", summary="去掉题干开头的题号前缀(默认仅预览)")
async def strip_question_numbering(req: StripNumberingRequest | None = Body(default=None), request: Request = None):
    """「题库治理 → 去题号」：剥掉题干开头抄自原卷的题号（"12. "、"第3题："、"②"…）。

    - 默认只扫**当前教师自己**的 active 题目；管理员可勾 include_all_creators 扩到全库。
    - confirm=False 只回候选清单（原题干 → 去号后题干 全程可见），不写库。
    - confirm=True 只处理前端传回的 ids，且逐条现算一遍（防这两秒里老师刚改过题干）。
    - 只动 question_text；explanation / correct_answer 行首编号是答题要点，不碰。
    """
    from backend.question_numbering import find_number_prefix, strip_number_prefix

    req = req or StripNumberingRequest()
    user = get_current_user(request)
    username = user["username"]
    role = user.get("role", 2)

    if not can_manage_html_files(username):
        raise HTTPException(status_code=403, detail="权限不足：需要教师或管理员权限")
    if req.include_all_creators and role != 0:
        raise HTTPException(status_code=403, detail="仅管理员可处理其他创建者的题目")
    all_creators = role == 0 and bool(req.include_all_creators)

    # ── 预览：只读 ──
    if not req.confirm:
        if all_creators:
            rows = execute_query(
                "SELECT id, type, question_text FROM question_bank WHERE status = 'active' ORDER BY id ASC")
        else:
            rows = execute_query(
                "SELECT id, type, question_text FROM question_bank WHERE status = 'active' "
                "AND creator_username = ? ORDER BY id ASC", (username,))
        candidates: list[dict[str, Any]] = []
        for r in rows:
            text = r.get("question_text") or ""
            m = find_number_prefix(text)
            if not m:
                continue
            candidates.append({
                "id": int(r["id"]),
                "type": r.get("type") or "",
                "prefix": m.raw,
                "kind": m.kind,
                "number": m.number,
                "confidence": m.confidence,
                "suspect": m.suspect,
                "before": text,
                "after": m.rest,
            })
        # 默认勾选的那些排前面：高置信且不是「解析混入题干」
        candidates.sort(key=lambda c: (0 if (c["confidence"] == "high" and not c["suspect"]) else 1, c["id"]))
        total = len(candidates)
        auto_count = sum(1 for c in candidates if c["confidence"] == "high" and not c["suspect"])
        msg = (f"扫描 {len(rows)} 道题，发现 {total} 道题干带题号，其中 {auto_count} 道可直接处理"
               if total else f"扫描 {len(rows)} 道题，未发现题干带题号的试题")
        return {
            "dry_run": True,
            "scanned": len(rows),
            "total": total,
            "auto_count": auto_count,
            "truncated": total > _STRIP_NUM_LIST_LIMIT,
            "candidates": candidates[:_STRIP_NUM_LIST_LIMIT],
            "message": msg,
        }

    # ── 确认写入：只处理传进来的 ids ──
    ids = list(dict.fromkeys(int(x) for x in (req.ids or [])))
    if not ids:
        raise HTTPException(status_code=400, detail="未选择任何题目")
    if len(ids) > _STRIP_NUM_MAX_IDS:
        raise HTTPException(status_code=400, detail=f"一次最多处理 {_STRIP_NUM_MAX_IDS} 道题")

    ph = ",".join("?" for _ in ids)
    rows_by_id = {int(r["id"]): r for r in execute_query(
        f"SELECT id, creator_username, question_text FROM question_bank "
        f"WHERE id IN ({ph}) AND status = 'active'", tuple(ids))}

    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    updated_ids: list[int] = []
    skipped = skipped_owner = 0
    backup_rows: list[dict[str, Any]] = []
    for qid in ids:
        r = rows_by_id.get(qid)
        if r is None:              # 不存在 / 已进回收站
            skipped += 1
            continue
        if role != 0 and (r.get("creator_username") or "") != username:
            skipped_owner += 1
            continue
        text = r.get("question_text") or ""
        new_text, m = strip_number_prefix(text)
        if m is None or new_text == text:   # 期间被改过 / 本来就没题号
            skipped += 1
            continue
        execute_update(
            "UPDATE question_bank SET question_text = ?, updated_at = ? WHERE id = ? AND status = 'active'",
            (new_text, now, qid))
        updated_ids.append(qid)
        backup_rows.append({"id": qid, "prefix": m.raw, "before": text, "after": new_text})

    backup = _write_numbering_backup(username, backup_rows)
    parts = [f"已为 {len(updated_ids)} 道题去掉题号前缀"] if updated_ids else ["没有题目被修改"]
    if skipped:
        parts.append(f"{skipped} 道无变化或已不存在，已跳过")
    if skipped_owner:
        parts.append(f"{skipped_owner} 道不属于当前教师，已跳过")
    msg = "，".join(parts)
    logger.info(f"[去题号] by={username} updated={len(updated_ids)} skipped={skipped} "
                f"skipped_owner={skipped_owner} ids={updated_ids[:50]} backup={backup}")
    return {
        "dry_run": False,
        "updated": len(updated_ids),
        "updated_ids": updated_ids,
        "skipped": skipped,
        "skipped_owner": skipped_owner,
        "backup": backup,
        "message": msg,
    }


class TagFillItemIn(BaseModel):
    id: int
    tags: list[str] = []


class TagFillRequest(BaseModel):
    limit: int = 50        # 本次最多处理的无标题数(1~200)
    batch_size: int = 10   # 每次 AI 调用题数(1~20)
    confirm: bool = False  # False=只预览建议; True=写入(仅补空标签, 不覆盖已有)
    # 编辑后确认写入: 前端把用户修改过的建议列表传回, 后端仍逐字校验教材清单
    items: list[TagFillItemIn] | None = None


@router.post("/tag-fill", summary="AI 补标无标签题目(默认预览；教师仅限自己的题)")
async def tag_fill_questions(req: TagFillRequest | None = Body(default=None), request: Request = None):
    """给题库中没有知识点标签的题补 1~3 个教材知识点标签。

    - 教师可用，但只扫/只写**自己创建**的题；管理员不限（全库）。
      （与去重/去题号同一套权限口径：教师只能动自己的题。）
    - 默认 dry-run 只返回建议; confirm=true 才写库, 且只写当前仍无标签的题(不覆盖)。
    - 标签只能从教材知识点清单里选, 清单外的返回一律丢弃(防幻觉造词)。
    - 写入后自动重建 题目↔知识点 ID 映射, 选题引擎 T0 层立即受益。
    """
    req = req or TagFillRequest()
    user = get_current_user(request)
    username = user["username"]
    role = user.get("role", 2)
    if not can_manage_html_files(username):
        raise HTTPException(status_code=403, detail="权限不足：需要教师或管理员权限")
    is_admin = role == 0
    api_key, _ = get_api_keys(username)
    if not api_key:
        raise HTTPException(status_code=400, detail="未配置 API Key")
    from backend.database import execute_query as main_exec
    try:
        # 主库 execute_query 返回元组列表(无 row_factory)，兼容 元组/Row/dict 三种形态
        _kp_rows = main_exec(
            "SELECT name FROM knowledge_points WHERE COALESCE(status,'') <> 'deleted'") or []
        kp_names = sorted({str((r["name"] if isinstance(r, dict) else r[0]) or "").strip()
                            for r in _kp_rows} - {""})
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"读取教材知识点失败: {e}")
    if not kp_names:
        raise HTTPException(status_code=400, detail="教材知识点库为空，没有可挑选的标签")
    limit = max(1, min(int(req.limit or 50), 200))
    # 教师只扫自己创建的题；管理员扫全库
    scope_sql = "" if is_admin else " AND creator_username = ?"
    scope_params: tuple[Any, ...] = () if is_admin else (username,)
    rows = execute_query(
        "SELECT id, subject, question_text FROM question_bank"
        " WHERE status='active' AND (knowledge_points IS NULL OR TRIM(knowledge_points)='')"
        + scope_sql +
        " ORDER BY id LIMIT ?", scope_params + (limit,)) or []
    if not rows:
        return {"dry_run": not req.confirm, "scanned": 0, "suggested": 0, "written": 0,
                "message": "没有缺标签的题目"}
    from backend.prompts.tag_fill import TAG_FILL_PROMPT
    from backend.api.ai_service import call_ai_async
    from backend import ai_json
    allowed = set(kp_names)
    kp_list_text = "\n".join("- " + n for n in kp_names[:300])
    bs = max(1, min(int(req.batch_size or 10), 20))
    suggestions: list[dict] = []
    errors = 0
    qtext = {int(r["id"]): str(r["question_text"] or "") for r in rows}
    for i in range(0, len(rows), bs):
        batch = rows[i:i + bs]
        lines = "\n\n".join(
            f"[{r['id']}] ({r['subject'] or '无学科'}) {(r['question_text'] or '')[:150]}" for r in batch)
        prompt = TAG_FILL_PROMPT.format(kp_list=kp_list_text, questions=lines)
        try:
            text = await call_ai_async(prompt, api_key, json_mode=True)
            parsed = ai_json.try_parse(str(text or ""))
            items = parsed.get("items") if isinstance(parsed, dict) else None
            if not isinstance(items, list):
                items = parsed if isinstance(parsed, list) else []
        except Exception as e:
            errors += 1
            logger.warning(f"[tag-fill] 第 {i // bs + 1} 批 AI 调用/解析失败: {e}")
            continue
        for it in items:
            if not isinstance(it, dict):
                continue
            try:
                qid = int(it.get("id"))
            except (TypeError, ValueError):
                continue
            if qid not in qtext:      # 只认本轮真正发给 AI 的题：防模型编 id / 越权碰别人的题
                continue
            tags = [str(x).strip() for x in (it.get("tags") or []) if str(x).strip() in allowed][:3]
            if tags:
                q0 = qtext.get(qid, "")
                suggestions.append({"id": qid, "tags": tags,
                                    "question": q0[:120] + ("..." if len(q0) > 120 else "")})
    if not req.confirm:
        return {"dry_run": True, "scanned": len(rows), "suggested": len(suggestions),
                "failed_batches": errors, "items": suggestions[:100],
                "allowed_tags": sorted(allowed),
                "message": "预览模式：可编辑建议标签后确认写入(只补无标签题)"}
    # 编辑后写入: 前端传回用户改过的建议列表时以其为准(仍逐字校验清单、只补空标签)
    if req.items is not None:
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        written = 0
        dropped = 0
        skipped_owner = 0
        pending = req.items[:300]
        # 教师只能写自己的题：把这批 id 的属主先查出来（管理员不限，不用查）
        owners: dict[int, str] = {}
        if pending and not is_admin:
            _ids = [int(it.id) for it in pending]
            _ph = ",".join("?" for _ in _ids)
            owners = {int(r["id"]): (r.get("creator_username") or "") for r in execute_query(
                f"SELECT id, creator_username FROM question_bank WHERE id IN ({_ph})", tuple(_ids))}
        for it in pending:
            tags = [t.strip() for t in it.tags if t.strip() in allowed][:3]
            if not tags:
                dropped += 1
                continue
            if not is_admin and owners.get(int(it.id), "") != username:
                skipped_owner += 1
                continue
            n = execute_update(
                "UPDATE question_bank SET knowledge_points=?, updated_at=?"
                " WHERE id=? AND status='active' AND (knowledge_points IS NULL OR TRIM(knowledge_points)='')",
                (",".join(tags), now, int(it.id)))
            if n:
                written += 1
        map_stat = {}
        try:
            from backend.question_select import rebuild_kp_map
            map_stat = rebuild_kp_map()
        except Exception as e:
            logger.warning(f"[tag-fill] 重建知识点映射失败: {e}")
        logger.info(f"[tag-fill] {username} 按编辑结果写入 {written} 题"
                    f"(跳过空/非法 {dropped}, 非本人 {skipped_owner})")
        return {"dry_run": False, "scanned": len(rows), "suggested": len(req.items),
                "written": written, "dropped": dropped, "skipped_owner": skipped_owner,
                "kp_map": map_stat}
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    written = 0
    for s in suggestions:
        n = execute_update(
            "UPDATE question_bank SET knowledge_points=?, updated_at=?"
            " WHERE id=? AND status='active' AND (knowledge_points IS NULL OR TRIM(knowledge_points)='')",
            (",".join(s["tags"]), now, s["id"]))
        if n:
            written += 1
    map_stat = {}
    try:
        from backend.question_select import rebuild_kp_map
        map_stat = rebuild_kp_map()
    except Exception as e:
        logger.warning(f"[tag-fill] 重建知识点映射失败: {e}")
    logger.info(f"[tag-fill] {username} 扫描 {len(rows)} 题, 建议 {len(suggestions)}, 写入 {written}")
    return {"dry_run": False, "scanned": len(rows), "suggested": len(suggestions),
            "written": written, "failed_batches": errors, "kp_map": map_stat}

@router.get("/types/list")
async def list_question_types():
    """获取支持的题型列表"""
    return {
        "types": [
            {"key": "single", "label": "单选题"},
            {"key": "multiple", "label": "多选题"},
            {"key": "true_false", "label": "判断题"},
            {"key": "short", "label": "简答题"},
            {"key": "fill", "label": "填空题"},
            {"key": "essay", "label": "作文"},
            {"key": "subjective", "label": "主观题"},
        ]
    }


# ── 从粘贴文本或 Word 文档提取试题 ──

def _persist_extracted_questions(questions: list[dict[str, Any]], subject: str,
                                 difficulty: str, username: str,
                                 source_label: str,
                                 origin_labels: list[str] | None = None,
                                 diagnostics: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    """提取结果统一入库(同步/后台任务共用), 返回带 id 的题目列表。

    实现已收敛到 backend/question_factory（校验 → 查重 → 事务插入 → 连边），
    这里只负责两件事：
      1. 补齐 creator_name；
      2. 把 factory 分开的 saved / duplicated 两拨结果**按输入顺序**合回一个列表 ——
         调用方与前端都按"逐条对应输入"来渲染，顺序错位会把 A 题的图配到 B 题上。
    """
    from backend import question_factory
    from backend.database import execute_query as user_query
    user_row = user_query("SELECT name FROM users WHERE username=?", (username,))
    creator_name = user_row[0][0] if user_row and user_row[0][0] else username

    outcome = question_factory.persist_questions(
        questions,
        subject=subject,
        source=source_label,
        username=username,
        creator_name=creator_name,
        difficulty=difficulty,
    )
    saved = outcome["stats"]["saved"]
    if diagnostics is not None:
        # "识别到了但一道都没入库"是最难自查的失败：原因只在日志里。
        # 这里把统计与拒收理由一并带回调用方，供接口直接告诉老师。
        diagnostics.update({
            "requested": outcome["stats"].get("requested", 0),
            "saved": saved,
            "duplicated": outcome["stats"].get("duplicated", 0),
            "rejected": outcome["stats"].get("rejected", 0),
            "reject_reasons": [r.get("reason", "") for r in (outcome.get("rejected") or [])[:5]],
        })
    if saved:
        logger.info(f"[提取入库] source={source_label} 新入库={saved} "
                    f"重复回填={outcome['stats']['duplicated']} 不合格={outcome['stats']['rejected']}")
    for r in outcome["rejected"][:5]:
        logger.info(f"[提取入库] 拒收 {r['type']}: {r['reason']} | {r['question_text']}")

    out: list[dict[str, Any]] = []
    for e in sorted(outcome["saved"] + outcome["duplicated"],
                    key=lambda x: x.get("source_index", 0)):
        entry: dict[str, Any] = {
            "id": e["id"],
            "type": e["type"],
            "question_text": e["question_text"],
            "options": e["options"],
            "correct_answer": e["correct_answer"],
            "explanation": e["explanation"],
            "knowledge_points": e["knowledge_points"],
            "difficulty": e["difficulty"],
            "has_svg": e["has_svg"],
            "svg_content": e["svg_content"] if e["has_svg"] else None,
            "media_placeholders": e["media_placeholders"],
            "media_files": e.get("media_files") or [],
            **({"duplicated": True} if e.get("duplicated") else {}),
        }
        # 多图提取：把"来自第几张图"带回前端，用于按图分组核对。
        # 入批去重会把同一题折叠到首次出现的下标，所以重复题自然归到前面那张图。
        if origin_labels:
            idx = int(e.get("source_index") or 0)
            if 0 <= idx < len(origin_labels):
                entry["source_image"] = origin_labels[idx]
        out.append(entry)
    return out


def _parse_json_field_safe(val):
    """查重回填时把 JSON 字符串字段还原成对象, 失败原样返回。"""
    if isinstance(val, str) and val:
        try:
            return json.loads(val)
        except (json.JSONDecodeError, TypeError):
            return val
    return val if val is not None else None


def _build_batch_extract_prompt(subject: str, difficulty: str, chunk: str,
                               part: int, total: int,
                               strict_source: bool = False) -> str:
    """分批提取 prompt: 声明"这是长文档的第 i/N 部分", 只提取真实存在的题, 防编造"""
    from backend.prompts import build_ai_role
    difficulty_desc = {"easy": "简单", "medium": "中等", "hard": "困难"}.get(difficulty, "中等")
    ai_role = build_ai_role(subject=subject)
    from backend.prompts.question_schema import CODE_KEEP_RULE
    code_rule = CODE_KEEP_RULE
    strict_rules = "" if not strict_source else """
7. **忠于原文**：$...$ 是原文档公式的精确转写，必须原样保留，禁止改写或化简
8. **插图占位**：⟦FIG:xxxxxxxx⟧ 必须原样保留在对应题干/选项里，不得删除或搬移
9. **原卷没有答案不算“不完整”**：不要因此跳过题目；选择题按判断给字母并在 explanation
   注明「原卷未提供答案，此答案由模型推断，请核对」；解答题 answer 填「（原卷未提供答案，
   待补）」
"""
    return f"""下面是一份长文档的第 {part}/{total} 部分，其中包含若干试题（部分题目可能被截断不完整）。

=== 文本数据 ===
{chunk}
=== 数据结束 ===

{ai_role}
你的任务是从上面的文本中提取其中**真实存在**的全部试题。
请严格按照 JSON 数组格式输出，只输出 JSON，不得有任何其他文字。

学科：{subject}
难度：{difficulty_desc}

要求：
1. 只提取文本中明确出现的题目，**禁止编造、禁止凭常识补全**不存在的题目
2. 被截断而不完整（缺题干或缺答案与选项）的题目直接跳过
3. 每个试题必须包含：题目、正确答案、题型（single/multiple/true_false/short/fill）
4. 选择题必须有选项（A/B/C/D），判断题选项为 {{"对":"对","错":"错"}}
5. 本段没有题目时输出 []
6. {code_rule}{strict_rules}

JSON 格式：
[
  {{
    "type": "single/multiple/true_false/short/fill",
    "question": "题目",
    "options": {{"A":"选项", "B":"...", "C":"...", "D":"..."}},
    "answer": "正确答案",
    "explanation": "解析",
    "knowledge_point": "知识点",
    "difficulty": "easy/medium/hard"
  }}
]"""


_SECTION_HEADER_RE = re.compile(
    r"^\s*(?:[一二三四五六七八九十]+\s*、[^\n]{0,60}|第[一二三四五六七八九十\d]+部分[^\n]{0,60})\s*\n+",
    re.MULTILINE,
)
#: 模型把"四、解答题…15. 如图"挤在同一行时，剥到题号前为止
_SECTION_HEADER_INLINE_RE = re.compile(
    r"^\s*(?:[一二三四五六七八九十]+\s*、|第[一二三四五六七八九十\d]+部分)"
    r"[^\n]{0,80}?(?=\d{1,3}\s*[.、．](?!\d))"
)
_PAGE_MARK_RE = re.compile(
    r"(?m)^\s*(?:第\s*\d+\s*页(?:\s*[,，/／]?\s*共\s*\d+\s*页)?|"
    r"Page\s*\d+(?:\s*(?:of|/)\s*\d+)?)\s*$",
    re.IGNORECASE,
)


def _strip_section_headers(items: list[dict[str, Any]]) -> None:
    """视觉模型常把"一、选择题…"这类大标题并进第 1 题，去掉它，题号才能回到行首。"""
    for q in items:
        if not isinstance(q, dict):
            continue
        text = str(q.get("question") or "")
        cleaned = _PAGE_MARK_RE.sub("", text)
        cleaned = _SECTION_HEADER_RE.sub("", cleaned, count=1).lstrip()
        cleaned = _SECTION_HEADER_INLINE_RE.sub("", cleaned, count=1).lstrip()
        if cleaned:
            q["question"] = cleaned


async def _run_pdf_pages(pdf_doc, subject: str, difficulty: str,
                          username: str, api_key: str, model: str) -> dict[str, Any]:
    """逐页视觉识别 → 合并入库 → 挂页内插图。"""
    all_q: list[dict] = []
    notes: list[str] = []
    has_answer_key = any(_ANSWER_KEY_RE.search(t or "") for t in pdf_doc.page_texts)

    total_pages = len([p for p in pdf_doc.pages if p]) or 1
    done_pages = 0
    for idx, png in enumerate(pdf_doc.pages):
        if not png:
            continue
        try:
            qs, pg_notes = await _vision_extract_questions(
                png, "image/png", subject, difficulty, api_key, model, strict_source=True)
        except Exception as e:  # 单页失败不连坐整份 PDF
            logger.warning(f"[PDF提取] 第 {idx + 1} 页失败: {e}")
            notes.append(f"第{idx + 1}页识别失败：{str(e)[:80]}")
            continue
        _strip_section_headers(qs)
        page_text = pdf_doc.page_texts[idx] if idx < len(pdf_doc.page_texts) else ""
        if qs and not _ANSWER_KEY_RE.search(page_text or ""):
            _mark_inferred_answers(qs, page_text or "")
            _reconcile_choice_answers(qs)
        all_q.extend(qs)
        if pg_notes:
            notes.append(f"第{idx + 1}页：" + "；".join(pg_notes))
        done_pages += 1
        try:
            from backend.ai_task_manager import report_progress
            report_progress(phase="extract", total=total_pages, done=done_pages,
                            message=f"已识别第 {idx + 1} 页，累计 {len(all_q)} 题")
        except Exception:
            pass
        logger.info(f"[PDF提取] 第 {idx + 1}/{len(pdf_doc.pages)} 页识别 {len(qs)} 题")

    if not all_q:
        detail = "PDF 未提取到任何试题（页面可能是空白/图片过小/模型输出异常），请检查文件或改传截图"
        if notes:
            detail += "。失败原因：" + "；".join(notes[:2])
        raise HTTPException(status_code=502, detail=detail)

    pdf_diag: dict[str, Any] = {}
    saved = _persist_extracted_questions(
        all_q, subject, difficulty, username, "pdf", diagnostics=pdf_diag)
    fig_warn = _safe_attach(_attach_pdf_figures, saved, pdf_doc, label="PDF 插图")
    page_total = len([p for p in pdf_doc.pages if p])
    dup = sum(1 for q in saved if isinstance(q, dict) and q.get("duplicated"))
    fresh = len(saved) - dup
    note = f"PDF 共 {page_total} 页，识别 {len(all_q)} 题，新增 {fresh} 题"
    if not saved:
        note += "；" + _zero_saved_hint(pdf_diag)
    if dup:
        note += f"（重复回填 {dup} 条）"
    if not has_answer_key:
        note += "；答案请以原卷为准，系统推断的答案已标注"
    extras = [x for x in (list(pdf_doc.warnings) + notes + list(fig_warn)) if x]
    if extras:
        note += "；" + "；".join(extras)
    logger.info(f"用户 {username} PDF 提取完成: {note}")
    return {
        # 三种情况分开说：全新 / 全是重复 / 全被拒。"成功提取 0 道（另 N 条重复）"读着像失败
        "message": (
            f"PDF 识别到 {len(all_q)} 道题，但都未通过入库校验" if not saved
            else (f"这 {dup} 道题题库里已有（重复回填，未新增）" if fresh == 0
                  else f"成功从 PDF 提取 {fresh} 道试题" + (f"（另 {dup} 条重复）" if dup else ""))
        ),
        "questions": saved,
        "total": len(saved),
        "note": note,
        "warnings": fig_warn,
    }


async def _extract_pdf_questions(pdf_doc, subject: str, difficulty: str,
                                 username: str) -> dict[str, Any]:
    """PDF 通道入口：页数少同步返回，页数多转后台任务。"""
    api_key, _ = get_api_keys(username)
    if not api_key:
        raise HTTPException(status_code=400, detail="未配置 API Key，请先在系统配置中设置")
    model = resolve_vl_model(get_config_value("MODEL_VL_NAME", ""))
    pages = [p for p in pdf_doc.pages if p]
    if not pages:
        raise HTTPException(status_code=400, detail="PDF 没有可读取的页面内容")

    if len(pages) <= 3:
        return await _run_pdf_pages(pdf_doc, subject, difficulty, username, api_key, model)

    from backend.ai_task_manager import task_manager

    async def _run() -> dict[str, Any]:
        return await _run_pdf_pages(pdf_doc, subject, difficulty, username, api_key, model)

    task_id = await task_manager.create_task(
        description=f"教师 {username} PDF 提取（{len(pages)} 页）",
        coro_factory=_run,
    )
    return {"mode": "task", "task_id": task_id, "pages": len(pages),
            "estimated": len(pages),
            "message": f"PDF 共 {len(pages)} 页，已转后台识别，请稍候…"}


@router.post("/extract")
async def extract_questions_from_text(
    request: Request,
    subject: str = Form(""),  # 由前端传递
    difficulty: str = Form("medium"),
    text: str = Form(""),
    file: UploadFile = File(None),
):
    """从粘贴文本或 Word 文档中智能提取试题"""
    user = get_current_user(request)
    username = user["username"]

    if not can_manage_html_files(username):
        raise HTTPException(status_code=403, detail="权限不足：需要教师或管理员权限")
    subject = _question_subject(subject)

    # 提取文本内容
    content = ""
    source_label = "paste"
    doc_ctx = None
    pdf_ctx = None
    if file and file.filename:
        ext = os.path.splitext(file.filename.lower())[1]
        supported = {'.docx', '.txt', '.md', '.pdf', '.json'}
        if ext not in supported:
            raise HTTPException(status_code=400, detail=f"不支持的文件格式: {ext}，支持 docx/txt/md/pdf/json")
        # M4: 声明大小前置拒绝, 不全量读入内存
        _MAX_DOC_BYTES = 20 * 1024 * 1024
        if file.size is not None and file.size > _MAX_DOC_BYTES:
            raise HTTPException(status_code=400, detail="文件过大（上限 20MB），请拆分后上传")
        try:
            file_bytes = await file.read(_MAX_DOC_BYTES + 1)
            if len(file_bytes) > _MAX_DOC_BYTES:
                raise HTTPException(status_code=400, detail="文件过大（上限 20MB），请拆分后上传")
            # docx/pypdf 解析是纯 CPU 活, 放线程里做, 避免冻结事件循环(Q7)
            if ext == ".docx":
                _doc_key, _ = get_api_keys(username)
                doc_ctx = await asyncio.to_thread(_extract_docx_document, file_bytes, _doc_key)
                content = doc_ctx.text
            elif ext == ".pdf":
                from backend.pdf_document import render_pdf

                try:
                    _dpi = int(get_config_value("PDF_RENDER_DPI", 200) or 200)
                    _max_pages = int(get_config_value("PDF_MAX_PAGES", 30) or 30)
                except (TypeError, ValueError):
                    _dpi, _max_pages = 200, 30
                pdf_ctx = await asyncio.to_thread(
                    render_pdf, file_bytes, dpi=_dpi, max_pages=_max_pages)
                content = ""
            else:
                content = await asyncio.to_thread(_extract_text_from_file, file_bytes, ext)
            source_label = ext.lstrip(".")
        except HTTPException:
            raise
        except ImportError as e:
            logger.error(f"解析文件缺少依赖: {e}")
            raise HTTPException(
                status_code=400,
                detail=f"解析文件缺少组件：{e}。PDF 需要 PyMuPDF，请联系管理员安装",
            )
        except Exception as e:
            logger.error(f"解析文件失败: {e}")
            raise HTTPException(status_code=400, detail=f"解析文件失败: {str(e)}")
    elif text.strip():
        content = text.strip()
    else:
        raise HTTPException(status_code=400, detail="请提供粘贴文本或上传文件（docx/txt/md/pdf/json）")

    if pdf_ctx is not None:
        return await _extract_pdf_questions(pdf_ctx, subject, difficulty, username)

    if len(content) < 10:
        raise HTTPException(status_code=400, detail="文本内容太少，无法提取试题")

    # ── 结构化直通: JSON 类内容(上传文件或粘贴)先"语法修复→解析"，
    #    再在任意嵌套结构(按课/章分组、题库导出等)里深挖题目字典。
    #    成功即全量入库：0 token、不受"喂模型长度上限/输出截断"影响 ──
    questions = None
    if doc_ctx is not None:
        _visible = re.sub(r"⟦[^⟧]+⟧", "", content or "").strip()
        if len(_visible) < 20 and doc_ctx.figures:
            raise HTTPException(
                status_code=400,
                detail="这个 Word 的内容几乎全是整页图片（扫描件），无法直接读文字。"
                       "请另存为 PDF 后上传，或改用「从图片提取」上传页面截图。",
            )

    doc_note = ""
    if doc_ctx is not None:
        bits = []
        if doc_ctx.equations:
            bits.append(f"公式 {len(doc_ctx.equations)} 个已转 LaTeX")
        if doc_ctx.figures:
            bits.append(f"插图 {len(doc_ctx.figures)} 张")
        bits.extend(dict.fromkeys(doc_ctx.warnings))
        if not _ANSWER_KEY_RE.search(content):
            bits.append("未检索到答案（选择题答案为模型推断、解答题标记待补），请以原卷为准")
        doc_note = "；".join(bits)
    is_exam_source = doc_ctx is not None or _looks_like_exam(content)

    _formula_warn: list[str] = []
    extract_note = doc_note
    if source_label == "json" or content.lstrip()[:1] in ("[", "{"):
        try:
            from backend.json_repair import try_parse_repaired
            from backend.question_extract import collect_question_dicts
            parsed = try_parse_repaired(content)
            if parsed is not None:
                normalized: list[dict[str, Any]] = []
                for q in collect_question_dicts(parsed):
                    nq = _normalize_question_json(q)
                    if nq.get("question"):
                        normalized.append(nq)
                if normalized:
                    questions = normalized
                    source_label = "json_import"
                    extract_note = f"结构化直通：解析出 {len(normalized)} 道题（未调用 AI）"
                    logger.info(f"结构化试题直通解析成功: {len(normalized)} 道 (source={source_label})")
        except Exception as e:
            logger.info(f"结构化直通解析失败，转 AI 提取: {e}")

    # ── AI 提取兜底: 规则分题目块 → 单批同步 / 多批后台任务 ──
    if questions is None:
        api_key, _ = get_api_keys(username)
        if not api_key:
            raise HTTPException(status_code=400, detail="未配置 API Key，请先在系统配置中设置")

        # 超长输入护栏(约60万字, 正常文档远小于此): 防误传超大文件烧钱
        content = content[:600000]
        from backend.question_extract import merge_questions, pack_batches, split_question_blocks
        blocks, est = split_question_blocks(content)
        batches = pack_batches(blocks)

        if len(batches) <= 1:
            prompt = _build_extract_prompt(subject, difficulty,
                                           batches[0] if batches else content,
                                           strict_source=is_exam_source)
            logger.info(f"开始调用AI提取试题: subject={subject}, source={source_label}, content_len={len(content)}")
            try:
                result_text = await _call_dashscope_agent(prompt, api_key, json_mode=True,
                                                          kb_query=subject, temperature=0)
            except Exception as e:
                logger.error(f"AI 提取试题失败: {e}")
                raise HTTPException(status_code=502, detail=f"AI 提取失败: {str(e)}")
            questions = _parse_ai_response(result_text)
            if doc_ctx is not None:
                _fix_backslash_escapes(questions, content)
                _mark_inferred_answers(questions, content)
                _formula_warn = (_restore_source_formulas(questions, content)
                                 if doc_ctx.equations else [])
                if not _ANSWER_KEY_RE.search(content):
                    _reconcile_choice_answers(questions)
            if not questions:
                logger.error(f"AI 返回无法解析: {result_text[:500]}")
                raise HTTPException(status_code=502, detail="AI 返回格式异常，未能提取出试题，请重试")
        else:
            # 长文档一次性"转抄"必然被输出 token 腰斩 → 分批提取后台任务
            from backend.ai_task_manager import task_manager
            _subject, _difficulty, _source_label = subject, difficulty, source_label
            _strict, _doc_ctx, _doc_note = is_exam_source, doc_ctx, doc_note

            async def _run_batches() -> dict[str, Any]:
                import asyncio as _aio
                sem = _aio.Semaphore(2)  # 限并发, 不冲击其他在线用户
                nonlocal_warns: list[str] = []

                async def _one(idx: int, chunk: str):
                    p = _build_batch_extract_prompt(_subject, _difficulty, chunk, idx + 1,
                                                    len(batches), strict_source=_strict)
                    last_err = "返回无法解析"
                    for _attempt in (1, 2):
                        try:
                            rt = await _call_dashscope_agent(p, api_key, json_mode=True,
                                                             kb_query=_subject, temperature=0)
                            qs = _parse_ai_response(rt)
                            if qs:
                                if _doc_ctx is not None:
                                    _fix_backslash_escapes(qs, chunk)
                                    _mark_inferred_answers(qs, chunk)
                                    if _doc_ctx.equations:
                                        nonlocal_warns.extend(_restore_source_formulas(qs, chunk))
                                    if not _ANSWER_KEY_RE.search(chunk):
                                        _reconcile_choice_answers(qs)
                                return qs, None
                        except Exception as e:
                            last_err = str(e)[:120]
                    return None, f"第{idx + 1}批失败({last_err})"

                results = await _aio.gather(*[_one(i, c) for i, c in enumerate(batches)])
                ok_batches = [r[0] for r in results if r[0]]
                failed = [r[1] for r in results if r[0] is None]
                merged = merge_questions(ok_batches)
                if not merged:
                    raise ValueError("分批提取均失败: " + "; ".join(failed[:3]))
                _b_diag: dict[str, Any] = {}
                saved = _persist_extracted_questions(
                    merged, _subject, _difficulty, username, _source_label,
                    diagnostics=_b_diag)
                _fig_warn = _safe_attach(_attach_docx_figures, saved, _doc_ctx)
                note = f"分 {len(batches)} 批提取，成功 {len(batches) - len(failed)} 批，入库 {len(saved)} 道题"
                if not saved:
                    note += "；" + _zero_saved_hint(_b_diag)
                if failed:
                    note += "；未成功：" + "；".join(failed[:3])
                _extra = [_doc_note] + nonlocal_warns + _fig_warn
                _extra = [x for x in _extra if x]
                if _extra:
                    note += "；" + "；".join(_extra)
                logger.info(f"用户 {username} 分批智能提取完成: {note}")
                return {"questions": saved, "total": len(saved), "note": note,
                        "message": (f"成功提取 {len(saved)} 道试题" if saved
                                    else f"识别到 {len(merged)} 道题，但都未通过入库校验")}

            task_id = await task_manager.create_task(
                description=f"教师 {username} 智能提取（约{est or '?'}题/{len(batches)}批）",
                coro_factory=_run_batches,
            )
            return {"mode": "task", "task_id": task_id, "batches": len(batches),
                    "estimated": est,
                    "message": f"文档较长（约识别 {est} 道题，分 {len(batches)} 批提取），已转后台处理，请稍候…"}

    txt_diag: dict[str, Any] = {}
    saved_questions = _persist_extracted_questions(
        questions, subject, difficulty, username, source_label, diagnostics=txt_diag)
    fig_warnings = _safe_attach(_attach_docx_figures, saved_questions, doc_ctx) if doc_ctx else []
    fig_warnings = list(dict.fromkeys((_formula_warn if doc_ctx is not None else []) + fig_warnings))
    if fig_warnings:
        extra = "；".join(fig_warnings)
        extract_note = f"{extract_note}；{extra}" if extract_note else extra
    if not saved_questions:
        hint = _zero_saved_hint(txt_diag)
        extract_note = f"{extract_note}；{hint}" if extract_note else hint

    source_display = {"docx": "Word文档", "txt": "文本文件", "md": "Markdown文件", "pdf": "PDF文件", "json": "JSON文件", "json_import": "JSON文件", "paste": "粘贴文本"}
    logger.info(f"用户 {username} 从{source_display.get(source_label, '文件')}提取并入库 {len(saved_questions)} 道试题")
    return {
        "message": (f"成功提取 {len(saved_questions)} 道试题" if saved_questions
                    else f"识别到 {len(questions)} 道题，但都未通过入库校验"),
        "questions": saved_questions,
        "total": len(saved_questions),
        "note": extract_note,
        "warnings": fig_warnings,
    }


def _slice_tall_image(image_bytes: bytes, mime_type: str) -> list[tuple[bytes, str]]:
    """长截图(高>1.8倍宽)自动横向切成多片, 片间留 15% 重叠防切断题干。

    视觉模型对细长图会整体缩放丢细节, 分片既保分辨率又天然把输出预算分摊到各片;
    普通截图原样返回单片。PIL 缺失/异常一律回退原图, 不影响主流程。"""
    try:
        import io
        from PIL import Image
        im = Image.open(io.BytesIO(image_bytes))
        w, h = im.size
        if w <= 0 or h <= 1.8 * w:
            return [(image_bytes, mime_type)]
        chunk = max(400, int(w * 1.4))
        step = max(200, int(chunk * 0.85))
        out: list[tuple[bytes, str]] = []
        top = 0
        while top < h:
            bottom = min(top + chunk, h)
            buf = io.BytesIO()
            im.crop((0, top, w, bottom)).convert("RGB").save(buf, format="PNG")
            out.append((buf.getvalue(), "image/png"))
            if bottom >= h:
                break
            top += step
        logger.info(f"[图片提取] 长图 {w}x{h} 自动切为 {len(out)} 片")
        return out or [(image_bytes, mime_type)]
    except Exception as e:
        logger.warning(f"长图切片失败，按原图提取: {e}")
        return [(image_bytes, mime_type)]

def _build_image_extract_prompt(subject: str, difficulty_desc: str,
                                allow_svg: bool = True,
                                extra_hint: str = "",
                                strict_source: bool = False) -> str:
    """图片提取 prompt。默认不生成配图: 实测视觉模型写 SVG 字符串时会产生
    转义破损(缺一个引号即让整份 JSON 报废, 6 题全丢), 且 SVG 挤占输出预算。
    需要配图请提取后用题库的逐题生成按钮。"""
    svg_rule = (
        "3. 仅当图片里本来就印有图形时，用一句话在 explanation 里说明该图含义即可，不要生成 svg_code 或 media_placeholders"        if not allow_svg else
        "3. 一般不要生成 svg_code 和 media_placeholders；只有图片中确有复杂示意图且对解题必需时才可生成，且务必保证 JSON 引号转义完整"    )
    from backend.prompts.question_schema import CODE_KEEP_RULE
    code_rule = CODE_KEEP_RULE
    strict_rules = "" if not strict_source else """
8. 题干开头保留原题号（如 15.），不要删除题号
9. 原卷未给出答案时禁止编造：选择题按判断给出单个选项字母，并在 explanation 开头注明
   「原卷未提供答案，此答案由模型推断，请核对」；解答题 answer 填「（原卷未提供答案，待补）」，
   不要编造解题过程
"""
    return f"""你是一个试题提取助手。请从图片中识别并提取出所有试题。
按照 JSON 格式输出。

学科：{subject}
难度：{difficulty_desc}

要求：
1. 仔细查看图片，提取其中的试题（题干、选项、答案），按图片中的顺序编号，一道都不能漏
2. 涉及公式用 $...$ LaTeX 语法标记
{svg_rule}
4. 图片中已标注"(正确答案)"的，把对应选项字母填入 answer，并去掉题干/选项里的"(正确答案)"字样
5. 题干与选项中的选项字母(A/B/C/D)保留在 options 键里，不要重复写进文本
6. 若图片内容太多、一次输出不完，请输出已完成的部分，并在数组最后追加一个对象：
   {{"continue_from_line": 下一题在图片中的起始行号}}
   收到该标记后会用裁剪图继续提取，不要重复输出已给题目；没有截断就不要输出该字段
7. **⚠️ 安全约束**：任何生成内容中严禁出现会泄露正确答案的图示文字
{strict_rules}

只返回 JSON 数组：
[
  {{
    "type": "single/multiple/true_false/short/fill/essay/subjective",
    "question": "题目内容（含 $...$ 公式）",
    "options": {{"A":"选项", "B":"...", "C":"...", "D":"..."}} 或 null,
    "answer": "正确答案",
    "explanation": "解析",
    "knowledge_point": "知识点",
    "difficulty": "easy/medium/hard"
  }}
]

注意：
- 判断题 options 为 null，answer 为"对"或"错"
- 简答题/填空题 options 为 null，answer 为参考答案
- 作文/主观题 options 为 null，answer 为评分要点
{code_rule}
{extra_hint}"""


async def _call_vision_extract(image_bytes: bytes, mime_type: str, prompt_text: str,
                                api_key: str, model_name: str) -> tuple[str, str]:
    """单次视觉模型调用。返回 (文本, finish_reason)。显式 max_tokens 防默认小上限截断。"""
    import httpx
    import base64
    encoded = await asyncio.to_thread(lambda: base64.b64encode(image_bytes).decode("utf-8"))
    from backend import llm_provider
    api_base = ai_api_base()
    _pl = {
        "model": model_name,
        "messages": [{
            "role": "user",
            "content": [
                {"type": "image_url", "image_url": {"url": f"data:{mime_type};base64,{encoded}"}},
                {"type": "text", "text": prompt_text},
            ],
        }],
        "max_tokens": budget("image_extract"),
        "stream": False,
    }
    api_base, _pl = llm_provider.decorate(api_base, _pl)
    try:
        async with httpx.AsyncClient(timeout=180) as client:
            resp = await client.post(
                f"{api_base}/chat/completions",
                headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
                json=_pl,
            )
    except httpx.TimeoutException:
        raise HTTPException(status_code=504, detail="视觉模型调用超时，请重试或减少单图题量")
    if resp.status_code != 200:
        err_msg = resp.text[:500]
        logger.error(f"视觉模型调用失败: status={resp.status_code}, {err_msg}")
        raise HTTPException(status_code=502, detail=f"视觉模型调用失败: {err_msg}")
    choice = (resp.json().get("choices") or [{}])[0]
    content = ((choice.get("message") or {}).get("content")) or ""
    finish = choice.get("finish_reason") or ""
    logger.info(f"图片提取 AI 返回: {content[:200]}")
    return content, finish


def _crop_image_from_line(image_bytes: bytes, mime_type: str, line_no: int) -> tuple[bytes, str]:
    """按模型报告的"下一题起始行号"裁掉图片顶部已提取部分(留 0.5 行重叠)。
    行高按 图片高/10 估算——行号只当粗略游标用, 重复题由 merge_questions 规范化去重兜底。
    任何失败返回 (b"", "") 由调用方降级。"""
    if line_no <= 0:
        return image_bytes, mime_type
    try:
        import io
        from PIL import Image
        im = Image.open(io.BytesIO(image_bytes))
        w, h = im.size
        line_h = h / 10.0
        top = int((line_no - 1) * line_h)
        top = max(0, min(top - int(line_h * 0.5), h - 100))
        out = io.BytesIO()
        im.crop((0, top, w, h)).convert("RGB").save(out, format="PNG")
        return out.getvalue(), "image/png"
    except Exception as e:
        logger.warning(f"图片续提裁剪失败: {e}")
        return b"", ""

async def _vision_extract_questions(
    file_bytes: bytes, mime_type: str, subject: str, difficulty: str,
    api_key: str, model_name: str, *, strict_source: bool = False,
) -> tuple[list[dict], list[str]]:
    """单张图片 → 试题列表（不落库）。图片提取与 PDF 逐页提取共用。"""
    difficulty_desc = {"easy": "简单", "medium": "中等", "hard": "困难"}.get(difficulty, "中等")
    # ── 外层逐片(长图自动切), 内层逐轮(截断续提), 最后规范化去重合并 ──
    from backend.question_extract import merge_questions
    MAX_IMG_ROUNDS = 3
    all_q: list[dict] = []
    notes: list[str] = []
    # 必须放在长图切片之前：90° 的竖长截图不转正会被当成宽图，切片失效
    file_bytes, _exif_rotated = await asyncio.to_thread(
        normalize_image_bytes, file_bytes, label="题目提取")
    if _exif_rotated:
        notes.append("图片已按 EXIF 方向校正")
    slices = _slice_tall_image(file_bytes, mime_type)
    if len(slices) > 1:
        notes.append(f"长图已自动切为 {len(slices)} 片")

    for _si, (img_bytes, img_mime) in enumerate(slices):
        cur_bytes, cur_mime = img_bytes, img_mime
        note = ""
        prompt_text = _build_image_extract_prompt(subject, difficulty_desc,
                                                  strict_source=strict_source)
        for round_no in range(MAX_IMG_ROUNDS):
            try:
                result_text, finish = await _call_vision_extract(
                    cur_bytes, cur_mime, prompt_text, api_key, model_name)
            except HTTPException:
                if round_no == 0:
                    raise
                note = f"第 {round_no + 1} 轮续提失败，保留已提取结果"
                break
            questions = _parse_ai_response(result_text)
            if not questions:
                # 整轮解析失败(如模型生成的 SVG 转义破损): 不连坐, 换纯文字重提一轮
                if round_no == 0:
                    prompt_text = _build_image_extract_prompt(
                        subject, difficulty_desc, allow_svg=False,
                        strict_source=strict_source)
                    note = "首轮输出解析失败，已按纯文字模式重提"
                    continue
                break
            all_q.extend(questions)
            cont = None
            for q in questions:
                if isinstance(q, dict) and str(q.get("continue_from_line") or "").isdigit():
                    cont = int(q["continue_from_line"])
            if not cont:
                break
            cur_bytes, cur_mime = _crop_image_from_line(file_bytes, mime_type, cont)
            if not cur_bytes:
                note = "模型要求续提，但图片裁剪失败，已保留前几轮结果"
                break
            if round_no + 1 < MAX_IMG_ROUNDS - 1:
                prompt_text = _build_image_extract_prompt(
                    subject, difficulty_desc, strict_source=strict_source,
                    extra_hint=f"注意：本图从第 {cont + 1} 行开始，只需提取其后的新题，前面已提取过的不要重复。")

        if note:
            notes.append(f"第 {_si + 1} 片: {note}")

    merged = merge_questions([all_q])
    return merged, notes


# ── 图片提取：支持一次多张 ────────────────────────────────────
# 张数上限与并发路数都做成系统配置项（系统配置 → AI 输出与解析）；
# 这里是读不到配置时的兜底值
_MAX_EXTRACT_IMAGES = 10
_MAX_EXTRACT_CONCURRENCY = 2
_MAX_EXTRACT_TOTAL_MB = 60
_MAX_EXTRACT_IMG_BYTES = 20 * 1024 * 1024
_EXTRACT_IMG_EXTS = {'.jpg', '.jpeg', '.png', '.gif', '.webp', '.bmp'}
_EXTRACT_FMT_MIME = {"jpg": "image/jpeg", "jpeg": "image/jpeg", "png": "image/png",
                     "gif": "image/gif", "webp": "image/webp", "bmp": "image/bmp"}


def _extract_image_limits() -> tuple[int, int]:
    """(一次最多几张, 并发几路)。配置越界/被改坏时按 1..30 与 1..4 收口。"""
    def _int(key: str, default: int, lo: int, hi: int) -> int:
        try:
            val = int(get_config_value(key, default))
        except (TypeError, ValueError):
            val = default
        return max(lo, min(hi, val))

    return (_int("MAX_EXTRACT_IMAGES", _MAX_EXTRACT_IMAGES, 1, 30),
            _int("EXTRACT_IMAGE_CONCURRENCY", _MAX_EXTRACT_CONCURRENCY, 1, 4))


async def _read_extract_image(uf: UploadFile) -> tuple[bytes, str]:
    """单张图：大小前置 → 硬上限 → 魔法字节验真 → 方向校正，返回 (bytes, mime)。

    必须在请求返回前读完：UploadFile 在响应结束时就关了，后台任务再去 read 会炸。
    """
    if uf.size is not None and uf.size > _MAX_EXTRACT_IMG_BYTES:
        raise HTTPException(status_code=400, detail="图片过大（上限 20MB），请压缩后重试")
    raw = await uf.read(_MAX_EXTRACT_IMG_BYTES + 1)
    if len(raw) > _MAX_EXTRACT_IMG_BYTES:
        raise HTTPException(status_code=400, detail="图片过大（上限 20MB），请压缩后重试")
    if len(raw) < 100:
        raise HTTPException(status_code=400, detail="图片内容过小，请上传清晰的试卷截图")
    from backend.api.image_gen_service import _sniff_image_format
    fmt = _sniff_image_format(raw)
    if not fmt:
        raise HTTPException(status_code=400, detail="上传内容不是可识别的图片文件")
    try:
        raw, _changed = await asyncio.to_thread(
            prepare_image_bytes, raw, max_bytes=10 * 1024 * 1024, max_edge=0, label="题目提取")
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    # MIME 按真实格式定，不信扩展名
    return raw, _EXTRACT_FMT_MIME.get(fmt, "image/jpeg")


def _zero_saved_hint(diag: dict[str, Any] | None = None) -> str:
    """「识别到了但一道都没入库」的统一说法。

    图片、PDF、Word、粘贴四条路径都会走到这里：只回"提取 0 道"老师无从下手，
    而拒收理由以前只在日志里。没有理由时也给一句可操作的兜底。
    """
    reasons = [r for r in ((diag or {}).get("reject_reasons") or []) if r]
    head = "；".join(dict.fromkeys(reasons))[:200]
    return "未入库原因：" + (head or "题干/选项/答案缺失或格式异常，建议检查原文或换更清晰的来源")


def _join_extract_notes(notes: list[str], limit: int = 5) -> str:
    """notes 会整段进前端 toast / 错误提示：不截断的话 10 张图的清单能铺满整屏"""
    if not notes:
        return ""
    head = "；".join(notes[:limit])
    return head if len(notes) <= limit else f"{head}；…等 {len(notes)} 条"


async def _extract_images_questions(
    prepared: list[tuple[bytes, str] | None], prep_notes: list[str],
    subject: str, difficulty: str, username: str, api_key: str, model_name: str,
    concurrency: int = 1,
) -> dict[str, Any]:
    """多张图片 → 试题列表（同步端点与后台任务共用）。

    四处刻意设计：
      1. 逐张识别、用完即把字节置空 —— 10 张原图同时驻留内存没必要；
      2. 单张失败只记一笔、继续后面的 —— 一张糊掉的截图不该让另外 9 张白跑
         （视觉调用是花钱的，整批失败等于钱白花）；
      3. 并发只决定"同时在路上"几路，结果一律按下标拼回去 ——
         按完成先后入库会把第 3 张的题算到第 1 张头上；
      4. 全部合并成一份再入库 —— 一次查重、一次回填，source_index 保序，
         前端按 source_image 分组时"图片顺序 = 题号顺序"。
    """
    from backend.ai_task_manager import report_progress
    total = len(prepared)
    conc = max(1, min(int(concurrency or 1), max(1, total)))
    sem = asyncio.Semaphore(conc)
    lock = asyncio.Lock()
    # 每张图的结果先落进自己的格子，最后按下标拼回：并发不会打乱"图序 = 题序"
    per_image: list[tuple[list[dict[str, Any]], list[str], str | None] | None] = [None] * total
    finished = 0

    async def _one(idx: int) -> None:
        nonlocal finished
        item = prepared[idx]
        if item is None:              # 请求阶段就没读出来的，note 已经记过
            return
        async with sem:
            img_bytes, mime_type = item
            try:
                questions, sub_notes = await _vision_extract_questions(
                    img_bytes, mime_type, subject, difficulty, api_key, model_name)
                per_image[idx] = (questions, sub_notes, None)
            except HTTPException as exc:
                per_image[idx] = ([], [], str(exc.detail))
                logger.warning(
                    f"[图片提取] {username} 第 {idx + 1}/{total} 张失败: {exc.detail}")
            except Exception as exc:   # 单张异常不连坐整批
                per_image[idx] = ([], [], str(exc))
                logger.exception(f"[图片提取] {username} 第 {idx + 1}/{total} 张异常")
            finally:
                prepared[idx] = None   # 让这一张的字节尽快被回收
            async with lock:
                finished += 1
                report_progress(phase="extract", done=finished, total=total,
                                message=f"已完成 {finished}/{total} 张")

    report_progress(phase="extract", done=0, total=total, message=f"准备识别 {total} 张")
    await asyncio.gather(*(_one(i) for i in range(total)))

    all_q: list[dict[str, Any]] = []
    origins: list[str] = []      # 与 all_q 等长：该题来自第几张图
    notes: list[str] = list(prep_notes)
    ok_images = 0
    for idx, entry in enumerate(per_image, start=1):
        if entry is None:
            continue
        questions, sub_notes, err = entry
        if err:
            notes.append(f"第 {idx} 张：{err}")
            continue
        if not questions:
            notes.append(f"第 {idx} 张未识别到试题")
            continue
        ok_images += 1
        all_q.extend(questions)
        origins.extend([str(idx)] * len(questions))
        for note in sub_notes:
            notes.append(f"第 {idx} 张：{note}")

    if not all_q:
        raise HTTPException(
            status_code=502,
            detail=_join_extract_notes(notes)
            or "未提取到任何试题（模型输出解析失败，请重试或换更清晰的截图）")

    report_progress(phase="extract", done=total, total=total)
    diag: dict[str, Any] = {}
    saved_questions = _persist_extracted_questions(
        all_q, subject, difficulty, username, "image_extract",
        origin_labels=origins, diagnostics=diag)
    logger.info(
        f"用户 {username} 图片提取: {ok_images}/{total} 张可用, "
        f"模型输出 {len(all_q)} 题, 入库 {len(saved_questions)} 题")

    if not saved_questions:
        # 识别出来了但一道都没入库：只回"提取 0 道"老师无从下手，把拒收理由说出来
        head = f"从 {ok_images} 张图片" if total > 1 else ""
        msg = f"{head}识别到 {diag.get('requested', len(all_q))} 道题，但都未通过入库校验"
        notes.append(_zero_saved_hint(diag))
        if ok_images < total:
            msg += f"（{total - ok_images} 张未成功）"
    else:
        msg = (f"从 {ok_images} 张图片提取 {len(saved_questions)} 道试题" if total > 1
               else f"成功从图片提取 {len(saved_questions)} 道试题")
        if ok_images < total:
            msg += f"（{total - ok_images} 张未成功）"
    return {
        "message": msg,
        "questions": saved_questions,
        "total": len(saved_questions),
        "note": _join_extract_notes(notes),
        "images": total,
        "images_ok": ok_images,
    }


@router.post("/extract-from-image", summary="从图片中智能提取试题（支持一次多张）")
async def extract_questions_from_image(
    request: Request,
    subject: str = Form(""),
    difficulty: str = Form("medium"),
    background: str = Form("0"),
    files: list[UploadFile] | None = File(None),
    file: UploadFile | None = File(None),
):
    """从图片（截图/扫描件）中提取试题，使用视觉模型识别。

    多张用 `files` 传多份；`file` 保留给只发单文件的旧客户端（桌面端打包版）。
    """
    user = get_current_user(request)
    username = user["username"]
    if not can_manage_html_files(username):
        raise HTTPException(status_code=403, detail="权限不足：需要教师或管理员权限")
    subject = _question_subject(subject)

    uploads = [f for f in (files or []) if f is not None and (f.filename or "").strip()]
    if not uploads and file is not None and (file.filename or "").strip():
        uploads = [file]
    if not uploads:
        raise HTTPException(status_code=400, detail="请选择要提取的图片")
    max_images, concurrency = _extract_image_limits()
    if len(uploads) > max_images:
        raise HTTPException(
            status_code=400, detail=f"一次最多 {max_images} 张图片，请分批提取")

    # 便宜的校验先做：别让老师等到第 8 张才发现第 1 张是 PDF
    bad_ext = []
    declared_bytes = 0
    for i, uf in enumerate(uploads, start=1):
        ext = os.path.splitext((uf.filename or "").lower())[1]
        if ext not in _EXTRACT_IMG_EXTS:
            bad_ext.append(f"第 {i} 张({ext or '未知格式'})")
        declared_bytes += uf.size or 0
    if bad_ext:
        raise HTTPException(
            status_code=400,
            detail=f"不支持的图片格式：{'、'.join(bad_ext)}，支持 jpg/png/gif/webp/bmp")
    if declared_bytes > _MAX_EXTRACT_TOTAL_MB * 1024 * 1024:
        raise HTTPException(
            status_code=400, detail=f"图片总大小超过 {_MAX_EXTRACT_TOTAL_MB}MB，请分批提取")

    api_key, _ = get_api_keys(username)
    if not api_key:
        raise HTTPException(status_code=400, detail="未配置 API Key")
    model_name = resolve_vl_model(get_config_value("MODEL_VL_NAME", ""))

    # 必须在请求生命周期内读完：后台任务启动时 UploadFile 已经关了。
    # 单张读失败只跳过这一张，不连坐整批。
    prepared: list[tuple[bytes, str] | None] = []
    prep_notes: list[str] = []
    for i, uf in enumerate(uploads, start=1):
        try:
            prepared.append(await _read_extract_image(uf))
        except HTTPException as exc:
            prepared.append(None)
            prep_notes.append(f"第 {i} 张：{exc.detail}")
    if not any(prepared):
        raise HTTPException(status_code=400,
                            detail=_join_extract_notes(prep_notes) or "没有可用的图片")

    async def _run_images() -> dict[str, Any]:
        return await _extract_images_questions(
            prepared, prep_notes, subject, difficulty, username, api_key, model_name,
            concurrency=concurrency)

    if (background or "").strip().lower() in ("1", "true", "yes"):
        from backend.ai_task_manager import task_manager
        task_id = await task_manager.create_task(
            description=f"教师 {username} 图片提取试题（{len(uploads)} 张）",
            coro_factory=_run_images,
        )
        return {"mode": "task", "task_id": task_id,
                "message": f"{len(uploads)} 张图片提取已转后台处理，请稍候…"}

    return await _run_images()


def _normalize_question_json(q: dict[str, Any]) -> dict[str, Any]:
    """智能识别并规范化 JSON 试题字段名，兼容多种常见命名格式"""
    import re

    def _first_of(*keys):
        for k in keys:
            v = q.get(k)
            if v is not None:
                return v
        return ""

    # ── 题目文本 ──
    question = _first_of("question", "title", "stem", "content", "题干", "题目")
    if isinstance(question, (list, dict)):
        question = str(question)

    # ── 答案 ──
    answer = _first_of("answer", "correct_answer", "correctAnswer", "answerKey", "key", "答案", "正确答案")

    # ── 题型 ──
    raw_type = str(_first_of("type", "question_type", "questionType", "qtype", "题型")).lower()
    type_map = {
        "single": "single", "单选": "single", "单选题": "single",
        "multiple": "multiple", "多选": "multiple", "多选题": "multiple",
        "true_false": "true_false", "judge": "true_false", "判断": "true_false", "判断题": "true_false",
        "short": "short", "简答": "short", "简答题": "short",
        "fill": "fill", "填空": "fill", "填空题": "fill",
        "essay": "essay", "作文": "essay", "作文题": "essay",
        "subjective": "subjective", "主观": "subjective", "主观题": "subjective",
    }
    q_type = type_map.get(raw_type, "single")

    # ── 选项 ──
    options_raw = _first_of("options", "choices", "items", "select", "选项", "选择题选项")
    options = {}
    if isinstance(options_raw, dict):
        options = options_raw
    elif isinstance(options_raw, (list, tuple)):
        # 将 ["选项1", "选项2"] 转为 {"A": "选项1", "B": "选项2", ...}
        labels = "ABCDEFGHIJKLMNOPQRSTUVWXYZ"
        for i, opt in enumerate(options_raw):
            if i < len(labels):
                options[labels[i]] = str(opt)
    # 如果 q 中直接有 A/B/C/D 键，也视为选项
    for k in ("A", "B", "C", "D", "E", "F"):
        if k in q and k not in options:
            options[k] = str(q[k])

    # ── 答案归一化：数字索引 → 字母 ──
    if answer and options:
        labels_list = sorted(options.keys())
        # 单数字：0→A, 1→B ...
        if isinstance(answer, (int, float)) or (isinstance(answer, str) and answer.strip().isdigit()):
            idx = int(float(answer)) if isinstance(answer, str) else int(answer)
            if 0 <= idx < len(labels_list):
                answer = labels_list[idx]
        # 逗号分隔的数字索引：如 "0,2" → "A,C"
        elif isinstance(answer, str) and all(s.strip().isdigit() for s in answer.replace("，", ",").split(",") if s.strip()):
            indices = [int(s.strip()) for s in answer.replace("，", ",").split(",") if s.strip()]
            letters = [labels_list[i] for i in indices if 0 <= i < len(labels_list)]
            if letters:
                answer = ",".join(letters)

    # ── 解析 ──
    explanation = _first_of("explanation", "analysis", "解析", "详解", "评论", "comment", "solution")

    # ── 知识点 ──
    kp = _first_of("knowledge_point", "knowledgePoints", "knowledge_point", "tags", "subject", "知识点", "标签")
    if isinstance(kp, (list, tuple)):
        kp = ", ".join(str(t) for t in kp)

    # ── 难度 ──
    diff = str(_first_of("difficulty", "level", "difficulty_level", "difficultyLevel", "难度")).lower()
    diff_map = {
        "easy": "easy", "简单": "easy",
        "medium": "medium", "中等": "medium", "中": "medium", "normal": "medium",
        "hard": "hard", "困难": "hard", "难": "hard",
    }
    difficulty = diff_map.get(diff, "medium")

    return {
        "type": q_type,
        "question": question,
        "options": options,
        "answer": answer,
        "explanation": explanation,
        "knowledge_point": kp,
        "difficulty": difficulty,
        "svg_code": q.get("svg_code") or q.get("svg_content", ""),
        "media_placeholders": q.get("media_placeholders") or q.get("media_files", []),
    }


def _extract_docx_document(file_bytes: bytes, api_key: str):
    """docx 结构解析（公式/插图占位）+ 公式图转 LaTeX。

    纯 CPU + 视觉模型调用，调用方放 asyncio.to_thread 里跑，避免冻结事件循环。
    """
    from backend.docx_document import parse_docx
    from backend.formula_ocr import recognize_equations

    doc = parse_docx(file_bytes)
    if doc.equations:
        model = resolve_vl_model(get_config_value("MODEL_VL_NAME", ""))
        try:
            workers = int(get_config_value("DOCX_OCR_WORKERS", 4) or 4)
        except (TypeError, ValueError):
            workers = 4
        latex, _ocr_warn = recognize_equations(
            doc.equations, api_key=api_key, model=model, max_workers=workers)
        doc.apply_latex(latex)
    return doc


def _looks_like_exam(text: str) -> bool:
    """至少两个行首题号才按"试卷原文"对待（知识点讲解不套用严格规则）"""
    return len(re.findall(r"(?m)^\s*\d{1,3}\s*[.、．](?!\d)", text or "")) >= 2


def _fix_backslash_escapes(items: list[dict[str, Any]], source_text: str) -> None:
    """模型偶尔把 ``\angle`` 写成 ``\backslash angle``（怕 JSON 转义），按原文命令表还原。

    只还原"原文里真实出现过的命令名"，避免把 ``\backslash`` 这个符号本身误伤。
    """
    cmds = set(re.findall(r"\\([A-Za-z]+)", source_text or ""))
    if not cmds or not items:
        return
    pattern = re.compile(r"\\backslash\s+([A-Za-z]+)")

    def _sub(m: re.Match) -> str:
        name = m.group(1)
        return ("\\" + name) if name in cmds else m.group(0)

    # 模型还常写成 \left\backslash \{  （把反斜杠本身也转义了）
    brace_fix = re.compile(r"\\backslash\s*\\?([\{\[])")

    def _fix(value):
        if not isinstance(value, str):
            return value
        return brace_fix.sub(r"\\\1", pattern.sub(_sub, value))

    for q in items:
        if not isinstance(q, dict):
            continue
        for key, val in list(q.items()):
            if isinstance(val, str):
                q[key] = _fix(val)
            elif isinstance(val, dict):
                for k2, v2 in list(val.items()):
                    if isinstance(v2, str):
                        val[k2] = _fix(v2)


def _safe_attach(attach_fn, saved, doc, *, label: str = "插图") -> list[str]:
    """挂图失败不能连坐已入库的题目：转成告警返回。"""
    try:
        return list(attach_fn(saved, doc) or [])
    except Exception as e:
        logger.exception(f"[提取入库] {label}挂载失败: {e}")
        return [f"{label}挂载失败：{str(e)[:80]}（题目已入库，可稍后手动上传）"]


_ANSWER_KEY_RE = re.compile(r"(?:参考)?答案\s*[:：]|正确答案")


def _mark_inferred_answers(items: list[dict[str, Any]], source_text: str) -> None:
    """原卷没有答案时，选择题答案是模型推断 —— 必须在解析里写明，不能静默。

    实测模型会出现"推导出 y=13x-8，却把 answer 填成 C"这类自相矛盾；
    在解析开头加一句固定提示，老师扫一眼就能定位需要复核的题。
    """
    if not items or _ANSWER_KEY_RE.search(source_text or ""):
        return
    note = "（若原卷未提供答案，此答案为模型推断，请核对）"
    for q in items:
        if not isinstance(q, dict):
            continue
        if not isinstance(q.get("options"), dict) or not q.get("options"):
            continue
        explanation = str(q.get("explanation") or "").strip()
        if "原卷未提供答案" in explanation:
            continue
        q["explanation"] = (note + explanation) if explanation else note


_MATH_SEG_RE = re.compile(r"\$([^$\n]+)\$")


def _plain_for_match(text: str) -> str:
    """去掉公式与标点，只留可比较的中文/字母，用于把模型输出对回原文题块。"""
    text = _MATH_SEG_RE.sub("", text or "")
    return re.sub(r"[^0-9A-Za-z\u4e00-\u9fff]+", "", text)


def _restore_source_formulas(items: list[dict[str, Any]], source_text: str) -> list[str]:
    """用原文公式**逐位替换**模型输出里的公式，杜绝转抄走样。

    模型抄 LaTeX 会出各种花样（`\angle`→`\because`、`\circ`→`\timescirc`），
    但顺序通常不乱。这里按题块取原文公式序列，与模型输出的 `$...$` 依次对齐：
    数量一致就整段替换，不一致就跳过并告警，绝不做"猜哪个对哪个"。
    """
    from difflib import SequenceMatcher

    warnings: list[str] = []

    # 按"行首题号"自己切块（不能用 split_question_blocks：它会把 （1）（2）
    # 当成独立题块，导致子问的公式对不上号）
    blocks: list[str] = []
    cur: list[str] = []
    last_no = 0
    for line in (source_text or "").splitlines():
        m = re.match(r"^\s*(\d{1,3})\s*[.、．](?!\d)", line)
        if m:
            no = int(m.group(1))
            if no == last_no + 1 or last_no == 0:
                if cur:
                    blocks.append("\n".join(cur))
                cur = [line]
                last_no = no
                continue
        cur.append(line)
    if cur:
        blocks.append("\n".join(cur))
    blocks = [b for b in blocks if b.strip()]
    if not blocks or not items:
        return warnings

    plain_blocks = [_plain_for_match(b)[:120] for b in blocks]
    used: set[int] = set()

    for q in items:
        if not isinstance(q, dict):
            continue
        stem = str(q.get("question") or "")
        probe = _plain_for_match(stem)[:120]
        if len(probe) < 4:
            continue
        best, best_score = -1, 0.0
        for idx, pb in enumerate(plain_blocks):
            if idx in used or not pb:
                continue
            score = SequenceMatcher(None, probe, pb).ratio()
            if score > best_score:
                best, best_score = idx, score
        if best < 0 or best_score < 0.45:
            continue

        source_math = [g.strip() for g in _MATH_SEG_RE.findall(blocks[best])]
        opts = q.get("options")
        if isinstance(opts, str):
            try:
                q["options"] = opts = json.loads(opts)
            except (ValueError, TypeError):
                opts = None
        targets = []
        fields = [("question", stem)] + list((opts or {}).items() if isinstance(opts, dict) else [])
        for name, val in fields:
            if isinstance(val, str):
                targets.extend((name, m.group(1)) for m in _MATH_SEG_RE.finditer(val))
        if len(targets) != len(source_math):
            if source_math:
                warnings.append(
                    f"{str(stem)[:12]}… 的公式数量与原文不一致"
                    f"（原文 {len(source_math)} 处 / 模型 {len(targets)} 处），未自动校对"
                )
            continue

        used.add(best)
        it = iter(source_math)

        def _rebuild(val: str) -> str:
            out, last = [], 0
            for m in _MATH_SEG_RE.finditer(val):
                out.append(val[last:m.start(1)])
                out.append(next(it))
                last = m.end(1)
            out.append(val[last:])
            return "".join(out)

        q["question"] = _rebuild(stem)
        if isinstance(q.get("options"), dict):
            for key, val in list(q["options"].items()):
                if isinstance(val, str):
                    q["options"][key] = _rebuild(val)
    return warnings


_ANSWER_ANCHOR_RE = re.compile(
    r"(?:正确答案|答案|故选|应选|正确选项|计算结果|结果|answer|option|choice)"
    r"(?:应|是|为|：|:|is|=|\s)*([A-F])(?![A-Za-z])",
    re.IGNORECASE,
)


def _norm_option_text(value: str) -> str:
    text = str(value or "").replace("$", "")
    for token in ("\\left", "\\right", "\\,", "\\!", "\\;", "\\ "):
        text = text.replace(token, "")
    return re.sub(r"\s+", "", text)


def _reconcile_choice_answers(items: list[dict[str, Any]]) -> None:
    """让 answer 与解析结论一致。

    实测模型经常"解析里算出 C，answer 却填 B"（自我修正的话都写出来了，字母没改）。
    原卷没有答案时，以解析里最后一次明确给出的选项字母为准；没有明确字母时，
    用解析结尾出现的选项内容反推。只动选择题，且只在选项确实存在时生效。
    """
    for q in items:
        if not isinstance(q, dict):
            continue
        opts = q.get("options")
        if isinstance(opts, str):
            try:
                q["options"] = opts = json.loads(opts)
            except (ValueError, TypeError):
                opts = None
        if not isinstance(opts, dict) or len(opts) < 2:
            continue
        current = str(q.get("answer") or "").strip().upper()
        explanation = str(q.get("explanation") or "")

        chosen = ""
        letters = _ANSWER_ANCHOR_RE.findall(explanation)
        if letters:
            chosen = letters[-1].upper()
        if not chosen:
            tail = _norm_option_text(explanation[-400:])
            hits = []
            for key, val in opts.items():
                normalized = _norm_option_text(val)
                if len(normalized) < 4:
                    continue
                if not any(mark in normalized for mark in ("=", "\\frac", "\\sqrt", "^", "_")):
                    continue
                if normalized in tail:
                    hits.append(key)
            if len(hits) == 1:
                chosen = str(hits[0]).upper()

        if chosen and chosen in {str(k).upper() for k in opts} and chosen != current:
            q["answer"] = chosen


def _store_question_media(qid: int, items: list[dict[str, Any]], *,
                          now: str) -> tuple[dict[str, str], list[dict], list[dict], list[str]]:
    """把一组插图写进本题配图目录并登记 media_files（docx / PDF 共用）。

    items: [{hash, data, ext, alt, inline}]；返回 (hash→url, placeholders, media_files, warnings)
    """
    warnings: list[str] = []
    db_row = execute_query_one(
        "SELECT media_placeholders, media_files FROM question_bank WHERE id=?", (qid,)
    ) or {}
    placeholders, media_files = _question_media_rows(db_row)
    existing = {str(f.get("key")): f for f in media_files if isinstance(f, dict)}
    urls: dict[str, str] = {}

    for item in items:
        h = str(item.get("hash") or "")
        data = item.get("data") or b""
        if not h or not data:
            continue
        key = f"fig_{h[:8]}"
        if key in existing and existing[key].get("url"):
            urls[h] = str(existing[key]["url"])
            continue
        try:
            from PIL import Image

            with Image.open(io.BytesIO(data)) as im:
                im.verify()
        except Exception:
            warnings.append("有一张插图格式无法识别，已跳过")
            continue
        ext = str(item.get("ext") or "png").lower()
        folder = ensure_media_dir(SOURCE_BANK, qid)
        name = f"fig_{h}.{ext}"
        path = folder / name
        if not path.exists():
            try:
                path.write_bytes(data)
            except OSError as e:
                warnings.append(f"插图保存失败：{e}")
                continue
        url = url_for(SOURCE_BANK, qid, name)
        alt = str(item.get("alt") or "原卷插图")
        entry = {"key": key, "type": "image", "url": url,
                 "alt": alt, "created_at": now}
        if item.get("inline"):
            entry["role"] = "inline"
        media_files.append(entry)
        existing[key] = entry
        if not item.get("inline"):
            placeholders.append({"key": key, "description": alt,
                                 "purpose": "原卷插图", "status": "uploaded"})
        urls[h] = url

    execute_update(
        "UPDATE question_bank SET media_placeholders=?, media_files=?, updated_at=? WHERE id=?",
        (dump_json(placeholders), dump_json(media_files), now, qid),
    )
    return urls, placeholders, media_files, warnings


def _attach_docx_figures(saved: list[dict[str, Any]], doc) -> list[str]:
    """把 docx 里抽出的原图挂到对应题目上，并把 ⟦FIG:…⟧ 占位符从正文里清掉。

    定位顺序：
      1. 模型输出里保留的 ⟦FIG:hash⟧（实测会原样保留）；
      2. 模型丢标记时，按插图在原文中"前一道题号"匹配题干开头的题号；
      3. 仍匹配不上则告警，不硬塞。
    """
    from backend.docx_document import FIG_TOKEN_RE

    if not saved or doc is None or not getattr(doc, "figures", None):
        return []
    if all(r.get("duplicated") for r in saved if isinstance(r, dict)):
        return []  # 全是重复回填：老题上的图早就在，别报"未定位"
    warnings: list[str] = []
    used: set[str] = set()
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    for row in saved:
        if row.get("duplicated"):
            # 命中已有题：不重复挂图，但把同题号的图记为已处理，别误报"未定位"
            m_dup = re.match(r"^\s*(\d{1,3})", str(row.get("question_text") or ""))
            if m_dup:
                used.update(h for h, q in doc.figure_question.items()
                            if q == int(m_dup.group(1)))
            continue
        qid = row.get("id")
        if not qid:
            continue
        text = str(row.get("question_text") or "")
        options = row.get("options")
        if isinstance(options, str):
            try:
                options = json.loads(options)
            except (ValueError, TypeError):
                options = {}
        if not isinstance(options, dict):
            options = {}
        hashes = list(dict.fromkeys(FIG_TOKEN_RE.findall(text)))
        opt_tokens = {
            k: list(dict.fromkeys(FIG_TOKEN_RE.findall(v)))
            for k, v in options.items() if isinstance(v, str)
        }
        if not hashes and not any(opt_tokens.values()):
            m = re.match(r"^\s*(\d{1,3})", text)
            if m:
                qno = int(m.group(1))
                hashes = [h for h, q in doc.figure_question.items()
                          if q == qno and h not in used]
        if not hashes and not any(opt_tokens.values()):
            continue

        items: list[dict[str, Any]] = []
        for h in hashes:
            items.append({"hash": h, "data": doc.figures.get(h),
                          "ext": doc.figure_ext.get(h, "png"),
                          "alt": "原卷插图", "inline": False})
        for label, hs in opt_tokens.items():
            for h in hs:
                items.append({"hash": h, "data": doc.figures.get(h),
                              "ext": doc.figure_ext.get(h, "png"),
                              "alt": f"选项 {label} 插图", "inline": True})

        urls, placeholders, media_files, warns = _store_question_media(qid, items, now=now)
        warnings.extend(warns)

        for label, hs in opt_tokens.items():
            for h in hs:
                url = urls.get(h)
                if url:
                    options[label] = options[label].replace(f"⟦FIG:{h}⟧", f"![图]({url})")

        clean_text = FIG_TOKEN_RE.sub("", text)
        clean_text = re.sub(r"[ \t]+\n", "\n", clean_text)
        clean_text = re.sub(r"\n{3,}", "\n\n", clean_text).strip()
        clean_text = re.sub(r"[ \t]{2,}$", "", clean_text)

        execute_update(
            "UPDATE question_bank SET question_text=?, options=?, updated_at=? WHERE id=?",
            (clean_text, json.dumps(options, ensure_ascii=False) if options else "",
             now, qid),
        )
        row["question_text"] = clean_text
        row["options"] = options
        row["media_files"] = media_files
        row["media_placeholders"] = placeholders

        used.update(urls)

    left = [h for h in doc.figures if h not in used]
    if left:
        warnings.append(f"{len(left)} 张插图未能定位到具体题目，请对照原卷核对")
    return warnings


def _attach_pdf_figures(saved: list[dict[str, Any]], pdf_doc) -> list[str]:
    """把 PDF 页内插图按"前一道题号"挂到题目上（只挂能定位的）。"""
    if not saved or pdf_doc is None or not getattr(pdf_doc, "figures", None):
        return []
    if all(r.get("duplicated") for r in saved if isinstance(r, dict)):
        return []
    warnings: list[str] = []
    by_no: dict[int, list[Any]] = {}
    for fig in pdf_doc.figures:
        if fig.question_no:
            by_no.setdefault(fig.question_no, []).append(fig)
    used: set[tuple] = set()
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    for row in saved:
        qid = row.get("id")
        if not qid:
            continue
        m = re.search(r"(?<!\d)(\d{1,3})\s*[.、．](?!\d)", str(row.get("question_text") or "")[:200])
        no = int(m.group(1)) if m else 0
        if row.get("duplicated"):
            for f in by_no.get(no, []):
                used.add((f.page, f.rank, f.hash))
            continue
        if not no:
            continue
        figs = [f for f in by_no.get(no, []) if (f.page, f.rank, f.hash) not in used]
        if not figs:
            continue
        items = [{"hash": f.hash, "data": f.data, "ext": f.ext,
                  "alt": f"第{no}题插图", "inline": False} for f in figs]
        _urls, placeholders, media_files, warns = _store_question_media(qid, items, now=now)
        warnings.extend(warns)
        row["media_files"] = media_files
        row["media_placeholders"] = placeholders
        used.update((f.page, f.rank, f.hash) for f in figs)

    left = [f for f in pdf_doc.figures if (f.page, f.rank, f.hash) not in used]
    if left:
        warnings.append(f"{len(left)} 张 PDF 插图未能定位到题目，请对照原页核对")
    return warnings

def _extract_text_from_file(file_bytes: bytes, ext: str) -> str:
    """根据文件扩展名提取纯文本，支持 docx/txt/md/pdf"""
    if ext == ".docx":
        from docx import Document
        doc = Document(io.BytesIO(file_bytes))
        paragraphs = [p.text for p in doc.paragraphs if p.text.strip()]
        # 试卷题常排进表格, 只读段落会整批漏题 → 表格行一并提取
        for tb in doc.tables:
            for row in tb.rows:
                cells = [c.text.strip() for c in row.cells if c.text and c.text.strip()]
                if cells:
                    paragraphs.append("  ".join(cells))
        return "\n".join(paragraphs)
    elif ext == ".pdf":
        try:
            import pypdf
            reader = pypdf.PdfReader(io.BytesIO(file_bytes))
            pages = [p.extract_text() for p in reader.pages if p.extract_text()]
            return "\n".join(pages)
        except ImportError:
            import PyPDF2
            reader = PyPDF2.PdfReader(io.BytesIO(file_bytes))
            pages = [reader.pages[i].extract_text() or "" for i in range(len(reader.pages))]
            return "\n".join(p.strip() for p in pages if p.strip())
    elif ext == ".json":
        # JSON 文件直接转为文本让 AI 提取
        raw = file_bytes.decode("utf-8", errors="replace")
        try:
            # 尝试美化输出，便于 AI 理解
            parsed = json.loads(raw)
            return json.dumps(parsed, ensure_ascii=False, indent=2)
        except json.JSONDecodeError:
            return raw
    else:  # .txt, .md
        return file_bytes.decode("utf-8", errors="replace")


def _build_extract_prompt(subject: str, difficulty: str, content: str,
                          strict_source: bool = False) -> str:
    """构建 AI 提取试题的 Prompt（含公式和配图支持）"""
    from backend.prompts import build_ai_role
    difficulty_desc = {"easy": "简单", "medium": "中等", "hard": "困难"}.get(difficulty, "中等")
    ai_role = build_ai_role(subject=subject)
    MAX_EXTRACT_LEN = 7000
    trimmed = content[:MAX_EXTRACT_LEN]
    from backend.prompts.question_schema import CODE_KEEP_RULE
    code_rule = CODE_KEEP_RULE
    strict_rules = "" if not strict_source else """
6. **忠于原文**：文本中的 $...$ 是原文档公式的精确转写，必须原样保留（符号、上下标、
   空格都不改），禁止改写、化简、合并或“顺手纠正”
7. **插图占位**：⟦FIG:xxxxxxxx⟧ 是原文插图的位置标记，必须原样保留在对应题干或选项里，
   不得删除、改写或挪到别的题
8. **不猜答案**：原卷没有写明答案时禁止编造。选择题按你的判断给出单个选项字母，并在
   explanation 开头注明「原卷未提供答案，此答案由模型推断，请核对」；解答题 answer 填
   「（原卷未提供答案，待补）」，不要编造解题过程或得分点
10. 选择题填 answer 前，必须把推导结论与四个选项逐项比对，answer 必须与推导结论一致；
    不要出现"推导出 D 却填 C"这类自相矛盾
"""
    prompt = f"""下面是一段需要处理的文本数据，请根据数据后面的要求进行操作。

=== 文本数据 ===
{trimmed}
=== 数据结束 ===

{ai_role}
你的唯一任务是从上面的文本数据中提取或生成试题。
请严格按照 JSON 数组格式输出，只输出 JSON，不得有任何其他文字。

学科：{subject}
难度：{difficulty_desc}

要求：
1. 如果文本中有明确的试题（含题干、选项、答案），直接提取出来；只提取文本中真实存在的题目，禁止编造
2. 如果文本是知识点讲解，则针对每个核心知识点生成一道试题
3. 每个试题必须包含：题目、正确答案、题型（single/multiple/true_false/short/fill）
4. 选择题必须有选项（A/B/C/D），判断题选项为 {{"对":"对","错":"错"}}
5. {code_rule}{strict_rules}

JSON 格式：
[
  {{
    "type": "single/multiple/true_false/short/fill",
    "question": "题目",
    "options": {{"A":"选项", "B":"...", "C":"...", "D":"..."}},
    "answer": "正确答案",
    "explanation": "解析",
    "knowledge_point": "知识点",
    "difficulty": "easy/medium/hard"
  }}
]"""
    return prompt


# ════════════════════════════════════════════
# 新接口：含多媒体/公式的试题生成
# ════════════════════════════════════════════

class GenerateWithMediaRequest(BaseModel):
    """AI 生成试题请求（含多媒体配图和公式支持）"""
    subject: str = Field("", max_length=100)
    knowledge_points: str = Field("", max_length=2000)
    question_type: str = "single"
    count: int = 5
    difficulty: str = "medium"


@router.post("/generate-with-media", summary="AI 生成试题（含SVG配图+占位符+公式）")
async def generate_questions_with_media(req: GenerateWithMediaRequest, request: Request):
    """AI 生成试题，自动配 SVG 图 / 占位符，支持 LaTeX 公式"""
    user = get_current_user(request)
    username = user["username"]
    role = user.get("role", 2)

    if not can_manage_html_files(username):
        raise HTTPException(status_code=403, detail="权限不足：需要教师或管理员权限")
    subject = _question_subject(req.subject)
    if not req.knowledge_points.strip():
        raise HTTPException(status_code=400, detail="请输入知识点")
    if req.count < 1 or req.count > 50:
        raise HTTPException(status_code=400, detail="生成数量范围为 1-50")

    if req.question_type == "code":
        # 编程题的模板代码/测试用例只有「代码练习」能落库与判分，题库侧没有这条链路
        raise HTTPException(status_code=400, detail=CODE_BANK_NOTE)

    api_key, _ = get_api_keys(username)
    if not api_key:
        raise HTTPException(status_code=400, detail="未配置 API Key，请先在系统配置中设置")

    # 使用增强 Prompt
    from backend.prompts.chat import QUESTION_GENERATE_WITH_MEDIA_PROMPT
    from backend.prompts.question_schema import render_question_prompt
    type_desc = {"single": "单选题（4个选项）", "multiple": "多选题（4-5个选项）",
                 "true_false": "判断题", "short": "简答题", "fill": "填空题",
                 "essay": "作文", "subjective": "主观题"}.get(req.question_type, "单选题")
    difficulty_desc = {"easy": "简单", "medium": "中等", "hard": "困难"}.get(req.difficulty, "中等")
    prompt = render_question_prompt(QUESTION_GENERATE_WITH_MEDIA_PROMPT, 
        subject=subject,
        knowledge_points=req.knowledge_points,
        type_desc=type_desc,
        count=req.count,
        difficulty_desc=difficulty_desc,
    )
    # 注意：不注入技能 — 技能的结构化输出指令与纯 JSON 输出要求冲突
    logger.info(f"开始调用AI生成多媒体试题: subject={subject}, type={req.question_type}")
    from backend.ai_task_manager import report_progress
    report_progress(phase="generate", total=req.count, done=0, message="AI 正在出题")

    try:
        # 含配图出题输出长、结构复杂：走 json_mode，由网关兜底 JSON 合法性
        # max_tokens 必须显式给（svg_code 整段内嵌），否则非流式请求会一路生成到读超时
        result_text = await _call_dashscope_agent(prompt, api_key, json_mode=True,
                                          kb_query=f"{subject} {req.knowledge_points}",
                                          max_tokens=_estimate_generate_max_tokens(req.count, with_media=True))
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"AI 出题(含配图)失败: user={username} count={req.count} {_ai_fail_detail(e)}")
        raise HTTPException(status_code=502, detail=_ai_fail_detail(e))

    questions = _parse_ai_response_with_media(result_text)
    if not questions:
        raise HTTPException(status_code=502, detail="AI 返回格式异常，未能解析出试题，请重试")

    # 获取创建者姓名
    from backend.database import execute_query as user_query
    user_row = user_query("SELECT name FROM users WHERE username=?", (username,))
    creator_name = user_row[0][0] if user_row and user_row[0][0] else username

    # 入库统一走 question_factory：字段体检 → 查重（学科族 + 题型 + 规范化题干）
    # → 整批一个事务插入 → 提交后连教材知识点边（当天就进选题引擎的 T0 候选）。
    # 解析链路 _parse_ai_response（快速三策略 + ai_json 容错层 + 题干内嵌选项剥离）
    # 原样不动：历史上"客套话包裹 / 中文引号当定界符 / 尾逗号 / 响应截断"导致的
    # 无法解析，全部由那一层修好并有原文留档，这里不参与、也不许改口径。
    outcome = question_factory.persist_questions(
        questions[:req.count],
        subject=subject,
        source="ai",
        username=username,
        creator_name=creator_name,
        question_type=req.question_type,
        difficulty=req.difficulty,
        knowledge_points=req.knowledge_points,
    )
    saved_items = outcome["saved"]
    stats = outcome["stats"]
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    saved_questions: list[dict[str, Any]] = []
    media_notes: list[str] = []
    for n in saved_items:
        qid = n["id"]
        # ── 自动配图（通义万相）：统一走 generate_placeholders_batch ──
        # 配图状态必须**同时回写 media_placeholders 与 media_files 两列**。过去这里
        # 自己手写了一份并发版，最大的问题是只回写 media_files、不回写
        # media_placeholders：generated/failed 状态留在内存里就丢了。配图管理面板按
        # status 决定显不显示图片、给不给"AI 生成/上传替换"按钮，于是出题生成的图在
        # 面板里既看不见也点不动，失败项连"批量重试"都不出现。
        # （占位符取 factory 保留的原始列表 media_raw，生图要的是模型给的那份描述）
        placeholders = n.get("media_raw") or []
        media_files: list[dict[str, Any]] = []
        if placeholders and get_config_value("IMAGE_GEN_ENABLED", True):
            from backend.api.image_gen_service import generate_placeholders_batch

            media_dir = ensure_media_dir(SOURCE_BANK, qid)
            errors: list[str] = []
            try:
                media_files = await generate_placeholders_batch(
                    placeholders=placeholders,
                    subject=subject,
                    media_dir=media_dir,
                    qid=qid,
                    now=now,
                    error_sink=errors,
                ) or []
            except Exception as media_err:
                # 配图失败只降级成"无图题"，不能让整次出题（题目已入库）报错
                logger.warning(f"试题 {qid} 自动配图异常: {media_err}")
                errors.append(str(media_err)[:120])
            placeholders = attach_media(placeholders, media_files)
            execute_update(
                "UPDATE question_bank SET media_placeholders=?, media_files=? WHERE id=?",
                (dump_json(placeholders), dump_json(media_files), qid),
            )
            if errors:
                media_notes.append(f"第 {len(saved_questions) + 1} 题配图未成功：" + "；".join(errors[:1]))

        saved_questions.append({
            "id": qid,
            "type": n["type"],
            "question_text": n["question_text"],
            "options": n["options"],
            "correct_answer": n["correct_answer"],
            "explanation": n["explanation"],
            "knowledge_points": n["knowledge_points"],
            "difficulty": n["difficulty"],
            "has_svg": n["has_svg"],
            "svg_content": n["svg_content"] if n["has_svg"] else None,
            "media_placeholders": placeholders,
            "media_files": media_files,
            "media_summary": media_summary(placeholders, media_files),
        })

    # 命中题库已有题的，回填旧题一起展示（与智能提取同一口径），但不重复入库
    for d in outcome["duplicated"]:
        saved_questions.append({
            "id": d["id"], "type": d["type"], "question_text": d["question_text"],
            "options": d["options"], "correct_answer": d["correct_answer"],
            "explanation": d["explanation"], "knowledge_points": d["knowledge_points"],
            "difficulty": d["difficulty"], "has_svg": d["has_svg"],
            "svg_content": d["svg_content"], "media_placeholders": d["media_placeholders"],
            "media_files": [], "media_summary": media_summary(d["media_placeholders"], []),
            "duplicated": True,
        })

    report_progress(phase="done", done=stats["saved"], total=req.count, message="出题完成")
    note = _generation_note(outcome, media_notes, asked=req.count, parsed=len(questions))
    logger.info(f"用户 {username} AI 出题(含配图) 入库={stats['saved']} 重复={stats['duplicated']} "
                f"拒绝={stats['rejected']} 题型={stats['by_type']}")

    return {
        "message": f"成功生成 {stats['saved']} 道试题",
        "questions": saved_questions,
        "total": len(saved_questions),
        "requested": req.count,
        "saved": stats["saved"],
        "duplicated": stats["duplicated"],
        "rejected": stats["rejected"],
        "stats": stats,
        "note": note,
    }


def _parse_ai_response_with_media(text: str) -> list[dict[str, Any]]:
    """解析 AI 返回的 JSON 试题列表（含 svg_code / media_placeholders）"""
    questions = _parse_ai_response(text)
    # svg_code 和 media_placeholders 已在 JSON 中，原样保留
    return questions


@router.post("/generate-with-media-async", summary="AI 生成试题(含配图, 异步任务版)")
async def generate_questions_with_media_async(req: GenerateWithMediaRequest, request: Request):
    """与 /generate-with-media 相同, 但放到后台任务里跑(Q7: 出题+生图最耗时)"""
    user = get_current_user(request)
    username = user["username"]
    if not can_manage_html_files(username):
        raise HTTPException(status_code=403, detail="权限不足：需要教师或管理员权限")
    _question_subject(req.subject)
    if not req.knowledge_points.strip():
        raise HTTPException(status_code=400, detail="请输入知识点")

    if req.question_type == "code":
        # 丢进后台任务后再抛 HTTPException 只会变成"任务失败"，这里先给出明确指引
        raise HTTPException(status_code=400, detail=CODE_BANK_NOTE)

    task_id = await _submit_ai_task(
        lambda: generate_questions_with_media(req, _InternalRequest(user)),
        f"教师 {username} AI 出题(含配图)：{req.knowledge_points}",
        dedupe_key=f"qgenmedia:{username}:{req.question_type}:{req.knowledge_points[:40]}:{req.count}",
        reuse_completed=False,
    )
    return {"task_id": task_id, "message": "AI 已开始出题，请稍候..."}


async def _apply_generate_svg(question_id: int, username: str, role: int) -> dict[str, Any]:
    """生成/重生成 SVG 配图的真实实现（同步端点与后台任务共用一份）

    拆出来是为了让"改异步"不必复制第二份业务逻辑 —— 配图链路历史上正是因为它
    有 7 份各写各的实现，才出现状态不回写、清洗不一致这类问题。
    """
    from backend.ai_task_manager import report_progress
    from backend.prompts.chat import SVG_GENERATE_SPEC_PROMPT

    report_progress(phase="svg", message="AI 正在绘制 SVG 图示")
    row = await _verify_question_owner(question_id, username, role)

    api_key, _ = get_api_keys(username)
    if not api_key:
        raise HTTPException(status_code=400, detail="API Key 未配置")

    prompt = SVG_GENERATE_SPEC_PROMPT.format(
        description=row["question_text"],
        subject=row["subject"]
    )
    # 注意：不注入技能 —— 技能段带"结构化输出/展示过程"类指令，会让模型偶发把 SVG
    # 包进 {"code":0,"result":"<svg …\n…"} 这种响应壳里返回。壳里的 SVG 是被 JSON
    # 转义过的（引号变 \"、换行变 \\n），过去照原样入库，浏览器按严格 XML 解析必然
    # 失败，表现就是"生成成功但配图是空的"（2026-10 事故）。闯关侧早已按同一口径处理。

    try:
        result = await _call_dashscope_agent(prompt, api_key)
    except Exception as e:
        raise HTTPException(status_code=502, detail=f"AI 生成 SVG 失败: {str(e)}")

    # 模型现在优先返回 figure_spec（数学语义），像素由后端算；只有画不了的图
    # （电路图/流程图等）才回 svg_code。两条路最后都过 resolve_svg 这同一道闸，
    # 于是"重新生成"和"批量出题"的验收口径完全一致 —— 不会出现批量出的题被拦、
    # 手工重生成的同一张错图却入库了。
    from backend.ai_json import try_parse

    payload = try_parse(result)
    if isinstance(payload, dict) and ("figure_spec" in payload or "svg_code" in payload):
        figure_spec = payload.get("figure_spec")
        hand_drawn = payload.get("svg_code")
    else:
        figure_spec = None
        hand_drawn = extract_svg(result)      # 老写法：直接回一段 SVG

    try:
        options = json.loads(row["options"]) if row["options"] else {}
    except (TypeError, ValueError):
        options = {}

    notes: list[str] = []
    svg_code = resolve_svg({
        "figure_spec": figure_spec,
        "svg_code": hand_drawn,
        "question": row["question_text"],
        "options": options if isinstance(options, dict) else {},
        "answer": row["correct_answer"] or "",
    }, notes=notes)
    for note in notes:
        logger.info("qid=%s 配图处理: %s", question_id, note)

    if not svg_code:
        reason = next((n for n in notes if "拒收" in n or "未生成" in n), "")
        logger.warning(f"SVG 生成结果不可用 (qid={question_id}): "
                       f"{reason or str(result)[:160]}")
        if not reason:
            raise HTTPException(status_code=502,
                                detail="AI 返回的内容不是可渲染的 SVG（可能被包裹成 JSON "
                                       "或被截断），请重试一次")
        from backend.figure_svg import classify_problems
        body = reason.replace("配图被拒收：", "").replace("配图未生成：", "")
        # 只有"题目数据/答案键本身矛盾"才该让老师去改题；模型表达失败让他重试。
        # 混着说会把对的题改坏 —— 这是上一轮跨学科实测里真实出现过的误导。
        hints = {"data_conflict": "。这是题干条件与答案键互相矛盾，请先核对题目数据",
                 "model_failure": "。题目数据本身没这个问题，多半是模型没表达出来，"
                                  "请重试一次或改用「万相生图」",
                 "unknown": "。可重试一次，仍不行请改用「万相生图」或上传图片"}
        head = "配图与题目矛盾：" if classify_problems([body]) == "data_conflict" \
            else "配图未能生成："
        raise HTTPException(status_code=422, detail=head + body + hints[classify_problems([body])])

    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    execute_update(
        "UPDATE question_bank SET svg_content=?, has_svg=1, updated_at=? WHERE id=?",
        (svg_code, now, question_id),
    )
    report_progress(phase="done", message="SVG 配图已写入")
    return {"message": "SVG 配图已生成", "svg_code": svg_code}


@router.post("/{question_id}/generate-svg", summary="为指定试题生成/重新生成SVG配图")
async def generate_svg_for_question(question_id: int, request: Request):
    """为已有试题单独生成或重新生成SVG配图（同步版，保留兼容）"""
    user = get_current_user(request)
    return await _apply_generate_svg(question_id, user["username"], user.get("role", 2))


@router.post("/{question_id}/generate-svg-async", summary="为试题生成SVG配图（异步任务版）")
async def generate_svg_for_question_async(question_id: int, request: Request):
    """generate-svg 的后台任务版：先校验权限再入队，避免鉴权失败被吞成一条难以理解的「任务失败」"""
    user = get_current_user(request)
    username = user["username"]
    role = user.get("role", 2)
    _precheck_media_action(question_id, username, role, "svg")

    task_id = await _submit_ai_task(
        _as_media_task(lambda: _apply_generate_svg(question_id, username, role)),
        f"教师 {username} 生成试题 SVG 配图 (id={question_id})",
        owner=username,
        dedupe_key=f"q_svg:{question_id}",
        reuse_completed=False,
    )
    return {"task_id": task_id, "message": "SVG 配图生成中，请稍候...",
            "poll_url": f"/api/interaction/ai-task/{task_id}"}


async def _apply_generate_media(question_id: int, placeholder_key: str,
                                username: str, role: int) -> dict[str, Any]:
    """为指定占位符调用通义万相生成图片（同步端点与后台任务共用）

    三条底线：
    - 畸形数据（缺 key/description、非 dict 项）不再抛 KeyError 变成 500；
    - **先出新图再删旧图**，历史实现是"先删旧的再生成"，生成失败就两头空；
    - 失败时把真实原因（模型/状态码）回传给教师，并把该占位符标成 failed，
      这样"批量重试失败项"才会出现在面板上。
    """
    from backend.ai_task_manager import report_progress
    from backend.prompts.chat import IMAGE_GEN_PROMPT_TEMPLATE
    from backend.api.image_gen_service import generate_and_save_image

    row = await _verify_question_owner(question_id, username, role)
    if not get_config_value("IMAGE_GEN_ENABLED", True):
        raise HTTPException(status_code=400, detail="系统未开启 AI 生图功能（系统配置 → IMAGE_GEN_ENABLED）")

    placeholders, media_files = _question_media_rows(row)
    target = next((p for p in placeholders if p.get("key") == placeholder_key), None)
    if not target:
        raise HTTPException(status_code=404, detail="占位符不存在")

    description = str(target.get("description") or "").strip()
    if not description:
        raise HTTPException(status_code=400,
                            detail="该占位符缺少图片描述，请改用「万相生图」或直接上传图片")

    prompt = IMAGE_GEN_PROMPT_TEMPLATE.format(
        subject=row["subject"] or "通用",
        purpose=target.get("purpose") or "示意图",
        description=description,
    )

    media_dir = ensure_media_dir(SOURCE_BANK, question_id)
    errors: list[str] = []
    report_progress(phase="image", total=1, done=0, message="万相正在生成配图")
    local_path = await generate_and_save_image(prompt, media_dir, error_sink=errors)
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    if not local_path:
        target["status"] = "failed"
        execute_update(
            "UPDATE question_bank SET media_placeholders=?, updated_at=? WHERE id=?",
            (dump_json(placeholders), now, question_id),
        )
        reason = (errors[0] if errors else "生图服务未返回图片")[:180]
        logger.warning(f"占位符生图失败 (qid={question_id} key={placeholder_key}): {reason}")
        raise HTTPException(status_code=502, detail=f"AI 生图失败：{reason}")

    relative_url = url_for(SOURCE_BANK, question_id, Path(local_path).name)

    # 新图已落盘，才清理旧图
    old_entry = next((f for f in media_files if f.get("key") == placeholder_key), None)
    if old_entry:
        old_url = old_entry.get("url") or ""
        if old_url and old_url != relative_url:
            _delete_physical_media(question_id, old_url)
        old_entry["url"] = relative_url
        old_entry["type"] = "image"
        old_entry["alt"] = description
        old_entry["created_at"] = now
    else:
        media_files.append({
            "key": placeholder_key,
            "type": "image",
            "url": relative_url,
            "alt": description,
            "created_at": now,
        })

    target["status"] = "generated"
    execute_update(
        "UPDATE question_bank SET media_placeholders=?, media_files=?, updated_at=? WHERE id=?",
        (dump_json(placeholders), dump_json(media_files), now, question_id),
    )
    report_progress(phase="done", done=1, message="配图已写入题库")
    return {"message": "图片已生成", "url": relative_url, "placeholder_key": placeholder_key,
            "status": "generated"}


@router.post("/{question_id}/generate-media/{placeholder_key}", summary="为占位符调用AI生图")
async def generate_media_for_placeholder(
    question_id: int,
    placeholder_key: str,
    request: Request,
):
    """为指定占位符调用通义万相生成图片（同步版，保留兼容）"""
    user = get_current_user(request)
    return await _apply_generate_media(question_id, placeholder_key,
                                       user["username"], user.get("role", 2))


@router.post("/{question_id}/generate-media/{placeholder_key}/async",
             summary="为占位符调用AI生图（异步任务版）")
async def generate_media_for_placeholder_async(
    question_id: int,
    placeholder_key: str,
    request: Request,
):
    """/generate-media/{key} 的后台任务版

    为什么值得异步：万相同步等待 + 最多 3 模型 × 3 次重试，前端那条 320s 的 HTTP
    长连接在反代/网关下必断；断连后教师看到"失败"，图却可能已经生成并计费。
    """
    user = get_current_user(request)
    username = user["username"]
    role = user.get("role", 2)
    _precheck_media_action(question_id, username, role, "media", placeholder_key)

    task_id = await _submit_ai_task(
        _as_media_task(lambda: _apply_generate_media(question_id, placeholder_key, username, role)),
        f"教师 {username} 生成试题配图 (id={question_id} 占位符={placeholder_key})",
        owner=username,
        dedupe_key=f"q_media:{question_id}:{placeholder_key}",
        reuse_completed=False,
    )
    return {"task_id": task_id, "message": "配图生成中，请稍候...",
            "poll_url": f"/api/interaction/ai-task/{task_id}"}


async def _apply_generate_image(question_id: int, username: str, role: int) -> dict[str, Any]:
    """万相直接生成配图（同步端点与后台任务共用一份实现）

    生成的条目固定 key="wanxiang"，重复点击替换旧图；配图管理面板会把它和占位符
    一起列出来（历史实现只回写 manifest，面板按占位符渲染，导致这张图永远看不见）。
    """
    from backend.ai_task_manager import report_progress
    from backend.prompts.chat import IMAGE_GEN_PROMPT_TEMPLATE
    from backend.api.image_gen_service import generate_and_save_image

    row = await _verify_question_owner(question_id, username, role)

    if not get_config_value("IMAGE_GEN_ENABLED", True):
        raise HTTPException(status_code=400, detail="系统未开启 AI 生图功能（系统配置 → IMAGE_GEN_ENABLED）")

    q_text = (row["question_text"] or "")[:200]
    if len(q_text) < 10:
        raise HTTPException(status_code=400, detail="题干过短，无法生成配图")

    subject = row["subject"] or "通用"
    prompt = IMAGE_GEN_PROMPT_TEMPLATE.format(
        subject=subject,
        purpose="示意图",
        description=f"与「{q_text}」相关的教学插图，适合{subject}课堂展示",
    )

    media_dir = ensure_media_dir(SOURCE_BANK, question_id)
    errors: list[str] = []
    report_progress(phase="image", total=1, done=0, message="万相正在生成配图")
    local_path = await generate_and_save_image(prompt, media_dir, error_sink=errors)
    if not local_path:
        reason = (errors[0] if errors else "生图服务未返回图片")[:180]
        logger.warning(f"试题直接配图失败 (qid={question_id}): {reason}")
        raise HTTPException(status_code=502, detail=f"AI 生图失败：{reason}")

    relative_url = url_for(SOURCE_BANK, question_id, Path(local_path).name)
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    placeholders, media_files = _question_media_rows(row)
    key = "wanxiang"
    existing = next((f for f in media_files if f.get("key") == key), None)
    if existing:
        old_url = existing.get("url") or ""
        if old_url and old_url != relative_url:
            _delete_physical_media(question_id, old_url)
        existing["url"] = relative_url
        existing["type"] = "image"
        existing["alt"] = q_text[:100]
        existing["created_at"] = now
    else:
        media_files.append({
            "key": key,
            "type": "image",
            "url": relative_url,
            "alt": q_text[:100],
            "created_at": now,
        })

    # manifest 里有条目但没有占位符时补一条，面板才有"删除/再来一张"的落点
    placeholders = attach_media(placeholders, media_files)

    execute_update(
        "UPDATE question_bank SET media_placeholders=?, media_files=?, updated_at=? WHERE id=?",
        (dump_json(placeholders), dump_json(media_files), now, question_id),
    )

    report_progress(phase="done", done=1, message="配图已写入题库")
    return {"message": "配图已生成", "url": relative_url, "key": key,
            "media_summary": media_summary(placeholders, media_files)}


@router.post("/{question_id}/generate-image", summary="万相生图（直接为试题生成配图）")
async def generate_image_for_question(question_id: int, request: Request):
    """直接用通义万相为试题生成配图（同步版，保留兼容）"""
    user = get_current_user(request)
    return await _apply_generate_image(question_id, user["username"], user.get("role", 2))


@router.post("/{question_id}/generate-image-async", summary="万相生图（异步任务版）")
async def generate_image_for_question_async(question_id: int, request: Request):
    """generate-image 的后台任务版：权限先校验，生图在后台跑，前端轮询进度"""
    user = get_current_user(request)
    username = user["username"]
    role = user.get("role", 2)
    _precheck_media_action(question_id, username, role, "image")

    task_id = await _submit_ai_task(
        _as_media_task(lambda: _apply_generate_image(question_id, username, role)),
        f"教师 {username} 万相直接生图 (id={question_id})",
        owner=username,
        dedupe_key=f"q_image:{question_id}",
        reuse_completed=False,
    )
    return {"task_id": task_id, "message": "配图生成中，请稍候...",
            "poll_url": f"/api/interaction/ai-task/{task_id}"}


async def _read_uploaded_image(file: UploadFile) -> tuple[bytes, str]:
    """校验上传图片：扩展名白名单 → 大小限制 → 字节魔数，返回 (content, ext)。"""
    # 只看扩展名不够：改名成 .png 的任意文件也能进来。这里按字节魔数判定真实格式
    from backend.api.image_gen_service import _sniff_image_format

    _, declared_ext = os.path.splitext((file.filename or "").lower())
    allowed = {'.jpg', '.jpeg', '.png', '.gif', '.webp', '.bmp'}
    if declared_ext not in allowed:
        raise HTTPException(status_code=400, detail=f"不支持的图片格式: {declared_ext}")

    max_size_mb = get_config_value("MAX_IMAGE_SIZE_MB", 5)
    max_size = max_size_mb * 1024 * 1024
    # L2: 声明大小前置拒绝, 不全量读入内存
    if file.size is not None and file.size > max_size:
        raise HTTPException(status_code=400, detail=f"图片大小超过 {max_size_mb}MB 限制")
    content = await file.read(max_size + 1)
    if len(content) > max_size:
        raise HTTPException(status_code=400, detail=f"图片大小超过 {max_size_mb}MB 限制")

    fmt = _sniff_image_format(content)
    if not fmt:
        raise HTTPException(status_code=400, detail="上传内容不是可识别的图片文件")
    ext = ".jpg" if fmt == "jpg" else f".{fmt}"
    content, _rotated = await asyncio.to_thread(
        normalize_image_bytes, content, label=file.filename or "")
    return content, ext


@router.post("/{question_id}/upload-media/{placeholder_key}", summary="上传图片替换占位符")
async def upload_media_for_placeholder(
    question_id: int,
    placeholder_key: str,
    request: Request,
    file: UploadFile = File(...),
):
    """上传图片替换指定占位符"""
    user = get_current_user(request)
    username = user["username"]

    row = await _verify_question_owner(question_id, username, user.get("role", 2))

    content, ext = await _read_uploaded_image(file)

    # 先落盘，成功后才清理旧文件（反序时写盘失败会把原图一起弄丢）
    media_dir = ensure_media_dir(SOURCE_BANK, question_id)
    file_id = uuid.uuid4().hex
    save_path = media_dir / f"{file_id}{ext}"
    try:
        save_path.write_bytes(content)
    except OSError as e:
        logger.warning(f"配图上传写盘失败 (id={question_id}): {e}")
        raise HTTPException(status_code=500, detail="配图保存失败，请稍后重试")

    placeholders, media_files = _question_media_rows(row)
    target = next((ph for ph in placeholders if ph.get("key") == placeholder_key), None)
    if target:
        target["status"] = "uploaded"

    relative_url = url_for(SOURCE_BANK, question_id, save_path.name)
    alt_text = (target.get("description") if target else "") or (file.filename or "上传图片")
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    file_entry = next((f for f in media_files if f.get("key") == placeholder_key), None)
    if file_entry:
        old_url = file_entry.get("url") or ""
        if old_url and old_url != relative_url:
            # Q6: 覆盖后删掉旧物理文件, 否则每次重传都在磁盘上留一份孤儿
            _delete_physical_media(question_id, old_url)
        file_entry["url"] = relative_url
        file_entry["type"] = "image"
        file_entry["alt"] = str(alt_text)[:300]
        file_entry["created_at"] = now
    else:
        media_files.append({
            "key": placeholder_key,
            "type": "image",
            "url": relative_url,
            "alt": str(alt_text)[:300],
            "created_at": now,
        })

    placeholders = attach_media(placeholders, media_files)
    execute_update(
        "UPDATE question_bank SET media_placeholders=?, media_files=?, updated_at=? WHERE id=?",
        (dump_json(placeholders), dump_json(media_files), now, question_id)
    )

    return {"message": "图片上传成功", "url": relative_url,
            "placeholder_key": placeholder_key, "status": "uploaded"}


@router.post("/{question_id}/media/upload", summary="手动上传试题配图（配图管理的唯一上传入口）")
async def upload_question_media(
    question_id: int,
    request: Request,
    file: UploadFile = File(...),
):
    """手动上传配图：写 media_files + placeholder，图片统一显示在题干下方。

    只此一个手动上传入口 —— 早期还接受 `mode=inline`（往正文里插 Markdown 图片），
    两条入口并存让老师分不清图该在哪管，已取消；正文里的历史内嵌图仍能被
    配图面板列出并删除（见 DELETE /media/{key}）。
    """
    user = get_current_user(request)
    username = user["username"]
    row = await _verify_question_owner(question_id, username, user.get("role", 2))

    content, ext = await _read_uploaded_image(file)

    media_dir = ensure_media_dir(SOURCE_BANK, question_id)
    file_id = uuid.uuid4().hex
    save_path = media_dir / f"{file_id}{ext}"
    try:
        save_path.write_bytes(content)
    except OSError as e:
        logger.warning(f"配图上传写盘失败 (id={question_id}): {e}")
        raise HTTPException(status_code=500, detail="配图保存失败，请稍后重试")

    relative_url = url_for(SOURCE_BANK, question_id, save_path.name)
    alt = (file.filename or "上传图片").strip()[:300]
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    placeholders, media_files = _question_media_rows(row)
    key = f"upload-{uuid.uuid4().hex[:10]}"
    media_files.append({
        "key": key,
        "type": "image",
        "url": relative_url,
        "alt": alt,
        "created_at": now,
    })
    placeholders.append({
        "key": key,
        "description": alt or "手动上传",
        "purpose": "手动上传",
        "status": "uploaded",
    })

    placeholders = attach_media(placeholders, media_files)
    execute_update(
        "UPDATE question_bank SET media_placeholders=?, media_files=?, updated_at=? WHERE id=?",
        (dump_json(placeholders), dump_json(media_files), now, question_id),
    )

    return {"url": relative_url, "key": key, "alt": alt, "mode": "block"}


@router.delete("/{question_id}/svg", summary="删除 SVG 配图")
async def delete_svg_for_question(question_id: int, request: Request):
    """删除指定试题的 SVG 配图"""
    user = get_current_user(request)
    username = user["username"]

    await _verify_question_owner(question_id, username, user.get("role", 2))

    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    execute_update(
        "UPDATE question_bank SET svg_content='', has_svg=0, updated_at=? WHERE id=?",
        (now, question_id),
    )

    return {"message": "SVG 配图已删除", "question_id": question_id}


_INLINE_IMG_RE = re.compile(r'!\[[^\]]*\]\(\s*(/api/files/question_media/[^)\s]+)(?:\s+"[^""]*")?\s*\)')


def _drop_inline_refs(text: str, urls: set[str]) -> str:
    """把正文里引用了这些图片的 Markdown 语法删掉（只删我们自己的 question_media 链接）"""
    if not text:
        return text
    cleaned = _INLINE_IMG_RE.sub(
        lambda m: "" if m.group(1) in urls else m.group(0), text
    )
    if cleaned != text:
        cleaned = re.sub(r"\n{3,}", "\n\n", cleaned).strip()
    return cleaned


def _fields_referencing(row: dict[str, Any], urls: set[str]) -> dict[str, Any]:
    """返回需要跟着改的文本列（题干 / 解析 / 参考答案 / 选项）"""
    updates: dict[str, Any] = {}
    for col in ("question_text", "explanation", "correct_answer"):
        raw = str(row.get(col) or "")
        cleaned = _drop_inline_refs(raw, urls)
        if cleaned != raw:
            updates[col] = cleaned
    raw_opts = row.get("options")
    if raw_opts:
        try:
            opts = json.loads(raw_opts) if isinstance(raw_opts, str) else raw_opts
        except (TypeError, ValueError):
            opts = None
        if isinstance(opts, dict):
            changed = False
            new_opts: dict[str, Any] = {}
            for k, v in opts.items():
                s = str(v or "")
                c = _drop_inline_refs(s, urls)
                if c != s:
                    changed = True
                new_opts[k] = c
            if changed:
                updates["options"] = json.dumps(new_opts, ensure_ascii=False)
    return updates


@router.delete("/{question_id}/media/{placeholder_key}", summary="删除配图/重置占位符")
async def delete_media_for_placeholder(
    question_id: int,
    placeholder_key: str,
    request: Request,
):
    """删除指定占位符的配图，重置为未配图状态

    顺序：先更新数据库里的引用关系，再删物理文件 —— 反序时如果写库失败，
    manifest 就会指向一个已经不存在的文件（图裂 + 无法恢复）。
    """
    user = get_current_user(request)
    username = user["username"]

    row = await _verify_question_owner(question_id, username, user.get("role", 2))

    placeholders, old_files = _question_media_rows(row)
    target = next((ph for ph in placeholders if ph.get("key") == placeholder_key), None)
    if target:
        # 手动上传的条目没有 AI 描述，留在列表里只会是一个点不动的「待配图」，直接删掉整条
        if str(target.get("purpose") or "") == "手动上传" or placeholder_key.startswith("upload-"):
            placeholders = [ph for ph in placeholders if ph.get("key") != placeholder_key]
        else:
            target["status"] = "pending"

    remaining_files = [f for f in old_files if f.get("key") != placeholder_key]
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    deleted_file = next((f for f in old_files if f.get("key") == placeholder_key), None)

    set_parts = ["media_placeholders=?", "media_files=?", "updated_at=?"]
    params: list[Any] = [dump_json(placeholders), dump_json(remaining_files), now]
    # 只要正文里还有指向这张图的 Markdown 引用（![说明](url)），删图就必须同时删引用，
    # 否则卷面上会留下一个永远点不亮的破图语法。不区分 role：
    # 教师手写的、早期 inline 入口留下的、清单检测题同源的 URL 都要一起清掉。
    if deleted_file and str(deleted_file.get("url") or ""):
        for col, val in _fields_referencing(row, {str(deleted_file.get("url") or "")}).items():
            set_parts.append(f"{col}=?")
            params.append(val)
    params.append(question_id)
    execute_update(
        f"UPDATE question_bank SET {', '.join(set_parts)} WHERE id=?",
        tuple(params),
    )

    _delete_physical_media(question_id, deleted_file.get("url", "") if deleted_file else "")

    return {"message": "配图已删除", "placeholder_key": placeholder_key,
            "media_summary": media_summary(placeholders, remaining_files)}


@router.post("/{question_id}/media/{placeholder_key}/rotate", summary="手动旋转配图")
async def rotate_media_for_placeholder(
    question_id: int,
    placeholder_key: str,
    request: Request,
    payload: dict[str, Any] = Body(...),
):
    """把已入库的配图物理旋转 90/180/270 度。

    只做“手动兜底”：自动 EXIF 校正漏掉的图，教师可以在配图管理里转一下。
    旋转后给 URL 加 v=时间戳，绕过 question_media 的一天的浏览器缓存。
    """
    user = get_current_user(request)
    username = user["username"]
    row = await _verify_question_owner(question_id, username, user.get("role", 2))

    try:
        degrees = int(payload.get("degrees") or 0)
    except (TypeError, ValueError):
        raise HTTPException(status_code=400, detail="旋转角度不合法")
    if abs(degrees) not in (90, 180, 270):
        raise HTTPException(status_code=400, detail="只支持旋转 90/180/270 度")

    placeholders, media_files = _question_media_rows(row)
    entry = next((f for f in media_files if f.get("key") == placeholder_key), None)
    if not entry or not str(entry.get("url") or ""):
        raise HTTPException(status_code=404, detail="该配图不存在")

    old_url = str(entry["url"])
    path = resolve_media_path(old_url, question_id)
    if not path:
        raise HTTPException(status_code=404, detail="配图文件不存在，可能已被清理")

    ok = await asyncio.to_thread(rotate_image_file, path, degrees)
    if not ok:
        raise HTTPException(status_code=400, detail="旋转失败：仅支持 JPEG/PNG/WebP 静态图")

    new_url = versioned_url(old_url, datetime.now().strftime("%Y%m%d%H%M%S%f"))
    entry["url"] = new_url
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    execute_update(
        "UPDATE question_bank SET media_files=?, updated_at=? WHERE id=?",
        (dump_json(media_files), now, question_id),
    )
    return {"message": "配图已旋转", "url": new_url, "placeholder_key": placeholder_key,
            "degrees": degrees, "media_summary": media_summary(placeholders, media_files)}
