# -*- coding: utf-8 -*-
"""课堂实况（学生端只读）· 直播频道基础设施

这里只管「直播频道」这一层薄状态：谁在播、播到哪一步、何时过期、给学生的快照是什么。
课堂抽问/课堂闯关的原表仍是业务真源；频道表不存成绩，也不参与积分结算。

设计约束：
- 学生端只能读 `status IN ('live','final') AND expires_at > now` 的频道；
- 教师关页/断网后靠心跳过期自动下线，绝不把历史 `active/playing` 当成直播；
- 所有发给学生的字段都在各活动的 `build_*_student_state` 里显式白名单化。
"""
from __future__ import annotations

import hashlib
import json
import time
from typing import Any

from backend.database import (
    execute_insert_update,
    execute_query_dict,
    execute_query_one,
)

ACTIVITY_DRILL = "drill"
ACTIVITY_LADDER = "ladder"
ACTIVITY_ROLLCALL = "rollcall"
ACTIVITY_REVIEW = "review"
VALID_ACTIVITIES = (ACTIVITY_DRILL, ACTIVITY_LADDER, ACTIVITY_ROLLCALL, ACTIVITY_REVIEW)

#: 直播心跳有效期。前端 20 秒一次心跳；浏览器隐藏标签页被限频时仍能兜住。
LIVE_TTL_SEC = 150.0
#: 活动结束后最终结果在学端保留的时长（秒）。
FINAL_HOLD_SEC = 45.0

STATUS_LIVE = "live"
STATUS_FINAL = "final"
STATUS_ENDED = "ended"


def now_ts() -> float:
    return time.time()


def rollcall_channel_id(teacher_username: str, grade: str, class_name: str) -> int:
    """智能点名没有会话表：用教师+班级算一个稳定负数 id 充当频道键（不与正数业务 id 冲突）。"""
    raw = f"{teacher_username}|{grade}|{class_name}".encode("utf-8")
    return -(int(hashlib.sha1(raw).hexdigest()[:12], 16) + 1)


def decode_json(value: Any, default: Any) -> Any:
    if value is None or value == "":
        return default
    if not isinstance(value, str):
        return value
    try:
        parsed = json.loads(value)
    except (json.JSONDecodeError, TypeError, ValueError):
        return default
    return parsed if isinstance(parsed, type(default)) else default


def encode_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False)


def clamp_int(value: Any, lo: int, hi: int, default: int = 0) -> int:
    try:
        n = int(value)
    except (TypeError, ValueError):
        n = default
    return max(lo, min(hi, n))


def display_name(username: str) -> str:
    """教师展示名：只取 users.name（取不到为空，前端按当前语言显示通用称谓；不下发 username）。"""
    username = str(username or "").strip()
    if not username:
        return ""
    row = execute_query_one("SELECT name FROM users WHERE username=?", (username,))
    return str((row or {}).get("name") or "")


def sanitize_question(q: Any) -> dict[str, Any] | None:
    """题面白名单：绝不携带 answer / correct_answer / explanation。"""
    if not isinstance(q, dict):
        return None
    qid = q.get("id")
    if qid is None:
        qid = q.get("question_id")
    opts = q.get("options")
    if isinstance(opts, str):
        opts = decode_json(opts, [])
    if not isinstance(opts, list):
        opts = []
    out: dict[str, Any] = {
        "id": qid,
        "type": str(q.get("type") or q.get("question_type") or "single"),
        "question": str(q.get("question") or q.get("question_text") or ""),
        "options": opts,
        "source": str(q.get("source") or "bank"),
        "svg_content": str(q.get("svg_content") or ""),
        "has_svg": int(q.get("has_svg") or 0),
        "media_files": q.get("media_files") or "",
        "media_placeholders": q.get("media_placeholders") or "",
    }
    if "level" in q:
        out["level"] = q.get("level")
    if "score" in q:
        out["score"] = q.get("score")
    if "difficulty" in q:
        out["difficulty"] = q.get("difficulty")
    if isinstance(q.get("lifelines"), list):
        out["lifelines"] = list(q.get("lifelines") or [])
    return out


# ── 频道读写 ──────────────────────────────────────────────────────────────

def get_channel(activity: str, session_id: int) -> dict[str, Any] | None:
    return execute_query_one(
        "SELECT * FROM class_live_channels WHERE activity=? AND session_id=?",
        (activity, int(session_id)),
    )


def is_channel_live(activity: str, session_id: int) -> bool:
    row = get_channel(activity, session_id)
    return bool(row and row.get("status") == STATUS_LIVE)


def publish_channel(
    activity: str,
    session_id: int,
    *,
    teacher_username: str,
    grade: str,
    class_name: str,
    subject: str = "",
    topic: str = "",
    state: dict[str, Any] | None = None,
    status: str = STATUS_LIVE,
    ttl_sec: float | None = None,
) -> dict[str, Any] | None:
    """开启直播 / 覆盖状态（seq 自增）。"""
    sid = int(session_id)
    existing = get_channel(activity, sid)
    now = now_ts()
    ttl = LIVE_TTL_SEC if ttl_sec is None else float(ttl_sec)
    raw = dict(state or {})
    raw["kind"] = activity
    raw["session_id"] = sid
    if existing:
        seq = int(existing.get("seq") or 0) + 1
        execute_insert_update(
            "UPDATE class_live_channels SET teacher_username=?, grade=?, class_name=?, subject=?, "
            "topic=?, status=?, seq=?, state_json=?, started_at=?, updated_at=?, expires_at=?, "
            "ended_at=NULL WHERE id=?",
            (
                teacher_username, grade, class_name, subject, topic, status, seq,
                encode_json(raw), now, now, now + ttl, int(existing["id"]),
            ),
        )
    else:
        execute_insert_update(
            "INSERT INTO class_live_channels "
            "(activity, session_id, teacher_username, grade, class_name, subject, topic, status, "
            " seq, state_json, started_at, updated_at, expires_at, ended_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?, ?, ?, NULL)",
            (
                activity, sid, teacher_username, grade, class_name, subject, topic, status,
                encode_json(raw), now, now, now + ttl,
            ),
        )
    return get_channel(activity, sid)


def update_live_state(activity: str, session_id: int, state: dict[str, Any]) -> dict[str, Any] | None:
    """仅在频道正直播时更新快照；教师没开同步就不产生任何学生端可见内容。"""
    row = get_channel(activity, session_id)
    if not row or row.get("status") != STATUS_LIVE:
        return None
    now = now_ts()
    raw = dict(state or {})
    raw["kind"] = activity
    raw["session_id"] = int(session_id)
    seq = int(row.get("seq") or 0) + 1
    execute_insert_update(
        "UPDATE class_live_channels SET seq=?, state_json=?, updated_at=?, expires_at=? WHERE id=?",
        (seq, encode_json(raw), now, now + LIVE_TTL_SEC, int(row["id"])),
    )
    return get_channel(activity, int(session_id))


def touch_session_channel(activity: str, session_id: int) -> bool:
    row = get_channel(activity, int(session_id))
    if not row or row.get("status") != STATUS_LIVE:
        return False
    now = now_ts()
    execute_insert_update(
        "UPDATE class_live_channels SET updated_at=?, expires_at=? WHERE id=?",
        (now, now + LIVE_TTL_SEC, int(row["id"])),
    )
    return True


def heartbeat_teacher_channel(activity: str, teacher_username: str, grade: str, class_name: str) -> bool:
    """教师端心跳：只续当前教师在本班最新的直播频道。"""
    row = execute_query_one(
        "SELECT * FROM class_live_channels WHERE activity=? AND teacher_username=? AND grade=? "
        "AND class_name=? AND status=? ORDER BY updated_at DESC LIMIT 1",
        (activity, teacher_username, grade, class_name, STATUS_LIVE),
    )
    if not row:
        return False
    now = now_ts()
    execute_insert_update(
        "UPDATE class_live_channels SET updated_at=?, expires_at=? WHERE id=?",
        (now, now + LIVE_TTL_SEC, int(row["id"])),
    )
    return True


def stop_teacher_channel(activity: str, teacher_username: str, grade: str, class_name: str) -> int:
    """教师点关闭同步 / 离开页面：立即下线（不保留最终结果）。"""
    rows = execute_query_dict(
        "SELECT id, seq FROM class_live_channels WHERE activity=? AND teacher_username=? "
        "AND grade=? AND class_name=? AND status IN (?, ?)",
        (activity, teacher_username, grade, class_name, STATUS_LIVE, STATUS_FINAL),
    ) or []
    now = now_ts()
    for row in rows:
        execute_insert_update(
            "UPDATE class_live_channels SET status=?, seq=?, updated_at=?, expires_at=?, ended_at=? WHERE id=?",
            (STATUS_ENDED, int(row.get("seq") or 0) + 1, now, now, now, int(row["id"])),
        )
    return len(rows)


def stop_session_channel(activity: str, session_id: int) -> bool:
    row = get_channel(activity, int(session_id))
    if not row or row.get("status") not in (STATUS_LIVE, STATUS_FINAL):
        return False
    now = now_ts()
    execute_insert_update(
        "UPDATE class_live_channels SET status=?, seq=?, updated_at=?, expires_at=?, ended_at=? WHERE id=?",
        (STATUS_ENDED, int(row.get("seq") or 0) + 1, now, now, now, int(row["id"])),
    )
    return True


def finalize_channel(activity: str, session_id: int, frozen_state: dict[str, Any]) -> bool:
    """活动正常结束：把最终画面冻结 45 秒供学生端看完，随后自动下线。"""
    row = get_channel(activity, int(session_id))
    if not row or row.get("status") != STATUS_LIVE:
        return False
    now = now_ts()
    raw = {"frozen": True, "state": frozen_state, "kind": activity, "session_id": int(session_id)}
    execute_insert_update(
        "UPDATE class_live_channels SET status=?, seq=?, state_json=?, updated_at=?, expires_at=?, ended_at=? WHERE id=?",
        (
            STATUS_FINAL, int(row.get("seq") or 0) + 1, encode_json(raw), now,
            now + FINAL_HOLD_SEC, now, int(row["id"]),
        ),
    )
    return True


def list_active_channels(grade: str, class_name: str, now: float | None = None) -> list[dict[str, Any]]:
    now = now_ts() if now is None else float(now)
    return execute_query_dict(
        "SELECT * FROM class_live_channels WHERE grade=? AND class_name=? "
        "AND status IN (?, ?) AND expires_at > ? "
        "ORDER BY CASE status WHEN ? THEN 0 ELSE 1 END, updated_at DESC LIMIT 6",
        (grade, class_name, STATUS_LIVE, STATUS_FINAL, now, STATUS_LIVE),
    ) or []


# ── 班级范围解析 ──────────────────────────────────────────────────────────

def _canonical_scope(grade: str, cls: str) -> tuple[str, str]:
    """把 users.class 的数字班号（如 1）映射为活动会话的展示名（如 高一1班）。"""
    g = str(grade or "").strip()
    c = str(cls or "").strip()
    if not c:
        return g, c
    cands = [c]
    if c.isdigit():
        cands.append(f"{c}班")
    ph = ",".join(["?"] * len(cands))
    rows = execute_query_dict(
        f"SELECT c.name, c.display_name, g.name AS gname FROM classes c "
        f"JOIN grades g ON g.id = c.grade_id "
        f"WHERE (c.display_name IN ({ph}) OR c.name IN ({ph})) "
        f"AND (?='' OR g.name=?) LIMIT 1",
        tuple(cands + cands + [g, g]),
    ) or []
    if rows:
        row = rows[0]
        return str(row.get("gname") or g), str(row.get("display_name") or row.get("name") or c)
    return g, c


def resolve_student_scope(username: str) -> dict[str, str] | None:
    """学生只能看自己账号绑定的班级；这里全部从数据库取，绝不信任前端传参。"""
    row = execute_query_one(
        "SELECT u.username, u.name, u.role, u.grade, u.class, u.grade_id, u.class_id, "
        "       g.name AS gname, c.name AS cname, c.display_name AS display_name "
        "FROM users u LEFT JOIN grades g ON g.id = u.grade_id "
        "LEFT JOIN classes c ON c.id = u.class_id WHERE u.username=?",
        (username,),
    )
    if not row:
        return None
    grade = str(row.get("gname") or row.get("grade") or "").strip()
    cls = str(row.get("display_name") or row.get("cname") or row.get("class") or "").strip()
    grade, cls = _canonical_scope(grade, cls)
    return {"username": username, "name": str(row.get("name") or ""), "grade": grade, "class": cls}
