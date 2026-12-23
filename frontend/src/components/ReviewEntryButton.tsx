import { useEffect, useState } from 'react'
import { Alert, Button, Modal, Radio, Select, Space, Spin, Typography, message } from 'antd'
import { PlayCircleOutlined } from '@ant-design/icons'
import { useNavigate } from 'react-router-dom'
import { useTranslation } from 'react-i18next'
import { ensureReview, getReviewOptions, reselectReview, type ReviewOptions, type ReviewSourceType } from '../api/reviews'
import apiClient from '../api/client'

interface Props {
  sourceType: ReviewSourceType
  sourceId: number
  size?: 'small' | 'middle' | 'large'
  type?: 'primary' | 'default' | 'dashed' | 'link' | 'text'
  block?: boolean
  disabled?: boolean
  className?: string
}

export default function ReviewEntryButton({
  sourceType, sourceId, size = 'middle', type = 'primary', block, disabled, className,
}: Props) {
  const { t } = useTranslation('review')
  const navigate = useNavigate()
  const [open, setOpen] = useState(false)
  const [loading, setLoading] = useState(false)
  const [starting, setStarting] = useState(false)
  const [opts, setOpts] = useState<ReviewOptions | null>(null)
  const [grade, setGrade] = useState('')
  const [cls, setCls] = useState('')
  const [mode, setMode] = useState<'quick' | 'full'>('quick')
  const [error, setError] = useState('')
  const [enabled, setEnabled] = useState(true)

  useEffect(() => {
    let alive = true
    apiClient.get('/api/config/public')
      .then((res) => { if (alive && res.data?.PAPER_REVIEW_ENABLED === false) setEnabled(false) })
      .catch(() => { /* 配置读不到时保持默认显示，由后端接口兜底 */ })
    return () => { alive = false }
  }, [])

  useEffect(() => {
    if (!open) return
    let alive = true
    setLoading(true)
    setError('')
    getReviewOptions(sourceType, sourceId)
      .then((data) => {
        if (!alive) return
        setOpts(data)
        const grades = data.grades || []
        const picked = grades.find((g) => (g.classes || []).includes(data.default_class)) || grades[0]
        setGrade(picked?.grade || '')
        const defaultInScope = !!data.default_class && (picked?.classes || []).includes(data.default_class)
        setCls(defaultInScope ? data.default_class : picked?.classes?.[0] || data.classes?.[0] || '')
        if (data.existing_id && data.existing_mode) setMode(data.existing_mode === 'full' ? 'full' : 'quick')
      })
      .catch((e: any) => {
        if (!alive) return
        setError(String(e?.response?.data?.detail || e?.message || t('entry.loadFailed')))
      })
      .finally(() => { if (alive) setLoading(false) })
    return () => { alive = false }
  }, [open, sourceType, sourceId, t])

  const selectedGrade = opts?.grades?.find((g) => g.grade === grade)
  const classOptions = selectedGrade?.classes || opts?.classes || []
  const hasExisting = !!opts?.existing_id
  const canStart = opts?.has_graded !== false
  const existingModeDiff = hasExisting && !!opts?.existing_mode && opts.existing_mode !== mode
  const gradedCount = Number(opts?.graded_count || 0)
  const expectedCount = Number(opts?.expected_count || 0)

  const refreshExisting = (nextClass: string) => {
    setLoading(true)
    getReviewOptions(sourceType, sourceId, nextClass || '')
      .then((data) => {
        setOpts(data)
        if (data.existing_id && data.existing_mode) setMode(data.existing_mode === 'full' ? 'full' : 'quick')
      })
      .catch(() => { /* 保留原选项，不打断选择 */ })
      .finally(() => setLoading(false))
  }

  const start = async (nextMode: 'quick' | 'full' = mode) => {
    setStarting(true)
    try {
      let review = await ensureReview({
        source_type: sourceType,
        source_id: sourceId,
        class_scope: cls,
        mode: nextMode,
      })
      if (review?.mode && review.mode !== nextMode) {
        review = await reselectReview(review.id, nextMode)
      }
      setOpen(false)
      navigate(`/review/${review.id}/present`)
    } catch (e: any) {
      message.error(String(e?.response?.data?.detail || e?.message || t('entry.startFailed')))
    } finally {
      setStarting(false)
    }
  }

  const continueExisting = () => {
    if (!opts?.existing_id) return
    setOpen(false)
    navigate(`/review/${opts.existing_id}/present`)
  }

  if (!enabled) return null

  return (
    <>
      <Button
        type={type}
        size={size}
        block={block}
        disabled={disabled}
        className={className}
        icon={<PlayCircleOutlined />}
        onClick={() => setOpen(true)}
      >
        {t('entry.startReview')}
      </Button>
      <Modal
        title={t('entry.title')}
        open={open}
        onCancel={() => { if (!starting) setOpen(false) }}
        width={560}
        footer={[
          <Button key="cancel" onClick={() => setOpen(false)} disabled={starting}>{t('entry.cancel')}</Button>,
          hasExisting && existingModeDiff ? (
            <Button key="reselect" onClick={() => void start(mode)} loading={starting} disabled={loading || !!error}>
              {t('entry.reselectMode')}
            </Button>
          ) : null,
          hasExisting ? (
            <Button key="go" type="primary" onClick={continueExisting} disabled={loading || !!error}>
              {t('entry.continue')}
            </Button>
          ) : (
            <Button key="go" type="primary" loading={starting} disabled={loading || !!error || !canStart}
              onClick={() => void start(mode)}>
              {mode === 'full' ? t('entry.startFull') : t('entry.startQuick')}
            </Button>
          ),
        ]}
      >
        <Spin spinning={loading}>
          {error ? <Alert type="error" showIcon message={error} /> : null}
          {opts ? (
            <Space direction="vertical" size={14} style={{ width: '100%' }}>
              {opts.existing_id ? (
                <Alert
                  type="info"
                  showIcon
                  message={t('entry.existing')}
                  description={t('entry.existingHint')}
                />
              ) : null}
              <div>
                <Typography.Text strong>{t('entry.classLabel')}</Typography.Text>
                <div style={{ display: 'flex', gap: 8, marginTop: 6 }}>
                  <Select
                    style={{ width: 150, flex: '0 0 150px' }}
                    value={grade || undefined}
                    placeholder={t('entry.gradePlaceholder')}
                    onChange={(value) => {
                      setGrade(value || '')
                      const g = (opts.grades || []).find((x) => x.grade === value)
                      const nextClass = g?.classes?.[0] || ''
                      setCls(nextClass)
                      refreshExisting(nextClass)
                    }}
                    options={(opts.grades || []).map((g) => ({ value: g.grade, label: g.grade }))}
                    showSearch
                  />
                  <Select
                    style={{ flex: 1, minWidth: 0 }}
                    value={cls || undefined}
                    placeholder={t('entry.classPlaceholder')}
                    onChange={(value) => {
                      const nextClass = value || ''
                      setCls(nextClass)
                      refreshExisting(nextClass)
                    }}
                    options={classOptions.map((c) => ({ value: c, label: c }))}
                    showSearch
                  />
                </div>
              </div>
              <div>
                <Typography.Text strong>{t('entry.modeLabel')}</Typography.Text>
                <Radio.Group
                  style={{ display: 'flex', gap: 8, marginTop: 6, width: '100%' }}
                  value={mode}
                  onChange={(e) => setMode(e.target.value)}
                >
                  <Radio.Button value="quick" style={{ flex: 1, textAlign: 'center' }}>
                    {t('entry.quick', { n: opts.quick_count })}
                  </Radio.Button>
                  <Radio.Button value="full" style={{ flex: 1, textAlign: 'center' }}>
                    {t('entry.full', { n: opts.full_count })}
                  </Radio.Button>
                </Radio.Group>
              </div>
              {!opts.existing_id && !canStart ? (
                <Alert type="warning" showIcon message={t('entry.noGraded')} />
              ) : null}
              {opts.existing_id || canStart ? (
                <Typography.Text type="secondary" style={{ fontSize: 12 }}>
                  {expectedCount > 0
                    ? t('entry.availability', { graded: gradedCount, expected: expectedCount })
                    : t('entry.availabilityNoExpected', { graded: gradedCount })}
                  {Number(opts.pending_count || 0) > 0 ? ` · ${t('entry.pending', { n: opts.pending_count })}` : ''}
                </Typography.Text>
              ) : null}
              {opts.sample_low ? (
                <Alert type="warning" showIcon
                  message={t('entry.sampleLow', { graded: gradedCount, expected: expectedCount })} />
              ) : null}
              {existingModeDiff ? (
                <Typography.Text type="secondary" style={{ fontSize: 12 }}>
                  {t('entry.reselectHint')}
                </Typography.Text>
              ) : null}
              <Typography.Text type="secondary" style={{ fontSize: 12 }}>
                {t('entry.hint')}
              </Typography.Text>
            </Space>
          ) : null}
        </Spin>
      </Modal>
    </>
  )
}
