/** 教师首页入口卡：常驻；只列正在授课中的课堂清单，一键看进度 */
import React, { useCallback, useEffect, useState } from 'react'
import { Button, Card, Tag } from 'antd'
import { PlayCircleFilled } from '@ant-design/icons'
import { useNavigate } from 'react-router-dom'
import { useTranslation } from 'react-i18next'
import { getManage, type ManageList } from '../../api/lessonList'
import { useAutoRefresh } from './useAutoRefresh'
import { useLessonLive } from '../../hooks/useLessonLive'
import { useIsMobile } from '../../hooks/useIsMobile'

const MAX_ROWS = 3

const TeacherLessonCard: React.FC = () => {
  const { t } = useTranslation('lessonList')
  const navigate = useNavigate()
  const isMobile = useIsMobile()
  const [lists, setLists] = useState<ManageList[]>([])

  const load = useCallback(async () => {
    try {
      const { lists: rows } = await getManage({ progress: true })
      // 卡片常驻；只列授课中的课，未开始/已下课/已结课都不占位
      setLists(rows || [])
    } catch { /* 静默 */ }
  }, [])

  useEffect(() => { void load() }, [load])
  useAutoRefresh(load, 180_000)   // P1: 30s → 180s（有 useLessonLive WS 兜底）
  useLessonLive(() => { void load() })

  // 卡片常驻，但只列"正在上"的课：未开始 / 已下课 / 已结课都不占位
  const shown = lists
    .filter((l) => l.status === 'active' && l.live_status === 'running')
    .slice(0, MAX_ROWS)

  return (
    <Card
      size="small"
      style={{ marginBottom: 16 }}
      styles={{ body: { padding: '2px 16px 8px' } }}
      title={<span style={{ fontSize: 14, fontWeight: 600 }}>📌 {t('title')}</span>}
      extra={isMobile ? undefined : <a onClick={() => navigate('/lesson-admin')}>{t('manage')} →</a>}
    >
      {!shown.length && (
        <div style={{ fontSize: 12, opacity: 0.55, padding: '8px 0' }}>{t('teacherEmpty')}</div>
      )}
      {shown.map((l, idx) => (
        <div
          key={l.id}
          style={{
            display: 'flex', alignItems: 'center', gap: 8, padding: '6px 0', flexWrap: 'wrap',
            borderTop: idx ? '1px solid var(--border-color, #f0f0f0)' : 'none',
          }}
        >
          <Tag color="error" style={{ marginInlineEnd: 0 }}><PlayCircleFilled /> {t('liveNow')}</Tag>
          <div style={{ flex: 1, minWidth: 0 }}>
            <div style={{ fontSize: 13, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
              {l.title}
            </div>
            <div style={{ fontSize: 12, opacity: 0.55, marginTop: 2, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
              {[l.subject, l.course_name, l.scope_text, l.teacher_name].filter(Boolean).join(' · ')}
              {l.updated_at
                ? ` · ${t('updatedAt', { time: String(l.updated_at).slice(5, 16).replace('T', ' ') })}`
                : ''}
            </div>
          </div>
          <span style={{ fontSize: 12, opacity: 0.55, flexShrink: 0, marginLeft: 'auto' }}>
            {l.finished_count != null && l.expected_count != null
              ? `${t('doneOf', { n: l.finished_count, total: l.expected_count })} · `
              : ''}
            {t('itemsCount', { n: l.item_count })}
          </span>
          {/* 管理页不在移动白名单里，窄屏只做信息展示，不放会跳到"请用电脑端"的按钮 */}
          {!isMobile && (
            <Button size="small" type="primary" style={{ flexShrink: 0 }}
              onClick={() => navigate(`/lesson-admin?open=${encodeURIComponent(l.id)}`)}>
              {t('openProgress')}
            </Button>
          )}
        </div>
      ))}
    </Card>
  )
}

export default TeacherLessonCard
