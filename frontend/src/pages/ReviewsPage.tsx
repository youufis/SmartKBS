import { useCallback, useEffect, useMemo, useState } from 'react'
import { Button, Card, Empty, Segmented, Space, Spin, Tag, Typography, message } from 'antd'
import { AuditOutlined, PlayCircleOutlined, ReloadOutlined } from '@ant-design/icons'
import { useNavigate } from 'react-router-dom'
import { useTranslation } from 'react-i18next'
import PageHeader from '../components/PageHeader'
import { listReviews, type ReviewListItem, type ReviewSourceType } from '../api/reviews'

const SOURCE_COLORS: Record<string, string> = { exam: 'blue', practice: 'green', quiz: 'purple' }
const STATUS_COLORS: Record<string, string> = { draft: 'default', ready: 'default', live: 'processing', done: 'green' }

function fmtTime(raw?: string) {
  if (!raw) return '-'
  return String(raw).replace('T', ' ').slice(0, 16)
}

export default function ReviewsPage() {
  const { t } = useTranslation('review')
  const navigate = useNavigate()
  const [rows, setRows] = useState<ReviewListItem[]>([])
  const [loading, setLoading] = useState(true)
  const [filter, setFilter] = useState<'all' | ReviewSourceType>('all')

  const load = useCallback(async () => {
    setLoading(true)
    try {
      setRows(await listReviews({ limit: 200 }))
    } catch (e: any) {
      message.error(String(e?.response?.data?.detail || e?.message || t('list.loadFailed')))
    } finally {
      setLoading(false)
    }
  }, [t])

  useEffect(() => { void load() }, [load])

  const filtered = useMemo(
    () => (filter === 'all' ? rows : rows.filter((r) => r.source_type === filter)),
    [rows, filter],
  )

  const sourceLabel = (row: ReviewListItem) => {
    const key = `list.${row.source_type}`
    const label = t(key)
    return label && label !== key ? label : (row.source_label || row.source_type)
  }
  const statusLabel = (status: string) => {
    if (status === 'live') return t('list.statusLive')
    if (status === 'done') return t('list.statusDone')
    return t('list.statusDraft')
  }

  return (
    <div style={{ padding: 16 }}>
      <PageHeader
        icon={<AuditOutlined />}
        title={t('list.title')}
        subtitle={t('list.subtitle')}
        extra={(
          <Button icon={<ReloadOutlined />} loading={loading} onClick={() => void load()}>
            {t('list.refresh')}
          </Button>
        )}
      >
        <Segmented
          value={filter}
          onChange={(v) => setFilter(v as 'all' | ReviewSourceType)}
          options={[
            { label: t('list.all'), value: 'all' },
            { label: t('list.exam'), value: 'exam' },
            { label: t('list.practice'), value: 'practice' },
            { label: t('list.quiz'), value: 'quiz' },
          ]}
        />
      </PageHeader>

      <Spin spinning={loading}>
        {filtered.length === 0 ? (
          <Empty description={loading ? ' ' : t('list.emptyHint')} style={{ padding: '64px 0' }} />
        ) : (
          <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fill, minmax(320px, 1fr))', gap: 12 }}>
            {filtered.map((row) => (
              <Card key={row.id} size="small" styles={{ body: { padding: 16 } }}>
                <Space direction="vertical" size={10} style={{ width: '100%' }}>
                  <Space size={6} wrap>
                    <Tag color={SOURCE_COLORS[row.source_type] || 'default'}>{sourceLabel(row)}</Tag>
                    <Tag>{row.class_scope || t('list.allClasses')}</Tag>
                    <Tag color={STATUS_COLORS[row.status] || 'default'}>{statusLabel(row.status)}</Tag>
                    <Tag color="geekblue">{row.mode === 'full' ? t('present.modeFull') : t('present.modeQuick')}</Tag>
                  </Space>
                  <Typography.Text strong style={{ fontSize: 15, lineHeight: 1.5 }}>{row.title}</Typography.Text>
                  <Space size={8} wrap style={{ color: 'var(--text-secondary)', fontSize: 12 }}>
                    {row.subject ? <span>{t('list.subject')}：{row.subject}</span> : null}
                    <span>{t('list.updated')}：{fmtTime(row.updated_at)}</span>
                  </Space>
                  <div style={{ color: 'var(--text-secondary)', fontSize: 13 }}>
                    {t('list.progress', { taught: row.taught_count ?? 0, total: row.included_count ?? 0 })}
                  </div>
                  <Button
                    type="primary"
                    icon={<PlayCircleOutlined />}
                    onClick={() => navigate(`/review/${row.id}/present`)}
                  >
                    {(row.taught_count ?? 0) > 0 || row.status === 'live' ? t('list.continue') : t('list.open')}
                  </Button>
                </Space>
              </Card>
            ))}
          </div>
        )}
      </Spin>
    </div>
  )
}
