"""
课程大纲 API 路由
课程 → 章/节 → 知识点 四级树形结构管理
支持资源绑定、学习进度追踪
"""
import asyncio
import json
import os
import re
import threading
from datetime import datetime
from typing import Any, Optional

from fastapi import APIRouter, HTTPException, Request, Query
from pydantic import BaseModel, field_validator

from backend.database import (
    execute_query_dict as execute_query,
    execute_query_one,
    execute_insert_update,
    get_connection,
    get_transaction,
)
from backend.question_db import execute_query as q_execute_query
from backend import resource_registry as rr
from backend import resource_kind
from backend.question_media import (SOURCE_BANK, ensure_media_dir, normalize_media_files)
from backend.svg_safety import is_usable_svg, sanitize_svg
from backend.api.config_router import get_config_value
from backend.api.dependencies import get_current_user
from backend.permission_service import (
    check_share_visibility,
    get_grade_by_name,
    get_teacher_grades,
    get_teacher_subjects,
    is_student_in_teacher_scope,
)
from backend.auth import is_admin, is_teacher
from backend.logger import logger
from backend.sort_order import next_top_sort_order_question_db
from backend.ai_budget import budget

from backend.api.chat_router import get_api_keys
from backend.prompts import apply_skills, build_ai_role

router = APIRouter()

# M6: 个人资源自动登记串行化, 防并发 GET 重复登记
_REGISTER_LOCK = threading.Lock()

def _opts_of(v: Any) -> Any:
    """题面 options 可能是 dict 也可能是 JSON 字符串，统一成可用形式。"""
    if isinstance(v, (dict, list)):
        return v
    if isinstance(v, str) and v.strip():
        try:
            return json.loads(v)
        except (ValueError, TypeError):
            return None
    return None

from backend.answer_norm import answers_equal


# AI 输出降级重试时追加的硬约束（治「夹带客套话 / Markdown 包裹 / 裸反斜杠」）
_STRICT_JSON_TAIL = (
    chr(10) + chr(10) + '## 输出硬性要求' + chr(10)
    + '只输出一个 JSON 数组，第一个字符必须是 [ ，最后一个字符必须是 ] 。' + chr(10)
    + '不要输出任何说明文字、标题、Markdown 代码块标记或前后缀。' + chr(10)
    + '字符串内的反斜杠必须写成 ' + chr(92)*2 + ' ，换行写成 ' + chr(92) + 'n ，英文双引号写成 ' + chr(92) + chr(34) + ' 。' + chr(10)
)

def _ai_json_object_mode() -> bool:
    """是否强制 response_format=json_object（个别网关不支持，ai_service 会自动降级）"""
    try:
        from backend.api.config_router import get_config_value
        return bool(int(get_config_value("AI_JSON_OBJECT_MODE", 0) or 0))
    except Exception:
        return False

LESSON_PLAN_CACHE_DAYS = 7   # G8: 教案缓存有效期(天)

# AI 导入课程文件大小上限（MB）。口径必须与前端一致:
#   frontend/src/components/AICurriculumGenerator.tsx 的 file.size 预检
#   frontend/public/locales/{zh-CN,en}/curriculum.json 的 aiGenerator.uploadHint / uploadTooLarge
# tests/test_curriculum_review_fixes.py 有一致性回归检查, 改这里必须同步改前端文案。
AI_IMPORT_MAX_UPLOAD_MB = 20


# ═══════════════════════════════════════════════════════════
# Pydantic 请求/响应模型
# ═══════════════════════════════════════════════════════════

class CourseCreate(BaseModel):
    name: str
    code: str = ""
    description: str = ""
    grade: str = ""
    cover_image: str = ""
    sort_order: int = 0
    subject: str = ""

class CourseUpdate(BaseModel):
    name: str | None = None
    code: str | None = None
    description: str | None = None
    grade: str | None = None
    cover_image: str | None = None
    sort_order: int | None = None
    status: str | None = None
    subject: str | None = None

class ChapterCreate(BaseModel):
    course_id: int
    parent_id: int | None = None
    name: str
    description: str = ""
    # None = 排到同级末尾；显式给值才按值插入
    sort_order: int | None = None

class ChapterUpdate(BaseModel):
    name: str | None = None
    description: str | None = None
    parent_id: int | None = None
    sort_order: int | None = None
    status: str | None = None

class KnowledgePointCreate(BaseModel):
    chapter_id: int
    name: str
    description: str = ""
    learning_objectives: str = ""
    difficulty: str = "medium"
    estimated_minutes: int = 0
    # None = 排到本章末尾；显式给值才按值插入
    sort_order: int | None = None

class KnowledgePointUpdate(BaseModel):
    name: str | None = None
    description: str | None = None
    learning_objectives: str | None = None
    difficulty: str | None = None
    estimated_minutes: int | None = None
    sort_order: int | None = None
    status: str | None = None
    # 改了所属章节 = 把知识点移到新章节。此前不声明这个字段，
    # 编辑弹窗里换了章节保存后 Pydantic 直接丢弃，知识点原地不动。
    chapter_id: int | None = None

class BindingCreate(BaseModel):
    knowledge_point_id: int
    resource_type: str
    # 主键统一按字符串：作业（tasks.id）本来就是 TEXT 复合主键
    # （形如 root_xxx_1792666468_100b7b43），旧声明 int 让「作业」从上线起就绑不上——
    # 候选列表能列出来，提交必 422。数字类型也按字符串存，绑定表已同步迁为 TEXT。
    resource_id: str
    sort_order: int = 0

    @field_validator("resource_id", mode="before")
    @classmethod
    def _rid_to_str(cls, v):
        return rr.normalize_id(v)


class BindingBatchItem(BaseModel):
    resource_type: str
    resource_id: str
    sort_order: int = 0

    @field_validator("resource_id", mode="before")
    @classmethod
    def _rid_to_str(cls, v):
        return rr.normalize_id(v)


class BindingBatchRequest(BaseModel):
    """批量绑定：一次提交多条、可跨类型（替代前端 N 次串行 POST）。"""
    knowledge_point_id: int
    items: list[BindingBatchItem]


class BindingReorderItem(BaseModel):
    binding_id: int
    sort_order: int

class BindingReorderRequest(BaseModel):
    items: list[BindingReorderItem]

class ProgressUpdate(BaseModel):
    status: str = "in_progress"  # not_started | in_progress | completed
    score: float | None = None


# ═══════════════════════════════════════════════════════════
# 辅助函数
# ═══════════════════════════════════════════════════════════

def _can_manage(user: dict[str, Any]) -> bool:
    """检查是否有管理权限（教师/管理员）"""
    role = user.get("role", 2)
    return role in (0, 1)


def _check_resource_ownership(resource_type: str, resource_id: str, username: str) -> bool:
    """校验指定资源是否属于该用户（注册表驱动：加类型不用再改这里）。"""
    spec = rr.spec_of(resource_type)
    if not spec or not spec.bindable:
        return False
    rid = rr.normalize_id(resource_id)
    if not rid:
        return False
    try:
        if resource_type in ("html", "download"):
            row = execute_query_one(
                "SELECT 1 AS ok FROM shared_resources WHERE id=? AND resource_type=? AND owner_username=?",
                (rid, resource_type, username),
            )
            return row is not None
        rows = rr.query_fn(spec)(
            f"SELECT 1 AS ok FROM {spec.table} WHERE {spec.id_col}=? AND {spec.owner_col}=?",
            (rid, username),
        )
        return bool(rows)
    except Exception as e:
        logger.warning(f"资源所有权校验异常 (type={resource_type}, id={resource_id}): {e}")
    return False



def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


# 课程 → 所属学科的推断映射（用于已有课程回填）
_SUBJECT_KEYWORDS: list[tuple[list[str], str]] = [
    (["技术与设计"], "通用技术"),
    (["数据与计算", "信息系统与社会"], "信息科技"),
    (["人工智能"], "人工智能"),
]


def _infer_subject(course_name: str) -> str:
    """根据课程名称推断所属学科，无法推断时返回空字符串"""
    for keywords, subject in _SUBJECT_KEYWORDS:
        for kw in keywords:
            if kw in course_name:
                return subject
    return ""


def _ensure_subject(course_dict: dict[str, Any]) -> dict[str, Any]:
    """确保课程有 subject 字段，为空时尝试从名称推断"""
    subject = course_dict.get("subject", "") or ""
    if not subject:
        subject = _infer_subject(course_dict.get("name", ""))
        course_dict["subject"] = subject
    return course_dict


def _course_brief(course_id: int) -> dict[str, Any] | None:
    return execute_query_one("SELECT id, name, subject, grade FROM courses WHERE id=?", (course_id,))


def _course_of_chapter(chapter_id: int) -> dict[str, Any] | None:
    return execute_query_one(
        """SELECT co.id, co.name, co.subject, co.grade FROM chapters ch
           JOIN courses co ON co.id = ch.course_id WHERE ch.id=?""",
        (chapter_id,),
    )


def _course_of_kp(kp_id: int) -> dict[str, Any] | None:
    return execute_query_one(
        """SELECT co.id, co.name, co.subject, co.grade FROM knowledge_points kp
           JOIN chapters ch ON ch.id = kp.chapter_id
           JOIN courses co ON co.id = ch.course_id WHERE kp.id=?""",
        (kp_id,),
    )


def _course_edit_denial(user: dict[str, Any], course: dict[str, Any] | None) -> str | None:
    """G4: 返回不可维护的原因文本; None 表示允许

    收口前 _can_manage 只判"是教师", 任一教师可增删改全校任意课程的章节/知识点/绑定
    (实测信息科技教师可改写「技术与设计1(通用技术)」的知识点)。
    备课类只读能力(AI 备课助手、课件/练习预览)不受此限制。
    """
    role = user.get("role", 2)
    if role == 0:
        return None
    if role != 1:
        return "权限不足：仅教师和管理员可以维护课程大纲"
    if not course:
        return "课程不存在"
    teacher = user.get("username", "")
    subjects = {s for s in (get_teacher_subjects(teacher) or []) if s}
    c_subject = str(course.get("subject") or "").strip()
    if subjects and c_subject and c_subject not in subjects:
        return (f"该课程属于「{c_subject}」，不在您的任教学科"
                f"（{('、'.join(sorted(subjects)) or '未设置')}）范围内")
    grades = {g["name"] for g in (get_teacher_grades(teacher) or [])}
    c_grades = _split_grades(course.get("grade"))
    if grades and c_grades and not (set(c_grades) & grades):
        return f"该课程面向 {'、'.join(c_grades)}，不在您的任教年级（{'、'.join(sorted(grades))}）范围内"
    return None


def _guard_kp_for_student(user: dict[str, Any], kp_id: int) -> None:
    """学生访问知识点前先问一句：这门课还开着吗。

    课程「停用」= 下架，对学生一律关闭——读详情、看资源、写进度、交成绩都不行；
    教师/管理员不受限，回收站开关进去还得能恢复或彻底删除。
    """
    from backend.permission_service import kp_access_state
    state = kp_access_state(kp_id)
    if state == "missing":
        raise HTTPException(status_code=404, detail="知识点不存在")
    if state == "closed" and user.get("role", 2) == 2:
        raise HTTPException(status_code=403, detail="该课程已停用，内容暂不可用")


def _assert_can_edit_course(user: dict[str, Any], course: dict[str, Any] | None,
                            action: str = "编辑") -> None:
    """G4: 范围不满足即 403(课程不存在则 404)"""
    denial = _course_edit_denial(user, course)
    if denial is None:
        return
    if denial == "课程不存在":
        raise HTTPException(status_code=404, detail="课程不存在")
    raise HTTPException(status_code=403, detail=denial)


def _chapter_row(chapter_id: int) -> dict[str, Any] | None:
    row = execute_query_one(
        "SELECT id, course_id, parent_id FROM chapters WHERE id=?", (chapter_id,),
    )
    return row


def _assert_chapter_parent(child_id: int | None, course_id: int, parent_id: int | None) -> str | None:
    """G2: 校验"把 child 挂到 parent 下"是否合法, 返回错误原因(None=合法)

    旧实现只查父章节是否存在, 于是可以把章节挂到别的课程、或挂进自己的子树,
    结果该章节(连同其下知识点)在 /tree 里再无根可达 -> 整块内容静默消失;
    挂成环时递归建树还会 RecursionError, 让全校的课程树页面直接 500。
    """
    if not parent_id or parent_id <= 0:
        return None
    parent = _chapter_row(parent_id)
    if not parent:
        return "父章节不存在"
    if int(parent["course_id"]) != int(course_id):
        return "父章节不属于同一门课程"
    if child_id and int(parent_id) == int(child_id):
        return "不能把章节挂到自己下面"
    if child_id:
        cur: int | None = int(parent_id)
        seen: set[int] = set()
        while cur and cur not in seen:
            if cur == int(child_id):
                return "不能把章节挂到自己的子章节下(会形成环)"
            seen.add(cur)
            row = _chapter_row(cur)
            cur = int(row["parent_id"]) if row and row.get("parent_id") else None
    return None


def _build_course_tree(course_id: int) -> list[dict[str, Any]]:
    """构建课程的完整章节-知识点树（批量查询优化版）

    优化说明：将 N+1 次递归查询合并为 2 次批量查询，
    在内存中用字典组装树结构，大幅减少 SQL 查询次数。
    """
    # 1) 一次性查询该课程所有章节
    all_chapters = execute_query(
        """SELECT * FROM chapters
           WHERE course_id=? AND status='active'
           ORDER BY sort_order, id""",
        (course_id,),
    )
    # 2) 一次性查询该课程所有知识点
    all_kps = execute_query(
        """SELECT kp.* FROM knowledge_points kp
           JOIN chapters ch ON ch.id = kp.chapter_id
           WHERE ch.course_id=? AND kp.status='active'
           ORDER BY kp.sort_order, kp.id""",
        (course_id,),
    )

    # 2.5) 批量查询所有知识点的资源绑定数量
    kp_ids = [kp["id"] for kp in all_kps]
    resource_count_map: dict[int, int] = {}
    if kp_ids:
        placeholders = ",".join("?" for _ in kp_ids)
        counts = execute_query(
            f"SELECT knowledge_point_id, COUNT(*) as cnt FROM curriculum_bindings WHERE knowledge_point_id IN ({placeholders}) GROUP BY knowledge_point_id",
            tuple(kp_ids),
        )
        for row in counts:
            resource_count_map[row["knowledge_point_id"]] = row["cnt"]

    # 3) 构建 parent_id → 章节列表 的映射
    ids_in_course = {ch["id"] for ch in all_chapters}
    children_map: dict[int, list[dict[str, Any]]] = {}
    for ch in all_chapters:
        pid = ch["parent_id"] or 0  # 顶层用 0 表示
        if pid and pid not in ids_in_course:
            # G2: 父章节被删/跨课程误挂等脏数据 -> 按顶层展示, 不再让整块内容隐身
            pid = 0
        children_map.setdefault(pid, []).append(ch)

    # 4) 构建 chapter_id → 知识点列表 的映射
    kp_map: dict[int, list[dict[str, Any]]] = {}
    for kp in all_kps:
        kp_map.setdefault(kp["chapter_id"], []).append(kp)

    # 5) 递归组装树
    def _build_node(ch: dict[str, Any], _seen: frozenset = frozenset()) -> dict[str, Any]:
        node = dict(ch)
        # 子章节(G2: 带访问集合, 万一库里已存在环也不会 RecursionError)
        if ch["id"] in _seen:
            node["children"] = []
            node["knowledge_points"] = []
            return node
        seen2 = _seen | {ch["id"]}
        node["children"] = [_build_node(c, seen2) for c in children_map.get(ch["id"], [])]
        # 知识点
        kps = kp_map.get(ch["id"], [])
        for kp in kps:
            kp["resource_count"] = resource_count_map.get(kp["id"], 0)
        node["knowledge_points"] = kps
        return node

    return [_build_node(ch) for ch in children_map.get(0, [])]


def _inject_progress(kps: list[dict[str, Any]], username: str):
    """为学生注入学习进度状态"""
    if not kps:
        return
    kp_ids = [kp["id"] for kp in kps]
    placeholders = ",".join("?" for _ in kp_ids)
    rows = execute_query(
        f"SELECT knowledge_point_id, status, score FROM learning_progress WHERE student_username=? AND knowledge_point_id IN ({placeholders})",
        (username, *kp_ids),
    )
    progress_map = {r["knowledge_point_id"]: r for r in rows}
    for kp in kps:
        p = progress_map.get(kp["id"])
        if p:
            kp["progress_status"] = p["status"]
            kp["progress_score"] = p["score"]
        else:
            kp["progress_status"] = "not_started"
            kp["progress_score"] = 0


def _canonical_share_url(owner: str, resource_type: str, file_path: str) -> str:
    """把共享行 file_path 规范为可访问的 /api/files/ 路径。
    兼容历史三种存储格式：裸文件名 / 相对资源目录 / 已带 owner 前缀的完整相对路径。"""
    fp = str(file_path or "").replace("\\", "/").lstrip("/")
    dir_name = "html" if resource_type == "html" else "downloads"
    if not (owner and not fp.startswith(f"{owner}/{dir_name}/") and not fp.startswith(f"stu/{owner}/{dir_name}/")):
        return "/api/files/" + fp
    return f"/api/files/{owner}/{dir_name}/{fp}"


def _get_resource_info(resource_type: str, resource_id: int, include_stats: bool = False, student_username: str | None = None) -> dict[str, Any]:
    """根据资源类型和 ID 获取资源名称和访问路径
    如果 include_stats=True，还会查询 HTML/下载资源的浏览统计
    如果 student_username 指定，还会查询该学生是否已查看
    """
    result = {"name": "", "url": ""}
    try:
        if resource_type in ("html", "download"):
            rows = execute_query(
                "SELECT file_name, file_path, owner_username FROM shared_resources WHERE id=? AND resource_type=?",
                (resource_id, resource_type),
            )
            if rows:
                result["name"] = rows[0]["file_name"]
                result["url"] = _canonical_share_url(rows[0]["owner_username"] or "", resource_type, rows[0]["file_path"])
                # 查询该学生是否已查看
                if student_username:
                    try:
                        viewed_row = execute_query(
                            "SELECT COUNT(*) as cnt FROM resource_view_logs WHERE student_username=? AND resource_type=? AND resource_id=?",
                            (student_username, resource_type, resource_id),
                        )
                        result["viewed"] = viewed_row[0]["cnt"] > 0 if viewed_row else False
                    except Exception:
                        result["viewed"] = False
                # 教师/管理员查看时注入浏览统计
                if include_stats:
                    try:
                        stats = execute_query(
                            """SELECT COUNT(*) as total_views,
                                      COUNT(DISTINCT student_username) as unique_viewers
                               FROM resource_view_logs
                               WHERE resource_type=? AND resource_id=?""",
                            (resource_type, resource_id),
                        )
                        if stats:
                            result["view_stats"] = {
                                "total_views": stats[0]["total_views"],
                                "unique_viewers": stats[0]["unique_viewers"],
                            }
                    except Exception:
                        result["view_stats"] = {"total_views": 0, "unique_viewers": 0}
        else:
            # 其余类型（考试/讨论/随堂测验/作业/同步练习/试题）一律走注册表：
            # 加一个类型只改 backend/resource_registry.py，不再回来添 elif 分支。
            spec = rr.spec_of(resource_type)
            if spec:
                # 讲演没有固定深链模板：必须按资源反查 kp_id 才能拼 /learn/{kp_id}。
                # 之前落回 open_url 拿到空串，绑定列表里的讲演卡片因此不可点。
                if spec.key == "lesson_cast":
                    row = execute_query_one(
                        "SELECT title, kp_id FROM lesson_casts WHERE id=?",
                        (rr.normalize_id(resource_id),),
                    )
                    if row:
                        result["name"] = rr.display_name(spec, row["title"])
                        if row["kp_id"]:
                            result["url"] = f"/learn/{int(row['kp_id'])}"
                else:
                    rows = rr.query_fn(spec)(
                        f"SELECT {spec.name_col} AS name FROM {spec.table} WHERE {spec.id_col}=?",
                        (rr.normalize_id(resource_id),),
                    )
                    if rows:
                        result["name"] = rr.display_name(spec, rows[0]["name"])
                        # 学生看到的考试入口是作答页；/exam?open= 是教师端只读预览。
                        if spec.key == "exam" and student_username:
                            result["url"] = f"/exam-take/{rr.normalize_id(resource_id)}"
                        else:
                            result["url"] = rr.open_url(spec, resource_id)

    except Exception as e:
        logger.warning(f"解析资源绑定失败 (type={resource_type}, id={resource_id}): {e}")
    if not result["name"]:
        result["name"] = f"[{resource_type}:{resource_id}]"
    return result


# ═══════════════════════════════════════════════════════════
# AI 辅助生成课程结构
# ═══════════════════════════════════════════════════════════

class AIGenerateRequest(BaseModel):
    """AI 生成课程请求"""
    content: str = ""           # 文本内容
    subject: str = ""  # 学科（由前端传递）
    grade: str = ""    # 年级（由前端传递）
    course_name: str = ""       # 课程名称（留空由 AI 推断）
    auto_save: bool = False     # 是否自动保存到数据库

@router.post("/ai-generate", summary="AI 辅助生成课程结构")
async def ai_generate_curriculum(req: AIGenerateRequest, request: Request):
    """上传教学内容文本，AI 自动提取课程→章节→知识点结构"""
    user = get_current_user(request)
    if not _can_manage(user):
        raise HTTPException(status_code=403, detail="权限不足")

    if not req.content.strip():
        raise HTTPException(status_code=400, detail="请输入教学内容文本")

    # 获取 API Key（复用 chat_router 的缓存逻辑）
    api_key, _ = get_api_keys(user["username"])
    if not api_key:
        raise HTTPException(status_code=400, detail="未配置 API Key，请在系统配置中设置")

    # 构造 Prompt
    course_hint = f"课程名称：{req.course_name}" if req.course_name else "请根据内容推断课程名称"
    prompt = f"""你是教学大纲设计师。将以下教学内容提取为 JSON 大纲。

【三条铁律】
1. 结构: 章→节→知识点，知识点只放在节下
2. ⚠️ 知识点名称绝不能与节名相同
3. 每个节至少拆出 1~2 个知识点

学科：{req.subject}，年级：{req.grade.replace('|', '、')}，{course_hint}

✅ 正确: 节="机器学习基础" → 知识点=["监督学习算法","模型评估方法"]
❌ 禁止: 节="机器学习基础" → 知识点=["机器学习基础"]  ← 完全重复！

输出格式：
{{"course_name":"...","chapters":[{{"name":"章","children":[
  {{"name":"节","knowledge_points":[{{"name":"知识点","difficulty":"easy","estimated_minutes":20}}]}}
]}}]}}

内容：
{req.content[:8000]}"""

    try:
        from backend.api.ai_service import call_ai_async
        ai_response = await call_ai_async(prompt, api_key, json_mode=True)
    except Exception as e:
        logger.error(f"AI 生成课程失败: {e}")
        raise HTTPException(status_code=500, detail=f"AI 调用失败: {str(e)}")

    # 解析 AI 返回的 JSON
    result = _parse_ai_json(ai_response)
    if not result:
        raise HTTPException(status_code=500, detail="AI 返回格式异常，无法解析为课程结构")

    # 后处理：修正 AI 输出的不合格知识点（同名、缺失等）
    _fix_kp_names(result)

    # 自动保存
    if req.auto_save:
        saved = _save_ai_result(result, req.subject, req.grade, user["username"])
        result["saved"] = saved

    return result


@router.post("/ai-generate-from-file", summary="上传文档 AI 生成课程结构")
async def ai_generate_from_file(request: Request):
    """上传文档文件（txt/md/pdf/docx），AI 自动提取课程→章节→知识点结构"""
    user = get_current_user(request)
    if not _can_manage(user):
        raise HTTPException(status_code=403, detail="权限不足")

    # 获取 API Key
    api_key, _ = get_api_keys(user["username"])
    if not api_key:
        raise HTTPException(status_code=400, detail="未配置 API Key，请在系统配置中设置")

    # 解析 multipart 表单
    from starlette.datastructures import UploadFile
    form = await request.form()
    file_raw = form.get("file")
    subject_val = form.get("subject", "")
    grade_val = form.get("grade", "")
    course_name = form.get("course_name", "")
    auto_save = form.get("auto_save", "false") == "true"

    if not file_raw or not isinstance(file_raw, UploadFile) or not file_raw.filename:
        raise HTTPException(status_code=400, detail="请上传文件")
    file: UploadFile = file_raw
    subject: str = str(subject_val) if subject_val else ""
    grade: str = str(grade_val) if grade_val else ""

    # 读取文件内容（M4: 先限大小再处理, 防超大文件吃满内存; 上限与前端文案统一为 20MB）
    _MAX_UPLOAD = AI_IMPORT_MAX_UPLOAD_MB * 1024 * 1024
    content_bytes = await file.read(_MAX_UPLOAD + 1)
    if len(content_bytes) > _MAX_UPLOAD:
        raise HTTPException(status_code=400, detail=f"文件过大（上限 {AI_IMPORT_MAX_UPLOAD_MB}MB），请拆分后上传")
    filename = (file.filename or "").lower()

    # 提取文本（按扩展名处理）。M4: 解析是 CPU/IO 密集且可能很慢（恶意 PDF）,
    # 放线程池执行, 不再阻塞事件循环拖住全站。
    def _extract_text() -> str:
        if filename.endswith(".txt") or filename.endswith(".md"):
            return content_bytes.decode("utf-8", errors="replace")
        if filename.endswith(".pdf"):
            try:
                import io
                import importlib
                PyPDF2 = importlib.import_module('PyPDF2')
                reader = PyPDF2.PdfReader(io.BytesIO(content_bytes))
                return "\n".join(page.extract_text() for page in reader.pages[:100])
            except ImportError:
                try:
                    import io
                    from pdfminer.high_level import extract_text as pdf_extract  # type: ignore
                    return pdf_extract(io.BytesIO(content_bytes))
                except ImportError:
                    raise HTTPException(status_code=400, detail="缺少 PDF 解析库，请安装 PyPDF2 或 pdfminer")
        if filename.endswith(".docx"):
            try:
                import io
                from docx import Document
                doc = Document(io.BytesIO(content_bytes))
                return "\n".join(p.text for p in doc.paragraphs)
            except ImportError:
                raise HTTPException(status_code=400, detail="缺少 DOCX 解析库，请安装 python-docx")
        raise HTTPException(status_code=400, detail=f"不支持的文件类型: {filename}，支持 txt/md/pdf/docx")

    try:
        text_content = await asyncio.to_thread(_extract_text)
    except HTTPException:
        raise
    except Exception as e:
        logger.warning(f"[AI生成课程] 文件解析失败 {filename}: {e}")
        raise HTTPException(status_code=400, detail="文件解析失败，请确认文件未损坏且格式正确")

    if not text_content.strip():
        raise HTTPException(status_code=400, detail="文件内容为空或无法提取文本")

    if len(text_content) > 20000:
        text_content = text_content[:20000] + "\n\n[内容已截断，仅处理前 20000 字符]"

    # 构造 Prompt
    course_hint = f"课程名称：{course_name}" if course_name else "请根据内容推断课程名称"
    prompt = f"""你是教学大纲设计师。将文件「{filename}」中的教学内容提取为 JSON 大纲。

【三条铁律】
1. 结构: 章→节→知识点，知识点只放在节下
2. ⚠️ 知识点名称绝不能与节名相同
3. 每个节至少拆出 1~2 个知识点

学科：{subject}，年级：{grade.replace('|', '、')}，{course_hint}

✅ 正确: 节="机器学习基础" → 知识点=["监督学习算法","模型评估方法"]
❌ 禁止: 节="机器学习基础" → 知识点=["机器学习基础"]  ← 完全重复！

输出格式：
{{"course_name":"...","chapters":[{{"name":"章","children":[
  {{"name":"节","knowledge_points":[{{"name":"知识点","difficulty":"easy","estimated_minutes":20}}]}}
]}}]}}

内容：
{text_content}"""

    try:
        from backend.api.ai_service import call_ai_async
        ai_response = await call_ai_async(prompt, api_key, json_mode=True)
    except Exception as e:
        logger.error(f"AI 文件生成课程失败: {e}")
        raise HTTPException(status_code=500, detail=f"AI 调用失败: {str(e)}")

    # 解析 AI 返回的 JSON
    result = _parse_ai_json(ai_response)
    if not result:
        raise HTTPException(status_code=500, detail="AI 返回格式异常，无法解析为课程结构")

    # 后处理：修正 AI 输出的不合格知识点（同名、缺失等）
    _fix_kp_names(result)

    # 自动保存
    if auto_save:
        saved = _save_ai_result(result, subject, grade, user["username"])
        result["saved"] = saved

    result["source_file"] = filename
    return result


def _parse_ai_json(text: str) -> dict[str, Any] | None:
    """从 AI 返回文本中提取 JSON"""
    # 尝试直接解析
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        pass

    # 尝试从 ```json ``` 代码块中提取
    import re
    match = re.search(r'```(?:json)?\s*\n?(.*?)\n?```', text, re.DOTALL)
    if match:
        try:
            return json.loads(match.group(1))
        except json.JSONDecodeError:
            pass

    # 尝试从 { 到 } 提取最外层 JSON
    start = text.find('{')
    end = text.rfind('}')
    if start != -1 and end != -1 and end > start:
        try:
            return json.loads(text[start:end + 1])
        except json.JSONDecodeError:
            pass

    # 最后兜底：统一容错层（全角定界/冒号漂移/非法转义/尾逗号/代码块）
    from backend import ai_json
    parsed = ai_json.try_parse(text)
    return parsed if isinstance(parsed, dict) else None


def _save_ai_result(result: dict[str, Any], subject: str, grade: str, username: str) -> dict[str, Any]:
    """将 AI 生成的结构保存到数据库。

    M4: 整体一个事务（旧实现逐条独立提交, 中途失败留下半套课程）;
    AI 字段先做类型体检再入库（模型把 name 返回成对象/分钟数返回成字符串不再 500）。
    """
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    saved = {"course_id": None, "chapters": 0, "knowledge_points": 0}

    def _s(v: Any, limit: int = 500) -> str:
        if isinstance(v, (dict, list)):
            v = json.dumps(v, ensure_ascii=False)
        return str(v if v is not None else "")[:limit]

    def _mins(v: Any) -> int:
        try:
            return max(0, min(600, int(v)))
        except (TypeError, ValueError):
            return 30

    def _diff(v: Any) -> str:
        d = _s(v, 20)
        return d if d in ("easy", "medium", "hard") else "medium"

    def _kp_list(v: Any) -> list:
        return [x for x in v if isinstance(x, dict)] if isinstance(v, list) else []

    def _insert_kp_cur(c, chapter_id: int, kp: dict[str, Any], sort_order: int):
        c.execute(
            """INSERT INTO knowledge_points (chapter_id, name, description, learning_objectives, difficulty, estimated_minutes, sort_order, status, created_at, updated_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, 'active', ?, ?)""",
            (chapter_id, _s(kp.get("name"), 200), _s(kp.get("description"), 2000),
             _s(kp.get("learning_objectives"), 2000), _diff(kp.get("difficulty", "medium")),
             _mins(kp.get("estimated_minutes", 30)), sort_order, now, now),
        )

    course_name = _s(result.get("course_name", f"{subject}课程"), 200)
    course_code = _s(result.get("course_code", ""), 100)
    course_desc = _s(result.get("course_description", f"AI 自动生成的{subject}课程大纲"), 2000)

    with get_transaction() as conn:
        c = conn.cursor()
        c.execute(
            """INSERT INTO courses (name, code, description, grade, subject, sort_order, status, created_at, updated_at)
               VALUES (?, ?, ?, ?, ?, 0, 'active', ?, ?)""",
            (course_name, course_code, course_desc, _s(grade, 100), _s(subject, 100), now, now),
        )
        course_id = c.lastrowid
        saved["course_id"] = course_id

        chapters = result.get("chapters", [])
        if not isinstance(chapters, list):
            chapters = []
        for ch_idx, ch in enumerate(chapters):
            if not isinstance(ch, dict):
                continue
            c.execute(
                """INSERT INTO chapters (course_id, parent_id, name, description, sort_order, status, created_at, updated_at)
                   VALUES (?, NULL, ?, ?, ?, 'active', ?, ?)""",
                (course_id, _s(ch.get("name"), 200), _s(ch.get("description"), 2000), ch_idx, now, now),
            )
            ch_id = c.lastrowid
            saved["chapters"] += 1

            children = ch.get("children", [])
            if not isinstance(children, list):
                children = []
            top_kps = _kp_list(ch.get("knowledge_points", []))

            # 后处理：章既有子节又有章级知识点时, 把章级知识点并入子节（保留旧行为）
            if top_kps and children:
                for kp in top_kps:
                    kp_name = _s(kp.get("name", ""), 200)
                    matched = [s for s in children
                               if isinstance(s, dict) and _s(s.get("name", ""), 200).strip() == kp_name.strip()]
                    if matched:
                        matched[0].setdefault("knowledge_points", []).append(kp)
                    else:
                        children.append({"name": kp_name, "description": kp.get("description", ""),
                                         "knowledge_points": [kp]})
                top_kps = []

            for sec_idx, sec in enumerate(children):
                if not isinstance(sec, dict):
                    continue
                c.execute(
                    """INSERT INTO chapters (course_id, parent_id, name, description, sort_order, status, created_at, updated_at)
                       VALUES (?, ?, ?, ?, ?, 'active', ?, ?)""",
                    (course_id, ch_id, _s(sec.get("name"), 200), _s(sec.get("description"), 2000),
                     sec_idx, now, now),
                )
                sec_id = c.lastrowid
                saved["chapters"] += 1
                for kp_idx, kp in enumerate(_kp_list(sec.get("knowledge_points", []))):
                    _insert_kp_cur(c, sec_id, kp, kp_idx)
                    saved["knowledge_points"] += 1

            if top_kps and not children:
                for kp_idx, kp in enumerate(top_kps):
                    _insert_kp_cur(c, ch_id, kp, kp_idx)
                    saved["knowledge_points"] += 1

    logger.info(f"AI 生成课程已保存: {course_name} (id={course_id}), {saved}")
    return saved


# ═══════════════════════════════════════════════════════════
# AI 结果后处理：修正不合格的知识点
# ═══════════════════════════════════════════════════════════

def _fix_kp_names(result: dict[str, Any]):
    """修正 AI 返回结果中知识点名称不合格的情况"""
    for ch in result.get("chapters", []):
        for sec in ch.get("children", []):
            kps = sec.get("knowledge_points", [])
            sec_name = sec.get("name", "").strip()

            # 修正1: 知识点名与节名相同时，自动生成更具体的名称
            # 修正2: 知识点数量太少时，补充默认知识点
            new_kps = []
            for kp in kps:
                kp_name = kp.get("name", "").strip()
                if kp_name == sec_name:
                    # 根据节名自动拆解知识点
                    generated = _split_section_to_kps(sec_name, kp)
                    new_kps.extend(generated)
                else:
                    new_kps.append(kp)

            # 如果处理后仍然没有知识点，生成默认知识点
            if not new_kps and sec_name:
                new_kps.append({
                    "name": f"{sec_name}概述",
                    "description": sec.get("description", ""),
                    "learning_objectives": f"掌握{sec_name}的基本概念",
                    "difficulty": "medium",
                    "estimated_minutes": 25,
                })

            sec["knowledge_points"] = new_kps


def _split_section_to_kps(sec_name: str, original_kp: dict[str, Any]) -> list[dict[str, Any]]:
    """将节名拆解为多个具体的知识点名称"""
    difficulty = original_kp.get("difficulty", "medium")
    minutes = original_kp.get("estimated_minutes", 30)
    desc = original_kp.get("description", "")
    obj = original_kp.get("learning_objectives", "")

    # 尝试从节名中提取子知识点
    # 1) 包含"与"的：拆分为左右两部分
    if "与" in sec_name:
        parts = sec_name.split("与", 1)
        return [
            {
                "name": parts[0].strip(),
                "description": desc,
                "learning_objectives": obj or f"理解{parts[0].strip()}",
                "difficulty": difficulty,
                "estimated_minutes": max(minutes // 2, 15),
            },
            {
                "name": parts[1].strip(),
                "description": desc,
                "learning_objectives": obj or f"掌握{parts[1].strip()}",
                "difficulty": difficulty,
                "estimated_minutes": max(minutes - minutes // 2, 15),
            },
        ]

    # 2) 其他：生成"概述/核心概念/应用实践"等通用知识点
    return [
        {
            "name": f"{sec_name}基本概念",
            "description": desc,
            "learning_objectives": obj or f"理解{sec_name}的基本概念",
            "difficulty": "easy",
            "estimated_minutes": max(minutes // 2, 15),
        },
        {
            "name": f"{sec_name}核心原理",
            "description": desc,
            "learning_objectives": obj or f"掌握{sec_name}的核心原理",
            "difficulty": difficulty,
            "estimated_minutes": max(minutes - minutes // 2, 15),
        },
    ]


# ═══════════════════════════════════════════════════════════
# 完整树查询（核心端点）
# ═══════════════════════════════════════════════════════════

@router.get("/tree", summary="获取全部课程完整树形结构")
def get_curriculum_tree(request: Request):
    """返回课程→章→节→知识点的完整嵌套结构，学生视图会注入学习进度"""
    user = get_current_user(request)
    username = user["username"]
    role = user.get("role", 2)

    # 课程对所有学生和教师可见：**适用年级只是标签，不用于过滤**。
    # 真正的范围控制放在资源层（知识点绑定资源的共享范围 check_share_visibility），
    # 不放在课程层 —— 否则同一位老师给不同年级准备的内容会被学生互相看不见。
    courses = execute_query(
        "SELECT * FROM courses WHERE status='active' ORDER BY sort_order, id",
    )

    result = []
    for course in courses:
        course_dict = dict(course)
        course_dict = _ensure_subject(course_dict)
        course_dict["chapters"] = _build_course_tree(course["id"])

        # 为所有知识点注入进度（学生视图）
        if role == 2:
            all_kps = []
            def _collect_kps(nodes):
                for node in nodes:
                    _collect_kps(node.get("children", []))
                    all_kps.extend(node.get("knowledge_points", []))
            _collect_kps(course_dict["chapters"])
            _inject_progress(all_kps, username)

            # 计算进度统计
            total = len(all_kps)
            completed = sum(1 for kp in all_kps if kp.get("progress_status") == "completed")
            course_dict["progress"] = {"total": total, "completed": completed}

        result.append(course_dict)

    return result


# ═══════════════════════════════════════════════════════════
# 课程 CRUD
# ═══════════════════════════════════════════════════════════

@router.get("/courses", summary="获取课程列表")
async def list_courses(
    request: Request,
    grade: str = Query(None, description="筛选年级"),
    status: str = Query(
        "active",
        description="筛选状态：默认 active（仅在用课程）；传 all 返回全部（含已停用课程）；也可传 inactive 等具体值",
    ),
):
    """获取课程列表，支持按年级和状态筛选

    默认只返回 status='active' 的课程：改名重建后遗留的旧记录（status='inactive'）
    不该出现在统计、进度这类业务下拉框里，否则会看到重名的"多出来一门课"。
    确需查看全部（含已停用）时显式传 status=all。
    """
    user = get_current_user(request)
    conditions = []
    params = []

    if grade:
        conditions.append("grade LIKE ?")
        params.append(f"%{grade}%")
    status_filter = (status or "active").strip().lower()
    if status_filter != "all":
        conditions.append("status = ?")
        params.append(status_filter)

    where = " AND ".join(conditions) if conditions else "1=1"
    rows = execute_query(
        f"SELECT * FROM courses WHERE {where} ORDER BY sort_order, id",
        tuple(params),
    )
    for row in rows:
        _ensure_subject(row)
    return {"courses": rows, "total": len(rows)}


@router.get("/courses/{course_id}", summary="获取课程详情（含树结构）")
async def get_course(course_id: int, request: Request):
    """获取课程信息及完整的章节-知识点树"""
    user = get_current_user(request)
    course = execute_query_one("SELECT * FROM courses WHERE id=?", (course_id,))
    if not course:
        raise HTTPException(status_code=404, detail="课程不存在")

    course_dict = dict(course)
    course_dict = _ensure_subject(course_dict)
    course_dict["chapters"] = _build_course_tree(course_id)

    # 学生注入进度
    if user.get("role") == 2:
        all_kps = []
        def _collect_kps(nodes):
            for node in nodes:
                _collect_kps(node.get("children", []))
                all_kps.extend(node.get("knowledge_points", []))
        _collect_kps(course_dict["chapters"])
        _inject_progress(all_kps, user["username"])
        total = len(all_kps)
        completed = sum(1 for kp in all_kps if kp.get("progress_status") == "completed")
        course_dict["progress"] = {"total": total, "completed": completed}

    return course_dict


@router.post("/courses", summary="创建课程")
async def create_course(req: CourseCreate, request: Request):
    """创建新课程（教师/管理员）"""
    user = get_current_user(request)
    if not _can_manage(user):
        raise HTTPException(status_code=403, detail="权限不足")

    if not req.name.strip():
        raise HTTPException(status_code=400, detail="请输入课程名称")
    _assert_can_edit_course(user, {"id": 0, "subject": req.subject, "grade": req.grade}, "创建")

    now = _now()
    course_id = execute_insert_update(
        """INSERT INTO courses (name, code, description, grade, cover_image, sort_order, subject, status, created_at, updated_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, 'active', ?, ?)""",
        (req.name, req.code, req.description, req.grade, req.cover_image, req.sort_order, req.subject, now, now),
    )
    logger.info(f"用户 {user['username']} 创建课程: {req.name} (id={course_id})")
    return {"message": f"课程「{req.name}」创建成功", "course_id": course_id}


@router.put("/courses/{course_id}", summary="更新课程")
async def update_course(course_id: int, req: CourseUpdate, request: Request):
    """更新课程信息（教师/管理员）"""
    user = get_current_user(request)
    if not _can_manage(user):
        raise HTTPException(status_code=403, detail="权限不足")

    course = execute_query_one("SELECT * FROM courses WHERE id=?", (course_id,))
    if not course:
        raise HTTPException(status_code=404, detail="课程不存在")
    _assert_can_edit_course(user, course, "更新")
    if getattr(req, "subject", None) is not None or getattr(req, "grade", None) is not None:
        _assert_can_edit_course(user, {
            "id": course_id,
            "subject": req.subject if getattr(req, "subject", None) is not None else course.get("subject"),
            "grade": req.grade if getattr(req, "grade", None) is not None else course.get("grade"),
        }, "更新")

    updates = {}
    for field in ["name", "code", "description", "grade", "cover_image", "sort_order", "status", "subject"]:
        val = getattr(req, field, None)
        if val is not None:
            updates[field] = val

    if not updates:
        return {"message": "无更新内容"}

    now = _now()
    updates["updated_at"] = now
    set_clause = ", ".join(f"{k}=?" for k in updates)
    params = list(updates.values()) + [course_id]
    execute_insert_update(
        f"UPDATE courses SET {set_clause} WHERE id=?", tuple(params),
    )
    logger.info(f"用户 {user['username']} 更新课程 id={course_id}")
    return {"message": "课程更新成功"}


@router.delete("/courses/{course_id}", summary="删除课程（硬删除）")
async def delete_course(course_id: int, request: Request):
    """删除课程（管理员）—— 硬删除课程及所有关联数据。

    M3: 递归 CTE 收集**任意深度**的章节（旧实现只收两层，深层节点成孤儿）；
    主库全部删除在一个事务里，中途失败整体回滚；questions.db 跨库清理在提交后
    best-effort 执行，失败只记日志不回滚主库。
    """
    user = get_current_user(request)
    if not is_admin(user.get("username", "")):
        raise HTTPException(status_code=403, detail="权限不足：需要管理员权限")

    course = execute_query_one("SELECT * FROM courses WHERE id=?", (course_id,))
    if not course:
        raise HTTPException(status_code=404, detail="课程不存在")

    # UNION(非 ALL)自带去重: 库里即使有环也能终止
    all_chapter_ids = [r["id"] for r in execute_query(
        """WITH RECURSIVE sub(id) AS (
               SELECT id FROM chapters WHERE course_id=?
               UNION
               SELECT c.id FROM chapters c JOIN sub s ON c.parent_id = s.id
           ) SELECT id FROM sub""", (course_id,))]
    kp_ids: list[int] = []
    if all_chapter_ids:
        _ph = ",".join("?" for _ in all_chapter_ids)
        kp_ids = [r["id"] for r in execute_query(
            f"SELECT id FROM knowledge_points WHERE chapter_id IN ({_ph})",
            tuple(all_chapter_ids))]

    with get_transaction() as conn:
        c = conn.cursor()
        if kp_ids:
            kp_ph = ",".join("?" for _ in kp_ids)
            kp_tuple = tuple(kp_ids)
            c.execute(f"DELETE FROM learning_progress WHERE knowledge_point_id IN ({kp_ph})", kp_tuple)
            c.execute(f"DELETE FROM curriculum_bindings WHERE knowledge_point_id IN ({kp_ph})", kp_tuple)
            c.execute(f"DELETE FROM knowledge_prerequisites WHERE knowledge_point_id IN ({kp_ph})", kp_tuple)
            c.execute(f"DELETE FROM knowledge_prerequisites WHERE prerequisite_id IN ({kp_ph})", kp_tuple)
            c.execute(f"DELETE FROM ai_lesson_plan_cache WHERE kp_id IN ({kp_ph})", kp_tuple)
            c.execute(f"DELETE FROM kp_link WHERE kp_id IN ({kp_ph})", kp_tuple)
            c.execute(f"DELETE FROM knowledge_points WHERE id IN ({kp_ph})", kp_tuple)
        if all_chapter_ids:
            ch_ph = ",".join("?" for _ in all_chapter_ids)
            c.execute(f"DELETE FROM chapters WHERE id IN ({ch_ph})", tuple(all_chapter_ids))
        c.execute("DELETE FROM courses WHERE id=?", (course_id,))

    if kp_ids:
        try:
            from backend.question_db import execute_insert as q_exec2
            kp_ph = ",".join("?" for _ in kp_ids)
            q_exec2(f"DELETE FROM ai_practice_results WHERE kp_id IN ({kp_ph})", tuple(kp_ids))
            q_exec2(f"DELETE FROM ai_practice_keys WHERE kp_id IN ({kp_ph})", tuple(kp_ids))
        except Exception as e:
            logger.warning(f"[删除课程] questions.db 清理失败 course={course_id}: {e}")

    logger.info(f"管理员 {user['username']} 硬删除课程 id={course_id} (章节={len(all_chapter_ids)}, 知识点={len(kp_ids)})")
    return {"message": f"课程「{course['name']}」已永久删除"}


# ═══════════════════════════════════════════════════════════
# 章节 CRUD
# ═══════════════════════════════════════════════════════════

def _build_chapter_node(ch: dict[str, Any], _seen: frozenset = frozenset()) -> dict[str, Any]:
    """构建单个章节的节点（含子章节和知识点）。L2: 带访问集合, 脏数据成环也不 RecursionError"""
    node = dict(ch)
    if ch["id"] in _seen:
        node["children"] = []
        node["knowledge_points"] = []
        return node
    seen2 = _seen | {ch["id"]}
    # 子章节
    children = execute_query(
        "SELECT * FROM chapters WHERE parent_id=? AND status='active' ORDER BY sort_order, id",
        (ch["id"],),
    )
    node["children"] = [_build_chapter_node(c, seen2) for c in children]
    # 知识点
    kps = execute_query(
        "SELECT * FROM knowledge_points WHERE chapter_id=? AND status='active' ORDER BY sort_order, id",
        (ch["id"],),
    )
    node["knowledge_points"] = kps
    return node


@router.get("/chapters/{chapter_id}", summary="获取章节详情")
async def get_chapter(chapter_id: int, request: Request):
    """获取章节信息（含子章节和知识点）"""
    get_current_user(request)
    ch = execute_query_one("SELECT * FROM chapters WHERE id=?", (chapter_id,))
    if not ch:
        raise HTTPException(status_code=404, detail="章节不存在")
    return _build_chapter_node(ch)


# 同级序号留出间隔：插一条只需要改这一条的序号（取前后中值），
# 不必像 0..n-1 那样整组重写 —— 组里少一次写入，就少一次"部分失败留下重复序号"的机会。
SORT_GAP = 100


def _next_sort_order(table: str, where_sql: str, params: tuple) -> int:
    """同级末尾序号。

    新建章/节此前固定写 0：一旦该组被拖拽重排成 0..n-1，新增项就会插到最前面，
    看起来像"添加的节跑错位置"。不显式指定序号时一律排到末尾。
    """
    row = execute_query_one(
        f"SELECT MAX(sort_order) AS mx FROM {table} WHERE {where_sql}", params)
    mx = (row or {}).get("mx")
    try:
        return int(mx) + SORT_GAP
    except (TypeError, ValueError):
        return 0


@router.post("/chapters", summary="创建章节")
async def create_chapter(req: ChapterCreate, request: Request):
    """创建章节（教师/管理员）"""
    user = get_current_user(request)
    if not _can_manage(user):
        raise HTTPException(status_code=403, detail="权限不足")
    if not req.name.strip():
        raise HTTPException(status_code=400, detail="请输入章节名称")

    # 校验课程存在
    course = execute_query_one("SELECT id FROM courses WHERE id=?", (req.course_id,))
    if not course:
        raise HTTPException(status_code=404, detail="课程不存在")
    course = _course_brief(req.course_id)
    _assert_can_edit_course(user, course, "创建章节")

    # 校验父章节存在且同课程(G2)
    if req.parent_id:
        parent = _chapter_row(req.parent_id)
        if not parent:
            raise HTTPException(status_code=404, detail="父章节不存在")
        if int(parent["course_id"]) != int(req.course_id):
            raise HTTPException(status_code=400, detail="父章节不属于该课程")

    now = _now()
    sort_order = req.sort_order if req.sort_order is not None else _next_sort_order(
        "chapters",
        "course_id=? AND ifnull(parent_id, 0)=? AND status='active'",
        (req.course_id, req.parent_id or 0),
    )
    chapter_id = execute_insert_update(
        """INSERT INTO chapters (course_id, parent_id, name, description, sort_order, status, created_at, updated_at)
           VALUES (?, ?, ?, ?, ?, 'active', ?, ?)""",
        (req.course_id, req.parent_id, req.name, req.description, sort_order, now, now),
    )
    logger.info(f"用户 {user['username']} 创建章节: {req.name} (id={chapter_id})")
    return {"message": f"章节「{req.name}」创建成功", "chapter_id": chapter_id}


@router.put("/chapters/{chapter_id}", summary="更新章节")
async def update_chapter(chapter_id: int, req: ChapterUpdate, request: Request):
    """更新章节信息（教师/管理员）"""
    user = get_current_user(request)
    if not _can_manage(user):
        raise HTTPException(status_code=403, detail="权限不足")

    ch = execute_query_one("SELECT * FROM chapters WHERE id=?", (chapter_id,))
    if not ch:
        raise HTTPException(status_code=404, detail="章节不存在")
    _assert_can_edit_course(user, _course_of_chapter(chapter_id), "更新章节")

    # parent_id 用「是否显式传了」判断，而不是「是否为 None」：
    # 清空父级下拉框就是要移回顶级，旧写法会把 null 当成"没改"，导致移不回去。
    updates = {}
    for field in ["name", "description", "sort_order", "status"]:
        val = getattr(req, field, None)
        if val is not None:
            updates[field] = val
    if 'parent_id' in req.model_fields_set:
        updates["parent_id"] = req.parent_id or None

    # G2: 改父章节时同样要求同课程且不是自己的子孙
    if "parent_id" in updates:
        err = _assert_chapter_parent(chapter_id, ch["course_id"], updates["parent_id"])
        if err:
            raise HTTPException(status_code=400, detail="父章节设置无效：" + err)

    if not updates:
        return {"message": "无更新内容"}

    now = _now()
    updates["updated_at"] = now
    set_clause = ", ".join(f"{k}=?" for k in updates)
    params = list(updates.values()) + [chapter_id]
    execute_insert_update(
        f"UPDATE chapters SET {set_clause} WHERE id=?", tuple(params),
    )
    logger.info(f"用户 {user['username']} 更新章节 id={chapter_id}")
    return {"message": "章节更新成功"}


@router.delete("/chapters/{chapter_id}", summary="删除章节（硬删除）")
async def delete_chapter(chapter_id: int, request: Request):
    """删除章节（教师/管理员）—— 硬删除章节及所有关联数据（M3: 递归+事务，同 delete_course）"""
    user = get_current_user(request)
    if not _can_manage(user):
        raise HTTPException(status_code=403, detail="权限不足")

    ch = execute_query_one("SELECT * FROM chapters WHERE id=?", (chapter_id,))
    if not ch:
        raise HTTPException(status_code=404, detail="章节不存在")
    _assert_can_edit_course(user, _course_of_chapter(chapter_id), "删除章节")

    all_chapter_ids = [r["id"] for r in execute_query(
        """WITH RECURSIVE sub(id) AS (
               SELECT id FROM chapters WHERE id=?
               UNION
               SELECT c.id FROM chapters c JOIN sub s ON c.parent_id = s.id
           ) SELECT id FROM sub""", (chapter_id,))]
    placeholders = ",".join("?" for _ in all_chapter_ids)
    ch_tuple = tuple(all_chapter_ids)
    kp_ids = [r["id"] for r in execute_query(
        f"SELECT id FROM knowledge_points WHERE chapter_id IN ({placeholders})", ch_tuple)]

    with get_transaction() as conn:
        c = conn.cursor()
        if kp_ids:
            kp_ph = ",".join("?" for _ in kp_ids)
            kp_tuple = tuple(kp_ids)
            c.execute(f"DELETE FROM learning_progress WHERE knowledge_point_id IN ({kp_ph})", kp_tuple)
            c.execute(f"DELETE FROM curriculum_bindings WHERE knowledge_point_id IN ({kp_ph})", kp_tuple)
            c.execute(f"DELETE FROM knowledge_prerequisites WHERE knowledge_point_id IN ({kp_ph})", kp_tuple)
            c.execute(f"DELETE FROM knowledge_prerequisites WHERE prerequisite_id IN ({kp_ph})", kp_tuple)
            c.execute(f"DELETE FROM ai_lesson_plan_cache WHERE kp_id IN ({kp_ph})", kp_tuple)
            c.execute(f"DELETE FROM kp_link WHERE kp_id IN ({kp_ph})", kp_tuple)
            c.execute(f"DELETE FROM knowledge_points WHERE id IN ({kp_ph})", kp_tuple)
        c.execute(f"DELETE FROM chapters WHERE id IN ({placeholders})", ch_tuple)

    if kp_ids:
        try:
            from backend.question_db import execute_insert as q_exec2
            kp_ph = ",".join("?" for _ in kp_ids)
            q_exec2(f"DELETE FROM ai_practice_results WHERE kp_id IN ({kp_ph})", tuple(kp_ids))
            q_exec2(f"DELETE FROM ai_practice_keys WHERE kp_id IN ({kp_ph})", tuple(kp_ids))
        except Exception as e:
            logger.warning(f"[删除章节] questions.db 清理失败 chapter={chapter_id}: {e}")

    logger.info(f"用户 {user['username']} 硬删除章节 id={chapter_id} (含子章节共 {len(all_chapter_ids)} 个, 知识点={len(kp_ids)})")
    return {"message": "章节已永久删除"}


@router.get("/knowledge-points/{kp_id}", summary="获取知识点详情")
async def get_knowledge_point(kp_id: int, request: Request):
    """获取知识点详情（含绑定的资源列表）"""
    user = get_current_user(request)
    _guard_kp_for_student(user, kp_id)
    kp = execute_query_one("SELECT * FROM knowledge_points WHERE id=?", (kp_id,))
    if not kp:
        raise HTTPException(status_code=404, detail="知识点不存在")

    kp_dict = dict(kp)

    # 获取绑定的资源
    bindings = execute_query(
        """SELECT cb.* FROM curriculum_bindings cb
           WHERE cb.knowledge_point_id=? ORDER BY cb.sort_order, cb.id""",
        (kp_id,),
    )
    is_teacher_or_admin = user.get("role") in (0, 1)
    student_username = user.get("username") if user.get("role") == 2 else None

    # M6: GET 不再触发破坏性清理（purge 会联动删绑定/日志/成绩, 文件一时不可达即误删）。
    # 清理由启动任务/后台负责; 这里只在展示时过滤已失效的绑定。
    from backend.api.sharing_router import share_target_exists
    resources = []
    for b in bindings:
        # G1: html/download 先取共享行 —— 死链非破坏性过滤（文件不在就不展示, 清理交给 purge）
        if b["resource_type"] in ("html", "download"):
            sr = execute_query_one(
                """SELECT owner_username, file_path, share_scope, target_users, target_grade, target_class
                   FROM shared_resources WHERE id=? AND resource_type=?""",
                (b["resource_id"], b["resource_type"]),
            )
            if not sr:
                continue
            if not share_target_exists(str(sr["owner_username"] or ""), str(sr["file_path"] or ""), b["resource_type"]):
                continue
            # 学生 additionally 按共享范围过滤
            if student_username and not check_share_visibility(
                student_username,
                str(sr["share_scope"] or ""),
                str(sr["target_users"] or ""),
                str(sr["target_grade"] or ""),
                str(sr["target_class"] or ""),
            ):
                continue
        info = _get_resource_info(b["resource_type"], b["resource_id"], include_stats=is_teacher_or_admin, student_username=student_username)
        # M6: 资源行已不存在的脏绑定（占位名 [type:id]）展示时过滤, 删除交给后台清理
        if str(info.get("name") or "").startswith(f"[{b['resource_type']}:"):
            continue
        resources.append({
            "binding_id": b["id"],
            "resource_type": b["resource_type"],
            "resource_id": b["resource_id"],
            "resource_name": info["name"],
            "resource_url": info["url"],
            "sort_order": b["sort_order"],
            "created_at": b["created_at"],
            "view_stats": info.get("view_stats"),
            "viewed": info.get("viewed"),
        })
    kp_dict["resources"] = resources

    # 学生注入进度
    if user.get("role") == 2:
        progress = execute_query_one(
            "SELECT status, score FROM learning_progress WHERE student_username=? AND knowledge_point_id=?",
            (user["username"], kp_id),
        )
        if progress:
            kp_dict["progress_status"] = progress["status"]
            kp_dict["progress_score"] = progress["score"]
        else:
            kp_dict["progress_status"] = "not_started"
            kp_dict["progress_score"] = 0

    return kp_dict


@router.post("/knowledge-points", summary="创建知识点")
async def create_knowledge_point(req: KnowledgePointCreate, request: Request):
    """创建知识点（教师/管理员）"""
    user = get_current_user(request)
    if not _can_manage(user):
        raise HTTPException(status_code=403, detail="权限不足")
    if not req.name.strip():
        raise HTTPException(status_code=400, detail="请输入知识点名称")

    # 校验章节存在
    ch = execute_query_one("SELECT id FROM chapters WHERE id=?", (req.chapter_id,))
    if not ch:
        raise HTTPException(status_code=404, detail="章节不存在")
    _assert_can_edit_course(user, _course_of_chapter(req.chapter_id), "创建知识点")

    now = _now()
    sort_order = req.sort_order if req.sort_order is not None else _next_sort_order(
        "knowledge_points", "chapter_id=? AND status='active'", (req.chapter_id,))
    kp_id = execute_insert_update(
        """INSERT INTO knowledge_points (chapter_id, name, description, learning_objectives, difficulty, estimated_minutes, sort_order, status, created_at, updated_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, 'active', ?, ?)""",
        (req.chapter_id, req.name, req.description, req.learning_objectives,
         req.difficulty, req.estimated_minutes, sort_order, now, now),
    )
    logger.info(f"用户 {user['username']} 创建知识点: {req.name} (id={kp_id})")
    return {"message": f"知识点「{req.name}」创建成功", "kp_id": kp_id}


@router.put("/knowledge-points/{kp_id}", summary="更新知识点")
async def update_knowledge_point(kp_id: int, req: KnowledgePointUpdate, request: Request):
    """更新知识点信息（教师/管理员）"""
    user = get_current_user(request)
    if not _can_manage(user):
        raise HTTPException(status_code=403, detail="权限不足")

    kp = execute_query_one("SELECT * FROM knowledge_points WHERE id=?", (kp_id,))
    if not kp:
        raise HTTPException(status_code=404, detail="知识点不存在")
    course = _course_of_kp(kp_id)
    _assert_can_edit_course(user, course, "更新知识点")

    updates = {}
    for field in ["name", "description", "learning_objectives", "difficulty", "estimated_minutes", "sort_order", "status"]:
        val = getattr(req, field, None)
        if val is not None:
            updates[field] = val

    # 换所属章节：只在真改了时处理，并兜住"目标章节不存在/已删/跨课程"三种脏请求
    if req.chapter_id is not None and req.chapter_id != kp["chapter_id"]:
        target = execute_query_one(
            "SELECT id, course_id, status FROM chapters WHERE id=?", (req.chapter_id,))
        if not target or (target["status"] or "active") != "active":
            raise HTTPException(status_code=400, detail="目标章节不存在或已被删除")
        if not course or int(target["course_id"]) != int(course["id"]):
            raise HTTPException(status_code=400, detail="只能在同一门课程内移动知识点")
        updates["chapter_id"] = req.chapter_id
        # 没显式给序号时排到新章节末尾，避免和本章已有知识点撞号（与创建知识点同口径）
        if req.sort_order is None:
            updates["sort_order"] = _next_sort_order(
                "knowledge_points", "chapter_id=? AND status='active'", (req.chapter_id,))

    if not updates:
        return {"message": "无更新内容"}

    now = _now()
    updates["updated_at"] = now
    set_clause = ", ".join(f"{k}=?" for k in updates)
    params = list(updates.values()) + [kp_id]
    execute_insert_update(
        f"UPDATE knowledge_points SET {set_clause} WHERE id=?", tuple(params),
    )
    logger.info(f"用户 {user['username']} 更新知识点 id={kp_id}")
    return {"message": "知识点更新成功"}


@router.delete("/knowledge-points/{kp_id}", summary="删除知识点（硬删除）")
async def delete_knowledge_point(kp_id: int, request: Request):
    """删除知识点（教师/管理员）—— 硬删除并清理关联数据"""
    user = get_current_user(request)
    if not _can_manage(user):
        raise HTTPException(status_code=403, detail="权限不足")

    kp = execute_query("SELECT * FROM knowledge_points WHERE id=?", (kp_id,))
    if not kp:
        raise HTTPException(status_code=404, detail="知识点不存在")
    _assert_can_edit_course(user, _course_of_kp(kp_id), "删除知识点")

    execute_insert_update("DELETE FROM learning_progress WHERE knowledge_point_id=?", (kp_id,))
    execute_insert_update("DELETE FROM curriculum_bindings WHERE knowledge_point_id=?", (kp_id,))
    # 清理 AI 练习独立成绩
    from backend.question_db import execute_insert as q_exec
    q_exec("DELETE FROM ai_practice_results WHERE kp_id=?", (kp_id,))
    execute_insert_update("DELETE FROM knowledge_points WHERE id=?", (kp_id,))

    logger.info(f"用户 {user['username']} 硬删除知识点 id={kp_id}")
    return {"message": "知识点已永久删除"}


# ═══════════════════════════════════════════════════════════
# 资源绑定
# ═══════════════════════════════════════════════════════════

@router.get("/knowledge-points/{kp_id}/resources", summary="获取知识点绑定的资源列表")
async def get_kp_resources(kp_id: int, request: Request):
    """获取指定知识点下绑定的所有资源（学生视图自动过滤无权资源）"""
    user = get_current_user(request)
    username = user["username"]
    role = user.get("role", 2)
    _guard_kp_for_student(user, kp_id)
    kp = execute_query_one("SELECT id FROM knowledge_points WHERE id=?", (kp_id,))
    if not kp:
        raise HTTPException(status_code=404, detail="知识点不存在")

    # 教师/管理员可见全部，学生需按共享范围过滤
    is_student = role == 2

    bindings = execute_query(
        """SELECT cb.* FROM curriculum_bindings cb
           WHERE cb.knowledge_point_id=? ORDER BY cb.sort_order, cb.id""",
        (kp_id,),
    )
    is_teacher_or_admin = not is_student
    student_username = user.get("username") if is_student else None

    # M6/G1: GET 不做破坏性清理; 共享行缺失或文件已不存在的绑定展示时过滤
    from backend.api.sharing_router import share_target_exists
    resources = []
    for b in bindings:
        if b["resource_type"] in ("html", "download"):
            sr = execute_query_one(
                """SELECT owner_username, file_path, share_scope, target_users, target_grade, target_class
                   FROM shared_resources WHERE id=? AND resource_type=?""",
                (b["resource_id"], b["resource_type"]),
            )
            if not sr:
                continue
            if not share_target_exists(str(sr["owner_username"] or ""), str(sr["file_path"] or ""), b["resource_type"]):
                continue
            if is_student and not check_share_visibility(
                student_username,
                str(sr["share_scope"] or ""),
                str(sr["target_users"] or ""),
                str(sr["target_grade"] or ""),
                str(sr["target_class"] or ""),
            ):
                continue

        info = _get_resource_info(b["resource_type"], b["resource_id"], include_stats=is_teacher_or_admin, student_username=student_username)
        # M6: 资源行已不存在的脏绑定（占位名 [type:id]）展示时过滤, 删除交给后台清理
        if str(info.get("name") or "").startswith(f"[{b['resource_type']}:"):
            continue
        resources.append({
            "binding_id": b["id"],
            "knowledge_point_id": b["knowledge_point_id"],
            "resource_type": b["resource_type"],
            "resource_id": b["resource_id"],
            "resource_name": info["name"],
            "resource_url": info["url"],
            "sort_order": b["sort_order"],
            "created_at": b["created_at"],
            "view_stats": info.get("view_stats"),
            "viewed": info.get("viewed"),
        })
    return {"resources": resources, "total": len(resources)}


def _split_grades(value: Any) -> list[str]:
    """课程适用年级 → 列表。

    约定用 | 分隔（表单里 tags 多选、保存时 join('|')），但库里历史数据出现过
    , / ， / 、 混用，这里一律兼容拆开——否则「高一|高二」会被当成一个年级名，
    学生练习提交会因「高一 not in ['高一|高二']」被 403 拒掉。
    """
    raw = str(value or "").replace("，", ",").replace("、", ",").replace("|", ",")
    return [x.strip() for x in raw.split(",") if x.strip()]


def _course_grade_names(kp_id: int) -> list[str]:
    """知识点所属课程的年级名（课程可能是多年级共用）。"""
    rows = execute_query(
        """SELECT c.grade FROM knowledge_points kp
           JOIN chapters ch ON ch.id = kp.chapter_id
           JOIN courses c ON c.id = ch.course_id
           WHERE kp.id=?""",
        (kp_id,),
    )
    if not rows:
        return []
    return _split_grades(rows[0]["grade"])


def _auto_open_file_share(username: str, kp_id: int, resource_type: str, resource_id: str) -> dict | None:
    """绑定个人文件后自动放开共享范围：已有年级 ∪ 课程年级 ∪ 教师任教年级。

    （多年级教师不会只放开课程所在年级；重复绑定到其它年级课程时自动并入新年级）
    只处理「自动登记的私有资源」与「已按年级共享的资源」，且不动别人的文件。
    """
    try:
        sr_row = execute_query(
            "SELECT owner_username, share_scope, target_grade, target_class FROM shared_resources WHERE id=?",
            (resource_id,),
        )
        if not sr_row:
            return
        sr0 = sr_row[0]
        if str(sr0["owner_username"] or "") != username:
            return
        _tclass = str(sr0["target_class"] or "").strip()
        _tgrade = str(sr0["target_grade"] or "").strip()
        private_auto = sr0["share_scope"] == "teacher" and not _tgrade   # 自动登记的私有资源
        grade_shared = sr0["share_scope"] == "class" and not _tclass     # 已按年级共享的资源
        if not (private_auto or grade_shared):
            return
        grades: list[str] = [g.strip() for g in _tgrade.split(",") if g.strip()]
        grades += _course_grade_names(kp_id)
        grades += [g["name"] for g in get_teacher_grades(username) if g.get("name")]
        merged = list(dict.fromkeys(grades))
        if merged:
            execute_insert_update(
                "UPDATE shared_resources SET share_scope='class', target_users='', target_grade=?, updated_at=? WHERE id=?",
                (",".join(merged), _now(), resource_id),
            )
            logger.info(f"绑定 {resource_type}:{resource_id} 后自动放开共享年级: {','.join(merged)}")
            return {"resource_type": resource_type, "resource_id": str(resource_id), "grades": merged}
    except Exception as e:
        logger.warning(f"绑定后更新文件共享范围失败: {e}")
    return None


def _auto_open_activity_scope(username: str, kp_id: int, spec, resource_id: str) -> dict | None:
    """活动类资源（作业/同步练习/随堂测验/考试/讨论）绑定后，把可见范围收敛到课程年级。

    只处理「什么都没设」的情况：知识点页 AI 生成的练习 target_grade/target_scope 都是空串，
    按 practice_router 的可见性判定等于全校学生都能看到 —— 而绑定到某课程知识点的本意是
    给这个课程年级用。已在创建页设过范围的一律不动，避免把老师自己的设定改掉。
    """
    if not spec or not spec.grade_col or not spec.subject_col:
        return
    try:
        rows = rr.query_fn(spec)(
            f"SELECT {spec.owner_col} AS owner, {spec.grade_col} AS grade,"
            f" COALESCE({spec.scope_col or chr(39)*2},'') AS scope"
            f" FROM {spec.table} WHERE {spec.id_col}=?",
            (rr.normalize_id(resource_id),),
        )
        if not rows:
            return
        r0 = rows[0]
        if str(r0.get("owner") or "") != username:
            return                                    # 管理员绑别人的资源：不改人家的可见范围
        if str(r0.get("grade") or "").strip() or str(r0.get("scope") or "").strip():
            return                                    # 已经设过范围，不动
        grades = list(dict.fromkeys(
            _course_grade_names(kp_id)
            + [g["name"] for g in get_teacher_grades(username) if g.get("name")]
        ))
        if not grades:
            return
        rr.update_fn(spec)(
            f"UPDATE {spec.table} SET {spec.grade_col}=?, updated_at=? WHERE {spec.id_col}=?",
            (",".join(grades), _now(), rr.normalize_id(resource_id)),
        )
        logger.info(f"绑定 {spec.key}:{resource_id} 后自动放开目标年级: {','.join(grades)}")
        return {"resource_type": spec.key, "resource_id": str(resource_id), "grades": grades}
    except Exception as e:
        logger.warning(f"绑定后更新活动可见范围失败 ({spec.key}): {e}")
    return None


def _validate_bind(user: dict[str, Any], kp_id: int, resource_type: str, resource_id: str) -> tuple[str, str, str]:
    """校验一条绑定请求 → (status, 规范化 id, 失败原因)。

    status: created=可绑定 / duplicated=已绑过 / rejected=不合法
    """
    spec = rr.spec_of(resource_type)
    if not spec or not spec.bindable:
        return "rejected", "", f"无效的资源类型：{resource_type}（可选: {', '.join(sorted(rr.BINDABLE_KEYS))}）"
    rid = rr.normalize_id(resource_id)
    if not rid:
        return "rejected", "", "资源 ID 为空"
    username = user["username"]
    # 教师只能绑自己创建的资源；管理员不限（候选范围对管理员本来就是全部）
    if not is_admin(username) and not _check_resource_ownership(resource_type, rid, username):
        logger.warning(f"用户 {username} 尝试绑定非自己的资源 {resource_type}:{rid}")
        return "rejected", rid, "只能绑定自己的资源"
    if execute_query_one(
        "SELECT id FROM curriculum_bindings WHERE knowledge_point_id=? AND resource_type=? AND resource_id=?",
        (kp_id, resource_type, rid),
    ):
        return "duplicated", rid, "该资源已绑定到此知识点"
    return "created", rid, ""


def _after_bind_side_effects(username: str, kp_id: int, plans: list[tuple[str, str]]) -> list[dict]:
    """绑定成功后的两件事（都是 best-effort，失败不回滚绑定）：放开可见范围、清理重绑练习的旧成绩。

    M7: 返回共享范围变更明细, 由响应带给前端明示教师;
    M2: 只有绑定的确为练习答题页时才清旧成绩, 绑普通课件不再误伤。
    """
    changes: list[dict] = []
    for rtype, rid in plans:
        try:
            if rtype in ("html", "download"):
                ch = _auto_open_file_share(username, kp_id, rtype, rid)
            else:
                ch = _auto_open_activity_scope(username, kp_id, rr.spec_of(rtype), rid)
            if ch:
                changes.append(ch)
        except Exception as e:
            logger.warning(f"绑定后处理可见范围失败 ({rtype}:{rid}): {e}")
    if any(t == "html" and _is_practice_html_resource(rid) for t, rid in plans):
        # 重新绑定练习资源时清空学生作答记录
        try:
            from backend.question_db import execute_insert as q_clear
            q_clear("DELETE FROM ai_practice_results WHERE kp_id=?", (kp_id,))
        except Exception:
            pass
    return changes


@router.post("/bindings", summary="绑定资源到知识点")
async def create_binding(req: BindingCreate, request: Request):
    """将已有资源绑定到知识点（教师/管理员）。一次绑多条请用 /bindings/batch。"""
    user = get_current_user(request)
    if not _can_manage(user):
        raise HTTPException(status_code=403, detail="权限不足")

    # 校验知识点存在
    kp = execute_query_one("SELECT id FROM knowledge_points WHERE id=?", (req.knowledge_point_id,))
    if not kp:
        raise HTTPException(status_code=404, detail="知识点不存在")
    _assert_can_edit_course(user, _course_of_kp(req.knowledge_point_id), "绑定资源")

    status, rid, reason = _validate_bind(user, req.knowledge_point_id, req.resource_type, req.resource_id)
    if status == "rejected":
        raise HTTPException(status_code=403 if reason == "只能绑定自己的资源" else 400, detail=reason)
    if status == "duplicated":
        raise HTTPException(status_code=409, detail=reason)

    binding_id = execute_insert_update(
        """INSERT INTO curriculum_bindings (knowledge_point_id, resource_type, resource_id, sort_order, created_at)
           VALUES (?, ?, ?, ?, ?)""",
        (req.knowledge_point_id, req.resource_type, rid, req.sort_order, _now()),
    )
    scope_changes = _after_bind_side_effects(user["username"], req.knowledge_point_id, [(req.resource_type, rid)])
    logger.info(f"用户 {user['username']} 绑定资源 {req.resource_type}:{rid} 到知识点 {req.knowledge_point_id}")
    return {"message": "资源绑定成功", "binding_id": binding_id, "scope_changes": scope_changes}


@router.post("/bindings/batch", summary="批量绑定资源到知识点（可跨类型）")
async def create_bindings_batch(req: BindingBatchRequest, request: Request):
    """一次提交多条绑定：逐条校验、一个事务落库，重复项静默跳过而不是整批报错。

    旧做法是前端 for 循环串行 POST N 次：慢、中途失败留下半套结果、
    422/403 的错误体（detail 是数组）还会被拼成 [object Object] 弹给老师。
    """
    user = get_current_user(request)
    if not _can_manage(user):
        raise HTTPException(status_code=403, detail="权限不足")
    if not req.items:
        raise HTTPException(status_code=400, detail="绑定列表为空")
    kp = execute_query_one("SELECT id FROM knowledge_points WHERE id=?", (req.knowledge_point_id,))
    if not kp:
        raise HTTPException(status_code=404, detail="知识点不存在")
    _assert_can_edit_course(user, _course_of_kp(req.knowledge_point_id), "绑定资源")

    plans: list[tuple[str, str, int]] = []
    failed: list[dict[str, Any]] = []
    duplicated = 0
    seen: set[tuple[str, str]] = set()
    for idx, item in enumerate(req.items):
        status, rid, reason = _validate_bind(user, req.knowledge_point_id, item.resource_type, item.resource_id)
        if status == "duplicated" or (item.resource_type, rid) in seen:
            duplicated += 1                     # 库里有 / 本次请求里重复出现，都算重复
            continue
        if status != "created":
            failed.append({"resource_type": item.resource_type, "resource_id": item.resource_id,
                           "reason": reason})
            continue
        seen.add((item.resource_type, rid))
        plans.append((item.resource_type, rid, item.sort_order or idx))

    created = 0
    scope_changes: list[dict] = []
    if plans:
        now = _now()
        with get_transaction() as conn:
            cur = conn.cursor()
            for rtype, rid, sort_order in plans:
                cur.execute(
                    """INSERT INTO curriculum_bindings
                       (knowledge_point_id, resource_type, resource_id, sort_order, created_at)
                       VALUES (?, ?, ?, ?, ?)""",
                    (req.knowledge_point_id, rtype, rid, sort_order, now),
                )
                created += 1
        scope_changes = _after_bind_side_effects(
            user["username"], req.knowledge_point_id, [(t, r) for t, r, _ in plans])

    logger.info(
        f"用户 {user['username']} 批量绑定知识点 {req.knowledge_point_id}: "
        f"新增 {created} · 重复 {duplicated} · 失败 {len(failed)}")
    return {"message": f"成功绑定 {created} 个资源", "created": created,
            "duplicated": duplicated, "failed": failed, "scope_changes": scope_changes}



@router.delete("/bindings/{binding_id}", summary="解绑资源")
async def delete_binding(binding_id: int, request: Request):
    """从知识点解绑资源（教师/管理员）"""
    user = get_current_user(request)
    if not _can_manage(user):
        raise HTTPException(status_code=403, detail="权限不足")

    binding = execute_query_one("SELECT * FROM curriculum_bindings WHERE id=?", (binding_id,))
    if not binding:
        raise HTTPException(status_code=404, detail="绑定记录不存在")
    _assert_can_edit_course(user, _course_of_kp(binding["knowledge_point_id"]), "解绑资源")

    # M2: 只有解绑练习答题页才清成绩, 解绑普通课件不再误伤学生作答记录
    if binding["resource_type"] == "html" and _is_practice_html_resource(binding["resource_id"]):
        try:
            from backend.question_db import execute_insert as q_clear
            q_clear("DELETE FROM ai_practice_results WHERE kp_id=?", (binding["knowledge_point_id"],))
        except Exception:
            pass

    execute_insert_update("DELETE FROM curriculum_bindings WHERE id=?", (binding_id,))
    logger.info(f"用户 {user['username']} 解绑资源 binding_id={binding_id}")
    return {"message": "资源已解绑"}


@router.put("/bindings/reorder", summary="重排知识点下绑定资源的展示顺序")
async def reorder_bindings(req: BindingReorderRequest, request: Request):
    """教师/管理员调整某知识点下关联资源的顺序（整体覆盖式提交）。

    与章节/知识点的 /reorder 同口径：先整批校验（绑定存在 + 有该课程的维护权限），
    再在一个事务里落库；任何一项不合格就整批拒绝，避免留下半套顺序。
    """
    user = get_current_user(request)
    if not _can_manage(user):
        raise HTTPException(status_code=403, detail="权限不足")
    if not req.items:
        raise HTTPException(status_code=400, detail="排序列表为空")

    plans: list[tuple[str, tuple]] = []
    rejected: list[dict[str, Any]] = []
    for item in req.items:
        b = execute_query_one(
            "SELECT id, knowledge_point_id FROM curriculum_bindings WHERE id=?",
            (item.binding_id,))
        if not b:
            rejected.append({"id": item.binding_id, "reason": "绑定不存在"})
            continue
        denial = _course_edit_denial(user, _course_of_kp(b["knowledge_point_id"]))
        if denial:
            rejected.append({"id": item.binding_id, "reason": denial})
            continue
        plans.append((
            "UPDATE curriculum_bindings SET sort_order=? WHERE id=?",
            (item.sort_order, item.binding_id),
        ))

    if rejected:
        detail = "；".join(f"{r['id']}: {r['reason']}" for r in rejected[:5])
        logger.warning(
            f"用户 {user['username']} 资源排序整批未生效（{len(rejected)} 项不合格）: {detail}")
        raise HTTPException(status_code=400, detail=f"排序未生效：{detail}")

    with get_transaction() as conn:
        cur = conn.cursor()
        for sql, params in plans:
            cur.execute(sql, params)

    logger.info(f"用户 {user['username']} 调整知识点资源顺序: {len(plans)} 项")
    return {"message": "排序已更新", "updated": {"bindings": len(plans)}}


def _register_personal_resources(username: str, resource_type: str) -> None:
    """把教师个人目录（html / downloads）中尚未入库的文件，
    自动登记为「仅本人可见」的私有共享记录（share_scope='teacher', target_users=本人），
    使其能出现在「管理绑定资源」候选列表中。
    绑定发生时（create_binding）会自动将共享范围放开到课程年级，此前对学生不可见。"""
    from backend.utils import get_user_base_dir
    subdir = "html" if resource_type == "html" else "downloads"
    scan_dir = os.path.join(get_user_base_dir(username), subdir)
    if not os.path.isdir(scan_dir):
        return
    # M6: 串行化「读已知集合 → 扫盘 → 补登记」, 并发请求不再产生重复登记行
    with _REGISTER_LOCK:
        # 先清除本目录中文件已丢失的脏行（重命名/外部删除后的旧记录），再补登记新文件
        try:
            from backend.api.sharing_router import purge_dead_share_rows
            purge_dead_share_rows(owner=username, resource_type=resource_type)
        except Exception:
            pass
        exts = (".html", ".htm") if resource_type == "html" else None
        try:
            rows = execute_query(
                "SELECT file_path FROM shared_resources WHERE owner_username=? AND resource_type=?",
                (username, resource_type),
            )
            known = {(os.path.basename((r["file_path"] or "").replace("\\", "/")) or "").lower() for r in rows}
        except Exception:
            known = set()
        now = _now()
        created = 0
        for fname in sorted(os.listdir(scan_dir), key=str.lower):
            fpath = os.path.join(scan_dir, fname)
            if not os.path.isfile(fpath):
                continue
            low = fname.lower()
            if exts:
                if not low.endswith(exts):
                    continue
            elif "." not in fname:
                # 无扩展名的下载文件会被空目录共享清理误判为目录，跳过
                continue
            if low in known:
                continue
            try:
                execute_insert_update(
                    """INSERT INTO shared_resources
                       (owner_username, file_path, file_name, resource_type, share_scope,
                        target_users, target_grade, target_class, created_at, updated_at)
                       VALUES (?, ?, ?, ?, 'teacher', ?, '', '', ?, ?)""",
                    (username, f"{username}/{subdir}/{fname}", os.path.splitext(fname)[0],
                     resource_type, username, now, now),
                )
                known.add(low)
                created += 1
            except Exception as e:
                logger.warning(f"自动登记个人资源失败 ({username}/{fname}): {e}")
        if created:
            logger.info(f"教师 {username} 自动登记个人资源 {created} 条 (type={resource_type})")


def _candidate_where(spec, username: str, admin_all: bool) -> tuple[str, list]:
    """候选范围：教师只看自己创建的，管理员看全部（2026-10-26 确认的口径）。"""
    conds: list[str] = []
    params: list[Any] = []
    if spec.key in ("html", "download"):
        conds.append("resource_type=?")
        params.append(spec.key)
    # 公共资源（如热点文章）没有 owner 列，不能按创建者过滤
    if not admin_all and spec.owner_col:
        conds.append(f"{spec.owner_col}=?")
        params.append(username)
    frag, sparams = rr.status_filter(spec)
    if frag:
        conds.append(frag.strip().removeprefix("AND "))
        params.extend(sparams)
    return (" AND " + " AND ".join(conds) if conds else ""), params


def _count_candidates(spec, username: str, admin_all: bool) -> int:
    where, params = _candidate_where(spec, username, admin_all)
    try:
        rows = rr.query_fn(spec)(
            f"SELECT COUNT(*) AS n FROM {spec.table} WHERE 1=1{where}", tuple(params))
        return int(rows[0]["n"]) if rows else 0
    except Exception as e:
        logger.warning(f"统计候选资源失败 (type={spec.key}): {e}")
        return 0


def _fetch_candidates(spec, username: str, admin_all: bool) -> list[dict[str, Any]]:
    """按注册表拉一类候选（列名全部来自 spec，不再有六段 if/elif 手写 SQL）。"""
    sel = [f"{spec.id_col} AS id", f"{spec.name_col} AS name"]
    if spec.owner_col:
        sel.append(f"{spec.owner_col} AS owner")
    for alias, col in (("subject", spec.subject_col), ("grade", spec.grade_col),
                       ("classes", spec.class_col), ("scope", spec.scope_col),
                       ("status", spec.status_col), ("created_at", spec.created_col),
                       ("source", spec.source_col), ("kp_text", spec.kp_col),
                       ("path", spec.path_col)):
        if col:
            sel.append(f"{col} AS {alias}")
    for alias, expr in spec.meta_exprs:
        sel.append(f"{expr} AS {alias}")
    where, params = _candidate_where(spec, username, admin_all)
    sql = (f"SELECT {', '.join(sel)} FROM {spec.table} WHERE 1=1{where}"
           f" ORDER BY {spec.created_col} DESC, {spec.id_col} DESC LIMIT ?")
    try:
        return rr.query_fn(spec)(sql, (*params, rr.CANDIDATE_LIMIT)) or []
    except Exception as e:
        logger.warning(f"查询候选资源失败 (type={spec.key}): {e}")
        return []


def _kp_match_context(kp_id: int | None) -> dict[str, Any] | None:
    """当前知识点 + 同章节兄弟知识点名：候选资源靠它算「是不是给这个知识点做的」。"""
    if not kp_id:
        return None
    kp = execute_query_one("SELECT id, name, chapter_id FROM knowledge_points WHERE id=?", (kp_id,))
    if not kp:
        return None
    siblings: list[str] = []
    if kp.get("chapter_id"):
        siblings = [str(r["name"] or "") for r in execute_query(
            "SELECT name FROM knowledge_points WHERE chapter_id=? AND id<>?",
            (kp["chapter_id"], kp_id)) or []]
    return {"kp_id": int(kp["id"]), "name": str(kp["name"] or ""), "siblings": siblings}


def _kp_match(spec, row: dict[str, Any], name: str, ctx: dict[str, Any] | None) -> str:
    """知识点匹配档：exact 就是本知识点 > contains 提到本知识点 > chapter 属于同章节 > none。

    依据都是现成字段：活动类资源的 knowledge_points、AI 产物文件名前缀 {kp_id}_、
    以及标题里的知识点名。这一维是「资源一多就没法选」的正解 —— 老师九成想找的
    就是这个知识点配套的那一份。
    """
    if not ctx:
        return "none"
    text = " ".join([name, str(row.get("kp_text") or "")])
    if spec.key in ("html", "download") and name.startswith(f"{ctx['kp_id']}_"):
        return "exact"
    tokens = [t for t in re.split(r"[、,，/;；|\s]+", text) if t]
    kp_name = ctx["name"]
    if kp_name and (kp_name in tokens or kp_name == text.strip()):
        return "exact"
    if kp_name and kp_name in text:
        return "contains"
    for s in ctx["siblings"]:
        if s and (s in tokens or s in text):
            return "chapter"
    return "none"


def _binding_index(resource_type: str, kp_id: int | None) -> dict[str, tuple[bool, int]]:
    """该类型现有绑定 → {资源id: (是否已绑到本知识点, 已绑其它知识点数)}，供候选列表打标。"""
    out: dict[str, tuple[bool, int]] = {}
    try:
        rows = execute_query(
            "SELECT knowledge_point_id, resource_id FROM curriculum_bindings WHERE resource_type=?",
            (resource_type,)) or []
    except Exception as e:
        logger.warning(f"查询已绑定资源失败 (type={resource_type}): {e}")
        return out
    for r in rows:
        rid = rr.normalize_id(r["resource_id"])
        here, other = out.get(rid, (False, 0))
        if kp_id and int(r["knowledge_point_id"] or 0) == int(kp_id):
            here = True
        else:
            other += 1
        out[rid] = (here, other)
    return out


@router.get("/resource-types", summary="可绑定的资源类型清单（含每类可用条数）")
async def list_bindable_resource_types(request: Request):
    """绑定框的类型清单 + 每类可绑条数：前端下拉/chips/分组/图标/标签全由它驱动。

    以前类型清单在前端与后端各硬编码一份（还各用一套 i18n 键），
    改名/加类必漏 —— 「任务」没跟着全站改成「作业」、同步练习一直没上架就是这么来的。
    """
    user = get_current_user(request)
    if not _can_manage(user):
        raise HTTPException(status_code=403, detail="权限不足")
    username = user["username"]
    admin_all = is_admin(username)
    out = []
    for key in rr.SHELF_KEYS:
        spec = rr.spec_of(key)
        out.append({
            "key": spec.key, "label_key": spec.label_key, "group": spec.group,
            "icon": spec.icon, "order": spec.order,
            "count": _count_candidates(spec, username, admin_all),
        })
    return {"types": out, "groups": [{"key": g} for g in rr.GROUP_ORDER]}


@router.get("/resources/candidates", summary="绑定资源候选清单（带分类字段与真实总数）")
async def list_bindable_candidates(
    request: Request,
    types: str = Query("", description="逗号分隔的类型键，空 = 全部上架类型"),
    kp_id: int = Query(None, description="知识点 ID（用于推荐匹配与已绑标记）"),
):
    """把选中类型的候选资源一次性拉全（含分类/推荐所需字段），前端本地分类与翻页。

    与旧的 /bindings/available 的区别，都是「资源一多就没法选」逼出来的：
    1. 不再 `ORDER BY id DESC LIMIT 200` 静默截断 —— 有硬顶，但如实返回 total/truncated；
    2. 一次可取多类型，跨类型多选一次提交；
    3. 每条带学科/年级班级/状态/时间/来源/知识点/已绑情况，供左侧分类栏与推荐排序使用。
    """
    user = get_current_user(request)
    if not _can_manage(user):
        raise HTTPException(status_code=403, detail="权限不足")
    username = user["username"]
    admin_all = is_admin(username)

    wanted = [t.strip() for t in types.split(",") if t.strip()] or list(rr.SHELF_KEYS)
    specs = [rr.spec_of(t) for t in wanted]
    specs = [s for s in specs if s and s.on_shelf and s.bindable]

    # 网页课件/下载文件：先把个人目录里没入库的文件补登记（磁盘上有、库里没有的 AI 产物）
    for spec in specs:
        if spec.key in ("html", "download"):
            try:
                _register_personal_resources(username, spec.key)
            except Exception as e:
                logger.warning(f"自动登记个人资源失败 ({username}/{spec.key}): {e}")

    ctx = _kp_match_context(kp_id)
    items: list[dict[str, Any]] = []
    totals: dict[str, int] = {}
    truncated: dict[str, bool] = {}
    for spec in specs:
        rows = _fetch_candidates(spec, username, admin_all)
        # 内容类型这一维只有文件类资源有：先按物理路径批量取显式标注，再逐条回落文件名推断
        _file_like = bool(spec.path_col)
        _kind_marks = resource_kind.marks_for(
            resource_kind.canon_path(str(r.get("owner") or ""), str(r.get("path") or ""), spec.key)
            for r in rows
        ) if _file_like else {}
        totals[spec.key] = _count_candidates(spec, username, admin_all)
        truncated[spec.key] = totals[spec.key] > len(rows)
        bound = _binding_index(spec.key, kp_id)
        meta_keys = [alias for alias, _ in spec.meta_exprs]
        for row in rows:
            rid = rr.normalize_id(row.get("id"))
            name = rr.display_name(spec, row.get("name"))
            here, other = bound.get(rid, (False, 0))
            owner = str(row.get("owner") or "")
            _phys = (resource_kind.canon_path(owner, str(row.get("path") or ""), spec.key)
                     if _file_like else "")
            _mark = _kind_marks.get(_phys) if _phys else None
            items.append({
                "type": spec.key,
                "id": rid,
                "name": name,
                # 创建者：管理员看全部时，这是判断"这是谁的资源"的关键一维
                "owner": owner,
                "owner_name": owner,          # 下面统一替换成真实姓名
                "mine": owner == username,
                "subject": str(row.get("subject") or ""),
                "grade": str(row.get("grade") or ""),
                "classes": str(row.get("classes") or ""),
                "scope": str(row.get("scope") or ""),
                "status": str(row.get("status") or ""),
                "created_at": str(row.get("created_at") or ""),
                "source": str(row.get("source") or ""),
                "kp_text": str(row.get("kp_text") or ""),
                "sub_kind": (_mark[0] if _mark else (rr.sub_kind_of(name) if _phys else "")),
                "kind_path": _phys,
                "kind_set_by": _mark[1] if _mark else "",
                "kp_match": _kp_match(spec, row, name, ctx),
                "bound_here": here,
                "bound_other": other,
                "meta": {k: row.get(k) for k in meta_keys},
                "open_url": rr.open_url(spec, rid),
            })
    # 创建者姓名：一次 IN 查询补齐（绑定框里最多几百条，别逐条查）
    owners = {str(i.get("owner") or "") for i in items} - {""}
    if owners:
        ph = ",".join("?" for _ in owners)
        name_map = {
            str(r["username"]): str(r["name"] or r["username"])
            for r in execute_query(
                f"SELECT username, name FROM users WHERE username IN ({ph})", tuple(owners)) or []
        }
        for it in items:
            it["owner_name"] = name_map.get(it["owner"], it["owner"] or "-")

    return {"items": items, "totals": totals, "truncated": truncated,
            "kp": {"id": kp_id or 0, "name": ctx["name"] if ctx else ""}}



# ═══════════════════════════════════════════════════════════
# 节点排序（拖动）
# ═══════════════════════════════════════════════════════════

class ReorderItem(BaseModel):
    """排序项：parent_id / chapter_id / subject 只有显式传了才改，不传就是"只改序号"。"""
    type: str  # "chapter" | "knowledge_point" | "course"
    id: int
    sort_order: int
    parent_id: int | None = None   # 章节新父级ID（显式传 null = 顶层）
    chapter_id: int | None = None  # 知识点新所属章节ID
    subject: str | None = None     # 课程新学科（跨学科拖动课程时才传）

    def sets_parent(self) -> bool:
        return "parent_id" in self.model_fields_set

    def sets_chapter(self) -> bool:
        return "chapter_id" in self.model_fields_set

    def sets_subject(self) -> bool:
        return "subject" in self.model_fields_set


class ReorderRequest(BaseModel):
    """拖动排序请求"""
    items: list[ReorderItem]


@router.put("/reorder", summary="拖动排序课程/章节/知识点")
async def reorder_nodes(req: ReorderRequest, request: Request):
    """拖动后批量更新排序（教师/管理员），支持同级重排与跨层级移动。

    type 支持 course（左侧栏课程）、chapter、knowledge_point（右侧树）。课程这一支
    还允许显式带 subject，用来表达"把这门课拖到别的学科里"这个手势。

    两条修正（都是"章节一拖就错乱"的直接原因）：
    1. 旧实现无条件 `SET parent_id=?`，而前端同级重排只发序号，一次拖动就把整组
       子章节的 parent_id 清成 NULL，节被拍平成顶级章；现在 parent_id/chapter_id
       未显式传就保持库里的原值。
    2. 旧实现逐条提交，中途被拒就留下"半套新序"（同组出现重复/断号，顺序看起来随机）；
       现在先整批校验、再在一个事务里落库，任何一项不合格就整批拒绝、一条都不改。
    """
    user = get_current_user(request)
    if not _can_manage(user):
        raise HTTPException(status_code=403, detail="权限不足")
    if not req.items:
        raise HTTPException(status_code=400, detail="排序列表为空")

    now = _now()
    plans: list[tuple[str, tuple]] = []
    rejected: list[dict[str, Any]] = []

    for item in req.items:
        if item.type == "chapter":
            ch = execute_query_one(
                "SELECT id, course_id, parent_id FROM chapters WHERE id=?", (item.id,))
            if not ch:
                rejected.append({"id": item.id, "type": "chapter", "reason": "章节不存在"})
                continue
            denial = _course_edit_denial(user, _course_brief(ch["course_id"]))
            if denial:
                rejected.append({"id": item.id, "type": "chapter", "reason": denial})
                continue
            # 没传 parent_id 就沿用库里的父级：只有显式传（含 null）才改层级
            parent_id = item.parent_id if item.sets_parent() else ch["parent_id"]
            err = _assert_chapter_parent(item.id, ch["course_id"], parent_id)
            if err:
                logger.warning(f"排序拒绝: 章节 {item.id} -> 父 {parent_id}: {err}")
                rejected.append({"id": item.id, "type": "chapter", "reason": err})
                continue
            plans.append((
                "UPDATE chapters SET sort_order=?, parent_id=?, updated_at=? WHERE id=?",
                (item.sort_order,
                 parent_id if parent_id and parent_id > 0 else None, now, item.id),
            ))
        elif item.type == "knowledge_point":
            kp = execute_query_one(
                "SELECT kp.id, kp.chapter_id, ch.course_id FROM knowledge_points kp"
                " JOIN chapters ch ON ch.id = kp.chapter_id WHERE kp.id=?", (item.id,))
            if not kp:
                rejected.append({"id": item.id, "type": "knowledge_point", "reason": "知识点不存在"})
                continue
            denial = _course_edit_denial(user, _course_brief(kp["course_id"]))
            if denial:
                rejected.append({"id": item.id, "type": "knowledge_point", "reason": denial})
                continue
            chapter_id = item.chapter_id if item.sets_chapter() else kp["chapter_id"]
            target_ch = execute_query_one("SELECT id, course_id FROM chapters WHERE id=?", (chapter_id,))
            if not target_ch:
                rejected.append({"id": item.id, "type": "knowledge_point",
                                 "reason": f"目标章节 {chapter_id} 不存在"})
                continue
            # M1: 与 update_knowledge_point 同口径 —— 禁止借排序把知识点移进其它课程
            if int(target_ch["course_id"]) != int(kp["course_id"]):
                rejected.append({"id": item.id, "type": "knowledge_point",
                                 "reason": "只能在同一门课程内移动知识点"})
                continue
            plans.append((
                "UPDATE knowledge_points SET sort_order=?, chapter_id=?, updated_at=? WHERE id=?",
                (item.sort_order, chapter_id, now, item.id),
            ))
        elif item.type == "course":
            co = execute_query_one(
                "SELECT id, name, subject, grade, status FROM courses WHERE id=?", (item.id,))
            if not co:
                rejected.append({"id": item.id, "type": "course", "reason": "课程不存在"})
                continue
            denial = _course_edit_denial(user, co)
            if denial:
                rejected.append({"id": item.id, "type": "course", "reason": denial})
                continue
            subject = str(co.get("subject") or "")
            sql = "UPDATE courses SET sort_order=?, updated_at=? WHERE id=?"
            params: tuple = (item.sort_order, now, item.id)
            if item.sets_subject():
                # 跨学科拖动 = 顺手改归属，会连带影响这门课之后 AI 出题落到哪个学科、
                # 题库与统计的学科筛选，以及"谁还有权维护它"，所以必须校验到目标学科。
                target = str(item.subject or "").strip()
                if not target:
                    rejected.append({"id": item.id, "type": "course",
                                     "reason": "跨学科移动必须给出目标学科（清空学科请走课程编辑）"})
                    continue
                try:
                    from backend.subject_config import require_subject
                    target = require_subject(target)
                except ValueError as e:
                    rejected.append({"id": item.id, "type": "course", "reason": str(e)})
                    continue
                denial = _course_edit_denial(user, {**co, "subject": target})
                if denial:
                    rejected.append({"id": item.id, "type": "course",
                                     "reason": f"移动到「{target}」后被拒：{denial}"})
                    continue
                subject = target
                sql = "UPDATE courses SET sort_order=?, subject=?, updated_at=? WHERE id=?"
                params = (item.sort_order, subject, now, item.id)
            plans.append((sql, params))
        else:
            rejected.append({"id": item.id, "type": item.type, "reason": "类型无效"})

    if rejected:
        detail = "；".join(f"{r['id']}({r['type']}): {r['reason']}" for r in rejected[:5])
        logger.warning(f"用户 {user['username']} 拖动排序整批未生效（{len(rejected)} 项不合格）: {detail}")
        raise HTTPException(status_code=400, detail=f"排序未生效：{detail}")

    with get_transaction() as conn:
        cur = conn.cursor()
        for sql, params in plans:
            cur.execute(sql, params)

    updated = {"chapters": sum(1 for sql, _ in plans if sql.startswith("UPDATE chapters")),
               "knowledge_points": sum(1 for sql, _ in plans if sql.startswith("UPDATE knowledge_points")),
               "courses": sum(1 for sql, _ in plans if sql.startswith("UPDATE courses"))}
    logger.info(f"用户 {user['username']} 拖动排序: {updated}")
    return {"message": "排序已更新", "updated": updated}


class SubjectReorderRequest(BaseModel):
    """学科显示顺序（完整清单，按想要的先后排好）"""
    subjects: list[str]


@router.put("/subjects/reorder", summary="拖动排序学科分组（管理员）")
async def reorder_subjects(req: SubjectReorderRequest, request: Request):
    """写入学科显示顺序。

    为什么只给管理员：这个顺序学生端课程中心、进度总览和全站约 20 处学科下拉都会跟随，
    属于全校口径；课程顺序则按任教范围放开给教师（走 _course_edit_denial）。

    成员的真相仍然是 system_config.json 的 SUBJECTS，subject_order 表只回答"谁排在前面"：
      · 传进来的名字必须都是已配置学科 —— 否则等于绕过配置页凭空造学科；
      · 本次没提到的学科（侧栏只显示有课的分组，没课的那些看不见）按现有顺序追加在末尾；
      · 整表重写顺带清掉已删学科的孤儿行。
    """
    user = get_current_user(request)
    if user.get("role", 2) != 0:
        raise HTTPException(status_code=403,
                            detail="仅管理员可以调整学科顺序（该顺序对全校学生和教师同时生效）")
    from backend.subject_config import (get_subject_members, get_subjects,
                                        invalidate_subject_order_cache)

    names: list[str] = []
    for raw in req.subjects or []:
        name = str(raw or "").strip()
        if not name:
            continue
        if name in names:
            raise HTTPException(status_code=400, detail=f"学科重复：{name}")
        names.append(name)
    if not names:
        raise HTTPException(status_code=400, detail="学科列表为空")

    members = get_subject_members()
    unknown = [n for n in names if n not in members]
    if unknown:
        raise HTTPException(
            status_code=400,
            detail=f"以下学科不在系统学科配置中，请先在系统配置里添加：{'、'.join(unknown)}")

    ordered = names + [m for m in get_subjects() if m not in set(names)]
    now = _now()
    with get_transaction() as conn:
        cur = conn.cursor()
        cur.execute("DELETE FROM subject_order")
        for idx, name in enumerate(ordered):
            cur.execute(
                "INSERT INTO subject_order (name, sort_order, updated_at) VALUES (?, ?, ?)",
                (name, idx * 100, now),
            )
    invalidate_subject_order_cache()
    logger.info(f"管理员 {user['username']} 调整学科顺序: {ordered}")
    return {"message": "学科顺序已更新", "subjects": ordered}


# ═══════════════════════════════════════════════════════════
# 学习进度
# ═══════════════════════════════════════════════════════════

@router.get("/progress", summary="学生查看自己的学习进度")
async def get_my_progress(request: Request):
    """获取当前学生的全部学习进度"""
    user = get_current_user(request)
    if user.get("role") != 2:
        raise HTTPException(status_code=403, detail="仅学生可查看学习进度")

    rows = execute_query(
        """SELECT lp.*, kp.name as knowledge_point_name, kp.chapter_id,
                  ch.name as chapter_name, ch.course_id,
                  c.name as course_name
           FROM learning_progress lp
           JOIN knowledge_points kp ON kp.id = lp.knowledge_point_id
           JOIN chapters ch ON ch.id = kp.chapter_id
           JOIN courses c ON c.id = ch.course_id
           WHERE lp.student_username=?
           ORDER BY lp.updated_at DESC""",
        (user["username"],),
    )
    return {"progress": rows, "total": len(rows)}


@router.put("/progress/{kp_id}", summary="更新知识点学习状态")
async def update_progress(kp_id: int, req: ProgressUpdate, request: Request):
    """学生更新单个知识点的学习状态"""
    user = get_current_user(request)
    if user.get("role") != 2:
        raise HTTPException(status_code=403, detail="仅学生可更新学习进度")

    if req.status not in ("not_started", "in_progress", "completed"):
        raise HTTPException(status_code=400, detail="无效的状态值")

    # M5: 自报分数夹取到 0..100, 防脏数据污染统计（分数权威来源仍是练习/考试结果）
    if req.score is not None:
        try:
            req.score = max(0.0, min(100.0, float(req.score)))
        except (TypeError, ValueError):
            req.score = None

    _guard_kp_for_student(user, kp_id)
    kp = execute_query_one("SELECT id FROM knowledge_points WHERE id=?", (kp_id,))
    if not kp:
        raise HTTPException(status_code=404, detail="知识点不存在")

    # ── 完成知识点积分奖励（仅学生，仅首次完成，需在更新前检查旧状态） ──
    is_first_completion = False
    if req.status == "completed" and user.get("role") == 2:
        old_row = execute_query_one(
            "SELECT status FROM learning_progress WHERE student_username=? AND knowledge_point_id=?",
            (user["username"], kp_id),
        )
        if not old_row or old_row["status"] != "completed":
            is_first_completion = True

    now = _now()
    existing = execute_query_one(
        "SELECT id FROM learning_progress WHERE student_username=? AND knowledge_point_id=?",
        (user["username"], kp_id),
    )

    if existing:
        completed_at = now if req.status == "completed" else None
        if req.score is not None:
            execute_insert_update(
                "UPDATE learning_progress SET status=?, score=?, completed_at=?, updated_at=? WHERE id=?",
                (req.status, req.score, completed_at, now, existing["id"]),
            )
        else:
            execute_insert_update(
                "UPDATE learning_progress SET status=?, completed_at=?, updated_at=? WHERE id=?",
                (req.status, completed_at, now, existing["id"]),
            )
    else:
        completed_at = now if req.status == "completed" else None
        score = req.score or 0
        execute_insert_update(
            """INSERT INTO learning_progress (student_username, knowledge_point_id, status, score, completed_at, updated_at)
               VALUES (?, ?, ?, ?, ?, ?)""",
            (user["username"], kp_id, req.status, score, completed_at, now),
        )

    # ── 首次完成发奖励（已在更新前记录了 is_first_completion）──
    if is_first_completion:
        try:
            from backend.reward_engine import award_participation
            kp_name = execute_query_one("SELECT name FROM knowledge_points WHERE id=?", (kp_id,))
            title = kp_name["name"] if kp_name else f"知识点#{kp_id}"
            award_participation(user["username"], "learning", str(kp_id), title)
        except Exception:
            pass

    return {"message": "学习进度已更新"}


@router.get("/progress/stats", summary="课程维度进度统计")
async def get_progress_stats(request: Request, course_id: int = Query(None)):
    """获取当前学生在各课程上的进度统计（L3: 单条聚合, 不再每课程两次查询）"""
    user = get_current_user(request)
    if user.get("role") != 2:
        raise HTTPException(status_code=403, detail="仅学生可查看")

    cond = " AND ch.course_id=?" if course_id else ""
    params: tuple = (user["username"], course_id) if course_id else (user["username"],)
    rows = execute_query(
        f"""SELECT ch.course_id, co.name AS course_name,
                   COUNT(kp.id) AS total,
                   SUM(CASE WHEN lp.status='completed' THEN 1 ELSE 0 END) AS done
            FROM knowledge_points kp
            JOIN chapters ch ON ch.id = kp.chapter_id AND ch.status='active'
            JOIN courses co ON co.id = ch.course_id AND co.status='active'
            LEFT JOIN learning_progress lp
                   ON lp.knowledge_point_id = kp.id AND lp.student_username=?
            WHERE kp.status='active'{cond}
            GROUP BY ch.course_id, co.name
            ORDER BY co.sort_order, ch.course_id""",
        params,
    )
    stats = [{"course_id": r["course_id"], "course_name": r["course_name"],
              "total": r["total"], "completed": int(r["done"] or 0),
              "rate": round(int(r["done"] or 0) / r["total"] * 100, 1) if r["total"] else 0}
             for r in rows if r["total"]]
    if course_id:
        if not stats:
            return {"course_id": course_id, "total": 0, "completed": 0, "rate": 0}
        return stats[0]
    return {"stats": stats}


def _cache_lesson_plan(kp_id: int, content: str) -> None:
    """G8: 教案文本缓存, 避免每次点"导出 Word"都重新调用大模型"""
    if not content:
        return
    try:
        execute_insert_update(
            """INSERT OR REPLACE INTO ai_lesson_plan_cache (kp_id, content, updated_at)
               VALUES (?, ?, ?)""",
            (kp_id, content, datetime.now().strftime("%Y-%m-%d %H:%M:%S")),
        )
    except Exception as e:
        logger.warning(f"[备课助手] 教案缓存写入失败 kp_id={kp_id}: {e}")


def _load_cached_lesson_plan(kp_id: int) -> str:
    try:
        rows = execute_query(
            "SELECT content, updated_at FROM ai_lesson_plan_cache WHERE kp_id=?", (kp_id,),
        )
    except Exception:
        return ""
    if not rows:
        return ""
    try:
        age_days = (datetime.now() - datetime.strptime(str(rows[0]["updated_at"]), "%Y-%m-%d %H:%M:%S")).days
    except Exception:
        age_days = 0
    if age_days > LESSON_PLAN_CACHE_DAYS:
        return ""
    return str(rows[0]["content"] or "")


def _safe_artifact_name(kp_name: Any, limit: int = 40) -> str:
    """G7: 产物文件名只保留安全字符并限长

    旧实现只替换了空格与斜杠, 知识点名里出现 : * ? " < > | 等 Windows 非法字符或超长时
    open() 直接抛错 —— 此时 AI 已经调用完, 等于白烧一次钱, 任务只报"生成失败"。
    """
    import re as _re
    s = _re.sub(r'[\\/:*?"<>|\r\n\t]+', "_", str(kp_name or ""))
    s = _re.sub(r"\s+", "_", s).strip("._ ")
    return (s[:limit].strip("._ ")) or "kp"


def _find_shared_artifact(kp_id: int, suffix: str) -> str | None:
    """G6: 在全体账号的 html 目录里找该知识点已生成的产物(供教师只读复用)"""
    import glob as _glob
    from backend.config import DATA_DIR, STU_DIR
    hits: list[str] = []
    for base in (os.path.join(DATA_DIR, STU_DIR, "*", "html"), os.path.join(DATA_DIR, "*", "html")):
        try:
            hits.extend(_glob.glob(os.path.join(base, f"{kp_id}_*{suffix}")))
        except Exception:
            continue
    return max(hits, key=os.path.getmtime) if hits else None


def _save_practice_key(kp_id: int, question_ids: list[int]) -> None:
    """G3: 记录本次练习使用的题目顺序(含答案在 question_bank 中), 供服务端判分"""
    from backend.question_db import execute_update as q_update
    try:
        q_update(
            "INSERT OR REPLACE INTO ai_practice_keys (kp_id, question_ids, updated_at) VALUES (?, ?, ?)",
            (kp_id, json.dumps([int(i) for i in question_ids if i]), datetime.now().strftime("%Y-%m-%d %H:%M:%S")),
        )
    except Exception as e:
        logger.warning(f"[AI练习] 答案键写入失败 kp_id={kp_id}: {e}")


def _is_practice_html_path(owner: str, file_path: str) -> bool:
    """M2: 按属主+路径判断是否「课程练习」答题页（命名约定 + resource_kind 双判据）。

    只有练习资源才允许在绑定/解绑/取消共享时清空学生成绩；普通课件不再误伤。
    """
    try:
        fp = str(file_path or "").replace("\\", "/")
        if fp.rsplit("/", 1)[-1].endswith("_练习.html"):
            return True
        from backend import resource_kind
        canon = resource_kind.canon_path(str(owner or ""), fp, "html")
        mark = resource_kind.marks_for([canon]).get(canon)
        return bool(mark and mark[0] == "course_practice")
    except Exception:
        return False


def _is_practice_html_resource(resource_id: str) -> bool:
    """M2: 按共享行 id 判断（行可能已被删除的场景请改用 _is_practice_html_path）"""
    try:
        row = execute_query_one(
            "SELECT owner_username, file_path FROM shared_resources WHERE id=? AND resource_type='html'",
            (resource_id,))
        if not row:
            return False
        return _is_practice_html_path(str(row["owner_username"] or ""), str(row["file_path"] or ""))
    except Exception:
        return False


def _progress_student_conditions(user: dict[str, Any], grade: str | None,
                                 class_name: str | None) -> tuple[list[str], list]:
    """G1: "待统计学生"的筛选条件全部下推 SQL(教师范围用 EXISTS, 不再把用户名拉到内存拼 IN)"""
    role = user.get("role", 2)
    conds = ["role=2"]
    params: list = []
    if role == 1:
        conds.append(
            "EXISTS (SELECT 1 FROM teacher_assignments ta WHERE ta.teacher_username=?"
            " AND ta.grade_id=users.grade_id"
            " AND (ta.class_id IS NULL OR ta.class_id=users.class_id))"
        )
        params.append(user.get("username", ""))
    if grade:
        ginfo = get_grade_by_name(grade)
        if ginfo:
            conds.append("grade_id=?")
            params.append(ginfo["id"])
        else:
            conds.append("grade=?")
            params.append(grade)
    if class_name:
        import re as _re
        cn = _re.sub(r"[^\d]", "", str(class_name))
        gid = None
        if grade:
            gi = get_grade_by_name(grade)
            if gi:
                gid = gi["id"]
        if gid:
            conds.append("class_id=(SELECT id FROM classes WHERE grade_id=? AND (name=? OR name=?))")
            params.extend([gid, cn + "\u73ed", cn])
        else:
            conds.append("(class=? OR class=?)")
            params.extend([cn, cn + "\u73ed"])
    return conds, params


@router.get("/progress/overview", summary="班级进度总览（教师用）")
def get_class_progress_overview(
    request: Request,
    course_id: int = Query(None, description="课程 ID"),
    grade: str = Query(None, description="年级"),
    class_name: str = Query(None, description="班级"),
    page: int = Query(1, ge=1, description="页码(从 1 开始)"),
    page_size: int = Query(50, ge=1, le=200, description="每页学生数"),
):
    """教师查看课程完成进度概览

    G1: 旧实现按"每个学生 x 每门课程"各发一次查询并给每人铺开全部知识点明细,
    714 人单次请求 = 5000+ 条 SQL + 8.9MB 响应 + 31.6 秒同步占满事件循环(期间全站排队)。
    现在条件下推 + 一次聚合 + 服务端分页, 明细改由 /progress/student/{username} 按需获取。
    """
    user = get_current_user(request)
    if user.get("role", 2) not in (0, 1):
        raise HTTPException(status_code=403, detail="权限不足")
    return build_progress_overview(user, course_id, grade, class_name, page, page_size)


def build_progress_overview(
    user: dict[str, Any], course_id: int | None, grade: str | None,
    class_name: str | None, page: int | None = 1, page_size: int = 50,
) -> dict[str, Any]:
    """G1: 进度总览的共用数据装配(端点与 Excel 导出共用, 不依赖 FastAPI 的 Query 默认值)

    page=None 表示不分页(导出需要全量学生)。
    """
    conds, params = _progress_student_conditions(user, grade, class_name)
    where = " AND ".join(conds)

    cnt_rows = execute_query(f"SELECT COUNT(*) AS c FROM users WHERE {where}", tuple(params))
    total_students = cnt_rows[0]["c"] if cnt_rows else 0

    if page is None:
        # 导出场景: 取全量学生(不分页)
        offset = 0
        students = execute_query(
            f"SELECT username, name, grade, class FROM users WHERE {where}"
            f" ORDER BY grade, class, name",
            tuple(params),
        )
    else:
        offset = (page - 1) * page_size
        students = execute_query(
            f"SELECT username, name, grade, class FROM users WHERE {where}"
            f" ORDER BY grade, class, name LIMIT ? OFFSET ?",
            tuple(params) + (page_size, offset),
        )

    if course_id:
        courses_list = execute_query(
            "SELECT id, name FROM courses WHERE id=? AND status='active'", (course_id,)
        )
    else:
        courses_list = execute_query("SELECT id, name FROM courses WHERE status='active'")
    course_ids = [c["id"] for c in courses_list]
    empty_stats = {"total_students": total_students, "avg_rate": 0.0}
    if not course_ids:
        return {"students": [], "total": total_students, "page": page,
                "page_size": page_size, "has_more": False, "stats": empty_stats}

    cph = ",".join("?" * len(course_ids))
    total_rows = execute_query(
        f"""SELECT ch.course_id, COUNT(kp.id) AS cnt
            FROM knowledge_points kp JOIN chapters ch ON ch.id = kp.chapter_id
            WHERE kp.status='active' AND ch.status='active' AND ch.course_id IN ({cph})
            GROUP BY ch.course_id""",
        tuple(course_ids),
    )
    kp_total_map = {r["course_id"]: r["cnt"] for r in total_rows}

    # 当前页学生的完成数(一次查询)
    s_usernames = [s["username"] for s in students]
    done_map: dict[tuple[int, str], int] = {}
    if s_usernames:
        sph = ",".join("?" * len(s_usernames))
        done_rows = execute_query(
            f"""SELECT lp.student_username, ch.course_id,
                       SUM(CASE WHEN lp.status='completed' THEN 1 ELSE 0 END) AS done
                FROM learning_progress lp
                JOIN knowledge_points kp ON kp.id = lp.knowledge_point_id AND kp.status='active'
                JOIN chapters ch ON ch.id = kp.chapter_id AND ch.status='active'
                WHERE ch.course_id IN ({cph}) AND lp.student_username IN ({sph})
                GROUP BY lp.student_username, ch.course_id""",
            tuple(course_ids) + tuple(s_usernames),
        )
        done_map = {(r["course_id"], r["student_username"]): r["done"] for r in done_rows}

    # 平均完成率: 对"全部命中学生"一次聚合(有记录者按实际, 无记录者按 0% 计入)
    avg_rows = execute_query(
        f"""SELECT ch.course_id, lp.student_username,
                   SUM(CASE WHEN lp.status='completed' THEN 1 ELSE 0 END) AS done
            FROM learning_progress lp
            JOIN knowledge_points kp ON kp.id = lp.knowledge_point_id AND kp.status='active'
            JOIN chapters ch ON ch.id = kp.chapter_id AND ch.status='active'
            JOIN users ON users.username = lp.student_username
            WHERE ch.course_id IN ({cph}) AND {where}
            GROUP BY ch.course_id, lp.student_username""",
        tuple(course_ids) + tuple(params),
    )
    # 平均完成率: 每门课程都以"全部命中学生"为分母(没有任何学习记录的学生按 0% 计入)
    rate_sum = 0.0
    rate_n = 0
    for cid in course_ids:
        tot = kp_total_map.get(cid, 0)
        if not tot or total_students <= 0:
            continue
        for r in [x for x in avg_rows if x["course_id"] == cid]:
            rate_sum += (r["done"] or 0) / tot * 100
        rate_n += total_students
    avg_rate = round(rate_sum / rate_n, 1) if rate_n else 0.0

    result = []
    for stu in students:
        row = {"username": stu["username"], "name": stu["name"],
               "grade": stu["grade"], "class": stu["class"], "courses": []}
        for c in courses_list:
            tot = kp_total_map.get(c["id"], 0)
            if not tot:
                continue
            done = done_map.get((c["id"], stu["username"]), 0)
            row["courses"].append({
                "course_id": c["id"], "course_name": c["name"],
                "total_kps": tot, "completed_kps": done,
                "rate": round(done / tot * 100, 1),
            })
        result.append(row)

    return {
        "students": result,
        "total": total_students,
        "page": page,
        "page_size": page_size,
        "has_more": (page is not None) and (offset + len(result) < total_students),
        "stats": {"total_students": total_students, "avg_rate": avg_rate},
    }


@router.get("/progress/student/{student_username}", summary="单个学生知识点掌握明细（按需）")
async def get_student_progress_detail(
    student_username: str,
    request: Request,
    course_id: int = Query(None, description="限定课程, 缺省返回全部"),
):
    """G1: 展开某一行时才取明细, 总览接口不再携带百 MB 级 payload"""
    user = get_current_user(request)
    role = user.get("role", 2)
    me = user.get("username", "")
    if role == 2 and student_username != me:
        raise HTTPException(status_code=403, detail="只能查看自己的学习明细")
    if role == 1 and student_username != me and not is_student_in_teacher_scope(student_username, me):
        raise HTTPException(status_code=403, detail="该学生不在您的任教范围内")

    rows = execute_query(
        """SELECT ch.course_id, co.name AS course_name, kp.id AS kp_id, kp.name AS kp_name,
                  lp.status AS lp_status, lp.score AS lp_score
           FROM knowledge_points kp
           JOIN chapters ch ON ch.id = kp.chapter_id AND ch.status='active'
           JOIN courses co ON co.id = ch.course_id AND co.status='active'
           LEFT JOIN learning_progress lp ON lp.knowledge_point_id = kp.id AND lp.student_username=?
           WHERE kp.status='active' AND (? IS NULL OR ch.course_id=?)
           ORDER BY co.sort_order, ch.sort_order, kp.sort_order, kp.id""",
        (student_username, course_id, course_id),
    )
    stu = execute_query_one("SELECT username, name, grade, class FROM users WHERE username=?", (student_username,))
    by_course: dict[int, dict[str, Any]] = {}
    for r in rows:
        c = by_course.setdefault(r["course_id"], {
            "course_id": r["course_id"], "course_name": r["course_name"],
            "total_kps": 0, "completed_kps": 0, "details": [],
        })
        c["total_kps"] += 1
        status = r["lp_status"] or "not_started"
        if status == "completed":
            c["completed_kps"] += 1
        c["details"].append({
            "kp_id": r["kp_id"], "kp_name": r["kp_name"],
            "status": status, "score": r["lp_score"] or 0,
        })
    courses = []
    for c in by_course.values():
        c["rate"] = round(c["completed_kps"] / c["total_kps"] * 100, 1) if c["total_kps"] else 0.0
        courses.append(c)
    courses.sort(key=lambda x: x["course_id"])
    return {
        "username": student_username,
        "name": (stu or {}).get("name", student_username),
        "grade": (stu or {}).get("grade", ""),
        "class": (stu or {}).get("class", ""),
        "courses": courses,
    }


# ═══════════════════════════════════════════════════════════
# V3.1 新增：AI 备课助手
# ═══════════════════════════════════════════════════════════

@router.get("/ai-lesson-plan")
async def ai_lesson_plan(
    request: Request,
    knowledge_point_id: int = Query(..., description="知识点 ID"),
):
    """AI 备课助手：根据知识点生成完整教案"""
    user = get_current_user(request)
    username = user["username"]
    role = user.get("role", 2)

    if role == 2:
        raise HTTPException(status_code=403, detail="仅教师和管理员可使用备课助手")

    # 获取知识点信息
    kp_rows = execute_query(
        """SELECT kp.id, kp.name, kp.chapter_id, c.name as chapter_name,
                  co.name as course_name, co.grade
           FROM knowledge_points kp
           JOIN chapters c ON c.id = kp.chapter_id
           JOIN courses co ON co.id = c.course_id
           WHERE kp.id = ?""",
        (knowledge_point_id,),
    )
    if not kp_rows:
        raise HTTPException(status_code=404, detail="知识点不存在")
    kp = kp_rows[0]

    from backend.prompts.teaching import LESSON_PLAN_PROMPT
    from backend.api.chat_router import get_api_keys
    from backend.api.ai_service import call_ai_async

    keys = get_api_keys(username)
    api_key = keys[0] if keys and keys[0] else ""
    if not api_key:
        raise HTTPException(status_code=400, detail="未配置 API Key，请在系统配置中设置")

    def _safe(s):
        return str(s).replace('{', '{{').replace('}', '}}')

    ai_role = build_ai_role(subject=kp.get("course_name", ""), grade=kp.get("grade", ""))
    prompt = f"{ai_role}" + LESSON_PLAN_PROMPT.format(
        course_name=_safe(kp["course_name"]),
        chapter_name=_safe(kp["chapter_name"]),
        knowledge_point=_safe(kp["name"]),
        grade=_safe(kp.get("grade", "")),
        subject=_safe(kp.get("course_name", "")),
    )
    prompt = apply_skills(prompt, "curriculum")

    from backend.ai_task_manager import task_manager

    async def _do_plan() -> dict[str, Any]:
        try:
            from backend import ai_json

            result = await call_ai_async(prompt, api_key, max_tokens=budget("lesson_plan"),
                                      kb_query=f"{kp['course_name']} {kp['chapter_name']} {kp['name']}")
            if ai_json.looks_like_refusal(result):
                # 推脱话/半截内容一旦缓存，之后导出 Word 会一直复用这份废稿
                ai_json.dump_failed_raw("lesson-plan", result or "")
                logger.warning("AI 备课返回内容过短或像推脱语，未缓存")
                return {"error": "AI 未生成有效教案内容，请重试或调整知识点描述"}
            _cache_lesson_plan(knowledge_point_id, result)  # G8: 导出时复用, 不再重复烧 AI
            return {
                "knowledge_point": kp["name"],
                "chapter_name": kp["chapter_name"],
                "course_name": kp["course_name"],
                "lesson_plan": result,
            }
        except Exception as e:
            logger.error(f"AI 备课助手生成失败: {e}")
            return {"error": f"教案生成失败: {str(e)}"}

    task_id = await task_manager.create_task(description="AI 备课", coro_factory=_do_plan,
                                          dedupe_key=f"lesson-plan:{knowledge_point_id}",
                                          max_concurrent=4)
    return {"task_id": task_id, "message": "AI 备课已提交，请稍后查询结果"}


# ═══════════════════════════════════════════════════════════
# V3.1 新增：导出教案为 Word 文档
# ═══════════════════════════════════════════════════════════

@router.get("/ai-lesson-plan/{kp_id}/export")
async def export_lesson_plan_docx(
    kp_id: int, request: Request,
    refresh: int = Query(0, description="1=忽略缓存重新生成教案"),
):
    """导出 AI 教案为 Word 文档"""
    import io
    import traceback
    from docx import Document
    from docx.shared import Pt, RGBColor
    from docx.enum.text import WD_ALIGN_PARAGRAPH
    from fastapi.responses import StreamingResponse

    try:
        user = get_current_user(request)
    except Exception as e:
        raise HTTPException(status_code=401, detail=f"认证失败: {str(e)}")

    username = user["username"]
    role = user.get("role", 2)

    if role == 2:
        raise HTTPException(status_code=403, detail="仅教师和管理员可导出教案")

    try:
        kp_rows = execute_query(
            """SELECT kp.id, kp.name, kp.chapter_id, c.name as chapter_name,
                      co.name as course_name, co.grade
               FROM knowledge_points kp
               JOIN chapters c ON c.id = kp.chapter_id
               JOIN courses co ON co.id = c.course_id
               WHERE kp.id = ?""",
            (kp_id,),
        )
        if not kp_rows:
            raise HTTPException(status_code=404, detail="知识点不存在")
        kp = kp_rows[0]
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"查询知识点失败: {e}")
        raise HTTPException(status_code=500, detail=f"查询知识点失败: {str(e)}")

    from backend.prompts.teaching import LESSON_PLAN_PROMPT
    from backend.api.chat_router import get_api_keys
    from backend.api.ai_service import call_ai_async

    # G8: 优先复用备课助手已生成的教案(可用 ?refresh=1 强制重生成)
    lesson_plan_text = "" if refresh else _load_cached_lesson_plan(kp_id)
    if not lesson_plan_text:
        keys = get_api_keys(username)
        api_key = keys[0] if keys and keys[0] else ""
        if not api_key:
            raise HTTPException(status_code=400, detail="未配置 API Key")

        def _safe(s):
            return str(s).replace('{', '{{').replace('}', '}}')

        ai_role = build_ai_role(subject=kp.get("course_name", ""), grade=kp.get("grade", ""))
        prompt = f"{ai_role}" + LESSON_PLAN_PROMPT.format(
            course_name=_safe(kp["course_name"]),
            chapter_name=_safe(kp["chapter_name"]),
            knowledge_point=_safe(kp["name"]),
            grade=_safe(kp.get("grade", "")),
            subject=_safe(kp.get("course_name", "")),
        )
        try:
            from backend import ai_json

            lesson_plan_text = await call_ai_async(prompt, api_key, max_tokens=budget("lesson_plan"),
                                             kb_query=f"{kp['course_name']} {kp['chapter_name']} {kp['name']}")
            if ai_json.looks_like_refusal(lesson_plan_text):
                ai_json.dump_failed_raw("lesson-plan-export", lesson_plan_text or "")
                raise HTTPException(status_code=502, detail="AI 未生成有效教案内容，请稍后重试")
            _cache_lesson_plan(kp_id, lesson_plan_text)
        except HTTPException:
            raise
        except Exception as e:
            logger.error(f"AI 备课助手生成失败: {e}")
            raise HTTPException(status_code=500, detail=f"教案生成失败: {str(e)}")

    doc = Document()
    from backend.docx_fonts import apply_docx_fonts
    apply_docx_fonts(doc)
    style = doc.styles['Normal']  # type: ignore[union-attr]
    style.font.size = Pt(11)  # type: ignore[union-attr]
    style.paragraph_format.line_spacing = 1.5  # type: ignore[union-attr]

    title = doc.add_heading(kp["name"], level=1)
    title.alignment = WD_ALIGN_PARAGRAPH.CENTER

    info = doc.add_paragraph()
    info.alignment = WD_ALIGN_PARAGRAPH.CENTER
    run = info.add_run(f"课程：{kp['course_name']}  章节：{kp['chapter_name']}  年级：{kp.get('grade', '')}")
    run.font.size = Pt(10)
    run.font.color.rgb = RGBColor(0x66, 0x66, 0x66)

    doc.add_paragraph()

    for line in lesson_plan_text.split('\n'):
        line = line.strip()
        if not line:
            doc.add_paragraph()
            continue
        if line.startswith('### '):
            doc.add_heading(line[4:], level=3)
        elif line.startswith('## '):
            doc.add_heading(line[3:], level=2)
        elif line.startswith('# '):
            doc.add_heading(line[2:], level=1)
        elif line.startswith('- **') and '：' in line:
            content = line.lstrip('- ')
            p = doc.add_paragraph()
            bold_end = content.find('**', 2)
            if bold_end > 0:
                run = p.add_run(content[2:bold_end])
                run.bold = True
                p.add_run(content[bold_end + 2:])
            else:
                p.add_run(content)
        elif line.startswith('- '):
            doc.add_paragraph(line[2:], style='List Bullet')
        elif any(line.startswith(f'{i}. ') for i in range(1, 10)):
            doc.add_paragraph(line, style='List Number')
        else:
            if '**' in line:
                p = doc.add_paragraph()
                parts = line.split('**')
                for i, part in enumerate(parts):
                    if part:
                        run = p.add_run(part)
                        if i % 2 == 1:
                            run.bold = True
            else:
                doc.add_paragraph(line)

    buf = io.BytesIO()
    doc.save(buf)
    buf.seek(0)

    import urllib.parse
    safe_filename = urllib.parse.quote(f"{kp['name']}.docx")
    return StreamingResponse(
        buf,
        media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{safe_filename}"},
    )


# ═══════════════════════════════════════════════════════════
# AI 课件生成
# ═══════════════════════════════════════════════════════════

@router.post("/ai-courseware/{kp_id}")
async def ai_generate_courseware(kp_id: int, request: Request):
    """[教师] AI 根据知识点生成 HTML 课件"""
    user = get_current_user(request)
    username = user["username"]
    role = user.get("role", 2)
    if role not in (0, 1):
        raise HTTPException(status_code=403, detail="仅教师和管理员可使用")

    keys = get_api_keys(username)
    api_key = keys[0] if keys and keys[0] else ""
    if not api_key:
        raise HTTPException(status_code=400, detail="未配置 API Key")

    # 获取知识点信息
    kp_rows = execute_query(
        """SELECT kp.id, kp.name, kp.description, kp.learning_objectives,
                  c.name as chapter_name, co.name as course_name
           FROM knowledge_points kp
           JOIN chapters c ON c.id = kp.chapter_id
           JOIN courses co ON co.id = c.course_id
           WHERE kp.id = ?""",
        (kp_id,),
    )
    if not kp_rows:
        raise HTTPException(status_code=404, detail="知识点不存在")
    kp = kp_rows[0]

    from backend.prompts.teaching import COURSEWARE_GENERATE_PROMPT
    from backend.api.ai_service import call_ai_async
    from backend.utils import get_account_html_dir

    subject = kp["course_name"] or ""

    def _safe(s):
        return str(s or "").replace('{', '{{').replace('}', '}}')

    prompt = COURSEWARE_GENERATE_PROMPT.format(
        subject=_safe(subject),
        course_name=_safe(kp["course_name"]),
        chapter_name=_safe(kp["chapter_name"]),
        kp_name=_safe(kp["name"]),
        kp_description=_safe(kp.get("description", "")),
        learning_objectives=_safe(kp.get("learning_objectives", "")),
    )

    from backend.ai_task_manager import task_manager

    async def _generate() -> dict[str, Any]:
        try:
            logger.info(f"AI 课件开始生成: kp_id={kp_id}, kp_name={kp['name']}")
            from backend import ai_json

            result = await call_ai_async(prompt, api_key, max_tokens=budget("courseware_html"))
            logger.info(f"AI 响应已收到，长度={len(result)}")

            # 剥掉客套话与 ```fence（模型经常在 HTML 前面先说一句话，
            # 原来的 startswith("```html") 判断会漏掉这种情况，把说明文字写进课件）
            html_content = ai_json.extract_html(result)

            # 落盘前体检：残缺页面一旦存下来，学生点开就是半截/空白，比报错更难查
            ok, why = ai_json.html_is_complete(html_content)
            if not ok:
                raw_path = ai_json.dump_failed_raw("courseware", result or "")
                logger.error(f"AI 课件内容不合格: {why} (原文留档: {raw_path or '失败'})")
                return {"error": f"AI 生成的课件不可用：{why}，请重试"}

            # 保存到用户的 html 目录
            html_dir = get_account_html_dir(username)
            os.makedirs(html_dir, exist_ok=True)
            safe_name = _safe_artifact_name(kp["name"])
            filename = f"{kp_id}_{safe_name}_课件.html"
            filepath = os.path.join(html_dir, filename)
            with open(filepath, "w", encoding="utf-8") as f:
                f.write(html_content)
            # 落盘即定类：生成时就知道是课件，写进标注表，之后改名也不会掉标
            resource_kind.mark_file(filepath, "courseware", "rule", username)

            # 生成访问 URL
            from backend.config import STORAGE_DIR
            rel_path = os.path.relpath(filepath, str(STORAGE_DIR)).replace("\\", "/")
            file_url = f"/api/files/{rel_path}"

            registered = False
            try:
                _register_personal_resources(username, "html")
                registered = True
            except Exception as reg_err:
                logger.warning(f"AI 课件自动登记失败（不影响文件已生成）: {reg_err}")

            logger.info(f"AI 课件已保存: {filepath}, 已登记={registered}")
            return {
                "kp_name": kp["name"],
                "file_url": file_url,
                "filename": filename,
                "registered": registered,
            }
        except Exception as e:
            logger.error(f"AI 课件生成失败: {e}", exc_info=True)
            return {"error": f"课件生成失败: {str(e)}"}

    task_id = await task_manager.create_task(description="AI 课件生成", coro_factory=_generate,
                                             dedupe_key=f"curriculum:courseware:{kp_id}", reuse_completed=False)
    return {"task_id": task_id, "message": "AI 课件生成已开始，请稍候..."}


@router.get("/ai-courseware/{kp_id}/preview")
async def preview_courseware(kp_id: int, request: Request):
    """预览已生成的 AI 课件 HTML 内容"""
    user = get_current_user(request)
    username = user["username"]

    # G6: 课件是按知识点生成的公共产物, 本人没有时回退到他人已生成的版本(只读),
    # 避免同一知识点被不同教师反复烧 AI 生成
    if not _can_manage(user):
        raise HTTPException(status_code=403, detail="仅教师和管理员可预览课件")
    from backend.utils import get_account_html_dir
    files = []
    own = os.path.join(get_account_html_dir(username), f"{kp_id}_*_课件.html")
    import glob as _glob
    files = _glob.glob(own)
    if not files:
        shared = _find_shared_artifact(kp_id, "_课件.html")
        files = [shared] if shared else []
    if not files:
        raise HTTPException(status_code=404, detail="尚未生成课件，请先使用 AI 生成")
    # 取最新的文件
    latest = max(files, key=os.path.getmtime)
    with open(latest, "r", encoding="utf-8") as f:
        content = f.read()

    from fastapi.responses import HTMLResponse
    return HTMLResponse(content=content)


# ═══════════════════════════════════════════════════════════
# AI 播客（知识点）：双主播对话式音频页面
#   口径与「AI 课件」一致：教师/管理员生成、异步任务、落本账号 html 目录、
#   登记为私有资源（可绑定到知识点）、G6 他人已生成可只读复用。
#   唯一额外硬约束：语音合成总闸关闭时整功能禁用（与点名播报同口径）。
# ═══════════════════════════════════════════════════════════


def _podcast_kp(kp_id: int) -> dict[str, Any]:
    """取播客要用的知识点信息（题目/年级一并带出，供提示词与面包屑用）"""
    rows = execute_query(
        """SELECT kp.id, kp.name, kp.description, kp.learning_objectives,
                  c.name AS chapter_name, co.name AS course_name, co.grade AS course_grade
           FROM knowledge_points kp
           JOIN chapters c ON c.id = kp.chapter_id
           JOIN courses co ON co.id = c.course_id
           WHERE kp.id = ?""",
        (kp_id,),
    )
    if not rows:
        raise HTTPException(status_code=404, detail="知识点不存在")
    return rows[0]


def _fmt_safe(value: Any) -> str:
    """要塞进 .format() 模板的取值：字面花括号成对写两次"""
    return str(value or "").replace("{", "{{").replace("}", "}}")


def _podcast_disabled_detail() -> str:
    return "语音合成未启用，AI 播客不可用。请到「系统配置 → AI 与模型 → 语音合成」打开总开关"


@router.get("/ai-podcast/meta", summary="AI 播客元信息（总闸状态 / 双主播音色 / 时长档位）")
async def ai_podcast_meta(request: Request):
    get_current_user(request)
    from backend import podcast_service as podcast

    options = podcast.duration_options()
    payload: dict[str, Any] = {
        "tts_enabled": podcast.tts_enabled(),
        "duration_options": options,
        "default_minutes": options[0],
        "max_seconds": podcast.max_seconds(),
        "themes": podcast.THEMES,
        "default_theme": podcast.DEFAULT_THEME,
        "voices": {},
    }
    if payload["tts_enabled"]:
        voices = podcast.podcast_voices()
        payload["voices"] = {
            "A": {k: voices["A"].get(k) for k in ("voice", "name", "style", "gender", "label")},
            "B": {k: voices["B"].get(k) for k in ("voice", "name", "style", "gender", "label")},
        }
        payload["model"] = voices.get("model")
    return payload


@router.get("/ai-podcast/topics/{kp_id}", summary="按知识点生成候选话题（AI）")
async def ai_podcast_topics(kp_id: int, request: Request):
    user = get_current_user(request)
    if not _can_manage(user):
        raise HTTPException(status_code=403, detail="仅教师和管理员可使用")
    from backend import podcast_service as podcast
    if not podcast.tts_enabled():
        raise HTTPException(status_code=409, detail=_podcast_disabled_detail())

    keys = get_api_keys(user["username"])
    api_key = keys[0] if keys and keys[0] else ""
    if not api_key:
        raise HTTPException(status_code=400, detail="未配置 API Key")

    kp = _podcast_kp(kp_id)
    from backend.prompts.teaching import PODCAST_TOPICS_PROMPT
    from backend.api.ai_service import call_ai_async
    from backend.utils import extract_json_from_text

    prompt = PODCAST_TOPICS_PROMPT.format(
        course_name=_fmt_safe(kp.get("course_name")),
        chapter_name=_fmt_safe(kp.get("chapter_name")),
        kp_name=_fmt_safe(kp.get("name")),
        kp_description=_fmt_safe(kp.get("description")),
        learning_objectives=_fmt_safe(kp.get("learning_objectives")),
    )
    try:
        text = await call_ai_async(prompt, api_key, json_mode=True,
                                 max_tokens=budget("podcast_topics"),
                                   kb_query=f"{kp.get('course_name') or ''} {kp.get('name') or ''}")
    except Exception as e:
        logger.warning(f"[podcast] 候选话题生成失败 kp={kp_id}: {e}")
        raise HTTPException(status_code=502, detail=f"话题生成失败：{str(e)[:120]}")

    data = extract_json_from_text(text or "")
    if isinstance(data, dict):
        data = data.get("topics") or []
    topics: list[str] = []
    for item in data or []:
        line = str(item or "").strip().strip('"').strip("「」")
        if line and line not in topics:
            topics.append(line[:24])
    if not topics:
        raise HTTPException(status_code=502, detail="AI 未能给出可用话题，请重试或手动输入")
    return {"topics": topics[:6], "kp_name": kp.get("name") or ""}


# ⚠️ 这两条必须定义在 `POST /ai-podcast/{kp_id}` **之前**：
#    否则 /ai-podcast/audio-cleanup 会先被 {kp_id} 那条吃掉（kp_id 解析失败 → 422）。
@router.get("/ai-podcast/audio-orphans", summary="预览：没被任何播客页面引用的音频（可回收）")
async def podcast_audio_orphans(request: Request, min_age_hours: float = 1.0):
    """回收前的预览。注意：tts 目录与点名播报共用（都按内容寻址），
    所以列出的文件里也可能有点名播报的缓存 —— 删掉的代价只是**下次重新合成一次**，
    不影响任何功能。默认只列"生成满 1 小时"的文件，避开正在进行的生成。"""
    user = get_current_user(request)
    if not _can_manage(user):
        raise HTTPException(status_code=403, detail="仅教师和管理员可查看")
    from backend import podcast_service as podcast
    age = max(0, int(float(min_age_hours or 0) * 3600))
    return podcast.scan_audio_orphans(min_age_seconds=age)


@router.post("/ai-podcast/audio-cleanup", summary="回收没被引用的音频缓存（管理员，默认只预览）")
async def podcast_audio_cleanup(request: Request):
    user = get_current_user(request)
    if not is_admin(user["username"]):
        raise HTTPException(status_code=403, detail="仅管理员可执行音频回收")
    try:
        body = await request.json()
    except Exception:
        body = {}
    dry_run = bool(body.get("dry_run", True))
    age = max(0, int(float(body.get("min_age_hours", 1) or 0) * 3600))
    from backend import podcast_service as podcast
    result = podcast.cleanup_audio_orphans(min_age_seconds=age, dry_run=dry_run)
    if not dry_run:
        logger.info(f"[podcast] {user['username']} 回收孤儿音频："
                    f"{result.get('deleted')} 个 / {result.get('bytes', 0) // 1024} KB")
    return result


@router.post("/ai-podcast/{kp_id}", summary="AI 生成知识点播客（异步任务）")
async def ai_generate_podcast(kp_id: int, request: Request):
    user = get_current_user(request)
    username = user["username"]
    if not _can_manage(user):
        raise HTTPException(status_code=403, detail="仅教师和管理员可使用")

    body = await request.json()
    topic = str(body.get("topic") or "").strip()
    minutes = body.get("minutes")
    theme = str(body.get("theme") or "").strip()
    if len(topic) > 60:
        raise HTTPException(status_code=400, detail="话题过长（60 字以内）")

    from backend import podcast_service as podcast
    if not podcast.tts_enabled():
        raise HTTPException(status_code=409, detail=_podcast_disabled_detail())

    keys = get_api_keys(username)
    api_key = keys[0] if keys and keys[0] else ""
    if not api_key:
        raise HTTPException(status_code=400, detail="未配置 API Key")

    kp = _podcast_kp(kp_id)
    topic = topic or str(kp.get("name") or "")
    minutes = podcast.normalize_minutes(minutes)
    grade_hint = str(kp.get("course_grade") or "")
    crumb = " › ".join(x for x in (str(kp.get("course_name") or ""),
                                   str(kp.get("chapter_name") or ""),
                                   str(kp.get("name") or "")) if x)
    foot = f"SmartKBS · AI 播客 · 双主播对话 · 生成于 {datetime.now().strftime('%Y-%m-%d %H:%M')}"

    from backend.ai_task_manager import task_manager
    from backend.utils import get_account_html_dir

    async def _generate() -> dict[str, Any]:
        try:
            logger.info(f"[podcast] 开始生成 kp_id={kp_id} kp={kp.get('name')} "
                        f"topic={topic!r} {minutes}min user={username}")
            result = await podcast.generate_podcast(
                kp=kp, topic=topic, minutes=minutes, grade_hint=grade_hint,
                api_key=api_key, crumb=crumb, foot=foot, theme=theme,
            )

            html_dir = get_account_html_dir(username)
            os.makedirs(html_dir, exist_ok=True)
            filename = f"{kp_id}_{_safe_artifact_name(kp.get('name'))}_播客.html"
            filepath = os.path.join(html_dir, filename)
            with open(filepath, "w", encoding="utf-8") as f:
                f.write(result["html"])
            resource_kind.mark_file(filepath, "podcast", "rule", username)  # 落盘即定类

            from backend.config import STORAGE_DIR
            rel_path = os.path.relpath(filepath, str(STORAGE_DIR)).replace("\\", "/")
            file_url = f"/api/files/{rel_path}"

            registered = False
            try:
                _register_personal_resources(username, "html")
                registered = True
            except Exception as reg_err:
                logger.warning(f"[podcast] 播客页面自动登记失败（文件已生成）: {reg_err}")

            logger.info(f"[podcast] 完成 kp_id={kp_id} 段数={len(result['segments'])} "
                        f"时长≈{result['seconds']}s 截断={result['truncated']} → {filepath}")
            return {
                "kp_name": kp.get("name") or "",
                "file_url": file_url,
                "filename": filename,
                "registered": registered,
                "seconds": result["seconds"],
                "segments": len(result["segments"]),
                "truncated": result["truncated"],
                "theme": result.get("theme") or podcast.DEFAULT_THEME,
                "voices": {k: result["voices"][k]["label"] for k in ("A", "B")},
            }
        except podcast.PodcastDisabled as e:
            logger.warning(f"[podcast] 总闸关闭，任务中止 kp_id={kp_id}: {e}")
            return {"error": str(e)}
        except podcast.PodcastError as e:
            logger.warning(f"[podcast] 生成失败 kp_id={kp_id}: {e}")
            return {"error": str(e)}
        except Exception as e:
            logger.error(f"[podcast] 生成异常 kp_id={kp_id}: {e}", exc_info=True)
            return {"error": f"播客生成失败: {str(e)[:160]}"}

    task_id = await task_manager.create_task(description="AI 播客生成", coro_factory=_generate,
                                             dedupe_key=f"curriculum:podcast:{kp_id}", reuse_completed=False)
    return {"task_id": task_id, "message": "AI 播客生成已开始，请稍候..."}


@router.get("/ai-podcast/{kp_id}/preview", summary="预览已生成的播客页面")
async def preview_podcast(kp_id: int, request: Request):
    user = get_current_user(request)
    if not _can_manage(user):
        raise HTTPException(status_code=403, detail="仅教师和管理员可预览播客")
    # G6 同课件：本人没有就复用他人已生成的版本（只读），避免同一知识点被反复烧 AI + TTS
    from backend.utils import get_account_html_dir
    import glob as _glob

    files = _glob.glob(os.path.join(get_account_html_dir(user["username"]),
                                    f"{kp_id}_*_播客.html"))
    if not files:
        shared = _find_shared_artifact(kp_id, "_播客.html")
        files = [shared] if shared else []
    if not files:
        raise HTTPException(status_code=404, detail="尚未生成播客，请先使用 AI 生成")
    latest = max(files, key=os.path.getmtime)
    with open(latest, "r", encoding="utf-8") as f:
        content = f.read()

    from fastapi.responses import HTMLResponse
    return HTMLResponse(content=content)


# ═══════════════════════════════════════════════════════════
# AI 练习生成
# ═══════════════════════════════════════════════════════════

def _parse_ai_questions(text: str, scene: str = "practice") -> list[dict[str, Any]] | None:
    """从 AI 返回文本中解析 JSON 题目数组。

    统一走 backend.ai_json：能治客套话、```fence、对象包裹、尾逗号、
    LaTeX/SVG 里的裸反斜杠、被 max_tokens 截断缺尾括号等常见漂移；
    实在解析不出来时把原文留档到 LogFiles/ai_raw/，不再只留一个长度。
    """
    from backend import ai_json

    got, _meta = _parse_ai_questions2(text, scene=scene)
    return got


def _parse_ai_questions2(text: str, scene: str = "practice",
                         salvage: bool = True) -> tuple[list[dict[str, Any]] | None, dict]:
    """解析题目数组并附带 meta（salvaged=是否靠截断兜底救回来的）。

    salvage=False（严格模式）时不做补齐右括号，被 max_tokens 砍断的输出直接判失败，
    避免半截题干/缺选项/答案错位的题目入库。
    """
    from backend import ai_json

    got, meta = ai_json.extract_json_array2(text, salvage=salvage)
    if got:
        # 这条链路不经过 question_parse.parse_question_array，还原必须自己过一遍，
        # 否则闯关/练习补全出来的题照样带着被 JSON 吃掉的 \frac（2026-11-28 审查发现）
        from backend.question_parse import repair_questions
        return repair_questions(got), meta
    ai_json.dump_failed_raw(scene, text or "")
    return None, meta


def _ai_strict_parse() -> bool:
    """严格模式开关（默认开）：不接受截断救回的残缺结果，并逐题做字段体检。"""
    try:
        from backend.api.config_router import get_config_value
        return bool(int(get_config_value("AI_STRICT_PARSE", 1) or 0))
    except Exception:
        return True


def _practice_overrides(body: dict) -> tuple[str, str, str]:
    """读练习弹窗里教师手改的出题知识点 / 学科 / 年级。

    这三个输入框此前只填了前端 state，请求里根本没带，教师把「知识复习」改成
    「结构及其设计」也照样按课程里的旧名出题——改动的输入被静默丢弃。
    """
    topic = str(body.get("topic", "") or "").strip()[:80]
    subject = str(body.get("subject", "") or "").strip()[:40]
    grade = str(body.get("grade", "") or "").strip()[:40]
    return topic, subject, grade


async def _persist_curriculum_ai_questions(questions: list[dict[str, Any]], *, subject: str,
                                           kp_name: str, kp_id: int, username: str,
                                           now: str) -> tuple[list[int], list[int]]:
    """课程练习 / 同步练习两条 AI 补题路径共用的入库（收敛到 question_factory）。

    返回 (new_ids, dup_ids)：
      new_ids  本次真正新入库的题 id（只有这些题去烧生图配额）
      dup_ids  命中题库已有题的 id（不再重复入库，也不再重复生图）

    两条路径历史上行为不一致，这里一并对齐：
      · 判重从「全库精确文本」换成统一口径（学科族 + 题型 + 规范化题干）。实测现口径
        一条重复都没拦住（0 组），新口径拦住 2 组 4 条 —— 是严格超集，不会漏掉原来能拦的。
      · 同步练习那条**从来不连教材知识点边**，于是它生成的题下次仍走不到 T0、还要再烧
        一次 AI。现在两条都带 kp_id 连 ID 边（比按名字猜准，也不受"名字是否全库唯一"限制）。
      · 入库前做字段体检：答案越界、缺答案、题干过短的模型输出不再进题库。
    """
    from backend import question_factory

    outcome = question_factory.persist_questions(
        questions,
        subject=subject,
        source="ai",
        username=username,
        question_type="single",
        knowledge_points=kp_name,
        kp_id=kp_id,
        write_creator_name=False,
    )
    stats = outcome["stats"]
    logger.info(f"[AI练习入库] kp_id={kp_id} 新入库={stats['saved']} 重复回填={stats['duplicated']} "
                f"不合格={stats['rejected']}")
    for r in outcome["rejected"][:5]:
        logger.info(f"[AI练习入库] 拒收 {r['type']}: {r['reason']} | {r['question_text']}")

    new_ids: list[int] = []
    for e in sorted(outcome["saved"], key=lambda x: x.get("source_index", 0)):
        idx = e.get("source_index")
        if isinstance(idx, int) and idx < len(questions):
            questions[idx]["id"] = e["id"]
            questions[idx]["index"] = e["id"]
        new_ids.append(int(e["id"]))

    dup_ids: list[int] = []
    for e in sorted(outcome["duplicated"], key=lambda x: x.get("source_index", 0)):
        idx = e.get("source_index")
        if isinstance(idx, int) and idx < len(questions):
            questions[idx]["id"] = e["id"]
            questions[idx]["index"] = e["id"]
        dup_ids.append(int(e["id"]))

    # 只给新入库的题生图：重复题沿用题库已有的配图，不再烧一次生图配额
    if new_ids and get_config_value("IMAGE_GEN_ENABLED", True):
        from backend.api.image_gen_service import generate_placeholders_batch
        # q_update 在本模块是各函数内部的局部导入别名，模块级 helper 取不到 ——
        # 直接引用会在"生图后回写"这一步抛 NameError（只在开了自动生图时才走到，
        # 所以必须有测试真的跑进这个分支才拦得住）
        from backend.question_db import execute_update as q_update
        for e in outcome["saved"]:
            placeholders = e.get("media_raw") or []
            if not placeholders:
                continue
            try:
                media_dir = ensure_media_dir(SOURCE_BANK, e["id"])
                media_files = await generate_placeholders_batch(
                    placeholders=placeholders, subject=subject,
                    media_dir=media_dir, qid=e["id"], now=now,
                ) or []
                q_update(
                    "UPDATE question_bank SET media_placeholders=?, media_files=? WHERE id=?",
                    (json.dumps(placeholders, ensure_ascii=False),
                     json.dumps(media_files, ensure_ascii=False), e["id"]),
                )
            except Exception as img_err:
                # 配图失败只降级为无图题，不能让整次出题作废
                logger.warning(f"自动生图失败 qid={e['id']}: {img_err}")
    return new_ids, dup_ids


@router.post("/ai-practice/{kp_id}")
async def ai_generate_practice(kp_id: int, request: Request):
    """[教师] AI 根据知识点生成10道单选题 + 创建练习任务 + 生成HTML答题页面"""
    user = get_current_user(request)
    username = user["username"]
    role = user.get("role", 2)
    if role not in (0, 1):
        raise HTTPException(status_code=403, detail="仅教师和管理员可使用")

    keys = get_api_keys(username)
    api_key = keys[0] if keys and keys[0] else ""
    if not api_key:
        raise HTTPException(status_code=400, detail="未配置 API Key")

    # 读取请求体：theme 是答题页视觉主题；topic/subject/grade 是教师手改的出题参数
    body = await request.json() if request.headers.get("content-type") else {}
    theme = (body.get("theme", "") or "").strip()
    topic, subject_ov, grade_ov = _practice_overrides(body)

    # 获取知识点信息
    kp_rows = execute_query(
        """SELECT kp.id, kp.name, kp.description, kp.learning_objectives, kp.difficulty,
                  c.name as chapter_name, co.name as course_name, co.subject
           FROM knowledge_points kp
           JOIN chapters c ON c.id = kp.chapter_id
           JOIN courses co ON co.id = c.course_id
           WHERE kp.id = ?""",
        (kp_id,),
    )
    if not kp_rows:
        raise HTTPException(status_code=404, detail="知识点不存在")
    kp = kp_rows[0]

    from backend.prompts.teaching import PRACTICE_SINGLE_CHOICE_PROMPT
    from backend.prompts.question_schema import (SINGLE_CHOICE_RULES, schema_block,
                                                  render_question_prompt)
    from backend.api.ai_service import call_ai_async, estimate_question_tokens
    from backend.utils import get_account_html_dir
    from backend.config import STORAGE_DIR

    subject = subject_ov or kp.get("subject") or kp["course_name"] or ""
    # 教师手填的知识点优先：课程里那条笼统的名字（如「知识复习」）往往不是他要的主题
    kp_name = (topic or kp["name"]).strip()
    difficulty_map = {"easy": "简单", "medium": "中等", "hard": "困难"}
    difficulty_desc = difficulty_map.get(kp.get("difficulty", "medium"), "中等")

    def _safe(s):
        return str(s or "").replace('{', '{{').replace('}', '}}')

    hints = []
    if topic:
        hints.append(f"教师指定的出题主题：{topic}（以它为准，课程里的知识点名只作范围参考）")
    if grade_ov:
        hints.append(f"适用年级：{grade_ov}")
    kp_desc = "\n".join(hints + [kp.get("description", "") or ""]).strip()

    prompt = render_question_prompt(
        PRACTICE_SINGLE_CHOICE_PROMPT,
        schema=schema_block("single", answer_rules=SINGLE_CHOICE_RULES),
        subject=_safe(subject),
        course_name=_safe(kp["course_name"]),
        chapter_name=_safe(kp["chapter_name"]),
        knowledge_point=_safe(kp_name),
        kp_description=_safe(kp_desc),
        difficulty_desc=_safe(difficulty_desc),
    )

    from backend.ai_task_manager import task_manager

    async def _generate() -> dict[str, Any]:
        try:
            logger.info(f"AI 练习开始生成: kp_id={kp_id}, kp_name={kp['name']}")

            now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

            # ══════════════════════════════════════════════════════════
            # 第1步：多渠道搜索题库，优先复用已有题目
            # ══════════════════════════════════════════════════════════
            from backend.question_db import execute_query as q_exec
            # 统一分层召回（替代旧"策略A 全名 LIKE + 策略B 题干 LIKE"：那种写法按
            # created_at DESC 取"最新 20 条"而不是最相关的题，且完全没有学科过滤）
            from backend.question_select import log_audit as _log_audit, select_questions as _sel
            bank_questions, _bank_audit = _sel(
                kp_name=kp_name, kp_id=kp_id, subject=subject,
                types=("single",), count=10, seed="ai_practice:%s" % kp_id,
            )
            _log_audit("ai_practice(kp=%s%s)" % (kp_id, (" topic=%s" % topic) if topic else ""), _bank_audit)

            # 解析 JSON 字段
            for q in bank_questions:
                for field in ["options", "media_placeholders", "media_files"]:
                    val = q.get(field)
                    if val and isinstance(val, str):
                        try:
                            q[field] = json.loads(val)
                        except (json.JSONDecodeError, TypeError):
                            q[field] = {} if field == "options" else []
                if q.get("options") is None:
                    q["options"] = {}
                # 统一字段名
                if "question_text" in q and "question" not in q:
                    q["question"] = q["question_text"]
                if "correct_answer" in q and "answer" not in q:
                    q["answer"] = q["correct_answer"]
                if "svg_content" in q and "svg_code" not in q:
                    q["svg_code"] = q.get("svg_content") or ""

            # 限制最多取10道
            bank_questions = bank_questions[:10]
            bank_count = len(bank_questions)

            # ── 已入库的 bank 题目 ID ──
            all_question_ids: list[int] = [q["id"] for q in bank_questions if q.get("id")]
            # 原先这里还有个 used_texts 精确文本集合给逐题循环用；入库判重已收敛到
            # question_factory（学科族 + 题型 + 规范化题干，严格强于精确文本），故删除

            # ══════════════════════════════════════════════════════════
            # 第2步：AI 补全差额（最多10题）
            # ══════════════════════════════════════════════════════════
            ai_question_ids: list[int] = []
            max_rounds = 3

            if bank_count < 10:
                gap = 10 - bank_count

                for round_idx in range(max_rounds):
                    current_count = len(all_question_ids) + len(ai_question_ids)
                    remaining = 10 - current_count
                    if remaining <= 0:
                        break

                    # 逐轮降级：第 2 轮起题量收敛 + 追加强约束，第 3 轮再去掉配图要求，
                    # 避免一次输出格式漂移就整单失败
                    ask = remaining if round_idx == 0 else max(3, min(remaining, (remaining + 1) // 2))
                    if current_count == bank_count:
                        round_prompt = prompt.replace(
                            "生成10道单项选择题",
                            f"生成{ask}道单项选择题",
                        )
                    else:
                        round_prompt = prompt.replace(
                            "生成10道单项选择题",
                            f"再生成{ask}道单项选择题（不要与已出的题重复）",
                        )
                    if round_idx >= 1:
                        round_prompt += _STRICT_JSON_TAIL
                    if round_idx >= 2:
                        round_prompt += " 本批次 svg_code 与 media_placeholders 一律输出 null，不要输出任何图形代码。"

                    logger.info(f"AI 生成第{round_idx+1}轮: 已有题库{bank_count}道+AI{len(ai_question_ids)}道, 还需{remaining}道, 本轮请求{ask}道")
                    result_text = await call_ai_async(
                        round_prompt, api_key,
                        max_tokens=estimate_question_tokens(ask),
                        json_mode=_ai_json_object_mode(),
                    )
                    logger.info(f"AI 第{round_idx+1}轮响应长度={len(result_text)}")

                    from backend import ai_json

                    strict = _ai_strict_parse()
                    questions, pmeta = _parse_ai_questions2(
                        result_text,
                        scene=f"practice-kp{kp_id}-r{round_idx+1}",
                        salvage=not strict,
                    )
                    if not questions:
                        # 不在这里 return：继续下一轮降级重试，全部落空由循环后统一报错
                        logger.warning(f"AI 第{round_idx+1}轮返回格式异常，降级重试")
                        await asyncio.sleep(1)
                        continue

                    # 逐题：先剥离误写进题干的选项，再做字段体检，不合格的不入库
                    good: list[dict[str, Any]] = []
                    dropped: list[str] = []
                    for q in questions:
                        q["type"] = "single"
                        q, changed, why = ai_json.strip_options_from_stem(q)
                        if changed:
                            logger.info(f"AI 第{round_idx+1}轮 {why}")
                        ok_q, reason = ai_json.question_is_complete(q)
                        if ok_q:
                            good.append(q)
                        else:
                            dropped.append(reason)
                    for d in dropped[:5]:
                        logger.warning(f"AI 第{round_idx+1}轮丢弃不合格题: {d}")

                    # 严格模式：本轮合格数太少就判失败，交给下一轮降级重试，
                    # 而不是把「请求 10 题只出 1 题」当部分成功入库、再白烧一轮
                    min_ok = max(3, int(ask * 0.6)) if strict else 1
                    if len(good) < min_ok:
                        logger.warning(
                            f"AI 第{round_idx+1}轮结果不足：请求{ask}/解析{len(questions)}/合格{len(good)}"
                            f"（salvaged={pmeta.get('salvaged')}），本轮判失败降级重试"
                        )
                        await asyncio.sleep(1)
                        continue

                    questions = good[:remaining]

                    # 入库统一走 question_factory（校验 → 查重 → 事务 → 连 kp_id 边 → 生图）
                    new_ids, dup_ids = await _persist_curriculum_ai_questions(
                        questions, subject=subject, kp_name=kp_name, kp_id=kp_id,
                        username=username, now=now)
                    round_new_ids: list[int] = []
                    for qid in new_ids + dup_ids:
                        # 与历史行为一致：命中题库已有题也算"本轮拿到题"。若只算新入库的，
                        # 下面那句"本轮无新题目就停止"会在题库已有同题时提前中断，
                        # 结果 10 道凑不满 —— 行为看起来更严，实际是功能退化
                        if qid not in round_new_ids:
                            round_new_ids.append(qid)
                        if qid not in ai_question_ids:
                            ai_question_ids.append(qid)

                    # 如果这轮没有新增有效题目，提前结束
                    if not round_new_ids and len(ai_question_ids) > 0:
                        logger.warning(f"AI 第{round_idx+1}轮无新题目，停止生成")
                        break

                    if round_idx < max_rounds - 1 and len(all_question_ids) + len(ai_question_ids) < 10:
                        await asyncio.sleep(1)

            # ── 合并 bank + AI 题目 ID ──
            all_question_ids = all_question_ids + ai_question_ids

            if not all_question_ids:
                logger.error("AI 练习生成失败：未能生成任何题目")
                return {"error": "AI 返回格式异常，未能解析出题目"}
            if len(all_question_ids) < 10:
                logger.error(f"AI 练习仅生成 {len(all_question_ids)} 道题（题库 {bank_count} 道 + AI {len(ai_question_ids)} 道），不足10道")
                return {"error": f"AI 练习必须包含10道题，当前仅生成{len(all_question_ids)}道，请稍后重试"}

            # 从数据库读取完整题目信息（含已入库的题目）
            now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            placeholders_str = ",".join("?" for _ in all_question_ids)
            final_questions = q_execute_query(
                f"""SELECT * FROM question_bank
                    WHERE id IN ({placeholders_str}) AND status='active'
                    ORDER BY CASE id {' '.join(f'WHEN ? THEN {i}' for i, _ in enumerate(all_question_ids))} END""",
                tuple(all_question_ids) + tuple(all_question_ids),
            )
            for q in final_questions:
                for field in ["options", "media_placeholders", "media_files"]:
                    val = q.get(field)
                    if val and isinstance(val, str):
                        try:
                            q[field] = json.loads(val)
                        except (json.JSONDecodeError, TypeError):
                            q[field] = {} if field == "options" else []
                if q.get("options") is None:
                    q["options"] = {}
                if "question_text" in q and "question" not in q:
                    q["question"] = q["question_text"]
                if "correct_answer" in q and "answer" not in q:
                    q["answer"] = q["correct_answer"]
                if "svg_content" in q and "svg_code" not in q:
                    q["svg_code"] = q.get("svg_content") or ""

            # 生成 HTML 答题页面（AI练习独立存储，不创建 practice_sessions）
            _save_practice_key(kp_id, [q.get("id") for q in final_questions if q.get("id")])
            html_content = _generate_practice_html({**kp, "name": kp_name}, final_questions,
                                     session_id=0, subject=subject, kp_id=kp_id, theme=theme)
            html_dir = get_account_html_dir(username)
            os.makedirs(html_dir, exist_ok=True)
            safe_name = _safe_artifact_name(kp["name"])
            ts = datetime.now().strftime("%Y%m%d_%H%M%S")
            filename = f"{kp_id}_{safe_name}_{ts}_练习.html"
            filepath = os.path.join(html_dir, filename)
            with open(filepath, "w", encoding="utf-8") as f:
                f.write(html_content)
            resource_kind.mark_file(filepath, "course_practice", "rule", username)  # 落盘即定类：知识点练习，答题计分

            rel_path = os.path.relpath(filepath, str(STORAGE_DIR)).replace("\\", "/")
            file_url = f"/api/files/{rel_path}"

            # 落盘即登记为本人私有资源，否则「我的资源」能看到（扫盘）而
            # 「绑定候选」查不到（读库），两个列表口径不一致最容易让人以为丢了文件
            registered = False
            try:
                _register_personal_resources(username, "html")
                registered = True
            except Exception as reg_err:
                logger.warning(f"AI 练习自动登记失败（不影响文件已生成）: {reg_err}")

            logger.info(f"AI 练习已生成: file={filepath}, 题库={bank_count}, AI={len(ai_question_ids)}, 总计={len(all_question_ids)}, 已登记={registered}")
            return {
                "file_url": file_url,
                "filename": filename,
                "registered": registered,
                "questions": final_questions,
                "total": len(all_question_ids),
                "kp_name": kp["name"],
                "bank_count": bank_count,
                "ai_count": len(ai_question_ids),
                "message": f"AI 练习已生成（题库 {bank_count} 题 + AI 生成 {len(ai_question_ids)} 题，共 {len(all_question_ids)} 题）",
            }
        except Exception as e:
            logger.error(f"AI 练习生成失败: {e}", exc_info=True)
            return {"error": f"练习生成失败: {str(e)}"}

    task_id = await task_manager.create_task(description="AI 练习生成", coro_factory=_generate,
                                             dedupe_key=f"curriculum:practice:{kp_id}", reuse_completed=False)
    return {"task_id": task_id, "message": "AI 练习生成已开始，请稍候..."}



class KpLinkRequest(BaseModel):
    kp_id: int
    textbook_kp_ids: list[int] = []


def _kp_link_guard(user: dict[str, Any], kp_id: int) -> str:
    """挂接权限：只能挂自己任教学科/年级课程下的知识点（管理员不限）。
    注意这只限制"改谁的条目"，挂接目标可以是任意教材知识点 —— 教师不需要教材编辑权。"""
    from backend import kp_link as KL
    chapter_id = KL.kp_chapter_id(kp_id)
    _assert_can_edit_course(user, _course_of_chapter(chapter_id) if chapter_id else None, "挂接教材知识点")
    return KL.kp_info(kp_id).get("name", "")


@router.get("/kp-links")
async def get_kp_links(request: Request, kp_id: int = Query(..., ge=1)):
    """某知识点的挂接现状 + 可挂接教材知识点候选（带各自题库命中题数，同学科优先）。"""
    from backend import kp_link as KL
    get_current_user(request)
    info = KL.kp_info(kp_id)
    if not info:
        raise HTTPException(status_code=404, detail="知识点不存在")
    return {
        "kp": {"id": kp_id, "name": info.get("name", ""), "subject": info.get("subject", ""),
               "chapter": info.get("chapter", "")},
        "linked": KL.linked_targets(kp_id),
        "candidates": KL.candidate_kps(kp_id, limit=80),
    }


@router.post("/kp-links")
async def set_kp_links(body: KpLinkRequest, request: Request):
    """整体覆盖式保存挂接（一对多、只到知识点级）。保存后立即回算召回效果。"""
    from backend import kp_link as KL
    user = get_current_user(request)
    name = _kp_link_guard(user, body.kp_id)
    res = KL.set_links(body.kp_id, body.textbook_kp_ids or [], user.get("username", ""))
    if not res.get("ok"):
        raise HTTPException(status_code=400, detail=res.get("error") or "保存失败")
    from backend.question_select import select_questions
    qs, audit = select_questions(kp_name=name, kp_id=body.kp_id,
                                 subject=KL.kp_info(body.kp_id).get("subject", ""),
                                 types=("single", "true_false", "multiple"), count=10, rotate="none")
    res.update({"kp_name": name, "hits_after": len(qs),
                "notice": "并入后召回变化：题库命中 %d 题" % len(qs)})
    return res


def _generate_practice_html(kp: dict[str, Any], questions: list[dict[str, Any]], session_id: int = 0, subject: str = "", kp_id: int = 0, theme: str = "") -> str:
    """生成自包含的 HTML 答题页面"""
    import html as html_mod

    from backend import ai_json as _aj

    # 历史题里有些题干内嵌了整串选项（早期生成没校验），渲染时统一剥掉；
    # 只影响页面显示，不改数据库
    cleaned = []
    for _q in questions:
        _q2, _changed, _why = _aj.strip_options_from_stem(_q)
        cleaned.append(_q2)
    questions = cleaned

    kp_name = html_mod.escape(kp.get("name", ""))
    chapter_name = html_mod.escape(kp.get("chapter_name", ""))
    course_name = html_mod.escape(kp.get("course_name", ""))
    subject_esc = html_mod.escape(subject)

    # 主题颜色方案
    theme_colors = {
        "dark-tech":      {"bg": "linear-gradient(135deg, #0f0c29, #302b63, #24243e)", "header": "linear-gradient(135deg, #1a1a2e, #16213e, #0f3460)", "primary": "#0f3460", "accent": "#e94560", "card_border": "#e94560", "shadow": "rgba(233,69,96,0.3)"},
        "white-card":     {"bg": "linear-gradient(135deg, #f0f2f5, #e8ecf1)", "header": "linear-gradient(135deg, #1e3a5f, #2d5a87)", "primary": "#1e3a5f", "accent": "#2d5a87", "card_border": "#2d5a87", "shadow": "rgba(30,58,95,0.2)"},
        "cyber-neon":     {"bg": "linear-gradient(135deg, #0a0a0a, #1a1a2e)", "header": "linear-gradient(135deg, #00f5d4, #00b8ff)", "primary": "#00f5d4", "accent": "#00b8ff", "card_border": "#00f5d4", "shadow": "rgba(0,245,212,0.3)"},
        "purple-grad":    {"bg": "linear-gradient(135deg, #f5f0ff, #ede5f5)", "header": "linear-gradient(135deg, #7c3aed, #a855f7)", "primary": "#7c3aed", "accent": "#a855f7", "card_border": "#7c3aed", "shadow": "rgba(124,58,237,0.3)"},
        "ai-smart":       {"bg": "linear-gradient(135deg, #f0f4ff, #e8ecf8)", "header": "linear-gradient(135deg, #2563eb, #7c3aed)", "primary": "#2563eb", "accent": "#7c3aed", "card_border": "#2563eb", "shadow": "rgba(37,99,235,0.3)"},
        "green-forest":   {"bg": "linear-gradient(135deg, #f0f7f0, #dce8dc)", "header": "linear-gradient(135deg, #166534, #22c55e)", "primary": "#166534", "accent": "#22c55e", "card_border": "#166534", "shadow": "rgba(22,101,52,0.3)"},
        "ocean-blue":     {"bg": "linear-gradient(135deg, #f0f8ff, #dceefb)", "header": "linear-gradient(135deg, #0c4a6e, #0ea5e9)", "primary": "#0c4a6e", "accent": "#0ea5e9", "card_border": "#0ea5e9", "shadow": "rgba(14,165,233,0.3)"},
        "sunset-warm":    {"bg": "linear-gradient(135deg, #fff8f0, #fde8d0)", "header": "linear-gradient(135deg, #c2410c, #f97316)", "primary": "#c2410c", "accent": "#f97316", "card_border": "#ea580c", "shadow": "rgba(194,65,12,0.25)"},
        "minimal-paper":  {"bg": "linear-gradient(135deg, #fafafa, #f0f0f0)", "header": "linear-gradient(135deg, #333333, #555555)", "primary": "#333333", "accent": "#000000", "card_border": "#999999", "shadow": "rgba(0,0,0,0.1)"},
        "galaxy-night":   {"bg": "linear-gradient(135deg, #0f0a2a, #1a0a3e, #0f0a2a)", "header": "linear-gradient(135deg, #6d28d9, #d946ef)", "primary": "#6d28d9", "accent": "#d946ef", "card_border": "#a855f7", "shadow": "rgba(168,85,247,0.3)"},
    }
    tc = theme_colors.get(theme, theme_colors["ai-smart"])

    # G3: 页面数据里剔除答案, 学生端只能提交作答、由服务端判分(防止查看源码偷答案)
    _leak_keys = {"answer", "correct_answer"}
    # 出口兜底：老数据里的 svg_code 是当年"批量出题不清洗"留下的原样字符串，
    # 而下面渲染走的是 ``innerHTML += q.svg_code``（这份 HTML 与站点同源，学生直接打开），
    # 不在这里清洗就等于把存储型 XSS 打进导出页。media_files 的 url 同理要规整。
    _safe_questions = []
    for q in questions:
        item = {k: v for k, v in q.items() if k not in _leak_keys}
        # H4: 题干/选项是不可信文本（教师手写/AI 生成）, 嵌入前统一转义,
        # 杜绝 innerHTML 存储型 XSS; 解析不进页面数据（查看源码即泄答案）, 提交后由服务端提供
        item.pop("explanation", None)
        item["question"] = html_mod.escape(str(item.get("question") or ""))
        if isinstance(item.get("options"), dict):
            item["options"] = {k: html_mod.escape(str(v)) for k, v in item["options"].items()}
        raw_svg = item.get("svg_code") or item.get("svg_content") or ""
        if raw_svg:
            safe_svg = sanitize_svg(raw_svg)
            # 出口只做无损改进：公式排版。不在这里做几何体检/拒收 —— 这份页面里的
            # 题可能来自历史数据，突然"图没了"比"图不标准"更像故障（入库闸只约束新图）。
            try:
                from backend.math_text import mathify_svg
                safe_svg, _n = mathify_svg(safe_svg)
            except Exception:                   # noqa: BLE001 — 排版失败就原样输出
                pass
            item["svg_code"] = safe_svg if is_usable_svg(safe_svg) else ""
        if isinstance(item.get("media_files"), list):
            item["media_files"] = normalize_media_files(item["media_files"])
        _safe_questions.append(item)

    questions_json = json.dumps(_safe_questions, ensure_ascii=False)

    # 这个答题页模板被两条链路共用，而它们是**两种不同的活动**，署名必须按归属来：
    #   · 课程练习（/ai-practice/{kp_id}）：不建 practice_sessions、成绩进 ai_practice_results → session_id=0
    #   · 同步练习（smart-generate / from-bank）：先建 practice_sessions 再出答题页 → session_id>0
    # 历史上这里固定写"AI 智能练习"，对两条链路都不准确；两种活动各有其名，不互相套用。
    practice_label = "同步练习" if session_id else "课程练习"

    page = f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>{kp_name} - {practice_label}</title>
<link rel="stylesheet" href="/katex/katex.min.css" onerror="this.onerror=null;this.href='https://cdn.jsdelivr.net/npm/katex@0.17.0/dist/katex.min.css'">
<script src="/katex/katex.min.js" onerror="var s=document.createElement('script');s.src='https://cdn.jsdelivr.net/npm/katex@0.17.0/dist/katex.min.js';document.head.appendChild(s);"></script>
<script src="/katex/contrib/auto-render.min.js" onerror="var s=document.createElement('script');s.src='https://cdn.jsdelivr.net/npm/katex@0.17.0/dist/contrib/auto-render.min.js';document.head.appendChild(s);"></script>
<style>
* {{ margin: 0; padding: 0; box-sizing: border-box; }}
body {{
    font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, "Helvetica Neue", Arial, sans-serif;
    background: {tc["bg"]};
    min-height: 100vh;
    padding: 20px;
}}
.container {{
    max-width: 900px;
    margin: 0 auto;
}}
.header {{
    background: {tc["header"]};
    border-radius: 16px;
    padding: 32px 40px;
    color: white;
    margin-bottom: 24px;
    box-shadow: 0 8px 32px {tc["shadow"]};
}}
.header h1 {{ font-size: 24px; margin-bottom: 8px; }}
.header .meta {{ font-size: 14px; opacity: 0.9; }}
.header .meta span {{ margin-right: 16px; }}
.progress-bar {{
    display: flex; align-items: center; gap: 12px; margin-top: 16px;
    background: rgba(255,255,255,0.2); border-radius: 8px; padding: 12px 16px;
}}
.progress-track {{
    flex: 1; height: 6px; background: rgba(255,255,255,0.3); border-radius: 3px; overflow: hidden;
}}
.progress-fill {{
    height: 100%; background: #fff; border-radius: 3px; transition: width 0.3s ease; width: 0%;
}}
.progress-text {{ font-size: 13px; white-space: nowrap; }}
.question-card {{
    background: #fff; border-radius: 12px; padding: 24px 28px; margin-bottom: 16px;
    box-shadow: 0 2px 12px rgba(0,0,0,0.06); transition: box-shadow 0.2s;
    border-left: 4px solid #667eea;
}}
.question-card:hover {{ box-shadow: 0 4px 20px rgba(0,0,0,0.1); }}
.question-card.correct {{ border-left-color: #52c41a; }}
.question-card.wrong {{ border-left-color: #ff4d4f; }}
.q-number {{
    display: inline-flex; align-items: center; justify-content: center;
    width: 28px; height: 28px; border-radius: 50%; background: #667eea; color: #fff;
    font-size: 14px; font-weight: 600; margin-right: 10px; flex-shrink: 0;
}}
.q-header {{ display: flex; align-items: flex-start; margin-bottom: 12px; }}
.q-text {{ font-size: 16px; line-height: 1.6; flex: 1; }}
/* 配图按缩略图处理：只有 viewBox、没有 width/height 的内联 SVG，
   单靠 max-width:100% 会被拉到整行宽（几百 px 高），必须同时限高 */
.media-area {{ margin: 12px 0; display: flex; flex-wrap: wrap; gap: 8px; justify-content: center; align-items: flex-start; }}
.media-item {{ max-width: min(100%, 320px); cursor: zoom-in; border: 1px solid #eee; border-radius: 8px; background: #fafafa; padding: 6px; }}
.media-item svg, .media-item img {{ display: block; width: 100%; height: auto; max-height: 180px; object-fit: contain; }}
.media-hint {{ width: 100%; font-size: 11px; color: #999; text-align: center; }}
.media-lightbox {{ position: fixed; inset: 0; background: rgba(0,0,0,.85); display: none; align-items: center; justify-content: center; z-index: 9999; padding: 20px; }}
.media-lightbox.show {{ display: flex; }}
.media-lightbox .lb-body {{ background: #fff; border-radius: 12px; padding: 14px; max-width: 92vw; max-height: 86vh; overflow: auto; text-align: center; }}
.media-lightbox .lb-body svg, .media-lightbox .lb-body img {{ max-width: 84vw; max-height: 74vh; width: auto; height: auto; }}
.media-lightbox .lb-media {{ max-width: none; border: none; background: transparent; padding: 0; cursor: default; }}
/* 只有 viewBox 的 SVG 在 shrink-to-fit 链里 width:auto 会塌成 0，这里给显式宽度 */
.media-lightbox .lb-media svg, .media-lightbox .lb-media img {{ display: block; width: min(84vw, 620px); height: auto; max-height: 74vh; margin: 0 auto; }}
.media-lightbox .lb-close {{ position: fixed; top: 14px; right: 20px; color: #fff; font-size: 30px; cursor: pointer; line-height: 1; }}
.media-lightbox .lb-tip {{ position: fixed; bottom: 14px; left: 0; right: 0; text-align: center; color: rgba(255,255,255,.7); font-size: 12px; }}
.options {{ margin: 12px 0 4px; }}
.option-item {{
    display: flex; align-items: flex-start; padding: 10px 14px; margin-bottom: 6px;
    border: 2px solid #e8e8e8; border-radius: 10px; cursor: pointer;
    transition: all 0.2s; font-size: 15px; line-height: 1.5;
}}
.option-item:hover {{ border-color: #667eea; background: #f8f9ff; }}
.option-item.selected {{ border-color: #667eea; background: #eef0ff; }}
.option-item.correct-answer {{ border-color: #52c41a; background: #f6ffed; }}
.option-item.wrong-answer {{ border-color: #ff4d4f; background: #fff2f0; }}
.option-label {{
    display: inline-flex; align-items: center; justify-content: center;
    width: 26px; height: 26px; border-radius: 50%; background: #f0f0f0;
    font-size: 13px; font-weight: 600; margin-right: 10px; flex-shrink: 0;
}}
.option-item.selected .option-label {{ background: #667eea; color: #fff; }}
.option-item.correct-answer .option-label {{ background: #52c41a; color: #fff; }}
.option-item.wrong-answer .option-label {{ background: #ff4d4f; color: #fff; }}
.option-content {{ flex: 1; }}
.explanation-box {{
    margin-top: 12px; padding: 14px 16px; background: #f9f9f9; border-radius: 8px;
    border-left: 3px solid #faad14; display: none;
}}
.explanation-box.show {{ display: block; }}
.explanation-box .label {{ font-weight: 600; color: #faad14; margin-bottom: 4px; }}
.explanation-box .text {{ font-size: 14px; line-height: 1.6; color: #555; }}
.submit-area {{ text-align: center; margin: 32px 0; }}
.btn-submit {{
    padding: 14px 48px; font-size: 18px; border: none; border-radius: 12px;
    background: {tc["header"]};
    color: #fff; cursor: pointer; font-weight: 600;
    box-shadow: 0 4px 16px {tc["shadow"]};
    transition: all 0.2s;
}}
.btn-submit:hover {{ transform: translateY(-2px); box-shadow: 0 6px 24px {tc["shadow"]}; }}
.btn-submit:disabled {{ opacity: 0.5; cursor: not-allowed; transform: none; }}
.result-area {{
    display: none; background: #fff; border-radius: 16px; padding: 32px;
    margin-bottom: 24px; box-shadow: 0 4px 24px rgba(0,0,0,0.08); text-align: center;
}}
.result-area.show {{ display: block; }}
.result-score {{ font-size: 48px; font-weight: 700; margin: 16px 0; }}
.result-grade {{ font-size: 20px; margin-bottom: 8px; }}
.result-stats {{ display: flex; justify-content: center; gap: 32px; margin: 16px 0; }}
.result-stat {{ text-align: center; }}
.result-stat .num {{ font-size: 24px; font-weight: 600; }}
.result-stat .label {{ font-size: 13px; color: #888; }}
.grade-excellent {{ color: #52c41a; }}
.grade-good {{ color: #1677ff; }}
.grade-medium {{ color: #faad14; }}
.grade-poor {{ color: #ff4d4f; }}
.reattempt-banner {{
    display: none;
    background: #fff3cd;
    border: 1px solid #ffc107;
    border-radius: 10px;
    padding: 12px 18px;
    margin-bottom: 16px;
    color: #856404;
    font-size: 15px;
    line-height: 1.6;
}}
.reattempt-banner .label {{ font-weight: 700; margin-right: 8px; }}
.reattempt-banner .score {{ font-weight: 700; font-size: 18px; color: #e67e22; }}
.reattempt-banner .hint {{ font-size: 13px; opacity: 0.8; margin-top: 4px; }}
.footer {{ text-align: center; color: #999; font-size: 13px; padding: 20px 0; }}
.error-msg {{ color: #ff4d4f; text-align: center; padding: 10px; }}
.loading {{ text-align: center; padding: 60px 0; color: #666; }}
@media (max-width: 640px) {{
    .header {{ padding: 20px; }}
    .question-card {{ padding: 16px; }}
    .option-item {{ padding: 8px 12px; }}
    .btn-submit {{ width: 100%; }}
}}
</style>
</head>
<body>
<div class="container">
    <div class="header">
        <h1>📝 {kp_name}</h1>
        <div class="meta">
            <span>📚 {course_name}</span>
            <span>📖 {chapter_name}</span>
            <span>🏷️ {subject_esc}</span>
            <span>📋 共 10 题 · 每题 10 分</span>
        </div>
        <div class="progress-bar" id="progress-bar">
            <span style="font-size:14px;">⏳ 进度</span>
            <div class="progress-track"><div class="progress-fill" id="progressFill"></div></div>
            <span class="progress-text" id="progressText">0/10</span>
        </div>
    </div>

    <div class="reattempt-banner" id="reattemptBanner">
        <div><span class="label">📋 已答过</span>
        上次成绩：<span class="score" id="prevScore">0</span> 分
        <span id="prevAccuracy" style="margin-left:8px;font-size:14px;color:#856404;"></span></div>
        <div class="hint" id="prevSubmittedAt"></div>
    </div>

    <div id="questionsContainer"></div>

    <div id="existingResults" style="display:none;"></div>

    <div class="media-lightbox" id="mediaLightbox" onclick="closeMediaLightbox(event)">
        <span class="lb-close">&times;</span>
        <div class="lb-body" id="mediaLightboxBody"></div>
        <span class="lb-tip">点击空白处或按 Esc 关闭</span>
    </div>

    <div class="submit-area" id="submitArea">
        <button class="btn-submit" id="btnSubmit" onclick="submitPractice()">📤 提交答案</button>
    </div>

    <div class="result-area" id="resultArea">
        <div style="font-size: 48px;" id="resultEmoji">🎉</div>
        <div class="result-grade" id="resultGrade"></div>
        <div class="result-score" id="resultScore"></div>
        <div class="result-stats">
            <div class="result-stat"><div class="num" id="statCorrect">0</div><div class="label">正确</div></div>
            <div class="result-stat"><div class="num" id="statWrong">0</div><div class="label">错误</div></div>
            <div class="result-stat"><div class="num" id="statAccuracy">0%</div><div class="label">正确率</div></div>
        </div>
        <div id="resultDetails" style="margin-top: 16px; font-size: 14px; color: #666;"></div>
        <div id="resultNote" style="margin-top: 8px; font-size: 13px; color: #1677ff; display:none;"></div>
        <div id="resultTime" style="margin-top: 4px; font-size: 12px; color: #999; display:none;"></div>
        <button class="btn-submit" style="margin-top: 20px; padding: 10px 32px; font-size: 15px;" onclick="location.reload()">🔄 重新答题</button>
    </div>

    <div class="footer">AI {practice_label} · 系统自动批改</div>
</div>

<script>
const questions = {questions_json};
const sessionId = {session_id};
const kpId = {kp_id};
const userAnswers = {{}};

function zoomMedia(el) {{
    var box = document.getElementById('mediaLightboxBody');
    if (!box) return;
    box.innerHTML = '';
    box.appendChild(el.cloneNode(true));
    var clone = box.firstElementChild;
    if (clone) {{
        clone.removeAttribute('onclick');
        clone.className = 'lb-media';   // 摘掉缩略图样式，否则放大后仍被 max-height 限死
        clone.style.cursor = 'default';
    }}
    document.getElementById('mediaLightbox').classList.add('show');
}}

function closeMediaLightbox(e) {{
    var lb = document.getElementById('mediaLightbox');
    if (!lb) return;
    if (!e || e.target === lb || e.target.className === 'lb-close') lb.classList.remove('show');
}}

document.addEventListener('keydown', function (e) {{
    if (e.key === 'Escape') {{
        var lb = document.getElementById('mediaLightbox');
        if (lb) lb.classList.remove('show');
    }}
}});

// H1: 令牌优先取 URL ?token=（沙箱 iframe/不透明源下也能工作）,
// localStorage 只作同源直开的兜底; 沙箱下访问会抛异常, 必须捕获
function getToken() {{
    try {{
        var t = new URLSearchParams(window.location.search).get('token');
        if (t) return t;
    }} catch (e) {{}}
    try {{ return localStorage.getItem('smartkb_token') || ''; }} catch (e) {{ return ''; }}
}}

function escAttr(s) {{
    return String(s === null || s === undefined ? '' : s)
        .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
        .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
}}

function mediaError(el) {{
    var box = el && el.parentNode;
    if (box) {{ box.textContent = '\u26a0\ufe0f 配图缺失，请告知老师'; }}
}}

function renderQuestions() {{
    const container = document.getElementById('questionsContainer');
    container.innerHTML = '';
    questions.forEach((q, i) => {{
        const card = document.createElement('div');
        card.className = 'question-card';
        card.id = 'qcard_' + i;
        card.dataset.index = i;

        let mediaHtml = '';
        if (q.svg_code && q.svg_code.trim()) {{
            mediaHtml += '<div class="media-area">'
                + '<div class="media-item" onclick="zoomMedia(this)" title="点击查看大图">' + q.svg_code + '</div>'
                + '<div class="media-hint">🔍 点击配图查看大图</div></div>';
        }}
        if (q.media_files && q.media_files.length > 0) {{
            mediaHtml += '<div class="media-area">';
            q.media_files.forEach(f => {{
                const u = escAttr(f && f.url);
                const a = escAttr(f && f.alt);
                if (!u) {{ return; }}
                mediaHtml += '<div class="media-item" onclick="zoomMedia(this)" title="点击查看大图">'
                    + '<img src="' + u + '" alt="' + a + '" loading="lazy"'
                    + ' onerror="mediaError(this)"></div>';
            }});
            mediaHtml += '<div class="media-hint">🔍 点击配图查看大图</div></div>';
        }}

        let optionsHtml = '<div class="options">';
        const labels = ['A', 'B', 'C', 'D'];
        if (q.options) {{
            labels.forEach(k => {{
                if (q.options[k] !== undefined) {{
                    optionsHtml += '<div class="option-item" id="opt_' + i + '_' + k + '" onclick="selectOption(' + i + ',\\'' + k + '\\')">';
                    optionsHtml += '<span class="option-label">' + k + '</span>';
                    optionsHtml += '<span class="option-content">' + q.options[k] + '</span>';
                    optionsHtml += '</div>';
                }}
            }});
        }}
        optionsHtml += '</div>';

        const explanationHtml = '<div class="explanation-box" id="expl_' + i + '">' +
            '<div class="label">💡 解析</div>' +
            '<div class="text" id="expl_text_' + i + '"></div>' +
        '</div>';

        card.innerHTML = '<div class="q-header">' +
            '<span class="q-number">' + (i + 1) + '</span>' +
            '<div class="q-text">' + q.question + '</div>' +
        '</div>' + mediaHtml + optionsHtml + explanationHtml;

        container.appendChild(card);
    }});
    updateProgress();
}}

function selectOption(qIdx, key) {{
    if (document.getElementById('resultArea').classList.contains('show')) return;
    userAnswers[qIdx] = key;
    const card = document.getElementById('qcard_' + qIdx);
    const opts = card.querySelectorAll('.option-item');
    opts.forEach(o => o.classList.remove('selected'));
    document.getElementById('opt_' + qIdx + '_' + key).classList.add('selected');
    updateProgress();
}}

function updateProgress() {{
    const answered = Object.keys(userAnswers).length;
    document.getElementById('progressFill').style.width = (answered / questions.length * 100) + '%';
    document.getElementById('progressText').textContent = answered + '/' + questions.length;
}}

// 检查是否已作答过（独立 API，不依赖 practice_sessions）
function checkPreviousAttempt() {{
    var token = getToken();
    if (!token || !kpId) return;
    fetch('/api/curriculum/ai-practice/' + kpId + '/my-result', {{
        headers: {{ 'Authorization': 'Bearer ' + token }}
    }})
    .then(function(r) {{
        if (r.status === 404) return null;
        if (!r.ok) throw new Error('HTTP ' + r.status);
        return r.json();
    }})
    .then(function(data) {{
        if (data && data.result) {{
            var r = data.result;
            // 已作答过 → 完全阻止再次答题
            // 1. 隐藏进度条和提交区域
            var pb = document.getElementById('progress-bar');
            if (pb) pb.style.display = 'none';
            document.getElementById('submitArea').style.display = 'none';
            // 2. 显示已作答横幅（含评价）
            var banner = document.getElementById('reattemptBanner');
            if (banner) {{
                var gradeHtml = '<div><span class="label">📋 已作答</span>' +
                    '成绩：<span class="score">' + r.score + '</span> / ' + r.total_score + ' 分';
                if (r.accuracy > 0) {{
                    gradeHtml += ' <span style="font-size:14px;color:#856404;">（正确率 ' + r.accuracy + '%）</span>';
                }}
                gradeHtml += '</div>';
                if (r.evaluation) {{
                    gradeHtml += '<div style="margin-top:6px;font-size:15px;">' + r.evaluation + '</div>';
                }}
                if (r.reward_points > 0) {{
                    gradeHtml += '<div style="margin-top:4px;font-size:13px;color:#e67e22;">🎁 获得 ' + r.reward_points + ' 积分奖励</div>';
                }}
                gradeHtml += '<div class="hint">提交时间：' + (r.submitted_at || '') + '</div>';
                banner.innerHTML = gradeHtml;
                banner.style.display = 'block';
            }}
            // 3. 如果有结果明细，直接展示
            if (data.allResults && data.allResults.length > 0) {{
                renderPreviousResults(r, data.allResults);
            }}
            // 4. 禁用所有选项点击
            document.querySelectorAll('.option-item').forEach(function(el) {{
                el.style.cursor = 'default';
                el.onclick = null;
            }});
        }}
    }})
    .catch(function(err) {{
        console.error('检查历史作答失败:', err);
    }});
}}

function renderPreviousResults(r, allResults) {{
    var results = allResults || [];
    var earned = r.score;
    var totalScore = r.total_score;
    var accuracy = totalScore > 0 ? Math.round(earned / totalScore * 100) : 0;
    showResults(accuracy, earned, totalScore, null, results);
}}

// 页面加载时直接渲染题目 + 检查历史
var _prevResults = null;
document.addEventListener('DOMContentLoaded', function() {{
    renderQuestions();
    renderMath();
    checkPreviousAttempt();
}});

function renderMath() {{
    if (typeof renderMathInElement === 'function') {{
        setTimeout(function() {{
            renderMathInElement(document.body, {{
                delimiters: [
                    {{left: '$$', right: '$$', display: true}},
                    {{left: '$', right: '$', display: false}}
                ]
            }});
        }}, 500);
    }}
}}

// G3: 本地不再判分(页面已不含答案), 只提交作答, 由服务端核对 question_bank 后返回结果
function submitPractice() {{
    const total = questions.length;
    const answered = Object.keys(userAnswers).length;
    if (answered < total) {{
        if (!confirm('还有 ' + (total - answered) + ' 道题未作答，确定提交吗？')) return;
    }}

    const payload = {{}};
    questions.forEach((q, i) => {{ payload[q.id] = {{ student_answer: userAnswers[i] || '' }}; }});

    const token = getToken();
    if (!token) {{
        var errMsg = document.getElementById('resultNote');
        if (errMsg) {{ errMsg.textContent = '⚠️ 未登录，成绩无法保存'; errMsg.style.display = 'block'; }}
        return;
    }}
    const submitBtn = document.getElementById('btnSubmit');
    if (submitBtn) {{ submitBtn.disabled = true; submitBtn.textContent = '⏳ 提交中...'; }}
    fetch('/api/curriculum/ai-practice/' + kpId + '/save-result', {{
        method: 'POST',
        headers: {{
            'Authorization': 'Bearer ' + token,
            'Content-Type': 'application/json'
        }},
        body: JSON.stringify({{ answers: payload }})
    }})
    .then(function(r) {{
        if (submitBtn) {{ submitBtn.textContent = '📤 提交答案'; submitBtn.disabled = false; }}
        if (!r.ok) {{
            return r.json().then(function(e) {{ throw new Error((e && e.detail) || '提交失败'); }});
        }}
        return r.json();
    }})
    .then(function(data) {{
        // H3: 提交响应不再带正确答案/解析; 成功后拉 my-result 取回看明细（含答案与解析）
        fetch('/api/curriculum/ai-practice/' + kpId + '/my-result', {{
            headers: {{ 'Authorization': 'Bearer ' + token }}
        }})
        .then(function(r) {{ return r.ok ? r.json() : null; }})
        .then(function(mr) {{
            var review = (mr && mr.allResults && mr.allResults.length) ? mr.allResults : (data.results || []);
            showResults(data.accuracy || 0, data.score || 0, data.total_score || (total * 10), null, review);
        }})
        .catch(function() {{
            showResults(data.accuracy || 0, data.score || 0, data.total_score || (total * 10), null, data.results || []);
        }});
        var noteEl = document.getElementById('resultNote');
        if (noteEl) {{
            var txt = '✅ 成绩已记录';
            if (data.evaluation) txt = data.evaluation;
            if (data.reward_points > 0) txt += ' 🎁 +' + data.reward_points + '积分';
            noteEl.textContent = txt;
            noteEl.style.display = 'block';
        }}
    }})
    .catch(function(err) {{
        var noteEl = document.getElementById('resultNote');
        if (noteEl) {{
            noteEl.textContent = '⚠️ ' + (err.message || '提交失败，请重试');
            noteEl.style.display = 'block';
        }}
    }});
}}

function showResults(accuracy, score, totalScore, results, prevResults) {{
    document.getElementById('submitArea').style.display = 'none';
    const area = document.getElementById('resultArea');
    area.classList.add('show');

    document.getElementById('resultScore').textContent = score + ' / ' + totalScore + ' 分';

    let grade, emoji, gradeClass;
    if (accuracy >= 90) {{ grade = '🏆 优秀！'; emoji = '🎉'; gradeClass = 'grade-excellent'; }}
    else if (accuracy >= 80) {{ grade = '🌟 良好！'; emoji = '😊'; gradeClass = 'grade-good'; }}
    else if (accuracy >= 60) {{ grade = '📖 及格'; emoji = '🤔'; gradeClass = 'grade-medium'; }}
    else {{ grade = '💪 继续努力'; emoji = '📚'; gradeClass = 'grade-poor'; }}

    document.getElementById('resultEmoji').textContent = emoji;
    const gradeEl = document.getElementById('resultGrade');
    gradeEl.textContent = grade;
    gradeEl.className = 'result-grade ' + gradeClass;

    // 使用 prevResults（来自API的结构化结果）或本地 results（来自 submitPractice）
    var resultData = prevResults || results;
    var usePrev = !!prevResults;

    let correct = 0, wrong = 0;
    questions.forEach((q, i) => {{
        var qid = q.id;
        // prevResults 是数组，按索引查找；results 是对象，按 q.id 查找
        var res = null;
        if (usePrev) {{
            res = prevResults[i] || null;
        }} else {{
            res = results && results[qid] ? results[qid] : null;
        }}
        var isCorrect = res && res.is_correct;
        // 从 prevResults 中取学生答案
        var studentAns = '';
        var correctAns = '';  // G3: 答案只来自服务端返回, 页面数据不再携带
        if (usePrev && res) {{
            studentAns = res.student_answer || '';
            correctAns = res.correct_answer || correctAns;
        }} else {{
            studentAns = userAnswers[i] || '';
        }}
        if (isCorrect) correct++; else wrong++;

        const card = document.getElementById('qcard_' + i);
        card.classList.add(isCorrect ? 'correct' : 'wrong');

        if (studentAns) {{
            const el = document.getElementById('opt_' + i + '_' + studentAns);
            if (el) el.classList.add(isCorrect ? 'correct-answer' : 'wrong-answer');
        }}
        if (correctAns && correctAns !== studentAns) {{
            const el = document.getElementById('opt_' + i + '_' + correctAns);
            if (el) el.classList.add('correct-answer');
        }}

        const expl = document.getElementById('expl_' + i);
        if (expl) expl.classList.add('show');
        // H4: 解析由服务端在提交后提供（my-result）, 用 textContent 渲染, 不再嵌入页面数据
        if (expl && res && res.explanation) {{
            var et = document.getElementById('expl_text_' + i);
            if (et) et.textContent = res.explanation;
        }}
    }});

    document.getElementById('statCorrect').textContent = correct;
    document.getElementById('statWrong').textContent = wrong;
    document.getElementById('statAccuracy').textContent = accuracy + '%';

    let details = '';
    if (accuracy >= 80) details = '掌握情况良好，继续保持！💪';
    else if (accuracy >= 60) details = '基础尚可，建议复习错题巩固。📖';
    else details = '需要加强练习，建议回顾知识点后重试。📚';
    document.getElementById('resultDetails').textContent = details;

    // 渲染公式
    if (typeof renderMathInElement === 'function') {{
        renderMathInElement(document.body, {{
            delimiters: [
                {{left: '$$', right: '$$', display: true}},
                {{left: '$', right: '$', display: false}}
            ]
        }});
    }}
}}

//（旧的DOMContentLoaded已迁移到上方统一处理）
</script>
</body>
</html>"""
    # 落盘前体检: 这个模板是 Python f-string 里嵌 JS, 一个裸 # 就能让整块 <script>
    # SyntaxError —— 页面空白, 而服务端只数题目数量, 日志照样报"生成成功"
    # (历史上 b5e7f90 引入、c7b00e5 修过模板)。产物不合格就拒绝落盘并留档,
    # 宁可报错也不给学生一个空白页。AI练习/同步练习/章节练习三个调用点都走这里。
    ok, why = _aj.html_is_complete(page)
    if not ok:
        raw = _aj.dump_failed_raw("practice-page", page or "")
        logger.error(f"[练习页体检] 拒绝落盘: {why} (产物留档: {raw or '失败'}) kp_id={kp_id}")
        raise HTTPException(status_code=500, detail=f"练习页体检未通过, 已拒绝生成: {why}")
    return page


@router.post("/ai-practice/{kp_id}/smart-generate")
async def ai_practice_smart_generate(kp_id: int, request: Request):
    """[增强] 智能混合生成练习：先搜题库 → AI补全 → 自动组合（增强版）

    增强策略：
    1. 多渠道搜索题库（knowledge_points + question_text 双重匹配）
    2. AI 仅填补差额，不浪费生成配额
    3. 强制将 knowledge_points 存为知识点名称，确保后续可检索
    4. AI 失败时降级使用纯题库，题库为空时降级使用纯 AI
    5. 去重合并，最多 10 题
    """
    user = get_current_user(request)
    username = user["username"]
    role = user.get("role", 2)
    if role not in (0, 1):
        raise HTTPException(status_code=403, detail="仅教师和管理员可使用")

    keys = get_api_keys(username)
    api_key = keys[0] if keys and keys[0] else ""
    if not api_key:
        raise HTTPException(status_code=400, detail="未配置 API Key")

    # 教师手改的出题参数（与 /ai-practice 同一套语义）
    body = await request.json() if request.headers.get("content-type") else {}
    topic, subject_ov, grade_ov = _practice_overrides(body)

    # ── 获取知识点信息 ──
    kp_rows = execute_query(
        """SELECT kp.id, kp.name, kp.description, kp.learning_objectives, kp.difficulty,
                  c.name as chapter_name, co.name as course_name, co.subject
           FROM knowledge_points kp
           JOIN chapters c ON c.id = kp.chapter_id
           JOIN courses co ON co.id = c.course_id
           WHERE kp.id = ?""",
        (kp_id,),
    )
    if not kp_rows:
        raise HTTPException(status_code=404, detail="知识点不存在")
    kp = kp_rows[0]

    subject = subject_ov or kp.get("subject") or kp["course_name"] or ""
    kp_name = (topic or kp["name"]).strip()
    _hints = []
    if topic:
        _hints.append(f"教师指定的出题主题：{topic}（以它为准，课程里的知识点名只作范围参考）")
    if grade_ov:
        _hints.append(f"适用年级：{grade_ov}")
    kp_desc = "\n".join(_hints + [kp.get("description", "") or ""]).strip()

    # ── 第1步：多渠道搜索题库 ──
    from backend.question_db import execute_query as q_exec, execute_insert as q_insert, execute_update as q_update
    from backend.config import STORAGE_DIR
    # 统一分层召回（替代旧策略 A/B/C：A/B 按"最新"取题、C 剥词会造出「的描述」「流程的」
    # 这类虚词再拿去 LIKE，实测把通用技术/人工智能/生物的题混进信息科技的知识点，
    # 且三条 SQL 都没有 subject 过滤）。现在：学科族严格隔离 + 标签相等>标签子串>题干实词>
    # 同章节兄弟知识点，兜底层不开（差额由第2步 AI 补），选不到题时审计日志会说明原因。
    from backend.question_select import log_audit as _log_audit, select_questions as _sel
    bank_questions, _bank_audit = _sel(
        kp_name=kp_name, kp_id=kp_id, subject=subject,
        types=("single",), count=10, seed="smart_practice:%s" % kp_id,
    )
    _log_audit("smart_practice(kp=%s%s)" % (kp_id, (" topic=%s" % topic) if topic else ""), _bank_audit)

    # 解析 JSON 字段
    for q in bank_questions:
        for field in ["options", "media_placeholders", "media_files"]:
            val = q.get(field)
            if val and isinstance(val, str):
                try:
                    q[field] = json.loads(val)
                except (json.JSONDecodeError, TypeError):
                    q[field] = {} if field == "options" else []
        if q.get("options") is None:
            q["options"] = {}
        # 统一字段名
        if "question_text" in q and "question" not in q:
            q["question"] = q["question_text"]
        if "correct_answer" in q and "answer" not in q:
            q["answer"] = q["correct_answer"]
        if "svg_content" in q and "svg_code" not in q:
            q["svg_code"] = q.get("svg_content") or ""

    # 限制最多取 10 道（尽量选最近创建的）
    bank_questions = bank_questions[:10]
    bank_count = len(bank_questions)

    # ── 第2步：计算差额，AI 补全（支持多轮重试，确保凑满10题） ──
    ai_questions = []
    existing_texts = {q.get("question_text", q.get("question", "")) for q in bank_questions if q.get("id")}

    if bank_count < 10:
        try:
            from backend.api.ai_service import call_ai_async, estimate_question_tokens

            difficulty_map = {"easy": "简单", "medium": "中等", "hard": "困难"}
            difficulty_desc = difficulty_map.get(kp.get("difficulty", "medium"), "中等")

            def _safe(s):
                return str(s or "").replace('{', '{{').replace('}', '}}')

            max_ai_rounds = 3
            for round_idx in range(max_ai_rounds):
                current_total = bank_count + len(ai_questions)
                gap = 10 - current_total
                if gap <= 0:
                    break

                from backend.prompts.question_schema import (
                    SINGLE_CHOICE_RULES as _SCR, schema_block as _schema_block)
                ai_role = build_ai_role(subject=subject, grade=kp.get("grade") or grade_ov or "", role_type="expert")
                smart_prompt = f"""{ai_role}请根据以下知识点，生成{gap}道单项选择题（每题4个选项），用于学生课后练习巩固。

## 课程信息
- 课程名称：{_safe(kp['course_name'])}
- 章节名称：{_safe(kp['chapter_name'])}
- 知识点：{_safe(kp_name)}
- 知识点描述：{_safe(kp_desc)}
- 难度：{_safe(difficulty_desc)}

## 出题要求
1. 必须生成**{gap}道**单项选择题，每题4个选项（A/B/C/D）
2. 题目要覆盖知识点的核心概念、原理和应用
3. 选项要有区分度，干扰项要合理
4. 正确答案唯一且明确
5. 每题都要有 explanation：正式解法 + 排除理由，不写试错独白（长度见下方「解析怎么写」）
6. 涉及公式使用 $...$ LaTeX 语法

{_schema_block("single", answer_rules=_SCR)}

本批全部题目的 knowledge_point 字段一律填「{kp_name}」。
"""

                logger.info(f"同步练习 AI 补全 第{round_idx+1}轮: kp_id={kp_id}, gap={gap}")
                try:
                    result_text = await call_ai_async(
                        smart_prompt, api_key,
                        max_tokens=estimate_question_tokens(gap),
                        json_mode=_ai_json_object_mode(),
                    )
                    parsed = _parse_ai_questions(result_text)
                    if parsed:
                        # 去重：过滤掉与已有题目重复的
                        new_ones = []
                        for q in parsed:
                            q_text = q.get("question", "").strip()
                            if q_text and q_text not in existing_texts:
                                new_ones.append(q)
                                existing_texts.add(q_text)
                        ai_questions.extend(new_ones[:gap])
                        logger.info(f"AI 补全第{round_idx+1}轮: AI返回{len(parsed)}道, 去重新增{len(new_ones[:gap])}道, 累计AI={len(ai_questions)}道")
                    else:
                        logger.warning(f"AI 第{round_idx+1}轮返回格式异常")
                except Exception as e:
                    logger.error(f"AI 第{round_idx+1}轮调用失败: {e}")

                # 如果这轮没产生新题，等一会儿再试
                if len(ai_questions) + bank_count < current_total:
                    await asyncio.sleep(1)

            logger.info(f"AI 补全结束: 共生成 {len(ai_questions)} 道 (已去重)")
        except Exception as e:
            logger.error(f"AI 补全整体失败: {e}，降级使用已有题目")
    else:
        logger.info(f"题库已满足10题要求，跳过 AI 生成 (bank_count={bank_count})")

    # ── 第3步：AI 题目入库 + 合并 ──
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    all_question_ids = []

    for q in bank_questions:
        if q.get("id"):
            all_question_ids.append(q["id"])

    # 入库统一走 question_factory。这条路径历史上**从来不连教材知识点边**，
    # 于是它生成的题下次仍走不到 T0、还要再烧一次 AI —— 现在两条路径都带 kp_id 连边。
    new_ids, dup_ids = await _persist_curriculum_ai_questions(
        ai_questions, subject=subject, kp_name=kp_name, kp_id=kp_id,
        username=username, now=now)
    for qid in new_ids + dup_ids:
        if qid not in all_question_ids:
            all_question_ids.append(qid)

    # ── 最终检查 ──
    if not all_question_ids:
        logger.error("同步练习生成失败：题库为空且 AI 未能生成任何题目")
        raise HTTPException(status_code=502, detail="无法获取题目，题库中未找到相关题目且 AI 生成失败，请稍后重试或检查 API Key 配置")

    all_question_ids = all_question_ids[:10]
    if len(all_question_ids) < 10:
        logger.error(f"同步练习仅凑到 {len(all_question_ids)} 道题，不足10道")
        raise HTTPException(status_code=502, detail=f"AI 练习必须包含10道题，当前仅生成{len(all_question_ids)}道，请稍后重试")

    # ── 第4步：创建练习任务 + 生成 HTML ──
    title = f"{kp_name} 同步练习"
    # 新建即置顶：课程自动生成的同步练习也排在教师列表最前，不改已有手动顺序
    top_sort = next_top_sort_order_question_db("practice_sessions")
    session_id = q_insert(
        """INSERT INTO practice_sessions
           (title, knowledge_points, creator_username, subject, question_count,
            total_score, target_grade, target_class, target_students, source, status, created_at, updated_at, sort_order)
           VALUES (?,?,?,?,?,?,?,?,?,'smart','active',?,?,?)""",
        (title, kp_name, username, subject,
         len(all_question_ids), len(all_question_ids) * 10,
         "", "", "", now, now, top_sort),
    )

    for i, qid in enumerate(all_question_ids):
        from backend.question_db import execute_insert as q_insert2
        q_insert2(
            "INSERT INTO practice_session_questions (session_id, question_id, sort_order, score) VALUES (?,?,?,?)",
            (session_id, qid, i, 10),
        )
    q_update("UPDATE practice_sessions SET total_score=? WHERE id=?", (len(all_question_ids) * 10, session_id))

    # ── 第5步：读取完整题目信息 + 生成 HTML ──
    placeholders = ",".join("?" for _ in all_question_ids)
    final_questions = q_exec(
        f"""SELECT * FROM question_bank
            WHERE id IN ({placeholders}) AND status='active'
            ORDER BY CASE id {' '.join(f'WHEN ? THEN {i}' for i, _ in enumerate(all_question_ids))} END""",
        tuple(all_question_ids) + tuple(all_question_ids),
    )

    for q in final_questions:
        for field in ["options", "media_placeholders", "media_files"]:
            val = q.get(field)
            if val and isinstance(val, str):
                try:
                    q[field] = json.loads(val)
                except (json.JSONDecodeError, TypeError):
                    q[field] = {} if field == "options" else []
        if q.get("options") is None:
            q["options"] = {}
        if "question_text" in q and "question" not in q:
            q["question"] = q["question_text"]
        if "correct_answer" in q and "answer" not in q:
            q["answer"] = q["correct_answer"]
        if "svg_content" in q and "svg_code" not in q:
            q["svg_code"] = q.get("svg_content") or ""

    if session_id is None:
        raise HTTPException(status_code=500, detail="创建练习任务失败")

    _save_practice_key(kp_id, [q.get("id") for q in final_questions if q.get("id")])  # G3
    html_content = _generate_practice_html({**kp, "name": kp_name}, final_questions, session_id, subject, kp_id)
    from backend.utils import get_account_html_dir
    from backend.config import STORAGE_DIR
    html_dir = get_account_html_dir(username)
    os.makedirs(html_dir, exist_ok=True)
    safe_name = _safe_artifact_name(kp_name)
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    filename = f"{kp_id}_{safe_name}_{ts}_练习.html"
    filepath = os.path.join(html_dir, filename)
    with open(filepath, "w", encoding="utf-8") as f:
        f.write(html_content)
    resource_kind.mark_file(filepath, "course_practice", "rule", username)  # 落盘即定类：知识点练习，答题计分

    rel_path = os.path.relpath(filepath, str(STORAGE_DIR)).replace("\\", "/")
    file_url = f"/api/files/{rel_path}"

    bank_source_count = bank_count
    ai_source_count = len(ai_questions)
    logger.info(f"同步练习生成成功: kp_id={kp_id}, 题库={bank_source_count}, AI补全={ai_source_count}, 总计={len(all_question_ids)}")
    return {
        "file_url": file_url,
        "filename": filename,
        "total": len(all_question_ids),
        "kp_name": kp_name,
        "bank_count": bank_source_count,
        "ai_count": ai_source_count,
        "message": f"同步练习已生成（题库 {bank_source_count} 题 + AI 补全 {ai_source_count} 题，共 {len(all_question_ids)} 题）",
    }


@router.post("/ai-practice/{kp_id}/from-bank")
async def ai_practice_from_bank(kp_id: int, request: Request):
    """[教师] 从题库选取已有题目生成练习"""
    user = get_current_user(request)
    username = user["username"]
    role = user.get("role", 2)
    if role not in (0, 1):
        raise HTTPException(status_code=403, detail="仅教师和管理员可使用")

    body = await request.json()
    question_ids = body.get("question_ids", [])

    # 去重
    seen = set()
    unique_ids = []
    for qid in question_ids:
        if qid not in seen:
            seen.add(qid)
            unique_ids.append(qid)
    question_ids = unique_ids

    if len(question_ids) < 1 or len(question_ids) > 10:
        raise HTTPException(status_code=400, detail="请选择1-10道题")

    # 获取知识点信息
    kp_rows = execute_query(
        """SELECT kp.id, kp.name, kp.description, kp.difficulty,
                  c.name as chapter_name, co.name as course_name, co.subject
           FROM knowledge_points kp
           JOIN chapters c ON c.id = kp.chapter_id
           JOIN courses co ON co.id = c.course_id
           WHERE kp.id = ?""",
        (kp_id,),
    )
    if not kp_rows:
        raise HTTPException(status_code=404, detail="知识点不存在")
    kp = kp_rows[0]

    # 从题库获取题目
    from backend.question_db import execute_query as q_exec, execute_insert as q_insert, execute_update as q_update

    placeholders = ",".join("?" for _ in question_ids)
    questions = q_exec(
        f"""SELECT * FROM question_bank
            WHERE id IN ({placeholders}) AND type='single' AND status='active'
            ORDER BY CASE id {' '.join(f'WHEN ? THEN {i}' for i, _ in enumerate(question_ids))} END""",
        tuple(question_ids) + tuple(question_ids),
    )
    if not questions:
        raise HTTPException(status_code=404, detail="未找到有效题目")

    # 解析 options/media_files JSON
    for q in questions:
        for field in ["options", "media_placeholders", "media_files"]:
            val = q.get(field)
            if val and isinstance(val, str):
                try:
                    q[field] = json.loads(val)
                except (json.JSONDecodeError, TypeError):
                    q[field] = {} if field == "options" else []
        if q.get("options") is None:
            q["options"] = {}

    # 创建练习任务
    from datetime import datetime
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    subject = kp.get("subject") or kp["course_name"] or ""
    title = f"{kp['name']} 练习"
    # 新建即置顶：课程自动生成的同步练习也排在教师列表最前，不改已有手动顺序
    top_sort = next_top_sort_order_question_db("practice_sessions")
    session_id = q_insert(
        """INSERT INTO practice_sessions
           (title, knowledge_points, creator_username, subject, question_count,
            total_score, target_grade, target_class, target_students, source, status, created_at, updated_at, sort_order)
           VALUES (?,?,?,?,?,?,?,?,?,'bank','active',?,?,?)""",
        (title, kp["name"], username, subject,
         len(questions), len(questions) * 10,
         "", "", "", now, now, top_sort),
    )

    # 建立题目关联
    for i, q in enumerate(questions):
        q_insert(
            "INSERT INTO practice_session_questions (session_id, question_id, sort_order, score) VALUES (?,?,?,?)",
            (session_id, q["id"], i, 10),
        )
    q_update("UPDATE practice_sessions SET total_score=? WHERE id=?", (len(questions) * 10, session_id))

    # 生成 HTML 答题页面
    from backend.utils import get_account_html_dir
    from backend.config import STORAGE_DIR

    # 统一字段名（AI生成和题库字段名可能不同）
    for q in questions:
        if "question_text" in q and "question" not in q:
            q["question"] = q["question_text"]
        if "correct_answer" in q and "answer" not in q:
            q["answer"] = q["correct_answer"]
        if "svg_content" in q and "svg_code" not in q:
            q["svg_code"] = q.get("svg_content") or ""

    if session_id is None:
        raise HTTPException(status_code=500, detail="创建练习任务失败")

    _save_practice_key(kp_id, [q.get("id") for q in questions if q.get("id")])  # G3
    html_content = _generate_practice_html(kp, questions, session_id, subject, kp_id)
    html_dir = get_account_html_dir(username)
    os.makedirs(html_dir, exist_ok=True)
    safe_name = _safe_artifact_name(kp["name"])
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    filename = f"{kp_id}_{safe_name}_{ts}_练习.html"
    filepath = os.path.join(html_dir, filename)
    with open(filepath, "w", encoding="utf-8") as f:
        f.write(html_content)
    resource_kind.mark_file(filepath, "course_practice", "rule", username)  # 落盘即定类：知识点练习，答题计分

    rel_path = os.path.relpath(filepath, str(STORAGE_DIR)).replace("\\", "/")
    file_url = f"/api/files/{rel_path}"

    logger.info(f"教师 {username} 从题库生成练习: session_id={session_id}")
    return {
        "session_id": session_id,
        "file_url": file_url,
        "filename": filename,
        "questions": questions,
        "total": len(questions),
        "kp_name": kp["name"],
        "message": f"已从题库选取 {len(questions)} 道题生成练习",
    }


@router.get("/ai-practice/{kp_id}/preview")
async def preview_ai_practice(kp_id: int, request: Request):
    """预览已生成的AI练习HTML页面"""
    user = get_current_user(request)
    username = user["username"]

    # G6: 练习页同理(题目与答案键按知识点共享), 且只允许教师/管理员预览
    if not _can_manage(user):
        raise HTTPException(status_code=403, detail="仅教师和管理员可预览练习")
    from backend.utils import get_account_html_dir
    import glob as _glob
    files = _glob.glob(os.path.join(get_account_html_dir(username), f"{kp_id}_*_练习.html"))
    if not files:
        shared = _find_shared_artifact(kp_id, "_练习.html")
        files = [shared] if shared else []
    if not files:
        raise HTTPException(status_code=404, detail="尚未生成练习，请先使用 AI 生成")
    latest = max(files, key=os.path.getmtime)
    with open(latest, "r", encoding="utf-8") as f:
        content = f.read()

    from fastapi.responses import HTMLResponse
    return HTMLResponse(content=content)


# ═══════════════════════════════════════════════════════════
# AI 练习独立成绩记录（不依赖 practice_sessions）
# ═══════════════════════════════════════════════════════════

class SavePracticeResultRequest(BaseModel):
    """保存练习结果请求"""
    score: int = 0
    total_score: int = 0
    answers: dict[str, Any] = {}


@router.post("/ai-practice/{kp_id}/save-result", summary="保存AI练习成绩（独立存储，仅一次）")
async def save_ai_practice_result(kp_id: int, req: SavePracticeResultRequest, request: Request):
    """保存AI练习的作答成绩（仅一次，含积分奖励）"""
    user = get_current_user(request)
    username = user["username"]

    from backend.question_db import execute_insert, execute_query_one
    import json
    from datetime import datetime

    # ── H3: 前置校验 —— 仅学生、知识点必须存在、课程设了年级时学生须在范围内 ──
    if user.get("role", 2) != 2:
        raise HTTPException(status_code=403, detail="仅学生可提交练习成绩")
    _guard_kp_for_student(user, kp_id)
    # 注意: 本函数局部 import 了 question_db.execute_query_one, 主库查询必须走 execute_query
    _kp_scope_rows = execute_query(
        """SELECT kp.id, co.grade FROM knowledge_points kp
           JOIN chapters ch ON ch.id = kp.chapter_id
           JOIN courses co ON co.id = ch.course_id WHERE kp.id=?""", (kp_id,))
    if not _kp_scope_rows:
        raise HTTPException(status_code=404, detail="知识点不存在")
    _course_grades = _split_grades(_kp_scope_rows[0]["grade"])
    if _course_grades:
        _stu_rows = execute_query("SELECT grade FROM users WHERE username=?", (username,))
        _stu_grade = str((_stu_rows[0] if _stu_rows else {}).get("grade") or "").strip()
        if _stu_grade not in _course_grades:
            raise HTTPException(status_code=403, detail="该课程练习不在你的年级范围内")

    # ── 防重复：已有记录则拒绝 ──
    existing = execute_query_one(
        "SELECT id, score FROM ai_practice_results WHERE kp_id=? AND student_username=?",
        (kp_id, username),
    )
    if existing:
        raise HTTPException(status_code=409, detail="你已作答过此练习，不能重复提交")

    # ── G3: 以服务端为准判分(旧实现完全采信客户端提交的 score/answers.correct_answer) ──
    submitted = req.answers if isinstance(req.answers, dict) else {}
    from backend.question_db import execute_query as q_query
    key_rows = q_query("SELECT question_ids FROM ai_practice_keys WHERE kp_id=?", (kp_id,))
    try:
        graded_ids = [int(x) for x in (json.loads(key_rows[0]["question_ids"]) if key_rows else [])]
    except Exception:
        graded_ids = []
    if not graded_ids:
        # H3: 没有答案键 = 该知识点从未生成过练习 → 拒绝。
        # 旧实现这里采信客户端分数, 可遍历 kp_id 伪造满分刷积分。
        raise HTTPException(status_code=400, detail="该知识点没有可提交的练习")
    ans_map: dict[int, str] = {}
    if graded_ids:
        ph = ",".join("?" * len(graded_ids))
        for r in q_query(
            f"SELECT id, correct_answer, options, type FROM question_bank WHERE id IN ({ph})",
            tuple(graded_ids),
        ):
            # 带上 options/type：历史题里有 correct_answer 写成选项下标('0')的，
            # 必须靠归一化映射回字母，否则学生选 A 会被判错
            ans_map[int(r["id"])] = (
                str(r.get("correct_answer") or "").strip(),
                _opts_of(r.get("options")),
                str(r.get("type") or ""),
            )

    results_list = []
    earned = 0
    for qid in graded_ids:
        raw = submitted.get(str(qid))
        if not isinstance(raw, dict):
            raw = {}
        sa = str(raw.get("student_answer", "") or "").strip()
        ca, ca_opts, ca_type = ans_map.get(qid, ("", None, ""))
        is_ok = answers_equal(sa, ca, ca_opts, ca_type)
        if ca_type == "multiple":
            from backend.answer_norm import score_multiple_choice
            q_earned = score_multiple_choice(sa, ca, ca_opts, 10)
        else:
            q_earned = 10 if is_ok else 0
        earned += q_earned
        results_list.append({
            "question_id": qid, "student_answer": sa, "correct_answer": ca,
            "score": q_earned, "max_score": 10, "is_correct": is_ok,
        })

    if not ans_map:
        # H3: 答案键失效(题目下架/数据异常) → 拒绝, 绝不采信客户端分数
        logger.warning(f"[AI练习] kp_id={kp_id} 答案键失效, 拒绝提交 user={username}")
        raise HTTPException(status_code=409, detail="该练习的答案键已失效，请联系教师重新生成")
    score = earned
    total_score = len(graded_ids) * 10
    # H3: 空提交留审计线索（正常流程允许未答完提交, 但批量空提交是答案探测的特征）
    if not any(str((v.get("student_answer") if isinstance(v, dict) else "") or "").strip()
               for v in submitted.values()):
        logger.warning(f"[AI练习] 空提交 kp_id={kp_id} user={username}")

    # ── 生成评价 ──
    accuracy = round(score / max(total_score, 1) * 100, 1)
    if accuracy >= 90:
        evaluation = "🏆 优秀！掌握情况非常好！"
    elif accuracy >= 80:
        evaluation = "🌟 良好！继续保持！"
    elif accuracy >= 60:
        evaluation = "📖 及格，建议复习错题巩固"
    else:
        evaluation = "💪 需要加强练习，建议回顾知识点后重试"

    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    answers_json = json.dumps(
        {str(x["question_id"]): x for x in results_list} if results_list else req.answers,
        ensure_ascii=False,
    )

    # ── 发放积分奖励 ──
    from backend.reward_engine import award_participation, award_grade

    kp_name_row = execute_query("SELECT name FROM knowledge_points WHERE id=?", (kp_id,))
    kp_title = kp_name_row[0]["name"] if kp_name_row else f"知识点#{kp_id}"

    total_reward = 0
    try:
        # G10: 第 5/7 个位置参数是 teacher_username, 不应填学生自己
        # R-A: 活动类型必须是 course_practice。历史上这里写 practice, 与同步练习
        #      (practice_sessions.id) 共用 activity_id 域 -> 幂等检查互相误判(第二次参与
        #      不加分), 且按活动清理积分流水时会互相误伤。历史流水由 reward_hygiene 归位
        total_reward += award_participation(username, "course_practice", str(kp_id), kp_title)
        total_reward += award_grade(
            username, "course_practice", str(kp_id), score, total_score, kp_title,
        )
    except Exception as e:
        logger.warning(f"积分发放失败 (kp_id={kp_id}): {e}")

    # ── 保存成绩 ──
    execute_insert(
        """INSERT INTO ai_practice_results
           (kp_id, student_username, score, total_score, accuracy, evaluation,
            reward_points, answers, submitted_at)
           VALUES (?,?,?,?,?,?,?,?,?)""",
        # H2: 落库必须是服务端判分结果（旧实现误存 req.score, 学生可伪造成绩入库）
        (kp_id, username, score, total_score, accuracy, evaluation,
         total_reward, answers_json, now),
    )

    # 错题本：课程练习答错的题入库（题号就是判分用的 question_bank 行，可追溯）
    try:
        from backend.api.wrong_book_router import mark_wrong_mastered, record_wrong_answers
        graded_map = {
            str(r["question_id"]): {"is_correct": bool(r.get("is_correct")),
                                    "student_answer": str(r.get("student_answer") or "")}
            for r in results_list if str(r.get("question_id") or "").isdigit()
        }
        wrong_map = {k: v for k, v in graded_map.items() if not v["is_correct"]}
        correct_map = {k: v for k, v in graded_map.items() if v["is_correct"]}
        if wrong_map:
            record_wrong_answers(username, kp_id, wrong_map, source="course_practice")
        if correct_map:
            mark_wrong_mastered(username, correct_map)
    except Exception as e:
        logger.warning(f"[课程练习] 错题本写入失败 kp_id={kp_id} user={username}: {e}")

    logger.info(f"AI 练习成绩已保存: kp_id={kp_id}, username={username}, score={score}/{total_score}, reward={total_reward}")
    # H3: 提交响应不回传正确答案（防 save-result 被当作"答案预言机"）;
    # 答案解析由 my-result 在确认已有作答记录后提供
    return {
        "message": "成绩已记录",
        "score": score,
        "total_score": total_score,
        "accuracy": accuracy,
        "evaluation": evaluation,
        "reward_points": total_reward,
        "results": [{k: v for k, v in r.items() if k != "correct_answer"} for r in results_list],
    }


@router.get("/ai-practice/{kp_id}/my-result", summary="获取我的AI练习历史成绩")
async def get_my_ai_practice_result(kp_id: int, request: Request):
    """获取当前用户在指定知识点上的AI练习历史成绩（独立存储）"""
    user = get_current_user(request)
    username = user["username"]
    _guard_kp_for_student(user, kp_id)

    from backend.question_db import execute_query_one, execute_query as q_query
    import json

    row = execute_query_one(
        "SELECT * FROM ai_practice_results WHERE kp_id=? AND student_username=?",
        (kp_id, username),
    )
    if not row:
        raise HTTPException(status_code=404, detail="暂无作答记录")

    answers_data = row.get("answers", "{}")
    if isinstance(answers_data, str):
        try:
            answers_data = json.loads(answers_data)
        except (json.JSONDecodeError, TypeError):
            answers_data = {}

    all_results = []
    for qid_str, ans in answers_data.items():
        if isinstance(ans, dict):
            all_results.append({
                "question_id": int(qid_str) if qid_str.isdigit() else qid_str,
                "student_answer": ans.get("student_answer", ""),
                "correct_answer": ans.get("correct_answer", ""),
                "score": ans.get("score", 0),
                "max_score": ans.get("max_score", 10),
                "is_correct": ans.get("is_correct", False),
            })

    # H4: 解析不再嵌入练习页（查看源码即泄答案）, 提交后由本端点按题提供
    _qids = [r["question_id"] for r in all_results if isinstance(r["question_id"], int)]
    if _qids:
        _ph = ",".join("?" * len(_qids))
        _expl = {int(r["id"]): (r["explanation"] or "") for r in q_query(
            f"SELECT id, explanation FROM question_bank WHERE id IN ({_ph})", tuple(_qids))}
        for r in all_results:
            r["explanation"] = _expl.get(r["question_id"], "")

    return {
        "result": {
            "score": row["score"],
            "total_score": row["total_score"],
            "accuracy": row["accuracy"],
            "evaluation": row.get("evaluation", ""),
            "reward_points": row.get("reward_points", 0),
            "submitted_at": row["submitted_at"],
            "questions": all_results,
        },
        "allResults": all_results,
    }
