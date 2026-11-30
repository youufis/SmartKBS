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

from backend.plugins.openmaic import client, config as cfg, db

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
        "created_at", "updated_at", "finished_at")}
    out["engine"] = "openmaic"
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
                  course_node_id: int | None = None) -> dict:
    row_id = db.insert_row(requirement, owner_user, owner_name, course_node_id)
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
            material_ids = _material_ids(row)
            b = await asyncio.to_thread(client.submit_generation,
                                        row["requirement"], material_ids)
        except client.MaicError as e:
            if e.kind in (client.KIND_AUTH, client.KIND_CONFIG):
                _set(row, last_error=e.message)     # 需要人介入：停在队列里，明确原因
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
                await _on_success(cur)


async def _on_success(row: dict) -> None:
    if cfg.auto_archive() and row.get("stage_id"):
        try:
            await asyncio.to_thread(archive_doc, row["id"])
        except Exception as e:
            logger.warning(f"[openmaic] 归档失败 {row['id']}: {e}")
            _set(db.get_row(row["id"]) or row, archive_state="failed")
            await _broadcast(db.get_row(row["id"]))
    # 素材清理（P3 素材桥启用后生效；上游 24h TTL 兜底）
    for mid in _material_ids(row):
        try:
            await asyncio.to_thread(client.delete_material, mid)
        except Exception:
            pass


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
    _set(row, archive_state="doc_archived", archive_path=rel)
    logger.info(f"[openmaic] 正文归档完成 {row_id} scenes={len(ids)}")
    return str(out)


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
