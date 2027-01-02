"""
AI 学伴主动推送引擎
在关键时机向学生推送学伴消息（登录时/考试后/称号升级等）
"""
import sqlite3
import threading
from datetime import datetime, date, timedelta
from typing import Any, Optional

from backend.database import execute_query, execute_insert_update, get_connection
from backend.logger import logger
from backend.ai_budget import budget


# ── 推送类型 ──

PUSH_TYPES = {
    "morning": "☀️ 早安提醒",
    "achievement": "🏆 成就通知",
    "encourage": "💪 鼓励消息",
    "reminder": "📌 学习提醒",
    "milestone": "⭐ 里程碑",
}


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _today() -> str:
    return date.today().isoformat()


# ═══════════════════════════════════════════════
# 推送记录管理
# ═══════════════════════════════════════════════

_UNREAD_EXPIRE_DAYS = 14   # 非早安类未读的自动归档天数


def _expire_stale_pushes(student_username: str) -> None:
    """未读过期归档：早安 > 2 天；其余类型 > 14 天。

    旧实现只把「超过 2 天的 morning」转已读 —— reminder / achievement 永远不回收，
    实测有学生从 2026-07-05 起积压 28 条未读。
    """
    try:
        now = datetime.now()
        morning_cutoff = (now - timedelta(days=2)).strftime("%Y-%m-%d %H:%M:%S")
        stale_cutoff = (now - timedelta(days=_UNREAD_EXPIRE_DAYS)).strftime("%Y-%m-%d %H:%M:%S")
        execute_insert_update(
            "UPDATE ai_companion_push_log SET read_status=1 "
            "WHERE student_username=? AND read_status=0 AND ("
            "  (push_type='morning' AND created_at < ?) OR created_at < ?)",
            (student_username, morning_cutoff, stale_cutoff),
        )
    except Exception as e:
        logger.debug(f"学伴推送过期归档失败 ({student_username}): {e}")


def get_unread_pushes(student_username: str) -> list[dict[str, Any]]:
    """获取学生未读的推送消息（顺带做过期归档：早安 > 2 天、其他 > 14 天）"""
    _expire_stale_pushes(student_username)
    rows = execute_query(
        "SELECT id, push_type, title, content, created_at FROM ai_companion_push_log "
        "WHERE student_username=? AND read_status=0 ORDER BY created_at DESC LIMIT 20",
        (student_username,),
    )
    return [
        {
            "id": row[0],
            "push_type": str(row[1]),
            "push_type_label": PUSH_TYPES.get(str(row[1]), str(row[1])),
            "title": str(row[2]),
            "content": str(row[3]),
            "created_at": str(row[4] or ""),
        }
        for row in rows
    ]


def mark_push_read(push_id: int, student_username: str) -> bool:
    """标记推送为已读"""
    execute_insert_update(
        "UPDATE ai_companion_push_log SET read_status=1 WHERE id=? AND student_username=?",
        (push_id, student_username),
    )
    return True


def mark_all_pushes_read(student_username: str):
    """标记该学生所有推送为已读"""
    execute_insert_update(
        "UPDATE ai_companion_push_log SET read_status=1 WHERE student_username=? AND read_status=0",
        (student_username,),
    )


def get_unread_push_count(student_username: str) -> int:
    """获取未读推送数量（与 get_unread_pushes 同口径：先做过期归档）"""
    _expire_stale_pushes(student_username)
    rows = execute_query(
        "SELECT COUNT(*) FROM ai_companion_push_log WHERE student_username=? AND read_status=0",
        (student_username,),
    )
    return rows[0][0] if rows else 0


def get_push_list(student_username: str, page: int = 1, page_size: int = 20, unread_only: bool = False) -> tuple[list[dict[str, Any]], int]:
    """获取推送消息列表（支持分页和已读/未读筛选）"""
    conditions = ["student_username=?"]
    params = [student_username]
    if unread_only:
        conditions.append("read_status=0")
    where = " AND ".join(conditions)

    # 总数
    count_row = execute_query(
        f"SELECT COUNT(*) FROM ai_companion_push_log WHERE {where}",
        tuple(params),
    )
    total = count_row[0][0] if count_row else 0

    # 分页查询
    offset = (page - 1) * page_size
    rows = execute_query(
        f"SELECT id, push_type, title, content, created_at, read_status FROM ai_companion_push_log "
        f"WHERE {where} ORDER BY created_at DESC LIMIT ? OFFSET ?",
        tuple(params + [page_size, offset]),
    )
    items = [
        {
            "id": row[0],
            "push_type": str(row[1]),
            "push_type_label": PUSH_TYPES.get(str(row[1]), str(row[1])),
            "title": str(row[2]),
            "content": str(row[3]),
            "created_at": str(row[4] or ""),
            "is_read": bool(row[5]),
        }
        for row in rows
    ]
    return items, total


def delete_push(push_id: int, student_username: str) -> bool:
    """删除一条推送消息"""
    execute_insert_update(
        "DELETE FROM ai_companion_push_log WHERE id=? AND student_username=?",
        (push_id, student_username),
    )
    return True

def batch_delete_push(push_ids: list[int], student_username: str) -> bool:
    """批量删除推送消息"""
    if not push_ids:
        return False
    placeholders = ",".join("?" for _ in push_ids)
    execute_insert_update(
        f"DELETE FROM ai_companion_push_log WHERE id IN ({placeholders}) AND student_username=?",
        tuple(push_ids) + (student_username,),
    )
    return True


# ═══════════════════════════════════════════════
# 推送触发
# ═══════════════════════════════════════════════

def _push_today(student_username: str, push_type: str) -> int:
    """今天已推过几条该类型（触发器去重用）"""
    try:
        rows = execute_query(
            "SELECT COUNT(*) FROM ai_companion_push_log "
            "WHERE student_username=? AND push_type=? AND DATE(created_at)=?",
            (student_username, push_type, _today()),
        )
        return int(rows[0][0] or 0) if rows else 0
    except Exception:
        return 0


def _create_push(student_username: str, push_type: str, title: str, content: str) -> bool:
    """创建一条推送记录；返回是否真的写入。

    「同一天同类型唯一」的并发兜底：morning 有表达式唯一索引
    uq_acpl_morning_day(student_username, substr(created_at,1,10)) WHERE push_type='morning'，
    两个线程同时过了内存预检时，只有一条能落库，另一条命中 IntegrityError 静默返回 False。
    """
    now = _now()
    try:
        execute_insert_update(
            "INSERT INTO ai_companion_push_log (student_username, push_type, title, content, read_status, created_at) "
            "VALUES (?, ?, ?, ?, 0, ?)",
            (student_username, push_type, title, content, now),
        )
    except sqlite3.IntegrityError:
        logger.debug(f"学伴推送去重命中 [{push_type}] → {student_username}")
        return False
    logger.debug(f"学伴推送 [{push_type}] → {student_username}: {title}")
    return True


# 登录线程（auth_router）与学生首页 check-morning 会同时触发早安 —— 进程内串行化，
# 跨进程靠 uq_acpl_morning_day 唯一索引兜底（旧实现同秒发出两条不同文案，151 个学生-日）。
_MORNING_LOCK = threading.Lock()


def push_morning_greeting(student_username: str, student_name: str):
    """推送早安问候（每日仅推送一次；并发安全）"""
    with _MORNING_LOCK:
        _push_morning_greeting(student_username, student_name)


def _greeting_word(now: datetime) -> tuple[str, str]:
    """按时段选问候语 + 标题 emoji（旧实现 22:42、03:41 登录也发「早安」，实测仅 30% 落在 06–10 点）"""
    h = now.hour
    if 5 <= h < 10:
        return "早安", "☀️"
    if 10 <= h < 13:
        return "中午好", "🌤️"
    if 13 <= h < 18:
        return "下午好", "🌇"
    if 18 <= h < 23:
        return "晚上好", "🌙"
    return "夜深了", "🌙"


def _push_pref_ok(student_username: str, push_type: str) -> bool:
    """分类型推送开关（读不到配置一律按开启）"""
    try:
        from backend.companion_profile import is_push_enabled
        return is_push_enabled(student_username, push_type)
    except Exception:
        return True


def _push_morning_greeting(student_username: str, student_name: str):
    today = _today()
    now = datetime.now()

    # 分类型开关：学生关了「问候」就不发
    if not _push_pref_ok(student_username, "morning"):
        return

    # 唤醒时间之前不打扰（wakeup_time 字段此前有列有 API 却从没被读过）
    try:
        wake = str(get_companion_config_safe(student_username).get("wakeup_time") or "08:00")
        if now.strftime("%H:%M") < wake:
            return
    except Exception:
        pass

    # 检查今天是否已推送过早安
    rows = execute_query(
        "SELECT COUNT(*) FROM ai_companion_push_log "
        "WHERE student_username=? AND push_type='morning' AND DATE(created_at)=?",
        (student_username, today),
    )
    if rows and rows[0][0] > 0:
        return  # 今天已推送过

    # 获取今日待办
    pending_exam_count = _get_pending_exam_count(student_username)
    pending_task_count = _get_pending_task_count(student_username)
    streak_days = _get_streak_days(student_username)
    companion_name = _get_companion_name(student_username)
    greeting, emoji = _greeting_word(now)

    # 组装推送文案（标题已带 emoji，正文不再重复；待办与问候之间用句号衔接，避免「！，」）
    todos = []
    if pending_exam_count > 0:
        todos.append(f"还有 {pending_exam_count} 场考试待参加")
    if pending_task_count > 0:
        todos.append(f"还有 {pending_task_count} 个学习任务待完成")
    content = f"{greeting}，{student_name}！"
    if todos:
        content += "，".join(todos) + "。"
    if streak_days >= 3:
        content += f"已连续学习 {streak_days} 天，太棒了继续保持！🔥"
    else:
        content += "新的一天，一起加油吧！💪"

    # 优先 LLM 生成个性化文案；失败回退上面的模板
    content = _llm_morning_content(
        student_username, student_name, pending_exam_count, pending_task_count, streak_days,
        greeting=greeting,
    ) or content

    title = f"{emoji} {companion_name}的{greeting}问候"
    _create_push(student_username, "morning", title, content)

    # 里程碑：连续学习的整数关口当天顺带祝贺（每天最多一次）
    if streak_days in (7, 21, 30, 50, 100) and _push_today(student_username, "milestone") == 0:
        push_milestone(student_username, f"已连续学习 {streak_days} 天")

    # 薄弱点提醒：存在连错≥3次的知识点且今天还没提醒过（内部已按 cnt>=3 过滤）
    if _push_today(student_username, "reminder") == 0:
        push_weakness_reminder(student_username)


def _llm_morning_content(student_username: str, student_name: str,
                         pending_exam_count: int, pending_task_count: int, streak_days: int,
                         greeting: str = "早安") -> str:
    """用 LLM 生成问候推送文案；无 Key、异常或长度失控时返回空串（由调用方回退模板）。

    登录线程里调用，允许几秒延迟；但绝不抛错、绝不把原文发出去。
    """
    try:
        from backend.api.chat_router import get_api_keys
        from backend.api.ai_service import call_ai_sync
        from backend.prompts.companion import MORNING_PUSH_PROMPT
        api_key, _ = get_api_keys(student_username)
        if not api_key:
            return ""
        prompt = MORNING_PUSH_PROMPT.format(
            student_name=student_name,
            greeting=greeting,
            pending_exam_count=pending_exam_count,
            pending_task_count=pending_task_count,
            streak_days=streak_days,
        )
        text = (call_ai_sync(prompt, api_key, max_tokens=budget("companion_push"),
                         use_kb=False) or "").strip()
        text = text.strip('"“”\'')
        if 8 <= len(text) <= 120:
            return text
    except Exception as e:
        logger.debug(f"早安文案生成失败({student_username}): {e}")
    return ""


def push_exam_result(student_username: str, exam_title: str, score: float, total_score: float, passed: bool):
    """考试完成后推送成绩分析"""
    if not _push_pref_ok(student_username, "achievement"):
        return
    companion_name = _get_companion_name(student_username)
    student_name = _get_student_name(student_username)

    percentage = round(score / total_score * 100, 1) if total_score > 0 else 0

    if passed:
        if percentage >= 90:
            emoji = "🎉"
            praise = "太厉害了"
        elif percentage >= 80:
            emoji = "👏"
            praise = "表现不错"
        else:
            emoji = "👍"
            praise = "顺利通过"
        title = f"{emoji} 考试捷报"
        content = f"{student_name}，你在「{exam_title}」中得了 {score}/{total_score} 分（{percentage}%），{praise}！"
    else:
        title = "💪 再接再厉"
        content = f"{student_name}，这次「{exam_title}」得了 {score}/{total_score} 分，别灰心！让{companion_name}帮你分析错题，下次一定能过！"

    # 获取最新错题知识点，添加到推送中
    weakness = _get_recent_weakness(student_username)
    if weakness and not passed:
        content += f" 薄弱知识点「{weakness}」需要重点复习哦"

    _create_push(student_username, "achievement", title, content)


def push_title_upgrade(student_username: str, old_title: str, new_title: str):
    """称号升级时推送成就通知"""
    if not _push_pref_ok(student_username, "achievement"):
        return
    companion_name = _get_companion_name(student_username)
    student_name = _get_student_name(student_username)
    title = "🎉 称号升级"
    content = f"{student_name}，恭喜你从「{old_title}」升级为「{new_title}」！{companion_name}为你感到骄傲！🌟"
    _create_push(student_username, "achievement", title, content)


_REMINDER_COOLDOWN_DAYS = 7   # 同一个薄弱点 7 天内只提醒一次（旧实现几乎每天同句，s11009 一人 33 条）


def push_weakness_reminder(student_username: str):
    """薄弱知识点提醒推送（同一知识点 7 天冷却；受「薄弱点提醒」开关约束）"""
    if not _push_pref_ok(student_username, "reminder"):
        return
    weakness = _analyze_weakness_summary(student_username)
    if not weakness:
        return

    kp = weakness["kp"]
    try:
        cutoff = (datetime.now() - timedelta(days=_REMINDER_COOLDOWN_DAYS)).strftime("%Y-%m-%d %H:%M:%S")
        rows = execute_query(
            "SELECT COUNT(*) FROM ai_companion_push_log "
            "WHERE student_username=? AND push_type='reminder' AND content LIKE ? AND created_at >= ?",
            (student_username, f"%「{kp}」%", cutoff),
        )
        if rows and rows[0][0] > 0:
            return   # 冷却期内已提醒过这个知识点
    except Exception as e:
        logger.debug(f"薄弱点提醒冷却检查失败 ({student_username}): {e}")

    companion_name = _get_companion_name(student_username)
    student_name = _get_student_name(student_username)

    title = "📌 薄弱点提醒"
    n_q = weakness.get("question_count", 0)
    content = (f"{student_name}，你在「{kp}」还有 {n_q} 道待巩固错题。"
               f"要不要做个专项练习巩固一下？{companion_name}随时帮你！")
    _create_push(student_username, "reminder", title, content)


def push_milestone(student_username: str, milestone_text: str):
    """里程碑事件推送"""
    if not _push_pref_ok(student_username, "milestone"):
        return
    companion_name = _get_companion_name(student_username)
    student_name = _get_student_name(student_username)
    title = "⭐ 里程碑达成"
    content = f"{student_name}，{milestone_text}！{companion_name}见证了你的成长，继续加油！🚀"
    _create_push(student_username, "milestone", title, content)


# ═══════════════════════════════════════════════
# 内部辅助
# ═══════════════════════════════════════════════

def _get_student_name(username: str) -> str:
    rows = execute_query("SELECT name FROM users WHERE username=?", (username,))
    return rows[0][0] or username if rows else username


def _get_companion_name(username: str) -> str:
    try:
        from backend.companion_profile import get_companion_name
        return get_companion_name(username)
    except Exception:
        return "小智"


def get_companion_config_safe(username: str) -> dict:
    """读学伴配置（失败返回空 dict，供 wakeup_time 等字段用）"""
    try:
        from backend.companion_profile import get_config
        return get_config(username) or {}
    except Exception:
        return {}


def _student_scope_fields(username: str) -> tuple[str, str]:
    """(grade, class) —— 给 check_activity_visibility 用"""
    try:
        rows = execute_query("SELECT grade, class FROM users WHERE username=?", (username,))
        if not rows:
            return "", ""
        return str(rows[0][0] or "").strip(), str(rows[0][1] or "").strip()
    except Exception:
        return "", ""


def _get_pending_exam_count(username: str) -> int:
    """待参加考试数：只数**该生可见**且未过截止时间的已发布考试（与考试中心同口径）。

    旧实现 `SELECT COUNT(*) FROM exams WHERE status='published' AND NOT EXISTS(...)`
    不看 target_scope / 年级 / 班级 / 截止时间，会把别班别年级的考试算进"今日待办"。
    """
    try:
        from backend.question_db import execute_query as q_exec
        from backend.permission_service import check_activity_visibility

        exams = q_exec(
            "SELECT id, creator_username, target_scope, target_grade, target_class, target_users, end_time "
            "FROM exams WHERE status='published'"
        )
        if not exams:
            return 0
        attempted = {
            int(r["exam_id"]) for r in q_exec(
                "SELECT DISTINCT exam_id FROM exam_attempts WHERE student_username=?", (username,))
        }
        student_grade, student_class = _student_scope_fields(username)
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        n = 0
        for ex in exams:
            if int(ex["id"]) in attempted:
                continue
            end_time = str(ex.get("end_time") or "").strip()
            if end_time and end_time < now:
                continue
            if not check_activity_visibility(
                student_username=username,
                student_grade=student_grade,
                student_class=student_class,
                creator_username=str(ex.get("creator_username") or ""),
                target_scope=str(ex.get("target_scope") or "teacher_classes"),
                target_grade=str(ex.get("target_grade") or ""),
                target_class=str(ex.get("target_class") or ""),
                target_users=str(ex.get("target_users") or ""),
            ):
                continue
            n += 1
        return n
    except Exception as e:
        logger.debug(f"待参加考试计数失败 ({username}): {e}")
        return 0


def _get_pending_task_count(username: str) -> int:
    """待完成任务数：只数**该生可见**的已发布任务（与任务清单同口径）。

    旧实现只看 tasks.status='active' 且未提交 —— 把 publish_status='draft' 的草稿、
    不在本人范围的任务也算进来（s11001 报 4，实际可见 2）。
    """
    try:
        from backend.permission_service import check_activity_visibility

        rows = execute_query(
            "SELECT id, creator_username, target_scope, target_grade, target_class, target_users, deadline_at "
            "FROM tasks WHERE status='active' AND IFNULL(publish_status, 'published')='published'"
        )
        if not rows:
            return 0
        submitted = {
            str(r[0]) for r in execute_query(
                "SELECT task_id FROM task_submissions WHERE student_username=?", (username,))
        }
        student_grade, student_class = _student_scope_fields(username)
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        n = 0
        for t in rows:
            if str(t[0]) in submitted:
                continue
            deadline = str(t[6] or "").strip()
            if deadline and deadline < now:
                continue
            if not check_activity_visibility(
                student_username=username,
                student_grade=student_grade,
                student_class=student_class,
                creator_username=str(t[1] or ""),
                target_scope=str(t[2] or "teacher_classes"),
                target_grade=str(t[3] or ""),
                target_class=str(t[4] or ""),
                target_users=str(t[5] or ""),
            ):
                continue
            n += 1
        return n
    except Exception as e:
        logger.debug(f"待完成任务计数失败 ({username}): {e}")
        return 0


def _get_streak_days(username: str) -> int:
    try:
        from backend.companion_memory import _get_streak_days
        return _get_streak_days(username)
    except Exception:
        return 0


def _get_recent_weakness(username: str) -> Optional[str]:
    try:
        rows = execute_query(
            """SELECT knowledge_points, COUNT(*) as cnt
               FROM wrong_book
               WHERE student_username=? AND status='pending'
               GROUP BY knowledge_points
               ORDER BY cnt DESC
               LIMIT 1""",
            (username,),
        )
        return str(rows[0][0]) if rows else None
    except Exception:
        return None


def _analyze_weakness_summary(username: str) -> Optional[dict[str, Any]]:
    """获取最严重的薄弱点摘要"""
    try:
        rows = execute_query(
            """SELECT knowledge_points,
                      COUNT(*) AS q_cnt,
                      COALESCE(SUM(wrong_count), 0) AS w_cnt
               FROM wrong_book
               WHERE student_username=? AND status='pending'
               GROUP BY knowledge_points
               HAVING q_cnt >= 3
               ORDER BY q_cnt DESC, w_cnt DESC
               LIMIT 1""",
            (username,),
        )
        if rows:
            return {"kp": str(rows[0][0]), "question_count": int(rows[0][1] or 0),
                    "wrong_count": int(rows[0][2] or 0)}
    except Exception as e:
        logger.warning(f"学伴推送-薄弱知识点查询失败 (user={username}): {e}")
    return None
