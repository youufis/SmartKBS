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
    # 分类型推送开关：{"morning": bool, "reminder": bool, "achievement": bool}
    push_prefs: Optional[dict] = None


# ═══════════════════════════════════════════════
# 学伴对话（SSE 流式）
# ═══════════════════════════════════════════════

@router.post("/companion/chat")
async def companion_chat(req: CompanionChatRequest, request: Request):
    """学伴对话端点（SSE 流式，自动注入学生画像）"""
    # 与智答同口径：允许「只发图片/附件」不提文字（学伴「拍一道题直接问」）
    if not req.prompt and not req.file_paths:
        raise HTTPException(status_code=400, detail="提示词或附件不能为空")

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

    # ── 人设 / 画像 / 快照 → system（由 _chat_event_generator 分层组稿），用户原话单独成 user ──
    # 2027-01（docs/companion-assistant-review S1）：旧做法把整段系统提示词拼进 user 消息
    # （"学生说：xxx"），人设每个用户轮次都在历史里复读。建模（画像 8+ 查询 / 教师快照）是
    # 同步重活，移出事件循环（S7）。
    from starlette.concurrency import run_in_threadpool
    system_prompt = await run_in_threadpool(_build_companion_system_prompt, username, role, request, req.prompt)

    # 教师/管理员走 assistant 场景（技能映射不含 socratic-tutor「禁止直接给出答案」），
    # 学生走 companion 场景（保留引导式技能）。技能注入的唯一入口仍在 _chat_event_generator。
    if role in (0, 1):
        scene_name = "assistant"
    else:
        scene_name = "companion"

    # ── S3：教师助教联网（P2）——与智答同一套「按提示词自动判定」，不新增手动开关 ──
    # web_need.decide 很保守：教案/出题/学情/校本等一律不联网，只对「最新/政策/今年/高考…」放行。
    # 学生学伴（scene=companion）不开联网：保持引导式讲题的可控性与延迟。
    web_flag, web_reason = False, "assistant_off"
    if role in (0, 1):
        try:
            from backend.api.ai_service import web_search_available
            from backend import web_need
            if bool(get_config_value("AI_WEB_SEARCH_ENABLED", True)):
                web_flag, web_reason = web_need.decide(
                    req.prompt, has_files=bool(req.file_paths), available=web_search_available())
            else:
                web_reason = "master_off"
            logger.info(f"[联网自动] user={username} scene=assistant need={web_flag} reason={web_reason} "
                        f"prompt={(req.prompt or '')[:80]}")
        except Exception as e:
            logger.debug(f"[联网自动] 助教判定失败（按不联网）: {e}")
            web_flag, web_reason = False, "decide_error"

    # 调用流式对话生成器（与智答模式共用 _chat_event_generator）
    inner = _chat_event_generator(
            prompt=req.prompt,
            file_paths=req.file_paths,
            session_id=req.session_id,
            username=username,
            user_payload=None,  # 学伴/助手已有自己的 system_prompt，避免 enhance 二次包装
            dashscope_api_key=dashscope_api_key,
            context_enhance=req.context_enhance,
            use_agent=req.use_agent,
            memory_prompt=req.prompt,
            scene=scene_name,
            award_chat_title="学伴对话",
            system_prompt=system_prompt,
            web_search=web_flag,
            web_search_reason=web_reason,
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


def _build_companion_system_prompt(username: str, role: int, request=None, prompt: str = "") -> str:
    """构建「学伴 / 教学助手」的 system 提示词（不含用户提问；提问由分层组稿单独成 user 消息）

    - 学生（role=2）：学伴人设 + 学生画像 + 长期记忆
    - 教师/管理员：教学工具型人设 + 教学快照（侧栏同源指标 / 班级最近考试 / 薄弱点等）
    """
    if role == 2:
        return build_companion_system_prompt(username)
    if role in (0, 1):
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
        # 教学快照：任教范围 / 侧栏同源指标 / 班级最近考试 / 待批改 / 薄弱知识点
        try:
            from backend.teacher_context import build_teacher_snapshot
            snapshot = build_teacher_snapshot(username, role, request, prompt)
        except Exception:
            snapshot = ""
        snap_txt = f"\n\n{snapshot}\n（引用快照数据作答；快照未覆盖的明确说明暂缺，不要捏造。）" if snapshot else ""
        # 教师偏好（P2 · T5）：学段 / 默认学科 / 默认收卷时长与总分（未设置则空）
        try:
            from backend.api.assistant_router import prefs_prompt_block
            prefs_txt = prefs_prompt_block(username)
        except Exception:
            prefs_txt = ""
        return f"{role_header}{TEACHER_COMPANION_PROMPT.format(teacher_name=teacher_name)}{snap_txt}{prefs_txt}"
    return ""


def _error_stream(msg: str):
    """生成错误流"""
    yield f"data: {json.dumps({'type': 'error', 'content': msg})}\n\n"


# ═══════════════════════════════════════════════
# 学伴配置
# ═══════════════════════════════════════════════

@router.get("/companion/config", summary="获取学伴配置")
async def get_config(request: Request):
    """获取当前学生的学伴配置（学伴是学生专属；教师/管理员 403）"""
    user = get_current_user(request)
    username = user["username"]
    if user.get("role", 2) != 2:
        raise HTTPException(status_code=403, detail="学伴配置仅学生本人可用")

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
    """更新学伴配置（仅学生本人）"""
    user = get_current_user(request)
    username = user["username"]
    if user.get("role", 2) != 2:
        raise HTTPException(status_code=403, detail="学伴配置仅学生本人可用")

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
        # HH:MM（唤醒时间：之前不推问候，到点后首次登录才推）
        import re
        wt = str(req.wakeup_time).strip()
        if not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", wt):
            raise HTTPException(status_code=400, detail="唤醒时间格式应为 HH:MM（如 08:00）")
        update_data["wakeup_time"] = wt
    if req.push_prefs is not None:
        if not isinstance(req.push_prefs, dict):
            raise HTTPException(status_code=400, detail="push_prefs 需为对象")
        unknown = set(req.push_prefs) - {"morning", "reminder", "achievement"}
        if unknown:
            raise HTTPException(status_code=400, detail=f"push_prefs 仅支持 morning / reminder / achievement，收到 {sorted(unknown)}")
        update_data["push_prefs"] = {k: bool(v) for k, v in req.push_prefs.items()}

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

    # 教师/管理员可查看指定学生（必须带 student_username；不带则 403，
    # 不再给教师返回一份学生语义的「自己的学伴画像」）
    target = username
    if role in (0, 1):
        student = request.query_params.get("student_username", "")
        if not student:
            raise HTTPException(status_code=403, detail="学伴画像仅学生本人可用；教师请带 student_username 查看学生画像")
        if student != username:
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
    """手动刷新学生画像缓存（仅学生本人）"""
    user = get_current_user(request)
    username = user["username"]
    if user.get("role", 2) != 2:
        raise HTTPException(status_code=403, detail="仅学生本人可刷新学伴画像")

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
def check_morning_push(request: Request):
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


# ═══════════════════════════════════════════════
# 学伴学习目标（P2 · 目标闭环；仅学生本人）
# ═══════════════════════════════════════════════

class GoalCreate(BaseModel):
    title: str = ""
    metric: str = "manual"
    target_value: float = 0
    due_date: str = ""


class GoalUpdate(BaseModel):
    action: str = ""            # done | drop | reopen
    title: Optional[str] = None
    target_value: Optional[float] = None
    due_date: Optional[str] = None


def _require_student(user: dict) -> str:
    if user.get("role", 2) != 2:
        raise HTTPException(status_code=403, detail="学习目标仅学生本人可用")
    return user["username"]


@router.get("/companion/goals", summary="我的学习目标（含进度）")
async def get_goals(request: Request):
    from backend.companion_goals import list_goals, GOAL_METRICS, MAX_ACTIVE_GOALS, METRIC_LABELS
    username = _require_student(get_current_user(request))
    return {
        "goals": list_goals(username),
        "metrics": [{"key": k, "label": METRIC_LABELS[k]} for k in GOAL_METRICS],
        "max_active": MAX_ACTIVE_GOALS,
    }


@router.post("/companion/goals", summary="新建学习目标")
async def create_goal_api(req: GoalCreate, request: Request):
    from backend.companion_goals import create_goal
    username = _require_student(get_current_user(request))
    try:
        goal = create_goal(username, req.title, req.metric, req.target_value, req.due_date)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return {"goal": goal}


@router.put("/companion/goals/{goal_id}", summary="更新 / 达成 / 放弃 / 重开学习目标")
async def update_goal_api(goal_id: int, req: GoalUpdate, request: Request):
    from backend.companion_goals import update_goal
    username = _require_student(get_current_user(request))
    try:
        goal = update_goal(username, goal_id, action=req.action or "", title=req.title,
                           target_value=req.target_value, due_date=req.due_date)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return {"goal": goal}


@router.delete("/companion/goals/{goal_id}", summary="删除学习目标")
async def delete_goal_api(goal_id: int, request: Request):
    from backend.companion_goals import delete_goal
    username = _require_student(get_current_user(request))
    delete_goal(username, goal_id)
    return {"success": True}


# ═══════════════════════════════════════════════
# 教学助手产出落地（P2 · T4；仅教师/管理员）
# ═══════════════════════════════════════════════

class ArtifactCreate(BaseModel):
    title: str = ""
    content_md: str = ""
    kind: str = "other"


def _require_staff(user: dict) -> str:
    if user.get("role") not in (0, 1):
        raise HTTPException(status_code=403, detail="仅教师/管理员可保存教学助手产出")
    return user["username"]


@router.post("/companion/artifacts", summary="把助手回答存为我的网页资源")
async def save_artifact(req: ArtifactCreate, request: Request):
    from backend.companion_artifacts import save_artifact_html
    username = _require_staff(get_current_user(request))
    try:
        info = save_artifact_html(username, req.title, req.content_md, req.kind)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return {"success": True, **info}


@router.post("/companion/artifacts/export-docx", summary="把助手回答导出为 Word（.docx）")
async def export_artifact_docx(req: ArtifactCreate, request: Request):
    from backend.ai_report_cache import docx_response
    username = _require_staff(get_current_user(request))
    content = str(req.content_md or "").strip()
    if not content:
        raise HTTPException(status_code=400, detail="内容不能为空")
    if len(content) > 60000:
        raise HTTPException(status_code=400, detail="内容过长（限 60000 字）")
    title = str(req.title or "").strip()[:60] or "教学助手成果"
    filename = title + ".docx"
    return docx_response(title, "由 AI 教学助手生成", content, filename)
