"""同步节点身份与地区归一（控制台统计唯一口径）。

节点主键不再用「主机名 + IP」：动态出口 IP 会把同一台机器算成多台。
优先持久化主机名；没有主机名时退回 IP；再退回 node_id。
"""
from __future__ import annotations

from typing import Any


def node_key(hostname: Any, node_id: Any, caller_ip: Any) -> str:
    host = str(hostname or "").strip().lower()
    if host:
        return "h:" + host
    ip = str(caller_ip or "").strip()
    if ip and ip not in ("unknown", "no-ip"):
        return "i:" + ip
    return "n:" + str(node_id or "").strip()


def node_key_sql(prefix: str = "") -> str:
    p = f"{prefix}." if prefix else ""
    return (
        "CASE WHEN {p}hostname IS NOT NULL AND TRIM({p}hostname) <> '' "
        "THEN 'h:' || LOWER(TRIM({p}hostname)) "
        "WHEN {p}caller_ip IS NOT NULL AND {p}caller_ip NOT IN ('', 'unknown', 'no-ip') "
        "THEN 'i:' || {p}caller_ip "
        "ELSE 'n:' || {p}node_id END"
    ).format(p=p)


_COUNTRY_ALIASES = {
    "中国": "中国",
    "中国大陆": "中国",
    "中国内地": "中国",
    "中华人民共和国": "中国",
    "中華人民共和國": "中国",
    "china": "中国",
    "中国香港": "中国香港",
    "香港": "中国香港",
    "hong kong": "中国香港",
    "中国澳门": "中国澳门",
    "澳门": "中国澳门",
    "macau": "中国澳门",
    "中国台湾": "中国台湾",
    "台湾": "中国台湾",
    "taiwan": "中国台湾",
    "美国": "美国",
    "united states": "美国",
    "usa": "美国",
    "新加坡": "新加坡",
    "singapore": "新加坡",
    "韩国": "韩国",
    "south korea": "韩国",
    "korea": "韩国",
    "泰国": "泰国",
    "thailand": "泰国",
}


def normalize_country(raw: Any) -> str:
    """国家/地区写法归一；未知统一返回「未知」。"""
    text = str(raw or "").strip()
    if not text or text.lower() in ("unknown", "none", "null", "n/a", "-", "未知"):
        return "未知"
    return _COUNTRY_ALIASES.get(text.lower(), text)


def is_test_kind(raw: Any) -> int:
    """测试/演示机标记：只有显式声明才排除，避免误伤生产节点。"""
    text = str(raw or "").strip().lower()
    return 1 if text in ("test", "demo", "testing", "staging") else 0
