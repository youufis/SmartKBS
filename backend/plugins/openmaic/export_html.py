"""OpenMAIC 插件 · 存档正文导出为可读教案 HTML。

为什么在服务端渲染：浏览器端 Blob 下载在 Electron / 内嵌 WebView 里会掉链子
（解析不到 blob URL 时落盘就是 0 字节空文件），而"后端出文件 + ?token= 鉴权"
是本平台已经跑通的下载口径（见 frontend/src/api/client.ts: authedFileUrl）。
渲染结果与前端阅读视图（ArchiveReader.tsx）保持同一套读法：幻灯片按版面顺序摊成段落、
测验标出正确答案与解析、互动组件讲 widgetConfig 的结构。
"""
from __future__ import annotations

import html
import json
import re
from typing import Any

TYPE_CN = {"slide": "幻灯片", "quiz": "测验", "interactive": "互动组件",
           "simulation": "仿真", "pbl": "项目式", "whiteboard": "白板"}
Q_TYPE_CN = {"single": "单选", "multiple": "多选", "judge": "判断",
             "true_false": "判断", "blank": "填空", "text": "主观题"}
ROLE_CN = {"teacher": "教师", "assistant": "助手", "peer": "同学", "student": "学生"}

_CSS = """
:root{color-scheme:light dark}
body{margin:0 auto;padding:34px 30px 60px;max-width:880px;background:#fff;color:#1f2937;
font-family:-apple-system,'Segoe UI','Microsoft YaHei',sans-serif;line-height:1.78}
h1{font-size:23px;margin:0 0 6px}
h2{font-size:17px;margin:30px 0 10px;padding-left:9px;border-left:4px solid #1677ff}
h3{font-size:15px;margin:16px 0 6px}
.meta{color:#64748b;font-size:13px;margin:0 0 4px}
table.kb{border-collapse:collapse;width:100%;font-size:13px;margin:8px 0 4px}
table.kb th,table.kb td{border:1px solid #e2e8f0;padding:6px 8px;text-align:left;vertical-align:top}
table.kb th{background:#f8fafc;color:#475467;font-weight:600}
.dir{color:#475467;font-size:13px;background:#f8fafc;border-radius:6px;padding:8px 11px;margin:10px 0}
.tag{display:inline-block;font-size:12px;color:#475569;background:#f1f5f9;border-radius:4px;padding:1px 7px;margin-right:6px}
.big{font-weight:650;font-size:15px;margin:10px 0 4px}
p{margin:3px 0}
ul{margin:4px 0 4px 22px;padding:0}
.correct{color:#15803d;font-weight:600}
.analysis{background:#f8fafc;border-left:3px solid #cbd5e1;padding:7px 10px;border-radius:5px;
font-size:13px;color:#475569;margin:6px 0 2px}
.agent b{margin-right:6px}
.persona{color:#475467;font-size:13px}
a{color:#1677ff}
footer{margin-top:34px;color:#94a3b8;font-size:12px;border-top:1px solid #e2e8f0;padding-top:10px}
.bar{position:sticky;top:0;z-index:2;display:flex;align-items:center;gap:10px;flex-wrap:wrap;
background:#fff;border-bottom:1px solid #e2e8f0;padding:8px 0;margin-bottom:6px}
.bar button{font:inherit;font-size:13px;padding:4px 12px;border:1px solid #1677ff;color:#1677ff;
background:#fff;border-radius:5px;cursor:pointer}
.bar button:hover{background:#1677ff;color:#fff}
.bar span{font-size:12px;color:#94a3b8}
@media print{.bar{display:none}}
@media print{body{padding:0 6mm;max-width:none}h2{page-break-after:avoid}}
"""

_TAG_RE = re.compile(r"<[^>]+>")
_STYLE_RE = re.compile(r"<(style|script)[^>]*>.*?</\1>", re.I | re.S)
_BLOCK_RE = re.compile(r"</?(p|div|li|h[1-6]|tr|section|br)[^>]*>", re.I)
_FONT_RE = re.compile(r"font-size:\s*(\d+(?:\.\d+)?)px", re.I)
_ENTITIES = {"&nbsp;": " ", "&amp;": "&", "&lt;": "<", "&gt;": ">", "&quot;": '"', "&#39;": "'", "&apos;": "'"}


def _esc(x: Any) -> str:
    return html.escape(str(x if x is not None else ""), quote=True)


def _lines(raw: Any) -> list[str]:
    """富文本 → 纯文本行（幻灯片正文、图示 details 都是 HTML）。"""
    t = _STYLE_RE.sub(" ", str(raw or ""))
    t = _BLOCK_RE.sub("\n", t)
    t = _TAG_RE.sub(" ", t)
    for k, v in _ENTITIES.items():
        t = t.replace(k, v)
    t = re.sub(r"&#x([0-9a-fA-F]+);", lambda m: chr(int(m.group(1), 16)), t)
    t = re.sub(r"&#(\d+);", lambda m: chr(int(m.group(1))), t)
    return [re.sub(r"\s+", " ", s).strip() for s in t.split("\n") if re.sub(r"\s+", " ", s).strip()]


def _max_font(raw: Any) -> float:
    sizes = [float(m.group(1)) for m in _FONT_RE.finditer(str(raw or ""))]
    return max(sizes) if sizes else 0.0


def _slide_html(sc: dict) -> str:
    els = [e for e in ((sc.get("content") or {}).get("canvas") or {}).get("elements") or [] if isinstance(e, dict)]
    texts = [e for e in els if e.get("type") == "text" and isinstance(e.get("content"), str)]
    texts.sort(key=lambda e: (float(e.get("top") or 0), float(e.get("left") or 0)))
    imgs = sum(1 for e in els if e.get("type") == "image")
    out: list[str] = []
    for e in texts:
        size = _max_font(e.get("content"))
        for line in _lines(e.get("content")):
            cls = ' class="big"' if size >= 22 else ""
            out.append(f"<p{cls}>{_esc(line)}</p>")
    if not out:
        out.append('<p class="meta">（这一页没有可提取的文字，内容以图片/形状为主）</p>')
    if imgs:
        out.append(f'<p class="meta">另有 {imgs} 张配图（图片正文在云端课件里）</p>')
    return "".join(out)


def _quiz_html(sc: dict) -> str:
    out: list[str] = []
    for qi, q in enumerate((sc.get("content") or {}).get("questions") or []):
        if not isinstance(q, dict):
            continue
        answers = {str(a) for a in (q.get("answer") or [])}
        head = (f'<p class="meta">{_esc(Q_TYPE_CN.get(str(q.get("type") or "").lower(), q.get("type") or ""))}'
                + (f' · {q["points"]} 分' if q.get("points") else "") + "</p>")
        opts = []
        for o in q.get("options") or []:
            if not isinstance(o, dict):
                continue
            hit = str(o.get("value")) in answers
            cls = ' class="correct"' if hit else ""
            mark = "✔" if hit else "○"
            opts.append(f"<div{cls}>{mark} {_esc(o.get('value'))}. {_esc(o.get('label'))}</div>")
        out.append(f'<h3>{qi + 1}. {_esc(q.get("question"))}</h3>' + head + "".join(opts)
                   + (f'<div class="analysis">解析：{_esc(q["analysis"])}</div>' if q.get("analysis") else ""))
    return "".join(out) or '<p class="meta">（这个测验没有可渲染的题目）</p>'


def _widget_html(sc: dict) -> str:
    c = sc.get("content") or {}
    wc = c.get("widgetConfig") or {}
    if not isinstance(wc, dict):
        wc = {}
    out = [f'<p><span class="tag">互动组件 · {_esc(wc.get("type") or c.get("widgetType") or "widget")}</span>'
           + (f'<span class="tag">{_esc(wc["concept"])}</span>' if wc.get("concept") else "")
           + (f'<span class="tag">{_esc(wc["gameType"])}</span>' if wc.get("gameType") else "") + "</p>"]
    desc = wc.get("description") or c.get("description")
    if desc:
        out.append(f"<p>{_esc(desc)}</p>")
    vars_ = [v for v in (wc.get("variables") or []) if isinstance(v, dict)]
    if vars_:
        out.append("<h3>可调参数</h3><ul>")
        for v in vars_:
            if isinstance(v.get("options"), list) and v["options"]:
                rng = " / ".join(str(x) for x in v["options"])
            elif v.get("min") is not None or v.get("max") is not None:
                step = f"，步长 {v['step']}" if v.get("step") is not None else ""
                rng = f"{v.get('min')}~{v.get('max')}{step}{v.get('unit') or ''}"
            else:
                rng = str(v.get("default", ""))
            dft = "" if v.get("default") is None or isinstance(v.get("options"), list) else f"（默认 {_esc(v['default'])}）"
            out.append(f"<li>{_esc(v.get('label') or v.get('name'))}：{_esc(rng)}{dft}</li>")
        out.append("</ul>")
    presets = [p for p in (wc.get("presets") or []) if isinstance(p, dict)]
    if presets:
        out.append("<h3>预设方案</h3><p>" + " ｜ ".join(_esc(p.get("name")) for p in presets if p.get("name")) + "</p>")
    nodes = [n for n in (wc.get("nodes") or []) if isinstance(n, dict)]
    if nodes:
        out.append("<h3>图示结构</h3>")
        for n in nodes:
            details = " ".join(_lines(n.get("details")))
            icon = f"{n['icon']} " if n.get("icon") else ""
            out.append(f"<p><b>{_esc(icon + str(n.get('label') or n.get('id')))}</b>"
                       + (f"：{_esc(details)}" if details else "") + "</p>")
    edges = [e for e in (wc.get("edges") or []) if isinstance(e, dict)]
    if edges:
        out.append('<p class="meta">' + " ｜ ".join(
            f"{_esc(e.get('from'))} → {_esc(e.get('to'))}"
            + (f"（{_esc(e['label'])}）" if e.get("label") else "") for e in edges) + "</p>")
    scoring = wc.get("scoring")
    if isinstance(scoring, dict):
        out.append(f'<p class="meta">计分：答对 {_esc(scoring.get("correctPoints", "-"))} 分，'
                   f"速度奖励 {_esc(scoring.get('speedBonus', '-'))} 分</p>")
    out.append('<p class="meta">互动组件的动画与作答在云端课堂里进行，导出只保留结构与文案。</p>')
    return "".join(out)


def _loose_html(sc: dict) -> str:
    skip = {"id", "createdAt", "updatedAt", "stageId", "order", "type", "html", "url"}
    found: list[str] = []

    def walk(v: Any, depth: int = 0) -> None:
        if depth > 4 or len(found) > 40:
            return
        if isinstance(v, str):
            found.extend(_lines(v))
        elif isinstance(v, list):
            for x in v:
                walk(x, depth + 1)
        elif isinstance(v, dict):
            for k, x in v.items():
                if k in skip:
                    continue
                walk(x, depth + 1)

    walk(sc.get("content"))
    uniq = list(dict.fromkeys(found))[:30]
    return "".join(f"<p>{_esc(x)}</p>" for x in uniq) or \
        '<p class="meta">（这一页没有可提取的文字，请下载原始 JSON 查看结构）</p>'


def _bar_html(scene_count: int) -> str:
    """页顶工具条：老师最常见的动作是直接打印或存成 PDF 交教案，所以别让他先下载。"""
    return (f'<div class="bar"><button onclick="window.print()">打印 / 存为 PDF</button>'
            f'<span>{scene_count} 个场景 · 由课堂存档生成，可直接抄进教案</span></div>')


def _kb_html(kb: Any) -> str:
    """知识库素材增强的出处清单：这节课依据了哪几篇教材的哪些片段。

    只列引用，不铺教材原文（原文在 kb_material.md，归档接口按需另取），
    教案里能看到"依据《粤教版必修一》第四章"就够了。
    """
    kb = kb or {}
    refs = kb.get("refs") or []
    if not refs:
        return ""
    src_cn = {"cloud": "云端知识库", "local": "本地文库"}
    rows = []
    for r in refs:
        rows.append(f'<tr><td>〔资料{_esc(r.get("no"))}〕</td>'
                    f'<td>《{_esc(r.get("doc_name"))}》</td>'
                    f'<td>{_esc(r.get("title") or "—")}</td>'
                    f'<td>{_esc(r.get("score"))}</td>'
                    f'<td>{_esc(src_cn.get(str(r.get("source")), r.get("source")))}</td></tr>')
    # chars 存的是整份资料包（含标题与使用约定）的长度；教案里说"正文约 N 字"要用各片段
    # 字数之和，才和资料包自己那行"正文约 2674 字"对得上，不留两个数互相打架。
    body_chars = sum(int(r.get("chars") or 0) for r in refs)
    return ('<h2>参考资料（知识库检索）</h2>'
            f'<p class="meta">共 {len(refs)} 条片段 · 来自 {int(kb.get("docs") or 0)} 篇文档 · '
            f'正文约 {body_chars} 字，已作为素材随需求一起提交给云端'
            + ('；素材正文 <code>kb_material.md</code> 已随本课堂归档' if kb.get("has_file") else '')
            + '。</p>'
            '<table class="kb"><thead><tr><th>编号</th><th>文档</th><th>小节</th>'
            '<th>相关度</th><th>来源</th></tr></thead><tbody>'
            + "".join(rows) + '</tbody></table>')


def render_archive_html(data: dict) -> str:
    """data = GET /classrooms/{id}/archive 的四份 JSON（index/stage/manifest/scenes）。"""
    idx = data.get("index") or {}
    stage = (data.get("stage") or {}).get("stage") or {}
    agents = [a for a in (stage.get("generatedAgentConfigs") or []) if isinstance(a, dict)]
    scenes = sorted([s for s in ((data.get("scenes") or {}).get("scenes") or []) if isinstance(s, dict)],
                    key=lambda s: s.get("order") or 0)
    title = str(idx.get("title") or stage.get("name") or "未命名课堂")

    arch = ""
    if idx.get("archived_at"):
        import datetime as _dt
        arch = _dt.datetime.fromtimestamp(int(idx["archived_at"]) / 1000).strftime("%Y-%m-%d %H:%M")
    src = str(idx.get("source") or "")

    head = [f"<h1>{_esc(title)}</h1>",
            f'<p class="meta">{len(scenes)} 个场景'
            + (f" · 归档于 {_esc(arch)}" if arch else "")
            + (f' · <a href="{_esc(src)}" target="_blank" rel="noopener">云端课堂</a>' if src else "") + "</p>"]
    if stage.get("languageDirective"):
        head.append(f'<div class="dir">{_esc(stage["languageDirective"])}</div>')
    if agents:
        head.append("<h2>授课角色</h2>")
        for a in agents:
            role = ROLE_CN.get(str(a.get("role") or ""), str(a.get("role") or ""))
            head.append(f'<div class="agent"><b>{_esc(a.get("name") or a.get("id"))}</b>'
                        f'<span class="tag">{_esc(role)}</span>'
                        + (f'<div class="persona">{_esc(a["persona"])}</div>' if a.get("persona") else "")
                        + "</div>")

    body = []
    for i, sc in enumerate(scenes):
        ty = str(sc.get("type") or "")
        tag = TYPE_CN.get(ty, ty or "场景")
        body.append(f'<h2><span class="tag">{_esc(tag)}</span>{i + 1}. {_esc(sc.get("title"))}</h2>')
        if ty == "slide":
            body.append(_slide_html(sc))
        elif ty == "quiz":
            body.append(_quiz_html(sc))
        elif ty in ("interactive", "simulation"):
            body.append(_widget_html(sc))
        else:
            body.append(_loose_html(sc))

    kb_html = _kb_html(data.get("kb"))

    doc = (f"<!DOCTYPE html>\n<html lang=\"zh-CN\"><head><meta charset=\"utf-8\">\n"
           f'<meta name="viewport" content="width=device-width,initial-scale=1">\n'
           f"<title>{_esc(title)}</title>\n<style>{_CSS}</style></head><body>\n{_bar_html(len(scenes))}"
           + "".join(head) + "\n" + "\n".join(body) + kb_html
           + '\n<footer>由 SmartKBS 互动课堂导出 · 内容与云端课堂一致，可直接打印或贴进教案</footer>'
           + "</body></html>")
    return doc


def build_archive_json(data: dict) -> str:
    """合并四份 JSON 为单个可回档文件（保留原结构，缩进 2，中文不转义）。"""
    return json.dumps(data, ensure_ascii=False, indent=2)