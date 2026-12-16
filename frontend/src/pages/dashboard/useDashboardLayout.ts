/**
 * 首页版式偏好：手动选择 > 自动轮换 > 角色默认。
 *
 * 自动轮换沿用 chartVariant 的思路：用「角色 + 用户名 + 周期」做种子，
 * 同一周期内刷新/多标签页结果一致；用户手动选过之后永久以用户为准。
 * 默认：学生每周自动轮换；教师固定为「待办优先」，可手动开启自动。
 */
import { useCallback, useMemo, useState } from 'react'
import type { DashboardRole, LayoutOption, LayoutPeriod } from './layoutConfig'

const STORAGE_PREFIX = 'smartkbs.dashboard.layout.'
const PERIOD_KEY = 'smartkbs.dashboard.layout.period'

/** FNV-1a */
function hashStr(s: string): number {
  let h = 2166136261
  for (let i = 0; i < s.length; i += 1) {
    h ^= s.charCodeAt(i)
    h = Math.imul(h, 16777619)
  }
  return Math.abs(h)
}

function ymd(d: Date): string {
  return `${d.getFullYear()}-${d.getMonth() + 1}-${d.getDate()}`
}

/** ISO 周：周一为一周开始，跨年时按 ISO 年周计算 */
function weekKey(d: Date): string {
  const date = new Date(Date.UTC(d.getFullYear(), d.getMonth(), d.getDate()))
  const dayNum = date.getUTCDay() || 7
  date.setUTCDate(date.getUTCDate() + 4 - dayNum)
  const yearStart = new Date(Date.UTC(date.getUTCFullYear(), 0, 1))
  const weekNo = Math.ceil((((date.getTime() - yearStart.getTime()) / 86400000) + 1) / 7)
  return `${date.getUTCFullYear()}-W${weekNo}`
}

function periodKey(period: LayoutPeriod, d = new Date()): string {
  return period === 'week' ? weekKey(d) : ymd(d)
}

export function seededLayout<Id extends string>(
  role: DashboardRole,
  username: string,
  period: LayoutPeriod,
  options: readonly LayoutOption<Id>[],
  d = new Date(),
): Id {
  const key = `${role}:${username || 'anon'}:${periodKey(period, d)}`
  return options[hashStr(key) % options.length].id
}

function readPeriod(): LayoutPeriod {
  try {
    return localStorage.getItem(PERIOD_KEY) === 'day' ? 'day' : 'week'
  } catch {
    return 'week'
  }
}

function readStored<Id extends string>(
  role: DashboardRole,
  options: readonly LayoutOption<Id>[],
  defaultId: Id,
  autoByDefault: boolean,
): { mode: 'auto' | 'manual'; id: Id } {
  try {
    const raw = localStorage.getItem(STORAGE_PREFIX + role)
    if (raw === 'auto') return { mode: 'auto', id: defaultId }
    if (raw && options.some((o) => o.id === raw)) return { mode: 'manual', id: raw as Id }
  } catch {
    /* 隐私模式 / localStorage 被禁用：按默认走 */
  }
  return { mode: autoByDefault ? 'auto' : 'manual', id: defaultId }
}

export interface UseDashboardLayoutOptions<Id extends string> {
  role: DashboardRole
  username?: string
  options: readonly LayoutOption<Id>[]
  defaultId: Id
  /** 学生默认开启自动；教师默认固定 */
  autoByDefault: boolean
}

export interface DashboardLayoutState<Id extends string> {
  layout: Id
  mode: 'auto' | 'manual'
  period: LayoutPeriod
  choose: (id: Id) => void
  resetAuto: () => void
  setPeriod: (p: LayoutPeriod) => void
}

export function useDashboardLayout<Id extends string>({
  role, username, options, defaultId, autoByDefault,
}: UseDashboardLayoutOptions<Id>): DashboardLayoutState<Id> {
  const initial = useMemo(
    () => readStored(role, options, defaultId, autoByDefault),
    // options 是模块级常量，不会每次渲染变化；这里只按角色初始化一次
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [role],
  )
  const [mode, setMode] = useState<'auto' | 'manual'>(initial.mode)
  const [manualId, setManualId] = useState<Id>(initial.id)
  const [period, setPeriodState] = useState<LayoutPeriod>(() => readPeriod())

  const autoId = useMemo(
    () => seededLayout(role, username || 'anon', period, options),
    [role, username, period, options],
  )

  const choose = useCallback((id: Id) => {
    setManualId(id)
    setMode('manual')
    try {
      localStorage.setItem(STORAGE_PREFIX + role, id)
    } catch {
      /* 存不下就只在本次会话生效，不影响功能 */
    }
  }, [role])

  const resetAuto = useCallback(() => {
    setMode('auto')
    try {
      localStorage.setItem(STORAGE_PREFIX + role, 'auto')
    } catch {
      /* 同上 */
    }
  }, [role])

  const setPeriod = useCallback((p: LayoutPeriod) => {
    setPeriodState(p)
    try {
      localStorage.setItem(PERIOD_KEY, p)
    } catch {
      /* 同上 */
    }
  }, [])

  return {
    layout: mode === 'manual' ? manualId : autoId,
    mode,
    period,
    choose,
    resetAuto,
    setPeriod,
  }
}
