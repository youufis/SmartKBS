"""OpenMAIC 插件 · 知识库素材桥（检索 → 教材参考资料包 → 云端素材）

为什么走素材而不是塞进 requirement：上游 /api/generate-classroom 只认两个字段
（requirement ≤2000 字、materialIds ≤5 个），而 materialIds 是"按给定顺序当源文档"
的唯一大批量知识通道；把检索要点压进需求文案，既挤掉老师自己的话，又容易被云端
当成需求本体。实测 capabilities 的格式白名单含 markdown/text，所以一份 .md 资料包
不需要任何新接口，直接复用既有素材上传链路。

时序（关键决策）：**检索与渲染在提交时完成并落盘，上传动作推迟到 dispatch 前**。
理由：任务可能因当日额度用尽排到次日，而上游素材有 24h TTL，提交时上传拿到的
materialId 届时已失效、提交会被拒。落盘"资料包正文"比落盘"云端素材 id"稳，
而且老师预览到的正文 == 云端实际吃到的正文，零漂移，正文还留在本地归档可追溯。

失败口径：知识库任何一环出问题都不阻塞生成（额度只有 10 次/天），状态记进
kb_state 由界面标出来，云端照原需求跑。
"""
from __future__ import annotations

import datetime as _dt
import logging
import re
import time
import threading
from pathlib import Path
from typing import Any

from backend.plugins.openmaic import config as cfg

logger = logging.getLogger("smartkbs.plugins.openmaic")

# kb_state 取值（落库 + 前端据此显示标签）
READY = "ready"                  # 资料包已渲染并落盘，等 dispatch 时上传
NO_HITS = "no_hits"              # 检索没命中，按原需求生成
TIMEOUT = "timeout"              # 检索超时，按原需求生成
DISABLED = "disabled"            # 知识库整体不可用（开关关/未配置）
FAILED = "failed"                # 打包异常
UPLOAD_FAILED = "upload_failed"  # 正文在盘上，但上传云端失败
OFF = "off"                      # 老师/管理员显式关闭

_CHUNK_CHARS = 1200        # 单条片段上限（素材是独立正文，不必像聊天 prompt 那样压到 900）
_SCORE_FLOOR = 0.30        # 低于此分说明基本无关，别占预算
_DOC_NAME_FALLBACK = "未标注来源"

# 百炼切片自带「【文档名】: … 【标题】: … 【正文】: …」包裹（实测），
# 直接进资料包会把格式噪音喂给云端，先剥壳再重排。
_WRAP = re.compile(
    r"【文档名】\s*[:：]\s*(?P<doc>.*?)\s*【标题】\s*[:：]\s*(?P<title>.*?)\s*【正文】\s*[:：]\s*(?P<body>.*)",
    re.S)

# 检索腿用 daemon 线程跑：deadline 到了就不等它。
# 不用 ThreadPoolExecutor —— 它在解释器退出时会 join 全部 worker，被放弃的本地检索腿
# （冷启动实测 20s）会拖住 uvicorn --reload 的重启。
_inflight = threading.Semaphore(4)   # 并发课堂上限 2，给检索腿一个软上限就够了


class _Leg:
    """一个检索腿的句柄：join(timeout) 之后决定等不等得起。"""

    def __init__(self, fn, *args):
        self._fn, self._args = fn, args
        self.box: dict[str, Any] = {"value": None, "error": None}
        self.thread: threading.Thread | None = None

    def start(self) -> "_Leg":
        def run():
            if not _inflight.acquire(timeout=20):
                self.box["error"] = "queued-out"
                return
            try:
                self.box["value"] = self._fn(*self._args)
            except Exception as e:      # leg_* 自己已经兜过异常，这里只兜线程层
                self.box["error"] = type(e).__name__
            finally:
                _inflight.release()

        self.thread = threading.Thread(target=run, name="omai-kb-leg", daemon=True)
        self.thread.start()
        return self


# ── 归一化 ──

def _clean_ws(s: str) -> str:
    """折叠所有空白（含换行）。

    百炼切片的标题字段里常夹换行，不折叠会把 Markdown 标题撑成多行、
    资料包的层级结构就散了。"""
    return re.sub(r"\s+", " ", (s or "").strip())


def _clean_title(s: str) -> str:
    """小节标题里的 <>｜ 是教材 OCR 留下的版面标记（">理想实验的魅力>Q练习>"），
    留着当标题很跳戏，换成空格后折叠。"""
    return _clean_ws(re.sub(r"[<>|｜]+", " ", s or ""))


def _cap(s: str, n: int) -> str:
    return s if len(s) <= n else s[:n] + "…"


def _unwrap(text: str) -> tuple[str, str, str] | None:
    """拆百炼包裹；不是这个格式返回 None（正文原样保留）。"""
    m = _WRAP.match((text or "").strip())
    if not m:
        return None
    return _clean_ws(m.group("doc")), _clean_ws(m.group("title")), m.group("body").strip()


def normalize(chunk: dict, source: str) -> dict:
    """把两条检索腿的不同字段统一成 {doc,title,body,score,source}。"""
    doc = _clean_ws(str(chunk.get("doc_name") or ""))
    title = _clean_title(str(chunk.get("title") or ""))
    body = str(chunk.get("text") or "").strip()
    w = _unwrap(body)
    if w is not None:
        d2, t2, b2 = w
        body = b2                      # 剥壳后的纯正文；包裹里没正文就留空，交给下游丢弃
        doc = doc or d2
        title = title or t2
    return {"doc": doc or _DOC_NAME_FALLBACK, "title": _clean_title(title), "body": body,
            "score": float(chunk.get("score") or 0), "source": source}


# ── 检索 ──

def _left(deadline: float) -> float:
    return max(0.1, deadline - time.time())


_last_cloud_ok = 0.0      # 最近一次云端检索成功的时间戳（保温判断用）
_last_warm_try = 0.0      # 最近一次保温尝试（不是成功）的时间戳
_WARM_AFTER = 300.0    # 距上次成功超过 5 分钟就焐一次：首查要付 TLS + 服务端冷启动（实测 8s+）
_WARM_MIN_GAP = 180.0  # 保温最少间隔：云端一直失败时，不能跟着 status 每 15s 重打一次、刷爆日志


def leg_cloud(query: str, deadline: float) -> tuple[list[dict], str]:
    """百炼知识检索。返回 (片段, 错误原因)；未就绪返回 ([], "disabled")。

    错误原因不带腿名前缀 —— 由 _await 统一加，避免界面出现 "cloud:cloud:TimeoutException"。
    """
    global _last_cloud_ok
    try:
        from backend import bailian_kb
        ready, reason = bailian_kb.kb_ready()
        if not ready:
            return [], ("disabled" if not reason else reason)
        nodes = bailian_kb.kb_search(query) or []
        _last_cloud_ok = time.time()
        return [normalize(c, "cloud") for c in nodes if str(c.get("text") or "").strip()], ""
    except Exception as e:
        return [], type(e).__name__


def leg_local(query: str, deadline: float) -> tuple[list[dict], str]:
    """本地文库（FTS + 向量）。冷启动可能要十几秒，靠 deadline 兜住。"""
    try:
        from backend import local_kb
        if not local_kb.ready():
            return [], "disabled"
        hits, _stat = local_kb.search(query)
        return [normalize(c, "local") for c in (hits or []) if str(c.get("text") or "").strip()], ""
    except Exception as e:
        return [], type(e).__name__


def merge_chunks(batches: list[list[dict]], floor: float) -> list[dict]:
    """合并多路/双腿结果：分数裁剪 → 去重 → 按分排序。纯函数，便于单测。"""
    best: dict[tuple, dict] = {}
    for batch in batches:
        for c in batch:
            if c["score"] < floor or not c["body"]:
                continue
            key = (c["doc"], c["title"][:40], c["body"][:60])
            old = best.get(key)
            if old is None or c["score"] > old["score"]:
                best[key] = c
    return sorted(best.values(), key=lambda x: (-x["score"], x["doc"]))


_CLOUD_ENOUGH = 3       # 云端够这几条就不再等本地腿（与 rag._CLOUD_ENOUGH 同口径）
_LOCAL_RESERVE_S = 1.5  # 云端腿最多占掉的时间，给本地兜底留一点余量


def _await(leg: _Leg, timeout: float, name: str, errs: list[str]) -> list[dict]:
    """等一条腿，超时/出错都记进 errs 并返回空 —— 绝不把异常抛回提交链路。"""
    if leg.thread is None or timeout <= 0:
        errs.append(f"{name}:skipped")
        return []
    leg.thread.join(timeout)
    if leg.thread.is_alive():
        errs.append(f"{name}:timeout")
        return []
    if leg.box.get("error"):
        errs.append(f"{name}:{leg.box['error']}")
        return []
    got, err = leg.box.get("value") or ([], "disabled")
    if err and err != "disabled":
        errs.append(f"{name}:{err}")
    return got or []


def retrieve(query: str, deadline: float) -> tuple[list[dict], dict]:
    """双腿并行起跑，但**云端命中够数就不等本地**。

    本地腿要跑 embedding + 向量检索，冷启动实测 20s；每次都等它，老师点"生成"
    就白站好几秒，而教材原文本来就以云端知识库为准，本地只是兜底。
    被放弃的腿是 daemon 线程，跑完即弃，不影响结果也不拖住退出。
    """
    cloud = _Leg(leg_cloud, query, deadline).start()
    local = _Leg(leg_local, query, deadline).start()
    errs: list[str] = []
    batches: list[list[dict]] = []
    cloud_wait = max(1.0, _left(deadline) - _LOCAL_RESERVE_S)
    got_cloud = _await(cloud, min(cloud_wait, _left(deadline)), "cloud", errs)
    batches.append(got_cloud)
    skipped_local = len(got_cloud) >= _CLOUD_ENOUGH
    if not skipped_local:
        batches.append(_await(local, _left(deadline), "local", errs))
    floor = max(_SCORE_FLOOR, float(cfg.kb_min_score()))
    return merge_chunks(batches, floor), {"errors": errs, "raw": sum(len(b) for b in batches),
                                          "skipped_local": skipped_local}


def sub_queries(requirement: str, n: int) -> list[str]:
    """一条需求常跨几个知识点，单条查询召回偏窄。

    第 1 路永远是收敛后的整句检索词（resolve_search_query，与聊天链路同口径），
    后面的路按标点切句补召回。n<=1 时只走基线，零额外延迟。
    """
    from backend.rag import resolve_search_query
    base = resolve_search_query(requirement or "")
    out = [base] if base else []
    if n <= 1 or not out:
        return out
    parts = [p.strip() for p in re.split(r"[，；。、\n\r\t,;]+", requirement or "") if len(p.strip()) >= 4]
    for p in parts:
        if len(out) >= n:
            break
        q = _clean_ws(p)[:120]
        if q and q not in out:
            out.append(q)
    return out


# ── 渲染（纯函数，可单测、不碰网络不碰盘） ──

_RULES = """## 使用约定

1. 以下片段摘自教师知识库中的教材/讲义**原文**，是术语、定义、公式、例题、课后题的事实依据；
   与课堂需求冲突时以需求为准，但教材表述（名词、符号、结论措辞）请优先采用下面原文。
2. 不得改写数字、公式与结论，不得虚构来源。引用某条资料时保留〔资料n〕编号，
   场景讲解、随堂题与解析里的出处都用这个编号。
3. 片段之外的内容（情境、互动、节奏）按需求自行编排。"""


def render_digest(requirement: str, chunks: list[dict], budget: int = 6000,
                  now: str = "") -> tuple[str, list[dict]]:
    """把检索片段渲染成一份 Markdown 资料包。返回 (正文, 引用列表)。

    预算按"片段正文"累计，标题与说明不计入，保证正文规模可预期。
    """
    if not chunks:
        return "", []
    order: list[str] = []
    grouped: dict[str, list] = {}
    used = 0
    refs: list[dict] = []
    n = 0
    for c in chunks:
        body = (c["body"] or "")[:_CHUNK_CHARS].strip()
        if not body:
            continue
        if used + len(body) > budget:
            break
        n += 1
        used += len(body)
        if c["doc"] not in grouped:
            grouped[c["doc"]] = []
            order.append(c["doc"])
        grouped[c["doc"]].append((n, c, body))
        refs.append({"no": n, "doc_name": c["doc"], "title": c["title"],
                     "score": round(c["score"], 3), "source": c["source"], "chars": len(body)})
    if not refs:
        return "", []

    topic = _clean_ws(re.sub(r"\s+", " ", requirement or ""))[:80]
    head = [
        "# 教材参考资料包（SmartKBS 教师知识库自动检索）",
        "",
        f"- 课题：{topic}" if topic else "- 课题：（见课堂需求）",
        f"- 规模：片段 {len(refs)} 条 · 文档 {len(order)} 篇 · 正文约 {used} 字",
        f"- 检索时间：{now or _dt.datetime.now().strftime('%Y-%m-%d %H:%M')}",
        "",
        _RULES,
    ]
    blocks: list[str] = []
    for doc in order:
        items = grouped[doc]
        sec = [f"## 《{doc}》", ""]
        for no, c, body in items:
            ttl = _cap(c["title"] or "（无小节标题）", 60)
            sec.append(f"### 〔资料{no}〕{ttl} · 相关度 {round(c['score'], 3)} · 来源 {c['source']}")
            sec.append("")
            sec.append(body)
            sec.append("")
        blocks.append("\n".join(sec))
    md = "\n".join(head) + "\n\n" + "\n\n".join(blocks)
    return md.strip() + "\n", refs


# ── 落盘 / 上传 ──

def _base_dir() -> Path:
    from backend.config import STORAGE_DIR
    return Path(STORAGE_DIR) / "openmaic_assets"


def digest_path(row_id: str) -> Path:
    return _base_dir() / str(row_id) / "kb_material.md"


def write_digest(row_id: str, markdown: str) -> str:
    """写资料包正文，返回相对 STORAGE_DIR 的路径（进归档，可追溯）。"""
    p = digest_path(row_id)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(markdown, encoding="utf-8")
    return str(p.relative_to(_base_dir().parent))


def read_digest(row_id: str) -> bytes:
    p = digest_path(row_id)
    try:
        return p.read_bytes() if p.exists() else b""
    except Exception:
        return b""


def material_name(requirement: str) -> str:
    """素材文件名（云端按它认格式，也出现在云端素材列表里，起个能看懂的）。

    需求开头往往是"为高一学生制作一节…"，直接截前 20 字会得到一串废话，
    所以优先取《…》里的课题名，取不到再退回清洗后的前 12 字。
    """
    topic = _clean_ws(requirement or "")
    m = re.search(r"[《〈]([^》〉\n]{2,24})[》〉]", topic)
    if m:
        stem = re.sub(r"\s+", "", m.group(1))
    else:
        stem = "".join(ch for ch in topic if ch.isalnum() or "\u4e00" <= ch <= "\u9fff")[:12]
    # 这个字符串会进 X-Material-Filename 头（URL 编码后）并被云端当文件名用：
    # 书名号里夹个 / 或 .. 就可能变成路径，一律换成空格再截断。
    stem = re.sub(r'[\\/:*?"<>|..\x00-\x1f]+', " ", stem)
    stem = _clean_ws(re.sub(r"\s+", " ", stem))[:24].strip(". ")
    return f"知识库教材参考-{stem or '课堂'}.md"


def upload(row: dict) -> tuple[str, str]:
    """dispatch 前把盘上的资料包传成云端素材。返回 (materialId, 错误)。"""
    from backend.plugins.openmaic import client
    data = read_digest(row.get("id") or "")
    if not data:
        return "", "资料包正文不在盘上（可能已被清理）"
    name = material_name(row.get("requirement") or "")
    try:
        b = client.upload_material(data, name, "text/markdown")
    except client.MaicError as e:
        return "", f"{e.kind}:{e.message}"
    except Exception as e:
        return "", f"{type(e).__name__}"
    mid = str(b.get("materialId") or b.get("id") or "").strip()
    if not mid:
        return "", "云端未返回素材标识"
    logger.info(f"[openmaic] 知识库素材已上传 {mid} {name} {len(data)}B row={row.get('id')}")
    return mid, ""


def order_ids(kb_id: str, attach_ids: list[str]) -> list[str]:
    """上游按给定顺序把素材当源文档。资料包短小且是事实锚点，默认放首位。"""
    if not kb_id:
        return list(attach_ids or [])
    rest = [x for x in (attach_ids or []) if x and x != kb_id]
    return [kb_id] + rest if cfg.kb_material_order() != "last" else rest + [kb_id]


# 实测教训（2026-12-02，牛顿运动定律单元课）：素材挂上去了、云端也抽取就绪了，但生成的
# 场景里教材特色条款（气垫导轨、光电门、Q练习栏目）一个字都没有 —— 光"附上资料"不够，
# 需求里得明确说"以这份资料为事实依据"。这段后缀只在资料包真的挂上时才追加，
# 老师存的原文不动，出网的那份才带指令（归档里能看到两者差异）。
DIRECTIVE = ("【教材依据】本课必须以随任务提交的《教材参考资料包》素材为事实依据："
             "术语、定义、公式、例题、课后题与小节名称优先沿用该资料包的原文表述，"
             "讲解与题目解析中标注〔资料n〕出处；资料包未覆盖的部分再按上面的需求自行编排。")


# 老师那边限死 2000 字，云端文档没写 requirement 的长度上限 —— 不拿未知去赌：
# 载荷一律不超过同一个 2000 字，放不下就换精简版，再放不下就干脆不加（宁可退回
# "只挂素材"的弱效果，也不能让提交被云端以超长拒了、任务卡在队列里反复重试）。
MAX_PAYLOAD_CHARS = 2000
DIRECTIVE_SHORT = ("【教材依据】术语、定义、公式、例题与课后题请以随任务提交的"
                   "《教材参考资料包》素材为事实依据，并标注〔资料n〕出处。")


def with_directive(requirement: str, kb_id: str) -> str:
    """挂上了知识库素材，才在需求尾部加一句"以资料包为依据"。"""
    req = (requirement or "").strip()
    if not kb_id or not req or "【教材依据】" in req:
        return req
    for tail in (DIRECTIVE, DIRECTIVE_SHORT):
        if len(req) + 2 + len(tail) <= MAX_PAYLOAD_CHARS:
            return req + "\n\n" + tail
    logger.info(f"[openmaic] 需求已 {len(req)} 字，放不下教材依据指令（上限 {MAX_PAYLOAD_CHARS}），"
                f"本次仅附素材")
    return req


# ── 编排 ──

def build(requirement: str) -> dict:
    """检索 → 渲染 → 返回资料包（不落盘，由 service.enqueue 写）。

    返回 {state, markdown, refs, chars, query, error, ms, docs}。
    """
    t0 = time.time()
    out: dict[str, Any] = {"state": "", "markdown": "", "refs": [], "chars": 0,
                           "query": "", "error": "", "docs": 0, "ms": 0}
    deadline = t0 + cfg.kb_timeout_ms() / 1000.0
    try:
        st = runtime_status(warm=False)
        if not st["ready"]:
            out.update(state=DISABLED, error=st["cloud_reason"] or "知识库未启用")
            return out
        qs = sub_queries(requirement, cfg.kb_multi_query())
        if not qs:
            out.update(state=NO_HITS, error="需求为空，无法检索")
            return out
        out["query"] = qs[0]
        batches: list[list[dict]] = []
        errs: list[str] = []
        for q in qs:
            got, stat = retrieve(q, deadline)
            batches.append(got)
            errs.extend(stat.get("errors") or [])
            if time.time() >= deadline:
                break
        chunks = merge_chunks(batches, max(_SCORE_FLOOR, float(cfg.kb_min_score())))
        md, refs = render_digest(requirement, chunks, cfg.kb_max_chars())
        if not refs:
            empty = not any(batches)
            out.update(state=TIMEOUT if (empty and time.time() >= deadline) else NO_HITS,
                       error="；".join(errs[:3]))
            return out
        docs = {r["doc_name"] for r in refs}
        out.update(state=READY, markdown=md, refs=refs, chars=len(md),
                   docs=len(docs), error="；".join(errs[:2]))
        return out
    except Exception as e:
        logger.warning(f"[openmaic] 知识库资料包构建失败: {e}", exc_info=True)
        out.update(state=FAILED, error=f"{type(e).__name__}:{str(e)[:160]}")
        return out
    finally:
        out["ms"] = int((time.time() - t0) * 1000)


_rt_cache: dict = {"ts": 0.0, "data": None}
_RT_TTL = 15.0


def runtime_status(warm: bool = True) -> dict:
    """给 GET /status 与 build()：前端据此决定开关是否灰显、灰显原因怎么说。

    status 会被前端 5~20s 轮一次，就绪判断里有一次 SQL，加 15s 缓存免得白跑。
    """
    hit = _rt_cache.get("data")
    if hit and time.time() - float(_rt_cache.get("ts") or 0) < _RT_TTL:
        return hit
    # 保温：前端在这个页面会持续轮 status，顺手让云端别凉回去，
    # 老师点"生成"时检索就是热连接（结果丢弃，不产生计费）。
    # build() 里调用时传 warm=False —— 它马上要打真查询，别同时发两发。
    global _last_warm_try
    if warm and time.time() - _last_cloud_ok > _WARM_AFTER and time.time() - _last_warm_try > _WARM_MIN_GAP:
        _last_warm_try = time.time()
        _Leg(leg_cloud, "知识库预热", time.time() + 6.0).start()
    cloud_ready, cloud_reason = False, ""
    try:
        from backend import bailian_kb
        cloud_ready, cloud_reason = bailian_kb.kb_ready()
    except Exception as e:
        cloud_reason = str(e)[:80]
    local_ready = False
    try:
        from backend import local_kb
        local_ready = bool(local_kb.ready())
    except Exception:
        local_ready = False
    data = {
        "enhance_default": bool(cfg.kb_enhance()),
        "cloud_ready": bool(cloud_ready),
        "cloud_reason": cloud_reason or "",
        "local_ready": bool(local_ready),
        "ready": bool(cloud_ready or local_ready),
        "max_chars": int(cfg.kb_max_chars()),
        "multi_query": int(cfg.kb_multi_query()),
        "slot_reserve": bool(cfg.kb_slot_reserve()),
        "material_order": cfg.kb_material_order(),
        "timeout_ms": int(cfg.kb_timeout_ms()),
    }
    _rt_cache.update(ts=time.time(), data=data)
    return data
