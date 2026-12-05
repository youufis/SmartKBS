/** 课堂清单实时通道：/api/ws/lesson（收到事件即回调刷新） */
import { useEffect, useRef } from 'react'
import { getToken } from '../api/client'
import { isNonRetryableClose } from '../utils/wsClose'

export function useLessonLive(onEvent: () => void) {
  const cbRef = useRef(onEvent)
  cbRef.current = onEvent

  useEffect(() => {
    let ws: WebSocket | null = null
    let closed = false
    let retry = 0
    let heartbeat: number | undefined

    const connect = () => {
      const token = getToken()
      if (!token || closed) return
      const proto = window.location.protocol === 'https:' ? 'wss' : 'ws'
      ws = new WebSocket(`${proto}://${window.location.host}/api/ws/lesson?token=${encodeURIComponent(token)}`)
      ws.onopen = () => {
        retry = 0
        heartbeat = window.setInterval(() => { try { ws?.send('ping') } catch { /* ignore */ } }, 25_000)
      }
      ws.onmessage = (e) => {
        try {
          const d = JSON.parse(e.data)
          if (d?.type === 'lesson_live') cbRef.current()
        } catch { /* ignore */ }
      }
      ws.onclose = (event) => {
        if (heartbeat) window.clearInterval(heartbeat)
        if (isNonRetryableClose(event.code)) return
        if (!closed) {
          retry += 1
          window.setTimeout(connect, Math.min(30_000, 1000 * 2 ** Math.min(retry, 5)))
        }
      }
      ws.onerror = () => { try { ws?.close() } catch { /* ignore */ } }
    }

    connect()
    return () => {
      closed = true
      if (heartbeat) window.clearInterval(heartbeat)
      try { ws?.close() } catch { /* ignore */ }
    }
  }, [])
}
