/**
 * 批量操作与班级维护：从旧页面原样搬出逻辑，只把容器从「页签里的三张卡片」
 * 换成工具栏弹出的对话框，避免危险操作和日常操作挤在同一个页面里。
 */
import React, { useEffect, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { Alert, Button, Card, Checkbox, Input, Modal, Popconfirm, Popover, InputNumber, Progress, Select, Space, Table, Tag, Tooltip, Typography, Upload } from 'antd'
import { message, modalApi } from '../../utils/feedback'
import { downloadAuthedFile } from '../../utils/downloadBlob'
import {
  CheckCircleOutlined, CloseCircleOutlined, DownloadOutlined, QuestionCircleOutlined,
  ReloadOutlined, RiseOutlined, RollbackOutlined, UploadOutlined, WarningOutlined,
} from '@ant-design/icons'
import * as usersApi from '../../api/users'
import type {
  BulkDeleteProgressEvent, BulkMatchMode, GradePromotionPreview, GradePromotionResult,
  ImportErrorCode, ImportErrorItem, ImportProgressEvent, PromotionWarning,
} from '../../api/users'

interface ApiError {
  response?: { data?: { detail?: string } }
}

const detailOf = (err: unknown, fallback: string): string =>
  (err as ApiError)?.response?.data?.detail || fallback

// ── CSV 导入 ──────────────────────────────────────────────

interface ImportProps { open: boolean; onClose: () => void; onImported: () => void }

export const ImportUsersModal: React.FC<ImportProps> = ({ open, onClose, onImported }) => {
  const { t } = useTranslation('system')
  const [progress, setProgress] = useState<{
    visible: boolean; percent: number; current: number; total: number; imported: number
    errorCount: number; errors: string[]; errorItems: ImportErrorItem[]; errorCodes: ImportErrorCode[]
    truncated: boolean; aborted: boolean; warnings: string[]; message: string; done: boolean
  }>({
    visible: false, percent: 0, current: 0, total: 0, imported: 0, errorCount: 0,
    errors: [], errorItems: [], errorCodes: [], truncated: false, aborted: false,
    warnings: [], message: '', done: false,
  })

  useEffect(() => {
    if (!open) {
      setProgress(p => ({ ...p, visible: false, done: false, percent: 0, message: '' }))
    }
  }, [open])

  const handleImport = async (file: File) => {
    setProgress({
      visible: true, percent: 0, current: 0, total: 0, imported: 0, errorCount: 0,
      errors: [], errorItems: [], errorCodes: [], truncated: false, aborted: false,
      warnings: [], message: t('parsingFile'), done: false,
    })
    try {
      await usersApi.importUsersStream(file, (event: ImportProgressEvent) => {
        if (event.type === 'start') {
          setProgress(prev => ({ ...prev, total: event.total || 0, message: t('prepareImportCount', { count: event.total }) }))
        } else if (event.type === 'progress') {
          setProgress(prev => ({
            ...prev, percent: event.percent || 0, current: event.current || 0,
            total: event.total || 0, imported: event.imported || 0,
            errorCount: event.error_count || 0,
            message: t('importingProgress', { current: event.current, total: event.total }),
          }))
        } else if (event.type === 'done') {
          setProgress(prev => ({
            ...prev, percent: 100, current: event.total ?? prev.total,
            imported: event.imported || 0, errorCount: event.error_count || 0,
            errors: event.errors || [], errorItems: event.error_items || [],
            errorCodes: event.error_codes || [], truncated: !!event.truncated,
            aborted: !!event.aborted, warnings: event.warnings || [],
            message: event.message || t('importDone'), done: true,
          }))
          if ((event.imported || 0) > 0) onImported()
        }
      })
    } catch (err) {
      setProgress(prev => ({ ...prev, message: err instanceof Error ? err.message : t('importFailed'), done: true }))
    }
    return false
  }

  return (
    <Modal
      title={t('bulkImport')}
      open={open}
      onCancel={progress.visible && !progress.done ? undefined : onClose}
      footer={progress.visible
        ? (progress.done ? <Button type="primary" onClick={onClose}>{t('confirm')}</Button> : null)
        : <Button onClick={onClose}>{t('cancel')}</Button>}
      closable={!progress.visible || progress.done}
      mask={{ closable: !progress.visible || progress.done }}
      width={560}
    >
      {!progress.visible
        ? (
          <Space orientation="vertical" style={{ width: '100%' }} size="middle">
            <Typography.Text type="secondary">{t('importCsvHint')}</Typography.Text>
            <Space wrap>
              <Upload beforeUpload={handleImport} showUploadList={false} accept=".csv">
                <Button type="primary" icon={<UploadOutlined />}>{t('selectCsv')}</Button>
              </Upload>
              <Button icon={<DownloadOutlined />} onClick={() => void downloadAuthedFile('/api/users/import/template', 'import-template.csv')}>
                {t('downloadTemplate')}
              </Button>
            </Space>
          </Space>
        )
        : (
          <Space orientation="vertical" style={{ width: '100%' }} size="middle">
            <Progress percent={progress.percent}
              status={progress.done ? (progress.errorCount > 0 ? 'exception' : 'success') : 'active'} />
            <Typography.Text>{progress.message}</Typography.Text>
            {progress.total > 0 && (
              <Typography.Text type="secondary">
                {t('processed')} {progress.current} / {progress.total}
                ｜ {t('success')} {progress.imported}
                ｜ {t('failed')} {progress.errorCount}
              </Typography.Text>
            )}
            {progress.errorCodes.length > 0 && (
              <div>
                <Typography.Text type="secondary" style={{ fontSize: 12 }}>{t('importErrSummary')}：</Typography.Text>
                <Space wrap size={4} style={{ marginTop: 4 }}>
                  {progress.errorCodes.map(c => (
                    <Tag key={c.code} color="red" title={c.label}>{c.label} × {c.count}</Tag>
                  ))}
                </Space>
              </div>
            )}
            {progress.errors.length > 0 && (
              <div style={{
                maxHeight: 200, overflow: 'auto', background: 'var(--bg-error-soft, rgba(255,77,79,.08))',
                border: '1px solid var(--error-color, #ff4d4f)', borderRadius: 6, padding: '8px 12px',
              }}>
                <Typography.Text type="danger" strong>{t('errorDetails')}:</Typography.Text>
                {progress.errors.map((err, i) => (
                  <Typography.Text key={i} type="danger" style={{ display: 'block', fontSize: 12, lineHeight: 1.8 }}>{err}</Typography.Text>
                ))}
                {progress.truncated && (
                  <Typography.Text type="warning" style={{ display: 'block', fontSize: 12, marginTop: 4 }}>
                    {t('importTruncated', { count: progress.errorCount, shown: progress.errors.length })}
                  </Typography.Text>
                )}
              </div>
            )}
            {progress.aborted && (
              <Typography.Text type="danger" strong style={{ display: 'block' }}>
                <CloseCircleOutlined /> {t('importFailed')}
              </Typography.Text>
            )}
            {progress.warnings.length > 0 && (
              <div style={{
                background: 'var(--bg-warning-soft, rgba(250,173,20,.12))',
                border: '1px solid var(--warning-color, #faad14)', borderRadius: 6, padding: '8px 12px',
              }}>
                <Typography.Text type="warning" strong>{t('importWarnings')}:</Typography.Text>
                {progress.warnings.map((w, i) => (
                  <Typography.Text key={i} type="warning" style={{ display: 'block', fontSize: 12, lineHeight: 1.8 }}>{w}</Typography.Text>
                ))}
              </div>
            )}
          </Space>
        )}
    </Modal>
  )
}

// ── 批量删除 ──────────────────────────────────────────────

interface BulkDeleteProps { open: boolean; onClose: () => void; onDeleted: () => void }

export const BulkDeleteModal: React.FC<BulkDeleteProps> = ({ open, onClose, onDeleted }) => {
  const { t } = useTranslation('system')
  const [pattern, setPattern] = useState('')
  const [matchMode, setMatchMode] = useState<BulkMatchMode>('prefix')
  const [preview, setPreview] = useState<usersApi.BulkDeletePreview | null>(null)
  const [confirmed, setConfirmed] = useState(false)
  const [loading, setLoading] = useState(false)
  const [running, setRunning] = useState(false)
  const [progress, setProgress] = useState({
    visible: false, percent: 0, current: 0, total: 0, deleted: 0, errorCount: 0,
    errors: [] as string[], message: '', done: false,
  })

  useEffect(() => {
    if (open) {
      setPreview(null); setConfirmed(false); setPattern('')
      setProgress({ visible: false, percent: 0, current: 0, total: 0, deleted: 0, errorCount: 0, errors: [], message: '', done: false })
    }
  }, [open])

  const openPreview = async () => {
    if (!pattern.trim()) { message.warning(t('enterPattern')); return }
    setLoading(true)
    try {
      const p = await usersApi.previewBulkDelete(pattern.trim(), matchMode)
      if (p.matched_count === 0) { message.warning(t('noDeletableMatched')); return }
      setPreview(p)
      setConfirmed(false)
    } catch (err) {
      message.error(usersApi.extractApiErrorDetail((err as ApiError)?.response?.data) || t('queryMatchFailed'))
    } finally {
      setLoading(false)
    }
  }

  const runDelete = async () => {
    if (!preview) return
    if (!confirmed) { message.warning(t('tickConfirmFirst')); return }
    setRunning(true)
    setProgress({
      visible: true, percent: 0, current: 0, total: preview.matched_count, deleted: 0,
      errorCount: 0, errors: [], message: t('startDeleteCount', { count: preview.matched_count }), done: false,
    })
    try {
      await usersApi.bulkDeleteUsersStream(preview.pattern, (event: BulkDeleteProgressEvent) => {
        if (event.type === 'start') {
          setProgress(prev => ({ ...prev, total: event.total || 0, message: t('prepareDeleteCount', { count: event.total }) }))
        } else if (event.type === 'progress') {
          setProgress(prev => ({
            ...prev, percent: event.percent || 0, current: event.current || 0, total: event.total || 0,
            deleted: event.deleted || 0, errorCount: event.error_count || 0,
            message: t('deletingProgress', { current: event.current, total: event.total }),
          }))
        } else if (event.type === 'done') {
          setProgress(prev => ({
            ...prev, percent: 100, current: prev.total, deleted: event.deleted || 0,
            errorCount: event.error_count || 0, errors: event.errors || [],
            message: event.message || t('batchDeleteDone'), done: true,
          }))
          if ((event.deleted || 0) > 0) onDeleted()
        }
      }, preview.match_mode, true)
    } catch (err) {
      setProgress(prev => ({ ...prev, message: err instanceof Error ? err.message : t('batchDeleteFailed'), done: true }))
    } finally {
      setRunning(false)
    }
  }

  const finish = () => { setProgress(p => ({ ...p, visible: false })); setPreview(null); onClose() }

  return (
    <>
      <Modal
        title={t('bulkDelete')}
        open={open && !progress.visible}
        onCancel={onClose}
        width={600}
        mask={{ closable: false }}
        footer={preview
          ? [
            <Button key="back" onClick={() => { setPreview(null); setConfirmed(false) }}>{t('cancel')}</Button>,
            <Button key="ok" danger disabled={!confirmed} loading={running} onClick={runDelete}>
              {t('confirmDeleteBtn')}
            </Button>,
          ]
          : [
            <Button key="cancel" onClick={onClose}>{t('cancel')}</Button>,
            <Button key="preview" danger icon={<WarningOutlined />} loading={loading} onClick={openPreview}>
              {t('bulkDelete')}
            </Button>,
          ]}
      >
        {!preview
          ? (
            <Space orientation="vertical" style={{ width: '100%' }} size="middle">
              <Space wrap>
                <Select value={matchMode} onChange={(v: BulkMatchMode) => setMatchMode(v)} style={{ width: 120 }}
                  options={[
                    { value: 'prefix', label: t('matchPrefix') },
                    { value: 'contains', label: t('matchContains') },
                    { value: 'exact', label: t('matchExact') },
                  ]} />
                <Input placeholder={t('enterPattern')} value={pattern} style={{ width: 240 }}
                  onChange={e => setPattern(e.target.value)} onPressEnter={openPreview} allowClear />
              </Space>
              <Typography.Text type="secondary">{t('batchDeleteHint')}</Typography.Text>
            </Space>
          )
          : (
            <Space orientation="vertical" style={{ width: '100%' }} size="middle">
              <Alert type="error" showIcon
                title={t('deleteWarnCount', { count: preview.matched_count })}
                description={preview.message} />
              {preview.preview.length > 0 && (
                <div>
                  <Typography.Text strong>{t('matchPreviewHead', { count: preview.preview.length })}</Typography.Text>
                  <div style={{ marginTop: 6 }}>
                    {preview.preview.map(u => <Tag key={u} color="red">{u}</Tag>)}
                  </div>
                  {preview.matched_count > preview.preview.length && (
                    <Typography.Text type="secondary">
                      {t('moreMatched', { count: preview.matched_count - preview.preview.length })}
                    </Typography.Text>
                  )}
                </div>
              )}
              {preview.skipped_admin_count > 0 && (
                <Typography.Text type="warning">{t('skippedAdmins', { count: preview.skipped_admin_count })}</Typography.Text>
              )}
              <Checkbox checked={confirmed} onChange={e => setConfirmed(e.target.checked)}>
                {t('iConfirmDelete', { count: preview.matched_count })}
              </Checkbox>
            </Space>
          )}
      </Modal>

      <Modal
        title={t('bulkDelete')}
        open={progress.visible}
        footer={progress.done ? <Button type="primary" onClick={finish}>{t('confirm')}</Button> : null}
        closable={progress.done}
        mask={{ closable: progress.done }}
        onCancel={finish}
      >
        <Space orientation="vertical" style={{ width: '100%' }} size="middle">
          <Progress percent={progress.percent}
            status={progress.done ? (progress.errorCount > 0 ? 'exception' : 'success') : 'active'} />
          <Typography.Text>{progress.message}</Typography.Text>
          {progress.total > 0 && (
            <Typography.Text type="secondary">
              {t('processed')} {progress.current} / {progress.total}
              ｜ {t('success')} {progress.deleted}
              ｜ {t('failed')} {progress.errorCount}
            </Typography.Text>
          )}
          {progress.errors.length > 0 && (
            <div style={{
              maxHeight: 200, overflow: 'auto', background: 'var(--bg-error-soft, rgba(255,77,79,.08))',
              border: '1px solid var(--error-color, #ff4d4f)', borderRadius: 6, padding: '8px 12px',
            }}>
              <Typography.Text type="danger" strong>{t('errorDetails')}:</Typography.Text>
              {progress.errors.map((err, i) => (
                <Typography.Text key={i} type="danger" style={{ display: 'block', fontSize: 12, lineHeight: 1.8 }}>{err}</Typography.Text>
              ))}
            </div>
          )}
        </Space>
      </Modal>
    </>
  )
}

// ── 批量升/降年级 ──────────────────────────────────────────

interface PromoteProps { open: boolean; onClose: () => void; isAdmin: boolean; onDone: () => void }

const DEFAULT_PROMOTE_OPTS = {
  sync_scores: true, sync_rollcall: true, sync_activities: false,
  sync_teacher_scope: true, match_class: true, auto_create_classes: true,
  allow_repeat_this_year: false,
}

/** 预检告警分级展示：blocking 必须先处理，warn 需知悉，info 只说明 */
const WarningList: React.FC<{ items: PromotionWarning[]; kind: PromotionWarning['level'] }> =
  ({ items, kind }) => {
    const { t } = useTranslation('system')
    if (!items.length) return null
    const map = {
      blocking: { type: 'error' as const, title: t('promoteBlockingTitle') },
      warn: { type: 'warning' as const, title: t('promoteWarnTitle') },
      info: { type: 'info' as const, title: t('promoteInfoTitle') },
    }[kind]
    return (
      <Alert type={map.type} showIcon title={map.title} style={{ marginBottom: 8 }}
        description={(
          <ul style={{ margin: 0, paddingLeft: 18, lineHeight: 1.9 }}>
            {items.map(w => <li key={w.code + w.text}>{w.text}</li>)}
          </ul>
        )} />
    )
  }

/** 学年是状态量：升年级执行一次 +1，回滚退回。这里只纠状态，不搬学生。 */
const SchoolYearFixButton: React.FC<{ onSaved: () => void }> = ({ onSaved }) => {
  const { t } = useTranslation('system')
  const [open, setOpen] = useState(false)
  const [busy, setBusy] = useState(false)
  const [year, setYear] = useState<number | null>(null)

  const save = async () => {
    if (!year) return
    setBusy(true)
    try {
      const res = await usersApi.setSchoolYearState(year)
      message.success(res.message || t('sySaved'))
      setOpen(false)
      onSaved()
    } catch (err) {
      message.error(detailOf(err, t('sySaveFailed')))
    } finally {
      setBusy(false)
    }
  }

  return (
    <Popover
      open={open}
      trigger="click"
      placement="rightTop"
      onOpenChange={(v) => { setOpen(v); if (v && year == null) setYear(new Date().getFullYear()) }}
      title={t('syFixTitle')}
      content={(
        <div style={{ width: 320 }}>
          <Typography.Paragraph type="secondary" style={{ fontSize: 12, marginBottom: 8 }}>
            {t('syFixDesc')}
          </Typography.Paragraph>
          <Space>
            <InputNumber size="small" min={1990} max={2999} value={year}
              onChange={(v) => setYear(typeof v === 'number' ? v : null)}
              style={{ width: 150 }} addonBefore={t('syStartYear')} />
            <Button size="small" type="primary" loading={busy} onClick={() => void save()}>
              {t('sySaveBtn')}
            </Button>
          </Space>
        </div>
      )}
    >
      <Button size="small" type="link" style={{ padding: 0, height: 20 }}>{t('syFixBtn')}</Button>
    </Popover>
  )
}


export const PromoteGradesModal: React.FC<PromoteProps> = ({ open, onClose, isAdmin, onDone }) => {
  const { t } = useTranslation('system')
  const [preview, setPreview] = useState<GradePromotionPreview | null>(null)
  const [runs, setRuns] = useState<usersApi.PromotionRun[]>([])
  const [loading, setLoading] = useState(false)
  const [executing, setExecuting] = useState<'up' | 'down' | null>(null)
  const [rollingBack, setRollingBack] = useState<number | null>(null)
  const [result, setResult] = useState<GradePromotionResult | null>(null)
  const [opts, setOpts] = useState({ ...DEFAULT_PROMOTE_OPTS })
  const [refreshedAt, setRefreshedAt] = useState('')

  /** fromClick：管理员主动点的「预览升年级」要给可见反馈（此前点了毫无动静） */
  const loadPreview = async (fromClick = false) => {
    setLoading(true)
    try {
      const [p, r] = await Promise.all([
        usersApi.previewPromoteGrades('up'), usersApi.listPromotionRuns(10),
      ])
      setPreview(p)
      setRuns(r)
      const stamp = new Date().toLocaleTimeString('zh-CN', { hour12: false })
      setRefreshedAt(stamp)
      if (fromClick) message.success(t('promotePreviewReady', { time: stamp }))
    } catch (err) {
      message.error(detailOf(err, t('promotePreviewFailed')))
    } finally {
      setLoading(false)
    }
  }

  useEffect(() => {
    if (open && isAdmin) void loadPreview()
  }, [open, isAdmin])  // eslint-disable-line react-hooks/exhaustive-deps

  const warnings = preview?.warnings ?? []
  const blockers = warnings.filter(w => w.level === 'blocking')
  // 拦下判据按方向分开：升年级的「时机未到」不该把「反向降级」一起禁掉
  const missingBlock = (preview?.missing_classes?.length ?? 0) > 0 && !opts.auto_create_classes
  const upBlocked = !opts.allow_repeat_this_year
    && (preview?.up_blocked ?? preview?.already_run_this_year ?? false)
  const downBlocked = !opts.allow_repeat_this_year
    && (preview?.down_blocked ?? preview?.demote_unneeded ?? false)
  const canRunUp = !!preview && !upBlocked && !missingBlock
  const canRunDown = !!preview && !downBlocked && !missingBlock
  // 文案取后端给的那一串，保证告警里写的和界面上是同一个名字
  const forceHint = preview?.force_continue_hint || t('optAllowRepeat')

  const setOpt = (k: keyof typeof DEFAULT_PROMOTE_OPTS, v: boolean) =>
    setOpts(prev => ({ ...prev, [k]: v }))

  const doRun = async (direction: 'up' | 'down') => {
    setExecuting(direction)
    setResult(null)
    try {
      const res = direction === 'up'
        ? await usersApi.executePromoteGrades({ ...opts, confirm: true })
        : await usersApi.reversePromoteGrades({ ...opts, confirm: true })
      setResult(res)
      if (res.success) {
        message.success(direction === 'up' ? t('promoteExecSuccess') : t('demoteSuccess'))
        onDone()
      } else {
        message.error(res.errors?.[0] || t('promoteExecFailed'))
      }
      await loadPreview()
    } catch (err) {
      message.error(detailOf(err, direction === 'up' ? t('promoteExecFailed') : t('demoteFailed')))
    } finally {
      setExecuting(null)
    }
  }

  const confirmRun = (direction: 'up' | 'down') => {
    const moveDesc = preview?.grade_details?.filter(g => g.next_grade)
      .map(g => `${g.grade}→${g.next_grade}`).join('，') || t('autoUpgradeByStage')
    const gradDesc = preview?.grade_details?.filter(g => !g.next_grade && g.count > 0)
      .map(g => t('gradeCountItem', { grade: g.grade, count: g.count })).join('、')
    const createDesc = (preview?.classes_to_create ?? [])
      .map(c => t('promoteCreateClassItem', { grade: c.grade, name: c.name, count: c.students })).join('、')
    const rows = Object.entries(preview?.data_rows ?? {}).map(
      ([tb, n]) => t('promoteDataRowItem', { table: tb, n }))
    if (preview?.teacher_rows) rows.push(t('promoteTeacherRowsItem', { n: preview.teacher_rows }))

    modalApi.confirm({
      title: direction === 'up' ? t('confirmBatchUpgradeTitle') : t('confirmBatchDemoteTitle'),
      icon: <WarningOutlined />,
      width: 560,
      content: (
        <div>
          <p style={{ marginBottom: 10 }}>{direction === 'up' ? t('promoteIntro') : t('demoteIntro')}</p>
          <ul style={{ paddingLeft: 20, lineHeight: 2, margin: 0 }}>
            <li>{direction === 'up'
              ? t('promoteStudentsLine', { desc: moveDesc })
              : t('demoteStudentsLine', { desc: moveDesc })}</li>
            {direction === 'up' && gradDesc && <li>{t('promoteGraduateLine', { desc: gradDesc })}</li>}
            {direction === 'down' && <li>{t('demoteRestoreLine')}</li>}
            {createDesc && <li>{t('promoteWillCreateLine', { desc: createDesc })}</li>}
            {rows.length > 0 && <li>{t('promoteDataRowsLine', { desc: rows.join('、') })}</li>}
            <li>{t('promoteRunRecordLine')}</li>
          </ul>
          <p style={{ color: 'var(--warning-color, #faad14)', marginTop: 10 }}>
            {direction === 'up' ? t('promoteStepHint') : t('demoteStepHint')}
          </p>
        </div>
      ),
      okText: direction === 'up' ? t('confirmExecute') : t('confirmDemote'),
      okType: 'danger',
      cancelText: t('cancel'),
      onOk: () => void doRun(direction),
    })
  }

  const doRollback = async (runId: number) => {
    setRollingBack(runId)
    try {
      const res = await usersApi.rollbackPromotionRun(runId)
      message.success(res.message || t('promoteRollbackDone'))
      setResult(null)
      await loadPreview()
      onDone()
    } catch (err) {
      message.error(detailOf(err, t('promoteRollbackFailed')))
    } finally {
      setRollingBack(null)
    }
  }

  const optionRows: Array<{ key: keyof typeof DEFAULT_PROMOTE_OPTS; label: string; danger?: boolean }> = [
    { key: 'sync_teacher_scope', label: t('optSyncTeacher') },
    { key: 'auto_create_classes', label: t('optAutoCreate') },
    { key: 'match_class', label: t('optMatchClass') },
    { key: 'sync_scores', label: t('optSyncScores') },
    { key: 'sync_rollcall', label: t('optSyncRollcall') },
    { key: 'sync_activities', label: t('optSyncActivities') },
  ]

  return (
    <Modal
      title={<span><RiseOutlined /> {t('batchUpgradeTitle')}</span>}
      open={open}
      onCancel={onClose}
      width={760}
      styles={{ body: { maxHeight: 'calc(100vh - 200px)', overflowY: 'auto' } }}
      footer={<Button onClick={onClose}>{t('cancel')}</Button>}
    >
      {!isAdmin
        ? <Typography.Text type="secondary">{t('promoteAdminOnly')}</Typography.Text>
        : (
          <Space orientation="vertical" style={{ width: '100%' }} size="small">
            <Typography.Text type="secondary">
              {t('upgradePathHint')}{t('gradRetainHint')}
            </Typography.Text>

            {preview && (
              <Space wrap size={6} style={{ fontSize: 12 }}>
                <Tag color="blue">{t('syDataLabel')}: {preview.school_year_label || preview.school_year || '-'}</Tag>
                <Tag color={preview.data_school_year !== preview.target_school_year ? 'processing' : 'default'}>
                  {t('syTargetLabel')}: {preview.target_school_year_label || '-'}
                </Tag>
                <Tag color="orange">{t('syGraduationLabel')}: {preview.graduation_year || '-'} 届</Tag>
                <SchoolYearFixButton onSaved={() => void loadPreview()} />
              </Space>
            )}
            {preview && (
              <Typography.Text type="secondary" style={{ fontSize: 12 }}>
                {t('totalStudentsN', { count: preview.total_students ?? 0 })}
                {!!preview.archived_students && ` ｜ ${t('promoteArchivedSkip', { n: preview.archived_students })}`}
                {' ｜ '}
                {t('syExplain')}
              </Typography.Text>
            )}

            <Space>
              <Button icon={<ReloadOutlined />} onClick={() => void loadPreview(true)} loading={loading}>
                {t('previewUpgrade')}
              </Button>
              {refreshedAt && (
                <Typography.Text type="secondary" style={{ fontSize: 12 }}>
                  {t('promoteRefreshedAt', { time: refreshedAt })}
                </Typography.Text>
              )}
              {preview?.last_run && (
                <Typography.Text type={preview.already_run_this_year ? 'warning' : 'secondary'}
                  style={{ fontSize: 12 }}>
                  {t('promoteLastRunLine', {
                    id: preview.last_run.id, time: preview.last_run.created_at,
                    who: preview.last_run.operator_username, n: preview.last_run.students_affected,
                  })}
                </Typography.Text>
              )}
            </Space>

            {preview && (
              <>
                <WarningList items={blockers} kind="blocking" />
                <WarningList items={warnings.filter(w => w.level === 'warn')} kind="warn" />
                <WarningList items={warnings.filter(w => w.level === 'info')} kind="info" />

                <Table
                  dataSource={preview.grade_details}
                  columns={[
                    { title: t('curGrade'), dataIndex: 'grade', key: 'grade', width: 90 },
                    { title: t('headcount'), dataIndex: 'count', key: 'count', width: 60 },
                    {
                      title: t('nextGrade'), dataIndex: 'next_grade', key: 'next_grade', width: 110,
                      render: (val: string | null) => val
                        ? <Tag color="blue">{val}</Tag>
                        : <Tag color="orange">{t('graduateTag')}</Tag>,
                    },
                    {
                      title: t('classCol'), dataIndex: 'classes', key: 'classes',
                      render: (val: string[]) => val?.length ? val.join('、') : '-',
                    },
                  ]}
                  rowKey="grade" size="small" pagination={false} style={{ marginTop: 4 }}
                />

                <div style={{ marginTop: 10 }}>
                  <Typography.Text strong style={{ fontSize: 13 }}>{t('promoteOptionTitle')}</Typography.Text>
                  <div style={{ marginTop: 6 }}>
                    {optionRows.map(o => (
                      <Checkbox key={o.key} checked={opts[o.key]} style={{ marginRight: 14 }}
                        onChange={e => setOpt(o.key, e.target.checked)}>
                        {o.label}
                      </Checkbox>
                    ))}
                    {/* 显示条件用「事实」而不是「已拦下」：勾上后 upBlocked 会变 false，
                        用拦下值会让勾选框自己消失，管理员反而取消不了 */}
                    {(preview.up_blocked || preview.down_blocked || !!preview.last_run) && (
                      <Checkbox checked={opts.allow_repeat_this_year}
                        onChange={e => setOpt('allow_repeat_this_year', e.target.checked)}>
                        <Typography.Text type="danger">{forceHint}</Typography.Text>
                      </Checkbox>
                    )}
                  </div>
                </div>

                <Space wrap style={{ marginTop: 8 }}>
                  <Tooltip title={canRunUp ? '' : t('promoteBlockedTooltip')}>
                    <Button type="primary" icon={<RiseOutlined />} loading={executing === 'up'}
                      disabled={!canRunUp} onClick={() => confirmRun('up')}>
                      {t('executeUpgrade')}
                    </Button>
                  </Tooltip>
                  <Tooltip title={canRunDown ? '' : t('promoteBlockedDownTooltip')}>
                    <Button icon={<RollbackOutlined />} loading={executing === 'down'}
                      disabled={!canRunDown} onClick={() => confirmRun('down')}>
                      {t('reverseDemote')}
                    </Button>
                  </Tooltip>
                  <Typography.Text type="secondary" style={{ fontSize: 12 }}>
                    {t('promoteReversibleHint')}
                  </Typography.Text>
                </Space>
              </>
            )}

            {result && (
              <Card size="small" type="inner" style={{ marginTop: 12 }}
                title={(
                  <span>
                    {result.success
                      ? <CheckCircleOutlined style={{ color: 'var(--success-color)' }} />
                      : <CloseCircleOutlined style={{ color: 'var(--error-color)' }} />}
                    {' '}{t('execResult')}
                    {!!result.run_id && <Tag style={{ marginLeft: 8 }}>#{result.run_id}</Tag>}
                  </span>
                )}>
                <Space orientation="vertical">
                  {!result.success && result.errors?.map((e, i) => (
                    <Typography.Text key={i} type="danger" style={{ fontSize: 12 }}>{e}</Typography.Text>
                  ))}
                  {result.success && (
                    <>
                      <Typography.Text>
                        {result.direction === 'up' ? t('upgradedLabel') : t('demotedLabel')}{t('studentsColon')}
                        {Object.entries(result.promoted).map(([g, c]) => t('gradeMoveSummary', { from: g, to: c })).join('、') || '-'}
                      </Typography.Text>
                      {Object.keys(result.not_moved).length > 0 && (
                        <Typography.Text>
                          {result.direction === 'up' ? t('graduatedLabel') : t('lowestGradeLabel')}
                          {Object.entries(result.not_moved).map(([g, c]) => t('gradeCountPlain', { grade: g, count: c })).join('、')}
                        </Typography.Text>
                      )}
                      {!!result.graduated && Object.keys(result.graduated).length > 0 && (
                        <Typography.Text>
                          {t('graduatedArchiveLabel')}
                          {Object.entries(result.graduated).map(([g, c]) => t('gradeCountPlain', { grade: g, count: c })).join('、')}
                          {result.graduation_year ? ` ｜ ${t('promoteGraduationTag', { year: result.graduation_year })}` : ''}
                        </Typography.Text>
                      )}
                      {!!result.classes_created && (
                        <Typography.Text>{t('promoteClassesCreated', { n: result.classes_created })}</Typography.Text>
                      )}
                      {!!result.unmatched_class && (
                        <Typography.Text type="warning">{t('unmatchedClassHint', { n: result.unmatched_class })}</Typography.Text>
                      )}
                      {!!result.restored && (
                        <Typography.Text>{t('restoredLabel', { n: result.restored })}
                          {result.restore_mode === 'legacy_all' ? `（${t('promoteRestoreLegacyMode')}）` : ''}</Typography.Text>
                      )}
                      {!!result.teacher_assignments_moved && (
                        <Typography.Text>
                          {t('promoteTeacherMoved', { n: result.teacher_assignments_moved })}
                          {!!result.teacher_assignments_merged
                            && `，${t('promoteTeacherMerged', { n: result.teacher_assignments_merged })}`}
                        </Typography.Text>
                      )}
                      {result.skipped && result.skipped.length > 0 && (
                        <Typography.Text type="warning">{t('promoteSkippedNoGrade', { count: result.skipped.length })}</Typography.Text>
                      )}
                      {!!result.data_rows && Object.keys(result.data_rows).length > 0 && (
                        <Typography.Text type="secondary" style={{ fontSize: 12 }}>
                          {t('promoteDataRowsTitle')}
                          {Object.entries(result.data_rows).map(([tb, n]) => t('promoteDataRowItem', { table: tb, n })).join('、')}
                        </Typography.Text>
                      )}
                      {!!result.conflicts?.length && (
                        <Alert type="warning" showIcon title={t('promoteConflictTitle')}
                          description={(
                            <ul style={{ margin: 0, paddingLeft: 18 }}>
                              {result.conflicts.map((c, i) => <li key={i}>{c.text || `${c.table} × ${c.count}`}</li>)}
                            </ul>
                          )} />
                      )}
                    </>
                  )}
                </Space>
              </Card>
            )}

            {runs.length > 0 && (
              <Card size="small" type="inner" style={{ marginTop: 12 }} title={t('promoteRunHistory')}>
                <Table
                  dataSource={runs}
                  rowKey="id"
                  size="small"
                  pagination={false}
                  columns={[
                    { title: '#', dataIndex: 'id', key: 'id', width: 44 },
                    {
                      title: t('promoteRunColDirection'), dataIndex: 'direction', key: 'direction', width: 76,
                      render: (v: string) => <Tag color={v === 'up' ? 'blue' : 'default'}>{v === 'up' ? t('promoteDirectionUp') : t('promoteDirectionDown')}</Tag>,
                    },
                    { title: t('promoteRunColTime'), dataIndex: 'created_at', key: 'created_at', width: 150 },
                    { title: t('promoteRunColOperator'), dataIndex: 'operator_username', key: 'operator', width: 90 },
                    {
                      title: t('promoteRunColSchoolYear'), key: 'sy', width: 118,
                      render: (_: unknown, r: usersApi.PromotionRun) => {
                        const before = r.summary?.school_year_before
                        const after = r.summary?.school_year_after
                        return before && after
                          ? <Typography.Text style={{ fontSize: 12 }}>{before} → {after}</Typography.Text>
                          : <Typography.Text type="secondary" style={{ fontSize: 12 }}>—</Typography.Text>
                      },
                    },
                    {
                      title: t('promoteRunColImpact'), key: 'impact',
                      render: (_: unknown, r: usersApi.PromotionRun) => (
                        <Typography.Text style={{ fontSize: 12 }}>
                          {t('promoteRunImpact', { n: r.students_affected, a: r.archived_students, c: r.classes_created })}
                        </Typography.Text>
                      ),
                    },
                    {
                      title: t('actionsCol'), key: 'act', width: 96,
                      render: (_: unknown, r: usersApi.PromotionRun) => r.rolled_back_at
                        ? <Tag>{t('promoteRunRolledBack')}</Tag>
                        : (
                          <Popconfirm
                            title={t('promoteRollbackConfirm', { id: r.id })}
                            description={t('promoteRollbackDesc')}
                            okText={t('confirm')} cancelText={t('cancel')}
                            onConfirm={() => void doRollback(r.id)}
                          >
                            <Button danger size="small" type="link" style={{ padding: 0 }}
                              loading={rollingBack === r.id}>{t('promoteRollback')}</Button>
                          </Popconfirm>
                        ),
                    },
                  ]}
                />
              </Card>
            )}
          </Space>
        )}
    </Modal>
  )
}
// ── 班级维护（保持原页签，仅管理员） ─────────────────────────

export const ClassMgmtPanel: React.FC = () => {
  const { t } = useTranslation('system')
  const [rows, setRows] = useState<usersApi.ClassMgmtRow[]>([])
  const [loading, setLoading] = useState(false)
  const [onlyEmpty, setOnlyEmpty] = useState(true)
  const [busyId, setBusyId] = useState<number | null>(null)

  const load = async () => {
    setLoading(true)
    try {
      setRows(await usersApi.listClassMgmt())
    } catch (err) {
      message.error(detailOf(err, String(err)))
    } finally {
      setLoading(false)
    }
  }
  useEffect(() => { void load() }, [])

  const handleDelete = async (row: usersApi.ClassMgmtRow) => {
    setBusyId(row.class_id)
    try {
      message.success(await usersApi.deleteClassMgmt(row.class_id))
      await load()
    } catch (err) {
      message.error(detailOf(err, String(err)))
    } finally {
      setBusyId(null)
    }
  }

  const shown = onlyEmpty ? rows.filter(r => r.students === 0) : rows
  const deleteReason = (r: usersApi.ClassMgmtRow): string =>
    r.students > 0 ? t('cmReasonStudents', { count: r.students })
      : r.teachers > 0 ? t('cmReasonTeachers', { count: r.teachers })
        : ''
  const columns = [
    { title: t('cmGrade'), dataIndex: 'grade_name', key: 'grade', width: 100 },
    { title: t('cmClass'), dataIndex: 'display_name', key: 'class', width: 180 },
    {
      title: t('cmCohort'), dataIndex: 'cohort_label', key: 'cohort', width: 130,
      render: (v: string) => v
        ? <Tag color="purple">{v}</Tag>
        : <span style={{ color: 'var(--text-tertiary)' }}>—</span>,
    },
    { title: t('cmStudents'), dataIndex: 'students', key: 'students', width: 100 },
    { title: t('cmTeachers'), dataIndex: 'teachers', key: 'teachers', width: 90 },
    {
      title: t('cmStatusCol'), key: 'state', width: 150,
      render: (_: unknown, r: usersApi.ClassMgmtRow) =>
        r.deletable
          ? <Tag color="warning">{t('cmEmpty')}</Tag>
          : r.students === 0
            ? <Tag color="processing">{t('cmNoStudentHasTeacher')}</Tag>
            : <Tag>{t('cmInUse')}</Tag>,
    },
    {
      title: t('actionsCol'), key: 'act', width: 90,
      render: (_: unknown, r: usersApi.ClassMgmtRow) => {
        const reason = deleteReason(r)
        const btn = (
          <Popconfirm
            title={t('cmDeleteConfirm', { name: r.display_name })}
            okText={t('confirm')} cancelText={t('cancel')}
            onConfirm={() => void handleDelete(r)}
          >
            <Button danger size="small" type="link" disabled={!r.deletable} loading={busyId === r.class_id}
              style={{ padding: 0 }}>{t('cmDelete')}</Button>
          </Popconfirm>
        )
        return reason ? <Tooltip title={reason}><span>{btn}</span></Tooltip> : btn
      },
    },
  ]

  return (
    <Space orientation="vertical" style={{ width: '100%' }}>
      <Space wrap>
        <Button icon={<ReloadOutlined />} onClick={() => void load()} loading={loading}>{t('cmRefresh')}</Button>
        <Checkbox checked={onlyEmpty} onChange={e => setOnlyEmpty(e.target.checked)}>{t('cmOnlyEmpty')}</Checkbox>
        <Popover
          trigger="click" placement="rightTop"
          title={t('cmHelpTitle')}
          content={(
            <div style={{ maxWidth: 380 }}>
              <Typography.Paragraph style={{ marginBottom: 8 }}>{t('cmHint')}</Typography.Paragraph>
              <Typography.Paragraph style={{ marginBottom: 0 }}>{t('cmHintDetail')}</Typography.Paragraph>
            </div>
          )}
        >
          <Button type="link" size="small" icon={<QuestionCircleOutlined />}>{t('cmHelp')}</Button>
        </Popover>
      </Space>
      <Table dataSource={shown} columns={columns} rowKey="class_id" size="small"
        loading={loading} pagination={{ pageSize: 30 }} />
    </Space>
  )
}
