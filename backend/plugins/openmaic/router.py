"""OpenMAIC 插件 · API 路由（/api/openmaic）

权限：仅管理员(0)/教师(1)。学生端只消费已发布产物（走资源中心/任务链路），
本命名空间对 role=2 一律 403。所有开关/额度实时读系统配置，保存即生效。
"""
from __future__ import annotations

import asyncio
import json
import logging
import shutil
import time
import uuid
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import StreamingResponse

from backend.api.dependencies import get_current_user
from backend.plugins.openmaic import client, config as cfg, db, service

logger = logging.getLogger("smartkbs.plugins.openmaic")
router = APIRouter()

_probe_cache: dict = {"ts": 0.0, "data": None, "error": None}


def _user(request: Request) -> dict:
    return get_current_user(request)


def _role(user: dict) -> int:
    try:
        return int(user.get("role", 2))
    except (TypeError, ValueError):
        return 2


def _need_editor(user: dict) -> None:
    if _role(user) not in (0, 1):
        raise HTTPException(status_code=403, detail="权限不足：仅管理员和教师可使用互动课堂")



def _guard_enabled() -> None:
    if not cfg.enabled():
        raise HTTPException(status_code=400,
                            detail="互动课堂未启用（系统未配置 OpenMAIC 访问码或未开启开关，请联系管理员）")


def _require_row(row_id: str, user: dict) -> dict:
    row = db.get_row(row_id)
    if not row:
        raise HTTPException(status_code=404, detail="课堂任务不存在")
    if _role(user) != 0 and row.get("owner_user") != user.get("username"):
        raise HTTPException(status_code=403, detail="只能操作自己创建的课堂任务")
    return row




def _share_state(row: dict) -> dict:
    """注册模型共享态：none=未登记；registered=已登记未共享；shared=已通过平台共享出去"""
    rid = int(row.get("resource_id") or 0)
    if not rid:
        return {"share_state": "none", "share_desc": ""}
    try:
        from backend.database import execute_query
        r = execute_query(
            "SELECT share_scope, target_users, target_grade, target_class FROM shared_resources WHERE id=?",
            (rid,))
        if not r:
            return {"share_state": "none", "share_desc": ""}
        scope, users, grades, classes = (str(x or "") for x in r[0])
        owner = str(row.get("owner_user") or "")
        others = [x.strip() for x in users.split(",") if x.strip() and x.strip() != owner]
        if scope == "teacher" and not others and not grades.strip() and not classes.strip():
            return {"share_state": "registered", "share_desc": ""}
        if scope == "teacher":
            return {"share_state": "shared", "share_desc": f"指定用户 {len(others)} 人"}
        if scope == "staff":
            return {"share_state": "shared", "share_desc": "仅教员"}
        from backend.plugins._scope import describe
        mapped = {"all": "all", "class": "class", "grade": "grade"}.get(scope, "class")
        return {"share_state": "shared", "share_desc": describe(mapped, grades, classes, users)}
    except Exception:
        return {"share_state": "registered", "share_desc": ""}

# ── 状态与探活 ──

@router.get("/status")
async def get_status(request: Request, refresh: bool = False):
    user = _user(request)
    _need_editor(user)
    out = service.summary()
    out['key_source'] = cfg.key_source()  # 无论开关态都上报来源，管理员据此决定下一步
    if not (cfg.enabled() and cfg.configured()):
        out["reachable"] = None
        out["caps"] = None
        out["cloud_stages"] = None
        return out
    data = _probe_cache.get("data")
    stale = (time.time() - _probe_cache.get("ts", 0)) > 120
    if refresh or data is None or stale:
        err = None
        try:
            caps = await asyncio.to_thread(client.capabilities)
            stages = await asyncio.to_thread(client.list_stages)
            data = {"caps": caps.get("capabilities"), "cloud_stages": len(stages),
                    "material_formats": [f.get("id") for f in
                                         (caps.get("materials") or {}).get("formats", [])]}
        except client.MaicError as e:
            data, err = None, {"kind": e.kind, "message": e.message}
        except Exception as e:
            data, err = None, {"kind": "network", "message": f"探测失败：{e}"}
        _probe_cache.update(ts=time.time(), data=data, error=err)
    out["reachable"] = _probe_cache["data"] is not None
    out["probe_error"] = _probe_cache["error"]
    out.update(_probe_cache["data"] or {})
    return out


@router.post("/test")
async def test_connection(request: Request):
    """管理员验码：支持传 {api_key} 试填（不落盘），或测当前已保存配置。"""
    user = _user(request)
    _need_editor(user)
    if _role(user) != 0:
        raise HTTPException(status_code=403, detail="仅管理员可执行连接测试")
    body = await request.json() if request.headers.get("content-type", "").startswith("application/json") else {}
    raw = str((body or {}).get("api_key") or "").strip()
    temp_key = None
    if raw:
        try:
            temp_key, hint = cfg.sanitize_key(raw)
        except ValueError as e:
            return {"ok": False, "kind": "format", "message": str(e)}
        if not temp_key:
            return {"ok": False, "kind": "format", "message": "访问码为空"}
    # 临时覆盖探测（不落盘、不回显）
    import httpx
    key = temp_key or cfg.api_key()
    if not key:
        return {"ok": False, "kind": "format", "message": "尚未填写访问码"}
    url = cfg.base_url()
    try:
        with httpx.Client(timeout=20.0) as c:
            caps = c.get(url + "/api/generate-classroom/capabilities",
                         headers={"Authorization": f"Bearer {key}"})
            stages = c.get(url + "/api/stages", headers={"Authorization": f"Bearer {key}"})
    except httpx.RequestError:
        return {"ok": False, "kind": "network", "message": "无法连接 open.maic.chat，请检查网络出网策略"}
    if caps.status_code == 401 or stages.status_code == 401:
        return {"ok": False, "kind": "auth", "message": "访问码无效：请到 open.maic.chat「访问码设置」重新生成"}
    if caps.status_code >= 400:
        kind, msg, _ = client._classify(caps.status_code, caps.text)
        return {"ok": False, "kind": kind, "message": msg}
    owner = "已确认绑定账号" if stages.status_code == 200 else "账号可见性待确认"
    n = len((stages.json() or {}).get("stages", [])) if stages.status_code == 200 else 0
    _probe_cache.update(ts=time.time(), data=None, error=None)  # 使旧缓存作废
    return {"ok": True, "kind": "ok",
            "message": f"连接成功，{owner}（云端课程库 {n} 节）",
            "trimmed_hint": hint if temp_key else None}


# ── 课堂任务 CRUD ──

@router.get("/classrooms")
async def list_classrooms(request: Request, page: int = 1, page_size: int = 10,
                          status: str = ""):
    user = _user(request)
    _need_editor(user)
    mine_only = _role(user) != 0
    page = max(1, int(page or 1))
    page_size = max(1, min(int(page_size or 10), 50))
    owner = user.get("username") if mine_only else None
    total = db.count_rows(owner, status or None)
    rows = db.list_rows(owner, limit=page_size, offset=(page - 1) * page_size,
                        status=status or None)
    queued_ids = {r["id"]: i + 1 for i, r in enumerate(db.fetch_status_in(("queued",)))}
    out = []
    for r in rows:
        pr = service.public_row(r, queued_ids.get(r["id"]))
        pr.update(_share_state(r))
        out.append(pr)
    return {"classrooms": out,
            "total": total, "page": page, "page_size": page_size,
            "summary": service.summary()}


@router.post("/classrooms")
async def create_classroom(request: Request):
    user = _user(request)
    _need_editor(user)
    _guard_enabled()
    body = await request.json()
    requirement = str((body or {}).get("requirement") or "").strip()
    if len(requirement) < 4:
        raise HTTPException(status_code=400, detail="请填写至少 4 个字的课堂需求（想讲什么、给谁上、讲到什么程度）")
    if len(requirement) > 2000:
        raise HTTPException(status_code=400, detail="课堂需求过长（上限 2000 字），请精简或拆分成多节课")
    node = (body or {}).get("course_node_id")
    node_id = int(node) if isinstance(node, (int, float, str)) and str(node).isdigit() else None
    row = await service.enqueue(requirement, user.get("username", ""),
                                user.get("name") or user.get("username", ""), node_id)
    return {"status": "ok", "classroom": service.public_row(row, 1)}


@router.get("/classrooms/{row_id}")
async def get_classroom(row_id: str, request: Request):
    user = _user(request)
    _need_editor(user)
    row = _require_row(row_id, user)
    pr = service.public_row(row, service.queue_position(row_id))
    pr.update(_share_state(row))
    return {"classroom": pr}


@router.get("/classrooms/{row_id}/events")
async def classroom_events(row_id: str, request: Request):
    user = _user(request)
    _need_editor(user)
    row = _require_row(row_id, user)

    async def gen():
        q = service.subscribe(row_id)
        try:
            cur = db.get_row(row_id) or row
            yield f"data: {json.dumps(service.public_row(cur), ensure_ascii=False)}\n\n"
            if cur.get("status") in service._TERMINAL:
                return
            while True:
                try:
                    payload = await asyncio.wait_for(q.get(), timeout=20.0)
                except asyncio.TimeoutError:
                    cur = db.get_row(row_id)
                    if cur is None:
                        yield 'data: {"status": "deleted"}\n\n'
                        return
                    yield ": ping\n\n"
                    if cur.get("status") in service._TERMINAL:
                        yield f"data: {json.dumps(service.public_row(cur), ensure_ascii=False)}\n\n"
                        return
                    continue
                yield f"data: {payload}\n\n"
                try:
                    if json.loads(payload).get("status") in service._TERMINAL:
                        return
                except Exception:
                    pass
        finally:
            service.unsubscribe(row_id, q)

    return StreamingResponse(gen(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@router.post("/classrooms/{row_id}/retry")
async def retry_classroom(row_id: str, request: Request):
    user = _user(request)
    _need_editor(user)
    _guard_enabled()
    row = _require_row(row_id, user)
    if row.get("status") != "failed" or not row.get("retryable"):
        raise HTTPException(status_code=400, detail="该任务不支持原地重试（未完成或云端不可恢复），请删除后重新提交")
    if (db.now_ms() - int(row.get("updated_at") or 0)) < 30000:
        raise HTTPException(status_code=429, detail="操作过于频繁，请半分钟后再试")
    cmd = uuid.uuid4().hex
    try:
        await asyncio.to_thread(client.retry_run, row.get("run_id") or row.get("job_id"), cmd)
    except client.MaicError as e:
        if e.kind == client.KIND_QUOTA:
            raise HTTPException(status_code=403, detail="今日额度已用完，重试将自动排队到次日")
        raise HTTPException(status_code=502, detail=f"云端拒绝重试：{e.message}")
    db.update_row(row_id, status="running", error="", retryable=0, last_error="", finished_at=None)
    cur = db.get_row(row_id)
    await service._broadcast(cur)
    service.ensure_poller()
    return {"status": "ok", "classroom": service.public_row(cur)}


@router.delete("/classrooms/{row_id}")
async def delete_classroom(row_id: str, request: Request, purge_local: bool = True,
                           purge_cloud: bool = False):
    user = _user(request)
    _need_editor(user)
    row = _require_row(row_id, user)
    cloud_note = ""
    if purge_cloud and row.get("stage_id"):
        try:
            await asyncio.to_thread(client.delete_stage, row["stage_id"])
            cloud_note = "cloud_deleted"
        except client.MaicError as e:
            if e.kind not in ("not_found",):
                raise HTTPException(status_code=502, detail=f"云端删除失败：{e.message}（本地未删除，可稍后重试）")
            cloud_note = "cloud_already_gone"
    db.update_row(row_id, status="deleted")
    if purge_local and row.get("archive_path"):
        try:
            from backend.config import STORAGE_DIR
            p = Path(STORAGE_DIR) / row["archive_path"]
            if p.is_dir():
                shutil.rmtree(p, ignore_errors=True)
        except Exception:
            pass
    db.delete_row(row_id)
    logger.info(f"[openmaic] 删除本地任务 {row_id}（cloud={cloud_note or 'kept'}）")
    return {"status": "ok", "cloud": cloud_note or "kept"}


# ── 学生端闸门（跳转页脚本调用；任何登录用户可查）──

@router.get("/student-gate")
async def student_gate(request: Request):
    _user(request)
    return {"open": cfg.enabled()}


# ── viewCount 手动对账（教师端"同步访问数据"按钮；轮询器另有 15 分钟自动档）──

@router.post("/reconcile")
async def reconcile(request: Request):
    user = _user(request)
    _need_editor(user)
    _guard_enabled()
    if not cfg.configured():
        raise HTTPException(status_code=400, detail="未配置访问码，无法对账")
    try:
        out = await asyncio.to_thread(service.reconcile_view_counts, True)
    except Exception as e:
        raise HTTPException(status_code=502, detail=f"对账失败：{e}")
    return {"status": "ok", **out}


# ── 发布到班级（复用资源中心 + 共享规则；学生端零新增入口）──

@router.post("/classrooms/{row_id}/publish")
async def publish_classroom(row_id: str, request: Request):
    user = _user(request)
    _need_editor(user)
    _guard_enabled()
    row = _require_row(row_id, user)
    try:
        info = await asyncio.to_thread(
            service.publish, row_id, user.get("username", ""), "teacher_classes")
    except RuntimeError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        logger.error(f"[openmaic] 发布失败 {row_id}: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=f"发布失败：{e}")
    cur = db.get_row(row_id)
    return {"status": "ok", "publish": info, "classroom": service.public_row(cur)}


@router.delete("/classrooms/{row_id}/publish")
async def unpublish_classroom(row_id: str, request: Request):
    user = _user(request)
    _need_editor(user)
    row = _require_row(row_id, user)
    if not row.get("published"):
        return {"status": "ok", "note": "not_published"}
    await asyncio.to_thread(service.unpublish, row_id)
    cur = db.get_row(row_id)
    pr = service.public_row(cur)
    pr.update(_share_state(cur))
    return {"status": "ok", "classroom": pr}


# ── 归档正文 ──

@router.get("/classrooms/{row_id}/archive")
async def get_archive(row_id: str, request: Request):
    user = _user(request)
    _need_editor(user)
    row = _require_row(row_id, user)
    if row.get("archive_state") != "doc_archived" or not row.get("archive_path"):
        raise HTTPException(status_code=404, detail="正文尚未归档或任务未完成")
    from backend.config import STORAGE_DIR
    base = Path(STORAGE_DIR) / row["archive_path"]
    out = {}
    for name in ("index", "stage", "manifest", "scenes"):
        f = base / f"{name}.json"
        if f.exists():
            try:
                out[name] = json.loads(f.read_text(encoding="utf-8"))
            except Exception:
                out[name] = None
    return out


@router.post("/classrooms/{row_id}/archive")
async def run_archive(row_id: str, request: Request):
    user = _user(request)
    _need_editor(user)
    row = _require_row(row_id, user)
    if row.get("status") != "succeeded":
        raise HTTPException(status_code=400, detail="任务未完成，无法归档")
    try:
        await asyncio.to_thread(service.archive_doc, row_id)
    except Exception as e:
        raise HTTPException(status_code=502, detail=f"归档失败：{e}")
    return {"status": "ok", "classroom": service.public_row(db.get_row(row_id))}
