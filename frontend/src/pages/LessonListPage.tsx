/** 学生 · 本节课清单页（进行中 / 已结课） */
import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { Button, Card, Empty, Input, Select, Skeleton, Tabs, Tag } from 'antd'
import { Navigate, useNavigate, useSearchParams } from 'react-router-dom'
import { useTranslation } from 'react-i18next'
import { PlayCircleFilled, PushpinFilled, ReloadOutlined } from '@ant-design/icons'
import { getCurrent, getCurrentVersions, getHistory, getPreview, markItemDone, type LessonItem, type LessonList } from '../api/lessonList'
import LessonItemRow, { NoteModal } from '../components/LessonItemRow'
import PageHeader from '../components/PageHeader'
import { STAGE_TYPE_META } from '../utils/lessonStageTemplates'
import { useAutoRefresh } from './dashboard/useAutoRefresh'
import { useLessonLive } from '../hooks/useLessonLive'
import { authedFileUrl } from '../api/client'
import { useAuthStore } from '../stores/authStore'
import { message } from '../utils/feedback'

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
  onOpenNote: (it: LessonItem) => void
  readonly?: boolean
}> = ({ list, highlight, onChanged, onOpenNote, readonly = false }) => {
  const { t } = useTranslation('lessonList')
  const navigate = useNavigate()
  const liveStageId = list.live?.status === 'running' ? list.live.stage_id : 0
  const handleOpen = async (item: LessonItem) => {
    if (item.type === 'note') { onOpenNote(item); return }
    if (item.type === 'link' && item.url) {
      window.open(item.url, '_blank', 'noopener')
      try { await markItemDone(item.item_id, true) } catch { /* ignore */ }
      onChanged()
      return
    }
    if (item.url) {
      // /api/files/... 这类后端直链必须整页打开；SPA 路由会落到 * 兜底（跳登录）
      if (item.url.startsWith('/api/')) {
        window.open(authedFileUrl(item.url), '_blank', 'noopener')
      } else if (/^https?:/i.test(item.url)) {
        window.open(item.url, '_blank', 'noopener')
      } else {
        navigate(item.url)
      }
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
          {list.progress.total > 0 && list.progress.done >= list.progress.total && (
            <Tag color="gold" style={{ marginInlineEnd: 0, cursor: 'pointer' }}
              onClick={() => navigate('/score')}>{t('rewardEarned', { n: list.reward_points || 0 })}</Tag>
          )}
          <span style={{ marginLeft: 'auto', fontSize: 13, fontWeight: 400, opacity: 0.6 }}>
            {list.teacher?.name} · {list.progress.done}/{list.progress.total}
            {list.progress.extra_total > 0 ? ` ＋${list.progress.extra_done}/${list.progress.extra_total}` : ''}
          </span>
        </div>
      }
    >
      <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap', marginBottom: 10 }}>
        {list.stages.map((s) => (
          <Tag
            key={s.id}
            color={s.id === liveStageId ? 'processing' : s.state === 'done' ? 'success' : 'default'}
            style={{ marginInlineEnd: 0 }}
          >
            {STAGE_TYPE_META[s.type]?.emoji || '🧩'} {s.name}
          </Tag>
        ))}
      </div>
      <div style={{ fontSize: 12, opacity: 0.5, margin: '2px 0 8px' }}>
        {t('advice')}
      </div>
      {list.note && (
        <div style={{ background: 'var(--primary-color)0d', borderRadius: 6, padding: '6px 10px', fontSize: 13, marginBottom: 10 }}>
          💬 {list.note}
        </div>
      )}
      <div style={{ borderLeft: '2px solid var(--border-color, #f0f0f0)', paddingLeft: 14 }}>
        {list.stages.map((s) => (
          <div key={s.id} style={{ marginBottom: 12 }}>
            <div style={{ fontWeight: 600, fontSize: 13, marginBottom: 2 }}>
              {STAGE_TYPE_META[s.type]?.emoji || '🧩'} {s.name}

              
              {s.state === 'done' && <Tag color="success" style={{ marginLeft: 8 }}>✓</Tag>}
            </div>
            {s.items.length === 0 && <div style={{ fontSize: 12, opacity: 0.45 }}>{t('noItems')}</div>}
            {s.items.map((it) => (
              <LessonItemRow key={it.item_id} item={it} onOpen={handleOpen} readonly={readonly} />
            ))}
          </div>
        ))}
      </div>
      <div style={{ fontSize: 12, opacity: 0.5 }}>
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
  }, 20_000)
  useLessonLive(() => load(true))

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
                  <ListCard key={l.id} list={l} highlight={l.id === openId} onChanged={() => load(true)} onOpenNote={setNoteItem}
                    readonly={!!previewId || !!l.closed_at} />
                ))}
              </div>
            ))
          })()
        )}
      </Card>

      <NoteModal item={noteItem} onClose={() => setNoteItem(null)} onDone={handleNoteDone} canMark={!previewId && tab === 'current'} />
    </div>
  )
}

export default LessonListPage
