/** 学生 · 本节课清单页（进行中 / 已结束） */
import React, { useCallback, useEffect, useRef, useState } from 'react'
import { Button, Card, Empty, Input, Progress, Select, Skeleton, Tabs, Tag } from 'antd'
import { Navigate, useNavigate, useSearchParams } from 'react-router-dom'
import { useTranslation } from 'react-i18next'
import { PlayCircleFilled, PushpinFilled, ReloadOutlined } from '@ant-design/icons'
import { getCurrent, getCurrentVersions, getHistory, getPreview, markItemDone, markItemOpened, type LessonItem, type LessonList } from '../api/lessonList'
import LessonItemRow, { NoteModal } from '../components/LessonItemRow'
import PageHeader from '../components/PageHeader'
import { STAGE_TYPE_META } from '../utils/lessonStageTemplates'
import { useAutoRefresh } from './dashboard/useAutoRefresh'
import { useLessonLive } from '../hooks/useLessonLive'
import { authedFileUrl } from '../api/client'
import { useAuthStore } from '../stores/authStore'
import { message } from '../utils/feedback'
import './LessonListPage.css'

/** 已打开的课件窗口：再次点「继续学习」时优先切回原标签页，避免重复开新后台页 */
const lessonWindows = new Map<number, Window | null>()

function sortLists(lists: LessonList[]): LessonList[] {
  return [...lists].sort((a, b) => {
    const la = a.live?.status === 'running' ? 1 : 0
    const lb = b.live?.status === 'running' ? 1 : 0
    if (la !== lb) return lb - la
    return String(b.published_at || '').localeCompare(String(a.published_at || ''))
  })
}

const ListCard: React.FC<{
  list: LessonList
  highlight?: boolean
  onChanged: () => void
  onOpenNote: (it: LessonItem, readonly: boolean) => void
  onConfirm: (it: LessonItem) => void
  readonly?: boolean
}> = ({ list, highlight, onChanged, onOpenNote, onConfirm, readonly = false }) => {
  const { t } = useTranslation('lessonList')
  const navigate = useNavigate()
  const liveStageId = list.live?.status === 'running' ? list.live.stage_id : 0
  const allItems = list.stages.flatMap((s) => s.items)
  const required = allItems.filter((it) => it.required && it.type !== 'activity')
  const remaining = required.filter((it) => !it.done)
  const doneCount = required.length - remaining.length
  const totalCount = required.length
  const pct = totalCount ? Math.round(doneCount * 100 / totalCount) : 0
  const remainMinutes = remaining.reduce((n, it) => n + Number(it.minutes || 0), 0) ||
    Math.ceil(remaining.length * 2.5)
  const next = remaining.find((it) => it.type === 'note' || !!it.url)
  const [collapsed, setCollapsed] = useState<Set<number>>(() => new Set())
  const collapsedInit = useRef(false)
  const openAtRef = useRef<Map<number, number>>(new Map())
  useEffect(() => {
    if (collapsedInit.current) return
    collapsedInit.current = true
    setCollapsed(new Set(list.stages.filter((s) => s.state === 'done').map((s) => s.id)))
  }, [list.id])
  useEffect(() => {
    setCollapsed((prev) => {
      const n = new Set(prev)
      list.stages.forEach((s) => { if (s.state === 'done') n.add(s.id) })
      return n
    })
  }, [list.progress.done])
  const toggleStage = (id: number) => setCollapsed((prev) => {
    const n = new Set(prev)
    if (n.has(id)) n.delete(id); else n.add(id)
    return n
  })
  const handleOpen = async (item: LessonItem) => {
    if (item.type === 'note') { onOpenNote(item, readonly); return }
    if (item.done_mode === 'confirm') openAtRef.current.set(item.item_id, Date.now())
    // window.open 必须在用户手势同步栈内调用，不能先 await 再打开（会被弹窗拦截）
    const markOpened = () => {
      if (!['link', 'html', 'download'].includes(item.type)) return
      void markItemOpened(item.item_id).then(() => onChanged()).catch(() => {})
    }
    if (item.type === 'link' && item.url) {
      window.open(item.url, '_blank', 'noopener')
      markOpened()
      return
    }
    if (item.url) {
      // /api/files/... 这类后端直链必须整页打开；SPA 路由会落到 * 兜底（跳登录）
      if (item.url.startsWith('/api/')) {
        // 已打开过就切回原课件标签页；否则新开并主动聚焦，避免重复开后台页
        const prev = lessonWindows.get(item.item_id)
        if (prev && !prev.closed) {
          try { prev.focus() } catch { /* ignore */ }
          return
        }
        const w = window.open(authedFileUrl(item.url), '_blank')
        lessonWindows.set(item.item_id, w)
        try { if (w) { w.opener = null; w.focus() } } catch { /* ignore */ }
      } else if (/^https?:/i.test(item.url)) {
        window.open(item.url, '_blank', 'noopener')
      } else {
        navigate(item.url)
      }
      markOpened()
    }
  }
  return (
    <Card
      id={`lesson-${list.id}`}
      style={{
        marginBottom: 16,
        borderColor: highlight ? 'var(--primary-color)' : undefined,
        boxShadow: highlight ? '0 0 0 3px rgba(22,119,255,.12)' : undefined,
      }}
      title={
        <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
          <b>{list.title}</b>
          {list.subject && <Tag>{list.subject}</Tag>}
          {list.live?.status === 'running' && <Tag color="error"><PlayCircleFilled /> {t('liveNow')}</Tag>}
          {!!list.closed_at && <Tag color="default">{t('closed')}</Tag>}
          {list.live?.status === 'ended' && !list.closed_at && <Tag color="default">{t('liveEnded')}</Tag>}
          {list.progress.total > 0 && list.progress.done >= list.progress.total && (
            <Tag color="gold" style={{ marginInlineEnd: 0, cursor: 'pointer' }}
              onClick={() => navigate('/score')}>{t('rewardEarned', { n: list.reward_points || 0 })}</Tag>
          )}
          <span style={{ marginLeft: 'auto', fontSize: 13, fontWeight: 400, opacity: 0.6 }}>
            {list.teacher?.name} · {doneCount}/{totalCount} · {pct}%
            {list.progress.extra_total > 0 ? ` ＋${list.progress.extra_done}/${list.progress.extra_total}` : ''}
          </span>
        </div>
      }
    >
      <div className="lesson-overview">
        <div className="lesson-overview-main">
          <div className="lesson-overview-num">{pct}%</div>
          <div style={{ minWidth: 0 }}>
            <div style={{ fontWeight: 600 }}>
              {doneCount}/{totalCount} 项已完成
              {list.progress.extra_total > 0 ? ` · 选做 ${list.progress.extra_done}/${list.progress.extra_total}` : ''}
            </div>
            <div style={{ fontSize: 12, opacity: 0.68, marginTop: 2 }}>
              {remaining.length
                ? `还需 ${remaining.length} 项 · 预计 ${remainMinutes} 分钟`
                : '本节课必做已完成 🎉'}
            </div>
          </div>
          {next && (
            <Button size="small" type="primary" className="lesson-next-btn" onClick={() => void handleOpen(next)}>
              {t('continueLearning')}：{next.title}
            </Button>
          )}
        </div>
        <Progress percent={pct} size="small" showInfo={false}
          strokeColor={pct >= 100 ? 'var(--color-success, #52c41a)' : undefined}
          style={{ margin: '8px 0 0' }} />
      </div>
      <div style={{ fontSize: 12, opacity: 0.62, margin: '2px 0 8px' }}>
        {t('advice')}
      </div>
      {list.note && (
        <div style={{ background: 'color-mix(in srgb, var(--primary-color) 5%, transparent)', borderRadius: 6, padding: '6px 10px', fontSize: 13, marginBottom: 10 }}>
          💬 {list.note}
        </div>
      )}
      {(!!list.closed_at || list.live?.status === 'ended') && (
        <div style={{ fontSize: 12, marginBottom: 8, color: list.can_makeup ? 'var(--color-warning-text, #ad6800)' : 'var(--text-secondary)' }}>
          {list.can_makeup
            ? `已结束 · 可在 ${String(list.makeup_until || '').slice(0, 16)} 前补学`
            : '已结束 · 仅可查看'}
        </div>
      )}
      <div style={{ borderLeft: '2px solid var(--border-color, #f0f0f0)', paddingLeft: 14 }}>
        {list.stages.map((s) => {
          const isCollapsed = collapsed.has(s.id)
          const stageDone = s.items.filter((it) => it.done).length
          return (
            <div key={s.id} style={{ marginBottom: 12 }}>
              <div className="lesson-stage-head" onClick={() => toggleStage(s.id)}>
                <span style={{ width: 12, opacity: 0.55, flex: 'none' }}>{isCollapsed ? '▸' : '▾'}</span>
                <span style={{ fontWeight: 600, fontSize: 13 }}>
                  {STAGE_TYPE_META[s.type]?.emoji || '🧩'} {s.name}
                </span>
                <span style={{ fontSize: 12, opacity: 0.55, marginLeft: 4 }}>
                  {stageDone}/{s.items.length}
                </span>
                {s.id === liveStageId && <Tag color="processing" style={{ marginInlineEnd: 0 }}>{t('liveNow')}</Tag>}
                {s.state === 'done' && <Tag color="success" style={{ marginInlineEnd: 0 }}>✓</Tag>}
                <span style={{ marginLeft: 'auto', fontSize: 12, opacity: 0.5 }}>
                  {isCollapsed ? '展开' : '收起'}
                </span>
              </div>
              {!isCollapsed && s.items.length === 0 && (
                <div style={{ fontSize: 12, opacity: 0.45 }}>{t('noItems')}</div>
              )}
              {!isCollapsed && s.items.map((it) => (
                <LessonItemRow key={it.item_id} item={it} onOpen={handleOpen} onConfirm={onConfirm} readonly={readonly} confirmAfter={openAtRef.current.get(it.item_id)} />
              ))}
            </div>
          )
        })}
      </div>
      <div style={{ fontSize: 12, opacity: 0.62 }}>
        {list.published_at ? `${t('publishedAt')} ${list.published_at}` : ''}
        {list.closed_at ? ` · ${t('closedAt')} ${list.closed_at}` : ''}
      </div>
    </Card>
  )
}

const LessonListPage: React.FC = () => {
  const { t } = useTranslation('lessonList')
  const navigate = useNavigate()
  const [sp] = useSearchParams()
  const openId = sp.get('open') || ''
  const previewId = sp.get('preview') ? openId : ''
  const user = useAuthStore((s) => s.user)
  const [previewList, setPreviewList] = useState<LessonList | null>(null)
  const [tab, setTab] = useState<'current' | 'history'>(openId ? 'current' : 'current')
  const [current, setCurrent] = useState<LessonList[]>([])
  const [history, setHistory] = useState<LessonList[]>([])
  const [loading, setLoading] = useState(true)
  const busyRef = useRef(false)
  const sigRef = useRef('')
  const verRef = useRef('')
  const [noteItem, setNoteItem] = useState<LessonItem | null>(null)
  const [noteReadonly, setNoteReadonly] = useState(false)
  const [lastUpdated, setLastUpdated] = useState('')
  const [fSub, setFSub] = useState<string | undefined>(undefined)
  const [fKw, setFKw] = useState('')

  const load = useCallback(async (silent = false) => {
    if (busyRef.current) return
    busyRef.current = true
    if (!silent) setLoading(true)
    try {
      if (previewId) {
        const { list } = await getPreview(previewId)
        const sig = JSON.stringify([list.id, list.version, list.progress?.done, list.live?.status])
        if (sig !== sigRef.current) {
          sigRef.current = sig
          setPreviewList(list)
        }
        setCurrent([]); setHistory([])
      } else {
        const [c, h] = await Promise.all([getCurrent(), getHistory()])
        const nextCurrent = sortLists(c.lists || [])
        const nextHistory = h.lists || []
        const sig = JSON.stringify([
          nextCurrent.map((x) => [x.id, x.version, x.progress?.done, x.live?.status]),
          nextHistory.map((x) => [x.id, x.version, x.progress?.done, x.closed_at]),
        ])
        if (sig !== sigRef.current) {
          sigRef.current = sig
          setCurrent(nextCurrent)
          setHistory(nextHistory)
        }
      }
      setLastUpdated(new Date().toLocaleTimeString('zh-CN', { hour: '2-digit', minute: '2-digit' }))
    } catch {
      setCurrent([]); setHistory([]); setPreviewList(null)
      sigRef.current = ''
    } finally {
      busyRef.current = false
      if (!silent) setLoading(false)
    }
  }, [previewId])

  useEffect(() => { load(false) }, [load])
  useAutoRefresh(async () => {
    if (previewId) { load(true); return }
    try {
      const { versions } = await getCurrentVersions()
      const sig = JSON.stringify(versions)
      if (sig !== verRef.current) {
        verRef.current = sig
        load(true)
      } else {
        setLastUpdated(new Date().toLocaleTimeString('zh-CN', { hour: '2-digit', minute: '2-digit' }))
      }
    } catch { /* 静默 */ }
  }, 120_000)   // P1: 20s → 120s（有 useLessonLive WS 兜底）
  useLessonLive(() => load(true))

  // 从 HTML 新标签页返回 / 完成心跳后，主动刷新清单（BroadcastChannel 即时，focus 兜底）
  useEffect(() => {
    let last = 0
    const refresh = () => {
      const now = Date.now()
      if (now - last < 1500) return
      last = now
      load(true)
    }
    const onVisible = () => { if (document.visibilityState === 'visible') refresh() }
    window.addEventListener('focus', refresh)
    document.addEventListener('visibilitychange', onVisible)
    let bc: BroadcastChannel | null = null
    try {
      bc = new BroadcastChannel('smartkb-lesson')
      bc.onmessage = () => refresh()
    } catch { /* 老浏览器不支持 */ }
    return () => {
      window.removeEventListener('focus', refresh)
      document.removeEventListener('visibilitychange', onVisible)
      try { bc?.close() } catch { /* ignore */ }
    }
  }, [load])

  useEffect(() => {
    if (loading) return
    if (openId && !previewId && current.length && history.length
        && !current.some((x) => x.id === openId) && history.some((x) => x.id === openId)) {
      setTab('history')
    }
  }, [loading, openId, previewId, current, history])

  useEffect(() => {
    // 预览时保留页头（含「学生视角预览」说明），不跳到清单锚点
    if (!loading && openId && !previewId) {
      const el = document.getElementById(`lesson-${openId}`)
      if (el) el.scrollIntoView({ behavior: 'smooth', block: 'start' })
    }
  }, [loading, openId, tab, previewId])

  const handleConfirm = async (item: LessonItem) => {
    try {
      await markItemDone(item.item_id, true)
      message.success(t('doneOk'))
      load(true)
    } catch {
      message.error(t('opFailed'))
    }
  }

  const handleNoteDone = async (item: LessonItem) => {
    try {
      await markItemDone(item.item_id, true)
      setNoteItem(null)
      message.success(t('doneOk'))
      load()
    } catch {
      message.error(t('opFailed'))
    }
  }

  if (!previewId && user && user.role !== 'student') {
    return <Navigate to="/dashboard" replace />
  }
  const baseLists = previewId ? (previewList ? [previewList] : []) : (tab === 'current' ? current : history)
  const kw = fKw.trim().toLowerCase()
  const lists = baseLists.filter((l) => {
    if (fSub && l.subject !== fSub) return false
    if (kw) {
      const hay = `${l.title} ${l.teacher?.name || ''} ${l.subject || ''}`.toLowerCase()
      if (!hay.includes(kw)) return false
    }
    return true
  })
  const subjectOptions = Array.from(new Set([...current, ...history].map((l) => l.subject).filter(Boolean)))

  return (
    <div>
      <PageHeader
        icon={<PushpinFilled />}
        title={t('title')}
        subtitle={t('subtitle')}
        extra={(
          <>
            <Button icon={<ReloadOutlined />} onClick={() => load(true)}>{t('refresh')}</Button>
            <Button onClick={() => navigate('/task-todo')}>{t('allTasks')}</Button>
          </>
        )}
      >
        {previewId ? (
          <span style={{ fontSize: 12, color: 'var(--text-secondary)' }}>
            👁 学生视角预览：展示学生看到的清单结构，完成状态按“未完成”呈现（不会读取任何学生数据）。
          </span>
        ) : (
          <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap', alignItems: 'center' }}>
            <Input allowClear placeholder={t('searchPh')} style={{ width: 220 }}
              value={fKw} onChange={(e) => setFKw(e.target.value)} />
            <Select allowClear placeholder={t('allSubjects')} style={{ width: 140 }}
              value={fSub} onChange={setFSub}
              options={subjectOptions.map((s) => ({ label: s, value: s }))} />
            <span style={{ fontSize: 12, color: 'var(--text-secondary)', marginLeft: 'auto' }}>
              {lastUpdated ? t('updatedAt', { time: lastUpdated }) : ''}
            </span>
          </div>
        )}
      </PageHeader>

      <Card styles={{ body: { padding: '4px 20px 16px' } }}>
        {!previewId && <Tabs
          activeKey={tab}
          onChange={(k) => setTab(k as 'current' | 'history')}
          items={[
            { key: 'current', label: `${t('tabCurrent')} (${current.length})` },
            { key: 'history', label: `${t('tabHistory')} (${history.length})` },
          ]}
        />}
        {loading ? <Skeleton active /> : lists.length === 0 ? (
          <Empty description={tab === 'current' ? t('emptyGuide') : t('emptyHistory')} />
        ) : (
          (() => {
            const groups = new Map<string, LessonList[]>()
            lists.forEach((l) => {
              const k = l.subject || t('lesson')
              groups.set(k, [...(groups.get(k) || []), l])
            })
            return Array.from(groups.entries()).map(([subj, arr]) => (
              <div key={subj}>
                <div style={{ fontSize: 13, fontWeight: 600, opacity: 0.6, margin: '6px 0' }}>
                  📚 {subj}（{arr.length}）
                </div>
                {arr.map((l) => (
                  <ListCard key={l.id} list={l} highlight={l.id === openId} onChanged={() => load(true)}
                    onOpenNote={(it, ro) => { setNoteItem(it); setNoteReadonly(ro) }}
                    onConfirm={handleConfirm}
                    readonly={!!previewId || ((!!l.closed_at || l.live?.status === 'ended') && !l.can_makeup)} />
                ))}
              </div>
            ))
          })()
        )}
      </Card>

      <NoteModal item={noteItem} onClose={() => setNoteItem(null)} onDone={handleNoteDone}
        canMark={!previewId && !noteReadonly} />
    </div>
  )
}

export default LessonListPage
