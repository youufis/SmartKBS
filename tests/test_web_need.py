# -*- coding: utf-8 -*-
"""提示词级联网路由单测（不依赖网络/模型）。"""
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from backend.web_need import decide


def _need(prompt: str, **kw) -> bool:
    return decide(prompt, **kw)[0]


def test_explicit_web_request():
    assert decide("联网查一下最新版教材目录") == (True, "explicit")
    assert decide("帮我搜一下2026年高考政策") == (True, "explicit")
    assert decide("https://example.com 这个页面讲了什么") == (True, "explicit")


def test_user_opt_out_wins():
    assert decide("不用联网，直接回答这道题") == (False, "user_off")


def test_identity_and_greeting_never_web():
    assert decide("你是谁")[0] is False
    assert decide("你好")[0] is False
    assert decide("你有联网功能吗") == (False, "meta_ability")


def test_school_questions_stay_on_kb():
    assert decide("我们学校今年校本培训怎么安排") == (False, "school_specific")
    assert decide("最新版教材的目录") == (False, "school_specific")
    assert decide("今天上课讲了什么")[0] is False


def test_stable_knowledge_and_tasks():
    assert decide("勾股定理怎么证明") == (False, "stable_or_task")
    assert decide("帮我写一篇关于人工智能的作文") == (False, "stable_or_task")
    assert decide("帮我找一道二次函数练习题") == (False, "stable_or_task")
    assert decide("光合作用是什么") == (False, "no_need")


def test_time_sensitive_and_external_facts():
    assert _need("2026年高考数学有哪些新变化") is True
    assert _need("iPhone 18 现在多少钱") is True
    assert _need("最新AI领域有什么新闻") is True
    assert _need("苹果公司最新产品") is True
    assert _need("高考政策") is True
    assert _need("2026年高考成绩公布时间") is True
    assert _need("Python 3.14 有什么新特性") is True
    assert _need("2019年高考真题") is False


def test_realtime_off_platform_can_use_web():
    assert decide("今天杭州天气") == (True, "realtime")
    assert decide("现在几点") == (True, "realtime")
    assert decide("最近怎么样")[0] is False


def test_personal_chat_never_web():
    assert decide("最近学习压力很大") == (False, "personal_chat")


def test_hard_gates():
    assert decide("今天有什么新闻", has_files=True) == (False, "has_files")
    assert decide("今天有什么新闻", available=False) == (False, "engine_unavailable")
    assert decide("   ") == (False, "empty")


def test_recent_chitchat_does_not_swallow_study_questions():
    # 「最近怎么...」不能整体当闲聊，否则学习问题会被跳过检索/技能
    assert decide("最近怎么提高数学成绩")[0] is False
    assert decide("最近怎么样") == (False, "meta")


def test_ability_questions_do_not_search():
    assert decide("平台支持联网吗") == (False, "meta_ability")
    assert decide("联网功能怎么开") == (False, "meta_ability")


def test_english_prompts():
    assert _need("What is the latest AI news?") is True
    assert _need("iPhone 18 price now") is True
    assert _need("Prove the Pythagorean theorem") is False
    assert _need("Our school schedule for this week") is False
    assert decide("No need to search, answer directly") == (False, "user_off")
    assert decide("What time is it?") == (True, "realtime")
    assert decide("What is the date of our school exam?") == (False, "school_specific")


def test_english_ability_vs_request():
    assert decide("Can you search the web?") == (False, "meta_ability")
    assert decide("Do you support web search?") == (False, "meta_ability")
    assert decide("Could you search the web for the latest exam policy?")[0] is True
    assert _need("How can I improve my English?") is False
    assert _need("classification of plants") is False
