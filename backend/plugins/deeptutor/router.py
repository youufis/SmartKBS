"""研学伙伴 · API 路由（/api/deeptutor）

角色闸：管理员(0)不受开放开关限制（需自测配置）；教师(1)看 FOR_TEACHER；学生(2)看 FOR_STUDENT。
"""
from __future__ import annotations

import asyncio
import logging

from fastapi import APIRouter, HTTPException, Request

from backend.api.dependencies import get_current_user
from backend.plugins.deeptutor import config as cfg, db, runner, service

logger = logging.getLogger("smartkbs.plugins.deeptutor")
router = APIRouter()

_probe_cache: dict = {"ts": 0.0, "data": None, "error": None}


def _user(request: Request) -> dict:
    return get_current_user(request)


def _role(user: dict) -> int:
    try:
        return int(user.get("role", 2))
    except (TypeError, ValueError):
        return 2


def _guard_enabled() -> None:
    if not cfg.enabled():
        raise HTTPException(status_code=400, detail="研学伙伴未启用（系统配置 → 插件），请联系管理员")


def _need_teacher(user: dict) -> None:
    r = _role(user)
    if r not in (0, 1):
        raise HTTPException(status_code=403, detail="仅管理员和教师可用")
    if r == 1 and not cfg.for_teacher():
        raise HTTPException(status_code=403, detail="研学伙伴教师端未开放，请联系管理员")


def _need_student(user: dict) -> None:
    if _role(user) not in (0, 1, 2):
        raise HTTPException(status_code=403, detail="无权访问")
    if _role(user) == 2 and not cfg.for_student():
        raise HTTPException(status_code=403, detail="研学伙伴学生端未开放，请联系管理员")


def _own_or_admin(row: dict, user: dict) -> dict:
    if not row:
        raise HTTPException(status_code=404, detail="任务不存在")
    if _role(user) != 0 and row.get("owner_user") != user.get("username"):
        raise HTTPException(status_code=403, detail="只能访问自己发起的任务")
    return row


# ── 状态 / 自检 ──

@router.get("/status")
async def get_status(request: Request, refresh: bool = False):
    user = _user(request)
    _need_student(user)
    out = service.summary()
    if not cfg.ready():
        out.update(reachable=None, version="", doctor=None)
        return out
    import time as _t
    if refresh or _probe_cache["data"] is None or (_t.time() - _probe_cache["ts"]) > 120:
        err = None
        data = None
        try:
            ver, doc = await asyncio.gather(
                asyncio.to_thread(runner.version), asyncio.to_thread(runner.doctor))
            checks = doc.get("checks") or doc.get("items") or []
            bad = [c for c in checks if isinstance(c, dict) and c.get("status") not in ("pass", "skip")]
            data = {"version": ver, "checks": len(checks), "problems": [
                {"key": c.get("key"), "detail": str(c.get("detail") or "")[:120]} for c in bad]}
            if bad:
                err = {"kind": "doctor", "message": "；".join(f"{c.get('key')}: {c.get('detail')}"[:80] for c in bad[:3])}
        except runner.DtError as e:
            data, err = None, {"kind": e.kind, "message": e.message}
        except Exception as e:
            data, err = None, {"kind": "unknown", "message": str(e)[:120]}
        _probe_cache.update(ts=_t.time(), data=data, error=err)
    out.update(_probe_cache["data"] or {})
    out["probe_error"] = _probe_cache["error"]
    out["reachable"] = _probe_cache["data"] is not None
    return out


@router.post("/test")
async def test_engine(request: Request):
    """管理员连通/就绪自检：跑 doctor（含一次真实小请求用 --online 可选）。"""
    user = _user(request)
    if _role(user) != 0:
        raise HTTPException(status_code=403, detail="仅管理员可执行引擎自检")
    try:
        doc = await asyncio.to_thread(runner.doctor, 40.0)
    except runner.DtError as e:
        return {"ok": False, "kind": e.kind, "message": e.message}
    checks = doc.get("checks") or doc.get("items") or []
    bad = [c for c in checks if isinstance(c, dict) and c.get("status") not in ("pass", "skip")]
    if bad:
        msg = "；".join(str(c.get("detail") or c.get("key"))[:80] for c in bad[:3])
        return {"ok": False, "kind": "doctor", "message": f"自检未通过：{msg}"}
    _probe_cache.update(ts=0.0, data=None, error=None)
    return {"ok": True, "kind": "ok", "message": f"引擎就绪（{len(checks)} 项自检通过）"}


# ── 教师端：个人生成 ──

@router.post("/runs")
async def create_run(request: Request):
    user = _user(request)
    _need_teacher(user)
    _guard_enabled()
    body = await request.json()
    kind = str((body or {}).get("kind") or "research")
    topic = str((body or {}).get("topic") or "").strip()
    depth = str((body or {}).get("depth") or "standard")
    if kind not in ("research", "visualize"):
        raise HTTPException(status_code=400, detail="kind 仅支持 research / visualize")
    if len(topic) < 4:
        raise HTTPException(status_code=400, detail="请填写至少 4 个字的研究主题/可视化需求")
    if len(topic) > 500:
        raise HTTPException(status_code=400, detail="主题过长（上限 500 字）")
    if depth not in ("quick", "standard"):
        depth = "standard"
    rid = service.enqueue(kind, topic, depth, user.get("username", ""),
                          user.get("name") or user.get("username", ""), _role(user))
    return {"status": "ok", "run": service.public_run(db.get_run(rid))}


@router.get("/runs")
async def list_runs(request: Request, page: int = 1, page_size: int = 10, status: str = ""):
    user = _user(request)
    _need_teacher(user)
    mine_only = _role(user) != 0
    page = max(1, int(page or 1))
    page_size = max(1, min(int(page_size or 10), 50))
    owner = user.get("username") if mine_only else None
    total = db.count_runs(owner, None, status or None)
    rows = db.list_runs(owner, limit=page_size, offset=(page - 1) * page_size, status=status or None)
    return {"runs": [service.public_run(r) for r in rows], "total": total,
            "page": page, "page_size": page_size, "summary": service.summary()}


@router.get("/runs/{rid}")
async def get_run(rid: str, request: Request):
    user = _user(request)
    _need_student(user)
    row = _own_or_admin(db.get_run(rid), user)
    out = service.public_run(row)
    if row.get("status") == "done":
        out["result"] = await asyncio.to_thread(service.read_result, rid)
    return out


@router.get("/runs/{rid}/download")
async def download_result(rid: str, request: Request):
    from fastapi.responses import FileResponse
    from pathlib import Path
    from backend.config import STORAGE_DIR
    user = _user(request)
    _need_student(user)
    row = _own_or_admin(db.get_run(rid), user)
    if row.get("status") != "done" or not row.get("result_path"):
        raise HTTPException(status_code=404, detail="产物不存在")
    fp = Path(STORAGE_DIR) / str(row["result_path"])
    if not fp.exists():
        raise HTTPException(status_code=404, detail="产物文件已丢失")
    kind = row.get("kind") or "research"
    ext = ".html" if fp.suffix == ".html" else ".md"
    safe = "".join(ch for ch in str(row.get("topic") or "report") if ch not in '\\/:*?"<>|')[:40].strip() or "report"
    media = "text/html" if ext == ".html" else "text/markdown"
    return FileResponse(fp, filename=f"{safe}{ext}", media_type=media)


@router.post("/runs/{rid}/cancel")
async def cancel_run(rid: str, request: Request):
    user = _user(request)
    _need_teacher(user)
    row = _own_or_admin(db.get_run(rid), user)
    if row.get("status") not in ("queued", "running"):
        raise HTTPException(status_code=400, detail="任务已结束，无法取消")
    await asyncio.to_thread(service.cancel, rid)
    return {"status": "ok", "run": service.public_run(db.get_run(rid))}


@router.delete("/runs/{rid}")
async def delete_run(rid: str, request: Request):
    import shutil
    from pathlib import Path
    from backend.config import STORAGE_DIR
    user = _user(request)
    _need_teacher(user)
    row = _own_or_admin(db.get_run(rid), user)
    if row.get("status") in ("queued", "running"):
        await asyncio.to_thread(service.cancel, rid)
    from backend.database import get_connection
    with get_connection() as conn:
        conn.execute("DELETE FROM dt_runs WHERE id=?", (rid,))
        conn.commit()
    try:
        d = Path(STORAGE_DIR) / "dt_assets" / rid
        if d.is_dir():
            shutil.rmtree(d, ignore_errors=True)
    except Exception:
        pass
    return {"status": "ok"}


# ── AI 辅助：把知识点/粗想法扩写成研学任务草稿（走 SmartKBS 统一 AI 链路，秒级）──

@router.post("/assist-draft")
async def assist_draft(request: Request):
    user = _user(request)
    _need_teacher(user)
    body = await request.json()
    idea = str((body or {}).get("idea") or "").strip()
    grade = str((body or {}).get("grade") or "").strip()
    if len(idea) < 2:
        raise HTTPException(status_code=400, detail="先写一句知识点或想法，AI 才能帮你扩写")
    prompt = (
        "你是高中教学任务设计助手。根据老师给出的知识点或粗想法，设计一个「研学任务」——"
        "学生将在研学伙伴（AI 深度研究引擎）里围绕它开展自主研究并得到一份研究报告。\n"
        f"知识点或想法：{idea}\n" + (f"适用年级：{grade}\n" if grade else "") +
        "要求：主题要有吸引力、明确研究对象，15 字以内；说明 150-250 字，按四行组织："
        "「研究目标：…」「研究建议：…（2-3 个要点，分号隔开）」「交付要求：完成一份研究报告，"
        "结合身边实例」「评价口径：…（2 条，如问题意识、证据意识）」。\n"
        "只输出 JSON：{\"topic\": \"…\", \"brief\": \"…\"}"
    )
    try:
        from backend.api.chat_router import get_api_keys
        from backend.api.ai_service import call_ai_sync
        api_key, _ = get_api_keys("")
        if not api_key:
            raise HTTPException(status_code=400, detail="AI 功能不可用：请先在系统配置配置 DashScope API Key")
        raw = await asyncio.to_thread(call_ai_sync, prompt, api_key, None, 800, True, False)
        import json as _j
        data = _j.loads(raw)
        topic = str(data.get("topic") or "").strip()[:60]
        brief = str(data.get("brief") or "").strip()[:500]
        if not topic:
            raise ValueError("模型未返回主题")
        return {"status": "ok", "topic": topic, "brief": brief}
    except HTTPException:
        raise
    except Exception as e:
        logger.warning(f"[deeptutor] AI 辅助草稿失败: {e}")
        raise HTTPException(status_code=502, detail=f"AI 辅助生成失败：{str(e)[:120]}")


# ── 教师端：研学任务布置 ──

@router.post("/assignments")
async def create_assignment(request: Request):
    user = _user(request)
    _need_teacher(user)
    _guard_enabled()
    body = await request.json()
    topic = str((body or {}).get("topic") or "").strip()
    if len(topic) < 4:
        raise HTTPException(status_code=400, detail="请填写研究任务主题")
    from backend.plugins._scope import VALID_SCOPES
    scope = str((body or {}).get("target_scope") or "teacher_classes")
    if scope not in VALID_SCOPES:
        raise HTTPException(status_code=400, detail="目标范围无效")
    grades_csv = str((body or {}).get("target_grade") or "")
    classes_csv = str((body or {}).get("target_class") or "")
    users_csv = str((body or {}).get("target_users") or "")
    if scope in ("grade", "class") and not grades_csv.strip():
        raise HTTPException(status_code=400, detail="按年级/班级布置需至少选择一个年级")
    if scope == "individual" and not users_csv.strip():
        raise HTTPException(status_code=400, detail="指定学生需至少选择一人")
    if scope == "teacher_classes":
        from backend.plugins._scope import resolve as _resolve
        _g, _c, _u = _resolve(user.get("username", ""), scope, "", "", "")
        if not _g:
            raise HTTPException(status_code=400, detail="您还没有配置任教班级，无法按任教范围布置，请改用其他范围")
    depth = str((body or {}).get("depth") or "standard")
    aid = db.create_assignment(topic, str((body or {}).get("brief") or "")[:1000],
                               depth, grades_csv, classes_csv,
                               (body or {}).get("deadline_at"), user.get("username", ""),
                               user.get("name") or user.get("username", ""), scope, users_csv)
    return {"status": "ok", "assignment": service.public_assignment(db.get_assignment(aid))}


@router.get("/assignments")
async def list_assignments(request: Request, page: int = 1, page_size: int = 10):
    user = _user(request)
    _need_teacher(user)
    mine_only = _role(user) != 0
    page = max(1, int(page or 1))
    page_size = max(1, min(int(page_size or 10), 50))
    owner = user.get("username") if mine_only else None
    total = db.count_assignments(owner, active_only=False)
    rows = db.list_assignments(owner, active_only=False, limit=page_size,
                               offset=(page - 1) * page_size)
    from backend.plugins._scope import describe as _describe
    out = []
    for a in rows:
        runs = db.list_runs(assignment_id=a["id"], limit=500)
        a = dict(a)
        a["scope_desc"] = _describe(str(a.get("target_scope") or "teacher_classes"),
                                    str(a.get("target_grades") or ""),
                                    str(a.get("target_classes") or ""),
                                    str(a.get("target_users") or ""))
        out.append(service.public_assignment(a, {
            "run_total": len(runs),
            "run_done": sum(1 for r in runs if r.get("status") == "done"),
            "run_running": sum(1 for r in runs if r.get("status") in ("queued", "running")),
            "run_failed": sum(1 for r in runs if r.get("status") in ("failed", "cancelled")),
        }))
    return {"assignments": out, "total": total, "page": page, "page_size": page_size}


@router.post("/assignments/{aid}/close")
async def close_assignment(aid: str, request: Request):
    user = _user(request)
    _need_teacher(user)
    a = db.get_assignment(aid)
    if not a:
        raise HTTPException(status_code=404, detail="任务不存在")
    if _role(user) != 0 and a.get("owner_user") != user.get("username"):
        raise HTTPException(status_code=403, detail="只能操作自己布置的任务")
    db.update_assignment(aid, status="closed")
    return {"status": "ok"}


@router.get("/assignments/{aid}/runs")
async def assignment_runs(aid: str, request: Request):
    user = _user(request)
    _need_teacher(user)
    a = db.get_assignment(aid)
    if not a:
        raise HTTPException(status_code=404, detail="任务不存在")
    if _role(user) != 0 and a.get("owner_user") != user.get("username"):
        raise HTTPException(status_code=403, detail="只能查看自己布置的任务")
    rows = db.list_runs(assignment_id=aid, limit=500)
    return {"runs": [service.public_run(r) for r in rows]}


# ── 学生端 ──

@router.get("/student/assignments")
async def student_assignments(request: Request):
    user = _user(request)
    _need_student(user)
    if not cfg.for_student():
        return {"assignments": [], "open": False}
    return {"assignments": await asyncio.to_thread(service.assignments_for_student, user),
            "open": True}


@router.post("/student/runs")
async def student_start(request: Request):
    user = _user(request)
    _need_student(user)
    _guard_enabled()
    body = await request.json()
    aid = str((body or {}).get("assignment_id") or "")
    a = db.get_assignment(aid)
    if not a or a.get("status") != "active":
        raise HTTPException(status_code=404, detail="研学任务不存在或已截止")
    vis = {x["id"] for x in await asyncio.to_thread(service.assignments_for_student, user)}
    if aid not in vis:
        raise HTTPException(status_code=403, detail="该任务未共享给你")
    mine = [r for r in db.list_runs(owner_user=user.get("username"), assignment_id=aid)
            if r.get("status") in ("queued", "running", "done")]
    if mine:
        return {"status": "ok", "run": service.public_run(mine[0]), "reused": True}
    rid = service.enqueue("research", a["topic"], a.get("depth") or "standard",
                          user.get("username", ""), user.get("name") or user.get("username", ""),
                          _role(user), aid)
    return {"status": "ok", "run": service.public_run(db.get_run(rid))}
