import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import {
  Button, Card, Checkbox, Empty, Input, Pagination, Popconfirm, Segmented, Select,
  Space, Spin, Table, Tag, Typography,
} from 'antd'
import type { ColumnsType } from 'antd/es/table'
import {
  AppstoreOutlined, AuditOutlined, DeleteOutlined, PlayCircleOutlined, ReloadOutlined,
  SearchOutlined, UnorderedListOutlined,
} from '@ant-design/icons'
import { useNavigate, useSearchParams } from 'react-router-dom'
import { useTranslation } from 'react-i18next'
import PageHeader from '../components/PageHeader'
import { useAuthStore } from '../stores/authStore'
import { message, modalApi } from '../utils/feedback'
import {
  batchDeleteReviews, deleteReview, listReviews,
  type ReviewListFacets, type ReviewListItem, type ReviewSourceType,
} from '../api/reviews'

const SOURCE_COLORS: Record<string, string> = { exam: 'blue', practice: 'green', quiz: 'purple' }
const STATUS_COLORS: Record<string, string> = { draft: 'default', ready: 'default', live: 'processing', done: 'green' }
const PAGE_SIZES = [12, 24, 48]
const DEFAULT_PAGE_SIZE = 12
const EMPTY_FACETS: ReviewListFacets = { subjects: [], grades: [], classes: [], teachers: [] }

type ViewMode = 'card' | 'table'
type SortKey = 'updated_desc' | 'updated_asc' | 'created_desc'
type DaysKey = 'all' | '7' | '30'

function fmtTime(raw?: string) {
  if (!raw) return '-'
  return String(raw).replace('T', ' ').slice(0, 16)
}

function daysAgo(days: number) {
  const d = new Date(Date.now() - days * 24 * 3600 * 1000)
  const mm = String(d.getMonth() + 1).padStart(2, '0')
  const dd = String(d.getDate()).padStart(2, '0')
  return `${d.getFullYear()}-${mm}-${dd}`
}

export default function ReviewsPage() {
  const { t } = useTranslation('review')
  const navigate = useNavigate()
  const role = useAuthStore((s) => s.user?.role)
  const isAdmin = role === 'admin'
  const [searchParams, setSearchParams] = useSearchParams()

  // ── 视图 / 筛选 / 分页：初值从 URL query 读，改动后回写（刷新、贴链接、离开再回来都不丢） ──
  const [view, setView] = useState<ViewMode>(() => (searchParams.get('view') === 'table' ? 'table' : 'card'))
  const [sourceType, setSourceType] = useState<'all' | ReviewSourceType>(() => {
    const v = searchParams.get('type') || ''
    return (v === 'exam' || v === 'practice' || v === 'quiz' ? v : 'all') as 'all' | ReviewSourceType
  })
  const [qInput, setQInput] = useState(() => searchParams.get('q') || '')
  const [q, setQ] = useState(() => (searchParams.get('q') || '').trim())
  const [status, setStatus] = useState(() => searchParams.get('status') || '')
  const [subject, setSubject] = useState(() => searchParams.get('subject') || '')
  const [grade, setGrade] = useState(() => searchParams.get('grade') || '')
  const [classScope, setClassScope] = useState(() => searchParams.get('cls') || '')
  const [teacher, setTeacher] = useState(() => searchParams.get('teacher') || '')
  const [days, setDays] = useState<DaysKey>(() => {
    const v = searchParams.get('days')
    return v === '7' || v === '30' ? v : 'all'
  })
  const [sort, setSort] = useState<SortKey>(() => {
    const v = searchParams.get('sort')
    return v === 'updated_asc' || v === 'created_desc' ? v : 'updated_desc'
  })
  const [page, setPage] = useState(() => Math.max(1, Number(searchParams.get('page')) || 1))
  const [pageSize, setPageSize] = useState(() => {
    const n = Number(searchParams.get('size'))
    return PAGE_SIZES.includes(n) ? n : DEFAULT_PAGE_SIZE
  })

  const [rows, setRows] = useState<ReviewListItem[]>([])
  const [total, setTotal] = useState(0)
  const [facets, setFacets] = useState<ReviewListFacets>(EMPTY_FACETS)
  const [loading, setLoading] = useState(true)
  const [selected, setSelected] = useState<number[]>([])
  const [deleting, setDeleting] = useState(false)
  const [deletingId, setDeletingId] = useState<number | null>(null)
  const reqSeq = useRef(0)

  // 搜索框防抖 300ms：输入停顿后再真正发请求并回第 1 页
  useEffect(() => {
    const val = qInput.trim()
    if (val === q) return
    const timer = window.setTimeout(() => { setQ(val); setPage(1) }, 300)
    return () => window.clearTimeout(timer)
  }, [qInput, q])

  // 筛选 / 排序 / 分页一变，上一批勾选就作废（勾选只在当前页内有效，避免误删看不见的记录）
  useEffect(() => { setSelected([]) }, [page, pageSize, q, sourceType, status, subject, grade, classScope, teacher, days, sort])

  // 状态回写 URL
  useEffect(() => {
    const sp = new URLSearchParams()
    if (view === 'table') sp.set('view', 'table')
    if (sourceType !== 'all') sp.set('type', sourceType)
    if (q) sp.set('q', q)
    if (status) sp.set('status', status)
    if (subject) sp.set('subject', subject)
    if (grade) sp.set('grade', grade)
    if (classScope) sp.set('cls', classScope)
    if (isAdmin && teacher) sp.set('teacher', teacher)
    if (days !== 'all') sp.set('days', days)
    if (sort !== 'updated_desc') sp.set('sort', sort)
    if (page > 1) sp.set('page', String(page))
    if (pageSize !== DEFAULT_PAGE_SIZE) sp.set('size', String(pageSize))
    const next = sp.toString()
    if (next !== searchParams.toString()) setSearchParams(sp, { replace: true })
  }, [view, sourceType, q, status, subject, grade, classScope, teacher, days, sort, page, pageSize, isAdmin, searchParams, setSearchParams])

  const load = useCallback(async () => {
    const seq = ++reqSeq.current
    setLoading(true)
    try {
      const res = await listReviews({
        page,
        page_size: pageSize,
        q: q || undefined,
        source_type: sourceType === 'all' ? undefined : sourceType,
        status: status || undefined,
        subject: subject || undefined,
        grade: grade || undefined,
        class_scope: classScope || undefined,
        teacher: isAdmin && teacher ? teacher : undefined,
        date_from: days === 'all' ? undefined : daysAgo(Number(days)),
        sort,
      })
      if (seq !== reqSeq.current) return                              // 过期响应丢弃，连点筛选不闪旧数据
      const maxPage = Math.max(1, Math.ceil(res.total / pageSize))
      if (page > maxPage) { setPage(maxPage); return }                // 删空 / 筛完页数变少：回退最后一页重拉
      setRows(res.reviews)
      setTotal(res.total)
      setFacets(res.facets || EMPTY_FACETS)
    } catch (e: any) {
      if (seq === reqSeq.current) message.error(String(e?.response?.data?.detail || e?.message || t('list.loadFailed')))
    } finally {
      if (seq === reqSeq.current) setLoading(false)
    }
  }, [page, pageSize, q, sourceType, status, subject, grade, classScope, teacher, days, sort, isAdmin, t])

  useEffect(() => { void load() }, [load])

  const hasFilter = !!(
    q || sourceType !== 'all' || status || subject || grade || classScope ||
    (isAdmin && teacher) || days !== 'all'
  )

  const clearFilters = () => {
    setQInput(''); setQ(''); setSourceType('all'); setStatus(''); setSubject('')
    setGrade(''); setClassScope(''); setTeacher(''); setDays('all'); setSort('updated_desc'); setPage(1)
  }

  const pageIds = useMemo(() => rows.map((r) => r.id), [rows])
  const allPageSelected = pageIds.length > 0 && pageIds.every((id) => selected.includes(id))
  const someSelected = selected.length > 0 && !allPageSelected

  const toggleOne = (id: number) =>
    setSelected((prev) => (prev.includes(id) ? prev.filter((x) => x !== id) : [...prev, id]))
  const toggleAllPage = () => setSelected(allPageSelected ? [] : pageIds)

  const sourceLabel = (row: ReviewListItem) => {
    const key = `list.${row.source_type}`
    const label = t(key)
    return label && label !== key ? label : (row.source_label || row.source_type)
  }
  const statusLabel = (s: string) => {
    if (s === 'live') return t('list.statusLive')
    if (s === 'done') return t('list.statusDone')
    return t('list.statusDraft')
  }
  const progressText = (row: ReviewListItem) =>
    (row.included_count ?? 0) > 0
      ? t('list.progress', { taught: row.taught_count ?? 0, total: row.included_count ?? 0 })
      : t('list.noItems')
  const primaryLabel = (row: ReviewListItem) => {
    if (row.status === 'done') return t('list.view')
    if ((row.taught_count ?? 0) > 0 || row.status === 'live') return t('list.continue')
    return t('list.open')
  }

  const doDeleteOne = async (row: ReviewListItem) => {
    setDeletingId(row.id)
    try {
      await deleteReview(row.id)
      message.success(t('list.deleted'))
      setSelected((prev) => prev.filter((x) => x !== row.id))
      await load()
    } catch (e: any) {
      message.error(String(e?.response?.data?.detail || e?.message || t('list.deleteFailed')))
    } finally {
      setDeletingId(null)
    }
  }

  const confirmDeleteOne = (row: ReviewListItem) => {
    modalApi.confirm({
      title: t('list.deleteConfirmTitle'),
      content: (
        <span>
          {row.title}
          <br />
          <span style={{ color: 'var(--text-secondary)' }}>{t('list.deleteConfirmDesc')}</span>
        </span>
      ),
      okText: t('list.delete'),
      okButtonProps: { danger: true },
      cancelText: t('list.cancel'),
      onOk: () => doDeleteOne(row),
    })
  }

  const confirmBatchDelete = () => {
    if (selected.length === 0) return
    modalApi.confirm({
      title: t('list.batchDeleteConfirmTitle', { count: selected.length }),
      content: t('list.batchDeleteConfirmDesc'),
      okText: t('list.delete'),
      okButtonProps: { danger: true },
      cancelText: t('list.cancel'),
      onOk: async () => {
        setDeleting(true)
        try {
          const res = await batchDeleteReviews(selected)
          if (res.skipped?.length) {
            message.warning(t('list.batchDeletedPartial', { deleted: res.deleted, skipped: res.skipped.length }))
          } else {
            message.success(t('list.batchDeleted', { count: res.deleted }))
          }
          setSelected([])
          await load()
        } catch (e: any) {
          message.error(String(e?.response?.data?.detail || e?.message || t('list.deleteFailed')))
        } finally {
          setDeleting(false)
        }
      },
    })
  }

  const onPageChange = (p: number, ps: number) => {
    if (ps !== pageSize) { setPageSize(ps); setPage(1); return }
    setPage(p)
  }

  const columns: ColumnsType<ReviewListItem> = [
    {
      title: t('list.colTitle'), dataIndex: 'title', key: 'title', ellipsis: true,
      render: (_v, row) => (
        <Space orientation="vertical" size={0}>
          <Typography.Text strong>{row.title}</Typography.Text>
          {row.subject ? (
            <Typography.Text type="secondary" style={{ fontSize: 12 }}>{t('list.subject')}：{row.subject}</Typography.Text>
          ) : null}
        </Space>
      ),
    },
    {
      title: t('list.colSource'), key: 'source', width: 86,
      render: (_, row) => <Tag color={SOURCE_COLORS[row.source_type] || 'default'}>{sourceLabel(row)}</Tag>,
    },
    { title: t('list.colClass'), key: 'class', width: 100, render: (_, row) => row.class_scope || t('list.allClasses') },
    ...(isAdmin ? [{
      title: t('list.colTeacher'), key: 'teacher', width: 90,
      render: (_: unknown, row: ReviewListItem) => row.teacher_name || row.teacher_username || '-',
    }] : []),
    {
      title: t('list.colStatus'), key: 'status', width: 84,
      render: (_, row) => <Tag color={STATUS_COLORS[row.status] || 'default'}>{statusLabel(row.status)}</Tag>,
    },
    { title: t('list.colProgress'), key: 'progress', width: 104, render: (_, row) => progressText(row) },
    { title: t('list.colUpdated'), key: 'updated', width: 136, render: (_, row) => fmtTime(row.updated_at) },
    {
      title: t('list.colActions'), key: 'actions', width: 130,
      render: (_, row) => (
        <Space size={4}>
          <Button type="link" size="small" style={{ paddingInline: 4 }} onClick={() => navigate(`/review/${row.id}/present`)}>
            {primaryLabel(row)}
          </Button>
          <Button
            type="text" size="small" danger icon={<DeleteOutlined />}
            aria-label={t('list.delete')} onClick={() => confirmDeleteOne(row)}
          />
        </Space>
      ),
    },
  ]

  const paginationCommon = {
    current: page,
    pageSize,
    total,
    showSizeChanger: true,
    pageSizeOptions: PAGE_SIZES.map(String),
    showTotal: (n: number) => t('list.total', { count: n }),
  }

  return (
    <div style={{ padding: 16 }}>
      <PageHeader
        icon={<AuditOutlined />}
        title={t('list.title')}
        subtitle={t('list.subtitle')}
        extra={(
          <>
            <Segmented
              value={view}
              onChange={(v) => setView(v as ViewMode)}
              aria-label={t('list.viewLabel')}
              options={[
                { value: 'card', icon: <AppstoreOutlined />, label: t('list.viewCard') },
                { value: 'table', icon: <UnorderedListOutlined />, label: t('list.viewTable') },
              ]}
            />
            <Button icon={<ReloadOutlined />} loading={loading} onClick={() => void load()}>
              {t('list.refresh')}
            </Button>
          </>
        )}
      >
        <Space size={8} wrap>
          <Input
            allowClear
            prefix={<SearchOutlined />}
            placeholder={t('list.searchPh')}
            style={{ width: 220 }}
            value={qInput}
            onChange={(e) => setQInput(e.target.value)}
          />
          <Segmented
            value={sourceType}
            onChange={(v) => { setSourceType(v as 'all' | ReviewSourceType); setPage(1) }}
            options={[
              { label: t('list.all'), value: 'all' },
              { label: t('list.exam'), value: 'exam' },
              { label: t('list.practice'), value: 'practice' },
              { label: t('list.quiz'), value: 'quiz' },
            ]}
          />
          <Select
            allowClear placeholder={t('list.statusPh')} style={{ width: 110 }}
            value={status || undefined}
            onChange={(v) => { setStatus(v || ''); setPage(1) }}
            options={[
              { value: 'draft,ready', label: t('list.statusDraft') },
              { value: 'live', label: t('list.statusLive') },
              { value: 'done', label: t('list.statusDone') },
            ]}
          />
          <Select
            allowClear placeholder={t('list.subjectPh')} style={{ width: 120 }}
            value={subject || undefined}
            onChange={(v) => { setSubject(v || ''); setPage(1) }}
            options={facets.subjects.map((s) => ({ value: s, label: s }))}
          />
          <Select
            allowClear placeholder={t('list.gradePh')} style={{ width: 100 }}
            value={grade || undefined}
            onChange={(v) => { setGrade(v || ''); setPage(1) }}
            options={facets.grades.map((s) => ({ value: s, label: s }))}
          />
          <Select
            allowClear placeholder={t('list.classPh')} style={{ width: 136 }}
            value={classScope || undefined}
            onChange={(v) => { setClassScope(v || ''); setPage(1) }}
            options={[
              ...facets.classes.map((s) => ({ value: s, label: s })),
              { value: '__none__', label: t('list.allClasses') },
            ]}
          />
          {isAdmin && (
            <Select
              allowClear placeholder={t('list.teacherPh')} style={{ width: 150 }}
              value={teacher || undefined}
              onChange={(v) => { setTeacher(v || ''); setPage(1) }}
              options={facets.teachers.map((x) => ({
                value: x.username,
                label: x.name && x.name !== x.username ? `${x.name}（${x.username}）` : x.username,
              }))}
            />
          )}
          <Select
            value={days} style={{ width: 110 }}
            onChange={(v) => { setDays(v as DaysKey); setPage(1) }}
            options={[
              { value: 'all', label: t('list.daysAll') },
              { value: '7', label: t('list.days7') },
              { value: '30', label: t('list.days30') },
            ]}
          />
          <Select
            value={sort} style={{ width: 132 }}
            onChange={(v) => { setSort(v as SortKey); setPage(1) }}
            options={[
              { value: 'updated_desc', label: t('list.sortUpdatedDesc') },
              { value: 'updated_asc', label: t('list.sortUpdatedAsc') },
              { value: 'created_desc', label: t('list.sortCreatedDesc') },
            ]}
          />
          {hasFilter && (
            <Button type="link" style={{ paddingInline: 4 }} onClick={clearFilters}>{t('list.clearFilters')}</Button>
          )}
          <Checkbox checked={allPageSelected} indeterminate={someSelected} disabled={rows.length === 0} onChange={toggleAllPage}>
            {t('list.selectAllPage')}
          </Checkbox>
          <Typography.Text type="secondary" style={{ fontSize: 12 }}>{t('list.total', { count: total })}</Typography.Text>
        </Space>
      </PageHeader>

      {selected.length > 0 && (
        <div
          style={{
            display: 'flex', alignItems: 'center', gap: 12, padding: '8px 12px', marginBottom: 12,
            border: '1px solid var(--border-color)', borderRadius: 8, background: 'var(--bg-container)',
          }}
        >
          <Typography.Text strong>{t('list.selectedCount', { count: selected.length })}</Typography.Text>
          <Button size="small" onClick={() => setSelected([])}>{t('list.cancelSelect')}</Button>
          <Button danger size="small" icon={<DeleteOutlined />} loading={deleting} onClick={confirmBatchDelete}>
            {t('list.batchDelete')}
          </Button>
        </div>
      )}

      <Spin spinning={loading}>
        {!loading && rows.length === 0 ? (
          hasFilter ? (
            <Empty description={t('list.emptyFiltered')} style={{ padding: '64px 0' }}>
              <Button onClick={clearFilters}>{t('list.clearFilters')}</Button>
            </Empty>
          ) : (
            <Empty description={t('list.emptyHint')} style={{ padding: '64px 0' }} />
          )
        ) : view === 'table' ? (
          <Table<ReviewListItem>
            rowKey="id"
            size="small"
            dataSource={rows}
            columns={columns}
            loading={loading}
            scroll={{ x: 900 }}
            rowSelection={{
              selectedRowKeys: selected,
              onChange: (keys) => setSelected(keys.map((k) => Number(k))),
            }}
            pagination={{ ...paginationCommon, onChange: onPageChange }}
          />
        ) : (
          <>
            <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fill, minmax(320px, 1fr))', gap: 12 }}>
              {rows.map((row) => {
                const active = selected.includes(row.id)
                return (
                  <Card
                    key={row.id}
                    size="small"
                    styles={{ body: { padding: 16 } }}
                    style={active ? { borderColor: 'var(--primary-color)', boxShadow: '0 0 0 1px var(--primary-color)' } : undefined}
                  >
                    <Space orientation="vertical" size={10} style={{ width: '100%' }}>
                      <div style={{ display: 'flex', alignItems: 'flex-start', gap: 8 }}>
                        <Checkbox
                          checked={active}
                          onChange={() => toggleOne(row.id)}
                          aria-label={t('list.selectItem')}
                          style={{ marginTop: 2 }}
                        />
                        <Space size={6} wrap style={{ flex: 1 }}>
                          <Tag color={SOURCE_COLORS[row.source_type] || 'default'}>{sourceLabel(row)}</Tag>
                          <Tag>{row.class_scope || t('list.allClasses')}</Tag>
                          <Tag color={STATUS_COLORS[row.status] || 'default'}>{statusLabel(row.status)}</Tag>
                          <Tag color="geekblue">{row.mode === 'full' ? t('present.modeFull') : t('present.modeQuick')}</Tag>
                        </Space>
                      </div>
                      <Typography.Text strong style={{ fontSize: 15, lineHeight: 1.5 }}>{row.title}</Typography.Text>
                      <Space size={10} wrap style={{ color: 'var(--text-secondary)', fontSize: 12 }}>
                        {row.subject ? <span>{t('list.subject')}：{row.subject}</span> : null}
                        {row.grade ? <span>{t('list.gradeLabel')}：{row.grade}</span> : null}
                        {isAdmin && (row.teacher_name || row.teacher_username) ? (
                          <span>{t('list.teacherLabel')}：{row.teacher_name || row.teacher_username}</span>
                        ) : null}
                      </Space>
                      <Space size={10} wrap style={{ color: 'var(--text-secondary)', fontSize: 12 }}>
                        {row.created_at ? <span>{t('list.created')}：{fmtTime(row.created_at)}</span> : null}
                        <span>{t('list.updated')}：{fmtTime(row.updated_at)}</span>
                      </Space>
                      <div style={{ color: 'var(--text-secondary)', fontSize: 13 }}>{progressText(row)}</div>
                      <Space size={8} wrap>
                        <Button type="primary" icon={<PlayCircleOutlined />} onClick={() => navigate(`/review/${row.id}/present`)}>
                          {primaryLabel(row)}
                        </Button>
                        <Popconfirm
                          title={t('list.deleteConfirmTitle')}
                          description={t('list.deleteConfirmDesc')}
                          okText={t('list.delete')}
                          cancelText={t('list.cancel')}
                          okButtonProps={{ danger: true }}
                          onConfirm={() => doDeleteOne(row)}
                        >
                          <Button danger icon={<DeleteOutlined />} loading={deletingId === row.id}>{t('list.delete')}</Button>
                        </Popconfirm>
                      </Space>
                    </Space>
                  </Card>
                )
              })}
            </div>
            {total > 0 && (
              <div style={{ display: 'flex', justifyContent: 'center', padding: '16px 0 4px' }}>
                <Pagination {...paginationCommon} onChange={onPageChange} />
              </div>
            )}
          </>
        )}
      </Spin>
    </div>
  )
}
