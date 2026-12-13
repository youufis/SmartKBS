# -*- coding: utf-8 -*-
"""Word 文档结构感知解析：把公式与插图变成可回填的占位符。

为什么不能再用 ``python-docx`` 的 ``paragraph.text``
--------------------------------------------------
试卷里的公式绝大多数是 MathType 6/7 的 OLE 对象（ProgID=Equation.DSMT4）：

* 正文 XML 里只有 ``<w:object>``，公式字符全在 ``word/embeddings/oleObject*.bin``
  的 MTEF 二进制里；
* Word 只为它在 ``word/media/`` 存了一张高分辨率渲染图，并以 ``v:imagedata`` 引用；
* ``paragraph.text`` 只拼接 ``<w:t>``，于是公式位置**什么都不剩** —— 模型拿到
  "样本数据的中位数为（ ）"这种残句，只能猜，猜出来就是错题。

插图同理：``<w:drawing><a:blip>`` 也不在文本里。

本模块按文档顺序遍历段落，输出三类内容：

* 普通文字（保留制表符，选项行 ``A. 5\\tB. 6`` 的结构不会丢）
* ``⟦EQ:<sha1>⟧`` 公式占位符，对应 :attr:`DocxDocument.equations`
* ``⟦FIG:<sha1>⟧`` 插图占位符，对应 :attr:`DocxDocument.figures`

公式随后由 :mod:`backend.formula_ocr` 转成 LaTeX 回填；插图在题目入库后落盘为
题库配图（见 ``question_router._attach_docx_figures``）。
"""
from __future__ import annotations

import hashlib
import io
import re
import zipfile
from dataclasses import dataclass, field

from lxml import etree

W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
V = "{urn:schemas-microsoft-com:vml}"
A = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
R = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
MC = "{http://schemas.openxmlformats.org/markup-compatibility/2006}"

EQ_TOKEN_RE = re.compile(r"⟦EQ:([0-9a-f]{8,40})⟧")
FIG_TOKEN_RE = re.compile(r"⟦FIG:([0-9a-f]{8,40})⟧")

#: 网页可直接渲染的位图；EMF/WMF 这类 Office 矢量图先告警跳过
WEB_IMAGE_EXT = {"png", "jpg", "jpeg", "gif", "webp", "bmp"}

_QNUM_RE = re.compile(r"^\s*(\d{1,3})\s*[.、．](?!\d)")
_OPTION_RE = re.compile(r"(?:^|[\t ])([A-F])[.、．]")


@dataclass
class DocxDocument:
    """解析结果。``text`` 初始含占位符，调 :meth:`apply_latex` 后才是可读文本。"""

    text: str = ""
    equations: dict[str, bytes] = field(default_factory=dict)
    equation_question: dict[str, int] = field(default_factory=dict)
    figures: dict[str, bytes] = field(default_factory=dict)
    figure_ext: dict[str, str] = field(default_factory=dict)
    figure_question: dict[str, int] = field(default_factory=dict)
    figure_option: dict[str, str] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)
    _failed_latex: set[str] = field(default_factory=set)

    @property
    def has_formulas(self) -> bool:
        return bool(self.equations)

    def apply_latex(self, latex_by_hash: dict[str, str]) -> str:
        """把 ``⟦EQ:hash⟧`` 替换成 ``$latex$``；识别失败的保留醒目占位。"""
        missing: list[str] = []

        def _sub(m: re.Match) -> str:
            h = m.group(1)
            latex = (latex_by_hash.get(h) or "").strip()
            if not latex:
                if h not in self._failed_latex:
                    self._failed_latex.add(h)
                    q = self.equation_question.get(h)
                    missing.append(f"第{q}题" if q else "某题")
                return "【公式待补】"
            return f"${latex}$"

        self.text = EQ_TOKEN_RE.sub(_sub, self.text)
        if missing:
            uniq = list(dict.fromkeys(missing))[:5]
            more = "" if len(missing) <= 5 else f" 等 {len(missing)} 处"
            self.warnings.append(
                "有公式未能自动识别（" + "、".join(uniq) + more
                + "），已标记【公式待补】，请人工核对"
            )
        return self.text


def _sha1(data: bytes) -> str:
    return hashlib.sha1(data).hexdigest()[:16]


def _ext_of(name: str) -> str:
    return (name.rsplit(".", 1)[-1] if "." in name else "").lower()


def _in_fallback(node) -> bool:
    for a in node.iterancestors():
        if a.tag == MC + "Fallback":
            return True
    return False


def _blips(node) -> list:
    """图片引用：DrawingML 的 a:blip 与 VML 的 v:imagedata（跳过 mc:Fallback 副本）"""
    out = []
    for child in node.iter():
        if child.tag in (A + "blip", V + "imagedata") and not _in_fallback(child):
            out.append(child)
    return out


class _Collector:
    """解析过程中的上下文：rels、zip、题目编号、已收集的公式/图片。"""

    def __init__(self, rels: dict[str, str], zf: zipfile.ZipFile, doc: DocxDocument):
        self.rels = rels
        self.zf = zf
        self.doc = doc
        self.current_q = 0

    def _read_media(self, rid: str) -> tuple[bytes, str] | None:
        target = (self.rels.get(rid or "") or "").replace("\\", "/").lstrip("/")
        if not target or not target.startswith("media/"):
            return None
        try:
            return self.zf.read("word/" + target), target
        except KeyError:
            return None

    def equation(self, node) -> str:
        img = None
        for cand in node.iter(V + "imagedata"):
            if not _in_fallback(cand):
                img = cand
                break
        rid = img.get(R + "id") if img is not None else ""
        media = self._read_media(rid) if rid else None
        if not media:
            self.doc.warnings.append("有一处公式没有渲染预览图，无法自动识别")
            return "【公式待补】"
        data, target = media
        ext = _ext_of(target)
        if ext not in WEB_IMAGE_EXT:
            self.doc.warnings.append(f"公式预览图格式 {ext or '未知'} 暂不支持自动识别")
            return "【公式待补】"
        h = _sha1(data)
        self.doc.equations[h] = data
        self.doc.equation_question.setdefault(h, self.current_q)
        return f"⟦EQ:{h}⟧"

    def figure(self, node) -> list[str]:
        tokens: list[str] = []
        for blob in _blips(node):
            rid = blob.get(R + "embed") or blob.get(R + "id") or ""
            media = self._read_media(rid) if rid else None
            if not media:
                continue
            data, target = media
            ext = _ext_of(target)
            h = _sha1(data)
            if h in self.doc.figures:
                continue
            if ext not in WEB_IMAGE_EXT:
                self.doc.warnings.append(f"插图格式 {ext or '未知'} 暂不支持，已跳过")
                continue
            self.doc.figures[h] = data
            self.doc.figure_ext[h] = ext
            self.doc.figure_question.setdefault(h, self.current_q)
            tokens.append(f"⟦FIG:{h}⟧")
        return tokens


def _paragraph_text(p, collector: _Collector) -> str:
    """段落内按顺序拼接文字 / 制表符 / 换行 / 公式 / 插图占位符。"""
    parts: list[str] = []

    def _walk(node) -> None:
        for child in node.iterchildren():
            tag = child.tag
            if tag in (MC + "Fallback", W + "pPr", W + "rPr"):
                continue
            if tag == W + "t":
                parts.append(child.text or "")
            elif tag == W + "tab":
                parts.append("\t")
            elif tag == W + "br":
                parts.append("\n")
            elif tag == W + "object":
                parts.append(collector.equation(child))
            elif tag in (W + "drawing", W + "pict"):
                parts.extend(collector.figure(child))
                # 文本框里的文字（图注/题号常放在这里）也要读，否则整段丢失
                for box in child.iter(W + "txbxContent"):
                    if any(a.tag == W + "txbxContent" for a in box.iterancestors()):
                        continue
                    for inner in box.iter(W + "p"):
                        text = _paragraph_text(inner, collector).strip()
                        if text:
                            parts.append(text)
            elif tag == W + "delText":
                continue
            else:
                _walk(child)

    _walk(p)
    return "".join(parts)


def _table_lines(tbl, collector: _Collector) -> list[str]:
    """表格按「一行一条」展开，单元格用制表符分隔（选项四宫格因此不会粘成一坨）。"""
    lines: list[str] = []
    for tr in tbl.findall(W + "tr"):
        cells: list[str] = []
        for tc in tr.findall(W + "tc"):
            buf: list[str] = []
            for p in tc.iter(W + "p"):
                if _in_fallback(p):
                    continue
                t = _paragraph_text(p, collector).strip()
                if t:
                    buf.append(t)
            cells.append(" ".join(buf))
        if any(c.strip() for c in cells):
            lines.append("\t".join(cells))
    return lines


def _collect_lines(body, collector: _Collector) -> list[str]:
    lines: list[str] = []

    def emit(text: str) -> None:
        text = text.strip("\n").lstrip("\t ")
        if not text.strip():
            return
        m = _QNUM_RE.match(text)
        if m:
            collector.current_q = int(m.group(1))
        lines.append(text)

    def walk(container) -> None:
        for el in container.iterchildren():
            if el.tag == MC + "Fallback":
                continue
            if el.tag == W + "p":
                emit(_paragraph_text(el, collector))
            elif el.tag == W + "tbl":
                for line in _table_lines(el, collector):
                    emit(line)
            elif el.tag in (W + "sdt", W + "sdtContent", W + "body"):
                walk(el)
            else:
                walk(el)  # w:ins / w:smartTag / w:customXml 等包装层

    walk(body)
    return lines


def _annotate_option_figures(doc: DocxDocument) -> None:
    """标记落在选项行里的插图：这类图要内联在选项里，不能挂到题干下方。

    兼容两种排版：一行四个选项（A…B…C…D），以及表格里每个单元格一个选项。
    """
    for line in doc.text.splitlines():
        labels = list(_OPTION_RE.finditer(line))
        starts_with_option = bool(re.match(r"^\s*[A-F][.、．]", line))
        if not labels and not starts_with_option:
            continue
        for m in FIG_TOKEN_RE.finditer(line):
            before = [x for x in _OPTION_RE.finditer(line[: m.start()])]
            if before:
                doc.figure_option.setdefault(m.group(1), before[-1].group(1))
            elif starts_with_option:
                doc.figure_option.setdefault(m.group(1), line.strip()[0].upper())


def parse_docx(file_bytes: bytes) -> DocxDocument:
    """解析 docx，返回带占位符的文本与公式/插图字节。纯 CPU，可放线程里跑。"""
    doc = DocxDocument()
    try:
        zf = zipfile.ZipFile(io.BytesIO(file_bytes))
    except zipfile.BadZipFile as e:
        raise ValueError("Word 文件已损坏或不是 .docx 格式（旧版 .doc 请另存为 docx）") from e

    try:
        total_size = sum(info.file_size for info in zf.infolist())
        if total_size > 200 * 1024 * 1024:
            raise ValueError("Word 文件解压后超过 200MB，已拒绝解析（疑似压缩炸弹或超大附件）")

        try:
            document = etree.fromstring(zf.read("word/document.xml"))
        except KeyError as e:
            raise ValueError("Word 文件缺少 document.xml，可能已损坏") from e

        rels: dict[str, str] = {}
        try:
            rel_root = etree.fromstring(zf.read("word/_rels/document.xml.rels"))
            rels = {r.get("Id"): r.get("Target") for r in rel_root}
        except KeyError:
            pass

        body = document.find(W + "body")
        if body is None:
            raise ValueError("Word 文件结构异常：找不到正文")

        collector = _Collector(rels, zf, doc)
        doc.text = "\n".join(_collect_lines(body, collector))
        _annotate_option_figures(doc)
    finally:
        try:
            zf.close()
        except Exception:
            pass
    return doc
