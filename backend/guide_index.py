# -*- coding: utf-8 -*-
"""平台向导的检索内核（本地、毫秒级、零 token）。

设计要点
--------
1. 一个索引、两种记录：功能目录（feature）与使用指南（doc），共用一套打分；
2. 不依赖向量库：200 条以内的语料，词法 + 别名 + 字符二元组足够，且可解释；
3. 置信度不足才建议转大模型/转人工，P0 阶段完全不调模型；
4. 目录与语料都从磁盘热加载，改完 md/json 不用重启。
"""
from __future__ import annotations

import json
import math
import re
import threading
import time
import unicodedata
from pathlib import Path
from typing import Any, Iterable

GUIDE_DIR = Path(__file__).resolve().parent / "guide"
CATALOG_FILE = GUIDE_DIR / "catalog.json"
SYNONYMS_FILE = GUIDE_DIR / "synonyms.json"
DOCS_DIR = GUIDE_DIR / "guides"

ROLE_MAP = {0: "admin", 1: "teacher", 2: "student"}
ROLE_ORDER = {"student": 0, "teacher": 1, "admin": 2}

_PUNCT_RE = re.compile(r"[\s，。！？、；：\"'“”‘’（）()【】\[\]《》<>!?,.;:—\-_/\\|+*=~`…·]+")
_PREFIXES = (
    "请问", "麻烦", "帮我", "帮忙", "我想", "我要", "想知道", "问一下",
    "怎么", "如何", "怎样", "在哪", "哪里", "哪个", "为什么", "为何",
    "能不能", "可不可以", "可以", "平台", "系统里", "系统",
)
_SUFFIXES = ("怎么办", "怎么用", "怎么弄", "在哪", "在哪里", "呢", "吗", "呀", "吧", "啊", "了")
_MIDDLE_FILLERS = ("怎么", "如何", "怎样", "请问", "一下", "麻烦")

_INTENT_WHERE = ("在哪", "哪里", "入口", "哪个菜单", "找不到", "怎么进", "路径", "位置")
_INTENT_HOW = ("怎么", "如何", "步骤", "流程", "怎样", "教我", "设置")
_INTENT_WHY = ("为什么", "失败", "报错", "看不到", "打不开", "没反应", "灰色", "灰的", "不能", "无法", "不行",
               "没显示", "没出现", "没收到", "收不到", "没推送", "没通知")
_INTENT_WHO = ("谁能用", "谁能看", "学生能用", "老师能用", "权限", "角色")
_SUBJECT_HINTS = ("什么是", "解释", "求解", "答案", "翻译", "作文", "方程", "函数", "算法", "递归", "证明", "计算")


def role_name(role: Any) -> str:
    """把后端的 0/1/2 或前端的字符串统一成 student/teacher/admin。"""
    if isinstance(role, str):
        r = role.strip().lower()
        if r in ROLE_ORDER:
            return r
        if r.isdigit():
            role = int(r)
        else:
            return "student"
    try:
        return ROLE_MAP.get(int(role), "student")
    except (TypeError, ValueError):
        return "student"


def normalize(text: str) -> str:
    """NFKC + 小写 + 去标点：全角、空格、标点都不该影响命中。"""
    if not text:
        return ""
    s = unicodedata.normalize("NFKC", str(text)).lower()
    return _PUNCT_RE.sub("", s)


def strip_fillers(text: str) -> str:
    """去掉问句外壳，只留下要匹配的名词。至少保留 2 个字，避免把"课程"削成"课"。"""
    q = normalize(text)
    # 先削问句外壳：“学生忘记密码怎么办”不能被中间的“怎么”拆成“办”
    changed = True
    while changed:
        changed = False
        for p in _PREFIXES:
            if q.startswith(p) and len(q) - len(p) >= 2:
                q = q[len(p):]
                changed = True
        for s in _SUFFIXES:
            if q.endswith(s) and len(q) - len(s) >= 2:
                q = q[: -len(s)]
                changed = True
    for f in _MIDDLE_FILLERS:
        while f in q and len(q) - len(f) >= 2:
            q = q.replace(f, "", 1)
    return q


def bigrams(text: str) -> set[str]:
    s = normalize(text)
    if len(s) <= 1:
        return {s} if s else set()
    return {s[i:i + 2] for i in range(len(s) - 1)}


def _dice(a: set[str], b: set[str]) -> float:
    if not a or not b:
        return 0.0
    return 2 * len(a & b) / (len(a) + len(b))


def _phrase_score(q: str, terms: Iterable[str]) -> float:
    """查询与某个词条的贴合度：完全相等 1.0，包含关系按长度比开方衰减。"""
    best = 0.0
    for raw in terms:
        t = normalize(raw)
        if not t:
            continue
        if t == q:
            s = 1.0
        elif t in q:
            # 长问句里包含短别名（“怎么看学生的错题”）也要有足够权重
            s = 0.55 + 0.45 * math.sqrt(len(t) / max(1, len(q)))
        elif len(q) >= 2 and q in t:
            s = 0.55 + 0.45 * math.sqrt(len(q) / max(1, len(t)))
        else:
            continue
        best = max(best, s)
    return best


def detect_intent(text: str) -> str:
    raw = normalize(text)
    if any(k in raw for k in _INTENT_WHO):
        return "who"
    if any(k in raw for k in _INTENT_WHY):
        return "why_not"
    if any(k in raw for k in _INTENT_WHERE):
        return "where"
    if any(k in raw for k in _INTENT_HOW):
        return "how"
    return "what"


def looks_like_subject(question: str) -> bool:
    raw = normalize(question)
    return any(k in raw for k in _SUBJECT_HINTS)


def _split_frontmatter(text: str) -> tuple[dict[str, Any], str]:
    if not text.startswith("---"):
        return {}, text
    parts = text.split("---", 2)
    if len(parts) < 3:
        return {}, text
    meta: dict[str, Any] = {}
    for line in parts[1].splitlines():
        if ":" not in line:
            continue
        k, v = line.split(":", 1)
        k, v = k.strip(), v.strip().strip('"').strip("'")
        if v.startswith("[") and v.endswith("]"):
            meta[k] = [x.strip().strip('"').strip("'") for x in v[1:-1].split(",") if x.strip()]
        else:
            meta[k] = v
    return meta, parts[2].strip()


def _parse_doc(path: Path) -> dict[str, Any] | None:
    text = path.read_text(encoding="utf-8")
    meta, body = _split_frontmatter(text)
    title = str(meta.get("title") or "").strip()
    if not title:
        for line in body.splitlines():
            if line.startswith("# "):
                title = line[2:].strip()
                break
    if not title:
        return None

    lead = ""
    steps: list[str] = []
    checks: list[str] = []
    for line in body.splitlines():
        s = line.strip()
        if not s or s.startswith("#"):
            continue
        if s.startswith("**") and "**" in s[2:]:
            rest = s.split("**", 2)[-1].lstrip("：: ")
            if rest and not lead:
                lead = rest
            continue
        m = re.match(r"^\d+[.、]\s*(.+)$", s)
        if m:
            steps.append(m.group(1).strip())
            continue
        if s.startswith("- "):
            checks.append(s[2:].strip())

    roles = meta.get("roles") or []
    if isinstance(roles, str):
        roles = [roles]
    aliases = meta.get("aliases") or []
    if isinstance(aliases, str):
        aliases = [x.strip() for x in aliases.split(",") if x.strip()]
    return {
        "id": str(meta.get("id") or path.stem),
        "feature": str(meta.get("feature") or ""),
        "type": str(meta.get("type") or "task"),
        "roles": [str(r).strip() for r in roles if str(r).strip()],
        "title": title,
        "aliases": [str(x).strip() for x in aliases if str(x).strip()],
        "lead": lead,
        "steps": steps,
        "checks": checks,
        "body": body,
        "version": str(meta.get("version") or ""),
        "updated": str(meta.get("updated") or ""),
        "owner": str(meta.get("owner") or ""),
        "file": path.name,
    }


class GuideIndex:
    _instance: "GuideIndex | None" = None
    _instance_lock = threading.Lock()

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._stamp: tuple[float, float, float] = (0.0, 0.0, 0.0)
        self.features: list[dict[str, Any]] = []
        self.all_features: dict[str, dict[str, Any]] = {}
        self.docs: list[dict[str, Any]] = []
        self.syn_groups: list[list[str]] = []
        self.loaded_at = 0.0
        self._last_check = 0.0
        self.load()

    @classmethod
    def get(cls) -> "GuideIndex":
        if cls._instance is None:
            with cls._instance_lock:
                if cls._instance is None:
                    cls._instance = cls()
        return cls._instance

    # ── 加载 ──
    def _stamps(self) -> tuple[float, float, float]:
        def m(p: Path) -> float:
            try:
                return p.stat().st_mtime
            except OSError:
                return 0.0
        docs_m = max((m(p) for p in DOCS_DIR.glob("*.md")), default=0.0) if DOCS_DIR.exists() else 0.0
        return (m(CATALOG_FILE), m(SYNONYMS_FILE), docs_m)

    def load(self) -> None:
        with self._lock:
            catalog = json.loads(CATALOG_FILE.read_text(encoding="utf-8"))
            raw_features = catalog.get("features", [])
            self.all_features = {f["id"]: f for f in raw_features}
            for f in raw_features:
                f["level"] = len(self.ancestors(f)) + 1
                f.setdefault("route", str(f.get("path") or "").split("?")[0])
            for f in raw_features:
                if not f.get("group"):
                    parent = self.parent_of(f)
                    f["group"] = parent.get("group", "") if parent else ""
            self.features = [f for f in raw_features if not f.get("hidden")]

            syn = json.loads(SYNONYMS_FILE.read_text(encoding="utf-8")) if SYNONYMS_FILE.exists() else {}
            self.syn_groups = [list(g) for g in syn.get("groups", []) if g]

            docs: list[dict[str, Any]] = []
            if DOCS_DIR.exists():
                for p in sorted(DOCS_DIR.glob("*.md")):
                    try:
                        d = _parse_doc(p)
                    except Exception:  # noqa: BLE001 - 单篇坏文件不该拖垮整个向导
                        continue
                    if d:
                        docs.append(d)
            self.docs = docs
            self._stamp = self._stamps()
            self.loaded_at = time.time()
            self._last_check = self.loaded_at

    def refresh_if_needed(self) -> None:
        # 每次请求都 stat 30+ 个文件在 Windows 上并不便宜，2 秒内复用上次判断
        now = time.time()
        if now - self._last_check < 2.0:
            return
        self._last_check = now
        if self._stamps() != self._stamp:
            self.load()

    # ── 查询辅助 ──
    def expand(self, text: str) -> str:
        """同义词扩展：查询命中组内任一词，就把整组词接到查询后面一起参与二元组匹配。"""
        raw = normalize(text)
        extra: list[str] = []
        for group in self.syn_groups:
            if any(normalize(w) in raw for w in group):
                extra.extend(w for w in group if normalize(w) not in raw)
        return raw + (" " + " ".join(extra) if extra else "")

    # ── 层级：支持二级、三级与任意下级 ──
    def parent_of(self, feature: dict[str, Any]) -> dict[str, Any] | None:
        pid = feature.get("parent")
        return self.all_features.get(str(pid)) if pid else None

    def ancestors(self, feature: dict[str, Any]) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        seen: set[str] = set()
        cur = feature
        while True:
            pid = cur.get("parent")
            if not pid or pid in seen:
                break
            seen.add(str(pid))
            parent = self.all_features.get(str(pid))
            if not parent:
                break
            out.append(parent)
            cur = parent
        return list(reversed(out))

    def children_of(self, feature_id: str, role: str | None = None) -> list[dict[str, Any]]:
        out = [f for f in self.features if str(f.get("parent") or "") == feature_id]
        if role:
            out = [f for f in out if role in self.effective_roles(f)]
        return sorted(out, key=lambda x: (int(x.get("order") or 999), str(x.get("title") or "")))

    def effective_roles(self, feature: dict[str, Any]) -> list[str]:
        """子功能角色 = 自身角色 ∩ 所有祖先角色；自身为空则继承。"""
        roles = set(feature.get("roles") or [])
        for a in self.ancestors(feature):
            ar = set(a.get("roles") or [])
            if ar:
                roles = (roles & ar) if roles else ar
        return sorted(roles)

    def breadcrumb(self, feature: dict[str, Any], role: str) -> list[str]:
        out: list[str] = []
        for node in [*self.ancestors(feature), feature]:
            title = node.get("title_student") if role == "student" and node.get("title_student") else node.get("title", "")
            if title:
                out.append(str(title))
        return out

    def visible(self, role: str) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for f in self.features:
            if role not in self.effective_roles(f):
                continue
            if any(a.get("hidden") for a in self.ancestors(f)):
                continue
            out.append(f)
        return out

    def find_by_path(self, path: str, role: str | None = None) -> dict[str, Any] | None:
        if not path:
            return None
        full = path.rstrip("/") or "/"
        base = full.split("?")[0].rstrip("/") or "/"
        # 1) 精确匹配（含 ?tab= 深链），保证“本页”能落到具体子功能
        for f in self.features:
            fp = str(f.get("path") or "").rstrip("/") or "/"
            if fp == full:
                if role and role not in self.effective_roles(f):
                    continue
                return f
        # 2) 基础路由最长前缀；同长度取层级更深的
        best: dict[str, Any] | None = None
        best_len = -1
        for f in self.features:
            route = str(f.get("route") or f.get("path") or "").split("?")[0].rstrip("/") or "/"
            if ":" in route:
                continue
            if base == route or (route != "/" and base.startswith(route + "/")):
                if role and role not in self.effective_roles(f):
                    continue
                if len(route) > best_len or (len(route) == best_len and int(f.get("level") or 1) > int((best or {}).get("level") or 1)):
                    best, best_len = f, len(route)
        return best

    def aliases_for(self, feature: dict[str, Any], role: str) -> list[str]:
        """同一功能在不同角色下的口语不同：学生“交作业”，教师“批改/催交”。"""
        key = "aliases_student" if role == "student" else "aliases_staff"
        aliases = feature.get(key)
        if aliases:
            return [str(x) for x in aliases]
        return [str(x) for x in (feature.get("aliases") or [])]

    def menu_for(self, feature: dict[str, Any], role: str) -> list[str]:
        if role == "student":
            mp = feature.get("menu_path_student") or []
            if mp:
                return list(mp)
        mp = feature.get("menu_path") or []
        if mp:
            return list(mp)
        return self.breadcrumb(feature, role)

    # ── 打分 ──
    def _feature_score(self, q: str, qb: set[str], feature: dict[str, Any],
                       role: str, path: str | None, intent: str) -> float:
        aliases = self.aliases_for(feature, role)
        terms = [feature.get("title", ""), *aliases]
        phrase = _phrase_score(q, terms)
        keywords = feature.get("keywords") or []
        kw_hits = sum(1 for k in keywords if normalize(k) and normalize(k) in q)
        kw = min(1.0, kw_hits / 2.0)
        text = " ".join([feature.get("title", ""), *aliases,
                         *keywords, feature.get("summary", "")])
        dice = _dice(qb, bigrams(text))

        ctx = 0.0
        route = str(feature.get("route") or feature.get("path") or "").split("?")[0].rstrip("/")
        if path and route and ":" not in route and (path.split("?")[0] == route or path.startswith(route + "/")):
            ctx += 0.06
        if role in self.effective_roles(feature):
            ctx += 0.02
        level = int(feature.get("level") or 1)
        if level > 1 and phrase >= 0.40:
            ctx += min(0.04, 0.02 * (level - 1))
            parent = self.parent_of(feature)
            if parent and any(normalize(x) and normalize(x) in q for x in [parent.get("title", ""), *parent.get("aliases", [])]):
                ctx += 0.05  # “资源中心 文件中心”这种父子同现，优先落到子功能
        if intent == "where" and self.menu_for(feature, role):
            ctx += 0.04
        if intent == "who":
            ctx += 0.03

        return 0.60 * phrase + 0.14 * kw + 0.16 * dice + ctx

    def _doc_score(self, q: str, qb: set[str], doc: dict[str, Any],
                   role: str, path: str | None, intent: str) -> float:
        feature = self.all_features.get(doc.get("feature") or "") or {}
        fscore = self._feature_score(q, qb, feature, role, path, intent) if feature else 0.0
        terms = [doc.get("title", ""), *doc.get("aliases", [])]
        phrase = 0.6 * _phrase_score(q, terms) + 0.4 * _phrase_score(q, [doc.get("lead", "")])
        head_text = " ".join([doc.get("title", ""), doc.get("lead", ""), *doc.get("aliases", [])])
        head_cover = (len(qb & bigrams(head_text)) / max(1, len(qb))) if qb else 0.0
        body_cover = (len(qb & bigrams(doc.get("body", ""))) / max(1, len(qb))) if qb else 0.0
        head = 0.5 * phrase + 0.5 * head_cover
        dtype = doc.get("type")
        type_ok = ((intent == "why_not" and dtype in ("troubleshooting", "task"))
                   or (intent in ("how", "where") and dtype in ("task", "concept"))
                   or (intent == "what" and dtype in ("concept", "task")))
        return (0.50 * head + 0.20 * fscore + 0.18 * body_cover
                + (0.12 if type_ok else 0.0))

    def search(self, question: str, role: str, path: str | None = None, limit: int = 5) -> dict[str, Any]:
        self.refresh_if_needed()
        q = strip_fillers(question)
        q_raw = normalize(question)
        if not q and not q_raw:
            return {"query": q, "intent": "what", "features": [], "docs": []}
        # 同时用“去问句外壳”和“原句”打分：前者擅长“点名在哪”，后者擅长“课件在哪”这类本身就像标题的问法
        variants = [q] if (not q_raw or q_raw == q) else [q, q_raw]
        intent = detect_intent(question)

        feats: list[tuple[float, dict[str, Any]]] = []
        for f in self.visible(role):
            s = max(self._feature_score(v, bigrams(self.expand(v)), f, role, path, intent) for v in variants)
            if s > 0:
                feats.append((s, f))
        feats.sort(key=lambda x: (x[0], int(x[1].get('level') or 1)), reverse=True)

        docs: list[tuple[float, dict[str, Any]]] = []
        for d in self.docs:
            if d.get("roles") and role not in d["roles"]:
                continue
            s = max(self._doc_score(v, bigrams(v), d, role, path, intent) for v in variants)
            if s > 0:
                docs.append((s, d))
        docs.sort(key=lambda x: x[0], reverse=True)

        return {"query": q, "intent": intent, "features": feats[:limit], "docs": docs[:limit]}

    # ── 答案组装 ──
    def _feature_payload(self, f: dict[str, Any], role: str, locale: str) -> dict[str, Any]:
        title = f.get("title_en") if locale.startswith("en") and f.get("title_en") else f.get("title", "")
        if role == "student" and f.get("title_student"):
            title = f["title_student"]
        menu = self.menu_for(f, role)
        return {
            "id": f["id"],
            "title": title,
            "path": f.get("path", ""),
            "route": f.get("route", ""),
            "group": f.get("group", ""),
            "menu_path": menu,
            "breadcrumb": self.breadcrumb(f, role),
            "roles": self.effective_roles(f),
            "summary": f.get("summary", ""),
            "parent": f.get("parent", ""),
            "level": int(f.get("level") or 1),
            "ui_text": f.get("ui_text", ""),
            "order": f.get("order", 999),
        }

    def _followups(self, feature_id: str, role: str, exclude_doc: str = "") -> list[dict[str, str]]:
        out: list[dict[str, str]] = []
        feature = self.all_features.get(feature_id) or {}
        parent = self.parent_of(feature) if feature else None
        if parent:
            for c in self.children_of(parent["id"], role):
                if c["id"] == feature_id:
                    continue
                out.append({"title": c["title"], "question": c["title"]})
                if len(out) >= 3:
                    return out
        for c in self.children_of(feature_id, role):
            out.append({"title": c["title"], "question": c["title"]})
            if len(out) >= 3:
                return out
        for d in self.docs:
            if d.get("id") == exclude_doc or d.get("feature") != feature_id:
                continue
            if d.get("roles") and role not in d["roles"]:
                continue
            out.append({"title": d["title"], "question": d["title"]})
            if len(out) >= 2:
                break
        group = feature.get("group")
        for f in self.visible(role):
            if f["id"] == feature_id or f.get("group") != group:
                continue
            if any(x["title"] == f["title"] for x in out):
                continue
            out.append({"title": f["title"], "question": f["title"]})
            if len(out) >= 3:
                break
        return out

    def answer(self, question: str, role: Any, path: str | None = None, locale: str = "zh-CN") -> dict[str, Any]:
        role = role_name(role)
        locale = (locale or "zh-CN").lower()
        res = self.search(question, role, path)
        feats: list[tuple[float, dict[str, Any]]] = res["features"]
        docs: list[tuple[float, dict[str, Any]]] = res["docs"]
        intent = res["intent"]

        top_fs, top_f = (feats[0] if feats else (0.0, {}))
        top_ds, top_d = (docs[0] if docs else (0.0, {}))
        is_en = locale.startswith("en")

        # 1) 故障/步骤类问题，优先给指南正文；纯名词则优先目录入口
        raw_q = normalize(question)
        title_strong = bool(top_d) and len(raw_q) >= 4 and _phrase_score(raw_q, [top_d.get("title", ""), *top_d.get("aliases", [])]) >= 0.80
        if intent in ("why_not", "how"):
            # “怎么…”本来就是指南的主场，允许正文比目录低一点也优先给步骤
            doc_ok = bool(top_d) and top_ds >= 0.46 and top_ds >= top_fs - 0.15
        elif intent == "where":
            # “在哪”只有正文标题强命中时才给正文（“考试在哪”仍回目录）
            doc_ok = bool(top_d) and top_ds >= 0.46 and title_strong and top_ds >= top_fs - 0.05
        elif intent == "what":
            # 裸名词（“考试”“作业”）不给正文，避免“考试”答成“怎么参加考试”
            doc_ok = bool(top_d) and top_ds >= 0.50 and title_strong and top_ds >= top_fs + 0.02
        else:
            doc_ok = False
        if doc_ok:
            feature = self.all_features.get(top_d.get("feature") or "") or {}
            steps = list(top_d.get("steps") or [])
            lead = top_d.get("lead", "")
            if not steps and feature:
                steps = self._menu_steps(feature, role, is_en)
            action = None
            target = feature.get("path")
            if target and ":" not in str(target):
                action = {"type": "navigate", "to": target, "ui_text": feature.get("ui_text", "")}
            return {
                "mode": "doc",
                "title": top_d["title"],
                "lead": lead,
                "steps": steps,
                "checks": list(top_d.get("checks") or []),
                "features": [self._feature_payload(feature, role, locale)] if feature else [],
                "action": action,
                "followups": self._followups(feature.get("id", ""), role, top_d["id"]) if feature else [],
                "sources": [{"id": top_d["id"], "title": top_d["title"], "updated": top_d.get("updated", "")}],
                "confidence": round(min(0.99, top_ds), 2),
                "engine": "local",
                "lang": "zh" if not is_en else "zh",
                "intent": intent,
            }

        # 2) 功能类问题：给菜单路径 + 一句话
        if top_f and top_fs >= 0.44:
            menu = self.menu_for(top_f, role)
            payload = self._feature_payload(top_f, role, locale)
            if menu:
                lead = f"「{payload['title']}」在「{' → '.join(menu)}」。" + str(top_f.get("summary") or "")
            else:
                lead = f"「{payload['title']}」：{top_f.get('summary', '')}"
            checks = []
            if top_f.get("prerequisites"):
                checks = [f"前置：{x}" for x in top_f["prerequisites"]]
            return {
                "mode": "catalog",
                "title": payload["title"],
                "lead": lead,
                "steps": self._menu_steps(top_f, role, is_en),
                "checks": checks,
                "features": [payload],
                "action": ({"type": "navigate", "to": top_f["path"], "ui_text": top_f.get("ui_text", "")}
                           if ":" not in str(top_f["path"]) else None),
                "followups": self._followups(top_f["id"], role),
                "sources": [{"id": top_f["id"], "title": payload["title"], "updated": ""}],
                "confidence": round(min(0.99, top_fs), 2),
                "engine": "local",
                "lang": "en" if is_en else "zh",
                "intent": intent,
            }

        # 3) 学科问题：不硬答，交给 AI 学伴/知识问答
        if looks_like_subject(question):
            return {
                "mode": "handoff",
                "title": "这更像是学科问题",
                "lead": "平台向导只负责“功能在哪、怎么用”。这个问题交给 AI 学伴或知识问答更合适。",
                "steps": [],
                "checks": [],
                "features": [],
                "action": {"type": "prefill", "to": "/chat", "q": question},
                "followups": [],
                "sources": [],
                "confidence": 0.2,
                "engine": "local",
                "lang": "zh",
                "intent": intent,
            }

        # 4) 没命中：先判断是“真没有”还是“当前角色没权限”
        reason = "no_match"
        try:
            q = res.get("query", "")
            qb = bigrams(self.expand(q))
            for f in self.all_features.values():
                if f.get("hidden"):
                    continue
                if self._feature_score(q, qb, f, "admin", path, intent) >= 0.44:
                    reason = "permission"
                    break
        except Exception:  # noqa: BLE001
            reason = "no_match"

        suggestions = [
            self._feature_payload(f, role, locale)
            for s, f in feats[:3] if s >= 0.2
        ]
        lead = "没有找到对应的功能。可以换一种说法，或从下面的常用入口里找。"
        if suggestions:
            lead = "没有完全匹配，但可能是这些功能："
        return {
            "mode": "none",
            "title": "换个说法试试",
            "lead": lead,
            "steps": [],
            "checks": [],
            "features": suggestions,
            "action": None,
            "followups": [],
            "sources": [],
            "confidence": round(min(0.99, top_fs), 2) if top_fs else 0.0,
            "engine": "local",
            "lang": "zh",
            "intent": intent,
            "reason": reason,
        }

    def _menu_steps(self, feature: dict[str, Any], role: str, is_en: bool = False) -> list[str]:
        menu = self.menu_for(feature, role)
        if menu:
            return ["左侧菜单 → " + " → ".join(f"「{x}」" for x in menu)]
        return []

    def catalog(self, role: Any) -> dict[str, Any]:
        self.refresh_if_needed()
        role = role_name(role)
        items = []
        for f in self.visible(role):
            title = f.get("title", "")
            if role == "student" and f.get("title_student"):
                title = f["title_student"]
            items.append({
                "id": f["id"],
                "path": f["path"],
                "route": f.get("route", ""),
                "title": title,
                "title_en": f.get("title_en", ""),
                "group": f.get("group", ""),
                "menu_path": self.menu_for(f, role),
                "breadcrumb": self.breadcrumb(f, role),
                "summary": f.get("summary", ""),
                "aliases": self.aliases_for(f, role),
                "parent": f.get("parent", ""),
                "level": int(f.get("level") or 1),
                "ui_text": f.get("ui_text", ""),
                "order": f.get("order", 999),
                "mobile": bool(f.get("mobile")),
            })
        return {"version": 1, "role": role, "features": items, "count": len(items)}


def get_index() -> GuideIndex:
    return GuideIndex.get()