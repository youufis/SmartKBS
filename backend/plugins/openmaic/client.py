"""OpenMAIC 插件 · 云端 HTTP 客户端（Bearer 单鉴权，禁止匿名 cookie 降级）

PoC 实测教训：匿名 cookie 模式下每次进程重启都会变成新 owner，进行中的任务会
"失联"（poll 404）。本客户端只带 Authorization 头，绝不落地/复用服务端 cookie。

2026-12-30 上游升级（OpenMAIC 撤旧路由，改走 Runtime 契约 /api/v1/**）：
  · 课程清单  GET  /api/v1/courses（limit/cursor 分页，返回 courses[]）
  · 课程快照  GET  /api/v1/courses/{id}/snapshot（只有场景目录，无正文）
  · 场景正文  GET  /api/v1/courses/{id}/scenes?ids=…（一次装不下时 remaining 点名续要）
  · 整份课程  GET  /api/persistence/documents/{id}（stage + scenes + outline，即旧的 stage.json）
  · 删除课程  POST /api/v1/courses/{id}/delete
  · 重试生成  POST /api/v1/generations/{runId}/retry
  · 素材上传  POST /api/v1/materials → PUT /api/v1/materials/{id}/parts/{n} → POST …/complete
  · 素材进度  GET  /api/v1/materials/{id}/snapshot（processing: idle|pending|running|done|failed）
  · 素材删除  POST /api/v1/materials/{id}/delete
写命令一律带 Idempotency-Key 头（Runtime 契约：同键重放只生效一次）。
旧路由（/api/stages、/api/stages/{id}、/manifest、/scenes、/api/materials）已撤：请求落到
Next.js 的 404 网页（text/html，200 KB+）。所以本客户端有两条纪律：
  1) 非 JSON 的响应体绝不进用户可见的报错文案 —— _classify 只认 JSON 里的 message 字段；
  2) 2xx 但不是 JSON 也当上游异常（KIND_UPSTREAM），别把网页当数据往下传。
对外返回形状尽量保持旧口径（list_stages 的 isOwner、get_material 的 extraction…），
router / service / 前端不必跟着改字段名。
"""
from __future__ import annotations

import hashlib
import re
import uuid
from typing import Any
from urllib.parse import quote

import httpx

from backend.plugins.openmaic import config as cfg

# 错误分类：router/service 按 kind 决定文案与后续动作
KIND_AUTH = "auth"              # 401 访问码无效
KIND_QUOTA = "quota"            # 403 当日额度用尽
KIND_CONFIG = "config"          # 400 模型/服务端配置类
KIND_BUSY = "busy"              # 429 上游并发满
KIND_NOT_FOUND = "not_found"    # 404 任务/资源不存在（终态）
KIND_BAD_REQUEST = "bad_request"
KIND_NETWORK = "network"
KIND_SERVER = "server"
KIND_UNKNOWN = "unknown"
KIND_UPSTREAM = "upstream"      # 云端回的是网页/非接口数据（多为云引擎升级后旧接口被撤）

# 一整页 HTML（Next.js 404 页 / 网关错误页）的特征：只用来判断"这不是接口 JSON"，绝不回显
_HTML_RE = re.compile(r"<\s*(?:!doctype|html|head|body|meta|title|script|style|link)\b", re.I)
_PART_BYTES = 8 * 1024 * 1024   # 上游 MATERIAL_PART_BYTES：除最后一片外，每片 8 MiB


class MaicError(Exception):
    def __init__(self, kind: str, message: str, status: int | None = None,
                 error_code: str = ""):
        super().__init__(message)
        self.kind = kind
        self.message = message
        self.status = status
        self.error_code = error_code

    def __repr__(self) -> str:  # 不携带密钥
        return f"MaicError({self.kind}, http={self.status}, code={self.error_code})"


def _headers() -> dict[str, str]:
    return {"Authorization": f"Bearer {cfg.api_key()}"}


def _idem() -> dict[str, str]:
    """写命令的幂等键（Runtime 契约：Idempotency-Key 头，同键重放只生效一次）。"""
    return {"Idempotency-Key": uuid.uuid4().hex}


def _quote_id(value: Any) -> str:
    return quote(str(value or ""), safe="")


def _squash(raw: Any, limit: int = 160) -> str:
    return re.sub(r"\s+", " ", str(raw or "")).strip()[:limit]


def _upstream_message(status: int) -> str:
    if status == 404:
        return ("云端接口不存在（HTTP 404）：云引擎可能已升级并撤换了旧接口，"
                "请联系管理员更新互动课堂插件")
    return f"云端返回了网页而不是接口数据（HTTP {status}）：云引擎接口可能已变更"


def _classify(status: int, body: Any) -> tuple[str, str, str]:
    """HTTP 状态 + 响应体 → (kind, 给用户看的文案, 云端错误码)。

    body 是 JSON(dict) 才取里面的 message；是字符串（HTML 网页 / 纯文本网关页）时一律
    不把原文当文案 —— 以前 404 网页的前 200 个字符会原样出现在页头红签里。
    """
    code = ""
    msg = ""
    html = False
    if isinstance(body, dict):
        err = body.get("error")
        if isinstance(err, dict):          # {"error":{"code":..,"message":..}}
            code, msg = str(err.get("code") or ""), str(err.get("message") or "")
        elif isinstance(err, str):         # {"error": "…", "errorCode": "…"}
            code, msg = str(body.get("errorCode") or ""), err
        else:
            guess = body.get("message") or body.get("detail") or ""
            msg = guess if isinstance(guess, str) else ""
    else:
        raw = str(body or "")
        html = bool(_HTML_RE.search(raw))
        msg = "" if html else raw
    msg = _squash(msg)
    if status == 401:
        return KIND_AUTH, "访问码无效或已失效，请到 open.maic.chat 重新生成并更新系统配置", code
    if status == 403:
        if "quota" in msg.lower():
            return KIND_QUOTA, "今日云端生成额度已用完（上游按天重置）", code
        return KIND_AUTH, ("访问码被云端拒绝：" + msg) if msg else "访问码被云端拒绝（HTTP 403）", code
    if status == 429:
        if code == "ACTIVE_RUN_LIMIT" or "active" in msg.lower():
            return KIND_BUSY, "该访问码的进行中任务已达上限，排队等待", code
        return KIND_BUSY, msg or "请求过于频繁，稍后自动重试", code
    if status == 400:
        if code in ("MISSING_MODEL", "MISSING_API_KEY", "INVALID_URL", "MODEL_CONFIG_INVALID"):
            return KIND_CONFIG, f"云端模型配置缺失（{code}），请联系 OpenMAIC 账号管理员处理", code
        return KIND_BAD_REQUEST, msg or "请求被云端拒绝", code
    if status == 404:
        if html:                           # 路由级 404（网页）：接口没了，不是"这个资源不存在"
            return KIND_UPSTREAM, _upstream_message(status), code
        # 新契约的资源 404 只回 "Not found" / "@openmaic/storage: document not found" 这类内部
        # 英文串，不往界面上搬；保留云端自己写清缘由的（如 "Classroom generation job not found"）
        low = msg.lower()
        if not msg or low == "not found" or low.startswith("@openmaic/") or "document not found" in low:
            return KIND_NOT_FOUND, "云端找不到该内容（可能已被删除，或当前访问码看不到）", code
        return KIND_NOT_FOUND, msg, code
    if status >= 500:
        return KIND_SERVER, "云端暂时不可用，将自动重试", code
    if html:
        return KIND_UPSTREAM, _upstream_message(status), code
    return KIND_UNKNOWN, msg or f"HTTP {status}", code


def _request(method: str, path: str, *, json_body: Any = None, content: bytes | None = None,
             headers: dict | None = None, timeout: float = 30.0) -> tuple[int, dict]:
    url = cfg.base_url() + path
    hd = _headers()
    if headers:
        hd.update(headers)
    try:
        with httpx.Client(timeout=timeout, follow_redirects=False) as client:
            r = client.request(method, url, json=json_body, content=content, headers=hd)
    except httpx.RequestError as e:
        raise MaicError(KIND_NETWORK, f"无法连接 open.maic.chat：{type(e).__name__}") from e
    ctype = (r.headers.get("content-type") or "").lower()
    body: Any
    if "json" in ctype:
        try:
            body = r.json()
        except Exception:
            body = r.text
    else:
        body = r.text
    if r.status_code >= 400:
        kind, msg, code = _classify(r.status_code, body)
        raise MaicError(kind, msg, r.status_code, code)
    if not isinstance(body, dict):
        # 2xx 却不是 JSON：多半是网关/升级提示页/登录页的网页 —— 不能当数据往下传
        raise MaicError(KIND_UPSTREAM, _upstream_message(r.status_code), r.status_code, "")
    return r.status_code, body


# ── 只读探测 ──

def health() -> dict:
    _, b = _request("GET", "/api/health", timeout=15.0)
    return b


def capabilities() -> dict:
    _, b = _request("GET", "/api/generate-classroom/capabilities", timeout=20.0)
    return b


def _norm_course(c: dict) -> dict:
    """GET /api/v1/courses 的条目 → 旧 /api/stages 条目口径（isOwner ← owned）。"""
    item: dict[str, Any] = {
        "id": str(c.get("id") or ""),
        "name": str(c.get("name") or ""),
        "sceneCount": int(c.get("sceneCount") or 0),
        "createdAt": int(c.get("createdAt") or 0),
        "updatedAt": int(c.get("updatedAt") or 0),
        "isOwner": bool(c.get("owned", True)),
    }
    if c.get("viewCount") is not None:     # 新契约不提供浏览量；真有就带上，没有就不编
        item["viewCount"] = int(c.get("viewCount") or 0)
    return item


def list_stages() -> list[dict]:
    """云端课程清单（GET /api/v1/courses，游标分页）。"""
    out: list[dict] = []
    cursor, pages = "", 0
    while pages < 20:
        q = "/api/v1/courses?limit=500"
        if cursor:
            q += "&cursor=" + quote(cursor, safe="")
        _, b = _request("GET", q, timeout=25.0)
        for c in b.get("courses") or []:
            if isinstance(c, dict) and c.get("id"):
                out.append(_norm_course(c))
        cursor = str(b.get("nextCursor") or "")
        pages += 1
        if not cursor:
            break
    return out


# ── 生成任务 ──

def submit_generation(requirement: str, material_ids: list[str] | None = None) -> dict:
    payload: dict[str, Any] = {"requirement": requirement}
    if material_ids:
        payload["materialIds"] = material_ids
    _, b = _request("POST", "/api/generate-classroom", json_body=payload, timeout=45.0)
    if not (b.get("jobId") or b.get("runId")):
        raise MaicError(KIND_UNKNOWN, "云端未返回任务标识", None, "")
    return b


def poll_job(job_id: str) -> dict:
    _, b = _request("GET", f"/api/generate-classroom/{_quote_id(job_id)}", timeout=25.0)
    return b


def retry_run(run_id: str, command_id: str, media_element_id: str | None = None) -> dict:
    """重跑失败步骤（POST /api/v1/generations/{runId}/retry）。body 必须是 JSON 对象。"""
    body: dict[str, Any] = {}
    if media_element_id:
        body["media"] = {"elementId": media_element_id}
    _, b = _request("POST", f"/api/v1/generations/{_quote_id(run_id)}/retry",
                    json_body=body, headers={"Idempotency-Key": command_id}, timeout=30.0)
    return b


# ── 产物回收（正文归档）──

def get_stage(stage_id: str) -> dict:
    """整份课程文档 {stage, scenes, dslVersion, outline} —— 与旧 GET /api/stages/{id} 同形。"""
    _, b = _request("GET", f"/api/persistence/documents/{_quote_id(stage_id)}", timeout=30.0)
    return b


def get_manifest(stage_id: str) -> dict:
    """场景目录（id + order）。旧 /manifest 路由已撤，由课程快照合成。"""
    _, b = _request("GET", f"/api/v1/courses/{_quote_id(stage_id)}/snapshot", timeout=30.0)
    scenes = [s for s in (b.get("scenes") or []) if isinstance(s, dict) and s.get("id")]
    scenes.sort(key=lambda s: (s.get("order") or 0))
    return {"rev": b.get("seq"),
            "scenes": [{"id": str(s["id"]), "order": s.get("order") or i + 1}
                       for i, s in enumerate(scenes)]}


def _flatten_scenes(b: dict) -> list[dict]:
    """GET /api/v1/courses/{id}/scenes 的 {scenes:[{id,seq,content}], remaining} → 旧 scenes[] 正文。"""
    out: list[dict] = []
    for s in b.get("scenes") or []:
        if not isinstance(s, dict):
            continue
        inner = s.get("content")
        out.append(inner if isinstance(inner, dict) else s)
    return out


def get_scenes(stage_id: str, scene_ids: list[str]) -> dict:
    """场景正文。一次装不下时上游在 remaining 里点名继续要（8 MiB 一段）。"""
    out: list[dict] = []
    todo = [str(x) for x in (scene_ids or []) if x]
    rounds = 0
    while todo and rounds < 50:
        ids = ",".join(quote(x, safe="") for x in todo)
        _, b = _request("GET", f"/api/v1/courses/{_quote_id(stage_id)}/scenes?ids={ids}",
                        timeout=60.0)
        out.extend(_flatten_scenes(b))
        todo = [str(x) for x in (b.get("remaining") or []) if x]
        rounds += 1
    return {"scenes": out}


def delete_stage(stage_id: str) -> dict:
    """删除云端课程（POST /api/v1/courses/{id}/delete）。不存在时抛 not_found。"""
    _, b = _request("POST", f"/api/v1/courses/{_quote_id(stage_id)}/delete",
                    json_body={}, headers=_idem(), timeout=25.0)
    return b


# ── 素材（附件 / 知识库资料包）──

def _norm_material(snap: dict) -> dict:
    """素材快照 → 旧的 {"material": {…extraction:{status,…}}} 形状。

    上游 processing: idle|pending|running|done|failed；旧口径：extracting / ready / failed。
    """
    proc = str(snap.get("processing") or "").lower()
    status = {"done": "ready", "failed": "failed"}.get(proc, "extracting")
    mime = str(snap.get("mimeType") or "")
    kind = "media" if mime.startswith(("image/", "video/", "audio/")) else "document"
    return {"material": {
        "id": str(snap.get("id") or ""),
        "originalName": str(snap.get("originalName") or snap.get("name") or ""),
        "bytes": int(snap.get("bytes") or 0),
        "mime": mime,
        "mediaKind": kind,
        "extraction": {"status": status,
                       "pageCount": int(snap.get("pageCount") or 0),
                       "textChars": int(snap.get("textChars") or 0),
                       "imageCount": len(snap.get("images") or [])},
    }}


def upload_material(data: bytes, filename: str, mime: str) -> dict:
    """上传素材 → {"materialId": …}。

    新契约三步：注册（POST /api/v1/materials）→ 分片 PUT（每片 ≤ partBytes，默认 8 MiB）
    → 完成（POST …/complete，云端开始解析）。hash 随注册报上去，云端在完成时校验。
    """
    data = bytes(data or b"")
    if not data:
        raise MaicError(KIND_BAD_REQUEST, "文件是空的", None, "")
    reg: dict[str, Any] = {"name": filename, "bytes": len(data),
                           "sha256": hashlib.sha256(data).hexdigest()}
    if mime and mime != "application/octet-stream":   # 泛类型别报：留给云端按文件名判
        reg["mimeType"] = mime
    _, receipt = _request("POST", "/api/v1/materials", json_body=reg, headers=_idem(), timeout=30.0)
    mid = str((receipt.get("resource") or {}).get("id") or receipt.get("materialId")
              or receipt.get("id") or "").strip()
    if not mid:
        raise MaicError(KIND_UNKNOWN, "云端未返回素材标识", None, "")
    _, snap = _request("GET", f"/api/v1/materials/{_quote_id(mid)}/snapshot", timeout=25.0)
    part_bytes = int((snap.get("upload") or {}).get("partBytes") or _PART_BYTES)
    part_bytes = max(1, min(part_bytes, _PART_BYTES))
    for number, off in enumerate(range(0, len(data), part_bytes), start=1):
        chunk = data[off:off + part_bytes]
        _request("PUT", f"/api/v1/materials/{_quote_id(mid)}/parts/{number}", content=chunk,
                 headers={"Content-Type": "application/octet-stream"}, timeout=120.0)
    _request("POST", f"/api/v1/materials/{_quote_id(mid)}/complete", json_body={},
             headers=_idem(), timeout=30.0)
    return {"materialId": mid,
            "originalName": str(snap.get("originalName") or filename),
            "bytes": int(snap.get("bytes") or len(data)),
            "mime": str(snap.get("mimeType") or mime),
            "mediaKind": ("media" if str(snap.get("mimeType") or mime).startswith(
                ("image/", "video/", "audio/")) else "document"),
            "extraction": {"status": "extracting"}}


def get_material(material_id: str) -> dict:
    """素材解析进度（GET /api/v1/materials/{id}/snapshot）。"""
    _, snap = _request("GET", f"/api/v1/materials/{_quote_id(material_id)}/snapshot", timeout=20.0)
    return _norm_material(snap)


def delete_material(material_id: str) -> dict:
    """删除云端素材（POST /api/v1/materials/{id}/delete）。不存在当已删（含未完成的上传）。"""
    try:
        _, b = _request("POST", f"/api/v1/materials/{_quote_id(material_id)}/delete",
                        json_body={}, headers=_idem(), timeout=20.0)
        return {"deleted": True, "receipt": b}
    except MaicError as e:
        if e.kind == KIND_NOT_FOUND:
            return {"deleted": True, "already": True}   # 已删 / 上传未完成已被云端回收
        raise
