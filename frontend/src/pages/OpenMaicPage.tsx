/** 互动课堂 · OpenMAIC 云引擎（教师端分区）。
 *  引擎启用与参数设置归管理员，统一在「系统配置 → AI → 外部引擎」；访问码走系统环境变量。
 *  本页只做：状态展示（只读）+ 生成向导 + 任务/产物管理。 */
import { useCallback, useEffect, useRef, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { useNavigate } from 'react-router-dom'
import {
  Alert, Button, Card, Checkbox, Collapse, Drawer, Empty, Input, Modal, Pagination, Progress, Segmented, Space, Tag, Tooltip, Typography,
} from 'antd'
import { message, modalApi } from '../utils/feedback'
import {
  CopyOutlined, DeleteOutlined, ExportOutlined, EyeOutlined, ReloadOutlined, RobotOutlined,
  SyncOutlined, ThunderboltOutlined,
} from '@ant-design/icons'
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

const fmtDur = (ms: number) => {
  const s = Math.max(0, Math.round(ms / 1000))
  return s >= 60 ? `${Math.floor(s / 60)} 分 ${s % 60} 秒` : `${s} 秒`
}
const SCENE_TYPES: Record<string, string> = { slide: '幻灯片', quiz: '测验', simulation: '仿真互动', pbl: '项目式', whiteboard: '白板' }

const fmtTime = (ms?: number) => (ms ? new Date(ms).toLocaleString('zh-CN', { hour12: false, month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit' }) : '')

const STEP_KEYS: Record<string, string> = {
  queued: 'stepQueued', initializing: 'stepInit', researching: 'stepResearch',
  generating_outlines: 'stepOutline', generating_scenes: 'stepScenes',
  generating_media: 'stepMedia', completed: 'stepDone', failed: 'stepFailed',
}

export default function OpenMaicPage() {
  const { t } = useTranslation('openmaic')
  const navigate = useNavigate()
  const [user] = useState(() => {
    try { return JSON.parse(localStorage.getItem('smartkb_user') || '{}') } catch { return {} }
  })
  const amAdmin = user?.role === 'admin' || Number(user?.role) === 0
  const [status, setStatus] = useState<OpenmaicStatus | null>(null)
  const [rows, setRows] = useState<OpenmaicClassroom[]>([])
  const [total, setTotal] = useState(0)
  const [listPage, setListPage] = useState(1)
  const [listStatus, setListStatus] = useState<string>('')
  const [req, setReq] = useState('')
  const [submitting, setSubmitting] = useState(false)
  const [archiveOpen, setArchiveOpen] = useState<OpenmaicClassroom | null>(null)
  const [archiveJson, setArchiveJson] = useState('')
  const [archiveData, setArchiveData] = useState<any>(null)
  const taRef = useRef<any>(null)
  const subsRef = useRef<Record<string, () => void>>({})
  // 发布弹窗
  const [syncing, setSyncing] = useState(false)

  const refresh = useCallback(async () => {
    try {
      const [st, list] = await Promise.all([
        openmaicApi.getStatus(),
        openmaicApi.list(listPage, 10, listStatus),
      ])
      setStatus(st)
      setRows(list.classrooms)
      setTotal(list.total)
    } catch (e: any) {
      const detail = e?.response?.data?.detail
      if (detail && String(detail).includes('权限')) message.warning(String(detail))
    }
  }, [listPage, listStatus])

  useEffect(() => {
    refresh()
    const active = rows.some(r => r.status === 'queued' || r.status === 'running')
    const tm = setInterval(refresh, active ? 5000 : 20000)
    return () => clearInterval(tm)
  }, [refresh, listPage, listStatus, rows.map(r => r.status).join(',')])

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
  }, [rows.map(r => r.id + r.status).join('|')])

  const applyTemplate = (tp: { key: string; suffix: string }) => {
    const text = t(`tpl.${tp.key}`, '主题：') + tp.suffix
    setReq(text)
    setTimeout(() => {
      const el = taRef.current?.resizableTextArea?.textArea as HTMLTextAreaElement | undefined
      if (!el) return
      el.focus()
      const m = text.match(/\{[^}]+\}/)
      if (m) { const i0 = text.indexOf(m[0]); el.setSelectionRange(i0, i0 + m[0].length) }
    }, 0)
  }

  const submit = async () => {
    const text = req.trim()
    if (text.length < 4) { message.warning(t('needLonger', '请至少写 4 个字：讲什么、给谁上、讲到什么程度')); return }
    const ph = text.match(/\{[^}]+\}/g)
    if (ph && ph.length > 0) {
      modalApi.confirm({
        title: t('phTitle', '还有占位符未替换'),
        content: t('phBody', '检测到 {n} 处花括号占位（如 {first}）。可返回替换（选中文字直接输入即可），或一键去掉花括号按当前内容提交。',
          { n: ph.length, first: ph[0] }),
        okText: t('phOk', '去掉花括号提交'), cancelText: t('phBack', '返回修改'),
        onOk: () => doSubmit(text.replace(/[{}]/g, '')),
      })
      return
    }
    await doSubmit(text)
  }

  const doSubmit = async (text: string) => {
    setSubmitting(true)
    try {
      const row = await openmaicApi.create(text)
      setReq('')
      if (listPage === 1 && !listStatus) setRows(prev => [row, ...prev])
      refresh()
      message.success(t('queuedToast', '已排队，云端开始生成后会分步推进（约 5~15 分钟）'))
    } catch (e: any) {
      message.error(e?.response?.data?.detail || t('submitFail', '提交失败'))
    } finally { setSubmitting(false) }
  }

  const doSync = async () => {
    setSyncing(true)
    try {
      const r = await openmaicApi.reconcile()
      message.success(t('syncDone2', '已对账 {{checked}} 节，更新 {{updated}} 条', { checked: r.checked ?? 0, updated: r.updated ?? 0 }))
      refresh()
    } catch (e: any) {
      message.error(e?.response?.data?.detail || t('syncFail', '对账失败'))
    } finally { setSyncing(false) }
  }

  const registerLesson = (row: OpenmaicClassroom) => {
    modalApi.confirm({
      title: t('regTitle', '登记到我的资源？'),
      content: (
        <div>
          <div style={{ marginBottom: 6 }}>{t('regBody', '将生成课程入口页并登记进「我的资源」。')}</div>
          <Text type="secondary" style={{ fontSize: 12 }}>{t('regBody2', '要让学生看到，请在资源中心点「共享」，或在课程知识点中绑定该资源。')}</Text>
        </div>
      ),
      okText: t('regOk', '登记'), onOk: async () => {
        try {
          const r = await openmaicApi.publish(row.id)
          setRows(prev => prev.map(x => (x.id === r.classroom.id ? { ...x, ...r.classroom, share_state: 'registered' } : x)))
          message.success(t('regDone', '已登记到我的资源，可在资源中心共享或绑定知识点'))
        } catch (e: any) { message.error(e?.response?.data?.detail || t('pubFail', '操作失败')) }
      },
    })
  }

  const doUnpublish = async (row: OpenmaicClassroom) => {
    modalApi.confirm({
      title: t('unpubTitle', '移除登记？'),
      content: t('unpubBody', '将从资源中心移除该课程入口；云端课程库保留，可随时重新登记。'),
      okText: t('unpubOk', '移除'), okButtonProps: { danger: true },
      onOk: async () => {
        try {
          const r = await openmaicApi.unpublish(row.id)
          setRows(prev => prev.map(x => (x.id === row.id
            ? { ...x, ...(r.classroom || {}), published: 0, share_desc: '', share_state: 'none' }
            : x)))
          message.success(t('unpubDone', '已移除登记'))
          refresh()
        } catch (e: any) { message.error(e?.response?.data?.detail || t('opFail', '操作失败')) }
      },
    })
  }

  const showArchive = async (row: OpenmaicClassroom) => {
    setArchiveOpen(row); setArchiveJson(t('loading', '加载中…')); setArchiveData(null)
    try {
      setArchiveJson(JSON.stringify(await openmaicApi.archive(row.id), null, 1))
    } catch {
      // 未归档 → 触发一次回收再读
      try {
        await openmaicApi.runArchive(row.id)
        { const a = await openmaicApi.archive(row.id); setArchiveData(a); setArchiveJson(JSON.stringify(a, null, 1)) }
      } catch (e2: any) {
        setArchiveJson(String(e2?.response?.data?.detail || e2?.message))
      }
    }
  }

  const statusPill = () => {
    if (!status) return <Tag>{t('loading', '加载中…')}</Tag>
    if (!status.enabled) return <Tag color="default">{t('off', '未启用')}</Tag>
    if (!status.configured) return <Tag color="orange">{t('noKey', '未配置访问码')}</Tag>
    if (status.reachable === false) return <Tag color="red">{status.probe_error?.message || t('unreachable', '云端不可达')}</Tag>
    return <Tag color="green">{t('ready', '就绪')}</Tag>
  }

  const sceneType = (ty?: string) => SCENE_TYPES[ty || ''] || (ty || '场景')

  const activeCount = rows.filter(r => r.status === 'queued' || r.status === 'running').length

  return (
    <div style={{ padding: 16 }}>
      <Space align="center" style={{ marginBottom: 12 }} wrap>
        <RobotOutlined style={{ fontSize: 20, color: '#1677ff' }} />
        <Text strong style={{ fontSize: 18 }}>{t('title', '互动课堂')}</Text>
        {statusPill()}
        {status?.enabled && (
          <Tooltip title={t('quotaTip', 'OpenMAIC 云端按访问码限额，每日重置')}>
            <Tag>{t('quota', '今日 {{used}}/{{limit}}', { used: status.today_used, limit: status.today_limit })}</Tag>
          </Tooltip>
        )}
        <Button size="small" icon={<ReloadOutlined />} onClick={refresh}>{t('refresh', '刷新')}</Button>
        <Tooltip title={t('syncViewsTip', '汇总学生访问次数（本地入口日志为主，云端参考值一并更新）')}>
          <Button size="small" type="text" icon={<SyncOutlined spin={syncing} />} onClick={doSync} aria-label={t('syncViews', '刷新访问统计')} />
        </Tooltip>
      </Space>

      {!status?.enabled && (
        <Alert type="info" showIcon style={{ marginBottom: 12 }}
          message={amAdmin
            ? t('offAdmin', '互动课堂由 OpenMAIC 云提供（默认关闭）。请到「系统配置 → AI → 外部引擎 · OpenMAIC」开启；访问码设置为系统环境变量 OPENMAIC_API_KEY。')
            : t('offTeacher', '互动课堂未启用，请联系管理员在系统配置中开启。')} />
      )}

      <div style={{ display: 'flex', gap: 16, flexWrap: 'wrap', alignItems: 'flex-start' }}>
        <div style={{ flex: '1 1 340px', minWidth: 320, maxWidth: 520 }}>
          <Card size="small" title={t('newTask', '新建互动课堂')}>
            <Space direction="vertical" style={{ width: '100%' }}>
              <Space wrap size={4}>
                {TEMPLATES.map(tp => (
                  <Tag key={tp.key} style={{ cursor: 'pointer' }} color="blue"
                    onClick={() => applyTemplate(tp)}>
                    {t(`tplName.${tp.key}`, tp.key)}
                  </Tag>
                ))}
              </Space>
              <Input.TextArea rows={6} value={req} maxLength={2000} showCount
                onChange={e => setReq(e.target.value)}
                placeholder={t('reqPh', '例：为高一学生制作一节《牛顿运动定律》单元导学互动课，3~5 个场景，含随堂小测与一个生活情境仿真')} />
              <Alert type="warning" showIcon message={t('egressNote', '提交后，需求描述将发送至 open.maic.chat 云端生成（通常 2~15 分钟，场景越多越久）')} />
              <Button type="primary" icon={<ThunderboltOutlined />} loading={submitting}
                disabled={!status?.enabled || !status?.configured} onClick={submit} block>
                {(status && status.today_used >= status.today_limit)
                  ? t('quotaOutBtn', '今日额度已用完（提交后排队至次日）')
                  : t('submitBtn', '生成互动课堂')}
              </Button>
            </Space>
          </Card>
        </div>

        <div style={{ flex: '2 1 460px', minWidth: 340 }}>
          <Segmented
            style={{ marginBottom: 10 }}
            value={listStatus}
            onChange={v => { setListStatus(String(v)); setListPage(1) }}
            options={[
              { value: '', label: t('fAll', '全部') },
              { value: 'active', label: t('fActive', '进行中') },
              { value: 'succeeded', label: t('fDone', '已完成') },
              { value: 'failed', label: t('fFailed', '失败') },
            ]}
          />
          {total === 0 && (
            <Card size="small">
              <Empty description={t('empty', '还没有课堂任务')} />
              <Paragraph type="secondary" style={{ textAlign: 'center', fontSize: 12, marginBottom: 0 }}>
                {t('flowHint', '流程：写需求 → 云端生成 → 登记到我的资源 → 在资源中心共享给学生或绑定课程知识点')}
              </Paragraph>
            </Card>
          )}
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
                      <Tooltip title={r.requirement}><Text ellipsis style={{ maxWidth: 280 }}>{r.title || r.requirement}</Text></Tooltip>
                    </Space>
                  }
                  extra={
                    <Space size={8}>
                      {r.status === 'succeeded' && r.finished_at && r.created_at ? (
                        <Text type="secondary" style={{ fontSize: 12 }}>{t('took', '用时 {{t}}', { t: fmtDur(r.finished_at - r.created_at) })}</Text>
                      ) : null}
                      {(r.view_count ?? 0) > 0 && (
                        <Tooltip title={t('viewsTip2', '学生访问统计（{{n}} 次/{{u}} 人，15 分钟自动对账）', { n: r.view_count, u: r.viewer_count ?? 0 })}>
                          <Text type="secondary" style={{ fontSize: 12 }}><EyeOutlined /> {r.view_count} 次 · {r.viewer_count ?? 0} 人</Text>
                        </Tooltip>
                      )}
                      <Text type="secondary" style={{ fontSize: 12 }}>{r.owner_name} · {fmtTime(r.created_at)}</Text>
                    </Space>
                  }>
                  {(r.status === 'queued' || r.status === 'running') && (
                    <>
                      <Progress percent={pct} status="active" size="small" />
                      <Text type="secondary" style={{ fontSize: 12 }}>
                        {STEP_KEYS[r.step || ''] ? t(STEP_KEYS[r.step || '']) : (r.step || '')}
                        {r.scenes_total ? ` · ${r.scenes_done}/${r.scenes_total} ${t('scenes', '场景')}` : ''}
                        {r.status === 'queued' && r.queue_position ? ` · ${t('pos', '第 {{n}} 位').replace('{{n}}', String(r.queue_position))}` : ''}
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
                        <Tooltip title={t('copyWarn', '链接即通行证：拿到链接的人都能打开。课堂使用请点「发布给学生」，别直接转发链接')}>
                          <Button size="small" icon={<CopyOutlined />} onClick={() => {
                            navigator.clipboard?.writeText(r.result_url || '')
                            message.success(t('copied', '已复制'))
                          }}>{t('copy', '复制')}</Button>
                        </Tooltip>
                        {r.share_state === 'shared' ? (
                          <Tooltip title={t('sharedTip', '学生已可通过资源中心/课程绑定访问')}>
                            <Tag color="green" style={{ lineHeight: '30px', marginInlineEnd: 0 }}>
                              {t('sharedTag', '已共享')} · {r.share_desc}
                            </Tag>
                          </Tooltip>
                        ) : r.share_state === 'registered' ? (
                          <Tooltip title={t('regOnlyTip', '仅你自己可见。到资源中心共享或绑定知识点后学生才可见')}>
                            <Tag style={{ lineHeight: '30px', marginInlineEnd: 0 }}>{t('registeredTag', '已登记 · 未共享')}</Tag>
                          </Tooltip>
                        ) : null}
                        {r.share_state === 'shared' || r.share_state === 'registered' ? (
                          <>
                            {r.share_state === 'registered' && (
                              <Button size="small" type="link" onClick={() => navigate('/shared-center')}>{t('goShare', '去共享/绑定')}</Button>
                            )}
                            <Button size="small" onClick={() => doUnpublish(r)}>{t('unpubBtn', '移除登记')}</Button>
                          </>
                        ) : (
                          <Button size="small" type="primary" ghost onClick={() => registerLesson(r)}>{t('publishBtn', '登记到我的资源')}</Button>
                        )}
                        <Button size="small" onClick={() => showArchive(r)}>
                          {r.archive_state === 'doc_archived' ? t('viewArchive', '查看内容存档') : t('fetchArchive', '存档课堂内容')}
                        </Button>
                        <Button size="small" danger icon={<DeleteOutlined />} onClick={() =>
                          {
                            let purgeCloud = false
                            modalApi.confirm({
                              title: t('delTitle', '删除该课堂任务记录？'),
                              content: (
                                <div>
                                  <div style={{ marginBottom: 8 }}>{t('delBody2', '将删除本地记录、归档与发布入口。')}</div>
                                  <Checkbox onChange={e => { purgeCloud = e.target.checked }}>
                                    {t('delCloudOpt', '同时删除云端课程（open.maic.chat 上不可恢复）')}
                                  </Checkbox>
                                </div>
                              ),
                              okText: t('del', '删除'), okButtonProps: { danger: true },
                              onOk: async () => { await openmaicApi.remove(r.id, purgeCloud); refresh() },
                            })
                          }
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
          {total > 0 && (
            <div style={{ display: 'flex', justifyContent: 'flex-end', marginTop: 10 }}>
              <Pagination size="small" current={listPage} pageSize={10} total={total}
                showSizeChanger={false} hideOnSinglePage={false}
                showTotal={(n) => t('totalN', '共 {{n}} 条', { n })}
                onChange={p => setListPage(p)} />
            </div>
          )}
          {activeCount > 0 && <Paragraph type="secondary" style={{ marginTop: 8, fontSize: 12 }}>{t('runningNote', '云端生成中，可稍后再回来看，进度自动更新')}</Paragraph>}
        </div>
      </div>


      <Drawer title={t('archiveTitle', '课堂内容存档')} width={720} open={!!archiveOpen}
        onClose={() => setArchiveOpen(null)}>
        <Paragraph type="secondary" style={{ fontSize: 12 }}>{t('archiveNote', '课堂大纲与场景内容存档，可用于备份与离线迁移。')}</Paragraph>
        {archiveData ? (
          <Space direction="vertical" style={{ width: '100%' }} size={6}>
            {((archiveData.scenes?.scenes || []) as any[])
              .slice().sort((a, b) => (a.order || 0) - (b.order || 0))
              .map((sc, i) => (
                <div key={sc.id || i} style={{ display: 'flex', gap: 8, alignItems: 'center' }}>
                  <Tag color="blue" style={{ marginInlineEnd: 0 }}>{i + 1}</Tag>
                  <Tag style={{ marginInlineEnd: 0 }}>{sceneType(sc.type)}</Tag>
                  <Text ellipsis style={{ flex: 1 }}>{sc.title || ''}</Text>
                </div>
              ))}
            {!(archiveData.scenes?.scenes || []).length && <Text type="secondary">{t('noScenes', '暂无场景数据')}</Text>}
            <Collapse size="small" style={{ marginTop: 8 }} items={[{
              key: 'raw', label: t('rawJson', '原始存档数据'),
              children: <pre style={{ maxHeight: '48vh', overflow: 'auto', background: 'rgba(0,0,0,.04)', padding: 10, borderRadius: 6, fontSize: 12 }}>{archiveJson}</pre>,
            }]} />
          </Space>
        ) : <pre style={{ maxHeight: '70vh', overflow: 'auto', background: 'rgba(0,0,0,.04)', padding: 12, borderRadius: 8 }}>{archiveJson}</pre>}
      </Drawer>
    </div>
  )
}