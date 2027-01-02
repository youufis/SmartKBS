"""
AI 学伴配置管理
管理每个学生的学伴配置（开关、人格、名称等）
"""
from datetime import datetime
from typing import Any

from backend.database import execute_query, execute_insert_update, get_connection
from backend.logger import logger
from backend.prompts.companion import build_companion_prompt, PERSONALITY_MAP

# ── 默认配置 ──

DEFAULT_CONFIG = {
    "enabled": 1,
    "personality": "encouraging",
    "companion_name": "小智",
    "avatar_style": "default",
    "wakeup_time": "08:00",
    # 分类型推送开关（B6）：空 = 全开；{"morning":bool,"reminder":bool,"achievement":bool}
    "push_prefs": "",
}

# 推送开关的默认值（键 = 设置页三个开关）
PUSH_PREF_KEYS = ("morning", "reminder", "achievement")
# 推送类型 → 开关分组
PUSH_TYPE_TO_PREF = {
    "morning": "morning",
    "reminder": "reminder",
    "achievement": "achievement",
    "milestone": "achievement",
    "encourage": "achievement",
}


def parse_push_prefs(raw) -> dict[str, bool]:
    """把库里存的 JSON 串（或 dict）归一成 {morning, reminder, achievement} 布尔表"""
    import json as _json
    data = raw
    if isinstance(raw, str):
        try:
            data = _json.loads(raw) if raw.strip() else {}
        except Exception:
            data = {}
    if not isinstance(data, dict):
        data = {}
    return {k: bool(data.get(k, True)) for k in PUSH_PREF_KEYS}


def dump_push_prefs(prefs) -> str:
    import json as _json
    return _json.dumps(parse_push_prefs(prefs), ensure_ascii=False)


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def get_config(username: str) -> dict[str, Any]:
    """获取学生的学伴配置；没有记录时返回默认值（**只读，不写库**）。

    旧实现在 GET 里 INSERT OR IGNORE —— 结果教师/管理员调一次 GET 也会多出一行
    ai_companion_config（76 行里 4 个非学生），纯读接口不应产生副作用。
    默认行由 update_config 负责落库（INSERT OR IGNORE + UPDATE）。
    """
    rows = execute_query(
        "SELECT enabled, personality, companion_name, avatar_style, wakeup_time, created_at, updated_at, "
        "       IFNULL(push_prefs, '') "
        "FROM ai_companion_config WHERE username=?",
        (username,),
    )
    if rows:
        row = rows[0]
        personality = str(row[1] or "encouraging")
        return {
            "username": username,
            "enabled": bool(row[0]),
            "personality": personality,
            "personality_label": _get_personality_label(personality),
            "companion_name": str(row[2] or "小智"),
            "avatar_style": str(row[3] or "default"),
            "wakeup_time": str(row[4] or "08:00"),
            "created_at": str(row[5] or ""),
            "updated_at": str(row[6] or ""),
            "push_prefs": parse_push_prefs(row[7]),
        }
    cfg = dict(DEFAULT_CONFIG)
    cfg["personality_label"] = _get_personality_label(cfg["personality"])
    cfg["push_prefs"] = parse_push_prefs(cfg["push_prefs"])
    return {"username": username, **cfg, "created_at": "", "updated_at": ""}


def _get_personality_label(personality: str) -> str:
    """获取人格的中文标签"""
    labels = {"encouraging": "鼓励型 🎉", "rigorous": "严谨型 📐", "humorous": "幽默型 😄"}
    return labels.get(personality, "鼓励型 🎉")


def update_config(username: str, cfg: dict[str, Any]) -> dict[str, Any]:
    """更新学伴配置，只更新提供的字段"""
    allowed_keys = {"enabled", "personality", "companion_name", "avatar_style", "wakeup_time", "push_prefs"}
    now = _now()

    # 先确保配置行存在（唯一写入口；默认值走表默认约束）
    execute_insert_update(
        "INSERT OR IGNORE INTO ai_companion_config (username, created_at, updated_at) VALUES (?, ?, ?)",
        (username, now, now),
    )

    fields = []
    values = []
    for key, value in cfg.items():
        if key in allowed_keys:
            if key == "enabled":
                value = 1 if value else 0
            elif key == "push_prefs":
                value = dump_push_prefs(value)
            fields.append(f"{key}=?")
            values.append(value)

    if fields:
        fields.append("updated_at=?")
        values.append(now)
        values.append(username)
        sql = f"UPDATE ai_companion_config SET {', '.join(fields)} WHERE username=?"
        execute_insert_update(sql, tuple(values))

    return get_config(username)


def get_personality_desc(personality: str) -> str:
    """获取人格描述文本"""
    p = PERSONALITY_MAP.get(personality, PERSONALITY_MAP["encouraging"])
    return p["desc"]


def get_personality_list() -> list[dict[str, str]]:
    """获取所有可用的人格列表"""
    return [
        {"key": "encouraging", "label": "鼓励型", "desc": "🎉 「加油，你是最棒的」"},
        {"key": "rigorous", "label": "严谨型", "desc": "📐 「我们再分析一下」"},
        {"key": "humorous", "label": "幽默型", "desc": "😄 「今天又翻车了？」"},
    ]


def get_companion_name(username: str) -> str:
    """获取学伴名称"""
    cfg = get_config(username)
    return cfg.get("companion_name", "小智")


def is_enabled(username: str) -> bool:
    """学伴是否启用"""
    cfg = get_config(username)
    return bool(cfg.get("enabled", True))


def is_push_enabled(username: str, push_type: str) -> bool:
    """该学生是否开启了这一类推送（读库失败一律按开着处理，不因配置读不到而丢推送）"""
    try:
        group = PUSH_TYPE_TO_PREF.get(str(push_type or ""), "achievement")
        cfg = get_config(username)
        prefs = cfg.get("push_prefs") or {}
        return bool(prefs.get(group, True))
    except Exception:
        return True
