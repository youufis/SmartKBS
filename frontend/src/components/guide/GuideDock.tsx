/**
 * 平台向导：全局悬浮入口 + 右侧面板（搜索 / 问答两种模式共用一个面板）。
 *
 * 设计要点
 * - 目录懒加载：首次打开才请求，失败即整块隐藏，不影响主流程；
 * - 输入时先用本地目录做即时匹配，回车才走后端检索（避免每敲一个字都打接口）；
 * - 答案卡只渲染结构化字段，不渲染模型返回的 HTML / 链接，防注入；
 * - 跳转前关闭面板，跳转/反馈都埋点。
 */
import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { useLocation, useNavigate } from 'react-router-dom'
import { useTranslation } from 'react-i18next'
import { Button, Input, Space, Spin, Tooltip, type InputRef } from 'antd'
import {
  ArrowRightOutlined,
  CloseOutlined,
  CompassOutlined,
  DislikeOutlined,
  EyeInvisibleOutlined,
  EyeOutlined,
  LikeOutlined,
  QuestionCircleOutlined,
  SearchOutlined,
} from '@ant-design/icons'
import { askGuide, getGuideCatalog, getGuideSuggestions, trackGuide, type GuideAnswer, type GuideCatalog, type GuideFeature, type GuideSuggestions } from '../../api/guide'
import { useAuthStore } from '../../stores/authStore'
import { useIsMobile } from '../../hooks/useIsMobile'
import { message } from '../../utils/feedback'
import './guide.css'

const RECENT_KEY = 'smartkb_guide_recent'
const OPENED_KEY = 'smartkb_guide_opened'
const POS_KEY = 'smartkb_guide_pos'
const UI_TARGET_KEY = 'smartkb_guide_ui_target'
const HIDDEN_KEY = 'smartkb_guide_launcher_hidden'
const PANEL_POS_KEY = 'smartkb_guide_panel_pos'

type Pos = { x: number; y: number }

function readPos(): Pos | null {
  try {
    const raw = localStorage.getItem(POS_KEY)
    if (!raw) return null
    const p = JSON.parse(raw)
    if (typeof p?.x === 'number' && typeof p?.y === 'number') return { x: p.x, y: p.y }
  } catch {
    /* ignore */
  }
  return null
}

function readPanelPos(): Pos | null {
  try {
    const raw = localStorage.getItem(PANEL_POS_KEY)
    if (!raw) return null
    const p = JSON.parse(raw)
    if (typeof p?.x === 'number' && typeof p?.y === 'number') return { x: p.x, y: p.y }
  } catch {
    /* ignore */
  }
  return null
}

function defaultPanelPos(w: number, h: number): Pos {
  const wide = window.innerWidth >= 768
  const pw = Math.min(w || 320, window.innerWidth - 16)
  const ph = Math.min(h || 480, window.innerHeight - 96)
  const margin = wide ? 24 : 8
  return {
    // 默认靠右，不居中
    x: Math.max(8, window.innerWidth - pw - margin),
    y: Math.min(wide ? 78 : 56, Math.max(8, window.innerHeight - ph - 8)),
  }
}

function clampPos(p: Pos, w: number, h: number): Pos {
  const maxX = Math.max(8, window.innerWidth - w - 8)
  const maxY = Math.max(8, window.innerHeight - h - 8)
  return {
    x: Math.min(Math.max(8, p.x), maxX),
    y: Math.min(Math.max(8, p.y), maxY),
  }
}

function setUiTarget(text: string, path: string): void {
  if (!text) return
  try {
    sessionStorage.setItem(UI_TARGET_KEY, JSON.stringify({ text, path: path.split('?')[0], ts: Date.now() }))
  } catch {
    /* ignore */
  }
}

function flash(el: HTMLElement): void {
  el.classList.add('guide-flash')
  window.setTimeout(() => el.classList.remove('guide-flash'), 2400)
}

/** scrollIntoView 对“内部滚动容器”不一定生效，额外找最近的可滚动祖先再滚一次。 */
function scrollToTarget(el: HTMLElement): void {
  el.scrollIntoView({ block: 'center', behavior: 'smooth' })
  let parent = el.parentElement
  while (parent) {
    const style = getComputedStyle(parent)
    if (/(auto|scroll)/.test(style.overflowY) && parent.scrollHeight > parent.clientHeight + 4) {
      const top =
        el.getBoundingClientRect().top -
        parent.getBoundingClientRect().top +
        parent.scrollTop -
        parent.clientHeight / 2 +
        el.clientHeight / 2
      parent.scrollTo({ top: Math.max(0, top), behavior: 'smooth' })
      break
    }
    parent = parent.parentElement
  }
}

/** 跳转后定位到具体子功能：先点标签/分段，再找菜单/折叠头，最后滚动到同名标题。 */
function applyUiTarget(text: string): boolean {
  const norm = (s: string) => (s || '').replace(/\s+/g, '').toLowerCase()
  const want = norm(text)
  if (!want) return false

  const taps = Array.from(
    document.querySelectorAll<HTMLElement>('[role="tab"], .ant-segmented-item, .ant-tabs-tab'),
  ).find((el) => norm(el.textContent || '').includes(want))
  if (taps) {
    taps.click()
    scrollToTarget(taps)
    flash(taps)
    return true
  }

  const navs = Array.from(
    document.querySelectorAll<HTMLElement>('.ant-menu-item, .ant-collapse-header'),
  ).find((el) => norm(el.textContent || '').includes(want))
  if (navs) {
    navs.click()
    scrollToTarget(navs)
    flash(navs)
    return true
  }

  const target = Array.from(
    document.querySelectorAll<HTMLElement>('h1, h2, h3, h4, h5, .ant-card-head-title, label, .ant-form-item-label'),
  ).find((el) => {
    const textContent = norm(el.textContent || '')
    return textContent === want || textContent.startsWith(want)
  })
  if (target) {
    scrollToTarget(target)
    flash(target)
    return true
  }
  return false
}

function canonicalUrl(url: string): string {
  const [rawPath, rawQuery = ''] = (url || '').split('?')
  const path = rawPath.replace(/\/+$/, '') || '/'
  if (!rawQuery) return path
  const params = new URLSearchParams(rawQuery)
  const keys = Array.from(new Set(Array.from(params.keys()))).sort()
  return `${path}?${keys.map((k) => `${k}=${params.get(k) ?? ''}`).join('&')}`
}

function defaultPos(isMobile: boolean, path: string): Pos {
  const chatLike = path.startsWith('/chat') || path.startsWith('/discussion-room')
  return {
    x: window.innerWidth - (isMobile ? 54 : 112),
    y: window.innerHeight - (isMobile ? 132 : chatLike ? 152 : 70),
  }
}

function readRecent(): string[] {
  try {
    const raw = sessionStorage.getItem(RECENT_KEY)
    const list = raw ? JSON.parse(raw) : []
    return Array.isArray(list) ? list.slice(0, 4) : []
  } catch {
    return []
  }
}

function addRecent(q: string): void {
  try {
    const list = readRecent().filter((x) => x !== q)
    list.unshift(q)
    sessionStorage.setItem(RECENT_KEY, JSON.stringify(list.slice(0, 4)))
  } catch {
    /* ignore */
  }
}

const COMMON_IDS: Record<string, string[]> = {
  student: ['dashboard', 'curriculum', 'practice', 'tasks', 'exam', 'chat'],
  teacher: ['dashboard', 'question-bank', 'exam', 'lesson-admin', 'rollcall', 'analytics'],
  admin: ['dashboard', 'user-mgmt', 'system-config', 'analytics', 'announcements', 'about'],
}

const GuideDock: React.FC = () => {
  const { t, i18n } = useTranslation('guide')
  const navigate = useNavigate()
  const location = useLocation()
  const isMobile = useIsMobile()
  const user = useAuthStore((s) => s.user)

  const [hidden, setHidden] = useState(false)
  // 首次默认显示；用户主动隐藏后记住（localStorage），可在面板/头像菜单恢复
  const [launcherHidden, setLauncherHidden] = useState(() => {
    try {
      return localStorage.getItem(HIDDEN_KEY) === '1'
    } catch {
      return false
    }
  })
  const [open, setOpen] = useState(false)
  const [catalog, setCatalog] = useState<GuideCatalog | null>(null)
  const [catalogError, setCatalogError] = useState(false)
  const [suggestions, setSuggestions] = useState<GuideSuggestions | null>(null)
  const [query, setQuery] = useState('')
  const [answer, setAnswer] = useState<GuideAnswer | null>(null)
  const [loading, setLoading] = useState(false)
  const [recent, setRecent] = useState<string[]>(readRecent)
  const [rated, setRated] = useState<number | null>(null)
  const inputRef = useRef<InputRef | null>(null)
  const launcherRef = useRef<HTMLButtonElement | null>(null)
  const posRef = useRef<Pos>({ x: 0, y: 0 })
  const dragRef = useRef<{ startX: number; startY: number; originX: number; originY: number; moved: boolean } | null>(null)
  const suppressClick = useRef(false)
  const [dragging, setDragging] = useState(false)
  const [pos, setPos] = useState<Pos>(() => readPos() || defaultPos(window.innerWidth < 768, window.location.pathname))
  const panelRef = useRef<HTMLDivElement | null>(null)
  const panelPosRef = useRef<Pos>({ x: 0, y: 0 })
  const panelDragRef = useRef<{ startX: number; startY: number; originX: number; originY: number } | null>(null)
  const [panelDragging, setPanelDragging] = useState(false)
  const [panelPos, setPanelPos] = useState<Pos>(() => readPanelPos() || defaultPanelPos(320, 480))

  // 目录：首次打开才拉，失败整块隐藏
  useEffect(() => {
    if (!open || catalog || catalogError) return
    getGuideCatalog()
      .then(setCatalog)
      .catch((err) => {
        if (err?.response?.status === 404) setHidden(true)
        else setCatalogError(true)
      })
  }, [open, catalog, catalogError])

  // 热门问题与本页入口：打开面板时拉一次，失败不影响主流程
  useEffect(() => {
    if (!open) return
    let alive = true
    getGuideSuggestions(location.pathname + location.search)
      .then((data) => { if (alive) setSuggestions(data) })
      .catch(() => { /* 失败就继续用本地常用入口 */ })
    return () => { alive = false }
  }, [open, location.pathname, location.search])

  // 任何地方（用户菜单等）都可以通过事件打开小K
  useEffect(() => {
    const openGuide = () => setOpen(true)
    window.addEventListener('smartkb:guide-open', openGuide)
    return () => window.removeEventListener('smartkb:guide-open', openGuide)
  }, [])

  // 快捷键：Ctrl/Cmd+K 开关，Esc 关闭
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if ((e.ctrlKey || e.metaKey) && (e.key.toLowerCase() === 'k' || e.code === 'KeyK')) {
        e.preventDefault()
        setOpen((v) => !v)
      } else if (e.key === 'Escape') {
        setOpen(false)
      }
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [])

  useEffect(() => {
    if (!open || !catalog) return
    if (!sessionStorage.getItem(OPENED_KEY)) {
      sessionStorage.setItem(OPENED_KEY, '1')
      trackGuide('open', { path: location.pathname, mode: 'panel' })
    }
    const timer = window.setTimeout(() => inputRef.current?.focus(), 120)
    return () => window.clearTimeout(timer)
  }, [open, catalog, location.pathname])

  useEffect(() => {
    setAnswer(null)
    setRated(null)
  }, [location.pathname, location.search])

  // 跳转后把用户送到具体标签/分区：先点标签，找不到再滚动到同名标题
  useEffect(() => {
    const timers: number[] = []
    let applied = false
    try {
      const raw = sessionStorage.getItem(UI_TARGET_KEY)
      if (!raw) return
      const { text, path: targetPath, ts } = JSON.parse(raw) as { text?: string; path?: string; ts?: number }
      if (!text || !ts || Date.now() - ts > 15000) {
        sessionStorage.removeItem(UI_TARGET_KEY)
        return
      }
      if (targetPath && !(location.pathname + location.search).startsWith(targetPath)) return
      sessionStorage.removeItem(UI_TARGET_KEY)
      const tryOnce = () => {
        if (applied) return
        applied = applyUiTarget(text)
      }
      timers.push(window.setTimeout(tryOnce, 450))
      timers.push(window.setTimeout(tryOnce, 1400))
    } catch {
      /* ignore */
    }
    return () => timers.forEach((x) => window.clearTimeout(x))
  }, [location.pathname, location.search])

  useEffect(() => {
    posRef.current = pos
  }, [pos])

  useEffect(() => {
    panelPosRef.current = panelPos
  }, [panelPos])

  useEffect(() => {
    if (!open) return
    const el = panelRef.current
    if (!el) return
    const saved = readPanelPos()
    setPanelPos(saved ? clampPos(saved, el.offsetWidth, el.offsetHeight) : defaultPanelPos(el.offsetWidth, el.offsetHeight))
  }, [open])

  // 点面板外关闭，像弹窗；点悬浮球自身不触发
  useEffect(() => {
    if (!open) return
    const onDown = (e: PointerEvent) => {
      const target = e.target as HTMLElement
      if (panelRef.current?.contains(target)) return
      if (target.closest('.guide-launcher')) return
      setOpen(false)
    }
    document.addEventListener('pointerdown', onDown, true)
    return () => document.removeEventListener('pointerdown', onDown, true)
  }, [open])

  // 用户没手动拖过时，换页自动避开聊天输入区等底部控件
  useEffect(() => {
    try {
      if (localStorage.getItem(POS_KEY)) return
    } catch {
      /* ignore */
    }
    setPos(defaultPos(isMobile, location.pathname))
  }, [location.pathname, isMobile])

  // 首次渲染与窗口尺寸变化时，把按钮夹回可视区域（换分辨率/缩小窗口不会飞出去）
  useEffect(() => {
    const el = launcherRef.current
    if (el) setPos((p) => clampPos(p, el.offsetWidth, el.offsetHeight))
  }, [isMobile])

  useEffect(() => {
    const onResize = () => {
      const el = launcherRef.current
      if (el) setPos((p) => clampPos(p, el.offsetWidth, el.offsetHeight))
      const panel = panelRef.current
      if (panel) setPanelPos((p) => clampPos(p, panel.offsetWidth, panel.offsetHeight))
    }
    window.addEventListener('resize', onResize)
    return () => window.removeEventListener('resize', onResize)
  }, [])

  const onPointerDown = (e: React.PointerEvent<HTMLButtonElement>) => {
    if (e.pointerType === 'mouse' && e.button !== 0) return
    const el = launcherRef.current
    if (!el) return
    const rect = el.getBoundingClientRect()
    dragRef.current = { startX: e.clientX, startY: e.clientY, originX: rect.left, originY: rect.top, moved: false }
    el.setPointerCapture?.(e.pointerId)
  }

  const onPointerMove = (e: React.PointerEvent<HTMLButtonElement>) => {
    const d = dragRef.current
    if (!d) return
    const dx = e.clientX - d.startX
    const dy = e.clientY - d.startY
    if (!d.moved && Math.abs(dx) + Math.abs(dy) > 6) {
      d.moved = true
      setDragging(true)
    }
    if (!d.moved) return
    const el = launcherRef.current
    const next = clampPos({ x: d.originX + dx, y: d.originY + dy }, el?.offsetWidth || 48, el?.offsetHeight || 48)
    posRef.current = next
    setPos(next)
  }

  const endDrag = (e: React.PointerEvent<HTMLButtonElement>) => {
    const d = dragRef.current
    dragRef.current = null
    if (!d) return
    try {
      launcherRef.current?.releasePointerCapture?.(e.pointerId)
    } catch {
      /* ignore */
    }
    if (d.moved) {
      suppressClick.current = true
      window.setTimeout(() => {
        suppressClick.current = false
      }, 300)
      setDragging(false)
      try {
        localStorage.setItem(POS_KEY, JSON.stringify(posRef.current))
      } catch {
        /* ignore */
      }
    }
  }

  const onPanelPointerDown = (e: React.PointerEvent<HTMLDivElement>) => {
    const target = e.target as HTMLElement
    if (target.closest('button, input, textarea, a')) return
    const el = panelRef.current
    if (!el) return
    const rect = el.getBoundingClientRect()
    panelDragRef.current = { startX: e.clientX, startY: e.clientY, originX: rect.left, originY: rect.top }
    e.currentTarget.setPointerCapture?.(e.pointerId)
    setPanelDragging(true)
  }

  const onPanelPointerMove = (e: React.PointerEvent<HTMLDivElement>) => {
    const d = panelDragRef.current
    if (!d) return
    const el = panelRef.current
    if (!el) return
    const next = clampPos(
      { x: d.originX + e.clientX - d.startX, y: d.originY + e.clientY - d.startY },
      el.offsetWidth,
      el.offsetHeight,
    )
    panelPosRef.current = next
    setPanelPos(next)
  }

  const onPanelPointerUp = (e: React.PointerEvent<HTMLDivElement>) => {
    if (!panelDragRef.current) return
    panelDragRef.current = null
    setPanelDragging(false)
    try {
      e.currentTarget.releasePointerCapture?.(e.pointerId)
      localStorage.setItem(PANEL_POS_KEY, JSON.stringify(panelPosRef.current))
    } catch {
      /* ignore */
    }
  }

  const resetPanelPos = () => {
    try {
      localStorage.removeItem(PANEL_POS_KEY)
    } catch {
      /* ignore */
    }
    const el = panelRef.current
    if (!el) return
    const next = defaultPanelPos(el.offsetWidth, el.offsetHeight)
    panelPosRef.current = next
    setPanelPos(next)
  }

  const path = location.pathname.replace(/\/+$/, '') || '/'
  const fullPath = (location.pathname + location.search).replace(/\/+$/, '') || '/'

  const pageFeature = useMemo(() => {
    const feats = catalog?.features || []
    // 1) 带 ?tab= 的精确匹配：/shared-center?tab=downloads -> 文件中心
    const targetUrl = canonicalUrl(fullPath)
    const exact = feats.find((f) => canonicalUrl(f.path || '') === targetUrl)
    if (exact) return exact
    // 2) 基础路由最长前缀
    let best: GuideFeature | undefined
    for (const f of feats) {
      const route = (f.route || (f.path || '').split('?')[0]).replace(/\/+$/, '')
      if (!route || route.includes(':')) continue
      if (path === route || (route !== '/' && path.startsWith(route + '/'))) {
        const bestLen = (best?.route || best?.path || '').length
        // 同一条路由上既挂了父功能又挂了子功能时，无 query 的页面优先算父功能
        if (!best || route.length > bestLen || (route.length === bestLen && (f.level || 1) < (best.level || 1))) {
          best = f
        }
      }
    }
    return best
  }, [catalog, fullPath, path])

  const family = useMemo(() => {
    if (!pageFeature) return { items: [] as GuideFeature[], isChildren: false }
    const feats = catalog?.features || []
    const byOrder = (a: GuideFeature, b: GuideFeature) => (a.order || 999) - (b.order || 999)
    const kids = feats.filter((f) => f.parent === pageFeature.id).sort(byOrder)
    if (kids.length > 0) return { items: kids, isChildren: true }
    if (pageFeature.parent) {
      const siblings = feats
        .filter((f) => f.parent === pageFeature.parent && f.id !== pageFeature.id)
        .sort(byOrder)
      if (siblings.length > 0) return { items: siblings, isChildren: false }
    }
    return { items: [] as GuideFeature[], isChildren: false }
  }, [catalog, pageFeature])

  const common = useMemo(() => {
    const feats = catalog?.features || []
    const role = String(user?.role || 'student')
    const ids = COMMON_IDS[role] || COMMON_IDS.student
    const picked = ids.map((id) => feats.find((f) => f.id === id)).filter((f): f is GuideFeature => Boolean(f) && f!.id !== pageFeature?.id)
    if (picked.length >= 4) return picked
    return feats.filter((f) => !picked.some((p) => p.id === f.id)).slice(0, 6 - picked.length).concat(picked)
  }, [catalog, user?.role, pageFeature?.id])

  const localMatches = useMemo(() => {
    const q = query.trim().toLowerCase()
    if (!q || answer) return []
    const scoreOf = (f: GuideFeature) => {
      const title = (f.title || '').toLowerCase()
      if (title === q) return 4
      if (title.includes(q)) return 3
      if ((f.aliases || []).some((a) => a.toLowerCase().includes(q))) return 2
      return 1
    }
    const seen = new Set<string>()
    return (catalog?.features || [])
      .filter((f) => {
        const hay = [f.title, f.summary, f.usage || '', ...(f.aliases || []), ...(f.menu_path || []), ...((f.actions || []).map((x) => x.title))].join(' ').toLowerCase()
        return hay.includes(q)
      })
      .sort((a, b) => scoreOf(b) - scoreOf(a) || (b.level || 1) - (a.level || 1))
      .filter((f) => {
        if (seen.has(f.title)) return false
        seen.add(f.title)
        return true
      })
      .slice(0, 5)
  }, [query, catalog, answer])

  const doAsk = useCallback(
    async (raw?: string) => {
      const q = (raw ?? query).trim()
      if (!q || loading) return
      setQuery(q)
      setAnswer(null)
      setRated(null)
      setLoading(true)
      try {
        const res = await askGuide(q, location.pathname + location.search, i18n.language || 'zh-CN')
        setAnswer(res)
        addRecent(q)
        setRecent(readRecent())
      } catch (err: any) {
        message.error(err?.response?.data?.detail || t('failed'))
      } finally {
        setLoading(false)
      }
    },
    [query, loading, location.pathname, location.search, i18n.language, t],
  )

  const go = useCallback(
    (feature: GuideFeature) => {
      trackGuide('navigate', {
        result_id: feature.id,
        path: location.pathname,
        mode: answer?.mode || 'local',
        question: query,
      })
      if (feature.ui_text) setUiTarget(feature.ui_text, feature.path)
      setQuery('')
      setOpen(false)
      navigate(feature.path)
    },
    [answer?.mode, location.pathname, navigate, query],
  )

  const runAction = useCallback(() => {
    const action = answer?.action
    if (!action) return
    if (action.type === 'prefill' && action.q) {
      navigator.clipboard?.writeText(action.q).then(
        () => message.success(t('copied')),
        () => {},
      )
    }
    trackGuide('click', {
      result_id: (answer?.sources || [{}])[0]?.id || '',
      path: location.pathname,
      mode: answer?.mode || '',
      question: query,
    })
    if (action.ui_text) setUiTarget(action.ui_text, action.to)
    setQuery('')
    setOpen(false)
    navigate(action.to)
  }, [answer, location.pathname, navigate, query, t])

  const rate = useCallback(
    (rating: number) => {
      if (!answer) return
      setRated(rating)
      trackGuide('feedback', {
        rating,
        question: query,
        path: location.pathname,
        mode: answer.mode,
        result_id: (answer.sources || [{}])[0]?.id || '',
        confidence: answer.confidence,
      })
      if (rating < 0) message.info(t('feedbackThanks'))
    },
    [answer, query, location.pathname, t],
  )

  const feedback = useCallback(() => {
    if (!answer) return
    trackGuide('feedback', {
      rating: -1,
      question: query,
      path: location.pathname,
      mode: answer.mode,
      result_id: (answer.sources || [{}])[0]?.id || '',
      confidence: answer.confidence,
      comment: '未解决',
    })
    message.success(t('feedbackThanks'))
  }, [answer, query, location.pathname, t])

  if (hidden || !user) return null

  const toggleLauncher = () => {
    const next = !launcherHidden
    setLauncherHidden(next)
    try {
      localStorage.setItem(HIDDEN_KEY, next ? '1' : '0')
    } catch {
      /* ignore */
    }
    if (next) {
      setOpen(false)
      message.success(t('launcherHidden', { defaultValue: '已隐藏悬浮球，按 Ctrl+K 可随时打开' }))
    } else {
      message.success(t('launcherShown', { defaultValue: '已显示悬浮球' }))
    }
  }

  return (
    <>
      {!launcherHidden && (
      <button
        ref={launcherRef}
        type="button"
        className={`guide-launcher${isMobile ? ' is-mobile' : ''}${dragging ? ' is-dragging' : ''}`}
        style={{ left: pos.x, top: pos.y }}
        onPointerDown={onPointerDown}
        onPointerMove={onPointerMove}
        onPointerUp={endDrag}
        onPointerCancel={endDrag}
        onClick={() => {
          if (suppressClick.current) {
            suppressClick.current = false
            return
          }
          setOpen(true)
        }}
        aria-label={t('open')}
        title={`${t('title')}（Ctrl+K，可拖动）`}
      >
        <CompassOutlined />
        {!isMobile && <span>{t('launcher')}</span>}
      </button>
      )}

      {open && (
      <div
        ref={panelRef}
        className={`guide-window${isMobile ? ' is-mobile' : ''}${panelDragging ? ' is-dragging' : ''}`}
        style={{ left: panelPos.x, top: panelPos.y }}
        role="dialog"
        aria-modal="false"
        aria-label={t('title')}
      >
        <div className="guide-head">
          <div
            className="guide-head-top"
            onPointerDown={onPanelPointerDown}
            onPointerMove={onPanelPointerMove}
            onPointerUp={onPanelPointerUp}
            onPointerCancel={onPanelPointerUp}
            onDoubleClick={resetPanelPos}
            title={t('dragHint', { defaultValue: '拖动标题移动，双击复位' })}
          >
            <div>
              <div className="guide-title">
                <CompassOutlined /> {t('title')}
              </div>
              <div className="guide-sub">{t('subtitle')}</div>
            </div>
            <Space size={2}>
              <Tooltip title={launcherHidden ? t('showLauncher', { defaultValue: '显示悬浮球' }) : t('hideLauncher', { defaultValue: '隐藏悬浮球' })}>
                <Button
                  type="text"
                  icon={launcherHidden ? <EyeOutlined /> : <EyeInvisibleOutlined />}
                  onClick={toggleLauncher}
                  aria-label={launcherHidden ? t('showLauncher', { defaultValue: '显示悬浮球' }) : t('hideLauncher', { defaultValue: '隐藏悬浮球' })}
                />
              </Tooltip>
              <Button type="text" icon={<CloseOutlined />} onClick={() => setOpen(false)} aria-label={t('close')} />
            </Space>
          </div>
          <div className="guide-search">
            <Input
              ref={inputRef}
              value={query}
              allowClear
              prefix={<SearchOutlined />}
              placeholder={t('placeholder')}
              onChange={(e) => {
                setQuery(e.target.value)
                if (answer) {
                  setAnswer(null)
                  setRated(null)
                }
              }}
              onPressEnter={() => doAsk()}
            />
            <Button type="primary" onClick={() => doAsk()} loading={loading}>
              {t('ask')}
            </Button>
          </div>
        </div>

        <div className="guide-body">
          {loading || (!catalog && !catalogError) ? (
            <div className="guide-center">
              <Spin />
              <div className="guide-muted">{t('searching')}</div>
            </div>
          ) : catalogError ? (
            <div className="guide-center">
              <div className="guide-empty">{t('loadFailed', { defaultValue: '向导目录加载失败，请检查网络后重试' })}</div>
              <Button
                onClick={() => {
                  setCatalogError(false)
                  setCatalog(null)
                }}
              >
                {t('retry', { defaultValue: '重试' })}
              </Button>
            </div>
          ) : answer ? (
            <AnswerCard
              answer={answer}
              t={t}
              rated={rated}
              onRate={rate}
              onGo={go}
              onAction={runAction}
              onFollowup={(q) => doAsk(q)}
              onFeedback={feedback}
            />
          ) : query.trim() ? (
            <div className="guide-section">
              <div className="guide-label">{t('candidates')}</div>
              {localMatches.length > 0 ? (
                localMatches.map((f) => <FeatureRow key={f.id} feature={f} onGo={go} />)
              ) : (
                <div className="guide-empty">{t('noResult')}</div>
              )}
              <Button block type="primary" ghost icon={<QuestionCircleOutlined />} onClick={() => doAsk()}>
                {t('askHint')}
              </Button>
            </div>
          ) : (
            <>
              {pageFeature && (
                <div className="guide-section guide-page">
                  <div className="guide-label">{t('pageTitle', { name: pageFeature.title })}</div>
                  <div className="guide-muted">{pageFeature.summary}</div>
                  {pageFeature.usage && <div className="guide-muted" style={{ marginTop: 4 }}>{pageFeature.usage}</div>}
                  {(pageFeature.actions || []).length > 0 && (
                    <>
                      <div className="guide-label" style={{ marginTop: 10 }}>{t('pageActions')}</div>
                      <div className="guide-chips">
                        {(pageFeature.actions || []).slice(0, 4).map((a, i) => (
                          <button key={i} type="button" className="guide-chip" onClick={() => doAsk(a.question || a.title)}>
                            {a.title}
                          </button>
                        ))}
                      </div>
                    </>
                  )}
                  {family.items.length > 0 && (
                    <>
                      <div className="guide-label" style={{ marginTop: 10 }}>
                        {t(family.isChildren ? 'subFeatures' : 'siblings')}
                      </div>
                      {family.items.slice(0, 5).map((f) => (
                        <FeatureRow key={f.id} feature={f} onGo={go} />
                      ))}
                    </>
                  )}
                </div>
              )}

              {(suggestions?.questions || []).length > 0 && (
                <div className="guide-section">
                  <div className="guide-label">{t('hot')}</div>
                  <div className="guide-chips">
                    {(suggestions?.questions || []).slice(0, 6).map((q) => (
                      <button key={q.title} type="button" className="guide-chip" onClick={() => doAsk(q.question || q.title)}>
                        {q.title}
                      </button>
                    ))}
                  </div>
                </div>
              )}

              {recent.length > 0 && (
                <div className="guide-section">
                  <div className="guide-label">{t('recent')}</div>
                  <div className="guide-chips">
                    {recent.map((q) => (
                      <button key={q} type="button" className="guide-chip" onClick={() => doAsk(q)}>
                        {q}
                      </button>
                    ))}
                  </div>
                </div>
              )}

              <div className="guide-section">
                <div className="guide-label">{t('common')}</div>
                {common.map((f) => (
                  <FeatureRow key={f.id} feature={f} onGo={go} />
                ))}
              </div>
            </>
          )}
        </div>

        <div className="guide-foot">
          <span>{launcherHidden ? t('hiddenHint', { defaultValue: '悬浮球已隐藏 · Ctrl+K 打开' }) : t('local')}</span>
          <span className="guide-kbd">Ctrl K</span>
        </div>
      </div>
      )}
    </>
  )
}

const FeatureRow: React.FC<{ feature: GuideFeature; onGo: (f: GuideFeature) => void }> = ({ feature, onGo }) => (
  <button type="button" className="guide-row" onClick={() => onGo(feature)}>
    <span className="guide-row-main">
      <span className="guide-row-title">{feature.title}</span>
      <span className="guide-row-sub">
        {((feature.menu_path && feature.menu_path.length ? feature.menu_path : feature.breadcrumb) || []).join(' → ') ||
          feature.group}
      </span>
    </span>
    <ArrowRightOutlined className="guide-row-arrow" />
  </button>
)

const AnswerCard: React.FC<{
  answer: GuideAnswer
  t: (k: string, o?: Record<string, unknown>) => string
  rated: number | null
  onRate: (n: number) => void
  onGo: (f: GuideFeature) => void
  onAction: () => void
  onFollowup: (q: string) => void
  onFeedback: () => void
}> = ({ answer, t, rated, onRate, onGo, onAction, onFollowup, onFeedback }) => (
  <div className="guide-answer">
    <div className="guide-answer-title">{answer.title}</div>
    <div className="guide-answer-lead">{answer.lead}</div>
    {answer.notice && <div className="guide-notice">{answer.notice}</div>}

    {answer.steps.length > 0 && (
      <ol className="guide-steps">
        {answer.steps.map((s, i) => (
          <li key={i}>{s}</li>
        ))}
      </ol>
    )}

    {answer.checks.length > 0 && (
      <>
        <div className="guide-label">{t('checklist')}</div>
        <ul className="guide-checks">
          {answer.checks.map((s, i) => (
            <li key={i}>{s}</li>
          ))}
        </ul>
      </>
    )}

    {answer.action && (
      <Button type="primary" block onClick={onAction} icon={<ArrowRightOutlined />}>
        {answer.mode === 'handoff' ? t('goCompanion') : t('goThere')}
      </Button>
    )}

    {['none', 'permission', 'clarify', 'out_of_scope'].includes(answer.mode) && answer.features.length > 0 && (
      <div className="guide-section">
        <div className="guide-label">{answer.mode === 'permission' ? t('available') : t('candidates')}</div>
        {answer.features.map((f) => (
          <FeatureRow key={f.id} feature={f} onGo={onGo} />
        ))}
      </div>
    )}

    {(answer.mode === 'none' || answer.mode === 'out_of_scope') && (
      <Button block icon={<QuestionCircleOutlined />} onClick={onFeedback} style={{ marginTop: 8 }}>
        {t('feedback')}
      </Button>
    )}

    {answer.followups.length > 0 && (
      <div className="guide-section">
        <div className="guide-label">{t('related')}</div>
        <div className="guide-chips">
          {answer.followups.slice(0, 4).map((f, i) => (
            <button key={i} type="button" className="guide-chip" onClick={() => onFollowup(f.question || f.title)}>
              {f.title}
            </button>
          ))}
        </div>
      </div>
    )}

    <div className="guide-answer-foot">
      {answer.sources.length > 0 ? (
        <span>
          {t('source')}：{answer.sources[0].title}
          {answer.sources[0].updated ? ` · ${t('updated', { date: answer.sources[0].updated })}` : ''}
        </span>
      ) : (
        <span>{t('local')}</span>
      )}
      <span className="guide-rate">
        <button type="button" aria-label="helpful" className={rated === 1 ? 'on' : ''} onClick={() => onRate(1)}>
          <LikeOutlined />
        </button>
        <button type="button" aria-label="not helpful" className={rated === -1 ? 'on' : ''} onClick={() => onRate(-1)}>
          <DislikeOutlined />
        </button>
      </span>
    </div>
  </div>
)

export default GuideDock