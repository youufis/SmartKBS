"""
AI 服务封装：统一调用服务

固定优先级：云端百炼知识库 → 本地文库 → 直接调用大模型
（生成步骤统一走 OpenAI 兼容接口 /chat/completions）
"""
import json
import os
import re
import threading
import time
import concurrent.futures
from typing import Any, Optional

from backend.logger import logger
from backend.config import ai_api_base
from backend.model_catalog import DEFAULT_CHAT_MODEL
from backend import llm_provider

# AI 读超时统一取系统配置 AI_REQUEST_TIMEOUT（默认 300 秒）：前端各 AI 端点的
# 专属 timeout 不应被后端硬编码的 120/180 秒反向截断，三层（前端/后端/IIS）同向对齐。
def _ai_read_timeout() -> float:
    try:
        from backend.api.config_router import get_config_value
        return max(60.0, float(get_config_value("AI_REQUEST_TIMEOUT", 300)))
    except Exception:
        return 300.0


# ── 接入地址链：专属域名优先，普通域名备用（两者通用，连不上自动换）──
def _host_of(base: str) -> str:
    """日志里只留主机名，一眼看出是哪个域名连不上"""
    try:
        from urllib.parse import urlparse
        return urlparse(base).netloc or base
    except Exception:
        return base


def _base_chain(primary: str) -> list:
    """候选地址链：主用在前，其余按「专属 → 普通」顺序补上（去重）"""
    from backend.config import ai_api_bases, normalize_ai_api_base
    out = []
    try:
        chain = [primary] + list(ai_api_bases())
    except Exception:
        chain = [primary]
    for b in chain:
        try:
            nb = normalize_ai_api_base(b)
        except Exception:
            nb = str(b or "").strip().rstrip("/")
        if nb and nb not in out:
            out.append(nb)
    return out


def _is_connect_error(exc: Exception) -> bool:
    """DNS/连不上这类传输层错误才值得换域名重试；HTTP 4xx/5xx 与读超时不算"""
    if type(exc).__name__ in ("ConnectError", "ConnectTimeout", "ConnectionError"):
        return True
    text = str(exc).lower()
    return ("getaddrinfo" in text or "name or service not known" in text
            or "failed to establish a new connection" in text
            or "connection refused" in text or "nodename nor servname" in text)


def _is_fallback_error(exc: Exception) -> bool:
    """值得换下一个接入地址再试一次的错误：连接层失败 + 读超时（上游卡住不回字节）。

    ⚠️ 读超时换地址重试 = 同一条提示词可能被计费两次，所以只有"预算拆得开"
    （见 _attempt_read_timeout：必须有备用地址且调用方声明了 max_tokens）才会发生。
    """
    return _is_connect_error(exc) or _is_timeout_error(exc)


# ── 超时预算：一次卡死不许拖满整条链路 ──
# 非流式请求在模型写完之前一个字节都不会回，httpx 的 read 计时器没有"续命"机会；
# 实测 qwen3.7-flash 约 50-95 tok/s，取 20 tok/s 当保守下限估生成耗时。
_TOKENS_PER_SECOND = 20.0
_QUEUE_ALLOWANCE_SECONDS = 30.0     # 排队 + TLS 往返
_MIN_ATTEMPT_SECONDS = 60.0


class AiTimeoutError(TimeoutError):
    """连上了网关但它在预算内没返回任何内容（区别于"连不上"和 HTTP 4xx/5xx）。

    继承内置 TimeoutError：老的 `except TimeoutError` 分支照样能接住，不破坏调用方语义。

    httpx 的 ReadTimeout str() 是空串，直接拼进报错会让日志和前端都显示成空白，
    所以超时一律翻译成这个带上下文的类型再往上抛。
    """


def _is_timeout_error(exc: Exception) -> bool:
    if isinstance(exc, (AiTimeoutError, TimeoutError)):
        return True
    if type(exc).__name__ in ("ReadTimeout", "WriteTimeout", "PoolTimeout",
                              "ConnectTimeout", "TimeoutException", "Timeout"):
        return True
    try:
        import httpx
        if isinstance(exc, httpx.TimeoutException):
            return True
    except Exception:
        pass
    try:
        import requests as _rq
        if isinstance(exc, _rq.exceptions.Timeout):
            return True
    except Exception:
        pass
    return False


def ai_error_brief(exc: BaseException, max_len: int = 200) -> str:
    """把异常压成一行给前端/日志用的人话（空消息的超时类异常给出兜底文案）。"""
    text = " ".join(str(exc or "").split())
    if not text:
        text = {
            "ReadTimeout": "读取超时：AI 网关在限定时间内没有返回任何内容",
            "WriteTimeout": "写入超时：请求没能发完",
            "PoolTimeout": "连接池超时：本地并发已占满",
            "ConnectTimeout": "连接超时：连不上 AI 网关",
            "TimeoutException": "超时：AI 网关在限定时间内没有返回任何内容",
            "ConnectError": "无法连接 AI 网关",
        }.get(type(exc).__name__, type(exc).__name__)
    first = text.splitlines()[0] if text.splitlines() else text
    return first if len(first) <= max_len else first[:max_len] + "…"


def estimate_question_tokens(count: int, with_media: bool = False) -> int:
    """出题链路的输出 token 预算：按题量估，三个参数都在系统配置里可调。

    2026-11-28 实测：一道带详细解析的数学题，模型把「分析—试错—重构」整段推理写进
    explanation，单题就 3300+ 字符；旧口径（800/题、下限 2000）在第二题中途就被
    max_tokens 腰斩 —— 表现为整批缺答案、或解析里公式只剩半截 \rac。
    含配图（svg_code 整段内嵌）按 2 倍计。上限默认 16000，与课件/资源抽取同口径，
    再高会被服务商拒或白等一次超时。
    """
    from backend import ai_budget
    per = ai_budget.budget("question_per_item") * (2 if with_media else 1)
    floor = ai_budget.budget("question_min")
    cap = ai_budget.budget("question_max")
    return int(min(cap, max(floor, int(count or 1) * per)))


def _resolve_max_tokens(max_tokens) -> Optional[int]:
    """统一口径：调用方给了就按给的（夹全局上限），没给则看 AI_TOKENS_DEFAULT。

    AI_TOKENS_DEFAULT 默认 0 = 不发 max_tokens，沿用服务商上限 —— 聊天这类
    "越长越好"的链路不会被我们凭空砍一刀；批量结构化生成想兜底时再调成非 0。
    """
    from backend import ai_budget
    try:
        n = int(max_tokens) if max_tokens else int(ai_budget.default_output_tokens() or 0)
    except (TypeError, ValueError):
        return None
    if n <= 0:
        return None
    return ai_budget.clamp_output_tokens(n)


def _shrink_after_token_400(err_text: str, mt) -> Optional[int]:
    """400 报文在抱怨 max_tokens 超模型上限时，返回折半后的预算；否则 None。

    为什么要自动折半：这个 400 的代价是整单失败（学生看到"生成失败"），
    而正确的值多半就在 1/2 到 1/4 之间；先降一级重试一次，比让管理员
    去猜哪个模型支持多少输出划算。只降一次，避免来回震荡。
    """
    if not mt:
        return None
    t = (err_text or "").lower()
    hit = any(k in t for k in ("max_tokens", "max_output_tokens", "range of max", "maximum output"))
    bad = any(k in t for k in ("range", "exceed", "must be", "invalid", "larger than", "too large"))
    if not (hit and bad):
        return None
    return max(512, int(mt) // 2)


def _est_generation_seconds(max_tokens) -> float:
    try:
        return _QUEUE_ALLOWANCE_SECONDS + float(max_tokens) / _TOKENS_PER_SECOND
    except (TypeError, ValueError):
        return 0.0


def _attempt_read_timeout(total: float, bases_count: int, max_tokens=None) -> list:
    """把总预算切成「每个接入地址一段」的读超时，允许专属域名卡死时换公共域名重试。

    只在两个条件同时成立时才拆：① 确实有备用地址可换；② 调用方声明了 max_tokens，
    于是这一段的长度是"估得出来的"，不会把正常生成掐死。
    各段之和恰好等于总预算；真正开跑时由 _next_attempt 按截止时间继续扣减，
    整条地址链累计等待永远 ≤ AI_REQUEST_TIMEOUT —— 前端/后端/IIS 三层对齐不破。
    """
    total = float(total or 0)
    if total <= 0:
        total = _ai_read_timeout()
    n = max(1, int(bases_count or 1))
    if n < 2 or not max_tokens:
        return [total]                       # 没备用地址 / 不知道要生成多长：行为同旧，一次跑满
    if total / n < _MIN_ATTEMPT_SECONDS:
        return [total]                       # 预算太短，拆开只会两头都失败
    per = min(total / n, max(_MIN_ATTEMPT_SECONDS, _est_generation_seconds(max_tokens)))
    return [round(per, 1)] * n


def _next_attempt(bases: list, idx: int, segments: list, deadline: float):
    """第 idx 次尝试还能不能做、给多少秒；返回 None 表示地址或预算已用尽。

    预算用 deadline（单调时钟）兜死：前一段吃掉的时间会从后一段里扣掉，
    整条地址链的累计等待永远不超过总预算 —— 前端/后端/IIS 三层对齐才不破。
    """
    if idx < 0 or idx >= len(bases):
        return None
    left = deadline - time.monotonic()
    if idx == 0:
        return max(1.0, min(segments[0], left if left > 0 else segments[0]))
    if left < _MIN_ATTEMPT_SECONDS:
        return None                     # 只剩几十秒，换地址也跑不完一段有意义的读超时
    return min(segments[min(idx, len(segments) - 1)], left)


def _split_timeout(timeout) -> tuple:
    """把 timeout 归一成 (连接秒数, 读取总预算秒数)；支持 float 与 (connect, read) 元组。"""
    if isinstance(timeout, (tuple, list)) and len(timeout) >= 2:
        return float(timeout[0]), float(timeout[1])
    t = float(timeout) if timeout else _ai_read_timeout()
    return min(30.0, t), t


def _timeout_error(exc: Exception, bases: list, segments: list) -> Exception:
    """超时统一换成带上下文的可读异常；其它异常原样返回。"""
    if not _is_timeout_error(exc):
        return exc
    hosts = " → ".join(_host_of(b) for b in bases[:len(segments)])
    budget = "/".join(f"{s:.0f}s" for s in segments)
    return AiTimeoutError(
        f"AI 网关在 {budget}（合计 {sum(segments):.0f}s）内未返回内容，已尝试：{hosts}。"
        f"多为本次输出过长或上游排队，可减少单次题量/关闭配图，或调大系统配置 AI_REQUEST_TIMEOUT"
    )


def _post_model(bases: list, payload: dict, headers: dict, timeout, stream: bool = False):
    """依次在候选地址上 POST，连接失败与读超时都换下一个；返回 (生效地址, 响应)"""
    import requests as sync_requests
    connect, total = _split_timeout(timeout)
    segments = _attempt_read_timeout(total, len(bases), payload.get("max_tokens"))
    deadline = time.monotonic() + total
    last_err = None
    for idx, base in enumerate(bases):
        seg = _next_attempt(bases, idx, segments, deadline)
        if seg is None:
            break
        try:
            resp = sync_requests.post(
                f"{base}/chat/completions", headers=headers, json=payload,
                timeout=(connect, seg), stream=stream,
            )
            if idx:
                logger.warning(f"[AI] 已回落到备用接入地址: {_host_of(base)}（前面地址连接失败或超时未返回）")
            return base, resp
        except Exception as err:
            last_err = err
            if not _is_fallback_error(err):
                raise _timeout_error(err, bases, segments) from err
            nxt = _next_attempt(bases, idx + 1, segments, deadline)
            if nxt is None:
                break
            logger.warning(
                f"[AI] {_host_of(base)} {seg:.0f}s 内未完成（{type(err).__name__}: {ai_error_brief(err)}）"
                f"，换 {_host_of(bases[idx + 1])} 再试 {nxt:.0f}s（这条提示词可能被重复计费一次）"
            )
    if last_err is not None:
        friendly = llm_provider.friendly_chain_error(bases, last_err)
        if friendly is not None:
            logger.error(f"[AI] 本地链失败转友好提示: {type(last_err).__name__}: {ai_error_brief(last_err)}")
            raise friendly from last_err
        raise _timeout_error(last_err, bases, segments) from last_err
    return bases[-1], None


async def _apost_model(bases: list, client, payload: dict, headers: dict, timeout):
    """_post_model 的异步版（httpx）"""
    import httpx
    connect, total = _split_timeout(timeout)
    segments = _attempt_read_timeout(total, len(bases), payload.get("max_tokens"))
    deadline = time.monotonic() + total
    last_err = None
    for idx, base in enumerate(bases):
        seg = _next_attempt(bases, idx, segments, deadline)
        if seg is None:
            break
        try:
            resp = await client.post(
                f"{base}/chat/completions", headers=headers, json=payload,
                timeout=httpx.Timeout(connect=connect, read=seg,
                                      write=min(120.0, seg), pool=min(30.0, seg)),
            )
            if idx:
                logger.warning(f"[AI] 已回落到备用接入地址: {_host_of(base)}（前面地址连接失败或超时未返回）")
            return base, resp
        except Exception as err:
            last_err = err
            if not _is_fallback_error(err):
                raise _timeout_error(err, bases, segments) from err
            nxt = _next_attempt(bases, idx + 1, segments, deadline)
            if nxt is None:
                break
            logger.warning(
                f"[AI] {_host_of(base)} {seg:.0f}s 内未完成（{type(err).__name__}: {ai_error_brief(err)}）"
                f"，换 {_host_of(bases[idx + 1])} 再试 {nxt:.0f}s（这条提示词可能被重复计费一次）"
            )
    if last_err is not None:
        friendly = llm_provider.friendly_chain_error(bases, last_err)
        if friendly is not None:
            logger.error(f"[AI] 本地链失败转友好提示: {type(last_err).__name__}: {ai_error_brief(last_err)}")
            raise friendly from last_err
        raise _timeout_error(last_err, bases, segments) from last_err
    return bases[-1], None
# AI 线程池：全站所有同步 AI 调用（图示/板书/出题/批改/讨论/闯关…）共用一个池。
#
# 以前写死 max_workers=3，两个问题叠在一起：
#   ① 一次批量出题就能把后面所有请求堵在队列里；
#   ② 排队时间又被算进 AI_REQUEST_TIMEOUT（wait_for 罩着 run_in_executor），
#      模型还没开始跑就被判"AI 请求超时" —— 前端表现为转圈很久然后假失败。
# 现在并发数走系统配置 AI_MAX_CONCURRENCY（默认 8），排队与执行分开计时、分开封顶。
_AI_POOL_DEFAULT_WORKERS = 8
_AI_QUEUE_POLL_SECONDS = 5.0      # 轮询粒度：既能观察"还在排队"，也让执行超时按真正开跑起算
_AI_QUEUE_TIMEOUT_SECONDS = 180.0  # 排队独立上限，与模型执行预算互不侵占
_QUEUE_WARN_AFTER = 5.0


def _ai_pool_size() -> int:
    try:
        from backend.api.config_router import get_config_value
        n = int(get_config_value("AI_MAX_CONCURRENCY", _AI_POOL_DEFAULT_WORKERS))
    except Exception:
        n = _AI_POOL_DEFAULT_WORKERS
    return max(1, min(32, n))


class _LazyAiPool:
    """按系统配置延迟建池的 ThreadPoolExecutor 代理。

    模块导入期读不到配置（DB 尚未初始化），不能在 import 时定死并发数；
    又必须保住 `_ai_thread_pool` 这个名字与 `.submit()` 接口 ——
    discussion/interaction/quest 三个 router 按名字 import 它，
    asyncio.run_in_executor 也只会调 `.submit()`。
    """

    def __init__(self) -> None:
        self._pool = None
        self._lock = threading.Lock()

    def _ensure(self):
        pool = self._pool
        if pool is None:
            with self._lock:
                pool = self._pool
                if pool is None:
                    n = _ai_pool_size()
                    pool = concurrent.futures.ThreadPoolExecutor(
                        max_workers=n, thread_name_prefix="ai_call")
                    self._pool = pool
                    logger.info(f"[AI] 线程池就绪：并发上限 {n}（系统配置 AI_MAX_CONCURRENCY）")
        return pool

    def submit(self, fn, *args, **kwargs):
        return self._ensure().submit(fn, *args, **kwargs)

    def shutdown(self, wait=True):
        if self._pool is not None:
            self._pool.shutdown(wait=wait)

    @property
    def max_workers(self) -> int:
        return self._ensure()._max_workers


_ai_thread_pool = _LazyAiPool()


def get_ai_config(use_agent: bool = True):
    """获取 AI 调用配置（智能体链路已移除）

    固定优先级：云端百炼知识库 → 本地文库 → 直连大模型。
    use_agent=False 仅表示「本次不做知识库接管」（数据类任务强制直连），
    字段名保留是为了兼容既有调用点。

    v9.3 解耦：这里不再读 AI_MODE。AI_MODE 只管"生成走哪个引擎"，检索是否出网
    由「启用知识库检索」与向量化通道自己决定 —— 于是「本地模型 + 云端知识库」是
    合法组合（本地生成、云端检索）；要真离线就关掉知识库检索并把向量通道切本地。
    """
    from backend.api.config_router import get_config_value
    if use_agent:
        # 1) 云端百炼知识库（就绪即接管，与生成引擎无关）
        try:
            from backend import bailian_kb
            kb_ok, _ = bailian_kb.kb_ready()
        except Exception:
            kb_ok = False
        if kb_ok:
            return {"mode": "kb_direct"}
        # 2) 本地文库（向量通道由 LOCAL_KB_EMBED_PROVIDER 决定，同样不看 AI_MODE）
        try:
            from backend import local_kb
            if local_kb.ready():
                return {"mode": "kb_local"}
        except Exception:
            pass
    return {
        "mode": "direct",
        "model": get_config_value("MODEL_NAME", DEFAULT_CHAT_MODEL),
        "api_base": ai_api_base(),
    }


def _hist_messages(history: Optional[list], prompt: str, system: Optional[str] = None) -> list[dict]:
    """把 [{role, content}] 历史 + 当前提问 归一成 OpenAI messages 数组

    只接受 user/assistant 两种角色（丢弃客户端伪造的 system），空内容跳过，
    最后一条固定是本次提问，保证与模型 API 的角色交替要求一致。

    V8.6.1：`system` 是**服务端**注入的身份/规则段（对话链路用），放在最前；
    客户端历史里夹带的 system 仍按原来的口径丢弃。
    """
    msgs: list[dict] = []
    if system:
        msgs.append({"role": "system", "content": system})
    for item in (history or []):
        if not isinstance(item, dict):
            continue
        role = str(item.get("role") or "")
        content = str(item.get("content") or "").strip()
        if role in ("user", "assistant") and content:
            msgs.append({"role": role, "content": content})
    msgs.append({"role": "user", "content": prompt or ""})
    return msgs


def _user_pair(content: str, system: Optional[str] = None, array: bool = False) -> list[dict]:
    """单轮（无历史）messages：可选 system + 一条 user；array=True 时 content 用数组格式"""
    user_content: Any = [{"type": "text", "text": content}] if array else content
    msgs: list[dict] = []
    if system:
        msgs.append({"role": "system", "content": system})
    msgs.append({"role": "user", "content": user_content})
    return msgs



# ── V6.8 「直连 + 知识库」接管：统一注入点 ──

_KB_INJECT_HEAD = (
    "【知识库参考资料】以下内容检索自教师知识库（标注了文档名与相关度）。"
    "若与当前任务相关，请优先以其为依据作答或创作，并保留任务原有的输出格式要求；"
    "与任务无关时忽略本资料。\n\n"
)


_KB_INJECT_HEAD_LOCAL = (
    "【教学参考资料】以下内容检索自平台题库与课程大纲。"
    "若与当前任务相关，请优先以其为依据作答或创作，并保留任务原有的输出格式要求；"
    "与任务无关时忽略本资料。\n\n"
)


# 给模型看的「学科口径」串里常挂着一句指令，例如多科任教时 _resolve_subject 会返回
# 「信息科技、通用技术、人工智能、物理（请依据白板内容从中确定本节课学科）」，
# 无学科时返回「未指定（请依据白板内容自行判断学科，不要默认「通用技术」）」。
# 那句话是说给模型听的，不是检索词：连着一起 embed 会把整条查询的语义带偏
# （命中一堆与"请依据…确定…"相关的噪声，教材原文反而排不到前面）。
_KB_QUERY_INSTRUCTION_RE = re.compile(r"[（(][^（()）]{0,80}?[)）]")


def clean_kb_query(q: str) -> str:
    """剥掉检索词里的模型指令括号与「未指定」占位，只留真正的关键词。"""
    text = _KB_QUERY_INSTRUCTION_RE.sub(" ", q or "")
    text = text.replace("未指定", " ")
    return " ".join(text.split()).strip(" 、,，;；/")


def _kb_query_of(prompt: str, kb_query: str = "") -> str:
    """检索词选取（与任务 prompt 解耦）：显式 kb_query > 短提问原样 > 长模板提关键词。

    备课/组卷/生成HTML 等任务 prompt 动辄上万字符，直接当检索词既超接口限制
    （百炼 query≤4500 字节）又稀释语义——这里保证送进检索的永远是一条干净的查询。
    清洗放在这唯一漏斗里，白板/出题/组卷/随堂练等 20+ 个入口一起受益。
    """
    raw = (kb_query or "").strip()
    if raw:
        # 洗空了就退回原样：绝不能因为清洗反而退化成把整条任务 prompt 当检索词
        return (clean_kb_query(raw) or raw)[:1200]
    # 未显式给主题时原样下传，由 rag.resolve_search_query 统一收敛（与聊天同一策略）
    return prompt


def _augment_with_kb(prompt: str, kb_query: str = "") -> str:
    """kb_direct 模式：检索知识库并把资料前置到任务 prompt。

    检索失败/无命中时原样返回（等同纯直连），绝不抛异常阻塞业务。
    """
    try:
        from backend.rag import retrieve_knowledge_v2
        context, _refs = retrieve_knowledge_v2(_kb_query_of(prompt, kb_query))
    except Exception as e:
        logger.warning(f"[KB] 接管模式检索失败，退回纯直连: {e}")
        return prompt
    if not context:
        return prompt
    # 注入头按实际来源措辞：云端命中用「知识库资料」头，纯本地兜底用通用头
    if "【知识库参考资料】" in context:
        head = _KB_INJECT_HEAD
    elif "【本地知识库资料】" in context:
        head = "【本地知识库资料】以下内容检索自本校知识库，请优先依据其作答；与任务无关时忽略。\n\n"
    else:
        head = _KB_INJECT_HEAD_LOCAL
    return f"{head}{context}\n\n———\n【当前任务】\n{prompt}"


# ── 非流式调用（同步，返回完整文本） ──

def call_ai_sync(prompt: str, api_key: str, history: Optional[list] = None,
                 max_tokens: Optional[int] = None, json_mode: bool = False,
                 use_kb: bool = True, kb_query: str = "") -> str:
    """同步调用 AI，返回完整响应文本（history 仅在直连分支生效）"""
    if not (api_key or "").strip() and not llm_provider.key_ok(api_key):
        raise ValueError("API Key 为空，请在系统配置中设置 API Key")

    cfg = get_ai_config()
    # use_kb=False：数据驱动型任务（推荐/批改/分析等）跳过知识库接管，走纯直连，
    # 并同步关闭思考链——这类任务无需深度推理，开着会把 6 秒的活拖成 60 秒、前端超时。
    if not use_kb:
        cfg = get_ai_config(use_agent=False)
    if (api_key or "").strip() and not llm_provider.is_placeholder_key(api_key):
        os.environ["DASHSCOPE_API_KEY"] = api_key

    if cfg["mode"] == "kb_local":
        prompt = _augment_with_kb(prompt, kb_query)
        d = get_ai_config(use_agent=False)
        return _call_model_sync(prompt, api_key, d["model"], d["api_base"], history=history,
                                max_tokens=max_tokens, enable_thinking=False, json_mode=json_mode)
    elif cfg["mode"] == "kb_direct":
        prompt = _augment_with_kb(prompt, kb_query)
        d = get_ai_config(use_agent=False)
        # 接管链路默认关思考链：出题/简答类任务提速数倍（原智能体也无深度思考，行为对齐）
        return _call_model_sync(prompt, api_key, d["model"], d["api_base"], history=history,
                                max_tokens=max_tokens, enable_thinking=False, json_mode=json_mode)
    else:
        return _call_model_sync(prompt, api_key, cfg["model"], cfg["api_base"], history=history,
                                max_tokens=max_tokens, json_mode=json_mode,
                                enable_thinking=False if not use_kb else None)


async def call_ai_sync_with_timeout(prompt: str, api_key: str, timeout: Optional[float] = None,
                                    history: Optional[list] = None,
                                    max_tokens: Optional[int] = None,
                                    json_mode: bool = False,
                                    use_kb: bool = True, kb_query: str = "") -> str:
    """带超时的异步 AI 调用，将同步调用放到专用线程池中执行。

    超时预算只算「模型真正在跑」的时间：排队等线程池另走 _AI_QUEUE_TIMEOUT_SECONDS。
    以前两者混在一起掐，高峰期光排队就能把整条 AI_REQUEST_TIMEOUT 吃光。
    排队超过 5 秒会留一行日志 —— 下次有人问"AI 怎么变慢了"，
    日志能直接区分是排队慢还是上游慢。
    """
    import asyncio
    loop = asyncio.get_running_loop()
    if timeout is None:
        timeout = _ai_read_timeout()
    started: dict = {}
    submitted = time.monotonic()

    def _runner():
        started["t"] = time.monotonic()
        return call_ai_sync(prompt, api_key, history, max_tokens, json_mode, use_kb, kb_query)

    fut = loop.run_in_executor(_ai_thread_pool, _runner)  # type: ignore[arg-type]
    # 超时/排队放弃后线程里抛出的异常没人取走，asyncio 会刷 "exception was never retrieved"
    fut.add_done_callback(lambda f: None if f.cancelled() else f.exception())

    while True:
        t0 = started.get("t")
        if t0 is None:
            waited = time.monotonic() - submitted
            if waited > _AI_QUEUE_TIMEOUT_SECONDS:
                fut.cancel()
                logger.error(f"AI 排队超时 {waited:.0f}s：并发上限 {_ai_thread_pool.max_workers}，"
                             f"排队预算 {_AI_QUEUE_TIMEOUT_SECONDS:.0f}s 已用尽")
                raise AiTimeoutError(
                    f"AI 线程池排队超过 {_AI_QUEUE_TIMEOUT_SECONDS:.0f} 秒仍未开始执行"
                    f"（并发上限 {_ai_thread_pool.max_workers}，可在系统配置调大 AI_MAX_CONCURRENCY）")
            if waited > _QUEUE_WARN_AFTER and not started.get("warned"):
                started["warned"] = True
                logger.warning(f"[AI] 排队 {waited:.0f}s 仍未拿到工作线程"
                               f"（并发上限 {_ai_thread_pool.max_workers}，AI_MAX_CONCURRENCY 可调）")
            slice_s = _AI_QUEUE_POLL_SECONDS
        else:
            slice_s = timeout - (time.monotonic() - t0)
            if slice_s <= 0:
                logger.error(f"AI 请求超时（{timeout}秒）: prompt={prompt[:200]}")
                raise TimeoutError(f"AI 请求超时（超过{timeout}秒），请稍后重试或简化描述")
        try:
            await asyncio.wait_for(asyncio.shield(fut), timeout=min(_AI_QUEUE_POLL_SECONDS, slice_s))
            break  # 已完成（成功或抛错都一样），统一交给 fut.result()
        except asyncio.TimeoutError:
            if fut.done():
                break  # 是 AI 调用自己抛的超时，不是这一小段轮询到点
            continue

    try:
        return fut.result()
    except Exception as e:
        if not _is_timeout_error(e):
            logger.error(f"AI 请求失败: {e}")
        raise



def _call_model_sync(prompt: str, api_key: str, model: str, api_base: str,
                     enable_thinking: Optional[bool] = None,
                     history: Optional[list] = None,
                     max_tokens: Optional[int] = None,
                     json_mode: bool = False,
                     system: Optional[str] = None,
                     _budget_retry: bool = False) -> str:
    """直接调用大模型（同步，OpenAI 兼容接口）

    enable_thinking=None 保持现状（由模型默认决定）；传 False 关闭思考链。
    实测（qwen3.7-flash，2026-09-12）：摘要/简报这类无需推理的任务，默认思考会产出
    2257/2388 的隐藏 reasoning tokens，单次调用 24.3s；关掉后 2.6s，正文质量无明显差异。
    """
    import requests as sync_requests
    # 构建消息内容（兼容 content 字符串和数组两种格式）
    content = prompt if prompt else ""
    # 带历史时直接走多轮 messages（一次请求，不做 str/array 双格式轮询）
    messages = _hist_messages(history, content, system) if history else _user_pair(content, system)
    fmts = ["hist"] if history else ["str", "array"]
    last_error = None
    _mt = _resolve_max_tokens(max_tokens)
    payload: dict = {}
    for fmt in fmts:
        t0 = time.monotonic()
        if fmt == "array":
            # 部分 DashScope 模型要求 content 为数组格式
            messages = _user_pair(content, system, array=True)
        try:
            payload = {
                "model": model,
                "messages": messages,
                "stream": False,
            }
            if _mt:
                payload["max_tokens"] = int(_mt)
            if enable_thinking is not None and "qwen" in model.lower():
                payload["enable_thinking"] = bool(enable_thinking)
            if json_mode:
                payload["response_format"] = {"type": "json_object"}
            _chain, _provider = llm_provider.route(api_base, payload, _base_chain(api_base))
            _base, resp = _post_model(
                _chain, payload,
                {"Authorization": f"Bearer {llm_provider.effective_key(api_key, _provider)}",
                 "Content-Type": "application/json"},
                (30, _ai_read_timeout()),  # 连接30秒；读取对齐 AI_REQUEST_TIMEOUT
            )
            if resp.status_code == 200:
                data = resp.json()
                _ch = (data.get("choices") or [{}])[0]
                content_out = (_ch.get("message") or {}).get("content") or ""
                _u = data.get("usage") or {}
                _finish = _ch.get("finish_reason") or "-"
                logger.info(f"_call_model_sync response: model={payload.get('model', model)}@{_provider}, len={len(content_out)}, finish={_finish}, "
                            f"prompt_tokens={_u.get('prompt_tokens', '-')}, "
                            f"completion_tokens={_u.get('completion_tokens', '-')}, "
                            f"turns={len(messages)}, head={content_out[:200]}")
                if _finish == "length":
                    logger.warning(
                        "AI 输出被 max_tokens=%s 截断（len=%d）：结果可能不完整。出题调 "
                        "QUESTION_GEN_TOKENS_*，其它链路调 AI_TOKENS_*（backend/ai_budget.py），"
                        "全站硬上限 AI_MAX_OUTPUT_TOKENS；或缩小单次生成量",
                        payload.get("max_tokens", "默认"), len(content_out),
                    )
                return content_out
            # 400 错误可能是格式问题，尝试下一种格式
            if resp.status_code == 400:
                last_error = resp.text[:300]
                if not _budget_retry:
                    nxt = _shrink_after_token_400(last_error, _mt)
                    if nxt:
                        logger.warning("AI 网关按 max_tokens=%s 拒绝，折半到 %s 重试一次"
                                       "（想固定就调小系统配置 AI_MAX_OUTPUT_TOKENS）: %s",
                                       _mt, nxt, last_error[:160])
                        return _call_model_sync(prompt, api_key, model, api_base,
                                                history=history, max_tokens=nxt,
                                                json_mode=json_mode, system=system,
                                                enable_thinking=enable_thinking,
                                                _budget_retry=True)
                continue
            logger.error(f"大模型调用失败: status={resp.status_code}, {resp.text[:300]}")
            raise Exception(f"AI 调用失败 (HTTP {resp.status_code})")
        except Exception as e:
            logger.error(
                f"大模型调用异常: {ai_error_brief(e)} | model={model} 地址={_host_of(api_base)}"
                f" 等待={time.monotonic() - t0:.1f}s prompt={len(content)}字"
                f" max_tokens={payload.get('max_tokens', '默认(服务商上限)')}"
            )
            raise
    # 两种格式都失败
    raise Exception(f"AI 调用失败: {last_error}")


def call_ai_sync_direct(prompt: str, api_key: str,
                        enable_thinking: Optional[bool] = None,
                        json_mode: bool = False) -> str:
    """强制直接调用大模型（不做知识库接管），用于知识闯关等数据驱动场景

    enable_thinking=False 可关闭思考链 —— 摘要、简报、改写这类无需推理的任务能省 10 倍等待。
    """
    if not (api_key or "").strip() and not llm_provider.key_ok(api_key):
        raise ValueError("API Key 为空，请在系统配置中设置 API Key")

    from backend.api.config_router import get_config_value
    model = get_config_value("MODEL_NAME", DEFAULT_CHAT_MODEL)
    api_base = ai_api_base()
    logger.info(f"call_ai_sync_direct: model={model}, prompt_len={len(prompt)}, "
                f"thinking={'默认' if enable_thinking is None else enable_thinking}, "
                f"prompt_head={prompt[:120]}")
    return _call_model_sync(prompt, api_key, model, api_base, enable_thinking=enable_thinking, json_mode=json_mode)


# ── 联网搜索（DashScope 原生 SSE · 批次1：AI 联网问答）──────────────────
# 为什么不走 /chat/completions：兼容模式开启 enable_search 后模型确实会检索
# （正文 [1] 角标可证），但 search_info 在流式与非流式响应里都不返回（实测）——
# 拿不到结构化来源列表，引用只能"看得到编号点不进链接"。原生 SSE 端点每帧带
# output.search_info.search_results（index 与正文 [n] 角标对应），两端都通。
# qwen3.7-flash 这类 VL 形态的新模型在 text-generation 上报 400 "url error"，
# 必须走 multimodal-generation —— 按模型名记住首次成功的那条端点，避免每次撞墙。
_WS_ACTION_PATHS = ("multimodal-generation", "text-generation")
_ws_action_cache: dict[str, str] = {}


def _ws_native_origin(api_base: str) -> Optional[str]:
    """兼容模式地址 → 原生 API 同源地址；非百炼域名（DeepSeek 等）返回 None。"""
    try:
        from urllib.parse import urlparse
        u = urlparse(str(api_base or ""))
        host = (u.hostname or "").lower()
        if u.scheme in ("http", "https") and (
            host.endswith("dashscope.aliyuncs.com") or host.endswith("maas.aliyuncs.com")
        ):
            return f"{u.scheme}://{u.netloc}"
    except Exception:
        pass
    return None


def web_search_available() -> bool:
    """当前引擎/接入地址是否具备联网检索能力（不读总闸，只看技术条件）。

    与 _ws_native_stream 的硬闸保持同一口径：Ollama/本地分流开启时绝不出网；
    只有百炼原生域名才具备结构化来源回传能力。
    """
    try:
        if llm_provider.ollama_active():
            return False
        return _ws_native_origin(ai_api_base()) is not None
    except Exception:
        return False


def _ws_map_sources(results: list) -> list[dict]:
    """search_results -> references 条目（doc_name/title/url/source=web），按 URL 去重、上限 10 条。"""
    from urllib.parse import urlparse
    out, seen = [], set()
    for r in results or []:
        if not isinstance(r, dict):
            continue
        url = str(r.get("url") or "").strip()
        # 协议白名单：来源 URL 直接渲染成链接，只放行 http(s)，挡掉 javascript: 等注入面
        if not url or not url.lower().startswith(("http://", "https://")) or url in seen:
            continue
        seen.add(url)
        site = str(r.get("site_name") or "").strip()
        if site in ("", "无"):
            site = (urlparse(url).hostname or "").lower().removeprefix("www.") or url
        try:
            idx = int(r.get("index"))
        except (TypeError, ValueError):
            idx = len(out) + 1
        out.append({
            "doc_name": site[:40],
            "title": str(r.get("title") or "").strip()[:120],
            "url": url,
            "source": "web",
            "index": idx,
        })
        if len(out) >= 10:
            break
    return out


def _ws_native_stream(prompt, api_key, model, api_base, *, history=None, system=None,
                      max_tokens=None, enable_thinking=None):
    """尝试建立原生 SSE 联网通道；成功返回生成器，失败返回 None（调用方走普通链路）。

    yield 协议与 _call_model_stream 完全一致：{"text": 累计全文, "session_id": None}，
    末帧额外带 {"sources": [...]}（映射后的引用列表）。
    """
    import requests as sync_requests
    # 本地/混合引擎（Ollama 分流开启）绝不因联网而出网：离线部署是硬承诺。
    if llm_provider.ollama_active():
        return None
    origin = _ws_native_origin(api_base)
    if not origin:
        return None
    messages = []
    if system:
        messages.append({"role": "system", "content": str(system)})
    for h in (history or []):
        if isinstance(h, dict) and h.get("role") in ("user", "assistant") and h.get("content"):
            messages.append({"role": h["role"], "content": str(h["content"])})
    messages.append({"role": "user", "content": prompt or ""})
    params: dict[str, Any] = {
        "incremental_output": True,
        "enable_search": True,
        "search_options": {
            "forced_search": True,
            "enable_source": True,
            "enable_citation": True,
            "citation_format": "[<number>]",
        },
    }
    _mt = _resolve_max_tokens(max_tokens)
    if _mt:
        params["max_tokens"] = int(_mt)
    if enable_thinking is not None and "qwen" in str(model).lower():
        params["enable_thinking"] = bool(enable_thinking)

    order = []
    cached = _ws_action_cache.get(str(model))
    if cached:
        order.append(cached)
    for p in _WS_ACTION_PATHS:
        if p not in order:
            order.append(p)

    resp, action = None, ""
    for p in order:
        url = f"{origin}/api/v1/services/aigc/{p}/generation"
        try:
            r = sync_requests.post(
                url,
                json={"model": model, "input": {"messages": messages}, "parameters": params},
                headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json",
                         "X-DashScope-SSE": "enable"},
                stream=True, timeout=_ai_read_timeout(),
            )
        except Exception as e:
            logger.warning(f"[联网] 原生 {p} 请求异常 model={model}: {e}")
            continue
        if r.status_code == 200:
            resp, action = r, p
            break
        logger.warning(f"[联网] 原生 {p} HTTP {r.status_code} model={model}: {r.text[:180]}")
        try:
            r.close()
        except Exception:
            pass
    if resp is None:
        return None
    _ws_action_cache[str(model)] = action

    def _gen():
        acc, sources = "", []
        with resp:
            for raw in resp.iter_lines():
                if not raw:
                    continue
                line = raw.decode("utf-8", "ignore").strip()
                if not line.startswith("data:"):
                    continue
                try:
                    d = json.loads(line[5:].strip())
                except Exception:
                    continue
                out = d.get("output") if isinstance(d, dict) else None
                if not isinstance(out, dict):
                    continue
                si = out.get("search_info")
                if isinstance(si, dict) and si.get("search_results"):
                    sources = si["search_results"]
                chs = out.get("choices") or []
                msg = (chs[0].get("message") or {}) if chs else {}
                content = msg.get("content")
                if isinstance(content, str):
                    acc += content
                elif isinstance(content, list):
                    acc += "".join(str(c.get("text") or "") for c in content if isinstance(c, dict))
                if msg.get("finish_reason") not in (None, "", "null"):
                    break
                yield {"text": acc, "session_id": None}
        yield {"text": acc, "session_id": None, "sources": _ws_map_sources(sources)}

    return _gen()


# ── 流式调用（返回事件生成器） ──

def call_ai_stream(prompt: str, api_key: str, session_id: Optional[str] = None,
                   use_agent: bool = True, history: Optional[list] = None,
                   enable_thinking: Optional[bool] = None,
                   use_kb: bool = True, kb_query: str = "",
                   system: Optional[str] = None, max_tokens: Optional[int] = None,
                   web_search: bool = False):
    """流式调用 AI，返回 (text_generator, get_session_id)

    Args:
        use_agent: 是否允许知识库接管。True=按链路检索（云端→本地）；False=强制直连
    """
    cfg = get_ai_config(use_agent=use_agent)
    if not use_kb:
        cfg = get_ai_config(use_agent=False)
    if (api_key or "").strip() and not llm_provider.is_placeholder_key(api_key):
        os.environ["DASHSCOPE_API_KEY"] = api_key

    if cfg["mode"] == "kb_local":
        prompt = _augment_with_kb(prompt, kb_query)
        d = get_ai_config(use_agent=False)
        return _call_model_stream(prompt, api_key, d["model"], d["api_base"], history=history,
                                  enable_thinking=False if enable_thinking is None else enable_thinking,
                                  system=system, max_tokens=max_tokens, web_search=web_search)
    elif cfg["mode"] == "kb_direct":
        prompt = _augment_with_kb(prompt, kb_query)
        d = get_ai_config(use_agent=False)
        return _call_model_stream(prompt, api_key, d["model"], d["api_base"], history=history,
                                  enable_thinking=False if enable_thinking is None else enable_thinking,
                                  system=system, max_tokens=max_tokens, web_search=web_search)
    else:
        return _call_model_stream(prompt, api_key, cfg["model"], cfg["api_base"], history=history,
                                  enable_thinking=False if not use_kb else enable_thinking,
                                  system=system, max_tokens=max_tokens, web_search=web_search)



def _call_model_stream(prompt: str, api_key: str, model: str, api_base: str,
                       history: Optional[list] = None,
                       enable_thinking: Optional[bool] = None,
                       system: Optional[str] = None,
                       max_tokens: Optional[int] = None,
                       json_mode: bool = False,
                       web_search: bool = False):
    """直接调用大模型（流式，OpenAI 兼容接口），yield {"text": str, "session_id": None}

    system：服务端注入的身份/规则段，走独立 system 角色而不是混进用户正文。
    max_tokens：长输出上限；V8.6.1 顺手补上——原来 400 降级分支引用了签名里
    不存在的 json_mode/max_tokens，任何一次 HTTP 400 都会先 NameError 再报"调用失败"。
    """
    import requests as sync_requests
    # 联网开关：优先走原生 SSE 联网通道（带结构化来源）；打不通就按普通链路回答
    if web_search:
        _ws = _ws_native_stream(prompt, api_key, model, api_base, history=history,
                                system=system, max_tokens=max_tokens,
                                enable_thinking=enable_thinking)
        if _ws is not None:
            yield from _ws
            return
        logger.warning("[联网] 原生联网通道不可用，降级兼容模式（若地址链全为百炼域名则仍联网检索，仅无来源引用）")
    content = prompt if prompt else ""
    # 带历史时直接走多轮 messages；否则先试字符串格式，失败再降级数组格式
    fmts = ["hist"] if history else ["str", "array"]
    _mt = _resolve_max_tokens(max_tokens)
    for fmt in fmts:
        if fmt == "hist":
            messages = _hist_messages(history, content, system)
        elif fmt == "str":
            messages = _user_pair(content, system)
        else:
            messages = _user_pair(content, system, array=True)
        try:
            payload = {
                "model": model,
                "messages": messages,
                "stream": True,
            }
            if _mt:
                payload["max_tokens"] = int(_mt)
            if enable_thinking is not None and "qwen" in model.lower():
                # 仅 qwen 系列支持 enable_thinking；其他模型传了会被网关拒 400
                payload["enable_thinking"] = bool(enable_thinking)
            _chain, _provider = llm_provider.route(api_base, payload, _base_chain(api_base))
            # 联网降级兜底：兼容模式拿不到 search_info，但 enable_search 本身可用（实测）——
            # 整条地址链都在阿里云域内才注入，避免 DeepSeek 等备用 base 被未知参数 400。
            if (web_search and _provider == llm_provider.PROVIDER_CLOUD
                    and not llm_provider.ollama_active() and _chain and all(
                    "aliyuncs.com" in (b or "") for b in _chain)):
                payload["enable_search"] = True
                payload["search_options"] = {"forced_search": True}
            _base, resp = _post_model(
                _chain, payload,
                {"Authorization": f"Bearer {llm_provider.effective_key(api_key, _provider)}",
                 "Content-Type": "application/json"},
                _ai_read_timeout(), stream=True,
            )
            if resp.status_code == 400 and json_mode:
                logger.warning("AI 网关拒绝 response_format=json_object，降级为普通调用重试")
                # 注意：生成器里 `return x` 不会把 x 交出去（原实现把同步结果吞了），
                # 这里改为 yield 降级结果后结束。
                fallback = _call_model_sync(prompt, api_key, model, api_base,
                                            enable_thinking=enable_thinking, history=history,
                                            max_tokens=max_tokens, system=system)
                yield {"text": fallback, "session_id": None}
                return
            if resp.status_code == 400:
                nxt = _shrink_after_token_400(resp.text[:300], _mt)
                if nxt:
                    logger.warning("AI 网关按 max_tokens=%s 拒绝流式请求，折半到 %s 重试一次"
                                   "（系统配置 AI_MAX_OUTPUT_TOKENS 可固定下来）: %s",
                                   _mt, nxt, resp.text[:160])
                    fallback = _call_model_sync(prompt, api_key, model, api_base,
                                                enable_thinking=enable_thinking, history=history,
                                                max_tokens=nxt, system=system, json_mode=json_mode,
                                                _budget_retry=True)
                    yield {"text": fallback, "session_id": None}
                    return
            if resp.status_code == 400 and fmt == "str":
                continue  # 尝试数组格式
            if resp.status_code != 200:
                logger.error(f"大模型流式调用失败: status={resp.status_code}")
                yield {"text": f"AI 调用失败 (HTTP {resp.status_code})", "session_id": None}
                return

            accumulated_text = ""
            for line in resp.iter_lines():
                if not line:
                    continue
                decoded = line.decode("utf-8") if isinstance(line, bytes) else line
                if decoded.startswith("data:"):  # type: ignore[arg-type]
                    data_str = decoded[5:].strip()  # type: ignore[union-attr]
                    if data_str == "[DONE]":
                        break
                    try:
                        data = json.loads(data_str)
                        if "choices" in data and data["choices"]:
                            delta = data["choices"][0].get("delta", {})
                            chunk_text = delta.get("content", "")
                            if chunk_text:
                                accumulated_text += chunk_text
                                yield {"text": accumulated_text, "session_id": None}
                    except json.JSONDecodeError:
                        continue
            break  # 成功后跳出格式轮询，避免重复请求
        except Exception as e:
            logger.error(f"大模型流式调用异常: {e}")
            yield {"text": f"网络连接错误：{str(e)}", "session_id": None}


# ── 异步调用（非流式，使用 httpx） ──

async def call_ai_async(prompt: str, api_key: str, history: Optional[list] = None,
                        max_tokens: Optional[int] = None, json_mode: bool = False,
                        use_kb: bool = True, kb_query: str = "",
                        model: str = "", temperature: Optional[float] = None) -> str:
    """异步调用 AI，返回完整响应文本（不阻塞工作线程）。

    max_tokens：题目/课件这类长输出必须显式给，否则走服务商默认上限会被静默截断；
    json_mode：要求模型只回 JSON 对象（部分网关不支持，_call_model_async 里会自动降级）。
    """
    if not (api_key or "").strip() and not llm_provider.key_ok(api_key):
        raise ValueError("API Key 为空，请在系统配置中设置 API Key")

    cfg = get_ai_config()
    if not use_kb:
        cfg = get_ai_config(use_agent=False)
    if (api_key or "").strip() and not llm_provider.is_placeholder_key(api_key):
        os.environ["DASHSCOPE_API_KEY"] = api_key
    if cfg["mode"] in ("kb_direct", "kb_local"):
        # 与 call_ai_sync/call_ai_stream 同一口径：两路知识库都先检索再直连生成。
        # 以前只判 kb_direct，本地文库接管时既漏掉检索，又会拿 kb_local 那份只有 mode
        # 的字典去取 cfg["model"] —— 出题/课件这类异步调用当场 KeyError。
        import asyncio
        loop = asyncio.get_running_loop()
        prompt = await loop.run_in_executor(_ai_thread_pool, _augment_with_kb, prompt, kb_query)
        d = get_ai_config(use_agent=False)
        return await _call_model_async(prompt, api_key, (model or "").strip() or d["model"],
                                       d["api_base"], history=history,
                                       max_tokens=max_tokens, json_mode=json_mode,
                                       enable_thinking=False, temperature=temperature)
    else:
        # B3(S-GRADING): model 覆盖供批改等场景独立选模；temperature 固定评分时用 0 保证可复现
        use_model = (model or "").strip() or cfg["model"]
        return await _call_model_async(prompt, api_key, use_model, cfg["api_base"], history=history,
                                       max_tokens=max_tokens, json_mode=json_mode,
                                       enable_thinking=False if not use_kb else None,
                                       temperature=temperature)



async def _call_model_async(prompt: str, api_key: str, model: str, api_base: str,
                            history: Optional[list] = None,
                            max_tokens: Optional[int] = None, json_mode: bool = False,
                            enable_thinking: Optional[bool] = None,
                            temperature: Optional[float] = None,
                            _budget_retry: bool = False) -> str:
    """异步直接调用大模型（OpenAI 兼容接口）"""
    import httpx

    content = prompt if prompt else ""
    fmts = ["hist"] if history else ["str", "array"]
    last_error = None
    _mt = _resolve_max_tokens(max_tokens)
    payload: dict = {}
    for fmt in fmts:
        t0 = time.monotonic()
        if fmt == "hist":
            messages = _hist_messages(history, content)
        elif fmt == "str":
            messages = [{"role": "user", "content": content}]
        else:
            messages = [{"role": "user", "content": [{"type": "text", "text": content}]}]
        try:
            payload = {
                "model": model,
                "messages": messages,
                "stream": False,
            }
            if _mt:
                payload["max_tokens"] = int(_mt)
            if temperature is not None:
                payload["temperature"] = float(temperature)
            if json_mode:
                payload["response_format"] = {"type": "json_object"}
            if enable_thinking is not None and "qwen" in model.lower():
                payload["enable_thinking"] = bool(enable_thinking)
            _chain, _provider = llm_provider.route(api_base, payload, _base_chain(api_base))
            async with httpx.AsyncClient(timeout=_ai_read_timeout()) as client:
                _base, resp = await _apost_model(
                    _chain, client, payload,
                    {"Authorization": f"Bearer {llm_provider.effective_key(api_key, _provider)}",
                     "Content-Type": "application/json"},
                    _ai_read_timeout(),
                )
                if resp.status_code == 200:
                    data = resp.json()
                    choice = (data.get("choices") or [{}])[0]
                    content_out = (choice.get("message") or {}).get("content") or ""
                    usage = data.get("usage") or {}
                    finish = choice.get("finish_reason") or ""
                    logger.info(
                        "AI 响应: model=%s@%s len=%d finish=%s prompt_tokens=%s completion_tokens=%s head=%r",
                        payload.get("model", model), _provider, len(content_out), finish or "-",
                        usage.get("prompt_tokens", "-"), usage.get("completion_tokens", "-"),
                        content_out[:160],
                    )
                    if finish == "length":
                        logger.warning(
                            "AI 输出被 max_tokens=%s 截断（len=%d），结果可能不完整。出题调 "
                            "QUESTION_GEN_TOKENS_*，其它链路调 AI_TOKENS_*（backend/ai_budget.py），"
                            "全站硬上限 AI_MAX_OUTPUT_TOKENS；或减少单次生成量",
                            payload.get("max_tokens", "默认"), len(content_out),
                        )
                    return content_out
                # 网关不支持 response_format 时降级重试，避免整条链路因参数被拒
                if resp.status_code == 400 and json_mode:
                    logger.warning("AI 网关拒绝 response_format=json_object，降级为普通模式重试: %s", resp.text[:200])
                    json_mode = False
                    payload.pop("response_format", None)
                    _base, resp = await _apost_model(
                        [_base], client, payload,
                        {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
                        _ai_read_timeout(),
                    )
                    if resp.status_code == 200:
                        data = resp.json()
                        choice = (data.get("choices") or [{}])[0]
                        content_out = (choice.get("message") or {}).get("content") or ""
                        logger.info("AI 响应(降级后): model=%s len=%d finish=%s head=%r",
                                    model, len(content_out), choice.get("finish_reason") or "-", content_out[:160])
                        return content_out
                if resp.status_code == 400:
                    last_error = resp.text[:300]
                    if not _budget_retry:
                        nxt = _shrink_after_token_400(last_error, _mt)
                        if nxt:
                            logger.warning("AI 网关按 max_tokens=%s 拒绝，折半到 %s 重试一次"
                                           "（想固定就调小 AI_MAX_OUTPUT_TOKENS）: %s",
                                           _mt, nxt, last_error[:160])
                            return await _call_model_async(prompt, api_key, model, api_base,
                                                           history=history, max_tokens=nxt,
                                                           json_mode=json_mode,
                                                           enable_thinking=enable_thinking,
                                                           temperature=temperature,
                                                           _budget_retry=True)
                    continue
                logger.error(f"大模型异步调用失败: status={resp.status_code}, {resp.text[:300]}")
                raise Exception(f"AI 调用失败 (HTTP {resp.status_code})")
        except Exception as e:
            logger.error(
                f"大模型异步调用异常: {ai_error_brief(e)} | model={model} 地址={_host_of(api_base)}"
                f" 等待={time.monotonic() - t0:.1f}s prompt={len(content)}字"
                f" max_tokens={payload.get('max_tokens', '默认(服务商上限)')}"
            )
            raise
    raise Exception(f"AI 调用失败: {last_error}")


# ═══════════════════════════════════════════════════════════════
# 多模态调用（图片+文本混合输入，OpenAI 兼容格式）
# ═══════════════════════════════════════════════════════════════


def is_multimodal_model(model_name: str) -> bool:
    """多模态恒为开。

    对话模型按约定必须支持图片输入（打不了图的模型由 image_model_router 自动回落视觉模型），
    所以不再提供"是否多模态"的开关——少一个能配错的地方。
    """
    return True


def _build_multimodal_content(
    prompt: str,
    image_paths: list[str] | None = None,
) -> list[dict[str, Any]]:
    """构建多模态 messages 的 content 数组（OpenAI 兼容格式）"""
    content = []

    # 添加图片（本地文件 → base64 data URI）
    if image_paths:
        for img_path in image_paths:
            if not img_path or not os.path.exists(img_path):
                continue
            try:
                mime = _get_multimodal_mime(img_path)
                with open(img_path, "rb") as f:
                    import base64
                    b64 = base64.b64encode(f.read()).decode("utf-8")
                content.append({
                    "type": "image_url",
                    "image_url": {"url": f"data:{mime};base64,{b64}"}
                })
            except Exception as e:
                logger.warning(f"图片编码失败 {img_path}: {e}")

    # 添加文本（放在最后）
    content.append({"type": "text", "text": prompt})

    return content


def _get_multimodal_mime(file_path: str) -> str:
    """根据文件扩展名返回 MIME 类型"""
    ext = os.path.splitext(file_path.lower())[1]
    mime_map = {
        '.jpg': 'image/jpeg', '.jpeg': 'image/jpeg',
        '.png': 'image/png', '.gif': 'image/gif',
        '.bmp': 'image/bmp', '.tiff': 'image/tiff',
        '.tif': 'image/tiff', '.webp': 'image/webp',
    }
    return mime_map.get(ext, 'image/jpeg')


def call_multimodal_stream(
    prompt: str,
    api_key: str,
    model: str,
    api_base: str,
    image_paths: list[str] | None = None,
    history: list[dict[str, str]] | None = None,
):
    """多模态流式调用（OpenAI 兼容接口），yield {"text": str, "session_id": None}

    支持图片+文本同时输入，适用于带视觉能力的对话模型（见系统配置「模型与端点」）。
    history：多轮上下文（仅 user/assistant 两条角色；学伴/助教带图追问不再从零上下文）。
    """
    import requests as sync_requests

    content = _build_multimodal_content(prompt, image_paths)
    messages: list[dict] = []
    for item in (history or []):
        if not isinstance(item, dict):
            continue
        role = str(item.get("role") or "")
        text = str(item.get("content") or "").strip()
        if role in ("user", "assistant") and text:
            messages.append({"role": role, "content": text})
    messages.append({"role": "user", "content": content})
    payload = {
        "model": model,
        "messages": messages,
        "stream": True,
    }
    _chain, _provider = llm_provider.route(api_base, payload, [api_base])

    try:
        resp = sync_requests.post(
            f"{_chain[0]}/chat/completions",
            headers={"Authorization": f"Bearer {llm_provider.effective_key(api_key, _provider)}",
                     "Content-Type": "application/json"},
            json=payload,
            stream=True,
            timeout=_ai_read_timeout(),
        )
        if resp.status_code != 200:
            logger.error(f"多模态流式调用失败: status={resp.status_code}, {resp.text[:300]}")
            yield {"text": f"AI 调用失败 (HTTP {resp.status_code})", "session_id": None}
            return

        full_text = ""
        for line in resp.iter_lines():
            if not line:
                continue
            decoded = line.decode("utf-8") if isinstance(line, bytes) else line
            if decoded.startswith("data:"):  # type: ignore[arg-type]
                data_str = decoded[5:].strip()  # type: ignore[union-attr]
                if data_str == "[DONE]":
                    break
                try:
                    data = json.loads(data_str)
                    if "choices" in data and data["choices"]:
                        delta = data["choices"][0].get("delta", {})
                        content_piece = delta.get("content", "")
                        if content_piece:
                            full_text += content_piece
                            yield {"text": full_text, "session_id": None}
                except json.JSONDecodeError:
                    continue
    except Exception as e:
        logger.error(f"多模态流式调用异常: {e}")
        _fr = llm_provider.friendly_chain_error(_chain, e) if _provider == llm_provider.PROVIDER_OLLAMA else None
        yield {"text": _fr.args[0] if _fr else f"网络连接错误：{str(e)}", "session_id": None}


def call_multimodal_sync(
    prompt: str,
    api_key: str,
    model: str,
    api_base: str,
    image_paths: list[str] | None = None,
) -> str:
    """多模态同步调用（OpenAI 兼容接口），返回完整文本"""
    import requests as sync_requests

    content = _build_multimodal_content(prompt, image_paths)
    payload = {
        "model": model,
        "messages": [{"role": "user", "content": content}],
        "stream": False,
    }
    _chain, _provider = llm_provider.route(api_base, payload, [api_base])

    try:
        resp = sync_requests.post(
            f"{_chain[0]}/chat/completions",
            headers={"Authorization": f"Bearer {llm_provider.effective_key(api_key, _provider)}",
                     "Content-Type": "application/json"},
            json=payload,
            timeout=(30, _ai_read_timeout()),
        )
        if resp.status_code == 200:
            data = resp.json()
            return data["choices"][0]["message"]["content"]
        # 把响应体带进异常：只报"HTTP 404"时，日志里看不出是模型名写错、鉴权失败还是端点不对
        logger.error(f"多模态同步调用失败: status={resp.status_code}, model={model}, {resp.text[:300]}")
        raise Exception(f"AI 多模态调用失败 (HTTP {resp.status_code}: {resp.text[:160]})")
    except Exception as e:
        logger.error(f"多模态同步调用异常: {e}")
        _fr = llm_provider.friendly_chain_error(_chain, e) if _provider == llm_provider.PROVIDER_OLLAMA else None
        if _fr is not None:
            raise _fr from e
        raise
