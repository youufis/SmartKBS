# -*- coding: utf-8 -*-
"""学伴学习目标（P2 · 学伴目标闭环）

把长期记忆里飘着的 goal 变成**学生自己设的、有进度、可放弃**的目标：
  - 指标全部复用平台现有数据，不新增埋点：
      exam_rate      近 10 次考试平均得分率（companion_memory._analyze_exam_trend）
      wrong_pending  待巩固错题数（wrong_book status='pending'）
      streak         连续学习天数（companion_memory._get_streak_days）
      manual         学生自己点「达成」
  - 只能学生本人操作（接口层校验 role==2）；每人最多 3 个进行中目标；
  - 不做排名、不做惩罚、不自动给学生建目标（由学生自己在设置页/学伴侧栏新建）。
"""
from __future__ import annotations

from datetime import datetime
from typing import Any, Optional

from backend.database import execute_query, execute_insert_update
from backend.logger import logger

GOAL_METRICS = ("exam_rate", "wrong_pending", "streak", "manual")
MAX_ACTIVE_GOALS = 3
TITLE_MAX = 30
METRIC_LABELS = {
    "exam_rate": "近 10 次考试平均得分率",
    "wrong_pending": "待巩固错题",
    "streak": "连续学习天数",
    "manual": "自定义（自己点达成）",
}
_UNITS = {"exam_rate": "%", "wrong_pending": "道", "streak": "天", "manual": ""}


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _metric_values(username: str) -> dict[str, float]:
    """一次性取三个可计算指标的当前值（失败按 0，不影响接口）"""
    out: dict[str, float] = {"exam_rate": 0.0, "wrong_pending": 0.0, "streak": 0.0}
    try:
        from backend.companion_memory import _analyze_exam_trend
        out["exam_rate"] = float(_analyze_exam_trend(username).get("avg") or 0)
    except Exception as e:
        logger.debug(f"目标进度-考试趋势失败 ({username}): {e}")
    try:
        rows = execute_query(
            "SELECT COUNT(*) FROM wrong_book WHERE student_username=? AND status='pending'",
            (username,),
        )
        out["wrong_pending"] = float(rows[0][0] or 0) if rows else 0.0
    except Exception as e:
        logger.debug(f"目标进度-错题数失败 ({username}): {e}")
    try:
        from backend.companion_memory import _get_streak_days
        out["streak"] = float(_get_streak_days(username) or 0)
    except Exception as e:
        logger.debug(f"目标进度-连续天数失败 ({username}): {e}")
    return out


def _progress(goal: dict[str, Any], values: dict[str, float]) -> dict[str, Any]:
    metric = goal["metric"]
    target = float(goal["target_value"] or 0)
    status = goal["status"]
    unit = _UNITS.get(metric, "")
    if metric == "manual":
        current = 1.0 if status == "done" else 0.0
        pct = 100 if status == "done" else 0
        return {"current": current, "target": 1.0, "pct": pct, "achieved": status == "done", "unit": ""}
    current = float(values.get(metric, 0.0))
    if status == "done":
        return {"current": current, "target": target, "pct": 100, "achieved": True, "unit": unit}
    if metric == "wrong_pending":
        # 越少越好：当前 <= 目标 视为达成
        achieved = current <= target
        pct = 100 if achieved else (int(round(target / current * 100)) if current > 0 else 100)
    else:
        # 越多越好
        achieved = current >= target
        pct = 100 if achieved else (int(round(current / target * 100)) if target > 0 else 0)
    pct = max(0, min(100, pct))
    return {"current": round(current, 1), "target": target, "pct": pct, "achieved": achieved, "unit": unit}


def _row_to_goal(row: tuple) -> dict[str, Any]:
    return {
        "id": int(row[0]),
        "title": str(row[1] or ""),
        "metric": str(row[2] or "manual"),
        "target_value": float(row[3] or 0),
        "due_date": str(row[4] or ""),
        "status": str(row[5] or "active"),
        "created_at": str(row[6] or ""),
        "completed_at": str(row[8] or ""),
    }


def list_goals(username: str) -> list[dict[str, Any]]:
    """该生的全部目标（active 在前、done 其次、dropped 最后），带 progress"""
    try:
        rows = execute_query(
            "SELECT id, title, metric, target_value, due_date, status, created_at, updated_at, completed_at "
            "FROM ai_companion_goals WHERE student_username=? "
            "ORDER BY CASE status WHEN 'active' THEN 0 WHEN 'done' THEN 1 ELSE 2 END, id DESC",
            (username,),
        )
    except Exception as e:
        logger.debug(f"读取学伴目标失败 ({username}): {e}")
        return []
    goals = [_row_to_goal(r) for r in rows or []]
    if not goals:
        return goals
    values = _metric_values(username)
    for g in goals:
        g["progress"] = _progress(g, values)
        g["metric_label"] = METRIC_LABELS.get(g["metric"], g["metric"])
    return goals


def _active_count(username: str) -> int:
    rows = execute_query(
        "SELECT COUNT(*) FROM ai_companion_goals WHERE student_username=? AND status='active'",
        (username,),
    )
    return int(rows[0][0] or 0) if rows else 0


def create_goal(username: str, title: str, metric: str, target_value: float,
                due_date: str = "") -> dict[str, Any]:
    title = str(title or "").strip()
    if not title:
        raise ValueError("目标标题不能为空")
    if len(title) > TITLE_MAX:
        raise ValueError(f"目标标题最多 {TITLE_MAX} 个字")
    if metric not in GOAL_METRICS:
        raise ValueError(f"不支持的指标类型，可选: {', '.join(GOAL_METRICS)}")
    if metric != "manual":
        try:
            target_value = float(target_value)
        except (TypeError, ValueError):
            raise ValueError("目标值必须是数字")
        if target_value <= 0:
            raise ValueError("目标值需大于 0")
        if metric == "exam_rate" and target_value > 100:
            raise ValueError("得分率目标不能超过 100")
        if metric == "streak" and target_value > 365:
            raise ValueError("连续学习天数目标不能超过 365")
    else:
        target_value = 1.0
    due_date = str(due_date or "").strip()
    if due_date:
        try:
            datetime.strptime(due_date, "%Y-%m-%d")
        except ValueError:
            raise ValueError("到期日期格式应为 YYYY-MM-DD")
    if _active_count(username) >= MAX_ACTIVE_GOALS:
        raise ValueError(f"最多同时进行 {MAX_ACTIVE_GOALS} 个目标，先完成或放弃一个吧")
    now = _now()
    gid = execute_insert_update(
        "INSERT INTO ai_companion_goals (student_username, title, metric, target_value, due_date, status, "
        "created_at, updated_at, completed_at) VALUES (?, ?, ?, ?, ?, 'active', ?, ?, '')",
        (username, title, metric, float(target_value), due_date, now, now),
    )
    for g in list_goals(username):
        if g["id"] == int(gid or 0):
            return g
    return {"id": int(gid or 0), "title": title, "metric": metric, "target_value": float(target_value),
            "due_date": due_date, "status": "active"}


def update_goal(username: str, goal_id: int, *, action: str = "", title: Optional[str] = None,
                target_value: Optional[float] = None, due_date: Optional[str] = None) -> dict[str, Any]:
    rows = execute_query(
        "SELECT id, status FROM ai_companion_goals WHERE id=? AND student_username=?",
        (int(goal_id), username),
    )
    if not rows:
        raise ValueError("目标不存在")
    cur_status = str(rows[0][1] or "active")
    now = _now()
    if action:
        if action == "done":
            execute_insert_update(
                "UPDATE ai_companion_goals SET status='done', completed_at=?, updated_at=? WHERE id=? AND student_username=?",
                (now, now, int(goal_id), username))
        elif action == "drop":
            execute_insert_update(
                "UPDATE ai_companion_goals SET status='dropped', updated_at=? WHERE id=? AND student_username=?",
                (now, int(goal_id), username))
        elif action == "reopen":
            if cur_status == "active":
                pass
            elif _active_count(username) >= MAX_ACTIVE_GOALS:
                raise ValueError(f"最多同时进行 {MAX_ACTIVE_GOALS} 个目标，先完成或放弃一个吧")
            else:
                execute_insert_update(
                    "UPDATE ai_companion_goals SET status='active', completed_at='', updated_at=? WHERE id=? AND student_username=?",
                    (now, int(goal_id), username))
        else:
            raise ValueError("action 仅支持 done / drop / reopen")
    if title is not None:
        title = str(title).strip()
        if not title or len(title) > TITLE_MAX:
            raise ValueError(f"目标标题限 1-{TITLE_MAX} 个字")
        execute_insert_update("UPDATE ai_companion_goals SET title=?, updated_at=? WHERE id=? AND student_username=?",
                              (title, now, int(goal_id), username))
    if target_value is not None:
        try:
            tv = float(target_value)
        except (TypeError, ValueError):
            raise ValueError("目标值必须是数字")
        if tv <= 0:
            raise ValueError("目标值需大于 0")
        execute_insert_update("UPDATE ai_companion_goals SET target_value=?, updated_at=? WHERE id=? AND student_username=?",
                              (tv, now, int(goal_id), username))
    if due_date is not None:
        dd = str(due_date or "").strip()
        if dd:
            try:
                datetime.strptime(dd, "%Y-%m-%d")
            except ValueError:
                raise ValueError("到期日期格式应为 YYYY-MM-DD")
        execute_insert_update("UPDATE ai_companion_goals SET due_date=?, updated_at=? WHERE id=? AND student_username=?",
                              (dd, now, int(goal_id), username))
    for g in list_goals(username):
        if g["id"] == int(goal_id):
            return g
    return {"id": int(goal_id)}


def delete_goal(username: str, goal_id: int) -> bool:
    execute_insert_update("DELETE FROM ai_companion_goals WHERE id=? AND student_username=?",
                          (int(goal_id), username))
    return True


def goals_prompt_block(username: str, max_items: int = 3) -> str:
    """把进行中/刚达成的目标压成 system prompt 片段（无则空串）"""
    try:
        goals = [g for g in list_goals(username) if g["status"] == "active"]
    except Exception:
        return ""
    if not goals:
        return ""
    lines = []
    for g in goals[:max_items]:
        pr = g.get("progress") or {}
        cur, target, unit = pr.get("current", 0), pr.get("target", 0), pr.get("unit", "")
        if g["metric"] == "manual":
            lines.append(f"- 「{g['title']}」（学生自定，自己打卡）")
            continue
        if pr.get("achieved"):
            lines.append(f"- 「{g['title']}」：已达成（当前 {cur}{unit} / 目标 {target}{unit}）")
        elif g["metric"] == "wrong_pending":
            lines.append(f"- 「{g['title']}」：当前待巩固 {cur}{unit}，目标 ≤ {target}{unit}")
        else:
            lines.append(f"- 「{g['title']}」：当前 {cur}{unit} / 目标 {target}{unit}（{pr.get('pct', 0)}%）")
        if g.get("due_date"):
            lines[-1] += f"，{g['due_date']} 到期"
    head = ("## 学生当前目标（学生自己设的，最多 3 条；自然提及即可，不要每轮复述，"
            "不要施压；没达成或想放弃时尊重学生，不批评）\n")
    return head + "\n".join(lines)
