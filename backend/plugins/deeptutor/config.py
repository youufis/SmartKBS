"""研学伙伴 · DeepTutor 插件配置

引擎形态：本机/内网的 DeepTutor 实例，经 CLI 子进程调用（M1 形态，无需常驻服务）。
默认关闭；三开关（插件/教师端/学生端）全部由管理员控制系统配置。
"""
from __future__ import annotations

import os
import shutil
from typing import Any

DEFAULTS: dict[str, Any] = {
    "DEEPTUTOR_ENABLED": False,
    "DEEPTUTOR_FOR_TEACHER": False,
    "DEEPTUTOR_FOR_STUDENT": False,
    "DEEPTUTOR_BIN": "",       # 留空自动探测
    "DEEPTUTOR_HOME": "",     # 留空按 BIN 位置推断
    "DEEPTUTOR_TIMEOUT_MIN": 20,
    "DEEPTUTOR_CONCURRENT": 2,
}

def _cfg(key: str, default: Any = None) -> Any:
    try:
        from backend.api.config_router import get_config_value
        return get_config_value(key, default)
    except Exception:
        return default


def enabled() -> bool:
    return bool(_cfg("DEEPTUTOR_ENABLED", False))


def for_teacher() -> bool:
    return enabled() and bool(_cfg("DEEPTUTOR_FOR_TEACHER", False))


def for_student() -> bool:
    return enabled() and bool(_cfg("DEEPTUTOR_FOR_STUDENT", False))


_CANDIDATES = [
    r"D:\DeepTutor\.venv\Scripts\deeptutor.exe",
]


def binary() -> str:
    """显式配置优先；否则常见安装位置 → PATH。找不到返回 ''。"""
    v = str(_cfg("DEEPTUTOR_BIN", "") or "").strip()
    if v and os.path.exists(v):
        return v
    for c in _CANDIDATES:
        if os.path.exists(c):
            return c
    w = shutil.which("deeptutor")
    if w:
        return w
    return ""


def home() -> str:
    v = str(_cfg("DEEPTUTOR_HOME", "") or "").strip()
    if v:
        return v
    b = binary()
    if not b:
        return ""
    # D:\DeepTutor\.venv\Scripts\deeptutor.exe → D:\DeepTutor\data
    try:
        root = os.path.dirname(os.path.dirname(os.path.dirname(b)))
        guess = os.path.join(root, "data")
        if os.path.isdir(guess):
            return guess
    except Exception:
        pass
    return ""


def timeout_min() -> int:
    try:
        v = int(_cfg("DEEPTUTOR_TIMEOUT_MIN", DEFAULTS["DEEPTUTOR_TIMEOUT_MIN"]))
    except Exception:
        v = DEFAULTS["DEEPTUTOR_TIMEOUT_MIN"]
    return max(3, min(v, 60))


def concurrent() -> int:
    try:
        v = int(_cfg("DEEPTUTOR_CONCURRENT", DEFAULTS["DEEPTUTOR_CONCURRENT"]))
    except Exception:
        v = DEFAULTS["DEEPTUTOR_CONCURRENT"]
    return max(1, min(v, 4))


def ready() -> bool:
    return enabled() and bool(binary())
