"""
AI 学伴 API 路由
提供学伴对话、配置管理、推送消息等接口
"""
import json
import os
import threading
from datetime import datetime
from typing import Any, Optional

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

from backend.api.chat_router import (
    get_api_keys,
    _chat_event_generator,
    _filter_allowed_file_paths,
    _max_chat_attachments,
    _MAX_PROMPT_CHARS,
)
from backend.permission_service import is_student_in_teacher_scope
from backend.api.config_router import get_config_value
from backend.api.dependencies import get_current_user
from backend.companion_profile import (
    get_config as get_companion_config,
    update_config as update_companion_config,
    get_personality_list,
    is_enabled,
)
from backend.companion_memory import (
    get_student_profile,
    build_companion_system_prompt,
    clear_profile_cache,
)
from backend import safety_care
from backend.companion_push import (
    get_unread_pushes,
    mark_push_read,
    mark_all_pushes_read,
    get_unread_push_count,
    get_push_list,
    delete_push,
    batch_delete_push,
    push_morning_greeting,
)
from backend.logger import logger
from backend.database import execute_query

router = APIRouter()


class CompanionChatRequest(BaseModel):
    prompt: str = ""
    file_paths: list[str] = []
    session_id: Optional[str] = None
    context_enhance: bool = False
    use_agent: bool = True


class CompanionConfigUpdate(BaseModel):
    enabled: Optional[bool] = None
    personality: Optional[str] = None
    companion_name: Optional[str] = None
    avatar_style: Optional[str] = None
    wakeup_time: Optional[str] = None


# ═══════════════════════════════════════════════
# 学伴对话（SSE 流式）
# ═══════════════════════════════════════════════

@router.post("/companion/chat")
async def companion_chat(req: CompanionChatRequest, request: Request):
    """学伴对话端点（SSE 流式，自动注入学生画像）"""
    if not req.prompt:
        raise HTTPException(status_code=400, detail="提示词不能为空")

    user = get_current_user(request)
    username = user["username"]
    role = user.get("role", 2)

    if len(req.prompt) > _MAX_PROMPT_CHARS:
        raise HTTPException(status_code=400, detail=f"提问内容过长（限 {_MAX_PROMPT_CHARS} 字）")
    # C7: 与智答模式一致, 附件只允许指向本人上传目录
    req.file_paths = _filter_allowed_file_paths(req.file_paths, username)
    max_attachments = _max_chat_attachments()
    if len(req.file_paths) > max_attachments:
        raise HTTPException(status_code=400, detail=f"单次最多携带 {max_attachments} 个附件")

    # 仅学生可使用学伴完整功能；教师/管理员可体验但无画像
    if role not in (0, 1, 2):
        raise HTTPException(status_code=403, detail="无权限使用学伴功能")

    # ── 关怀闸（与探索画布同口径）：安全判定先于配额、开关与 Key 检查 ──
    if role == 2:
        care_tag = safety_care.should_care(user, req.prompt)
        if care_tag:
            safety_care.notify_care(
                user, tag=care_tag, title="学伴·关怀提醒",
                link="/chat?companion=1", source_type="companion_care",
                scene_label="AI 学伴对话")
            return StreamingResponse(_care_stream(), media_type="text/event-stream")

    # 检查学伴是否启用
    if role == 2 and not is_enabled(username):
        return StreamingResponse(
            _error_stream("学伴已关闭，请在设置中启用后再使用"),
            media_type="text/event-stream",
        )

    # AI 对话权限检查（与智答模式共享同一权限配置）
    if role != 0:
        allowed_roles = get_config_value("ENABLE_AI_CHAT_FOR_ROLES", [1, 2])
        if role not in allowed_roles:
            role_name = "教师" if role == 1 else "学生"
            return StreamingResponse(
                _error_stream(f"AI 对话功能已对{role_name}关闭，请联系管理员开启"),
                media_type="text/event-stream",
            )

    # 请求限流（与智答模式共享每日次数）
    from backend.utils import check_user_daily_requests
    allowed, remaining = check_user_daily_requests(username, role)
    if not allowed:
        from backend.utils import get_limit_config
        _, max_req = get_limit_config()
        return StreamingResponse(
            _error_stream(f"今日请求次数已达上限 ({max_req}次)"),
            media_type="text/event-stream",
        )

    # 积分奖励与智答模式一致：由 _chat_event_generator 在回答产出后统一发放
    dashscope_api_key, _ = get_api_keys(username)
    if not dashscope_api_key:
        return StreamingResponse(
            _error_stream("API Key 未配置，请管理员在「系统配置」中填写"),
            media_type="text/event-stream",
        )

    # 构建学伴增强提示词（含画像/人格/教学助手提示词）
    enhanced_prompt = _build_companion_prompt_with_profile(req.prompt, username, role)
    # 技能注入的唯一入口在 _chat_event_generator（scene="companion" 分支）；
    # 这里曾额外注入过一次技能段，导致每条学伴消息带两份技能段（含两份护栏头），
    # 且 skill_usage 统计翻倍——2026-11-28 治理移除。

    # 调用流式对话生成器（与智答模式共用 _chat_event_generator）
    # 注意：user_payload=None 避免 enhance_prompt_with_user_context 二次包装，
    # 因为学伴/助手模式已有自己的系统提示词
    inner = _chat_event_generator(
            prompt=enhanced_prompt,
            file_paths=req.file_paths,
            session_id=req.session_id,
            username=username,
            user_payload=None,  # 学伴/助手已有自己的系统提示词，避免 enhance 二次包装
            dashscope_api_key=dashscope_api_key,
            context_enhance=req.context_enhance,
            use_agent=req.use_agent,
            memory_prompt=req.prompt,
            scene="companion",
            award_chat_title="学伴对话",
        )
    return StreamingResponse(
        _companion_stream_wrapper(inner, user, req.prompt, dashscope_api_key),
        media_type="text/event-stream",
    )


def _care_stream():
    """命中关怀规则时的固定应答（不耗模型、不占配额）"""
    yield f"data: {json.dumps({'type': 'delta', 'content': safety_care.CARE_REPLY}, ensure_ascii=False)}\n\n"
    yield f"data: {json.dumps({'type': 'done', 'session_id': ''}, ensure_ascii=False)}\n\n"


def _companion_stream_wrapper(inner, user: dict, user_prompt: str, api_key: str):
    """透传 SSE 帧，同时做两件事：
    1) 摘掉模型输出的 [[CARE_SIGNAL]] 软标记（增量协议下按累计文本净化后再发差值），
       命中则零原文通知管理员；
    2) 学生轮次结束后，后台线程抽取长期记忆（偏好/目标/困难/情绪/事实）。
    """
    username = user.get("username", "")
    role = int(user.get("role", 2) or 2)
    acc, sent, mark_hit = "", 0, False
    for frame in inner:
        if isinstance(frame, bytes):
            frame = frame.decode("utf-8", "ignore")
        payload = frame[6:].strip() if frame.startswith("data: ") else ""
        obj = None
        if payload:
            try:
                obj = json.loads(payload)
            except Exception:
                obj = None
        if obj is None:
            yield frame
            continue
        ftype = obj.get("type")
        if ftype == "delta" and isinstance(obj.get("content"), str):
            acc += obj["content"]
            cleaned, hit = safety_care.scrub(acc)
            if hit:
                mark_hit = True
            out = cleaned[sent:]
            sent = len(cleaned)
            if out:
                yield f"data: {json.dumps({'type': 'delta', 'content': out}, ensure_ascii=False)}\n\n"
            continue
        if ftype == "done":
            if mark_hit:
                try:
                    safety_care.notify_care(
                        user, tag="model_mark", title="学伴·关怀提醒",
                        link="/chat?companion=1", source_type="companion_care",
                        scene_label="AI 学伴对话")
                except Exception:
                    pass
            if role == 2 and acc and user_prompt:
                threading.Thread(
                    target=_extract_memories_safe,
                    args=(username, user_prompt, acc, api_key), daemon=True,
                ).start()
        yield frame


def _extract_memories_safe(username: str, user_prompt: str, ai_text: str, api_key: str):
    try:
        from backend.companion_memory import extract_and_save_memories
        extract_and_save_memories(username, user_prompt, ai_text, api_key)
    except Exception as e:
        logger.debug(f"学伴记忆抽取线程异常: {e}")


def _build_companion_prompt_with_profile(user_prompt: str, username: str, role: int) -> str:
    """将用户提示词与学伴系统提示词合并

    为学生注入完整的画像信息，为教师使用教学助手提示词
    """
    if role == 2:
        # 学生 → 注入学伴系统提示词 + 画像
        system_prompt = build_companion_system_prompt(username)
        return f"{system_prompt}\n\n---\n\n学生说：{user_prompt}"
    elif role in (0, 1):
        # 教师/管理员 → 使用教学助手提示词
        from backend.prompts.companion import TEACHER_COMPANION_PROMPT
        from backend.prompts import build_ai_role
        from backend.permission_service import get_teacher_subjects
        from backend.database import execute_query
        # 获取教师任教学科，构建动态角色
        teacher_subjects = get_teacher_subjects(username)
        ai_role = build_ai_role(subjects=teacher_subjects, role_type="assistant")
        name_row = execute_query("SELECT name FROM users WHERE username=?", (username,))
        teacher_name = name_row[0][0] if name_row and name_row[0][0] else username
        role_label = "管理员" if role == 0 else "老师"
        role_header = f"{ai_role}，你是{teacher_name}的教学助手。" if teacher_subjects else ""
        # 教学快照：让助手拿到任教范围/近期考试/待批改/班级薄弱点等实时数据
        try:
            from backend.teacher_context import build_teacher_snapshot
            snapshot = build_teacher_snapshot(username, role)
        except Exception:
            snapshot = ""
        snap_txt = f"\n\n{snapshot}\n（引用快照数据作答；快照未覆盖的明确说明暂缺，不要捏造。）" if snapshot else ""
        return f"{role_header}{TEACHER_COMPANION_PROMPT.format(teacher_name=teacher_name)}{snap_txt}\n\n---\n\n{role_label}说：{user_prompt}"


def _error_stream(msg: str):
    """生成错误流"""
    yield f"data: {json.dumps({'type': 'error', 'content': msg})}\n\n"


# ═══════════════════════════════════════════════
# 学伴配置
# ═══════════════════════════════════════════════

@router.get("/companion/config", summary="获取学伴配置")
async def get_config(request: Request):
    """获取当前学生的学伴配置"""
    user = get_current_user(request)
    username = user["username"]

    config = get_companion_config(username)
    # 添加额外信息（仅 GET 返回这些运行时数据）
    profile = get_student_profile(username)
    config["student_name"] = profile.get("name", username)
    config["personality_list"] = get_personality_list()
    unread_count = get_unread_push_count(username)
    config["unread_push_count"] = unread_count

    return config


@router.put("/companion/config", summary="更新学伴配置")
async def update_config(req: CompanionConfigUpdate, request: Request):
    """更新学伴配置"""
    user = get_current_user(request)
    username = user["username"]

    update_data = {}
    if req.enabled is not None:
        update_data["enabled"] = req.enabled
    if req.personality is not None:
        valid_personalities = {"encouraging", "rigorous", "humorous"}
        if req.personality not in valid_personalities:
            raise HTTPException(status_code=400, detail=f"无效的人格类型，可选: {', '.join(valid_personalities)}")
        update_data["personality"] = req.personality
        # 切换人格时清除画像缓存，使新人格立即生效
        clear_profile_cache(username)
    if req.companion_name is not None:
        if not req.companion_name.strip() or len(req.companion_name.strip()) > 10:
            raise HTTPException(status_code=400, detail="学伴名称限 1-10 个字符")
        update_data["companion_name"] = req.companion_name.strip()
    if req.avatar_style is not None:
        update_data["avatar_style"] = req.avatar_style
    if req.wakeup_time is not None:
        update_data["wakeup_time"] = req.wakeup_time

    if not update_data:
        raise HTTPException(status_code=400, detail="没有提供要更新的字段")

    result = update_companion_config(username, update_data)
    # 返回完整配置（companion_profile.get_config 已含 personality_label）
    return {"success": True, "config": result}


# ═══════════════════════════════════════════════
# 学生画像
# ═══════════════════════════════════════════════

@router.get("/companion/profile", summary="获取学伴画像摘要")
async def get_profile(request: Request):
    """获取当前学生的学伴画像摘要"""
    user = get_current_user(request)
    username = user["username"]
    role = user.get("role", 2)

    # 教师/管理员可查看指定学生
    target = username
    if role in (0, 1):
        student = request.query_params.get("student_username", "")
        if student and student != username:
            # C6: 教师只能看自己任教范围内的学生画像(与积分/档案口径统一)
            if role == 1 and not is_student_in_teacher_scope(student, username):
                raise HTTPException(status_code=403, detail="无权查看该学生的学伴画像")
            target = student

    profile = get_student_profile(target)
    config = get_companion_config(target)
    return {
        "profile": profile,
        "config": config,
    }


@router.post("/companion/refresh", summary="刷新学伴画像")
async def refresh_profile(request: Request):
    """手动刷新学生画像缓存"""
    user = get_current_user(request)
    username = user["username"]

    clear_profile_cache(username)
    profile = get_student_profile(username)
    return {"success": True, "message": "画像已刷新", "profile": profile}


# ═══════════════════════════════════════════════
# 推送消息
# ═══════════════════════════════════════════════

@router.get("/companion/push", summary="获取学伴推送消息")
async def get_push_messages(request: Request):
    """获取当前学生的学伴推送消息"""
    user = get_current_user(request)
    username = user["username"]

    pushes = get_unread_pushes(username)
    return {"pushes": pushes, "total": len(pushes)}


@router.put("/companion/push/{push_id}/read", summary="标记推送已读")
async def read_push(push_id: int, request: Request):
    """标记单条推送为已读"""
    user = get_current_user(request)
    username = user["username"]

    mark_push_read(push_id, username)
    return {"success": True}


@router.put("/companion/push/read-all", summary="标记所有推送已读")
async def read_all_pushes(request: Request):
    """标记所有推送为已读"""
    user = get_current_user(request)
    username = user["username"]

    mark_all_pushes_read(username)
    return {"success": True}


@router.get("/companion/push/unread-count", summary="获取未读推送数量")
async def unread_push_count(request: Request):
    """获取未读推送数量"""
    user = get_current_user(request)
    username = user["username"]

    count = get_unread_push_count(username)
    return {"count": count}


@router.get("/companion/push/list", summary="获取推送消息列表（分页）")
async def push_list(
    request: Request,
    page: int = 1,
    page_size: int = 20,
    unread_only: bool = False,
):
    """获取推送消息列表，支持分页和已读/未读筛选"""
    user = get_current_user(request)
    username = user["username"]

    items, total = get_push_list(username, page, page_size, unread_only)
    return {"pushes": items, "total": total, "page": page, "page_size": page_size}


@router.delete("/companion/push/{push_id}", summary="删除推送消息")
async def delete_push_message(push_id: int, request: Request):
    """删除一条推送消息"""
    user = get_current_user(request)
    username = user["username"]

    delete_push(push_id, username)
    return {"success": True}


@router.post("/companion/push/batch-delete", summary="批量删除推送消息")
async def batch_delete_pushes(request: Request):
    """批量删除当前用户的学伴推送消息"""
    body = await request.json()
    raw_ids = body.get("ids", []) if isinstance(body, dict) else []
    push_ids = [int(x) for x in raw_ids if str(x).lstrip("-").isdigit()]
    user = get_current_user(request)
    username = user["username"]
    if not push_ids:
        return {"success": True, "deleted": 0}
    batch_delete_push(push_ids, username)
    logger.info(f"批量删除推送: user={username}, count={len(push_ids)}")
    return {"success": True, "deleted": len(push_ids)}


@router.post("/companion/push/check-morning", summary="检查并发送早安推送")
async def check_morning_push(request: Request):
    """登录时调用：检查是否需要发送早安推送"""
    user = get_current_user(request)
    username = user["username"]
    role = user.get("role", 2)

    if role != 2:
        return {"skipped": True, "reason": "仅学生触发"}

    student_name = user.get("name", username)
    push_morning_greeting(username, student_name)

    return {"success": True}


# ═══════════════════════════════════════════════
# 内部帮助函数
# ═══════════════════════════════════════════════


