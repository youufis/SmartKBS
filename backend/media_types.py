"""补齐 MIME 映射：让 nosniff 能安全开启。

为什么要单独一张表
------------------
``mimetypes.guess_type`` 在 Windows 上查的是注册表，``.webp`` / ``.woff2`` /
``.ttf`` 这类常常查不到（同一个 Python 在 Linux 上却能查出来）。查不到时
Starlette 的 ``FileResponse`` 会退回 ``text/plain``：

- **没开 nosniff 时**：浏览器自己"猜"类型，图片是图片、字体是字体，看着一切正常，
  所以这个坑一直没暴露；
- **开了 nosniff 后**：浏览器不再猜，``<img>`` 收到 ``text/plain`` 的 webp 直接空白，
  ``@font-face`` 收到 ``text/plain`` 的 woff2 直接不加载 —— 表现是"公式全变宋体/配图全白"，
  而且只在**没查到这个扩展名的机器**上复现（开发机装了 Office/浏览器往往能查到，服务器裸装查不到）。

所以：先补表，再上 ``X-Content-Type-Options: nosniff``（见 backend/middleware.py
的 SecurityHeadersMiddleware）。顺序反了就是线上事故。
"""
from __future__ import annotations

import mimetypes

#: 站点实际会下发的文件类型里，``guess_type`` 认不出来的那些
_EXTRA_TYPES = {
    ".webp": "image/webp",
    ".avif": "image/avif",
    ".woff": "font/woff",
    ".woff2": "font/woff2",
    ".ttf": "font/ttf",
    ".otf": "font/otf",
    ".eot": "application/vnd.ms-fontobject",
    ".md": "text/plain; charset=utf-8",
    ".gz": "application/gzip",
    ".map": "application/json",
}


def register_media_types() -> None:
    """把缺失的扩展名登记进标准表（幂等，重复调用无副作用）。"""
    for ext, content_type in _EXTRA_TYPES.items():
        mimetypes.add_type(content_type, ext)


register_media_types()
