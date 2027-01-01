"""OpenMAIC 插件 · API 路由（/api/openmaic）

权限：仅管理员(0)/教师(1)。学生端只消费已发布产物（走资源中心/任务链路），
本命名空间对 role=2 一律 403。所有开关/额度实时读系统配置，保存即生效。
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
import shutil
import time
import uuid
from pathlib import Path
from typing import Any

from fastapi import APIRouter, File, HTTPException, Request, Response, UploadFile
from fastapi.responses import StreamingResponse
from urllib.parse import quote as _urlquote

from backend.plugins.openmaic.export_html import build_archive_json, render_archive_html

from backend.api.dependencies import get_current_user
from backend.plugins.openmaic import client, config as cfg, db, kb_bridge, service

logger = logging.getLogger("smartkbs.plugins.openmaic")
router = APIRouter()

_probe_cache: dict = {"ts": 0.0, "data": None, "error": None}
# 云探测缓存 120s → 300s：有客户端每 3 分钟打一次 /status，每次都触发 1-7s 的云探测；
# 「刷新状态」按钮走 refresh=true 仍可立刻探。并发同到用单飞锁只探一次；两个探测并发跑（原串行最坏 7.3s）。
_PROBE_TTL_SEC = 300
_probe_lock = asyncio.Lock()
# refresh=true 的最小间隔：刚探过（成功或失败都算）10s 内的 repeat refresh 直接读缓存
_REFRESH_MIN_INTERVAL_SEC = 10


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




def _load_archive(row: dict) -> dict:
    """读回本地归档的四份 JSON（index/stage/manifest/scenes），缺文件按 None 占位。"""
    from backend.config import STORAGE_DIR
    base = Path(STORAGE_DIR) / str(row.get("archive_path") or "")
    out: dict[str, Any] = {}
    for name in ("index", "stage", "manifest", "scenes"):
        f = base / f"{name}.json"
        try:
            out[name] = json.loads(f.read_text(encoding="utf-8")) if f.exists() else None
        except Exception:
            out[name] = None
    return out


def _archive_stem(data: dict, row: dict, row_id: str) -> str:
    """导出文件名用云端课程标题，去掉路径非法字符；没标题就回落任务号。"""
    raw = str((data.get("index") or {}).get("title") or row.get("title") or row_id)
    keep = [ch for ch in raw if ch.isalnum() or ch in " -._" or "\u4e00" <= ch <= "\u9fff"]
    return "".join(keep).strip()[:60] or row_id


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
    def _need_probe(do_refresh: bool) -> bool:
        """要不要探：refresh / 无缓存 / 过期，且距上次探测 ≥ _REFRESH_MIN_INTERVAL_SEC（防 refresh 刷爆）。"""
        if (time.time() - _probe_cache.get("ts", 0)) < _REFRESH_MIN_INTERVAL_SEC:
            return False
        data = _probe_cache.get("data")
        stale = (time.time() - _probe_cache.get("ts", 0)) > _PROBE_TTL_SEC
        return bool(do_refresh or data is None or stale)

    if _need_probe(refresh):
        async with _probe_lock:                      # 单飞：并发同到只探一次（等锁后直接读新缓存）
            if _need_probe(refresh):
                err = None
                try:
                    caps, stages = await asyncio.gather(     # 两路探测并发（原串行）
                        asyncio.to_thread(client.capabilities),
                        asyncio.to_thread(client.list_stages),
                    )
                    data = {"caps": caps.get("capabilities"), "cloud_stages": len(stages),
                            "material_formats": [f.get("id") for f in
                                                 (caps.get("materials") or {}).get("formats", [])]}
                except client.MaicError as e:
                    data, err = None, {"kind": e.kind, "message": e.message}
                except Exception as e:
                    data, err = None, {"kind": "network", "message": f"探测失败：{e}"}
                _probe_cache.update(ts=time.time(), data=data, error=err)
    out["kb"] = await asyncio.to_thread(kb_bridge.runtime_status)
    out["reachable"] = _probe_cache["data"] is not None
    out["probe_error"] = _probe_cache["error"]
    out.update(_probe_cache["data"] or {})
    return out


def _test_probe_sync(url: str, key: str):
    """管理员「测试连接」的云探测（同步 httpx）。由 test_connection 丢线程池执行。"""
    import httpx
    with httpx.Client(timeout=20.0) as c:
        caps = c.get(url + "/api/generate-classroom/capabilities",
                     headers={"Authorization": f"Bearer {key}"})
        # 云端课程库：旧 GET /api/stages 已被上游撤掉，改走 Runtime 契约 GET /api/v1/courses
        stages = c.get(url + "/api/v1/courses?limit=500",
                       headers={"Authorization": f"Bearer {key}"})
    return caps, stages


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
        # P0: 同步 httpx 探测丢线程池 —— 原先在 async 路由里直调，点一次「测试连接」会把事件循环按住 ~0.6s
        # （2027-01-01 审查发现：loop-lag 422ms ↔ /api/openmaic/test 595ms）
        caps, stages = await asyncio.to_thread(_test_probe_sync, url, key)
    except httpx.RequestError:
        return {"ok": False, "kind": "network", "message": "无法连接 open.maic.chat，请检查网络出网策略"}
    if caps.status_code == 401 or stages.status_code == 401:
        return {"ok": False, "kind": "auth", "message": "访问码无效：请到 open.maic.chat「访问码设置」重新生成"}

    def _body(resp):
        """错误文案只认 JSON 里的 message；网页/纯文本原样交给 _classify，由它决定不回显。"""
        try:
            return resp.json()
        except Exception:
            return resp.text

    if caps.status_code >= 400:
        kind, msg, _ = client._classify(caps.status_code, _body(caps))
        return {"ok": False, "kind": kind, "message": msg}
    sbody = _body(stages)
    if stages.status_code >= 400 or not isinstance(sbody, dict):
        kind, msg, _ = client._classify(stages.status_code, sbody)
        return {"ok": False, "kind": kind, "message": f"访问码有效，但云端课程库读取失败：{msg}"}
    n = len(sbody.get("courses") or [])
    # 使旧缓存作废：ts 归零（不是置为 now）—— 否则会被 10s refresh 节流挡住，测试成功紧接着的
    # getStatus 反而读到「无数据」显示成云端不可达（审查发现）
    _probe_cache.update(ts=0.0, data=None, error=None)
    return {"ok": True, "kind": "ok",
            "message": f"连接成功，已确认绑定账号（云端课程库 {n} 节）",
            "trimmed_hint": hint if temp_key else None}


# ── 课堂任务 CRUD ──

@router.get("/classrooms")
def list_classrooms(request: Request, page: int = 1, page_size: int = 10,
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
    kb_on = _kb_choice(body)
    mat_ids = _clean_material_ids((body or {}).get("material_ids"))
    caps = await asyncio.to_thread(_material_caps)
    slot = _kb_slot_left(int(caps["maxCount"]), kb_on)
    if len(mat_ids) > slot:
        raise HTTPException(status_code=400, detail=_slot_error(kb_on, slot, int(caps["maxCount"])))
    dup = _recent_duplicate(requirement, mat_ids, user)
    if dup:
        # 别在这里再烧一次额度：直接把已有任务回给前端，由它提示"刚刚已提交"
        return {"status": "ok", "classroom": service.public_row(dup, service.queue_position(dup["id"])),
                "deduped": True}
    pack = await asyncio.to_thread(kb_bridge.build, requirement) if kb_on else None
    row = await service.enqueue(requirement, user.get("username", ""),
                                user.get("name") or user.get("username", ""),
                                node_id, mat_ids,
                                pack if kb_on else {"state": kb_bridge.OFF})
    out_row = service.public_row(row, 1)
    out = {"status": "ok", "classroom": out_row}
    if pack:
        out["kb"] = {k: pack.get(k) for k in ("state", "chars", "docs", "ms", "query", "error")}
    return out


def _recent_duplicate(requirement: str, mat_ids: list[str], user: dict) -> dict | None:
    """同一老师 90 秒内提交完全相同的需求 + 同样的附件、且那条还在排队/生成中 → 当重复点击。

    为什么必须有：提交链路最坏要等 capabilities 探测（20s）+ 知识库打包（配置可到 30s），
    而前端 axios 默认 30s 就断了。断的是客户端，服务端照样入库并开始生成 —— 老师看到
    "提交失败"再点一次，就白烧一次日额度（一共才 10 次）。

    附件也要比：只比需求文字的话，老师换了一批附件再提交会被当成重复、附件被静默丢掉。
    知识库增强开不开不作为区分条件 —— 那只是同一条需求的取材方式，重复提交照样烧额度。
    """
    want = (requirement or "").strip()
    if len(want) < 4:
        return None
    try:
        mine = db.list_rows(user.get("username"), limit=5, status="active")
    except Exception:
        return None
    now = db.now_ms()
    for row in mine:
        if (row.get("requirement") or "").strip() != want:
            continue
        if (now - int(row.get("created_at") or 0)) >= 90000:
            continue
        if service._material_ids(row) != list(mat_ids or []):
            continue
        logger.info(f"[openmaic] 重复提交已合并 {row['id']} by {user.get('username')}")
        return row
    return None


def _kb_choice(body: dict) -> bool:
    """kb_enhance 三态：不传=跟随系统配置，显式 true/false=老师本次的意愿。

    不直接 bool(v)：JSON 里 "false"/0/"0" 都会被 bool() 当成真，那会让界面取消勾选项
    变成"照样增强"——老师明明关掉了，教材原文还是出了网，这是要出事的。
    """
    v = (body or {}).get("kb_enhance")
    if v is None:
        return bool(cfg.kb_enhance())
    if isinstance(v, str):
        s = v.strip().lower()
        if s in ("", "0", "false", "no", "off"):
            return False
        if s in ("1", "true", "yes", "on"):
            return True
        return bool(cfg.kb_enhance())
    return bool(v)


def _kb_slot_left(max_count: int, kb_on: bool) -> int:
    """开启增强时给资料包留 1 个槽（上游 maxCount=5，附件上限随之变 4）。"""
    return max(0, max_count - 1) if (kb_on and cfg.kb_slot_reserve()) else max_count


def _slot_error(kb_on: bool, slot: int, max_count: int) -> str:
    if kb_on and cfg.kb_slot_reserve() and slot < max_count:
        return (f"附件最多 {slot} 个：知识库增强占用 1 个素材槽（云端单任务上限 {max_count} 个）。"
                f"请减少附件，或关掉知识库增强")
    return f"附件最多 {slot} 个，请减少后再提交"


_preview_last: dict[str, float] = {}
_PREVIEW_MIN_GAP = 2.0   # 秒；本地腿每次还会发一发 query embedding，不能让人当免费接口刷


@router.post("/kb-preview")
async def kb_preview(request: Request):
    """只检索 + 渲染，不上传、不入库、不占生成额度：让老师先看会喂给云端什么教材原文。"""
    user = _user(request)
    _need_editor(user)
    _guard_enabled()
    who = str(user.get("username") or "?")
    now = time.time()
    if now - _preview_last.get(who, 0.0) < _PREVIEW_MIN_GAP:
        raise HTTPException(status_code=429, detail="预览太快了，请等两秒再看")
    _preview_last[who] = now
    body = await request.json()
    requirement = str((body or {}).get("requirement") or "").strip()
    if len(requirement) < 4:
        raise HTTPException(status_code=400, detail="先写课堂需求（至少 4 个字），才知道检索什么")
    if len(requirement) > 2000:
        raise HTTPException(status_code=400, detail="课堂需求过长（上限 2000 字）")
    pack = await asyncio.to_thread(kb_bridge.build, requirement)
    return {"status": "ok",
            "state": pack.get("state"), "chars": pack.get("chars"),
            "docs": pack.get("docs"), "ms": pack.get("ms"),
            "query": pack.get("query"), "error": pack.get("error") or "",
            "refs": pack.get("refs") or [], "markdown": pack.get("markdown") or "",
            "name": kb_bridge.material_name(requirement),
            "max_chars": cfg.kb_max_chars(), "material_order": cfg.kb_material_order()}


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
    # 云端课程删了不可恢复，且这个访问码下的课是全校共用的：只允许管理员动云端，
    # 教师删自己的本地记录即可（前端也藏了勾选框，这里再挡一道直接调接口的）。
    if purge_cloud and _role(user) != 0:
        logger.info(f"[openmaic] 拒绝非管理员删除云端课程 {row_id} by {user.get('username')}")
        raise HTTPException(status_code=403,
                            detail="只有管理员可以删除云端课程（open.maic.chat 上不可恢复）；你可以删除本地记录与归档")
    cloud_note = ""
    if purge_cloud and row.get("stage_id"):
        try:
            await asyncio.to_thread(client.delete_stage, row["stage_id"])
            cloud_note = "cloud_deleted"
        except client.MaicError as e:
            if e.kind != client.KIND_NOT_FOUND:
                raise HTTPException(status_code=502, detail=f"云端删除失败：{e.message}（本地未删除，可稍后重试）")
            cloud_note = "cloud_already_gone"
    db.update_row(row_id, status="deleted")
    if purge_local:
        # 归档正文与知识库资料包同目录（openmaic_assets/<row_id>/），排队中/失败的任务
        # 没走过归档、archive_path 为空，但资料包正文已经落盘，删任务就得一起清掉。
        try:
            from backend.config import STORAGE_DIR
            targets = []
            if row.get("archive_path"):
                targets.append(Path(STORAGE_DIR) / str(row["archive_path"]))
            targets.append(kb_bridge.digest_path(row_id).parent)
            for p in targets:
                if p.is_dir() and p.parent.name == "openmaic_assets":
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
    return {**_load_archive(row), "kb": _load_kb(row)}


def _load_kb(row: dict) -> dict:
    """这节课依据了哪些教材原文（知识库素材增强的出处，可追溯）。

    正文单独存盘（openmaic_assets/<id>/kb_material.md），这里只回引用清单，
    免得把几十 KB 教材原文塞进归档接口；教案 HTML 按清单列出处。
    """
    state = str(row.get("kb_state") or "")
    if not state:
        return {"state": "", "refs": [], "chars": 0, "docs": 0, "has_file": False}
    return {"state": state, "refs": service._kb_refs(row),
            "chars": int(row.get("kb_chars") or 0), "docs": int(row.get("kb_docs") or 0),
            "name": kb_bridge.material_name(row.get("requirement") or ""),
            "has_file": kb_bridge.digest_path(row["id"]).exists()}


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


# ── 附件素材（云端 /api/v1/materials：注册→分片→完成，最多 5 个，文档/图片/音视频）──

_MAT_DEFAULTS = {
    "maxCount": 5,
    "maxTotalBytes": 150 * 1024 * 1024,
    "maxDocumentBytes": 128 * 1024 * 1024,
    "maxMediaBytes": 128 * 1024 * 1024,
    "formats": [],
}
_mat_cache: dict = {"ts": 0.0, "data": None}


def _material_caps() -> dict:
    """云端素材能力（格式白名单 + 体积上限），缓存 5 分钟；探测失败退回默认值。"""
    if _mat_cache["data"] is not None and time.time() - _mat_cache["ts"] < 300:
        return _mat_cache["data"]
    try:
        mats = (client.capabilities() or {}).get("materials") or {}
        fmts = [{"id": str(f.get("id") or ""), "mime": str(f.get("mime") or ""),
                 "extensions": [str(x) for x in (f.get("extensions") or [])]}
                for f in (mats.get("formats") or []) if isinstance(f, dict)]
        if not fmts:
            raise ValueError("云端未返回素材格式清单")
        data = {
            "maxCount": int(mats.get("maxCount") or _MAT_DEFAULTS["maxCount"]),
            "maxTotalBytes": int(mats.get("maxTotalBytes") or _MAT_DEFAULTS["maxTotalBytes"]),
            "maxDocumentBytes": int(mats.get("maxDocumentBytes") or _MAT_DEFAULTS["maxDocumentBytes"]),
            "maxMediaBytes": int(mats.get("maxMediaBytes") or _MAT_DEFAULTS["maxMediaBytes"]),
            "formats": fmts,
        }
    except Exception as e:
        logger.warning(f"[openmaic] 素材能力探测失败，退回默认上限: {e}")
        data = dict(_MAT_DEFAULTS)
    _mat_cache.update(ts=time.time(), data=data)
    return data


def _material_exts(caps: dict) -> list[str]:
    out: list[str] = []
    for f in caps.get("formats") or []:
        for e in f.get("extensions") or []:
            if e and e not in out:
                out.append(e)
    return sorted(out)


def _media_kind(mime: str) -> str:
    m = (mime or "").lower()
    return "media" if m.startswith(("image/", "video/", "audio/")) else "document"


def _clean_material_ids(raw: Any) -> list[str]:
    if not isinstance(raw, list):
        return []
    out: list[str] = []
    for x in raw:
        s = str(x or "").strip()
        if s and s not in out:
            out.append(s)
    return out[:20]


@router.get("/materials/capabilities")
async def material_capabilities(request: Request):
    """前端据此拼 accept、校验体积。必须声明在 /materials/{id} 之前，否则路由被吞。"""
    _need_editor(_user(request))
    caps = await asyncio.to_thread(_material_caps)
    return {"status": "ok", **caps, "accept": ",".join(_material_exts(caps))}


@router.post("/materials")
async def upload_material(request: Request, file: UploadFile = File(...)):
    """本地文件 → 云端素材，换回 material_id；提交课堂时带上即可（云端解析是异步的）。"""
    user = _user(request)
    _need_editor(user)
    _guard_enabled()
    name = (file.filename or "").strip() or "material"
    data = await file.read()
    size = len(data or b"")
    if size == 0:
        raise HTTPException(status_code=400, detail="文件是空的")
    mime = (file.content_type or "").split(";")[0].strip().lower()
    if not mime:
        # 浏览器对 .md/.docx 之类常常不给 Content-Type，按扩展名兜底，
        # 否则只带 application/octet-stream 上云，云端解析器会认不出格式。
        ext = "." + name.rsplit(".", 1)[-1].lower() if "." in name else ""
        for f in _material_caps()["formats"]:
            if ext in [e.lower() for e in (f.get("extensions") or [])] or ext == (f.get("id") or ""):
                mime = f.get("mime") or ""
                break
    caps = await asyncio.to_thread(_material_caps)
    exts = _material_exts(caps)
    known_mime = any((f.get("mime") or "").lower() == mime for f in caps["formats"])
    known_ext = any(name.lower().endswith(e.lower()) for e in exts)
    if caps["formats"] and not (known_mime or known_ext):
        raise HTTPException(status_code=400,
                            detail=f"云端不支持这种附件：{name}（支持 {' '.join(exts)}）")
    kind = _media_kind(mime)
    limit = int(caps["maxMediaBytes"] if kind == "media" else caps["maxDocumentBytes"])
    if size > limit:
        raise HTTPException(status_code=400,
                            detail=f"{name} 超过单文件上限：{size / 1048576:.1f} MB（上限 {limit / 1048576:.0f} MB）")
    try:
        b = await asyncio.to_thread(client.upload_material, data, name,
                                    mime or "application/octet-stream")
    except client.MaicError as e:
        raise HTTPException(status_code=502, detail=f"素材上传失败：{e.message}")
    mid = str(b.get("materialId") or b.get("id") or "").strip()
    if not mid:
        raise HTTPException(status_code=502, detail="云端未返回素材标识")
    logger.info(f"[openmaic] 素材已上传 {mid} {name} {size}B by {user.get('username')}")
    return {"status": "ok", "material_id": mid,
            "name": str(b.get("originalName") or name),
            "bytes": int(b.get("bytes") or size),
            "mime": str(b.get("mime") or mime),
            "media_kind": str(b.get("mediaKind") or kind),
            "extraction": str((b.get("extraction") or {}).get("status") or "extracting")}


@router.get("/materials/{material_id}")
async def material_status(material_id: str, request: Request):
    """查云端解析进度（extracting|ready|failed），供前端把"解析中"标出来。"""
    _need_editor(_user(request))
    try:
        b = await asyncio.to_thread(client.get_material, material_id)
    except client.MaicError as e:
        raise HTTPException(status_code=502, detail=f"素材状态查询失败：{e.message}")
    mat = b.get("material") or b or {}
    ex = mat.get("extraction") or {}
    return {"status": "ok", "material_id": material_id,
            "name": str(mat.get("originalName") or ""), "bytes": int(mat.get("bytes") or 0),
            "mime": str(mat.get("mime") or ""), "media_kind": str(mat.get("mediaKind") or ""),
            "extraction": str(ex.get("status") or "unknown"),
            "page_count": int(ex.get("pageCount") or 0),
            "text_chars": int(ex.get("textChars") or 0),
            "image_count": int(ex.get("imageCount") or 0)}


@router.delete("/materials/{material_id}")
async def delete_material(material_id: str, request: Request):
    _need_editor(_user(request))
    try:
        b = await asyncio.to_thread(client.delete_material, material_id)
    except client.MaicError as e:
        raise HTTPException(status_code=502, detail=f"素材删除失败：{e.message}")
    return {"status": "ok", "deleted": bool(b.get("deleted")), "material_id": material_id}


# ── AI 辅助写课堂需求（走系统配置的本地大模型，不占 OpenMAIC 额度）──

_ASSIST_TPL_HINT = {
    "new": "互动新授课：讲透概念 + 例题，含随堂判断/选择题",
    "exercise": "习题讲评课：先自测再逐题讲解，错因归类，含变式练习",
    "review": "复习整理课：知识导图式串讲，易混点对比，含单元自测",
    "lab": "探究实验课：情境导入→方案推演→动手仿真→结论",
}

_ASSIST_RULES = """【硬性要求】
- 只输出需求正文，一段话：不要标题、不要解释、不要分点符号、不要引号或代码块
- 80~170 字，绝不超过 200 字
- 必须交代：给谁上（学段年级）、讲什么（学科 + 具体知识点）、课型、几个场景、每个场景讲透什么、随堂怎么检测、上完学生能做到什么
- 教材版本、班级学情等老师没提供的信息一律不编造；确有需要时写"（年级/教材版本请按实际替换）"
- 全中文"""


def _clean_assist_text(raw: str) -> str:
    """模型偶尔包代码块、加"需求描述："前缀或拆成多行，这里统一收成一段话。"""
    t = str(raw or "").strip()
    t = re.sub(r"^```[a-zA-Z]*\s*", "", t)
    t = re.sub(r"\s*```$", "", t)
    t = re.sub(r"^(需求描述|课堂需求|参考需求|改写后的需求|润色后的需求)[：:]\s*", "", t.strip())
    t = t.strip().strip('"').strip("'").strip("\u201c").strip("\u201d")
    t = re.sub(r"\s*\n\s*", "", t)
    t = re.sub(r"[ \t]{2,}", " ", t)
    return t.strip()[:2000].strip()


@router.post("/assist")
async def assist_requirement(request: Request):
    """一句话想法 → 可直接提交的课堂需求描述。mode=draft 起草 / polish 润色现有描述。"""
    user = _user(request)
    _need_editor(user)
    body = await request.json()
    mode = str((body or {}).get("mode") or "draft").strip().lower()
    idea = str((body or {}).get("idea") or "").strip()
    tpl = str((body or {}).get("template") or "").strip()
    with_kb = bool((body or {}).get("with_kb"))
    if mode not in ("draft", "polish"):
        raise HTTPException(status_code=400, detail="mode 仅支持 draft / polish")
    if len(idea) < 2:
        raise HTTPException(status_code=400, detail="先写一句想法：讲什么、给谁上")
    if len(idea) > 1200:
        raise HTTPException(status_code=400, detail="想法太长了（上限 1200 字）")
    from backend.api.chat_router import get_api_keys
    api_key, _ = get_api_keys(user.get("username", ""))
    if not api_key:
        raise HTTPException(status_code=400,
                            detail="AI 辅助不可用：请先在「系统配置 → AI」配置 API Key")
    if mode == "polish":
        prompt = ("你是教师的互动课堂需求润色助手。下面这段描述将提交给 OpenMAIC 云端生成互动课堂。"
                  "请在不改变老师本意的前提下把它改写得更可执行：补齐缺失的关键信息"
                  "（课型、场景数、检测方式、达成目标），删掉空话套话；"
                  "不得新增老师未提及的教材版本或学校信息。\n\n" + _ASSIST_RULES +
                  "\n\n老师的描述：\n" + idea[:1200])
    else:
        hint = ("\n课型参考：" + _ASSIST_TPL_HINT[tpl]) if tpl in _ASSIST_TPL_HINT else ""
        prompt = ("你是高中教师的互动课堂需求撰写助手。老师只给了一句话想法，"
                  "请扩写成一段可直接提交给 OpenMAIC 云端生成互动课堂的需求描述。" + hint +
                  "\n\n" + _ASSIST_RULES + "\n\n老师的想法：\n" + idea[:1200])
    from backend.api.ai_service import call_ai_async
    try:
        from backend.ai_budget import budget
        raw = await call_ai_async(prompt, api_key, json_mode=False, use_kb=with_kb,
                                  kb_query=idea[:300], max_tokens=budget("openmaic_idea"),
                                  temperature=0.6)
    except Exception as e:
        logger.warning(f"[openmaic] AI 辅助需求失败: {e}")
        raise HTTPException(status_code=502, detail=f"AI 调用失败：{e}")
    text = _clean_assist_text(raw)
    if len(text) < 10:
        raise HTTPException(status_code=502, detail="AI 没给出可用内容，请重试或自己写")
    logger.info(f"[openmaic] AI 辅助需求 mode={mode} kb={with_kb} "
                f"by {user.get('username')} -> {len(text)} 字")
    return {"status": "ok", "requirement": text, "chars": len(text), "mode": mode}


# ── 存档导出（服务端出文件：浏览器 Blob 下载在 Electron/WebView 里会掉链子）──

@router.get("/classrooms/{row_id}/archive/export")
async def export_archive(row_id: str, request: Request, fmt: str = "html", disp: str = "attach"):
    """把已归档的正文渲染成可读教案 HTML，或合并成单个 JSON 备份文件。

    fmt=html|json；disp=attach 触发下载、inline 供"浏览器里直接看/打印"。
    走 ?token= 鉴权口径（同 authedFileUrl），因此普通导航请求也能下载。
    """
    user = _user(request)
    _need_editor(user)
    row = _require_row(row_id, user)
    if row.get("archive_state") != "doc_archived" or not row.get("archive_path"):
        raise HTTPException(status_code=404, detail="正文尚未归档或任务未完成")
    data = {**_load_archive(row), "kb": _load_kb(row)}
    if not (data.get("scenes") or {}).get("scenes"):
        raise HTTPException(status_code=409, detail="存档里没有场景正文，请先重新归档一次")

    if fmt == "json":
        body, ext, media = build_archive_json(data), "json", "application/json"
    else:
        body, ext, media = render_archive_html(data), "html", "text/html"

    safe = _archive_stem(data, row, row_id)
    filename = f"{safe}.{ext}"
    # 头里的 ASCII 兜底名必须是纯 ASCII：中文进 Content-Disposition 会让 starlette
    # 按 latin-1 编码头时直接 UnicodeEncodeError，前端就收到一个空 body 的 500。
    ascii_name = re.sub(r"[^\x20-\x7e]", "", f"classroom-{row_id[-8:]}.{ext}") or f"classroom.{ext}"
    disposition = "inline" if str(disp).lower() == "inline" else "attachment"
    encoded = body.encode("utf-8")
    return Response(
        content=encoded,
        media_type=f"{media}; charset=utf-8",
        headers={
            "Content-Disposition":
                f'{disposition}; filename="{ascii_name}"; filename*=UTF-8\'\'{_urlquote(filename)}',
            "Cache-Control": "no-store",
        },
    )


# ── 导入云端已生成的课程（在 open.maic.chat 里做的课，本地没有记录）──
#
# 云端 GET /api/v1/courses 会把该访问码可见的课程全列出来（含 workspace 建的），
# 每条带 id / name / sceneCount / updatedAt / owned；再拿 id 走 get_stage + manifest + scenes
# 就能把正文整份回收进 openmaic_assets，导入后与"本页生成的课堂"同权同能
# （打开课堂、阅读视图、导出教案、登记到我的资源、绑定知识点）。不消耗生成额度。

_STAGE_ID_RE = re.compile(r"[A-Za-z0-9_\-]{4,64}")
_URL_COURSE_QS = re.compile(r"[?&]course=([A-Za-z0-9_\-]+)")
_URL_CLASSROOM = re.compile(r"/classroom/([A-Za-z0-9_\-]+)")


def _stage_source_url(sid: str) -> str:
    """两种课堂入口：workspace?course=… 与 classroom/stage-…，按 id 形态给。"""
    base = cfg.base_url()
    return f"{base}/classroom/{sid}" if sid.startswith("stage-") else f"{base}/workspace?course={sid}"


def _parse_stage_ref(raw: str) -> str:
    """从用户贴的东西里取课程 id：workspace?course=…、/classroom/stage-…、或裸 id。"""
    s = str(raw or "").strip()
    if not s:
        return ""
    m = _URL_COURSE_QS.search(s) or _URL_CLASSROOM.search(s)
    if m:
        cid = m.group(1)
    elif s.startswith("http"):
        cid = s.rstrip("/").split("?")[0].split("/")[-1]
    else:
        cid = s
    cid = cid.strip()
    return cid if _STAGE_ID_RE.fullmatch(cid) else ""


@router.get("/stages")
async def list_cloud_stages(request: Request):
    """云端课程清单（导入选择器用），标注哪些已在本地登记过。"""
    user = _user(request)
    _need_editor(user)
    _guard_enabled()
    try:
        stages = await asyncio.to_thread(client.list_stages)
    except client.MaicError as e:
        raise HTTPException(status_code=502, detail=f"读取云端课程库失败：{e.message}")
    local = await asyncio.to_thread(db.all_stage_ids)
    by_stage = {str(r.get("stage_id") or ""): r for r in local if r.get("stage_id")}
    out = []
    for s in stages:
        if not isinstance(s, dict):
            continue
        sid = str(s.get("id") or "")
        if not sid:
            continue
        r = by_stage.get(sid)
        out.append({
            "stage_id": sid,
            "name": str(s.get("name") or ""),
            "scene_count": int(s.get("sceneCount") or 0),
            "view_count": int(s.get("viewCount") or 0),
            "created_at": int(s.get("createdAt") or 0),
            "updated_at": int(s.get("updatedAt") or 0),
            "is_owner": bool(s.get("isOwner", True)),
            "imported": bool(r),
            "row_id": str((r or {}).get("id") or ""),
            "owner_name": str((r or {}).get("owner_name") or ""),
            "source_url": _stage_source_url(sid),
        })
    out.sort(key=lambda x: -(x["updated_at"] or 0))
    return {"status": "ok", "total": len(out),
            "imported": sum(1 for x in out if x["imported"]), "stages": out}


@router.post("/import")
async def import_cloud_stage(request: Request):
    """把云端一门现成的课程登记进互动课堂，并立刻回收正文 JSON。"""
    user = _user(request)
    _need_editor(user)
    _guard_enabled()
    body = await request.json()
    raw = str((body or {}).get("stage_id") or (body or {}).get("url") or "").strip()
    sid = _parse_stage_ref(raw)
    if not sid:
        raise HTTPException(status_code=400,
                            detail="没认出课程标识：请粘贴 open.maic.chat 的课堂链接（形如 …/workspace?course=xxxx）")
    exists = await asyncio.to_thread(db.find_by_stage, sid)
    if exists:
        pr = service.public_row(exists)
        pr.update(_share_state(exists))
        return {"status": "already", "classroom": pr,
                "message": "这门课之前已导入，列表里已有一条"}
    try:
        stage = await asyncio.to_thread(client.get_stage, sid)
    except client.MaicError as e:
        if e.kind == client.KIND_NOT_FOUND:
            raise HTTPException(status_code=404, detail="云端没有这门课，或当前访问码看不到它")
        raise HTTPException(status_code=502, detail=f"云端读不到这门课：{e.message}")
    info = (stage or {}).get("stage") or {}
    if not info:
        raise HTTPException(status_code=404, detail="云端没有这门课，或当前访问码看不到它")
    name = str(info.get("name") or "").strip()
    url = _stage_source_url(sid)
    row_id = await asyncio.to_thread(
        db.insert_imported, f"（云端导入）{name or sid}", user.get("username", ""),
        user.get("name") or user.get("username", ""), sid, name or sid, url)
    note = ""
    try:
        await asyncio.to_thread(service.archive_doc, row_id)
    except Exception as e:
        note = f"课程已导入，但正文回收失败（可点「存档课堂内容」重试）：{e}"
        logger.warning(f"[openmaic] 导入正文回收失败 {row_id}: {e}")
    cur = db.get_row(row_id)
    logger.info(f"[openmaic] 导入云端课程 {sid} -> {row_id} by {user.get('username')}")
    pr = service.public_row(cur)
    pr.update(_share_state(cur))
    return {"status": "ok", "classroom": pr, "message": note}
