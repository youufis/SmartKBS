/** 本节课条目行（学生端清单页共用） */
import React from 'react'
import { Button, Modal, Tag, Typography } from 'antd'
import {
  CheckCircleFilled, LinkOutlined, FileTextOutlined, ThunderboltOutlined, ClockCircleOutlined,
} from '@ant-design/icons'
import { useTranslation } from 'react-i18next'
import { resourceIcon } from '../utils/resourceType'
import type { LessonItem } from '../api/lessonList'
import { percentStatus } from '../utils/score'

const { Text } = Typography

export function itemIcon(type: string): React.ReactNode {
  if (type === 'link') return <LinkOutlined />
  if (type === 'note') return <FileTextOutlined />
  if (type === 'activity') return <ThunderboltOutlined />
  return resourceIcon(type)
}

interface Props {
  item: LessonItem
  onOpen: (item: LessonItem) => void
  compact?: boolean
  /** 历史/预览只读：不提供参与动作，仅可查看已完成内容 */
  readonly?: boolean
}

const STATUS_KEYS: Record<string, string> = {
  '未交': 'statusUnsubmitted', '已交 · 等批改': 'statusSubmitted', '未考': 'statusNotTaken',
  '已完成': 'statusDone', '未做': 'statusNotDone', '未看': 'statusUnviewed', '已学习': 'statusViewed',
  '未听': 'statusUnheard', '未听完': 'statusUnfinished', '已听完': 'statusHeard', '未发言': 'statusUnspoken', '已发言': 'statusSpoken',
  '未打开': 'statusUnopened', '已打开': 'statusOpened', '未读': 'statusUnread', '待开始': 'statusWaiting',
  '已参与': 'statusJoined', '已投票': 'statusVoted', '已提交': 'statusCodeSubmitted', '未完成': 'statusUndone',
}

/** 成绩类条目的成绩文案：「得分 85/100」；考试重考取最高分时显示「最高 85/100」 */
const SCORED_RE = /^(得分|最高) ([\d.]+)\/100$/

function statusLabel(raw: string | undefined, t: (k: string, o?: Record<string, unknown>) => string): string {
  const s = String(raw || '')
  const m = s.match(/^已批改 (\d+)分$/)
  if (m) return t('graded', { n: m[1] })
  const sc = s.match(SCORED_RE)
  if (sc) return sc[1] === '最高' ? t('scoredBest', { n: sc[2] }) : t('scored', { n: sc[2] })
  const key = STATUS_KEYS[s]
  return key ? t(key) : s
}

const LessonItemRow: React.FC<Props> = ({ item, onOpen, compact, readonly = false }) => {
  const { t } = useTranslation('lessonList')
  const done = item.done
  const isActivity = item.type === 'activity'
  const canAct = !readonly && !done && !isActivity && (item.type === 'note' || !!item.url)
  // 成绩类条目（作业/练习/考试/课堂测）统一按百分制着色，80/60 阈值与全站结果页一致
  const scoredPct = done && item.score_pct != null ? Number(item.score_pct) : null
  const pendingGrading = done && String(item.status_text || '').includes('等批改')
  return (
    <div
      style={{
        display: 'flex', alignItems: 'center', gap: 10, padding: compact ? '7px 4px' : '10px 4px',
        borderBottom: '1px solid var(--border, #f0f0f0)', opacity: done ? 0.55 : 1,
      }}
    >
      <div style={{
        width: 34, height: 34, borderRadius: 8, flex: 'none',
        background: 'var(--primary-color)14', display: 'flex', alignItems: 'center',
        justifyContent: 'center', fontSize: 16,
      }}>
        {itemIcon(item.type)}
      </div>
      <div style={{ flex: 1, minWidth: 0 }}>
        <div style={{ fontWeight: 500, display: 'flex', gap: 6, alignItems: 'center', flexWrap: 'wrap' }}>
          <span style={{ textDecoration: done ? 'line-through' : 'none' }}>{item.title || t('untitled')}</span>
          {!item.required && <Tag style={{ marginInlineEnd: 0 }} color="default">{t('optional')}</Tag>}
        </div>
        <div style={{ fontSize: 12, opacity: 0.55, marginTop: 2 }}>
          {item.instruction || (item.type === 'note' ? t('noteHint') : '')}
          {item.minutes ? t('aboutMinutes', { n: item.minutes }) : ''}
        </div>
      </div>
      {done ? (
        <div style={{ display: 'flex', gap: 4, alignItems: 'center', flex: 'none' }}>
          <Tag
            color={pendingGrading ? 'warning'
              : scoredPct != null ? percentStatus(scoredPct) : 'success'}
            style={{ marginInlineEnd: 0 }}
          >
            <CheckCircleFilled /> {statusLabel(item.status_text, t) || t('statusDone')}
          </Tag>
          {(item.type === 'note' || !!item.url) && (
            <Button size="small" type="text" onClick={() => onOpen(item)}>
              {item.type === 'note' ? t('view') : t('reopen')}
            </Button>
          )}
        </div>
      ) : (
        <div style={{ display: 'flex', gap: 6, alignItems: 'center', flex: 'none' }}>
          {item.status_text && (
            <Tag color={isActivity ? 'default' : 'warning'} style={{ marginInlineEnd: 0 }}>
              {isActivity ? <ClockCircleOutlined /> : null} {statusLabel(item.status_text, t)}
            </Tag>
          )}
          {canAct && (
            <Button size="small" type={item.type === 'link' ? 'default' : 'primary'} onClick={() => onOpen(item)}>
              {item.type === 'note' ? t('view') : item.type === 'link' ? t('open') : t('go')}
            </Button>
          )}
        </div>
      )}
    </div>
  )
}

export default LessonItemRow

/** 便签查看弹窗（含自查打勾） */
export const NoteModal: React.FC<{
  item: LessonItem | null
  onClose: () => void
  onDone: (item: LessonItem) => void
  /** 历史（已结课）只读：不显示“我已完成”按钮 */
  canMark?: boolean
}> = ({ item, onClose, onDone, canMark = true }) => {
  const { t } = useTranslation('lessonList')
  return (
    <Modal
      open={!!item}
      title={item?.title || t('note')}
      onCancel={onClose}
      footer={item && !item.done && canMark ? [
        <Button key="close" onClick={onClose}>{t('close')}</Button>,
        <Button key="done" type="primary" onClick={() => item && onDone(item)}>{t('markDone')}</Button>,
      ] : [<Button key="close" onClick={onClose}>{t('close')}</Button>]}
      width={640}
    >
      <div style={{ maxHeight: '60vh', overflow: 'auto' }}>
        <pre style={{ whiteSpace: 'pre-wrap', fontFamily: 'inherit', margin: 0, lineHeight: 1.8 }}>
          {String(item?.payload?.md || item?.payload?.text || t('noContent'))}
        </pre>
        {Array.isArray(item?.payload?.attachments) && item!.payload.attachments.length > 0 && (
          <div style={{ marginTop: 12 }}>
            <Text type="secondary">{t('attachments')}</Text>
            {item!.payload.attachments.map((a: { name?: string; url?: string }, i: number) => (
              <div key={i}><a href={a.url} target="_blank" rel="noreferrer">{a.name || a.url}</a></div>
            ))}
          </div>
        )}
      </div>
    </Modal>
  )
}