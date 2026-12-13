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
from collections import Counter
from pathlib import Path
from typing import Any, Iterable

GUIDE_DIR = Path(__file__).resolve().parent / "guide"
CATALOG_FILE = GUIDE_DIR / "catalog.json"
SYNONYMS_FILE = GUIDE_DIR / "synonyms.json"
USAGE_FILE = GUIDE_DIR / "usage.json"
DOCS_DIR = GUIDE_DIR / "guides"

ROLE_MAP = {0: "admin", 1: "teacher", 2: "student"}
ROLE_ORDER = {"student": 0, "teacher": 1, "admin": 2}

_PUNCT_RE = re.compile(r"[\s，。！？、；：\"'“”‘’（）()【】\[\]《》<>!?,.;:—\-_/\\|+*=~`…·]+")
_PREFIXES = (
    "请问", "麻烦", "帮我", "帮忙", "我想", "我要", "想知道", "问一下",
    "你好", "您好", "嗨", "谢谢", "多谢", "感谢",
    "怎么", "如何", "怎样", "在哪", "哪里", "哪个", "为什么", "为何",
    "能不能", "可不可以", "可以", "平台", "系统里", "系统",
)
_SUFFIXES = ("怎么办", "怎么用", "怎么弄", "在哪", "在哪里", "呢", "吗", "呀", "吧", "啊", "了")
_MIDDLE_FILLERS = ("怎么", "如何", "怎样", "请问", "一下", "麻烦")

_INTENT_WHERE = ("在哪", "哪里", "入口", "哪个菜单", "找不到", "怎么进", "怎么打开", "路径", "位置", "菜单")
_INTENT_HOW = ("怎么", "如何", "步骤", "流程", "怎样", "教我", "设置", "怎么用", "如何使用", "操作")
_INTENT_WHY = ("为什么", "失败", "报错", "看不到", "打不开", "进不去", "没反应", "灰色", "灰的", "不能", "无法", "不行",
               "没显示", "没出现", "没收到", "收不到", "没推送", "没通知", "提交不了", "上传不了", "下载不了",
               "交不上", "登不上", "登录不了")
_INTENT_WHO = ("谁能用", "谁能看", "学生能用", "老师能用", "权限", "角色", "管理员功能")
_SUBJECT_HINTS = ("什么是", "解释", "求解", "答案", "翻译", "作文", "方程", "函数", "算法", "递归", "证明", "计算")

ROLE_LABEL = {"student": "学生", "teacher": "教师", "admin": "管理员"}
ROLE_EXAMPLES = {
    "student": ["考试在哪", "怎么交作业", "怎么看成绩", "错题本怎么用", "积分怎么获得", "课表在哪"],
    "teacher": ["怎么组卷", "怎么发布考试", "怎么批改作业", "怎么导入学生", "怎么点名", "怎么看班级学情"],
    "admin": ["怎么新增用户", "怎么备份数据", "怎么升级系统", "怎么配置AI模型", "怎么查看日志", "怎么发布公告"],
}
_GREETINGS = ("你好", "您好", "hi", "hello", "嗨", "在吗", "有人吗", "小k", "小k在吗")
_THANKS = ("谢谢", "多谢", "感谢", "thanks", "thankyou")
_CAPABILITY = ("你能做什么", "你会什么", "能干什么", "有什么用", "怎么用你", "怎么使用你", "帮助", "help", "功能说明")
_OUT_OF_SCOPE = {
    "请假": ("平台没有请假功能", "平台目前没有请假流程，请假请联系班主任或学校管理员；平台内可以在「系统公告」查看学校通知。", ["announcements"]),
    "请假条": ("平台没有请假功能", "平台目前没有请假流程，请假请联系班主任或学校管理员。", ["announcements"]),
    "换头像": ("头像不支持自定义", "平台头像由称号/等级自动生成，暂不支持上传；可以在「积分中心」查看称号和等级。", ["score"]),
    "课表": ("平台没有独立课表", "课程安排看「课堂清单」和「课程导学」；全校作息表以学校通知为准。", ["lesson-list", "curriculum"]),
    "课程表": ("平台没有独立课表", "课程安排看「课堂清单」和「课程导学」；全校作息表以学校通知为准。", ["lesson-list", "curriculum"]),
    "作息表": ("平台没有独立课表", "课程安排看「课堂清单」和「课程导学」；全校作息表以学校通知为准。", ["lesson-list", "curriculum"]),
}
_GRADE_WORDS = ("小学", "初中", "高中", "一年级", "二年级", "三年级", "四年级", "五年级", "六年级",
                "初一", "初二", "初三", "高一", "高二", "高三")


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


def bigram_counts(text: str) -> Counter:
    return Counter(bigrams(text))


def build_idf(texts: list[str]) -> tuple[dict[str, float], float]:
    """按二元组统计 IDF；语料很小，启动时重建即可。"""
    n = len(texts)
    if n == 0:
        return {}, 1.0
    df: dict[str, int] = {}
    lengths: list[int] = []
    for text in texts:
        norm = normalize(text)
        lengths.append(max(1, len(norm)))
        for term in set(bigrams(text)):
            df[term] = df.get(term, 0) + 1
    idf = {term: math.log(1.0 + (n - cnt + 0.5) / (cnt + 0.5)) for term, cnt in df.items()}
    return idf, sum(lengths) / n


def bm25_norm(q: str, text: str, idf: dict[str, float], avgdl: float) -> float:
    """BM25 按查询词的理论满分归一化到 0–1，便于和其它信号加权。"""
    q_terms = list(bigrams(q))
    if not q_terms or not text:
        return 0.0
    counts = bigram_counts(text)
    dl = max(1, len(normalize(text)))
    denom = sum(idf.get(t, 0.0) for t in q_terms)
    if denom <= 0:
        return 0.0
    k1, b = 1.2, 0.75
    score = 0.0
    for term in q_terms:
        tf = counts.get(term, 0)
        if not tf:
            continue
        score += idf.get(term, 0.0) * tf * (k1 + 1) / (
            tf + k1 * (1 - b + b * dl / max(avgdl, 1.0))
        )
    return min(1.0, score / denom)


def _same(a: str, b: str) -> bool:
    return normalize(a) == normalize(b)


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
        self._stamp: tuple[float, float, float, float] = (0.0, 0.0, 0.0, 0.0)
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
    def _stamps(self) -> tuple[float, float, float, float]:
        def m(p: Path) -> float:
            try:
                return p.stat().st_mtime
            except OSError:
                return 0.0
        docs_m = max((m(p) for p in DOCS_DIR.glob("*.md")), default=0.0) if DOCS_DIR.exists() else 0.0
        return (m(CATALOG_FILE), m(SYNONYMS_FILE), m(USAGE_FILE), docs_m)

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

            # 用法补充：不把 107 条目录逐个改胖，单独维护 usage.json，
            # 加载时合并进 feature，目录/检索/前端拿到的都是同一份。
            usage: dict[str, Any] = {}
            if USAGE_FILE.exists():
                try:
                    usage = json.loads(USAGE_FILE.read_text(encoding="utf-8"))
                except Exception:  # noqa: BLE001 - 补充文件坏掉不应拖垮向导
                    usage = {}
            for f in raw_features:
                extra = usage.get(f.get("id", "")) or {}
                if not isinstance(extra, dict):
                    continue
                if extra.get("usage"):
                    f["usage"] = str(extra["usage"])
                if extra.get("actions"):
                    f["actions"] = list(extra["actions"])
                if extra.get("actions_student"):
                    f["actions_student"] = list(extra["actions_student"])
                if extra.get("actions_staff"):
                    f["actions_staff"] = list(extra["actions_staff"])
                if extra.get("requires"):
                    f["requires"] = list(extra["requires"])
                if extra.get("keywords"):
                    f["keywords"] = list(dict.fromkeys([*(f.get("keywords") or []), *extra["keywords"]]))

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
            self._feature_idf, self._feature_avgdl = build_idf([self._feature_text(f) for f in self.features])
            self._doc_idf, self._doc_avgdl = build_idf([self._doc_text(d) for d in self.docs])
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
    def _feature_text(self, feature: dict[str, Any]) -> str:
        aliases = [*(feature.get("aliases") or []),
                   *(feature.get("aliases_student") or []),
                   *(feature.get("aliases_staff") or [])]
        return " ".join([feature.get("title", ""), *aliases,
                         *(feature.get("keywords") or []), feature.get("summary", ""),
                         *(feature.get("menu_path") or []), *(feature.get("menu_path_student") or [])])

    def _doc_text(self, doc: dict[str, Any]) -> str:
        return " ".join([doc.get("title", ""), doc.get("lead", ""),
                         *(doc.get("aliases") or []), doc.get("body", "")])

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
        bm = bm25_norm(q, self._feature_text(feature), self._feature_idf, self._feature_avgdl)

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
        # 标题/别名完全命中时优先父功能本身，避免“题库在哪”被“题库分析”抢走
        if phrase >= 0.995:
            ctx += 0.10

        return 0.48 * phrase + 0.12 * kw + 0.12 * dice + 0.22 * bm + ctx

    def _doc_score(self, q: str, qb: set[str], doc: dict[str, Any],
                   role: str, path: str | None, intent: str) -> float:
        feature = self.all_features.get(doc.get("feature") or "") or {}
        fscore = self._feature_score(q, qb, feature, role, path, intent) if feature else 0.0
        terms = [doc.get("title", ""), *doc.get("aliases", [])]
        title_hit = _phrase_score(q, terms)
        phrase = 0.6 * title_hit + 0.4 * _phrase_score(q, [doc.get("lead", "")])
        head_text = " ".join([doc.get("title", ""), doc.get("lead", ""), *doc.get("aliases", [])])
        head_cover = (len(qb & bigrams(head_text)) / max(1, len(qb))) if qb else 0.0
        body_cover = (len(qb & bigrams(doc.get("body", ""))) / max(1, len(qb))) if qb else 0.0
        head = 0.5 * phrase + 0.5 * head_cover
        head_bm = bm25_norm(q, head_text, self._doc_idf, self._doc_avgdl)
        body_bm = bm25_norm(q, self._doc_text(doc), self._doc_idf, self._doc_avgdl)
        # 标题完全不沾边、正文也只是零散命中时，不要靠“怎么/用户”这种常用词蹭分
        if title_hit <= 0 and body_cover < 0.55 and body_bm < 0.35:
            return 0.0
        dtype = doc.get("type")
        type_ok = ((intent == "why_not" and dtype in ("troubleshooting", "task"))
                   or (intent in ("how", "where") and dtype in ("task", "concept"))
                   or (intent == "what" and dtype in ("concept", "task")))
        return (0.36 * head + 0.16 * fscore + 0.12 * body_cover
                + 0.22 * head_bm + 0.10 * body_bm
                + (0.10 if type_ok else 0.0))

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

    # ── 轻量语义：问候、能力介绍、范围外、权限 ──
    def _examples(self, role: str) -> list[dict[str, str]]:
        return [{"title": q, "question": q} for q in ROLE_EXAMPLES.get(role, ROLE_EXAMPLES["student"])]

    def _smalltalk_answer(self, question: str, role: str, locale: str) -> dict[str, Any] | None:
        raw = normalize(question)
        if not raw:
            return None
        is_en = locale.startswith("en")
        if (raw in _GREETINGS or (len(raw) <= 4 and any(g in raw for g in _GREETINGS))):
            return {
                "mode": "smalltalk",
                "title": "我是小K",
                "lead": "平台里的向导：帮你找功能、讲步骤，也能排查“看不到 / 打不开 / 按钮灰”这类问题。",
                "steps": ["直接输入问题，例如：考试在哪、怎么交作业、怎么组卷", "按 Ctrl+K 随时打开我", "答案里的「带我去」可以直接跳到对应页面"],
                "checks": [],
                "features": [],
                "action": None,
                "followups": self._examples(role),
                "sources": [],
                "confidence": 1.0,
                "engine": "local",
                "lang": "en" if is_en else "zh",
                "intent": "smalltalk",
            }
        if any(t in raw for t in _THANKS) and len(raw) <= 4:
            return {
                "mode": "smalltalk",
                "title": "不客气",
                "lead": "还有问题可以直接问；如果是平台没有的功能，也可以点反馈告诉管理员。",
                "steps": [], "checks": [], "features": [], "action": None,
                "followups": self._examples(role)[:3], "sources": [],
                "confidence": 1.0, "engine": "local", "lang": "en" if is_en else "zh",
                "intent": "smalltalk",
            }
        if any(c in raw for c in _CAPABILITY):
            return {
                "mode": "smalltalk",
                "title": "我能帮你做什么",
                "lead": "找功能入口、讲操作步骤、排查常见问题；不会替你编平台里没有的路径。",
                "steps": ["找入口：考试在哪、作业中心怎么进", "学用法：怎么组卷、怎么备份数据", "排故障：按钮为什么灰、学生看不到考试", "不确定时：说清楚你要完成什么事，我给你最接近的入口"],
                "checks": [], "features": [], "action": None,
                "followups": self._examples(role), "sources": [],
                "confidence": 1.0, "engine": "local", "lang": "en" if is_en else "zh",
                "intent": "smalltalk",
            }
        return None

    def _out_of_scope_answer(self, question: str, role: str, locale: str) -> dict[str, Any] | None:
        raw = normalize(question)
        if not raw:
            return None
        is_en = locale.startswith("en")
        for key in sorted(_OUT_OF_SCOPE, key=len, reverse=True):
            if key in raw:
                title, lead, fids = _OUT_OF_SCOPE[key]
                feats = [
                    self._feature_payload(self.all_features[fid], role, locale)
                    for fid in fids
                    if fid in self.all_features and role in self.effective_roles(self.all_features[fid])
                ]
                return {
                    "mode": "out_of_scope",
                    "title": title,
                    "lead": lead,
                    "steps": [], "checks": [], "features": feats, "action": None,
                    "followups": self._examples(role)[:3], "sources": [],
                    "confidence": 0.6, "engine": "local", "lang": "en" if is_en else "zh",
                    "intent": "out_of_scope", "reason": "out_of_scope",
                }
        if raw in _GRADE_WORDS:
            feats = [
                self._feature_payload(self.all_features[fid], role, locale)
                for fid in ("curriculum", "analytics", "exam")
                if fid in self.all_features and role in self.effective_roles(self.all_features[fid])
            ]
            return {
                "mode": "out_of_scope",
                "title": "这是一个年级词",
                "lead": "我猜你想找课程或学情。可以在问题里加上要做的动作，例如「二年级课程在哪」「怎么查看班级学情」。",
                "steps": [], "checks": [], "features": feats, "action": None,
                "followups": self._examples(role)[:3], "sources": [],
                "confidence": 0.5, "engine": "local", "lang": "en" if is_en else "zh",
                "intent": "out_of_scope", "reason": "grade_word",
            }
        return None

    def _permission_match(self, question: str, role: str, path: str | None, intent: str) -> tuple[float, dict[str, Any]] | None:
        """找出“其实存在、但当前角色没权限”的功能；用于给出解释而不是“换个说法”。"""
        q = strip_fillers(question)
        q_raw = normalize(question)
        variants = [q] if (not q_raw or q_raw == q) else [q, q_raw]
        best: tuple[float, dict[str, Any]] | None = None
        for f in self.features:
            allowed = self.effective_roles(f)
            if not allowed or role in allowed:
                continue
            s = max(self._feature_score(v, bigrams(self.expand(v)), f, allowed[0], path, intent) for v in variants)
            if s >= 0.44 and (best is None or s > best[0]):
                best = (s, f)
        return best

    def suggestions(self, role: Any, path: str | None = None) -> dict[str, Any]:
        self.refresh_if_needed()
        role = role_name(role)
        page = self.find_by_path(path or "", role)
        return {
            "role": role,
            "questions": self._examples(role),
            "page": self._feature_payload(page, role, "zh-CN") if page else None,
        }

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
            "usage": f.get("usage", ""),
            "actions": self._actions_for(f, role),
            "requires": f.get("requires") or f.get("prerequisites") or [],
        }

    def _actions_for(self, f: dict[str, Any], role: str) -> list[dict[str, Any]]:
        if role == "student" and f.get("actions_student"):
            return list(f["actions_student"])
        if role != "student" and f.get("actions_staff"):
            return list(f["actions_staff"])
        return list(f.get("actions") or [])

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
        is_en = locale.startswith("en")
        res = self.search(question, role, path)
        feats: list[tuple[float, dict[str, Any]]] = res["features"]
        docs: list[tuple[float, dict[str, Any]]] = res["docs"]
        intent = res["intent"]

        top_fs, top_f = (feats[0] if feats else (0.0, {}))
        top_ds, top_d = (docs[0] if docs else (0.0, {}))

        # 0) 问候 / 感谢 / 能力介绍：不要落到“换个说法”
        small = self._smalltalk_answer(question, role, locale)
        if small:
            return small

        # 纯年级词先兜住，避免被正文里偶尔出现的“年级”蹭中
        if normalize(question) in _GRADE_WORDS:
            oos = self._out_of_scope_answer(question, role, locale)
            if oos:
                return oos

        # 0.5) 平台明确没有的功能 / 纯年级词：只在没有明显命中时接管
        if top_fs < 0.44 and top_ds < 0.46:
            oos = self._out_of_scope_answer(question, role, locale)
            if oos:
                return oos

        # 1) 故障/步骤类问题，优先给指南正文；纯名词则优先目录入口
        raw_q = normalize(question)
        title_strong = bool(top_d) and len(raw_q) >= 4 and _phrase_score(
            raw_q, [top_d.get("title", ""), *top_d.get("aliases", [])]
        ) >= 0.80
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
        top_title_hit = _phrase_score(
            raw_q, [top_d.get("title", ""), *top_d.get("aliases", [])]
        ) if top_d else 0.0
        # 标题完全不沾边时，只有目录分数也低才让正文兜底；
        # 避免“怎么看课程”被“平台里有课表吗”这类正文蹭走。
        if doc_ok and top_title_hit <= 0 and top_fs >= 0.55:
            doc_ok = False
        if doc_ok:
            feature = self.all_features.get(top_d.get("feature") or "") or {}
            steps = list(top_d.get("steps") or [])
            lead = top_d.get("lead", "")
            if not steps and feature:
                steps = self._menu_steps(feature, role, is_en)
                if feature.get("usage"):
                    steps.append(f"这一页可以：{feature['usage']}")
            checks = list(top_d.get("checks") or [])
            for x in (feature.get("requires") or feature.get("prerequisites") or []):
                item = f"前置：{x}"
                if item not in checks:
                    checks.append(item)
            action = None
            target = feature.get("path")
            # 通用说明类指南挂在首页上，但没有“去首页”这个动作意义
            if target and ":" not in str(target) and not (
                feature.get("id") == "dashboard" and top_d.get("type") == "concept"
            ):
                action = {"type": "navigate", "to": target, "ui_text": feature.get("ui_text", "")}
            return {
                "mode": "doc",
                "title": top_d["title"],
                "lead": lead,
                "steps": steps,
                "checks": checks,
                "features": [self._feature_payload(feature, role, locale)] if feature else [],
                "action": action,
                "followups": self._followups(feature.get("id", ""), role, top_d["id"]) if feature else [],
                "sources": [{"id": top_d["id"], "title": top_d["title"], "updated": top_d.get("updated", "")}],
                "confidence": round(min(0.99, top_ds), 2),
                "engine": "local",
                "lang": "zh" if not is_en else "zh",
                "intent": intent,
            }

        # 2) 权限：功能存在但当前角色没入口，先解释清楚
        perm = self._permission_match(question, role, path, intent)
        if perm and perm[0] >= 0.52 and (top_fs < 0.44 or perm[0] >= top_fs + 0.15):
            pscore, pf = perm
            ptitle = pf.get("title", "")
            allowed = self.effective_roles(pf)
            allowed_label = "、".join(ROLE_LABEL.get(x, x) for x in allowed) or "其他角色"
            notice = f"「{ptitle}」仅{allowed_label}可用；当前账号是{ROLE_LABEL.get(role, role)}。"
            alts: list[dict[str, Any]] = []
            group = pf.get("group")
            for f in self.visible(role):
                if f["id"] == pf.get("id") or f.get("group") != group:
                    continue
                alts.append(self._feature_payload(f, role, locale))
                if len(alts) >= 3:
                    break
            return {
                "mode": "permission",
                "title": f"{ptitle}（{allowed_label}功能）",
                "lead": f"这个入口不在你的菜单里。{notice}如果确实需要，请联系管理员开通或代为操作。",
                "notice": notice,
                "steps": [],
                "checks": ["需要管理员或对应角色账号才能进入；教师可在任教班级范围内处理学生问题。"],
                "features": alts,
                "action": None,
                "followups": self._examples(role)[:3],
                "sources": [],
                "confidence": round(min(0.99, pscore), 2),
                "engine": "local",
                "lang": "en" if is_en else "zh",
                "intent": intent,
                "reason": "permission",
            }

        # 3) 歧义：Top1/Top2 很接近时让用户选，不要硬猜
        if (top_fs >= 0.38 and top_fs < 0.62 and len(feats) >= 2
                and feats[1][0] >= 0.36 and (top_fs - feats[1][0]) <= 0.035):
            return {
                "mode": "clarify",
                "title": "你是指哪一个？",
                "lead": "我找到几个相近入口，点一个继续；也可以补充一句具体要做什么。",
                "steps": [],
                "checks": [],
                "features": [self._feature_payload(f, role, locale) for _, f in feats[:3]],
                "action": None,
                "followups": [],
                "sources": [],
                "confidence": round(min(0.99, top_fs), 2),
                "engine": "local",
                "lang": "en" if is_en else "zh",
                "intent": intent,
                "reason": "ambiguous",
            }

        # 4) 功能类问题：给菜单路径 + 一句话
        if top_f and top_fs >= 0.44:
            menu = self.menu_for(top_f, role)
            payload = self._feature_payload(top_f, role, locale)
            if menu:
                lead = f"「{payload['title']}」在「{' → '.join(menu)}」。" + str(top_f.get("summary") or "")
            else:
                lead = f"「{payload['title']}」：{top_f.get('summary', '')}"
            steps = self._menu_steps(top_f, role, is_en)
            if top_f.get("usage"):
                steps.append(f"这一页可以：{top_f['usage']}")
            checks = [f"前置：{x}" for x in (top_f.get("requires") or top_f.get("prerequisites") or [])]
            return {
                "mode": "catalog",
                "title": payload["title"],
                "lead": lead,
                "steps": steps,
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

        # 5) 学科问题：不硬答，交给 AI 学伴/知识问答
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

        # 6) 没命中：给最接近的候选 + 反馈入口
        reason = "no_match"
        if perm:
            reason = "permission"
        suggestions = [
            self._feature_payload(f, role, locale)
            for s, f in feats[:3] if s >= 0.2
        ]
        lead = "没有找到对应的功能。可以换一种说法，或从下面的常用入口里找；也可以点「反馈给小K」把问题发给管理员。"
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
            "followups": self._examples(role)[:3],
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
                "usage": f.get("usage", ""),
                "actions": self._actions_for(f, role),
                "requires": f.get("requires") or f.get("prerequisites") or [],
            })
        return {"version": 1, "role": role, "features": items, "count": len(items)}


def get_index() -> GuideIndex:
    return GuideIndex.get()