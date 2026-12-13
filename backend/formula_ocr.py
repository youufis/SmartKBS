# -*- coding: utf-8 -*-
"""公式图片 → LaTeX（视觉模型 + 本地缓存）。

为什么单独一层
--------------
MathType 在 docx 里只留了一张渲染预览图（通常 6~8 倍屏显分辨率），
把它交给视觉模型逐张转写，比让大模型"根据残句猜公式"可靠得多。
实测（2026-12）：直接送原图 7 张错 4 张；透明底合成白底 + 2 倍放大 +
``vl_high_resolution_images`` 后 34/34 全对。

成本控制
--------
* 按图片字节 SHA1 缓存到 ``formula_ocr_cache`` 表：选项里重复出现的同一个
  公式（如 A/B 选项共用的 x=2）只识别一次，重复导入整份文档 0 调用；
* 并发默认 4，单次超时 90s，失败自动换 3 倍放大重试一次；
* 识别结果做基本合法性检查（含中文、括号不配平、明显拒答都会判失败）。
"""
from __future__ import annotations

import base64
import hashlib
import io
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import httpx

from backend.ai_budget import budget
from backend.config import ai_api_bases
from backend.logger import logger

#: prompt 改动不影响历史结果，所以缓存键只用图片内容
_CACHE_READY = False
_CACHE_LOCK = threading.Lock()

_PROMPT = (
    "精确转写这张数学公式截图为 LaTeX。注意负号、根号、分数线、上下标、"
    "向量箭头、希腊字母都要完整保留。只输出公式本身，不要 $ 包裹，不要解释。"
)


def _ensure_table() -> None:
    global _CACHE_READY
    if _CACHE_READY:
        return
    with _CACHE_LOCK:
        if _CACHE_READY:
            return
        from backend.database import execute_insert_update

        execute_insert_update(
            """CREATE TABLE IF NOT EXISTS formula_ocr_cache (
                   img_hash TEXT PRIMARY KEY,
                   latex    TEXT NOT NULL,
                   model    TEXT DEFAULT '',
                   created_at TEXT DEFAULT ''
               )"""
        )
        _CACHE_READY = True


def _cache_get(hashes: list[str]) -> dict[str, str]:
    if not hashes:
        return {}
    try:
        _ensure_table()
    except Exception as e:  # 缓存表建不出来（库锁/权限）也不能拖垮整份文档的公式识别
        logger.info(f"[公式OCR] 缓存不可用，改为直接识别: {e}")
        return {}
    from backend.database import execute_query

    out: dict[str, str] = {}
    # SQLite 变量上限 999，分批查
    for i in range(0, len(hashes), 500):
        chunk = hashes[i:i + 500]
        sql = ("SELECT img_hash, latex FROM formula_ocr_cache WHERE img_hash IN ("
               + ",".join("?" * len(chunk)) + ")")
        for row in execute_query(sql, tuple(chunk)) or []:
            out[row[0]] = row[1]
    return out


def _cache_put(img_hash: str, latex: str, model: str) -> None:
    from datetime import datetime

    from backend.database import execute_insert_update

    execute_insert_update(
        "INSERT OR REPLACE INTO formula_ocr_cache (img_hash, latex, model, created_at) "
        "VALUES (?, ?, ?, ?)",
        (img_hash, latex, model, datetime.now().strftime("%Y-%m-%d %H:%M:%S")),
    )


def _clean_latex(raw: str) -> str:
    text = (raw or "").strip()
    text = re.sub(r"^```[a-zA-Z]*\s*", "", text)
    text = re.sub(r"\s*```$", "", text)
    text = re.sub(r"^(?:LaTeX|latex|公式)\s*[:：]\s*", "", text)
    text = text.strip()
    if len(text) >= 2 and text.startswith("$$") and text.endswith("$$"):
        text = text[2:-2].strip()
    elif len(text) >= 2 and text.startswith("$") and text.endswith("$"):
        text = text[1:-1].strip()
    for left, right in ((r"\[", r"\]"), (r"\(", r"\)")):
        if text.startswith(left) and text.endswith(right):
            text = text[len(left):-len(right)].strip()
    return text


_CJK_RE = re.compile(r"[\u4e00-\u9fff]")


def _latex_ok(text: str) -> bool:
    if not text or len(text) > 400:
        return False
    if _CJK_RE.search(text):
        return False
    if any(word in text for word in ("无法", "看不清", "抱歉", "图片中")):
        return False
    for left, right in (("{", "}"), ("(", ")"), ("[", "]")):
        # 去掉转义后的 \{ \} \[ \] 再配平
        body = text.replace("\\" + left, "").replace("\\" + right, "")
        if body.count(left) != body.count(right):
            return False
    return True


def _prepare_png(data: bytes, scale: int) -> bytes | None:
    """透明底合成白底 + 整数倍 LANCZOS 放大；视觉模型对低分辨率公式很敏感。"""
    try:
        from PIL import Image

        im = Image.open(io.BytesIO(data))
        if im.mode in ("RGBA", "LA", "P"):
            im = im.convert("RGBA")
            bg = Image.new("RGB", im.size, "white")
            bg.paste(im, mask=im.split()[-1])
            im = bg
        else:
            im = im.convert("RGB")
        if im.width > 2400:  # 防超大图把请求撑爆
            ratio = 2400 / im.width
            im = im.resize((2400, max(1, int(im.height * ratio))), Image.LANCZOS)
        if scale > 1:
            im = im.resize((im.width * scale, im.height * scale), Image.LANCZOS)
        buf = io.BytesIO()
        im.save(buf, "PNG")
        return buf.getvalue()
    except Exception as e:  # 图片损坏 / EMF 等 PIL 打不开
        logger.info(f"[公式OCR] 图片预处理失败: {e}")
        return None


def _call_vision(png: bytes, api_key: str, model: str) -> str:
    from backend import llm_provider

    payload: dict[str, Any] = {
        "model": model,
        "messages": [{
            "role": "user",
            "content": [
                {"type": "image_url",
                 "image_url": {"url": "data:image/png;base64," + base64.b64encode(png).decode()}},
                {"type": "text", "text": _PROMPT},
            ],
        }],
        "temperature": 0,
        "max_tokens": (min(600, budget("image_extract")) if budget("image_extract") else 600),
        "stream": False,
    }
    # Ollama 不认识这个参数；云端开高分辨率能显著提升小字号公式识别率
    if not llm_provider.ollama_active():
        payload["vl_high_resolution_images"] = True

    last_err: Exception | None = None
    for base in ai_api_bases():
        for attempt in range(4):
            try:
                url, body = llm_provider.decorate(base, dict(payload))
                with httpx.Client(timeout=httpx.Timeout(90.0, connect=10.0)) as client:
                    resp = client.post(url.rstrip("/") + "/chat/completions",
                                       headers={"Authorization": f"Bearer {api_key}",
                                                "Content-Type": "application/json"},
                                       json=body)
                if resp.status_code == 200:
                    return ((resp.json().get("choices") or [{}])[0].get("message") or {}).get("content") or ""
                last_err = RuntimeError(f"HTTP {resp.status_code}: {resp.text[:200]}")
                if resp.status_code == 429 and attempt < 3:
                    time.sleep(1.5 * (attempt + 1))  # 并发打满限流时退避重试
                    continue
                if resp.status_code in (401, 403):
                    break  # Key 问题换域名也没用
                break
            except Exception as e:  # 连接失败换下一个域名
                last_err = e
                break
    raise last_err or RuntimeError("视觉模型调用失败")


def _recognize_one(data: bytes, api_key: str, model: str) -> str:
    last = ""
    for scale in (2, 3):
        png = _prepare_png(data, scale)
        if not png:
            return ""
        for _ in range(2):
            try:
                raw = _call_vision(png, api_key, model)
            except Exception as e:
                last = str(e)[:120]
                logger.info(f"[公式OCR] 调用失败(scale={scale}): {last}")
                return ""  # 网络/Key 问题换放大倍数也没用，直接放弃这张
            latex = _clean_latex(raw)
            if _latex_ok(latex):
                return latex
            last = f"结果不合法: {latex[:60]}"
    logger.info(f"[公式OCR] 放弃一张公式图: {last}")
    return ""


def recognize_equations(
    equations: dict[str, bytes], *, api_key: str, model: str,
    max_workers: int = 4,
) -> tuple[dict[str, str], list[str]]:
    """批量识别。返回 (hash→latex, 告警)。未识别成功的 hash 不出现在结果里。"""
    if not equations:
        return {}, []
    if not api_key:
        return {}, ["未配置 API Key，文档中的公式无法自动识别"]

    warnings: list[str] = []
    cached = _cache_get(list(equations.keys()))
    todo = {h: b for h, b in equations.items() if h not in cached}
    result: dict[str, str] = dict(cached)
    if cached:
        logger.info(f"[公式OCR] 命中缓存 {len(cached)} 个，需识别 {len(todo)} 个")

    if todo:
        workers = max(1, min(int(max_workers or 4), len(todo), 8))

        def _job(item: tuple[str, bytes]) -> tuple[str, str]:
            h, data = item
            return h, _recognize_one(data, api_key, model)

        with ThreadPoolExecutor(max_workers=workers) as pool:
            for h, latex in pool.map(_job, todo.items()):
                if latex:
                    result[h] = latex
                    try:
                        _cache_put(h, latex, model)
                    except Exception as e:  # 缓存写失败不影响本次结果
                        logger.info(f"[公式OCR] 缓存写入失败: {e}")
    failed = [h for h in equations if h not in result]
    if failed:
        warnings.append(f"{len(failed)} 个公式未能自动识别")
    return result, warnings
