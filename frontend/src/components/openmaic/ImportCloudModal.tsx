/** 互动课堂 · 导入云端已生成的课程。
 *  老师常常直接在 open.maic.chat 的 workspace 里做课（本账号下 28 节，其中 24 节本地没有记录），
 *  这些课在 SmartKBS 里看不见、也共享不到学生端。云端 /api/stages 能列出它们，
 *  于是导入 = 本地登记一行 + 立刻回收正文，之后与本页生成的课堂同权同能。 */
import { useCallback, useEffect, useMemo, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { Alert, Button, Empty, Input, Modal, Space, Tag, Tooltip, Typography } from 'antd'
import { ExportOutlined, ImportOutlined, ReloadOutlined, SearchOutlined } from '@ant-design/icons'
import { message } from '../../utils/feedback'
import { openmaicApi } from '../../api/openmaic'
import type { OpenmaicClassroom, OpenmaicCloudStage } from '../../api/openmaic'

const { Paragraph, Text } = Typography

export interface Props {
  open: boolean
  onClose: () => void
  onImported: (row: OpenmaicClassroom) => void
}

const fmtDay = (ms?: number) => (ms ? new Date(ms).toLocaleDateString('zh-CN') : '-')

export default function ImportCloudModal({ open, onClose, onImported }: Props) {
  const { t } = useTranslation('openmaic')
  const [rows, setRows] = useState<OpenmaicCloudStage[]>([])
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState('')
  const [kw, setKw] = useState('')
  const [busy, setBusy] = useState('')

  const load = useCallback(async () => {
    setLoading(true)
    setError('')
    try {
      const r = await openmaicApi.cloudStages()
      setRows(r.stages || [])
    } catch (e: any) {
      setError(String(e?.response?.data?.detail || e?.message || t('impFail', '读取云端课程列表失败')))
    } finally { setLoading(false) }
  }, [t])

  useEffect(() => { if (open) load() }, [open, load])

  const shown = useMemo(() => {
    const k = kw.trim().toLowerCase()
    return k ? rows.filter(r => r.name.toLowerCase().includes(k) || r.stage_id.toLowerCase().includes(k)) : rows
  }, [rows, kw])

  const doImport = async (s: OpenmaicCloudStage) => {
    setBusy(s.stage_id)
    try {
      const r = await openmaicApi.importStage(s.stage_id)
      if (r.status === 'already') {
        message.info(t('impAlready', '这门课之前已导入，列表里已有一条'))
        onImported(r.classroom)
      } else {
        message.success(r.message || t('impDone', '已导入，正文也回收好了'))
        onImported(r.classroom)
      }
      setRows(prev => prev.map(x => (x.stage_id === s.stage_id
        ? { ...x, imported: true, row_id: r.classroom.id } : x)))
    } catch (e: any) {
      message.error(String(e?.response?.data?.detail || e?.message || t('impFailBtn', '导入失败')))
    } finally { setBusy('') }
  }

  return (
    <Modal open={open} onCancel={onClose} title={t('impTitle', '导入云端已生成的课程')} width={680}
      footer={[
        <Button key="r" icon={<ReloadOutlined />} onClick={load} loading={loading}>{t('impReload', '重新读取')}</Button>,
        <Button key="c" onClick={onClose}>{t('cancel', '取消')}</Button>,
      ]}
    >
      <Space direction="vertical" size={8} style={{ width: '100%' }}>
        <Alert type="info" showIcon
          message={t('impNote', '只登记课程与回收正文，不消耗每日生成额度；导入后与本页生成的课堂一样可打开、存档、导出、共享给学生。')} />
        {error && <Alert type="error" showIcon message={error} />}
        <Input prefix={<SearchOutlined />} allowClear value={kw} onChange={e => setKw(e.target.value)}
          placeholder={t('impSearch', '按课程名或课程号筛选（云端共 {{n}} 节）', { n: rows.length })} />

        <div style={{ maxHeight: '46vh', overflow: 'auto' }}>
          {!shown.length && !loading && (
            <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description={t('impEmpty', '没有可导入的云端课程')} />
          )}
          {shown.map(s => (
            <div key={s.stage_id} style={{
              display: 'flex', alignItems: 'flex-start', gap: 10, padding: '8px 2px',
              borderBottom: '1px solid rgba(0,0,0,.06)',
            }}>
              <div style={{ flex: 1, minWidth: 0 }}>
                <Paragraph style={{ fontSize: 13, marginBottom: 2 }}
                  ellipsis={{ rows: 2, tooltip: s.name || s.stage_id }}>
                  {s.name || s.stage_id}
                </Paragraph>
                <Space size={6} wrap style={{ marginTop: 2 }}>
                  <Text type="secondary" style={{ fontSize: 12 }}>{t('impScenes', '{{n}} 个场景', { n: s.scene_count })}</Text>
                  <Text type="secondary" style={{ fontSize: 12 }}>{t('impUpdated', '更新于')} {fmtDay(s.updated_at)}</Text>
                  <Text type="secondary" style={{ fontSize: 12 }}>{s.stage_id}</Text>
                  {s.imported && s.owner_name && (
                    <Text type="secondary" style={{ fontSize: 12 }}>{t('impOwnerLocal', '本地属主')}：{s.owner_name}</Text>
                  )}
                  {!s.is_owner && <Tag color="orange">{t('impNotMine', '非本账号创建')}</Tag>}
                </Space>
              </div>
              <Space size={4}>
                {s.imported
                  ? <Tag color="green">{t('impDoneTag', '已导入')}</Tag>
                  : (
                    <Button size="small" type="primary" ghost icon={<ImportOutlined />}
                      loading={busy === s.stage_id} onClick={() => doImport(s)}>
                      {t('impBtn', '导入')}
                    </Button>
                  )}
                <Tooltip title={t('impOpenCloud', '在云端打开')}>
                  <Button size="small" type="text" icon={<ExportOutlined />}
                    onClick={() => window.open(s.source_url, '_blank')} aria-label={t('impOpenCloud', '在云端打开')} />
                </Tooltip>
              </Space>
            </div>
          ))}
        </div>

      </Space>
    </Modal>
  )
}