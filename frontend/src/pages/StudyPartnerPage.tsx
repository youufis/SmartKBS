/** 研学伙伴 · DeepTutor（师生双用；引擎就绪与否由管理员三开关控制）
 *  教师：快速研究生成（报告/可视化）+ 布置研学任务；学生：领取研学任务、生成并阅读自己的报告。 */
import { useCallback, useEffect, useMemo, useState } from 'react'
import { useTranslation } from 'react-i18next'
import {
  Alert, Button, Card, Empty, Input, Modal, Pagination, Progress, Radio, Segmented, Select, Space, Tag, Tooltip, Typography,
} from 'antd'
import { message, modalApi } from '../utils/feedback'
import {
  BulbOutlined, DeleteOutlined, DownloadOutlined, EyeOutlined, FullscreenExitOutlined, FullscreenOutlined,
  ReloadOutlined, RocketOutlined, StopOutlined, ThunderboltOutlined,
} from '@ant-design/icons'
import ReactMarkdown from 'react-markdown'
import remarkGfm from 'remark-gfm'
import remarkMath from 'remark-math'
import { dtApi } from '../api/deeptutor'
import type { DtAssignment, DtRun, DtStatus } from '../api/deeptutor'
import { fetchGrades, fetchClasses } from '../api/gradeClass'

const { Paragraph, Text } = Typography

/** 剥掉 ``` 代码围栏（DeepTutor 常把产物包在围栏里返回） */
function stripFence(raw: string): { body: string; fenced: boolean } {
  const m = raw.trim().match(/^```[a-zA-Z]*\n?([\s\S]*?)\n?```$/)
  return m ? { body: m[1], fenced: true } : { body: raw, fenced: false }
}

const fmtTime = (ms?: number) => (ms ? new Date(ms).toLocaleString('zh-CN', { hour12: false, month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit' }) : '')

const STAGE_KEYS: Record<string, string> = {
  starting: 'stStarting', decomposing: 'stDecomposing', rephrasing: 'stRephrasing',
  researching: 'stResearching', writing: 'stWriting', retry_writing: 'stRetry', reporting: 'stReporting',
  finished: 'stFinished', generating: 'stGenerating', retry_outline: 'stRetryOutline', planning: 'stPlanning',
  rendering: 'stRendering',
}

export default function StudyPartnerPage() {
  const { t } = useTranslation('deeptutor')
  const [user] = useState(() => {
    try { return JSON.parse(localStorage.getItem('smartkb_user') || '{}') } catch { return {} }
  })
  const role = user?.role === 'admin' || Number(user?.role) === 0 ? 'admin'
    : user?.role === 'teacher' || Number(user?.role) === 1 ? 'teacher' : 'student'
  const isStudent = role === 'student'

  const [status, setStatus] = useState<DtStatus | null>(null)
  const [runs, setRuns] = useState<DtRun[]>([])
  const [assigns, setAssigns] = useState<DtAssignment[]>([])
  const [stuAssigns, setStuAssigns] = useState<DtAssignment[]>([])
  const [runsTotal, setRunsTotal] = useState(0)
  const [runsPage, setRunsPage] = useState(1)
  const [runsStatus, setRunsStatus] = useState('')
  const [assignTotal, setAssignTotal] = useState(0)
  const [assignPage, setAssignPage] = useState(1)
  const [topic, setTopic] = useState('')
  const [depth, setDepth] = useState('standard')
  const [kind, setKind] = useState<'research' | 'visualize'>('research')
  const [busy, setBusy] = useState(false)
  const [viewRun, setViewRun] = useState<(DtRun & { result?: string }) | null>(null)
  const [viewing, setViewing] = useState(false)
  const [viewFull, setViewFull] = useState(false)
  // 布置弹窗
  const [pubOpen, setPubOpen] = useState(false)
  const [pTopic, setPTopic] = useState('')
  const [pBrief, setPBrief] = useState('')
  const [pDepth, setPDepth] = useState('standard')
  const [pGrades, setPGrades] = useState<string[]>([])
  const [pClasses, setPClasses] = useState<string[]>([])
  const [gradeOpts, setGradeOpts] = useState<string[]>([])
  const [classOpts, setClassOpts] = useState<string[]>([])
  const [detailAssign, setDetailAssign] = useState<DtAssignment | null>(null)
  const [idea, setIdea] = useState('')
  const [assisting, setAssisting] = useState(false)
  const [detailRuns, setDetailRuns] = useState<DtRun[]>([])

  const refresh = useCallback(async () => {
    try {
      const st = await dtApi.getStatus()
      setStatus(st)
      if (isStudent) {
        const r = await dtApi.studentAssignments()
        setStuAssigns(r.assignments || [])
      } else {
        const [l, a] = await Promise.all([
          dtApi.listRuns(runsPage, 10, runsStatus),
          dtApi.listAssignments(assignPage, 10),
        ])
        setRuns(l.runs || []); setRunsTotal(l.total || 0)
        setAssigns(a.assignments || []); setAssignTotal(a.total || 0)
      }
    } catch (e: any) {
      const d = e?.response?.data?.detail
      if (d) message.warning(String(d))
    }
  }, [isStudent])

  useEffect(() => {
    refresh()
    const active = runs.some(r => r.status === 'queued' || r.status === 'running')
      || stuAssigns.some(a => a.my_run && (a.my_run.status === 'queued' || a.my_run.status === 'running'))
    const tm = setInterval(refresh, active ? 5000 : 15000)
    return () => clearInterval(tm)
  }, [refresh, runsPage, runsStatus, assignPage, stuAssigns.length])

  const openPub = async () => {
    setPubOpen(true)
    try { setGradeOpts(await fetchGrades()) } catch { setGradeOpts([]) }
  }
  useEffect(() => {
    if (!pubOpen || pGrades.length === 0) return
    let dead = false
    Promise.all(pGrades.map(g => fetchClasses(g).catch(() => [] as string[])))
      .then(ls => { if (!dead) setClassOpts(Array.from(new Set(ls.flat()))) })
    return () => { dead = true }
  }, [pubOpen, pGrades.join(',')])

  const submitRun = async () => {
    const text = topic.trim()
    if (text.length < 4) { message.warning(t('needTopic', '请填写至少 4 个字的研究主题')); return }
    setBusy(true)
    try {
      const r = await dtApi.createRun(kind, text, depth)
      setRuns(prev => [r, ...prev])
      setTopic('')
      message.success(t('runQueued', '已入队，DeepTutor 引擎开始执行（几分钟到十几分钟）'))
    } catch (e: any) { message.error(e?.response?.data?.detail || t('runFail', '提交失败')) }
    finally { setBusy(false) }
  }

  const doAssist = async () => {
    const text = idea.trim()
    if (text.length < 2) { message.warning(t('needIdea', '先写一句知识点或想法')); return }
    setAssisting(true)
    try {
      const r = await dtApi.assistDraft(text)
      setPTopic(r.topic); setPBrief(r.brief)
      message.success(t('assistOk', '草稿已生成，可直接修改'))
    } catch (e: any) { message.error(e?.response?.data?.detail || t('assistFail', 'AI 辅助生成失败')) }
    finally { setAssisting(false) }
  }

  const submitPub = async () => {
    if (pTopic.trim().length < 4) { message.warning(t('needTopic', '请填写至少 4 个字的研究主题')); return }
    if (pGrades.length === 0) { message.warning(t('needGrade', '请至少选择一个年级')); return }
    setBusy(true)
    try {
      const a = await dtApi.createAssignment({
        topic: pTopic.trim(), brief: pBrief.trim(), depth: pDepth,
        target_grades: pGrades, target_classes: pClasses,
      })
      setAssigns(prev => [a, ...prev])
      setPubOpen(false); setPTopic(''); setPBrief(''); setPGrades([]); setPClasses([])
      message.success(t('pubOk', '研学任务已发布给学生'))
    } catch (e: any) { message.error(e?.response?.data?.detail || t('pubFail', '发布失败')) }
    finally { setBusy(false) }
  }

  const startStudent = async (a: DtAssignment) => {
    try {
      const r = await dtApi.studentStart(a.id)
      setStuAssigns(prev => prev.map(x => x.id === a.id ? { ...x, my_run: r.run, done: false } : x))
      message.success(r.reused ? t('reused', '已有研究记录，继续查看进度') : t('started', '研究已开始，稍后回来查看报告'))
    } catch (e: any) { message.error(e?.response?.data?.detail || t('startFail', '开始失败')) }
  }

  const openReport = async (r: DtRun) => {
    setViewing(true); setViewRun({ ...r, result: t('loading', '加载中…') })
    try { setViewRun(await dtApi.getRun(r.id)) }
    catch (e: any) { setViewRun({ ...r, result: String(e?.response?.data?.detail || e?.message) }) }
    finally { setViewing(false) }
  }

  const statusPill = () => {
    if (!status) return <Tag>{t('loading', '加载中…')}</Tag>
    if (!status.enabled) return <Tag>{t('off', '未启用')}</Tag>
    if (!status.ready) return <Tag color="orange">{t('noBin', '未找到引擎')}</Tag>
    if (status.reachable === false) return <Tag color="red">{status.probe_error?.message || t('bad', '引擎异常')}</Tag>
    return <Tag color="green">{t('ready', '就绪')}{status.version ? ` · v${status.version}` : ''}</Tag>
  }

  const runCard = (r: DtRun, mine: boolean) => {
    const pct = r.status === 'done' ? 100 : r.status === 'running' ? (r.stage === 'generating' || r.stage === 'researching' ? 55 : r.stage === 'reporting' || r.stage === 'writing' || r.stage === 'rendering' ? 80 : 25) : r.status === 'queued' ? 5 : 100
    return (
      <Card key={r.id} size="small" style={{ width: '100%' }}
        title={<Space><Tag color={r.status === 'done' ? 'green' : r.status === 'failed' ? 'red' : r.status === 'queued' ? 'orange' : 'blue'}>
          {t(`stt.${r.status}`, r.status)}</Tag><Text ellipsis style={{ maxWidth: 300 }}>{r.topic}</Text></Space>}
        extra={<Text type="secondary" style={{ fontSize: 12 }}>{r.owner_name} · {fmtTime(r.created_at)}</Text>}>
        {(r.status === 'queued' || r.status === 'running') && (
          <Space direction="vertical" style={{ width: '100%' }}>
            <Progress percent={pct} status="active" size="small" />
            <Text type="secondary" style={{ fontSize: 12 }}>
              {STAGE_KEYS[r.stage || ''] ? t(STAGE_KEYS[r.stage || '']) : (r.stage || '')}
              {r.status === 'queued' ? ` · ${t('inQueue', '排队中')}` : ''}
            </Text>
          </Space>
        )}
        {r.status === 'done' && (
          <Space wrap>
            <Button size="small" type="primary" ghost icon={<EyeOutlined />} loading={viewing} onClick={() => openReport(r)}>
              {r.kind === 'visualize' ? t('viewOutput', '查看结果') : t('viewReport', '查看报告')}
            </Button>
            {mine && <Button size="small" danger icon={<DeleteOutlined />} onClick={() =>
              modalApi.confirm({ title: t('delTitle', '删除该记录？'), content: t('delBody', '将删除本地记录与产物文件。'),
                okText: t('del', '删除'), okButtonProps: { danger: true },
                onOk: async () => { await dtApi.deleteRun(r.id); refresh() } })
            }>{t('del', '删除')}</Button>}
          </Space>
        )}
        {r.status === 'failed' && (
          <Space direction="vertical" size={4} style={{ width: '100%' }}>
            <Text type="danger" style={{ fontSize: 12 }}>{r.error}</Text>
            <Space>
              <Button size="small" type="primary" ghost icon={<RocketOutlined />} loading={busy} onClick={async () => {
                setBusy(true)
                try {
                  const nr = await dtApi.createRun(r.kind, r.topic, r.depth || 'standard')
                  setRuns(prev => [nr, ...prev])
                  message.success(t('restarted', '已重新发起'))
                } catch (e: any) { message.error(e?.response?.data?.detail || t('runFail', '提交失败')) }
                finally { setBusy(false) }
              }}>{t('retryBtn', '重新发起')}</Button>
              <Button size="small" danger icon={<DeleteOutlined />} onClick={() =>
                modalApi.confirm({ title: t('delTitle', '删除该记录？'), content: t('delBody', '将删除本地记录与产物文件。'),
                  okText: t('del', '删除'), okButtonProps: { danger: true },
                  onOk: async () => { await dtApi.deleteRun(r.id); refresh() } })
              }>{t('del', '删除')}</Button>
            </Space>
          </Space>
        )}
        {r.status === 'running' && mine && (
          <Button size="small" icon={<StopOutlined />} style={{ marginTop: 6 }} onClick={async () => {
            await dtApi.cancelRun(r.id); refresh()
          }}>{t('cancel', '取消')}</Button>
        )}
      </Card>
    )
  }

  const teacherClosed = !isStudent && role === 'teacher' && status?.enabled && status?.for_teacher === false
  const studentClosed = isStudent && status?.enabled && status?.for_student === false

  return (
    <div style={{ padding: 16 }}>
      <Space align="center" style={{ marginBottom: 12 }} wrap>
        <BulbOutlined style={{ fontSize: 20, color: '#722ed1' }} />
        <Text strong style={{ fontSize: 18 }}>{t('title', '研学伙伴')}</Text>
        {statusPill()}
        {status?.ready && (
          <Tooltip title={t('queueTip', '本地引擎并发与排队（无云端配额）')}>
            <Tag>{t('queue', '队列 {{q}} · 执行 {{r}}/{{c}}', { q: status.queued, r: status.running, c: status.concurrent })}</Tag>
          </Tooltip>
        )}
        <Button size="small" icon={<ReloadOutlined />} onClick={refresh}>{t('refresh', '刷新')}</Button>
      </Space>

      {teacherClosed && <Alert type="warning" showIcon style={{ marginBottom: 12 }}
        message={t('teacherClosed', '研学伙伴教师端未开放，请联系管理员（系统配置 → 插件）。')} />}
      {studentClosed && <Alert type="warning" showIcon style={{ marginBottom: 12 }}
        message={t('studentClosed', '研学伙伴学生端未开放，请联系管理员（系统配置 → 插件）。')} />}
      {status && !status.enabled && !teacherClosed && !studentClosed && (
        <Alert type="info" showIcon style={{ marginBottom: 12 }}
          message={role === 'admin'
            ? t('offAdmin', '研学伙伴由本机/内网 DeepTutor 引擎提供（默认关闭）。在「系统配置 → 插件 → 研学伙伴 · DeepTutor」开启并配置引擎路径。')
            : t('offOther', '研学伙伴未启用，请联系管理员开启。')} />
      )}

      {!isStudent ? (
        <div style={{ display: 'flex', gap: 16, flexWrap: 'wrap', alignItems: 'flex-start' }}>
          <div style={{ flex: '1 1 340px', minWidth: 320, maxWidth: 520 }}>
            <Card size="small" title={t('quick', '快速生成')} style={{ marginBottom: 12 }}>
              <Space direction="vertical" style={{ width: '100%' }}>
                <Radio.Group value={kind} onChange={e => setKind(e.target.value)} size="small">
                  <Radio.Button value="research">{t('kResearch', '深度研究报告')}</Radio.Button>
                  <Radio.Button value="visualize">{t('kVis', '概念可视化')}</Radio.Button>
                </Radio.Group>
                <Input.TextArea rows={4} value={topic} maxLength={500} showCount onChange={e => setTopic(e.target.value)}
                  placeholder={kind === 'research'
                    ? t('phResearch', '例：生成式AI在中学课堂的三种应用形态与风险（备课/课堂/课后）')
                    : t('phVis', '例：可视化演示光合作用光反应与暗反应的能量转换')} />
                <Space>
                  <Radio.Group value={depth} onChange={e => setDepth(e.target.value)} size="small">
                    <Radio.Button value="standard">{t('dStd', '标准')}</Radio.Button>
                    <Radio.Button value="quick">{t('dQuick', '快速')}</Radio.Button>
                  </Radio.Group>
                  <Button type="primary" icon={<RocketOutlined />} loading={busy}
                    disabled={!status?.ready || teacherClosed} onClick={submitRun}>
                    {t('start', '开始生成')}
                  </Button>
                </Space>
                <Paragraph type="secondary" style={{ fontSize: 12, marginBottom: 0 }}>
                  {t('localNote', '引擎在本机/校内运行：数据不出校、无每日配额；报告通常 2~10 分钟。')}
                </Paragraph>
              </Space>
            </Card>
            <Card size="small" title={t('myAssign', '研学任务布置')} extra={
              <Button size="small" type="primary" ghost disabled={!status?.ready || teacherClosed} onClick={openPub}>
                {t('newAssign', '布置任务')}
              </Button>
            }>
              {assigns.length === 0 && <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description={t('noAssign', '还没有布置')} />}
              <Space direction="vertical" style={{ width: '100%' }}>
                {assigns.map(a => (
                  <Card key={a.id} size="small" type="inner"
                    title={<Space><Text ellipsis style={{ maxWidth: 220 }}>{a.topic}</Text>
                      {a.status !== 'active' && <Tag>{t('closed', '已截止')}</Tag>}</Space>}
                    extra={<a onClick={async () => { setDetailAssign(a); setDetailRuns(await dtApi.assignmentRuns(a.id)) }}>{t('viewRuns', '完成情况')}</a>}>
                    <Space direction="vertical" size={2} style={{ width: '100%' }}>
                      <Text type="secondary" style={{ fontSize: 12 }}>
                        {(a.target_grades || '').split(',').filter(Boolean).join('、')}
                        {a.target_classes ? `：${(a.target_classes || '').split(',').filter(Boolean).join('、')}` : '（全年级）'}
                        {a.owner_name ? ` · ${a.owner_name}` : ''}
                      </Text>
                      <Progress percent={a.run_total ? Math.round(100 * (a.run_done || 0) / a.run_total) : 0}
                        size="small" format={() => `${a.run_done || 0}/${a.run_total || 0}`} />
                      {a.status === 'active' && (
                        <Button size="small" danger onClick={() => modalApi.confirm({
                          title: t('closeTitle', '截止该任务？'), content: t('closeBody', '学生端不再能看到并开始；已生成的报告保留。'),
                          okText: t('close', '截止'), onOk: async () => { await dtApi.closeAssignment(a.id); refresh() },
                        })}>{t('close', '截止')}</Button>
                      )}
                    </Space>
                  </Card>
                ))}
              </Space>
              {assignTotal > 10 && (
                <div style={{ display: 'flex', justifyContent: 'flex-end', marginTop: 8 }}>
                  <Pagination size="small" current={assignPage} pageSize={10} total={assignTotal}
                    showSizeChanger={false} onChange={setAssignPage} />
                </div>
              )}
            </Card>
          </div>
          <div style={{ flex: '2 1 420px', minWidth: 320 }}>
            <Text strong style={{ fontSize: 14 }}>{t('myRuns', '我的生成任务')}</Text>
            <div style={{ marginTop: 8 }}>
              <Segmented style={{ marginBottom: 10 }} value={runsStatus}
                onChange={v => { setRunsStatus(String(v)); setRunsPage(1) }}
                options={[
                  { value: '', label: t('fAll', '全部') },
                  { value: 'active', label: t('fActive', '进行中') },
                  { value: 'done', label: t('fDone', '已完成') },
                  { value: 'failed', label: t('fFailed', '失败') },
                ]} />
              {runs.length === 0 && <Card size="small"><Empty description={t('noRun', '还没有任务')} /></Card>}
              <Space direction="vertical" style={{ width: '100%' }}>
                {runs.map(r => runCard(r, true))}
              </Space>
              {runsTotal > 10 && (
                <div style={{ display: 'flex', justifyContent: 'flex-end', marginTop: 10 }}>
                  <Pagination size="small" current={runsPage} pageSize={10} total={runsTotal}
                    showSizeChanger={false} onChange={setRunsPage} />
                </div>
              )}
            </div>
          </div>
        </div>
      ) : (
        <div style={{ maxWidth: 760 }}>
          {stuAssigns.length === 0
            ? <Card size="small"><Empty description={t('noStuAssign', '老师还没有布置研学任务')} /></Card>
            : <Space direction="vertical" style={{ width: '100%' }}>
              {stuAssigns.map(a => {
                const mr = a.my_run
                return (
                  <Card key={a.id} size="small"
                    title={<Space>
                      <Tag color={a.done ? 'green' : mr && (mr.status === 'running' || mr.status === 'queued') ? 'blue' : 'default'}>
                        {a.done ? t('doneTag', '已完成') : mr ? t(`stt.${mr.status}`, mr.status) : t('notStarted', '未开始')}
                      </Tag>
                      <Text>{a.topic}</Text>
                    </Space>}>
                    {a.brief ? <Paragraph style={{ fontSize: 13 }}>{a.brief}</Paragraph> : null}
                    <Space direction="vertical" style={{ width: '100%' }}>
                      {mr && (mr.status === 'queued' || mr.status === 'running') && (
                        <>
                          <Progress percent={mr.status === 'running' ? (mr.stage === 'researching' ? 55 : mr.stage === 'reporting' || mr.stage === 'writing' ? 80 : 25) : 5} status="active" size="small" />
                          <Text type="secondary" style={{ fontSize: 12 }}>
                            {STAGE_KEYS[mr.stage || ''] ? t(STAGE_KEYS[mr.stage || '']) : (t('inQueue', '排队中'))}
                          </Text>
                        </>
                      )}
                      {mr?.status === 'failed' && <Text type="danger" style={{ fontSize: 12 }}>{t('failRetry', '研究失败了，可以再点一次开始研学重试')}</Text>}
                      {(!mr || mr.status === 'failed' || mr.status === 'cancelled') && (
                        <Button type="primary" icon={<RocketOutlined />} disabled={!status?.ready || studentClosed}
                          onClick={() => startStudent(a)}>
                          {mr ? t('restart', '重新开始研学') : t('startLearn', '开始研学')}
                        </Button>
                      )}
                      {mr && mr.status === 'done' && (
                        <Button icon={<EyeOutlined />} loading={viewing} onClick={() => openReport(mr)}>{t('viewReport', '查看报告')}</Button>
                      )}
                      {mr && (mr.status === 'queued' || mr.status === 'running') && (
                        <Text type="secondary" style={{ fontSize: 12 }}>{t('stuWait', '可以稍后再回来查看，进度会自动更新')}</Text>
                      )}
                    </Space>
                  </Card>
                )
              })}
            </Space>}
        </div>
      )}

      <Modal open={pubOpen} title={t('pubTitle', '布置研学任务')} onCancel={() => setPubOpen(false)}
        onOk={submitPub} okText={t('pub', '发布')} confirmLoading={busy} width={560}>
        <Space direction="vertical" style={{ width: '100%' }} size={10}>
          <Space.Compact style={{ width: '100%' }}>
            <Input placeholder={t('phIdea', '给 AI 一句话知识点或想法（如：光的折射、社区垃圾分类）')}
              value={idea} onChange={e => setIdea(e.target.value)} maxLength={200} />
            <Button icon={<ThunderboltOutlined />} loading={assisting} onClick={doAssist}>{t('assistBtn', 'AI 辅助')}</Button>
          </Space.Compact>
          <Input placeholder={t('phPubTopic', '研究任务主题（学生看到的标题，如：我身边的光合作用）')}
            value={pTopic} onChange={e => setPTopic(e.target.value)} maxLength={200} />
          <Input.TextArea rows={3} placeholder={t('phPubBrief', '任务说明（可选）：研究目标、交付要求、评价口径')}
            value={pBrief} onChange={e => setPBrief(e.target.value)} maxLength={1000} />
          <Radio.Group value={pDepth} onChange={e => setPDepth(e.target.value)} size="small">
            <Radio.Button value="standard">{t('dStd', '标准')}</Radio.Button>
            <Radio.Button value="quick">{t('dQuick', '快速')}</Radio.Button>
          </Radio.Group>
          <Select mode="multiple" placeholder={t('gradePh', '年级（必选）')} value={pGrades}
            onChange={v => { setPGrades(v); setPClasses([]) }}
            options={gradeOpts.map(g => ({ value: g, label: g }))} style={{ width: '100%' }} />
          <Select mode="multiple" allowClear placeholder={t('classPh', '班级（留空=全年级）')} value={pClasses}
            onChange={setPClasses} options={classOpts.map(c => ({ value: c, label: c }))} style={{ width: '100%' }} />
          <Alert type="info" showIcon message={t('pubNote', '发布后学生在「研学伙伴」分区看到任务并自行开始；每份报告由本地引擎生成，按并发数排队。')} />
        </Space>
      </Modal>

      <Modal open={!!detailAssign} title={detailAssign?.topic} footer={null} onCancel={() => setDetailAssign(null)} width={640}>
        {detailRuns.length === 0 && <Empty description={t('noStudentRun', '还没有学生开始研究')} />}
        <Space direction="vertical" style={{ width: '100%' }}>
          {detailRuns.map(r => (
            <Card key={r.id} size="small" type="inner"
              title={<Space><Tag color={r.status === 'done' ? 'green' : r.status === 'failed' ? 'red' : 'blue'}>{t(`stt.${r.status}`, r.status)}</Tag>{r.owner_name}</Space>}
              extra={r.status === 'done' ? <a onClick={() => openReport(r)}>{t('viewReport', '查看报告')}</a> : null} />
          ))}
        </Space>
      </Modal>

      <Modal open={!!viewRun} onCancel={() => { setViewRun(null); setViewFull(false) }} footer={null}
        width={viewFull ? '100vw' : 960}
        style={viewFull ? { top: 0, left: 0, margin: 0, padding: 0, maxWidth: '100vw', paddingBottom: 0 } : { top: 20, paddingBottom: 0 }}
        styles={{
          content: viewFull ? { borderRadius: 0, padding: 0 } : undefined,
          body: viewFull
            ? { height: 'calc(100vh - 55px)', padding: 0, overflow: 'auto' }
            : { height: 'min(80vh, 760px)', padding: '6px 12px', overflow: 'auto' },
        }}
        title={
          <div style={{ display: 'flex', alignItems: 'center', gap: 10, paddingInlineEnd: 40 }}>
            <Text strong ellipsis style={{ flex: 1, minWidth: 0 }}>{viewRun?.topic}</Text>
            {viewRun ? (
              <Button size="small" icon={<DownloadOutlined />} href={`/api/deeptutor/runs/${viewRun.id}/download`}>
                {t('download', '下载')}
              </Button>
            ) : null}
            <Button size="small" type="text"
              icon={viewFull ? <FullscreenExitOutlined /> : <FullscreenOutlined />}
              onClick={() => setViewFull(v => !v)} title={viewFull ? t('exitFull', '退出全屏') : t('full', '全屏')} />
          </div>
        }>
        {(() => {
          if (!viewRun?.result) return null
          const { body, fenced } = stripFence(viewRun.result)
          const isHtml = viewRun.kind === 'visualize' && (fenced ? /^\s*</.test(body) : body.trim().startsWith('<'))
          return isHtml ? (
            <iframe title="viz" sandbox="allow-scripts" srcDoc={body}
              style={{ width: '100%', height: '100%', display: 'block', border: viewFull ? 'none' : '1px solid var(--border-color)', borderRadius: viewFull ? 0 : 8, background: '#fff' }} />
          ) : (
            <div className="dt-report" style={{ lineHeight: 1.7, padding: viewFull ? '8px 28px' : 0 }}>
              <ReactMarkdown remarkPlugins={[remarkGfm, remarkMath]}>{body}</ReactMarkdown>
            </div>
          )
        })()}
      </Modal>
    </div>
  )
}
