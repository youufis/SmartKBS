"""
通知消息与公告系统 API 路由
提供用户通知的增删改查和公告管理
"""
import os
from datetime import datetime
from typing import Any

from fastapi import APIRouter, HTTPException, Request, Query
from pydantic import BaseModel

from backend.database import execute_query, execute_insert_update, execute_batch, execute_query_dict
from backend.utils import extract_json_from_text
from backend.api.config_router import get_config_value
from backend.api.dependencies import get_current_user
from backend.auth import is_admin
from backend.logger import logger
from backend.permission_service import (
    filter_activities_by_scope,
    get_grade_by_name,
    get_students_by_scope,
    get_teacher_classes,
    get_teacher_grades,
)

router = APIRouter()


# ── 请求模型 ──

class AnnouncementCreate(BaseModel):
    """创建公告请求"""
    title: str
    content: str
    target_role: str = "all"
    target_grade: str = ""
    target_class: str = ""
    target_scope: str = "teacher_classes"
    target_users: str = ""
    priority: str = "normal"
    is_pinned: bool = False


class AnnouncementUpdate(BaseModel):
    """更新公告请求"""
    title: str | None = None
    content: str | None = None
    target_role: str | None = None
    target_grade: str | None = None
    target_class: str | None = None
    target_scope: str | None = None
    target_users: str | None = None
    priority: str | None = None
    is_pinned: bool | None = None

class AiGenerateAnnouncement(BaseModel):
    """AI 生成公告请求"""
    topic: str
    target_role: str = "all"
    priority: str = "normal"
    target_grade: str = ""
    target_class: str = ""


class BatchDeleteRequest(BaseModel):
    """批量删除请求体"""
    ids: list[int]

# ── 辅助函数 ──

_ROLE_ANN_TITLE_MAX = 200
_ROLE_ANN_CONTENT_MAX = 20000
_ANN_TARGET_ROLES = {"all", "teacher", "student"}
_ANN_PRIORITIES = {"low", "normal", "important", "urgent"}
_ANN_SCOPES = {"all", "teacher_classes", "grade", "class", "individual"}


def _split_multi(v: str) -> list[str]:
    return [x.strip().replace("班", "") for x in str(v or "").replace("，", ",").split(",") if x.strip()]


def _validate_announcement(user: dict, *, title=None, content=None, target_role=None,
                           target_scope=None, target_grade=None, target_class=None,
                           target_users=None, priority=None, actor_role: int | None = None) -> None:
    """A3: 枚举白名单 + 长度上限 + 教师发布范围限制"""
    actor_role = user.get("role", 2) if actor_role is None else actor_role
    if title is not None:
        t = str(title).strip()
        if not t:
            raise HTTPException(status_code=400, detail="公告标题不能为空")
        if len(t) > _ROLE_ANN_TITLE_MAX:
            raise HTTPException(status_code=400, detail=f"公告标题最长 {_ROLE_ANN_TITLE_MAX} 字")
    if content is not None:
        str_c = str(content).strip()
        if not str_c:
            raise HTTPException(status_code=400, detail="公告内容不能为空")
        if len(str_c) > _ROLE_ANN_CONTENT_MAX:
            raise HTTPException(status_code=400, detail=f"公告内容最长 {_ROLE_ANN_CONTENT_MAX} 字")
    if target_role is not None and str(target_role) not in _ANN_TARGET_ROLES:
        raise HTTPException(status_code=400, detail="面向角色无效，可选: all / teacher / student")
    if priority is not None and str(priority) not in _ANN_PRIORITIES:
        raise HTTPException(status_code=400, detail="优先级无效，可选: low / normal / important / urgent")
    if target_scope is not None and str(target_scope) not in _ANN_SCOPES:
        raise HTTPException(status_code=400, detail="发布范围无效")
    validate_activity_scope(user, target_scope or "", target_grade or "", target_class or "",
                            target_users or "", actor_role=actor_role, what="公告")


def validate_activity_scope(user: dict, target_scope: str = "", target_grade: str = "",
                            target_class: str = "", target_users: str = "",
                            *, actor_role: int | None = None, what: str = "活动") -> None:
    """R5: 教师发布范围校验(公告/随堂测验/投票共用同一道闸)

    教师不得面向全体广播, 指定的年级/班级/学生必须都在本人任教范围内。
    旧实现里这道闸只加在公告上, 测验与投票把 target_* 原样入库,
    教师因此可以给完全不相干的班级/学生发布活动并使其可作答。
    """
    actor_role = user.get("role", 2) if actor_role is None else actor_role
    if actor_role == 0:
        return
    teacher = user.get("username", "")
    if (target_scope or "") in ("all", "school"):
        raise HTTPException(status_code=403, detail=f"面向全体用户的{what}仅管理员可发布")
    grades = {g["name"] for g in (get_teacher_grades(teacher) or [])}
    if target_grade:
        want = [x.strip() for x in str(target_grade).replace("，", ",").split(",") if x.strip()]
        if grades and not set(want) <= grades:
            raise HTTPException(
                status_code=403,
                detail=f"只能面向自己任教的年级发布（可选项: {'、'.join(sorted(grades)) or '无'}）",
            )
    if target_scope == "class" and target_class:
        gi = get_grade_by_name((target_grade or "").split(",")[0].strip())
        allowed = {str(c["name"]).replace("班", "").strip() for c in (get_teacher_classes(teacher, gi["id"]) if gi else [])}
        want_cls = _split_multi(target_class)
        if allowed and not set(want_cls) <= allowed:
            raise HTTPException(
                status_code=403,
                detail=f"只能面向自己任教的班级发布（可选项: {'、'.join(sorted(a for a in allowed if a)) or '无'}）",
            )
    if target_scope == "individual" and target_users:
        from backend.permission_service import is_student_in_teacher_scope
        for stu in _split_multi(target_users):
            if not is_student_in_teacher_scope(stu, teacher):
                raise HTTPException(status_code=403, detail=f"学生 {stu} 不在您的任教范围内")


def _announcement_item(row: tuple, creator_names: dict[str, str]) -> dict:
    return {
        "id": row[0],
        "creator_username": row[1],
        "creator_name": creator_names.get(row[1], row[1]),
        "title": row[2],
        "content": row[3],
        "target_role": row[4] or "all",
        "target_grade": row[5] or "",
        "target_class": row[6] or "",
        "priority": row[7] or "normal",
        "is_pinned": bool(row[8]),
        "created_at": row[9],
        "updated_at": row[10],
        "target_scope": row[11] if len(row) > 11 else "teacher_classes",
        "target_users": row[12] if len(row) > 12 else "",
    }


def _creator_name_map(creators: list[str]) -> dict[str, str]:
    """A5: 一次查出所有创建者姓名(旧实现每行一次查询)"""
    uniq = [c for c in dict.fromkeys(creators) if c]
    if not uniq:
        return {}
    ph = ",".join("?" for _ in uniq)
    rows = execute_query(
        f"SELECT username, COALESCE(NULLIF(name, ''), username) FROM users WHERE username IN ({ph})",
        tuple(uniq),
    )
    return {r[0]: r[1] for r in rows}


def _attach_read_counts(items: list[dict]) -> list[dict]:
    """批量给公告列表附加已读人数(一次查询, 避免 N+1)。"""
    if not items:
        return items
    ids = [int(it["id"]) for it in items if it.get("id")]
    if not ids:
        return items
    ph = ",".join("?" for _ in ids)
    rows = execute_query(
        f"SELECT announcement_id, COUNT(*) FROM announcement_reads "
        f"WHERE announcement_id IN ({ph}) GROUP BY announcement_id",
        tuple(ids),
    )
    counts = {r[0]: r[1] for r in rows}
    for it in items:
        it["read_count"] = counts.get(int(it["id"]), 0)
    return items

# ── 通知类型黑白名单 ──

def _get_enabled_notification_types() -> set[str]:
    """获取系统当前启用的通知类型，默认启用考试和系统通知。

    用 as_str_list 解包：配置若被写成 "exam,system" 字符串，直接 set() 会碎成
    单字符集合，导致所有通知被判为"未启用"而静默丢弃。
    """
    from backend.config_lists import as_str_list

    types = get_config_value("enabled_notification_types", ["exam", "system"])
    return set(as_str_list(types, ["exam", "system"]))


# 安全类通知不允许被关掉：管理员在配置页取消勾选"关怀提醒"，等于把学生危机通道
# 静默掐断——这类通知失效不会有任何报错，只有某个孩子被漏接。其余类型照旧尊重配置。
ALWAYS_ON_TYPES = {"care"}


def _is_notification_type_enabled(type_: str) -> bool:
    """判断某通知类型是否被系统启用（care 为安全类，强制开启）"""
    if type_ in ALWAYS_ON_TYPES:
        return True
    enabled = _get_enabled_notification_types()
    return type_ in enabled


# 活动类通知必须携带 source_type/source_id，否则"删除/重置活动"无法清理对应通知。
# 历史上全部调用方都没传（存量 notifications 行的 source_type 几乎全为空串），
# 导致各活动路由里按 source_type 清理通知的语句一直在空转。
# 新增调用点漏传时用下面的告警把问题暴露在日志里（每个类型只提示一次，避免刷屏）。
_ACTIVITY_NOTIFY_TYPES = {
    "exam", "quiz", "poll", "question", "task", "practice", "course_practice",
    "code", "discussion", "quick_quiz", "quest",
}
_MISSING_SOURCE_WARNED: set[str] = set()


def _warn_missing_source(func: str, type_: str, source_type: str, title: str) -> None:
    """活动类通知未带来源时告警（仅首次，不阻断发送）"""
    if source_type or type_ not in _ACTIVITY_NOTIFY_TYPES:
        return
    if type_ in _MISSING_SOURCE_WARNED:
        return
    _MISSING_SOURCE_WARNED.add(type_)
    logger.warning(
        f"[通知] {func}(type={type_}) 未传 source_type/source_id, 该通知无法随活动删除/重置被清理 "
        f"(样例: {title[:40]})"
    )


# ── 同一事件的重发保护窗 ──────────────────────────────────────────────
# 根因见 exam_router._claim_settlement: 后台批改器多进程并跑时, 同一份成绩会被收敛两遍,
# 学生与教师各收到 2 条一模一样的通知(2026-09-22 实例)。结算侧已加幂等标记, 这里是通知层
# 的最后一道兜底: 任何双写路径都不会再把同一条消息投递两次。
# 只对**带活动来源(source_type)**的通知生效 —— 公告/广播类是"老师故意重复发"的合法场景, 不拦。
# 设环境变量 SMARTKB_NOTIFY_DEDUPE_SEC=0 可整体关闭。
_NOTIFY_DEDUPE_SEC = int(os.environ.get("SMARTKB_NOTIFY_DEDUPE_SEC", "600"))


def _dedupe_keyable(source_type: str) -> bool:
    return _NOTIFY_DEDUPE_SEC > 0 and bool((source_type or "").strip())


def _dup_exists(recipient: str, type_: str, title: str, content: str,
                source_type: str, source_id: str) -> bool:
    """窗口内是否已给该收件人投递过完全相同的一条通知。"""
    if not _dedupe_keyable(source_type) or not (recipient and title):
        return False
    try:
        rows = execute_query(
            """SELECT id FROM notifications
                WHERE recipient_username = ? AND type = ? AND title = ?
                  AND COALESCE(content, '') = ? AND COALESCE(source_type, '') = ?
                  AND COALESCE(source_id, '') = ?
                  AND created_at >= datetime('now', ?, 'localtime')
                LIMIT 1""",
            (recipient, type_, title, content or "", source_type or "", source_id or "",
             f"-{_NOTIFY_DEDUPE_SEC} second"),
        )
        return bool(rows)
    except Exception as e:
        logger.debug(f"[通知] 重发检查失败, 按原逻辑投递: {e}")
        return False


def _already_notified(recipients: list[str], type_: str, title: str, content: str,
                      source_type: str, source_id: str) -> set:
    """批量通知用: 一次查回窗口内已经收到过同一条内容的人, 避免逐个查询。"""
    if not _dedupe_keyable(source_type) or not recipients or not title:
        return set()
    marks = ",".join("?" * len(recipients))
    try:
        rows = execute_query(
            f"""SELECT DISTINCT recipient_username FROM notifications
                 WHERE recipient_username IN ({marks}) AND type = ? AND title = ?
                   AND COALESCE(content, '') = ? AND COALESCE(source_type, '') = ?
                   AND COALESCE(source_id, '') = ?
                   AND created_at >= datetime('now', ?, 'localtime')""",
            (*recipients, type_, title, content or "", source_type or "", source_id or "",
             f"-{_NOTIFY_DEDUPE_SEC} second"),
        )
        return {r[0] for r in rows or []}
    except Exception as e:
        logger.debug(f"[通知] 批量重发检查失败, 按原逻辑投递: {e}")
        return set()


def create_notification(recipient: str, type_: str, title: str, content: str = "", related_link: str = "",
                        source_type: str = "", source_id: str = "", payload: str = ""):
    """创建一条通知（内部调用，会检查类型是否启用）"""
    _warn_missing_source("create_notification", type_, source_type, title)
    if not _is_notification_type_enabled(type_):
        return
    if _dup_exists(recipient, type_, title, content, source_type, source_id):
        logger.info(f"[通知] 窗口内已投递过相同内容, 跳过重发: {recipient} / {title[:40]}")
        return
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    try:
        execute_insert_update(
            """INSERT INTO notifications (recipient_username, type, title, content, related_link, is_read, created_at, source_type, source_id, payload)
               VALUES (?, ?, ?, ?, ?, 0, ?, ?, ?, ?)""",
            (recipient, type_, title, content, related_link, now, source_type, source_id, payload),
        )
    except Exception as e:
        logger.error(f"创建通知失败: {e}")


def notify_users(usernames: list[str], type_: str, title: str, content: str = "", related_link: str = "",
                 source_type: str = "", source_id: str = "", payload: str = "",
                 merge_unread: bool = False):
    """批量通知多个用户（使用批量插入优化性能，会检查类型是否启用）。

    merge_unread=True 时，若同一 type/source_type/source_id 在该用户下已有**未读**通知，
    则原地更新那一条（更新标题/正文/时间），不再堆叠新行 —— 用于「同一节课反复开课/重开」
    这类场景，学生通知里始终只有最新一条，按班合并、避免刷屏。
    """
    _warn_missing_source("notify_users", type_, source_type, title)
    if not usernames:
        return
    if not _is_notification_type_enabled(type_):
        # R10: 以前这里是静默 return, 教师发布测验/投票后一直等不到通知又查不到原因
        logger.info(f"[通知] 类型 {type_} 未在系统配置(通知类型)中启用, "
                    f"本次未投递 {len(usernames)} 人: {title[:40]}")
        return
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    usernames = list(dict.fromkeys(usernames))
    if merge_unread and source_type and source_id:
        # 按 (type, source, id) 合并未读：同一节课只保留一条，内容更新为最新一次
        existing: set[str] = set()
        for i in range(0, len(usernames), 400):
            part = usernames[i:i + 400]
            ph = ",".join("?" for _ in part)
            try:
                for r in execute_query(
                        f"SELECT recipient_username FROM notifications "
                        f"WHERE type=? AND source_type=? AND source_id=? AND is_read=0 "
                        f"AND recipient_username IN ({ph})",
                        tuple([type_, source_type, source_id] + part)):
                    existing.add(str(r[0]))
            except Exception as e:
                logger.warning(f"[通知] 合并检查失败: {e}")
        if existing:
            try:
                execute_batch([
                    ("UPDATE notifications SET title=?, content=?, related_link=?, created_at=? "
                     "WHERE recipient_username=? AND type=? AND source_type=? AND source_id=? AND is_read=0",
                     (title, content, related_link, now, u, type_, source_type, source_id))
                    for u in existing])
            except Exception as e:
                logger.warning(f"[通知] 合并更新失败: {e}")
            usernames = [u for u in usernames if u not in existing]
        if not usernames:
            logger.info(f"[通知] 已合并到未读通知 {len(existing)} 人: {title[:40]}")
            return
    else:
        dup = _already_notified(list(usernames), type_, title, content, source_type, source_id)
        if dup:
            logger.info(f"[通知] 窗口内已投递过 {len(dup)} 人, 本次跳过: {title[:40]}")
            usernames = [u for u in usernames if u not in dup]
        if not usernames:
            return
    sql = """INSERT INTO notifications
             (recipient_username, type, title, content, related_link, is_read, created_at, source_type, source_id, payload)
             VALUES (?, ?, ?, ?, ?, 0, ?, ?, ?, ?)"""
    try:
        ops = [(sql, (r, type_, title, content, related_link, now, source_type, source_id, payload))
               for r in usernames]
        execute_batch(ops)
    except Exception as e:
        logger.error(f"批量创建通知失败: {e}")


def notify_users_by_scope(
    creator_username: str,
    type_: str,
    title: str,
    content: str = "",
    related_link: str = "",
    target_scope: str = "teacher_classes",
    target_grade: str = "",
    target_class: str = "",
    target_users: str = "",
    source_type: str = "",
    source_id: str = "",
    merge_unread: bool = False,
):
    """
    根据目标范围参数向对应的学生发送通知
    复用 permission_service.get_students_by_scope 获取目标学生列表
    """
    _warn_missing_source("notify_users_by_scope", type_, source_type, title)
    students = get_students_by_scope(
        creator_username,
        target_scope=target_scope,
        target_grade=target_grade,
        target_class=target_class,
        target_users=target_users,
    )
    if not students:
        logger.info(f"通知按范围发送: 目标范围={target_scope}, 无匹配学生, 跳过通知")
        return

    usernames = [s["username"] for s in students]
    notify_users(usernames, type_, title, content, related_link, source_type=source_type, source_id=source_id,
                 merge_unread=merge_unread)


# ── 通知 API ──

@router.get("", summary="获取我的通知列表")
async def list_notifications(
    request: Request,
    unread_only: bool = Query(False, description="仅未读"),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
):
    """获取当前用户的通知列表"""
    user = get_current_user(request)
    username = user["username"]

    conditions = ["recipient_username = ?"]
    params = [username]

    if unread_only:
        conditions.append("is_read = 0")

    where = " AND ".join(conditions)

    # 总数
    count_result = execute_query(
        f"SELECT COUNT(*) FROM notifications WHERE {where}", tuple(params)
    )
    total = count_result[0][0] if count_result else 0

    # 列表
    offset = (page - 1) * page_size
    rows = execute_query(
        f"""SELECT id, type, title, content, related_link, is_read, created_at,
                   COALESCE(payload, '') AS payload
            FROM notifications WHERE {where}
            ORDER BY created_at DESC LIMIT ? OFFSET ?""",
        tuple(params + [page_size, offset]),
    )

    notifications = []
    for r in rows:
        notifications.append({
            "id": r[0],
            "type": r[1],
            "title": r[2],
            "content": r[3],
            "related_link": r[4],
            "is_read": bool(r[5]),
            "created_at": r[6],
            # payload: 可选的结构化文案标识，前端按当前语言渲染；空表示直接用 title/content
            "payload": r[7] or "",
        })

    return {
        "notifications": notifications,
        "total": total,
        "page": page,
        "page_size": page_size,
    }


@router.get("/unread-count", summary="获取未读通知数量")
async def unread_count(request: Request):
    """获取当前用户未读通知数量"""
    user = get_current_user(request)
    username = user["username"]

    rows = execute_query(
        "SELECT COUNT(*) FROM notifications WHERE recipient_username = ? AND is_read = 0",
        (username,),
    )
    count = rows[0][0] if rows else 0
    return {"unread_count": count}


@router.put("/{notification_id}/read", summary="标记通知为已读")
async def mark_read(notification_id: int, request: Request):
    """标记单条通知为已读"""
    user = get_current_user(request)
    username = user["username"]

    from backend.database import get_connection
    with get_connection() as conn:
        c = conn.cursor()
        c.execute(
            "UPDATE notifications SET is_read = 1 WHERE id = ? AND recipient_username = ?",
            (notification_id, username),
        )
        conn.commit()
        affected = c.rowcount

    logger.info(f"标记通知已读: id={notification_id}, username={username}, affected={affected}")
    if affected == 0:
        logger.warning(f"标记已读未找到通知: id={notification_id}, username={username}")

    return {"message": "已标记为已读"}


@router.put("/read-all", summary="标记所有通知为已读")
async def mark_all_read(request: Request):
    """标记当前用户所有通知为已读"""
    user = get_current_user(request)
    username = user["username"]

    execute_insert_update(
        "UPDATE notifications SET is_read = 1 WHERE recipient_username = ? AND is_read = 0",
        (username,),
    )
    return {"message": "全部标记为已读"}


@router.delete("/{notification_id}", summary="删除通知")
async def delete_notification(notification_id: int, request: Request):
    """删除一条通知"""
    user = get_current_user(request)
    username = user["username"]

    execute_insert_update(
        "DELETE FROM notifications WHERE id = ? AND recipient_username = ?",
        (notification_id, username),
    )
    return {"message": "通知已删除"}


@router.post("/batch-delete", summary="批量删除通知")
async def batch_delete_notifications(req: BatchDeleteRequest, request: Request):
    """批量删除当前用户的通知"""
    user = get_current_user(request)
    username = user["username"]
    ids = req.ids
    if not ids:
        return {"deleted": 0}
    # Build safe parameterized DELETE with IN clause
    placeholders = ",".join("?" for _ in ids)
    sql = f"DELETE FROM notifications WHERE id IN ({placeholders}) AND recipient_username = ?"
    params = tuple(ids) + (username,)
    execute_insert_update(sql, params)
    logger.info(f"批量删除通知: user={username}, count={len(ids)}")
    return {"deleted": len(ids)}


# ── 公告 API（管理员/教师）──

@router.post("/announcements/ai-generate", summary="AI 自动生成公告")
async def ai_generate_announcement(req: AiGenerateAnnouncement, request: Request):
    """AI 根据主题自动生成公告内容"""
    user = get_current_user(request)
    role = user.get("role", 2)
    if role not in (0, 1):
        raise HTTPException(status_code=403, detail="仅教师和管理员可用")

    role_desc = {"all": "全体用户", "teacher": "教师", "student": "学生"}.get(req.target_role, "全体用户")
    priority_desc = {"normal": "普通", "important": "重要", "urgent": "紧急", "low": "低"}.get(req.priority, "普通")

    prompt = f"""你是一位学校管理员。请根据以下要求撰写一份系统公告。

主题：{req.topic}
发布范围：{role_desc}
优先级：{priority_desc}
适用年级：{req.target_grade or '不限'}
适用班级：{req.target_class or '不限'}

请按以下 JSON 格式输出，不要包含其他文字：
{{
  "title": "公告标题（简洁醒目）",
  "content": "公告正文（支持 Markdown 格式，包括背景说明、具体内容和注意事项，200字以内）"
}}
"""

    import json
    from backend.api.chat_router import get_api_keys
    api_key, _ = get_api_keys(user["username"])
    if not api_key:
        return {"status": "error", "content": "AI 功能不可用：请配置 API Key"}

    from backend.api.ai_service import call_ai_async
    from backend.ai_task_manager import task_manager

    async def _do_generate() -> dict[str, Any]:
        try:
            # 注意：不注入技能 — 技能的结构化输出指令与 JSON 格式要求冲突
            result = await call_ai_async(prompt, api_key, json_mode=True, use_kb=False)
            if result:
                data = extract_json_from_text(result)
                if data:
                    return {"status": "ok", "data": data, "raw": result}
                return {"status": "error", "content": result}
            return {"status": "error", "content": "AI 未返回有效结果"}
        except Exception as e:
            logger.warning(f"AI 生成公告失败: {e}")
            return {"status": "error", "content": f"AI 调用出错: {str(e)}"}

    task_id = await task_manager.create_task(description="AI 生成公告", coro_factory=_do_generate)
    return {"task_id": task_id, "message": "AI 生成已提交，请稍后查询结果"}


@router.post("/announcements", summary="发布公告")
async def create_announcement(req: AnnouncementCreate, request: Request):
    """创建公告（管理员/教师）"""
    user = get_current_user(request)
    username = user["username"]
    role = user.get("role", 2)

    if role not in (0, 1):
        raise HTTPException(status_code=403, detail="权限不足")

    # A3: 校验字段与发布范围
    _validate_announcement(
        user, title=req.title, content=req.content, target_role=req.target_role,
        target_scope=req.target_scope, target_grade=req.target_grade,
        target_class=req.target_class, target_users=req.target_users, priority=req.priority,
    )

    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    announcement_id = execute_insert_update(
        """INSERT INTO announcements
           (creator_username, title, content, target_role, target_grade, target_class,
            target_scope, target_users, priority, is_pinned, created_at, updated_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (username, req.title, req.content, req.target_role, req.target_grade, req.target_class,
         req.target_scope, req.target_users, req.priority, 1 if req.is_pinned else 0, now, now),
    )

    logger.info(f"用户 {username} 发布公告: {req.title}")
    return {"message": "公告发布成功", "announcement_id": announcement_id}


@router.get("/announcements", summary="获取公告列表")
async def list_announcements(
    request: Request,
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    keyword: str = Query("", max_length=100),
    priority: str = Query("", max_length=20),
):
    """获取对当前用户可见的公告列表（支持关键词 + 优先级筛选）"""
    user = get_current_user(request)
    role = user.get("role", 2)
    user_info = execute_query(
        "SELECT grade, class FROM users WHERE username = ?",
        (user["username"],),
    )
    user_grade = user_info[0][0] if user_info else ""
    user_class = user_info[0][1] if user_info else ""

    # 根据不同角色，用不同的 SQL 查询可见公告
    # 先获取 total 总数
    total = 0

    cols = "id, creator_username, title, content, target_role, target_grade, target_class, priority, is_pinned, created_at, updated_at, target_scope, target_users"

    # 搜索/筛选条件（关键词命中标题或内容，优先级精确匹配）
    kw = (keyword or "").strip()
    pri = (priority or "").strip()
    filter_conds: list[str] = []
    filter_params: list = []
    if kw:
        filter_conds.append("(title LIKE ? OR content LIKE ?)")
        like = f"%{kw}%"
        filter_params.extend([like, like])
    if pri:
        filter_conds.append("priority = ?")
        filter_params.append(pri)

    if role == 0:
        # 管理员: 全部可见, SQL 侧分页
        if filter_conds:
            where = " AND ".join(filter_conds)
            total_row = execute_query(
                f"SELECT COUNT(*) FROM announcements WHERE {where}", tuple(filter_params))
            total = total_row[0][0] if total_row else 0
            rows = execute_query(
                f"""SELECT {cols} FROM announcements WHERE {where}
                    ORDER BY is_pinned DESC, created_at DESC
                    LIMIT ? OFFSET ?""",
                tuple(filter_params) + (page_size, (page - 1) * page_size),
            )
        else:
            total_row = execute_query("SELECT COUNT(*) FROM announcements")
            total = total_row[0][0] if total_row else 0
            rows = execute_query(
                f"""SELECT {cols} FROM announcements
                    ORDER BY is_pinned DESC, created_at DESC
                    LIMIT ? OFFSET ?""",
                (page_size, (page - 1) * page_size),
            )
        items = [_announcement_item(r, _creator_name_map([r[1] for r in rows])) for r in rows]
        _attach_read_counts(items)
        return {"announcements": items, "total": total, "page": page, "page_size": page_size}

    if role == 1:
        # 教师: 自己发布的公告 + 管理员发布且面向教师/全体的公告(A9)
        admin_names = [r[0] for r in execute_query("SELECT username FROM users WHERE role=0")]
        conds = ["creator_username = ?"]
        params: list = [user["username"]]
        if admin_names:
            ph = ",".join("?" for _ in admin_names)
            conds.append(f"(creator_username IN ({ph}) AND target_role IN ('all', 'teacher'))")
            params.extend(admin_names)
        where = "(" + " OR ".join(conds) + ")"
        # 叠加关键词/优先级筛选
        extra_conds = list(filter_conds)
        extra_params = list(filter_params)
        if extra_conds:
            where += " AND " + " AND ".join(extra_conds)
            params.extend(extra_params)
        total_row = execute_query(f"SELECT COUNT(*) FROM announcements WHERE {where}", tuple(params))
        total = total_row[0][0] if total_row else 0
        rows = execute_query(
            f"""SELECT {cols} FROM announcements WHERE {where}
                ORDER BY is_pinned DESC, created_at DESC
                LIMIT ? OFFSET ?""",
            tuple(params) + (page_size, (page - 1) * page_size),
        )
        items = [_announcement_item(r, _creator_name_map([r[1] for r in rows])) for r in rows]
        _attach_read_counts(items)
        return {"announcements": items, "total": total, "page": page, "page_size": page_size}

    # 学生(A1): 先把可见条件下推到 SQL, 再用统一的 target_scope 过滤器复核,
    # 最后才分页 —— 旧实现是"SQL 先 LIMIT/OFFSET -> 内存过滤 -> 再套一次 offset",
    # 于是第 2 页恒为空, total 也只是第一页过滤后的条数, 超出首页的公告对学生永久不可见。
    admin_names = [r[0] for r in execute_query("SELECT username FROM users WHERE role=0")]
    teacher_rows = execute_query(
        """SELECT DISTINCT ta.teacher_username FROM teacher_assignments ta
           JOIN users u ON u.grade_id = ta.grade_id
           WHERE u.username = ?
             AND (ta.class_id IS NULL OR ta.class_id = u.class_id)""",
        (user["username"],),
    )
    creators = admin_names + [r[0] for r in teacher_rows]
    if not creators:
        return {"announcements": [], "total": 0, "page": page, "page_size": page_size}

    ph = ",".join("?" for _ in creators)
    rows = execute_query(
        f"""SELECT {cols} FROM announcements
            WHERE creator_username IN ({ph})
              AND COALESCE(target_role, 'all') IN ('all', 'student')
            ORDER BY is_pinned DESC, created_at DESC""",
        tuple(creators),
    )
    items = [_announcement_item(r, _creator_name_map([r[1] for r in rows])) for r in rows]
    # A1b: 只保留面向学生/全体的公告, 并按目标范围过滤(与全站共享的可见性判定一致)
    items = [x for x in items if x["target_role"] in ("all", "student")]
    items = filter_activities_by_scope(items, user["username"])
    # 关键词/优先级筛选（学生侧在内存过滤后套用）
    if kw:
        items = [x for x in items if kw in (x.get("title") or "") or kw in (x.get("content") or "")]
    if pri:
        items = [x for x in items if (x.get("priority") or "") == pri]
    total = len(items)
    offset = (page - 1) * page_size
    paged = items[offset:offset + page_size]
    _attach_read_counts(paged)
    return {"announcements": paged, "total": total,
            "page": page, "page_size": page_size}


@router.put("/announcements/{announcement_id}", summary="更新公告")
async def update_announcement(announcement_id: int, req: AnnouncementUpdate, request: Request):
    """更新公告（管理员/教师）"""
    user = get_current_user(request)
    username = user["username"]
    role = user.get("role", 2)

    if role not in (0, 1):
        raise HTTPException(status_code=403, detail="权限不足")

    # 检查是否为创建者或管理员(A2: 不存在时给 404 而不是静默"已更新")
    ann = execute_query(
        "SELECT creator_username FROM announcements WHERE id = ?",
        (announcement_id,),
    )
    if not ann:
        raise HTTPException(status_code=404, detail="公告不存在")
    if role == 1 and ann[0][0] != username:
        raise HTTPException(status_code=403, detail="无权修改此公告")

    _validate_announcement(
        user,
        title=req.title, content=req.content, target_role=req.target_role,
        target_scope=req.target_scope, target_grade=req.target_grade,
        target_class=req.target_class, target_users=req.target_users, priority=req.priority,
    )

    updates = []
    params = []
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    for field, value in req.model_dump(exclude_none=True).items():
        if field == "is_pinned":
            updates.append(f"{field} = ?")
            params.append(1 if value else 0)
        else:
            updates.append(f"{field} = ?")
            params.append(value)

    if updates:
        updates.append("updated_at = ?")
        params.append(now)
        params.append(announcement_id)
        execute_insert_update(
            f"UPDATE announcements SET {', '.join(updates)} WHERE id = ?",
            tuple(params),
        )

    return {"message": "公告已更新"}


@router.delete("/announcements/{announcement_id}", summary="删除公告")
async def delete_announcement(announcement_id: int, request: Request):
    """删除公告（管理员/创建者）"""
    user = get_current_user(request)
    username = user["username"]
    role = user.get("role", 2)

    if role not in (0, 1):
        raise HTTPException(status_code=403, detail="权限不足")

    # A2: 旧实现对不存在的 id、以及教师删他人公告, 都返回"公告已删除"(0 行受影响) -> 误导性成功
    ann = execute_query("SELECT creator_username FROM announcements WHERE id = ?", (announcement_id,))
    if not ann:
        raise HTTPException(status_code=404, detail="公告不存在")
    if role == 1 and ann[0][0] != username:
        raise HTTPException(status_code=403, detail="仅公告创建者和管理员可删除")

    execute_insert_update("DELETE FROM announcements WHERE id = ?", (announcement_id,))
    execute_insert_update("DELETE FROM announcement_reads WHERE announcement_id = ?", (announcement_id,))
    logger.info(f"用户 {username} 删除公告 id={announcement_id}")
    return {"message": "公告已删除"}


@router.post("/announcements/batch-delete", summary="批量删除公告")
async def batch_delete_announcements(req: BatchDeleteRequest, request: Request):
    """批量删除公告（管理员删除任意，教师仅删除自己创建的）"""
    user = get_current_user(request)
    username = user["username"]
    role = user.get("role", 2)

    if role not in (0, 1):
        raise HTTPException(status_code=403, detail="权限不足")

    ids = [int(i) for i in req.ids if i]
    if not ids:
        return {"message": "未选择公告", "deleted": 0}

    ph = ",".join("?" for _ in ids)
    if role == 0:
        rows = execute_query(
            f"SELECT id FROM announcements WHERE id IN ({ph})", tuple(ids))
    else:
        # 教师只能删自己创建的
        rows = execute_query(
            f"SELECT id FROM announcements WHERE id IN ({ph}) AND creator_username=?",
            tuple(ids) + (username,))
    allowed = [r[0] for r in rows]
    if not allowed:
        return {"message": "没有可删除的公告", "deleted": 0}

    aph = ",".join("?" for _ in allowed)
    execute_insert_update(
        f"DELETE FROM announcements WHERE id IN ({aph})", tuple(allowed))
    execute_insert_update(
        f"DELETE FROM announcement_reads WHERE announcement_id IN ({aph})", tuple(allowed))
    logger.info(f"用户 {username} 批量删除公告 {len(allowed)} 条")
    return {"message": "删除成功", "deleted": len(allowed)}


@router.post("/announcements/{announcement_id}/read", summary="标记公告已读")
async def mark_announcement_read(announcement_id: int, request: Request):
    """当前用户标记某条公告为已读（幂等，重复标记不报错）"""
    user = get_current_user(request)
    username = user["username"]
    ann = execute_query("SELECT id FROM announcements WHERE id=?", (announcement_id,))
    if not ann:
        raise HTTPException(status_code=404, detail="公告不存在")
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    execute_insert_update(
        """INSERT OR IGNORE INTO announcement_reads (announcement_id, username, read_at)
           VALUES (?, ?, ?)""",
        (announcement_id, username, now),
    )
    return {"message": "已标记为已读"}


@router.get("/announcements/{announcement_id}/read-users", summary="查看公告已读名单")
async def announcement_read_users(announcement_id: int, request: Request):
    """查看某条公告的已读用户名单（管理员/创建者）"""
    user = get_current_user(request)
    role = user.get("role", 2)
    username = user["username"]

    if role not in (0, 1):
        raise HTTPException(status_code=403, detail="权限不足")
    ann = execute_query("SELECT creator_username FROM announcements WHERE id=?", (announcement_id,))
    if not ann:
        raise HTTPException(status_code=404, detail="公告不存在")
    if role == 1 and ann[0][0] != username:
        raise HTTPException(status_code=403, detail="无权查看")

    rows = execute_query(
        """SELECT ar.username, u.name, ar.read_at
           FROM announcement_reads ar
           LEFT JOIN users u ON u.username = ar.username
           WHERE ar.announcement_id=? ORDER BY ar.read_at DESC""",
        (announcement_id,),
    )
    return {
        "announcement_id": announcement_id,
        "read_count": len(rows),
        "read_users": [
            {"username": r[0], "name": r[1] or r[0], "read_at": r[2]}
            for r in rows
        ],
    }


# ═══════════════════════════════════════════════════════════
# AI 通知摘要（只读；不改变已读状态）
# ═══════════════════════════════════════════════════════════

@router.get("/ai-summary", summary="AI 生成通知摘要")
async def ai_notification_summary(
    request: Request,
    days: int = Query(7, ge=1, le=30, description="统计天数"),
    unread_only: bool = Query(False, description="仅未读"),
    refresh: int = Query(0, ge=0, le=1, description="1=强制重新生成"),
):
    user = get_current_user(request)
    username = user["username"]
    if not username:
        raise HTTPException(status_code=401, detail="未登录")

    scope_key = f"notif:v1:{username}:{days}:{1 if unread_only else 0}"

    from backend.ai_task_util import cached_report
    if not refresh:
        cached = cached_report("notification_summary", scope_key, max_age_hours=0.5)
        if cached:
            meta = cached.get("meta") or {}
            return {
                "cached": True,
                "report": cached.get("content") or "",
                "report_id": cached.get("id"),
                "generated_at": cached.get("created_at") or "",
                "summary": meta.get("summary") or {},
                "sources": meta.get("sources") or [],
            }

    from backend.notification_summary_service import build_notification_snapshot
    snap = build_notification_snapshot(username, days, unread_only)
    if int(snap["total"]) <= 0:
        return {
            "empty": True,
            "message": "这段时间没有符合条件的通知",
            "summary": {"total": 0, "unread": 0},
        }

    type_lines = "\n".join(
        f"{x['label']}：{x['count']} 条（未读 {x['unread']}）" for x in snap["by_type"]
    ) or "（无）"
    item_lines = "\n".join(
        f"{x['created_at'][:16]}｜{x['type_label']}｜{'未读' if not x['is_read'] else '已读'}｜"
        f"{x['title']}｜{x['content']}"
        for x in snap["items"]
    ) or "（无）"

    summary = {"total": snap["total"], "unread": snap["unread"]}

    from backend.ai_budget import budget
    from backend.prompts import build_ai_role
    from backend.prompts.notification_summary import NOTIFICATION_SUMMARY_PROMPT

    ai_role = build_ai_role(role_type="assistant", style="善于做信息归纳的")
    prompt = f"{ai_role}\n\n" + NOTIFICATION_SUMMARY_PROMPT.format(
        days=days,
        total=snap["total"],
        unread=snap["unread"],
        type_lines=type_lines,
        item_lines=item_lines,
    )

    from backend.ai_task_util import submit_report_task
    task_id = await submit_report_task(
        description="AI 通知摘要",
        prompt=prompt,
        dedupe_key=scope_key,
        cache_kind="notification_summary",
        cache_scope=scope_key,
        created_by=username,
        max_concurrent=2,
        max_tokens=budget("notification_summary"),
        temperature=0.2,
        reuse_completed=not bool(refresh),
        cache_meta={"summary": summary, "sources": snap["sources"]},
    )
    return {
        "cached": False,
        "task_id": task_id,
        "summary": summary,
        "sources": snap["sources"],
    }
