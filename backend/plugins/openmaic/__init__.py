"""OpenMAIC 插件入口（P0 契约实现）。

register: 建表 + 挂路由（无条件挂载；端点内部按开关 guard，关闭态不干活）
startup : 启用时才拉起轮询器；关闭态零后台足迹
shutdown: 回收轮询器
"""
from __future__ import annotations

import logging

NAME = "openmaic"

logger = logging.getLogger("smartkbs.plugins.openmaic")


def register(app) -> None:
    from backend.plugins.openmaic.db import ensure_tables
    ensure_tables()
    from backend.plugins.openmaic.router import router
    app.include_router(router, prefix="/api/openmaic", tags=["互动课堂 · OpenMAIC"])


def startup(app) -> None:
    from backend.plugins.openmaic import config as cfg, service
    if cfg.enabled():
        service.ensure_poller()


def shutdown(app) -> None:
    from backend.plugins.openmaic import service
    service.stop_poller()
