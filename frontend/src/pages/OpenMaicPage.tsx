/** 互动课堂 · OpenMAIC 云引擎（教师端分区）。
 *  引擎启用与参数设置归管理员，统一在「系统配置 → AI → 外部引擎」；访问码走系统环境变量。
 *  本页只做：状态展示（只读）+ 生成向导 + 任务/产物管理。 */
import { useCallback, useEffect, useRef, useState } from 'react'
import type { CSSProperties } from 'react'
import { useTranslation } from 'react-i18next'
import { useNavigate } from 'react-router-dom'
import {
  Alert, Button, Card, Checkbox, Drawer, Dropdown, Empty, Input, Pagination, Progress, Segmented, Space, Tag, Tooltip, Typography, Upload,
} from 'antd'
import { message, modalApi } from '../utils/feedback'
import { authedFileUrl } from '../api/client'
import {
  BulbOutlined, CloseOutlined, CloudDownloadOutlined, CopyOutlined, DeleteOutlined, DownloadOutlined,
  ExportOutlined, EyeOutlined,
  BookOutlined, InfoCircleOutlined, LoadingOutlined, PaperClipOutlined, ReloadOutlined, RobotOutlined,
  SyncOutlined, ThunderboltOutlined,
} from '@ant-design/icons'
import { openmaicApi } from '../api/openmaic'
import type { OpenmaicClassroom, OpenmaicKbInfo, OpenmaicKbPreview, OpenmaicMaterialCaps, OpenmaicStatus } from '../api/openmaic'
import ArchiveReader from '../components/openmaic/ArchiveReader'
import RequirementAssistModal from '../components/openmaic/RequirementAssistModal'
import ImportCloudModal from '../components/openmaic/ImportCloudModal'
import PageHeader from '../components/PageHeader'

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
/** 附件条目（仅本地态）：拿到 materialId 才能随任务一起提交 */
type MatItem = {
  uid: string; name: string; bytes: number; percent: number
  state: 'uploading' | 'ready' | 'error'
  materialId?: string; extraction?: string; error?: string
}

let matSeq = 0
/** 附件队列的本地 key：放在模块作用域生成，组件体里调 Date.now()/Math.random() 会踩 purity 规则 */
const nextMatUid = () => `m${++matSeq}-` + Date.now().toString(36)

const fmtSize = (bytes: number) => (bytes >= 1048576
  ? `${(bytes / 1048576).toFixed(1)} MB` : `${Math.max(1, Math.round(bytes / 1024))} KB`)

const rawPreStyle: CSSProperties = {
  maxHeight: '78vh', overflow: 'auto', background: 'rgba(0,0,0,.04)', padding: 12, borderRadius: 8, fontSize: 12,
}

/** 文库里的文档名很长（"第一章 走进技术世界（知识清单）通用技术苏教版2019必修1"），
 *  摘要行原样拼两个就糊成两三行。这里只留前 12 字，完整清单交给 tooltip 与预览抽屉。 */
const shortDoc = (s?: string, n = 12) => {
  const x = (s || '').replace(/\s+/g, ' ').trim()
  return x.length > n ? x.slice(0, n) + '…' : x
}

/** 知识库素材增强状态 → 界面文案键（与后端 kb_bridge.py 的取值一一对应） */
const KB_STATE_KEYS: Record<string, string> = {
  ready: 'kbStReady', no_hits: 'kbStNoHits', timeout: 'kbStTimeout', disabled: 'kbStDisabled',
  failed: 'kbStFailed', upload_failed: 'kbStUploadFailed', off: 'kbStOff',
}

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
  const [archiveView, setArchiveView] = useState<'read' | 'json'>('read')
  const [matCaps, setMatCaps] = useState<OpenmaicMaterialCaps | null>(null)
  const [mats, setMats] = useState<MatItem[]>([])
  // 队列以 ref 为准：一次多选时 antd 会对每个文件连续调 beforeUpload，闭包里的 mats 还是同一帧快照，
  // 只用 state 判"最多 5 个"和合计体积会一起失效，6 个文件全挤进上传队列。
  // 知识库素材增强：开关默认值跟随系统配置（老师手动改过之后就不再被轮询覆盖）
  const [kbInfo, setKbInfo] = useState<OpenmaicKbInfo | null>(null)
  const [kbOn, setKbOn] = useState(false)
  const kbTouched = useRef(false)
  const [kbPrev, setKbPrev] = useState<OpenmaicKbPreview | null>(null)
  const [kbPrevBusy, setKbPrevBusy] = useState(false)
  const [kbDrawer, setKbDrawer] = useState(false)
  const matsRef = useRef<MatItem[]>([])
  const setMatsSync = (next: MatItem[]) => { matsRef.current = next; setMats(next) }
  const patchMat = (uid: string, patch: Partial<MatItem>) =>
    setMatsSync(matsRef.current.map(x => (x.uid === uid ? { ...x, ...patch } : x)))
  const [assistOpen, setAssistOpen] = useState(false)
  const [importOpen, setImportOpen] = useState(false)
  const [tplKey, setTplKey] = useState('')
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
      setKbInfo(st.kb ?? null)
      // 默认值跟系统配置，但知识库本身没就绪就别预勾选——勾着却灰着、提交时又
      // 报"知识库未启用"，比一开始就没勾更容易让人以为功能坏了
      if (!kbTouched.current) setKbOn(!!(st.kb?.enhance_default && st.kb?.ready))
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
    // 空闲时 20s → 60s：该页 refresh 每次打 status + list 两个请求（常驻标签页 3 次/分 → 1 次/分）
    const tm = setInterval(refresh, active ? 5000 : 60000)
    return () => clearInterval(tm)
  }, [refresh, listPage, listStatus, rows.map(r => r.status).join(',')])

  // 附件能力（格式白名单 / 数量体积上限）来自云端 capabilities，引擎就绪后拉一次
  useEffect(() => {
    if (!status?.enabled || !status?.configured || matCaps) return
    openmaicApi.materialCaps().then(setMatCaps).catch(() => setMatCaps(null))
  }, [status?.enabled, status?.configured, matCaps])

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
    setTplKey(tp.key)
    const text = t(`tpl.${tp.key}`, '主题：') + tp.suffix
    setReq(text)
    dropKbPreview()   // 换了主题就是换了检索对象，旧资料包不能再挂着
    setTimeout(() => {
      const el = taRef.current?.resizableTextArea?.textArea as HTMLTextAreaElement | undefined
      if (!el) return
      el.focus()
      const m = text.match(/\{[^}]+\}/)
      if (m) { const i0 = text.indexOf(m[0]); el.setSelectionRange(i0, i0 + m[0].length) }
    }, 0)
  }

  /** 附件可用槽位：知识库增强开着时预留 1 个给资料包（与后端 _kb_slot_left 同口径） */
  const attachCap = Math.max(0, (matCaps?.maxCount ?? 5) - (kbOn && kbInfo?.slot_reserve ? 1 : 0))

  const addMaterial = async (file: File) => {
    const queue = matsRef.current
    const maxCount = attachCap
    if (queue.length >= maxCount) {
      message.warning(kbOn && kbInfo?.slot_reserve
        ? t('matMaxKb', '附件最多 {{n}} 个：知识库增强占用 1 个素材槽（云端上限 {{cap}} 个）',
            { n: maxCount, cap: matCaps?.maxCount ?? 5 })
        : t('matMax', '附件最多 {{n}} 个', { n: maxCount })); return false
    }
    const lower = file.name.toLowerCase()
    const exts = (matCaps?.accept || '').split(',').map(x => x.trim()).filter(Boolean)
    if (exts.length && !exts.some(e => lower.endsWith(e.toLowerCase()))) {
      message.warning(t('matBadType', '云端不支持这种附件，支持：{{exts}}', { exts: exts.join(' ') })); return false
    }
    const isMedia = /^(image|video|audio)\//.test(file.type)
    const limit = isMedia ? (matCaps?.maxMediaBytes ?? 134217728) : (matCaps?.maxDocumentBytes ?? 134217728)
    if (file.size > limit) {
      message.warning(t('matTooBig', '{{name}} 超过单文件上限 {{limit}}', { name: file.name, limit: fmtSize(limit) }))
      return false
    }
    if (matCaps?.maxTotalBytes && queue.reduce((a, m) => a + m.bytes, 0) + file.size > matCaps.maxTotalBytes) {
      message.warning(t('matTotal', '附件合计超过 {{limit}}，请先去掉几个', { limit: fmtSize(matCaps.maxTotalBytes) }))
      return false
    }
    const uid = nextMatUid()
    setMatsSync([...queue, { uid, name: file.name, bytes: file.size, percent: 0, state: 'uploading' }])
    try {
      const r = await openmaicApi.uploadMaterial(file, p => patchMat(uid, { percent: p }))
      patchMat(uid, { state: 'ready', percent: 100, materialId: r.material_id, extraction: r.extraction })
      if (r.extraction === 'extracting') pollMaterial(uid, r.material_id)
    } catch (e: any) {
      patchMat(uid, {
        state: 'error',
        error: String(e?.response?.data?.detail || e?.message || t('matFail', '上传失败')),
      })
    }
    return false
  }

  /** 云端解析是异步的：轮几下把"解析中"变成"已就绪"。解析没完不拦提交，附件只是参考素材 */
  const pollMaterial = async (uid: string, materialId: string) => {
    for (let i = 0; i < 8; i++) {
      await new Promise(r => setTimeout(r, 2500))
      try {
        const st = await openmaicApi.materialStatus(materialId)
        if (st.extraction !== 'extracting') {
          patchMat(uid, { extraction: st.extraction })
          return
        }
      } catch { return }
    }
  }

  const dropMaterial = async (item: MatItem) => {
    setMatsSync(matsRef.current.filter(x => x.uid !== item.uid))
    if (item.materialId) {
      try { await openmaicApi.deleteMaterial(item.materialId) } catch { /* 云端 24h 自动回收 */ }
    }
  }

  /** 导出走后端：GET /archive/export 直接回文件（Content-Disposition）。
   *  不用前端 Blob + a.click()：Electron 与内嵌 WebView 解析不到 blob URL 时，
   *  落盘会是一个 0 字节的空文件（本仓库其它下载也是 ?token= + 文件 URL 这个口径）。 */
  const archiveExportUrl = (fmt: 'html' | 'json', inline = false) =>
    authedFileUrl(`/api/openmaic/classrooms/${archiveOpen?.id}/archive/export?fmt=${fmt}&disp=${inline ? 'inline' : 'attach'}`)

  const exportArchive = (kind: 'html' | 'json' | 'preview') => {
    if (!archiveOpen) return
    if (kind === 'preview') {
      const w = window.open(archiveExportUrl('html', true), '_blank')
      if (!w) message.warning(t('arExBlocked', '浏览器拦住了新窗口，请允许弹出窗口后重试'))
      return
    }
    const url = archiveExportUrl(kind)
    // 隐藏 iframe 触发下载：不离开当前页，也不依赖 blob；响应头是 attachment，浏览器只会存文件
    const ifr = document.createElement('iframe')
    ifr.style.display = 'none'
    ifr.setAttribute('aria-hidden', 'true')
    ifr.src = url
    document.body.appendChild(ifr)
    setTimeout(() => ifr.remove(), 60_000)
    message.success(kind === 'json'
      ? t('arExJsonSent', '存档 JSON 正在下载（备份 / 离线迁移用）')
      : t('arExHtmlSent', '教案 HTML 正在下载，双击即可打开'))
  }

  const kbStateText = (s?: string) => (s && KB_STATE_KEYS[s] ? t(KB_STATE_KEYS[s]) : (s || ''))
  const kbDocNames = Array.from(new Set((kbPrev?.refs || []).map(x => x.doc_name)))

  /** 预览知识库资料包：只检索+渲染，不上传、不入库、不占生成额度 */
  const runKbPreview = async () => {
    const text = req.trim()
    if (text.length < 4) { message.warning(t('needLonger', '请至少写 4 个字：讲什么、给谁上、讲到什么程度')); return }
    setKbPrevBusy(true)
    try {
      setKbPrev(await openmaicApi.kbPreview(text))
    } catch (e: any) {
      setKbPrev(null)
      message.error(e?.response?.data?.detail || t('kbPrevFail', '知识库预览失败'))
    } finally { setKbPrevBusy(false) }
  }

  /** 需求一改，之前的预览就过期了，别让老师看着旧正文提交新需求 */
  const dropKbPreview = () => { if (kbPrev || kbPrevBusy) { setKbPrev(null); setKbPrevBusy(false) } }

  const submit = async () => {
    const text = req.trim()
    if (text.length < 4) { message.warning(t('needLonger', '请至少写 4 个字：讲什么、给谁上、讲到什么程度')); return }
    if (matsRef.current.some(m => m.state === 'uploading')) { message.warning(t('matBusy', '附件还在上传，稍等两秒再提交')); return }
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
      const ids = matsRef.current
        .filter(m => m.state === 'ready' && m.materialId).map(m => m.materialId as string)
      // 必须显式传布尔：省略键会被后端当成"跟随系统默认（开）"，取消勾选就白取消了
      const resp = await openmaicApi.create(text, undefined, ids, kbOn)
      const row = resp.classroom
      if (resp.deduped) {
        // 上一次提交其实成功了（多半是网络抖动或超时假报错），别再烧一次日额度
        message.warning(t('dupToast', '这条需求刚刚已经提交过了，云端正在生成中，没有重复扣额度'))
        setReq('')
        setKbPrev(null)
        setMatsSync([])   // 去重命中说明那批附件已经交上去了，输入区要一起收干净
        refresh()
        return
      }
      setReq('')
      if (ids.length) setMatsSync([])
      setKbPrev(null)
      if (listPage === 1 && !listStatus) setRows(prev => [row, ...prev])
      refresh()
      const st = resp.kb?.state ?? ''
      if (st === 'ready') {
        message.success(t('kbQueuedToast',
          '已排队：挂上 {{docs}} 篇教材的 {{refs}} 条原文（{{chars}} 字），云端生成时会当源文档参考',
          { docs: row.kb_docs ?? 0, refs: (row.kb_refs || []).length, chars: row.kb_chars ?? 0 }))
      } else if (st && st !== 'off') {
        message.info(t('kbSkipToast', '知识库这次没帮上（{{why}}），仍按原需求生成', { why: kbStateText(st) }))
      } else {
        message.success(t('queuedToast', '已排队，云端开始生成后会分步推进（约 5~15 分钟）'))
      }
    } catch (e: any) {
      message.error(e?.response?.data?.detail || t('submitFail', '提交失败'))
    } finally { setSubmitting(false) }
  }

  const doSync = async () => {
    setSyncing(true)
    try {
      const r = await openmaicApi.reconcile()
      message.success(t('syncDone', { checked: r.checked ?? 0, updated: r.updated ?? 0 }))
      refresh()
    } catch (e: any) {
      message.error(e?.response?.data?.detail || t('syncFail', '对账失败'))
    } finally { setSyncing(false) }
  }

  const registerLesson = (row: OpenmaicClassroom) => {
    modalApi.confirm({
      title: t('regTitle', '登记到我的网页？'),
      content: (
        <div>
          <div style={{ marginBottom: 6 }}>{t('regBody', '将生成课程入口页并登记进「我的网页」。')}</div>
          <Text type="secondary" style={{ fontSize: 12 }}>{t('regBody2', '要让学生看到，请在资源管理点「共享」，或在课程知识点中绑定该资源。')}</Text>
        </div>
      ),
      okText: t('regOk', '登记'), onOk: async () => {
        try {
          const r = await openmaicApi.publish(row.id)
          setRows(prev => prev.map(x => (x.id === r.classroom.id ? { ...x, ...r.classroom, share_state: 'registered' } : x)))
          message.success(t('regDone', '已登记到我的网页，可在资源管理共享或绑定知识点'))
        } catch (e: any) { message.error(e?.response?.data?.detail || t('pubFail', '操作失败')) }
      },
    })
  }

  const doUnpublish = async (row: OpenmaicClassroom) => {
    modalApi.confirm({
      title: t('unpubTitle', '移除登记？'),
      content: t('unpubBody', '将从资源管理移除该课程入口；云端课程库保留，可随时重新登记。'),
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
    setArchiveOpen(row); setArchiveJson(t('loading', '加载中…')); setArchiveData(null); setArchiveView('read')
    try {
      const a = await openmaicApi.archive(row.id)
      setArchiveData(a)
      setArchiveJson(JSON.stringify(a, null, 2))
    } catch {
      // 未归档 → 触发一次回收再读
      try {
        await openmaicApi.runArchive(row.id)
        { const a = await openmaicApi.archive(row.id); setArchiveData(a); setArchiveJson(JSON.stringify(a, null, 2)) }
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

  const activeCount = rows.filter(r => r.status === 'queued' || r.status === 'running').length

  return (
    <div>
      <PageHeader
        icon={<RobotOutlined />}
        title={t('title', '互动课堂')}
        subtitle={t('headerSub', 'OpenMAIC 云端引擎 · 一句话生成互动课件，登记后即可共享给学生')}
        extra={(
          <>
            {statusPill()}
            {status?.enabled && (
              <Tooltip title={t('quotaTip', 'OpenMAIC 云端按访问码限额，每日重置')}>
                <Tag style={{ marginInlineEnd: 0 }}>{t('quota', '今日 {{used}}/{{limit}}', { used: status.today_used, limit: status.today_limit })}</Tag>
              </Tooltip>
            )}
            <Button icon={<ReloadOutlined />} onClick={refresh}>{t('refresh', '刷新')}</Button>
            <Tooltip title={t('syncViewsTip', '汇总学生访问次数（本地入口日志为主，云端参考值一并更新）')}>
              <Button type="text" icon={<SyncOutlined spin={syncing} />} onClick={doSync} aria-label={t('syncViews', '刷新访问统计')} />
            </Tooltip>
            <Tooltip title={t('impTip', '把在 open.maic.chat 里已经做好的课登记进来，就能在本页打开、存档、共享给学生；不占生成额度')}>
              <Button icon={<CloudDownloadOutlined />} onClick={() => setImportOpen(true)}
                disabled={!status?.enabled || !status?.configured}>{t('impBtn2', '导入云端课程')}</Button>
            </Tooltip>
          </>
        )}
      >
        <div style={{ display: 'flex', alignItems: 'center', gap: 12, flexWrap: 'wrap' }}>
          <Segmented
            value={listStatus}
            onChange={v => { setListStatus(String(v)); setListPage(1) }}
            options={[
              { value: '', label: t('fAll', '全部') },
              { value: 'active', label: t('fActive', '进行中') },
              { value: 'succeeded', label: t('fDone', '已完成') },
              { value: 'failed', label: t('fFailed', '失败') },
            ]}
          />
          <Text type="secondary" style={{ fontSize: 12 }}>
            {t('totalN', '共 {{n}} 条', { n: total })}
            {activeCount > 0 ? ` · ${t('activeN', '{{n}} 个生成中', { n: activeCount })}` : ''}
          </Text>
          <Text type="secondary" style={{ fontSize: 12, marginLeft: 'auto' }}>
            {t('autoRefresh', '生成进度自动刷新')}
          </Text>
        </div>
      </PageHeader>

      {!status?.enabled && (
        <Alert type="info" showIcon style={{ marginBottom: 12 }}
          message={amAdmin
            ? t('offAdmin', '互动课堂由 OpenMAIC 云提供（默认关闭）。请到「系统配置 → AI → 外部引擎 · OpenMAIC」开启；访问码设置为系统环境变量 OPENMAIC_API_KEY。')
            : t('offTeacher', '互动课堂未启用，请联系管理员在系统配置中开启。')} />
      )}

      <div style={{ display: 'flex', gap: 16, flexWrap: 'wrap', alignItems: 'flex-start' }}>
        <div style={{ flex: '1 1 340px', minWidth: 320, maxWidth: 520 }}>
          <Card size="small" style={{ borderRadius: 10 }}
            title={(
              <Space size={8}>
                <ThunderboltOutlined style={{ color: 'var(--primary-color)' }} />
                <span>{t('newTask', '新建互动课堂')}</span>
              </Space>
            )}>
            <Space direction="vertical" style={{ width: '100%' }}>
              <div style={{ fontSize: 12, color: 'var(--text-secondary)', marginTop: -2 }}>
                {t('quickStartHint', '选一个模板，填入需求骨架')}
              </div>
              <Space wrap size={4}>
                {TEMPLATES.map(tp => (
                  <Tag key={tp.key} style={{ cursor: 'pointer' }} color="blue"
                    onClick={() => applyTemplate(tp)}>
                    {t(`tplName.${tp.key}`, tp.key)}
                  </Tag>
                ))}
              </Space>
              <Input.TextArea rows={6} value={req} maxLength={2000} showCount
                onChange={e => { setReq(e.target.value); dropKbPreview() }}
                placeholder={t('reqPh', '例：为高一学生制作一节《牛顿运动定律》单元导学互动课，3~5 个场景，含随堂小测与一个生活情境仿真')} />
              <Space wrap size={6} style={{ marginTop: -2 }}>
                <Tooltip title={t('assistTip', '写一句想法就行，AI 帮你扩成云端看得懂的需求。走系统配置的大模型，不占 OpenMAIC 额度')}>
                  <Button size="small" type="link" style={{ paddingInline: 6 }} icon={<BulbOutlined />}
                    onClick={() => setAssistOpen(true)}>{t('assistBtn', 'AI 帮我写')}</Button>
                </Tooltip>
                <Upload multiple showUploadList={false}
                  accept={matCaps?.accept || '.pdf,.docx,.pptx,.xlsx,.txt,.md,.png,.jpg,.jpeg,.webp,.mp3,.wav,.m4a,.aac,.mp4,.mov,.webm'}
                  beforeUpload={file => addMaterial(file as File)}>
                  <Tooltip title={t('matTip2', '上传课件、讲义、教材片段、图片音视频，云端生成时会参考（本次最多 {{n}} 个）', { n: attachCap })}>
                    <Button size="small" type="text" icon={<PaperClipOutlined />}>{t('matBtn', '添加素材')}</Button>
                  </Tooltip>
                </Upload>
                <Tooltip title={!kbInfo?.ready
                  ? t('kbOffTip', '知识库还没就绪：需要「系统配置 → 知识库」里开启云端检索或上传本地文库。知识库里的教材原文会打包成素材随任务提交给云端，不额外占用生成额度')
                  : t('kbOnTip', '提交时先检索教师知识库，把命中的教材原文打包成一份素材随任务提交，让场景、例题、随堂题贴着你自己的书；占用 1 个素材槽，不额外消耗生成额度。注意教材原文会出网到 open.maic.chat')}>
                  <Checkbox checked={kbOn} disabled={!kbInfo?.ready}
                    onChange={e => {
                      kbTouched.current = true
                      setKbOn(e.target.checked)
                      setKbPrev(null)
                      // 勾选会把附件上限降到 4：已经挂了 5 个的话当场说清，别等点"生成"才被拦
                      const cap = Math.max(0, (matCaps?.maxCount ?? 5) - (e.target.checked && kbInfo?.slot_reserve ? 1 : 0))
                      if (matsRef.current.length > cap) {
                        message.warning(t('matOverCap', '附件已有 {{n}} 个，开启增强后最多带 {{cap}} 个（资料包占 1 槽），请先去掉 {{drop}} 个',
                          { n: matsRef.current.length, cap, drop: matsRef.current.length - cap }))
                      }
                    }}>
                    <span style={{ fontSize: 13 }}><BookOutlined /> {t('kbBtn', '知识库增强')}</span>
                  </Checkbox>
                </Tooltip>
              </Space>
              {kbOn && (
                <div style={{ fontSize: 12, lineHeight: '20px', color: '#7a869a', marginTop: -4 }}>
                  {kbPrevBusy ? (
                    <span><LoadingOutlined spin /> {t('kbPrevBusy', '正在检索知识库，稍等…')}</span>
                  ) : kbPrev ? (
                    <Space wrap size={4}>
                      <Tag color={kbPrev.state === 'ready' ? 'green' : 'orange'} style={{ marginInlineEnd: 0 }}>
                        {kbStateText(kbPrev.state)}
                      </Tag>
                      {kbPrev.refs.length > 0 && (
                        <Text type="secondary" style={{ fontSize: 12 }}>
                          {t('kbPrevSum', '{{docs}} 篇 · {{n}} 条 · {{chars}} 字',
                            { docs: kbPrev.docs, n: kbPrev.refs.length, chars: kbPrev.chars })}
                        </Text>
                      )}
                      {kbPrev.refs.length > 0 && (
                        <Button size="small" type="link" style={{ paddingInline: 2 }}
                          onClick={() => setKbDrawer(true)}>{t('kbView', '看原文')}</Button>
                      )}
                      <Button size="small" type="link" style={{ paddingInline: 2 }}
                        onClick={runKbPreview}>{t('kbRetry', '重新检索')}</Button>
                      {kbPrev.refs.length > 0 && kbDocNames.length > 0 && (
                        <Tooltip
                          overlayStyle={{ maxWidth: 460 }}
                          title={(
                            <div style={{ fontSize: 12, lineHeight: '20px' }}>
                              {kbPrev.refs.map(x => (
                                <div key={x.no}>〔资料{x.no}〕《{x.doc_name}》{x.title ? ' · ' + x.title : ''}</div>
                              ))}
                            </div>
                          )}>
                          <Text type="secondary" ellipsis
                            style={{ fontSize: 12, maxWidth: 190, display: 'inline-block', verticalAlign: 'bottom' }}>
                            {kbDocNames.length === 1
                              ? '《' + shortDoc(kbDocNames[0]) + '》'
                              : t('kbPrevDocs', '《{{first}}》等 {{n}} 篇', { first: shortDoc(kbDocNames[0]), n: kbDocNames.length })}
                          </Text>
                        </Tooltip>
                      )}
                    </Space>
                  ) : (
                    <span>
                      {t('kbIdleHint', '提交时自动检索教材原文，打包成一份素材一起发给云端。')}
                      <Button size="small" type="link" style={{ paddingInline: 2 }}
                        onClick={runKbPreview}>{t('kbPreviewBtn', '先看看检索到什么')}</Button>
                    </span>
                  )}
                </div>
              )}
              {mats.length > 0 && (
                <Space direction="vertical" size={2} style={{ width: '100%' }}>
                  {mats.map(m => (
                    <div key={m.uid} style={{ display: 'flex', alignItems: 'center', gap: 6 }}>
                      <Tag color={m.state === 'error' ? 'red' : m.state === 'ready' ? 'green' : 'blue'}
                        style={{ marginInlineEnd: 0, minWidth: 46, textAlign: 'center' }}>
                        {m.state === 'uploading' ? `${m.percent}%`
                          : m.state === 'error' ? t('matErr', '失败')
                            : m.extraction === 'extracting' ? t('matParsing', '解析中') : t('matReady', '已就绪')}
                      </Tag>
                      <Tooltip title={m.error || `${m.name} · ${fmtSize(m.bytes)}`}>
                        <Text ellipsis style={{ flex: 1, fontSize: 12 }}>{m.name}</Text>
                      </Tooltip>
                      <Button size="small" type="text" icon={<CloseOutlined />}
                        aria-label={t('matRemove', '移除')} onClick={() => dropMaterial(m)} />
                    </div>
                  ))}
                </Space>
              )}
              <Tooltip title={t('egressTip', '需求描述和附件都会发送到 open.maic.chat，别放学生个人信息')}>
                <Text type="secondary" style={{ fontSize: 12, lineHeight: '18px' }}>
                  <InfoCircleOutlined style={{ marginRight: 4 }} />
                  {t('egressNote2', '提交后由 open.maic.chat 云端生成，通常 2~15 分钟（场景越多越久）')}
                </Text>
              </Tooltip>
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
          {total === 0 && (
            <Card size="small" style={{ borderRadius: 10 }}>
              <Empty description={t('empty', '还没有课堂任务')} />
              <Paragraph type="secondary" style={{ textAlign: 'center', fontSize: 12, marginBottom: 0 }}>
                {t('flowHint', '流程：写需求 → 云端生成 → 登记到我的网页 → 在资源管理共享给学生或绑定课程知识点')}
              </Paragraph>
            </Card>
          )}
          <Space direction="vertical" style={{ width: '100%' }}>
            {rows.map(r => {
              const pct = r.status === 'succeeded' ? 100
                : r.scenes_total ? Math.round(((r.scenes_done || 0) / r.scenes_total) * 100)
                : r.status === 'queued' ? 3 : 10
              return (
                <Card key={r.id} size="small" style={{ width: '100%', borderRadius: 10 }}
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
                      {!r.job_id && !r.run_id ? (
                        <Tooltip title={t('importedTip', '这门课是在 open.maic.chat 里做好后导入的，不经过本页生成')}>
                          <Tag color="blue" style={{ marginInlineEnd: 0 }}>{t('importedTag', '云端导入')}</Tag>
                        </Tooltip>
                      ) : r.status === 'succeeded' && r.finished_at && r.created_at ? (
                        <Text type="secondary" style={{ fontSize: 12 }}>{t('took', '用时 {{t}}', { t: fmtDur(r.finished_at - r.created_at) })}</Text>
                      ) : null}
                      {(r.view_count ?? 0) > 0 && (
                        <Tooltip title={t('viewsTip2', '学生访问统计（{{n}} 次/{{u}} 人，15 分钟自动对账）', { n: r.view_count, u: r.viewer_count ?? 0 })}>
                          <Text type="secondary" style={{ fontSize: 12 }}><EyeOutlined /> {r.view_count} 次 · {r.viewer_count ?? 0} 人</Text>
                        </Tooltip>
                      )}
                      {r.kb_state === 'ready' ? (
                        <Tooltip title={t('kbTagTip', '本课依据的教材原文：{{list}}',
                          { list: (r.kb_refs || []).slice(0, 3).map(x => '《' + x.doc_name + '》' + (x.title || '')).join('；') })}>
                          <Text type="secondary" style={{ fontSize: 12 }}>
                            <BookOutlined /> {t('kbTag', '知识库 {{docs}} 篇/{{n}} 条',
                              { docs: r.kb_docs ?? 0, n: (r.kb_refs || []).length })}
                          </Text>
                        </Tooltip>
                      ) : r.kb_state && r.kb_state !== 'off' ? (
                        <Tooltip title={t('kbTagSkipTip', '知识库增强已开启但这次没挂上素材：{{why}}', { why: kbStateText(r.kb_state) })}>
                          <Text type="secondary" style={{ fontSize: 12 }}><BookOutlined /> {kbStateText(r.kb_state)}</Text>
                        </Tooltip>
                      ) : null}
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
                          <Tooltip title={t('sharedTip', '学生已可通过资源管理/课程绑定访问')}>
                            <Tag color="green" style={{ lineHeight: '30px', marginInlineEnd: 0 }}>
                              {t('sharedTag', '已共享')} · {r.share_desc}
                            </Tag>
                          </Tooltip>
                        ) : r.share_state === 'registered' ? (
                          <Tooltip title={t('regOnlyTip', '仅你自己可见。到资源管理共享或绑定知识点后学生才可见')}>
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
                          <Button size="small" type="primary" ghost onClick={() => registerLesson(r)}>{t('publishBtn', '登记到我的网页')}</Button>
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
                                  {/* 教师看不到勾选框，就把「云端保留」并进正文，一行说完，不重复啰嗦 */}
                                  <div style={{ marginBottom: 8 }}>
                                    {amAdmin
                                      ? t('delBody2', '将删除本地记录、归档与发布入口。')
                                      : t('delBodyTeacher', '只删本地记录、归档与发布入口，云端课程保留。')}
                                  </div>
                                  {amAdmin && (
                                    <Checkbox onChange={e => { purgeCloud = e.target.checked }}>
                                      {t('delCloudOpt', '同时删除云端课程（open.maic.chat 上不可恢复）')}
                                    </Checkbox>
                                  )}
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


      <Drawer title={t('archiveTitle', '课堂内容存档')} width={780} open={!!archiveOpen}
        onClose={() => setArchiveOpen(null)}
        extra={archiveData ? (
          <Space size={6}>
            <Segmented size="small" value={archiveView}
              onChange={v => setArchiveView(v as 'read' | 'json')}
              options={[
                { value: 'read', label: t('arTabRead', '阅读视图') },
                { value: 'json', label: t('arTabJson', '原始 JSON') },
              ]} />
            <Space.Compact size="small">
              <Tooltip title={t('arExOpenTip', '新标签页打开教案，可直接打印或存成 PDF，不用下载文件')}>
                <Button icon={<EyeOutlined />} onClick={() => exportArchive('preview')}>
                  {t('arExOpen', '打开教案')}
                </Button>
              </Tooltip>
              <Dropdown
                placement="bottomRight"
                menu={{
                  items: [
                    { key: 'html', label: t('arExHtml', '下载教案 HTML（双击即开、可打印）') },
                    { key: 'json', label: t('arExJson', '下载存档 JSON（备份 / 离线迁移）') },
                  ],
                  onClick: ({ key }) => exportArchive(key as 'html' | 'json'),
                }}
              >
                <Button icon={<DownloadOutlined />} aria-label={t('arDownload', '下载')} />
              </Dropdown>
            </Space.Compact>
          </Space>
        ) : undefined}>
        {archiveData && archiveView === 'read'
          ? <ArchiveReader key={archiveOpen?.id} data={archiveData} />
          : <pre style={rawPreStyle}>{archiveJson}</pre>}
      </Drawer>

      <RequirementAssistModal open={assistOpen} seed={req} template={tplKey}
        onClose={() => setAssistOpen(false)} onUse={text => { setReq(text); dropKbPreview() }} />

      {/* 知识库资料包预览：正文就是提交时挂给云端的那份素材，逐字对着看 */}
      <Drawer open={kbDrawer} onClose={() => setKbDrawer(false)} width={720}
        title={t('kbDrawerTitle', '知识库资料包（将作为素材提交给云端）')}
        extra={kbPrev ? <Text type="secondary" style={{ fontSize: 12 }}>
          {t('kbDrawerMeta', '{{n}} 条 · {{docs}} 篇 · {{chars}} 字 · 检索 {{ms}} 毫秒',
            { n: kbPrev.refs.length, docs: kbPrev.docs, chars: kbPrev.chars, ms: kbPrev.ms })}
        </Text> : null}>
        {kbPrev && kbPrev.refs.length > 0 && (
          <Space direction="vertical" size={2} style={{ marginBottom: 12 }}>
            {kbPrev.refs.map(x => (
              <Text key={x.no} type="secondary" style={{ fontSize: 12 }}>
                〔资料{x.no}〕《{x.doc_name}》{x.title ? ' · ' + x.title : ''} · {x.score} · {x.source}
              </Text>
            ))}
          </Space>
        )}
        {kbPrev?.error && (
          <Alert type="warning" showIcon style={{ marginBottom: 12 }}
            message={t('kbLegWarn', '部分检索腿没跑成：{{err}}', { err: kbPrev.error })} />
        )}
        <pre style={{ ...rawPreStyle, whiteSpace: 'pre-wrap', fontFamily: 'inherit', fontSize: 13 }}>
          {kbPrev?.markdown || t('kbEmpty', '（没有检索到内容）')}
        </pre>
      </Drawer>

      <ImportCloudModal open={importOpen} onClose={() => setImportOpen(false)}
        onImported={() => { setImportOpen(false); refresh() }} />
    </div>
  )
}