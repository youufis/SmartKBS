/** 互动课堂 · OpenMAIC 云引擎（教师端分区；插件默认关闭，未启用时引导管理员配置） */
import { useCallback, useEffect, useRef, useState } from 'react'
import { useTranslation } from 'react-i18next'
import {
  Alert, Button, Card, Collapse, Drawer, Empty, Input, InputNumber, Modal, Progress,
  Space, Switch, Tag, Tooltip, Typography,
} from 'antd'
import { message, modalApi } from '../utils/feedback'
import {
  CopyOutlined, DeleteOutlined, ExportOutlined, ReloadOutlined, RobotOutlined,
  ThunderboltOutlined,
} from '@ant-design/icons'
import apiClient from '../api/client'
import { openmaicApi } from '../api/openmaic'
import type { OpenmaicClassroom, OpenmaicStatus } from '../api/openmaic'

const { Paragraph, Text } = Typography

/** 需求模板：点一下填入骨架，老师改知识点即可（降低"对着空框不知写啥"的门槛） */
const TEMPLATES = [
  { key: 'new', suffix: '为{年级}学生制作一节《{知识点}》互动新授课：{N}个场景，讲透概念+例题，含1道随堂判断题' },
  { key: 'exercise', suffix: '为{年级}学生制作一节《{知识点}》习题讲评课：先自测再逐题讲解，错因归类，含变式练习' },
  { key: 'review', suffix: '为{年级}学生制作一节《{单元}》复习整理课：知识导图式串讲，易混点对比，含单元自测' },
  { key: 'lab', suffix: '为{年级}学生制作一节《{实验/主题}》探究实验课：情境导入→方案推演→动手仿真→结论' },
]

const fmtTime = (ms?: number) => (ms ? new Date(ms).toLocaleString('zh-CN', { hour12: false, month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit' }) : '')

const STEP_KEYS: Record<string, string> = {
  queued: 'stepQueued', initializing: 'stepInit', researching: 'stepResearch',
  generating_outlines: 'stepOutline', generating_scenes: 'stepScenes',
  generating_media: 'stepMedia', completed: 'stepDone', failed: 'stepFailed',
}

export default function OpenMaicPage() {
  const { t } = useTranslation('openmaic')
  const [user] = useState(() => {
    try { return JSON.parse(localStorage.getItem('smartkb_user') || '{}') } catch { return {} }
  })
  const amAdmin = user?.role === 'admin' || Number(user?.role) === 0
  const [status, setStatus] = useState<OpenmaicStatus | null>(null)
  const [rows, setRows] = useState<OpenmaicClassroom[]>([])
  const [req, setReq] = useState('')
  const [submitting, setSubmitting] = useState(false)
  const [archiveOpen, setArchiveOpen] = useState<OpenmaicClassroom | null>(null)
  const [archiveJson, setArchiveJson] = useState('')
  // 管理员配置态
  const [enabled, setEnabled] = useState(false)
  const [apiKey, setApiKey] = useState('')
  const [baseUrl, setBaseUrl] = useState('')
  const [dailyLimit, setDailyLimit] = useState(10)
  const [testing, setTesting] = useState(false)
  const [testTag, setTestTag] = useState<{ ok: boolean; msg: string } | null>(null)
  const subsRef = useRef<Record<string, () => void>>({})

  const refresh = useCallback(async () => {
    try {
      const [st, list] = await Promise.all([openmaicApi.getStatus(), openmaicApi.list()])
      setStatus(st)
      setRows(list.classrooms)
      if (amAdmin) {
        // 表单仅在未编辑时同步（掩码回显不覆盖正在输入的新码）
        try {
          const cfg = (await apiClient.get('/api/config')).data?.config || {}
          setEnabled(!!cfg.OPENMAIC_ENABLED)
          setBaseUrl(cfg.OPENMAIC_BASE_URL || 'https://open.maic.chat')
          setDailyLimit(Number(cfg.OPENMAIC_DAILY_LIMIT ?? 10))
          setApiKey(prev => prev || cfg.OPENMAIC_API_KEY || '')
        } catch { /* 配置读取失败不阻塞列表 */ }
      }
    } catch (e: any) {
      const detail = e?.response?.data?.detail
      if (detail && String(detail).includes('权限')) message.warning(String(detail))
    }
  }, [amAdmin])

  useEffect(() => { refresh(); const tm = setInterval(refresh, 8000); return () => clearInterval(tm) }, [refresh])

  // 活跃任务挂 SSE（列表轮询兜底，断流不影响状态更新）
  useEffect(() => {
    const active = rows.filter(r => r.status === 'queued' || r.status === 'running')
    const ids = new Set(active.map(r => r.id))
    Object.keys(subsRef.current).forEach(id => {
      if (!ids.has(id)) { subsRef.current[id]?.(); delete subsRef.current[id] }
    })
    active.forEach(r => {
      if (!subsRef.current[r.id]) {
        subsRef.current[r.id] = openmaicApi.subscribe(r.id, row => {
          setRows(prev => prev.map(x => (x.id === row.id ? { ...x, ...row } : x)))
          if (row.status === 'succeeded' || row.status === 'failed') { delete subsRef.current[row.id] }
        })
      }
    })
    return () => { subsRef.current = {}; Object.values(subsRef.current).forEach(f => f()) }
  }, [rows.map(r => r.id + r.status).join('|')])

  const submit = async () => {
    const text = req.trim()
    if (text.length < 4) { message.warning(t('needLonger', '请至少写 4 个字：讲什么、给谁上、讲到什么程度')); return }
    setSubmitting(true)
    try {
      const row = await openmaicApi.create(text)
      setRows(prev => [row, ...prev])
      setReq('')
      message.success(t('queuedToast', '已排队，云端开始生成后会分步推进（约 5~15 分钟）'))
    } catch (e: any) {
      message.error(e?.response?.data?.detail || t('submitFail', '提交失败'))
    } finally { setSubmitting(false) }
  }

  const saveConfig = async (patch: Record<string, unknown>) => {
    try {
      await apiClient.put('/api/config', { config: patch })
      message.success(t('saved', '已保存'))
      refresh()
    } catch (e: any) {
      message.error(e?.response?.data?.detail || t('saveFail', '保存失败'))
    }
  }

  const testConn = async () => {
    setTesting(true); setTestTag(null)
    try {
      const r = await openmaicApi.testConnection(apiKey.startsWith('****') ? '' : apiKey)
      setTestTag({ ok: r.ok, msg: r.message + (r.trimmed_hint ? `（${r.trimmed_hint}）` : '') })
    } catch (e: any) {
      setTestTag({ ok: false, msg: e?.response?.data?.detail || t('testFail', '测试失败') })
    } finally { setTesting(false) }
  }

  const showArchive = async (row: OpenmaicClassroom) => {
    setArchiveOpen(row); setArchiveJson(t('loading', '加载中…'))
    try {
      const a = await openmaicApi.archive(row.id)
      setArchiveJson(JSON.stringify(a, null, 1))
    } catch (e: any) {
      // 未归档 → 直接触发一次回收再读
      try {
        await openmaicApi.runArchive(row.id)
        setArchiveJson(JSON.stringify(await openmaicApi.archive(row.id), null, 1))
      } catch (e2: any) {
        setArchiveJson(String(e2?.response?.data?.detail || e?.message || e2?.message))
      }
    }
  }

  const statusPill = () => {
    if (!status) return <Tag>{t('loading', '加载中…')}</Tag>
    if (!status.enabled) return <Tag color="default">{t('off', '未启用')}</Tag>
    if (!status.configured) return <Tag color="orange">{t('noKey', '未填访问码')}</Tag>
    if (status.reachable === false) return <Tag color="red">{status.probe_error?.message || t('unreachable', '云端不可达')}</Tag>
    return <Tag color="green">{t('ready', '就绪')}</Tag>
  }

  const activeCount = rows.filter(r => r.status === 'queued' || r.status === 'running').length

  return (
    <div style={{ padding: 16 }}>
      <Space align="center" style={{ marginBottom: 12 }}>
        <RobotOutlined style={{ fontSize: 20, color: '#1677ff' }} />
        <Text strong style={{ fontSize: 18 }}>{t('title', '互动课堂')}</Text>
        {statusPill()}
        {status?.enabled && (
          <Tooltip title={t('quotaTip', 'OpenMAIC 云端按访问码限额，每日重置')}>
            <Tag>{t('quota', '今日 {{used}}/{{limit}}', { used: status.today_used, limit: status.today_limit })}</Tag>
          </Tooltip>
        )}
        <Button size="small" icon={<ReloadOutlined />} onClick={refresh}>{t('refresh', '刷新')}</Button>
      </Space>

      {!status?.enabled && (
        <Alert type="info" showIcon style={{ marginBottom: 12 }}
          message={amAdmin ? t('offAdmin', '互动课堂由 OpenMAIC 云提供（默认关闭）。填写访问码并开启后即可生成多智能体互动课。')
                           : t('offTeacher', '互动课堂未启用，请联系管理员在系统内开启。')} />
      )}

      <div style={{ display: 'flex', gap: 16, flexWrap: 'wrap', alignItems: 'flex-start' }}>
        {/* 左：新建 + 管理员设置 */}
        <div style={{ flex: '1 1 340px', minWidth: 320, maxWidth: 520 }}>
          <Card size="small" title={t('newTask', '新建互动课堂')} style={{ marginBottom: 12 }}>
            <Space direction="vertical" style={{ width: '100%' }}>
              <Space wrap size={4}>
                {TEMPLATES.map(tp => (
                  <Tag key={tp.key} style={{ cursor: 'pointer' }} color="blue"
                    onClick={() => setReq(t(`tpl.${tp.key}`, '主题：') + tp.suffix)}>
                    {t(`tplName.${tp.key}`, tp.key)}
                  </Tag>
                ))}
              </Space>
              <Input.TextArea rows={6} value={req} maxLength={2000} showCount
                onChange={e => setReq(e.target.value)}
                placeholder={t('reqPh', '例：为高一学生制作一节《牛顿运动定律》单元导学互动课，3~5 个场景，含随堂小测与一个生活情境仿真')} />
              <Alert type="warning" showIcon message={t('egressNote', '提交后，需求描述将发送至 open.maic.chat 云端生成（每节课约 5~15 分钟）')} />
              <Button type="primary" icon={<ThunderboltOutlined />} loading={submitting}
                disabled={!status?.enabled || !status?.configured} onClick={submit} block>
                {t('submitBtn', '生成互动课堂')}
              </Button>
            </Space>
          </Card>

          {amAdmin && (
            <Card size="small" title={t('engineCfg', '引擎设置（管理员）')}>
              <Collapse ghost items={[{
                key: 'cfg',
                label: t('cfgShort', '访问码 / 开关 / 额度'),
                children: (
                  <Space direction="vertical" style={{ width: '100%' }}>
                    <Space>
                      <Text>{t('enable', '启用互动课堂')}</Text>
                      <Switch checked={enabled} onChange={v => { setEnabled(v); saveConfig({ OPENMAIC_ENABLED: v }) }} />
                    </Space>
                    <Input.Password placeholder={t('keyPh', 'sk- 开头的访问码（open.maic.chat → 访问码设置）')}
                      value={apiKey} onChange={e => { setApiKey(e.target.value); setTestTag(null) }} />
                    <Space>
                      <Button loading={testing} onClick={testConn}>{t('testBtn', '测试连接')}</Button>
                      {testTag && <Tag color={testTag.ok ? 'green' : 'red'}>{testTag.msg}</Tag>}
                    </Space>
                    <Text type="secondary">{t('baseUrl', '服务地址（自托管时改）')}</Text>
                    <Input value={baseUrl} onChange={e => setBaseUrl(e.target.value)}
                      onBlur={() => saveConfig({ OPENMAIC_BASE_URL: baseUrl })} />
                    <Space>
                      <Text>{t('limit', '每日上限')}</Text>
                      <InputNumber min={0} max={10} value={dailyLimit} onChange={v => setDailyLimit(Number(v))} />
                      <Button size="small" onClick={() => saveConfig({ OPENMAIC_DAILY_LIMIT: dailyLimit, OPENMAIC_API_KEY: apiKey.startsWith('****') ? apiKey : apiKey })}>
                        {t('save', '保存')}
                      </Button>
                    </Space>
                    <Alert type="info" showIcon
                      message={t('keyStoreNote', '访问码仅存服务器本地配置文件（脱敏显示）；云端产物归属该访问码所在的 open.maic.chat 账号。')} />
                  </Space>
                ),
              }]} />
            </Card>
          )}
        </div>

        {/* 右：任务列表 */}
        <div style={{ flex: '2 1 460px', minWidth: 340 }}>
          {rows.length === 0 && <Card size="small"><Empty description={t('empty', '还没有课堂任务')} /></Card>}
          <Space direction="vertical" style={{ width: '100%' }}>
            {rows.map(r => {
              const pct = r.status === 'succeeded' ? 100
                : r.scenes_total ? Math.round(((r.scenes_done || 0) / r.scenes_total) * 100)
                : r.status === 'queued' ? 3 : 10
              return (
                <Card key={r.id} size="small" style={{ width: '100%' }}
                  title={
                    <Space>
                      <Tag color={r.status === 'succeeded' ? 'green' : r.status === 'failed' ? 'red'
                        : r.status === 'queued' ? 'orange' : 'blue'}>
                        {t(`st.${r.status}`, r.status)}
                      </Tag>
                      <Text ellipsis style={{ maxWidth: 260 }}>{r.requirement}</Text>
                    </Space>
                  }
                  extra={<Text type="secondary" style={{ fontSize: 12 }}>{r.owner_name} · {fmtTime(r.created_at)}</Text>}>
                  {(r.status === 'queued' || r.status === 'running') && (
                    <>
                      <Progress percent={pct} status="active" size="small" />
                      <Text type="secondary" style={{ fontSize: 12 }}>
                        {STEP_KEYS[r.step || ''] ? t(STEP_KEYS[r.step || '']) : (r.step || '')}
                        {r.scenes_total ? ` · ${r.scenes_done}/${r.scenes_total} ${t('scenes', '场景')}` : ''}
                        {r.status === 'queued' && r.queue_position ? ` · ${t('pos', '第 {{n}} 位')
                          .replace('{{n}}', String(r.queue_position))}` : ''}
                      </Text>
                      {r.last_error && <div><Text type="warning" style={{ fontSize: 12 }}>{r.last_error}</Text></div>}
                    </>
                  )}
                  {r.status === 'succeeded' && (
                    <Space direction="vertical" size={4} style={{ width: '100%' }}>
                      {r.warning && <Alert type="warning" showIcon message={r.warning} />}
                      <Space wrap>
                        <Button type="primary" size="small" icon={<ExportOutlined />}
                          onClick={() => window.open(r.result_url, '_blank')}>{t('open', '打开课堂')}</Button>
                        <Tooltip title={t('copyLink', '复制课堂链接')}>
                          <Button size="small" icon={<CopyOutlined />} onClick={() => {
                            navigator.clipboard?.writeText(r.result_url || '')
                            message.success(t('copied', '已复制'))
                          }}>{t('copy', '复制')}</Button>
                        </Tooltip>
                        <Button size="small" onClick={() => showArchive(r)}>
                          {r.archive_state === 'doc_archived' ? t('viewArchive', '查看归档正文') : t('fetchArchive', '回收正文')}
                        </Button>
                        <Button size="small" danger icon={<DeleteOutlined />} onClick={() =>
                          modalApi.confirm({
                            title: t('delTitle', '删除该课堂任务记录？'),
                            content: t('delBody', '仅删除本地记录与归档；云端课程库保留（可登录 open.maic.chat 管理）。'),
                            okText: t('del', '删除'), okButtonProps: { danger: true },
                            onOk: async () => { await openmaicApi.remove(r.id); refresh() },
                          })
                        }>{t('del', '删除')}</Button>
                      </Space>
                    </Space>
                  )}
                  {r.status === 'failed' && (
                    <Space direction="vertical" size={4} style={{ width: '100%' }}>
                      <Text type="danger" style={{ fontSize: 12 }}>{r.error}</Text>
                      <Space>
                        {!!r.retryable && (
                          <Button size="small" onClick={async () => {
                            try { await openmaicApi.retry(r.id); refresh() }
                            catch (e: any) { message.error(e?.response?.data?.detail || t('retryFail', '重试失败')) }
                          }}>{t('retry', '从此处重试（保留已生成场景）')}</Button>
                        )}
                        <Button size="small" danger icon={<DeleteOutlined />} onClick={async () => {
                          await openmaicApi.remove(r.id); refresh()
                        }}>{t('del', '删除')}</Button>
                      </Space>
                    </Space>
                  )}
                </Card>
              )
            })}
          </Space>
          {activeCount > 0 && <Paragraph type="secondary" style={{ marginTop: 8, fontSize: 12 }}>{t('runningNote', '云端生成中，可稍后再回来看，进度自动更新')}</Paragraph>}
        </div>
      </div>

      <Drawer title={t('archiveTitle', '课堂正文归档')} width={720} open={!!archiveOpen}
        onClose={() => setArchiveOpen(null)}>
        <Paragraph type="secondary" style={{ fontSize: 12 }}>{t('archiveNote', 'OpenMAIC 课堂正文（场景 DSL JSON），SmartKBS 侧留档，可用于离线迁移与后续渲染。')}</Paragraph>
        <pre style={{ maxHeight: '70vh', overflow: 'auto', background: 'rgba(0,0,0,.04)', padding: 12, borderRadius: 8 }}>{archiveJson}</pre>
      </Drawer>
    </div>
  )
}
