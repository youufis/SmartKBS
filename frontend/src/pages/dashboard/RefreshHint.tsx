/** 首页新鲜度提示：更新于 + 统一刷新入口 + 版式选择器插槽 */
import React from 'react'
import { useTranslation } from 'react-i18next'
import { Button, Typography } from 'antd'
import { ReloadOutlined } from '@ant-design/icons'

const { Text } = Typography

interface Props {
  updatedAt: number | null
  refreshing: boolean
  onRefresh: () => void
  /** 左侧插槽（版式选择器）；不传时保持原来的右对齐刷新条 */
  extra?: React.ReactNode
}

const RefreshHint: React.FC<Props> = ({ updatedAt, refreshing, onRefresh, extra }) => {
  const { t, i18n } = useTranslation('dashboard')
  const locale = i18n.language?.startsWith('en') ? 'en-US' : 'zh-CN'
  const timeText = updatedAt
    ? new Date(updatedAt).toLocaleTimeString(locale, { hour: '2-digit', minute: '2-digit' })
    : ''
  return (
    <div className="dash-refresh-row">
      {extra && <div className="dash-refresh-extra">{extra}</div>}
      <div className="dash-refresh-meta">
        {timeText && (
          <Text type="secondary" style={{ fontSize: 11 }}>{t('refresh.updatedAt', { time: timeText })}</Text>
        )}
        <Button
          type="text" size="small" icon={<ReloadOutlined spin={refreshing} />} onClick={onRefresh}
          aria-label={t('refresh.label')} title={t('refresh.label')}
        />
      </div>
    </div>
  )
}

export default RefreshHint
