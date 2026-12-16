/** 学生"今日要事"条（极简版）：课堂清单、任务清单各自成页后，看板不再复述明细，
 *  只保留一行汇总与入口；整行可点直达任务清单简化态，键盘可达。 */
import React from 'react'
import { useNavigate } from 'react-router-dom'
import { useTranslation } from 'react-i18next'
import { Card, Tag, Typography } from 'antd'
import { ArrowRightOutlined, CheckCircleFilled, PushpinOutlined } from '@ant-design/icons'
import { useChartTheme } from './chartTheme'

const { Text } = Typography

interface Props {
  loading?: boolean
  todayMust: number
}

const TodoFocusCard: React.FC<Props> = ({ loading, todayMust }) => {
  const navigate = useNavigate()
  const { t } = useTranslation('dashboard')
  const ct = useChartTheme()
  const go = () => navigate('/task-todo?simple=1')

  return (
    <Card
      size="small"
      className="dash-card dash-todo-focus-card"
      loading={loading}
      style={{ cursor: 'pointer' }}
      styles={{ body: { padding: '8px 16px' } }}
      onClick={go}
      role="link"
      tabIndex={0}
      aria-label={todayMust > 0
        ? `${t('todoCard.title')}：${t('todoCard.todayMust', { n: todayMust })}`
        : `${t('todoCard.title')}：${t('enc.todayCalm')}`}
      onKeyDown={(ev) => { if (ev.key === 'Enter' || ev.key === ' ') { ev.preventDefault(); go() } }}
    >
      {/* 一行封口：标题 + 今天要做 N 项（或今日无急事）+ 完整清单入口。
          明细留在任务清单/课堂清单，看板不复述，首屏高度省下约 120px。 */}
      <div style={{ display: 'flex', alignItems: 'center', gap: 8, minWidth: 0 }}>
        <PushpinOutlined style={{ color: ct.primary, flexShrink: 0 }} />
        <Text strong style={{ fontSize: 14, flexShrink: 0 }}>{t('todoCard.title')}</Text>
        {todayMust > 0 ? (
          <Tag color="orange" style={{ margin: 0 }}>{t('todoCard.todayMust', { n: todayMust })}</Tag>
        ) : (
          <Text type="secondary" style={{ fontSize: 12.5, minWidth: 0 }} ellipsis>
            <CheckCircleFilled style={{ color: ct.success, marginRight: 4 }} />
            {t('enc.todayCalm')}
          </Text>
        )}
        <span style={{ flex: 1 }} />
        <span style={{ fontSize: 12, color: ct.primary, fontWeight: 500, flexShrink: 0, whiteSpace: 'nowrap' }}>
          {t('todoCard.viewAll')} <ArrowRightOutlined style={{ fontSize: 10 }} />
        </span>
      </div>
      {todayMust > 0 && (
        <div className="dash-todo-hint">{t('todoCard.hint')}</div>
      )}
    </Card>
  )
}

export default TodoFocusCard
