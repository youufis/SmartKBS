"""
用户管理 API 路由
注册 / 更新 / 改密 / 删除 / 查询 / 导入 / 批量删除
"""
import asyncio
import csv
import io
import json
import os
import re
import shutil
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Optional

from fastapi import APIRouter, HTTPException, Query, Request, UploadFile, File
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import BaseModel

from backend.database import execute_query, execute_query_dict, execute_insert_update, execute_batch, get_transaction
from backend.auth import (
    hash_password,
    is_admin,
    is_teacher,
    can_manage_users,
    can_manage_html_files,
    can_import_users,
    increment_token_version,
    remove_active_token_by_username,
)
from backend.api.dependencies import get_current_user
from backend.config import STU_DIR, ROOT_DIR, DATA_DIR
from backend.logger import logger
from backend.permission_service import (
    upsert_grade,
    upsert_class,
    assign_teacher,
    clear_teacher_assignments,
    parse_legacy_teacher_grade_class,
    get_teacher_grades,
    get_teacher_classes,
    get_teacher_subjects,
    is_student_in_teacher_scope,
)
from backend.utils import like_escape

router = APIRouter()


# ── 数据模型 ──

class RegisterRequest(BaseModel):
    username: str
    password: str
    class_val: Optional[str] = ""
    name: Optional[str] = ""
    gender: Optional[int] = 0
    role: Optional[int] = 2  # 默认普通用户
    grade: Optional[str] = ""  # 年级：高一/高二
    subjects: Optional[list[str]] = []  # 教师任教学科


class UpdateUserRequest(BaseModel):
    username: str
    class_val: Optional[str] = ""
    name: Optional[str] = ""
    gender: Optional[int] = 0
    grade: Optional[str] = ""
    subjects: Optional[list[str]] = []  # 教师任教学科



class ChangePasswordRequest(BaseModel):
    username: str
    new_password: str


class BulkDeleteRequest(BaseModel):
    pattern: str
    confirm: bool = False  # 确认删除，防止误操作（false 时只返回匹配预览，绝不删除）
    match_mode: str = "prefix"  # 匹配模式：prefix 前缀 / contains 包含 / exact 精确


class RoleUpdateRequest(BaseModel):
    role: int  # 0=管理员 1=教师 2=普通用户


# ── 辅助函数 ──

def _normalize_class(cls_val: str) -> str:
    """统一班级格式：去除\"班\"后缀，保留纯数字"""
    if not cls_val:
        return ""
    cls_val = str(cls_val).strip()
    return cls_val.replace("班", "")


def _class_display_name(class_id, fallback: str = "") -> str:
    """class_id -> 班级显示名（如「高一1班」）；取不到就用传入的原始值兜底"""
    if class_id:
        rows = execute_query("SELECT display_name FROM classes WHERE id=?", (class_id,))
        if rows and rows[0][0]:
            return rows[0][0]
    return (fallback or "").strip()


def _standardize_gender(gender_value) -> int:
    """标准化性别值"""
    if gender_value is None:
        return 0
    g = str(gender_value).strip()
    if g in ("1", "M", "m", "男"):
        return 1
    return 0


def _standardize_role(role_value) -> int:
    """标准化角色值"""
    if role_value is None:
        return 2
    r = str(role_value).strip()
    if r in ("0", "admin", "管理员"):
        return 0
    if r in ("1", "teacher", "教师"):
        return 1
    return 2


# ── 用户管理权限助手(U-SCOPE) ──

def _caller_role(user: dict) -> int:
    """A2: 中间件已用数据库真值校正过 role, 这里直接采信"""
    return user.get("role", 2)


def _cls_no(v) -> str:
    return str(v if v is not None else "").replace("班", "").strip()


def _teacher_can_assign_class(teacher: str, grade_name: str, class_val: str) -> bool:
    """教师能否在指定年级/班级下建号或改号"""
    grade_name = (grade_name or "").strip()
    if not grade_name:
        return False
    grades = {g["name"]: g["id"] for g in get_teacher_grades(teacher)}
    if grade_name not in grades:
        return False
    allowed = [_cls_no(c["name"]) for c in get_teacher_classes(teacher, grades[grade_name])]
    allowed = [a for a in allowed if a]
    if not allowed:
        return True  # 该年级不限班级
    want = [_cls_no(x) for x in str(class_val or "").replace("，", ",").split("|")[0].split(",") if _cls_no(x)]
    if not want:
        return True
    return all(w in allowed for w in want)


def _assert_can_manage_target(user: dict, target: str, action: str = "管理", *, any_student: bool = False) -> None:
    """教师可以管用户; any_student=True 时任意学生账号都可操作(查看/编辑信息),
    否则仅限自己任教范围内的学生; role!=2 的账号只能由管理员动。
    E-SCOPE(V8.6.1): 应校方要求放开教师查看/编辑全校学生信息(转班、改名等年级组事务);
    删除账号、重置密码仍限定任教范围, 教师/管理员账号仍只有管理员能动。"""
    if _caller_role(user) == 0:
        return
    teacher = user.get("username", "")
    if _caller_role(user) != 1:
        raise HTTPException(status_code=403, detail=f"权限不足：仅管理员或教师可以{action}用户")
    rows = execute_query("SELECT role FROM users WHERE username=?", (target,))
    if not rows:
        raise HTTPException(status_code=404, detail=f"用户 '{target}' 不存在")
    if rows[0][0] != 2:
        raise HTTPException(status_code=403, detail="教师只能管理学生账号，教师与管理员账号请联系管理员")
    if not any_student and not is_student_in_teacher_scope(target, teacher):
        raise HTTPException(status_code=403, detail=f"该学生不在您的任教范围内，无法{action}")


def _teacher_visibility_filter(teacher: str) -> tuple[str, list]:
    """教师可见记录 = 全部用户 (E-SCOPE V8.6.1: 应校方要求放开, 教师需查询/编辑全校学生信息;
    学生调用方在列表/导出入口仍被 403 拦截, 删除/重置密码等敏感操作的任教范围校验
    在 _assert_can_manage_target 保留)"""
    return "1=1", []


def _batch_teacher_subjects(users_roles: list) -> dict:
    """P1: 批量取任教学科（替代逐教师 get_teacher_subjects 的 N+1）。

    users_roles: [(username, role)]；管理员返回全部学科，教师按 teacher_assignments 一次聚合。
    """
    from backend.subject_config import get_subjects
    out: dict = {}
    teachers: list = []
    all_subjects = None
    for u, role in users_roles:
        if role == 0:
            if all_subjects is None:
                all_subjects = get_subjects()
            out[u] = list(all_subjects)
        elif role == 1:
            teachers.append(u)
    if teachers:
        ph = ",".join("?" for _ in teachers)
        rows = execute_query_dict(
            f"SELECT teacher_username, subject FROM teacher_assignments "
            f"WHERE teacher_username IN ({ph}) AND subject!=''",
            tuple(teachers))
        subj_map: dict = {}
        for r in rows:
            lst = subj_map.setdefault(r["teacher_username"], [])
            if r["subject"] not in lst:
                lst.append(r["subject"])
        for u in teachers:
            out[u] = subj_map.get(u, [])
    return out


# ── 批量删除：用户名匹配辅助 ──

_BULK_MATCH_MODES = {"prefix", "contains", "exact"}
_MATCH_MODE_LABELS = {"prefix": "前缀匹配", "contains": "包含匹配", "exact": "精确匹配"}
_DELETE_FROM_RE = re.compile(r"^\s*DELETE\s+FROM\s+([A-Za-z0-9_]+)", re.IGNORECASE)
_main_tables_cache: Optional[frozenset] = None


def _normalize_match_mode(mode: Optional[str]) -> str:
    """规范化匹配模式，未知取值回退为最安全的前缀匹配"""
    m = (mode or "prefix").strip().lower()
    return m if m in _BULK_MATCH_MODES else "prefix"


def _username_condition(pattern: str, match_mode: str) -> tuple[str, tuple]:
    """按匹配模式构造用户名匹配条件与查询参数"""
    if match_mode == "exact":
        return "username = ?", (pattern,)
    if match_mode == "contains":
        return "username LIKE ?", (f"%{pattern}%",)
    return "username LIKE ?", (f"{pattern}%",)


def _find_bulk_delete_targets(pattern: str, match_mode: str) -> tuple[list[str], int]:
    """返回 (可删除用户名列表, 被跳过的管理员账号数量)"""
    cond, cond_params = _username_condition(pattern, match_mode)
    rows = execute_query(f"SELECT username, role FROM users WHERE {cond}", cond_params)
    users = [r[0] for r in rows if r[1] != 0]
    return users, len(rows) - len(users)


def _delete_target_table(sql: str) -> str:
    """取出 DELETE 语句的目标表名（用于跳过不存在的表）"""
    m = _DELETE_FROM_RE.match(sql)
    return m.group(1).lower() if m else ""


def _main_table_names() -> frozenset:
    """主库现有表名集合（进程内缓存，建表仅发生在启动初始化阶段）"""
    global _main_tables_cache
    if _main_tables_cache is None:
        try:
            rows = execute_query("SELECT name FROM sqlite_master WHERE type='table'")
            _main_tables_cache = frozenset(r[0].lower() for r in rows)
        except Exception as e:
            logger.warning(f"读取表名列表失败，跳过表存在性检查: {e}")
            _main_tables_cache = frozenset()
    return _main_tables_cache


# ── 彻底删除用户（数据库 + 文件系统） ──

def _delete_user_completely(username: str):
    """
    彻底删除用户的所有相关数据：
    1. 删除用户文件目录（stu/<username> 或 <username>）
    2. 删除数据库中所有与该用户相关的记录
    """
    # 1. 删除用户文件目录
    user_dir = os.path.join(DATA_DIR, STU_DIR, username)
    alt_dir = os.path.join(DATA_DIR, username)
    for d in [user_dir, alt_dir]:
        if os.path.isdir(d):
            try:
                shutil.rmtree(d)
                logger.info(f"已删除用户目录: {d}")
            except Exception as e:
                logger.warning(f"删除用户目录失败 {d}: {e}")

    # 获取用户姓名（用于清理 scores/rollcall 等以姓名为标识的记录）
    name_rows = execute_query("SELECT name FROM users WHERE username=?", (username,))
    student_name = name_rows[0][0] if name_rows else ""

    # 2. 先获取资源分组ID（用于级联删除分组项）
    group_ids = execute_query(
        "SELECT id FROM resource_groups WHERE username=?", (username,)
    )
    group_id_list = [g[0] for g in group_ids] if group_ids else []

    # 3. 删除数据库中所有与该用户相关的记录（使用事务）
    delete_ops = [
        # 以 username 为直接标识的表
        ("DELETE FROM daily_usage WHERE username=?", (username,)),
        ("DELETE FROM conversations WHERE username=?", (username,)),
        ("DELETE FROM notifications WHERE recipient_username=?", (username,)),
        ("DELETE FROM discussion_members WHERE username=?", (username,)),
        ("DELETE FROM discussion_messages WHERE username=?", (username,)),
        ("DELETE FROM discussion_reports WHERE discussion_id IN (SELECT id FROM discussions WHERE creator_username=?)", (username,)),
        ("DELETE FROM interaction_quiz_answers WHERE student_username=?", (username,)),
        ("DELETE FROM interaction_poll_votes WHERE student_username=?", (username,)),
        ("DELETE FROM interaction_questions WHERE student_username=?", (username,)),
        ("DELETE FROM interaction_question_answers WHERE student_username=?", (username,)),
        ("DELETE FROM learning_progress WHERE student_username=?", (username,)),
        ("DELETE FROM resource_listen_progress WHERE student_username=?", (username,)),
        ("DELETE FROM task_submissions WHERE student_username=?", (username,)),
        ("DELETE FROM task_grades WHERE student_username=?", (username,)),
        ("DELETE FROM practice_attempts WHERE student_username=?", (username,)),
        # 同步练习：教师创建的练习任务
        ("DELETE FROM practice_session_questions WHERE session_id IN (SELECT id FROM practice_sessions WHERE creator_username=?)", (username,)),
        ("DELETE FROM practice_sessions WHERE creator_username=?", (username,)),
        ("DELETE FROM activity_rewards WHERE student_username=?", (username,)),
        ("DELETE FROM student_total_points WHERE student_username=?", (username,)),
        ("DELETE FROM student_titles WHERE student_username=?", (username,)),
        ("DELETE FROM title_upgrade_history WHERE student_username=?", (username,)),
        ("DELETE FROM student_subject_titles WHERE student_username=?", (username,)),
        ("DELETE FROM student_badges WHERE student_username=?", (username,)),
        ("DELETE FROM login_logs WHERE username=?", (username,)),
        # 资源查看日志
        ("DELETE FROM resource_view_logs WHERE student_username=?", (username,)),
        ("DELETE FROM resource_view_logs WHERE owner_username=?", (username,)),
        ("DELETE FROM lesson_list_done WHERE student_username=?", (username,)),
        ("DELETE FROM lesson_item_progress WHERE student_username=?", (username,)),
        # 以 username 为创建者/拥有者的表
        # 先清理共享资源关联的课程绑定
        ("DELETE FROM curriculum_bindings WHERE resource_id IN (SELECT id FROM shared_resources WHERE owner_username=?)", (username,)),
        ("DELETE FROM shared_resources WHERE owner_username=?", (username,)),
        # 先删 task_grades 子表，再删 tasks 父表（顺序不可颠倒）
        ("DELETE FROM task_grades WHERE task_id IN (SELECT id FROM tasks WHERE creator_username=?)", (username,)),
        ("DELETE FROM tasks WHERE creator_username=?", (username,)),
        ("DELETE FROM announcements WHERE creator_username=?", (username,)),
        ("DELETE FROM paper_reviews WHERE teacher_username=?", (username,)),
        ("DELETE FROM interaction_quizzes WHERE creator_username=?", (username,)),
        ("DELETE FROM interaction_polls WHERE creator_username=?", (username,)),
        ("DELETE FROM discussions WHERE creator_username=?", (username,)),
        # 知识闯关（quest）
        ("DELETE FROM quest_question_records WHERE quest_id IN (SELECT id FROM quest_records WHERE student_username=?)", (username,)),
        ("DELETE FROM quest_records WHERE student_username=?", (username,)),
        ("DELETE FROM quest_badge_counts WHERE student_username=?", (username,)),
        ("DELETE FROM quest_wrong_book WHERE student_username=?", (username,)),
        # quest_question_bank 没有 creator_username 列，创建题目时不追踪创建者，故不删除
        # 知识抢答（quick_quiz）
        ("DELETE FROM quick_quiz_answers WHERE student_username=?", (username,)),
        ("DELETE FROM quick_quiz_players WHERE student_username=?", (username,)),
        ("DELETE FROM quick_quiz_rankings WHERE room_id IN (SELECT id FROM quick_quiz_rooms WHERE creator_username=?)", (username,)),
        ("DELETE FROM quick_quiz_questions WHERE room_id IN (SELECT id FROM quick_quiz_rooms WHERE creator_username=?)", (username,)),
        ("DELETE FROM quick_quiz_rooms WHERE creator_username=?", (username,)),
        # 教师相关数据（积分、点名等）
        ("DELETE FROM scores WHERE teacher_username=?", (username,)),
        ("DELETE FROM rollcall_weights WHERE teacher_username=?", (username,)),
        ("DELETE FROM rollcall_meta WHERE teacher_username=?", (username,)),
        ("DELETE FROM rollcall_history WHERE teacher_username=?", (username,)),
        # 学生作为被积分/点名对象（student_name TEXT 匹配，已移至下方条件追加）
        # 自我画像数据
        ("DELETE FROM portrait_likes WHERE portrait_id IN (SELECT id FROM student_portraits WHERE username=?)", (username,)),
        ("DELETE FROM student_portraits WHERE username=?", (username,)),
        # 荣耀殿堂展示墙数据
        ("DELETE FROM showcase_likes WHERE showcase_id IN (SELECT id FROM student_showcase WHERE student_username=?)", (username,)),
        ("DELETE FROM showcase_view_logs WHERE showcase_id IN (SELECT id FROM student_showcase WHERE student_username=?)", (username,)),
        ("DELETE FROM student_showcase WHERE student_username=?", (username,)),
        ("DELETE FROM showcase_likes WHERE username=?", (username,)),
        ("DELETE FROM showcase_view_logs WHERE username=?", (username,)),
        # 学伴数据
        ("DELETE FROM ai_companion_config WHERE username=?", (username,)),
        ("DELETE FROM ai_companion_memory WHERE student_username=?", (username,)),
        ("DELETE FROM ai_companion_push_log WHERE student_username=?", (username,)),
        # 错题本
        ("DELETE FROM wrong_book WHERE student_username=?", (username,)),
        # 每日精选
        ("DELETE FROM discovery_viewed WHERE username=?", (username,)),
        ("DELETE FROM discovery_view_log WHERE username=?", (username,)),
        ("DELETE FROM discovery_favorites WHERE username=?", (username,)),
        ("DELETE FROM discovery_daily_stats WHERE username=?", (username,)),
        ("DELETE FROM discovery_refresh_cards WHERE username=?", (username,)),
        # 热点新闻
        ("DELETE FROM news_view_log WHERE username=?", (username,)),
        ("DELETE FROM news_favorites WHERE username=?", (username,)),
        ("DELETE FROM news_daily_stats WHERE username=?", (username,)),
        # 协作白板：先清理用户在他人房间的痕迹，再删除自己创建的房间
        ("DELETE FROM whiteboard_operations WHERE username=?", (username,)),
        ("DELETE FROM whiteboard_room_members WHERE username=?", (username,)),
        ("DELETE FROM whiteboard_rooms WHERE creator_username=?", (username,)),
        # 讨论组子表（需先于 discussions 删除）
        ("DELETE FROM discussion_groups WHERE discussion_id IN (SELECT id FROM discussions WHERE creator_username=?)", (username,)),
    ]
    # 删除资源分组项
    for gid in group_id_list:
        delete_ops.append(("DELETE FROM resource_group_items WHERE group_id=?", (gid,)))
    delete_ops.append(("DELETE FROM resource_groups WHERE username=?", (username,)))
    # 仅当 student_name 非空时才按姓名匹配删除，避免空字符串误删他人记录
    if student_name:
        delete_ops.append(("DELETE FROM scores WHERE student_name=?", (student_name,)))
        delete_ops.append(("DELETE FROM rollcall_weights WHERE student_name=?", (student_name,)))
        delete_ops.append(("DELETE FROM rollcall_history WHERE student_name=?", (student_name,)))
    # 抽人共用引擎的数据（点名/抽问/闯关同一份）：权重行、本轮占用、台账行
    try:
        from backend import pick_engine
        pick_engine.purge_student(username)
    except Exception as e:
        logger.warning(f"清理抽人共享数据失败 username={username}: {e}")
    # 教师任教关系
    delete_ops.append(("DELETE FROM teacher_assignments WHERE teacher_username=?", (username,)))
    # 最后删除用户本身
    delete_ops.append(("DELETE FROM users WHERE username=?", (username,)))

    # 先按表存在性过滤（老版本库可能缺表），再放进单个事务一次性提交。
    # 原来每条语句单独开连接提交，删除上千个用户时会慢几十倍。
    existing_tables = _main_table_names()
    ops = []
    for sql, params in delete_ops:
        table = _delete_target_table(sql)
        if existing_tables and table and table not in existing_tables:
            logger.debug(f"表不存在，跳过删除: {table}")
            continue
        ops.append((sql, params))

    try:
        execute_batch(ops)
    except Exception as bulk_err:
        # 整体事务失败（例如列不存在）时回退为逐条执行，尽量把数据删干净
        logger.warning(f"批量删除事务失败，回退逐条执行: {bulk_err}")
        for sql, params in ops:
            try:
                execute_batch([(sql, params)])
            except Exception as e:
                logger.warning(f"删除操作跳过（表或列不存在）: {sql[:80]}... - {e}")

    # 4. 删除 questions.db 中的考试、练习、题库等记录（共用一个连接和一个事务）
    try:
        from backend.question_db import get_connection as q_get_connection

        q_ops = [
            ("DELETE FROM exam_attempts WHERE student_username=?", (username,)),
            ("DELETE FROM code_submissions WHERE student_username=?", (username,)),
            # 教师创建的代码题（先删关联的测试用例和运行记录）
            ("DELETE FROM code_test_cases WHERE problem_id IN (SELECT id FROM code_problems WHERE creator_username=?)", (username,)),
            ("DELETE FROM code_runs WHERE problem_id IN (SELECT id FROM code_problems WHERE creator_username=?)", (username,)),
            ("DELETE FROM code_problems WHERE creator_username=?", (username,)),
            ("DELETE FROM ai_practice_results WHERE student_username=?", (username,)),
            # 教师创建的考试（先删关联的 exam_questions）
            ("DELETE FROM exam_questions WHERE exam_id IN (SELECT id FROM exams WHERE creator_username=?)", (username,)),
            ("DELETE FROM exams WHERE creator_username=?", (username,)),
            # 教师创建的题库题目
            ("DELETE FROM question_bank WHERE creator_username=?", (username,)),
            # 教师创建的同步练习（先删关联题目，再删练习记录）
            ("DELETE FROM practice_session_questions WHERE session_id IN (SELECT id FROM practice_sessions WHERE creator_username=?)", (username,)),
            ("DELETE FROM practice_attempts WHERE session_id IN (SELECT id FROM practice_sessions WHERE creator_username=?)", (username,)),
            ("DELETE FROM practice_sessions WHERE creator_username=?", (username,)),
            # 学生答题记录（与教师创建的练习独立）
            ("DELETE FROM practice_attempts WHERE student_username=?", (username,)),
        ]
        with q_get_connection() as q_conn:
            q_cur = q_conn.cursor()
            q_tables = frozenset(
                r[0].lower()
                for r in q_cur.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
            )
            for sql, params in q_ops:
                table = _delete_target_table(sql)
                if q_tables and table and table not in q_tables:
                    continue
                try:
                    q_cur.execute(sql, params)
                except Exception as e:
                    logger.warning(f"questions.db 删除跳过: {sql[:60]}... - {e}")
            q_conn.commit()
    except Exception as e:
        logger.warning(f"删除 questions.db 记录失败: {e}")

    logger.info(f"用户 '{username}' 的所有数据库记录已清除")


# ── API 端点 ──

@router.post("/register")
def register_user(req: RegisterRequest, request: Request):
    """注册新用户（管理员和教师均可）"""
    current_user = get_current_user(request)
    if not can_manage_users(current_user["username"]) and not is_teacher(current_user["username"]):
        raise HTTPException(status_code=403, detail="权限不足：仅管理员或教师可以注册用户")

    username = req.username.strip()
    password = req.password.strip()

    if not username or not password:
        raise HTTPException(status_code=400, detail="用户名和密码不能为空")
    from backend.api.config_router import get_config_value
    _min_len = int(get_config_value("USER_PASSWORD_MIN_LENGTH", 6) or 6)
    if len(password) < _min_len:
        raise HTTPException(status_code=400, detail=f"密码长度不能少于 {_min_len} 位")

    # 检查用户是否已存在
    existing = execute_query("SELECT username FROM users WHERE username=?", (username,))
    if existing:
        raise HTTPException(status_code=400, detail=f"用户 '{username}' 已存在")

    hashed = hash_password(password)
    gender_num = _standardize_gender(req.gender)
    role_num = _standardize_role(req.role)

    # U-SCOPE: 教师可建号, 但只能建自己任教范围内的学生, 且不能造出教师/管理员
    if _caller_role(current_user) != 0:
        if role_num != 2:
            raise HTTPException(status_code=403, detail="教师只能创建学生账号，创建教师/管理员请联系管理员")
        if not _teacher_can_assign_class(current_user["username"], req.grade or "", req.class_val or ""):
            raise HTTPException(status_code=403, detail="只能在本人任教范围内的年级班级建号")

    try:
        # 解析年级/班级 ID
        grade_id = None
        class_id = None
        grade_val = req.grade or ""
        class_val = _normalize_class(req.class_val or "")

        if grade_val and role_num == 2:  # 学生：单个年级 + 单个班级
            grade_id = upsert_grade(grade_val.strip())
            if class_val:
                cls_name = class_val.strip()
                if "班" not in cls_name:
                    cls_name = f"{cls_name}班"
                class_id = upsert_class(grade_id, cls_name)

        execute_insert_update(
            "INSERT INTO users (username, password, class, name, gender, role, grade, grade_id, class_id) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (username, hashed, class_val, req.name, gender_num, role_num, grade_val, grade_id, class_id),
        )

        # 教师：解析多年级多班级并写入 teacher_assignments
        if role_num == 1 and grade_val:
            subj_list = req.subjects or []
            gcm = parse_legacy_teacher_grade_class(grade_val, class_val)
            for g_name, cls_names in gcm.items():
                gid = upsert_grade(g_name)
                assert gid is not None
                for subj in subj_list:
                    if not cls_names:
                        assign_teacher(username, gid, None, subj)  # type: ignore[arg-type]
                    else:
                        for cn in cls_names:
                            if "班" not in cn:
                                cn = f"{cn}班"
                            cid = upsert_class(gid, cn)
                            assign_teacher(username, gid, cid, subj)

        logger.info(f"用户注册成功: {username}")
        return {"message": f"用户 '{username}' 注册成功"}
    except Exception as e:
        logger.error(f"用户注册失败: {e}")
        raise HTTPException(status_code=500, detail="注册失败，请稍后重试或联系管理员")


@router.put("/update")
def update_user_info(req: UpdateUserRequest, request: Request):
    """更新用户信息（管理员和教师均可）"""
    current_user = get_current_user(request)
    username = req.username.strip()
    if not username:
        raise HTTPException(status_code=400, detail="用户名不能为空")

    existing = execute_query(
        "SELECT username, role, grade, class, grade_id, class_id FROM users WHERE username=?",
        (username,)
    )
    if not existing:
        raise HTTPException(status_code=404, detail=f"用户 '{username}' 不存在")

    # U-SCOPE: 管理员不限; 教师可改自己(仅限姓名/性别, 任教范围不得自改)或自己范围内的学生
    if _caller_role(current_user) == 1 and username == current_user["username"]:
        old_grade = existing[0][2] or ""
        old_class = str(existing[0][3] or "")
        # 只有请求里显式带了这两个字段才谈"改任教范围"; 没带=保持原值, 不该误判
        wants_grade = "grade" in req.model_fields_set
        wants_class = "class_val" in req.model_fields_set
        if ((wants_grade and (req.grade or "") != old_grade)
                or (wants_class and _normalize_class(req.class_val or "") != _normalize_class(old_class))):
            raise HTTPException(status_code=403, detail="任教范围只能由管理员调整")
    else:
        _assert_can_manage_target(current_user, username, "更新", any_student=True)

    # PATCH 语义(重要): 只更新请求里**显式给出**的字段, 其余保持库中原值。
    # 旧实现把缺失字段按 Pydantic 默认值(""/0)写入 —— 实测"只改姓名"会把学生的
    # 年级/班级清空、grade_id/class_id 置 NULL、性别从男变女, 该生随即从教师的
    # 所有活动范围(积分/点名/展示卡/可见性)中消失。
    provided = req.model_fields_set
    _cur_row = execute_query("SELECT name, gender FROM users WHERE username=?", (username,))
    cur_name = (_cur_row[0][0] or "") if _cur_row else ""
    cur_gender = _cur_row[0][1] if _cur_row else 0

    gender_num = _standardize_gender(req.gender) if "gender" in provided else (cur_gender or 0)
    class_val = _normalize_class(req.class_val or "") if "class_val" in provided else _normalize_class(str(existing[0][3] or ""))
    grade_val = (req.grade or "") if "grade" in provided else (existing[0][2] or "")
    name_val = (req.name or "") if "name" in provided else cur_name
    role_rows = execute_query("SELECT role FROM users WHERE username=?", (username,))
    role_num = role_rows[0][0] if role_rows else 2

    try:
        # 解析新 FK 值
        grade_id = None
        class_id = None
        if grade_val and role_num == 2:  # 学生
            grade_id = upsert_grade(grade_val.strip())
            if class_val:
                cls_name = class_val
                if "班" not in cls_name:
                    cls_name = f"{cls_name}班"
                class_id = upsert_class(grade_id, cls_name)

        execute_insert_update(
            "UPDATE users SET class=?, name=?, gender=?, grade=?, grade_id=?, class_id=? WHERE username=?",
            (class_val, name_val, gender_num, grade_val, grade_id, class_id, username),
        )

        # S-SYNC: 学生改名/转班时，把以"姓名"为键的积分与点名数据一并搬走。
        # scores / rollcall_history / rollcall_weights 的键是 (teacher, grade, class_name, student_name)，
        # 名字或班级一变，旧行就成了孤儿：名单按 users 渲染 → 查不到旧键 → 该生积分显示 0
        # （实测过），点名权重也留给了"查无此人"。这里按旧的三元组精确匹配再写新值，
        # 同年级同名的另一个班学生不会被误伤。
        old_gid, old_cid = existing[0][4], existing[0][5]
        if role_num == 2:
            old_grade_d = existing[0][2] or ""
            old_class_d = _class_display_name(old_cid, str(existing[0][3] or ""))
            new_grade_d = grade_val
            new_class_d = _class_display_name(class_id, class_val)
            if cur_name != name_val or old_grade_d != new_grade_d or old_class_d != new_class_d:
                try:
                    # 共享权重按学号建键，改名/转班后把班级与姓名快照一起搬走，
                    # 否则新班查不到这行 → 该生又变成"从没被抽过"的初始权重
                    if old_class_d != new_class_d or cur_name != name_val:
                        execute_insert_update(
                            "UPDATE pick_state SET student_name=?, grade=?, class_name=?,"
                            " updated_at=datetime('now','localtime') WHERE student_username=?",
                            (name_val, new_grade_d, new_class_d, username),
                        )
                    for table in ("scores", "rollcall_history", "rollcall_weights"):
                        execute_insert_update(
                            f"UPDATE {table} SET student_name=?, grade=?, grade_id=?, class_name=?, class_id=? "
                            "WHERE student_name=? AND grade=? AND class_name=?",
                            (name_val, new_grade_d, grade_id, new_class_d, class_id,
                             cur_name, old_grade_d, old_class_d),
                        )
                        if old_gid is not None or old_cid is not None:
                            # 兜底：班级显示名对不上的历史行，按 FK 再匹配一次
                            execute_insert_update(
                                f"UPDATE {table} SET student_name=?, grade=?, grade_id=?, class_name=?, class_id=? "
                                "WHERE student_name=? AND grade_id IS ? AND class_id IS ?",
                                (name_val, new_grade_d, grade_id, new_class_d, class_id,
                                 cur_name, old_gid, old_cid),
                            )
                    logger.info(f"学生改名/转班已同步积分与点名数据: {username} -> {name_val}/{new_class_d}")
                except Exception as exc:
                    # 用户资料已经写成功，同步失败不该把这次更新判成失败，但必须留痕
                    logger.warning(f"同步积分/点名数据失败（用户信息已更新）: {exc}")

        # 教师：重建 teacher_assignments
        # U5: 旧实现"先清空, 再仅按请求里的 subjects 重建", 于是任何不带 subjects 字段的
        #     局部更新都会把该教师的任教范围整体清空(实测一次即让一位教师失去全部 13 条授权),
        #     表现为他在积分/资源/点名/展示卡等所有模块里突然看不到自己的学生。
        if role_num == 1 and grade_val:
            subj_list = req.subjects if req.subjects else list(get_teacher_subjects(username) or [])
            gcm = parse_legacy_teacher_grade_class(grade_val, class_val)
            pending: list[tuple] = []
            for g_name, cls_names in gcm.items():
                gid = upsert_grade(g_name)
                if gid is None:
                    continue
                for subj in (subj_list or [None]):
                    if not cls_names:
                        pending.append((gid, None, subj))
                    else:
                        for cn in cls_names:
                            if "班" not in cn:
                                cn = f"{cn}班"
                            pending.append((gid, upsert_class(gid, cn), subj))
            if not pending:
                raise HTTPException(status_code=400, detail="任教范围解析为空，已保留原有任教范围")
            clear_teacher_assignments(username)
            for gid, cid, subj in pending:
                assign_teacher(username, gid, cid, subj)  # type: ignore[arg-type]

        logger.info(f"用户信息已更新: {username}")
        return {"message": f"用户 '{username}' 信息已更新"}
    except Exception as e:
        logger.error(f"更新用户信息失败: {e}")
        raise HTTPException(status_code=500, detail=f"更新失败: {str(e)}")


@router.put("/password")
def change_password(req: ChangePasswordRequest, request: Request):
    """修改密码（管理员可改任何用户；教师可重置任教范围内学生的密码；普通用户仅改自己）"""
    current_user = get_current_user(request)
    current_username = current_user["username"]

    username = req.username.strip()
    new_password = req.new_password.strip()

    if not username or not new_password:
        raise HTTPException(status_code=400, detail="用户名和新密码不能为空")
    from backend.api.config_router import get_config_value
    _min_len = int(get_config_value("USER_PASSWORD_MIN_LENGTH", 6) or 6)
    if len(new_password) < _min_len:
        raise HTTPException(status_code=400, detail=f"密码长度不能少于 {_min_len} 位")

    # U-PWD: 以角色判定管理员(旧实现把管理员用户名写死成 "root", 换部署即失效)
    is_admin_caller = _caller_role(current_user) == 0
    changed_other = username != current_username
    if changed_other and not is_admin_caller:
        # U-PWD-TEACHER: 教师可为任教范围内的学生重置密码; 越范围/改教师账号/学生越权均在此拦下
        _assert_can_manage_target(current_user, username, "重置密码")

    hashed = hash_password(new_password)

    try:
        execute_insert_update(
            "UPDATE users SET password=? WHERE username=?",
            (hashed, username),
        )
        # U-PWD: 代改他人密码后(管理员或教师), 让对方已有的会话立即失效(自己改密则不断线, 避免正在用的窗口被踢)
        if changed_other:
            increment_token_version(username)
            remove_active_token_by_username(username)
        logger.info(f"密码已修改: {username}")
        return {"message": f"用户 '{username}' 密码已修改"}
    except Exception as e:
        logger.error(f"修改密码失败: {e}")
        raise HTTPException(status_code=500, detail="修改密码失败，请稍后重试或联系管理员")


@router.delete("/{username}")
def delete_user(username: str, request: Request):
    """彻底删除用户及其所有相关数据（管理员和教师均可）"""
    current_user = get_current_user(request)

    # 禁止删除任何管理员账号（role=0）
    rows = execute_query("SELECT username, role FROM users WHERE username=?", (username,))
    if not rows:
        raise HTTPException(status_code=404, detail=f"用户 '{username}' 不存在")
    if rows[0][1] == 0:
        raise HTTPException(status_code=400, detail="不能删除管理员账号")
    if username == current_user.get("username"):
        raise HTTPException(status_code=400, detail="不能删除自己的账号")
    # U-SCOPE: 管理员可删任何非管理员账号; 教师只能删自己任教范围内的学生
    _assert_can_manage_target(current_user, username, "删除")

    try:
        remove_active_token_by_username(username)
        _delete_user_completely(username)
        logger.info(f"用户已彻底删除: {username}")
        return {"message": f"用户 '{username}' 已彻底删除"}
    except Exception as e:
        logger.error(f"删除用户失败: {e}")
        raise HTTPException(status_code=500, detail=f"删除失败: {str(e)}")


@router.get("/export")
def export_users(request: Request, keyword: Optional[str] = None,
                 status: Optional[str] = Query(None, description="学生状态：active=在校 graduated=毕业归档"),
                 graduated_year: Optional[str] = Query(None, description="按毕业届筛选，空串=无届标记")):
    """导出用户为 CSV 文件（可按毕业归档届别导出，供「导出该届毕业生」用）"""
    current_user = get_current_user(request)
    if _caller_role(current_user) == 2:
        raise HTTPException(status_code=403, detail="权限不足：仅管理员或教师可以导出用户")

    conds, params = [], []
    if status == "graduated":
        conds.append("IFNULL(status,'active')='graduated'")
    elif status == "active":
        conds.append("IFNULL(status,'active')='active'")
    if graduated_year is not None:
        conds.append("IFNULL(graduated_year,'')=?")
        params.append(graduated_year.strip())
    if keyword and keyword.strip():
        kw = f"%{like_escape(keyword.strip())}%"
        conds.append("(username LIKE ? ESCAPE '\\' OR name LIKE ? ESCAPE '\\')")
        params.extend([kw, kw])
    if _caller_role(current_user) == 1:
        # U-SCOPE: 教师导出同样限定在任教范围内(同事目录一并保留, 便于分享对象选择)
        scope_sql, scope_params = _teacher_visibility_filter(current_user["username"])
        conds.append("(" + scope_sql + ")")
        params.extend(scope_params)
    where = " WHERE " + " AND ".join(conds) if conds else ""
    rows = execute_query(
        "SELECT username, class, name, gender, role, grade, IFNULL(graduated_year,''), "
        "IFNULL(status,'active') FROM users" + where + " ORDER BY username",
        tuple(params),
    )

    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(["用户名", "姓名", "性别", "角色", "年级", "班级", "任教学科", "状态", "毕业年份"])

    # P1: 学科批量; M1: 复用 export_router 的公式注入净化
    from backend.api.export_router import _safe_cell
    subjects_map = _batch_teacher_subjects([(r[0], r[4]) for r in rows if r[4] in (0, 1)])
    for username, class_val, name_val, gender_val, role_val, grade_val, grad_year_val, status_val in rows:
        role_name = {0: "管理员", 1: "教师", 2: "普通用户"}.get(role_val, "普通用户")
        gender_name = "男" if gender_val == 1 else "女" if gender_val == 0 else ""
        subjects_str = ""
        if role_val in (0, 1):
            if role_val == 0:
                subjects_str = "全部学科"
            else:
                subjects = subjects_map.get(username, [])
                if subjects:
                    subjects_str = "、".join(subjects)
        writer.writerow([_safe_cell(v) for v in
                         [username, name_val or "", gender_name, role_name, grade_val or "", class_val or "",
                          subjects_str,
                          "毕业归档" if status_val == "graduated" else "在校",
                          grad_year_val or ""]])

    csv_bytes = output.getvalue().encode('utf-8-sig')
    output.close()

    return StreamingResponse(
        iter([csv_bytes]),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": "attachment; filename=users_export.csv"},
    )


def _caller_scope(current_user: dict) -> tuple[str, list]:
    """调用方的可见范围条件（管理员不限；教师按 _teacher_visibility_filter）"""
    if _caller_role(current_user) == 1:
        return _teacher_visibility_filter(current_user["username"])
    return "1=1", []


@router.get("/stats", summary="用户概览统计(角色/状态/年级/班级分布)")
def user_stats(request: Request):
    """台账顶部统计条与筛选下拉的数据源。

    一次聚合返回：总数、按角色、在校/毕业、年级分布、有学生的班级列表。
    不再让前端把全校用户拉下来自己数 —— 1410 个账号的列表页不该为了 4 个数字付全量传输的代价。
    """
    current_user = get_current_user(request)
    if _caller_role(current_user) == 2:
        raise HTTPException(status_code=403, detail="权限不足：仅管理员或教师可以查看用户统计")
    where, params = _caller_scope(current_user)
    p = tuple(params)

    role_status = execute_query(
        f"SELECT role, IFNULL(status,'active'), COUNT(*) FROM users WHERE {where} "
        "GROUP BY role, IFNULL(status,'active')", p)
    by_role = {0: 0, 1: 0, 2: 0}
    active_students = 0
    graduated = 0
    for role_val, st_val, cnt in role_status:
        if role_val in by_role:
            by_role[role_val] += cnt
        if st_val == "graduated":
            graduated += cnt
        elif role_val == 2:
            active_students += cnt

    # V9.4 毕业归档按届分布：毕业生逐年累积，只有一个总数就无法回答「2026 届还剩多少账号」
    graduated_by_year = [
        {"graduated_year": y or "", "count": cnt}
        for y, cnt in execute_query(
            f"SELECT graduated_year, COUNT(*) FROM users WHERE {where} AND role=2 "
            "AND IFNULL(status,'active')='graduated' "
            "GROUP BY graduated_year ORDER BY graduated_year DESC", p)
    ]

    grades = [
        {"grade": g, "count": c} for g, c in execute_query(
            f"SELECT grade, COUNT(*) FROM users WHERE {where} AND role=2 "
            "AND IFNULL(status,'active')='active' AND IFNULL(grade,'')<>'' "
            "GROUP BY grade ORDER BY grade", p)
    ]
    classes = [
        {"class_id": cid, "grade": gname, "display_name": disp, "students": cnt}
        for cid, gname, disp, cnt in execute_query(
            "SELECT c.id, g.name, IFNULL(c.display_name, c.name), COUNT(u.username) "
            "FROM classes c JOIN grades g ON g.id = c.grade_id "
            "LEFT JOIN users u ON u.class_id = c.id AND u.role = 2 "
            "AND IFNULL(u.status,'active')='active' "
            "GROUP BY c.id, g.name, c.display_name ORDER BY g.sort_order, c.sort_order, c.id")
        if cnt > 0
    ]
    return {
        "total": sum(by_role.values()),
        "admins": by_role[0],
        "teachers": by_role[1],
        "students": by_role[2],
        "active_students": active_students,
        "graduated": graduated,
        "graduated_by_year": graduated_by_year,
        "grades": grades,
        "classes": classes,
    }


@router.patch("/{username}/role", summary="修改用户角色(仅管理员)")
def update_user_role(username: str, req: RoleUpdateRequest, request: Request):
    """角色变更单独走一个窄接口。

    旧实现把「角色」画成编辑表单里的单选，但 PUT /update 的 SQL 根本没有 role 列，
    管理员改完会收到「已更新」而实际没变 —— 界面在说谎。这里补上真实写入。
    """
    current_user = get_current_user(request)
    if _caller_role(current_user) != 0:
        raise HTTPException(status_code=403, detail="权限不足：仅管理员可以修改角色")
    if req.role not in (0, 1, 2):
        raise HTTPException(status_code=400, detail="角色取值非法（0=管理员 1=教师 2=普通用户）")

    rows = execute_query("SELECT role, name FROM users WHERE username=?", (username,))
    if not rows:
        raise HTTPException(status_code=404, detail=f"用户 '{username}' 不存在")
    old_role, name_val = rows[0][0], rows[0][1]
    if old_role == req.role:
        return {"message": "角色未变更", "role": req.role, "changed": False}

    # 不允许把系统里最后一个管理员降级，否则没人能再进用户管理
    if old_role == 0:
        admin_count = execute_query("SELECT COUNT(*) FROM users WHERE role=0")[0][0]
        if admin_count <= 1:
            raise HTTPException(status_code=400, detail="这是系统里唯一的管理员账号，不能降级")

    execute_insert_update("UPDATE users SET role=? WHERE username=?", (req.role, username))
    # 教师降为学生/管理员时清空任教安排，否则 teacher_assignments 里会留下悬空授权
    if old_role == 1 and req.role != 1:
        try:
            clear_teacher_assignments(username)
        except Exception as exc:
            logger.warning(f"角色变更后清理任教安排失败（角色已更新）: {username} - {exc}")
    logger.info(f"管理员 {current_user['username']} 修改角色: {username}({name_val}) {old_role} -> {req.role}")
    label = {0: "管理员", 1: "教师", 2: "普通用户"}[req.role]
    return {"message": f"账号 '{username}' 的角色已改为{label}", "role": req.role, "changed": True}


@router.get("/{username}")
def get_user_info(username: str, request: Request):
    """查询用户信息(E-SCOPE: 本人或管理员不限; 教师可查看全部学生, 教师/管理员账号仍受限)"""
    current_user = get_current_user(request)
    if _caller_role(current_user) != 0 and username != current_user.get("username", ""):
        _assert_can_manage_target(current_user, username, "查看", any_student=True)

    rows = execute_query(
        "SELECT username, class, name, gender, role, grade, IFNULL(status,'active'), "
        "IFNULL(graduated_year,''), IFNULL(graduated_at,'') FROM users WHERE username=?",
        (username,),
    )
    if not rows:
        raise HTTPException(status_code=404, detail=f"用户 '{username}' 不存在")

    username, class_val, name_val, gender_val, role_val, grade_val, status_val, grad_year, grad_at = rows[0]
    role_name = {0: "管理员", 1: "教师", 2: "普通用户"}.get(role_val, "普通用户")
    gender_name = "男" if gender_val == 1 else "女" if gender_val == 0 else ""

    # 获取教师/管理员的任教学科
    subjects = []
    if role_val in (0, 1):
        from backend.permission_service import get_teacher_subjects
        subjects = get_teacher_subjects(username)

    return {
        "username": username,
        "class": class_val,
        "name": name_val,
        "gender": gender_name,
        "role": role_val,
        "role_name": role_name,
        "grade": grade_val or "",
        "subjects": subjects,
        "status": status_val,
        "graduated_year": grad_year,
        "graduated_at": grad_at,
    }


@router.post("/{username}/restore")
def restore_graduated_user(username: str, request: Request):
    """恢复毕业归档账号（仅管理员）：状态回到在校，恢复登录能力。

    归档只关登录入口、不动任何数据，因此恢复同样轻量。
    """
    current_user = get_current_user(request)
    if _caller_role(current_user) != 0:
        raise HTTPException(status_code=403, detail="权限不足：仅管理员可以恢复毕业账号")
    rows = execute_query(
        "SELECT role, IFNULL(status,'active'), name FROM users WHERE username=?", (username,))
    if not rows:
        raise HTTPException(status_code=404, detail="用户不存在")
    role_val, st_val, name_val = rows[0]
    if role_val != 2:
        raise HTTPException(status_code=400, detail="仅学生账号存在毕业归档状态")
    if st_val != "graduated":
        raise HTTPException(status_code=400, detail=f"账号 '{username}' 当前不是毕业归档状态")
    execute_insert_update(
        "UPDATE users SET status='active', graduated_year=NULL, graduated_at=NULL, "
        "graduation_run_id=NULL WHERE username=?", (username,))
    logger.info(f"管理员 {current_user['username']} 恢复毕业账号: {username}({name_val})")
    return {"message": f"账号 '{username}' 已恢复为在校状态"}


class GraduatedRestoreRequest(BaseModel):
    graduated_year: Optional[str] = None      # 按届恢复
    usernames: Optional[list[str]] = None     # 按勾选账号恢复
    confirm: bool = False


@router.post("/graduated/restore-bulk", summary="按届批量恢复毕业归档账号（仅管理员）")
def restore_graduated_bulk(req: GraduatedRestoreRequest, request: Request):
    """毕业归档页签的批量恢复：按届（graduated_year）或按勾选账号。

    归档只关登录入口、不动数据，因此恢复同样轻量。
    路径两段式，避免被 POST /{username}/restore 遮蔽。
    """
    current_user = get_current_user(request)
    _assert_admin_role(current_user, "批量恢复毕业账号")
    if not req.confirm:
        raise HTTPException(status_code=400, detail="请先确认批量恢复（confirm=true）")

    names = [str(u).strip() for u in (req.usernames or []) if str(u).strip()]
    year = (req.graduated_year or "").strip()
    if names:
        ph = ",".join(["?"] * len(names))
        rows = execute_query(
            f"SELECT username FROM users WHERE role=2 AND IFNULL(status,'active')='graduated' "
            f"AND username IN ({ph})", tuple(names))
    elif req.graduated_year is not None:
        rows = execute_query(
            "SELECT username FROM users WHERE role=2 AND IFNULL(status,'active')='graduated' "
            "AND IFNULL(graduated_year,'')=?", (year,))
    else:
        raise HTTPException(status_code=400, detail="请指定届别（graduated_year）或要恢复的账号（usernames）")

    targets = [r[0] for r in rows]
    if not targets:
        return {"message": "没有需要恢复的毕业归档账号", "restored": 0,
                "requested": len(names) if names else 0}
    ph = ",".join(["?"] * len(targets))
    execute_insert_update(
        f"UPDATE users SET status='active', graduated_year=NULL, graduated_at=NULL, "
        f"graduation_run_id=NULL WHERE username IN ({ph})", tuple(targets))
    label = f"{year} 届" if (req.graduated_year is not None and year) else f"{len(targets)} 个勾选账号"
    logger.info(f"管理员 {current_user['username']} 批量恢复毕业账号({label}): {len(targets)} 个")
    return {"message": f"已恢复 {len(targets)} 个毕业归档账号（{label}）",
            "restored": len(targets), "requested": len(names) if names else None}


@router.get("")
def get_all_users(
    request: Request,
    keyword: Optional[str] = None,
    status: Optional[str] = Query(None, description="学生状态：空=仅在校生，graduated=仅毕业归档，all=全部"),
    graduated_year: Optional[str] = Query(None, description="按毕业届筛选（如 2026）；空串=无届标记的归档生"),
    grade: Optional[str] = Query(None, description="年级精确筛选，如 高一"),
    class_id: Optional[int] = Query(None, description="班级 ID 筛选（classes.id）"),
    role: Optional[int] = Query(None, ge=0, le=2, description="角色筛选：0=管理员 1=教师 2=学生"),
    page: int = Query(0, ge=0, description="0 表示不分页(默认, 兼容旧前端); >0 时按分页返回"),
    page_size: int = Query(200, ge=1, le=500, description="分页大小, 上限 500"),
):
    """查看所有用户，支持按用户名/姓名模糊搜索

    U-SCOPE: 学生不再可见(旧实现只需登录即可导出全校 1410 个账号的姓名/班级/年级/角色);
    教师仅能看到同事目录 + 自己任教范围内的学生; 管理员不限。

    分页时 total 走独立 COUNT：旧实现返回 len(users)，分页后那个数字只是"本页条数"，
    前端拿它算总页数会永远只有 1 页。
    """
    current_user = get_current_user(request)
    caller_role = _caller_role(current_user)
    if caller_role == 2:
        raise HTTPException(status_code=403, detail="权限不足：仅管理员或教师可以查看用户列表")

    conds: list[str] = []
    params: list = []
    if keyword and keyword.strip():
        kw = f"%{like_escape(keyword.strip())}%"
        conds.append("(username LIKE ? ESCAPE '\\' OR name LIKE ? ESCAPE '\\')")
        params.extend([kw, kw])
    # V6.9 毕业归档：默认列表只呈现在校生；毕业生需显式 status=graduated/all
    if status == "graduated":
        conds.append("IFNULL(status,'active')='graduated'")
    elif status != "all":
        conds.append("IFNULL(status,'active')='active'")
    if graduated_year is not None:
        conds.append("IFNULL(graduated_year,'')=?")
        params.append(graduated_year.strip())
    if grade and grade.strip():
        conds.append("grade = ?")
        params.append(grade.strip())
    if class_id:
        conds.append("class_id = ?")
        params.append(int(class_id))
    if role is not None:
        conds.append("role = ?")
        params.append(int(role))
    if caller_role == 1:
        scope_sql, scope_params = _teacher_visibility_filter(current_user["username"])
        conds.append("(" + scope_sql + ")")
        params.extend(scope_params)
    where = " WHERE " + " AND ".join(conds) if conds else ""
    base_sql = ("SELECT username, class, name, gender, role, grade, IFNULL(status,'active'), "
                "IFNULL(graduated_year,''), IFNULL(graduated_at,'') FROM users"
                + where + " ORDER BY "
                + ("IFNULL(graduated_year,'') DESC, username" if status == "graduated" else "username"))

    if page > 0:
        total = execute_query("SELECT COUNT(*) FROM users" + where, tuple(params))[0][0]
        rows = execute_query(base_sql + " LIMIT ? OFFSET ?",
                             tuple(params + [page_size, (page - 1) * page_size]))
    else:
        rows = execute_query(base_sql, tuple(params))
        total = len(rows)

    # P1: 任教学科批量查询（替代逐教师 get_teacher_subjects 的 N+1）
    subjects_map = _batch_teacher_subjects([(r[0], r[4]) for r in rows if r[4] in (0, 1)])
    users = []
    for username, class_val, name_val, gender_val, role_val, grade_val, status_val, grad_year_val, \
            grad_at_val in rows:
        role_name = {0: "管理员", 1: "教师", 2: "普通用户"}.get(role_val, "普通用户")
        gender_name = "男" if gender_val == 1 else "女" if gender_val == 0 else ""
        subjects = subjects_map.get(username, [])
        users.append({
            "username": username,
            "class": class_val,
            "name": name_val,
            "gender": gender_name,
            "role": role_name,
            "grade": grade_val or "",
            "subjects": subjects,
            "status": status_val,
            "graduated_year": grad_year_val,
            "graduated_at": grad_at_val,
        })

    return {"users": users, "total": total}


@router.post("/bulk-delete/preview")
def preview_bulk_delete_users(req: BulkDeleteRequest, request: Request):
    """批量删除预览：只统计匹配用户并返回样例，不做任何删除，供前端二次确认"""
    current_user = get_current_user(request)
    # U-SCOPE: 批量删除按用户名模式匹配, 教师一旦可用即可一次抹掉全校学生
    # (实测 pattern="s" 前缀匹配命中 1406 人), 而前端本就把这块标成"仅管理员可用"
    if _caller_role(current_user) != 0:
        raise HTTPException(status_code=403, detail="权限不足：批量删除仅限管理员使用")

    pattern = req.pattern.strip()
    if not pattern:
        raise HTTPException(status_code=400, detail="请提供要删除的用户名模式")

    match_mode = _normalize_match_mode(req.match_mode)
    users, skipped_admins = _find_bulk_delete_targets(pattern, match_mode)
    return {
        "pattern": pattern,
        "match_mode": match_mode,
        "match_mode_label": _MATCH_MODE_LABELS[match_mode],
        "matched_count": len(users),
        "preview": users[:10],
        "skipped_admin_count": skipped_admins,
        "message": f"模式 '{pattern}'（{_MATCH_MODE_LABELS[match_mode]}）匹配 {len(users)} 个用户"
        + (f"，另有 {skipped_admins} 个管理员账号不会被删除" if skipped_admins else ""),
    }


@router.post("/bulk-delete")
async def bulk_delete_users(req: BulkDeleteRequest, request: Request):
    """批量彻底删除用户（按用户名模式匹配，跳过管理员账号，SSE 流式进度）

    安全约定：必须显式传 confirm=true 才会真正删除。confirm=false 时返回 400 且
    detail 为结构化对象（含 matched_count / preview），前端应先调用
    /bulk-delete/preview 展示确认框，用户确认后再以 confirm=true 重发本接口。
    """
    current_user = get_current_user(request)
    if _caller_role(current_user) != 0:
        raise HTTPException(status_code=403, detail="权限不足：批量删除仅限管理员使用")

    pattern = req.pattern.strip()
    if not pattern:
        raise HTTPException(status_code=400, detail="请提供要删除的用户名模式")

    match_mode = _normalize_match_mode(req.match_mode)
    all_users, skipped_admins = _find_bulk_delete_targets(pattern, match_mode)
    total = len(all_users)

    if not req.confirm:
        raise HTTPException(
            status_code=400,
            detail={
                "error": "need_confirm",
                "code": "BULK_DELETE_NEED_CONFIRM",
                "message": f"模式 '{pattern}'（{_MATCH_MODE_LABELS[match_mode]}）匹配 {total} 个用户，"
                f"前 {min(total, 10)} 个: {all_users[:10]}。请确认后以 confirm=true 重新提交",
                "matched_count": total,
                "preview": all_users[:10],
                "skipped_admin_count": skipped_admins,
            },
        )

    async def event_generator():
        yield "data: {}\n\n".format(json.dumps(
            {
                'type': 'start',
                'total': total,
                'pattern': pattern,
                'match_mode': match_mode,
                'skipped_admin_count': skipped_admins,
            },
            ensure_ascii=False,
        ))

        if total == 0:
            yield "data: {}\n\n".format(json.dumps(
                {'type': 'done', 'deleted': 0, 'error_count': 0, 'errors': [], 'message': '没有匹配的用户'},
                ensure_ascii=False,
            ))
            return

        # 用户很多时按批次回报进度，避免上千条 SSE 事件拖慢前端渲染
        step = 1 if total <= 50 else max(1, total // 100)
        deleted_count = 0
        error_list: list[str] = []

        for i, username in enumerate(all_users):
            try:
                # 放入线程池执行，避免删除耗时阻塞事件循环导致进度长时间不动
                await asyncio.to_thread(_delete_user_completely, username)
                deleted_count += 1
            except Exception as e:
                error_list.append(f"用户 '{username}': {str(e)}")
                logger.error(f"批量删除用户 '{username}' 失败: {e}")

            done_so_far = i + 1
            if done_so_far % step == 0 or done_so_far == total:
                progress_data = {
                    'type': 'progress',
                    'current': done_so_far,
                    'total': total,
                    'deleted': deleted_count,
                    'error_count': len(error_list),
                    'percent': round(done_so_far / total * 100, 1),
                }
                yield f"data: {json.dumps(progress_data, ensure_ascii=False)}\n\n"

        logger.info(
            f"批量删除用户: pattern={pattern}, mode={match_mode}, "
            f"deleted={deleted_count}, errors={len(error_list)}, skipped_admins={skipped_admins}"
        )
        done_msg = (
            f"成功删除 {deleted_count} 个用户，{len(error_list)} 个错误"
            if error_list else f"成功删除 {deleted_count} 个用户"
        )
        done_data = {
            'type': 'done',
            'deleted': deleted_count,
            'error_count': len(error_list),
            'errors': error_list[:50],
            'message': done_msg,
        }
        yield f"data: {json.dumps(done_data, ensure_ascii=False)}\n\n"

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


# ── CSV 批量导入：表头与错误码 ──
IMPORT_COLUMNS = ("username", "password", "name", "gender", "role", "class", "grade", "subjects")
IMPORT_REQUIRED_COLUMNS = ("username", "password")
# done 事件回传给前端的错误明细条数上限（前端另有"仅显示前 N 条"的提示）
IMPORT_ERROR_PREVIEW = 100
# 进度事件上限：再多就把中间的行合并掉，避免 5000 行发 5000 个 SSE 事件
IMPORT_PROGRESS_TICKS = 200
# ── 2026-11-19 导入提速（本机实测：bcrypt cost12 每行约 250ms，占单行耗时 99.99%；
#    原实现把哈希放在写事务里、事件循环上串行跑 → 导入几分钟，全站跟着卡）──
# 方案一：哈希挪出写事务、进线程池并行（bcrypt 释放 GIL，8 线程实测吞吐约 5 倍）；
#         查重同时改为事务外批量 IN 预检，写事务里只剩纯 INSERT。
# 方案二：同一批里相同初始密码只哈希一次并复用（配置开关 USER_IMPORT_PWD_DEDUP，默认开）。
# 方案三：分批提交，每批一个独立事务（块内原子，中断时已提交批次保留）。
IMPORT_COMMIT_CHUNK = 500
IMPORT_HASH_WORKERS = max(1, min(8, os.cpu_count() or 1))
IMPORT_HASH_BATCH = 400
# 进度管道：最坏情形（每行密码都不同）时间几乎全花在哈希，故哈希阶段占前 70%、写库占后 30%
IMPORT_HASH_STAGE_SHARE = 70

IMPORT_ERR_LABELS = {
    "EMPTY_USERNAME": "username 列为空，该行没有账号可用",
    "EMPTY_PASSWORD": "password 列为空，新建账号必须有初始密码",
    "DUPLICATE": "该账号已存在，已跳过（要改信息请到「用户列表」编辑，不要重复导入）",
    "OUT_OF_SCOPE": "该年级/班级不在您的任教范围内，无权建号",
    "PREPARE_FAILED": "年级/班级准备失败",
    "INVALID_PASSWORD": "密码无法完成哈希（超长或含非法字节）",
    "DB_ERROR": "写入数据库失败",
}


def _norm_col(name: Optional[str]) -> str:
    """表头归一：去掉 BOM、首尾空白、引号、大小写，避免「列名看着对、实际没匹配上」"""
    return str(name or "").replace("\ufeff", "").strip().strip('"').strip("'").lower()


def _iter_chunks(seq: list, size: int):
    """按 size 切片：批量 IN 查重、哈希批次、分批提交共用"""
    for i in range(0, len(seq), size):
        yield seq[i:i + size]


def _pwd_dedup_enabled() -> bool:
    """方案二开关（配置键 USER_IMPORT_PWD_DEDUP，默认开）：
    开——同一批导入里相同初始密码只哈希一次并复用，全校统一初始密码的几千行只需算一次；
    关——逐行独立加盐哈希（最保守口径），仍吃方案一的线程池并行（约 5 倍）。
    代价说明：开启时库里相同密码的账号哈希值一致，能读库的人可推断其密码相同；
    对“教师统一设置的初始密码”场景这点泄露面接近零（本来整班都知道），学生改密后即恢复逐行加盐。"""
    from backend.api.config_router import get_config_value
    val = get_config_value("USER_IMPORT_PWD_DEDUP", True)
    if isinstance(val, str):
        return val.strip().lower() not in ("0", "false", "off", "no")
    return bool(val)


@router.post("/import")
async def import_users(request: Request, file: UploadFile = File(...)):
    """CSV 批量导入用户（流式进度返回）

    2026-11-19 提速改造（瓶颈实测是 bcrypt：每行约 250ms，占单行耗时 99.99%）：哈希挪出写事务、线程池并行，
    相同初始密码默认只哈希一次（USER_IMPORT_PWD_DEDUP 可关），查重改事务外批量预检，
    写入按 500 行一批提交——已提交批次在中断时保留，不再“跑了几分钟全部重来”。
    2026-10-28 重构，针对"导入失败只知道数量、不知道为什么"：
    - 表头缺列/带 BOM 直接 400 说清列名，不再把列名没匹配摊成 N 条"用户名或密码为空"；
    - 每条错误带 code/field/message，同时保留 errors: string[] 兼容老前端；
    - 出错行也发进度事件（原来 continue 直接跳过了 yield，界面一直显示"已处理 0/N"）；
    - 年级/班级在事务外建好：原来在写事务里另开连接 INSERT，必撞 WAL 单写者，
      每行先卡满 30 秒 busy_timeout 再吐一句 database is locked；
    - 事务整体失败时也会把 done 事件发完（原来流直接断掉，前端只剩"导入中断"）。
    """
    current_user = get_current_user(request)
    if not can_import_users(current_user["username"]):
        raise HTTPException(status_code=403, detail="权限不足：仅管理员或教师可以导入用户")

    if not (file.filename or "").lower().endswith(".csv"):
        raise HTTPException(status_code=400, detail="请上传 CSV 文件（.csv）")

    # P2: 大小前置拒绝, 不全量读入内存
    _MAX_IMPORT_BYTES = 10 * 1024 * 1024
    if file.size is not None and file.size > _MAX_IMPORT_BYTES:
        raise HTTPException(status_code=400, detail="CSV 文件过大（上限 10MB），请拆分后导入")
    content = await file.read(_MAX_IMPORT_BYTES + 1)
    if len(content) > _MAX_IMPORT_BYTES:
        raise HTTPException(status_code=400, detail="CSV 文件过大（上限 10MB），请拆分后导入")

    content_str = None
    for encoding in ["utf-8-sig", "utf-8", "gbk", "gb2312"]:
        try:
            content_str = content.decode(encoding)
            break
        except (UnicodeDecodeError, LookupError):
            continue
    if content_str is None:
        raise HTTPException(
            status_code=400,
            detail="无法识别 CSV 编码。请在 Excel 里「另存为 → CSV UTF-8(逗号分隔) (*.csv)」后重试，或用模板重新导出。",
        )

    parsed = list(csv.reader(io.StringIO(content_str)))
    if not parsed or not any(str(c).strip() for c in parsed[0]):
        raise HTTPException(status_code=400, detail="CSV 文件没有表头行。表头应为：" + ",".join(IMPORT_COLUMNS))
    header = [_norm_col(h) for h in parsed[0]]
    missing = [c for c in IMPORT_REQUIRED_COLUMNS if c not in header]
    if missing:
        raise HTTPException(
            status_code=400,
            detail=(
                "CSV 表头缺少必需列：" + "、".join(missing) + "。"
                "实际读到的表头：" + "、".join(h for h in header if h) + "。"
                "模板列顺序：" + ",".join(IMPORT_COLUMNS) + "（可点「下载模板」对照）。"
            ),
        )
    unknown_cols = [h for h in header if h and h not in IMPORT_COLUMNS]

    # 整行空白（Excel 常留下的一串逗号）不计为错误行
    entries: list[tuple[int, list[str]]] = []
    for row_num, cells in enumerate(parsed[1:], start=2):
        if any(str(c or "").strip() for c in cells):
            entries.append((row_num, list(cells)))
    total = len(entries)

    def _cell(cells: list[str], col: str) -> str:
        try:
            idx = header.index(col)
        except ValueError:
            return ""
        if idx >= len(cells) or cells[idx] is None:
            return ""
        return str(cells[idx]).strip()

    importer_name = current_user["username"]
    is_admin_importer = _caller_role(current_user) == 0

    grade_cache: dict[str, int] = {}
    class_cache: dict[tuple[int, str], int] = {}

    def _ensure_grade(name: str) -> int:
        if name not in grade_cache:
            grade_cache[name] = upsert_grade(name)
        return grade_cache[name]

    def _ensure_class(grade_id: int, raw_name: str) -> int:
        cls_name = str(raw_name or "").strip()
        if cls_name and "班" not in cls_name:
            cls_name = f"{cls_name}班"
        key = (grade_id, cls_name)
        if key not in class_cache:
            class_cache[key] = upsert_class(grade_id, cls_name)
        return class_cache[key]

    def _plan_row(row_num: int, cells: list[str]) -> tuple[Optional[dict], Optional[tuple[str, str, str, str]]]:
        """把一行 CSV 变成「可执行计划」。校验、建年级/班级都在这里（事务外），
        返回 (plan, (code, field, username, extra))，二者只有一个非空。"""
        username = _cell(cells, "username")
        password = _cell(cells, "password")
        if not username:
            return None, ("EMPTY_USERNAME", "username", "", "")
        if not password:
            return None, ("EMPTY_PASSWORD", "password", username, "")

        name_val = _cell(cells, "name")
        gender_val = _standardize_gender(_cell(cells, "gender") or "0")
        role_val = _standardize_role(_cell(cells, "role") or "2")
        grade_val = _cell(cells, "grade")
        class_val = _normalize_class(_cell(cells, "class"))

        # U-SCOPE: 教师导入不得造出教师/管理员账号
        clamped = False
        if not is_admin_importer and role_val != 2:
            role_val = 2
            clamped = True

        subjects_str = _cell(cells, "subjects")
        subject_list = [s.strip() for s in subjects_str.replace("，", ",").split(",") if s.strip()] if subjects_str else []
        if subject_list:
            from backend.subject_config import get_subjects
            valid_subjects = get_subjects()
            invalid = [s for s in subject_list if s not in valid_subjects]
            if invalid:
                valid_str = "、".join(valid_subjects) if valid_subjects else "（未配置）"
                logger.warning(
                    f"导入用户 '{username}' 学科 {','.join(invalid)} 不在系统配置 SUBJECTS 中"
                    f"（当前配置: {valid_str}），已跳过非法学科"
                )
                subject_list = [s for s in subject_list if s in valid_subjects]

        plan: dict = {
            "row": row_num,
            "username": username,
            "password": password,
            "name": name_val,
            "gender": gender_val,
            "role": role_val,
            "grade": grade_val,
            "class": class_val,
            "subjects": subject_list,
            "clamped": clamped,
            "grade_id": None,
            "class_id": None,
            "assignments": [],
        }

        if not is_admin_importer:
            first_grade = grade_val.split("|")[0].strip()
            if not _teacher_can_assign_class(importer_name, first_grade, class_val):
                return None, ("OUT_OF_SCOPE", "grade/class", username,
                                 f"年级「{first_grade or '空'}」班级「{class_val or '空'}」")

        if role_val == 2 and grade_val:
            g_name = grade_val.split("|")[0].strip()   # 学生：单年级单班级
            gid = _ensure_grade(g_name)
            plan["grade_id"] = gid
            if class_val:
                plan["class_id"] = _ensure_class(gid, class_val)
        elif role_val == 1 and grade_val:
            gcm = parse_legacy_teacher_grade_class(grade_val, class_val)
            for g_name, cls_names in gcm.items():
                gid = _ensure_grade(g_name)
                if subject_list:
                    for subj in subject_list:
                        if not cls_names:
                            plan["assignments"].append((gid, None, subj))
                        else:
                            for cn in cls_names:
                                plan["assignments"].append((gid, _ensure_class(gid, cn), subj))
                else:
                    if not cls_names:
                        plan["assignments"].append((gid, None, None))
                    else:
                        for cn in cls_names:
                            plan["assignments"].append((gid, _ensure_class(gid, cn), None))
        return plan, None

    def _err_item(row_num: int, username: str, code: str, extra: str = "") -> dict:
        """一条可读的错误：行号 + 账号 + 原因码 + 人话（extra 是具体情形，如班级名、DB 报错原文）"""
        label = IMPORT_ERR_LABELS.get(code, code)
        who = (username or "").strip()
        reason = f"{label}：{str(extra).strip()}" if str(extra or "").strip() else label
        return {
            "row": row_num,
            "username": who,
            "code": code,
            "message": reason,
            "text": (f"第{row_num}行 账号 {who}：{reason}" if who else f"第{row_num}行：{reason}"),
        }

    async def event_generator():
        imported = 0
        error_items: list[dict] = []
        warnings: list[str] = []
        role_clamped = 0

        yield f"data: {json.dumps({'type': 'start', 'total': total}, ensure_ascii=False)}\n\n"

        if total == 0:
            yield "data: " + json.dumps({
                'type': 'done', 'imported': 0, 'total': 0, 'role_clamped': 0,
                'error_count': 0, 'errors': [], 'error_items': [], 'error_codes': [],
                'truncated': False, 'aborted': False, 'warnings': warnings,
                'message': "CSV 里除表头外没有数据行，未导入任何账号",
            }, ensure_ascii=False) + "\n\n"
            return

        if unknown_cols:
            warnings.append("CSV 里这些列不在模板中，已忽略：" + "、".join(unknown_cols))

        # ① 事务外先把每行解析成计划；年级/班级在这里就建好（此时没有写事务，不会撞锁）
        planned: list[tuple[int, dict]] = []
        for row_num, cells in entries:
            try:
                plan, err = _plan_row(row_num, cells)
            except Exception as exc:  # 建年级/班级失败等
                plan, err = None, ("PREPARE_FAILED", "", (cells[0] if cells else ""), str(exc))
            if err:
                error_items.append(_err_item(row_num, err[2], err[0], err[3]))
            else:
                assert plan is not None
                if plan["clamped"]:
                    role_clamped += 1
                planned.append((row_num, plan))

        # ② 查重预检（方案一）：事务外按批 IN 查询一次问完已存在账号；CSV 内部同名也在这里识别。
        #    之后写事务里只剩纯 INSERT；原先靠撞主键报出来的那行"UNIQUE constraint failed"
        #    现在变成体面的 DUPLICATE 明细。
        existing: set[str] = set()
        for batch in _iter_chunks([plan["username"] for _, plan in planned], 900):
            marks = ",".join("?" * len(batch))
            for (hit,) in execute_query(
                f"SELECT username FROM users WHERE username IN ({marks})", tuple(batch),
            ):
                existing.add(str(hit))
        writable: list[tuple[int, dict]] = []
        seen: dict[str, int] = {}
        for row_num, plan in planned:
            name = plan["username"]
            if name in existing:
                error_items.append(_err_item(row_num, name, "DUPLICATE"))
            elif name in seen:
                error_items.append(_err_item(row_num, name, "DUPLICATE", f"与 CSV 第 {seen[name]} 行是同一账号"))
            else:
                seen[name] = row_num
                writable.append((row_num, plan))

        # 进度合并计数：哈希、写库两阶段共用一条单调不回退的 current（0→total）
        reported = 0

        def _progress_payload(hash_frac: float, write_frac: float) -> str:
            nonlocal reported
            pct = IMPORT_HASH_STAGE_SHARE * hash_frac + (100 - IMPORT_HASH_STAGE_SHARE) * write_frac
            reported = min(total, max(reported, int(round(total * pct / 100))))
            return "data: " + json.dumps({
                "type": "progress",
                "current": reported,
                "total": total,
                "imported": imported,
                "error_count": len(error_items),
                "percent": round(min(99.9, max(0.0, pct)), 1),
            }, ensure_ascii=False) + "\n\n"

        # ③ 密码哈希（方案一+方案二）：挪出写事务、进线程池并行；开关开启时相同初始密码只哈希一次。
        #    这一步是导入耗时的本体——进度条前 70% 归它，几千个各不相同的密码也不会让界面"卡死"。
        dedup = _pwd_dedup_enabled()
        row_passwords = [plan["password"] for _, plan in writable]
        keys = sorted(set(row_passwords)) if dedup else row_passwords
        key_hash: dict[str, bytes] = {}
        key_error: dict[str, Exception] = {}
        per_row_results: list = []          # 关闭复用时逐行结果按序收集（与 writable 对齐）
        done_keys = 0
        aborted = False
        resolved: list[tuple[int, dict, bytes]] = []
        if keys:
            # 批次自适应放大：超大 CSV 下两阶段进度事件各 ≤100，总量守住 IMPORT_PROGRESS_TICKS=200 的约定
            hash_batch = max(IMPORT_HASH_BATCH, -(-len(keys) // 100))
            loop = asyncio.get_running_loop()
            with ThreadPoolExecutor(max_workers=min(IMPORT_HASH_WORKERS, len(keys))) as pool:
                for batch in _iter_chunks(keys, hash_batch):
                    futs = [loop.run_in_executor(pool, hash_password, pw) for pw in batch]
                    results = await asyncio.gather(*futs, return_exceptions=True)
                    for pw, res in zip(batch, results):
                        done_keys += 1
                        if isinstance(res, Exception):
                            key_error[pw] = res
                        elif dedup:
                            key_hash[pw] = res
                        if not dedup:
                            per_row_results.append(res)
                    yield _progress_payload(1.0 * done_keys / len(keys), 0.0)
        for idx, (row_num, plan) in enumerate(writable):
            if dedup:
                res, err = key_hash.get(plan["password"]), key_error.get(plan["password"])
            else:
                res = per_row_results[idx] if idx < len(per_row_results) else None
                err = res if isinstance(res, Exception) else None
            if err is not None or res is None:
                # 兜底：哈希结果缺失也不许行无声蒸发，必须给一条看得见的错误明细
                error_items.append(_err_item(row_num, plan["username"], "INVALID_PASSWORD",
                                             str(err) if err is not None else "哈希结果缺失（请重新导入本行）"))
            else:
                resolved.append((row_num, plan, res))

        # ④ 分批提交（方案三）：每批一个独立事务、块内原子。之前批次已落库不回滚，
        #    中途失败只损失"当前批 + 未执行行"——不再出现跑到 99% 几分钟白干全部重来。
        write_total = max(1, len(resolved))
        written_rows = 0
        commit_chunk = max(IMPORT_COMMIT_CHUNK, -(-len(resolved) // 100))
        for batch in _iter_chunks(resolved, commit_chunk):
            chunk_start = imported
            try:
                with get_transaction() as conn:
                    cursor = conn.cursor()
                    for row_num, plan, hashed in batch:
                        try:
                            cursor.execute(
                                "INSERT INTO users (username, password, class, name, gender, role, grade, grade_id, class_id)"
                                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                                (plan["username"], hashed, plan["class"], plan["name"], plan["gender"],
                                 plan["role"], plan["grade"], plan["grade_id"], plan["class_id"]),
                            )
                            for gid, cid, subj in plan["assignments"]:
                                if subj:
                                    cursor.execute(
                                        "INSERT OR IGNORE INTO teacher_assignments (teacher_username, grade_id, class_id, subject)"
                                        " VALUES (?, ?, ?, ?)",
                                        (plan["username"], gid, cid, subj),
                                    )
                                else:
                                    cursor.execute(
                                        "INSERT OR IGNORE INTO teacher_assignments (teacher_username, grade_id, class_id)"
                                        " VALUES (?, ?, ?)",
                                        (plan["username"], gid, cid),
                                    )
                            imported += 1
                        except Exception as exc:  # 单行约束冲突等只记这一行的错，不拖垮整批
                            error_items.append(_err_item(row_num, plan["username"], "DB_ERROR", str(exc)))
                written_rows += len(batch)
            except Exception as exc:  # 整批失败（写锁超时/磁盘等）：本批回滚，后续批次不再执行
                logger.error(f"批量导入用户写入批次失败: {exc}", exc_info=True)
                aborted = True
                imported = chunk_start
                first_row, last_row = batch[0][0], batch[-1][0]
                error_items.append(_err_item(first_row, "", "DB_ERROR",
                    f"第 {first_row}~{last_row} 行整批写入失败，本批 {len(batch)} 行已全部回滚：{exc}"))
                remaining = len(resolved) - written_rows - len(batch)
                if remaining > 0:
                    warnings.append(f"另有 {remaining} 行因导入中断未执行（未写入）")
                written_rows = len(resolved)
            yield _progress_payload(1.0, min(1.0, 1.0 * written_rows / write_total))
            if aborted:
                break

        # ⑤ 完成事件：明细 + 按原因汇总，并说明是否被截断
        error_items.sort(key=lambda it: it["row"])
        by_code: dict[str, int] = {}
        for it in error_items:
            by_code[it["code"]] = by_code.get(it["code"], 0) + 1
        error_codes = [
            {"code": c, "label": IMPORT_ERR_LABELS.get(c, c), "count": n}
            for c, n in sorted(by_code.items(), key=lambda kv: (-kv[1], kv[0]))
        ]
        shown = error_items[:IMPORT_ERROR_PREVIEW]
        truncated = len(error_items) > len(shown)
        if role_clamped:
            warnings.append(f"{role_clamped} 行的 role 列被降级为学生（教师账号无权创建教师/管理员）")
        done_msg = f"成功导入 {imported} 个用户，{len(error_items)} 个错误"
        if truncated:
            done_msg += f"（明细回传前 {len(shown)} 条）"
        if aborted:
            done_msg = (f"导入中断：已成功导入并保留 {imported} 个账号（分批提交，之前批次不回滚），"
                        "失败批次及剩余行未写入")

        logger.info(f"批量导入用户: imported={imported}, errors={len(error_items)}, aborted={aborted}")
        yield "data: " + json.dumps({
            'type': 'done',
            'imported': imported,
            'total': total,
            'role_clamped': role_clamped,
            'error_count': len(error_items),
            'errors': [it["text"] for it in shown],
            'error_items': shown,
            'error_codes': error_codes,
            'truncated': truncated,
            'error_preview_limit': IMPORT_ERROR_PREVIEW,
            'aborted': aborted,
            'warnings': warnings,
            'message': done_msg,
        }, ensure_ascii=False) + "\n\n"

    return StreamingResponse(event_generator(), media_type="text/event-stream")


@router.get("/import/template")
def download_import_template(request: Request):
    """下载用户导入 CSV 模板(需登录; 模板含账号结构说明, 不再对匿名开放)"""
    get_current_user(request)
    import tempfile

    csv_content = "username,password,class,name,gender,role,grade,subjects\n"
    csv_content += "# === 学生示例（class 自动去\"班\"后缀，按年级名匹配主数据） ===\n"
    csv_content += "s11001,123456,1班,张三,男,2,一年级,\n"
    csv_content += "s11002,123456,2班,李四,女,2,一年级,\n"
    csv_content += "s21001,123456,3班,王五,男,2,初一,\n"
    csv_content += "s31001,123456,1班,赵六,女,2,高一,\n"
    csv_content += "# === 教师示例（用 | 分隔多年级，用 , 分隔多班级） ===\n"
    csv_content += "t001,123456,\"1班,2班|1班\",王老师,男,1,一年级|初一,信息科技\n"
    csv_content += "t002,123456,\"1班,2班,3班\",李老师,女,1,高一,通用技术\n"
    csv_content += "# === 教师多学科示例（subjects 列多个学科用逗号分隔，需用英文双引号包裹） ===\n"
    csv_content += "t003,123456,\"1班,2班\",陈老师,女,1,高一,\"信息科技,通用技术\"\n"
    csv_content += "# 说明: grade 列支持 \"一年级\"~\"高三\" 等任意年级名，class 列数字自动补\"班\"后缀并映射到 classes 表。subjects 列为教师任教学科，多个用英文逗号分隔并用英文双引号包裹"

    # 创建临时文件
    tmp = tempfile.NamedTemporaryFile(delete=False, suffix=".csv", mode="w", encoding="utf-8-sig")
    tmp.write(csv_content)
    tmp.close()

    return FileResponse(
        tmp.name,
        media_type="text/csv",
        filename="user_import_template.csv",
    )


# ═══════════════════════════════════════════════════════════════
# 批量升年级（V9.4：计划 / 执行 / 运行记录 / 按次回滚）
#   预览与执行共用 plan_grade_promotion()：前端看到的就是后端将要做的。
#   路径一律两段式 /promote-grades/*，避免被 GET/POST /{username}… 遮蔽。
# ═══════════════════════════════════════════════════════════════

def _assert_promotion_admin(user: dict, action: str) -> None:
    if _caller_role(user) != 0:
        raise HTTPException(status_code=403, detail=f"权限不足：仅管理员可以{action}")


@router.get("/promote-grades/preview", summary="升/降级计划（只读预检，仅管理员）")
def preview_promote_grades(request: Request, direction: str = "up"):
    """返回位移计划、缺班清单、随迁行数、分级告警与上次运行记录；不写库。"""
    current_user = get_current_user(request)
    _assert_promotion_admin(current_user, "查看升年级预检")
    direction = direction if direction in ("up", "down") else "up"
    try:
        from backend.permission_service import plan_grade_promotion, preview_grade_promotion
        if direction == "up":
            return preview_grade_promotion()
        plan = plan_grade_promotion(direction="down")
        return plan
    except Exception as e:
        logger.error(f"预览升年级失败: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=f"预览失败: {str(e)}")


class GradePromotionRequest(BaseModel):
    """执行参数。sync_* / match_class 现在真的会传到后端并生效（旧版是死参数）。"""
    sync_scores: bool = True
    sync_rollcall: bool = True
    sync_activities: bool = False
    sync_teacher_scope: bool = True
    match_class: bool = True
    auto_create_classes: bool = True
    allow_repeat_this_year: bool = False
    dry_run: bool = False
    confirm: bool = False


def _run_promotion(req: GradePromotionRequest, user: dict, direction: str) -> dict:
    from backend.permission_service import (build_reverse_grade_promotion_map,
                                            execute_grade_promotion)
    kwargs = dict(
        sync_scores=req.sync_scores, sync_rollcall=req.sync_rollcall,
        sync_activities=req.sync_activities, sync_teacher_scope=req.sync_teacher_scope,
        match_class=req.match_class, auto_create_classes=req.auto_create_classes,
        allow_repeat_this_year=req.allow_repeat_this_year, dry_run=req.dry_run,
        operator=str(user.get("username") or ""), direction=direction)
    if direction == "down":
        kwargs["prom_map"] = build_reverse_grade_promotion_map()
    return execute_grade_promotion(**kwargs)


@router.post("/promote-grades", summary="执行批量升年级（仅管理员）")
def execute_promote_grades(req: GradePromotionRequest, request: Request):
    current_user = get_current_user(request)
    _assert_promotion_admin(current_user, "执行批量升年级")
    if not req.confirm and not req.dry_run:
        raise HTTPException(status_code=400, detail="请先确认执行升年级操作（confirm=true）")
    try:
        result = _run_promotion(req, current_user, "up")
    except Exception as e:
        logger.error(f"执行升年级失败: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=f"升年级失败，数据已回滚：{str(e)}")
    if result.get("success"):
        logger.info(f"批量升年级完成 run=#{result.get('run_id')} promoted={result.get('promoted')}")
    else:
        logger.warning(f"批量升年级未执行（预检拦下）: {result.get('errors')}")
    # 预检拦下仍回 200 + success=false：blockers 原文要交给管理员看，不能压成「稍后重试」
    return result


# ═══════════════════════════════════════════════════════════════
# 反向降级（升年级的逆操作）
# ═══════════════════════════════════════════════════════════════

@router.post("/promote-grades/reverse", summary="反向降级（仅管理员）")
def reverse_promote_grades(req: GradePromotionRequest, request: Request):
    """反向降级：高二→高一、高三→高二，并只恢复最近一次归档的那一批毕业生。"""
    current_user = get_current_user(request)
    _assert_promotion_admin(current_user, "执行批量降级")
    if not req.confirm and not req.dry_run:
        raise HTTPException(status_code=400, detail="请先确认执行降级操作（confirm=true）")
    try:
        result = _run_promotion(req, current_user, "down")
    except Exception as e:
        logger.error(f"执行降级失败: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=f"降级失败，数据已回滚：{str(e)}")
    if result.get("success"):
        logger.info(f"批量降级完成 run=#{result.get('run_id')} promoted={result.get('promoted')} "
                    f"restored={result.get('restored')} mode={result.get('restore_mode')}")
    return result


@router.get("/promote-grades/school-year", summary="数据学年（仅管理员）")
def get_school_year_state(request: Request):
    """系统数据实际停在哪个学年，以及按今天应该在哪个学年。

    数据学年是状态量：9/1 起新学期、新的一届，升年级执行一次就 +1。
    两者不一致 = 这一学年的升年级还没做（不是 bug，是事实）。
    """
    current_user = get_current_user(request)
    _assert_promotion_admin(current_user, "查看学年状态")
    from backend.school_year import (data_school_year, expected_school_year_by_date,
                                     graduation_year, label_of, target_school_year)
    data_year = data_school_year()
    expected_year = expected_school_year_by_date()
    return {
        "data_school_year": data_year,
        "data_school_year_label": label_of(data_year),
        "expected_school_year": expected_year,
        "expected_school_year_label": label_of(expected_year),
        "target_school_year": target_school_year(),
        "target_school_year_label": label_of(target_school_year()),
        "graduation_year": graduation_year(),
        "lagging": data_year < expected_year,
    }


class SchoolYearRequest(BaseModel):
    school_year: int
    confirm: bool = False


@router.post("/promote-grades/school-year", summary="修正数据学年（仅管理员）")
def set_school_year_state(req: SchoolYearRequest, request: Request):
    """只改「数据停在哪个学年」这个状态量，不搬任何学生。

    用途：学年标记被记错（例如误勾选再升一学年后已经回滚、或从别处导入的库
    需要声明当前学年）。改完立刻重算班级 cohort（级）归属，保证级标签与学年自洽。
    要真正移动学生，请用「执行升年级」。
    """
    current_user = get_current_user(request)
    _assert_promotion_admin(current_user, "修正数据学年")
    if not req.confirm:
        raise HTTPException(status_code=400, detail="请先确认修正数据学年（confirm=true）")
    year = int(req.school_year or 0)
    if not (1990 <= year <= 2999):
        raise HTTPException(status_code=400, detail="学年起始年要在 1990–2999 之间")

    from backend.database import get_connection
    from backend.school_year import label_of, write_data_school_year
    with get_connection() as conn:
        c = conn.cursor()
        write_data_school_year(year, c)
        try:
            from backend.database import _sync_class_cohorts
            synced = _sync_class_cohorts(c)
        except Exception as e:
            logger.warning(f"[学年] cohort 归属同步失败: {e}")
            synced = 0
        conn.commit()
    logger.info(f"管理员 {current_user['username']} 修正数据学年为 {label_of(year)}（cohort 同步 {synced} 行）")
    return {"message": f"数据学年已设为 {label_of(year)}，班级「级」归属已重算 {synced} 行",
            "data_school_year": year, "cohorts_synced": synced}


@router.get("/promote-grades/runs", summary="升/降级运行记录（仅管理员）")
def list_promotion_runs(request: Request, limit: int = Query(20, ge=1, le=200)):
    current_user = get_current_user(request)
    _assert_promotion_admin(current_user, "查看升年级运行记录")
    from backend.permission_service import list_grade_promotion_runs
    return {"runs": list_grade_promotion_runs(limit)}


class PromotionRollbackRequest(BaseModel):
    confirm: bool = False


@router.post("/promote-grades/{run_id}/rollback", summary="按次回滚升/降级（仅管理员）")
def rollback_promotion_run(run_id: int, req: PromotionRollbackRequest, request: Request):
    """只回退这一次运行：年级、班级、积分/点名数据键、任教范围、归档状态。

    只允许回滚最近一次未回滚的运行；更早的运行请用数据库备份恢复。
    """
    current_user = get_current_user(request)
    _assert_promotion_admin(current_user, "回滚升年级运行")
    if not req.confirm:
        raise HTTPException(status_code=400, detail="请先确认回滚操作（confirm=true）")
    from backend.permission_service import rollback_grade_promotion
    try:
        return rollback_grade_promotion(run_id, operator=str(current_user.get("username") or ""))
    except ValueError as e:
        raise HTTPException(status_code=409, detail=str(e))
    except Exception as e:
        logger.error(f"回滚升年级运行失败 #{run_id}: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=f"回滚失败：{str(e)}")


# ═════════════════════════════════════════════════════════════
# 年级/班级主数据维护 (仅管理员)
# 背景: 注册/导入路径会对不存在的班级自动 upsert_class, 学生被删后
# 可能残留"空壳班级"; 学生列表按用户数据反查, 空壳班级既看不到也删不掉。
# 这里提供 列出全部班级+在读人数 与 仅删空班级 两个入口。
# 路径用两段式 /class-mgmt/*, 避免被 GET/DELETE /{username} 单段路由遮蔽。
# ═════════════════════════════════════════════════════════════

def _assert_admin_role(user: dict, action: str) -> None:
    if _caller_role(user) != 0:
        raise HTTPException(status_code=403, detail=f"权限不足：仅管理员可以{action}")


def _count_class_students(class_id: int, grade_name: str, class_name: str) -> int:
    """班级在籍人数: 优先 class_id 关联, 兼容仅有年级/班级文本的旧数据"""
    students = execute_query(
        "SELECT username, grade, class, class_id FROM users "
        "WHERE role=2 AND IFNULL(status,'active')='active' AND (class_id=? OR grade=?)",
        (class_id, grade_name),
    )
    c_num = _cls_no(class_name)
    count = 0
    seen = set()
    for un, ug, uc, ucid in students:
        if un in seen:
            continue
        if ucid == class_id:
            count += 1
            seen.add(un)
        elif ucid is None and c_num and (ug or "") == grade_name and _cls_no(uc) == c_num:
            count += 1
            seen.add(un)
    return count


@router.get("/class-mgmt/list", summary="班级列表(含在读/任教人数, 仅管理员)")
def class_mgmt_list(request: Request):
    user = get_current_user(request)
    _assert_admin_role(user, "查看班级维护")
    rows = execute_query(
        """SELECT c.id, c.grade_id, c.name, c.display_name, c.sort_order,
                  g.name, g.is_active, IFNULL(k.label, ''), IFNULL(k.entry_year, 0)
           FROM classes c JOIN grades g ON c.grade_id = g.id
           LEFT JOIN class_cohorts k ON k.id = c.cohort_id
           ORDER BY g.sort_order, c.sort_order, c.id""")
    ta_counts = dict(execute_query(
        "SELECT class_id, COUNT(*) FROM teacher_assignments "
        "WHERE class_id IS NOT NULL GROUP BY class_id"))
    out = []
    for (cid, gid, cname, display, _sorder, gname, gactive,
         cohort_label, cohort_entry) in rows:
        n_students = _count_class_students(cid, gname, cname)
        n_teachers = ta_counts.get(cid, 0)
        out.append({
            "class_id": cid, "grade_id": gid,
            "grade_name": gname, "grade_active": gactive,
            "class_name": cname, "display_name": display or cname,
            # V9.5 cohort：这一路孩子是几级（升年级后由系统按位置重算，不用手工维护）
            "cohort_label": cohort_label or "", "entry_year": cohort_entry or 0,
            "students": n_students, "teachers": n_teachers,
            "deletable": n_students == 0 and n_teachers == 0,
        })
    return {"classes": out}


@router.delete("/class-mgmt/{class_id}", summary="删除班级(仅限无学生且无任教的空壳班级, 仅管理员)")
def class_mgmt_delete(class_id: int, request: Request):
    user = get_current_user(request)
    _assert_admin_role(user, "删除班级")
    row = execute_query(
        """SELECT c.name, c.display_name, g.name
           FROM classes c JOIN grades g ON c.grade_id = g.id WHERE c.id=?""",
        (class_id,),
    )
    if not row:
        raise HTTPException(status_code=404, detail="班级不存在")
    cname, display, gname = row[0][0], row[0][1] or row[0][0], row[0][2]
    n_students = _count_class_students(class_id, gname, cname)
    if n_students:
        raise HTTPException(
            status_code=400,
            detail=f"班级「{display}」还有 {n_students} 名在籍学生，请先转班或删除学生后再删除班级")
    n_teachers = execute_query(
        "SELECT COUNT(*) FROM teacher_assignments WHERE class_id=?", (class_id,))[0][0]
    if n_teachers:
        raise HTTPException(
            status_code=400,
            detail=f"班级「{display}」存在 {n_teachers} 条任教安排，请先在用户管理中调整教师任教范围")
    execute_insert_update("DELETE FROM classes WHERE id=?", (class_id,))
    logger.info(f"[class-mgmt] 空壳班级已删除: id={class_id} {display} by={user.get('username')}")
    return {"message": f"班级「{display}」已删除"}
