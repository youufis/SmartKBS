# -*- coding: utf-8 -*-
"""题库「去题号」：识别题干开头从原卷抄来的题号前缀，供「题库治理 → 去题号」手动清理使用。

约定（已与需求方确认）：
- **入库链路不做任何自动剥离**：老师审核题目时还要靠题号对回原卷，
  所以 extract / import / generate 一律原样入库；只有老师在「去题号」里预览并确认才改库。
- 只认**文本最开头**的前缀：题干正文里的 (1)(2) 小问序号、（ ）空括号、公式都不能动。
- 只用于 question_text；explanation / correct_answer 行首的 "1. 2. 3." 是答题要点
  编号（实测 24 条），调用方不要传进来。

识别清单（kind）：
    num_dot    数字 + . ． 、 ) ）            12. 下列… / 3、… / 5）… / １２．…
    paren_num  括号 / 方括号数字              （12）… / (12) … / 【12】… / [12] …
    di_n       第 N 题                        第3题：… / 第 3 小题 …
    circled    圈号 ①-⑳ ⑴-⒇ ⒈-⒛ ❶-❿      ①下列…
    q_prefix   英文卷 Q3. / Question 3:       Q3. Which of …
    roman      罗马数字 Ⅰ. Ⅱ、                低置信，预览里不默认勾
不识别：中文数字「一、」「二、」—— 那是大题题型标题（提取阶段由
_strip_section_headers 负责），当题号剥误伤远大于收益。

误判保护：
- 小数 3.14（点后还是数字 → 不算题号）；
- 剥完剩余 < 4 字、或以收尾标点开头 → 不算；
- 题号范围 1..300（最多 3 位）；
- 剥完紧跟量词/单位（个/次/年/倍/%…）→ 降为 low（预览里不默认勾）；
- 「第3题中提到的…」这种正文引用 → low；
- 剥完是「解析：」「答案：」「【解析】」→ suspect（解析被当题干入库，预览标黄）。
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass

#: 剥完剩余文本至少这么长才算「题干」，否则多半是数字列表而不是题号
MIN_REST_LEN = 4
#: 题号合理上限（超过它基本是年份/编号，不是题号）
MAX_NUMBER = 300

#: 剥完以这些收尾标点开头 → 说明前面那截不是题号（例："1、。…"）
_BAD_REST_HEADS = "。，、；：）)]】》”’!！?？"


@dataclass(frozen=True)
class PrefixMatch:
    """一次「题号前缀」命中。rest 已经是去掉前缀后的文本。"""

    kind: str            # num_dot | paren_num | di_n | circled | q_prefix | roman
    raw: str             # 命中的前缀原文，如 "12. "
    rest: str            # 去掉前缀后的题干
    confidence: str = "high"   # high=预览里默认勾选；low=要老师自己看一下
    number: int | None = None  # 题号数值（罗马数字等提不出来时为 None）
    suspect: str = ""          # 非空 = 疑似误提取（解析/答案混入题干），预览里标黄


# ── 圈号字符集：①-⑳ / ⑴-⒇ / ⒈-⒛ / ❶-❿ / ⓫-⓴ ─────────────────────
_CIRCLED_CHARS = "".join(
    chr(cp)
    for lo, hi in ((0x2460, 0x2473), (0x2474, 0x2487), (0x2488, 0x249B),
                   (0x2776, 0x277F), (0x24EB, 0x24F4))
    for cp in range(lo, hi + 1)
)

_NUM = r"\d{1,3}"   # \d 在 str 正则里包含全角数字 ０-９

_RULES: tuple[tuple[str, str, re.Pattern[str]], ...] = (
    # 数字 + 点/顿号/右括号：12. 12． 3、 5) 5）  （sep 给保护规则用：点后是数字=小数）
    ("num_dot", "high", re.compile(
        rf"^\s*(?P<raw>(?P<num>{_NUM})\s*(?P<sep>[\.．、\)）]))\s*(?P<rest>.+)$", re.S)),
    # 括号 / 方括号编号：（12） (12) 【12】 [12]
    ("paren_num", "high", re.compile(
        rf"^\s*(?P<raw>[（(\[【〔]\s*(?P<num>{_NUM})\s*(?P<sep>[)）\]】〕]))\s*(?P<rest>.+)$", re.S)),
    # 第 N 题 / 第 N 小题（必须有「题」字，避免「第3章…」被误剥）
    ("di_n", "high", re.compile(
        rf"^\s*(?P<raw>第\s*(?P<num>{_NUM})\s*小?题\s*[\.．、:：]?)\s*(?P<rest>.+)$", re.S)),
    # 圈号：① ⑴ ⒈ ❶
    ("circled", "low", re.compile(
        rf"^\s*(?P<raw>(?P<num>[{_CIRCLED_CHARS}])\s*[\.．、:：]?)\s*(?P<rest>.+)$", re.S)),
    # 英文卷：Q3. / Question 3: / Q3 Which
    ("q_prefix", "high", re.compile(
        rf"^\s*(?P<raw>(?:Question|Q)\s*(?P<num>{_NUM})\s*(?:[\.．、:：\)）]|\s))\s*(?P<rest>.+)$",
        re.S | re.I)),
    # 罗马数字：Ⅰ. Ⅱ、 Ⅳ）—— 只认 Unicode 罗马数字，不碰 ASCII 的 I. / V.（会和英文句子撞）
    ("roman", "low", re.compile(
        r"^\s*(?P<raw>[ⅠⅡⅢⅣⅤⅥⅦⅧⅨⅩⅪⅫ]+)\s*[\.．、:：\)）]\s*(?P<rest>.+)$", re.S)),
)

#: 剥完紧跟量词/单位 → 更像「1. 个…」这种数字列表，降级让老师自己看
_UNIT_HEAD_RE = re.compile(
    r"^(?:个|次|年|月|日|天|元|米|秒|倍|%|％|℃|小时|分钟|千米|千克|"
    r"km|cm|mm|kg|ms|GB|MB|KB|bit|byte)",
    re.I,
)
#: 「第3题中提到…」这种是在引用别题，不是题号
_REF_HEAD_RE = re.compile(r"^(?:中|的|里|所|提|说|描述|是|答)")
#: 解析/答案文本被当成题干入库：前缀剥掉也没用，标黄提醒
_SUSPECT_RE = re.compile(
    r"^(?:【\s*(?:解析|答案|解答|详解|评析|分析)\s*】"
    r"|(?:解析|答案|解答|详解|评析)\s*[：:]"
    r"|考查)"          # 「13. 考查二分查找算法知识…」整段是解析/点评，不是题干
)


def _to_int(num_raw: str) -> int | None:
    """把 "12" / "１２" / "①" 这类数字串转成 int；转不出来给 None。"""
    s = (num_raw or "").strip()
    if not s:
        return None
    if len(s) == 1 and s in _CIRCLED_CHARS:
        try:
            return int(unicodedata.digit(s))
        except (TypeError, ValueError):
            return None
    try:
        return int(s)
    except ValueError:
        return None


def find_number_prefix(text: str) -> PrefixMatch | None:
    """识别题干开头的题号前缀。没命中（或命中但被保护规则否掉）返回 None。"""
    if not isinstance(text, str) or not text.strip():
        return None

    for kind, confidence, pat in _RULES:
        m = pat.match(text)
        if not m:
            continue
        raw = m.group("raw")
        rest = m.group("rest").strip()
        number = _to_int((m.groupdict().get("num") or ""))

        # ── 保护规则：不合格就当这一条规则没命中，继续试下一条 ──
        if len(rest) < MIN_REST_LEN:
            continue
        if rest[0] in _BAD_REST_HEADS:
            continue
        if number is not None and not (1 <= number <= MAX_NUMBER):
            continue

        conf = confidence
        sep = m.groupdict().get("sep") or ""
        if sep and rest[:1].isdigit():
            # 数字后紧跟数字：`3.14` 是小数，直接不算题号；
            # `3、5、7 都是奇数` 更像枚举，`12、2024年…` 又可能是真题号 —— 降级交老师判断
            if sep in (".", "．"):
                continue
            conf = "low"
        suspect = ""
        if _SUSPECT_RE.match(rest):
            suspect = "解析/答案文本混入题干"
            conf = "low"
        elif kind == "di_n" and _REF_HEAD_RE.match(rest):
            conf = "low"
        elif _UNIT_HEAD_RE.match(rest):
            conf = "low"

        return PrefixMatch(kind=kind, raw=raw, rest=rest,
                           confidence=conf, number=number, suspect=suspect)

    return None


def strip_number_prefix(text: str) -> tuple[str, PrefixMatch | None]:
    """返回 (去掉题号前缀后的文本, 命中信息)。没命中时原样返回 text。"""
    m = find_number_prefix(text)
    if m is None:
        return text, None
    return m.rest, m
