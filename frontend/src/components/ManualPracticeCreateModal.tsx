import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { Alert, Button, Input, Modal, Select, Space, Table, Tag, Typography, message } from 'antd'
import { SearchOutlined } from '@ant-design/icons'
import { useTranslation } from 'react-i18next'
import apiClient from '../api/client'
import { reportLoadError } from '../utils/loadError'
import FormulaRenderer from './FormulaRenderer'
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

const DEFAULT_SCOPE: ActivityScopeValue = {
  target_scope: 'teacher_classes',
  target_grade: '',
  target_class: '',
  target_users: '',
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

  const load = useCallback(async () => {
    if (!open) return
    // open 时学科会由空值切成默认学科，会先后发两次请求；只认最后一次，
    // 否则先发出的「全部学科」响应晚到会把正确结果覆盖掉（列表显示 1612 道）。
    const seq = ++loadSeq.current
    setLoading(true)
    try {
      const { data } = await apiClient.get('/api/questions', {
        params: {
          subject: subject || undefined,
          type: type === 'all' ? undefined : type,
          keyword: kw.trim() || undefined,
          status: 'active',
          page,
          page_size: 20,
        },
      })
      if (seq !== loadSeq.current) return
      // 编程题走独立的「代码练习」，不进同步练习题库选题列表
      setRows((data.questions || []).filter((q: BankQuestion) => q.type !== 'code'))
      setTotal(Number(data.total || 0))
    } catch (err) {
      if (seq === loadSeq.current) reportLoadError(err, { key: 'manualPractice.load' })
    } finally {
      if (seq === loadSeq.current) setLoading(false)
    }
  }, [open, subject, type, kw, page])

  useEffect(() => { void load() }, [load])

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
      title: t('manualColType'), dataIndex: 'type', key: 'type', width: 86,
      render: (v: string) => <Tag>{TYPE_LABELS[v] || v}</Tag>,
    },
    {
      title: t('manualColQuestion'), dataIndex: 'question_text', key: 'q',
      render: (v: string) => (
        <div style={{
          display: '-webkit-box', WebkitLineClamp: 2, WebkitBoxOrient: 'vertical',
          overflow: 'hidden', wordBreak: 'break-word',
        }}>
          <FormulaRenderer content={v || ''} />
        </div>
      ),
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
            onChange={(v) => { setSubject(v || ''); setPage(1) }}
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
            onChange={(v) => setKpList(Array.isArray(v) ? v : [v])}
            style={{ width: '100%' }}
          />
        </Space>

        <ActivityScopeSelector value={scope} onChange={setScope} showAllOption={isAdmin} />

        <Space wrap size={8}>
          <Select
            value={type}
            onChange={(v) => { setType(v || 'all'); setPage(1) }}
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
            onChange={(e) => setKw(e.target.value)}
            onPressEnter={() => setPage(1)}
            placeholder={t('manualSearchPh')}
            style={{ width: 240 }}
          />
          <Text type="secondary" style={{ fontSize: 12 }}>{t('manualBankTotal', { count: total })}</Text>
        </Space>

        <Table
          rowKey="id"
          size="small"
          loading={loading}
          dataSource={rows}
          columns={columns as any}
          scroll={{ y: 320 }}
          rowSelection={{
            type: 'checkbox',
            selectedRowKeys: selected,
            preserveSelectedRowKeys: true,
            onChange: (keys: React.Key[], selectedRowsArg: BankQuestion[]) => onSelect(keys, selectedRowsArg),
          }}
          locale={{ emptyText: t('manualNoQuestions') }}
          pagination={{
            current: page, pageSize: 20, total, size: 'small',
            showTotal: (n: number) => t('manualBankTotal', { count: n }),
            onChange: (p) => setPage(p),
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
