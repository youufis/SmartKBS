/** 系统公告卡 */
import React from 'react'
import { useNavigate } from 'react-router-dom'
import { useTranslation } from 'react-i18next'
import { Button, Card, Space, Tag } from 'antd'
import { BellOutlined, RightOutlined } from '@ant-design/icons'
import type { AnnouncementItem } from '../../api/notifications'
import { useChartTheme } from './chartTheme'

/** 把 Markdown 压成一行可读纯文本（首页预览用，详情里仍是原样） */
function plainPreview(md: string): string {
  return String(md || '')
    .replace(/```[\s\S]*?```/g, ' ')
    .replace(/`([^`]*)`/g, '$1')
    .replace(/!\[[^\]]*\]\([^)]*\)/g, '')
    .replace(/\[([^\]]*)\]\([^)]*\)/g, '$1')
    .replace(/[*_#>~]+/g, '')
    .replace(/\s+/g, ' ')
    .trim()
}

const AnnouncementsCard: React.FC<{ announcements: AnnouncementItem[] }> = ({ announcements }) => {
  const navigate = useNavigate()
  const { t } = useTranslation('dashboard')
  const ct = useChartTheme()
  // 最新 3 条、每条单行：3 条刚好填满固定 118px 的 body，公告增减不会把卡片撑高。
  // 正文不铺在首页（首页是提醒，不是阅读器）；悬停标题可看纯文本摘要，完整内容点进详情。
  const rows = announcements.slice(0, 3)
  return (
    <Card
      size="small"
      className="dash-ann-card"
      style={{ marginBottom: 16, height: 164 }}
      title={<Space><BellOutlined style={{ color: ct.warning }} />{t('announcements')}</Space>}
      extra={<Button type="link" size="small" onClick={() => navigate('/announcements')}>{t('viewAll')} <RightOutlined /></Button>}
      styles={{ body: { padding: '2px 16px 8px', height: 118, overflow: 'hidden' } }}
    >
      {rows.length === 0 && (
        <div className="dash-ann-empty">{t('noAnnouncements')}</div>
      )}
      {rows.map((item, idx) => (
        <div
          key={item.id}
          onClick={() => navigate(`/announcements?id=${item.id}`)}
          role="button"
          tabIndex={0}
          aria-label={item.title}
          title={`${item.title}${item.content ? `\n${plainPreview(item.content)}` : ''}`}
          onKeyDown={(ev) => { if (ev.key === 'Enter' || ev.key === ' ') { ev.preventDefault(); navigate(`/announcements?id=${item.id}`) } }}
          className="dash-row dash-ann-row"
          style={{
            cursor: 'pointer', padding: '6px',
            borderBottom: idx === rows.length - 1 ? 'none' : '1px solid rgba(128,128,128,0.14)',
          }}
        >
          <div className="dash-ann-head">
            {item.is_pinned && <BellOutlined style={{ color: ct.warning, fontSize: 12, flexShrink: 0 }} />}
            <span className="dash-ann-title">{item.title}</span>
            <Tag
              color={item.priority === 'urgent' ? 'red' : item.priority === 'important' ? 'orange' : 'blue'}
              style={{ fontSize: 10, lineHeight: '16px', marginInlineEnd: 0, flexShrink: 0 }}
            >
              {item.priority === 'urgent' ? t('urgent') : item.priority === 'important' ? t('important') : t('normal')}
            </Tag>
          </div>
        </div>
      ))}
    </Card>
  )
}


export default AnnouncementsCard
