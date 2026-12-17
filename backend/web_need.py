# -*- coding: utf-8 -*-
"""提示词级联网路由：只看用户当前这句话，判断要不要主动联网。

设计边界（按产品要求）：
- 不读会话历史、不读知识库命中、不读用户画像；
- 附件与引擎能力只作为硬闸，不参与语义打分；
- 输出 (need, reason)，reason 用于日志和前端状态提示。

判定顺序：硬闸 → 用户明确关闭 → 元问题 → 明确要求联网 → 校内/稳定知识
→ 时效/外部事实评分。规则一律保守：宁可漏判，不把校内/教材问题带到外网。
"""
from __future__ import annotations

import re
from datetime import date
from typing import Tuple

from backend import chat_intent

# ── 明确意图 ──
_EXPLICIT_ON = re.compile(
    r"(联网|上网(查|搜|找)|网上(搜|查|找)|帮我搜|替我搜|搜索一下|搜一下|"
    r"查一下最新|查最新|百度|谷歌|\bgoogle\b|\bbing\b|给(我)?(个|一个)?(链接|网址|来源)|附上来源|带来源|"
    r"web\s*search|search\s+(the\s+)?web|search\s+online|look\s+it\s+up)",
    re.I,
)
_EXPLICIT_OFF = re.compile(
    r"(不用|不需要|无需|别|不要)(联网|上网|搜|查)|"
    r"(no\s+need\s+to|without|don't|do\s+not)\s+(use\s+)?(the\s+)?\b(?:web|internet|search)\b",
    re.I,
)
_URL = re.compile(r"(https?://|www\.)", re.I)

# 「你有联网功能吗 / 平台支持联网吗」这类能力询问不是检索请求
_ABILITY = re.compile(
    r"(你|平台|系统|助手|本系统)(有|支持|能|会|可以|具备)"
    r"(联网|上网|搜索|搜题)(功能|能力|吗|么|嘛|不|$)"
    r"|(联网|上网|搜索)(功能|能力|开关)(怎么|如何|在哪|是什么)"
    r"|(can|could|do)\s+you\s+(search|browse|access)\s+(the\s+)?(web|internet)\s*\?*\s*$"
    r"|(do|does)\s+(you|the\s+platform|the\s+system)\s+(support|have)\s+(web|internet)\s*search\b"
    r"|(does|is)\s+(the\s+)?(platform|system)\s+(support|able\s+to).{0,10}(web|internet|search)",
    re.I,
)

# 个人/情绪闲聊：即使带“最近/今天”也不该联网
_PERSONAL = re.compile(
    r"(最近(学习|工作)?(怎么样|过得|好吗)|过得怎么样|心情|压力|焦虑|烦恼|难过|开心|"
    r"无聊|孤独|失眠|很累|好累|困了|学习压力|考试紧张|"
    r"\b(?:stress|anxiety|anxious|feeling|tired|lonely|insomnia)\b)",
    re.I,
)

# 校内/教材/课堂语境：优先知识库，不联网（除非用户明确说“联网”）
_SCHOOL = re.compile(
    r"(我们学校|我校|本校|学校|校园|班级|本班|校本|任课|课程表|课表|作业|试卷|题库|教材|课本|"
    r"成绩单|查成绩|我的成绩|学生成绩|班级成绩|期末成绩|期中成绩|学情|班主任|教务处|德育处|"
    r"今天学了|学到|上课|听课|课堂|预习|背诵|默写|错题|"
    r"\b(?:our\s+school|my\s+school|school|class|homework|exam\s+paper|textbook|curriculum|grade)\b)",
    re.I,
)

# 稳定知识/学习任务：模型自身知识足够，不联网
_STABLE = re.compile(
    r"(定义|概念|定理|公式|证明|推导|计算|求解|解题|怎么做|怎么算|原理|语法|单词|翻译|"
    r"作文|写作|教案|课件|出题|练习题|习题|复习|提纲|总结|概括|改写|润色|学习方法|知识点|"
    r"\b(?:define|definition|theorem|formula|prove|proof|translate|translation|essay|"
    r"lesson\s+plan|summar(?:y|ize)|exercises?|homework)\b)",
    re.I,
)

# ── 时效/外部事实信号 ──
_STRONG_TIME = re.compile(
    r"(最新|实时|截至|刚刚|刚才|目前|当前|\b(?:latest|current|today|now|up[- ]to[- ]date|just\s+released)\b)",
    re.I,
)
_WEAK_TIME = re.compile(
    r"(最近|现在|今天|今日|今年|本年|本月|本周|昨天|昨晚|明天|\b(?:recent(?:ly)?|this\s+(?:year|month|week)|yesterday)\b)",
    re.I,
)
_STRONG_EXTERNAL = re.compile(
    r"(新闻|资讯|政策|法规|新规|改革|调整|价格|售价|多少钱|汇率|股价|股票|赛事|比赛|比分|"
    r"天气|气温|版本|发布|公布|上市|新品|公告|通知|变化|查询|新特性|新功能|新版本|更新内容|更新日志|升级内容|"
    r"\b(?:news|policy|regulation|price|weather|version|release|stock|match|score|announcement|update|changelog|features)\b)",
    re.I,
)
_GENERAL_EXTERNAL = re.compile(
    r"(公司|企业|产品|人物|事件|进展|动态|高考|中考|大学|招生|录取|消息|电影|游戏|手机|电脑|汽车|"
    r"\b(?:company|product|event|progress|exam|admission|university|movie|game|phone|computer|car)\b)",
    re.I,
)
_YEAR = re.compile(r"(20\d{2})")
_REALTIME_EN = re.compile(
    r"(what\s+time\s+is\s+it|what(?:'s|\s+is)\s+the\s+(?:time|date|weather)|"
    r"what\s+day\s+is\s+it|today'?s\s+date)",
    re.I,
)


def _has_recent_year(text: str) -> bool:
    this_year = date.today().year
    return any(int(m) >= this_year - 1 for m in _YEAR.findall(text))


def _score(text: str) -> int:
    score = 0
    if _STRONG_TIME.search(text):
        score += 2
    elif _WEAK_TIME.search(text):
        score += 1
    if _has_recent_year(text):
        score += 2
    if _STRONG_EXTERNAL.search(text):
        score += 2
    if _GENERAL_EXTERNAL.search(text):
        score += 1
    return score


def decide(prompt: str, *, has_files: bool = False, available: bool = True) -> Tuple[bool, str]:
    """返回 (是否需要联网, 原因码)。

    原因码用于日志与前端状态，不直接展示给用户。
    """
    text = str(prompt or "").strip()
    if not text:
        return False, "empty"
    if not available:
        return False, "engine_unavailable"
    if has_files:
        return False, "has_files"
    if _EXPLICIT_OFF.search(text):
        return False, "user_off"

    meta = chat_intent.is_meta_question(text)
    if meta and meta != "平台外-实时":
        return False, "meta"
    if _ABILITY.search(text):
        return False, "meta_ability"

    if _EXPLICIT_ON.search(text) or _URL.search(text):
        return True, "explicit"
    if _PERSONAL.search(text):
        return False, "personal_chat"
    if _SCHOOL.search(text):
        return False, "school_specific"
    if _STABLE.search(text):
        return False, "stable_or_task"
    if meta == "平台外-实时" or _REALTIME_EN.search(text):
        return True, "realtime"

    score = _score(text)
    if score >= 2:
        return True, "time_sensitive"
    return False, "no_need"
