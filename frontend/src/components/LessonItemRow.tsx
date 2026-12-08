/** 本节课条目行（学生端清单页共用） */
import React from 'react'
import { Button, Modal, Tag, Typography } from 'antd'
import { CheckCircleFilled, ClockCircleOutlined } from '@ant-design/icons'
import { useTranslation } from 'react-i18next'
import { itemIcon } from '../utils/resourceType'
import type { LessonItem } from '../api/lessonList'
import { percentStatus } from '../utils/score'
import './LessonItemRow.css'

const { Text } = Typography

interface Props {
  item: LessonItem
  onOpen: (item: LessonItem) => void
  /** 外链/下载/确认类：已打开后由学生点“我已完成” */
  onConfirm?: (item: LessonItem) => void
  compact?: boolean
  /** 历史/预览只读：不提供参与动作，仅可查看已完成内容 */
  readonly?: boolean
  /** 外链/下载首次打开时间戳：确认按钮至少等 15 秒 */
  confirmAfter?: number
}

const STATUS_KEYS: Record<string, string> = {
  '未交': 'statusUnsubmitted', '已交 · 等批改': 'statusSubmitted', '未考': 'statusNotTaken',
  '已完成': 'statusDone', '未做': 'statusNotDone', '未看': 'statusUnviewed', '已学习': 'statusViewed',
  '未听': 'statusUnheard', '未听完': 'statusUnfinished', '已听完': 'statusHeard', '未发言': 'statusUnspoken', '已发言': 'statusSpoken',
  '未打开': 'statusUnopened', '已打开': 'statusOpened', '未读': 'statusUnread', '待开始': 'statusWaiting',
  '已参与': 'statusJoined', '已投票': 'statusVoted', '已提交': 'statusCodeSubmitted', '未完成': 'statusUndone',
  '已学完': 'statusLearned',
  '已打开 · 待确认': 'statusOpenedPending', '已打开 · 未开始计时': 'statusOpenedNoTimer',
  '阅读完成 · 待检测': 'statusReadyCheck', '检测未通过 · 可重试': 'statusCheckFailed',
  '阅读完成 · 待教师生成检测题': 'statusReadyCheckNoQ', '待选资源': 'statusPending',
}

/** 成绩类条目的成绩文案：「得分 85/100」；考试重考取最高分时显示「最高 85/100」 */
const SCORED_RE = /^(得分|最高) ([\d.]+)\/100$/


const ruleSummary = (item: LessonItem, t: (k: string, o?: Record<string, unknown>) => string) => {
  const r = item.done_rule
  if (!r || !r.mode) return ''
  if (r.mode === 'none') return '仅展示，不计完成'
  if (r.mode === 'media') return `播放 ≥${r.media_pct || 80}%`
  if (r.mode === 'read') {
    const base = Number(r.min_seconds || 60)
    const need = Math.max(base, r.respect_minutes && item.minutes ? item.minutes * 36 : 0)
    const ck = r.require_checkpoint ? (r.checkpoint_gate === 'pass' ? ' + 检测答对' : ' + 检测提交') : ''
    return `阅读 ≥${Math.max(1, Math.round(need / 60))} 分钟 · 深度 ${r.min_scroll_pct || 80}%${ck}`
  }
  if (r.mode === 'confirm') {
    return item.type === 'link' ? '打开后确认'
      : item.type === 'note' ? '阅读后确认'
      : item.type === 'download' ? '打开/下载后确认'
      : '学生确认'
  }
  if (item.type === 'lesson_cast') return '完成讲演学习即算'
  if (['task', 'exam', 'practice', 'interaction_quiz', 'quest', 'code', 'discussion'].includes(item.type)) {
    return '提交/完成即算'
  }
  return '完成即算'
}

const ratingColor = (r: string) => r === '优秀' ? 'gold'
  : r === '良好' ? 'green'
  : r === '待巩固' ? 'red'
  : 'default'

const ratingText = (r: string, t: (k: string, o?: Record<string, unknown>) => string) => (
  r === '优秀' ? t('ratingExcellent')
  : r === '良好' ? t('ratingGood')
  : r === '待巩固' ? t('ratingWeak')
  : r === '合格' ? t('ratingLegacyPass')
  : r
)

function statusLabel(raw: string | undefined, t: (k: string, o?: Record<string, unknown>) => string): string {
  const s = String(raw || '')
  const m = s.match(/^已批改 (\d+)分$/)
  if (m) return t('graded', { n: m[1] })
  const sc = s.match(SCORED_RE)
  if (sc) return sc[1] === '最高' ? t('scoredBest', { n: sc[2] }) : t('scored', { n: sc[2] })
  const lc = s.match(/^已学完 · 检测 (\d+)分$/)
  if (lc) return t('statusDoneCheck', { n: lc[1] })
  const key = STATUS_KEYS[s]
  return key ? t(key) : s
}

const LessonItemRow: React.FC<Props> = ({ item, onOpen, onConfirm, compact, readonly = false, confirmAfter }) => {
  const { t } = useTranslation('lessonList')
  const done = item.done
  const isActivity = item.type === 'activity'
  const state = item.state || ''
  const percent = item.percent == null ? null : Number(item.percent)
  const unavailable = !!item.unavailable
  const isPending = item.type === 'pending'
  const canAct = !readonly && !done && !isActivity && !unavailable && !isPending && (item.type === 'note' || !!item.url)
  const [nowTs, setNowTs] = React.useState(Date.now())
  React.useEffect(() => {
    if (done || state !== 'opened' || item.done_mode !== 'confirm' || !confirmAfter) return
    const timer = window.setInterval(() => setNowTs(Date.now()), 1000)
    return () => window.clearInterval(timer)
  }, [done, state, item.done_mode, confirmAfter])
  const confirmWait = confirmAfter && state === 'opened' && item.done_mode === 'confirm'
    ? Math.max(0, Math.ceil((confirmAfter + 15_000 - nowTs) / 1000))
    : 0
  const canConfirm = !readonly && !done && !unavailable && state === 'opened' && confirmWait <= 0
    && item.done_mode === 'confirm' && !!onConfirm
  // 成绩类条目（作业/练习/考试/课堂测）统一按百分制着色，80/60 阈值与全站结果页一致
  const scoredPct = done && item.score_pct != null ? Number(item.score_pct) : null
  const pendingGrading = done && String(item.status_text || '').includes('等批改')
  const statusText = String(item.status_text || '')
  // 播客/音频类 HTML 的完成文案是「未听 / 未听完 / 已听完」，按它切换收听语义的按钮
  const isAudio = /听/.test(statusText) || /播客/.test(String(item.title || ''))
  const ctaLabel = (() => {
    if (item.type === 'note') return t('view')
    if (state === 'check') return t('checkNow')
    if (state === 'learning') return isAudio ? t('continueListening') : t('continueLearning')
    if (state === 'opened') return item.type === 'link' ? t('open') : t('switchToResource')
    switch (item.type) {
      case 'link': return t('open')
      case 'html': return isAudio ? t('startListening') : t('startLearning')
      case 'download': return t('openFile')
      case 'task': return t('goTask')
      case 'exam': return t('goExam')
      case 'practice': return t('goPractice')
      case 'interaction_quiz': return t('goQuiz')
      case 'quest': return t('goQuest')
      case 'code': return t('goCode')
      case 'discussion': return t('goDiscuss')
      case 'lesson_cast': return isAudio ? t('startListening') : t('startLearning')
      default: return t('go')
    }
  })()
  // 状态色：未开始=灰、学习中=蓝、待检测=金、待批改=橙、完成=绿/成绩色
  const tagColor = pendingGrading ? 'warning'
    : done ? (scoredPct != null ? percentStatus(scoredPct) : 'success')
    : state === 'learning' ? 'processing'
    : state === 'check' ? 'gold'
    : 'default'
  return (
    <div className={`lesson-item-row${compact ? ' lesson-item-row--compact' : ''}`}>
      <div className="lir-icon">{itemIcon(item.type)}</div>
      <div className="lir-main">
        <div style={{ fontWeight: 500, display: 'flex', gap: 6, alignItems: 'center', flexWrap: 'wrap' }}>
          <span style={{ color: done ? 'var(--text-secondary)' : undefined }}>{item.title || t('untitled')}</span>
          {!item.required && <Tag style={{ marginInlineEnd: 0 }} color="default">{t('optional')}</Tag>}
          {isActivity && <Tag style={{ marginInlineEnd: 0 }} color="default">{t('activity')}</Tag>}
        </div>
        <div className="lir-sub">
          {item.instruction || (item.type === 'note' ? t('noteHint') : '')}
          {item.minutes ? t('aboutMinutes', { n: item.minutes }) : ''}
        </div>
        {!done && ruleSummary(item, t) && (
          <div className="lir-rule">完成标准：{ruleSummary(item, t)}</div>
        )}
        {!done && state === 'learning' && percent != null && (
          <div style={{ height: 4, borderRadius: 4, background: 'var(--border-color, #f0f0f0)', marginTop: 6, overflow: 'hidden' }}>
            <div style={{ height: 4, width: `${Math.max(2, Math.min(100, percent))}%`, background: 'var(--primary-color)', borderRadius: 4 }} />
          </div>
        )}
      </div>
      {done ? (
        <div className="lir-actions">
          <Tag color={tagColor} style={{ marginInlineEnd: 0 }}>
            <CheckCircleFilled /> {statusLabel(item.status_text, t) || t('statusDone')}
          </Tag>
          {item.check_rating && (
            <Tag color={ratingColor(item.check_rating)}
              style={{ marginInlineEnd: 0 }}>{ratingText(item.check_rating, t)}</Tag>
          )}
          {(item.type === 'note' || !!item.url) && (
            <Button size="small" type="text" onClick={() => onOpen(item)}>
              {item.type === 'note' ? t('view') : t('reopen')}
            </Button>
          )}
        </div>
      ) : (
        <div className="lir-actions">
          {isPending && (
            <Tag color="warning" style={{ marginInlineEnd: 0 }}>{t('pendingResource')}</Tag>
          )}
          {unavailable && (
            <Tag color="error" style={{ marginInlineEnd: 0 }}>{t('resourceUnavailable')}</Tag>
          )}
          {!unavailable && !isPending && item.status_text && !isActivity && (
            <Tag color={tagColor} style={{ marginInlineEnd: 0 }}>
              {state === 'learning' && percent != null ? `${t('learning')} ${percent}%` : statusLabel(item.status_text, t)}
            </Tag>
          )}
          {isActivity && item.status_text && (
            <Tag color="default" style={{ marginInlineEnd: 0 }}>
              <ClockCircleOutlined /> {statusLabel(item.status_text, t)}
            </Tag>
          )}
          {!readonly && !done && !unavailable && state === 'opened' && item.done_mode === 'confirm' && onConfirm && (
            <Button size="small" type="primary" disabled={confirmWait > 0}
              onClick={() => onConfirm(item)}>
              {confirmWait > 0 ? t('markDoneIn', { s: confirmWait }) : t('markDone')}
            </Button>
          )}
          {canAct && (
            <Button size="small" type={state === 'opened' || item.type === 'link' ? 'default' : 'primary'}
              onClick={() => onOpen(item)}>
              {ctaLabel}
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
  // 便签最少停留 15 秒才能确认，避免「打开即点完成」
  const NOTE_DWELL_SECONDS = 15
  const [left, setLeft] = React.useState(0)
  React.useEffect(() => {
    if (!item) { setLeft(0); return }
    setLeft(NOTE_DWELL_SECONDS)
    const timer = window.setInterval(() => setLeft((v) => (v <= 1 ? 0 : v - 1)), 1000)
    return () => window.clearInterval(timer)
  }, [item?.item_id])
  const dwellBlocked = left > 0
  return (
    <Modal
      open={!!item}
      title={item?.title || t('note')}
      onCancel={onClose}
      footer={item && !item.done && canMark ? [
        <Button key="close" onClick={onClose}>{t('close')}</Button>,
        <Button key="done" type="primary" disabled={dwellBlocked}
          onClick={() => item && onDone(item)}>
          {dwellBlocked ? t('markDoneIn', { s: left }) : t('markDone')}
        </Button>,
      ] : [<Button key="close" onClick={onClose}>{t('close')}</Button>]}
      width={640}
    >
      {canMark && item && !item.done && (
        <div style={{ fontSize: 12, opacity: 0.65, marginBottom: 8 }}>
          {t('noteDwellHint', { s: NOTE_DWELL_SECONDS })}
        </div>
      )}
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