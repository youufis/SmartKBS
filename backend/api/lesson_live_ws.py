"""课堂清单实时推送（/api/ws/lesson?token=...）

教师 开始授课 / 推进环节 / 结束授课 / 发布 / 结课 时广播事件；
学生端收到后刷新 /current（服务端仍按可见性过滤，事件本身不含敏感数据）。
"""
from __future__ import annotations

import json

from fastapi import APIRouter, Query, WebSocket, WebSocketDisconnect

from backend.auth import authenticate_payload
from backend.logger import logger

router = APIRouter()


class LessonLiveHub:
    def __init__(self) -> None:
        self.conns: set[WebSocket] = set()

    async def connect(self, ws: WebSocket) -> None:
        await ws.accept()
        self.conns.add(ws)

    def disconnect(self, ws: WebSocket) -> None:
        self.conns.discard(ws)

    async def broadcast(self, payload: dict) -> None:
        dead: list[WebSocket] = []
        text = json.dumps(payload, ensure_ascii=False)
        for ws in list(self.conns):
            try:
                await ws.send_text(text)
            except Exception:
                dead.append(ws)
        for ws in dead:
            self.disconnect(ws)


hub = LessonLiveHub()


@router.websocket("/lesson")
async def lesson_live_ws(websocket: WebSocket, token: str = Query("")):
    user = authenticate_payload(token or "")
    if not user:
        await websocket.close(code=4401)
        return
    await hub.connect(websocket)
    try:
        while True:
            # 客户端心跳（"ping"），保持连接
            await websocket.receive_text()
    except WebSocketDisconnect:
        hub.disconnect(websocket)
    except Exception as e:
        logger.debug(f"[lesson-live] ws 断开: {e}")
        hub.disconnect(websocket)
