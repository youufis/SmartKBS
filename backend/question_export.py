"""题库 Word 导出：试卷版 / 教师版 / 题库清单版。

复用 paper_generator 的单题渲染能力（OMML 公式、选项、SVG/图片嵌入、题型分组），
但不套用"试卷"的考生信息栏与固定分值 —— 题库里没有分值字段，印假分数只会误导。
"""
from __future__ import annotations

import io
import json
import re
from typing import Any

from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml.ns import qn
from docx.shared import Cm, Pt

from backend.docx_fonts import docx_font_body, docx_font_heading
from backend.paper_generator import (
    COLOR_ANSWER,
    COLOR_EXPLANATION,
    COLOR_LIGHT_GRAY,
    SIZE_QUESTION,
    _add_page_number,
    _add_paragraph,
    _add_run,
    _embed_image_urls,
    _embed_media_files,
    _extract_md_images,
    _render_options,
    _render_question_text,
    _render_short_answer_lines,
    _render_true_false_options,
    _sanitize_text,
    _svg_to_png,
    ordered_type_groups,
    section_label,
)


_DIFFICULTY_LABELS = {"easy": "简单", "medium": "中等", "hard": "困难"}
_ANSWER_LINES = {"fill": 1, "short": 4, "essay": 10, "subjective": 6}
_LAYOUT_TITLES = {
    "paper": "试题练习",
    "teacher": "试题（教师版）",
    "detail": "试题库导出",
}


def _setup_document() -> Document:
    doc = Document()
    section = doc.sections[0]
    section.page_width = Cm(21.0)   # A4
    section.page_height = Cm(29.7)
    section.top_margin = Cm(2.54)
    section.bottom_margin = Cm(2.54)
    section.left_margin = Cm(2.54)
    section.right_margin = Cm(2.54)

    style = doc.styles["Normal"]  # type: ignore[union-attr]
    style.font.name = docx_font_body()
    style.font.size = SIZE_QUESTION
    style._element.rPr.rFonts.set(qn("w:eastAsia"), docx_font_body())
    return doc


def _add_header(doc: Document, title: str, summary: str, layout: str,
                include_student_info: bool = False) -> None:
    title = title.strip() or _LAYOUT_TITLES.get(layout, "试题库导出")
    _add_paragraph(
        doc, title, docx_font_heading(), Pt(18), bold=True,
        alignment=WD_ALIGN_PARAGRAPH.CENTER, space_after=2,
    )
    if include_student_info:
        _add_paragraph(
            doc,
            "姓名：________________    班级：________________    学号：________________",
            docx_font_body(), Pt(11),
            alignment=WD_ALIGN_PARAGRAPH.CENTER, space_after=4,
        )
    if summary:
        _add_paragraph(
            doc, summary, docx_font_body(), Pt(9), color=COLOR_LIGHT_GRAY,
            alignment=WD_ALIGN_PARAGRAPH.CENTER, space_after=10,
        )
    else:
        _add_paragraph(doc, "", docx_font_body(), Pt(4), space_after=6)


def _add_section_heading(doc: Document, label: str, count: int) -> None:
    p = _add_paragraph(doc, "", space_before=10, space_after=4)
    _add_run(p, label, docx_font_heading(), Pt(13), bold=True)
    _add_run(p, f"（共 {count} 题）", docx_font_body(), Pt(10), color=COLOR_LIGHT_GRAY)


def _meta_line(q: dict[str, Any]) -> str:
    """清单版题目前的信息行：ID / 题型 / 难度 / 知识点 / 创建人 / 时间。"""
    from backend.question_labels import question_type_label

    parts: list[str] = []
    qid = q.get("id")
    if qid:
        parts.append(f"#{qid}")
    type_label = question_type_label(q.get("type")) or str(q.get("type") or "")
    if type_label:
        parts.append(type_label)
    diff = _DIFFICULTY_LABELS.get(str(q.get("difficulty") or ""), "")
    if diff:
        parts.append(diff)
    kp = _sanitize_text(str(q.get("knowledge_points") or "")).strip()
    if kp:
        parts.append(f"知识点：{kp}")
    creator = str(q.get("creator_name") or q.get("creator_username") or "").strip()
    if creator:
        parts.append(f"创建人：{creator}")
    created = str(q.get("created_at") or "")[:16]
    if created:
        parts.append(created)
    return " ｜ ".join(parts)


def _embed_svg(doc: Document, q: dict[str, Any]) -> None:
    svg = q.get("svg_content")
    try:
        has_svg = int(q.get("has_svg") or 0)
    except (TypeError, ValueError):
        has_svg = 0
    if not svg or not has_svg:
        return
    p = _add_paragraph(doc, "", space_before=2, space_after=2)
    p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    png = _svg_to_png(str(svg), width_cm=8, question_id=q.get("id", 0))
    if png:
        p.add_run().add_picture(png, width=Cm(8))


def _render_answer_block(
    doc: Document,
    q: dict[str, Any],
    answer_text: str,
    answer_urls: list[str],
    explanation_text: str,
    explanation_urls: list[str],
    *,
    include_explanation: bool,
    include_images: bool,
    show_kp: bool = True,
) -> None:
    """每题后紧跟答案与解析（教师版 / 清单版）。"""
    p = _add_paragraph(doc, "", space_before=2, space_after=1)
    _add_run(p, "【答案】", docx_font_body(), Pt(11), bold=True, color=COLOR_ANSWER)
    if answer_text or answer_urls:
        _render_question_text(p, answer_text, color=COLOR_ANSWER, size=Pt(11), bold=True)
    else:
        _add_run(p, "（无参考答案）", docx_font_body(), Pt(10), color=COLOR_LIGHT_GRAY)

    p_exp = None
    if include_explanation and (explanation_text or explanation_urls):
        p_exp = _add_paragraph(doc, "", space_before=1, space_after=1)
        _add_run(p_exp, "【解析】", docx_font_body(), Pt(10), bold=True, color=COLOR_EXPLANATION)
        if explanation_text:
            _render_question_text(p_exp, explanation_text, color=COLOR_EXPLANATION, size=Pt(10))

    kp = _sanitize_text(str(q.get("knowledge_points") or "")).strip()
    if kp and show_kp:
        kp_p = _add_paragraph(doc, "", space_before=0, space_after=1)
        _add_run(kp_p, "【知识点】", docx_font_body(), Pt(9), bold=True, color=COLOR_LIGHT_GRAY)
        _add_run(kp_p, kp, docx_font_body(), Pt(9), color=COLOR_LIGHT_GRAY)

    if include_images:
        embedded: set[str] = set()
        if answer_urls:
            _embed_image_urls(p, answer_urls, q.get("id", 0), done=embedded)
        if explanation_urls:
            target = p_exp or _add_paragraph(doc, "", space_before=0, space_after=1)
            _embed_image_urls(target, explanation_urls, q.get("id", 0), done=embedded)


def _strip_embedded_options(text: str, options: dict[str, Any] | None) -> str:
    """题干里已经带了 A./B./C. 选项时，先摘掉，避免和 options 字段渲染两遍。

    题库里有不少从试卷导入的题：question_text 存了整段（含选项），
    同时 options 字段也有结构化选项。高考/组卷导出同样会遇到这类数据。
    """
    if not isinstance(options, dict) or not options or not text:
        return text
    keys = [str(k) for k in options.keys()]
    if not keys:
        return text
    hits = sum(1 for v in options.values() if str(v).strip() and str(v).strip() in text)
    if hits < max(2, len(keys) // 2):
        return text
    pat = re.compile(rf"(?:^|[\n\r]|\s){re.escape(keys[0])}\s*[.、．:：]\s*")
    m = pat.search(text)
    if not m:
        return text
    head = text[:m.start()].rstrip()
    tail = text[m.start():]
    tail_hits = sum(1 for v in options.values() if str(v).strip() and str(v).strip() in tail)
    if len(head) >= 4 and tail_hits >= max(2, len(keys) // 2):
        return head
    return text


def _render_question(
    doc: Document,
    q: dict[str, Any],
    number: int,
    *,
    layout: str,
    include_answer: bool,
    include_explanation: bool,
    include_images: bool,
    include_meta: bool,
    answer_position: str,
) -> tuple[str, list[str], str, list[str]]:
    """渲染一道题的题干/选项/配图，返回答案与解析（供文末答案节复用）。"""
    qtype = str(q.get("type") or "single")
    qid = q.get("id", 0)

    if include_meta:
        meta = _meta_line(q)
        if meta:
            _add_paragraph(
                doc, meta, docx_font_body(), Pt(9), color=COLOR_LIGHT_GRAY,
                space_before=8, space_after=0,
            )

    options = q.get("options")
    if isinstance(options, str):
        try:
            options = json.loads(options)
        except (json.JSONDecodeError, TypeError):
            options = None
    if not isinstance(options, dict):
        options = None

    q_text = _sanitize_text(str(q.get("question_text") or ""))
    q_text, stem_urls = _extract_md_images(q_text)
    if qtype in ("single", "multiple"):
        q_text = _strip_embedded_options(q_text, options)

    answer_text, answer_urls = _extract_md_images(
        _sanitize_text(str(q.get("correct_answer") or ""))
    )
    explanation_text, explanation_urls = _extract_md_images(
        _sanitize_text(str(q.get("explanation") or ""))
    )

    p_q = _add_paragraph(doc, "", space_before=6, space_after=1)
    _add_run(p_q, f"{number}. ", docx_font_body(), SIZE_QUESTION, bold=True)
    _render_question_text(p_q, q_text)

    option_urls: list[str] = []
    if qtype in ("single", "multiple"):
        option_urls = _render_options(p_q, options, doc) or []
    elif qtype == "true_false":
        _render_true_false_options(p_q)

    if include_images:
        _embed_svg(doc, q)
        embedded: set[str] = set()
        if q.get("media_files"):
            _embed_media_files(p_q, q.get("media_files"), qid, done=embedded)
        # 题干 / 选项里的 Markdown 内嵌图统一挂到本题配图区
        inline_urls = list(dict.fromkeys(stem_urls + option_urls))
        if inline_urls:
            _embed_image_urls(p_q, inline_urls, qid, done=embedded)

    # 试卷版给主观题留作答横线；教师版/清单版不占版面
    if layout == "paper" and not include_answer and qtype in _ANSWER_LINES:
        _render_short_answer_lines(doc, _ANSWER_LINES[qtype])

    if include_answer and answer_position == "inline":
        _render_answer_block(
            doc, q, answer_text, answer_urls, explanation_text, explanation_urls,
            include_explanation=include_explanation, include_images=include_images,
            show_kp=not include_meta,
        )

    return answer_text, answer_urls, explanation_text, explanation_urls


def _render_answer_section(
    doc: Document,
    items: list[tuple[int, dict[str, Any], str, list[str], str, list[str]]],
    *,
    include_explanation: bool,
    include_images: bool,
) -> None:
    """文末统一答案：题号 + 答案 + 解析。"""
    p = _add_paragraph(doc, "", space_before=16, space_after=6)
    _add_run(p, "参考答案与解析", docx_font_heading(), Pt(15), bold=True)

    for number, q, answer_text, answer_urls, explanation_text, explanation_urls in items:
        p_ans = _add_paragraph(doc, "", space_before=3, space_after=1)
        _add_run(p_ans, f"{number}. ", docx_font_body(), Pt(11), bold=True)
        if answer_text or answer_urls:
            _render_question_text(p_ans, answer_text, color=COLOR_ANSWER, size=Pt(11), bold=True)
        else:
            _add_run(p_ans, "（无参考答案）", docx_font_body(), Pt(10), color=COLOR_LIGHT_GRAY)

        p_exp = None
        if include_explanation and (explanation_text or explanation_urls):
            p_exp = _add_paragraph(doc, "", space_before=0, space_after=1)
            _add_run(p_exp, "【解析】", docx_font_body(), Pt(10), bold=True, color=COLOR_EXPLANATION)
            if explanation_text:
                _render_question_text(p_exp, explanation_text, color=COLOR_EXPLANATION, size=Pt(10))

        if include_images:
            embedded: set[str] = set()
            if answer_urls:
                _embed_image_urls(p_ans, answer_urls, q.get("id", 0), done=embedded)
            if explanation_urls:
                target = p_exp or _add_paragraph(doc, "", space_before=0, space_after=1)
                _embed_image_urls(target, explanation_urls, q.get("id", 0), done=embedded)


def build_question_docx(
    questions: list[dict[str, Any]],
    *,
    layout: str = "paper",
    title: str = "",
    summary: str = "",
    include_answer: bool = True,
    include_explanation: bool = True,
    answer_position: str = "inline",
    include_images: bool = True,
    include_meta: bool = False,
    include_student_info: bool = False,
) -> io.BytesIO:
    """生成题库 Word 文档，返回可直接作为 HTTP 响应的 BytesIO。"""
    rows = [q for q in (questions or []) if isinstance(q, dict)]
    if not rows:
        raise ValueError("没有可导出的题目")
    if layout not in _LAYOUT_TITLES:
        layout = "paper"
    if answer_position not in ("inline", "end", "none"):
        answer_position = "inline"
    show_answer = bool(include_answer) and answer_position != "none"

    doc = _setup_document()
    _add_header(doc, title, summary, layout, include_student_info=include_student_info)

    number = 0
    answer_items: list[tuple[int, dict[str, Any], str, list[str], str, list[str]]] = []
    for gi, (type_key, group) in enumerate(ordered_type_groups(rows)):
        if type_key:
            _add_section_heading(doc, section_label(type_key, gi), len(group))
        for q in group:
            number += 1
            rendered = _render_question(
                doc, q, number,
                layout=layout,
                include_answer=show_answer,
                include_explanation=include_explanation,
                include_images=include_images,
                include_meta=include_meta,
                answer_position=answer_position,
            )
            if show_answer and answer_position == "end":
                answer_items.append((number, q, *rendered))

    if answer_items:
        _render_answer_section(
            doc, answer_items,
            include_explanation=include_explanation, include_images=include_images,
        )

    _add_page_number(doc)
    buf = io.BytesIO()
    doc.save(buf)
    buf.seek(0)
    return buf
