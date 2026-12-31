"""OpenMAIC 插件 · 任务编排（提交队列 / 轮询器 / 正文归档 / SSE 广播）

生命周期：queued（本地排队，受日额度与并发闸约束）→ running（云端执行中）
→ succeeded / failed（failed 且 retryable=1 可原地续跑）。
关闭态零足迹：enabled()=False 时轮询器直接退出并释放任务句柄，不产生任何外部请求。
"""
from __future__ import annotations

import asyncio
import json
import logging
import time
import uuid
from pathlib import Path
from typing import Any

from backend.plugins.openmaic import client, config as cfg, db, kb_bridge

logger = logging.getLogger("smartkbs.plugins.openmaic")

_TERMINAL = ("succeeded", "failed", "deleted")

# 事件广播：row_id -> 订阅队列集合（SSE 端点消费）
_listeners: dict[str, set[asyncio.Queue]] = {}
_poller_task: asyncio.Task | None = None


# ── 广播 ──

def subscribe(row_id: str) -> asyncio.Queue:
    q: asyncio.Queue = asyncio.Queue(maxsize=64)
    _listeners.setdefault(row_id, set()).add(q)
    return q


def unsubscribe(row_id: str, q: asyncio.Queue) -> None:
    _listeners.get(row_id, set()).discard(q)


async def _broadcast(row: dict) -> None:
    payload = json.dumps(public_row(row), ensure_ascii=False)
    for q in list(_listeners.get(row["id"], set())):
        try:
            if q.full():
                continue
            q.put_nowait(payload)
        except Exception:
            pass


# ── 对外行结构（不含内部字段）──

def public_row(row: dict, position: int | None = None) -> dict:
    out = {k: row.get(k) for k in (
        "id", "job_id", "run_id", "stage_id", "requirement", "status", "step",
        "scenes_done", "scenes_total", "result_url", "warning", "error", "retryable",
        "archive_state", "owner_user", "owner_name", "course_node_id", "last_error",
        "created_at", "updated_at", "finished_at", "published", "resource_id", "share_desc",
        "view_count", "viewer_count", "cloud_view_count", "reconciled_at", "title")}
    out["engine"] = "openmaic"
    out["material_count"] = len(_material_ids(row))
    # 知识库素材增强：状态 + 规模 + 出处（前端据此显示 📚 标签与预览）
    out["kb_state"] = str(row.get("kb_state") or "")
    out["kb_chars"] = int(row.get("kb_chars") or 0)
    out["kb_docs"] = int(row.get("kb_docs") or 0)
    out["kb_refs"] = _kb_refs(row)
    if position is not None:
        out["queue_position"] = position
    return out


def queue_position(row_id: str) -> int | None:
    queued = db.fetch_status_in(("queued",))
    for i, r in enumerate(queued):
        if r["id"] == row_id:
            return i + 1
    return None


# ── 提交入口（router 调用）──

async def enqueue(requirement: str, owner_user: str, owner_name: str,
                  course_node_id: int | None = None,
                  material_ids: list[str] | None = None,
                  kb: dict | None = None) -> dict:
    """kb：kb_bridge.build() 的产物（含 markdown 正文）。

    正文在这里落盘，但 materialId 要等到 dispatch 前才申请 —— 上游素材只有 24h
    有效期，当日额度用尽排到次日的任务不能拿着过期 id 去提交。
    """
    refs = json.dumps([m for m in (material_ids or []) if str(m).strip()], ensure_ascii=False)
    pack = dict(kb or {})
    md = str(pack.pop("markdown", "") or "")
    if pack.get("state"):
        logger.info(f"[openmaic] 知识库增强 state={pack.get('state')} chars={pack.get('chars')} "
                    f"docs={pack.get('docs')} ms={pack.get('ms')} err={str(pack.get('error') or '')[:120]}")
    row_id = db.new_id()
    if md:
        # 顺序要紧：先写正文、再让这行带着 kb_state=ready 出现。反过来做的话，
        # 轮询器可能在 await 落盘的间隙里抢跑，拿不到文件就把增强标成 upload_failed。
        try:
            await asyncio.to_thread(kb_bridge.write_digest, row_id, md)
        except Exception as e:
            logger.warning(f"[openmaic] 资料包正文落盘失败 {row_id}: {e}")
            pack = {"state": kb_bridge.FAILED, "refs": [], "chars": 0, "docs": 0,
                    "query": str(pack.get("query") or ""), "error": str(e)[:160]}
            md = ""
    row_id = db.insert_row(requirement, owner_user, owner_name, course_node_id,
                           refs if material_ids else "", pack or None, rid=row_id)
    ensure_poller()
    row = db.get_row(row_id)
    if row is None:
        raise RuntimeError("任务入库失败（数据库写入未生效）")
    logger.info(f"[openmaic] 任务入队 {row_id} by {owner_name}")
    return row


# ── 轮询器 ──

def ensure_poller() -> None:
    global _poller_task
    if not cfg.enabled():
        return
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    if _poller_task is not None and not _poller_task.done():
        return
    _poller_task = loop.create_task(_poller_loop(), name="openmaic-poller")
    logger.info("[openmaic] 轮询器已启动")


def stop_poller() -> None:
    global _poller_task
    if _poller_task is not None:
        _poller_task.cancel()
        _poller_task = None


async def _poller_loop() -> None:
    err_streak = 0
    while True:
        if not cfg.enabled():
            global _poller_task
            _poller_task = None
            logger.info("[openmaic] 开关已关闭，轮询器退出（零足迹）")
            return
        try:
            await _tick()
            err_streak = 0
        except asyncio.CancelledError:
            raise
        except Exception as e:
            err_streak += 1
            logger.error(f"[openmaic] 轮询 tick 异常(第{err_streak}次): {e}", exc_info=True)
        await asyncio.sleep(cfg.poll_seconds() if err_streak == 0 else 15)


async def _tick() -> None:
    await _dispatch_queued()
    await _advance_running()
    # 低频顺带：viewCount 云端对账（间隔内直接跳过，不产生额外请求）
    try:
        await asyncio.to_thread(reconcile_view_counts)
    except Exception as e:
        logger.debug(f"[openmaic] 对账异常（忽略）: {e}")


async def _dispatch_queued() -> None:
    if not cfg.configured():
        return
    active = db.fetch_status_in(("running",))
    slots = cfg.max_concurrent() - len(active)
    if slots <= 0:
        return
    today = time.strftime("%Y-%m-%d")
    if cfg.daily_limit() <= 0:
        return
    for row in db.fetch_status_in(("queued",)):
        if slots <= 0:
            break
        if db.quota_today(today) >= cfg.daily_limit():
            _set(row, last_error="今日额度已用完，排队至次日自动提交")
            break
        try:
            material_ids, kb_id = await asyncio.to_thread(_submit_ids, row)
            b = await asyncio.to_thread(client.submit_generation,
                                        kb_bridge.with_directive(row["requirement"], kb_id),
                                        material_ids)
        except client.MaicError as e:
            if e.kind in (client.KIND_AUTH, client.KIND_CONFIG, client.KIND_UPSTREAM):
                # 需要人介入（码失效 / 云端模型没配 / 云端接口已变更）：停在队列里，明确原因
                _set(row, last_error=e.message)
                logger.error(f"[openmaic] 提交被拒 {row['id']}: {e.kind} {e.message}")
                break
            if e.kind == client.KIND_QUOTA:
                _set(row, last_error="今日额度已用完，排队至次日自动提交")
                break
            _set(row, last_error=f"提交失败（{e.kind}）：{e.message}，稍后自动重试")
            continue
        except Exception as e:
            _set(row, last_error=f"提交异常：{e}，稍后自动重试")
            continue
        db.quota_incr(today)
        slots -= 1
        _set(row, job_id=b.get("jobId") or b.get("runId") or "",
             run_id=b.get("runId") or b.get("jobId") or "",
             status="running", step=b.get("step") or "queued", last_error="")
        cur = db.get_row(row["id"])
        if cur:
            await _broadcast(cur)
        logger.info(f"[openmaic] 已提交 {row['id']} -> {b.get('jobId')}")


async def _advance_running() -> None:
    for row in db.fetch_status_in(("running",)):
        job_id = row.get("job_id") or ""
        if not job_id:
            continue
        try:
            b = await asyncio.to_thread(client.poll_job, job_id)
        except client.MaicError as e:
            if e.kind == client.KIND_NOT_FOUND:
                _set(row, status="failed", error="云端已查不到该任务（可能过期或被删除）",
                     retryable=0, finished_at=db.now_ms())
                cur = db.get_row(row["id"])
                if cur:
                    await _broadcast(cur)
            else:
                _set(row, last_error=f"轮询暂败（{e.kind}），继续等待")   # 瞬时错误不杀任务
            continue
        except Exception as e:
            _set(row, last_error=f"轮询异常：{e}", )
            continue

        status = (b.get("status") or "").lower()
        done = bool(b.get("done"))
        fields: dict[str, Any] = {
            "step": b.get("step") or row.get("step") or "",
            "scenes_done": int(b.get("scenesGenerated") or 0),
            "scenes_total": int(b.get("totalScenes") or 0),
            "last_error": "",
        }
        result = b.get("result") or {}
        if status == "succeeded" and done:
            fields.update(
                status="succeeded",
                stage_id=result.get("classroomId") or row.get("stage_id") or "",
                result_url=result.get("url") or "",
                warning=result.get("warning") or "",
                finished_at=db.now_ms(), error="",
            )
        elif status == "failed" and done:
            fields.update(
                status="failed",
                error=str(b.get("error") or "云端生成失败")[:500],
                retryable=1 if b.get("retryable") else 0,
                finished_at=db.now_ms(),
            )
        elif status in ("queued", "running"):
            fields["status"] = "running"
        _set(row, **fields)
        cur = db.get_row(row["id"])
        if cur:
            await _broadcast(cur)
            if fields.get("status") == "succeeded":
                try:
                    await _on_success(cur)
                except Exception as e:
                    logger.warning(f"[openmaic] 成功后处理异常 {row['id']}: {e}")


async def _on_success(row: dict) -> None:
    if cfg.auto_archive() and row.get("stage_id"):
        try:
            await asyncio.to_thread(archive_doc, row["id"])
        except Exception as e:
            logger.warning(f"[openmaic] 归档失败 {row['id']}: {e}")
            _set(db.get_row(row["id"]) or row, archive_state="failed")
            await _broadcast(db.get_row(row["id"]))
    # 素材清理（上游 24h TTL 兜底）：老师的手工附件 + 知识库资料包。
    # 删失败要留痕：刚生成完就删，云端可能还占着这个素材（实测见过没删掉的），
    # 静默 pass 会让人以为已经清了 —— 教材原文在云端多留一天是要给人看的。
    to_clean = _material_ids(row)
    if row.get("kb_material_id"):
        to_clean.append(str(row["kb_material_id"]))
    for mid in [x for x in to_clean if x]:
        try:
            await asyncio.to_thread(client.delete_material, mid)
        except Exception as e:
            logger.info(f"[openmaic] 素材 {mid} 未清理（{type(e).__name__}），交由云端 24h TTL 回收")


def archive_doc(row_id: str) -> str:
    """回收 stage + manifest + scenes 正文 JSON 到本地，返回目录路径。"""
    row = db.get_row(row_id)
    if not row or not row.get("stage_id"):
        raise RuntimeError("任务未完成或缺少课堂标识")
    stage = client.get_stage(row["stage_id"])
    manifest = client.get_manifest(row["stage_id"])
    ids = [s.get("id") for s in manifest.get("scenes", []) if s.get("id")]
    scenes = client.get_scenes(row["stage_id"], ids) if ids else {"scenes": []}
    from backend.config import STORAGE_DIR
    out = Path(STORAGE_DIR) / "openmaic_assets" / row_id
    out.mkdir(parents=True, exist_ok=True)
    (out / "stage.json").write_text(
        json.dumps(stage, ensure_ascii=False, indent=1), encoding="utf-8")
    (out / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=1), encoding="utf-8")
    (out / "scenes.json").write_text(
        json.dumps(scenes, ensure_ascii=False), encoding="utf-8")
    (out / "index.json").write_text(json.dumps({
        "id": row_id, "stage_id": row["stage_id"], "title": (stage.get("stage") or {}).get("name") or "",
        "scene_count": len(ids), "archived_at": db.now_ms(), "source": row.get("result_url") or "",
    }, ensure_ascii=False, indent=1), encoding="utf-8")
    rel = str(out.relative_to(Path(STORAGE_DIR)))
    cloud_title = str(((stage or {}).get("stage") or {}).get("name") or "").strip()
    _set(row, archive_state="doc_archived", archive_path=rel,
         **({"title": cloud_title} if cloud_title else {}))
    logger.info(f"[openmaic] 正文归档完成 {row_id} scenes={len(ids)}")
    return str(out)


def _submit_ids(row: dict) -> tuple[list[str], str]:
    """组装 materialIds：资料包在真正提交前才上传，失败不拦生成（额度只有 10 次/天）。

    返回 (最终 materialIds, 知识库素材 id)；后者用来决定要不要给需求追加"教材依据"指令。
    """
    attach = _material_ids(row)
    kb_id = str(row.get("kb_material_id") or "")
    if str(row.get("kb_state") or "") == kb_bridge.READY and not kb_id:
        mid, err = kb_bridge.upload(row)
        if mid:
            kb_id = mid
            db.update_row(row["id"], kb_material_id=mid)
        else:
            db.update_row(row["id"], kb_state=kb_bridge.UPLOAD_FAILED)
            logger.warning(f"[openmaic] 知识库素材上传失败 {row['id']}：{err}，本课按原需求生成")
    return kb_bridge.order_ids(kb_id, attach), kb_id


def _kb_refs(row: dict) -> list[dict]:
    try:
        refs = json.loads(row.get("kb_refs") or "[]")
        return refs if isinstance(refs, list) else []
    except Exception:
        return []


def _material_ids(row: dict) -> list[str]:
    try:
        refs = json.loads(row.get("material_refs") or "[]")
        return [x for x in refs if isinstance(x, str)]
    except Exception:
        return []


def _set(row: dict, **fields: Any) -> None:
    db.update_row(row["id"], **fields)


# ── 状态摘要（router /status 用）──

def summary() -> dict:
    today = time.strftime("%Y-%m-%d")
    rows = db.fetch_status_in(("queued", "running"))
    return {
        "enabled": cfg.enabled(),
        "configured": cfg.configured(),
        "today_used": db.quota_today(today),
        "today_limit": cfg.daily_limit(),
        "queued": sum(1 for r in rows if r["status"] == "queued"),
        "running": sum(1 for r in rows if r["status"] == "running"),
        "polling": _poller_task is not None and not _poller_task.done(),
    }


# ── P3 发布链路：跳转页 + shared_resources 登记（复用资源中心与共享规则）──

_JUMP_CSS = """
:root{color-scheme:light dark}
*{box-sizing:border-box;margin:0;padding:0}
body{font-family:-apple-system,'Segoe UI','Microsoft YaHei',sans-serif;background:#f5f7fa;
 min-height:100vh;display:flex;align-items:center;justify-content:center;padding:24px}
.card{max-width:560px;width:100%;background:#fff;border-radius:16px;padding:36px 32px;
 box-shadow:0 8px 30px rgba(30,60,120,.10)}
.badge{display:inline-block;font-size:12px;color:#1677ff;background:#e8f1ff;border-radius:999px;
 padding:4px 12px;margin-bottom:14px;letter-spacing:.5px}
h1{font-size:22px;color:#17233d;margin-bottom:10px;line-height:1.35}
.meta{font-size:12px;color:#7a869a;margin-bottom:14px}
.desc{font-size:14px;color:#3d4a63;line-height:1.7;margin-bottom:22px}
.btn{display:block;text-align:center;background:#1677ff;color:#fff;text-decoration:none;
 font-size:17px;font-weight:600;border-radius:10px;padding:14px 0;transition:background .2s}
.btn:hover{background:#0958d9}
.tip{font-size:12px;color:#8a94a6;line-height:1.8;margin-top:18px}
.foot{font-size:11px;color:#b3bac6;margin-top:22px;border-top:1px solid #eef1f5;padding-top:12px}
@media (prefers-color-scheme:dark){body{background:#141821}
 .card{background:#1d2330;box-shadow:none}h1{color:#e8edf6}.desc{color:#b9c3d6}
 .meta,.tip{color:#7e8aa0}.foot{color:#5d6678;border-color:#2a3242}}
"""


def _esc(x: str) -> str:
    import html as _h
    return _h.escape(str(x or ""), quote=True)


def _lesson_title(row: dict) -> str:
    """优先 title 列（归档/对账回写）；其次归档 index.json；最后需求前 24 字。"""
    if str(row.get("title") or "").strip():
        return str(row["title"]).strip()
    try:
        if row.get("archive_path"):
            from backend.config import STORAGE_DIR
            import json as _j
            from pathlib import Path as _P
            idx = _P(STORAGE_DIR) / row["archive_path"] / "index.json"
            if idx.exists():
                ttl = (_j.loads(idx.read_text(encoding="utf-8")) or {}).get("title")
                if ttl:
                    return str(ttl).strip()
    except Exception:
        pass
    req = (row.get("requirement") or "").strip()
    return req[:24] + ("…" if len(req) > 24 else "")


def _jump_page_html(row: dict, title: str) -> str:
    import time as _t
    scenes = f"{row.get('scenes_total') or row.get('scenes_done') or ''} 个场景" if (row.get("scenes_total") or row.get("scenes_done")) else "AI 编排"
    desc = (row.get("requirement") or "").strip()[:120]
    return (
        "<!DOCTYPE html><html lang=\"zh-CN\"><head><meta charset=\"utf-8\">"
        "<meta name=\"viewport\" content=\"width=device-width,initial-scale=1\">"
        f"<title>{_esc(title)} · 互动课堂</title><style>{_JUMP_CSS}</style></head><body>"
        "<div class=\"card\"><span class=\"badge\">互动课堂 · AI 多智能体</span>"
        f"<h1>{_esc(title)}</h1>"
        f"<p class=\"meta\">{_esc(row.get('owner_name') or '')} · {scenes} · 发布于 {_t.strftime('%Y-%m-%d')}</p>"
        f"<p class=\"desc\">{_esc(desc)}</p>"
        f"<a class=\"btn\" id=\"go\" href=\"{_esc(row.get('result_url') or '')}\" target=\"_blank\" rel=\"noopener\" style=\"display:none\">▶ 进入课堂</a>"
        "<p class=\"tip\" id=\"wait\">正在检查课程开放状态…</p>"
        "<p class=\"tip\" id=\"closed\" style=\"display:none;color:#c9791f\">本课暂未向学生开放，请听老师安排。</p>"
        "<script>(function(){try{var t=localStorage.getItem('smartkb_token');fetch('/api/openmaic/student-gate',{headers:t?{Authorization:'Bearer '+t}:{}}).then(function(r){return r.json()}).then(function(d){document.getElementById('wait').style.display='none';if(d&&d.open){document.getElementById('go').style.display='block';}else{document.getElementById('closed').style.display='block';}}).catch(function(){document.getElementById('wait').style.display='none';document.getElementById('closed').style.display='block';});}catch(e){}})();</script>"
        "<p class=\"tip\">课堂在新窗口打开：可直接与 AI 老师、AI 同学对话，完成随堂测验，无需注册。<br>"
        "打不开？请确认校园网可访问 open.maic.chat，或联系任课老师。</p>"
        "<p class=\"foot\">由 SmartKBS 发布 · 本页为课程入口，内容归属以云端课堂为准</p>"
        "</div></body></html>"
    )


def publish(row_id: str, operator: str, target_scope: str,
            grades_csv: str = "", classes_csv: str = "", users_csv: str = "") -> dict:
    row = db.get_row(row_id)
    if not row:
        raise RuntimeError("课堂任务不存在")
    if row.get("status") != "succeeded" or not row.get("result_url") or not row.get("stage_id"):
        raise RuntimeError("课堂尚未生成完成，无法发布")
    from backend.utils import get_account_html_dir
    from backend.config import STORAGE_DIR
    from backend.database import execute_query, execute_insert_update
    import os as _os
    import time as _t

    owner = row.get("owner_user") or operator
    title = _lesson_title(row)
    html_dir = get_account_html_dir(owner)
    _os.makedirs(html_dir, exist_ok=True)
    import re as _re
    safe = _re.sub(r'[\\/:*?"<>|\s]+', '', title)[:24] or "课堂"
    # 平台惯例：{标题}_{短标识}_互动课堂.html —— 资源中心直接以文件名为展示名
    fname = f"{safe}_{str(row['stage_id'])[-6:]}_互动课堂.html"
    target = _os.path.join(html_dir, fname)
    with open(target, "w", encoding="utf-8") as f:
        f.write(_jump_page_html(row, title))
    rel_path = _os.path.relpath(target, str(STORAGE_DIR)).replace("\\", "/")

    now = _t.strftime("%Y-%m-%d %H:%M:%S")
    # 注册模型：发布=登记进"我的资源"（私有）。是否给学生，走平台既有共享/知识点绑定。
    share_scope = "teacher"
    users_csv = owner
    grades_csv, classes_csv = "", ""
    desc = "已登记（未共享）"
    execute_insert_update(
        """INSERT INTO shared_resources
           (owner_username, file_path, file_name, resource_type, share_scope,
            target_users, target_grade, target_class, created_at, updated_at)
           VALUES (?,?,?,?,?,?,?,?,?,?)
           ON CONFLICT(owner_username, file_path, resource_type)
           DO UPDATE SET share_scope=excluded.share_scope, target_grade=excluded.target_grade,
                         target_class=excluded.target_class, file_name=excluded.file_name,
                         updated_at=excluded.updated_at""",
        (owner, rel_path, title, "html", share_scope, users_csv, grades_csv, classes_csv, now, now),
    )
    r = execute_query(
        "SELECT id FROM shared_resources WHERE owner_username=? AND file_path=? AND resource_type='html'",
        (owner, rel_path))
    res_id = int(r[0][0]) if r else 0



    db.update_row(row_id, published=1, resource_id=res_id, share_desc=desc)
    try:
        from backend import shared_assets
        shared_assets.invalidate_cache()
    except Exception:
        pass
    logger.info(f"[openmaic] 已发布 {row_id} → 资源中心 id={res_id} scope={share_scope} ({desc})")
    return {"resource_id": res_id, "share_desc": desc, "file_path": rel_path}


def unpublish(row_id: str) -> None:
    row = db.get_row(row_id)
    if not row:
        return
    res_id = int(row.get("resource_id") or 0)
    if res_id:
        from backend.database import execute_insert_update, execute_query
        r = execute_query("SELECT owner_username, file_path FROM shared_resources WHERE id=?", (res_id,))
        if r:
            owner, rel_path = r[0][0], r[0][1]
            execute_insert_update("DELETE FROM shared_resources WHERE id=?", (res_id,))
            try:
                import os as _os
                from backend.config import STORAGE_DIR
                fp = _os.path.join(str(STORAGE_DIR), *rel_path.split("/"))
                if _os.path.exists(fp):
                    _os.remove(fp)
            except Exception:
                pass
    db.update_row(row_id, published=0, resource_id=0, share_desc="")
    try:
        from backend import shared_assets
        shared_assets.invalidate_cache()
    except Exception:
        pass
    logger.info(f"[openmaic] 已取消发布 {row_id}")


# ── viewCount 云端对账回流（GET /api/v1/courses → 本地记录；轮询器每 15 分钟顺带跑）──

_last_reconcile_ts: float = 0.0
RECONCILE_INTERVAL = 900  # 秒


def reconcile_view_counts(force: bool = False) -> dict:
    """访问统计对账：
    - 权威来源=本地 resource_view_logs（学生每次打开入口页由 files_router 自动记录）
    - 云端 viewCount 仅作参考字段（实测匿名访问不计数，仅账号内浏览才涨）
    """
    global _last_reconcile_ts
    import time as _t
    if not force and (_t.time() - _last_reconcile_ts) < RECONCILE_INTERVAL:
        return {"checked": 0, "updated": 0, "skipped": "interval"}
    rows = [r for r in db.list_rows(limit=500) if r.get("stage_id")]
    now_ms = db.now_ms()
    updated = 0
    # 本地日志聚合（一条 SQL 全量）
    local_stats: dict[str, tuple[int, int]] = {}
    try:
        from backend.database import execute_query
        for fp, total, uniq in execute_query(
            """SELECT file_path, COUNT(*), COUNT(DISTINCT student_username)
               FROM resource_view_logs WHERE resource_type='html' AND (file_path LIKE '%openmaic_%' OR file_path LIKE '%_互动课堂%')
               GROUP BY file_path"""
        ):
            local_stats[str(fp or "")] = (int(total or 0), int(uniq or 0))
    except Exception as e:
        logger.warning(f"[openmaic] 本地访问聚合失败: {e}")
    # 云端 viewCount
    cloud: dict[str, int] = {}
    cloud_ok = False
    if cfg.configured():
        try:
            for st in client.list_stages():
                if isinstance(st, dict) and st.get("id"):
                    cloud[str(st["id"])] = st
            cloud_ok = True
        except client.MaicError as e:
            logger.info(f"[openmaic] 云端对账跳过（{e.kind}），仅刷本地统计")
    for r in rows:
        fields: dict = {"reconciled_at": now_ms}
        published = bool(int(r.get("published") or 0))
        # 入口页 file_path 从发布记录反查（resource_id → shared_resources）
        fp = ""
        if published and int(r.get("resource_id") or 0) > 0:
            fp = _file_path_of_resource(int(r["resource_id"]))
        if fp and fp in local_stats:
            total, uniq = local_stats[fp]
            if total != int(r.get("view_count") or 0) or uniq != int(r.get("viewer_count") or 0):
                fields["view_count"] = total
                fields["viewer_count"] = uniq
        # 未发布/已撤回：入口页已不存在，历史统计清零，避免卡片挂着过期数字
        if not published:
            if int(r.get("view_count") or 0) or int(r.get("viewer_count") or 0):
                fields.update(view_count=0, viewer_count=0)
        if cloud_ok and r.get("stage_id") and r["stage_id"] in cloud:
            stg = cloud[r["stage_id"]]
            # 新契约（/api/v1/courses）不再给云端浏览量：没这个字段就不动旧值，别把参考数清零
            if "viewCount" in stg:
                fields["cloud_view_count"] = int(stg.get("viewCount") or 0)
            cname = str(stg.get("name") or "").strip()
            if cname and cname != str(r.get("title") or ""):
                fields["title"] = cname
        if len(fields) > 1:
            db.update_row(r["id"], **fields)
            updated += 1
        else:
            db.update_row(r["id"], reconciled_at=now_ms)
    _last_reconcile_ts = _t.time()
    logger.info(f"[openmaic] 访问对账完成: checked={len(rows)} updated={updated} cloud_ok={cloud_ok}")
    return {"checked": len(rows), "updated": updated, "cloud": cloud_ok}


def _file_path_of_resource(resource_id: int) -> str:
    try:
        from backend.database import execute_query
        r = execute_query("SELECT file_path FROM shared_resources WHERE id=?", (resource_id,))
        return str(r[0][0]) if r and r[0][0] else ""
    except Exception:
        return ""
