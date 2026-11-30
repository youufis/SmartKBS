"""OpenMAIC 插件 · 云端 HTTP 客户端（Bearer 单鉴权，禁止匿名 cookie 降级）

PoC 实测教训：匿名 cookie 模式下每次进程重启都会变成新 owner，进行中的任务会
"失联"（poll 404）。本客户端只带 Authorization 头，绝不落地/复用服务端 cookie。
"""
from __future__ import annotations

from typing import Any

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


def _classify(status: int, body: dict | str) -> tuple[str, str, str]:
    code = ""
    msg = ""
    if isinstance(body, dict):
        err = body.get("error")
        if isinstance(err, dict):          # {"error":{"code":..,"message":..}}
            code, msg = err.get("code", ""), err.get("message", "")
        elif isinstance(err, str):         # {"error": "…", "errorCode": "…"}
            code, msg = body.get("errorCode", ""), err
        else:
            msg = body.get("message", "") or str(body)[:200]
    else:
        msg = str(body)[:200]
    if status == 401:
        return KIND_AUTH, "访问码无效或已失效，请到 open.maic.chat 重新生成并更新系统配置", code
    if status == 403:
        if "quota" in msg.lower():
            return KIND_QUOTA, "今日云端生成额度已用完（上游按天重置）", code
        return KIND_AUTH, "访问码被云端拒绝：" + msg, code
    if status == 429:
        if code == "ACTIVE_RUN_LIMIT" or "active" in msg.lower():
            return KIND_BUSY, "该访问码的进行中任务已达上限，排队等待", code
        return KIND_BUSY, msg or "请求过于频繁，稍后自动重试", code
    if status == 400:
        if code in ("MISSING_MODEL", "MISSING_API_KEY", "INVALID_URL", "MODEL_CONFIG_INVALID"):
            return KIND_CONFIG, f"云端模型配置缺失（{code}），请联系 OpenMAIC 账号管理员处理", code
        return KIND_BAD_REQUEST, msg or "请求被云端拒绝", code
    if status == 404:
        return KIND_NOT_FOUND, msg or "任务在云端不存在", code
    if status >= 500:
        return KIND_SERVER, "云端暂时不可用，将自动重试", code
    return KIND_UNKNOWN, msg or f"HTTP {status}", code


def _request(method: str, path: str, *, json_body: Any = None, content: bytes = None,
             headers: dict | None = None, timeout: float = 30.0) -> tuple[int, Any]:
    url = cfg.base_url() + path
    hd = _headers()
    if headers:
        hd.update(headers)
    try:
        with httpx.Client(timeout=timeout, follow_redirects=False) as client:
            r = client.request(method, url, json=json_body, content=content, headers=hd)
    except httpx.RequestError as e:
        raise MaicError(KIND_NETWORK, f"无法连接 open.maic.chat：{type(e).__name__}") from e
    ctype = r.headers.get("content-type", "")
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
    return r.status_code, body


# ── 只读探测 ──

def health() -> dict:
    _, b = _request("GET", "/api/health", timeout=15.0)
    return b if isinstance(b, dict) else {}


def capabilities() -> dict:
    _, b = _request("GET", "/api/generate-classroom/capabilities", timeout=20.0)
    return b if isinstance(b, dict) else {}


def list_stages() -> list[dict]:
    _, b = _request("GET", "/api/stages", timeout=20.0)
    if isinstance(b, dict):
        return b.get("stages", []) or []
    return []


# ── 生成任务 ──

def submit_generation(requirement: str, material_ids: list[str] | None = None) -> dict:
    payload: dict[str, Any] = {"requirement": requirement}
    if material_ids:
        payload["materialIds"] = material_ids
    _, b = _request("POST", "/api/generate-classroom", json_body=payload, timeout=45.0)
    if not isinstance(b, dict) or not (b.get("jobId") or b.get("runId")):
        raise MaicError(KIND_UNKNOWN, "云端未返回任务标识", None, "")
    return b


def poll_job(job_id: str) -> dict:
    _, b = _request("GET", f"/api/generate-classroom/{job_id}", timeout=25.0)
    return b if isinstance(b, dict) else {}


def retry_run(run_id: str, command_id: str, media_element_id: str | None = None) -> dict:
    body: dict[str, Any] = {"commandId": command_id}
    if media_element_id:
        body["media"] = {"elementId": media_element_id}
    _, b = _request("POST", f"/api/generation-runs/{run_id}/retry", json_body=body, timeout=30.0)
    return b if isinstance(b, dict) else {}


# ── 产物回收（正文归档）──

def get_stage(stage_id: str) -> dict:
    _, b = _request("GET", f"/api/stages/{stage_id}", timeout=30.0)
    return b if isinstance(b, dict) else {}


def get_manifest(stage_id: str) -> dict:
    _, b = _request("GET", f"/api/stages/{stage_id}/manifest", timeout=30.0)
    return b if isinstance(b, dict) else {}


def get_scenes(stage_id: str, scene_ids: list[str]) -> dict:
    ids = ",".join(scene_ids[:200])
    _, b = _request("GET", f"/api/stages/{stage_id}/scenes?ids={ids}", timeout=60.0)
    return b if isinstance(b, dict) else {}


# ── 素材（P3 素材桥使用，此处先封装备用）──

def upload_material(data: bytes, filename: str, mime: str) -> dict:
    import urllib.parse as up
    _, b = _request("POST", "/api/materials", content=data, timeout=120.0, headers={
        "Content-Type": mime,
        "X-Material-Filename": up.quote(filename),
    })
    return b if isinstance(b, dict) else {}


def get_material(material_id: str) -> dict:
    _, b = _request("GET", f"/api/materials/{material_id}", timeout=20.0)
    return b if isinstance(b, dict) else {}


def delete_material(material_id: str) -> dict:
    try:
        _, b = _request("DELETE", f"/api/materials/{material_id}", timeout=20.0)
        return b if isinstance(b, dict) else {}
    except MaicError as e:
        if e.kind == KIND_NOT_FOUND:
            return {"deleted": True, "already": True}   # 24h TTL 已回收
        raise


def delete_stage(stage_id: str) -> dict:
    """删除云端课程（实测端点存在且幂等：不存在也返回 ok）。"""
    _, b = _request("DELETE", f"/api/stages/{stage_id}", timeout=25.0)
    return b if isinstance(b, dict) else {}
