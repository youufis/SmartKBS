/**
 * 教师端「同步学生端观看」开关状态
 *
 * 口径：
 * - 开关偏好默认开启，并写 localStorage 记住上次选择（关闭后下次仍关闭）；
 * - 只有教师真正开始活动（active=true 或页面在动作前调用 ensureStarted）才开播，
 *   仅进入活动页 / 选中班级不会向学生端发布任何内容；
 * - 打开时调用 start，之后每 20 秒心跳续期；
 * - 切班/关闭/SPA 离开页面立即下线；浏览器关闭走 pagehide + sendBeacon，后端另有 150 秒过期兜底；
 * - 闯关正常结束（ready 变 false）只收回开关，不调用 stop，让后端冻结的终场 45 秒画面能看完。
 */
import { useCallback, useEffect, useRef, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { getToken } from '../api/client'
import {
  heartbeatClassLive, startClassLive, stopClassLive,
  type LiveActivity,
} from '../api/classroomLive'
import { message } from '../utils/feedback'

const HEARTBEAT_MS = 20000

interface Target {
  activity: LiveActivity
  grade: string
  cls: string
  key: string
  scopeKey?: string | number
}

export interface ClassLiveWatchOptions {
  /** 当前活动/班级是否具备同步条件（抽问选班、闯关有场次、点名选班） */
  ready?: boolean
  /** 教师是否已真正开始活动（进入页面不算） */
  active?: boolean
  /** 闯关场次 id 等：换场时让频道目标变化并停旧频道 */
  scopeKey?: string | number
}

function makeKey(activity: LiveActivity, grade: string, cls: string, scopeKey: string | number = ''): string {
  return `${activity}|${grade}|${cls}|${scopeKey}`
}

function prefStorageKey(activity: LiveActivity): string {
  return `smartkbs_class_live_watch_${activity}`
}

/** 默认开启；只有用户明确关过（存了 '0'）才默认关闭。 */
function readPref(activity: LiveActivity): boolean {
  try {
    return localStorage.getItem(prefStorageKey(activity)) !== '0'
  } catch {
    return true
  }
}

function beaconStop(target: Target) {
  const token = getToken()
  if (!token || typeof navigator === 'undefined' || typeof navigator.sendBeacon !== 'function') return
  try {
    const body = new Blob(
      [JSON.stringify({ grade: target.grade, class: target.cls, scope_key: target.scopeKey })],
      { type: 'application/json' },
    )
    navigator.sendBeacon(
      `/api/classroom-live/${target.activity}/stop?token=${encodeURIComponent(token)}`,
      body,
    )
  } catch {
    /* 页面已关闭：尽力而为，后端心跳过期会兜底 */
  }
}

export function useClassLiveWatch(
  activity: LiveActivity, grade: string, cls: string, opts: ClassLiveWatchOptions = {},
) {
  const { ready = true, active = true, scopeKey = '' } = opts
  const { t } = useTranslation('classLive')
  // prefOn = 开关展示值（记住的偏好，默认 true）；liveOn = 服务端频道当前真的在直播
  const [prefOn, setPrefOnState] = useState(() => readPref(activity))
  const [liveOn, setLiveOnState] = useState(false)
  const [busy, setBusy] = useState(false)
  const [startNonce, setStartNonce] = useState(0)
  const prefRef = useRef(prefOn)
  const liveRef = useRef(false)
  const readyRef = useRef(Boolean(ready))
  const activeRef = useRef(Boolean(active))
  const mountedRef = useRef(true)
  const targetRef = useRef<Target | null>(null)
  const inFlightRef = useRef<{ key: string; promise: Promise<void> } | null>(null)
  const startSeqRef = useRef(0)
  const nextKey = grade && cls ? makeKey(activity, grade, cls, scopeKey) : ''

  /** 停掉频道并把实际直播态复位。无 target 时只做状态复位（如结束本场后的终场冻结）。 */
  const stopLive = useCallback(async (target?: Target | null) => {
    startSeqRef.current += 1
    liveRef.current = false
    if (mountedRef.current) setLiveOnState(false)
    const tgt = target === undefined ? targetRef.current : target
    if (tgt) {
      try { await stopClassLive(tgt.activity, tgt.grade, tgt.cls, tgt.scopeKey) } catch { /* 关闭失败不拦操作 */ }
    }
  }, [])

  const startTarget = useCallback((target: Target): Promise<void> => {
    // 同一目标已有开播请求在途：复用同一个 Promise，保证动作 API 可以等频道真正开好再发
    if (inFlightRef.current?.key === target.key) return inFlightRef.current.promise
    const seq = ++startSeqRef.current
    if (mountedRef.current) setBusy(true)
    const promise = (async () => {
      let stale = false
      try {
        await startClassLive(target.activity, target.grade, target.cls, target.scopeKey)
        if (!mountedRef.current) return
        stale = seq !== startSeqRef.current || !prefRef.current || !activeRef.current
          || targetRef.current?.key !== target.key
        if (stale) {
          // 请求发出后用户关闭了开关/切了班：把刚建出来的频道立刻收掉。
          try { await stopClassLive(target.activity, target.grade, target.cls, target.scopeKey) } catch { /* ignore */ }
          return
        }
        liveRef.current = true
        setLiveOnState(true)
      } catch (e: unknown) {
        if (!mountedRef.current || seq !== startSeqRef.current) return
        const detail = (e as { response?: { data?: { detail?: unknown } } })?.response?.data?.detail
        message.error(typeof detail === 'string' && detail ? detail : t('teacher.startFailed'))
      } finally {
        if (inFlightRef.current?.key === target.key) inFlightRef.current = null
        if (mountedRef.current && seq === startSeqRef.current) setBusy(false)
        // 开播途中被关闭后又重新打开 / 切到新班级：上一次请求作废后触发自动开播 effect 补一次
        if (mountedRef.current && stale && prefRef.current && readyRef.current
          && activeRef.current && !liveRef.current) {
          setStartNonce((n) => n + 1)
        }
      }
    })()
    inFlightRef.current = { key: target.key, promise }
    return promise
  }, [t])

  /** 活动动作开始前调用：确保频道已开好（开关关闭或未选班时直接返回）。 */
  const ensureStarted = useCallback(async () => {
    // 页面动作已开始：先同步置位，防止「开播请求还在途时 active 先回 false」的竞态误开播
    activeRef.current = true
    if (!prefRef.current || !readyRef.current || liveRef.current) return
    const target = targetRef.current
    if (!target) return
    await startTarget(target)
  }, [startTarget])

  /** 暂停本次同步但保留开关偏好（如重置点名/重置抽问）。 */
  const stopNow = useCallback(async () => {
    await stopLive()
  }, [stopLive])

  // 目标班级/活动变化：旧目标若在播立即下线；新目标由自动开播 effect 接管
  useEffect(() => {
    const next: Target | null = nextKey ? { activity, grade, cls, key: nextKey, scopeKey } : null
    const prev = targetRef.current
    if (prev && prev.key !== nextKey) {
      if (liveRef.current) void stopLive(prev)
      else startSeqRef.current += 1
    }
    targetRef.current = next
  }, [nextKey, activity, grade, cls, scopeKey, stopLive])

  // 当前班级活动未开始/已结束：开关置灰，只收回实际直播态；不调用 stop（保住闯关终场 45 秒）
  useEffect(() => {
    readyRef.current = Boolean(ready)
    if (!ready && liveRef.current) {
      startSeqRef.current += 1
      liveRef.current = false
      setLiveOnState(false)
      setBusy(false)
    }
  }, [ready])

  // 活动/班级复位（重置抽问、重置点名、换场）：停止本次同步，但保留开关的“上次选择”
  useEffect(() => {
    activeRef.current = Boolean(active)
    if (!active && readyRef.current) {
      startSeqRef.current += 1
      if (liveRef.current) void stopLive()
    }
  }, [active, stopLive])

  // 偏好开启 + 活动真正开始 + 未直播 → 自动开播。
  // 用 0ms 定时器而不是直接调用：React StrictMode 首轮挂载-卸载会把定时器清掉，只保留一次启动。
  useEffect(() => {
    if (!prefOn || !ready || !active || !nextKey || liveOn) return
    const timer = window.setTimeout(() => {
      if (!mountedRef.current || !prefRef.current || !readyRef.current
        || !activeRef.current || liveRef.current) return
      const target = targetRef.current
      if (target && target.key === nextKey) void startTarget(target)
    }, 0)
    return () => window.clearTimeout(timer)
  }, [prefOn, ready, active, nextKey, liveOn, startNonce, startTarget])

  const setEnabled = useCallback(async (on: boolean) => {
    prefRef.current = on
    setPrefOnState(on)
    try { localStorage.setItem(prefStorageKey(activity), on ? '1' : '0') } catch { /* 隐私模式忽略 */ }
    if (!on) {
      if (liveRef.current) await stopLive()
      else {
        startSeqRef.current += 1
        liveRef.current = false
        setLiveOnState(false)
        setBusy(false)
      }
    }
    // 打开时若活动已开始，自动开播 effect 会接管；未开始则只记住开关，等首次动作再开播
  }, [activity, stopLive])

  // 心跳续期；频道被后端结束/过期时自动把实际状态拨回未直播，并按偏好重新拉起（活动仍在进行时）
  useEffect(() => {
    if (!liveOn) return
    let stopped = false
    let fails = 0
    const tick = async () => {
      const target = targetRef.current
      if (!target) {
        liveRef.current = false
        setLiveOnState(false)
        return
      }
      try {
        const res = await heartbeatClassLive(target.activity, target.grade, target.cls, target.scopeKey)
        if (stopped) return
        fails = 0
        if (!res.live) {
          liveRef.current = false
          setLiveOnState(false)
        }
      } catch (e: unknown) {
        if (stopped) return
        const status = (e as { response?: { status?: number } })?.response?.status
        fails += 1
        if (status === 403 || status === 404 || fails >= 3) {
          liveRef.current = false
          setLiveOnState(false)
        }
      }
    }
    const timer = window.setInterval(() => { void tick() }, HEARTBEAT_MS)
    return () => { stopped = true; window.clearInterval(timer) }
  }, [liveOn, nextKey])

  // 关闭/刷新浏览器：sendBeacon 立即下线；SPA 内离开页面则直接 stop
  useEffect(() => {
    mountedRef.current = true
    const onPageHide = () => {
      const target = targetRef.current
      if (target && liveRef.current) beaconStop(target)
    }
    window.addEventListener('pagehide', onPageHide)
    return () => {
      mountedRef.current = false
      window.removeEventListener('pagehide', onPageHide)
      const target = targetRef.current
      if (target && liveRef.current) {
        liveRef.current = false
        void stopClassLive(target.activity, target.grade, target.cls, target.scopeKey).catch(() => {})
      }
    }
  }, [activity])

  return {
    enabled: prefOn,
    live: liveOn,
    busy,
    ready: Boolean(nextKey),
    started: Boolean(active),
    setEnabled,
    ensureStarted,
    stopNow,
  }
}

export type ClassLiveWatchApi = ReturnType<typeof useClassLiveWatch>
