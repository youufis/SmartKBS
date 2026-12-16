# -*- coding: utf-8 -*-
"""图片 EXIF 方向归一化与手动旋转。

手机拍照常在 JPEG 里写 Orientation(0x0112)，像素本身是横的。浏览器 <img>
会按 EXIF 显示，但后端把原始字节交给视觉模型时模型不会自动转，于是出现
"预览正常、识别歪"。

这里提供两个能力：
- normalize_image_bytes：上传时把 EXIF 方向烘进像素并清掉方向标记；
- rotate_image_file：对已入库的配图做 90/180/270 度物理旋转（手动兜底）。

原则：不需要处理时原样返回，不重编码、不改变 hash/画质；任何异常都回退原图。
"""
from __future__ import annotations

import io
import os
import uuid
from pathlib import Path

from backend.logger import logger

_ORIENTATION_TAG = 0x0112
_SUPPORTED_FORMATS = {"JPEG", "MPO", "PNG", "WEBP"}
_VALID_ORIENTATIONS = {2, 3, 4, 5, 6, 7, 8}


def _flatten_for_jpeg(im):
    """JPEG 不支持透明通道；透明 PNG 误存成 jpg 时铺白底，避免变黑。"""
    from PIL import Image

    if im.mode in ("RGBA", "LA") or (im.mode == "P" and "transparency" in im.info):
        rgba = im.convert("RGBA")
        bg = Image.new("RGB", rgba.size, (255, 255, 255))
        bg.paste(rgba, mask=rgba.split()[-1])
        return bg
    if im.mode != "RGB":
        return im.convert("RGB")
    return im


def _encode_fixed(fixed, fmt: str, icc_profile: bytes | None = None) -> bytes | None:
    """按原格式重新编码已转正的图片；不支持的格式返回 None。"""
    save_fmt = "JPEG" if fmt in ("JPEG", "MPO") else fmt
    buf = io.BytesIO()
    try:
        if save_fmt == "JPEG":
            fixed = _flatten_for_jpeg(fixed)
            fixed.save(
                buf,
                format="JPEG",
                quality=90,
                optimize=True,
                progressive=True,
                icc_profile=icc_profile or None,
            )
        elif save_fmt == "PNG":
            fixed.save(buf, format="PNG", optimize=True, icc_profile=icc_profile or None)
        elif save_fmt == "WEBP":
            fixed.save(buf, format="WEBP", quality=90, method=4,
                       icc_profile=icc_profile or None)
        else:
            return None
    except Exception:
        return None
    return buf.getvalue() or None


def normalize_image_bytes(data: bytes, *, label: str = "") -> tuple[bytes, bool]:
    """把 EXIF 方向烘进像素，返回 ``(bytes, 是否发生旋转)``。

    只有 Orientation 为 2~8 时才解码/重编码；Orientation=1、无 EXIF、
    格式不支持或任何异常都原样返回。重编码后不写回 EXIF（同时清掉 GPS
    等隐私元数据），但保留原图片格式。
    """
    if not data:
        return data, False

    try:
        from PIL import Image, ImageOps
    except Exception:
        return data, False

    try:
        with Image.open(io.BytesIO(data)) as im:
            fmt = (im.format or "").upper()
            if fmt not in _SUPPORTED_FORMATS:
                return data, False

            # 动画 WebP 转帧会丢动画；宁可不动
            if getattr(im, "n_frames", 1) > 1:
                return data, False

            try:
                orientation = int(im.getexif().get(_ORIENTATION_TAG, 1) or 1)
            except (TypeError, ValueError):
                orientation = 1

            if orientation not in _VALID_ORIENTATIONS:
                return data, False

            # exif_transpose 会按 1~8 八个方向真正转像素，并去掉 Orientation
            fixed = ImageOps.exif_transpose(im)
            out = _encode_fixed(fixed, fmt, im.info.get("icc_profile"))
            if not out:
                return data, False

            logger.info(
                "图片方向已按 EXIF 校正%s: %s -> %s, %d 字节 -> %d 字节",
                f" ({label})" if label else "",
                im.size,
                fixed.size,
                len(data),
                len(out),
            )
            return out, True
    except Exception as exc:
        logger.warning(
            "EXIF 方向校正失败%s，保留原图: %s",
            f" ({label})" if label else "",
            exc,
        )
        return data, False


def rotate_image_file(path: str | Path, degrees: int) -> bool:
    """把本地图片物理旋转 90/180/270 度（顺时针为正）。

    用于题库配图管理里的“手动旋转兜底”。只支持 JPEG/PNG/WebP 静态图；
    失败返回 False，调用方负责转成 400/提示。
    """
    try:
        deg = int(degrees) % 360
    except (TypeError, ValueError):
        return False
    if deg == 0:
        return True
    if deg not in (90, 180, 270):
        return False

    p = Path(path)
    tmp: Path | None = None
    try:
        from PIL import Image, ImageOps

        with Image.open(p) as src:
            fmt = (src.format or "").upper()
            if fmt not in _SUPPORTED_FORMATS or getattr(src, "n_frames", 1) > 1:
                return False
            # 历史图片可能还带着 EXIF 方向：先按浏览器看到的方向转正，再叠加手动旋转
            base = ImageOps.exif_transpose(src)
            transpose = {
                90: Image.Transpose.ROTATE_270,   # 顺时针 90°
                180: Image.Transpose.ROTATE_180,
                270: Image.Transpose.ROTATE_90,  # 逆时针 90°
            }[deg]
            fixed = base.transpose(transpose)
            out = _encode_fixed(fixed, fmt, src.info.get("icc_profile"))

        if not out:
            return False

        tmp = p.with_name(f".{p.name}.{uuid.uuid4().hex}.tmp")
        tmp.write_bytes(out)
        os.replace(tmp, p)
        logger.info("图片已物理旋转 %s°: %s -> %s", deg, p.name, fixed.size)
        return True
    except Exception as exc:
        logger.warning("图片物理旋转失败(%s): %s", p, exc)
        if tmp is not None:
            try:
                tmp.unlink()
            except OSError:
                pass
        return False
