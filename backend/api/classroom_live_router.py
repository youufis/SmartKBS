# -*- coding: utf-8 -*-
"""课堂实况（学生端只读）· API 路由

学生端只走 `GET /api/classroom-live/state`：后端按登录学生所在班级返回当前直播频道快照。
教师端开关/心跳/关闭走 `/api/classroom-live/{activity}/start|heartbeat|stop`，权限口径与
课堂抽问/课堂闯关原页面一致（复用 rollcall 的任教范围判定）。
"""
from __future__ import annotations

import time
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse

from backend import classroom_live as clive
from backend.api.dependencies import get_current_user
from backend.auth import ROLE_ADMIN, ROLE_STUDENT, ROLE_TEACHER

router = APIRouter()


def _no_store(payload: dict[str, Any]) -> JSONResponse:
    return JSONResponse(content=payload, headers={"Cache-Control": "no-store"})


def _require_activity(activity: str) -> str:
    if activity not in clive.VALID_ACTIVITIES:
        raise HTTPException(status_code=404, detail="未知的课堂活动类型")
    return activity


def _teacher_scope(request: Request, user: dict[str, Any], body: dict[str, Any]) -> tuple[str, str, str]:
    """与 class_drill / class_ladder 的 _scope_from_request 同口径，另挡掉非教师角色。"""
    role_val = user.get("role")
    role = ROLE_STUDENT if role_val is None else int(role_val)
    if role not in (ROLE_ADMIN, ROLE_TEACHER):
        raise HTTPException(status_code=403, detail="仅教师可控制学生端观看")
    from backend.api.rollcall_router import (
        _get_rollcall_teacher,
        _is_teacher_allowed,
        _normalize_grade_class,
    )
    grade, cls = _normalize_grade_class(body.get("grade", ""), body.get("class", ""))
    teacher = _get_rollcall_teacher(request, user, body)
    if not grade or not cls:
        raise HTTPException(status_code=400, detail="请先选择年级和班级")
    if role != ROLE_ADMIN and not _is_teacher_allowed(user["username"], grade, cls):
        raise HTTPException(status_code=403, detail="无权操作该班级")
    return teacher, grade, cls


def _viewer_scope(request: Request, user: dict[str, Any]) -> dict[str, str] | None:
    """返回学生/教师预览要读取的班级；None 表示学生未绑定班级。"""
    role_val = user.get("role")
    role = ROLE_STUDENT if role_val is None else int(role_val)
    if role == ROLE_STUDENT:
        sc = clive.resolve_student_scope(user["username"])
        if not sc or not sc.get("grade") or not sc.get("class"):
            return None
        return sc

    # 教师/管理员预览：只有显式传入 grade/class 才查，且必须过任教范围校验。
    grade_raw = str(request.query_params.get("grade") or "").strip()
    cls_raw = str(request.query_params.get("class") or "").strip()
    if not grade_raw or not cls_raw:
        return {"grade": "", "class": "", "name": ""}
    from backend.api.rollcall_router import _is_teacher_allowed, _normalize_grade_class
    grade, cls = _normalize_grade_class(grade_raw, cls_raw)
    if role != ROLE_ADMIN and not _is_teacher_allowed(user["username"], grade, cls):
        raise HTTPException(status_code=403, detail="无权预览该班级")
    return {"grade": grade, "class": cls, "name": ""}


def _decorate_channel(row: dict[str, Any], now: float) -> dict[str, Any] | None:
    activity = str(row.get("activity") or "")
    raw = clive.decode_json(row.get("state_json"), {})
    if activity == clive.ACTIVITY_DRILL:
        from backend.api.class_drill_router import build_drill_live_public_state
        state = build_drill_live_public_state(raw, now)
    elif activity == clive.ACTIVITY_LADDER:
        from backend.api.class_ladder_router import build_ladder_live_public_state
        state = build_ladder_live_public_state(row, raw, now)
    elif activity == clive.ACTIVITY_ROLLCALL:
        from backend.api.rollcall_router import build_rollcall_live_public_state
        state = build_rollcall_live_public_state(raw, now)
    elif activity == clive.ACTIVITY_REVIEW:
        from backend.api.review_router import build_review_live_public_state
        state = build_review_live_public_state(row, raw, now)
    else:
        return None
    if not isinstance(state, dict):
        return None
    return {
        "id": int(row.get("id") or 0),
        "activity": activity,
        "status": str(row.get("status") or clive.STATUS_LIVE),
        "seq": int(row.get("seq") or 0),
        "teacher_name": str(state.get("teacher_name") or clive.display_name(row.get("teacher_username") or "")),
        "grade": str(row.get("grade") or ""),
        "class_name": str(row.get("class_name") or ""),
        "subject": str(state.get("subject") or row.get("subject") or ""),
        "topic": str(state.get("topic") or row.get("topic") or ""),
        "updated_at": row.get("updated_at"),
        "expires_at": row.get("expires_at"),
        "state": state,
    }


@router.get("/state", summary="学生端课堂实况（只读快照）")
async def live_state(request: Request):
    user = get_current_user(request)
    now = time.time()
    scope = _viewer_scope(request, user)
    if scope is None or not scope.get("grade") or not scope.get("class"):
        return _no_store({
            "server_time": now,
            "class_bound": scope is not None,
            "channels": [],
        })

    rows = clive.list_active_channels(scope["grade"], scope["class"], now)
    channels: list[dict[str, Any]] = []
    for row in rows:
        try:
            item = _decorate_channel(row, now)
        except Exception:
            # 单个频道投影失败不能连坐另一个活动（例如 ladder 场次被删）
            item = None
        if item:
            channels.append(item)
    return _no_store({
        "server_time": now,
        "class_bound": True,
        "channels": channels,
    })


@router.post("/{activity}/start", summary="教师开启学生端观看")
async def start_live(activity: str, request: Request):
    activity = _require_activity(activity)
    user = get_current_user(request)
    body = await request.json()

    if activity == clive.ACTIVITY_REVIEW:
        # 评讲的归属/班级以 paper_reviews 行为准（管理员可预览他人评讲），不走 rollcall 任教范围
        rid = int(body.get("scope_key") or body.get("review_id") or 0)
        if not rid:
            raise HTTPException(status_code=400, detail="缺少评讲 id")
        from backend.api.review_router import classroom_live_start
        channel = classroom_live_start(rid, user)
    else:
        teacher, grade, cls = _teacher_scope(request, user, body)
        if activity == clive.ACTIVITY_DRILL:
            from backend.api.class_drill_router import classroom_live_start
            channel = classroom_live_start(teacher, grade, cls)
        elif activity == clive.ACTIVITY_LADDER:
            from backend.api.class_ladder_router import classroom_live_start
            channel = classroom_live_start(teacher, grade, cls)
        else:
            from backend.api.rollcall_router import classroom_live_start
            channel = classroom_live_start(teacher, grade, cls)
    if not channel:
        raise HTTPException(status_code=500, detail="开启学生端观看失败")
    return {"live": True, "seq": int(channel.get("seq") or 0), "expires_at": channel.get("expires_at")}


@router.post("/{activity}/heartbeat", summary="教师端观看心跳（续期）")
async def heartbeat_live(activity: str, request: Request):
    activity = _require_activity(activity)
    user = get_current_user(request)
    body = await request.json()
    if activity == clive.ACTIVITY_REVIEW:
        rid = int(body.get("scope_key") or body.get("review_id") or 0)
        if not rid:
            return {"live": False}
        from backend.api.review_router import _assert_manage, _row
        _assert_manage(_row(rid), user)
        return {"live": bool(clive.touch_session_channel(activity, rid))}
    teacher, grade, cls = _teacher_scope(request, user, body)
    alive = clive.heartbeat_teacher_channel(activity, teacher, grade, cls)
    return {"live": bool(alive)}


@router.post("/{activity}/stop", summary="教师关闭学生端观看")
async def stop_live(activity: str, request: Request):
    activity = _require_activity(activity)
    user = get_current_user(request)
    body = await request.json()
    if activity == clive.ACTIVITY_REVIEW:
        rid = int(body.get("scope_key") or body.get("review_id") or 0)
        if not rid:
            return {"live": False, "stopped": 0}
        from backend.api.review_router import _assert_manage, _row
        _assert_manage(_row(rid), user)
        stopped = 1 if clive.stop_session_channel(activity, rid) else 0
        return {"live": False, "stopped": stopped}
    teacher, grade, cls = _teacher_scope(request, user, body)
    stopped = clive.stop_teacher_channel(activity, teacher, grade, cls)
    return {"live": False, "stopped": stopped}


@router.post("/review/sync", summary="教师评讲大屏状态同步（学生端只读）")
async def review_sync(request: Request):
    user = get_current_user(request)
    body = await request.json()
    rid = int(body.get("review_id") or 0)
    if not rid:
        raise HTTPException(status_code=400, detail="缺少评讲 id")
    from backend.api.review_router import classroom_live_sync
    ok = classroom_live_sync(rid, user, body)
    return {"live": bool(ok)}


@router.post("/review/finish", summary="教师结束评讲：学生端保留终场画面 45 秒")
async def review_finish(request: Request):
    user = get_current_user(request)
    body = await request.json()
    rid = int(body.get("review_id") or 0)
    if not rid:
        raise HTTPException(status_code=400, detail="缺少评讲 id")
    from backend.api.review_router import classroom_live_finish
    return {"live": False, "finalized": bool(classroom_live_finish(rid, user))}


@router.post("/ladder/advance", summary="闯关推进下一关时清掉揭晓层")
async def ladder_advance(request: Request):
    user = get_current_user(request)
    body = await request.json()
    teacher, grade, cls = _teacher_scope(request, user, body)
    from backend.api.class_ladder_router import classroom_live_advance
    synced = classroom_live_advance(teacher, grade, cls)
    return {"live": bool(synced)}
