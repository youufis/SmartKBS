import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { Alert, Button, Input, Modal, Select, Space, Table, Tag, Typography, message } from 'antd'
import { SearchOutlined } from '@ant-design/icons'
import { useTranslation } from 'react-i18next'
import apiClient from '../api/client'
import { reportLoadError } from '../utils/loadError'
import FormulaRenderer from './FormulaRenderer'
import MediaDisplay from './MediaDisplay'
import { stripOptionPrefix } from '../utils/quizOptions'
import ActivityScopeSelector from './ActivityScopeSelector'
import KnowledgePointSelect from './KnowledgePointSelect'
import type { ActivityScopeValue } from './ActivityScopeSelector'
import { TYPE_LABELS, TYPE_OPTIONS } from '../constants/questionTypes'

const { Text } = Typography

interface BankQuestion {
  id: number
  type: string
  question_text: string
  options?: Record<string, string> | string[] | null
  correct_answer?: string
  explanation?: string
  difficulty?: string
  subject?: string
  knowledge_points?: string
  svg_content?: string
  has_svg?: number
  media_files?: any[]
}

interface Props {
  open: boolean
  subjects: string[]
  defaultSubject?: string
  isAdmin?: boolean
  onClose: () => void
  onCreated: () => void
}

const QUERY_PAGE_SIZE = 10

const DEFAULT_SCOPE: ActivityScopeValue = {
  target_scope: 'teacher_classes',
  target_grade: '',
  target_class: '',
  target_users: '',
}

function optionEntries(q: BankQuestion): { key: string; text: string }[] {
  let raw = q.options as any
  if (typeof raw === 'string') {
    try { raw = JSON.parse(raw) } catch { raw = null }
  }
  if (Array.isArray(raw)) {
    return raw
      .map((text, i) => ({ key: String.fromCharCode(65 + i), text: stripOptionPrefix(String(text ?? '')) }))
      .filter((o) => o.text)
  }
  if (raw && typeof raw === 'object') {
    return Object.entries(raw)
      .sort(([a], [b]) => a.localeCompare(b))
      .map(([key, text]) => ({ key, text: stripOptionPrefix(String(text ?? '')) }))
      .filter((o) => o.text)
  }
  return []
}

function hasInlineOptions(text: string): boolean {
  const body = String(text || '')
  return /(^|[\s\n])A[.．、:：)]\s*\S/.test(body) && /(^|[\s\n])B[.．、:：)]\s*\S/.test(body)
}

const QuestionDetail: React.FC<{ q: BankQuestion }> = ({ q }) => {
  const { t } = useTranslation('practice')
  const [showAnswer, setShowAnswer] = useState(false)
  const entries = optionEntries(q)
  const inlineOptions = hasInlineOptions(q.question_text)

  return (
    <div style={{ padding: '2px 8px' }}>
      <div style={{ marginBottom: 8, wordBreak: 'break-word' }}>
        <FormulaRenderer content={q.question_text || ''} />
      </div>
      <MediaDisplay
        svgContent={q.svg_content}
        hasSvg={q.has_svg}
        mediaFiles={q.media_files}
        size="inline"
        align="start"
      />
      {inlineOptions ? (
        <Text type="secondary">{t('manualOptionsInline')}</Text>
      ) : entries.length > 0 ? entries.map(({ key, text }) => (
        <div key={key} style={{ margin: '4px 0', whiteSpace: 'pre-wrap', wordBreak: 'break-word' }}>
          <Text type="secondary">{key}. </Text>
          <FormulaRenderer content={text} inline />
        </div>
      )) : (
        <Text type="secondary">{t('manualNoOptions')}</Text>
      )}
      <div style={{ marginTop: 8 }}>
        <Button size="small" onClick={() => setShowAnswer((v) => !v)}>
          {showAnswer ? t('manualHideAnswer') : t('manualShowAnswer')}
        </Button>
      </div>
      {showAnswer && (
        <div style={{ marginTop: 8 }}>
          <div>
            <Text strong>{t('manualAnswer')}：</Text>
            <FormulaRenderer content={q.correct_answer || '-'} inline />
          </div>
          {!!q.explanation && (
            <div style={{ marginTop: 4, wordBreak: 'break-word' }}>
              <Text strong>{t('manualExplanation')}：</Text>
              <FormulaRenderer content={q.explanation} />
            </div>
          )}
        </div>
      )}
    </div>
  )
}

const ManualPracticeCreateModal: React.FC<Props> = ({
  open, subjects, defaultSubject = '', isAdmin = false, onClose, onCreated,
}) => {
  const { t } = useTranslation('practice')
  const wasOpen = useRef(false)
  const loadSeq = useRef(0)

  const [title, setTitle] = useState('')
  const [subject, setSubject] = useState('')
  const [kpList, setKpList] = useState<string[]>([])
  const [scope, setScope] = useState<ActivityScopeValue>(DEFAULT_SCOPE)

  const [type, setType] = useState('all')
  const [kw, setKw] = useState('')
  const [page, setPage] = useState(1)
  const [loading, setLoading] = useState(false)
  const [hasQuery, setHasQuery] = useState(false)
  const [rows, setRows] = useState<BankQuestion[]>([])
  const [total, setTotal] = useState(0)
  const [selected, setSelected] = useState<React.Key[]>([])
  const [rowMap, setRowMap] = useState<Record<string, BankQuestion>>({})
  const [saving, setSaving] = useState<'' | 'draft' | 'publish'>('')

  // 每次从「关闭」切到「打开」时重置表单；不要在 open 期间因 subjects 异步加载而清空老师的选择。
  useEffect(() => {
    if (open && !wasOpen.current) {
      setTitle('')
      setSubject(defaultSubject || subjects[0] || '')
      setKpList([])
      setScope(DEFAULT_SCOPE)
      setType('all')
      setKw('')
      setPage(1)
      setHasQuery(false)
      setRows([])
      setTotal(0)
      setSelected([])
      setRowMap({})
    }
    wasOpen.current = open
  }, [open, defaultSubject, subjects])

  // 学科列表是异步加载的：如果打开弹窗时还没拿到，列表到位后自动补上默认学科，
  // 否则会一直按「全部学科」展示（题库 1612 道而不是本学科的 580 道）。
  useEffect(() => {
    if (open && !subject) {
      const initial = defaultSubject || subjects[0] || ''
      if (initial) setSubject(initial)
    }
  }, [open, subject, defaultSubject, subjects])

  const fetchQuestions = useCallback(async (pageNum: number) => {
    if (!open) return
    if (!subject) {
      message.warning(t('manualSelectSubject'))
      return
    }
    const seq = ++loadSeq.current
    setLoading(true)
    try {
      const { data } = await apiClient.get('/api/questions', {
        params: {
          subject,
          // 知识点为空时按学科查看全部；有知识点时后端按分号/顿号拆成并集召回
          knowledge_points: kpList.length ? kpList.join('、') : undefined,
          type: type === 'all' ? undefined : type,
          keyword: kw.trim() || undefined,
          status: 'active',
          page: pageNum,
          page_size: QUERY_PAGE_SIZE,
        },
      })
      if (seq !== loadSeq.current) return
      // 编程题走独立的「代码练习」，不进同步练习题库选题列表
      setRows((data.questions || []).filter((q: BankQuestion) => q.type !== 'code'))
      setTotal(Number(data.total || 0))
      setPage(pageNum)
      setHasQuery(true)
    } catch (err) {
      if (seq === loadSeq.current) reportLoadError(err, { key: 'manualPractice.load' })
    } finally {
      if (seq === loadSeq.current) setLoading(false)
    }
  }, [open, subject, kpList, type, kw, t])

  const clearResults = () => {
    setRows([])
    setTotal(0)
    setPage(1)
    setHasQuery(false)
  }

  const changeSubject = (v: string | undefined) => {
    setSubject(v || '')
    setKpList([])
    setSelected([])
    setRowMap({})
    clearResults()
  }

  const changeKps = (v: string[] | string) => {
    setKpList((Array.isArray(v) ? v : [v]).map((x) => String(x || '').trim()).filter(Boolean))
    clearResults()
  }

  const changeType = (v: string | undefined) => {
    setType(v || 'all')
    clearResults()
  }

  const changeKeyword = (v: string) => {
    setKw(v)
    clearResults()
  }

  const onSelect = (keys: React.Key[], info: BankQuestion[]) => {
    setSelected(keys)
    const map: Record<string, BankQuestion> = { ...rowMap }
    info.forEach((r) => { if (r && r.id != null) map[String(r.id)] = r })
    const keep = new Set(keys.map(String))
    Object.keys(map).forEach((k) => { if (!keep.has(k)) delete map[k] })
    setRowMap(map)
  }

  const selectedRows = useMemo(
    () => selected.map((k) => rowMap[String(k)]).filter(Boolean) as BankQuestion[],
    [selected, rowMap],
  )

  const derivedKps = useMemo(() => {
    const set = new Set<string>()
    selectedRows.forEach((q) => {
      String(q.knowledge_points || '').split(/[、,，;；]/).forEach((part) => {
        const v = part.trim()
        if (v) set.add(v)
      })
    })
    return [...set]
  }, [selectedRows])

  const effectiveKps = kpList.length ? kpList.join('、') : derivedKps.join('、')
  const firstKp = derivedKps[0] || ''
  const effectiveTitle = title.trim() || `${firstKp || t('manualDefaultTitle')}${t('practiceSuffix')}`
  const sessionSubject = subject || selectedRows[0]?.subject || ''

  const submit = async (publish: boolean) => {
    if (selected.length === 0) {
      message.warning(t('manualSelectAtLeastOne'))
      return
    }
    setSaving(publish ? 'publish' : 'draft')
    try {
      const { data } = await apiClient.post('/api/practice/sessions', {
        title: effectiveTitle,
        knowledge_points: effectiveKps,
        question_ids: selected.map((k) => Number(k)),
        target_scope: scope.target_scope,
        target_grade: scope.target_grade,
        target_class: scope.target_class,
        target_users: scope.target_users,
        subject: sessionSubject,
        publish,
      })
      message.success(data.message || (publish ? t('publishedOk') : t('manualSavedDraft')))
      onCreated()
      onClose()
    } catch (e: any) {
      message.error(e?.response?.data?.detail || t('manualCreateFailed'))
    } finally {
      setSaving('')
    }
  }

  const columns = useMemo(() => [
    {
      title: t('manualColNo'), key: 'no', width: 80,
      // 题号直接显示题库 ID：老师在其他页面看到的是同一个 ID，粘贴/核对不会错位。
      render: (_: unknown, q: BankQuestion) => (
        <Text type="secondary">{q.id}</Text>
      ),
    },
    {
      title: t('manualColType'), dataIndex: 'type', key: 'type', width: 86,
      render: (v: string) => <Tag>{TYPE_LABELS[v] || v}</Tag>,
    },
    {
      title: t('manualColQuestion'), key: 'q',
      render: (_: unknown, q: BankQuestion) => {
        const entries = optionEntries(q)
        const mediaCount = Array.isArray(q.media_files) ? q.media_files.length : (q.media_files ? 1 : 0)
        return (
          <div>
            <div style={{
              display: '-webkit-box', WebkitLineClamp: 2, WebkitBoxOrient: 'vertical',
              overflow: 'hidden', wordBreak: 'break-word',
            }}>
              <FormulaRenderer content={q.question_text || ''} />
            </div>
            <Space size={4} wrap style={{ marginTop: 4 }}>
              {(q.has_svg === 1 || mediaCount > 0) && (
                <Tag color="blue">{t('manualHasMedia')}</Tag>
              )}
              {entries.length > 0 && (
                <Tag>{t('manualOptionCount', { count: entries.length })}</Tag>
              )}
            </Space>
          </div>
        )
      },
    },
    {
      title: t('manualColKp'), dataIndex: 'knowledge_points', key: 'kp', width: 160, ellipsis: true,
    },
    {
      title: t('manualColDifficulty'), dataIndex: 'difficulty', key: 'difficulty', width: 82,
      render: (v: string) => (
        <Tag color={v === 'easy' ? 'green' : v === 'hard' ? 'red' : 'blue'}>
          {v === 'easy' ? t('easy') : v === 'hard' ? t('hard') : t('medium')}
        </Tag>
      ),
    },
  ], [t])

  return (
    <Modal
      open={open}
      onCancel={onClose}
      title={t('manualCreateTitle')}
      width="min(1040px, 96vw)"
      destroyOnHidden
      footer={
        <Space wrap style={{ display: 'flex', justifyContent: 'flex-end' }}>
          <Button onClick={onClose}>{t('cancel')}</Button>
          <Button loading={saving === 'draft'} onClick={() => { void submit(false) }}>
            {t('saveDraft')}
          </Button>
          <Button type="primary" loading={saving === 'publish'} onClick={() => { void submit(true) }}>
            {t('publishNow')}
          </Button>
        </Space>
      }
    >
      <Space orientation="vertical" style={{ width: '100%' }} size={10}>
        <Space orientation="vertical" style={{ width: '100%' }} size={4}>
          <Text>{t('title')}</Text>
          <Input
            value={title}
            onChange={(e) => setTitle(e.target.value)}
            placeholder={t('manualTitlePlaceholder')}
            style={{ width: '100%' }}
          />
        </Space>

        <Space orientation="vertical" style={{ width: '100%' }} size={4}>
          <Text>{t('subject')}</Text>
          <Select
            value={subject || undefined}
            onChange={changeSubject}
            placeholder={t('subject')}
            style={{ width: '100%' }}
            options={subjects.map((s) => ({ value: s, label: s }))}
          />
        </Space>

        <Space orientation="vertical" style={{ width: '100%' }} size={4}>
          <Text>{t('knowledgePoints')}</Text>
          <KnowledgePointSelect
            subject={subject}
            value={kpList}
            onChange={changeKps}
            style={{ width: '100%' }}
          />
        </Space>

        <ActivityScopeSelector value={scope} onChange={setScope} showAllOption={isAdmin} />

        <Space wrap size={8}>
          <Select
            value={type}
            onChange={changeType}
            style={{ width: 130 }}
            options={[
              { value: 'all', label: t('manualAllTypes') },
              ...TYPE_OPTIONS.map((o) => ({ value: o.value, label: o.label })),
            ]}
          />
          <Input
            allowClear
            prefix={<SearchOutlined />}
            value={kw}
            onChange={(e) => changeKeyword(e.target.value)}
            onPressEnter={() => { void fetchQuestions(1) }}
            placeholder={t('manualSearchPh')}
            style={{ width: 240 }}
          />
          <Button
            type="primary"
            icon={<SearchOutlined />}
            loading={loading}
            disabled={!subject}
            onClick={() => { void fetchQuestions(1) }}
          >
            {t('manualQuery')}
          </Button>
          <Text type="secondary" style={{ fontSize: 12 }}>
            {hasQuery ? t('manualBankTotal', { count: total }) : t('manualQueryHintShort')}
          </Text>
        </Space>

        <Table
          rowKey="id"
          size="small"
          loading={loading}
          dataSource={rows}
          columns={columns as any}
          scroll={{ y: 360 }}
          expandable={{
            expandedRowRender: (q: BankQuestion) => <QuestionDetail q={q} />,
            rowExpandable: () => true,
          }}
          rowSelection={{
            type: 'checkbox',
            selectedRowKeys: selected,
            preserveSelectedRowKeys: true,
            onChange: (keys: React.Key[], selectedRowsArg: BankQuestion[]) => onSelect(keys, selectedRowsArg),
          }}
          locale={{
            emptyText: (
              <div style={{ padding: '24px 8px', color: '#999', textAlign: 'center' }}>
                {hasQuery ? t('manualNoQuestions') : t('manualQueryHint')}
              </div>
            ),
          }}
          pagination={{
            current: page, pageSize: QUERY_PAGE_SIZE, total, size: 'small',
            showSizeChanger: false,
            showTotal: (n: number) => t('manualBankTotal', { count: n }),
            onChange: (p) => { void fetchQuestions(p) },
          }}
        />

        <Alert
          type={selected.length > 0 ? 'info' : 'warning'}
          showIcon
          title={t('manualSelectedSummary', { count: selected.length })}
          description={t('manualScoreHint')}
        />
      </Space>
    </Modal>
  )
}

export default ManualPracticeCreateModal
