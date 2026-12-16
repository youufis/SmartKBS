/**
 * QuestAdminPage — 教师端闯关管理
 * 包含两个标签页：
 *   1. 闯关记录 — 查看学生闯关记录
 *   2. 题库管理 — 闯关题目的 CRUD 管理
 */
import { studentLabel } from '../utils/studentLabel'
import React, { useState, useEffect, useCallback, startTransition } from 'react'
import { Card, Table, Tag, Typography, Space, Input, Select, Button, Modal, Tabs, Form, Image, Tooltip, DatePicker } from 'antd'
import { message, modalApi } from '../utils/feedback'
import {
  TrophyOutlined, SearchOutlined,
  ClockCircleOutlined, DeleteOutlined, ExclamationCircleOutlined,
  DatabaseOutlined, PlusOutlined, EditOutlined, ReloadOutlined, FormOutlined,
} from '@ant-design/icons'
import { useSearchParams } from 'react-router-dom'
import apiClient from '../api/client'
import { authedFileUrl } from '../api/client'
import { relativeTime, fullTime } from '../utils/relativeTime'
import { reportLoadError } from '../utils/loadError'
import FormulaRenderer from '../components/FormulaRenderer'
import PageHeader from '../components/PageHeader'
import AiRuntimeChips from '../components/AiRuntimeChips'
import SVGViewer from '../components/SVGViewer'
import PlaceholderManager from '../components/PlaceholderManager'
import MobileCardTable from '../components/MobileCardTable'
import { useIsMobile } from '../hooks/useIsMobile'
import { useTranslation } from 'react-i18next'
import ScopeTag from '../components/ScopeTag'

const { Text } = Typography
const { TextArea } = Input

// ── 闯关记录类型 ──

interface QuestionDetail {
  sort_order: number
  category: string
  question_text: string
  options: Record<string, string>
  correct_answer: string
  student_answer: string
  is_correct: number
  lifeline_used: string
  time_spent: number
  score: number
  explanation: string
}

interface QuestRecord {
  id: number
  student_username: string
  student_name: string
  grade: string
  class_name: string
  answered_count: number
  correct_count: number
  score: number
  wrong_question_index: number
  completed: number
  lifelines_used: string[]
  questions: QuestionDetail[]
  created_at: string
  completed_at: string | null
}

// ── 闯关题目类型 ──

interface QuestBankQuestion {
  id: number
  category: string
  question_text: string
  options: Record<string, string>
  correct_answer: string
  explanation: string
  used_count: number
  svg_content: string
  has_svg: number
  media_files: any
  media_placeholders: any
  created_at: string
}

const SCORE_COLORS = ['#ff4d4f', '#fa8c16', '#fadb14', '#52c41a', '#1677ff', '#722ed1']

// ════════════════════════════════════════════
// 子组件：闯关记录标签页
// ════════════════════════════════════════════

const QuestRecordsTab: React.FC = () => {
  const isMobile = useIsMobile()
  const [records, setRecords] = useState<QuestRecord[]>([])
  const [loading, setLoading] = useState(true)
  const [total, setTotal] = useState(0)
  const [page, setPage] = useState(1)
  const [pageSize, setPageSize] = useState(20)
  const [gradeFilter, setGradeFilter] = useState('')
  const [classFilter, setClassFilter] = useState('')
  const [nameFilter, setNameFilter] = useState('')
  const [statusFilter, setStatusFilter] = useState('')
  const [dateFrom, setDateFrom] = useState('')
  const [dateTo, setDateTo] = useState('')
  const [summary, setSummary] = useState<{ total: number; success: number; terminated: number; ongoing: number; abandoned: number; avg_correct: number } | null>(null)
  const [selectedRowKeys, setSelectedRowKeys] = useState<React.Key[]>([])

  // 动态下拉选项
  const [grades, setGrades] = useState<string[]>([])
  const [classes, setClasses] = useState<string[]>([])
  const [gradesLoading, setGradesLoading] = useState(true)
  const [classesLoading, setClassesLoading] = useState(false)
  const { t } = useTranslation('questions')

  const lifelineLabels: Record<string, string> = {
    remove_one: t('lifelineRemoveOne'),
    phone_friend: t('lifelinePhoneFriend'),
    audience_vote: t('lifelineAudienceVote'),
  }

  // 加载年级列表
  useEffect(() => {
    (async () => {
      try {
        const { data } = await apiClient.get('/api/quest/admin/grades')
        setGrades(Array.isArray(data) ? data : [])
      } catch {
        // ignore
      } finally {
        setGradesLoading(false)
      }
    })()
  }, [])

  // 年级变化时加载班级
  useEffect(() => {
    if (!gradeFilter) return
    startTransition(() => setClassesLoading(true))
    startTransition(() => setClassFilter(''))
    ;(async () => {
      try {
        const { data } = await apiClient.get('/api/quest/admin/classes', {
          params: { grade: gradeFilter },
        })
        startTransition(() => setClasses(Array.isArray(data) ? data : []))
      } catch {
        // ignore
      } finally {
        startTransition(() => setClassesLoading(false))
      }
    })()
  }, [gradeFilter])

  const loadRecords = useCallback(async () => {
    setLoading(true)
    try {
      const params: any = { page, page_size: pageSize }
      if (gradeFilter) params.grade = gradeFilter
      if (classFilter) params.class_name = classFilter
      if (nameFilter) params.student_name = nameFilter
      if (statusFilter) params.status = statusFilter
      if (dateFrom) params.date_from = dateFrom
      if (dateTo) params.date_to = dateTo
      const { data } = await apiClient.get('/api/quest/admin/records', { params })
      setRecords(data.records || [])
      setTotal(data.total || 0)
      setSummary(data.summary || null)
    } catch (e) {
      reportLoadError(e, { key: 'QuestAdmin.loadRecords' })
    } finally {
      setLoading(false)
    }
  }, [page, pageSize, gradeFilter, classFilter, nameFilter, statusFilter, dateFrom, dateTo])

  useEffect(() => {
    startTransition(() => loadRecords())
  }, [loadRecords])

  // 翻页/筛选后清掉不在当前列表里的选择，避免误删看不见的记录
  useEffect(() => {
    setSelectedRowKeys((keys) =>
      keys.filter((k) => records.some((r) => r.id === Number(k))),
    )
  }, [records])

  const handleDelete = (record: QuestRecord) => {
    modalApi.confirm({
      title: t('confirmDelete'),
      icon: <ExclamationCircleOutlined />,
      content: t('confirmDeleteRecord', {
        name: record.student_name,
        id: record.id,
        correct: record.correct_count,
        total: record.answered_count,
      }),
      okText: t('delete'),
      okType: 'danger',
      cancelText: t('cancel'),
      onOk: async () => {
        try {
          await apiClient.delete(`/api/quest/admin/records/${record.id}`)
          loadRecords()
        } catch (e: any) {
          message.error(e?.response?.data?.detail || t('deleteFailed'))
        }
      },
    })
  }

  const handleBulkDelete = () => {
    const ids = selectedRowKeys.map(Number)
    if (ids.length === 0) return
    const affected = new Set(
      records.filter((r) => ids.includes(r.id)).map((r) => r.student_username),
    ).size
    modalApi.confirm({
      title: t('confirmBulkDeleteRecords', { count: ids.length }),
      icon: <ExclamationCircleOutlined />,
      content: t('confirmBulkDeleteRecordsDesc', { count: ids.length, students: affected }),
      okText: t('bulkDelete'),
      okType: 'danger',
      cancelText: t('cancel'),
      onOk: async () => {
        try {
          const { data } = await apiClient.post('/api/quest/admin/records/bulk-delete', { ids })
          const deleted = Number(data?.deleted || 0)
          const failed = Array.isArray(data?.failed) ? data.failed.length : 0
          if (failed > 0) message.warning(t('bulkDeleteResult', { deleted, failed }))
          else message.success(t('bulkDeleteResult', { deleted, failed: 0 }))
          setSelectedRowKeys([])
          if (records.length > 0 && ids.length >= records.length && page > 1) setPage(page - 1)
          else loadRecords()
        } catch (e: any) {
          message.error(e?.response?.data?.detail || t('deleteFailed'))
        }
      },
    })
  }

  const columns = [
    {
      title: t('student'),
      key: 'student',
      width: 180,
      render: (_: any, r: QuestRecord) => (
        <div>
          <Text strong>{studentLabel(r)}</Text>
          <div style={{ fontSize: 12, color: 'var(--text-tertiary)' }}>
            <ScopeTag variant="text" grade={r.grade} classes={String(r.class_name ?? '')} placeholder={false} />
          </div>
        </div>
      ),
    },
    {
      title: t('result'),
      key: 'status',
      width: 80,
      render: (_: any, r: QuestRecord) => {
        if (r.completed === 0) return <Tag color="processing">{t('inProgress')}</Tag>
        if (r.completed === 1 && r.correct_count >= 1) return <Tag color="success">{t('success')}</Tag>
        if (r.completed === -2) return <Tag color="default">{t('quest.abandonedTag')}</Tag>
        return <Tag color="warning">{t('terminated')}</Tag>
      },
    },
    {
      title: `${t('score')} · ${t('correctTotal')}`,
      key: 'score_count',
      width: 130,
      render: (_: any, r: QuestRecord) => {
        const c = SCORE_COLORS[Math.min(Math.floor(r.correct_count / 3), 5)]
        return (
          <span>
            <Text strong>{r.score}</Text>
            <Text type="secondary"> · </Text>
            <Text strong style={{ color: c }}>{r.correct_count} / {r.answered_count}</Text>
          </span>
        )
      },
    },
    {
      title: t('wrongQuestion'),
      key: 'wrong',
      width: 80,
      render: (_: any, r: QuestRecord) =>
        r.wrong_question_index > 0 ? t('questionNo', { n: r.wrong_question_index }) : '-',
    },
    {
      title: t('lifeline'),
      key: 'lifelines',
      width: 160,
      render: (_: any, r: QuestRecord) => (
        <Space size={2} wrap>
          {r.lifelines_used.length > 0
            ? r.lifelines_used.map((l) => (
                <Tag key={l} color="orange" style={{ fontSize: 11 }}>
                  {lifelineLabels[l] || l}
                </Tag>
              ))
            : <Text type="secondary">{t('notUsed')}</Text>
          }
        </Space>
      ),
    },
    {
      title: t('time'),
      dataIndex: 'created_at',
      key: 'time',
      width: 140,
      render: (v: string) => v ? (
        <Tooltip title={fullTime(v)}><Text type="secondary" style={{ fontSize: 12 }}>{relativeTime(v)}</Text></Tooltip>
      ) : '-',
    },
    {
      title: t('actions'),
      key: 'action',
      width: 70,
      render: (_: any, r: QuestRecord) => (
        <Button
          type="link"
          danger
          size="small"
          icon={<DeleteOutlined />}
          onClick={(e) => { e.stopPropagation(); handleDelete(r) }}
        />
      ),
    },
  ]

  const expandedRowRender = (record: QuestRecord) => (
    <div style={{ maxWidth: '100%', overflow: 'auto' }}>
      {record.questions.length === 0 ? (
        <Text type="secondary">{t('noQuestionDetails')}</Text>
      ) : (
        <Table
          dataSource={record.questions}
          rowKey="sort_order"
          pagination={false}
          size="small"
          bordered
          columns={[
            {
              title: '#',
              dataIndex: 'sort_order',
              key: 'sort',
              width: 40,
            },
            {
              title: t('category'),
              dataIndex: 'category',
              key: 'cat',
              width: 80,
              render: (c: string) => <Tag>{c}</Tag>,
            },
            {
              title: t('question'),
              dataIndex: 'question_text',
              key: 'q',
              width: 280,
              render: (text: string) => (
                <div style={{ maxWidth: 280, wordBreak: 'break-word' }}>
                  <FormulaRenderer content={text} inline />
                </div>
              ),
            },
            {
              title: t('studentAnswer'),
              dataIndex: 'student_answer',
              key: 'sa',
              width: 100,
              render: (ans: string, q: QuestionDetail) => {
                if (q.is_correct === 1) return <Tag color="success">{ans || '✓'}</Tag>
                if (q.is_correct === 0) return <Tag color="error">{ans || '✗'}</Tag>
                return <Tag>-</Tag>
              },
            },
            {
              title: t('correctAnswer'),
              key: 'ca',
              width: 100,
              render: (_: any, q: QuestionDetail) => (
                <Tag color="green">{q.correct_answer}. <FormulaRenderer content={q.options[q.correct_answer] || ''} inline /></Tag>
              ),
            },
            {
              title: t('score'),
              dataIndex: 'score',
              key: 's',
              width: 50,
              render: (s: number) => <Text strong>{s}</Text>,
            },
            {
              title: t('timeSpent'),
              dataIndex: 'time_spent',
              key: 'ts',
              width: 60,
              render: (sec: number) => (
                <Space>
                  <ClockCircleOutlined style={{ fontSize: 12 }} />
                  {sec || 0}s
                </Space>
              ),
            },
            {
              title: t('lifeline'),
              dataIndex: 'lifeline_used',
              key: 'll',
              width: 80,
              render: (l: string) =>
                l ? <Tag color="orange" style={{ fontSize: 11 }}>{lifelineLabels[l.split(',')[0]] || l}</Tag> : '-',
            },
            {
              title: t('explanation'),
              dataIndex: 'explanation',
              key: 'exp',
              width: 200,
              render: (e: string) => (
                <Text type="secondary" style={{ fontSize: 12 }}>{e}</Text>
              ),
            },
          ]}
          scroll={{ x: 1100 }}
        />
      )}
    </div>
  )

  return (
    <div style={{ width: '100%' }}>
      {/* ── 筛选栏 ── */}
      <Card style={{ marginBottom: 8, borderRadius: 8 }} size="small">
        <Space wrap>
          <Input
            placeholder={t('studentNamePlaceholder')}
            prefix={<SearchOutlined />}
            style={{ width: 160 }}
            value={nameFilter}
            onChange={(e) => setNameFilter(e.target.value)}
            allowClear
            onPressEnter={loadRecords}
          />
          <Select
            placeholder={t('selectGrade')}
            style={{ width: 120 }}
            value={gradeFilter || undefined}
            onChange={(v) => {
              setGradeFilter(v || '')
              if (!v) setClasses([])
            }}
            allowClear
            loading={gradesLoading}
            options={grades.map((g) => ({ label: g, value: g }))}
          />
          <Select
            placeholder={t('selectClass')}
            style={{ width: 120 }}
            value={classFilter || undefined}
            onChange={(v) => setClassFilter(v || '')}
            allowClear
            loading={classesLoading}
            disabled={!gradeFilter}
            options={classes.map((c) => ({ label: c, value: c }))}
          />
          <Select
            placeholder={t('statusFilter')}
            style={{ width: 118 }}
            value={statusFilter || undefined}
            onChange={(v) => { setStatusFilter(v || ''); setPage(1) }}
            allowClear
            options={[
              { value: 'ongoing', label: t('ongoingFilter') },
              { value: 'success', label: t('successFilter') },
              { value: 'terminated', label: t('terminatedFilter') },
              { value: 'abandoned', label: t('quest.abandonedFilter') },
            ]}
          />
          <DatePicker placeholder={t('dateFrom')} style={{ width: 132 }}
            onChange={(_d, ds) => { setDateFrom(String(ds || '')); setPage(1) }} />
          <DatePicker placeholder={t('dateTo')} style={{ width: 132 }}
            onChange={(_d, ds) => { setDateTo(String(ds || '')); setPage(1) }} />
          <Button type="primary" icon={<SearchOutlined />} onClick={loadRecords}>{t('search')}</Button>
          <Text type="secondary" style={{ fontSize: 13 }}>{t('totalRecords', { count: total })}</Text>
          {summary && (
            <Space size={4} wrap>
              <Tag color="green">{t('successFilter')} {summary.success}</Tag>
              <Tag color="red">{t('terminatedFilter')} {summary.terminated}</Tag>
              <Tag color="blue">{t('ongoingFilter')} {summary.ongoing}</Tag>
              <Tag color="default">{t('quest.abandonedFilter')} {summary.abandoned}</Tag>
              <Tag>{t('avgCorrect', { n: summary.avg_correct })}</Tag>
            </Space>
          )}
          {selectedRowKeys.length > 0 && (
            <>
              <Text strong style={{ fontSize: 13 }}>
                {t('selectedCount', { count: selectedRowKeys.length })}
              </Text>
              <Button danger icon={<DeleteOutlined />} onClick={handleBulkDelete}>
                {t('bulkDeleteSelected')}
              </Button>
              <Button onClick={() => setSelectedRowKeys([])}>{t('clearSelection')}</Button>
            </>
          )}
        </Space>
      </Card>

      {/* ── 表格 ── */}
      <Card style={{ borderRadius: 8, marginBottom: 0 }}>
        {isMobile ? (
          /* 窄屏：闯关记录改卡片，逐题明细与删除记录留在电脑上做 */
          <MobileCardTable
            dataSource={records}
            columns={columns.filter((c: any) => ['student', 'status', 'score_count', 'wrong', 'lifelines', 'time'].includes(String(c.key)))}
            rowKey="id"
            loading={loading}
            pagination={{ current: page, pageSize, total, onChange: (p: number) => setPage(p) }}
          />
        ) : (
        <Table
          dataSource={records}
          columns={columns}
          rowKey="id"
          loading={loading}
          size="small"
          rowSelection={{
            selectedRowKeys,
            onChange: (keys) => setSelectedRowKeys(keys),
            preserveSelectedRowKeys: false,
          }}
          pagination={{
            current: page,
            pageSize,
            total,
            showSizeChanger: true,
            showQuickJumper: true,
            hideOnSinglePage: false,
            showTotal: (totalItems, range) => t('pageInfo', { start: range[0], end: range[1], total: totalItems }),
            onChange: (p, ps) => { setPage(p); setPageSize(ps) },
          }}
          expandable={{
            expandedRowRender,
            rowExpandable: (r) => r.questions.length > 0,
          }}
          scroll={{ x: 900 }}
        />
        )}
      </Card>
    </div>
  )
}

// ════════════════════════════════════════════
// 子组件：闯关题库管理标签页
// ════════════════════════════════════════════

const QuestBankTab: React.FC = () => {
  const { t, i18n } = useTranslation('questions')
  const isEn = i18n.language?.startsWith('en')
  const tr = (key: string, zh: string, en: string) => t(key, { defaultValue: isEn ? en : zh })
  const [questions, setQuestions] = useState<QuestBankQuestion[]>([])
  const [loading, setLoading] = useState(true)
  const [total, setTotal] = useState(0)
  const [page, setPage] = useState(1)
  const [pageSize, setPageSize] = useState(50)
  const [keyword, setKeyword] = useState('')
  const [categoryFilter, setCategoryFilter] = useState('')
  const [mediaFilter, setMediaFilter] = useState('')
  const [categories, setCategories] = useState<{ name: string; count: number }[]>([])
  const [selectedRowKeys, setSelectedRowKeys] = useState<React.Key[]>([])

  // 编辑弹窗
  const [editModalOpen, setEditModalOpen] = useState(false)
  const [editingQuestion, setEditingQuestion] = useState<QuestBankQuestion | null>(null)
  const [editForm] = Form.useForm()
  const [saving, setSaving] = useState(false)

  // AI 生题
  const [aiGenerating, setAiGenerating] = useState(false)
  const [aiCount, setAiCount] = useState(5)

  // ── 配图管理 ──
  const [mediaModalOpen, setMediaModalOpen] = useState(false)
  const [mediaQuestion, setMediaQuestion] = useState<QuestBankQuestion | null>(null)
  const [svgLoading, setSvgLoading] = useState(false)
  const [wanxiangLoading, setWanxiangLoading] = useState(false)

  const handleManageMedia = (q: QuestBankQuestion) => {
    setMediaQuestion(q)
    setMediaModalOpen(true)
  }

  const handleRegenerateSVG = async () => {
    if (!mediaQuestion) return
    setSvgLoading(true)
    try {
      await apiClient.post(`/api/quest/admin/bank/${mediaQuestion.id}/generate-svg`, null, { timeout: 180000 })
      await loadQuestions()
      const { data } = await apiClient.get(`/api/quest/admin/bank/${mediaQuestion.id}`)
      setMediaQuestion(data)
    } catch (e: any) {
      message.error(e?.response?.data?.detail || t('svgGenerateFailed'))
    } finally {
      setSvgLoading(false)
    }
  }

  const handleDeleteSVG = async () => {
    if (!mediaQuestion) return
    try {
      await apiClient.delete(`/api/quest/admin/bank/${mediaQuestion.id}/svg`)
      await loadQuestions()
      const { data } = await apiClient.get(`/api/quest/admin/bank/${mediaQuestion.id}`)
      setMediaQuestion(data)
    } catch (e: any) {
      message.error(e?.response?.data?.detail || t('deleteFailed'))
    }
  }

  const handleGenerateImage = async () => {
    if (!mediaQuestion) return
    setWanxiangLoading(true)
    try {
      await apiClient.post(`/api/quest/admin/bank/${mediaQuestion.id}/generate-image`, null, { timeout: 300000 })
      await loadQuestions()
      const { data } = await apiClient.get(`/api/quest/admin/bank/${mediaQuestion.id}`)
      setMediaQuestion(data)
    } catch (e: any) {
      message.error(e?.response?.data?.detail || t('imageGenerateFailed'))
    } finally {
      setWanxiangLoading(false)
    }
  }

  const handleGenerateMedia = async (key: string) => {
    if (!mediaQuestion) return
    try {
      await apiClient.post(`/api/quest/admin/bank/${mediaQuestion.id}/generate-media/${key}`, null, { timeout: 320000 })
      await loadQuestions()
      const { data } = await apiClient.get(`/api/quest/admin/bank/${mediaQuestion.id}`)
      setMediaQuestion(data)
    } catch (e: any) {
      message.error(e?.response?.data?.detail || t('imageGenFailed'))
    }
  }

  const handleUploadMedia = async (key: string, file: File) => {
    if (!mediaQuestion) return
    const formData = new FormData()
    formData.append('file', file)
    try {
      await apiClient.post(`/api/quest/admin/bank/${mediaQuestion.id}/upload-media/${key}`, formData, {
        headers: { 'Content-Type': 'multipart/form-data' },
      })
      await loadQuestions()
      const { data } = await apiClient.get(`/api/quest/admin/bank/${mediaQuestion.id}`)
      setMediaQuestion(data)
    } catch (e: any) {
      message.error(e?.response?.data?.detail || t('uploadFailed'))
    }
  }

  const handleRotateMedia = async (key: string, degrees: number) => {
    if (!mediaQuestion) return
    try {
      await apiClient.post(`/api/quest/admin/bank/${mediaQuestion.id}/media/${key}/rotate`, { degrees }, {
        timeout: 120000,
      })
      message.success(tr('imageRotated', '配图已旋转', 'Image rotated'))
      await loadQuestions()
      const { data } = await apiClient.get(`/api/quest/admin/bank/${mediaQuestion.id}`)
      setMediaQuestion(data)
    } catch (e: any) {
      message.error(e?.response?.data?.detail || tr('rotateFail', '配图旋转失败，请重试', 'Failed to rotate image. Please retry.'))
    }
  }

  const handleDeleteMedia = async (key: string) => {
    if (!mediaQuestion) return
    try {
      await apiClient.delete(`/api/quest/admin/bank/${mediaQuestion.id}/media/${key}`)
      await loadQuestions()
      const { data } = await apiClient.get(`/api/quest/admin/bank/${mediaQuestion.id}`)
      setMediaQuestion(data)
    } catch (e: any) {
      message.error(e?.response?.data?.detail || t('deleteFailed'))
    }
  }

  const loadQuestions = useCallback(async () => {
    setLoading(true)
    try {
      const params: any = { page, page_size: pageSize }
      if (keyword) params.keyword = keyword
      if (categoryFilter) params.category = categoryFilter
      if (mediaFilter) params.media = mediaFilter
      const { data } = await apiClient.get('/api/quest/admin/bank', { params })
      setQuestions(data.questions || [])
      setTotal(data.total || 0)
      if (data.categories) setCategories(data.categories)
    } catch (e) {
      reportLoadError(e, { key: 'QuestAdmin.loadBank' })
    } finally {
      setLoading(false)
    }
  }, [page, pageSize, keyword, categoryFilter, mediaFilter])

  useEffect(() => {
    startTransition(() => loadQuestions())
  }, [loadQuestions])

  useEffect(() => {
    setSelectedRowKeys((keys) =>
      keys.filter((k) => questions.some((q) => q.id === Number(k))),
    )
  }, [questions])

  // ── 删除 ──
  const handleDelete = (q: QuestBankQuestion) => {
    modalApi.confirm({
      title: t('confirmDelete'),
      icon: <ExclamationCircleOutlined />,
      content: t('confirmDeleteQuestion', { id: q.id, text: q.question_text.slice(0, 50) }),
      okText: t('delete'),
      okType: 'danger',
      cancelText: t('cancel'),
      onOk: async () => {
        try {
          await apiClient.delete(`/api/quest/admin/bank/${q.id}`)
          loadQuestions()
        } catch (e: any) {
          message.error(e?.response?.data?.detail || t('deleteFailed'))
        }
      },
    })
  }

  const handleBulkDelete = () => {
    const ids = selectedRowKeys.map(Number)
    if (ids.length === 0) return
    modalApi.confirm({
      title: t('confirmBulkDeleteBank', { count: ids.length }),
      icon: <ExclamationCircleOutlined />,
      content: t('confirmBulkDeleteBankDesc', { count: ids.length }),
      okText: t('bulkDelete'),
      okType: 'danger',
      cancelText: t('cancel'),
      onOk: async () => {
        try {
          const { data } = await apiClient.post('/api/quest/admin/bank/bulk-delete', { ids })
          const deleted = Number(data?.deleted || 0)
          const failed = Array.isArray(data?.failed) ? data.failed.length : 0
          if (failed > 0) message.warning(t('bulkDeleteResult', { deleted, failed }))
          else message.success(t('bulkDeleteResult', { deleted, failed: 0 }))
          setSelectedRowKeys([])
          if (questions.length > 0 && ids.length >= questions.length && page > 1) setPage(page - 1)
          else loadQuestions()
        } catch (e: any) {
          message.error(e?.response?.data?.detail || t('deleteFailed'))
        }
      },
    })
  }

  // ── 编辑 ──
  const openEdit = (q: QuestBankQuestion) => {
    setEditingQuestion(q)
    editForm.setFieldsValue({
      category: q.category,
      question_text: q.question_text,
      option_a: Object.entries(q.options || {})[0]?.[1] || '',
      option_b: Object.entries(q.options || {})[1]?.[1] || '',
      option_c: Object.entries(q.options || {})[2]?.[1] || '',
      option_d: Object.entries(q.options || {})[3]?.[1] || '',
      correct_answer: q.correct_answer,
      explanation: q.explanation,
    })
    setEditModalOpen(true)
  }

  const openCreate = () => {
    // 后端 POST /quest/admin/bank 一直有，前端却没有新增入口：老师手写题只能改旧题当模板
    setEditingQuestion(null)
    editForm.resetFields()
    editForm.setFieldsValue({ category: categoryFilter || '' })
    setEditModalOpen(true)
  }

  const handleEditSave = async () => {
    try {
      const values = await editForm.validateFields()
      setSaving(true)
      const options: Record<string, string> = {
        A: values.option_a,
        B: values.option_b,
        C: values.option_c,
        D: values.option_d,
      }
      const payload = {
        category: values.category,
        question_text: values.question_text,
        options,
        correct_answer: values.correct_answer,
        explanation: values.explanation,
      }
      if (editingQuestion) await apiClient.put(`/api/quest/admin/bank/${editingQuestion.id}`, payload)
      else await apiClient.post('/api/quest/admin/bank', payload)
      message.success(editingQuestion ? t('updateSuccess') : t('createSuccess'))
      setEditModalOpen(false)
      loadQuestions()
    } catch (e: any) {
      if (e?.errorFields) return // 表单验证失败
      message.error(e?.response?.data?.detail || t('updateFailed'))
    } finally {
      setSaving(false)
    }
  }

  // ── AI 生题 ──
  const handleAiGenerate = async () => {
    setAiGenerating(true)
    try {
      const { data } = await apiClient.post('/api/quest/admin/bank/ai-generate', { count: aiCount }, { timeout: 300000 })
      message.success(t('aiGenerateSuccess', { saved: data.saved, total: data.total }))
      loadQuestions()
    } catch (e: any) {
      message.error(e?.response?.data?.detail || t('aiGenerateFailed'))
    } finally {
      setAiGenerating(false)
    }
  }

  // ── 配图列渲染 ──
  const renderMediaCell = (_: any, r: QuestBankQuestion) => {
    let mf: any[] = []
    if (Array.isArray(r.media_files)) {
      mf = r.media_files
    } else if (typeof r.media_files === 'string') {
      try { mf = JSON.parse(r.media_files) } catch { /* ignore */ }
    }
    if (r.has_svg && r.svg_content) {
      return <SVGViewer svgCode={r.svg_content} description={t('preview')} thumbHeight={50} />
    }
    if (mf.length > 0 && mf[0].url) {
      return (
        <div style={{ width: 60, height: 50, display: 'flex', alignItems: 'center', justifyContent: 'center', overflow: 'hidden' }}>
          <Image src={authedFileUrl(mf[0].url)} alt="" style={{ maxWidth: '100%', maxHeight: '100%', objectFit: 'contain' }}
            preview={{ mask: null }} />
        </div>
      )
    }
    let ph: any[] = []
    if (Array.isArray(r.media_placeholders)) ph = r.media_placeholders
    else if (typeof r.media_placeholders === 'string') {
      try { ph = JSON.parse(r.media_placeholders) } catch { /* ignore */ }
    }
    if (ph.length > 0) {
      return (
        <Tooltip title={t('placeholderCount', { count: ph.length })}>
          <Tag color="orange">📷 {ph.length}</Tag>
        </Tooltip>
      )
    }
    return <span style={{ color: '#ddd' }}>{t('dash')}</span>
  }

  // ── 展开行渲染 ──
  const expandedRowRender = (r: QuestBankQuestion) => (
    <div className="question-rich-body" style={{ padding: '8px 0', maxWidth: '100%', overflow: 'auto' }}>
      <Space orientation="vertical" style={{ width: '100%' }} size={8}>
        <div>
          <Text strong style={{ fontSize: 13 }}>{t('questionLabel')}</Text>
          <div style={{ marginTop: 4, padding: '8px 12px', background: 'var(--bg-layout)', borderRadius: 6 }}>
            <FormulaRenderer content={r.question_text} />
          </div>
        </div>
        <div>
          <Text strong style={{ fontSize: 13 }}>{t('optionsLabel')}</Text>
          <div style={{ marginTop: 4, padding: '8px 12px', background: 'var(--bg-layout)', borderRadius: 6 }}>
            {Object.entries(r.options || {}).map(([k, v]) => (
              <div key={k} style={{ marginBottom: 4 }}>
                <Tag color={k === r.correct_answer ? 'green' : 'default'}>{k}</Tag>
                <FormulaRenderer content={v} inline />
              </div>
            ))}
          </div>
        </div>
        <div>
          <Text strong style={{ fontSize: 13 }}>{t('correctAnswerLabel')}</Text>
          <Tag color="green" style={{ marginLeft: 8 }}>{r.correct_answer}</Tag>
        </div>
        {r.explanation && (
          <div>
            <Text strong style={{ fontSize: 13 }}>{t('explanationLabel')}</Text>
            <div style={{ marginTop: 4, padding: '8px 12px', background: 'var(--bg-layout)', borderRadius: 6 }}>
              <FormulaRenderer content={r.explanation} />
            </div>
          </div>
        )}
        {(r.has_svg && r.svg_content) && (
          <div>
            <Text strong style={{ fontSize: 13 }}>{t('svgLabel')}</Text>
            <div style={{ marginTop: 4 }}>
              <SVGViewer svgCode={r.svg_content} description={t('media')} expandable={false} />
            </div>
          </div>
        )}
      </Space>
    </div>
  )

  const columns = [
    {
      title: t('id'),
      dataIndex: 'id',
      key: 'id',
      width: 60,
    },
    {
      title: t('categoryColon'),
      dataIndex: 'category',
      key: 'category',
      width: 90,
      render: (c: string) => <Tag color="blue">{c}</Tag>,
    },
    {
      title: t('question'),
      dataIndex: 'question_text',
      key: 'question_text',
      width: 220,
      render: (text: string) => (
        <div style={{ maxWidth: 220, wordBreak: 'break-word', display: '-webkit-box', WebkitLineClamp: 2, WebkitBoxOrient: 'vertical', overflow: 'hidden' }}>
          <FormulaRenderer content={text} inline />
        </div>
      ),
    },
    {
      title: t('media'),
      key: 'media',
      width: 80,
      render: renderMediaCell,
    },
    {
      title: t('usedCount'),
      dataIndex: 'used_count',
      key: 'used_count',
      width: 70,
      render: (c: number) => <Text>{t('times', { count: c })}</Text>,
    },
    {
      title: t('createdTime'),
      dataIndex: 'created_at',
      key: 'created_at',
      width: 130,
      render: (v: string) => v?.slice(0, 16) || '-',
    },
    {
      title: t('actions'),
      key: 'action',
      width: 180,
      render: (_: any, r: QuestBankQuestion) => (
        <Space size="small">
          <Button type="link" size="small" icon={<EditOutlined />} onClick={() => openEdit(r)} />

          <Tooltip title={t('mediaManage')}>
            <Button type="link" size="small" icon={<span>🎨</span>} onClick={() => handleManageMedia(r)} />
          </Tooltip>
          <Button type="link" danger size="small" icon={<DeleteOutlined />} onClick={() => handleDelete(r)}>
            {t('delete')}
          </Button>
        </Space>
      ),
    },
  ]

  return (
    <div>
      {/* ── 操作栏 ── */}
      <Card style={{ marginBottom: 8, borderRadius: 8 }} size="small">
        <Space wrap>
          <Button icon={<FormOutlined />} onClick={openCreate}>{t('addQuestQuestion')}</Button>
          <Button type="primary" icon={<PlusOutlined />} onClick={handleAiGenerate} loading={aiGenerating}>
            {t('aiGenerateQuest')}{aiGenerating ? t('generatingQuest') : t('questionCount', { count: aiCount })}
          </Button>
          <Select
            value={aiCount}
            onChange={setAiCount}
            style={{ width: 76 }}
            size="small"
            options={[1, 3, 5, 10, 15, 20].map(n => ({ label: t('questionCount', { count: n }), value: n }))}
          />
          <Input
            placeholder={t('searchQuestion')}
            prefix={<SearchOutlined />}
            style={{ width: 200 }}
            value={keyword}
            onChange={(e) => setKeyword(e.target.value)}
            allowClear
            onPressEnter={loadQuestions}
          />
          <Select
            placeholder={t('filterByCategory')}
            style={{ width: 140 }}
            value={categoryFilter || undefined}
            onChange={(v) => setCategoryFilter(v || '')}
            allowClear
            options={categories.map((c) => ({ label: t('categoryOption', { name: c.name, count: c.count }), value: c.name }))}
          />
          <Select
            placeholder={t('mediaFilter')}
            style={{ width: 128 }}
            value={mediaFilter || undefined}
            onChange={(v) => { setMediaFilter(v || ''); setPage(1) }}
            allowClear
            options={[
              { value: 'svg', label: t('mediaSvg') },
              { value: 'image', label: t('mediaImage') },
              { value: 'placeholder', label: t('mediaPlaceholderFilter') },
              { value: 'none', label: t('mediaNone') },
            ]}
          />
          <Button icon={<ReloadOutlined />} onClick={loadQuestions}>{t('refresh')}</Button>
          <Text type="secondary" style={{ fontSize: 13 }}>{t('totalQuestions', { count: total })}</Text>
          <Button
            danger
            icon={<DeleteOutlined />}
            disabled={selectedRowKeys.length === 0}
            onClick={handleBulkDelete}
          >
            {t('bulkDeleteSelected')}
            {selectedRowKeys.length > 0 ? ` (${selectedRowKeys.length})` : ''}
          </Button>
          {selectedRowKeys.length > 0 && (
            <Button onClick={() => setSelectedRowKeys([])}>{t('clearSelection')}</Button>
          )}
        </Space>
      </Card>

      {/* ── 表格 ── */}
      <Card style={{ borderRadius: 8 }}>
        <Table
          dataSource={questions}
          columns={columns}
          rowKey="id"
          loading={loading}
          size="small"
          rowSelection={{
            selectedRowKeys,
            onChange: (keys) => setSelectedRowKeys(keys),
            preserveSelectedRowKeys: false,
          }}
          pagination={{
            current: page,
            pageSize,
            total,
            showSizeChanger: true,
            showQuickJumper: true,
            hideOnSinglePage: false,
            showTotal: (totalItems, range) => t('pageInfo', { start: range[0], end: range[1], total: totalItems }),
            onChange: (p, ps) => { setPage(p); setPageSize(ps) },
          }}
          expandable={{
            expandedRowRender,
            rowExpandable: () => true,
          }}
          scroll={{ x: 900 }}
        />
      </Card>

      {/* ── 编辑弹窗 ── */}
      <Modal mask={{ closable: false }}
        title={editingQuestion ? t('editQuestTitle') : t('createQuestTitle')}
        open={editModalOpen}
        onOk={handleEditSave}
        onCancel={() => setEditModalOpen(false)}
        confirmLoading={saving}
        width={700}
      >
        <Form form={editForm} layout="vertical">
          <Form.Item name="category" label={t('categoryLabel')} rules={[{ required: true }]}>
            <Input placeholder={t('categoryPlaceholder')} />
          </Form.Item>
          <Form.Item name="question_text" label={t('questionLabelForm')} rules={[{ required: true }]}>
            <TextArea rows={3} placeholder={t('questionPlaceholder')} />
          </Form.Item>
          <Form.Item noStyle shouldUpdate={(prev, cur) => prev.question_text !== cur.question_text}>
            {({ getFieldValue }) => {
              const qt = String(getFieldValue('question_text') || '')
              if (!qt.includes('$') && !qt.includes('\\(') && !qt.includes('$$')) return null
              return (
                <div style={{ margin: '-8px 0 16px', padding: '8px 12px', background: 'var(--bg-layout)', borderRadius: 6, fontSize: 13 }}>
                  <Text type="secondary" style={{ fontSize: 12 }}>{t('preview')} </Text>
                  <FormulaRenderer content={qt} inline />
                </div>
              )
            }}
          </Form.Item>
          <Space style={{ width: '100%' }} align="start">
            <Form.Item name="option_a" label={t('optionALabel')} rules={[{ required: true }]} style={{ width: 240 }}>
              <Input placeholder={t('optionAPlaceholder')} />
            </Form.Item>
            <Form.Item name="option_b" label={t('optionBLabel')} rules={[{ required: true }]} style={{ width: 240 }}>
              <Input placeholder={t('optionBPlaceholder')} />
            </Form.Item>
          </Space>
          <Space style={{ width: '100%' }} align="start">
            <Form.Item name="option_c" label={t('optionCLabel')} rules={[{ required: true }]} style={{ width: 240 }}>
              <Input placeholder={t('optionCPlaceholder')} />
            </Form.Item>
            <Form.Item name="option_d" label={t('optionDLabel')} rules={[{ required: true }]} style={{ width: 240 }}>
              <Input placeholder={t('optionDPlaceholder')} />
            </Form.Item>
          </Space>
          <Form.Item name="correct_answer" label={t('correctAnswerSelect')} rules={[{ required: true }]}>
            <Select placeholder={t('selectCorrectAnswer')}>
              <Select.Option value="A">A</Select.Option>
              <Select.Option value="B">B</Select.Option>
              <Select.Option value="C">C</Select.Option>
              <Select.Option value="D">D</Select.Option>
            </Select>
          </Form.Item>
          <Form.Item name="explanation" label={t('explanationFormLabel')}>
            <TextArea rows={3} placeholder={t('explanationPlaceholder')} />
          </Form.Item>
        </Form>
      </Modal>

      {/* ── 配图管理弹窗 ── */}
      <Modal
        title={t('mediaManageTitle', { id: mediaQuestion?.id })}
        open={mediaModalOpen}
        onCancel={() => setMediaModalOpen(false)}
        footer={<Button onClick={() => setMediaModalOpen(false)}>{t('close')}</Button>}
        width={700}
      >
        {mediaQuestion && (
          <PlaceholderManager
            questionId={mediaQuestion.id}
            svgContent={mediaQuestion.svg_content}
            hasSvg={mediaQuestion.has_svg}
            placeholders={mediaQuestion.media_placeholders}
            mediaFiles={mediaQuestion.media_files}
            svgLoading={svgLoading}
            wanxiangLoading={wanxiangLoading}
            onRegenerateSVG={handleRegenerateSVG}
            onDeleteSVG={handleDeleteSVG}
            onGenerateImage={handleGenerateImage}
            onGenerateMedia={handleGenerateMedia}
            onUploadMedia={handleUploadMedia}
            onRotateMedia={handleRotateMedia}
            onDeleteMedia={handleDeleteMedia}
          />
        )}
      </Modal>
    </div>
  )
}

// ════════════════════════════════════════════
// 主组件：含标签页切换
// ════════════════════════════════════════════

const QuestAdminPage: React.FC = () => {
  const { t } = useTranslation('questions')
  const isMobile = useIsMobile()
  // URL 深链：/quest-records?tab=bank 直达题库管理；切标签同步回写地址
  const [searchParams, setSearchParams] = useSearchParams()
  const [activeTab, setActiveTab] = useState(searchParams.get('tab') === 'bank' ? 'bank' : 'records')

  const tabItems = [
    {
      key: 'records',
      label: (
        <span><TrophyOutlined /> {t('questRecords')}</span>
      ),
      children: <QuestRecordsTab />,
    },
    // 题库管理是 CRUD 重页面：手机端连标签一起隐藏，只在电脑上开放
    ...(isMobile ? [] : [
      {
        key: 'bank',
        label: (
          <span><DatabaseOutlined /> {t('questBank')}</span>
        ),
        children: <QuestBankTab />,
      },
    ]),
  ]

  return (
    <div>
      <PageHeader
        icon={<TrophyOutlined />}
        title={t('questManagement')}
        subtitle={t('questManageSubtitle')}
        extra={<AiRuntimeChips />}
      />
      <Card style={{ borderRadius: 8 }}>
        <Tabs activeKey={activeTab}
          onChange={(k) => { setActiveTab(k); setSearchParams(k === 'bank' ? { tab: 'bank' } : {}, { replace: true }) }}
          items={tabItems} />
      </Card>
    </div>
  )
}

export default QuestAdminPage
