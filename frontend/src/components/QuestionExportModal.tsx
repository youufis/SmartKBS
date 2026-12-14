import React, { useEffect, useMemo, useState } from 'react'
import { Alert, Checkbox, Divider, Input, Modal, Radio, Select, Space, Typography } from 'antd'
import { DownloadOutlined } from '@ant-design/icons'
import { useTranslation } from 'react-i18next'
import type { QuestionExportFilters, QuestionExportLayout, QuestionExportRequest } from '../api/questions'
import { downloadAuthedFile } from '../utils/downloadBlob'
import { message } from '../utils/feedback'

interface Props {
  open: boolean
  /** 从页头打开时默认"当前筛选"，从多选条打开时默认"已选" */
  defaultScope: 'selected' | 'filtered'
  selectedIds: number[]
  filteredCount: number
  filters: QuestionExportFilters & { status?: string }
  sort: { sortBy: string; order: 'asc' | 'desc' }
  onClose: () => void
}

const IMAGE_LIMIT = 300
const NO_IMAGE_LIMIT = 2000

const QuestionExportModal: React.FC<Props> = ({
  open, defaultScope, selectedIds, filteredCount, filters, sort, onClose,
}) => {
  const { t } = useTranslation('questions')
  const { t: tc } = useTranslation('common')

  const [scope, setScope] = useState<'selected' | 'filtered'>('filtered')
  const [layout, setLayout] = useState<QuestionExportLayout>('paper')
  const [includeAnswer, setIncludeAnswer] = useState(false)
  const [includeExplanation, setIncludeExplanation] = useState(false)
  const [answerPosition, setAnswerPosition] = useState<'inline' | 'end'>('inline')
  const [includeImages, setIncludeImages] = useState(true)
  const [includeMeta, setIncludeMeta] = useState(false)
  const [includeStudentInfo, setIncludeStudentInfo] = useState(false)
  const [includeFilterSummary, setIncludeFilterSummary] = useState(true)
  const [title, setTitle] = useState('')
  const [exporting, setExporting] = useState(false)

  const defaultTitle = (next: QuestionExportLayout) => {
    if (next === 'teacher') return t('exportDefaultTitleTeacher')
    if (next === 'detail') return t('exportDefaultTitleDetail')
    return t('exportDefaultTitlePaper')
  }

  const applyLayout = (next: QuestionExportLayout) => {
    setLayout(next)
    setTitle(defaultTitle(next))
    if (next !== 'paper') setIncludeStudentInfo(false)
    if (next === 'paper') {
      setIncludeAnswer(false)
      setIncludeExplanation(false)
      setAnswerPosition('inline')
      setIncludeMeta(false)
    } else if (next === 'teacher') {
      setIncludeAnswer(true)
      setIncludeExplanation(true)
      setAnswerPosition('inline')
      setIncludeMeta(false)
    } else {
      setIncludeAnswer(true)
      setIncludeExplanation(true)
      setAnswerPosition('inline')
      setIncludeMeta(true)
    }
  }

  useEffect(() => {
    if (!open) return
    // 有勾选时默认导出已选；没有勾选才默认当前筛选（与入口无关，避免"明明选了却导全量"）
    const nextScope = defaultScope === 'selected' || selectedIds.length > 0 ? 'selected' : 'filtered'
    setScope(nextScope)
    setLayout('paper')
    setIncludeAnswer(false)
    setIncludeExplanation(false)
    setAnswerPosition('inline')
    setIncludeImages(true)
    setIncludeMeta(false)
    setIncludeStudentInfo(false)
    setIncludeFilterSummary(true)
    setTitle(defaultTitle('paper'))
    setExporting(false)
  // defaultTitle 只依赖 t；selectedIds 的引用变化不需要重置整个弹窗
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open, defaultScope, selectedIds.length, t])

  const count = scope === 'selected' ? selectedIds.length : filteredCount
  const maxRows = includeImages ? IMAGE_LIMIT : NO_IMAGE_LIMIT
  const overLimit = count > maxRows
  const exportFilters = useMemo(() => {
    const next = { ...filters } as QuestionExportFilters & { status?: string }
    delete next.status
    return next as QuestionExportFilters
  }, [filters])

  // 含图导出实测约 0.1 秒 / 0.21MB 每题；无图约 0.02 秒 / 0.004MB
  const estimateSeconds = Math.max(1, Math.ceil(count * (includeImages ? 0.1 : 0.02)))
  const estimateSize = Math.max(0.1, count * (includeImages ? 0.21 : 0.004))

  const handleExport = async () => {
    if (count === 0 || overLimit || exporting) return
    setExporting(true)
    const req: QuestionExportRequest = {
      scope: scope === 'selected' ? 'ids' : 'filtered',
      ids: scope === 'selected' ? selectedIds : undefined,
      filters: scope === 'filtered' ? exportFilters : undefined,
      sort: sort.sortBy,
      order: sort.order,
      layout,
      include_answer: includeAnswer,
      include_explanation: includeAnswer && includeExplanation,
      answer_position: includeAnswer ? answerPosition : 'none',
      include_images: includeImages,
      include_meta: includeMeta,
      include_student_info: includeStudentInfo,
      include_filter_summary: includeFilterSummary,
      title: title.trim(),
    }
    const fallback = layout === 'detail'
      ? '题库导出.docx'
      : layout === 'teacher' ? '试题_教师版.docx' : '试题练习.docx'
    const ok = await downloadAuthedFile('/api/questions/export/docx', fallback, {
      method: 'POST',
      body: req,
    })
    setExporting(false)
    if (ok) {
      message.success(t('exportSuccess'))
      onClose()
    }
  }

  return (
    <Modal
      open={open}
      title={<Space><DownloadOutlined />{t('exportDialogTitle')}</Space>}
      onCancel={onClose}
      onOk={() => { void handleExport() }}
      okText={t('exportStart')}
      cancelText={tc('cancel')}
      confirmLoading={exporting}
      okButtonProps={{ disabled: count === 0 || overLimit }}
      width={640}
      centered
    >
      <Space orientation="vertical" size={12} style={{ width: '100%' }}>
        <div>
          <Typography.Text strong>{t('exportScope')}</Typography.Text>
          <Radio.Group
            value={scope}
            onChange={(e) => setScope(e.target.value)}
            style={{ display: 'block', marginTop: 6 }}
          >
            <Space orientation="vertical" size={4}>
              <Radio value="selected" disabled={selectedIds.length === 0}>
                {t('exportScopeSelected', { count: selectedIds.length })}
              </Radio>
              <Radio value="filtered">
                {t('exportScopeFiltered', { count: filteredCount })}
              </Radio>
            </Space>
          </Radio.Group>
        </div>

        <div>
          <Typography.Text strong>{t('exportLayout')}</Typography.Text>
          <Radio.Group
            value={layout}
            onChange={(e) => applyLayout(e.target.value as QuestionExportLayout)}
            style={{ display: 'block', marginTop: 6 }}
          >
            <Space orientation="vertical" size={6}>
              <Radio value="paper">
                <span>{t('exportLayoutPaper')}</span>
                <Typography.Text type="secondary" style={{ marginLeft: 8, fontSize: 12 }}>
                  {t('exportLayoutPaperDesc')}
                </Typography.Text>
              </Radio>
              <Radio value="teacher">
                <span>{t('exportLayoutTeacher')}</span>
                <Typography.Text type="secondary" style={{ marginLeft: 8, fontSize: 12 }}>
                  {t('exportLayoutTeacherDesc')}
                </Typography.Text>
              </Radio>
              <Radio value="detail">
                <span>{t('exportLayoutDetail')}</span>
                <Typography.Text type="secondary" style={{ marginLeft: 8, fontSize: 12 }}>
                  {t('exportLayoutDetailDesc')}
                </Typography.Text>
              </Radio>
            </Space>
          </Radio.Group>
        </div>

        <Divider style={{ margin: '2px 0' }} />

        <div>
          <Typography.Text strong>{t('exportContent')}</Typography.Text>
          <Space wrap size={[18, 8]} style={{ marginTop: 6, display: 'flex' }}>
            <Checkbox
              checked={includeAnswer}
              onChange={(e) => {
                setIncludeAnswer(e.target.checked)
                if (!e.target.checked) setIncludeExplanation(false)
              }}
            >
              {t('exportIncludeAnswer')}
            </Checkbox>
            <Checkbox
              checked={includeExplanation}
              disabled={!includeAnswer}
              onChange={(e) => setIncludeExplanation(e.target.checked)}
            >
              {t('exportIncludeExplanation')}
            </Checkbox>
            <Checkbox checked={includeImages} onChange={(e) => setIncludeImages(e.target.checked)}>
              {t('exportIncludeImages')}
            </Checkbox>
            <Checkbox checked={includeMeta} onChange={(e) => setIncludeMeta(e.target.checked)}>
              {t('exportIncludeMeta')}
            </Checkbox>
            <Checkbox
              checked={includeStudentInfo}
              disabled={layout !== 'paper'}
              onChange={(e) => setIncludeStudentInfo(e.target.checked)}
            >
              {t('exportIncludeStudentInfo')}
            </Checkbox>
            <Checkbox
              checked={includeFilterSummary}
              onChange={(e) => setIncludeFilterSummary(e.target.checked)}
            >
              {t('exportIncludeFilterSummary')}
            </Checkbox>
          </Space>
          <Space size={8} style={{ marginTop: 8 }}>
            <Typography.Text type="secondary" style={{ fontSize: 13 }}>
              {t('exportAnswerPosition')}
            </Typography.Text>
            <Select
              size="small"
              value={answerPosition}
              disabled={!includeAnswer}
              onChange={(v) => setAnswerPosition(v)}
              style={{ width: 150 }}
              options={[
                { value: 'inline', label: t('exportAnswerInline') },
                { value: 'end', label: t('exportAnswerEnd') },
              ]}
            />
          </Space>
        </div>

        <div>
          <Typography.Text strong>{t('exportDocTitle')}</Typography.Text>
          <Input
            value={title}
            onChange={(e) => setTitle(e.target.value)}
            maxLength={60}
            placeholder={defaultTitle(layout)}
            style={{ marginTop: 6 }}
          />
        </div>

        {count === 0 && <Alert type="error" showIcon message={t('exportEmpty')} />}
        {overLimit && (
          <Alert
            type="error"
            showIcon
            message={includeImages
              ? t('exportImageLimit', { max: IMAGE_LIMIT })
              : t('exportRowLimit', { max: NO_IMAGE_LIMIT })}
          />
        )}
        {!overLimit && includeImages && count > 100 && (
          <Alert type="warning" showIcon message={t('exportSlowWarning')} />
        )}

        <Typography.Text type="secondary" style={{ fontSize: 12 }}>
          {includeImages
            ? t('exportEstimateWithImages', { count, seconds: estimateSeconds, size: estimateSize.toFixed(1) })
            : t('exportEstimateNoImages', { count, seconds: estimateSeconds })}
        </Typography.Text>
      </Space>
    </Modal>
  )
}

export default QuestionExportModal
