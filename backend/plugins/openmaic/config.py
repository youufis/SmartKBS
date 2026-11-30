"""OpenMAIC 插件 · 配置口径

所有键经 system_config.json（config_router 白名单/脱敏），运行时热读。
默认 ENABLED=False：不填码、不开关，就等价于没装这个功能。
开发便利：未配置密钥时回落读环境变量 OPENMAIC_API_KEY（部署机不依赖）。
"""
from __future__ import annotations

import os
import re
from typing import Any

DEFAULTS: dict[str, Any] = {
    "OPENMAIC_ENABLED": False,
    "OPENMAIC_API_KEY": "",
    "OPENMAIC_BASE_URL": "https://open.maic.chat",
    "OPENMAIC_DAILY_LIMIT": 10,          # 上游政策上限，可下调不可上浮
    "OPENMAIC_MAX_CONCURRENT": 2,        # 对齐 ACTIVE_RUN_LIMIT
    "OPENMAIC_AUTO_ARCHIVE": True,       # 成功后自动回收课堂正文 JSON
    "OPENMAIC_POLL_SECONDS": 45,         # 轮询节奏（上游建议稀疏）
}

def _cfg(key: str, default: Any = None) -> Any:
    try:
        from backend.api.config_router import get_config_value
        return get_config_value(key, default)
    except Exception:
        return default


def enabled() -> bool:
    return bool(_cfg("OPENMAIC_ENABLED", DEFAULTS["OPENMAIC_ENABLED"]))


def api_key() -> str:
    raw = str(_cfg("OPENMAIC_API_KEY", "") or "").strip()
    if not raw:
        # 仅开发机便利：系统配置留空时允许用环境变量注入
        raw = os.environ.get("OPENMAIC_API_KEY", "").strip()
    return raw


def base_url() -> str:
    url = str(_cfg("OPENMAIC_BASE_URL", DEFAULTS["OPENMAIC_BASE_URL"]) or "").strip()
    return (url or DEFAULTS["OPENMAIC_BASE_URL"]).rstrip("/")


def daily_limit() -> int:
    try:
        v = int(_cfg("OPENMAIC_DAILY_LIMIT", DEFAULTS["OPENMAIC_DAILY_LIMIT"]))
    except Exception:
        v = DEFAULTS["OPENMAIC_DAILY_LIMIT"]
    return max(0, min(v, 10))  # 上游 10/天，本地只允许收紧


def max_concurrent() -> int:
    try:
        v = int(_cfg("OPENMAIC_MAX_CONCURRENT", DEFAULTS["OPENMAIC_MAX_CONCURRENT"]))
    except Exception:
        v = DEFAULTS["OPENMAIC_MAX_CONCURRENT"]
    return max(1, min(v, 2))   # 上游 owner 并发 2


def auto_archive() -> bool:
    return bool(_cfg("OPENMAIC_AUTO_ARCHIVE", DEFAULTS["OPENMAIC_AUTO_ARCHIVE"]))


def poll_seconds() -> int:
    try:
        v = int(_cfg("OPENMAIC_POLL_SECONDS", DEFAULTS["OPENMAIC_POLL_SECONDS"]))
    except Exception:
        v = DEFAULTS["OPENMAIC_POLL_SECONDS"]
    return max(15, min(v, 300))


def configured() -> bool:
    return bool(api_key())


# ── 输入清洗（PoC 实测两类翻车：掩码尾巴、全角/空白混入）──
_MASK_TAIL = re.compile(r"-{4,}$")
_LEGAL = re.compile(r"^[A-Za-z0-9_\-]{8,128}$")


def sanitize_key(raw: str) -> tuple[str, str | None]:
    """返回 (清洗后的码, 提示语)。非法时报错但不泄漏内容本身。"""
    v = str(raw or "").strip().strip('"').strip("'")
    hint = None
    if v != str(raw or ""):
        hint = "已自动去除首尾空白/引号"
    v2 = _MASK_TAIL.sub("", v)
    if v2 != v:
        hint = ((hint + "；") if hint else "") + "检测到疑似掩码尾巴（连续横线），已剔除"
        v = v2
    if not v:
        return "", None
    if any(ord(ch) > 127 for ch in v):
        raise ValueError("访问码含非 ASCII 字符：请从 open.maic.chat 重新复制完整访问码（勿手打、勿带界面掩码）")
    if not _LEGAL.match(v):
        raise ValueError("访问码格式异常：应为 sk- 开头的可见 ASCII 字符串")
    return v, hint
