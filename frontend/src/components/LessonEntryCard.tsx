/** 首页轻量入口卡：多课堂逐行展示（最多 5 条） */
import React, { useCallback, useEffect, useState } from 'react'
import { Button, Card, Tag } from 'antd'
import { useNavigate } from 'react-router-dom'
import { useTranslation } from 'react-i18next'
import { PlayCircleFilled } from '@ant-design/icons'
import { getCurrent, type LessonList } from '../api/lessonList'
import { useAutoRefresh } from '../pages/dashboard/useAutoRefresh'
import { useLessonLive } from '../hooks/useLessonLive'

const MAX_ROWS = 3

const LessonEntryCard: React.FC = () => {
  const { t } = useTranslation('lessonList')
  const navigate = useNavigate()
  const [lists, setLists] = useState<LessonList[]>([])

  const load = useCallback(async () => {
    try {
      const { lists: rows } = await getCurrent()
      setLists(rows || [])
    } catch { /* 静默 */ }
  }, [])

  useEffect(() => { load() }, [load])
  useAutoRefresh(load, 20_000)
  useLessonLive(load)

  if (!lists.length) return null
  const shown = lists.slice(0, MAX_ROWS)
  const more = lists.length - shown.length

  return (
    <Card size="small" style={{ marginBottom: 12 }}>
      <div style={{ fontWeight: 600, marginBottom: 4 }}>📌 {t('title')}</div>
      {shown.map((l, idx) => (
        <div
          key={l.id}
          style={{
            display: 'flex', alignItems: 'center', gap: 10, flexWrap: 'wrap',
            padding: '6px 0', borderTop: idx ? '1px solid var(--border-color, #f0f0f0)' : 'none',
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
            onClick={() => navigate('/lesson-list')}>
            {t('enter')}
          </Button>
        </div>
      ))}
      {more > 0 && (
        <div style={{ fontSize: 12, marginTop: 4 }}>
          <a style={{ color: 'var(--primary-color)', cursor: 'pointer' }} onClick={() => navigate('/lesson-list')}>
            {t('more', { n: more })} →
          </a>
        </div>
      )}
    </Card>
  )
}

export default LessonEntryCard