# -*- coding: utf-8 -*-
"""作业中心：提交后自动批改（持久化队列 + 单个后台 worker）

2026-12-10 拍板口径（与主观题一致）：
- 学生提交/重交后自动进队，后台批改，不需要教师点按钮；
- 批完即可见（沿用现有“批完即可见”，published 只表示“通知过没有”）；
- 教师改过分的（graded_by='teacher' 或 teacher_score 非空）自动跳过，绝不覆盖；
- 判不准/调用失败一律转 needs_review，绝不猜分。

为什么单独一个 worker：
- ai_grading.py 的 SourceAdapter 契约是「答卷 answers JSON + attempt」，作业是
  「文件批次 / 汇总文件 + student」，硬套会把两边都拧变形；
- ai_task_manager 是内存任务，重启即丢，不能作为“提交后一定会批”的底座。

本模块只依赖 database/logger；真正批改时才延迟导入 tasks_router，避免循环依赖。
"""
from __future__ import annotations

import asyncio
import threading
import time
from typing import Any, Optional

from backend.database import (execute_query, execute_query_dict, execute_insert_update,
                              get_transaction)
from backend.logger import logger

# ── 可调参数（系统配置里同名键可覆盖）──
_DEFAULTS: dict[str, int] = {
    "HOMEWORK_AUTO_GRADE_ENABLED": 1,     # 总开关
    "HOMEWORK_AUTO_INTERVAL_SEC": 25,     # 后台扫描节拍
    "HOMEWORK_AUTO_BATCH_SIZE": 12,       # 一次 AI 调用最多合几份
    "HOMEWORK_AUTO_RETRY_MAX": 3,         # 连续失败几次后转人工
    "HOMEWORK_AUTO_STALE_RUNNING_MIN": 10,  # running 超过多久视为进程被杀，重新排队
}
_BACKOFF_SEC = (60, 300, 900)             # 第 1/2/3 次失败后的等待
_STARTED = threading.Event()
_BUSY = threading.Lock()


def _cfg(key: str, fallback: int) -> int:
    try:
        from backend.api.config_router import get_config_value
        raw = get_config_value(key, fallback)
        return int(raw) if raw not in (None, "") else fallback
    except Exception:
        return fallback


def _now() -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S")


def _after(seconds: int) -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(time.time() + max(0, seconds)))


# ════════════════════════════════════════════════════════════
# 队列读写
# ════════════════════════════════════════════════════════════

def enqueue(task_id: str, student: str, seq: int = 0, submitted_at: str = "") -> bool:
    """把「某学生的某次提交」放进自动批改队列。

    - 第一次提交：插入；
    - 重交：只有 seq / submitted_at 比队列里新才重置为 queued（避免把已经批完的
      旧版本又批一遍，也避免失败超过上限后每轮无限重试）；
    - 教师改过分的：调用方先判断，本函数不做业务判断。
    """
    student = str(student or "").strip()
    if not task_id or not student:
        return False
    submitted_at = str(submitted_at or "").strip() or _now()
    try:
        seq = int(seq or 0)
    except (TypeError, ValueError):
        seq = 0
    before = execute_query(
        "SELECT submission_seq, submitted_at FROM homework_grade_queue "
        "WHERE task_id=? AND student_username=?", (task_id, student))
    if before:
        old_seq = int(before[0][0] or 0)
        old_at = str(before[0][1] or "")
        if old_seq >= seq and old_at >= submitted_at:
            return False          # 同一份提交已经在队列里了，不重复计数/重置
    execute_insert_update(
        """INSERT OR IGNORE INTO homework_grade_queue
           (task_id, student_username, submission_seq, submitted_at, state, attempts,
            next_at, last_error, created_at, updated_at)
           VALUES (?, ?, ?, ?, 'queued', 0, '', '', datetime('now','localtime'),
                   datetime('now','localtime'))""",
        (task_id, student, seq, submitted_at),
    )
    execute_insert_update(
        """UPDATE homework_grade_queue
           SET state='queued', submission_seq=?, submitted_at=?, attempts=0,
               next_at='', last_error='', updated_at=datetime('now','localtime')
           WHERE task_id=? AND student_username=?
             AND (IFNULL(submission_seq, 0) < ? OR IFNULL(submitted_at, '') < ?)""",
        (seq, submitted_at, task_id, student, seq, submitted_at),
    )
    return True


def _mark(task_id: str, student: str, seq: int, state: str, *,
          submitted_at: str = "", error: Optional[str] = None,
          attempts: Optional[int] = None, next_at: Optional[str] = None) -> None:
    """只更新队列行本身；带 seq + submitted_at 双条件。

    对话作业 seq 恒为 0，只靠 seq 挡不住“批改期间又交了一次”——旧一轮把状态写成
    done 会把新提交的 queued 覆盖掉；submitted_at 是这里真正的版本号。
    """
    if state == "done":
        error = ""          # 成功后不再把上一轮的 502 留在界面上
    sets = ["state=?", "updated_at=datetime('now','localtime')"]
    params: list[Any] = [state]
    if error is not None:
        sets.append("last_error=?")
        params.append(str(error)[:500])
    if attempts is not None:
        sets.append("attempts=?")
        params.append(int(attempts))
    if next_at is not None:
        sets.append("next_at=?")
        params.append(next_at)
    where = "WHERE task_id=? AND student_username=? AND IFNULL(submission_seq, 0)=?"
    params.extend([task_id, student, int(seq or 0)])
    if submitted_at:
        where += " AND IFNULL(submitted_at, '')=?"
        params.append(str(submitted_at))
    execute_insert_update(
        f"UPDATE homework_grade_queue SET {', '.join(sets)} {where}",
        tuple(params),
    )


def _claim(task_id: str, student: str, seq: int, submitted_at: str) -> bool:
    """原子认领一条 queued 行；多进程/双实例时只有一个 worker 能拿到它。

    只认领与当前 seq + submitted_at 完全一致的行 —— 学生在这之前又交了新版，
    这一轮就不批旧稿。
    """
    with get_transaction() as conn:
        cur = conn.cursor()
        cur.execute(
            "UPDATE homework_grade_queue SET state='running', "
            "updated_at=datetime('now','localtime') "
            "WHERE task_id=? AND student_username=? "
            "AND IFNULL(submission_seq, 0)=? AND IFNULL(submitted_at, '')=? "
            "AND state='queued'",
            (task_id, student, int(seq or 0), str(submitted_at or "")),
        )
        return int(cur.rowcount or 0) == 1


def pending_summary() -> dict[str, int]:
    """供健康检查/教师端提示：排队中、运行中、失败各多少（只数不写）"""
    out = {"queued": 0, "running": 0, "failed": 0}
    try:
        rows = execute_query(
            "SELECT state, COUNT(*) FROM homework_grade_queue "
            "WHERE state IN ('queued','running','failed') GROUP BY state")
        for st, n in rows or []:
            if st in out:
                out[st] = int(n or 0)
    except Exception as e:
        logger.debug(f"[作业自动批改] 统计队列失败: {e}")
    return out


# ════════════════════════════════════════════════════════════
# 待批扫描
# ════════════════════════════════════════════════════════════

def _sync_pending(task: dict[str, Any]) -> int:
    """把一个任务里「还没批 / 批过又重交」的学生补进队列；返回新增/重置条数。

    这是“漏批自愈”的关键：不只依赖提交那一刻的 enqueue —— 服务重启、提交时
    AI Key 暂时不可用、或历史遗留的未批提交，都能在下一轮被捞起来。
    """
    task_id = task["id"]
    mode = str(task.get("submit_mode") or "conversation")
    rows = execute_query_dict(
        """SELECT ts.student_username, ts.submitted_at,
                  g.ai_graded_at, g.graded_by, g.teacher_score,
                  (SELECT MAX(hf.submission_seq) FROM homework_files hf
                    WHERE hf.task_id = ts.task_id
                      AND hf.student_username = ts.student_username) AS seq
           FROM task_submissions ts
           LEFT JOIN task_grades g
             ON g.task_id = ts.task_id AND g.student_username = ts.student_username
           WHERE ts.task_id = ?
             AND IFNULL(g.graded_by, '') <> 'teacher'
             AND g.teacher_score IS NULL
             AND (
               g.id IS NULL
               OR IFNULL(g.ai_graded_at, '') = ''
               OR g.ai_graded_at < ts.submitted_at
             )""",
        (task_id,),
    ) or []
    added = 0
    for r in rows:
        # 拍板：教师改过分的，自动批改一律跳过（含学生后来重交）
        if str(r.get("graded_by") or "") == "teacher" or r.get("teacher_score") is not None:
            continue
        submitted = str(r.get("submitted_at") or "").strip()
        graded_at = str(r.get("ai_graded_at") or "").strip()
        # 已经批过且不早于这次提交 → 不需要再批
        if graded_at and (not submitted or graded_at >= submitted):
            continue
        seq = int(r.get("seq") or 0)
        if mode in ("file", "mixed") and seq <= 0:
            continue            # 没有任何文件批次（理论上提交接口已拦住）
        if enqueue(task_id, r["student_username"], seq, submitted):
            added += 1
    return added


def _pick_queued() -> list[dict[str, Any]]:
    rows = execute_query_dict(
        """SELECT q.id AS qid, q.task_id, q.student_username, q.submission_seq,
                  q.submitted_at, q.attempts, q.last_error,
                  t.creator_username, t.name AS task_name, t.submit_mode,
                  t.status, t.auto_grade_mode, t.grading_policy
           FROM homework_grade_queue q
           JOIN tasks t ON t.id = q.task_id
           WHERE q.state = 'queued'
             AND (IFNULL(q.next_at, '') = '' OR q.next_at <= datetime('now','localtime'))
             AND IFNULL(t.auto_grade_mode, 'on_submit') <> 'off'
             AND IFNULL(t.grading_policy, 'ai_then_review') <> 'manual_only'
             AND (t.auto_grade_mode <> 'on_deadline'
                  OR (IFNULL(t.deadline_at, '') <> ''
                      AND datetime('now','localtime') > t.deadline_at))
           ORDER BY q.updated_at, q.id
           LIMIT 400"""
    ) or []
    return rows


def _latest_seq(task_id: str, student: str) -> int:
    rows = execute_query(
        "SELECT MAX(submission_seq) FROM homework_files WHERE task_id=? AND student_username=?",
        (task_id, student),
    )
    try:
        return int(rows[0][0] or 0) if rows else 0
    except (TypeError, ValueError):
        return 0


def _teacher_graded(task_id: str, student: str) -> bool:
    rows = execute_query(
        "SELECT graded_by, teacher_score FROM task_grades WHERE task_id=? AND student_username=?",
        (task_id, student),
    )
    if not rows:
        return False
    return str(rows[0][0] or "") == "teacher" or rows[0][1] is not None


def _has_fresh_grade(task_id: str, student: str) -> bool:
    rows = execute_query(
        "SELECT ai_graded_at, ai_score, needs_review FROM task_grades "
        "WHERE task_id=? AND student_username=?",
        (task_id, student),
    )
    if not rows:
        return False
    return bool(rows[0][0]) and (rows[0][1] is not None or int(rows[0][2] or 0) == 1)


# ════════════════════════════════════════════════════════════
# 批改执行
# ════════════════════════════════════════════════════════════

def _router():
    """延迟导入，避开 tasks_router ↔ homework_autograde 的循环依赖。"""
    from backend.api import tasks_router
    return tasks_router


async def _grade_batch(task: dict[str, Any], students: list[str]) -> dict[str, Exception]:
    """批一小批；文件作业先合批，失败再逐人降级。返回 student -> 异常。"""
    tr = _router()
    task_id = task["task_id"]
    teacher = task["creator_username"]
    mode = str(task.get("submit_mode") or "conversation")
    errors: dict[str, Exception] = {}

    if mode in ("file", "mixed"):
        try:
            # notify=False：ai_auto_publish 的“通知 + 发奖”放在整轮结束后统一做一次，
            # 不能每 12 人推一次通知。
            await tr._hw_grade_class(task_id, teacher, students=students, notify=False)
            return errors
        except Exception as e:
            logger.warning(f"[作业自动批改] 批量失败，转逐人 task={task_id}: {e}")
            for stu in students:
                try:
                    await tr._hw_grade_one_student(task_id, teacher, stu)
                except Exception as e2:
                    errors[stu] = e2
            return errors

    for stu in students:
        try:
            await tr._conversation_grade_one(task_id, teacher, stu)
        except Exception as e:
            errors[stu] = e
    return errors


async def run_once() -> dict[str, Any]:
    """跑一轮：补队列 → 取任务 → 合批批改 → 回写状态。"""
    if not _cfg("HOMEWORK_AUTO_GRADE_ENABLED", 1):
        return {"skipped": "disabled"}
    if not _BUSY.acquire(blocking=False):
        return {"skipped": "busy"}

    stats = {"scanned": 0, "enqueued": 0, "graded": 0, "failed": 0, "skipped": 0}
    try:
        # 进程被 kill（dev_server 重启/崩溃）时，running 行不会自己回到 queued。
        # 超过阈值认为是僵尸，重新排队；多实例下正常跑的那条通常几分钟内就会完成。
        try:
            stale_min = max(1, _cfg("HOMEWORK_AUTO_STALE_RUNNING_MIN", 10))
            execute_insert_update(
                "UPDATE homework_grade_queue SET state='queued', updated_at=datetime('now','localtime') "
                "WHERE state='running' AND IFNULL(updated_at, '') < datetime('now','localtime', ?)",
                (f"-{stale_min} minutes",),
            )
        except Exception as e:
            logger.debug(f"[作业自动批改] 僵尸 running 回收失败（忽略）: {e}")

        tasks = execute_query_dict(
            "SELECT id, name, creator_username, submit_mode, status, auto_grade_mode, "
            "grading_policy, deadline_at FROM tasks"
        ) or []
        for t in tasks:
            mode = str(t.get("auto_grade_mode") or "on_submit")
            if mode == "off" or str(t.get("grading_policy") or "") == "manual_only":
                continue
            if mode == "on_deadline":
                dl = str(t.get("deadline_at") or "").strip()
                if not dl or _now() <= dl:
                    continue        # 还没截止，等截止后统一补批
            stats["scanned"] += 1
            stats["enqueued"] += _sync_pending(t)

        rows = _pick_queued()
        if not rows:
            return stats

        # 同任务按批大小切开；一次只跑一个任务的一批，让出写锁与 AI 并发
        by_task: dict[str, list[dict[str, Any]]] = {}
        for r in rows:
            by_task.setdefault(r["task_id"], []).append(r)
        batch_size = max(1, _cfg("HOMEWORK_AUTO_BATCH_SIZE", 12))

        for task_id, group in by_task.items():
            task = group[0]
            ready: list[dict[str, Any]] = []
            for q in group:
                if len(ready) >= batch_size:
                    break
                stu = q["student_username"]
                seq = int(q["submission_seq"] or 0)
                if str(task.get("submit_mode") or "conversation") in ("file", "mixed"):
                    latest = _latest_seq(task_id, stu)
                    if latest != seq:
                        # 批改前学生又重交了：用新批次重置队列，本轮不批旧稿
                        enqueue(task_id, stu, latest, _now())
                        stats["skipped"] += 1
                        continue
                if _teacher_graded(task_id, stu):
                    _mark(task_id, stu, seq, "skipped", submitted_at=q.get("submitted_at", ""),
                          error="教师已改分，自动批改跳过")
                    stats["skipped"] += 1
                    continue
                ready.append(q)

            if not ready:
                continue
            # 原子认领：多实例并存时只有拿到 running 的那个进程会真调模型
            ready = [q for q in ready if _claim(
                task_id, q["student_username"], int(q["submission_seq"] or 0),
                q.get("submitted_at", ""))]
            if not ready:
                continue
            students = [q["student_username"] for q in ready]

            errors = await _grade_batch(task, students)
            for q in ready:
                stu = q["student_username"]
                seq = int(q["submission_seq"] or 0)
                if _has_fresh_grade(task_id, stu):
                    _mark(task_id, stu, seq, "done", submitted_at=q.get("submitted_at", ""))
                    stats["graded"] += 1
                    continue
                attempts = int(q["attempts"] or 0) + 1
                err = errors.get(stu)
                msg = str(err)[:300] if err else "AI 未写回成绩"
                if attempts >= max(1, _cfg("HOMEWORK_AUTO_RETRY_MAX", 3)):
                    try:
                        _router()._save_ai_review_needed(
                            task_id, stu, f"自动批改失败（{attempts} 次）：{msg}")
                    except Exception as e:
                        logger.warning(f"[作业自动批改] 写待人工占位失败 task={task_id} stu={stu}: {e}")
                    _mark(task_id, stu, seq, "failed", submitted_at=q.get("submitted_at", ""),
                          error=msg, attempts=attempts)
                    stats["failed"] += 1
                else:
                    delay = _BACKOFF_SEC[min(attempts - 1, len(_BACKOFF_SEC) - 1)]
                    _mark(task_id, stu, seq, "queued", submitted_at=q.get("submitted_at", ""),
                          error=msg, attempts=attempts, next_at=_after(delay))
                    stats["failed"] += 1

            # ai_auto_publish：一轮批完统一通知/发奖一次
            if str(task.get("grading_policy") or "") == "ai_auto_publish":
                try:
                    from backend.api.tasks_router import _notify_grades
                    task_row = execute_query_dict(
                        "SELECT * FROM tasks WHERE id=?", (task_id,))
                    if task_row:
                        _notify_grades(task_id, task_row[0], task["creator_username"])
                except Exception as e:
                    logger.warning(f"[作业自动批改] 自动通知失败 task={task_id}: {e}")
        return stats
    finally:
        _BUSY.release()


def _loop() -> None:
    time.sleep(15)            # 等服务自身启动完成（迁移/建表之后）
    while True:
        try:
            st = asyncio.run(run_once())
            if st.get("graded") or st.get("failed"):
                logger.info(
                    f"[作业自动批改] 本轮完成：扫描任务 {st.get('scanned', 0)}，"
                    f"入队 {st.get('enqueued', 0)}，批完 {st.get('graded', 0)}，"
                    f"待重试/失败 {st.get('failed', 0)}，跳过 {st.get('skipped', 0)}")
        except Exception as e:
            logger.warning(f"[作业自动批改] 后台轮次失败: {e}")
        time.sleep(max(10, _cfg("HOMEWORK_AUTO_INTERVAL_SEC", 25)))


def start() -> None:
    """main.py lifespan 调用；重复调用只起一个线程。"""
    if _STARTED.is_set():
        return
    _STARTED.set()
    threading.Thread(target=_loop, daemon=True, name="homework-autograde").start()
    logger.info(
        "[作业自动批改] 已启动：间隔 %ss，每批 %s 份，失败重试 %s 次"
        % (_cfg("HOMEWORK_AUTO_INTERVAL_SEC", 25),
           _cfg("HOMEWORK_AUTO_BATCH_SIZE", 12),
           _cfg("HOMEWORK_AUTO_RETRY_MAX", 3)))
