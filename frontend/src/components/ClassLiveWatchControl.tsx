/**
 * 教师端「同步学生端观看」开关 + 预览入口（纯展示）。
 * 真实状态由页面里的 useClassLiveWatch 管理：默认开启、记住上次选择、开始活动才真正开播。
 */
import { Button, Space, Switch, Tag, Tooltip, Typography } from 'antd'
import { EyeOutlined, LinkOutlined } from '@ant-design/icons'
import { useTranslation } from 'react-i18next'
import type { LiveActivity } from '../api/classroomLive'
import type { ClassLiveWatchApi } from '../hooks/useClassLiveWatch'

const { Text } = Typography

interface Props {
  activity: LiveActivity
  grade: string
  cls: string
  live: ClassLiveWatchApi
  ready?: boolean
  compact?: boolean
  disabledHint?: string
}

export default function ClassLiveWatchControl({
  activity, grade, cls, live, ready = true, compact = false, disabledHint,
}: Props) {
  const { t } = useTranslation('classLive')

  const params = new URLSearchParams()
  if (grade) params.set('grade', grade)
  if (cls) params.set('class', cls)
  params.set('activity', activity)
  const previewHref = `/class-live?${params.toString()}`

  const tip = !ready
    ? (disabledHint || t('teacher.needClass'))
    : !live.enabled
      ? t('teacher.offHint')
      : (live.started ? t('teacher.onHint') : t('teacher.armedHint'))

  return (
    <Space size={8} wrap>
      <Tooltip title={tip}>
        <Space size={6} style={{ cursor: ready ? 'default' : 'not-allowed' }}>
          <Switch
            checked={live.enabled}
            loading={live.busy}
            disabled={!ready}
            size={compact ? 'small' : 'medium'}
            onChange={(v) => { void live.setEnabled(v) }}
            aria-label={t('teacher.switchLabel')}
          />
          <Text type={ready ? undefined : 'secondary'} style={{ fontSize: compact ? 13 : 14 }}>
            <EyeOutlined /> {t('teacher.switchLabel')}
          </Text>
        </Space>
      </Tooltip>
      {live.live && (
        <Tag color="green" style={{ marginInlineEnd: 0 }}>{t('teacher.liveTag')}</Tag>
      )}
      {live.enabled && ready && !live.started && (
        <Tag style={{ marginInlineEnd: 0 }}>{t('teacher.armedTag')}</Tag>
      )}
      {live.live && (
        <Button
          type="link" size="small" icon={<LinkOutlined />}
          href={previewHref} target="_blank" rel="noreferrer"
        >
          {t('teacher.preview')}
        </Button>
      )}
    </Space>
  )
}
