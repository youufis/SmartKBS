/** 首页轻量入口卡：授课中清单逐行展示（最多 3 条）；无课时也保留入口，
 *  回显最近一次结课清单（可补学），避免卡片随下课整块消失、首屏高度来回跳。 */
import React, { useCallback, useEffect, useRef, useState } from 'react'
import { Button, Card, Tag } from 'antd'
import { useNavigate } from 'react-router-dom'
import { useTranslation } from 'react-i18next'
import { PlayCircleFilled, RightOutlined } from '@ant-design/icons'
import { getCurrent, getCurrentVersions, getHistory, type LessonList } from '../api/lessonList'
import { useAutoRefresh } from '../pages/dashboard/useAutoRefresh'
import { useLessonLive } from '../hooks/useLessonLive'

const MAX_ROWS = 3

const LessonEntryCard: React.FC = () => {
  const { t } = useTranslation('lessonList')
  const navigate = useNavigate()
  const [lists, setLists] = useState<LessonList[]>([])
  const [loaded, setLoaded] = useState(false)
  const [recent, setRecent] = useState<LessonList | null>(null)
  // 历史只在「首屏无课」和「一节课刚下课」时各取一次：
  // 无课学生占大多数，不能每次 20s 轮询都打一遍 /history。
  const liveRef = useRef(false)
  const recentFetchedRef = useRef(false)
  const verRef = useRef('')
  const lastFullRef = useRef(0)

  const load = useCallback(async (force = false) => {
    try {
      // 大多数时间先打轻量版本号；只有版本变化 / 每 60 秒兜底 / WS 事件才拉全量
      if (!force) {
        const { versions } = await getCurrentVersions()
        const sig = JSON.stringify(versions)
        if (sig === verRef.current && Date.now() - lastFullRef.current < 60_000) return
        verRef.current = sig
      }
      const { lists: rows } = await getCurrent()
      lastFullRef.current = Date.now()
      const current = rows || []
      setLists(current)
      if (current.length) {
        liveRef.current = true
        return
      }
      const justEnded = liveRef.current
      liveRef.current = false
      if (recentFetchedRef.current && !justEnded) return
      const { lists: hist } = await getHistory(1)
      setRecent(hist?.[0] ?? null)
      recentFetchedRef.current = true
    } catch { /* 静默 */ } finally {
      setLoaded(true)
    }
  }, [])

  useEffect(() => { void load(true) }, [load])
  useAutoRefresh(() => { void load(false) }, 120_000)   // P1: 20s → 120s（有 useLessonLive WS 兜底）
  useLessonLive(() => { void load(true) })

  const shown = lists.slice(0, MAX_ROWS)
  const more = lists.length - shown.length
  const recentRow = lists.length === 0 ? recent : null
  const openList = (id: string) => navigate(`/lesson-list?open=${encodeURIComponent(id)}`)

  return (
    <Card size="small" loading={!loaded} style={{ marginBottom: 12 }}>
      <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
        <div style={{ fontWeight: 600 }}>📌 {t('title')}</div>
        <a
          role="button"
          tabIndex={0}
          style={{ marginLeft: 'auto', fontSize: 12, color: 'var(--primary-color)', cursor: 'pointer', flexShrink: 0 }}
          onClick={() => navigate('/lesson-list')}
          onKeyDown={(ev) => { if (ev.key === 'Enter' || ev.key === ' ') { ev.preventDefault(); navigate('/lesson-list') } }}
        >
          {t('fullList')} <RightOutlined style={{ fontSize: 10 }} />
        </a>
      </div>
      {shown.map((l, idx) => (
        <div
          key={l.id}
          style={{
            display: 'flex', alignItems: 'center', gap: 10, flexWrap: 'wrap',
            padding: '6px 0', borderTop: idx ? '1px solid var(--border-color, #f0f0f0)' : 'none',
            marginTop: idx ? 0 : 4,
          }}
        >
          {l.live?.status === 'running' && (
            <Tag color="error" style={{ marginInlineEnd: 0 }}><PlayCircleFilled /> {t('liveNow')}</Tag>
          )}
          <span style={{ fontSize: 13, opacity: 0.85 }}>
            {l.teacher?.name}{l.subject ? ` · ${l.subject}` : ''} · {l.title}
          </span>
          <span style={{ fontSize: 12, opacity: 0.55 }}>
            {t('progress')} {l.progress.done}/{l.progress.total}
          </span>
          <Button size="small" type="primary" style={{ marginLeft: 'auto' }}
            onClick={() => openList(l.id)}>
            {t('enter')}
          </Button>
        </div>
      ))}
      {recentRow && (
        <div style={{
          display: 'flex', alignItems: 'center', gap: 10, flexWrap: 'wrap',
          padding: '6px 0 2px', marginTop: 4,
        }}>
          <Tag style={{ marginInlineEnd: 0 }}>{t('closed')}</Tag>
          <span
            title={`${t('lastLesson')} · ${recentRow.teacher?.name}${recentRow.subject ? ` · ${recentRow.subject}` : ''} · ${recentRow.title}`}
            style={{ flex: '1 1 140px', fontSize: 13, opacity: 0.85, minWidth: 0, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}
          >
            {t('lastLesson')} · {recentRow.teacher?.name}{recentRow.subject ? ` · ${recentRow.subject}` : ''} · {recentRow.title}
          </span>
          <span style={{ fontSize: 12, opacity: 0.55 }}>
            {t('progress')} {recentRow.progress.done}/{recentRow.progress.total}
          </span>
          <Button size="small" type="primary" ghost style={{ marginLeft: 'auto' }}
            onClick={() => openList(recentRow.id)}>
            {t('enter')}
          </Button>
        </div>
      )}
      {!lists.length && !recentRow && (
        <div style={{ fontSize: 12.5, opacity: 0.6, marginTop: 4 }}>{t('emptyGuide')}</div>
      )}
      {more > 0 && (
        <div style={{ fontSize: 12, marginTop: 4 }}>
          <a
            role="button"
            tabIndex={0}
            style={{ color: 'var(--primary-color)', cursor: 'pointer' }}
            onClick={() => navigate('/lesson-list')}
            onKeyDown={(ev) => { if (ev.key === 'Enter' || ev.key === ' ') { ev.preventDefault(); navigate('/lesson-list') } }}
          >
            {t('more', { n: more })} →
          </a>
        </div>
      )}
    </Card>
  )
}

export default LessonEntryCard
