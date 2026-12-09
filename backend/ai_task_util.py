# -*- coding: utf-8 -*-
"""AI 报告后台任务公共入口。

统一「生成 Markdown → 落 ai_reports → 返回 report_id」的链路，
供考勤/督导/资源/通知等只读报告复用；不改变任何业务表。
"""
from __future__ import annotations

import time
import uuid
from typing import Any


async def submit_report_task(
    *,
    description: str,
    prompt: str,
    dedupe_key: str,
    cache_kind: str = "",
    cache_scope: str = "",
    created_by: str = "",
    cache_meta: dict[str, Any] | None = None,
    max_concurrent: int = 2,
    max_tokens: int | None = None,
    temperature: float | None = None,
    reuse_completed: bool = True,
) -> str:
    """提交一个「生成 Markdown 报告并落库」的后台任务，返回 task_id。"""
    from backend.api.chat_router import get_api_keys
    from backend.api.ai_service import call_ai_async
    from backend.ai_task_manager import AITask, TaskStatus, task_manager
    from backend.request_ctx import get_current_username

    api_key, _ = get_api_keys("")
    if not api_key:
        # 与 analytics 现有口径一致：不创建真实任务，直接返回失败任务，前端可读 error
        task_id = uuid.uuid4().hex[:12]
        task = AITask(task_id, description, owner_username=get_current_username())
        task.status = TaskStatus.FAILED
        task.error = "⚠️ AI 功能不可用：请管理员在「系统配置」中填写 DashScope API Key"
        task.completed_at = time.time()
        task_manager._tasks[task_id] = task  # type: ignore[attr-defined]
        return task_id

    async def _run() -> dict[str, Any]:
        try:
            text = await call_ai_async(
                prompt, api_key, use_kb=False, max_tokens=max_tokens,
                temperature=temperature,
            )
            report_id = None
            if cache_kind and cache_scope and text:
                from backend.ai_report_cache import save_report
                report_id = save_report(
                    cache_kind, cache_scope, text, created_by, meta=cache_meta or {},
                )
            return {"result": text, "report_id": report_id}
        except Exception as e:  # noqa: BLE001
            from backend.logger import logger
            logger.error("[AI报告] 生成失败: %s", e)
            return {"error": f"AI 生成出错：{e}"}

    return await task_manager.create_task(
        description=description,
        coro_factory=_run,
        dedupe_key=dedupe_key,
        max_concurrent=max_concurrent,
        reuse_completed=reuse_completed,
    )


def cached_report(kind: str, scope_key: str, max_age_hours: float):
    """读取未过期报告；无则返回 None。"""
    from backend.ai_report_cache import get_latest_report
    return get_latest_report(kind, scope_key, max_age_hours=max_age_hours)