"""研学伙伴 · 任务编排（队列 worker / 产物落盘 / 研学任务可见性）"""
from __future__ import annotations

import asyncio
import logging
import threading
from pathlib import Path
from typing import Any

from backend.plugins.deeptutor import config as cfg, db, runner

logger = logging.getLogger("smartkbs.plugins.deeptutor")

_worker_task: asyncio.Task | None = None
_worker_lock = threading.Lock()

_TERMINAL = ("done", "failed", "cancelled")


def public_run(r: dict) -> dict:
    return {k: r.get(k) for k in (
        "id", "assignment_id", "kind", "topic", "depth", "status", "stage",
        "outline_count", "result_len", "error", "owner_user", "owner_name",
        "created_at", "started_at", "finished_at")} | {"engine": "deeptutor"}


def public_assignment(a: dict, extra: dict | None = None) -> dict:
    out = {k: a.get(k) for k in (
        "id", "topic", "brief", "depth", "target_grades", "target_classes",
        "deadline_at", "status", "owner_user", "owner_name", "created_at",
        "target_scope", "scope_desc")}
    if extra:
        out.update(extra)
    return out


# ── 队列 ──

def enqueue(kind: str, topic: str, depth: str, owner_user: str, owner_name: str,
            owner_role: int, assignment_id: str = "") -> str:
    rid = db.create_run(kind, topic, depth, owner_user, owner_name, owner_role, assignment_id)
    ensure_worker()
    logger.info(f"[deeptutor] 任务入队 {rid} kind={kind} by={owner_name}")
    return rid


def ensure_worker() -> None:
    global _worker_task
    if not cfg.ready():
        return
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    with _worker_lock:
        if _worker_task is not None and not _worker_task.done():
            return
        _worker_task = loop.create_task(_worker_loop(), name="deeptutor-worker")
        logger.info("[deeptutor] worker 已启动")


def recover_orphans() -> int:
    """后端重启后，上一代 worker 的子进程无人接管：
    把 running/queued 一律标记失败，避免 UI 永远卡在「研究中 xx%」。
    （与代码练习 recover_stale_submissions 同一先例。）"""
    rows = db.fetch_status_in(("running", "queued"))
    n = 0
    for r in rows:
        db.update_run(r["id"], status="failed",
                      error="后端重启导致任务中断，请重新发起",
                      finished_at=db.now_ms())
        n += 1
    if n:
        logger.info(f"[deeptutor] 启动恢复：{n} 个中断任务已标记失败")
    return n


def stop_worker() -> None:
    global _worker_task
    if _worker_task is not None:
        _worker_task.cancel()
        _worker_task = None


async def _worker_loop() -> None:
    while True:
        if not cfg.ready():
            global _worker_task
            _worker_task = None
            logger.info("[deeptutor] 开关关闭/引擎缺失，worker 退出（零足迹）")
            return
        try:
            await _drain()
        except asyncio.CancelledError:
            raise
        except Exception as e:
            logger.error(f"[deeptutor] worker 异常: {e}", exc_info=True)
        await asyncio.sleep(6)


async def _drain() -> None:
    running = db.fetch_status_in(("running",))
    slots = cfg.concurrent() - len(running)
    if slots <= 0:
        return
    for row in db.fetch_status_in(("queued",))[:slots]:
        rid = row["id"]
        db.update_run(rid, status="running", started_at=db.now_ms(), stage="starting", error="")
        asyncio.create_task(_execute(row), name=f"dt-exec-{rid}")


async def _execute(row: dict) -> None:
    rid = row["id"]
    runner._clear_cancelled(rid)

    def on_stage(stage: str) -> None:
        try:
            db.update_run(rid, stage=stage)
        except Exception:
            pass

    try:
        if row["kind"] == "research":
            res = await asyncio.to_thread(runner.deep_research, row["topic"],
                                          row.get("depth") or "quick", rid, on_stage)
            payload, meta = res["report"], {"outline_count": res.get("outline_count", 0)}
        elif row["kind"] == "visualize":
            res = await asyncio.to_thread(runner.visualize, row["topic"], rid, on_stage)
            payload = res["content"]
            meta = {}
        else:
            raise runner.DtError("failed", f"未知任务类型 {row['kind']}")
        path = _save_artifact(rid, payload, row["kind"])
        db.update_run(rid, status="done", stage="finished", result_path=path,
                      result_len=len(payload), finished_at=db.now_ms(), **meta)
        logger.info(f"[deeptutor] 完成 {rid} len={len(payload)}")
    except runner.DtError as e:
        status = "cancelled" if e.kind == "cancelled" else "failed"
        cur = db.get_row_status(rid)
        if cur != "cancelled":          # 用户已点取消：不覆写
            db.update_run(rid, status=status, error=f"[{e.kind}] {e.message}",
                          finished_at=db.now_ms())
        logger.warning(f"[deeptutor] 失败/取消 {rid}: {e.kind} {e.message}")
    except Exception as e:
        cur = db.get_row_status(rid)
        if cur != "cancelled":
            db.update_run(rid, status="failed", error=str(e)[:300], finished_at=db.now_ms())
        logger.error(f"[deeptutor] 执行异常 {rid}: {e}", exc_info=True)


def _strip_fence(raw: str) -> str:
    """剥掉 ```html / ```markdown 代码围栏——DeepTutor 常把产物整个包在围栏里返回。"""
    import re as _re
    s = (raw or "").strip()
    m = _re.match(r"^```[a-zA-Z]*\n?([\s\S]*?)\n?```$", s)
    return m.group(1) if m else raw


def _save_artifact(rid: str, payload: str, kind: str) -> str:
    from backend.config import STORAGE_DIR
    payload = _strip_fence(payload)
    d = Path(STORAGE_DIR) / "dt_assets" / rid
    d.mkdir(parents=True, exist_ok=True)
    looks_html = payload.lstrip()[:15].lower().startswith(("<!doctype", "<html", "<svg"))
    fn = "output.html" if looks_html else ("report.md" if kind == "research" else "output.md")
    (d / fn).write_text(payload, encoding="utf-8")
    return f"dt_assets/{rid}/{fn}"


def read_result(rid: str) -> str:
    row = db.get_run(rid)
    if not row or not row.get("result_path"):
        return ""
    from backend.config import STORAGE_DIR
    p = Path(STORAGE_DIR) / str(row["result_path"])
    return p.read_text(encoding="utf-8") if p.exists() else ""


def cancel(rid: str) -> bool:
    db.update_run(rid, status="cancelled", finished_at=db.now_ms())
    return runner.cancel(rid)


# ── 研学任务（教师布置 → 学生执行）──

def _student_grade_class(username: str) -> tuple[str, set[str]]:
    """JWT 载荷不含年级/班级——必须回查 users 表（与 check_share_visibility 同口径）。
    返回 (年级, 班级候选串集合)：class 列可能是整数 1，任务侧写的是 '1班'/'高一1班'。"""
    import re as _re
    from backend.database import execute_query
    rows = execute_query("SELECT grade, class FROM users WHERE username=?", (username,))
    if not rows:
        return "", set()
    grade = str(rows[0][0] or "")
    raw = str(rows[0][1] or "")
    variants = set()
    if raw:
        variants.add(raw)
        m = _re.search(r"\d+", raw)
        digits = m.group(0) if m else ""
        if digits:
            variants |= {digits, f"{digits}班", f"{grade}{digits}班", f"{grade}{digits}"}
    return grade, variants


def assignments_for_student(user: dict) -> list[dict]:
    """按统一范围语义（all/teacher_classes/grade/class/individual）匹配可见 active 任务。"""
    uname = str(user.get("username") or "")
    grade, cls_variants = _student_grade_class(uname)
    out = []
    from backend.plugins._scope import describe as _describe
    for a in db.list_assignments(active_only=True):
        scope = str(a.get("target_scope") or "teacher_classes")
        grades = [g.strip() for g in str(a.get("target_grades") or "").split(",") if g.strip()]
        classes = [c.strip() for c in str(a.get("target_classes") or "").split(",") if c.strip()]
        users = [u.strip() for u in str(a.get("target_users") or "").split(",") if u.strip()]
        if scope == "all":
            pass
        elif scope == "individual":
            if uname not in users:
                continue
        elif scope == "teacher_classes":
            from backend.permission_service import is_student_in_teacher_scope
            if not is_student_in_teacher_scope(uname, str(a.get("owner_user") or "")):
                continue
        else:  # grade / class
            if grades and grade not in grades:
                continue
            if scope == "class" and classes and not any(
                c in cls_variants or any(c in v or v in c for v in cls_variants) for c in classes
            ):
                continue
        a = dict(a)
        a["scope_desc"] = _describe(scope, a.get("target_grades") or "",
                                    a.get("target_classes") or "", a.get("target_users") or "")
        mine = [r for r in db.list_runs(owner_user=user.get("username"),
                                        assignment_id=a["id"], limit=20)]
        latest = mine[0] if mine else None
        out.append(public_assignment(a, {
            "my_run": public_run(latest) if latest else None,
            "done": bool(latest and latest.get("status") == "done"),
        }))
    return out


def summary() -> dict:
    rows = db.fetch_status_in(("queued", "running"))
    return {
        "enabled": cfg.enabled(),
        "for_teacher": cfg.for_teacher(),
        "for_student": cfg.for_student(),
        "ready": cfg.ready(),
        "binary": cfg.binary(),
        "home": cfg.home(),
        "queued": sum(1 for r in rows if r["status"] == "queued"),
        "running": sum(1 for r in rows if r["status"] == "running"),
        "concurrent": cfg.concurrent(),
        "timeout_min": cfg.timeout_min(),
        "worker": _worker_task is not None and not _worker_task.done(),
    }
