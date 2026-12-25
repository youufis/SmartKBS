/**
 * 课堂闯关 · 历史活动记录（弹窗，挂在课堂闯关页内，不单独占导航入口）
 *
 * 居中弹窗（可「放大 / 还原」到 96vw）：列表（服务端分页 + 筛选 + 排序）→ 点行在同一弹窗里换成场次详情
 * （摘要 / KPI / 红榜 / 每局逐关），标题栏「返回列表」切回。深链由页面解析后传入：
 * sessionId= 直接看详情；focusRunId=（抽人台账 ?run_id= 下钻）详情里默认展开该局。
 * 权限：教师只看 / 只删自己发起的场次；管理员看全部并可筛教师（后端强制）。
 */
import React, { useCallback, useEffect, useMemo, useState } from 'react'
import { useTranslation } from 'react-i18next'
import dayjs from 'dayjs'
import {
  App, Button, Card, DatePicker, Empty, Input, Modal, Segmented, Select, Space, Switch, Table, Tag, Tooltip, Typography,
} from 'antd'
import {
  ArrowLeftOutlined, CompressOutlined, DeleteOutlined, ExpandOutlined, HistoryOutlined, ReloadOutlined,
} from '@ant-design/icons'
import type { ColumnsType } from 'antd/es/table'
import apiClient from '../../../api/client'
import { reportLoadError } from '../../../utils/loadError'
import { useAuthStore } from '../../../stores/authStore'
import { batchDeleteLadderSessions, getLadderSessions } from '../../../api/classLadder'
import type { LadderSessionListItem, LadderSessionListQuery } from '../../../api/classLadder'
import LadderSessionDetail from './LadderSessionDetail'

const { Text } = Typography

type DatePreset = 'all' | 'today' | '7d' | '30d' | 'custom'

interface Props {
  open: boolean
  /** 深链带入：直接打开这一场的详情 */
  sessionId?: number | null
  /** 深链带入：详情里默认展开这一局 */
  focusRunId?: number | null
  onClose: () => void
}

function classLabelOf(r: LadderSessionListItem): string {
  return r.class.startsWith(r.grade) ? r.class : `${r.grade} · ${r.class}`
}

function topicLabelOf(r: LadderSessionListItem, fallback: string): string {
  if (r.topics && r.topics.length) return r.topics.join('、')
  return r.topic || r.subject || fallback
}

export default function LadderRecordsModal({ open, sessionId, focusRunId, onClose }: Props) {
  const { t } = useTranslation('classLadder')
  const { message, modal } = App.useApp()
  const user = useAuthStore((s) => s.user)
  const isAdmin = user?.role === 'admin'

  const [maximized, setMaximized] = useState(false)   // 放大 / 还原
  const [rows, setRows] = useState<LadderSessionListItem[]>([])
  const [total, setTotal] = useState(0)
  const [loading, setLoading] = useState(false)
  const [page, setPage] = useState(1)
  const [pageSize, setPageSize] = useState(20)
  const [selectedIds, setSelectedIds] = useState<number[]>([])   // 多选批量删除（只对当前这一页生效：换页/换筛选即清空）

  // ── 筛选 ──
  const [preset, setPreset] = useState<DatePreset>('all')
  const [dateFrom, setDateFrom] = useState('')
  const [dateTo, setDateTo] = useState('')
  const [grade, setGrade] = useState('')
  const [cls, setCls] = useState('')
  const [subject, setSubject] = useState('')
  const [subjectInput, setSubjectInput] = useState('')
  const [status, setStatus] = useState('')
  const [teacher, setTeacher] = useState('')
  const [teacherInput, setTeacherInput] = useState('')
  const [keyword, setKeyword] = useState('')
  const [kwInput, setKwInput] = useState('')
  const [onlyWithRuns, setOnlyWithRuns] = useState(false)
  const [sort, setSort] = useState('time_desc')

  // ── 选项 ──
  const [grades, setGrades] = useState<string[]>([])
  const [classes, setClasses] = useState<string[]>([])

  // ── 详情（同一弹窗里切屏：detailId 非空 = 看详情）──
  const [detailId, setDetailId] = useState<number | null>(null)
  const [detailRunId, setDetailRunId] = useState<number | null>(null)

  // 深链（父级解析 ?session_id= / ?run_id= 后传进来）
  useEffect(() => {
    if (sessionId) { setDetailId(sessionId); setDetailRunId(focusRunId ?? null) }
  }, [sessionId, focusRunId])

  // 关弹窗：回到列表态并还原尺寸，下次打开是干净的样子
  useEffect(() => {
    if (!open) { setDetailId(null); setDetailRunId(null); setMaximized(false) }
  }, [open])

  useEffect(() => {
    if (!open) return
    apiClient.get('/api/rollcall/grades')
      .then(({ data }) => setGrades((Array.isArray(data) ? data : []).map(String)))
      .catch(() => setGrades([]))
  }, [open])

  useEffect(() => {
    if (!open) return
    if (!grade) { setClasses([]); return }
    apiClient.get('/api/rollcall/classes', { params: { grade } })
      .then(({ data }) => setClasses((Array.isArray(data) ? data : [])
        .map((x: any) => (typeof x === 'string' ? x : (x?.name || x?.display_name || '')))
        .filter(Boolean)))
      .catch(() => setClasses([]))
  }, [open, grade])

  const load = useCallback(async () => {
    setLoading(true)
    try {
      const q: LadderSessionListQuery = {
        page,
        page_size: pageSize,
        grade: grade || undefined,
        class: cls || undefined,
        subject: subject || undefined,
        status: status || undefined,
        teacher: isAdmin && teacher ? teacher : undefined,
        date_from: dateFrom || undefined,
        date_to: dateTo || undefined,
        keyword: keyword || undefined,
        only_with_runs: onlyWithRuns ? 1 : undefined,
        sort,
      }
      const data = await getLadderSessions(q)
      const list = data.sessions || []
      setRows(list)
      setTotal(data.total || 0)
      setSelectedIds([])
      // 删到空页（例如删掉最后一页最后一条）：回退一页，避免停在空白页
      if (list.length === 0 && page > 1 && (data.total || 0) > 0) setPage((p) => Math.max(1, p - 1))
    } catch (e) {
      setRows([])
      reportLoadError(e, { key: 'classladder-records' })
    } finally {
      setLoading(false)
    }
  }, [page, pageSize, grade, cls, subject, status, teacher, dateFrom, dateTo, keyword, onlyWithRuns, sort, isAdmin])

  useEffect(() => { if (open) void load() }, [open, load])

  const backToList = () => { setDetailId(null); setDetailRunId(null) }

  /** 多选批量删除：确认弹窗写清将删多少场 / 多少局 / 多少题池；口径同单删（积分不撤回） */
  const confirmBatchDelete = () => {
    const picked = rows.filter((r) => selectedIds.includes(r.session_id))
    if (!picked.length) return
    const runs = picked.reduce((a, r) => a + (r.runs || 0), 0)
    const pool = picked.reduce((a, r) => a + (r.pool_total || 0), 0)
    modal.confirm({
      title: t('recordsBatchDeleteTitle', { count: picked.length }),
      content: t('recordsBatchDeleteText', { runs, pool }),
      okText: t('recordsDeleteOk'),
      okButtonProps: { danger: true },
      cancelText: t('cancel'),
      onOk: async () => {
        try {
          const res = await batchDeleteLadderSessions(picked.map((r) => r.session_id))
          message.success(t('recordsBatchDeleteDone', { count: res.deleted?.sessions ?? picked.length }))
          setSelectedIds([])
          await load()
        } catch (e: any) {
          message.error(String(e?.response?.data?.detail || t('recordsBatchDeleteFailed')))
        }
      },
    })
  }

  const applyPreset = (p: DatePreset) => {
    setPreset(p)
    setPage(1)
    if (p === 'all' || p === 'custom') { if (p === 'all') { setDateFrom(''); setDateTo('') } return }
    const end = dayjs()
    const start = p === 'today'
      ? end.startOf('day')
      : p === '7d' ? end.subtract(6, 'day').startOf('day') : end.subtract(29, 'day').startOf('day')
    setDateFrom(start.format('YYYY-MM-DD'))
    setDateTo(end.format('YYYY-MM-DD'))
  }

  const columns: ColumnsType<LadderSessionListItem> = useMemo(() => [
    {
      title: t('recordsColTime'), dataIndex: 'created_at', key: 'created_at', width: 140,
      render: (v: string) => <span style={{ fontSize: 12.5 }}>{v ? v.slice(0, 16) : '—'}</span>,
    },
    {
      title: t('recordsColClass'), key: 'class', width: 120,
      render: (_x, r) => classLabelOf(r),
    },
    {
      title: t('recordsColSubject'), key: 'subject', width: 200,
      render: (_x, r) => {
        const label = topicLabelOf(r, t('scopeAny'))
        return <Text style={{ maxWidth: 190 }} ellipsis={{ tooltip: label }}>{label}</Text>
      },
    },
    { title: t('recordsColTeacher'), dataIndex: 'teacher', key: 'teacher', width: 104 },
    {
      title: t('recordsColRuns'), dataIndex: 'runs', key: 'runs', width: 86,
      render: (n: number) => (n > 0 ? n : <Tag>{t('recordsRunsEmpty')}</Tag>),
    },
    { title: t('recordsColParticipants'), dataIndex: 'participants', key: 'participants', width: 90 },
    { title: t('recordsColBest'), dataIndex: 'best_score', key: 'best_score', width: 96 },
    {
      title: t('recordsColAvgLevel'), dataIndex: 'avg_level', key: 'avg_level', width: 104,
      render: (v: number) => (v ? Number(v).toFixed(1) : '—'),
    },
    {
      title: t('recordsColStatus'), dataIndex: 'status', key: 'status', width: 92,
      render: (s: string) => (
        <Tag color={s === 'ready' ? 'processing' : 'default'}>
          {s === 'ready' ? t('recordsStatusRunning') : t('recordsStatusEnded')}
        </Tag>
      ),
    },
    {
      title: t('recordsColAction'), key: 'action', width: 76,
      render: (_x, r) => (
        <Button type="link" size="small" style={{ padding: 0 }}
          onClick={(ev) => { ev.stopPropagation(); setDetailRunId(null); setDetailId(r.session_id) }}>
          {t('recordsView')}
        </Button>
      ),
    },
  ], [t])

  const maxBtn = (
    <Tooltip title={maximized ? t('recordsRestore') : t('recordsMaximize')}>
      <Button
        size="small" style={{ marginLeft: 'auto', flex: '0 0 auto' }}
        icon={maximized ? <CompressOutlined /> : <ExpandOutlined />}
        onClick={() => setMaximized((v) => !v)}
      >
        {maximized ? t('recordsRestore') : t('recordsMaximize')}
      </Button>
    </Tooltip>
  )

  return (
    <Modal
      open={open}
      onCancel={onClose}
      footer={null}
      centered={!maximized}
      mask={{ closable: false }}   // 有筛选表单控件：不许点遮罩关闭（antd6 口径，沿用全站写法）
      width={maximized ? '96vw' : 'min(1180px, 92vw)'}
      style={maximized ? { top: 14, paddingBottom: 0 } : undefined}
      styles={{ body: { maxHeight: maximized ? 'calc(100vh - 110px)' : 'calc(100vh - 200px)', overflowY: 'auto' } }}
      title={detailId ? (
        // paddingRight 给弹窗右上角的关闭 × 让位 —— 否则「放大/还原」按钮会与 × 叠在一起
        <div style={{ display: 'flex', alignItems: 'center', gap: 8, paddingRight: 36 }}>
          <Button size="small" type="text" icon={<ArrowLeftOutlined />} onClick={backToList}>
            {t('recordsBackList')}
          </Button>
          <span>{t('recordsDetailTitle')}</span>
          {maxBtn}
        </div>
      ) : (
        <div style={{ display: 'flex', alignItems: 'center', gap: 8, paddingRight: 36 }}>
          <HistoryOutlined />
          <span>{t('recordsPageTitle')}</span>
          <Text type="secondary" style={{ fontSize: 12, fontWeight: 400 }} ellipsis>{t('recordsSubtitle')}</Text>
          {maxBtn}
        </div>
      )}
    >
      {detailId ? (
        <LadderSessionDetail
          sessionId={detailId}
          focusRunId={detailRunId}
          onChanged={() => void load()}
          onDeleted={() => { backToList(); void load() }}
        />
      ) : (
        <div className="cl-records-scope">
          <Card size="small" style={{ borderRadius: 8, marginBottom: 12 }}>
            <Space wrap size={8}>
              <Segmented
                value={preset === 'custom' ? '' : preset}
                onChange={(v) => applyPreset(String(v) as DatePreset)}
                options={[
                  { value: 'all', label: t('recordsFilterAll') },
                  { value: 'today', label: t('recordsFilterToday') },
                  { value: '7d', label: t('recordsFilter7d') },
                  { value: '30d', label: t('recordsFilter30d') },
                ]}
              />
              <DatePicker.RangePicker
                value={dateFrom && dateTo ? [dayjs(dateFrom), dayjs(dateTo)] : null}
                onChange={(_, strings) => {
                  const a = strings?.[0] || ''
                  const b = strings?.[1] || ''
                  setDateFrom(a)
                  setDateTo(b)
                  setPreset(a && b ? 'custom' : 'all')
                  setPage(1)
                }}
              />
              <Select allowClear showSearch placeholder={t('recordsFilterGrade')} style={{ width: 110 }}
                value={grade || undefined}
                onChange={(v) => { setGrade(v || ''); setCls(''); setPage(1) }}
                options={grades.map((g) => ({ label: g, value: g }))} />
              <Select allowClear placeholder={t('recordsFilterClass')} style={{ width: 126 }}
                value={cls || undefined} disabled={!grade}
                onChange={(v) => { setCls(v || ''); setPage(1) }}
                options={classes.map((c) => ({ label: c, value: c }))} />
              <Input allowClear placeholder={t('recordsFilterSubject')} style={{ width: 120 }} value={subjectInput}
                onChange={(e) => {
                  setSubjectInput(e.target.value)
                  if (!e.target.value) { setSubject(''); setPage(1) }
                }}
                onPressEnter={() => { setSubject(subjectInput.trim()); setPage(1) }}
                onBlur={() => { if (subjectInput.trim() !== subject) { setSubject(subjectInput.trim()); setPage(1) } }} />
              <Select allowClear placeholder={t('recordsFilterStatus')} style={{ width: 112 }}
                value={status || undefined}
                onChange={(v) => { setStatus(v || ''); setPage(1) }}
                options={[
                  { value: 'ready', label: t('recordsStatusRunning') },
                  { value: 'ended', label: t('recordsStatusEnded') },
                ]} />
              {isAdmin && (
                <Input allowClear placeholder={t('recordsFilterTeacher')} style={{ width: 112 }} value={teacherInput}
                  onChange={(e) => {
                    setTeacherInput(e.target.value)
                    if (!e.target.value) { setTeacher(''); setPage(1) }
                  }}
                  onPressEnter={() => { setTeacher(teacherInput.trim()); setPage(1) }}
                  onBlur={() => { if (teacherInput.trim() !== teacher) { setTeacher(teacherInput.trim()); setPage(1) } }} />
              )}
              <Input.Search allowClear placeholder={t('recordsFilterKeyword')} style={{ width: 210 }} value={kwInput}
                onChange={(e) => {
                  setKwInput(e.target.value)
                  if (!e.target.value) { setKeyword(''); setPage(1) }
                }}
                onSearch={(v) => { setKeyword((v || '').trim()); setPage(1) }} />
              <Select style={{ width: 148 }} value={sort} onChange={(v) => { setSort(v); setPage(1) }}
                options={[
                  { value: 'time_desc', label: t('recordsSortTime') },
                  { value: 'score_desc', label: t('recordsSortScore') },
                  { value: 'runs_desc', label: t('recordsSortRuns') },
                ]} />
              <Space size={6}>
                <Switch size="small" checked={onlyWithRuns}
                  onChange={(v) => { setOnlyWithRuns(v); setPage(1) }} />
                <span style={{ fontSize: 13 }}>{t('recordsOnlyWithRuns')}</span>
              </Space>
              <Button icon={<ReloadOutlined />} loading={loading} onClick={() => void load()}>
                {t('recordsRefresh')}
              </Button>
              <Button danger icon={<DeleteOutlined />} disabled={!selectedIds.length} onClick={confirmBatchDelete}>
                {selectedIds.length ? `${t('recordsBatchDelete')}（${selectedIds.length}）` : t('recordsBatchDelete')}
              </Button>
            </Space>
          </Card>

          <Table<LadderSessionListItem>
            rowKey="session_id"
            size="small"
            loading={loading}
            dataSource={rows}
            columns={columns}
            scroll={{ x: 1230 }}
            rowSelection={{
              selectedRowKeys: selectedIds,
              onChange: (keys) => setSelectedIds(keys.map(Number)),
            }}
            onRow={(r) => ({
              onClick: () => { setDetailRunId(null); setDetailId(r.session_id) },
              style: { cursor: 'pointer' },
            })}
            pagination={{
              current: page,
              pageSize,
              total,
              showSizeChanger: true,
              pageSizeOptions: [20, 50, 100],
              showTotal: (n: number) => t('recordsTotal', { count: n }),
              onChange: (p: number, ps: number) => {
                if (ps !== pageSize) { setPageSize(ps); setPage(1) } else { setPage(p) }
              },
            }}
            locale={{ emptyText: <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description={t('recordsPageEmpty')} /> }}
          />
        </div>
      )}
    </Modal>
  )
}
