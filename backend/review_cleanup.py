# -*- coding: utf-8 -*-
"""评讲记录清理：源活动被硬删除时同步删除 paper_reviews。

paper_reviews 在主库 smartkb.db，考试/练习/测验在 questions.db 或主库，
没有跨库外键；这里由三个删除入口显式调用，避免留下只读孤儿评讲。
"""
from __future__ import annotations

from backend.database import get_connection


def delete_reviews_for_source(source_type: str, source_id: int) -> int:
    try:
        with get_connection() as conn:
            cur = conn.cursor()
            cur.execute(
                "DELETE FROM paper_reviews WHERE source_type=? AND source_id=?",
                (str(source_type or ""), int(source_id)),
            )
            conn.commit()
            return int(cur.rowcount or 0)
    except Exception:
        # 源活动删除不能被评讲清理失败拖住；留日志给后续人工核对
        from backend.logger import logger
        logger.warning("[review] 清理评讲记录失败 source=%s:%s", source_type, source_id, exc_info=True)
        return 0
