"""研学伙伴（DeepTutor）插件入口（P0 契约实现）。"""
from __future__ import annotations

import logging

NAME = "deeptutor"
logger = logging.getLogger("smartkbs.plugins.deeptutor")


def register(app) -> None:
    from backend.plugins.deeptutor.db import ensure_tables
    ensure_tables()
    from backend.plugins.deeptutor.router import router
    app.include_router(router, prefix="/api/deeptutor", tags=["研学伙伴 · DeepTutor"])


def startup(app) -> None:
    from backend.plugins.deeptutor import config as cfg, service
    service.recover_orphans()
    if cfg.ready():
        service.ensure_worker()


def shutdown(app) -> None:
    from backend.plugins.deeptutor import service
    service.stop_worker()
