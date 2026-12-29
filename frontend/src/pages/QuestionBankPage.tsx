import React, { useState, useEffect, useCallback, useMemo, useRef } from 'react'
import { Layout, Card, Table, Button, Modal, Form, Input, Select, Segmented, InputNumber, Tag, Space, Typography, Tooltip, Popconfirm, Popover, Row, Col, Divider, Empty, Tabs, Upload, DatePicker, Dropdown, Badge, Checkbox, theme, type MenuProps } from 'antd'
import { message, modalApi } from '../utils/feedback'
import {
  PlusOutlined, ReloadOutlined, EditOutlined, DeleteOutlined, ClearOutlined,
  LoadingOutlined, BookOutlined, FilterOutlined, FileTextOutlined, UploadOutlined, TagsOutlined,
  BarChartOutlined, ExclamationCircleOutlined, UndoOutlined,
  PictureOutlined, UpOutlined, ToolOutlined, DownloadOutlined, SnippetsOutlined, NumberOutlined,
} from '@ant-design/icons'
import { Link, useNavigate, useSearchParams } from 'react-router-dom'
import dayjs, { type Dayjs } from 'dayjs'
import * as questionsApi from '../api/questions'
import apiClient from '../api/client'
import { authedFileUrl } from '../api/client'
import KnowledgePointSelect, { splitKps, joinKps } from '../components/KnowledgePointSelect'
import useSubjectOptions from '../hooks/useSubjectOptions'
import { pollAiTask, pollAiTaskWithProgress } from '../api/aiTask'
import {
  imagesFromDataTransfer, isSupportedImage, nameForPasted, readClipboardImages, shrinkImageIfNeeded,
} from '../utils/imageClipboard'
import { usePasteImages } from '../utils/usePasteImages'
import ImageRotateList from '../components/ImageRotateList'
import { describeProgress } from '../utils/aiProgress'
import { useAuthStore } from '../stores/authStore'
import type { QuestionInfo } from '../types'
import { useTranslation } from 'react-i18next'
import PageHeader from '../components/PageHeader'
import AiRuntimeChips from '../components/AiRuntimeChips'
import AnswerLine from '../components/AnswerLine'
import QuestionFormModal from '../components/QuestionFormModal'
import QuestionExportModal from '../components/QuestionExportModal'
import FormulaRenderer, { InlineFormulaText } from '../components/FormulaRenderer'
import { truncateRichText } from '../utils/richTextPreview'
import SVGViewer from '../components/SVGViewer'
import MediaDisplay from '../components/MediaDisplay'
import { TYPE_LABELS, TYPE_COLORS, TYPE_OPTIONS } from '../constants/questionTypes'

const { TextArea } = Input
const { Option } = Select

/** 状态色用半透明叠加而不是固定 hex：不用 darkAlgorithm 的主题里，antd 的
 *  colorSuccessBg 等派生令牌仍是浅色，硬编码会更糟。 */
const TINT = {
  success: { bg: 'rgba(82, 196, 26, 0.08)', border: 'rgba(82, 196, 26, 0.35)' },
  info: { bg: 'rgba(22, 119, 255, 0.06)', border: 'rgba(22, 119, 255, 0.30)' },
  warning: { bg: 'rgba(250, 173, 20, 0.10)', border: 'rgba(250, 173, 20, 0.40)' },
  danger: { bg: 'rgba(255, 77, 79, 0.07)', border: 'rgba(255, 77, 79, 0.35)' },
}

const DIFFICULTY_COLORS: Record<string, string> = {
  easy: 'green',
  medium: 'gold',
  hard: 'red',
}

/**
 * 单元格更新判据：只有这一行的数据对象换了才重渲染。
 * 勾选、开关弹窗、改筛选输入框这类纯本地状态变化，原本会把 50 行 × 8 列的
 * render（Tooltip / Tag / Button / Popconfirm / 公式渲染）全部重算一遍 ——
 * 实测点一个复选框阻塞主线程约 1.1 秒，加这条后回到几十毫秒。
 */
const CELL_UPDATE = (record: QuestionInfo, prevRecord: QuestionInfo) => record !== prevRecord

/** 一次最多提取几张：真正生效的值由系统配置下发（读不到时用这个兜底） */
const DEFAULT_EXTRACT_MAX_IMAGES = 10

/** 提取结果按「来源图片」分组：多页试卷逐张上传时，老师要能对回原图核对 */
function groupExtractedByImage(list: QuestionInfo[]) {
  const groups: { key: string; label: string; items: { q: QuestionInfo; idx: number }[] }[] = []
  list.forEach((q, idx) => {
    const key = String(q.source_image || '')
    let group = groups.find((g) => g.key === key)
    if (!group) {
      group = { key, label: key, items: [] }
      groups.push(group)
    }
    group.items.push({ q, idx })
  })
  return groups
}

const DIFFICULTY_LABELS: Record<string, string> = {
  easy: 'easy',
  medium: 'medium',
  hard: 'hard',
}

type SortField = 'created_at' | 'updated_at' | 'id' | 'difficulty'
interface SortState { sortBy: SortField; order: 'asc' | 'desc' }
const SORT_FIELDS: SortField[] = ['created_at', 'updated_at', 'id', 'difficulty']

/** 每页条数：20 条是"一屏看得完"和"渲染量"的平衡点，用户改过就记住 */
const PAGE_SIZE_KEY = 'smartkb_qb_page_size'
const PAGE_SIZE_OPTIONS = [20, 50, 100]

/** 缩略图 URL：后端按 ?w= 生成小图并强缓存，格子只有 60×30，没必要下原图 */
function withThumb(url: string, width = 160): string {
  // 只对本站题库配图加 ?w=；历史导入里可能有外链，别给外链乱加参数
  if (!url.startsWith('/api/files/question_media/')) return url
  const sep = url.includes('?') ? '&' : '?'
  return `${url}${sep}w=${width}`
}

interface QuestionRefItem {
  id: number
  title?: string
  status?: string
  creator_username?: string
}

/** 列表筛选条件（同时是 URL 下钻参数的载体，见 filtersFromQuery） */
interface QBFilters {
  type?: string
  difficulty?: string
  subject?: string
  creator?: string
  knowledge_points?: string
  kp_state?: string
  /** 质量筛选（统计页下钻用）：no_explanation | no_media | pending_media */
  quality?: string
  keyword?: string
  start_date?: string
  end_date?: string
  /** 回收站视图：'deleted' = 只看已软删的题；不设 = 在用题 */
  status?: string
}

const FILTER_KEYS: (keyof QBFilters)[] = [
  'type', 'difficulty', 'subject', 'creator', 'knowledge_points', 'kp_state', 'quality',
  'keyword', 'start_date', 'end_date', 'status',
]

/** 质量筛选的展示名（键在 questions 命名空间） */
const QUALITY_LABELS: Record<string, string> = {
  no_explanation: 'qualityNoExplanation',
  no_media: 'qualityNoMedia',
  pending_media: 'qualityPendingMedia',
}

/** 支持从统计页下钻：/question-bank?type=...&creator=...&keyword=... */
function filtersFromQuery(qs: string): QBFilters {
  const params = new URLSearchParams(qs)
  const next: QBFilters = {}
  for (const key of FILTER_KEYS) {
    const val = params.get(key)
    if (val) (next as Record<string, string>)[key] = val
  }
  return next
}

/** 内容相同就复用旧对象：filters 是 loadQuestions 的依赖，引用一变就会多发一次请求 */
function sameFilters(a: QBFilters, b: QBFilters): boolean {
  for (const key of FILTER_KEYS) {
    if ((a[key] || undefined) !== (b[key] || undefined)) return false
  }
  return true
}

/** 日期区间同样要"值相等即复用"，否则每次 effect 都产生新数组、连累 dateRange 相关渲染 */
function sameRange(
  a: [Dayjs | null, Dayjs | null] | null,
  b: [Dayjs | null, Dayjs | null] | null,
): boolean {
  if (!a && !b) return true
  if (!a || !b) return false
  return String(a[0]?.valueOf()) === String(b[0]?.valueOf()) && String(a[1]?.valueOf()) === String(b[1]?.valueOf())
}

function rangeFromQuery(qs: string): [Dayjs | null, Dayjs | null] | null {
  const params = new URLSearchParams(qs)
  const sd = params.get('start_date')
  const ed = params.get('end_date')
  if (!sd && !ed) return null
  return [sd ? dayjs(sd) : null, ed ? dayjs(ed) : null]
}

function sortFromQuery(qs: string): SortState {
  const params = new URLSearchParams(qs)
  const raw = params.get('sort') || 'created_at'
  const sortBy = (SORT_FIELDS as string[]).includes(raw) ? (raw as SortField) : 'created_at'
  const order = params.get('order') === 'asc' ? 'asc' : 'desc'
  return { sortBy, order }
}

const QuestionBankPage: React.FC = () => {
  const { t, i18n } = useTranslation('questions')
  const isEn = i18n.language?.startsWith('en')
  const tr = (key: string, zh: string, en: string) => t(key, { defaultValue: isEn ? en : zh })
  const { t: tc } = useTranslation('common')
  const { token } = theme.useToken()
  const user = useAuthStore((s) => s.user)
  const navigate = useNavigate()
  const [searchParams, setSearchParams] = useSearchParams()
  const queryString = searchParams.toString()
  const queryFilters = useMemo(() => filtersFromQuery(queryString), [queryString])
  const queryRange = useMemo(() => rangeFromQuery(queryString), [queryString])

  // 学科清单统一走共享 hook：与组卷/测验同一份，换学科只改配置，不在页面里各拉一份
  const { subjects: subjectOptions, defaultSubject: subjectDefault } = useSubjectOptions()

  // ── 生成试题表单 ──
  const [generateForm] = Form.useForm()
  // 知识点候选由共用控件从课程树拉取（含模块级缓存），此处只负责按学科过滤
  const genSubject = Form.useWatch('subject', generateForm)
  const [generating, setGenerating] = useState(false)
  const [genProgress, setGenProgress] = useState({ step: 0, text: '', count: 0, total: 0 })
  const [generatedQuestions, setGeneratedQuestions] = useState<QuestionInfo[]>([])
  const [showGeneratePanel, setShowGeneratePanel] = useState(false)
  const [genTab, setGenTab] = useState('generate')

  // ── 提取试题 ──
  const [extractSubject, setExtractSubject] = useState('')
  const [extractDifficulty, setExtractDifficulty] = useState('medium')
  const [extractText, setExtractText] = useState('')
  const [extractFile, setExtractFile] = useState<File | null>(null)
  /** 多图提取：数组顺序 = 提取顺序 = 题号顺序 */
  const [extractImageFiles, setExtractImageFilesState] = useState<File[]>([])
  /** 与 state 同步的 ref：add/remove 要在同一个事件里连续判断上限，不能等渲染 */
  const extractImagesRef = useRef<File[]>([])
  const setExtractImageFiles = useCallback((next: File[]) => {
    extractImagesRef.current = next
    setExtractImageFilesState(next)
  }, [])
  /** 后台任务上报的「正在识别第 i/N 张」 */
  const [extractProgress, setExtractProgress] = useState('')
  /** 一次能选几张：跟着系统配置走，避免"界面让选 10 张、后端只收 3 张" */
  const [extractMaxImages, setExtractMaxImages] = useState(DEFAULT_EXTRACT_MAX_IMAGES)

  const [extracting, setExtracting] = useState(false)
  const [extractedQuestions, setExtractedQuestions] = useState<QuestionInfo[]>([])
  const [extractError, setExtractError] = useState<string | null>(null)
  const [extractElapsed, setExtractElapsed] = useState(0)
  const extractTimerRef = useRef<ReturnType<typeof setInterval> | null>(null)

  /** 张数上限来自系统配置，首次打开提取页签时拉一次 */
  const extractLimitsLoadedRef = useRef(false)
  useEffect(() => {
    if (!showGeneratePanel || genTab !== 'extract' || extractLimitsLoadedRef.current) return
    extractLimitsLoadedRef.current = true
    apiClient.get('/api/questions/extract-image-limits')
      .then(({ data }) => {
        const n = Math.floor(Number(data?.max_images))
        if (Number.isFinite(n) && n > 0) setExtractMaxImages(n)

      })
      .catch(() => { extractLimitsLoadedRef.current = false })   // 失败就下次再试，不打扰老师
  }, [showGeneratePanel, genTab])

  /** 追加图片：去重、限流到系统配置的张数上限，并顺手清掉「文档」以免两种输入混着提交 */
  const addExtractImages = useCallback((files: File[]) => {
    const imgs = files.filter(isSupportedImage)
    if (!imgs.length) {
      message.warning(t('dropImageOnly'))
      return
    }
    const next = extractImagesRef.current.slice()
    let dropped = 0
    for (const f of imgs) {
      const dup = next.some((x) => x.name === f.name && x.size === f.size && x.lastModified === f.lastModified)
      if (dup) continue
      if (next.length >= extractMaxImages) {
        dropped += 1
        continue
      }
      next.push(f)
    }
    if (dropped) message.warning(t('imageLimitHit', { max: extractMaxImages }))
    if (next.length === extractImagesRef.current.length) return
    setExtractImageFiles(next)
    setExtractFile(null)
    setExtractError(null)
  }, [t, setExtractImageFiles, extractMaxImages])

  // 只在「智能提取」页签激活时接管 Ctrl+V：粘到别处的图（比如题干编辑器）不应被这里吃掉
  usePasteImages({
    active: showGeneratePanel && genTab === 'extract',
    onFiles: addExtractImages,
    onNothing: () => message.warning(t('dropImageOnly')),
  })

  /** 「粘贴」按钮：浏览器不给读剪贴板（HTTP / 未授权）时降级成按键提示 */
  const handleExtractPaste = async () => {
    try {
      const files = await readClipboardImages()
      if (!files.length) {
        message.warning(t('pasteEmpty'))
        return
      }
      addExtractImages(files)
    } catch {
      message.warning(t('pasteManualHint'))
    }
  }

  /**
   * 右键菜单：浏览器自带的右键「粘贴」只出现在可编辑元素上，这块是普通 div，
   * 原生菜单里没有粘贴项 —— 所以自己造一个。
   */
  const extractContextMenu: MenuProps = {
    items: [
      { key: 'paste', label: t('contextPasteImage'), icon: <SnippetsOutlined /> },
      ...(extractImageFiles.length ? [{ key: 'clear', label: t('clearImages') }] : []),
    ],
    onClick: ({ key, domEvent }) => {
      domEvent.preventDefault()
      if (key === 'paste') void handleExtractPaste()
      if (key === 'clear') setExtractImageFiles([])
    },
  }

  /** 拖拽入口：截图工具把图落到页面上比先存盘再点「选择图片」快得多 */
  const handleExtractDrop = (e: React.DragEvent) => {
    e.preventDefault()
    const files = imagesFromDataTransfer(e.dataTransfer)
    if (!files.length) {
      message.warning(t('dropImageOnly'))
      return
    }
    addExtractImages(files)
  }

  // ── 题库列表 ──
  const [questions, setQuestions] = useState<QuestionInfo[]>([])
  const [total, setTotal] = useState(0)
  const [loading, setLoading] = useState(true)
  const [page, setPage] = useState(1)
  const [pageSize, setPageSize] = useState<number>(() => {
    try {
      const saved = Number(localStorage.getItem(PAGE_SIZE_KEY))
      if (PAGE_SIZE_OPTIONS.includes(saved)) return saved
    } catch { /* 隐私模式下 localStorage 可能不可用 */ }
    return 20
  })
  const [filters, setFilters] = useState<QBFilters>(() => filtersFromQuery(queryString))
  const [keywordInput, setKeywordInput] = useState(() => filtersFromQuery(queryString).keyword || '')
  const [dateRange, setDateRange] = useState<[Dayjs | null, Dayjs | null] | null>(() => rangeFromQuery(queryString))
  const [creatorOptions, setCreatorOptions] = useState<{ username: string; name: string }[]>([])
  /** 题库里实际出现过的学科（可能包含已从配置移除的历史值，如"生物"） */
  const [metaSubjects, setMetaSubjects] = useState<string[]>([])
  const [sort, setSort] = useState<SortState>(() => sortFromQuery(queryString))
  /** 配图缩略图点开看原图（一个 Modal 复用到所有行，避免每行挂 antd Image） */
  const [previewImage, setPreviewImage] = useState<{ src: string; alt: string } | null>(null)

  // 创建者筛选项 + 未标注角标：与统计页共用同一份元数据，页面本来就拉一次，不多打请求
  const [untaggedCount, setUntaggedCount] = useState(0)
  const loadMeta = useCallback(async () => {
    try {
      const meta = await questionsApi.getQuestionAnalyticsMeta()
      setCreatorOptions(meta.creators || [])
      setMetaSubjects(meta.subjects || [])
      setUntaggedCount(Number(meta.untagged_count ?? 0))
    } catch {
      setCreatorOptions([])
    }
  }, [])
  useEffect(() => { void loadMeta() }, [loadMeta])

  // 学科下拉 = 配置里的学科 ∪ 题库里实际存在的学科。
  // 只吃配置会漏掉历史值（如已下线课程的"生物"题），只吃实际值又会出现"数学"这类空学科。
  const subjectFilterOptions = useMemo(() => {
    const set = new Set<string>([...(subjectOptions || []), ...metaSubjects])
    return [...set].filter(Boolean)
  }, [subjectOptions, metaSubjects])

  /** 筛选 + 分页写回 URL：刷新不丢、链接可分享、浏览器前进后退可用 */
  const writeUrl = useCallback((f: QBFilters, p: number, s: SortState) => {
    const next = new URLSearchParams()
    for (const key of FILTER_KEYS) {
      const v = f[key]
      if (v) next.set(key, String(v))
    }
    if (p > 1) next.set('page', String(p))
    if (s.sortBy !== 'created_at' || s.order !== 'desc') {
      next.set('sort', s.sortBy)
      next.set('order', s.order)
    }
    setSearchParams(next, { replace: true })
  }, [setSearchParams])

  /** 唯一的筛选入口：改条件、回到第 1 页、同步 URL、切换视图时清空勾选 */
  const applyFilters = (patch: Partial<QBFilters>, opts?: { keepPage?: boolean }) => {
    const next: QBFilters = { ...filters, ...patch }
    for (const key of FILTER_KEYS) {
      if (!next[key]) delete next[key]
    }
    const p = opts?.keepPage ? page : 1
    // 翻页保留选择（导出要跨页手选）；改筛选/切换在用-回收站才清空
    if (!sameFilters(next, filters)) setSelectedRowKeys([])
    setFilters(next)
    if (p !== page) setPage(p)
    writeUrl(next, p, sort)
  }

  // 一键只看未标注，再点取消；数字与 kp_state=none 的列表口径同源，点进去"共 N 道题"必然对得上
  const toggleUntaggedFilter = () => {
    applyFilters({ kp_state: filters.kp_state === 'none' ? undefined : 'none' })
  }

  const filterChips = useMemo(() => {
    const chips: { key: keyof QBFilters | 'date'; label: string }[] = []
    if (filters.type) chips.push({ key: 'type', label: `${t('questionType')}：${TYPE_LABELS[filters.type] || filters.type}` })
    if (filters.difficulty) chips.push({ key: 'difficulty', label: `${t('difficulty')}：${t(filters.difficulty)}` })
    if (filters.subject) chips.push({ key: 'subject', label: `${t('subject')}：${filters.subject}` })
    if (filters.creator) {
      const c = creatorOptions.find((x) => x.username === filters.creator)
      chips.push({ key: 'creator', label: `${t('creator')}：${c ? c.name : filters.creator}` })
    }
    if (filters.knowledge_points) {
      chips.push({ key: 'knowledge_points', label: `${t('knowledgePoint')}：${filters.knowledge_points}` })
    }
    if (filters.kp_state) {
      chips.push({
        key: 'kp_state',
        label: `${t('kpStateFilter')}：${filters.kp_state === 'none' ? t('kpStateNone') : t('kpStateTagged')}`,
      })
    }
    if (filters.quality) {
      chips.push({
        key: 'quality',
        label: `${t('qualityFilter')}：${QUALITY_LABELS[filters.quality] ? t(QUALITY_LABELS[filters.quality]) : filters.quality}`,
      })
    }
    if (filters.keyword) chips.push({ key: 'keyword', label: t('keywordChip', { value: filters.keyword }) })
    if (filters.start_date || filters.end_date) {
      chips.push({ key: 'date', label: t('dateChip', { range: `${filters.start_date || '…'} ~ ${filters.end_date || '…'}` }) })
    }
    if (filters.status === 'deleted') chips.push({ key: 'status', label: t('viewRecycle') })
    return chips
  }, [filters, creatorOptions, t])

  const resetFilters = () => {
    setKeywordInput('')
    setDateRange(null)
    setSelectedRowKeys([])
    setPage(1)
    setFilters({})
    writeUrl({}, 1, sort)
  }

  // 多选：跨页保留（导出可手选多页），改筛选/切换视图时清空
  const [selectedRowKeys, setSelectedRowKeys] = useState<React.Key[]>([])
  const [batchDeleting, setBatchDeleting] = useState(false)
  const [exportOpen, setExportOpen] = useState(false)
  const [exportDefaultScope, setExportDefaultScope] = useState<'selected' | 'filtered'>('filtered')

  // 导出只支持在用题目：URL 可能带 status=all（列表支持），不能让"全部 N 道"把回收站算进去
  const exportBlocked = !!filters.status && filters.status.toLowerCase() !== 'active'

  const openExport = (scope: 'selected' | 'filtered') => {
    if (exportBlocked) {
      message.info(t('exportStatusUnsupported'))
      return
    }
    setExportDefaultScope(scope)
    setExportOpen(true)
  }

  // 浏览器前进/后退会直接改 URL 筛选（不走 applyFilters）：筛选变了同样要清空勾选
  const prevQueryFiltersRef = useRef<QBFilters>(queryFilters)
  useEffect(() => {
    if (!sameFilters(prevQueryFiltersRef.current, queryFilters)) {
      prevQueryFiltersRef.current = queryFilters
      setSelectedRowKeys([])
    }
  }, [queryFilters])
  // 回收站：计数只用来在视图切换上标出积压量，彻底删除时才用
  const [recycleTotal, setRecycleTotal] = useState(0)
  const [purging, setPurging] = useState(false)
  const [restoring, setRestoring] = useState(false)

  // ── 试题表单弹窗（新建 / 编辑 / 配图，同一个组件三个入口） ──
  const [formOpen, setFormOpen] = useState(false)
  const [formMode, setFormMode] = useState<'create' | 'edit'>('create')
  const [formQuestion, setFormQuestion] = useState<QuestionInfo | null>(null)
  const [formTab, setFormTab] = useState<'form' | 'media'>('form')
  /** 深链打开别人创建的题时置 true：能看到全貌但保存按钮不可用 */
  const [formReadOnly, setFormReadOnly] = useState(false)

  // URL 参数 -> 筛选条件。两个 setter 都做了"值没变就保留原引用"，
  // 避免挂载时 filters 被换成等价的新对象后 loadQuestions 重建、同一页数据再拉一遍
  useEffect(() => {
    setFilters(prev => (sameFilters(prev, queryFilters) ? prev : queryFilters))
    setKeywordInput(queryFilters.keyword || '')
    setDateRange(prev => (sameRange(prev, queryRange) ? prev : queryRange))
    // 分页/排序从 URL 读回（刷新、分享链接、浏览器后退都靠这里）
    const urlPage = Math.max(1, Number(searchParams.get('page') || 1) || 1)
    setPage(prev => (prev === urlPage ? prev : urlPage))
    const urlSort = sortFromQuery(queryString)
    setSort(prev => (prev.sortBy === urlSort.sortBy && prev.order === urlSort.order ? prev : urlSort))
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [queryFilters, queryRange, queryString])

  // ── ?id= 深链：错题管理 / 练习 / 抽问里点题号直达某道题 ──
  // 只取详情后打开表单，不改列表筛选；题在回收站时切到回收站视图。
  const deepLinkRef = useRef('')
  useEffect(() => {
    const raw = searchParams.get('id')
    if (!raw) { deepLinkRef.current = ''; return }
    if (deepLinkRef.current === raw) return
    deepLinkRef.current = raw

    const clearParam = () => {
      // 函数式更新：用当前地址栏的真实参数，避免闭包里的旧 searchParams 把新筛选覆盖回去
      setSearchParams((prev) => {
        const next = new URLSearchParams(prev)
        next.delete('id')
        return next
      }, { replace: true })
    }
    const idNum = Number(raw)
    if (!Number.isFinite(idNum) || idNum <= 0) { clearParam(); return }

    // 注意：不要用 cancelled 标志 —— StrictMode 下 effect 会挂载→清理→再挂载，
    // 第一次请求被 cleanup 作废、第二次又被上面的 ref 拦住，结果谁都不执行
    void (async () => {
      try {
        const q = await questionsApi.getQuestion(idNum)
        // 连点不同题号时，先返回的旧请求不能覆盖后一个
        if (deepLinkRef.current !== raw) return
        if (q.status === 'deleted') {
          message.info(t('deepLinkInRecycle'))
          // applyFilters 会按筛选重建参数，id 自然被丢掉，不必再清一次
          applyFilters({ status: 'deleted' })
          return
        }
        const canEdit = user?.role === 'admin' || q.creator_username === user?.username
        setFormMode('edit')
        setFormQuestion(q)
        setFormTab('form')
        setFormReadOnly(!canEdit)
        setFormOpen(true)
        clearParam()
      } catch (err: any) {
        // 401 由全局拦截器统一提示并跳登录，这里再弹会重复
        if (err?.response?.status === 401) return
        message.warning(
          err?.response?.status === 404
            ? t('deepLinkMissing')
            : (err?.response?.data?.detail || t('deepLinkMissing')),
        )
        clearParam()
      }
    })()
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [searchParams])

  // ── 加载题库列表 ──
  // 翻页/筛选连点时，旧请求的结果一律作废：否则慢的那次会把新页数据盖掉
  const reqSeqRef = useRef(0)
  const abortRef = useRef<AbortController | null>(null)

  const loadQuestions = useCallback(async () => {
    abortRef.current?.abort()
    const ctrl = new AbortController()
    abortRef.current = ctrl
    const seq = ++reqSeqRef.current
    setLoading(true)
    try {
      const res = await questionsApi.listQuestions(
        {
          ...filters, page, page_size: pageSize,
          sort: sort.sortBy, order: sort.order, include_refs: 1,
        },
        { signal: ctrl.signal },
      )
      if (seq !== reqSeqRef.current) return
      // 删掉某页最后一条后停在空页很困惑：还有数据就自动回退一页
      if (res.questions.length === 0 && page > 1 && res.total > 0) {
        setPage(page - 1)
        return
      }
      setQuestions(res.questions)
      setTotal(res.total)
    } catch (err: any) {
      if (ctrl.signal.aborted || err?.code === 'ERR_CANCELED' || err?.name === 'CanceledError') return
      message.error(err?.response?.data?.detail || t('loadFailed'))
    } finally {
      if (seq === reqSeqRef.current) setLoading(false)
    }
  }, [filters, page, pageSize, sort, t])

  useEffect(() => {
    loadQuestions()
  }, [loadQuestions])

  // 回收站积压多少道：只查 total（page_size=1），标在视图切换上，别让人靠猜
  const loadRecycleTotal = useCallback(async () => {
    try {
      const res = await questionsApi.listQuestions({ status: 'deleted', page: 1, page_size: 1 })
      setRecycleTotal(res.total ?? 0)
    } catch { /* 次要数据：拿不到就不显示数字，不影响列表 */ }
  }, [])
  // 回收站计数只是页签上的角标，晚一点再查：打开页面时先让列表请求拿到通道
  useEffect(() => {
    const w = window as unknown as {
      requestIdleCallback?: (cb: () => void, opts?: { timeout: number }) => number
      cancelIdleCallback?: (id: number) => void
    }
    let idleId = 0
    let timerId = 0
    if (typeof w.requestIdleCallback === 'function') {
      idleId = w.requestIdleCallback(() => { void loadRecycleTotal() }, { timeout: 2500 })
    } else {
      timerId = window.setTimeout(() => { void loadRecycleTotal() }, 1500)
    }
    return () => {
      if (idleId && w.cancelIdleCallback) w.cancelIdleCallback(idleId)
      if (timerId) window.clearTimeout(timerId)
    }
  }, [loadRecycleTotal])


  // ── 生成试题 ──
  const [genError, setGenError] = useState<string | null>(null)

  const handleGenerate = async () => {
    try {
      const values = await generateForm.validateFields()
      setGenerating(true)
      setGenError(null)
      setGeneratedQuestions([])

      const totalCount = values.count || 5
      setGenProgress({ step: 1, text: t('generating'), count: 0, total: totalCount })

      const res = await questionsApi.generateQuestionsWithMedia({
        subject: values.subject,
        knowledge_points: Array.isArray(values.knowledge_points)
          ? values.knowledge_points.join('、')
          : String(values.knowledge_points || '').trim(),
        question_type: values.question_type,
        count: totalCount,
        difficulty: values.difficulty || 'medium',
      }, (p) => {
        // 后台任务会报 generate / media / done 阶段，直接翻成界面文案（原来是 setTimeout 假进度）
        setGenProgress({
          step: 2,
          text: describeProgress(p, t),
          count: p.done ?? 0,
          total: p.total ?? totalCount,
        })
      })

      setGeneratedQuestions(res.questions)
      setGenProgress({ step: 0, text: '', count: 0, total: 0 })
      message.success(res.message)
      // note 里带的是"配图哪几张没成功/代码题不落题库"这类降级信息，
      // 只显示"成功生成 N 道"会让教师以为图都齐了
      if (res.note) message.warning(res.note, 10)
      loadQuestions()
      setGenerating(false)
    } catch (err: any) {
      // 轮询超时 != 任务失败：后台还在出题+生图，此时提示"失败"会诱导教师重复提交，
      // 结果是重复入库的题目 + 重复烧掉生图配额
      if (err?.aiTaskTimeout) {
        setGenError(t('generateStillRunning'))
        setGenProgress({ step: -1, text: '', count: 0, total: 0 })
        setGenerating(false)
        loadQuestions()
        return
      }
      const errMsg = err?.response?.data?.detail || err?.message || t('generateFailedRetry')
      if (!err?.errorFields) {
        setGenError(errMsg)
        setGenProgress({ step: -1, text: '', count: 0, total: 0 })
        setGenerating(false)
      } else {
        setGenerating(false)
      }
    }
  }

  // ── 提取试题（文本/Word/PDF 与图片共用同一个入口）──
  const handleExtract = async () => {
    if (!extractText.trim() && !extractFile && !extractImageFiles.length) {
      message.warning(t('uploadDocument'))
      return
    }
    setExtracting(true)
    setExtractError(null)
    setExtractedQuestions([])
    setExtractElapsed(0)
    extractTimerRef.current = setInterval(() => {
      setExtractElapsed((prev) => prev + 1)
    }, 1000)
    try {
      let res: any
      if (extractImageFiles.length) {
        const count = extractImageFiles.length
        const formData = new FormData()
        // 一次请求带多张：后端逐张提取、合并后统一入库，只产生一个后台任务
        for (const [i, f] of extractImageFiles.entries()) {
          const prepared = await shrinkImageIfNeeded(nameForPasted(f), 10 * 1024 * 1024, 3000)
          formData.append('files', prepared, prepared.name || `image-${i + 1}.png`)
        }
        formData.append('subject', extractSubject || subjectDefault || subjectOptions[0] || '')
        formData.append('difficulty', extractDifficulty)
        // 图片提取统一转后台：长图会被切片并逐轮续提，同步请求容易撞网关超时
        formData.append('background', '1')
        const { data } = await apiClient.post('/api/questions/extract-from-image', formData, {
          headers: { 'Content-Type': 'multipart/form-data' },
          timeout: 180000,
        })
        res = data
        if (res.mode === 'task' && res.task_id) {
          message.info(t('imageExtractQueued'))
          // 多图是串行识别的（每张 20–60 秒），10 张就要十几分钟，超时值按张数放宽
          const maxWait = Math.max(900000, count * 240000)
          try {
            const state = await pollAiTaskWithProgress(
              res.task_id,
              (p) => setExtractProgress(describeProgress(p, t)),
              maxWait,
            )
            res = state.result
          } catch (e: any) {
            // 超时 ≠ 失败：后台还在跑，说"失败"会让人重复提交、重复烧配额
            if (e?.aiTaskTimeout) throw new Error(t('extractStillRunning'), { cause: e })
            throw new Error(e?.message || t('extractFail'), { cause: e })
          } finally {
            setExtractProgress('')
          }
          if (!res) throw new Error(t('extractFail'))
        }
      } else {
        const formData = new FormData()
        formData.append('subject', extractSubject)
        formData.append('difficulty', extractDifficulty)
        if (extractFile) {
          formData.append('file', extractFile)
        } else {
          formData.append('text', extractText)
        }
        res = await questionsApi.extractQuestions(formData)
        if (res.mode === 'task' && res.task_id) {
          // 长文档分批提取转后台: 轮询任务(计时器继续走, 界面显示已用时)
          message.info(res.message)
          const polled = await pollAiTask(res.task_id, 900000)
          if (!polled) throw new Error(t('extractFail'))
          if (polled.error) throw new Error(String(polled.error))
          res = polled as typeof res
        }
      }
      const savedCount = Number(res.total ?? (res.questions?.length || 0))
      setExtractedQuestions(res.questions || [])
      if (savedCount > 0) {
        message.success(res.message || t('extractedCount', { count: savedCount }))
      } else {
        // 识别出来了但一道都没入库：这里必须是 warning，"成功"两个字会让人以为完事了
        message.warning(res.message || t('extractNothingSaved'))
      }
      if (res.note) message.info(res.note, 8)
      loadQuestions()
    } catch (err: any) {
      const errMsg = err?.response?.data?.detail || err?.message || t('extractFail')
      setExtractError(errMsg)
    } finally {
      if (extractTimerRef.current) clearInterval(extractTimerRef.current)
      setExtractProgress('')
      setExtracting(false)
    }
  }

  // ── 删除重复试题 ──
  const [dedupResult, setDedupResult] = useState<questionsApi.DedupResult | null>(null)
  const [dedupLoading, setDedupLoading] = useState(false)

  // Q4: 先预览重复组(不写库), 用户在结果弹窗里点“确认清理”才真正执行
  const handleDedup = async () => {
    setDedupLoading(true)
    try {
      const res = await questionsApi.dedupQuestions(false)
      setDedupResult(res)
    } catch {
      message.error(t('dedupFail'))
    } finally {
      setDedupLoading(false)
    }
  }

  const runDedupConfirm = async () => {
    setDedupLoading(true)
    try {
      const res = await questionsApi.dedupQuestions(true)
      setDedupResult(res)
      if (res.total_deleted > 0) loadQuestions()
    } catch {
      message.error(t('dedupFail'))
    } finally {
      setDedupLoading(false)
    }
  }

  // ── 去题号（入库时不自动去号：老师审核还要靠题号对回原卷，这里只清存量） ──
  // 默认只扫自己的题；先预览 → 逐条勾选 → 确认后才写库（和去重同一套两步式）
  const [stripNumResult, setStripNumResult] = useState<questionsApi.StripNumberingResult | null>(null)
  const [stripNumLoading, setStripNumLoading] = useState(false)
  const [stripNumSelected, setStripNumSelected] = useState<number[]>([])
  const [stripNumIncludeAll, setStripNumIncludeAll] = useState(false)

  // 默认只勾「高置信 且 不是解析混入题干」的；低置信/存疑的要老师自己确认
  const defaultStripNumSelection = (res: questionsApi.StripNumberingResult) =>
    (res.candidates ?? [])
      .filter((c) => c.confidence !== 'low' && !c.suspect)
      .map((c) => c.id)

  const loadStripNumberingPreview = async (includeAll: boolean) => {
    setStripNumLoading(true)
    try {
      const res = await questionsApi.stripNumberingQuestions({
        confirm: false, include_all_creators: includeAll,
      })
      setStripNumResult(res)
      setStripNumSelected(defaultStripNumSelection(res))
    } catch (e: any) {
      message.error(t('stripNumberingFail') + ': ' + (e?.response?.data?.detail || e?.message || tc('failed')))
    } finally {
      setStripNumLoading(false)
    }
  }

  const handleStripNumbering = async () => {
    setStripNumIncludeAll(false)
    await loadStripNumberingPreview(false)
  }

  const toggleStripNumIncludeAll = (checked: boolean) => {
    setStripNumIncludeAll(checked)
    void loadStripNumberingPreview(checked)
  }

  const runStripNumberingConfirm = async () => {
    if (stripNumSelected.length === 0) {
      message.info(t('stripNumNoSelection'))
      return
    }
    setStripNumLoading(true)
    try {
      const res = await questionsApi.stripNumberingQuestions({ confirm: true, ids: stripNumSelected })
      setStripNumResult(null)
      const updated = res.updated ?? 0
      if (updated > 0) {
        const ownerSkip = (res.skipped_owner ?? 0) > 0
          ? t('stripNumberingSkippedOwner', { count: res.skipped_owner ?? 0 })
          : ''
        message.success(t('stripNumberingDone', { count: updated }) + (ownerSkip ? '；' + ownerSkip : ''))
        // 去掉「1. 」之后，带号与不带号的同题才会被去重归成一组
        message.info(t('stripNumberingDedupHint'), 6)
        loadQuestions()
      } else {
        message.info(res.message || t('stripNumberingDone', { count: 0 }))
      }
    } catch (e: any) {
      message.error(t('stripNumberingFail') + ': ' + (e?.response?.data?.detail || e?.message || tc('failed')))
    } finally {
      setStripNumLoading(false)
    }
  }

  // ── AI 补标（教师仅限自己的题、管理员全库；先预览建议，确认后才写入） ──
  const [tagFillResult, setTagFillResult] = useState<questionsApi.TagFillResult | null>(null)
  const [tagFillLoading, setTagFillLoading] = useState(false)
  // 可编辑的建议清单(预览返回后本地维护, 确认时回传后端二次校验)
  const [tagFillItems, setTagFillItems] = useState<questionsApi.TagFillItem[]>([])

  const handleTagFill = async () => {
    setTagFillLoading(true)
    try {
      const res = await questionsApi.tagFillQuestions(false)
      setTagFillResult(res)
      setTagFillItems(res.items ?? [])
    } catch (e: any) {
      message.error(t('tagFillFail') + ': ' + (e?.response?.data?.detail || e?.message || tc('failed')))
    } finally {
      setTagFillLoading(false)
    }
  }

  const runTagFillConfirm = async () => {
    setTagFillLoading(true)
    try {
      const edited = tagFillItems
        .filter((it) => it.tags.length > 0)
        .map((it) => ({ id: it.id, tags: it.tags.slice(0, 3) }))
      const res = await questionsApi.tagFillQuestions(true, edited.length ? 0 : 50, edited.length ? edited : undefined)
      setTagFillResult(res)
      if ((res.written ?? 0) > 0) { loadQuestions(); void loadMeta() }
    } catch (e: any) {
      message.error(t('tagFillFail') + ': ' + (e?.response?.data?.detail || e?.message || tc('failed')))
    } finally {
      setTagFillLoading(false)
    }
  }

  const openCreate = () => {
    setFormReadOnly(false)
    setFormMode('create')
    setFormQuestion(null)
    setFormTab('form')
    setFormOpen(true)
  }
  const openEdit = (q: QuestionInfo) => {
    setFormReadOnly(false)
    setFormMode('edit')
    setFormQuestion(q)
    setFormTab('form')
    setFormOpen(true)
  }
  const openMedia = (q: QuestionInfo) => {
    setFormReadOnly(false)
    setFormMode('edit')
    setFormQuestion(q)
    setFormTab('media')
    setFormOpen(true)
  }

  // ── 删除题目 ──
  const handleDelete = async (id: number) => {
    try {
      const res = await questionsApi.deleteQuestion(id) as any
      if (res?.status === 'error') {
        message.warning(res.message)
        return
      }
      message.success(t('deleteSuccess'))
      loadQuestions()
      // 回收站角标与未标注角标都要跟着变，否则删完还显示旧数字
      void loadRecycleTotal()
      void loadMeta()
    } catch (err: any) {
      const detail = err?.response?.data?.detail
      if (err?.response?.status === 409) {
        // 题目正被考试/练习引用: 提示里已带具体活动名
        message.warning(typeof detail === 'string' ? detail : t('deleteFail'), 10)
      } else {
        message.error(typeof detail === 'string' ? detail : t('deleteFail'))
      }
    }
  }

  // 权限口径统一在这里：管理员（role=admin）可动全部，教师只能动自己创建的
  const canOperate = (record: QuestionInfo) => user?.role === 'admin' || record.creator_username === user?.username

  // ── 多选批量删除 ──
  /**
   * 把后端按条返回的跳过原因翻成一句提示。
   * 原因文案放前端而不是后端拼中文，英文界面才不会露出中文兜底。
   */
  const describeSkipped = (skipped: questionsApi.BatchDeleteSkipped[]): string => {
    if (skipped.length === 0) return ''
    const groups = new Map<string, questionsApi.BatchDeleteSkipped[]>()
    skipped.forEach((s) => {
      const arr = groups.get(s.kind) || []
      arr.push(s)
      groups.set(s.kind, arr)
    })
    const parts: string[] = []
    groups.forEach((items, kind) => {
      const count = items.length
      if (kind === 'in_use') {
        const names = items.flatMap((i) => [...(i.exams || []), ...(i.practices || [])]).slice(0, 3)
        parts.push(t('bulkDeleteSkipInUse', { count, names: names.join(', ') }))
      } else if (kind === 'not_owner') {
        parts.push(t('bulkDeleteSkipNotOwner', { count }))
      } else if (kind === 'not_found' || kind === 'already_deleted') {
        parts.push(t('bulkDeleteSkipGone', { count }))
      } else {
        parts.push(t('bulkDeleteSkipOther', { count }))
      }
    })
    return parts.join(' · ')
  }

  const handleBulkDelete = () => {
    const ids = selectedRowKeys.map(Number)
    if (ids.length === 0) {
      message.warning(t('bulkDeleteSelectFirst'))
      return
    }
    modalApi.confirm({
      title: t('confirmBulkDeleteQuestions', { count: ids.length }),
      icon: <ExclamationCircleOutlined />,
      content: t('confirmBulkDeleteQuestionsDesc'),
      okText: t('bulkDelete'),
      okType: 'danger',
      cancelText: t('cancel'),
      onOk: async () => {
        setBatchDeleting(true)
        try {
          const res = await questionsApi.batchDeleteQuestions(ids)
          const skipped = res.skipped || []
          if (res.deleted > 0 && skipped.length === 0) {
            message.success(t('bulkDeleteDone', { count: res.deleted }))
          } else if (res.deleted > 0) {
            // 部分成功：把跳过的原因摊开说，教师才知道去哪儿解除占用
            message.warning(t('bulkDeletePartial', { deleted: res.deleted, detail: describeSkipped(skipped) }), 10)
          } else {
            message.warning(t('bulkDeleteNone', { detail: describeSkipped(skipped) }), 10)
          }
          setSelectedRowKeys([])
          loadQuestions()
          void loadRecycleTotal()
          void loadMeta()
        } catch (err: any) {
          const detail = err?.response?.data?.detail
          message.error(typeof detail === 'string' ? detail : t('deleteFailed'))
        } finally {
          setBatchDeleting(false)
        }
      },
    })
  }

  // ── 彻底删除（回收站 → 物理删除，不可撤销）──
  /** 后端按条返回 kind，文案在前端拼：英文界面才不会露出中文兜底 */
  const describePurgeBlocker = (b?: questionsApi.PurgeBlocker): string => {
    if (!b) return t('purgeSkipOther')
    switch (b.kind) {
      case 'not_found':
        return t('purgeSkipNotFound')
      case 'not_in_recycle_bin':
        return t('purgeSkipNotRecycle')
      case 'not_owner':
        return t('purgeSkipNotOwner')
      case 'in_use':
        return t('purgeSkipInUse', {
          names: [...(b.exams || []), ...(b.practices || [])].slice(0, 3).join('、') || '-',
        })
      case 'in_wrong_book':
        return t('purgeSkipWrongBook', { entries: b.entries ?? 0, students: b.students ?? 0 })
      default:
        return t('purgeSkipOther')
    }
  }

  /**
   * 先拉预览再弹确认：判定与执行共用后端同一份函数，所以这里列出的"能删/不能删"
   * 与点确认后的结果一致。彻底删除不可撤销，绝不能凭勾选数直接删。
   */
  const handlePurge = async (ids: number[]) => {
    if (ids.length === 0) {
      message.warning(t('bulkDeleteSelectFirst'))
      return
    }
    setPurging(true)
    let preview: questionsApi.PurgePreviewResponse
    try {
      preview = await questionsApi.purgePreview(ids)
    } catch (err: any) {
      message.error(err?.response?.data?.detail || t('purgePreviewFailed'))
      setPurging(false)
      return
    }
    setPurging(false)

    const ok = preview.items.filter((i) => i.purgeable)
    const blocked = preview.items.filter((i) => !i.purgeable)
    const edges = ok.reduce((n, i) => n + (i.cleanup?.kp_edges || 0), 0)
    const files = ok.reduce(
      (n, i) => n + (i.cleanup?.live_files || 0) + (i.cleanup?.archived_files || 0), 0)

    modalApi.confirm({
      title: t('purgeConfirmTitle', { count: ok.length }),
      icon: <ExclamationCircleOutlined />,
      width: 620,
      okText: t('purgeOk'),
      okType: 'danger',
      cancelText: t('cancel'),
      okButtonProps: { disabled: ok.length === 0 },
      content: (
        <div style={{ maxHeight: 340, overflow: 'auto' }}>
          <Typography.Paragraph type="danger" style={{ fontSize: 12, marginBottom: 6 }}>
            {t('purgeConfirmDesc')}
          </Typography.Paragraph>
          {ok.length > 0 && (
            <ul style={{ paddingLeft: 18, margin: '0 0 6px' }}>
              {ok.slice(0, 12).map((i) => (
                <li key={i.id} style={{ fontSize: 12 }}>
                  #{i.id} {(i.title || '-').slice(0, 40)}
                  <Typography.Text type="secondary">
                    （{TYPE_LABELS[i.type || ''] || i.type || '-'}·{i.subject || '-'}）
                  </Typography.Text>
                </li>
              ))}
              {ok.length > 12 && (
                <li style={{ fontSize: 12 }}>{t('purgeMore', { n: ok.length - 12 })}</li>
              )}
            </ul>
          )}
          <Typography.Text type="secondary" style={{ fontSize: 12 }}>
            {t('purgeCleanup', { edges, files })}
          </Typography.Text>
          {blocked.length > 0 && (
            <div style={{ marginTop: 8 }}>
              <Typography.Text style={{ fontSize: 12 }}>
                {t('purgeBlockedNote', { count: blocked.length })}
              </Typography.Text>
              <ul style={{ paddingLeft: 18, margin: '2px 0 0' }}>
                {blocked.slice(0, 8).map((i) => (
                  <li key={i.id} style={{ fontSize: 12 }}>
                    #{i.id} {(i.title || '').slice(0, 24) || '-'} — {i.blockers.map(describePurgeBlocker).join('；')}
                  </li>
                ))}
              </ul>
            </div>
          )}
        </div>
      ),
      onOk: async () => {
        if (ok.length === 0) return
        setPurging(true)
        try {
          const res = await questionsApi.purgeQuestions(ids)
          const skipped = res.skipped || []
          const why = skipped
            .map((x) => `#${x.id} ${describePurgeBlocker(x.blockers?.[0] || { kind: x.kind })}`)
            .join('；')
          if (res.deleted > 0 && skipped.length === 0) {
            message.success(t('purgeDone', { count: res.deleted, files: res.media?.files ?? 0 }))
          } else if (res.deleted > 0) {
            message.warning(t('purgePartial', { count: res.deleted, detail: why }), 10)
          } else {
            message.warning(t('purgeNone', { detail: why }), 10)
          }
          setSelectedRowKeys([])
          loadQuestions()
          void loadRecycleTotal()
        } catch (err: any) {
          message.error(err?.response?.data?.detail || t('purgeFailed'))
        } finally {
          setPurging(false)
        }
      },
    })
  }

  // ── 从回收站还原 ──
  /**
   * 还原比彻底删除轻：不改内容，只把 status 改回 active，后端顺手把归档的配图目录搬回、
   * 按题目自带标签重建知识点连边，所以这里不需要预览清单，说清数量即可。
   */
  const handleRestore = (ids: number[]) => {
    if (ids.length === 0) {
      message.warning(t('bulkDeleteSelectFirst'))
      return
    }
    modalApi.confirm({
      title: t('restoreConfirmTitle', { count: ids.length }),
      icon: <ExclamationCircleOutlined />,
      content: t('restoreConfirmDesc'),
      okText: t('restoreOk'),
      cancelText: t('cancel'),
      onOk: async () => {
        setRestoring(true)
        try {
          const res = await questionsApi.restoreQuestions(ids)
          const skipped = res.skipped || []
          const why = skipped
            .map((x) => `#${x.id} ${x.kind === 'already_active' ? t('restoreSkipAlready')
              : x.kind === 'not_owner' ? t('restoreSkipNotOwner') : t('restoreSkipGone')}`)
            .join('；')
          if (res.restored > 0 && skipped.length === 0) {
            message.success(t('restoreDone', { count: res.restored }))
          } else if (res.restored > 0) {
            message.warning(t('restorePartial', { count: res.restored, detail: why }), 10)
          } else {
            message.warning(t('restoreNone', { detail: why }), 10)
          }
          setSelectedRowKeys([])
          loadQuestions()
          void loadRecycleTotal()
        } catch (err: any) {
          message.error(err?.response?.data?.detail || t('restoreFailed'))
        } finally {
          setRestoring(false)
        }
      },
    })
  }

  // ── 引用明细：数字点开就是可跳转的考试/练习列表 ──
  const refKindLabel = (kind: 'exam' | 'practice') => (kind === 'exam' ? t('refKindExam') : t('refKindPractice'))
  const refHref = (kind: 'exam' | 'practice', id: number) => (
    kind === 'exam' ? `/exam-compose/${id}` : `/practice?open=${id}`
  )
  const refStatusLabel = (status?: string) => {
    if (!status) return ''
    const key = `refStatus_${status}`
    const label = t(key)
    return label === key ? status : label
  }
  const renderRefLink = (kind: 'exam' | 'practice', r: QuestionRefItem) => (
    <Link
      key={`${kind}-${r.id}`}
      to={refHref(kind, r.id)}
      style={{ display: 'flex', alignItems: 'center', gap: 6, padding: '3px 0', color: 'inherit' }}
    >
      <Tag color={kind === 'exam' ? 'purple' : 'cyan'} style={{ marginInlineEnd: 0 }}>
        {refKindLabel(kind)}
      </Tag>
      <span
        title={r.title || `#${r.id}`}
        style={{ flex: 1, minWidth: 0, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}
      >
        {r.title || `#${r.id}`}
      </span>
      <span style={{ fontSize: 12, color: 'var(--text-tertiary)' }}>
        {[
          refStatusLabel(r.status),
          r.creator_username && r.creator_username !== user?.username ? r.creator_username : '',
        ].filter(Boolean).join(' · ')}
      </span>
    </Link>
  )
  const renderRefList = (record: QuestionInfo) => (
    <div style={{ display: 'flex', flexDirection: 'column', maxWidth: 380 }}>
      {(record.refs?.exams || []).map((r) => renderRefLink('exam', r))}
      {(record.refs?.practices || []).map((r) => renderRefLink('practice', r))}
    </div>
  )

  // ── 表格列定义 ──
  const rawColumns = [
    {
      title: 'ID',
      dataIndex: 'id',
      key: 'id',
      width: 54,
      sorter: true,
      sortOrder: sort.sortBy === 'id' ? (sort.order === 'asc' ? 'ascend' as const : 'descend' as const) : null,
      render: (id: number) => (
        <span style={{ fontSize: 12, color: 'var(--text-tertiary)', fontFamily: 'monospace' }}>#{id}</span>
      ),
    },
    {
      title: t('questionType'),
      dataIndex: 'type',
      key: 'type',
      width: 68,
      render: (type: string) => (
        <Tag color={TYPE_COLORS[type]}>{TYPE_LABELS[type] || type}</Tag>
      ),
    },
    {
      // 多学科学校里，一屏 50 行分不清哪道题属于哪门课；学科是筛选项却不在列里
      title: t('subject'),
      dataIndex: 'subject',
      key: 'subject',
      width: 68,
      ellipsis: true,
      render: (subject: string) => (
        <span style={{ fontSize: 12, color: 'var(--text-secondary)' }}>{subject || '—'}</span>
      ),
    },
    {
      title: t('questionContent'),
      dataIndex: 'question_text',
      key: 'question_text',
      ellipsis: true,
      render: (text: string) => (
        <Tooltip
          title={<div style={{ maxWidth: 400 }}><FormulaRenderer content={text} /></div>}
          overlayStyle={{ maxWidth: 500 }}
        >
          {/* 省略号交给列宽（CSS），这里只限制送进 KaTeX 的字符数：
              247 字的长题干整段渲染会让 50 行的表格明显变卡 */}
          <span style={{ cursor: 'pointer' }}>
            {/* 列表只跑行内公式，不走 Markdown 完整管线：完整排版在展开行里 */}
            <InlineFormulaText content={truncateRichText(text, 120)} />
          </span>
        </Tooltip>
      ),
    },
    {
      title: t('knowledgePoints'),
      dataIndex: 'knowledge_points',
      key: 'knowledge_points',
      width: 80,
      ellipsis: true,
      // 知识点最长 46 字，列宽只兜得住 p90（15 字）：截断时悬浮看全，别让人去展开行翻
      render: (text: string) => text ? (
        <span title={text} style={{ fontSize: 13, color: 'var(--text-secondary)' }}>{text}</span>
      ) : (
        <Tag color="default" title={t('kpUnlabeledTip')} style={{ marginInlineEnd: 0, fontSize: 12 }}>
          {t('kpUnlabeled')}
        </Tag>
      ),
    },
    {
      title: t('difficulty'),
      dataIndex: 'difficulty',
      key: 'difficulty',
      width: 60,
      sorter: true,
      sortOrder: sort.sortBy === 'difficulty' ? (sort.order === 'asc' ? 'ascend' as const : 'descend' as const) : null,
      render: (d: string) => (
        <Tag color={DIFFICULTY_COLORS[d]}>{t(DIFFICULTY_LABELS[d]) || d}</Tag>
      ),
    },
    {
      title: t('creator'),
      // C-CREATOR: 统一显示用户名 —— 库里 creator_name 历史混存了姓名/角色名/空值,
      // 导致同一批题的创建者一会儿 root、一会儿 管理员、一会儿 UNET; creator_username 恒有值且唯一
      dataIndex: 'creator_username',
      key: 'creator_username',
      width: 72,
      ellipsis: true,
      render: (username: string, record: QuestionInfo) => (
        <span style={{ fontSize: 13, color: 'var(--text-tertiary)' }}>
          {username || record.creator_name}
        </span>
      ),
    },
    {
      title: t('media'),
      dataIndex: 'has_svg',
      key: 'has_svg',
      width: 72,
      align: 'center' as const,
      render: (has_svg: number, record: QuestionInfo) => {
        // 解析 media_files（可能是 JSON 字符串或数组）
        let mf: any[] = []
        if (Array.isArray(record.media_files)) {
          mf = record.media_files
        } else if (typeof record.media_files === 'string') {
          try { mf = JSON.parse(record.media_files) } catch { /* ignore */ }
        }
        // 有 SVG 配图 → 显示 SVG 缩略图
        if (has_svg && record.svg_content) {
          return <SVGViewer svgCode={record.svg_content} description={t('preview')} thumbHeight={30} />
        }
        // 有万相/上传的图片 → 显示缩略图（点击看原图）
        if (mf.length > 0 && mf[0].url) {
          return (
            <div style={{ width: 60, height: 30, display: 'flex', alignItems: 'center', justifyContent: 'center', overflow: 'hidden' }}>
              <img
                src={authedFileUrl(withThumb(mf[0].url))}
                alt=""
                loading="lazy"
                decoding="async"
                onClick={() => setPreviewImage({ src: authedFileUrl(mf[0].url), alt: mf[0].alt || '' })}
                style={{ maxWidth: '100%', maxHeight: '100%', objectFit: 'contain', cursor: 'zoom-in' }}
              />
            </div>
          )
        }
        // 有占位符未生成 → 显示数量标记
        if ((record.media_placeholders?.length || 0) > 0) {
          return (
            <Tooltip title={t('placeholderCount', { count: record.media_placeholders?.length || 0 })}>
              <Tag color="orange" icon={<PictureOutlined />}>{record.media_placeholders?.length}</Tag>
            </Tooltip>
          )
        }
        return <span style={{ color: token.colorTextQuaternary }}>—</span>
      },
    },
    {
      // 删除前先给出"正在使用"的信号，不用等 409 弹回来才知道
      title: t('refCount'),
      dataIndex: 'ref_count',
      key: 'ref_count',
      width: 56,
      align: 'center' as const,
      render: (n: number, record: QuestionInfo) => {
        if (!(n > 0)) return <span style={{ color: token.colorTextQuaternary }}>—</span>
        const examRefs = record.refs?.exams || []
        const practiceRefs = record.refs?.practices || []
        const total = examRefs.length + practiceRefs.length
        // 只有一条引用时点数字直接跳，省掉一次展开
        if (total === 1) {
          const kind: 'exam' | 'practice' = examRefs.length ? 'exam' : 'practice'
          const only = examRefs[0] || practiceRefs[0]
          return (
            <Tooltip title={t('refJumpTip', { title: only.title || `#${only.id}` })}>
              <Tag
                color="blue"
                style={{ marginInlineEnd: 0, cursor: 'pointer' }}
                onClick={() => navigate(refHref(kind, only.id))}
              >
                {n}
              </Tag>
            </Tooltip>
          )
        }
        if (total > 1) {
          return (
            <Popover title={t('refDetailTitle')} content={renderRefList(record)} trigger="click" placement="left">
              <Tag color="blue" title={t('refDetailTitle')} style={{ marginInlineEnd: 0, cursor: 'pointer' }}>{n}</Tag>
            </Popover>
          )
        }
        // 老响应没有 refs 明细时保持原来的只读提示
        return (
          <Tooltip title={t('refCountTip', { count: n })}>
            <Tag color="blue" style={{ marginInlineEnd: 0 }}>{n}</Tag>
          </Tooltip>
        )
      },
    },
    {
      title: t('time'),
      dataIndex: 'created_at',
      key: 'created_at',
      width: 96,
      sorter: true,
      sortOrder: sort.sortBy === 'created_at' ? (sort.order === 'asc' ? 'ascend' as const : 'descend' as const) : null,
      render: (v: string) => {
        if (!v) return '-'
        // 同一年的题只显示"月-日 时:分"，跨年才补年份；完整时间戳收进 Tooltip
        const compact = v.slice(0, 4) === dayjs().format('YYYY') ? v.slice(5, 16) : v.slice(0, 10)
        return (
          <span title={v.slice(0, 19)} style={{ fontSize: 12, color: 'var(--text-tertiary)', whiteSpace: 'nowrap' }}>
            {compact}
          </span>
        )
      },
    },
    {
      title: t('actions'),
      key: 'action',
      width: 104,
      render: (_: any, record: QuestionInfo) => {
        // 权限：管理员（role=0）可操作全部，教师只能操作自己的（与勾选框同一口径）
        const canEdit = canOperate(record)
        if (!canEdit) return <span style={{ color: 'var(--text-tertiary)', fontSize: 12 }}>{t('onlyCreatorCanOperate')}</span>
        if (filters.status === 'deleted') {
          // 回收站里不给"编辑/配图/再软删"，只给还原与彻底删除这两个真实可用的动作
          return (
            <Space size="small">
              <Tooltip title={t('restore')}>
                <Button
                  type="link"
                  size="small"
                  loading={restoring}
                  icon={<UndoOutlined />}
                  onClick={() => handleRestore([record.id])}
                />
              </Tooltip>
              <Tooltip title={t('purge')}>
                <Button
                  type="link"
                  size="small"
                  danger
                  loading={purging}
                  icon={<DeleteOutlined />}
                  onClick={() => { void handlePurge([record.id]) }}
                />
              </Tooltip>
            </Space>
          )
        }
        return (
          <Space size="small">
            <Tooltip title={t('editQuestion')}>
              <Button type="link" size="small" icon={<EditOutlined />}
                aria-label={t('editQuestion')}
                onClick={() => openEdit(record)} />
            </Tooltip>
            <Tooltip title={t('imageManagement')}>
              <Button type="link" size="small" icon={<PictureOutlined />}
                aria-label={t('imageManagement')}
                onClick={() => openMedia(record)} />
            </Tooltip>
            <Popconfirm
              title={t('confirmDelete')}
              description={t('confirmDeleteDesc')}
              onConfirm={() => handleDelete(record.id)}
              okText={t('confirm')}
              cancelText={t('cancel')}
            >
              <Tooltip title={t('deleteQuestion')}>
                <Button type="link" size="small" danger icon={<DeleteOutlined />}
                  aria-label={t('deleteQuestion')} />
              </Tooltip>
            </Popconfirm>
          </Space>
        )
      },
    },
  ]

  // 见 CELL_UPDATE 注释：纯展示列挂上；操作列必须排除 —— 它读 restoring/purging，
  // 只比较 record 引用会让"还原/彻底删除"的 loading 永远不显示
  const columns = rawColumns.map((col) => (
    col.key === 'action' ? col : { ...col, shouldCellUpdate: CELL_UPDATE }
  ))

  return (
    <Layout style={{ height: 'calc(100vh - 112px)', background: 'var(--bg-container)', borderRadius: 8, overflow: 'auto', fontSize: 14, padding: 24 }}>
      <Space orientation="vertical" style={{ width: '100%' }} size={16}>
        {/* ── 统一页面头：标题 / 副标题 / 主次操作 ── */}
        <PageHeader
          icon={<BookOutlined />}
          title={t('title')}
          subtitle={t('pageSubtitle')}
          extra={(
            <>
              {/* AI 出题/提取题面：先看是谁在生成、有没有走知识库 */}
              <AiRuntimeChips />
              <Button icon={<ReloadOutlined />} onClick={loadQuestions} loading={loading}
                aria-label={t('refresh')} />
              <Tooltip title={exportBlocked ? t('exportStatusUnsupported') : t('exportQuestions')}>
                <Button
                  icon={<DownloadOutlined />}
                  onClick={() => openExport('filtered')}
                  disabled={exportBlocked || total === 0}
                  aria-label={t('exportQuestions')}
                />
              </Tooltip>
              {user?.role === 'admin' && untaggedCount > 0 && (
                <Tooltip title={t('kpUnlabeledChipTip', { count: untaggedCount })}>
                  <Badge count={untaggedCount} size="small" overflowCount={9999}
                         color={filters.kp_state === 'none' ? '#ff4d4f' : '#faad14'} offset={[-4, 4]}>
                    <Button icon={<TagsOutlined />}
                            type={filters.kp_state === 'none' ? 'primary' : 'default'}
                            onClick={toggleUntaggedFilter}>
                      {t('kpUnlabeled')}
                    </Button>
                  </Badge>
                </Tooltip>
              )}
              {/* 统计分析是"跳去另一个页面"，不是本页动作：收成图标位。
                  原来它和 手动录入/题库治理/生成提取 同权重排在一起，右侧 7 个控件
                  把页头挤到换行（课程管理只有 4 个，一行就放得下）。 */}
              <Tooltip title={t('analyticsTitle')}>
                <Button icon={<BarChartOutlined />} onClick={() => navigate('/question-bank/analytics')}
                  aria-label={t('analyticsTitle')} />
              </Tooltip>
              {/* 低频维护动作收进一个菜单：原来「更多操作」只有一个 AI 补标，
                  去重又单独占一个按钮，7 个按钮同权重反而看不出主次 */}
              <Dropdown
                // 教室一体机是触摸屏：默认 hover 触发时点一下可能只悬停不展开
                trigger={['click']}
                menu={{
                  items: [
                    { key: 'dedup', label: t('dedup'), icon: <ClearOutlined />, disabled: dedupLoading },
                    { key: 'stripnum', label: t('stripNumbering'), icon: <NumberOutlined />, disabled: stripNumLoading },
                    // AI 补标已开放给教师：后端按属主限权，教师只能补自己的题
                    { key: 'tag', label: t('tagFill'), icon: <TagsOutlined />, disabled: tagFillLoading },
                  ],
                  onClick: ({ key }) => {
                    if (key === 'dedup') void handleDedup()
                    else if (key === 'stripnum') void handleStripNumbering()
                    else if (key === 'tag') void handleTagFill()
                  },
                }}
              >
                <Button icon={<ToolOutlined />} loading={dedupLoading || tagFillLoading || stripNumLoading}>
                  {t('governance')}
                </Button>
              </Dropdown>
              <Button icon={<PlusOutlined />} onClick={openCreate}>{t('manualCreate')}</Button>
              <Button
                type="primary"
                icon={showGeneratePanel ? <UpOutlined /> : <PlusOutlined />}
                onClick={() => setShowGeneratePanel(!showGeneratePanel)}
              >
                {showGeneratePanel ? t('collapsePanel') : t('generateExtract')}
              </Button>
            </>
          )}
        />

        {/* ── 试题生成/提取面板 ── */}
        {showGeneratePanel && (
          <Card style={{ border: `1px solid ${TINT.info.border}`, background: TINT.info.bg }}>
            <Tabs
              activeKey={genTab}
              onChange={setGenTab}
              items={[
                {
                  key: 'generate',
                  label: <Space><BookOutlined />{t('aiGenerate')}</Space>,
                  children: (
                    <>
                      <Form
                        form={generateForm}
                        layout="vertical"
                        initialValues={{
                          subject: extractSubject || subjectDefault || subjectOptions[0] || '',
                          question_type: 'single',
                          count: 5,
                          difficulty: 'medium',
                          knowledge_points: [],
                        }}
                        style={{ maxWidth: 800 }}
                      >
                        <Row gutter={16}>
                          <Col span={8}>
                            <Form.Item label={t('subject')} name="subject" rules={[{ required: true }]}>
                              <Select>
                                {subjectOptions.map(s => <Option key={s} value={s}>{s}</Option>)}
                              </Select>
                            </Form.Item>
                          </Col>
                          <Col span={8}>
                            <Form.Item label={t('questionType')} name="question_type" rules={[{ required: true }]}>
                              <Select>
                                {TYPE_OPTIONS.map(opt => (
                                  <Option key={opt.value} value={opt.value}>{opt.label}</Option>
                                ))}
                              </Select>
                            </Form.Item>
                          </Col>
                          <Col span={4}>
                            <Form.Item label={t('count')} name="count" rules={[{ required: true }]}>
                              <InputNumber min={1} max={100} style={{ width: '100%' }}
                                onChange={(v) => {
                                  if (v && v > 20) message.warning(t('generateMoreThan20Warn'))
                                }}
                              />
                            </Form.Item>
                          </Col>
                          <Col span={4}>
                            <Form.Item label={t('difficulty')} name="difficulty">
                              <Select>
                                <Option value="easy">{t('easy')}</Option>
                                <Option value="medium">{t('medium')}</Option>
                                <Option value="hard">{t('hard')}</Option>
                              </Select>
                            </Form.Item>
                          </Col>
                        </Row>
                        <Form.Item
                          label={t('knowledgePoints')}
                          name="knowledge_points"
                          rules={[{ required: true, message: t('knowledgePointRequired') }]}
                        >
                          {/* 全站统一控件：下拉选课程知识点 + 手输（本控件的原型就是这一处） */}
                          <KnowledgePointSelect subject={genSubject || ''} />
                        </Form.Item>
                        <Form.Item>
                          <div style={{ display: 'flex', alignItems: 'center', gap: 12 }}>
                            <Button
                              type="primary"
                              onClick={handleGenerate}
                              loading={generating}
                              icon={generating ? <LoadingOutlined /> : <BookOutlined />}
                              disabled={generating}
                            >
                              {generating ? t('aiGenerating') : t('startGenerate')}
                            </Button>
                            {generating && genProgress.text && (
                              <Typography.Text type="secondary" style={{ fontSize: 13 }}>
                                {genProgress.text}
                              </Typography.Text>
                            )}
                            {genError && (
                              <Typography.Text type="danger" style={{ fontSize: 13 }}>
                                {genError}
                              </Typography.Text>
                            )}
                          </div>
                        </Form.Item>
                      </Form>

                      {/* ── 生成结果预览 ── */}
                      {generatedQuestions.length > 0 && (
                        <>
                          <Divider style={{ fontSize: 14 }}>
                            {t('generatedCount', { count: generatedQuestions.length })}
                          </Divider>
                          {generatedQuestions.map((q, idx) => (
                            <Card
                              key={`${q.id}-${idx}`}
                              size="small"
                              className="question-rich-body"
                              style={{
                                marginBottom: 8,
                                // 命中题库已有题的是"回填展示"，不是新入库的题：
                                // 画成一样的绿卡会让老师以为又生成了几道，数量也对不上
                                background: (q as any).duplicated ? token.colorFillQuaternary : TINT.success.bg,
                                border: (q as any).duplicated
                                  ? `1px dashed ${token.colorBorder}` : `1px solid ${TINT.success.border}`,
                              }}
                              title={(
                                <span style={{ fontSize: 14 }}>
                                  #{idx + 1} {TYPE_LABELS[q.type] || q.type}
                                  {(q as any).duplicated && (
                                    <Tag color="default" style={{ marginLeft: 8 }}>
                                      {t('qbAlreadyInBank')}
                                    </Tag>
                                  )}
                                </span>
                              )}
                            >
                              <FormulaRenderer content={q.question_text} />
                              {q.options && Object.entries(q.options).map(([k, v]) => (
                                <div key={k} style={{ margin: '4px 0 0 16px', fontSize: 13 }}>
                                  <Tag>{k}</Tag> <FormulaRenderer content={v as string} inline />
                                </div>
                              ))}
                              {q.has_svg === 1 && q.svg_content && (
                                <div style={{ margin: '8px 0' }}>
                                  <SVGViewer svgCode={q.svg_content} description={t('imageManagement')} expandable={false} />
                                </div>
                              )}
                              <MediaDisplay svgContent={null} hasSvg={0} mediaFiles={(q as any).media_files} />
                              <div style={{ marginTop: 8, fontSize: 13 }}>
                                <AnswerLine color="green" label={t('answerColon')} value={q.correct_answer} />
                                {q.explanation && (
                                  <div style={{ marginTop: 4 }}>
                                    <FormulaRenderer content={q.explanation} />
                                  </div>
                                )}
                              </div>
                            </Card>
                          ))}
                        </>
                      )}
                    </>
                  ),
                },
                {
                  key: 'extract',
                  label: <Space><FileTextOutlined />{t('smartExtract')}</Space>,
                  children: (
                    <>
                      <Typography.Text type="secondary" style={{ display: 'block', marginBottom: 16 }}>
                        {t('smartExtract')}
                      </Typography.Text>
                      <Row gutter={16}>
                        <Col span={8}>
                          <Typography.Text strong style={{ fontSize: 13 }}>{t('subject')}</Typography.Text>
                          <Select
                            value={extractSubject}
                            onChange={setExtractSubject}
                            style={{ width: '100%', marginTop: 4 }}
                          >
                            {subjectOptions.map(s => <Option key={s} value={s}>{s}</Option>)}
                          </Select>
                        </Col>
                        <Col span={8}>
                          <Typography.Text strong style={{ fontSize: 13 }}>{t('difficulty')}</Typography.Text>
                          <Select
                            value={extractDifficulty}
                            onChange={setExtractDifficulty}
                            style={{ width: '100%', marginTop: 4 }}
                          >
                            <Option value="easy">{t('easy')}</Option>
                            <Option value="medium">{t('medium')}</Option>
                            <Option value="hard">{t('hard')}</Option>
                          </Select>
                        </Col>
                        <Col span={8}>
                          <Typography.Text strong style={{ fontSize: 13 }}>{t('uploadDocument')}</Typography.Text>
                          <div style={{ marginTop: 4 }}>
                            <Upload
                              accept=".docx,.txt,.md,.pdf,.json"
                              maxCount={1}
                              fileList={extractFile ? [{ uid: '-1', name: extractFile.name, status: 'done' }] : []}
                              beforeUpload={(file) => {
                                const ext = file.name.toLowerCase().split('.').pop()
                                if (!['docx', 'txt', 'md', 'pdf', 'json'].includes(ext || '')) {
                                  message.warning(t('formatSupport'))
                                  return Upload.LIST_IGNORE
                                }
                                setExtractFile(file)
                                setExtractImageFiles([])
                                setExtractError(null)
                                return false
                              }}
                              onRemove={() => setExtractFile(null)}
                            >
                              <Button icon={<UploadOutlined />}>
                                {extractFile ? t('fileReplace') : t('selectFile')}
                              </Button>
                            </Upload>
                          </div>
                        </Col>
                      </Row>
                      <div style={{ marginTop: 12 }}>
                        <Typography.Text strong style={{ fontSize: 13 }}><PictureOutlined /> {t('imageExtract')}</Typography.Text>
                        <Typography.Text type="secondary" style={{ fontSize: 12, display: 'block', marginTop: 2 }}>
                          {t('imageExtractHint')}
                        </Typography.Text>
                        <Dropdown trigger={['contextMenu']} menu={extractContextMenu}>
                        <div style={{ marginTop: 4 }} onDragOver={(e) => e.preventDefault()} onDrop={handleExtractDrop}>
                          <Space size={8} wrap>
                            <Upload
                              accept=".jpg,.jpeg,.png,.gif,.webp,.bmp"
                              multiple
                              showUploadList={false}
                              beforeUpload={(file) => {
                                // antd 对多选是逐张回调，这里逐张追加即可
                                addExtractImages([file])
                                return Upload.LIST_IGNORE
                              }}
                            >
                              <Button icon={<UploadOutlined />} disabled={extracting}>
                                {extractImageFiles.length ? t('addMoreImages') : t('selectImage')}
                              </Button>
                            </Upload>
                            <Button
                              icon={<SnippetsOutlined />}
                              disabled={extracting}
                              onClick={() => void handleExtractPaste()}
                            >
                              {t('pasteImage')}
                            </Button>
                            <Typography.Text type="secondary" style={{ fontSize: 12 }}>
                              {extractImageFiles.length
                                ? t('imagesSelected', { count: extractImageFiles.length, max: extractMaxImages })
                                : t('multiImageDropHint', { max: extractMaxImages })}
                            </Typography.Text>
                            {extractImageFiles.length > 0 && (
                              <Button
                                type="text"
                                size="small"
                                disabled={extracting}
                                onClick={() => setExtractImageFiles([])}
                              >
                                {t('clearImages')}
                              </Button>
                            )}
                          </Space>
                          {extractImageFiles.length > 0 && (
                            <div style={{ marginTop: 8 }}>
                              <ImageRotateList
                                files={extractImageFiles}
                                onChange={setExtractImageFiles}
                                onRemove={(i) => setExtractImageFiles(extractImagesRef.current.filter((_, idx) => idx !== i))}
                                previewHeight={110}
                                showIndex
                                sortable
                              />
                              <Typography.Text type="secondary" style={{ fontSize: 12, display: 'block', marginTop: 4 }}>
                                {tr('rotateThenExtract', '悬停图片可左转/右转，确认方向后点下方「开始提取」。', 'Hover an image to rotate it, then click "Start Extract" below.')}
                                {' '}
                                {tr('imageOrderHint', '序号即出题顺序，多页试卷请按页序排好。', 'Numbers are the output order — keep multi-page scans in page order.')}
                              </Typography.Text>
                            </div>
                          )}
                        </div>
                        </Dropdown>
                      </div>
                      <div style={{ marginTop: 16 }}>
                        <Typography.Text strong style={{ fontSize: 13 }}>{t('orPasteText')}</Typography.Text>
                        <TextArea
                          rows={6}
                          value={extractText}
                          onChange={(e) => setExtractText(e.target.value)}
                          placeholder={t('pasteExamplePlaceholder')}
                          style={{ marginTop: 4 }}
                          disabled={!!extractFile || extractImageFiles.length > 0}
                        />
                      </div>
                      <div style={{ display: 'flex', alignItems: 'center', gap: 12, marginTop: 16 }}>
                        <Button
                          type="primary"
                          onClick={handleExtract}
                          loading={extracting}
                          icon={extracting ? <LoadingOutlined /> : <FileTextOutlined />}
                          disabled={extracting || (!extractText.trim() && !extractFile && !extractImageFiles.length)}
                        >
                          {extracting
                            ? `${t('extractingWithTime', { time: extractElapsed })}${extractProgress ? ` · ${extractProgress}` : ''}`
                            : t('startExtract')}
                        </Button>
                        {extractError && (
                          <Typography.Text type="danger" style={{ fontSize: 13 }}>
                            {extractError}
                          </Typography.Text>
                        )}
                      </div>

                      {/* ── 提取结果预览 ── */}
                      {extractedQuestions.length > 0 && (
                        <>
                          <Divider style={{ fontSize: 14 }}>
                            {t('extractedCount', { count: extractedQuestions.length })}
                          </Divider>
                          {(() => {
                            // 多图时按来源图分组：老师要能对回原图核对，而不是面对一长串题号
                            const groups = groupExtractedByImage(extractedQuestions)
                            const grouped = groups.length > 1
                            return groups.map((group, gi) => (
                              <div key={group.key || `group-${gi}`}>
                                {grouped && (
                                  <Typography.Text strong style={{ fontSize: 13, display: 'block', margin: '4px 0 8px' }}>
                                    <PictureOutlined />{' '}
                                    {/* 带插值必须直接走 t(key, values)：tr() 只返回默认文案，不会替换 {{n}} */}
                                    {t('extractGroupTitle', { n: group.label, defaultValue: `Image ${group.label}` })}
                                    <span style={{ fontWeight: 400, color: 'var(--text-tertiary)' }}>
                                      {' · '}
                                      {t('extractGroupCount', { count: group.items.length, defaultValue: `${group.items.length} question(s)` })}
                                    </span>
                                  </Typography.Text>
                                )}
                                {group.items.map(({ q, idx }) => (
                                  <Card
                                    key={`${q.id}-${idx}`}
                                    size="small"
                                    className="question-rich-body"
                                    style={{ marginBottom: 8, background: TINT.success.bg, border: `1px solid ${TINT.success.border}` }}
                                    title={<span style={{ fontSize: 14 }}>#{idx + 1} {TYPE_LABELS[q.type] || q.type}</span>}
                                  >
                                    <FormulaRenderer content={q.question_text} />
                                    {q.options && Object.entries(q.options).map(([k, v]) => (
                                      <div key={k} style={{ margin: '4px 0 0 16px', fontSize: 13 }}>
                                        <Tag>{k}</Tag> <FormulaRenderer content={v as string} inline />
                                      </div>
                                    ))}
                                    <div style={{ marginTop: 8, fontSize: 13 }}>
                                      <AnswerLine color="green" label={t('answerColon')} value={q.correct_answer} />
                                      {q.explanation && (
                                        <div style={{ marginTop: 4 }}>
                                          <FormulaRenderer content={q.explanation} />
                                        </div>
                                      )}
                                    </div>
                                  </Card>
                                ))}
                              </div>
                            ))
                          })()}
                        </>
                      )}
                    </>
                  ),
                },
              ]}
            />
          </Card>
        )}

        {/* ── 筛选栏 ── */}
        <Row gutter={[8, 8]} align="middle" style={{ marginTop: 8 }}>
          <Col>
            <span style={{ fontSize: 13, color: 'var(--text-tertiary)' }}><FilterOutlined /> {t('filter')}：</span>
          </Col>
          <Col>
            {/* 在用 / 回收站两个视图：回收站里的题不会出现在题库列表、组卷与练习中 */}
            <Segmented
              value={filters.status === 'deleted' ? 'deleted' : 'active'}
              onChange={(v) => applyFilters({ status: v === 'deleted' ? 'deleted' : undefined })}
              options={[
                { value: 'active', label: t('viewActive') },
                { value: 'deleted', label: recycleTotal > 0 ? t('viewRecycleCount', { n: recycleTotal }) : t('viewRecycle') },
              ]}
            />
          </Col>
          <Col xs={12} sm={8} md={4}>
            <Select
              allowClear
              placeholder={t('questionType')}
              style={{ width: '100%' }}
              value={filters.type}
              onChange={(val) => applyFilters({ type: val })}
              options={TYPE_OPTIONS.map((opt) => ({ value: opt.value, label: opt.label }))}
            />
          </Col>
          <Col xs={12} sm={8} md={4}>
            <Select
              allowClear
              placeholder={t('difficulty')}
              style={{ width: '100%' }}
              value={filters.difficulty}
              onChange={(val) => applyFilters({ difficulty: val })}
              options={[
                { value: 'easy', label: t('easy') },
                { value: 'medium', label: t('medium') },
                { value: 'hard', label: t('hard') },
              ]}
            />
          </Col>
          <Col xs={12} sm={8} md={4}>
            <Select
              allowClear
              showSearch
              optionFilterProp="label"
              placeholder={t('subject')}
              style={{ width: '100%' }}
              value={filters.subject}
              onChange={(val) => applyFilters({ subject: val })}
              options={subjectFilterOptions.map((sub) => ({ value: sub, label: sub }))}
            />
          </Col>
          <Col xs={12} sm={8} md={4}>
            <Select
              allowClear
              showSearch
              optionFilterProp="label"
              placeholder={t('analyticsAllCreators')}
              style={{ width: '100%' }}
              value={filters.creator}
              onChange={(val) => applyFilters({ creator: val })}
              options={creatorOptions.map((c) => ({ value: c.username, label: `${c.name} (${c.username})` }))}
            />
          </Col>
          <Col xs={24} sm={12} md={6}>
            <KnowledgePointSelect
              lazy
              subject={filters.subject || ''}
              value={splitKps(filters.knowledge_points || '')}
              onChange={(v) => applyFilters({
                knowledge_points: joinKps(Array.isArray(v) ? v : [v]) || undefined,
              })}
              style={{ width: '100%' }}
              placeholder={t('analyticsKnowledgePointFilter')}
            />
          </Col>
          <Col xs={12} sm={8} md={3}>
            {/* 标注状态：管理员批量补标/编辑时先只看没标的题（配合"更多操作 → AI 补标"用） */}
            <Select
              allowClear
              placeholder={t('kpStateFilter')}
              style={{ width: '100%' }}
              value={filters.kp_state}
              onChange={(val) => applyFilters({ kp_state: val })}
              options={[
                { value: 'none', label: t('kpStateNone') },
                { value: 'tagged', label: t('kpStateTagged') },
              ]}
            />
          </Col>
          <Col xs={24} sm={10} md={6}>
            <DatePicker.RangePicker
              style={{ width: '100%' }}
              value={dateRange}
              onChange={(v) => {
                const range = v as [Dayjs | null, Dayjs | null] | null
                setDateRange(range)
                applyFilters({
                  start_date: range?.[0]?.format('YYYY-MM-DD'),
                  end_date: range?.[1]?.format('YYYY-MM-DD'),
                })
              }}
            />
          </Col>
          <Col xs={24} sm={14} md={7}>
            <Input.Search
              placeholder={t('searchContentOrKp')}
              allowClear
              value={keywordInput}
              onChange={(e) => {
                setKeywordInput(e.target.value)
                if (!e.target.value) applyFilters({ keyword: undefined })
              }}
              onSearch={(val) => applyFilters({ keyword: val || undefined })}
            />
          </Col>
          <Col>
            <Button onClick={resetFilters} disabled={filterChips.length === 0}>{t('resetFilters')}</Button>
          </Col>
        </Row>

        {/* 已选条件回显：只剩一个小计数时，老师容易把"筛出 3 道"当成"题库只有 3 道" */}
        {filterChips.length > 0 && (
          <Space wrap size={6}>
            <Typography.Text type="secondary" style={{ fontSize: 12 }}>
              {t('activeFilters', { count: filterChips.length })}：
            </Typography.Text>
            {filterChips.map((chip) => (
              <Tag
                key={chip.key}
                closable
                style={{ marginInlineEnd: 0 }}
                onClose={() => {
                  if (chip.key === 'date') {
                    setDateRange(null)
                    applyFilters({ start_date: undefined, end_date: undefined })
                  } else if (chip.key === 'keyword') {
                    setKeywordInput('')
                    applyFilters({ keyword: undefined })
                  } else {
                    applyFilters({ [chip.key]: undefined } as Partial<QBFilters>)
                  }
                }}
              >
                {chip.label}
              </Tag>
            ))}
            <Button type="link" size="small" style={{ fontSize: 12 }} onClick={resetFilters}>{t('clearAllFilters')}</Button>
          </Space>
        )}

        {/* ── 多选操作条：勾选后才出现，紧贴表格，删完即隐藏 ── */}
        {selectedRowKeys.length > 0 && (
          <Card size="small" style={{ borderRadius: 8, background: TINT.danger.bg, border: `1px solid ${TINT.danger.border}` }}>
            <Space wrap size={8}>
              <Typography.Text style={{ fontSize: 13 }}>
                <DeleteOutlined /> {t('selectedCount', { count: selectedRowKeys.length })}
              </Typography.Text>
              {!exportBlocked && (
                <Button size="small" icon={<DownloadOutlined />} onClick={() => openExport('selected')}>
                  {t('exportSelected')}
                </Button>
              )}
              {filters.status === 'deleted' ? (
                <>
                  <Button size="small" loading={restoring} icon={<UndoOutlined />} onClick={() => handleRestore(selectedRowKeys.map(Number))}>
                    {t('bulkRestore')}
                  </Button>
                  <Button danger size="small" loading={purging} onClick={() => { void handlePurge(selectedRowKeys.map(Number)) }}>
                    {t('bulkPurge')}
                  </Button>
                </>
              ) : (
                <Button danger size="small" loading={batchDeleting} onClick={handleBulkDelete}>
                  {t('bulkDelete')}
                </Button>
              )}
              <Button size="small" onClick={() => setSelectedRowKeys([])}>{t('clearSelection')}</Button>
              <Typography.Text type="secondary" style={{ fontSize: 12 }}>
                {filters.status === 'deleted' ? t('bulkPurgeScopeTip') : t('bulkDeleteScopeTip')}
                {' · '}{t('selectionAcrossPagesTip')}
              </Typography.Text>
            </Space>
          </Card>
        )}

        {/* ── 题库表格 ── */}
        <Table
          dataSource={questions}
          columns={columns}
          rowKey="id"
          loading={loading}
          size="small"
          tableLayout="fixed"
          sticky
          scroll={{ x: 1020 }}
          onChange={(pag, _colFilters, sorter, extra) => {
            if (extra?.action === 'sort') {
              const single = Array.isArray(sorter) ? sorter[0] : sorter
              const field = single?.field as SortField | undefined
              if (field && (SORT_FIELDS as string[]).includes(field)) {
                // 第三次点击取消排序时回到默认（按创建时间倒序），避免出现"无排序"的随机顺序
                const next: SortState = single?.order
                  ? { sortBy: field, order: single.order === 'ascend' ? 'asc' : 'desc' }
                  : { sortBy: 'created_at', order: 'desc' }
                setSort(next)
                setPage(1)
                writeUrl(filters, 1, next)
              }
              return
            }
            const ps = pag.pageSize || pageSize
            if (ps !== pageSize) {
              setPageSize(ps)
              try { localStorage.setItem(PAGE_SIZE_KEY, String(ps)) } catch { /* ignore */ }
              setPage(1)
              writeUrl(filters, 1, sort)
              return
            }
            const p = pag.current || 1
            if (p !== page) {
              setPage(p)
              writeUrl(filters, p, sort)
            }
          }}
          rowSelection={{
            columnWidth: 40,
            selectedRowKeys,
            onChange: (keys) => setSelectedRowKeys(keys),
            // 翻页保留：导出可跨页手选；删除/还原的属主校验仍在后端逐条做
            preserveSelectedRowKeys: true,
          }}
          pagination={{
            current: page,
            pageSize,
            total,
            showSizeChanger: true,
            pageSizeOptions: [20, 50, 100],
            showTotal: (n) => t('totalQuestions', { count: n }),
          }}
          locale={{ emptyText: <Empty description={t('emptyQuestions')} /> }}
          expandable={{
            columnWidth: 36,
            expandedRowRender: (record) => (
              <div className="question-rich-body" style={{ padding: '8px 0' }}>
                <div style={{ fontSize: 14, fontWeight: 500, marginBottom: 8 }}>
                  <FormulaRenderer content={record.question_text} />
                </div>
                <MediaDisplay svgContent={record.svg_content} hasSvg={record.has_svg} mediaFiles={record.media_files} size="normal" />
                {record.type !== 'short' && record.options && Object.entries(record.options).map(([k, v]) => (
                  <div key={k} style={{ margin: '4px 0 0 20px', fontSize: 13, color: token.colorTextSecondary }}>
                    <Tag>{k}</Tag> <FormulaRenderer content={v as string} inline />
                  </div>
                ))}
                {record.type === 'short' && (
                  <div style={{ margin: '4px 0 0 20px', fontSize: 13, color: token.colorTextSecondary }}>
                    {t('referenceAnswer')}：<FormulaRenderer content={record.correct_answer} inline />
                  </div>
                )}
                <div style={{ marginTop: 8 }}>
                  <Tag color="green">{t('correctAnswerColon')}</Tag>
                  <FormulaRenderer content={record.correct_answer} inline />
                  {record.explanation && (
                    <div style={{ marginTop: 4 }}>
                      <FormulaRenderer content={record.explanation} />
                    </div>
                  )}
                </div>
                {((record.refs?.exams?.length || 0) + (record.refs?.practices?.length || 0)) > 0 && (
                  <div style={{ marginTop: 6 }}>
                    <Typography.Text type="secondary" style={{ fontSize: 12 }}>
                      {t('refDetailTitle')}：
                    </Typography.Text>
                    {renderRefList(record)}
                  </div>
                )}
                <div style={{ marginTop: 4, fontSize: 12, color: 'var(--text-tertiary)' }}>
                  {t('knowledgePointColon')}{record.knowledge_points || '-'} | {t('creator')}：{record.creator_username || record.creator_name}
                </div>
              </div>
            ),
          }}
        />
      </Space>

      {/* ── 试题表单弹窗：新建 / 编辑 / 配图 ── */}
      <QuestionFormModal
        open={formOpen}
        mode={formMode}
        question={formQuestion}
        subjectOptions={subjectOptions}
        initialTab={formTab}
        readOnly={formReadOnly}
        onClose={() => { setFormOpen(false); setFormReadOnly(false) }}
        onSaved={() => { loadQuestions(); void loadMeta() }}
      />

      <QuestionExportModal
        open={exportOpen}
        defaultScope={exportDefaultScope}
        selectedIds={selectedRowKeys.map(Number)}
        filteredCount={total}
        filters={filters}
        sort={sort}
        onClose={() => setExportOpen(false)}
      />

      {/* 配图缩略图点开看原图：全页共用一个 Modal，不给每行挂 antd Image */}
      <Modal
        open={!!previewImage}
        footer={null}
        onCancel={() => setPreviewImage(null)}
        width={760}
        centered
      >
        {previewImage && (
          <img
            src={previewImage.src}
            alt={previewImage.alt}
            style={{ display: 'block', width: '100%', borderRadius: 6 }}
          />
        )}
      </Modal>

      {/* ── 生成进度弹窗（已改为内联显示） ── */}

      {/* ── AI 补标结果弹窗（预览 -> 确认两步式） ── */}
      <Modal
        title={t('tagFillTitle')}
        open={tagFillResult !== null}
        onCancel={() => setTagFillResult(null)}
        footer={
          <Space>
            <Button onClick={() => setTagFillResult(null)}>{t('close')}</Button>
            {tagFillResult?.dry_run && (tagFillResult?.suggested ?? 0) > 0 && (
              <Button type="primary" loading={tagFillLoading} onClick={runTagFillConfirm}>
                {t('tagFillRun')}
              </Button>
            )}
          </Space>
        }
        width={640}
      >
        {tagFillResult && (
          <div>
            <Typography.Paragraph>
              {tagFillResult.dry_run
                ? t('tagFillFound', { scanned: tagFillResult.scanned, suggested: tagFillResult.suggested })
                : t('tagFillWritten', { count: tagFillResult.written ?? 0 })}
            </Typography.Paragraph>
            {tagFillResult.dry_run && user?.role !== 'admin' && (
              <div>
                <Typography.Text type="secondary" style={{ fontSize: 12 }}>{t('tagFillScopeMine')}</Typography.Text>
              </div>
            )}
            {(tagFillResult.failed_batches ?? 0) > 0 && (
              <Tag color="orange">{t('tagFillFailed', { count: tagFillResult.failed_batches ?? 0 })}</Tag>
            )}
            {(tagFillResult.items ?? []).length > 0 && (
              <>
                <Typography.Text type="secondary" style={{ fontSize: 12 }}>{t('tagFillEditTip')}</Typography.Text>
                <Table
                  size="small" rowKey="id" pagination={{ pageSize: 8, size: 'small' }}
                  dataSource={tagFillItems}
                  columns={[
                    { title: t('tagFillColId'), dataIndex: 'id', width: 64 },
                    {
                      title: t('tagFillColText'), dataIndex: 'question', ellipsis: true,
                      render: (s: string) => <Tooltip title={s}><span>{s}</span></Tooltip>,
                    },
                    {
                      title: t('tagFillTags'), dataIndex: 'tags', width: 260,
                      render: (tags: string[], row) => (
                        <Select
                          mode="tags"
                          size="small"
                          style={{ width: '100%' }}
                          value={tags}
                          maxCount={3}
                          showSearch
                          options={(tagFillResult.allowed_tags ?? []).map((n) => ({ value: n }))}
                          filterOption={(inp, opt) => String(opt?.value ?? '').toLowerCase().includes(inp.toLowerCase())}
                          onChange={(v) => setTagFillItems((prev) => prev.map((x) => (
                            x.id === row.id ? { ...x, tags: (v as string[]).slice(0, 3) } : x
                          )))}
                        />
                      ),
                    },
                  ]}
                  style={{ marginTop: 4 }}
                />
              </>
            )}
            {tagFillResult.dry_run && (tagFillResult.items?.length ?? 0) >= 100 && (
              <Typography.Text type="secondary">{t('tagFillTruncated')}</Typography.Text>
            )}
          </div>
        )}
      </Modal>

      {/* ── 去重结果弹窗 ── */}
      <Modal
        title={<Space><ClearOutlined />{t('dedupTitle')}</Space>}
        open={dedupResult !== null}
        onCancel={() => setDedupResult(null)}
        footer={
          <Space>
            <Button onClick={() => setDedupResult(null)}>{t('close')}</Button>
            {dedupResult?.dry_run && (dedupResult?.deletable_count ?? 0) > 0 && (
              <Button type="primary" danger loading={dedupLoading} onClick={runDedupConfirm}>
                {t('dedupRun')}
              </Button>
            )}
          </Space>
        }
        width={600}
      >
        {dedupResult && (
          <div>
            <Typography.Title level={4} style={{ color: dedupResult.total_deleted > 0 ? token.colorSuccess : token.colorTextTertiary }}>
              {dedupResult.dry_run
                ? (dedupResult.deletable_count ?? 0) > 0
                  ? t('dedupFound', { groups: dedupResult.groups.length, count: dedupResult.deletable_count ?? 0 })
                  : t('noDuplicates')
                : dedupResult.total_deleted > 0
                  ? t('dedupDeletedCount', { count: dedupResult.total_deleted })
                  : t('noDuplicates')}
            </Typography.Title>
            {(dedupResult.total_skipped_owner ?? 0) > 0 || (dedupResult.total_skipped_ref ?? 0) > 0 ? (
              <div style={{ marginBottom: 12 }}>
                {(dedupResult.total_skipped_owner ?? 0) > 0 && (
                  <Tag color="orange">{t('dedupSkipOwner', { count: dedupResult.total_skipped_owner ?? 0 })}</Tag>
                )}
                {(dedupResult.total_skipped_ref ?? 0) > 0 && (
                  <Tag color="blue">{t('dedupSkipRef', { count: dedupResult.total_skipped_ref ?? 0 })}</Tag>
                )}
              </div>
            ) : null}
            {dedupResult.groups.length > 0 && (
              <>
                <Divider />
                <Typography.Text strong>{t('dupGroupDetail')}</Typography.Text>
                <div style={{ maxHeight: 300, overflow: 'auto', marginTop: 12 }}>
                  {dedupResult.groups.map((g, i) => (
                    <div key={i} style={{
                      padding: '8px 12px', marginBottom: 6,
                      background: TINT.warning.bg, borderRadius: 6,
                      border: `1px solid ${TINT.warning.border}`,
                    }}>
                      <Typography.Text style={{ fontSize: 13 }}>{g.question_text}</Typography.Text>
                      <Tag color="red" style={{ marginLeft: 8 }}>{t('dupTimes', { count: g.count })}</Tag>
                      {/* 只给"重复 N 次"等于让老师盲签：必须说清保留哪条、删哪几条 */}
                      <div style={{ marginTop: 6 }}>
                        <Tag color="green">{t('dedupKeep', { id: g.keep_id })}</Tag>
                        {(g.deleted_ids || []).map((id) => (
                          <Tag key={id} color="red">{t('dedupRemove', { id })}</Tag>
                        ))}
                      </div>
                    </div>
                  ))}
                </div>
              </>
            )}
          </div>
        )}
      </Modal>

      {/* ── 去题号弹窗（预览 → 逐条勾选 → 确认写入） ── */}
      <Modal
        title={<Space><NumberOutlined />{t('stripNumberingTitle')}</Space>}
        open={stripNumResult !== null}
        onCancel={() => setStripNumResult(null)}
        footer={
          <Space>
            <Button onClick={() => setStripNumResult(null)}>{t('close')}</Button>
            {stripNumResult?.dry_run && (stripNumResult.total ?? 0) > 0 && (
              <Button
                type="primary"
                loading={stripNumLoading}
                disabled={stripNumSelected.length === 0}
                onClick={runStripNumberingConfirm}
              >
                {t('stripNumberingRun', { count: stripNumSelected.length })}
              </Button>
            )}
          </Space>
        }
        width={1000}
      >
        {stripNumResult && (
          <div>
            <Typography.Paragraph style={{ marginBottom: 6 }}>
              {(stripNumResult.total ?? 0) > 0
                ? t('stripNumberingFound', {
                    scanned: stripNumResult.scanned,
                    total: stripNumResult.total,
                    auto: stripNumResult.auto_count ?? 0,
                  })
                : t('stripNumberingNone', { scanned: stripNumResult.scanned })}
            </Typography.Paragraph>
            <Typography.Text type="secondary" style={{ fontSize: 12 }}>{t('stripNumberingTip')}</Typography.Text>
            {user?.role === 'admin' && (
              <div style={{ marginTop: 8 }}>
                <Checkbox
                  checked={stripNumIncludeAll}
                  disabled={stripNumLoading}
                  onChange={(e) => toggleStripNumIncludeAll(e.target.checked)}
                >
                  {t('stripNumberingIncludeAll')}
                </Checkbox>
              </div>
            )}
            {(stripNumResult.candidates?.length ?? 0) > 0 && (
              <Table
                size="small"
                rowKey="id"
                style={{ marginTop: 8 }}
                scroll={{ y: 360 }}
                pagination={{ pageSize: 20, size: 'small', hideOnSinglePage: true }}
                rowSelection={{
                  selectedRowKeys: stripNumSelected,
                  onChange: (keys) => setStripNumSelected(keys.map((k) => Number(k))),
                }}
                dataSource={stripNumResult.candidates}
                columns={[
                  { title: 'ID', dataIndex: 'id', width: 64 },
                  {
                    title: t('stripNumColPrefix'), dataIndex: 'prefix', width: 88,
                    render: (p: string) => <Tag color="volcano" style={{ marginInlineEnd: 0 }}>{p}</Tag>,
                  },
                  {
                    title: t('stripNumColType'), dataIndex: 'type', width: 84,
                    render: (v: string) => TYPE_LABELS[v] ?? v,
                  },
                  {
                    title: t('stripNumColBefore'), dataIndex: 'before',
                    render: (s: string, row: questionsApi.StripNumberingCandidate) => {
                      const p = row.prefix || ''
                      const at = p ? s.indexOf(p) : -1
                      if (at < 0) return <span style={{ whiteSpace: 'pre-wrap' }}>{s}</span>
                      return (
                        <span style={{ whiteSpace: 'pre-wrap' }}>
                          {s.slice(0, at)}
                          <span style={{ color: '#ff4d4f', textDecoration: 'line-through' }}>{p}</span>
                          {s.slice(at + p.length)}
                        </span>
                      )
                    },
                  },
                  {
                    title: t('stripNumColAfter'), dataIndex: 'after',
                    render: (s: string) => <span style={{ whiteSpace: 'pre-wrap' }}>{s}</span>,
                  },
                  {
                    title: '', key: 'flag', width: 110,
                    render: (_: unknown, row: questionsApi.StripNumberingCandidate) =>
                      row.suspect
                        ? (
                          <Tooltip title={t('stripNumSuspectTip')}>
                            <Tag color="orange" style={{ whiteSpace: 'normal' }}>{t('stripNumSuspect')}</Tag>
                          </Tooltip>
                        )
                        : row.confidence === 'low'
                          ? (
                            <Tooltip title={t('stripNumLowTip')}>
                              <Tag style={{ whiteSpace: 'normal' }}>{t('stripNumLowConf')}</Tag>
                            </Tooltip>
                          )
                          : <Tag color="green">{t('stripNumAuto')}</Tag>,
                  },
                ]}
              />
            )}
            {stripNumResult.truncated && (
              <Typography.Text type="secondary">
                {t('stripNumberingTruncated', { count: stripNumResult.candidates?.length ?? 0 })}
              </Typography.Text>
            )}
          </div>
        )}
      </Modal>

    </Layout>
  )
}

export default QuestionBankPage
