import React from 'react'
import { Button, Checkbox, Col, InputNumber, Row, Segmented, Select, Space, Tag, Typography } from 'antd'
import { useTranslation } from 'react-i18next'
import type { MixMode, QuestionTypeOption } from '../utils/questionMix'
import { splitRatio31 } from '../utils/questionMix'

const { Text } = Typography

interface Props {
  mode: MixMode
  onModeChange: (mode: MixMode) => void
  singleType: string
  onSingleTypeChange: (type: string) => void
  singleCount: number
  onSingleCountChange: (count: number) => void
  counts: Record<string, number>
  onCountsChange: (counts: Record<string, number>) => void
  options: QuestionTypeOption[]
  max?: number
}

/** 主观题需要后台 AI 批改，自由组合里给出提示 */
const AI_GRADED_TYPES = new Set(['short', 'essay', 'subjective'])
const MIX_TYPES = ['single', 'true_false']

const sumCounts = (counts: Record<string, number>) =>
  Object.values(counts || {}).reduce((sum, n) => sum + Math.max(0, Number(n) || 0), 0)

const QuestionMixEditor: React.FC<Props> = ({
  mode, onModeChange,
  singleType, onSingleTypeChange,
  singleCount, onSingleCountChange,
  counts, onCountsChange,
  options, max = 20,
}) => {
  const { t } = useTranslation('practice')
  const enabledCounts = Object.fromEntries(
    Object.entries(counts).filter(([type]) => options.some((o) => o.value === type)))
  const total = mode === 'single' ? singleCount : sumCounts(enabledCounts)
  const labelOf = (value: string) => options.find((o) => o.value === value)?.label || value
  const mixTypes = MIX_TYPES.filter((type) => options.some((o) => o.value === type))

  const splitMixed = (value: number) => {
    const n = value > 0 ? value : 5
    if (mixTypes.includes('true_false')) return splitRatio31(n)
    return { single: Math.max(1, Math.min(max, n)) }
  }

  const setCount = (type: string, value: number | null) => {
    const n = Math.max(0, Math.min(max, Number(value) || 0))
    onCountsChange({ ...counts, [type]: n })
  }

  const changeMode = (next: MixMode) => {
    const currentTotal = total
    if (next === 'mixed') {
      onCountsChange(splitMixed(currentTotal))
    } else if (next === 'custom') {
      if (sumCounts(enabledCounts) <= 0) {
        onCountsChange({ single: Math.max(1, Math.min(max, currentTotal || 5)) })
      }
    } else if (next === 'single') {
      onSingleCountChange(Math.max(1, Math.min(max, currentTotal || 5)))
    }
    onModeChange(next)
  }

  const distributeEvenly = () => {
    const picked = options.filter((o) => (counts[o.value] || 0) > 0)
    if (picked.length === 0) {
      onCountsChange({ single: Math.max(1, Math.min(max, total || 5)) })
      return
    }
    const next: Record<string, number> = {}
    const base = Math.floor(total / picked.length)
    const rem = total % picked.length
    picked.forEach((o, i) => {
      next[o.value] = Math.max(0, base + (i < rem ? 1 : 0))
    })
    onCountsChange(next)
  }

  return (
    <Space orientation="vertical" style={{ width: '100%' }} size={8}>
      <Space wrap size={8}>
        <Text type="secondary">{t('mixMode')}</Text>
        <Segmented
          value={mode}
          onChange={(v) => changeMode(v as MixMode)}
          options={[
            { value: 'single', label: t('mixModeSingle') },
            { value: 'mixed', label: t('mixModeMixed') },
            { value: 'custom', label: t('mixModeCustom') },
          ]}
        />
      </Space>

      {mode === 'single' && (
        <Space wrap size={8}>
          <Select
            value={singleType}
            onChange={onSingleTypeChange}
            style={{ width: 130 }}
            options={options}
          />
          <InputNumber
            min={1}
            max={max}
            value={singleCount}
            onChange={(v) => onSingleCountChange(Math.max(1, Math.min(max, Number(v) || 1)))}
            style={{ width: 80 }}
          />
          <Text>{t('questionCount_')}</Text>
        </Space>
      )}

      {mode === 'mixed' && (
        <Space orientation="vertical" style={{ width: '100%' }} size={6}>
          <Space wrap size={6}>
            <Tag color="blue">{t('mixPresetSingleTrueFalse')}</Tag>
            <Text type="secondary">{t('mixRatio31')}</Text>
          </Space>
          <Space wrap size={12}>
            {mixTypes.map((type) => (
              <Space key={type} size={6}>
                <Text>{labelOf(type)}</Text>
                <InputNumber
                  min={0}
                  max={max}
                  value={counts[type] || 0}
                  onChange={(v) => setCount(type, v)}
                  style={{ width: 80 }}
                />
                <Text type="secondary">{t('questionUnit')}</Text>
              </Space>
            ))}
          </Space>
        </Space>
      )}

      {mode === 'custom' && (
        <Row gutter={[12, 8]}>
          {options.map((opt) => {
            const n = counts[opt.value] || 0
            return (
              <Col key={opt.value} xs={24} sm={12} lg={8}>
                <Space size={6} wrap>
                  <Checkbox
                    checked={n > 0}
                    onChange={(e) => setCount(opt.value, e.target.checked ? Math.max(1, n) : 0)}
                  >
                    {opt.label}
                  </Checkbox>
                  <InputNumber
                    min={0}
                    max={max}
                    value={n}
                    disabled={n <= 0}
                    onChange={(v) => setCount(opt.value, v)}
                    style={{ width: 76 }}
                  />
                  {AI_GRADED_TYPES.has(opt.value) && (
                    <Tag color="orange">{t('mixNeedsAiGrading')}</Tag>
                  )}
                </Space>
              </Col>
            )
          })}
        </Row>
      )}

      <Space wrap size={12}>
        <Text strong>{t('mixTotal', { count: total })}</Text>
        {mode === 'mixed' && (
          <Button size="small" onClick={() => onCountsChange(splitMixed(total))}>
            {t('mixRebalance31')}
          </Button>
        )}
        {mode === 'custom' && (
          <Button size="small" onClick={distributeEvenly}>{t('mixAverage')}</Button>
        )}
        {mode !== 'single' && (
          <Button size="small" onClick={() => onCountsChange({})}>{t('mixClear')}</Button>
        )}
        {(total < 1 || total > max) && (
          <Text type="danger">{t('mixTotalInvalid', { max })}</Text>
        )}
      </Space>
    </Space>
  )
}

export default QuestionMixEditor
