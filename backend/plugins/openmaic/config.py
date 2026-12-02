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
    # 访问码双通道：DEFAULT_CONFIG 里登记（页面可填，脱敏回显）；留空回落环境变量
    "OPENMAIC_API_KEY": "",
    "OPENMAIC_BASE_URL": "https://open.maic.chat",
    "OPENMAIC_DAILY_LIMIT": 10,          # 上游政策上限，可下调不可上浮
    "OPENMAIC_MAX_CONCURRENT": 2,        # 对齐 ACTIVE_RUN_LIMIT
    "OPENMAIC_AUTO_ARCHIVE": True,       # 成功后自动回收课堂正文 JSON
    "OPENMAIC_POLL_SECONDS": 45,         # 轮询节奏（上游建议稀疏）
    # 知识库素材增强：检索结果打包成"教材参考资料包"随任务提交（见 kb_bridge.py）
    # 默认关：开了就有教材原文片段出网到 OPENMAIC_BASE_URL，属于要管理员点头的对外行为。
    # 管理员在「系统配置 → 外部引擎 · OpenMAIC」打开后，老师端默认跟着开、可逐次取消；
    # 未就绪 / 没命中 / 超时都自动跳过，不影响生成。
    "OPENMAIC_KB_ENHANCE": False,
    "OPENMAIC_KB_MAX_CHARS": 6000,          # 资料包正文字符预算
    "OPENMAIC_KB_MIN_SCORE": 0.55,          # 相关度下限（两条腿共用，另有 0.30 硬地板）
    "OPENMAIC_KB_MULTI_QUERY": 1,           # 检索路数；>1 按标点切句补召回，延迟叠加易撞超时
    "OPENMAIC_KB_TIMEOUT_MS": 8000,         # 打包总超时，超时=不增强，绝不阻塞提交
    "OPENMAIC_KB_SLOT_RESERVE": True,       # 为资料包预留 1 个素材槽（上游 maxCount=5）
    "OPENMAIC_KB_MATERIAL_ORDER": "first",  # 资料包在 materialIds 里的位置：first|last
}

def _cfg(key: str, default: Any = None) -> Any:
    try:
        from backend.api.config_router import get_config_value
        return get_config_value(key, default)
    except Exception:
        return default


def enabled() -> bool:
    return bool(_cfg("OPENMAIC_ENABLED", DEFAULTS["OPENMAIC_ENABLED"]))



import sys as _sys
import time as _time

_REG_CACHE: dict = {"ts": 0.0, "val": "", "src": ""}


def _registry_key() -> tuple[str, str]:
    """Windows 下热读 Machine/User 级环境变量（后台服务早于 setx 启动也能感知）。"""
    now = _time.time()
    if now - _REG_CACHE["ts"] < 60:
        return _REG_CACHE["val"], _REG_CACHE["src"]
    val, src = "", "none"
    if _sys.platform == "win32":
        try:
            import winreg
            for hive, sub, tag in (
                (winreg.HKEY_LOCAL_MACHINE, r"SYSTEM\CurrentControlSet\Control\Session Manager\Environment", "machine"),
                (winreg.HKEY_CURRENT_USER, "Environment", "user"),
            ):
                try:
                    with winreg.OpenKey(hive, sub) as h:
                        v, _ = winreg.QueryValueEx(h, "OPENMAIC_API_KEY")
                    if isinstance(v, str) and v.strip():
                        val, src = v.strip(), tag
                        break
                except OSError:
                    continue
        except Exception:
            pass
    _REG_CACHE.update(ts=now, val=val, src=src)
    return val, src


def api_key() -> str:
    """双通道：系统配置填写优先；留空回落环境变量（进程 → Machine/User 注册表）。"""
    v = str(_cfg("OPENMAIC_API_KEY", "") or "").strip()
    if v:
        return v
    v = os.environ.get("OPENMAIC_API_KEY", "").strip()
    if v:
        return v
    return _registry_key()[0]


def key_source() -> str:
    """'config' | 'process' | 'machine' | 'user' | 'none'（status 端点展示用）"""
    if str(_cfg("OPENMAIC_API_KEY", "") or "").strip():
        return "config"
    if os.environ.get("OPENMAIC_API_KEY", "").strip():
        return "process"
    return _registry_key()[1] or "none"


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


# ── 知识库素材增强（P0）──

def kb_enhance() -> bool:
    return bool(_cfg("OPENMAIC_KB_ENHANCE", DEFAULTS["OPENMAIC_KB_ENHANCE"]))


def kb_max_chars() -> int:
    try:
        v = int(_cfg("OPENMAIC_KB_MAX_CHARS", DEFAULTS["OPENMAIC_KB_MAX_CHARS"]))
    except Exception:
        v = DEFAULTS["OPENMAIC_KB_MAX_CHARS"]
    return max(800, min(v, 30000))


def kb_min_score() -> float:
    try:
        v = float(_cfg("OPENMAIC_KB_MIN_SCORE", DEFAULTS["OPENMAIC_KB_MIN_SCORE"]))
    except Exception:
        v = DEFAULTS["OPENMAIC_KB_MIN_SCORE"]
    return max(0.0, min(v, 1.0))


def kb_multi_query() -> int:
    try:
        v = int(_cfg("OPENMAIC_KB_MULTI_QUERY", DEFAULTS["OPENMAIC_KB_MULTI_QUERY"]))
    except Exception:
        v = DEFAULTS["OPENMAIC_KB_MULTI_QUERY"]
    return max(1, min(v, 4))


def kb_timeout_ms() -> int:
    try:
        v = int(_cfg("OPENMAIC_KB_TIMEOUT_MS", DEFAULTS["OPENMAIC_KB_TIMEOUT_MS"]))
    except Exception:
        v = DEFAULTS["OPENMAIC_KB_TIMEOUT_MS"]
    return max(2000, min(v, 30000))


def kb_slot_reserve() -> bool:
    return bool(_cfg("OPENMAIC_KB_SLOT_RESERVE", DEFAULTS["OPENMAIC_KB_SLOT_RESERVE"]))


def kb_material_order() -> str:
    v = str(_cfg("OPENMAIC_KB_MATERIAL_ORDER", DEFAULTS["OPENMAIC_KB_MATERIAL_ORDER"]) or "").strip().lower()
    return "last" if v == "last" else "first"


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
