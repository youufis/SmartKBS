# -*- coding: utf-8 -*-
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from backend.chat_prompts import compose_chat_turn


def test_web_rules_follow_kb_and_override_stale_material():
    system, _user = compose_chat_turn(
        "2026年高考政策",
        persona="教师", user_name="root", role_label="管理员",
        kb_context="【知识库参考资料】这是 2024 年的旧政策",
        web_search=True,
    )
    assert "【联网来源使用规则】" in system
    assert "知识库只作背景" in system
    assert system.index("【联网来源使用规则】") > system.index("【知识库参考资料】")
    assert "以联网来源为准" in system


def test_no_web_rules_without_web():
    system, _user = compose_chat_turn(
        "勾股定理",
        persona="教师", user_name="root", role_label="管理员",
        kb_context="【知识库参考资料】教材片段",
        web_search=False,
    )
    assert "【联网来源使用规则】" not in system
