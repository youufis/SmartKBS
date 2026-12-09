/** 本地知识库（独立模块页）——文档列表 / 上传队列 / 回收站 / 检索测试 */
import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { useTranslation } from 'react-i18next'
import {
  Alert, Button, Card, Col, Descriptions, Drawer, Dropdown, Empty, Grid, Input, Modal,
  Progress, Row, Select, Space, Statistic, Table, Tabs, Tag, theme, Tooltip, Tree, TreeSelect, Typography,
} from 'antd'
import { message, modalApi } from '../utils/feedback'
import type { ColumnsType } from 'antd/es/table'
import {
  CloudUploadOutlined, ColumnWidthOutlined, DatabaseOutlined, DeleteOutlined, DownloadOutlined, ExpandAltOutlined, FolderOpenOutlined, FolderOutlined, PlusOutlined,
  ExclamationCircleOutlined, InfoCircleOutlined, MoreOutlined, ReloadOutlined, SearchOutlined, SettingOutlined, RobotOutlined, SaveOutlined, EditOutlined,
} from '@ant-design/icons'
import { kbApi } from '../api/kb'
import type { FolderReorderItem, KbDoc, KbStats } from '../api/kb'
import AiRuntimeChips from '../components/AiRuntimeChips'
import PageHeader from '../components/PageHeader'
import { useAiRuntimeStore } from '../stores/aiRuntimeStore'

const EXT_OK_FALLBACK = ['.md', '.txt', '.docx', '.pdf']
const MAX_MB_FALLBACK = 20
const MAX_BATCH_FILES = 200

// 目录层级上限与排序步长。步长留缝（100）是 curriculum 拖动排序的同一套做法：
// 中间插一条只改那一行，缝隙不够才整组重排，避免每次拖动都写全表。
const FOLDER_MAX_DEPTH = 5
const FOLDER_SORT_GAP = 100
// 目录栏宽度状态（窄 236 / 宽 clamp(300,42%,520)）记在本地：整理目录是"这段时间都要用"的场景，
// 每次进来都要重新点开加宽就成了新的负担；也不放服务端——这是个人偏好，不是全校配置。
const FOLDER_WIDE_KEY = 'kb:folders:wide'
const FOLDER_NARROW_W = 236

type QItem = {
  uid: string
  file?: File
  name: string
  size: number
  progress: number
  state: 'queued' | 'uploading' | 'done' | 'failed'
  reason?: string
  docId?: number
  skipId?: number
  skipReason?: 'duplicate' | 'in_trash'
  skipName?: string
  attempted?: boolean
}

function fmtSize(n?: number) {
  const b = Number(n || 0)
  if (b >= 1048576) return (b / 1048576).toFixed(1) + ' MB'
  if (b >= 1024) return (b / 1024).toFixed(0) + ' KB'
  return b + ' B'
}

export default function KnowledgeBasePage() {
  const { t } = useTranslation('knowledgeBase')
  const [docs, setDocs] = useState<KbDoc[]>([])
  const [total, setTotal] = useState(0)
  const [stats, setStats] = useState<KbStats | null>(null)
  const [folderDrawer, setFolderDrawer] = useState(false)
  const screens = Grid.useBreakpoint()
  const [loading, setLoading] = useState(false)
  const [disabled, setDisabled] = useState(false)
  const [q, setQ] = useState('')
  const [dq, setDq] = useState('')
  const [status, setStatus] = useState('')
  const [scope, setScope] = useState('all')
  const [page, setPage] = useState(1)
  const [pageSize, setPageSize] = useState(20)
  const [sort, setSort] = useState<{ field: string; order: 'asc' | 'desc' } | null>(null)
  const [tab, setTab] = useState('docs')
  const [folders, setFolders] = useState<{ items: any[]; uncategorized: number }>({ items: [], uncategorized: 0 })
  const [folderId, setFolderId] = useState('all')
  const [folderModal, setFolderModal] = useState<{
    mode: 'create' | 'rename'; id?: number; name?: string; parentId?: number | null
  } | null>(null)
  const [expandedFolderKeys, setExpandedFolderKeys] = useState<React.Key[]>([])
  const [folderWide, setFolderWide] = useState(() => {
    try { return localStorage.getItem(FOLDER_WIDE_KEY) === '1' } catch { return false }
  })
  const foldersInitRef = useRef(false)
  const folderReorderingRef = useRef(false)
  const [folderName, setFolderName] = useState('')
  const [moveTarget, setMoveTarget] = useState<KbDoc | null>(null)
  const [moveFolder, setMoveFolder] = useState('none')
  const [uploadFolder, setUploadFolder] = useState('none')
  const [dragOver, setDragOver] = useState(false)
  const [selected, setSelected] = useState<React.Key[]>([])
  const [trash, setTrash] = useState<KbDoc[]>([])
  const [uploadOpen, setUploadOpen] = useState(false)
  const [queue, setQueue] = useState<QItem[]>([])
  const [detail, setDetail] = useState<any>(null)
  const [detailOpen, setDetailOpen] = useState(false)

  // ── 文档级 AI 摘要 ──
  const [aiSummary, setAiSummary] = useState('')
  const [aiTags, setAiTags] = useState<string[]>([])
  const [aiEditing, setAiEditing] = useState(false)
  const [aiDraft, setAiDraft] = useState('')
  const [aiTagDraft, setAiTagDraft] = useState<string[]>([])
  const [aiLoading, setAiLoading] = useState(false)
  const [aiSaving, setAiSaving] = useState(false)
  const detailOpenRef = useRef(false)
  const aiDocIdRef = useRef<number | null>(null)
  useEffect(() => { detailOpenRef.current = detailOpen }, [detailOpen])
  const [testOpen, setTestOpen] = useState(false)
  const [testQ, setTestQ] = useState('')
  const [testRes, setTestRes] = useState<any>(null)
  const [testLoading, setTestLoading] = useState(false)
  const [testK, setTestK] = useState(8)
  const [previewLoading, setPreviewLoading] = useState(false)
  const [batchMoveOpen, setBatchMoveOpen] = useState(false)
  const [batchFolder, setBatchFolder] = useState('none')
  const [rebuildOpen, setRebuildOpen] = useState(false)
  const [refillBusy, setRefillBusy] = useState(false)
  const [purgeTarget, setPurgeTarget] = useState<KbDoc | null>(null)
  const [purgeName, setPurgeName] = useState('')
  const [replaceTarget, setReplaceTarget] = useState<KbDoc | null>(null)
  const fileRef = useRef<HTMLInputElement>(null)
  const replaceRef = useRef<HTMLInputElement>(null)

  const me = useMemo(() => {
    try { return JSON.parse(localStorage.getItem('smartkb_user') || 'null') } catch { return null }
  }, [])
  const isAdmin = me?.role === 'admin'
  const { token } = theme.useToken()
  // 弹层/提示走 utils/feedback 统一出口：AntdFeedbackHolder 已把 App.useApp 实例注入代理，
  // 与全站 61 个页面同一口径；直接 import antd 静态方法则不跟随主题（v9.3 控制台报错的根因）

  // 限制来自后端配置（stats.caps），前端不再写死格式/大小
  const caps = stats?.caps
  const extOkList = caps?.extensions?.length ? caps.extensions : EXT_OK_FALLBACK
  const maxMb = caps?.max_file_mb || MAX_MB_FALLBACK
  const acceptAttr = extOkList.map((e) => (e.startsWith('.') ? e : `.${e}`)).join(',')
  const extsText = extOkList.map((e) => e.replace(/^\./, '')).join(' / ')

  // 双通道索引开着、但本地那一路还没就绪（Ollama 未启动或未拉取嵌入模型）。
  // 云端向量照常可用、检索链路并没有降级，所以只在卡头留一行低干扰提示，处置步骤收进 Tooltip：
  // 原先那块整幅 Alert 占两行高，把文档列表整体下推，而它既不需要教师处理，也不说明系统出了问题。
  const localVecPending = !!stats?.dual_index && !stats?.local_ready?.model_present
  const localEmbedModel = stats?.local_ready?.model || 'bge-m3'

  // 向量缺口：已就绪、但在当前嵌入签名下没有向量记录的文档数。原先是一条整幅黄色 Alert，
  // 和上面那条同罪同判 —— 它只影响语义召回的覆盖面（关键词检索照常），不是页面故障，
  // 所以同样降成卡头一行小字，动作（立即补齐）留在旁边，不额外占高度。
  const vecGap = stats && stats.ready > 0 && stats.vec_coverage < 1
    ? Math.max(0, stats.ready - (stats.vec_docs || 0))
    : 0

  // q 只驱动输入框；进参数表的是 300ms 静默后的 dq。中文输入法逐字上屏时，
  // 老写法每敲一个字就发一次 /api/kb/docs，请求风暴且列表闪烁。
  useEffect(() => {
    const timer = setTimeout(() => setDq(q.trim()), 300)
    return () => clearTimeout(timer)
  }, [q])

  const load = useCallback(async (silent = false) => {
    if (!silent) setLoading(true)
    try {
      const r = await kbApi.docs({ q: dq, status, scope, folder: folderId, page, page_size: pageSize,
        sort: sort?.field || '', order: sort?.order || '' })
      if ((r as any).detail) throw new Error((r as any).detail)
      setDocs(r.items || [])
      setTotal(r.total || 0)
      setStats(r.stats || null)
    } catch (e: any) {
      const detail = String(e?.response?.data?.detail || "")
      if (detail.includes("未启用")) {
        setDisabled(true)
      } else if (!silent) {
        message.error(detail || t('loadFailed'))
      }
    } finally {
      if (!silent) setLoading(false)
    }
  }, [dq, status, scope, folderId, page, pageSize, sort, t])

  const loadRef = useRef(load)
  const docsRef = useRef(docs)
  useEffect(() => { loadRef.current = load; docsRef.current = docs })

  const loadTrash = useCallback(async () => {
    try {
      const r = await kbApi.trash()
      setTrash(r.items || [])
    } catch (e: any) {
      message.error(e?.response?.data?.detail || t('loadFailed'))
    }
  }, [t])

  useEffect(() => { load() }, [load])
  // 启用状态优先用 stats 判定（该接口无启用守卫、不抛错），load() 里的字符串兜底仅在异常时生效
  useEffect(() => {
    kbApi.stats().then((s) => { if (s && s.enabled === false) setDisabled(true) }).catch(() => {})
    // 链路状态（云端/本地哪一路生效）改由 AiRuntimeChips 统一读取，这里不再单独拉 /kb/ai-mode
  }, [])
  useEffect(() => {
    if (tab === 'trash') loadTrash()
  }, [tab, loadTrash])

  const loadFolders = useCallback(async () => {
    try {
      const r = await kbApi.folders()
      setFolders(r || { items: [], uncategorized: 0 })
    } catch { /* 目录加载失败不阻塞列表 */ }
  }, [])

  useEffect(() => { loadFolders() }, [loadFolders])

  // ── 目录树：后端回的是扁平清单（parent_id + sort_order），这里组树 ──
  // 全局 ORDER BY sort_order, id 已经保证同一父级下的相对顺序正确，按出现顺序挂进父节点即可。
  const folderTree = useMemo(() => {
    const nodes = new Map<number, any>()
    folders.items.forEach((f: any) => {
      nodes.set(Number(f.id), {
        ...f, id: Number(f.id),
        parentId: f.parent_id ? Number(f.parent_id) : null, children: [],
      })
    })
    const roots: any[] = []
    nodes.forEach((n) => {
      const parent = n.parentId ? nodes.get(n.parentId) : undefined
      // 父级已被删干净的脏数据当顶级用：宁可多露一层，也不能让整棵子树从界面上消失
      if (parent && parent !== n) parent.children.push(n)
      else roots.push(n)
    })
    // 一次算完所有"渲染期要用的派生值"，别留到每个节点渲染时再去走查整棵树：
    //   subCnt     含子树的文档数——徽标用。点父目录列的就是整棵子树（后端 folder 参数递归），
    //              只显直属数的话"教材 0"点开却有一篇，看上去就是数字错了。
    //   subFolders 含子树的目录数——"非空不让删"的判定之一
    //   sibIdx/sibLen 同级位次——上移/下移的置灰条件
    // 早先这三项是 findFolderList + folderSubCount 现算的，每个节点走查一遍全树，
    // 整棵树渲染就是 O(n²)；目录几十条没感觉，但它每次渲染都跑，纯属白烧。
    const rollUp = (n: any): { docs: number; folders: number } => {
      let docs = Number(n.cnt || 0)
      let folders = 0
      n.children.forEach((c: any) => {
        const sub = rollUp(c)
        docs += sub.docs
        folders += sub.folders + 1
      })
      n.subCnt = docs
      n.subFolders = folders
      return { docs, folders }
    }
    const indexSiblings = (list: any[]) => {
      list.forEach((n, i) => {
        n.sibIdx = i
        n.sibLen = list.length
        indexSiblings(n.children)
      })
    }
    roots.forEach(rollUp)
    indexSiblings(roots)
    return { roots, nodes }
  }, [folders])

  const folderPath = useCallback((id?: number | string | null) => {
    const parts: string[] = []
    let cur = (id === null || id === undefined || id === '')
      ? undefined : folderTree.nodes.get(Number(id))
    for (let guard = 0; cur && guard < FOLDER_MAX_DEPTH + 2; guard += 1) {
      parts.unshift(cur.name)
      cur = cur.parentId ? folderTree.nodes.get(cur.parentId) : undefined
    }
    return parts.join(' / ')
  }, [folderTree])

  // TreeSelect 用的一份（移动到 / 批量移动 / 上传 / 新建时选上级目录），与左树同一套层级
  // withCount：移动类弹窗要顺手看清里面有几篇，上级目录选择器里那就是噪音。
  const buildFolderSelectData = (list: any[], withCount = false): any[] => list.map((n) => ({
    value: String(n.id),
    title: withCount ? `${n.name} (${n.subCnt})` : n.name,
    ...(n.children.length ? { children: buildFolderSelectData(n.children, withCount) } : {}),
  }))

  // 第一次拿到"有子级的目录"时把树展开：多级目录折叠着等于看不见
  useEffect(() => {
    if (foldersInitRef.current) return
    const keys: React.Key[] = []
    const walk = (list: any[]) => list.forEach((n) => {
      if (n.children.length) { keys.push(String(n.id)); walk(n.children) }
    })
    walk(folderTree.roots)
    if (keys.length) { foldersInitRef.current = true; setExpandedFolderKeys(keys) }
  }, [folderTree])

  const canManageFolder = (f: any) => !!f && (isAdmin || f.owner === me?.username)

  /** 找某个目录所在的同级数组，以及它所属的父级（顶级为 null） */
  const findFolderList = (id: number): { list: any[]; parentId: number | null } | null => {
    const walk = (nodes: any[], parentId: number | null) => {
      if (nodes.some((n) => n.id === id)) return { list: nodes, parentId }
      for (const n of nodes) {
        const hit = walk(n.children, n.id)
        if (hit) return hit
      }
      return null
    }
    return walk(folderTree.roots, null)
  }

  const isFolderDescendant = (maybeChildId: number, ancestorId: number) => {
    const stack = [ancestorId]
    for (let guard = 0; stack.length && guard < 500; guard += 1) {
      const cur = stack.pop() as number
      if (cur === maybeChildId) return true
      const kids = folderTree.nodes.get(cur)?.children || []
      kids.forEach((c: any) => stack.push(c.id))
    }
    return false
  }

  const orderBetween = (prev: number | null, next: number | null) => {
    if (prev === null && next === null) return FOLDER_SORT_GAP
    if (prev === null) return (next as number) - FOLDER_SORT_GAP
    if (next === null) return (prev as number) + FOLDER_SORT_GAP
    return Math.round(((prev as number) + (next as number)) / 2)
  }

  /** 目标顺序数组 -> 最小改动计划：缝隙够就只改被拖的那条，不够才整组按步长重排 */
  const planFolderMove = (list: any[], movedId: number, parentId: number | null): FolderReorderItem[] => {
    const idx = list.findIndex((x) => x.id === movedId)
    if (idx < 0) return []
    const prev = idx > 0 ? Number(list[idx - 1].sort_order ?? 0) : null
    const next = idx < list.length - 1 ? Number(list[idx + 1].sort_order ?? 0) : null
    const mk = (id: number, order: number): FolderReorderItem => ({ id, sort_order: order, parent_id: parentId })
    const want = orderBetween(prev, next)
    if ((prev === null || want > prev) && (next === null || want < next)) return [mk(movedId, want)]
    const items: FolderReorderItem[] = []
    list.forEach((x, i) => {
      const order = i * FOLDER_SORT_GAP
      if (Number(x.sort_order ?? -1) !== order) items.push(mk(x.id, order))
    })
    return items
  }

  const submitFolderReorder = async (items: FolderReorderItem[]) => {
    if (!items.length) return
    if (folderReorderingRef.current) { message.warning(t('sortInProgress')); return }
    folderReorderingRef.current = true
    try {
      await kbApi.reorderFolders(items)
      message.success(t('folderSorted'))
    } catch (e: any) {
      // 后端整批校验、要么全改要么都不改，被拒时把原因原样回给教师
      message.error(e?.response?.data?.detail || t('opFailed'))
    } finally {
      folderReorderingRef.current = false
      loadFolders()   // 无论成败都以服务端为准，本地不猜
      // 改层级会改"当前目录的子树"到底是哪几棵，而列表筛的就是子树——只看树不变就够，列表会骗人
      load(true)
    }
  }

  /** 上移 / 下移：不依赖拖拽，触屏与键盘也能精确定位（与 curriculum 章节树同一做法） */
  const moveFolderSibling = async (id: number, dir: -1 | 1) => {
    const c = findFolderList(id)
    if (!c) return
    const idx = c.list.findIndex((x) => x.id === id)
    const to = idx + dir
    if (idx < 0 || to < 0 || to >= c.list.length) return
    const swapped = [...c.list]
    swapped[idx] = swapped[to]
    swapped[to] = swapped[idx]
    await submitFolderReorder(planFolderMove(swapped, id, c.parentId))
  }

  /** 移到顶级：误拖成子目录时一键还原，不必靠"拖到间隙"这种精度活 */
  const moveFolderToTop = async (id: number) => {
    const node = folderTree.nodes.get(id)
    if (!node || node.parentId === null) return
    const top = folderTree.roots.filter((x: any) => x.id !== id)
    await submitFolderReorder(planFolderMove([...top, node], id, null))
  }

  // ── 拖动：落在上下间隙 = 同级重排（可跨父级），落在目录身上 = 成为它的子目录 ──
  const handleFolderDrop = async (info: {
    dragNode: { key: React.Key }; node: { key: React.Key }; dropPosition: number; dropToGap: boolean
  }) => {
    const dragId = Number(info.dragNode.key)
    const dropId = Number(info.node.key)
    const moved = folderTree.nodes.get(dragId)
    const target = folderTree.nodes.get(dropId)
    if (!moved || !target || dragId === dropId) return
    if (isFolderDescendant(dropId, dragId)) {
      message.warning(t('folderCycle'))   // 环，后端也会整批拒；这里先拦住，别让人白拖一次
      return
    }
    if (info.dropToGap) {
      const src = findFolderList(dragId)
      const dst = findFolderList(dropId)
      if (!src || !dst) return
      const base = src.parentId === dst.parentId ? src.list.filter((x) => x.id !== dragId) : dst.list
      const toIdx = base.findIndex((x) => x.id === dropId)
      if (toIdx < 0) return
      const insertAt = info.dropPosition === -1 ? toIdx : toIdx + 1
      await submitFolderReorder(
        planFolderMove([...base.slice(0, insertAt), moved, ...base.slice(insertAt)], dragId, dst.parentId))
      return
    }
    const kids = target.children.filter((x: any) => x.id !== dragId)
    setExpandedFolderKeys((prev) => (prev.includes(String(target.id)) ? prev : [...prev, String(target.id)]))
    await submitFolderReorder(planFolderMove([...kids, moved], dragId, target.id))
  }

  useEffect(() => { setSelected([]) }, [folderId, page, pageSize, dq, status, scope])

  // 状态轮询：仅当存在 pending/indexing 时启动；全终态即停
  const activeKey = docs.filter(d => d.status === 'pending' || d.status === 'indexing')
    .map(d => `${d.id}:${d.status}`).join(',')
  useEffect(() => {
    if (!activeKey) return
    const timer = setInterval(async () => {
      // docs/load 一律经 ref 读取：闭包里的旧值会在切筛选后用旧参数覆盖列表
      const ids = docsRef.current
        .filter(d => d.status === 'pending' || d.status === 'indexing')
        .map(d => d.id)
      if (!ids.length) {
        clearInterval(timer)
        loadRef.current(true)
        return
      }
      try {
        const r = await kbApi.status(ids)
        const map = new Map<number, any>((r.items || []).map((x: any) => [x.id, x]))
        setDocs(prev => prev.map(d => (map.has(d.id) ? { ...d, ...map.get(d.id) } : d)))
        if ((r.items || []).every((x: any) => x.status !== 'pending' && x.status !== 'indexing')) {
          loadRef.current(true)
        }
      } catch { /* 轮询失败静默，下一轮再试 */ }
    }, 3000)
    return () => clearInterval(timer)
  }, [activeKey])

  const patchQ = (uid: string, patch: Partial<QItem>) =>
    setQueue(prev => prev.map(x => (x.uid === uid ? { ...x, ...patch } : x)))

  const applyUploadResult = (uid: string, res: any, fallbackName: string) => {
    if (res.uploaded?.length) {
      patchQ(uid, { state: 'done', progress: 100, docId: res.uploaded[0].id })
    } else if (res.skipped?.length) {
      const sk = res.skipped[0]
      const inTrash = sk.reason === 'in_trash'
      patchQ(uid, {
        state: 'failed',
        reason: inTrash ? t('inTrash') : (sk.name ? t('duplicateNamed', { name: sk.name }) : t('duplicate')),
        skipId: sk.id, skipReason: inTrash ? 'in_trash' : 'duplicate', skipName: sk.name || fallbackName,
      })
    } else {
      patchQ(uid, { state: 'failed', reason: res.errors?.[0]?.reason || t('uploadFailed') })
    }
  }

  const processFiles = async (files: File[]) => {
    if (files.length > MAX_BATCH_FILES) message.warning(t('tooManyFiles', { n: MAX_BATCH_FILES }))
    const items: QItem[] = files.slice(0, MAX_BATCH_FILES).map((f, i) => {
      const ext = f.name.slice(f.name.lastIndexOf('.')).toLowerCase()
      let reason = ''
      if (!extOkList.includes(ext)) reason = t('errExt')
      else if (f.size > maxMb * 1048576) reason = t('errSize', { mb: maxMb })
      else if (f.size === 0) reason = t('errEmpty')
      return {
        uid: `${Date.now()}-${i}-${f.name}`, file: f, name: f.name, size: f.size,
        progress: 0, state: reason ? 'failed' : 'queued', reason,
      }
    })
    setQueue(prev => [...items, ...prev])
    const valid = items.filter(x => x.state === 'queued')
    let idx = 0
    const worker = async () => {
      while (idx < valid.length) {
        const item = valid[idx++]
        patchQ(item.uid, { state: 'uploading', attempted: true })
        try {
          const res = await kbApi.upload(item.file!, (p) => patchQ(item.uid, { progress: p }), uploadFolder)
          applyUploadResult(item.uid, res, item.name)
        } catch (e: any) {
          patchQ(item.uid, { state: 'failed', reason: e?.response?.data?.detail || t('uploadFailed') })
        }
      }
    }
    await Promise.all([worker(), worker()])
    load(true)
    loadFolders()
    loadTrash()
  }

  const onPick = (e: React.ChangeEvent<HTMLInputElement>) => {
    const files = Array.from(e.target.files || [])
    e.target.value = ''
    if (files.length) processFiles(files)
  }

  // 树的第一层图标落在 34px（24px switcher 列 + 8px 内边距 + 2px 间隙），固定项要跟着对齐，
  // 否则"全部文档 / 未分类"比目录名整整靠左一截，眼睛会自动把它们读成父子关系。
  const FOLDER_ROW_PAD = 34
  const folderRowStyle = (active: boolean) => ({
    display: 'flex', alignItems: 'center', gap: 6, padding: '6px 8px', borderRadius: 6,
    paddingInlineStart: FOLDER_ROW_PAD,
    cursor: 'pointer', fontSize: 13, background: active ? token.colorPrimaryBg : 'transparent',
  })

  const submitFolder = async () => {
    try {
      if (folderModal?.mode === 'rename' && folderModal.id) {
        await kbApi.renameFolder(folderModal.id, folderName.trim())
        message.success(t('folderRenamed'))
      } else {
        const parentId = folderModal?.parentId ?? null
        const res: any = await kbApi.createFolder(folderName.trim(), parentId)
        // 建在某个目录下时把父级展开：否则新目录藏在收起的分支里，看起来就像"没建上"
        if (res?.id && parentId != null) {
          const key = String(parentId)
          setExpandedFolderKeys((prev) => (prev.includes(key) ? prev : [...prev, key]))
        }
        // 从上传弹窗里新建：建完把目标目录切到新目录，省得再选一次
        if (res?.id && uploadOpen) setUploadFolder(String(res.id))
        message.success(t('folderCreated'))
      }
      setFolderModal(null)
      setFolderName('')
      loadFolders()
    } catch (e: any) {
      message.error(e?.response?.data?.detail || t('opFailed'))
    }
  }

  const quickCreate = (name: string, parentId: number | null = null) => {
    setFolderModal({ mode: 'create', parentId })
    setFolderName(name)
  }

  const removeFolder = (f: any) => {
    // 菜单里已经把它置灰，这里再兜一层：列表数字可能是别人刚改过的，
    // 判定只认这一份 folderDeleteBlock，不给一个注定失败的"确定"按钮。
    const block = folderDeleteBlock(f)
    if (block) {
      modalApi.warning({
        title: t('folderDeleteTitle', { name: f.name }),
        content: block, okText: t('ok'),
      })
      return
    }
    modalApi.confirm({
      title: t('folderDeleteTitle', { name: f.name }),
      content: t('folderDeleteConfirm'),
      okText: t('ok'), cancelText: t('cancel'),
      okButtonProps: { danger: true },
      onOk: async () => {
        try {
          await kbApi.deleteFolder(f.id)
          message.success(t('folderDeleted'))
          if (folderId === String(f.id)) setFolderId('all')
          loadFolders()
          load(true)
        } catch (e: any) {
          // 以服务端为准：列表数字可能刚被别人改过，这里原样回后端那句"目录非空：还有 …"
          message.error(e?.response?.data?.detail || t('opFailed'))
        }
      },
    })
  }

  const submitMove = async () => {
    if (!moveTarget) return
    try {
      await kbApi.moveDoc(moveTarget.id, moveFolder === 'none' ? null : Number(moveFolder))
      message.success(t('moved'))
      setMoveTarget(null)
      load(true)
      loadFolders()
    } catch (e: any) {
      message.error(e?.response?.data?.detail || t('opFailed'))
    }
  }

  const restoreSkipped = async (item: QItem) => {
    if (!item.skipId) return
    try {
      await kbApi.restore(item.skipId)
      patchQ(item.uid, { state: 'done', progress: 100, skipId: undefined, skipReason: undefined, skipName: undefined })
      message.success(t('restored'))
      load(true)
      loadFolders()
      loadTrash()
    } catch (e: any) {
      message.error(e?.response?.data?.detail || t('opFailed'))
    }
  }

  const uploadAnyway = async (item: QItem) => {
    if (!item.file) return
    patchQ(item.uid, { state: 'uploading', progress: 0, reason: '', skipId: undefined, skipReason: undefined, attempted: true })
    try {
      const res = await kbApi.upload(item.file, (p) => patchQ(item.uid, { progress: p }), uploadFolder, true)
      applyUploadResult(item.uid, res, item.name)
      load(true)
      loadFolders()
      loadTrash()
    } catch (e: any) {
      patchQ(item.uid, { state: 'failed', reason: e?.response?.data?.detail || t('uploadFailed') })
    }
  }

  const retryItem = async (item: QItem) => {
    if (!item.file) return
    patchQ(item.uid, { state: 'uploading', progress: 0, reason: '', skipId: undefined, skipReason: undefined, attempted: true })
    try {
      const res = await kbApi.upload(item.file, (p) => patchQ(item.uid, { progress: p }), uploadFolder)
      applyUploadResult(item.uid, res, item.name)
      load(true)
      loadFolders()
    } catch (e: any) {
      patchQ(item.uid, { state: 'failed', reason: e?.response?.data?.detail || t('uploadFailed') })
    }
  }

  const locateDoc = (item: QItem) => {
    if (!item.skipName) return
    setUploadOpen(false)
    setTab('docs')
    setQ(item.skipName)
    setStatus('')
    setScope('all')
    setFolderId('all')
    setPage(1)
  }

  const batchRemove = () => {
    const ids = selected.map((x) => Number(x))
    if (!ids.length) return
    modalApi.confirm({
      title: t('batchRemoveTitle', { n: ids.length }),
      content: t('batchRemoveConfirm'),
      okText: t('ok'),
      cancelText: t('cancel'),
      okButtonProps: { danger: true },
      onOk: async () => {
        try {
          const r = await kbApi.batchRemove(ids)
          message.success(t('batchDone', { ok: r?.removed ?? 0, fail: r?.skipped ?? 0 }))
        } catch (e: any) {
          message.error(e?.response?.data?.detail || t('opFailed'))
        }
        setSelected([])
        load(true)
        loadFolders()
      },
    })
  }

  const batchReindex = () => {
    const ids = selected.map((x) => Number(x))
    if (!ids.length) return
    modalApi.confirm({
      title: t('batchReindex', { n: ids.length }),
      content: t('batchReindexConfirm', { n: ids.length }),
      okText: t('ok'),
      cancelText: t('cancel'),
      onOk: async () => {
        try {
          const r = await kbApi.batchReindex(ids)
          message.success(t('batchReindexDone', { ok: r?.queued ?? 0, fail: r?.skipped ?? 0 }))
          setSelected([])
          load(true)
        } catch (e: any) {
          message.error(e?.response?.data?.detail || t('opFailed'))
        }
      },
    })
  }

  const submitBatchMove = async () => {
    const ids = selected.map((x) => Number(x))
    if (!ids.length) return
    try {
      const r = await kbApi.batchMove(ids, batchFolder === 'none' ? null : Number(batchFolder))
      message.success(t('batchMoved', { ok: r?.moved ?? 0, fail: r?.skipped ?? 0 }))
      setBatchMoveOpen(false)
      setSelected([])
      load(true)
      loadFolders()
    } catch (e: any) {
      message.error(e?.response?.data?.detail || t('opFailed'))
    }
  }

  const loadAiSummary = async (id: number) => {
    try {
      const r = await kbApi.aiSummary(id)
      if (aiDocIdRef.current !== id) return
      setAiSummary(r?.summary || '')
      setAiTags(Array.isArray(r?.tags) ? r.tags : [])
    } catch {
      if (aiDocIdRef.current !== id) return
      setAiSummary('')
      setAiTags([])
    }
    setAiEditing(false)
  }

  const openDetail = async (id: number) => {
    try {
      const r = await kbApi.detail(id)
      aiDocIdRef.current = id
      setDetail(r)
      setDetailOpen(true)
      setAiSummary('')
      setAiTags([])
      setAiEditing(false)
      void loadAiSummary(id)
    } catch (e: any) {
      message.error(e?.response?.data?.detail || t('loadFailed'))
    }
  }

  const handleGenerateAiSummary = async () => {
    if (!detail?.id) return
    setAiLoading(true)
    try {
      const r = await kbApi.generateAiSummary(detail.id)
      setAiDraft(r?.summary || '')
      setAiTagDraft(Array.isArray(r?.tags) ? r.tags : [])
      setAiEditing(true)
    } catch (e: any) {
      message.error(String(e?.response?.data?.detail || t('aiSummaryFailed')))
    } finally {
      setAiLoading(false)
    }
  }

  const handleSaveAiSummary = async () => {
    if (!detail?.id) return
    setAiSaving(true)
    try {
      const r = await kbApi.saveAiSummary(detail.id, aiDraft, aiTagDraft)
      setAiSummary(r?.summary || '')
      setAiTags(Array.isArray(r?.tags) ? r.tags : [])
      setAiEditing(false)
      message.success(t('aiSummarySaved'))
    } catch (e: any) {
      message.error(String(e?.response?.data?.detail || t('aiSummaryFailed')))
    } finally {
      setAiSaving(false)
    }
  }

  // 切片预览分页：详情接口每页 10 片，抽屉里"加载更多"按已载数量续取
  const loadMorePreview = async () => {
    if (!detail?.id) return
    setPreviewLoading(true)
    try {
      const loaded = (detail.chunks_preview || []).length
      const r = await kbApi.detail(detail.id, loaded)
      setDetail({ ...detail, chunks_preview: [...(detail.chunks_preview || []), ...(r.chunks_preview || [])], chunks_total: r.chunks_total })
    } catch (e: any) {
      message.error(e?.response?.data?.detail || t('opFailed'))
    } finally {
      setPreviewLoading(false)
    }
  }

  const doRemove = async (d: KbDoc) => {
    try {
      await kbApi.remove(d.id)
      message.success(t('removed'))
      load(true)
      loadFolders()   // 目录可能刚被清空：徽标和"删除文件夹"的置灰判定都读目录计数
    } catch (e: any) {
      message.error(e?.response?.data?.detail || t('opFailed'))
    }
  }

  const doReindex = async (d: KbDoc) => {
    try {
      await kbApi.reindex(d.id)
      message.success(t('reindexQueued'))
      load(true)
    } catch (e: any) {
      message.error(e?.response?.data?.detail || t('opFailed'))
    }
  }

  const doRestore = async (d: KbDoc) => {
    try {
      await kbApi.restore(d.id)
      message.success(t('restored'))
      loadTrash()
      load(true)
      loadFolders()   // 恢复会落回原目录（目录没了才落未分类），两边计数都得跟上
    } catch (e: any) {
      message.error(e?.response?.data?.detail || t('opFailed'))
    }
  }

  const confirmPurge = async () => {
    if (!purgeTarget) return
    try {
      const r = await kbApi.purge(purgeTarget.id, purgeName.trim())
      message.success(t('purged', { mb: r?.freed_mb ?? 0 }))
      setPurgeTarget(null)
      setPurgeName('')
      loadTrash()
      load(true)
    } catch (e: any) {
      message.error(e?.response?.data?.detail || t('opFailed'))
    }
  }

  const doDownload = async (d: KbDoc) => {
    try {
      const blob = await kbApi.download(d.id)
      const url = URL.createObjectURL(blob)
      const a = document.createElement('a')
      a.href = url
      a.download = d.name
      a.click()
      URL.revokeObjectURL(url)
    } catch (e: any) {
      message.error(e?.response?.data?.detail || t('opFailed'))
    }
  }

  const doRebuild = async () => {
    try {
      await kbApi.rebuild()
      message.success(t('rebuildQueued'))
      setRebuildOpen(false)
      load(true)
    } catch (e: any) {
      message.error(e?.response?.data?.detail || t('opFailed'))
    }
  }

  const doRefill = () => {
    modalApi.confirm({
      title: t('refillTitle'),
      content: t('refillConfirm'),
      okText: t('ok'), cancelText: t('cancel'),
      onOk: async () => {
        setRefillBusy(true)
        let done = 0, failed = 0, rounds = 0
        try {
          // 服务端每轮最多处理 10 篇：自动多轮直到补完 / 出现失败 / 安全上限
          for (;;) {
            const r = await kbApi.refillVectors()
            if (!r?.ok) { message.warning(r?.error || t('opFailed')); break }
            done += r.done ?? 0; failed += r.failed ?? 0; rounds += 1
            if (!r.targeted || failed > 0 || rounds >= 20) break
          }
          if (rounds) message.success(t('refillDone', { done, failed, rounds }))
        } catch (e: any) {
          message.error(e?.response?.data?.detail || t('opFailed'))
        } finally {
          setRefillBusy(false)
          load(true)
        }
      },
    })
  }

  // qStr 显式传入：工具栏"搜内容"直接拿当前搜索词跑，不经输入框中转
  const runTest = async (qStr?: string) => {
    const query = (qStr ?? testQ).trim()
    if (!query) return
    setTestLoading(true)
    try {
      const r = await kbApi.searchTest(query, testK)
      setTestRes(r)
    } catch (e: any) {
      message.error(e?.response?.data?.detail || t('opFailed'))
    } finally {
      setTestLoading(false)
    }
  }

  const onReplacePick = async (e: React.ChangeEvent<HTMLInputElement>) => {
    const f = (e.target.files || [])[0]
    e.target.value = ''
    if (!f || !replaceTarget) return
    try {
      await kbApi.replace(replaceTarget.id, f)
      message.success(t('replaced'))
      setReplaceTarget(null)
      load(true)
    } catch (err: any) {
      message.error(err?.response?.data?.detail || t('opFailed'))
    }
  }

  // 页数只对 PDF 有语义（md/txt/docx 恒为 0）：以切片数为主值，页数仅作灰色后缀，不再出现悬空的 "-"
  const chunksCell = (v: { pages?: number; chunks?: number }) => (
    <span>
      {v.chunks || 0}
      {!!v.pages && (
        <span style={{ color: token.colorTextTertiary, fontSize: 12 }}> · {v.pages} {t('pagesUnit')}</span>
      )}
    </span>
  )

  const statusCell = (d: KbDoc) => {
    if (d.status === 'pending') return <Tag>{t('stPending')}</Tag>
    if (d.status === 'indexing') {
      return (
        <Space orientation="vertical" size={0} style={{ minWidth: 110 }}>
          <Tag color="processing">{t('stIndexing')}</Tag>
          <Progress percent={d.progress || 0} size="small" />
        </Space>
      )
    }
    if (d.status === 'ready') {
      return (
        <Space size={4} wrap>
          <Tag color="success">{t('stReady')}</Tag>
          {d.vec_state === 'done' && <Tag color="blue">{t('vecDone')}</Tag>}
          {d.vec_state === 'failed' && (
            <Tooltip title={d.error || t('vecFailedTip')}>
              <Tag color="orange">{t('vecPending')}</Tag>
            </Tooltip>
          )}
        </Space>
      )
    }
    if (d.status === 'empty') {
      return (
        <Tooltip title={d.error || t('emptyTip')}>
          <Tag color="gold">{t('stEmpty')}</Tag>
        </Tooltip>
      )
    }
    if (d.status === 'failed') {
      return (
        <Tooltip title={d.error || t('failedTip')}>
          <Tag color="error">{t('stFailed')}</Tag>
        </Tooltip>
      )
    }
    return <Tag>{d.status}</Tag>
  }

  const docColumns: ColumnsType<KbDoc> = [
    {
      title: t('colName'), dataIndex: 'name', ellipsis: true, sorter: true,
      render: (name: string, d) => (
        <Space size={6}>
          <DatabaseOutlined />
          <Tooltip title={name}>
            <a onClick={() => openDetail(d.id)}>{name}</a>
          </Tooltip>
          {d.owner === me?.username && <Tag color="cyan">{t('mine')}</Tag>}
        </Space>
      ),
    },
    { title: t('colSize'), dataIndex: 'size', width: 90, sorter: true, render: (v: number) => fmtSize(v) },
    {
      title: t('colPages'), width: 100, key: 'chunks', sorter: true,
      render: (_: any, d) => chunksCell(d),
    },
    {
      // 目录列：在"全部文档"视图里一眼看清归属，不用逐篇点开或先切目录筛选
      title: t('colFolder'), width: 110, key: 'folder',
      render: (_: any, d) => {
        if (!d.folder_id) return <span style={{ color: token.colorTextTertiary }}>{t('folderNone')}</span>
        // 只显示末级名、完整路径进 Tooltip：三级目录把整列撑宽，最先看不全的反而是文档名
        const name = folderTree.nodes.get(Number(d.folder_id))?.name
        if (!name) return <span style={{ color: token.colorTextTertiary }}>-</span>
        return (
          <Tooltip title={folderPath(d.folder_id)}>
            <span style={{
              display: 'inline-block', maxWidth: 96, verticalAlign: 'bottom',
              overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap',
            }}>{name}</span>
          </Tooltip>
        )
      },
    },
    { title: t('colStatus'), width: 150, render: (_: any, d) => statusCell(d) },
    {
      title: t('colUpdated'), dataIndex: 'updated_at', width: 140, sorter: true,
      // 短格式进表格、全量进 Tooltip：17px 的完整秒位把操作列顶出屏幕是上一版的直接病灶
      render: (v: string) => (v
        ? <Tooltip title={v}><span style={{ color: token.colorTextSecondary }}>{v.slice(5, 16)}</span></Tooltip>
        : '-'),
    },
    {
      title: t('colActions'), width: 48,
      render: (_: any, d) => {
        const canRemove = isAdmin || d.owner === me?.username
        const items: any[] = [
          { key: 'detail', label: t('actDetail') },
          { key: 'download', label: t('actDownload') },
          { key: 'move', label: t('moveTo'), disabled: !(isAdmin || d.owner === me?.username) },
        ]
        if (isAdmin || d.owner === me?.username) {
          items.push({ key: 'reindex', label: t('actReindex'), disabled: d.status === 'indexing' })
        }
        if (isAdmin) {
          items.push({ key: 'replace', label: t('actReplace') })
        }
        if (canRemove) items.push({ key: 'remove', label: t('actRemove'), danger: true })
        return (
          <Dropdown
            menu={{
              items,
              onClick: ({ key }) => {
                if (key === 'detail') openDetail(d.id)
                if (key === 'download') doDownload(d)
                if (key === 'move') { setMoveTarget(d); setMoveFolder(d.folder_id ? String(d.folder_id) : 'none') }
                if (key === 'reindex') doReindex(d)
                if (key === 'replace') { setReplaceTarget(d); setTimeout(() => replaceRef.current?.click(), 0) }
                if (key === 'remove') {
                  modalApi.confirm({
                    title: t('removeTitle', { name: d.name }),
                    content: t('removeConfirm'),
                    okText: t('ok'), cancelText: t('cancel'),
                    okButtonProps: { danger: true },
                    onOk: () => doRemove(d),
                  })
                }
              },
            }}
          >
            <Button type="text" icon={<MoreOutlined />} />
          </Dropdown>
        )
      },
    },
  ]

  const trashColumns: ColumnsType<KbDoc> = [
    { title: t('colName'), dataIndex: 'name', ellipsis: true },
    { title: t('colSize'), dataIndex: 'size', width: 100, render: (v: number) => fmtSize(v) },
    {
      title: t('colRemain'), dataIndex: 'remaining_days', width: 120,
      render: (v: number) => t('remainDays', { days: v }),
    },
    { title: t('colDeletedBy'), dataIndex: 'deleted_by', width: 120 },
    {
      title: t('colActions'), width: 180,
      render: (_: any, d) => (
        <Space>
          <Button size="small" onClick={() => doRestore(d)} disabled={!isAdmin && d.owner !== me?.username}>
            {t('actRestore')}
          </Button>
          {isAdmin && (
            <Button size="small" danger onClick={() => { setPurgeTarget(d); setPurgeName('') }}>
              {t('actPurge')}
            </Button>
          )}
        </Space>
      ),
    },
  ]

  const currentFolderName = useMemo(() => {
    if (folderId === 'all') return t('folderAll')
    if (folderId === 'none') return t('folderNone')
    return folders.items.find((x: any) => String(x.id) === folderId)?.name || t('folders')
  }, [folderId, folders, t])

  const toggleFolderWide = () => {
    const next = !folderWide
    setFolderWide(next)
    try { localStorage.setItem(FOLDER_WIDE_KEY, next ? '1' : '0') } catch { /* 隐私模式下记住一次就够了 */ }
  }

  const canDragFolders = isAdmin || folders.items.some((f: any) => f.owner === me?.username)

  /** 非空目录不让删：返回一句"还差什么"，空目录返回 undefined。
      subCnt 是含子树的篇数，所以"父目录空不空"看的是整棵子树，不是只看直属那层。 */
  const folderDeleteBlock = (n: any): string | undefined => {
    const docs = Number(n?.subCnt || 0)
    const subs = Number(n?.subFolders || 0)
    if (docs > 0 && subs > 0) return t('folderDeleteHasBoth', { d: docs, s: subs })
    if (docs > 0) return t('folderDeleteHasDocs', { n: docs })
    if (subs > 0) return t('folderDeleteHasSubs', { n: subs })
    return undefined
  }

  const folderNodeTitle = (n: any) => (
    <span style={{ display: 'flex', alignItems: 'center', gap: 6, width: '100%' }}>
      {n.children.length ? <FolderOpenOutlined /> : <FolderOutlined />}
      <span style={{ flex: 1, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}
        title={folderPath(n.id)}>{n.name}</span>
      <span style={{ color: token.colorTextTertiary, fontSize: 12 }}
        title={n.children.length ? t('folderCntSub', { sub: n.cnt, all: n.subCnt }) : undefined}>{n.subCnt}</span>
      {canManageFolder(n) && (() => {
        const idx = Number(n.sibIdx ?? -1)
        const last = Number(n.sibLen ?? 0) - 1
        return (
        <Dropdown trigger={['click']} menu={{
          items: [
            { key: 'sub', label: t('folderNewSub') },
            { key: 'rename', label: t('folderRename') },
            { type: 'divider' },
            {
              key: 'up', label: t('folderMoveUp'), disabled: idx <= 0,
              title: idx <= 0 ? t('folderMoveUpEdge') : undefined,
            },
            {
              key: 'down', label: t('folderMoveDown'), disabled: idx < 0 || idx >= last,
              title: idx < 0 || idx >= last ? t('folderMoveDownEdge') : undefined,
            },
            {
              key: 'top', label: t('folderMoveTop'), disabled: !n.parentId,
              title: n.parentId ? undefined : t('folderMoveTopEdge'),
            },
            { type: 'divider' },
            {
              key: 'del', label: t('folderDelete'), danger: true,
              disabled: !!folderDeleteBlock(n),
              title: folderDeleteBlock(n),
            },
          ],
          onClick: ({ key, domEvent }) => {
            domEvent.stopPropagation()
            if (key === 'sub') { setFolderModal({ mode: 'create', parentId: n.id }); setFolderName('') }
            if (key === 'rename') {
              setFolderModal({ mode: 'rename', id: n.id, parentId: n.parentId })
              setFolderName(n.name)
            }
            if (key === 'up') void moveFolderSibling(n.id, -1)
            if (key === 'down') void moveFolderSibling(n.id, 1)
            if (key === 'top') void moveFolderToTop(n.id)
            if (key === 'del') removeFolder(n)
          },
        }}>
          {/* 裸图标不能 Tab 到、也读不出来——换成真 button，Enter/Space 就能开菜单。
              keydown 只截 Enter/Space：这两个键会被 rc-tree 抢去"激活当前节点"（实测既开不了
              菜单还顺手改了筛选）；方向键要继续冒泡给树，否则键盘用户从按钮上就出不去了。
              stopPropagation 仍要留着：否则点菜单按钮会顺手把目录选中、把文档列表筛走。 */}
          <Button type="text" size="small" className="kb-folder-more"
            aria-label={t('folderActions')} aria-haspopup="menu"
            icon={<MoreOutlined />}
            onClick={(e) => e.stopPropagation()}
            onKeyDown={(e) => { if (e.key === 'Enter' || e.key === ' ') e.stopPropagation() }} />
        </Dropdown>
        )
      })()}
    </span>
  )

  const buildFolderTreeData = (list: any[]): Record<string, unknown>[] => list.map((n) => ({
    key: String(n.id),
    title: folderNodeTitle(n),
    isLeaf: !n.children.length,
    ...(n.children.length ? { children: buildFolderTreeData(n.children) } : {}),
  }))

  /* 长目录名撑破面板的根因：.ant-tree-node-content-wrapper 是 flex 子项且 min-width:auto，
     不肯收缩到内容宽度以下，于是名字越长整行越宽，计数与 ⋮ 被顶出卡片。
     给它 min-width:0，标题里那条 flex:1 + ellipsis 才真正生效。 */
  const folderTreeStyle = `
.kb-folder-tree { overflow: hidden; }
.kb-folder-tree .ant-tree-treenode { max-width: 100%; }
.kb-folder-tree .ant-tree-node-content-wrapper { min-width: 0; overflow: hidden; }
.kb-folder-tree .ant-tree-title { display: block; min-width: 0; overflow: hidden; }
.kb-folder-tree .kb-folder-more { flex: none; width: 22px; min-width: 22px; height: 22px; padding: 0; }
`

  const folderPanel = (
    <Card size="small" styles={{ body: { padding: 8 } }}
      title={(
        <Space size={4}>
          <span style={{ fontSize: 13 }}>{t('folders')}</span>
          <Tooltip title={t('folderDragHint', { n: FOLDER_MAX_DEPTH })} styles={{ root: { maxWidth: 300, lineHeight: 1.7 } }}>
            {/* 可聚焦：键盘 Tab 到它也能看到同一份说明，与卡头其它提示同判 */}
            <span tabIndex={0} style={{ fontSize: 12, color: token.colorTextTertiary, cursor: 'default', display: 'inline-flex' }}>
              <InfoCircleOutlined />
            </span>
          </Tooltip>
        </Space>
      )}
      extra={(
        <Space size={0}>
          {screens.md !== false && (
          <Tooltip title={t(folderWide ? 'folderPanelNarrow' : 'folderPanelWide')}>
            <Button size="small" type="text"
              aria-label={t(folderWide ? 'folderPanelNarrow' : 'folderPanelWide')}
              icon={folderWide ? <ColumnWidthOutlined /> : <ExpandAltOutlined />}
              style={folderWide ? { color: token.colorPrimary } : undefined}
              onClick={toggleFolderWide} />
          </Tooltip>
          )}
          <Button size="small" type="text" icon={<PlusOutlined />}
            onClick={() => { setFolderModal({ mode: 'create', parentId: null }); setFolderName('') }} />
        </Space>
      )}>
      <div style={folderRowStyle(folderId === 'all')}
        onClick={() => { setFolderId('all'); setPage(1); setFolderDrawer(false) }}>
        <FolderOutlined /><span style={{ flex: 1 }}>{t('folderAll')}</span>
        <span style={{ color: token.colorTextTertiary }}>{stats?.docs || 0}</span>
      </div>
      <div style={folderRowStyle(folderId === 'none')}
        onClick={() => { setFolderId('none'); setPage(1); setFolderDrawer(false) }}>
        <FolderOutlined /><span style={{ flex: 1 }}>{t('folderNone')}</span>
        <span style={{ color: token.colorTextTertiary }}>{folders.uncategorized}</span>
      </div>
      {folderTree.roots.length > 0 ? (
        <>
          <Tree
            blockNode
            className="kb-folder-tree"
            style={{ background: 'transparent', marginTop: 4 }}
            treeData={buildFolderTreeData(folderTree.roots)}
            expandedKeys={expandedFolderKeys}
            onExpand={(keys) => setExpandedFolderKeys(keys)}
            selectedKeys={[folderId]}
            onSelect={(keys) => {
              // 再点一次已选中的目录时 antd 回的是空数组：那不该把筛选条件清掉
              if (!keys.length) return
              setFolderId(String(keys[0])); setPage(1); setFolderDrawer(false)
            }}
            draggable={canDragFolders
              ? { icon: false, nodeDraggable: (node: any) => canManageFolder(folderTree.nodes.get(Number(node.key))) }
              : false}
            onDrop={(info) => { void handleFolderDrop(info as any) }}
          />
        </>
      ) : (
        <div style={{ padding: '6px 4px', color: token.colorTextTertiary, fontSize: 12 }}>
          {t('quickCreate')}
          <div style={{ marginTop: 6, display: 'flex', gap: 4, flexWrap: 'wrap' }}>
            {[t('quickExam'), t('quickTextbook'), t('quickLessonPlan'), t('quickStandard')].map((n) => (
              <Tag key={n} style={{ cursor: 'pointer', margin: 0 }} onClick={() => quickCreate(n)}>+{n}</Tag>
            ))}
          </div>
        </div>
      )}
      <style>{folderTreeStyle}</style>
    </Card>
  )

  if (disabled) {
    return (
      <div>
        <PageHeader
          icon={<DatabaseOutlined />}
          title={t('title')}
          subtitle={t('pageSub', '教材、讲义、试题统一入库，检索与互动课堂都从这里取资料')}
        />
        <Card>
          <Alert type="warning" showIcon title={t('disabledTitle')} description={t('disabledHint')} />
        </Card>
      </div>
    )
  }

  return (
    <div>
      <PageHeader
        icon={<DatabaseOutlined />}
        title={t('title')}
        subtitle={t('pageSub', '教材、讲义、试题统一入库，检索与互动课堂都从这里取资料')}
        extra={(
          <>
            <AiRuntimeChips density="compact" />
            <Button type="primary" icon={<CloudUploadOutlined />}
              onClick={() => { setUploadFolder(folderId === 'all' ? 'none' : folderId); setUploadOpen(true) }}>
              {t('upload')}
            </Button>
            {!isAdmin && (
              <Button icon={<SearchOutlined />} onClick={() => { setTestOpen(true); setTestRes(null) }}>{t('menuTest')}</Button>
            )}
            {isAdmin && (
              <Dropdown
                menu={{
                  items: [
                    { key: 'test', label: t('menuTest') },
                    { key: 'refill', label: t('menuRefill'), disabled: refillBusy },
                    { key: 'rebuild', label: t('menuRebuild') },
                  ],
                  onClick: ({ key }) => {
                    if (key === 'test') { setTestOpen(true); setTestRes(null) }
                    if (key === 'refill') doRefill()
                    if (key === 'rebuild') setRebuildOpen(true)
                  },
                }}
              >
                <Button icon={<SettingOutlined />}>{t('maintenance')}</Button>
              </Dropdown>
            )}
          </>
        )}
      >
        {(localVecPending || vecGap > 0) && (
          <Space wrap size={12}>
            {localVecPending && (
              <Tooltip title={t('localChannelHint', { model: localEmbedModel })} styles={{ root: { maxWidth: 380, lineHeight: 1.7 } }}>
                {/* 可聚焦：键盘 Tab 到它也能看到同一份说明 */}
                <span tabIndex={0} style={{ fontSize: 12, color: 'var(--text-secondary)', cursor: 'default', whiteSpace: 'nowrap' }}>
                  <InfoCircleOutlined style={{ marginInlineEnd: 4 }} />{t('localChannelPending')}
                </span>
              </Tooltip>
            )}
            {vecGap > 0 && (
              <Tooltip title={t('vecGapAlert', { n: vecGap })} styles={{ root: { maxWidth: 380, lineHeight: 1.7 } }}>
                <span tabIndex={0} style={{ fontSize: 12, color: token.colorWarningText, cursor: 'default', whiteSpace: 'nowrap' }}>
                  <ExclamationCircleOutlined style={{ marginInlineEnd: 4 }} />{t('vecGapInline', { n: vecGap })}
                </span>
              </Tooltip>
            )}
            {vecGap > 0 && isAdmin && (
              <Button size="small" type="link" loading={refillBusy} onClick={doRefill}
                style={{ paddingInline: 2, fontSize: 12, color: token.colorWarningText }}>
                {t('vecGapAction')}
              </Button>
            )}
          </Space>
        )}
      </PageHeader>

      <Row gutter={[12, 12]} align="stretch">
        <Col xs={12} md={6}>
          <Card size="small" style={{ height: '100%' }}>
            <Statistic title={t('statDocs')} value={stats?.docs || 0} suffix={`/ ${stats?.quota_docs || '-'}`} />
            {/* 窄屏下 nowrap 会把"无文本 0"裁掉、筛选入口再也点不到——放开换行 */}
            <div style={{ fontSize: 12, marginTop: 2, lineHeight: 1.7 }}>
              <a onClick={() => { setStatus('ready'); setPage(1) }}>{t('stReady')} {stats?.ready ?? 0}</a>
              {' · '}<a onClick={() => { setStatus('processing'); setPage(1) }}>{t('stProcessing')} {Math.max(0, (stats?.docs ?? 0) - (stats?.ready ?? 0) - (stats?.failed ?? 0) - (stats?.empty ?? 0))}</a>
              {' · '}<a onClick={() => { setStatus('failed'); setPage(1) }}>{t('stFailed')} {stats?.failed ?? 0}</a>
              {' · '}<a onClick={() => { setStatus('empty'); setPage(1) }}>{t('stEmpty')} {stats?.empty ?? 0}</a>
            </div>
          </Card>
        </Col>
        <Col xs={12} md={6}>
          <Card size="small" style={{ height: '100%' }}>
            <Statistic title={t('statChunks')} value={stats?.chunks || 0} />
            <div style={{ fontSize: 12, color: token.colorTextTertiary, marginTop: 2, whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis' }}>
              {t('statChunksSub', { n: caps?.max_chars ?? 2500 })}
            </div>
          </Card>
        </Col>
        <Col xs={12} md={6}>
          <Card size="small" style={{ height: '100%' }}>
            <Statistic title={t('statVec')} value={Math.round((stats?.vec_coverage || 0) * 100)} suffix="%" />
            {/* 子行说人话：哪个通道给多少篇文档建过向量。原先的 cloud·text-embedding-v4×1 是接口签名直出，
                ×N 容易被读成乘号、模型名对教师也没有行动价值；签名与模型名收进 Tooltip 供排障核对。 */}
            <Tooltip
              title={(stats?.vec_channels || []).length || stats?.embed ? (
                <div style={{ lineHeight: 1.7 }}>
                  {(stats?.vec_channels || []).map((c) => (
                    <div key={`${c.provider}|${c.model}`}>
                      {t(c.provider === 'local' ? 'vecChanLocal' : 'vecChanCloud')} · {c.model} · {t('vecChanDocs', { n: c.docs })}
                    </div>
                  ))}
                  {stats?.embed && <div>{t('embedSig')}: {stats.embed.sig}</div>}
                </div>
              ) : undefined}
            >
              <div style={{ fontSize: 12, color: token.colorTextTertiary, marginTop: 2, whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis' }}>
                {(stats?.vec_channels || []).length
                  ? (stats!.vec_channels || []).map((c) => `${t(c.provider === 'local' ? 'vecChanLocal' : c.provider === 'cloud' ? 'vecChanCloud' : c.provider)} ${t('vecChanDocs', { n: c.docs })}`).join(' · ')
                  : `${stats?.embed?.provider || '-'}·${stats?.embed?.model || '-'}`}
              </div>
            </Tooltip>
          </Card>
        </Col>
        <Col xs={12} md={6}>
          <Card size="small" style={{ height: '100%' }}>
            <Statistic title={t('statCapacity')} value={stats?.used_mb ?? stats?.size_mb ?? 0}
              suffix={`/ ${stats?.quota_mb || '-'} MB`} />
            {/* 底行与其它三卡的说明行同高（18px），进度条在其中垂直居中 */}
            <div style={{ marginTop: 2, minHeight: 18, display: 'flex', alignItems: 'center' }}>
              <Progress percent={stats?.quota_mb ? Math.min(100, Math.round(((stats?.used_mb ?? stats?.size_mb ?? 0) / stats.quota_mb) * 100)) : 0}
                size="small" style={{ marginBottom: 0, flex: 1 }} />
            </div>
          </Card>
        </Col>
      </Row>

      <Card style={{ marginTop: 16 }}>
        <Tabs
          activeKey={tab}
          onChange={setTab}
          items={[
            {
              key: 'docs',
              label: t('tabDocs'),
              children: (
                <>
                  <div style={{ display: 'flex', gap: 16, flexWrap: 'wrap' }}>
                    {screens.md !== false ? (
                      <div style={{
                          width: folderWide ? 'clamp(300px, 42%, 520px)' : FOLDER_NARROW_W,
                          flexShrink: 0, transition: 'width .18s ease',
                        }}>{folderPanel}</div>
                    ) : null}
                    <div style={{ flex: 1, minWidth: screens.md !== false ? 320 : 0 }}>
                  <Space wrap style={{ marginBottom: 12 }}>
                    {screens.md === false && (
                      <Button icon={<FolderOutlined />} onClick={() => setFolderDrawer(true)}>{currentFolderName}</Button>
                    )}
                    <Input allowClear prefix={<SearchOutlined />} placeholder={t('searchPh')}
                      value={q} onChange={(e) => { setQ(e.target.value); setPage(1) }} style={{ width: 220 }} />
                    <Select value={status} onChange={(v) => { setStatus(v); setPage(1) }} style={{ width: 150 }}
                      options={[
                        { value: '', label: t('stAll') },
                        { value: 'ready', label: t('stReady') },
                        { value: 'processing', label: t('stProcessing') },
                        { value: 'failed', label: t('stFailed') },
                        { value: 'empty', label: t('stEmpty') },
                      ]} />
                    <Select value={scope} onChange={(v) => { setScope(v); setPage(1) }} style={{ width: 140 }}
                      options={[
                        { value: 'all', label: t('scopeAll') },
                        { value: 'mine', label: t('scopeMine') },
                      ]} />
                    {!!q.trim() && (
                      <Button type="link" size="small"
                        onClick={() => { setTestQ(q.trim()); setTestRes(null); setTestOpen(true); runTest(q.trim()) }}>
                        {t('searchContent')}
                      </Button>
                    )}
                    <Button icon={<ReloadOutlined />} onClick={() => { load(); useAiRuntimeStore.getState().load(true) }}>{t('refresh')}</Button>
                    {selected.length > 0 && (
                      <>
                        <Button icon={<FolderOutlined />} onClick={() => { setBatchFolder('none'); setBatchMoveOpen(true) }}>
                          {t('batchMove', { n: selected.length })}
                        </Button>
                        <Button icon={<ReloadOutlined />} onClick={batchReindex}>
                          {t('batchReindex', { n: selected.length })}
                        </Button>
                        <Button danger icon={<DeleteOutlined />} onClick={batchRemove}>
                          {t('batchRemove', { n: selected.length })}
                        </Button>
                      </>
                    )}
                  </Space>
                  <Table
                    rowKey="id"
                    size="middle"
                    rowSelection={{
                      selectedRowKeys: selected,
                      onChange: (keys) => setSelected(keys),
                      getCheckboxProps: (d) => ({
                        disabled: !(isAdmin || d.owner === me?.username),
                      }),
                    }}
                    columns={docColumns}
                    dataSource={docs}
                    loading={loading}
                    scroll={{ x: 790 }}
                    onChange={(p, _f, sorter) => {
                      // 服务端排序：换排序回第一页；仅翻页/改页大小不动排序
                      const sv: any = Array.isArray(sorter) ? sorter[0] : sorter
                      const ns = sv && sv.order
                        ? { field: String(sv.field ?? sv.columnKey), order: (sv.order === 'ascend' ? 'asc' : 'desc') as 'asc' | 'desc' }
                        : null
                      if (JSON.stringify(ns) !== JSON.stringify(sort)) { setSort(ns); setPage(1) } else { setPage(p?.current || 1) }
                      setPageSize(p?.pageSize || 20)
                    }}
                    pagination={{
                      current: page, pageSize, total, showSizeChanger: true,
                      pageSizeOptions: [20, 50],
                    }}
                    locale={{ emptyText: <Empty description={t('emptyDesc')} /> }}
                  />
                    </div>
                  </div>
                </>
              ),
            },
            {
              key: 'trash',
              // 教师回收站只列自己的文档，徽标计数不能借用全校 stats.trash_docs
              label: `${t('tabTrash')}${isAdmin && stats?.trash_docs ? ` (${stats.trash_docs})` : ''}`,
              children: (
                <>
                  {/* 降噪：空回收站里"仍占容量"与当前无关，整条不渲染；有件时才在表格上方留一行灰字。
                      与卡头那两条小字同判——政策提醒不是页面故障，不该用整幅黄 Alert 把列表下推。 */}
                  {trash.length > 0 && (
                    <div style={{ fontSize: 12, color: token.colorTextTertiary, margin: '0 0 8px' }}>
                      <InfoCircleOutlined style={{ marginInlineEnd: 4 }} />
                      {t('trashNotice', { days: caps?.trash_days ?? 30 })}
                      {!isAdmin && <span> · {t('trashMine')}</span>}
                    </div>
                  )}
                  <Table rowKey="id" size="middle" columns={trashColumns} dataSource={trash}
                    pagination={false} scroll={{ x: 700 }} />
                </>
              ),
            },
          ]}
        />
      </Card>

      <input ref={fileRef} type="file" multiple accept={acceptAttr}
        style={{ display: 'none' }} onChange={onPick} />
      <input ref={replaceRef} type="file" accept={acceptAttr}
        style={{ display: 'none' }} onChange={onReplacePick} />

      <Modal
        open={uploadOpen}
        onCancel={() => setUploadOpen(false)}
        title={<Space><CloudUploadOutlined style={{ color: token.colorPrimary }} />{t('uploadTitle')}</Space>}
        width={560}
        centered
        mask={{ closable: false }}
        footer={[
          <Button key="clear" onClick={() => setQueue([])} disabled={queue.some((x) => x.state === 'uploading')}>
            {t('clearDone')}
          </Button>,
          <Button key="close" type="primary" onClick={() => setUploadOpen(false)}>{t('close')}</Button>,
        ]}
      >
        <div
          onClick={() => fileRef.current?.click()}
          onDragOver={(e) => { e.preventDefault(); setDragOver(true) }}
          onDragLeave={() => setDragOver(false)}
          onDrop={(e) => {
            e.preventDefault()
            setDragOver(false)
            const fs = Array.from(e.dataTransfer.files || [])
            if (fs.length) processFiles(fs)
          }}
          style={{
            border: `1.5px dashed ${dragOver ? token.colorPrimary : token.colorPrimaryBorder}`,
            borderRadius: 12,
            padding: '30px 16px',
            textAlign: 'center',
            cursor: 'pointer',
            background: dragOver ? token.colorPrimaryBg : token.colorFillQuaternary,
            transition: 'border-color .2s, background .2s',
          }}
        >
          <div style={{
            width: 56, height: 56, margin: '0 auto 10px', borderRadius: '50%',
            background: token.colorPrimaryBg, display: 'flex', alignItems: 'center', justifyContent: 'center',
          }}>
            <CloudUploadOutlined style={{ fontSize: 28, color: token.colorPrimary }} />
          </div>
          <div style={{ fontSize: 15, fontWeight: 500 }}>{t('dropHint')}</div>
          <div style={{ fontSize: 12, color: token.colorTextTertiary, marginTop: 6 }}>{t('uploadRules', { exts: extsText, mb: maxMb })}</div>
        </div>

        <div style={{ marginTop: 16 }}>
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'baseline' }}>
            <div style={{ fontSize: 12, color: token.colorTextTertiary, marginBottom: 6 }}>{t('moveTarget')}</div>
            <Button size="small" type="link" style={{ paddingInline: 4, marginBottom: 6 }}
              onClick={() => {
                setFolderModal({ mode: 'create', parentId: /^\d+$/.test(uploadFolder) ? Number(uploadFolder) : null })
                setFolderName('')
              }}>{t('newFolder')}</Button>
          </div>
          <TreeSelect style={{ width: '100%' }} value={uploadFolder} onChange={setUploadFolder}
            treeDefaultExpandAll
            treeData={[{ value: 'none', title: t('folderNone') }, ...buildFolderSelectData(folderTree.roots)]} />
        </div>

        {queue.length > 0 && (
          <div style={{
            marginTop: 16, maxHeight: 280, overflowY: 'auto',
            border: `1px solid ${token.colorBorderSecondary}`, borderRadius: 8, padding: '2px 12px', background: token.colorFillQuaternary,
          }}>
            {queue.map((item) => (
              <div key={item.uid} style={{ padding: '8px 0', borderBottom: `1px solid ${token.colorBorderSecondary}` }}>
                <div style={{ display: 'flex', justifyContent: 'space-between', gap: 8 }}>
                  <span style={{ overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>{item.name}</span>
                  <span style={{ fontSize: 12, color: token.colorTextTertiary, flexShrink: 0 }}>{fmtSize(item.size)}</span>
                </div>
                <div style={{ marginTop: 4 }}>
                  {item.state === 'queued' && <Tag>{t('qWaiting')}</Tag>}
                  {item.state === 'uploading' && <Progress percent={item.progress} size="small" />}
                  {item.state === 'done' && <Tag color="success">{t('qDone')}</Tag>}
                  {item.state === 'failed' && <Tag color="error">{item.reason || t('qFailed')}</Tag>}
                  {item.state === 'failed' && !item.skipId && item.attempted && (
                    <Button size="small" style={{ marginLeft: 6 }} onClick={() => retryItem(item)}>{t('retry')}</Button>
                  )}
                  {item.state === 'failed' && item.skipId && item.skipReason === 'in_trash' && (
                    <Space size={4} style={{ marginTop: 4 }}>
                      <Button size="small" onClick={() => restoreSkipped(item)}>{t('restoreExisting')}</Button>
                      <Button size="small" type="primary" onClick={() => uploadAnyway(item)}>{t('uploadAnyway')}</Button>
                    </Space>
                  )}
                  {item.state === 'failed' && item.skipId && item.skipReason === 'duplicate' && (
                    <Space size={4} style={{ marginTop: 4 }}>
                      <Button size="small" type="primary" onClick={() => locateDoc(item)}>{t('locate')}</Button>
                    </Space>
                  )}
                </div>
              </div>
            ))}
          </div>
        )}
      </Modal>

      <Drawer open={detailOpen} onClose={() => setDetailOpen(false)} size={640} title={detail?.name}>
        {detail && (
          <>
            <Descriptions size="small" column={2} bordered items={[
              { key: 'size', label: t('colSize'), children: fmtSize(detail.size) },
              { key: 'pages', label: t('colPages'), children: chunksCell(detail) },
              { key: 'status', label: t('colStatus'), children: statusCell(detail) },
              { key: 'owner', label: t('colOwner'), children: detail.owner || '-' },
              { key: 'created', label: t('colCreated'), children: detail.created_at || '-' },
              { key: 'updated', label: t('colUpdated'), children: detail.updated_at || '-' },
            ]} />

            {(() => {
              const canEditDoc = isAdmin || detail.owner === me?.username
              return (
                <div style={{ marginTop: 14, padding: '12px 14px', borderRadius: 10, border: '1px solid rgba(22,119,255,0.22)', background: 'rgba(22,119,255,0.05)' }}>
                  <Space size={6} style={{ marginBottom: 8 }}>
                    <RobotOutlined />
                    <Typography.Text strong>{t('aiSummaryTitle')}</Typography.Text>
                    {aiTags.length > 0 && !aiEditing && (
                      <Space size={4} wrap>
                        {aiTags.map((tag) => <Tag key={tag} color="blue">{tag}</Tag>)}
                      </Space>
                    )}
                  </Space>
                  {aiEditing ? (
                    <>
                      <Input.TextArea
                        value={aiDraft}
                        onChange={(e) => setAiDraft(e.target.value)}
                        maxLength={1000}
                        autoSize={{ minRows: 3, maxRows: 7 }}
                        placeholder={t('aiSummaryPlaceholder')}
                      />
                      <Select
                        mode="tags"
                        value={aiTagDraft}
                        onChange={setAiTagDraft}
                        style={{ width: '100%', marginTop: 8 }}
                        placeholder={t('aiSummaryTagsLabel')}
                        tokenSeparators={[',', '，']}
                      />
                      <Space style={{ marginTop: 8 }}>
                        <Button type="primary" size="small" icon={<SaveOutlined />} loading={aiSaving} onClick={handleSaveAiSummary}>
                          {t('aiSummarySave')}
                        </Button>
                        <Button size="small" onClick={() => setAiEditing(false)}>{t('aiSummaryCancel')}</Button>
                      </Space>
                    </>
                  ) : aiSummary ? (
                    <>
                      <div style={{ fontSize: 13, lineHeight: 1.75, whiteSpace: 'pre-wrap' }}>{aiSummary}</div>
                      {canEditDoc && (
                        <Space style={{ marginTop: 8 }}>
                          <Button size="small" icon={<EditOutlined />} onClick={() => { setAiDraft(aiSummary); setAiTagDraft(aiTags); setAiEditing(true) }}>
                            {t('aiSummaryEdit')}
                          </Button>
                          <Button size="small" icon={<ReloadOutlined />} loading={aiLoading} onClick={handleGenerateAiSummary}>
                            {t('aiSummaryRegenerate')}
                          </Button>
                        </Space>
                      )}
                    </>
                  ) : canEditDoc ? (
                    <Button size="small" icon={<RobotOutlined />} loading={aiLoading} onClick={handleGenerateAiSummary}>
                      {t('aiSummaryGenerate')}
                    </Button>
                  ) : (
                    <Typography.Text type="secondary">{t('aiSummaryNone')}</Typography.Text>
                  )}
                </div>
              )
            })()}
            {/* 抽屉里直接给动作：上一版只能关掉抽屉回行菜单点，看详情和办事隔了一层 */}
            <Space wrap style={{ marginTop: 12 }}>
              <Button size="small" icon={<DownloadOutlined />} onClick={() => doDownload(detail as KbDoc)}>{t('actDownload')}</Button>
              {(isAdmin || detail.owner === me?.username) && (
                <>
                  <Button size="small" icon={<ReloadOutlined />} disabled={detail.status === 'indexing'}
                    onClick={() => {
                      const id = detail.id
                      doReindex(detail as KbDoc)
                      // 1.5s 后若抽屉还开着才刷新——用户可能已经关了，不能把抽屉弹回来
                      setTimeout(() => { if (detailOpenRef.current) openDetail(id) }, 1500)
                    }}>
                    {t('actReindex')}
                  </Button>
                  <Button size="small" icon={<FolderOutlined />}
                    onClick={() => { setMoveTarget(detail as KbDoc); setMoveFolder(detail.folder_id ? String(detail.folder_id) : 'none') }}>
                    {t('moveTo')}
                  </Button>
                </>
              )}
            </Space>
            {detail.error && <Alert style={{ marginTop: 12 }} type="warning" showIcon title={detail.error} />}
            <Typography.Title level={5} style={{ marginTop: 16 }}>{t('previewTitle')}</Typography.Title>
            {(detail.chunks_preview || []).length === 0 && <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description={t('noPreview')} />}
            {(detail.chunks_preview || []).map((c: any, i: number) => (
              <Card key={i} size="small" style={{ marginBottom: 8 }}
                title={`#${(c.ord ?? i) + 1} ${c.title || ''}`}>
                <div style={{ fontSize: 13, whiteSpace: 'pre-wrap' }}>{(c.text || '').slice(0, 400)}</div>
              </Card>
            ))}
            {(detail.chunks_total || 0) > (detail.chunks_preview || []).length && (
              <Button size="small" block loading={previewLoading} onClick={loadMorePreview} style={{ marginBottom: 8 }}>
                {t('previewMore', { loaded: (detail.chunks_preview || []).length, total: detail.chunks_total })}
              </Button>
            )}
            <Typography.Title level={5} style={{ marginTop: 16 }}>{t('auditTitle')}</Typography.Title>
            {(detail.audit || []).map((a: any, i: number) => (
              <div key={i} style={{ fontSize: 12, color: token.colorTextSecondary }}>
                {a.created_at} · {t(`audit_${a.action}`, { defaultValue: a.action })} · {a.username || '-'}
              </div>
            ))}
          </>
        )}
      </Drawer>

      <Modal open={!!folderModal}
        onCancel={() => { setFolderModal(null); setFolderName('') }}
        title={folderModal?.mode === 'rename' ? t('folderRename') : t('newFolder')}
        okText={t('ok')} cancelText={t('cancel')}
        okButtonProps={{ disabled: !folderName.trim() }}
        onOk={submitFolder}>
        <Input value={folderName} maxLength={30} placeholder={t('folderNamePh')}
          onChange={(e) => setFolderName(e.target.value)} onPressEnter={submitFolder} />
        {folderModal?.mode === 'create' && (
          <>
            <div style={{ fontSize: 12, color: token.colorTextTertiary, margin: '14px 0 6px' }}>{t('folderParent')}</div>
            <TreeSelect style={{ width: '100%' }} treeDefaultExpandAll
              value={folderModal.parentId == null ? 'top' : String(folderModal.parentId)}
              onChange={(v) => setFolderModal({ ...folderModal, parentId: v === 'top' ? null : Number(v) })}
              treeData={[{ value: 'top', title: t('folderParentTop') }, ...buildFolderSelectData(folderTree.roots)]} />
            <div style={{ fontSize: 12, color: token.colorTextTertiary, marginTop: 6, lineHeight: 1.6 }}>
              {t('folderDepthHint', { n: FOLDER_MAX_DEPTH })}
            </div>
          </>
        )}
      </Modal>

      <Modal open={!!moveTarget} onCancel={() => setMoveTarget(null)}
        title={t('moveTitle', { name: moveTarget?.name || '' })}
        okText={t('ok')} cancelText={t('cancel')} onOk={submitMove}>
        <TreeSelect style={{ width: '100%' }} value={moveFolder} onChange={setMoveFolder}
          treeDefaultExpandAll
          treeData={[{ value: 'none', title: t('folderNone') }, ...buildFolderSelectData(folderTree.roots, true)]} />
      </Modal>

      <Modal open={batchMoveOpen} onCancel={() => setBatchMoveOpen(false)}
        title={t('batchMoveTitle', { n: selected.length })}
        okText={t('ok')} cancelText={t('cancel')} onOk={submitBatchMove}>
        <TreeSelect style={{ width: '100%' }} value={batchFolder} onChange={setBatchFolder}
          treeDefaultExpandAll
          treeData={[{ value: 'none', title: t('folderNone') }, ...buildFolderSelectData(folderTree.roots, true)]} />
      </Modal>

      <Modal open={testOpen} onCancel={() => setTestOpen(false)} footer={null} title={t('testTitle')} width={680}>
        <Space.Compact style={{ width: '100%' }}>
          <Input value={testQ} onChange={(e) => setTestQ(e.target.value)} onPressEnter={() => runTest()}
            placeholder={t('testPh')} />
          <Select value={testK} onChange={(v) => setTestK(v)} style={{ width: 96 }}
            options={[5, 8, 12, 20].map((n) => ({ value: n, label: t('testHits', { n }) }))} />
          <Button type="primary" loading={testLoading} onClick={() => runTest()}>{t('runTest')}</Button>
        </Space.Compact>
        {testRes && (
          <div style={{ marginTop: 12 }}>
            <div style={{ fontSize: 12, color: token.colorTextTertiary, marginBottom: 8 }}>
              {t('testStat', {
                ms: testRes.stat?.elapsed_ms ?? 0,
                kw: testRes.stat?.kw ?? 0,
                vec: testRes.stat?.vec?.ok ? t('vecOn') : t('vecOff'),
              })}
            </div>
            {(testRes.items || []).map((h: any, i: number) => (
              <Card key={i} size="small" style={{ marginBottom: 8 }}
                title={<span><a onClick={() => openDetail(h.doc_id)}>{`${i + 1}. 《${h.doc_name}》 ${h.title || ''}`}</a>
                  <Tag style={{ marginLeft: 8 }} color="blue">{h.score}</Tag>
                  <Tag>{h.cos}</Tag>
                  <Tag color="geekblue">{(h.legs || []).join('+')}</Tag>
                </span>}>
                <div style={{ fontSize: 13 }}>{(h.text || '').slice(0, 220)}</div>
              </Card>
            ))}
            {(testRes.items || []).length === 0 && <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} />}
          </div>
        )}
      </Modal>

      <Modal open={rebuildOpen} onCancel={() => setRebuildOpen(false)} title={t('rebuildTitle')}
        okText={t('ok')} cancelText={t('cancel')} onOk={doRebuild}>
        <Alert type="warning" showIcon title={t('rebuildWarn')} />
      </Modal>

      <Drawer open={screens.md === false && folderDrawer} onClose={() => setFolderDrawer(false)} size={300} title={t('folders')}>
        {folderPanel}
      </Drawer>

      <Modal open={!!purgeTarget} onCancel={() => setPurgeTarget(null)} title={t('purgeTitle')}
        okText={t('purgeOk')} cancelText={t('cancel')}
        okButtonProps={{ danger: true, disabled: purgeName.trim() !== (purgeTarget?.name || '') }}
        onOk={confirmPurge}>
        <p>{t('purgeConfirm', { name: purgeTarget?.name || '' })}</p>
        <Input value={purgeName} onChange={(e) => setPurgeName(e.target.value)}
          placeholder={purgeTarget?.name || ''} />
      </Modal>
    </div>
  )
}
