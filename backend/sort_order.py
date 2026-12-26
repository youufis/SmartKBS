# -*- coding: utf-8 -*-
"""列表手动排序的"新建即置顶"辅助。

排序约定（考试 / 同步练习 / 随堂测验共用）：
    (sort_order IS NULL), sort_order ASC, created_at DESC, id DESC

sort_order 为 NULL 的历史项按创建时间倒序；手动拖拽后得到 1..N。
新建项不应被旧的手动序号压到后面，因此创建时写入“当前最小值 - 1”，
这样新记录永远在最上，同时已有手动排序项的相对顺序完全不变。
"""
from __future__ import annotations

from typing import Any

from backend.question_db import execute_query_one as _q_one
from backend.database import execute_query_one as _main_one


def _next_top(row: dict[str, Any] | None) -> int:
    if row and row.get("min_sort") is not None:
        return int(row["min_sort"]) - 1
    return 0


def next_top_sort_order_question_db(table: str) -> int:
    """考试/同步练习表（questions.db）。table 由调用方传固定常量。"""
    return _next_top(_q_one(
        f"SELECT MIN(sort_order) AS min_sort FROM {table} WHERE sort_order IS NOT NULL"
    ))


def next_top_sort_order_main_db(table: str) -> int:
    """随堂测验表（smartkb.db）。table 由调用方传固定常量。"""
    return _next_top(_main_one(
        f"SELECT MIN(sort_order) AS min_sort FROM {table} WHERE sort_order IS NOT NULL"
    ))
