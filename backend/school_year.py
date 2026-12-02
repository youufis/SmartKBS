# -*- coding: utf-8 -*-
"""学年 / 届 口径的唯一来源。

与 backend/briefing_service.py 的 _year_bounds(school_year) 同一套规则：
学年 9 月 1 日起算，跨到次年 8 月 31 日；毕业年份用「届」= 学年结束年
（2025–2026 学年出口 = 2026 届）。

为什么不用自然年：批量升年级通常在暑假执行（毕业已发生），但学校也可能在
9 月开学后才补做上一步 —— 那时被归档的这届其实是次年 6 月毕业。
按自然年会整届标错一年，且标错之后无法从数据里反推。
"""
from __future__ import annotations

from datetime import date, datetime

# 学年起始月（9 月起算），与简报模块保持一致
SCHOOL_YEAR_START_MONTH = 9


def _today_of(today=None) -> date:
    if isinstance(today, datetime):
        return today.date()
    if isinstance(today, date):
        return today
    if isinstance(today, str) and today.strip():
        raw = today.strip().replace("/", "-")
        for fmt in ("%Y-%m-%d", "%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S"):
            try:
                return datetime.strptime(raw[:19], fmt).date()
            except ValueError:
                continue
    return datetime.now().date()


def school_start_year(today=None) -> int:
    """本学年起始年：9 月及以后属当年起始，8 月及以前属上一年起始。"""
    d = _today_of(today)
    return d.year if d.month >= SCHOOL_YEAR_START_MONTH else d.year - 1


def school_year_key(today=None) -> str:
    """机器可读的学年键，如 "2025-2026"（防重复执行、运行留痕都用它）。"""
    start = school_start_year(today)
    return f"{start}-{start + 1}"


def school_year_label(today=None) -> str:
    """人读学年，如 "2025–2026 学年"（与简报口径一致，用 en dash）。"""
    start = school_start_year(today)
    return f"{start}\u2013{start + 1} 学年"


def graduation_year(today=None) -> str:
    """本届毕业年份 = 学年结束年。升年级时归档的学生统一打这个标记。"""
    return str(school_start_year(today) + 1)


def graduation_label(year) -> str:
    """"2026" -> "2026 届"；空值原样返回空串。"""
    y = str(year or "").strip()
    return f"{y} 届" if y else ""


def school_year_span(today=None) -> tuple[int, int]:
    start = school_start_year(today)
    return start, start + 1
