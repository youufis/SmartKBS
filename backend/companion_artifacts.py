# -*- coding: utf-8 -*-
"""教学助手产出「一键落地」（P2 · T4）：Markdown → 自包含 HTML，写进老师的 html 目录。

落在 `<user>/html/assistant_<时间>_<标题>.html`（与 AI 课件 / 播客同目录同思路），
所以「我的网页 / 资源管理」的现有扫描（/api/resources/list）直接能看到，可预览/分享/绑知识点。
只负责写文件与把 Markdown 渲染成打印友好的 HTML；不写库。
"""
from __future__ import annotations

import html
import os
import re
import time
from datetime import datetime

from backend.config import STORAGE_DIR
from backend.logger import logger

_KIND_LABEL = {"lesson_plan": "教案", "activity": "活动方案", "paper": "试卷", "other": "成果"}
MAX_CONTENT_CHARS = 60000


# ── 极简 Markdown → HTML（只覆盖助手回答里常见的结构：标题/列表/表格/代码块/引用/分隔线/粗体/行内代码）──

_INLINE_CODE = re.compile(r"`([^`\n]+)`")
_BOLD = re.compile(r"\*\*([^*\n]+)\*\*")
_LINK = re.compile(r"\[([^\]\n]+)\]\((https?://[^\s)]+)\)")


def _inline(text: str) -> str:
    out = html.escape(text, quote=False)
    out = _INLINE_CODE.sub(lambda m: f"<code>{m.group(1)}</code>", out)
    out = _BOLD.sub(lambda m: f"<strong>{m.group(1)}</strong>", out)
    out = _LINK.sub(lambda m: f'<a href="{html.escape(m.group(2), quote=True)}" target="_blank" rel="noopener">{m.group(1)}</a>', out)
    return out


def _is_table_sep(line: str) -> bool:
    cells = [c.strip() for c in line.strip().strip("|").split("|")]
    return bool(cells) and all(re.fullmatch(r":?-{2,}:?", c or "") for c in cells)


def md_to_html(md: str) -> str:
    lines = str(md or "").replace("\r\n", "\n").split("\n")
    out: list[str] = []
    i, n = 0, len(lines)
    in_code = False
    code_buf: list[str] = []
    list_tag = ""     # "", "ul", "ol"

    def close_list():
        nonlocal list_tag
        if list_tag:
            out.append(f"</{list_tag}>")
            list_tag = ""

    while i < n:
        line = lines[i]
        stripped = line.strip()

        # 代码块
        if stripped.startswith("```"):
            if not in_code:
                close_list()
                in_code = True
                code_buf = []
            else:
                in_code = False
                out.append("<pre><code>" + html.escape("\n".join(code_buf)) + "</code></pre>")
            i += 1
            continue
        if in_code:
            code_buf.append(line)
            i += 1
            continue

        if not stripped:
            close_list()
            i += 1
            continue

        # 分隔线
        if re.fullmatch(r"-{3,}|\*{3,}", stripped):
            close_list()
            out.append("<hr/>")
            i += 1
            continue

        # 标题
        m = re.match(r"^(#{1,4})\s+(.*)$", stripped)
        if m:
            close_list()
            lvl = len(m.group(1))
            out.append(f"<h{lvl}>{_inline(m.group(2).strip())}</h{lvl}>")
            i += 1
            continue

        # 表格：当前行与下一行都是 | 开头
        if stripped.startswith("|") and i + 1 < n and _is_table_sep(lines[i + 1]):
            close_list()
            header = [c.strip() for c in stripped.strip("|").split("|")]
            rows = []
            j = i + 2
            while j < n and lines[j].strip().startswith("|"):
                rows.append([c.strip() for c in lines[j].strip().strip("|").split("|")])
                j += 1
            th = "".join(f"<th>{_inline(c)}</th>" for c in header)
            body = "".join("<tr>" + "".join(f"<td>{_inline(c)}</td>" for c in r) + "</tr>" for r in rows)
            out.append(f"<table><thead><tr>{th}</tr></thead><tbody>{body}</tbody></table>")
            i = j
            continue

        # 引用
        if stripped.startswith(">"):
            close_list()
            out.append(f"<blockquote>{_inline(stripped.lstrip('>').strip())}</blockquote>")
            i += 1
            continue

        # 无序列表
        m = re.match(r"^[-*+]\s+(.*)$", stripped)
        if m:
            if list_tag != "ul":
                close_list()
                out.append("<ul>")
                list_tag = "ul"
            out.append(f"<li>{_inline(m.group(1))}</li>")
            i += 1
            continue

        # 有序列表
        m = re.match(r"^\d+[.)]\s+(.*)$", stripped)
        if m:
            if list_tag != "ol":
                close_list()
                out.append("<ol>")
                list_tag = "ol"
            out.append(f"<li>{_inline(m.group(1))}</li>")
            i += 1
            continue

        close_list()
        out.append(f"<p>{_inline(stripped)}</p>")
        i += 1

    if in_code and code_buf:
        out.append("<pre><code>" + html.escape("\n".join(code_buf)) + "</code></pre>")
    close_list()
    return "\n".join(out)


_PAGE_CSS = """
:root{color-scheme:light}
*{box-sizing:border-box}
body{margin:0;padding:32px 20px 64px;background:#f5f6f8;color:#1f2328;
 font-family:-apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif;line-height:1.75}
main{max-width:860px;margin:0 auto;background:#fff;border-radius:12px;padding:36px 44px;
 box-shadow:0 2px 16px rgba(15,23,42,.06)}
header{border-bottom:1px solid #e5e7eb;margin-bottom:20px;padding-bottom:12px}
header h1{margin:0 0 6px;font-size:26px}
header .meta{font-size:12px;color:#6b7280}
h2{font-size:20px;margin:26px 0 10px;padding-left:10px;border-left:4px solid #1677ff}
h3{font-size:17px;margin:20px 0 8px}
h4{font-size:15px;margin:16px 0 6px}
p{margin:8px 0}
ul,ol{margin:8px 0 8px 22px;padding:0}
li{margin:4px 0}
table{border-collapse:collapse;width:100%;margin:12px 0;font-size:14px}
th,td{border:1px solid #d9dee5;padding:6px 10px;text-align:left;vertical-align:top}
th{background:#f3f5f8}
pre{background:#f6f8fa;border:1px solid #e5e7eb;border-radius:8px;padding:12px 14px;overflow:auto;font-size:13px}
code{font-family:ui-monospace,SFMono-Regular,Consolas,monospace;background:#f3f5f8;padding:1px 5px;border-radius:4px;font-size:.92em}
pre code{background:none;padding:0}
blockquote{margin:10px 0;padding:6px 14px;border-left:4px solid #d0d7de;color:#57606a;background:#fafbfc}
hr{border:0;border-top:1px solid #e5e7eb;margin:20px 0}
@media print{body{background:#fff;padding:0}main{box-shadow:none;padding:0;max-width:none}}
"""


def artifact_html(title: str, md: str, kind: str = "other", source_label: str = "") -> str:
    """包成一张可独立打开的 HTML 页面（打印友好、无外部依赖）"""
    safe_title = html.escape(str(title or "教学助手成果"))
    meta = f"{_KIND_LABEL.get(kind, '成果')} · 由 AI 教学助手生成 · {datetime.now().strftime('%Y-%m-%d %H:%M')}"
    if source_label:
        meta += f" · {html.escape(source_label)}"
    body = md_to_html(md)
    return (
        "<!DOCTYPE html>\n<html lang=\"zh-CN\">\n<head>\n<meta charset=\"utf-8\">\n"
        "<meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">\n"
        f"<title>{safe_title}</title>\n<style>{_PAGE_CSS}</style>\n</head>\n<body>\n<main>\n"
        f"<header><h1>{safe_title}</h1><div class=\"meta\">{meta}</div></header>\n"
        f"{body}\n</main>\n</body>\n</html>\n"
    )


def _slugify(title: str) -> str:
    s = re.sub(r"[^\w\u4e00-\u9fff]+", "", str(title or ""))[:20]
    return s or "note"


def save_artifact_html(username: str, title: str, md: str, kind: str = "other") -> dict:
    """把回答写成 `<user>/html/assistant_<ts>_<slug>.html`，返回 {filename, url_path, url, title}"""
    from backend.utils import get_account_html_dir
    content = str(md or "")
    if not content.strip():
        raise ValueError("内容不能为空")
    if len(content) > MAX_CONTENT_CHARS:
        raise ValueError(f"内容过长（限 {MAX_CONTENT_CHARS} 字）")
    title = str(title or "").strip()[:60] or "教学助手成果"
    if kind not in _KIND_LABEL:
        kind = "other"
    html_dir = get_account_html_dir(username)
    os.makedirs(html_dir, exist_ok=True)
    ts = time.strftime("%Y%m%d_%H%M%S")
    base = f"assistant_{ts}_{_slugify(title)}"
    filename = f"{base}.html"
    path = os.path.join(html_dir, filename)
    n = 2
    while os.path.exists(path):
        filename = f"{base}_{n}.html"
        path = os.path.join(html_dir, filename)
        n += 1
    page = artifact_html(title, content, kind)
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write(page)
    try:
        rel = os.path.relpath(path, str(STORAGE_DIR)).replace("\\", "/")
    except Exception:
        rel = f"{username}/html/{filename}"
    logger.info(f"教学助手产出已存为资源: user={username} file={filename} chars={len(content)}")
    return {"filename": filename, "url_path": rel, "url": "/api/files/" + rel, "title": title, "kind": kind}
