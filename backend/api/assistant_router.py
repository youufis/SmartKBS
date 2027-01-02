# -*- coding: utf-8 -*-
"""教学助手（教师/管理员）的模板与偏好 API（P2 · T5）

  GET  /api/assistant/prefs      → {templates: [...], prefs: {...}}
  PUT  /api/assistant/templates  → 整体替换当前用户的模板（最多 20 条，单条正文 ≤ 500 字）
  PUT  /api/assistant/prefs      → 更新助教偏好（学段 / 默认学科 / 默认时长 / 默认总分）

仅 role in (0, 1) 可用；模板属于本人（按 owner_username 隔离）。
prefs_prompt_block() 供 system 提示词注入「教师偏好」。
"""
from __future__ import annotations

import json
import re
from datetime import datetime
from typing import Any, Optional

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from backend.api.dependencies import get_current_user
from backend.database import execute_query, execute_insert_update

router = APIRouter()

MAX_TEMPLATES = 20
MAX_TITLE = 30
MAX_BODY = 500
_PREF_TEXT_KEYS = ("stage", "subject")
_PREF_INT_KEYS = ("default_duration", "default_total")


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _staff(request: Request) -> dict[str, Any]:
    user = get_current_user(request)
    if user.get("role") not in (0, 1):
        raise HTTPException(status_code=403, detail="教学助手模板与偏好仅教师/管理员可用")
    return user


def get_templates(username: str) -> list[dict[str, Any]]:
    try:
        rows = execute_query(
            "SELECT id, title, body, sort_order FROM assistant_templates WHERE owner_username=? "
            "ORDER BY sort_order ASC, id ASC",
            (username,),
        )
    except Exception:
        return []
    return [{"id": int(r[0]), "title": str(r[1] or ""), "body": str(r[2] or ""), "sort_order": int(r[3] or 0)}
            for r in rows or []]


def get_prefs(username: str) -> dict[str, Any]:
    out: dict[str, Any] = {"stage": "", "subject": "", "default_duration": 0, "default_total": 0}
    try:
        rows = execute_query("SELECT prefs_json FROM assistant_prefs WHERE username=?", (username,))
    except Exception:
        rows = []
    if rows and rows[0][0]:
        try:
            data = json.loads(rows[0][0])
            if isinstance(data, dict):
                for k in _PREF_TEXT_KEYS:
                    v = str(data.get(k) or "").strip()
                    if v:
                        out[k] = v[:40]
                for k in _PREF_INT_KEYS:
                    try:
                        n = int(data.get(k) or 0)
                    except (TypeError, ValueError):
                        n = 0
                    if n > 0:
                        out[k] = n
        except Exception:
            pass
    return out


def save_prefs(username: str, patch: dict[str, Any]) -> dict[str, Any]:
    cur = get_prefs(username)
    for k in _PREF_TEXT_KEYS:
        if k in patch and patch[k] is not None:
            cur[k] = str(patch[k]).strip()[:40]
    for k in _PREF_INT_KEYS:
        if k in patch and patch[k] is not None:
            try:
                n = int(patch[k])
            except (TypeError, ValueError):
                raise HTTPException(status_code=400, detail=f"{k} 需为整数")
            if n < 0 or n > (600 if k == "default_duration" else 1000):
                raise HTTPException(status_code=400, detail=f"{k} 超出范围")
            cur[k] = n
    execute_insert_update(
        "INSERT INTO assistant_prefs (username, prefs_json, updated_at) VALUES (?, ?, ?) "
        "ON CONFLICT(username) DO UPDATE SET prefs_json=excluded.prefs_json, updated_at=excluded.updated_at",
        (username, json.dumps(cur, ensure_ascii=False), _now()),
    )
    return cur


def prefs_prompt_block(username: str) -> str:
    """system 提示词里的「教师偏好」段（未设置返回空串）"""
    try:
        p = get_prefs(username)
    except Exception:
        return ""
    bits = []
    if p.get("stage"):
        bits.append(f"学段：{p['stage']}")
    if p.get("subject"):
        bits.append(f"默认学科：{p['subject']}")
    if p.get("default_duration") or p.get("default_total"):
        bits.append(f"默认卷面：{p.get('default_duration') or '—'} 分钟 / {p.get('default_total') or '—'} 分")
    if not bits:
        return ""
    return ("\n\n## 教师偏好（教师长期设置；与问题冲突时以本次问题为准）\n- " + "；".join(bits))


# ── API ──

class TemplateIn(BaseModel):
    id: Optional[int] = None
    title: str = ""
    body: str = ""


class TemplatesPut(BaseModel):
    templates: list[TemplateIn] = []


class PrefsPut(BaseModel):
    stage: Optional[str] = None
    subject: Optional[str] = None
    default_duration: Optional[int] = None
    default_total: Optional[int] = None


class TemplateSuggestIn(BaseModel):
    idea: str = ""


class FillSuggestIn(BaseModel):
    body: str = ""


@router.get("/prefs", summary="教学助手：我的模板与偏好")
async def api_get_prefs(request: Request):
    user = _staff(request)
    return {"templates": get_templates(user["username"]), "prefs": get_prefs(user["username"])}


@router.put("/templates", summary="教学助手：整体替换我的模板")
async def api_put_templates(req: TemplatesPut, request: Request):
    user = _staff(request)
    username = user["username"]
    items = req.templates or []
    if len(items) > MAX_TEMPLATES:
        raise HTTPException(status_code=400, detail=f"最多保存 {MAX_TEMPLATES} 个模板")
    cleaned: list[tuple[str, str]] = []
    for i, t in enumerate(items):
        title = str(t.title or "").strip()
        body = str(t.body or "").strip()
        if not title or len(title) > MAX_TITLE:
            raise HTTPException(status_code=400, detail=f"第 {i + 1} 个模板的标题需为 1-{MAX_TITLE} 个字")
        if "{{" in title or "}}" in title:
            # 占位符只写在正文：写在标题里会原样显示在按钮上，且点击时不会触发「填表」
            raise HTTPException(status_code=400, detail=f"模板「{title}」的标题不能含 {{{{}}}} 占位符 —— 占位符请写在正文里")
        if not body or len(body) > MAX_BODY:
            raise HTTPException(status_code=400, detail=f"模板「{title}」的正文需为 1-{MAX_BODY} 个字")
        cleaned.append((title, body))
    now = _now()
    execute_insert_update("DELETE FROM assistant_templates WHERE owner_username=?", (username,))
    for i, (title, body) in enumerate(cleaned):
        execute_insert_update(
            "INSERT INTO assistant_templates (owner_username, title, body, sort_order, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (username, title, body, i, now, now),
        )
    return {"templates": get_templates(username)}


@router.put("/prefs", summary="教学助手：更新助教偏好")
async def api_put_prefs(req: PrefsPut, request: Request):
    user = _staff(request)
    patch = {k: getattr(req, k) for k in ("stage", "subject", "default_duration", "default_total")
             if getattr(req, k) is not None}
    prefs = save_prefs(user["username"], patch)
    return {"prefs": prefs}


# ── AI 帮写模板（P2+）：一句话需求 → 标题 + 正文（含 {{占位符}}）──

_IDEA_MAX = 120


@router.post("/templates/suggest", summary="AI 帮写模板：一句话需求 → 标题 + 正文")
async def api_suggest_template(req: TemplateSuggestIn, request: Request):
    user = _staff(request)
    username = user["username"]
    idea = str(req.idea or "").strip()
    if not idea:
        raise HTTPException(status_code=400, detail="先说说你想要什么样的模板，例如「出卷模板」「学情分析模板」")
    if len(idea) > _IDEA_MAX:
        raise HTTPException(status_code=400, detail=f"需求描述最多 {_IDEA_MAX} 个字，说重点就行")

    from backend.api.chat_router import get_api_keys
    api_key, _ = get_api_keys(username)
    if not api_key:
        raise HTTPException(status_code=400, detail="API Key 未配置，请管理员在「系统配置」中填写")

    from backend.ai_budget import budget
    from backend.api.ai_service import call_ai_async
    from backend.json_repair import try_parse_repaired
    from backend.prompts.companion import TEMPLATE_SUGGEST_PROMPT

    prefs = get_prefs(username)
    existing = "、".join(t["title"] for t in get_templates(username)[:8]) or "（暂无）"
    prompt = TEMPLATE_SUGGEST_PROMPT.format(
        idea=idea, stage=prefs.get("stage") or "未指定",
        subject=prefs.get("subject") or "未指定", existing=existing,
    )
    try:
        raw = await call_ai_async(prompt, api_key, max_tokens=budget("assistant_template"),
                                  json_mode=True, use_kb=False, temperature=0.4)
    except Exception as e:  # noqa: BLE001
        raise HTTPException(status_code=502, detail=f"AI 帮写失败：{e}")
    data = try_parse_repaired(raw or "")
    if not isinstance(data, dict):
        raise HTTPException(status_code=502, detail="AI 返回格式不对，请再试一次")
    title = str(data.get("title") or "").strip()
    body = str(data.get("body") or "").strip()
    # 标题按约定不能带占位符：模型偶尔会写进去，这里直接剥掉（与前端 cleanTplTitle 同一口径）
    title = re.sub(r"\{\{\s*[^{}]{1,20}?\s*\}\}", "", title)
    title = re.sub(r"[\s·\-—_:：,，]+$", "", title).strip()[:MAX_TITLE]
    body = body[:MAX_BODY]
    if not title or not body:
        raise HTTPException(status_code=502, detail="AI 没写出可用的内容，请再试一次")
    return {"title": title, "body": body}


# ── 模板占位符推荐值（P2+）：点击模板后，填表里给出候选（本班学生 / 薄弱知识点 / 默认时长…）──

_PH_RE = re.compile(r"\{\{\s*([^{}]{1,20}?)\s*\}\}")


@router.post("/templates/fill-suggest", summary="模板占位符推荐值（平台数据，不调模型）")
async def api_fill_suggest(req: FillSuggestIn, request: Request):
    user = _staff(request)
    username = user["username"]
    role = int(user.get("role", 1) or 1)
    seen: list[str] = []
    for m in _PH_RE.finditer(str(req.body or "")):
        name = m.group(1).strip()
        if name and name not in seen:
            seen.append(name)
    if not seen:
        return {"suggestions": {}}
    from backend.teacher_context import suggest_placeholder_values
    return {"suggestions": suggest_placeholder_values(username, role, seen[:8])}
