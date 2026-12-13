# -*- coding: utf-8 -*-
"""PDF 结构解析：按页渲染 + 页内插图提取。

为什么 PDF 不能走文本层
----------------------
试卷 PDF 的公式有两种来源：Word 导出时把 MathType 公式栅格化成小图，或者直接是
矢量字形。``pypdf`` 只能拿到零散字形/空文本，公式位置和分式结构都会丢；按页渲染成
200dpi 图片交给视觉模型，实测整页 5 道题（含全部公式）可以完整还原。

插图
----
从 PDF 里抽"真正的插图"（面积占页面 2%~70% 的位图），按题干锚点（行首题号）记录
它属于第几题；公式小图、页眉 logo、整页扫描件都会被过滤掉。矢量绘制的几何图
（纯线条）当前不抽，避免把分数线/表格线误当插图 —— 这类页面仍由整页视觉识别兜底。
"""
from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field

_QNUM_RE = re.compile(r"^\s*(\d{1,3})\s*[.、．](?!\d)")
WEB_IMAGE_EXT = {"png", "jpg", "jpeg", "gif", "webp", "bmp"}

#: 插图面积占页面的比例区间：太小是公式/图标，太大是整页扫描
_MIN_AREA_RATIO = 0.02
_MAX_AREA_RATIO = 0.70
_MAX_FIGURES_PER_PAGE = 6


@dataclass
class PdfFigure:
    page: int            # 1-based 页码
    rank: int            # 该页第几个题干锚点之后（0-based；-1=无法定位）
    question_no: int     # 锚点题号（0=无法定位）
    hash: str = ""       # 图片内容 SHA1（配图文件去重用）
    data: bytes = b""
    ext: str = "png"


@dataclass
class PdfDocument:
    pages: list[bytes] = field(default_factory=list)
    page_texts: list[str] = field(default_factory=list)
    figures: list[PdfFigure] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    @property
    def page_count(self) -> int:
        return len(self.pages)


def _sha1(data: bytes) -> str:
    return hashlib.sha1(data).hexdigest()[:16]


def _page_anchors(page) -> list[tuple[float, int]]:
    """题干锚点：文本层里行首是题号的行，返回 (y_top, 题号)，按纵坐标排序。"""
    anchors: list[tuple[float, int]] = []
    try:
        data = page.get_text("dict")
    except Exception:
        return anchors
    for block in data.get("blocks", []):
        for line in block.get("lines", []):
            text = "".join(span.get("text", "") for span in line.get("spans", []))
            m = _QNUM_RE.match(text)
            if m:
                anchors.append((float(line.get("bbox", (0, 0, 0, 0))[1]), int(m.group(1))))
    anchors.sort(key=lambda item: item[0])
    return anchors


def render_pdf(file_bytes: bytes, *, dpi: int = 200, max_pages: int = 30) -> PdfDocument:
    """渲染每页并抽插图。纯 CPU，调用方放线程里跑。"""
    try:
        import pymupdf
    except ImportError as e:
        raise ValueError("未安装 PyMuPDF，无法解析 PDF（pip install pymupdf）") from e

    doc = PdfDocument()
    try:
        pdf = pymupdf.open(stream=file_bytes, filetype="pdf")
    except Exception as e:
        raise ValueError("PDF 文件已损坏或格式不受支持") from e

    try:
        if getattr(pdf, "needs_pass", False):
            raise ValueError("PDF 已加密，请先解除密码后再上传")
        total = pdf.page_count
        if total <= 0:
            raise ValueError("PDF 没有可读取的页面")
        if total > max_pages:
            doc.warnings.append(f"PDF 共 {total} 页，只处理前 {max_pages} 页")

        seen_figures: set[str] = set()
        for index in range(min(total, max_pages)):
            page = pdf[index]
            try:
                # 超大页面（A0/图纸）按最长边 5000px 夹一次，否则 pixmap 能吃掉几百 MB
                longest_pt = max(page.rect.width, page.rect.height) or 1.0
                scale = min(1.0, 5000.0 * 72.0 / (longest_pt * dpi))
                pix = page.get_pixmap(dpi=max(72, int(dpi * scale)))
                doc.pages.append(pix.tobytes("png"))
            except Exception as e:
                doc.warnings.append(f"第 {index + 1} 页渲染失败：{e}")
                doc.pages.append(b"")
                doc.page_texts.append("")
                continue

            try:
                doc.page_texts.append(page.get_text("text") or "")
            except Exception:
                doc.page_texts.append("")

            anchors = _page_anchors(page)
            page_area = max(1.0, page.rect.width * page.rect.height)
            count = 0
            try:
                infos = page.get_image_info(xrefs=True)
            except Exception:
                infos = []
            for info in infos:
                if count >= _MAX_FIGURES_PER_PAGE:
                    doc.warnings.append(
                        f"第 {index + 1} 页插图超过 {_MAX_FIGURES_PER_PAGE} 张，其余未提取")
                    break
                bbox = info.get("bbox") or (0, 0, 0, 0)
                width = max(0.0, bbox[2] - bbox[0])
                height = max(0.0, bbox[3] - bbox[1])
                ratio = (width * height) / page_area
                if ratio < _MIN_AREA_RATIO or ratio > _MAX_AREA_RATIO:
                    continue

                xref = info.get("xref") or 0
                raw = None
                if xref:
                    try:
                        raw = pdf.extract_image(xref)
                    except Exception:
                        raw = None
                data = (raw or {}).get("image") or b""
                ext = str((raw or {}).get("ext") or "png").lower()
                if not data or ext not in WEB_IMAGE_EXT:
                    # 内联图（xref=0）或 MuPDF 解不开的 TIFF/JBIG2：直接从页面渲染里裁一块
                    try:
                        clip = pymupdf.Rect(bbox)
                        data = page.get_pixmap(dpi=dpi, clip=clip).tobytes("png")
                        ext = "png"
                    except Exception:
                        continue
                if not data:
                    continue
                digest = _sha1(data)
                if digest in seen_figures:
                    continue

                rank = -1
                question_no = 0
                for pos, (y_top, no) in enumerate(anchors):
                    if y_top <= bbox[1] + 2:
                        rank, question_no = pos, no
                    else:
                        break

                seen_figures.add(digest)
                doc.figures.append(PdfFigure(page=index + 1, rank=rank,
                                             question_no=question_no,
                                             hash=digest, data=data, ext=ext))
                count += 1
    finally:
        try:
            pdf.close()
        except Exception:
            pass
    return doc
