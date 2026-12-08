/** 教师 · 课堂清单编排台（环节 + 条目 + 发布 + 授课控制） */
import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import {
  AutoComplete, Button, Card, Checkbox, Dropdown, Empty, Grid, Input, InputNumber, Modal,
  Pagination, Popconfirm, Progress, Radio, Select, Skeleton, Space, Table, Tabs, Tag, Tooltip, Drawer,
} from 'antd'
import {
  ArrowDownOutlined, ArrowUpOutlined, CopyOutlined, DeleteOutlined, EditOutlined,
  LinkOutlined, PlayCircleFilled, PlusOutlined, ReloadOutlined, RobotOutlined, DownOutlined, BulbOutlined, StarOutlined,
  SearchOutlined, SettingOutlined, TeamOutlined, ExpandAltOutlined, CloseOutlined, HistoryOutlined,
  PushpinFilled, EyeOutlined, MoreOutlined, UndoOutlined,
} from '@ant-design/icons'
import ActivityScopeSelector, { type ActivityScopeValue } from '../components/ActivityScopeSelector'
import KnowledgePointSelect, { loadKnowledgePoints } from '../components/KnowledgePointSelect'
import ResourcePickerModal from '../components/ResourcePickerModal'
import AiResourceModal from '../components/AiResourceModal'
import KpAiToolModal from '../components/KpAiToolModal'
import ResourceRecommendModal from '../components/ResourceRecommendModal'
import PageHeader from '../components/PageHeader'
import ResetActivityButton from '../components/ResetActivityButton'
import { previewReset, resetActivity } from '../api/activityReset'
import type { ResetPreview } from '../api/activityReset'
import * as api from '../api/lessonList'
import type { DoneRule, ItemDraft, ManageList, ProgressResp, StageDraft, PickItem } from '../api/lessonList'
import { stageSeedsFor, STAGE_TYPE_META, type StageType } from '../utils/lessonStageTemplates'
import useSubjectOptions from '../hooks/useSubjectOptions'
import { useAutoRefresh } from './dashboard/useAutoRefresh'
import './lessonAdmin.css'
import { useSearchParams } from 'react-router-dom'
import { useAuthStore } from '../stores/authStore'
import { useTranslation } from 'react-i18next'
import { message, modalApi } from '../utils/feedback'
import { downloadAuthedFile } from '../utils/downloadBlob'
import { itemIcon } from '../utils/resourceType'

interface EditorState {
  id?: string
  version?: number
  subject: string
  title: string
  note: string
  scope: ActivityScopeValue
  target_minutes: number
  stages: StageDraft[]
  items: ItemDraft[]
  status: '' | 'draft' | 'active' | 'closed'
}

const AUDIT_LABELS: Record<string, string> = {
  create: '新建', update: '编辑', publish: '发布', start: '开始授课',
  end: '结束授课', close: '归档', clone: '克隆', delete: '删除',
}

const KP_TYPE_LABELS: Record<string, string> = {
  html: '课件', download: '文件', task: '作业', practice: '练习', interaction_quiz: '课堂测',
  exam: '考试', discussion: '讨论', lesson_cast: 'AI讲演', quick_quiz: '抢答', poll: '投票',
  whiteboard: '白板', code: '代码练习', news: '热点文章', canvas: '画布分享',
  pending: '待选资源',
}
const KP_SUB_LABELS: Record<string, string> = {
  courseware: '课件', animation: '动画讲解', quiz: '互动答题', course_practice: '课程练习',
  chapter_practice: '章节练习', podcast: '播客', interactive: '实验交互', custom: '自定义页面',
  activity: '互动活动', handout: '讲义纲要', openmaic: '互动课堂', other: '未归类',
  img: '图片', video: '视频', audio: '音频', pdf: 'PDF', word: 'Word', excel: '表格',
  ppt: '演示文稿', zip: '压缩包', text: '文本/代码',
}

function fmtTime(s?: string): string {
  if (!s) return ''
  const d = new Date(String(s).replace(' ', 'T'))
  if (isNaN(d.getTime())) return s
  const now = new Date()
  const same = d.toDateString() === now.toDateString()
  const yst = new Date(now); yst.setDate(now.getDate() - 1)
  const hm = String(d.getHours()).padStart(2, '0') + ':' + String(d.getMinutes()).padStart(2, '0')
  if (same) return '今天 ' + hm
  if (d.toDateString() === yst.toDateString()) return '昨天 ' + hm
  return (d.getMonth() + 1) + '月' + d.getDate() + '日 ' + hm
}

const emptyScope = (): ActivityScopeValue => ({ target_scope: 'teacher_classes', target_grade: '', target_class: '', target_users: '' })

function defaultDoneRule(rt: string): DoneRule {
  if (rt === 'html') return { mode: 'read', min_seconds: 60, min_scroll_pct: 80, respect_minutes: true, media_pct: 80 }
  if (rt === 'download' || rt === 'link' || rt === 'note') return { mode: 'confirm', min_seconds: 0, min_scroll_pct: 0 }
  return { mode: 'auto' }
}

function ruleText(rt: string, rule?: DoneRule, minutes = 0): string {
  const r = rule || defaultDoneRule(rt)
  if (r.mode === 'read') {
    const need = Math.max(Number(r.min_seconds || 60), r.respect_minutes && minutes > 0 ? minutes * 36 : 0)
    const ck = r.require_checkpoint ? (r.checkpoint_gate === 'pass' ? ' + 检测答对' : ' + 检测提交') : ''
    return `阅读达标 · ≥${Math.max(1, Math.round(need / 60))} 分钟 · 深度 ${r.min_scroll_pct || 80}%` + ck
  }
  if (r.mode === 'media') return `媒体播放 ≥${r.media_pct || 80}%`
  if (r.mode === 'confirm') return rt === 'link' ? '打开后学生确认' : rt === 'note' ? '阅读后学生确认' : rt === 'download' ? '打开/下载后学生确认' : '学生确认完成'
  if (r.mode === 'none') return '仅展示，不计完成'
  return '系统自动判定'
}

/** 下拉菜单图标统一宽度：不同图标 intrinsic 宽度不同，会让文字起始位置错开 */
const menuIcon = (icon: React.ReactNode) => (
  <span style={{ display: 'inline-flex', width: 16, height: 16, alignItems: 'center', justifyContent: 'center' }}>
    {icon}
  </span>
)

/** 删除/批量操作前的本地快照：用于 6 秒内撤销，不触发后端。 */
const cloneEditorState = (ed: EditorState): EditorState => ({
  ...ed,
  scope: { ...ed.scope },
  stages: ed.stages.map((x) => ({ ...x })),
  items: ed.items.map((x) => ({ ...x })),
})


const LessonAdminPage: React.FC = () => {
  const { t } = useTranslation('lessonAdmin')
  const { subjects, defaultSubject } = useSubjectOptions()
  const user = useAuthStore((s) => s.user)
  const isAdmin = user?.role === 'admin'
  const screens = Grid.useBreakpoint()
  const narrow = screens.lg === false

  const [lists, setLists] = useState<ManageList[]>([])
  const [loading, setLoading] = useState(true)
  const [tab, setTab] = useState<'draft' | 'prepared' | 'running' | 'ended'>('running')
  const [kwFilter, setKwFilter] = useState('')
  const [subjectFilter, setSubjectFilter] = useState<string | undefined>(undefined)
  const [page, setPage] = useState(1)
  const [selectedIds, setSelectedIds] = useState<Set<string>>(new Set())
  const [editor, setEditor] = useState<EditorState | null>(null)
  const [stageIdx, setStageIdx] = useState(0)
  const editorBaselineRef = useRef('')
  const tabInitRef = useRef(false)

  const [pickOpen, setPickOpen] = useState(false)
  const [pendingReplaceIdx, setPendingReplaceIdx] = useState<number | null>(null)
  const [kpOpen, setKpOpen] = useState(false)
  const [kpNames, setKpNames] = useState<string[]>([])
  const [kpCandidates, setKpCandidates] = useState<PickItem[]>([])
  const [kpChecked, setKpChecked] = useState<Record<string, boolean>>({})
  const [kpLoading, setKpLoading] = useState(false)
  const [linkOpen, setLinkOpen] = useState(false)
  const [linkUrl, setLinkUrl] = useState('')
  const [linkTitle, setLinkTitle] = useState('')
  const [noteOpen, setNoteOpen] = useState(false)
  const [noteTitle, setNoteTitle] = useState('')
  const [noteMd, setNoteMd] = useState('')
  // AI 生成资源（即时备课：生成后直接落到当前环节）
  const [genOpen, setGenOpen] = useState(false)
  const [kpAiOpen, setKpAiOpen] = useState(false)
  const [recOpen, setRecOpen] = useState(false)
  const [itemEdit, setItemEdit] = useState<{ idx: number; resource_type: string; title: string; instruction: string; minutes: number; required: boolean; done_kind: string; done_rule: DoneRule; checkpoint_count: number } | null>(null)
  const [stageAdd, setStageAdd] = useState<{ type: StageType; name: string; minutes: number } | null>(null)
  const [dragIdx, setDragIdx] = useState<number | null>(null)
  const [dragItemIdx, setDragItemIdx] = useState<number | null>(null)
  const [selItems, setSelItems] = useState<Set<number>>(new Set())
  const [auditOpen, setAuditOpen] = useState(false)
  const [auditRows, setAuditRows] = useState<api.AuditRow[]>([])
  const [auditBusy, setAuditBusy] = useState(false)
  const [railWide, setRailWide] = useState<boolean>(() => {
    try { return localStorage.getItem('lesson_rail_wide') === '1' } catch { return false }
  })
  const [aiOpen, setAiOpen] = useState(false)
  const [aiForNew, setAiForNew] = useState(false)
  const [aiIdea, setAiIdea] = useState('')
  const [aiBusy, setAiBusy] = useState(false)
  const [aiDraft, setAiDraft] = useState<api.AiDraft | null>(null)
  const [aiChecked, setAiChecked] = useState<Record<string, boolean>>({})
  const [aiApplyMode, setAiApplyMode] = useState<'merge' | 'replace'>('merge')
  const [aiUndo, setAiUndo] = useState<EditorState | null>(null)
  const [itemAiBusy, setItemAiBusy] = useState(false)
  const [ruleBusy, setRuleBusy] = useState(false)
  const [checkpointBusy, setCheckpointBusy] = useState(false)
  const [reviewOpen, setReviewOpen] = useState(false)
  const [reviewBusy, setReviewBusy] = useState(false)
  const [reviewData, setReviewData] = useState<api.ReviewResp | null>(null)
  const [aiQuery, setAiQuery] = useState('')
  const [aiRec, setAiRec] = useState<api.PickItem[]>([])
  const [publishOpen, setPublishOpen] = useState(false)
  const [progKw, setProgKw] = useState('')
  const [progStatus, setProgStatus] = useState<'all' | 'done' | 'undone'>('all')
  const [progGrade, setProgGrade] = useState<string | undefined>(undefined)
  const [progClass, setProgClass] = useState<string | undefined>(undefined)
  const [progPage, setProgPage] = useState(1)
  const [progItem, setProgItem] = useState<number | undefined>(undefined)
  const [noteBusy, setNoteBusy] = useState(false)
  const [titleKps, setTitleKps] = useState<{ value: string; subject?: string }[]>([])
  const [stageTpl, setStageTpl] = useState<Record<string, { type: StageType; name: string; minutes: number }[]>>({})
  const [tplOpen, setTplOpen] = useState(false)
  const [tplSubject, setTplSubject] = useState('')
  const [tplStages, setTplStages] = useState<{ type: StageType; name: string; minutes: number }[]>([])
  const [tplBusy, setTplBusy] = useState(false)
  const [tplScope, setTplScope] = useState<'personal' | 'global'>('personal')

  useEffect(() => {
    api.getTemplates()
      .then(({ templates }) => {
        const m: Record<string, { type: StageType; name: string; minutes: number }[]> = {}
        templates.forEach((x) => { m[x.subject] = x.stages })
        setStageTpl(m)
      })
      .catch(() => { /* 忽略 */ })
  }, [])

  useEffect(() => {
    loadKnowledgePoints()
      .then((opts) => setTitleKps(opts.map((o) => ({ value: o.value, subject: o.subject }))))
      .catch(() => { /* 忽略 */ })
  }, [])
  const [aiRecBusy, setAiRecBusy] = useState(false)
  const [progress, setProgress] = useState<ProgressResp | null>(null)
  const [progressLoading, setProgressLoading] = useState(false)
  const [progStudent, setProgStudent] = useState<ProgressResp['students'][number] | null>(null)
  // 重新开课：默认保留上次记录；选择重置时走统一的 activity-reset（有预览/审计/通知）
  const [reopenTarget, setReopenTarget] = useState<ManageList | null>(null)
  const [reopenMode, setReopenMode] = useState<'keep' | 'reset'>('keep')
  const [reopenPreview, setReopenPreview] = useState<ResetPreview | null>(null)
  const [reopenLoading, setReopenLoading] = useState(false)
  const [reopenBusy, setReopenBusy] = useState(false)
  const [reopenConfirm, setReopenConfirm] = useState(false)
  const [resetTarget, setResetTarget] = useState<ManageList | null>(null)

  const load = useCallback(async (silent = false) => {
    if (!silent) setLoading(true)
    try {
      const { lists: rows } = await api.getManage({ progress: true })
      setLists(rows || [])
    } catch {
      if (!silent) message.error('加载清单失败')
    } finally {
      if (!silent) setLoading(false)
    }
  }, [])

  useEffect(() => { load() }, [load])
  useAutoRefresh(() => { void load(true) }, 30_000)

  // 打开编辑器后记录基线；之后用 JSON 对比判断是否有未保存修改
  useEffect(() => {
    if (editor && !editorBaselineRef.current) editorBaselineRef.current = JSON.stringify(editor)
    if (!editor) editorBaselineRef.current = ''
  }, [editor])

  const openCreate = () => {
    const subject = defaultSubject || subjects[0] || ''
    const tpl = stageTpl[subject]
    const seeds = tpl && tpl.length ? tpl.map((x) => ({ ...x })) : stageSeedsFor(subject)
    setAiUndo(null)
    const next: EditorState = {
      subject,
      title: '',
      note: '',
      scope: emptyScope(),
      target_minutes: 40,
      stages: seeds.map((s) => ({ type: s.type, name: s.name, minutes: s.minutes })),
      items: [],
      status: '',
    }
    setEditor(next)
    editorBaselineRef.current = JSON.stringify(next)
    setStageIdx(0)
  }

  /** 页面头「AI 生成」：先建一张空白编排，推荐资源的「加入」才有当前环节可落；
   *  取消 AI 时若还没应用，连同这张空白编排一起关掉，不留下空清单。 */
  const openAiNew = () => {
    openCreate()
    setAiIdea(''); setAiDraft(null); setAiRec([]); setAiQuery(''); setAiChecked({})
    setAiApplyMode('replace')
    setAiForNew(true)
    setAiOpen(true)
  }

  const openTplManager = () => {
    const s = tplSubject || defaultSubject || subjects[0] || ''
    setTplScope(isAdmin ? 'global' : 'personal')
    setTplSubject(s)
    setTplStages((stageTpl[s] || stageSeedsFor(s)).map((x) => ({ ...x })))
    setTplOpen(true)
  }

  // 学科列表是异步加载的：若打开模板弹窗时还没拿到学科，等列表到达后再补默认值
  useEffect(() => {
    if (!tplOpen || tplSubject) return
    const s = defaultSubject || subjects[0]
    if (!s) return
    setTplSubject(s)
    setTplStages((stageTpl[s] || stageSeedsFor(s)).map((x) => ({ ...x })))
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [tplOpen, tplSubject, defaultSubject, subjects])

  const switchTplSubject = (s: string) => {
    setTplSubject(s)
    setTplStages((stageTpl[s] || stageSeedsFor(s)).map((x) => ({ ...x })))
  }

  const saveTpl = async () => {
    if (!tplStages.length) { message.warning(t('至少一个环节')); return }
    setTplBusy(true)
    try {
      await api.saveTemplate(tplSubject, tplStages, tplScope)
      setStageTpl((m) => ({ ...m, [tplSubject]: tplStages.map((x) => ({ ...x })) }))
      message.success('模板已保存（新建议程将按此预置）')
      setTplOpen(false)
    } catch (e: any) {
      const detail = e?.response?.data?.detail
      message.error(detail === '清单已被更新，请刷新后重试' ? t('清单已被更新，请刷新后重试') : (detail || t('保存失败')))
    } finally { setTplBusy(false) }
  }

  const resetTpl = async () => {
    setTplBusy(true)
    try {
      await api.deleteTemplate(tplSubject, tplScope)
      setStageTpl((m) => { const n = { ...m }; delete n[tplSubject]; return n })
      setTplStages(stageSeedsFor(tplSubject).map((x) => ({ ...x })))
      message.success('已恢复内置默认模板')
    } catch { message.error(t('恢复失败')) } finally { setTplBusy(false) }
  }

  const openEdit = async (id: string) => {
    try {
      const { list } = await api.getListDetail(id)
      const stageIdToIdx = new Map<number, number>()
      const stages: StageDraft[] = list.stages.map((s, i) => {
        stageIdToIdx.set(s.id, i)
        return { id: s.id, type: s.type, name: s.name, minutes: s.minutes, note: s.note }
      })
      setAiUndo(null)
      setEditor({
        id: list.id,
        version: Number((list as any).version || 0),
        subject: list.subject,
        title: list.title,
        note: list.note,
        scope: {
          target_scope: list.target_scope as ActivityScopeValue['target_scope'],
          target_grade: list.target_grade,
          target_class: list.target_class,
          target_users: list.target_users,
        },
        stages,
        target_minutes: Number((list as any).auto_minutes || 40),
        items: list.items.map((it) => ({
          id: it.id, stage_idx: stageIdToIdx.get(it.stage_id) ?? 0,
          resource_type: it.resource_type, resource_id: it.resource_id,
          payload: it.payload, title: it.title, instruction: it.instruction,
          minutes: it.minutes, required: it.required, done_kind: it.done_kind,
          done_rule: it.done_rule || defaultDoneRule(it.resource_type),
          checkpoint_count: it.checkpoint_count || 0,
        })),
        status: list.status as EditorState['status'],
      })
      setStageIdx(0)
    } catch {
      message.error('读取清单失败')
    }
  }

  /** 关闭编辑器：有未保存修改时二次确认，避免误点遮罩/Esc 丢整节课。 */
  const closeEditor = () => {
    if (!editor) return
    const dirty = !!editorBaselineRef.current && JSON.stringify(editor) !== editorBaselineRef.current
    if (!dirty) {
      editorBaselineRef.current = ''
      setEditor(null)
      return
    }
    modalApi.confirm({
      title: '有未保存的修改',
      content: '关闭后本次修改会丢失，确定关闭？',
      okText: '放弃修改',
      cancelText: '继续编辑',
      okButtonProps: { danger: true },
      onOk: () => {
        editorBaselineRef.current = ''
        setEditor(null)
      },
    })
  }

  /** 新建时换学科：按该学科模板重建环节（已有条目明确提示会清空环节归属） */
  const changeSubject = (subject: string) => {
    if (!editor) return
    if (editor.id) { setEditor({ ...editor, subject }); return }
    const tpl = stageTpl[subject]
    const seeds = tpl && tpl.length ? tpl.map((x) => ({ ...x })) : stageSeedsFor(subject)
    setEditor({
      ...editor, subject,
      stages: seeds.map((s) => ({ type: s.type, name: s.name, minutes: s.minutes })),
      items: [],
    })
    setStageIdx(0)
  }

  const curStage = editor?.stages[stageIdx]
  const stageItems = useMemo(
    () => (editor ? editor.items.map((it, idx) => ({ it, idx })).filter((x) => x.it.stage_idx === stageIdx) : []),
    [editor, stageIdx],
  )

  const patchItem = (idx: number, patch: Partial<ItemDraft>) => {
    if (!editor) return
    const items = editor.items.slice()
    items[idx] = { ...items[idx], ...patch }
    setEditor({ ...editor, items })
  }

  const moveItem = (idx: number, dir: -1 | 1) => {
    if (!editor) return
    const siblings = editor.items.map((it, i) => ({ it, i })).filter((x) => x.it.stage_idx === stageIdx)
    const pos = siblings.findIndex((x) => x.i === idx)
    const other = siblings[pos + dir]
    if (!other) return
    const items = editor.items.slice()
    const tmp = items[idx]
    items[idx] = items[other.i]
    items[other.i] = tmp
    setEditor({ ...editor, items })
    clearSel()
  }

  const toggleSel = (idx: number) => {
    setSelItems((prev) => { const n = new Set(prev); if (n.has(idx)) n.delete(idx); else n.add(idx); return n })
  }
  const clearSel = () => setSelItems(new Set())

  /** 本地删除的撤销 toast：只恢复编辑器状态，点「保存」后才落库。 */
  const showUndo = (text: string, restore: EditorState) => {
    const key = `lesson-undo-${Date.now()}`
    message.open({
      key,
      type: 'success',
      duration: 6,
      content: (
        <span style={{ display: 'inline-flex', alignItems: 'center', gap: 8 }}>
          {text}
          <Button size="small" type="link" style={{ padding: 0, height: 'auto' }}
            onClick={() => { message.destroy(key); setEditor(restore) }}>
            {t('撤销')}
          </Button>
        </span>
      ),
    })
  }

  /** 批量移到目标环节（追加到该环节末尾） */
  const moveItemsToStage = (idxs: number[], target: number) => {
    if (!editor || !idxs.length) return
    const set = new Set(idxs)
    const stay = editor.items.filter((_, i) => !set.has(i))
    const moving = editor.items.filter((_, i) => set.has(i)).map((it) => ({ ...it, stage_idx: target }))
    setEditor({ ...editor, items: [...stay, ...moving] })
    clearSel()
  }

  const setSelectedRequired = (required: boolean) => {
    if (!editor || !selItems.size) return
    setEditor({ ...editor, items: editor.items.map((it, i) => (selItems.has(i) ? { ...it, required: required ? 1 : 0 } : it)) })
    clearSel()
  }

  const deleteSelected = () => {
    if (!editor || !selItems.size) return
    const restore = cloneEditorState(editor)
    const n = selItems.size
    setEditor({ ...editor, items: editor.items.filter((_, i) => !selItems.has(i)) })
    clearSel()
    showUndo(t('已删除 {{n}} 个条目', { n }), restore)
  }

  const deleteItem = (idx: number) => {
    if (!editor) return
    const restore = cloneEditorState(editor)
    const name = editor.items[idx]?.title || t('该条目')
    setEditor({ ...editor, items: editor.items.filter((_, i) => i !== idx) })
    showUndo(t('已删除「{{name}}」', { name }), restore)
  }

  const reorderItem = (from: number, to: number) => {
    if (!editor || from === to) return
    const arr = editor.items.slice()
    // 拖到另一个环节的条目上时，跟随目标条目的环节
    const targetStage = arr[to].stage_idx
    const [moved] = arr.splice(from, 1)
    const item: ItemDraft = moved.stage_idx === targetStage ? moved : { ...moved, stage_idx: targetStage }
    arr.splice(to, 0, item)
    setEditor({ ...editor, items: arr })
    clearSel()
  }

  const openAudit = async () => {
    if (!editor?.id) return
    setAuditOpen(true); setAuditBusy(true)
    try { const { audit } = await api.getAudit(editor.id); setAuditRows(audit || []) }
    catch { setAuditRows([]); message.error(t('记录加载失败')) }
    finally { setAuditBusy(false) }
  }

  useEffect(() => { setSelItems(new Set()); setDragItemIdx(null) }, [editor?.id])

  const appendItem = (it: Omit<ItemDraft, 'stage_idx'>) => {
    if (!editor) return
    const rule = it.done_rule || defaultDoneRule(it.resource_type)
    const doneKind = rule.mode === 'confirm' ? 'manual' : rule.mode === 'none' ? 'none' : 'auto'
    setEditor({ ...editor, items: [...editor.items, { ...it, done_rule: rule, done_kind: doneKind, stage_idx: stageIdx }] })
  }

  const updateStage = (i: number, patch: Partial<StageDraft>) => {
    if (!editor) return
    const st = editor.stages.slice()
    st[i] = { ...st[i], ...patch }
    setEditor({ ...editor, stages: st })
  }

  const deleteStage = (i: number) => {
    if (!editor) return
    if (editor.stages.length <= 1) { message.warning('至少保留一个环节'); return }
    const restore = cloneEditorState(editor)
    const removed = editor.stages[i]
    const cnt = editor.items.filter((it) => it.stage_idx === i).length
    const st = editor.stages.filter((_, x) => x !== i)
    const items = editor.items.filter((it) => it.stage_idx !== i)
      .map((it) => ({ ...it, stage_idx: it.stage_idx > i ? it.stage_idx - 1 : it.stage_idx }))
    setEditor({ ...editor, stages: st, items })
    setStageIdx(Math.max(0, Math.min(stageIdx, st.length - 1)))
    clearSel()
    showUndo(cnt
      ? t('已删除环节「{{name}}」及 {{n}} 个条目', { name: removed?.name || '', n: cnt })
      : t('已删除环节「{{name}}」', { name: removed?.name || '' }), restore)
  }

  const moveStage = (from: number, to: number) => {
    if (!editor) return
    const st = editor.stages.slice()
    const [m] = st.splice(from, 1)
    st.splice(to, 0, m)
    const remap = (old: number) => old === from ? to
      : (from < to && old > from && old <= to ? old - 1
      : (to < from && old >= to && old < from ? old + 1 : old))
    const items = editor.items.map((it) => ({ ...it, stage_idx: remap(it.stage_idx) }))
    setEditor({ ...editor, stages: st, items })
    setStageIdx(remap(stageIdx))
  }

  const runAiDraft = async () => {
    if (!aiIdea.trim()) { message.warning('先写一句课题或想法'); return }
    const subject = editor?.subject || defaultSubject || subjects[0] || ''
    setAiBusy(true)
    try {
      const d = await api.aiDraft({ idea: aiIdea.trim(), subject, minutes: 40 })
      setAiDraft(d)
      setAiChecked(Object.fromEntries(d.items.map((x) => [x.title, true])))
    } catch (e: any) {
      message.error(e?.response?.data?.detail || 'AI 生成失败')
    } finally { setAiBusy(false) }
  }

  const applyAiDraft = async () => {
    if (!aiDraft) return
    const base: EditorState = editor ?? {
      subject: defaultSubject || subjects[0] || '',
      title: '', note: '', scope: emptyScope(), target_minutes: 40, stages: [], items: [], status: '',
    }
    const snapshot: EditorState | null = editor ? {
      ...editor,
      stages: editor.stages.map((x) => ({ ...x })),
      items: editor.items.map((x) => ({ ...x })),
    } : null

    const replace = aiApplyMode === 'replace' || !editor
    const stages: StageDraft[] = replace
      ? aiDraft.stages.map((x) => ({ type: x.type, name: x.name, minutes: x.minutes }))
      : base.stages.map((x) => ({ ...x }))
    const last = Math.max(0, stages.length - 1)
    // 合并：同名同类型环节复用，其余追加（stageIndexFor 里处理）
    const baseItems: ItemDraft[] = base.items.map((x) => (
      replace ? { ...x, stage_idx: Math.min(x.stage_idx, last) } : { ...x }
    ))

    const stageIndexFor = (aiIdx: number): number => {
      const s = aiDraft.stages[aiIdx]
      if (!s) return Math.max(0, stages.length - 1)
      if (aiApplyMode === 'replace') return Math.min(aiIdx, Math.max(0, stages.length - 1))
      const found = stages.findIndex((x) => x.name === s.name && x.type === s.type)
      if (found >= 0) return found
      stages.push({ type: s.type, name: s.name, minutes: s.minutes })
      return stages.length - 1
    }

    const norm = (v: string) => v.toLowerCase()
      .replace(/[\s_\-—·:：,，。.()（）【】\[\]《》"“”'’/]+/g, '')
    const relevant = (hint: string, title: string) => {
      const h = norm(hint)
      const t = norm(title)
      if (!h || !t) return false
      if (t.includes(h) || h.includes(t)) return true
      // 中文按 2 字滑窗算覆盖率，避免“手机”命中一篇讲手机的新闻就当成课件
      let hit = 0
      let total = 0
      for (let i = 0; i + 2 <= h.length; i += 2) {
        total += 1
        if (t.includes(h.slice(i, i + 2))) hit += 1
      }
      return total > 0 && hit / total >= 0.5
    }
    const items: ItemDraft[] = []
    let matched = 0
    let pending = 0
    for (const it of aiDraft.items) {
      if (!aiChecked[it.title]) continue
      const sidx = stageIndexFor(it.stage)
      let picked: PickItem | null = null
      if (it.hint) {
        try {
          const { items: rec } = await api.recommendResources({ q: it.hint, subject: base.subject, limit: 8 })
          picked = rec.find((r) => relevant(it.hint, r.title)) || null
        } catch { /* ignore */ }
      }
      if (picked) {
        items.push({ stage_idx: sidx, resource_type: picked.resource_type, resource_id: picked.resource_id,
          payload: {}, title: picked.title, instruction: it.instruction, minutes: it.minutes,
          required: it.required ? 1 : 0, done_kind: 'auto' })
        matched += 1
      } else {
        // 不静默降级成便签：留一个不可发布的“待选资源”占位，逼老师做一次明确选择
        items.push({ stage_idx: sidx, resource_type: 'pending', resource_id: '',
          payload: { hint: it.hint || '', ai_title: it.title }, title: it.title,
          instruction: it.instruction, minutes: it.minutes, required: it.required ? 1 : 0,
          done_kind: 'none', done_rule: { mode: 'none' } })
        pending += 1
      }
    }

    setEditor({ ...base, stages, items: [...baseItems, ...items],
      title: base.title || aiDraft.title, note: base.note || aiDraft.note })
    setAiUndo(snapshot)
    setStageIdx(0)
    setAiOpen(false)
    setAiForNew(false)
    message.success(`已应用（${aiApplyMode === 'merge' ? t('合并') : '替换'}）：${stages.length} 个环节、${items.length} 个条目；已匹配 ${matched} 项${pending ? `，${pending} 项待选资源` : ''}${snapshot ? '，可撤销' : ''}`)
  }

  const undoAiApply = () => {
    if (!aiUndo) return
    setEditor(aiUndo)
    setAiUndo(null)
    message.success(t('已撤销 AI 应用'))
  }

  const runAiInstruction = async () => {
    if (!itemEdit || !editor) return
    const title = String(itemEdit.title || '').trim()
    if (!title) { message.warning(t('先填写条目标题')); return }
    const rt = editor.items[itemEdit.idx]?.resource_type || ''
    setItemAiBusy(true)
    try {
      const { text } = await api.aiInstruction({ title, subject: editor.subject, resource_type: rt })
      if (text) setItemEdit({ ...itemEdit, instruction: text })
    } catch (e: any) {
      message.error(e?.response?.data?.detail || t('生成失败'))
    } finally { setItemAiBusy(false) }
  }

  const runAiRule = async () => {
    if (!itemEdit) return
    setRuleBusy(true)
    try {
      const r = await api.aiCompletionRule({
        resource_type: itemEdit.resource_type, resource_id: editor?.items[itemEdit.idx]?.resource_id,
        title: itemEdit.title, minutes: itemEdit.minutes, subject: editor?.subject,
      })
      setItemEdit({
        ...itemEdit, minutes: r.minutes, done_rule: r.rule,
        done_kind: r.mode === 'confirm' ? 'manual' : r.mode === 'none' ? 'none' : 'auto',
      })
      message.success(`${r.ai_used ? 'AI 已推荐' : '已按内容估算'}：${r.reason}`)
    } catch (e: any) {
      message.error(e?.response?.data?.detail || '推荐失败')
    } finally {
      setRuleBusy(false)
    }
  }

  const runGenCheckpoint = async () => {
    if (!itemEdit) return
    const iid = editor?.items[itemEdit.idx]?.id
    if (!iid) { message.warning('请先保存清单后再生成检测题'); return }
    setCheckpointBusy(true)
    try {
      const r = await api.generateCheckpoint(iid, 2)
      setItemEdit({ ...itemEdit, checkpoint_count: r.count })
      patchItem(itemEdit.idx, { checkpoint_count: r.count })
      message.success(`已生成 ${r.count} 道检测题`)
    } catch (e: any) {
      message.error(e?.response?.data?.detail || '生成检测题失败')
    } finally {
      setCheckpointBusy(false)
    }
  }

  const runReview = async () => {
    if (!editor) return
    setReviewBusy(true)
    try {
      const r = await api.reviewList({
        subject: editor.subject, title: editor.title, target_minutes: editor.target_minutes || 40,
        stages: editor.stages, items: editor.items,
      })
      setReviewData(r)
      setReviewOpen(true)
    } catch (e: any) {
      message.error(e?.response?.data?.detail || '体检失败')
    } finally {
      setReviewBusy(false)
    }
  }

  const runAiNote = async () => {
    if (!editor) return
    const idea = String(editor.title || aiIdea || '').trim()
    if (!idea) { message.warning('先填写清单标题，AI 才好据此写开场语'); return }
    setNoteBusy(true)
    try {
      const { note } = await api.aiNote({ idea, subject: editor.subject })
      if (note) setEditor({ ...editor, note })
    } catch (e: any) {
      message.error(e?.response?.data?.detail || t('生成失败'))
    } finally { setNoteBusy(false) }
  }

  const runAiNoteBody = async () => {
    if (!editor) return
    const idea = String(noteTitle || editor.title || aiIdea || '').trim()
    if (!idea) { message.warning('先填写便签标题或清单标题'); return }
    setNoteBusy(true)
    try {
      const { text } = await api.aiNoteBody({ idea, subject: editor.subject })
      if (text) {
        setNoteMd(text)
        if (!noteTitle.trim()) setNoteTitle('课堂便签')
      }
    } catch (e: any) {
      message.error(e?.response?.data?.detail || t('生成失败'))
    } finally { setNoteBusy(false) }
  }

  const searchAiRec = async (kw?: string) => {
    if (!editor) return
    const q = String(kw ?? aiQuery).trim()
    setAiRecBusy(true)
    try {
      const { items } = await api.recommendResources({ q, subject: editor.subject })
      setAiRec(items)
      if (!items.length) message.info('没有匹配资源，换个关键词试试')
    } catch { message.error('推荐失败') } finally { setAiRecBusy(false) }
  }

  const addPicked = (rows: PickItem[]) => {
    if (!editor || !rows.length) return
    const items = editor.items.slice()
    if (pendingReplaceIdx !== null && items[pendingReplaceIdx]?.resource_type === 'pending') {
      const first = rows[0]
      items[pendingReplaceIdx] = {
        ...items[pendingReplaceIdx],
        resource_type: first.resource_type,
        resource_id: first.resource_id,
        title: first.title,
        payload: {},
        done_kind: 'auto',
        done_rule: defaultDoneRule(first.resource_type),
      }
      rows.slice(1).forEach((r) => {
        items.push({
          stage_idx: items[pendingReplaceIdx].stage_idx, resource_type: r.resource_type,
          resource_id: r.resource_id, title: r.title, instruction: '', minutes: 0,
          required: 1, done_kind: 'auto',
        })
      })
      setPendingReplaceIdx(null)
      setEditor({ ...editor, items })
      message.success(`已替换为「${first.title}」${rows.length > 1 ? `，另加入 ${rows.length - 1} 个条目` : ''}`)
      return
    }
    rows.forEach((r) => {
      items.push({
        stage_idx: stageIdx, resource_type: r.resource_type, resource_id: r.resource_id,
        title: r.title, instruction: '', minutes: 0, required: 1, done_kind: 'auto',
      })
    })
    setEditor({ ...editor, items })
    message.success(`已加入 ${rows.length} 个条目`)
  }

  const loadKpCandidates = async (quiet = false) => {
    if (!kpNames.length) { if (!quiet) message.warning('先选知识点'); return }
    setKpLoading(true)
    try {
      const all: PickItem[] = []
      const seen = new Set<string>()
      for (const name of kpNames) {
        const { items } = await api.getKpCandidates({ kp_name: name })
        for (const it of items) {
          const k = `${it.resource_type}:${it.resource_id}`
          if (!seen.has(k)) { seen.add(k); all.push(it) }
        }
      }
      setKpCandidates(all)
      setKpChecked(Object.fromEntries(all.map((x) => [`${x.resource_type}:${x.resource_id}`, true])))
      if (!all.length && !quiet) message.info('这些知识点还没有绑定资源')
    } catch {
      if (!quiet) message.error('读取知识点资源失败')
    } finally { setKpLoading(false) }
  }

  // 选好知识点后自动检索（400ms 防抖）
  useEffect(() => {
    if (!kpOpen) return
    if (!kpNames.length) { setKpCandidates([]); setKpChecked({}); return }
    const id = window.setTimeout(() => { loadKpCandidates(true) }, 400)
    return () => window.clearTimeout(id)
    /* eslint-disable-next-line react-hooks/exhaustive-deps */
  }, [kpNames, kpOpen])

  const save = async (publish: boolean) => {
    if (!editor) return
    if (!editor.title.trim()) { message.warning('清单标题不能为空'); return }
    if (!editor.stages.length) { message.warning('至少需要一个环节'); return }
    if (publish && !editor.items.length) { message.warning('至少添加一个条目再发布'); return }
    const pendingCount = editor.items.filter((it) => it.resource_type === 'pending').length
    if (pendingCount && (publish || editor.status === 'active')) {
      message.warning(t('有 {{n}} 个待选资源未替换，请先选择资源或删除条目', { n: pendingCount }))
      return
    }
    const needQuestions = editor.items.filter((it) => {
      const rule = it.done_rule || defaultDoneRule(it.resource_type)
      return rule.require_checkpoint && Number(it.checkpoint_count || 0) <= 0
    })
    if (publish && needQuestions.length) {
      message.warning(t('有 {{n}} 个条目选择了检测题但尚未生成，请先生成或改回标准阅读', { n: needQuestions.length }))
      return
    }
    if (publish) {
      try {
        const rv = await api.reviewList({
          subject: editor.subject, title: editor.title, target_minutes: editor.target_minutes || 40,
          stages: editor.stages, items: editor.items,
        })
        const bad = rv.findings.filter((f) => f.level === 'bad')
        if (bad.length) {
          setReviewData(rv)
          setReviewOpen(true)
          message.warning(`体检发现 ${bad.length} 个严重问题，请先处理再发布`)
          return
        }
      } catch { /* 体检接口失败不阻塞保存，但保留发布按钮的其它校验 */ }
    }
    const payload: api.SaveListPayload = {
      version: editor.version,
      subject: editor.subject,
      title: editor.title.trim(),
      note: editor.note,
      course_id: 0,
      kp_ids: '',
      target_scope: editor.scope.target_scope,
      target_grade: editor.scope.target_grade,
      target_class: editor.scope.target_class,
      target_users: editor.scope.target_users,
      target_minutes: editor.target_minutes || 40,
      stages: editor.stages.map((s) => ({ id: s.id, type: s.type, name: s.name, minutes: s.minutes, note: s.note || '' })),
      items: editor.items.map((it) => ({
        ...it,
        stage_idx: Math.max(0, Math.min(it.stage_idx, editor.stages.length - 1)),
        done_rule: it.done_rule || defaultDoneRule(it.resource_type),
      })),
      publish,
    }
    try {
      await api.saveList(payload, editor.id)
      message.success(publish ? t('已发布 · 下一步点「开始上课」学生才可见') : t('已保存'))
      editorBaselineRef.current = ''
      setEditor(null)
      load()
    } catch (e: any) {
      message.error(e?.response?.data?.detail || t('保存失败'))
    }
  }

  const doStart = async (id: string) => {
    try {
      await api.startLive(id)
      message.success(t('已开始上课：学生端现在可以看到课堂清单'))
      load()
    } catch (e: any) {
      message.error(e?.response?.data?.detail || '开始上课失败')
    }
  }

  /** 重新开课前的选择：保留上次完成记录（默认）或先重置再开始。 */
  const openReopen = async (l: ManageList) => {
    setReopenTarget(l)
    setReopenMode('keep')
    setReopenConfirm(false)
    setReopenPreview(null)
    setReopenLoading(true)
    try { setReopenPreview(await previewReset('lesson', l.id)) }
    catch { setReopenPreview(null) }
    finally { setReopenLoading(false) }
  }

  const doReopen = async () => {
    if (!reopenTarget) return
    setReopenBusy(true)
    try {
      if (reopenMode === 'reset') {
        await resetActivity('lesson', reopenTarget.id, {
          force: true,
          notify_students: true,
          confirm_text: reopenPreview?.policy.confirmation_expected || reopenTarget.title,
        })
      }
      await api.startLive(reopenTarget.id)
      message.success(reopenMode === 'reset'
        ? t('已重置并开始上课')
        : t('已重新开课 · 上次完成记录已保留'))
      setReopenTarget(null)
      load()
    } catch (e: any) {
      const d = e?.response?.data?.detail
      message.error((d && typeof d === 'object' ? d.msg : d) || t('重新开课失败'))
    } finally {
      setReopenBusy(false)
    }
  }

  const openProgress = async (id: string) => {
    setProgressLoading(true)
    setProgress(null)
    setProgStudent(null)
    setProgKw(''); setProgStatus('all'); setProgGrade(undefined); setProgClass(undefined); setProgPage(1); setProgItem(undefined)
    try {
      setProgress(await api.getProgress(id))
    } catch { message.error('读取进度失败') } finally { setProgressLoading(false) }
  }

  // 首页卡片 / 外链带 ?open=<list_id> 进来时，直接弹出这张清单的完成进度
  const [searchParams] = useSearchParams()
  const openedOnceRef = useRef(false)
  useEffect(() => {
    const id = searchParams.get('open')
    if (!id || openedOnceRef.current) return
    openedOnceRef.current = true
    void openProgress(id)
  }, [searchParams])

  const editorSubject = editor?.subject
  const recommendTopic = useMemo(() => {
    const title = editor?.title || ''
    if (!title) return ''
    // 取最长的命中知识点：避免标题里同时含「技术」和「技术的性质」时选到短名
    return titleKps.filter((k) => title.includes(k.value))
      .sort((a, b) => b.value.length - a.value.length)[0]?.value || ''
  }, [editor?.title, titleKps])
  const titleKpOptions = useMemo(() => {
    const seen = new Set<string>()
    const out: { value: string; label: string }[] = []
    for (const o of titleKps) {
      if (editorSubject && o.subject && o.subject !== editorSubject) continue
      if (seen.has(o.value)) continue
      seen.add(o.value)
      out.push({ value: o.value, label: `${o.value}${o.subject ? ' · ' + o.subject : ''}` })
      if (out.length >= 60) break
    }
    return out
  }, [titleKps, editorSubject])

  const kpExisting = new Set((editor?.items || []).map((it) => `${it.resource_type}:${it.resource_id}`))
  const kpGroupsMap = new Map<string, PickItem[]>()
  kpCandidates.forEach((x) => {
    const arr = kpGroupsMap.get(x.resource_type) || []
    arr.push(x)
    kpGroupsMap.set(x.resource_type, arr)
  })
  const kpSelectedCount = kpCandidates.filter((x) => kpChecked[`${x.resource_type}:${x.resource_id}`]).length

  const refreshProgress = async (id: string) => {
    try {
      const p = await api.getProgress(id)
      setProgress(p)
      setProgStudent((prev) => (prev ? (p.students.find((x) => x.username === prev.username) || null) : null))
    } catch { /* 静默 */ }
  }

  useEffect(() => {
    if (!progress) return
    const timer = window.setInterval(() => { refreshProgress(progress.list_id) }, 30_000)
    return () => window.clearInterval(timer)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [progress?.list_id])

  /** 有效状态：历史遗留的 active+ended 视同「已结束」，与新逻辑的 closed 同一归类。 */
  const statusOf = (l: ManageList): 'draft' | 'prepared' | 'running' | 'ended' => {
    if (l.status === 'draft') return 'draft'
    if (l.status === 'closed' || l.live_status === 'ended') return 'ended'
    return l.live_status === 'running' ? 'running' : 'prepared'
  }

  // 首次加载后：若当前页签为空，自动切到第一个有内容的页签（不覆盖用户后续手动切换）
  useEffect(() => {
    if (loading || tabInitRef.current || !lists.length) return
    tabInitRef.current = true
    if (lists.some((l) => statusOf(l) === tab)) return
    const order: Array<typeof tab> = ['running', 'prepared', 'draft', 'ended']
    const first = order.find((k) => lists.some((l) => statusOf(l) === k))
    if (first) setTab(first)
  }, [loading, lists, tab])

  const filtered = useMemo(() => {
    const kw = kwFilter.trim().toLowerCase()
    const rows = lists.filter((l) => {
      if (statusOf(l) !== tab) return false
      if (subjectFilter && l.subject !== subjectFilter) return false
      if (kw && !(l.title.toLowerCase().includes(kw) || (l.note || '').toLowerCase().includes(kw))) return false
      return true
    })
    return rows
  }, [lists, tab, kwFilter, subjectFilter])
  const pageSize = 6
  const paged = filtered.slice((page - 1) * pageSize, page * pageSize)
  // 拖动排序：只在不过滤时开放（过滤后可见顺序 ≠ 全量顺序，拖了会错位）；
  // 一次重排整个 tab 的顺序再提交，避免只改当前页导致未拖动的行跳位。
  const dragEnabled = !kwFilter && !subjectFilter && tab !== 'running'
  const [dragListId, setDragListId] = useState<string | null>(null)
  const [dropListId, setDropListId] = useState<string | null>(null)
  const reorderByDrop = async (targetId: string) => {
    const src = dragListId
    setDragListId(null)
    setDropListId(null)
    if (!dragEnabled || !src || src === targetId) return
    const pageIds = paged.map((l) => l.id)
    const from = pageIds.indexOf(src)
    const to = pageIds.indexOf(targetId)
    if (from < 0 || to < 0) return
    const nextPage = [...pageIds]
    nextPage.splice(to, 0, nextPage.splice(from, 1)[0])
    const tabIds = lists.filter((l) => statusOf(l) === tab).map((l) => l.id)
    tabIds.splice((page - 1) * pageSize, nextPage.length, ...nextPage)
    // 乐观更新：只重排当前 tab；失败再回读服务端
    setLists((prev) => {
      const byId = new Map(prev.map((l) => [l.id, l]))
      const others = prev.filter((l) => l.status !== tab)
      const tabRows = tabIds.map((id) => byId.get(id)).filter((x): x is ManageList => !!x)
      return [...others, ...tabRows]
    })
    try {
      await api.reorderLists(tabIds)
    } catch (e: any) {
      message.error(e?.response?.data?.detail || t('排序保存失败'))
      load()
    }
  }
  useEffect(() => { setPage(1) }, [tab, kwFilter, subjectFilter])
  useEffect(() => { setProgPage(1) }, [progKw, progStatus, progGrade, progClass, progItem])
  useEffect(() => { setProgClass(undefined) }, [progGrade])
  const progFiltered = useMemo(() => {
    if (!progress) return []
    const kw = progKw.trim().toLowerCase()
    return progress.students.filter((s) => {
      if (progStatus === 'done' && !s.finished) return false
      if (progStatus === 'undone' && s.finished) return false
      if (progGrade && s.grade !== progGrade) return false
      if (progClass && s.class_name !== progClass) return false
      if (progItem && (s.done_items || []).includes(progItem)) return false
      if (kw && !`${s.name} ${s.username}`.toLowerCase().includes(kw)) return false
      return true
    })
  }, [progress, progKw, progStatus, progGrade, progClass, progItem])
  const progPageSize = 12
  const progPaged = progFiltered.slice((progPage - 1) * progPageSize, progPage * progPageSize)
  const progExpected = progFiltered.length
  const progFinished = progFiltered.filter((s) => s.finished).length
  const progStarted = progFiltered.filter((s) => s.started).length
  const progLearning = progFiltered.filter((s) => Object.keys(s.learning_items || {}).length > 0).length
  const progRewarded = progFiltered.filter((s) => s.rewarded).length
  const progGrades = useMemo(() => (
    progress ? Array.from(new Set(progress.students.map((s) => s.grade).filter(Boolean))) : []
  ), [progress])
  const progClasses = useMemo(() => {
    if (!progress) return []
    const rows = progGrade ? progress.students.filter((s) => s.grade === progGrade) : progress.students
    return Array.from(new Set(rows.map((s) => s.class_name).filter(Boolean)))
  }, [progress, progGrade])
  useEffect(() => {
    const maxPage = Math.max(1, Math.ceil(filtered.length / pageSize))
    if (page > maxPage) setPage(maxPage)
  }, [filtered.length, page])

  const scopeText = (l: ManageList) => (
    l.scope_text ? l.scope_text
    : l.target_scope === 'teacher_classes' ? '任教班级'
      : l.target_scope === 'all' ? '全体学生'
      : l.target_scope === 'grade' ? `${l.target_grade || ''}年级`
      : l.target_scope === 'class' ? `${l.target_grade || ''} ${l.target_class || ''}班`
      : '指定学生'
  )

  /** 卡片「⋯」菜单：低频操作集中，主操作只留一个。 */
  const moreMenu = (l: ManageList) => ({
    items: [
      { key: 'view', icon: menuIcon(<EyeOutlined />), label: t('学生视角') },
      { key: 'clone', icon: menuIcon(<CopyOutlined />), label: t('复用') },
      ...(statusOf(l) !== 'draft'
        ? [{ key: 'reset', icon: menuIcon(<UndoOutlined />), label: t('重置数据') }]
        : []),
      ...(statusOf(l) === 'prepared'
        ? [{ key: 'close', icon: menuIcon(<CloseOutlined />), label: t('归档') }]
        : []),
      { type: 'divider' as const },
      { key: 'delete', danger: true, icon: menuIcon(<DeleteOutlined />), label: t('删除') },
    ] as any[],
    onClick: async ({ key }: { key: string }) => {
      if (key === 'view') {
        window.open(`/lesson-list?open=${encodeURIComponent(l.id)}&preview=1`, '_blank', 'noopener')
      } else if (key === 'clone') {
        try { await api.cloneList(l.id); message.success(t('已克隆为草稿')); void load(true) }
        catch { message.error(t('克隆失败')) }
      } else if (key === 'reset') {
        setResetTarget(l)
      } else if (key === 'close') {
        modalApi.confirm({
          title: t('归档后学生端转入「已结束」，仍可在补学期内完成。确认？'),
          okText: t('归档'),
          onOk: async () => {
            try { await api.closeList(l.id); message.success(t('已归档')); void load(true) }
            catch { message.error(t('操作失败')) }
          },
        })
      } else if (key === 'delete') {
        modalApi.confirm({
          title: statusOf(l) === 'running' || statusOf(l) === 'prepared'
            ? t('删除进行中的清单？将立即从学生端移除且不可恢复。')
            : t('删除后不可恢复，确认？'),
          okText: t('删除'), okButtonProps: { danger: true },
          onOk: async () => {
            try { await api.deleteList(l.id); message.success(t('已删除')); void load(true) }
            catch (e: any) { message.error(e?.response?.data?.detail || t('删除失败')) }
          },
        })
      }
    },
  })

  return (
    <div>
      <PageHeader
        icon={<PushpinFilled />}
        title={t('课堂清单')}
        subtitle={t('草稿 → 发布 → 待上课 → 开始上课 → 已结束')}
        extra={(
          <>
            <Button icon={<ReloadOutlined />} onClick={() => { void load() }}>{t('刷新')}</Button>
            <Button icon={<SettingOutlined />} onClick={openTplManager}>{t('模板管理')}</Button>
            <Button icon={<RobotOutlined />} onClick={openAiNew}>{t('AI 生成')}</Button>
            <Button type="primary" icon={<PlusOutlined />} onClick={openCreate}>{t('新建课堂清单')}</Button>
          </>
        )}
      >
        <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap', alignItems: 'center' }}>
          <Input allowClear placeholder={t('搜索标题 / 开场语…')} style={{ width: 240 }}
            value={kwFilter} onChange={(e) => setKwFilter(e.target.value)} />
          <Select allowClear placeholder={t('全部学科')} style={{ width: 130 }}
            value={subjectFilter} onChange={setSubjectFilter}
            options={Array.from(new Set(lists.map((x) => x.subject).filter(Boolean))).map((s) => ({ label: s, value: s }))} />
          <span style={{ fontSize: 12, color: 'var(--text-secondary)', marginLeft: 'auto' }}>
            {tab === 'running' ? '正在授课 · ' : dragEnabled && filtered.length > 1 ? `${t('可拖动排序')} · ` : ''}
            {t('共 {{n}} 张', { n: filtered.length })}
          </span>
        </div>
      </PageHeader>

      <Card styles={{ body: { padding: '4px 20px 16px' } }}>
        {selectedIds.size > 0 && (
          <div style={{ display: 'flex', gap: 8, alignItems: 'center', margin: '6px 0', padding: '6px 10px',
            background: 'color-mix(in srgb, var(--primary-color) 6%, transparent)', borderRadius: 8, fontSize: 13 }}>
            <span>{t('已选 {{n}} 项', { n: selectedIds.size })}</span>
            {tab === 'prepared' && (
              <Button size="small" onClick={() => {
                const ids = Array.from(selectedIds)
                const affected = lists.filter((x) => selectedIds.has(x.id))
                  .reduce((n, x) => n + Number(x.student_count || 0), 0)
                modalApi.confirm({
                  title: t('批量归档？'),
                  content: t('将归档 {{n}} 张清单{{s}}，学生转入「已结束」（补学期内仍可查看/完成）。确认？', {
                    n: ids.length,
                    s: affected ? t('（影响约 {{n}} 名学生）', { n: affected }) : '',
                  }),
                  okText: t('归档'), okButtonProps: { danger: true },
                  onOk: async () => {
                    let n = 0
                    for (const id of ids) { try { await api.closeList(id); n++ } catch { /* 跳过 */ } }
                    message.success(t('已归档 {{n}} 项', { n }))
                    setSelectedIds(new Set()); load()
                  },
                })
              }}>{t('批量归档')}</Button>
            )}
            <Button size="small" danger onClick={() => { modalApi.confirm({
              title: t('批量删除清单？'),
              content: t('进行中的清单将立即从学生端移除并通知学生，且不可恢复。'),
              okText: t('删除'), okButtonProps: { danger: true },
              onOk: async () => {
                const ids = Array.from(selectedIds)
                let n = 0
                for (const id of ids) { try { await api.deleteList(id); n++ } catch { /* 跳过 */ } }
                message.success(t('已删除 {{n}} 项', { n }))
                setSelectedIds(new Set()); load()
              },
            }) }}>{t('批量删除')}</Button>
            <Button size="small" type="link" onClick={() => setSelectedIds(new Set())}>{t('清空选择')}</Button>
          </div>
        )}
        <Tabs
          activeKey={tab}
          onChange={(k) => { setTab(k as typeof tab); setSelectedIds(new Set()) }}
          items={[
            { key: 'running', label: <span title="学生正在上课">{t('授课中')} ({lists.filter((x) => statusOf(x) === 'running').length})</span> },
            { key: 'prepared', label: <span title="已发布，点「开始上课」后学生可见">{t('待上课')} ({lists.filter((x) => statusOf(x) === 'prepared').length})</span> },
            { key: 'draft', label: <span title="未发布，需先发布才能开始">{t('草稿')} ({lists.filter((x) => statusOf(x) === 'draft').length})</span> },
            { key: 'ended', label: <span title="学生可在补学期内继续完成">{t('已结束')} ({lists.filter((x) => statusOf(x) === 'ended').length})</span> },
          ]}
        />
        {!loading && filtered.length === 0 && <Empty description={kwFilter || subjectFilter ? t('没有符合条件的清单') : t('暂无课堂清单，点右上角「新建课堂清单」开始')} />}
        {paged.map((l) => (
          <Card
            key={l.id}
            size="small"
            draggable={dragEnabled}
            onDragStart={(e) => {
              setDragListId(l.id)
              e.dataTransfer.effectAllowed = 'move'
              e.dataTransfer.setData('text/plain', l.id)
            }}
            onDragEnd={() => { setDragListId(null); setDropListId(null) }}
            onDragOver={(e) => {
              if (!dragEnabled || !dragListId || dragListId === l.id) return
              e.preventDefault()
              if (dropListId !== l.id) setDropListId(l.id)
            }}
            onDragLeave={() => setDropListId((cur) => (cur === l.id ? null : cur))}
            onDrop={(e) => { e.preventDefault(); reorderByDrop(l.id) }}
            style={{
              marginBottom: 12,
              borderRadius: 12,
              cursor: dragEnabled ? 'grab' : undefined,
              opacity: dragListId === l.id ? 0.45 : 1,
              boxShadow: dropListId === l.id ? '0 0 0 2px var(--primary-color)' : undefined,
              borderLeft: `3px solid ${l.live_status === 'running' ? '#ff4d4f'
                : statusOf(l) === 'draft' ? '#faad14'
                : statusOf(l) === 'ended' ? '#d9d9d9' : 'var(--primary-color)'}`,
            }}
            styles={{ body: { padding: '12px 16px' } }}
          >
            <div style={{ display: 'flex', gap: 12, alignItems: 'flex-start', flexWrap: 'wrap' }}>
              {dragEnabled && (
                <span title={t('拖动排序')} aria-hidden style={{ cursor: 'grab', opacity: 0.35, marginTop: 3, fontSize: 13 }}>⠿</span>
              )}
              <Checkbox
                checked={selectedIds.has(l.id)}
                onChange={(e) => setSelectedIds((prev) => {
                  const n = new Set(prev)
                  if (e.target.checked) n.add(l.id); else n.delete(l.id)
                  return n
                })}
                style={{ marginTop: 4 }}
              />
              <div style={{ flex: '1 1 320px', minWidth: 260 }}>
                <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
                  {l.live_status === 'running' && (
                    <Tag color="error" style={{ marginInlineEnd: 0 }}><PlayCircleFilled /> {t('授课中')}</Tag>
                  )}
                  <span style={{ fontSize: 15, fontWeight: 600 }}>{l.title}</span>
                  {l.subject && <Tag style={{ marginInlineEnd: 0 }}>{l.subject}</Tag>}
                  <Tag color="default" style={{ marginInlineEnd: 0 }}>{scopeText(l)}</Tag>
                  {l.status === 'draft' && <Tag color="gold" style={{ marginInlineEnd: 0 }}>{t('草稿')}</Tag>}
                  {l.status === 'active' && !l.live_started_at && (
                    <Tag color="processing" style={{ marginInlineEnd: 0 }}>{t('待上课 · 学生不可见')}</Tag>
                  )}
                  {l.status === 'active' && l.live_status === 'ended' && (
                    <Tag color="default" style={{ marginInlineEnd: 0 }}>{t('已结束 · 可补学')}</Tag>
                  )}
                  {l.status === 'closed' && (
                    <Tag color="default" style={{ marginInlineEnd: 0 }}>{t('已结束')}</Tag>
                  )}
                </div>
                <div style={{ fontSize: 12, opacity: 0.5, marginTop: 4 }}>
                  {l.stage_count} 环节 · {l.item_count} 条目
                  {l.status === 'active' ? ` · 覆盖 ${l.student_count} 人` : ''}
                  {l.status === 'active' && l.finished_count != null && l.expected_count
                    ? ` · 完成 ${l.finished_count}/${l.expected_count}` : ''}
                  {' · '}{fmtTime(l.updated_at || l.created_at)}
                </div>
                {l.note && (
                  <div style={{ fontSize: 13, opacity: 0.72, marginTop: 6, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
                    💬 {l.note}
                  </div>
                )}
              </div>
              <Space size={4} wrap style={{ flex: 'none' }}>
                {l.status === 'draft' && (
                  <Button size="small" type="primary" onClick={async () => {
                    await openEdit(l.id)
                    setPublishOpen(true)
                  }}>{t('发布')}</Button>
                )}
                {statusOf(l) === 'ended' && (
                  <Button size="small" type="primary" icon={<PlayCircleFilled />}
                    onClick={() => void openReopen(l)}>{t('重新开课')}</Button>
                )}
                {statusOf(l) === 'running' && (
                  <Popconfirm title={t('结束本节授课？结束后自动归档到「已结束」，学生可在补学窗口内继续完成。')}
                    onConfirm={async () => {
                      try { await api.endLive(l.id); message.success(t('已结束授课，已归档')); void load(true) } catch { message.error(t('操作失败')) }
                    }}>
                    <Button size="small" danger icon={<CloseOutlined />}>{t('结束授课')}</Button>
                  </Popconfirm>
                )}
                {statusOf(l) === 'prepared' && (
                  <Button size="small" type="primary" icon={<PlayCircleFilled />}
                    onClick={() => void doStart(l.id)}>
                    {t('开始上课')}
                  </Button>
                )}
                {statusOf(l) !== 'ended' && (
                  <Button size="small" icon={<EditOutlined />} onClick={() => openEdit(l.id)}>{t('编辑')}</Button>
                )}
                {statusOf(l) !== 'draft' && (
                  <Button size="small" icon={<TeamOutlined />} onClick={() => openProgress(l.id)}>{t('进度')}</Button>
                )}
                <Dropdown trigger={['click']} menu={moreMenu(l)}>
                  <Button size="small" type="text" icon={<MoreOutlined />} aria-label="更多操作" />
                </Dropdown>
              </Space>
            </div>
          </Card>
        ))}

        {filtered.length > 0 && (
          <div style={{ display: 'flex', justifyContent: 'center', margin: '4px 0 16px' }}>
            <Pagination current={page} pageSize={pageSize} total={filtered.length}
              hideOnSinglePage={false} showSizeChanger={false} onChange={setPage} />
          </div>
        )}

      </Card>

      {/* ── 编排弹窗 ──
          原来用 1080px 抽屉，三栏在 1088~1366 宽屏下会被撑出、右侧「添加」卡被裁掉；
          改为居中弹窗：宽度随视口收放，三栏用 minmax(0,1fr) 保证中间栏可收缩，内容区内部滚动。 */}
      <Modal
        open={!!editor}
        onCancel={closeEditor}
        width={narrow ? 'calc(100vw - 16px)' : 'min(1240px, calc(100vw - 48px))'}
        centered
        title={editor?.id ? t('编辑课堂清单') : t('新建课堂清单')}
        styles={{
          body: {
            maxHeight: narrow ? 'calc(100vh - 190px)' : 'calc(100vh - 210px)',
            overflowY: 'auto',
            padding: '14px 24px 6px',
          },
        }}
        footer={editor && (
          <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
            <Space size={8}>
              {editor.id && <Button icon={<HistoryOutlined />} onClick={openAudit}>{t('记录')}</Button>}
              {aiUndo && <Button onClick={undoAiApply}>{t('撤销 AI')}</Button>}
            </Space>
            <span style={{ flex: 1 }} />
            <Space size={8}>
              <Button icon={<BulbOutlined />} loading={reviewBusy} onClick={runReview}>体检</Button>
              <Button icon={<RobotOutlined />} onClick={() => { setAiIdea(''); setAiDraft(null); setAiRec([]); setAiQuery(''); setAiForNew(false); setAiOpen(true) }}>{t('AI 生成')}</Button>
              <Button onClick={closeEditor}>{t('取消')}</Button>
              {editor.status === 'active' ? (
                <Button type="primary" onClick={() => save(false)}>{t('保存')}</Button>
              ) : (
                <>
                  <Button onClick={() => save(false)}>{t('存草稿')}</Button>
                  <Button type="primary" onClick={() => setPublishOpen(true)}>{t('发布')}</Button>
                </>
              )}
            </Space>
          </div>
        )}
      >
        {editor && (
          <div>
            <div style={{ display: 'flex', gap: 8, alignItems: 'center', marginBottom: 8 }}>
              <AutoComplete
                style={{ flex: 1 }}
                value={editor.title}
                options={titleKpOptions}
                placeholder={t('输入标题，或按学科从知识点下拉选择')}
                onChange={(v) => setEditor({ ...editor, title: String(v).slice(0, 60) })}
                onSelect={(v) => setEditor({ ...editor, title: String(v).slice(0, 60) })}
                allowClear
              />
              <Select style={{ width: 110 }} placeholder={t('学科')} value={editor.subject || undefined}
                options={subjects.map((s) => ({ label: s, value: s }))}
                onChange={changeSubject} />
            </div>
            <div style={{ position: 'relative', marginBottom: 8 }}>
              <Input.TextArea size="small" autoSize={{ minRows: 1, maxRows: 3 }} style={{ paddingRight: 96 }}
                placeholder={t('开场语（可选）：今天的目标是什么？')}
                value={editor.note} onChange={(e) => setEditor({ ...editor, note: e.target.value })} maxLength={2000} />
              <Button size="small" type="text" loading={noteBusy}
                style={{ position: 'absolute', right: 4, bottom: 3, opacity: 0.75 }}
                onClick={runAiNote}>✨ AI 生成</Button>
            </div>
            {(() => {
              const stageMin = editor.stages.reduce((n, s) => n + Number(s.minutes || 0), 0)
              const itemMin = editor.items.reduce((n, it) => n + Number(it.minutes || 0), 0)
              const targetMin = Number(editor.target_minutes || 40)
              const requiredCount = editor.items.filter((it) => Number(it.required) === 1).length
              const autoCount = editor.items.filter((it) => ['auto', 'read', 'media'].includes((it.done_rule || defaultDoneRule(it.resource_type)).mode)).length
              const pendingCount = editor.items.filter((it) => it.resource_type === 'pending').length
              const over = Math.max(stageMin, itemMin) > targetMin + 5
              return (
                <div style={{ display: 'flex', gap: 14, flexWrap: 'wrap', alignItems: 'center', fontSize: 12,
                  padding: '6px 10px', marginBottom: 10, borderRadius: 8, background: 'color-mix(in srgb, var(--primary-color) 5%, transparent)' }}>
                  <span>{editor.stages.length} 环节</span>
                  <span>{editor.items.length} 条目</span>
                  <span>必做 {requiredCount}</span>
                  <span>环节 {stageMin}′</span>
                  <span>条目 {itemMin}′</span>
                  <span style={{ color: over ? '#d48806' : undefined }}>
                    目标
                    <InputNumber size="small" min={10} max={180} value={targetMin}
                      onChange={(v) => setEditor({ ...editor, target_minutes: Number(v) || 40 })}
                      style={{ width: 58, margin: '0 4px' }} />
                    分钟{over ? '（偏长）' : ''}
                  </span>
                  <span>自动判定 {autoCount}</span>
                  {pendingCount > 0 && <span style={{ color: '#d48806' }}>待选资源 {pendingCount}</span>}
                </div>
              )
            })()}

            <div style={{ display: 'grid', gridTemplateColumns: narrow ? '1fr' : `${railWide ? 340 : 260}px minmax(0, 1fr)`, gap: 12, alignItems: 'start' }}>
              {/* 环节 */}
              {!narrow && (
              <Card
                size="small"
                title={(
                  <span style={{ display: 'flex', alignItems: 'center', gap: 6 }}>
                    环节
                    <Tooltip title={railWide ? t('收起环节栏') : t('展开环节栏（长名称显示更完整）')}>
                      <Button
                        size="small" type="text" icon={<ExpandAltOutlined />}
                        onClick={() => setRailWide((v) => {
                          const nv = !v
                          try { localStorage.setItem('lesson_rail_wide', nv ? '1' : '0') } catch { /* ignore */ }
                          return nv
                        })}
                      />
                    </Tooltip>
                  </span>
                )}
              >
                {editor.stages.map((s, i) => (
                  <div
                    key={i}
                    className="lesson-stage-row"
                    draggable
                    onDragStart={() => setDragIdx(i)}
                    onDragOver={(e) => e.preventDefault()}
                    onDrop={() => {
                      if (dragItemIdx !== null) {
                        const ids = selItems.has(dragItemIdx) ? Array.from(selItems) : [dragItemIdx]
                        moveItemsToStage(ids, i)
                        setDragItemIdx(null)
                        return
                      }
                      if (dragIdx !== null && dragIdx !== i) moveStage(dragIdx, i)
                      setDragIdx(null)
                    }}
                    onClick={() => setStageIdx(i)}
                    style={{
                      display: 'flex', flexDirection: 'column', alignItems: 'stretch', gap: 2,
                      padding: '4px 4px', marginBottom: 4,
                      border: `1px solid ${i === stageIdx ? 'var(--primary-color)' : 'var(--border-color, #f0f0f0)'}`,
                      borderRadius: 8, cursor: 'pointer',
                      background: i === stageIdx
                        ? 'color-mix(in srgb, var(--primary-color) 8%, transparent)'
                        : 'var(--bg-container, #fff)',
                      opacity: dragIdx === i ? 0.4 : 1,
                    }}
                  >
                    <div style={{ display: 'flex', alignItems: 'center', gap: 2, minWidth: 0 }}>
                      <span title="拖拽排序" style={{ cursor: 'grab', opacity: 0.35, fontSize: 12 }}>⠿</span>
                      <span style={{ fontSize: 13 }}>{STAGE_TYPE_META[s.type]?.emoji || '🧩'}</span>
                      <Tooltip title={s.name} mouseEnterDelay={0.4}>
                        <Input
                          size="small" variant="borderless" value={s.name}
                          onClick={(e) => e.stopPropagation()}
                          onChange={(e) => updateStage(i, { name: e.target.value })}
                          style={{ flex: 1, minWidth: 0, padding: 0, fontSize: 13 }}
                        />
                      </Tooltip>
                      <Button
                        className="lesson-stage-del"
                        size="small" type="text" danger icon={<DeleteOutlined />}
                        aria-label={t('删除环节')}
                        onClick={(e) => {
                          e.stopPropagation()
                          const cnt = editor.items.filter((it) => it.stage_idx === i).length
                          modalApi.confirm({
                            title: t('删除环节「{{name}}」？', { name: s.name }),
                            content: t('该环节下的 {{n}} 个条目会一起删除，6 秒内可撤销。', { n: cnt }),
                            okText: t('删除'), okButtonProps: { danger: true },
                            onOk: () => deleteStage(i),
                          })
                        }}
                      />
                    </div>
                    <div style={{ display: 'flex', alignItems: 'center', gap: 6, paddingLeft: 18, fontSize: 11, opacity: 0.62 }}>
                      <span>{editor.items.filter((it) => it.stage_idx === i).length} 项</span>
                      <span style={{ marginLeft: 'auto' }}>预计</span>
                      <InputNumber size="small" min={0} max={180} value={s.minutes}
                        onClick={(e) => e.stopPropagation()}
                        onChange={(v) => updateStage(i, { minutes: Number(v) || 0 })}
                        style={{ width: 52 }} />
                      <span>分钟</span>
                    </div>
                  </div>
                ))}
                <Button block size="small" type="dashed" icon={<PlusOutlined />} onClick={() => setStageAdd({ type: 'custom', name: '', minutes: 5 })}>
                  加环节
                </Button>
              </Card>
              )}

              {/* 当前环节条目 */}
              <Card
                size="small"
                title={curStage ? `${STAGE_TYPE_META[curStage.type]?.emoji || '🧩'} ${curStage.name} · 条目（${stageItems.length}）` : t('条目')}
                extra={curStage && (
                  <Space size={4}>
                    <Button size="small" type="text" icon={<ArrowUpOutlined />} onClick={() => {
                      if (stageIdx > 0) { const st = editor.stages.slice(); [st[stageIdx - 1], st[stageIdx]] = [st[stageIdx], st[stageIdx - 1]]; setEditor({ ...editor, stages: st }); setStageIdx(stageIdx - 1) }
                    }} />
                    <Button size="small" type="text" icon={<ArrowDownOutlined />} onClick={() => {
                      if (stageIdx < editor.stages.length - 1) { const st = editor.stages.slice(); [st[stageIdx + 1], st[stageIdx]] = [st[stageIdx], st[stageIdx + 1]]; setEditor({ ...editor, stages: st }); setStageIdx(stageIdx + 1) }
                    }} />
                    <Popconfirm title="删除该环节及其条目？" onConfirm={() => deleteStage(stageIdx)}>
                      <Button size="small" type="text" danger icon={<DeleteOutlined />} />
                    </Popconfirm>
                  </Space>
                )}
              >
                {narrow && (
                  <div style={{ display: 'flex', gap: 8, marginBottom: 8 }}>
                    <Select size="small" style={{ flex: 1 }} value={stageIdx} onChange={setStageIdx}
                      options={editor.stages.map((st, i) => ({
                        label: `${STAGE_TYPE_META[st.type]?.emoji || '🧩'} ${st.name}`, value: i,
                      }))} />
                    <Button size="small" icon={<PlusOutlined />} onClick={() => setStageAdd({ type: 'custom', name: '', minutes: 5 })}>
                      {t('加环节')}
                    </Button>
                  </div>
                )}
                {selItems.size > 0 && (
                  <div style={{
                    display: 'flex', gap: 8, alignItems: 'center', flexWrap: 'wrap', marginBottom: 8, padding: '6px 8px',
                    background: 'color-mix(in srgb, var(--primary-color) 8%, transparent)', borderRadius: 8, fontSize: 12,
                  }}>
                    <span>{t('已选 {{n}} 项', { n: selItems.size })}</span>
                    <Select size="small" style={{ width: 160 }} key={selItems.size} placeholder={t('移到环节…')}
                      options={editor.stages.map((st, i) => ({
                        label: `${STAGE_TYPE_META[st.type]?.emoji || '🧩'} ${st.name}`, value: i,
                      }))}
                      onChange={(v) => moveItemsToStage(Array.from(selItems), Number(v))} />
                    <Button size="small" onClick={() => setSelectedRequired(true)}>{t('设为必做')}</Button>
                    <Button size="small" onClick={() => setSelectedRequired(false)}>{t('设为选做')}</Button>
                    <Button size="small" danger onClick={deleteSelected}>{t('删除')}</Button>
                    <Button size="small" type="link" onClick={clearSel}>{t('清空选择')}</Button>
                  </div>
                )}
                {stageItems.length === 0 && (
                  <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="这个环节还没有条目">
                    <Button type="primary" size="small" onClick={() => setPickOpen(true)}>{t('从资源库添加')}</Button>
                  </Empty>
                )}
                {stageItems.map(({ it, idx }) => (
                  <div key={idx}
                    draggable
                    onDragStart={(e) => { setDragItemIdx(idx); e.dataTransfer.effectAllowed = 'move'; e.dataTransfer.setData('text/plain', String(idx)) }}
                    onDragEnd={() => setDragItemIdx(null)}
                    onDragOver={(e) => e.preventDefault()}
                    onDrop={(e) => {
                      e.preventDefault()
                      if (dragItemIdx !== null && dragItemIdx !== idx) reorderItem(dragItemIdx, idx)
                      setDragItemIdx(null)
                    }}
                    style={{
                      display: 'flex', alignItems: 'center', gap: 6, padding: '7px 8px', borderRadius: 8, marginBottom: 6,
                      border: `1px solid ${selItems.has(idx) ? 'var(--primary-color)' : 'var(--border-color, #f0f0f0)'}`,
                      background: selItems.has(idx) ? 'color-mix(in srgb, var(--primary-color) 7%, transparent)' : undefined,
                      opacity: dragItemIdx === idx ? 0.4 : 1,
                    }}>
                    <Checkbox checked={selItems.has(idx)} onChange={() => toggleSel(idx)} />
                    <span style={{ width: 22, display: 'inline-flex', justifyContent: 'center', opacity: 0.72, flex: 'none' }}>
                      {itemIcon(it.resource_type)}
                    </span>
                    <div style={{ flex: 1, minWidth: 0 }}>
                      <div style={{ fontSize: 13, whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis' }}>
                        {it.title || `（${KP_TYPE_LABELS[it.resource_type] || it.resource_type}）`}
                        {it.resource_type === 'pending' && <Tag color="warning" style={{ marginLeft: 6 }}>{t('待选资源')}</Tag>}
                        {!it.required && <Tag style={{ marginLeft: 6 }}>选做</Tag>}
                      </div>
                      <div style={{ fontSize: 12, opacity: 0.55, whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis' }}>
                        {it.instruction || '未填写学习要求'}{it.minutes ? ` · ${it.minutes}′` : ''}
                        <span style={{ marginLeft: 8, color: 'var(--primary-color)' }}>{ruleText(it.resource_type, it.done_rule, it.minutes)}</span>
                      </div>
                    </div>
                    <Button size="small" type="text" icon={<ArrowUpOutlined />} onClick={() => moveItem(idx, -1)} />
                    <Button size="small" type="text" icon={<ArrowDownOutlined />} onClick={() => moveItem(idx, 1)} />
                    {it.resource_type === 'pending' && (
                      <Button size="small" type="link" onClick={() => { setPendingReplaceIdx(idx); setPickOpen(true) }}>
                        {t('选择资源')}
                      </Button>
                    )}
                    <Button size="small" type="text" icon={<SettingOutlined />} onClick={() => setItemEdit({
                      idx, resource_type: it.resource_type, title: it.title, instruction: it.instruction,
                      minutes: it.minutes, required: !!it.required, done_kind: it.done_kind,
                      done_rule: it.done_rule || defaultDoneRule(it.resource_type),
                      checkpoint_count: it.checkpoint_count || 0,
                    })} />
                    <Button size="small" type="text" danger icon={<DeleteOutlined />} onClick={() => deleteItem(idx)} />
                  </div>
                ))}
                <Dropdown
                  trigger={['click']}
                  menu={{
                    items: [
                      { key: 'rec', icon: menuIcon(<StarOutlined />), label: t('资源推荐') },
                      { type: 'divider' },
                      { key: 'kpai', icon: menuIcon(<BulbOutlined />), label: t('知识点工具') },
                      { key: 'ai', icon: menuIcon(<RobotOutlined />), label: t('AI生成资源') },
                      { type: 'divider' },
                      { key: 'pick', icon: menuIcon(<SearchOutlined />), label: t('资源库检索') },
                      { key: 'kp', icon: menuIcon(<RobotOutlined />), label: t('知识点导入') },
                      { type: 'divider' },
                      { key: 'link', icon: menuIcon(<LinkOutlined />), label: t('粘贴链接') },
                      { key: 'note', icon: menuIcon(<EditOutlined />), label: t('新建便签') },
                    ],
                    onClick: ({ key }) => {
                      if (key === 'rec') setRecOpen(true)
                      else if (key === 'kpai') setKpAiOpen(true)
                      else if (key === 'ai') setGenOpen(true)
                      else if (key === 'pick') setPickOpen(true)
                      else if (key === 'kp') { setKpNames([]); setKpCandidates([]); setKpOpen(true) }
                      else if (key === 'link') { setLinkUrl(''); setLinkTitle(''); setLinkOpen(true) }
                      else if (key === 'note') { setNoteTitle(''); setNoteMd(''); setNoteOpen(true) }
                    },
                  }}
                >
                  <Button block size="small" type="dashed" icon={<PlusOutlined />}>
                    {t('添加条目（资源库 / 知识点 / 链接 / 便签）')} <DownOutlined style={{ fontSize: 10 }} />
                  </Button>
                </Dropdown>
                <div style={{ marginTop: 6, fontSize: 12, opacity: 0.5 }}>
                  提示：条目可跨环节移动；同一资源可多次使用但各自计数。
                </div>
              </Card>
            </div>
          </div>
        )}
      </Modal>

      {/* 资源选择器 */}
      <ResourcePickerModal
        open={pickOpen}
        onClose={() => { setPickOpen(false); setPendingReplaceIdx(null) }}
        onAdd={addPicked}
        onCreateLocal={(kind) => {
          setPickOpen(false)
          if (kind === 'link') { setLinkUrl(''); setLinkTitle(''); setLinkOpen(true) }
          else { setNoteTitle(''); setNoteMd(''); setNoteOpen(true) }
        }}
      />

      {/* 知识点导入 */}
      <Modal open={kpOpen} title="从知识点导入" width={720} onCancel={() => setKpOpen(false)}
        footer={[
          <span key="sum" style={{ marginRight: 'auto', fontSize: 12, opacity: 0.55 }}>
            共 {kpCandidates.length} 条 · 已选 {kpSelectedCount}
            {curStage ? ` · 导入到「${curStage.name}」` : ''}
          </span>,
          <Button key="cancel" onClick={() => setKpOpen(false)}>{t('取消')}</Button>,
          <Button key="load" loading={kpLoading} onClick={() => loadKpCandidates(false)}>重新查找</Button>,
          <Button key="ok" type="primary" disabled={!kpSelectedCount} onClick={() => {
            const rows = kpCandidates.filter((x) => kpChecked[`${x.resource_type}:${x.resource_id}`])
              .filter((x) => !kpExisting.has(`${x.resource_type}:${x.resource_id}`))
            if (!rows.length) { message.info('所选资源都已在清单中'); return }
            addPicked(rows)
            setKpOpen(false)
          }}>导入所选</Button>,
        ]}>
        <div style={{ marginBottom: 8 }}>
          <KnowledgePointSelect subject={editor?.subject} value={kpNames}
            onChange={(v) => setKpNames(Array.isArray(v) ? v : [v])}
            style={{ width: '100%' }} />
        </div>
        <div style={{ display: 'flex', alignItems: 'center', gap: 8, marginBottom: 6 }}>
          <span style={{ fontSize: 12, opacity: 0.5 }}>选择知识点后自动检索其绑定资源</span>
          <span style={{ marginLeft: 'auto' }} />
          <Button size="small" type="link" onClick={() => {
            const next: Record<string, boolean> = {}
            kpCandidates.forEach((x) => {
              const k = `${x.resource_type}:${x.resource_id}`
              if (!kpExisting.has(k)) next[k] = true
            })
            setKpChecked(next)
          }}>全选</Button>
          <Button size="small" type="link" onClick={() => setKpChecked({})}>清空</Button>
        </div>
        <div style={{ maxHeight: 340, overflow: 'auto' }}>
          {Array.from(kpGroupsMap.entries()).map(([type, rows]) => (
            <div key={type}>
              <div style={{ fontSize: 12, fontWeight: 600, opacity: 0.6, margin: '8px 0 4px' }}>
                {KP_TYPE_LABELS[type] || type}（{rows.length}）
              </div>
              {rows.map((x) => {
                const k = `${x.resource_type}:${x.resource_id}`
                const exists = kpExisting.has(k)
                return (
                  <div key={k} style={{ display: 'flex', gap: 8, alignItems: 'center', padding: '5px 2px', borderBottom: '1px solid var(--border-color, #f0f0f0)', opacity: exists ? 0.55 : 1 }}>
                    <Checkbox disabled={exists} checked={!!kpChecked[k]}
                      onChange={(e) => setKpChecked({ ...kpChecked, [k]: e.target.checked })} />
                    <span style={{ flex: 1, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>{x.title}</span>
                    {exists && <Tag color="default" style={{ marginInlineEnd: 0 }}>已在清单</Tag>}
                    {x.subkind && KP_SUB_LABELS[x.subkind] && (
                      <Tag color="default" style={{ marginInlineEnd: 0 }}>{KP_SUB_LABELS[x.subkind]}</Tag>
                    )}
                    <Tag style={{ marginInlineEnd: 0 }}>{KP_TYPE_LABELS[x.resource_type] || x.resource_type}</Tag>
                  </div>
                )
              })}
            </div>
          ))}
          {!kpCandidates.length && !kpLoading && (
            <div style={{ fontSize: 12, opacity: 0.5, padding: '10px 2px' }}>
              选好知识点后自动检索；没有结果说明该知识点暂未绑定资源。
            </div>
          )}
        </div>
      </Modal>

      {/* 链接 */}
      <Modal open={linkOpen} title={t('粘贴链接')} onCancel={() => setLinkOpen(false)} onOk={() => {
        const url = linkUrl.trim()
        if (!/^https?:\/\//i.test(url)) { message.warning('只支持 http/https 链接'); return }
        appendItem({ resource_type: 'link', resource_id: '', payload: { url }, title: linkTitle.trim() || url, instruction: '', minutes: 0, required: 1, done_kind: 'auto' })
        setLinkOpen(false)
      }}>
        <Input placeholder={t('https://…（站内/站外均可）')} value={linkUrl} onChange={(e) => setLinkUrl(e.target.value)} style={{ marginBottom: 8 }} />
        <Input placeholder={t('显示名称（可选）')} value={linkTitle} onChange={(e) => setLinkTitle(e.target.value)} />
      </Modal>

      {/* 便签 */}
      <Modal open={noteOpen} title={t('新建便签')} onCancel={() => setNoteOpen(false)} okText={t('添加')} onOk={() => {
        if (!noteMd.trim()) { message.warning('便签内容不能为空'); return }
        appendItem({ resource_type: 'note', resource_id: '', payload: { md: noteMd }, title: noteTitle.trim() || '课堂便签', instruction: '', minutes: 0, required: 1, done_kind: 'manual' })
        setNoteOpen(false)
      }}>
        <div style={{ display: 'flex', gap: 8, marginBottom: 8 }}>
          <Input placeholder={t('标题（可选）')} value={noteTitle} onChange={(e) => setNoteTitle(e.target.value)} style={{ flex: 1 }} />
          <Button loading={noteBusy} onClick={runAiNoteBody}>✨ AI 生成</Button>
        </div>
        <Input.TextArea rows={6} placeholder={t('便签内容：课堂指令、背诵范围、板书要点…')} value={noteMd} onChange={(e) => setNoteMd(e.target.value)} />
      </Modal>


      {/* 条目设置 */}
      <Modal open={!!itemEdit} title="条目设置" onCancel={() => setItemEdit(null)} onOk={() => {
        if (!itemEdit) return
        const mode = itemEdit.done_rule.mode
        patchItem(itemEdit.idx, {
          title: itemEdit.title, instruction: itemEdit.instruction,
          minutes: itemEdit.minutes, required: itemEdit.required ? 1 : 0,
          done_kind: mode === 'confirm' ? 'manual' : mode === 'none' ? 'none' : 'auto',
          done_rule: itemEdit.done_rule,
        })
        setItemEdit(null)
      }}>
        {itemEdit && (() => {
          const rt = itemEdit.resource_type
          const rule = itemEdit.done_rule
          const options = rt === 'html'
            ? [
                { label: '深度学习（阅读达标 + 检测题）', value: 'read_check' },
                { label: '标准阅读（有效时长 + 阅读深度）', value: 'read' },
                { label: '媒体听完/看完 80%', value: 'media' },
                { label: '学生自己确认', value: 'confirm' },
              ]
            : rt === 'link'
              ? [{ label: '打开后学生确认（外部页面无法验证）', value: 'confirm' }]
              : rt === 'note'
                ? [{ label: '阅读后学生确认', value: 'confirm' }]
                : rt === 'download'
                  ? [{ label: '打开/下载后学生确认', value: 'confirm' }]
                  : [
                      { label: '系统自动判定', value: 'auto' },
                      { label: '学生自查', value: 'confirm' },
                      { label: '仅展示，不计完成', value: 'none' },
                    ]
          const currentMode = rule.mode === 'read' && rule.require_checkpoint ? 'read_check' : rule.mode
          const setMode = (mode: string) => setItemEdit({
            ...itemEdit,
            done_rule: mode === 'read_check'
              ? { ...defaultDoneRule(rt), ...rule, mode: 'read', require_checkpoint: true }
              : { ...defaultDoneRule(rt), ...rule, mode: mode as DoneRule['mode'], require_checkpoint: false, checkpoint_gate: 'attempt' },
          })
          return (
            <Space orientation="vertical" style={{ width: '100%' }}>
              <Input value={itemEdit.title} onChange={(e) => setItemEdit({ ...itemEdit, title: e.target.value })} placeholder="条目标题" />
              <Input.TextArea rows={2} value={itemEdit.instruction} onChange={(e) => setItemEdit({ ...itemEdit, instruction: e.target.value })} placeholder="一句要求：做到什么程度" />
              <div style={{ display: 'flex', justifyContent: 'flex-end', marginTop: -4 }}>
                <Button size="small" type="link" loading={itemAiBusy} onClick={runAiInstruction}>✨ {t('AI 生成')}</Button>
              </div>
              <div style={{ display: 'flex', gap: 8, alignItems: 'center' }}>
                <span>预计用时</span>
                <InputNumber min={0} max={180} value={itemEdit.minutes} onChange={(v) => setItemEdit({ ...itemEdit, minutes: Number(v) || 0 })} />
                <span>{t('分钟')}</span>
                <Checkbox checked={itemEdit.required} onChange={(e) => setItemEdit({ ...itemEdit, required: e.target.checked })}>必做</Checkbox>
              </div>
              <div style={{ display: 'flex', gap: 8, alignItems: 'center', flexWrap: 'wrap' }}>
                <span>完成标准</span>
                <Select style={{ flex: 1, minWidth: 220 }} value={currentMode} onChange={setMode} options={options} />
                <Button size="small" type="link" loading={ruleBusy} onClick={runAiRule}>✨ 智能推荐</Button>
              </div>
              {rule.mode === 'read' && (
                <div style={{ display: 'flex', gap: 8, alignItems: 'center', flexWrap: 'wrap', fontSize: 12 }}>
                  <span>至少有效阅读</span>
                  <InputNumber min={0} max={3600} value={Number(rule.min_seconds || 0)}
                    onChange={(v) => setItemEdit({ ...itemEdit, done_rule: { ...rule, min_seconds: Number(v) || 0 } })} />
                  <span>秒</span>
                  <span style={{ marginLeft: 8 }}>阅读深度</span>
                  <InputNumber min={0} max={100} value={Number(rule.min_scroll_pct ?? 80)}
                    onChange={(v) => setItemEdit({ ...itemEdit, done_rule: { ...rule, min_scroll_pct: Number(v) || 0 } })} />
                  <span>%</span>
                  <Checkbox checked={!!rule.respect_minutes}
                    onChange={(e) => setItemEdit({ ...itemEdit, done_rule: { ...rule, respect_minutes: e.target.checked } })}>
                    按“预计用时”自动提高下限
                  </Checkbox>
                </div>
              )}
              {rule.mode === 'read' && rule.require_checkpoint && (
                <div style={{ display: 'flex', gap: 8, alignItems: 'center', fontSize: 12, flexWrap: 'wrap' }}>
                  <span>检测题：</span>
                  <span style={{ color: itemEdit.checkpoint_count ? '#52c41a' : '#d48806' }}>
                    {itemEdit.checkpoint_count ? `已生成 ${itemEdit.checkpoint_count} 道` : '尚未生成（未生成时按普通阅读判定）'}
                  </span>
                  <Button size="small" loading={checkpointBusy} onClick={runGenCheckpoint}>
                    {itemEdit.checkpoint_count ? '重新生成' : 'AI 生成 2 道'}
                  </Button>
                  <Checkbox checked={rule.checkpoint_gate === 'pass'}
                    onChange={(e) => setItemEdit({ ...itemEdit, done_rule: { ...rule, checkpoint_gate: e.target.checked ? 'pass' : 'attempt' } })}>
                    答对才算完成（默认关闭，提交即完成）
                  </Checkbox>
                </div>
              )}
              {rule.mode === 'media' && (
                <div style={{ display: 'flex', gap: 8, alignItems: 'center', fontSize: 12 }}>
                  <span>媒体播放达到</span>
                  <InputNumber min={0} max={100} value={Number(rule.media_pct ?? 80)}
                    onChange={(v) => setItemEdit({ ...itemEdit, done_rule: { ...rule, media_pct: Number(v) || 0 } })} />
                  <span>% 算完成</span>
                </div>
              )}
              <div style={{ fontSize: 12, opacity: 0.55, lineHeight: 1.7 }}>
                当前规则：{ruleText(rt, rule, itemEdit.minutes)}
                {rt === 'html' && rule.mode === 'read' && '。系统只累计页面可见时的有效时长；关闭页面不算完成。'}
                {rt === 'link' && '。外部页面无法被系统验证，学生打开后需自己点“我已完成”。'}
              </div>
            </Space>
          )
        })()}
      </Modal>

      {/* 环节设置 */}
      <Modal
        open={!!stageAdd}
        title={t('新增环节')}
        okText={t('确定')} cancelText={t('取消')}
        onCancel={() => setStageAdd(null)}
        onOk={() => {
          if (!stageAdd) return
          if (!stageAdd.name.trim()) { message.warning(t('环节名称不能为空')); return }
          if (editor) {
            const st = editor.stages.slice()
            st.push({ ...stageAdd, name: stageAdd.name.trim() })
            setEditor({ ...editor, stages: st })
            setStageIdx(st.length - 1)
          }
          setStageAdd(null)
        }}>
        {stageAdd && (
          <Space orientation="vertical" style={{ width: '100%' }}>
            <Select style={{ width: '100%' }} value={stageAdd.type}
              onChange={(v) => {
                const meta = STAGE_TYPE_META[v as StageType]
                setStageAdd({ ...stageAdd, type: v as StageType, name: stageAdd.name || meta?.label || '' })
              }}
              options={(Object.keys(STAGE_TYPE_META) as StageType[]).map((k) => ({ label: `${STAGE_TYPE_META[k].emoji} ${STAGE_TYPE_META[k].label}`, value: k }))} />
            <Input placeholder={t('环节名称')} value={stageAdd.name} onChange={(e) => setStageAdd({ ...stageAdd, name: e.target.value })} />
            <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
              <span>预计用时</span>
              <InputNumber min={0} max={180} value={stageAdd.minutes}
                onChange={(v) => setStageAdd({ ...stageAdd, minutes: Number(v) || 0 })} />
              <span>分钟</span>
            </div>
          </Space>
        )}
      </Modal>

      {/* 发布确认：目标范围在这里选，编辑器保持紧凑 */}
      <Modal
        open={publishOpen}
        title={t('发布课堂清单')}
        okText={t('确认发布')}
        onCancel={() => setPublishOpen(false)}
        onOk={async () => { setPublishOpen(false); await save(true) }}
      >
        <div style={{ fontSize: 13, opacity: 0.65, marginBottom: 10 }}>
          {t('发布后进入「待开课」；点「开始上课」后，目标范围内的学生才会看到并收到通知。')}
        </div>
        {editor && (
          <ActivityScopeSelector
            value={editor.scope}
            onChange={(v) => setEditor({ ...editor, scope: v })}
            showAllOption={isAdmin}
          />
        )}
      </Modal>

      {/* 重新开课：明确保留/重置两条路 */}
      <Modal
        open={!!reopenTarget}
        title={t('重新开课')}
        okText={reopenMode === 'reset' ? t('重置并开始上课') : t('保留记录并开始上课')}
        confirmLoading={reopenBusy}
        onCancel={() => { if (!reopenBusy) setReopenTarget(null) }}
        onOk={() => void doReopen()}
        okButtonProps={{
          danger: reopenMode === 'reset',
          disabled: reopenMode === 'reset' && (!reopenConfirm || reopenLoading
            || !reopenPreview || reopenPreview.policy.nothing_to_do),
        }}
      >
        {reopenTarget && (
          <div style={{ fontSize: 13, lineHeight: 1.8 }}>
            <div style={{ fontWeight: 600, marginBottom: 4 }}>{reopenTarget.title}</div>
            <div style={{ opacity: 0.68, marginBottom: 12 }}>
              {reopenMode === 'keep'
                ? t('上次的完成记录会保留，学生已完成的条目不会重新变回未完成。')
                : t('本次将清空本清单的学生完成记录、学习证据与积分；此操作不可撤销。')}
            </div>
            <Radio.Group value={reopenMode} onChange={(e) => setReopenMode(e.target.value)}
              style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
              <Radio value="keep">
                <b>{t('保留上次完成记录（推荐）')}</b>
                <div style={{ fontSize: 12, opacity: 0.65, marginTop: 2 }}>
                  {t('直接继续上次的进度，适合同一批学生接着上。')}
                </div>
              </Radio>
              <Radio value="reset" disabled={reopenLoading || !reopenPreview || reopenPreview.policy.nothing_to_do}>
                <b>{t('本次重新开始（重置）')}</b>
                <div style={{ fontSize: 12, opacity: 0.65, marginTop: 2 }}>
                  {t('先清空本清单的学生完成记录、学习证据与积分，再开始上课。')}
                </div>
              </Radio>
            </Radio.Group>

            {reopenLoading && (
              <div style={{ marginTop: 12, fontSize: 12, opacity: 0.6 }}>{t('正在统计可重置的数据…')}</div>
            )}
            {reopenPreview?.policy.nothing_to_do && (
              <div style={{ marginTop: 12, fontSize: 12, color: 'var(--text-secondary)' }}>
                {t('暂无可重置的完成记录。')}
              </div>
            )}
            {reopenMode === 'reset' && reopenPreview && !reopenPreview.policy.nothing_to_do && (
              <div style={{
                marginTop: 12, padding: '8px 10px', borderRadius: 8,
                background: 'rgba(255,77,79,.06)', border: '1px solid rgba(255,77,79,.2)',
                fontSize: 12, lineHeight: 1.8,
              }}>
                <div>
                  {t('将清空 {{n}} 名学生的记录，回收 {{p}} 积分。', {
                    n: reopenPreview.students_affected,
                    p: reopenPreview.rewards.points,
                  })}
                  {reopenPreview.students_affected > 0 && ` ${t('学生将收到重置通知。')}`}
                </div>
                <Checkbox checked={reopenConfirm} onChange={(e) => setReopenConfirm(e.target.checked)}
                  style={{ marginTop: 6 }}>
                  {t('我确认清空本次完成记录')}
                </Checkbox>
              </div>
            )}
          </div>
        )}
      </Modal>

      {/* 学科模板管理 */}
      <Modal open={tplOpen} title={t('学科环节模板')} width={660} onCancel={() => setTplOpen(false)}
        footer={[
          <Button key="reset" danger loading={tplBusy} onClick={resetTpl}>{t('恢复默认')}</Button>,
          <Button key="cancel" onClick={() => setTplOpen(false)}>{t('取消')}</Button>,
          <Button key="save" type="primary" loading={tplBusy} onClick={saveTpl}>{t('保存模板')}</Button>,
        ]}>
        <div style={{ display: 'flex', alignItems: 'center', gap: 8, marginBottom: 10 }}>
          <Select style={{ width: 180 }} value={tplSubject || undefined} placeholder={t('选择学科')}
            onChange={switchTplSubject}
            options={subjects.map((s) => ({ label: s, value: s }))} />
          {isAdmin && (
            <Radio.Group size="small" value={tplScope} onChange={(e) => setTplScope(e.target.value)}>
              <Radio.Button value="global">{t('全局模板')}</Radio.Button>
              <Radio.Button value="personal">{t('我的模板')}</Radio.Button>
            </Radio.Group>
          )}
          <span style={{ fontSize: 12, opacity: 0.5 }}>
            {tplScope === 'global' ? t('管理员维护，全站生效') : t('仅对自己生效，新建课堂清单时自动预置')}
          </span>
        </div>
        {tplStages.map((s, i) => (
          <div key={i} style={{ display: 'flex', gap: 6, alignItems: 'center', marginBottom: 6 }}>
            <Select size="small" style={{ width: 128 }} value={s.type}
              onChange={(v) => setTplStages((arr) => { const n = arr.slice(); n[i] = { ...n[i], type: v as StageType }; return n })}
              options={(Object.keys(STAGE_TYPE_META) as StageType[]).map((k) => ({ label: `${STAGE_TYPE_META[k].emoji} ${STAGE_TYPE_META[k].label}`, value: k }))} />
            <Input size="small" value={s.name}
              onChange={(e) => setTplStages((arr) => { const n = arr.slice(); n[i] = { ...n[i], name: e.target.value }; return n })} />
            <InputNumber size="small" min={0} max={180} style={{ width: 78 }} value={s.minutes}
              onChange={(v) => setTplStages((arr) => { const n = arr.slice(); n[i] = { ...n[i], minutes: Number(v) || 0 }; return n })} />
            <span style={{ fontSize: 12, opacity: 0.45, whiteSpace: 'nowrap', flex: 'none' }}>{t('分钟')}</span>
            <Button size="small" type="text" danger icon={<DeleteOutlined />}
              onClick={() => setTplStages((arr) => arr.filter((_, x) => x !== i))} />
          </div>
        ))}
        <Button block type="dashed" icon={<PlusOutlined />}
          onClick={() => setTplStages((arr) => [...arr, { type: 'custom', name: t('新环节'), minutes: 5 }])}>{t('加环节')}</Button>
      </Modal>

      {/* 操作记录（编辑审计） */}
      <Modal open={auditOpen} title={t('操作记录')} width={640} footer={null}
        onCancel={() => setAuditOpen(false)}>
        <Table
          size="small" loading={auditBusy} dataSource={auditRows}
          rowKey={(r) => `${r.created_at}|${r.actor}|${r.action}|${r.detail}`}
          pagination={{ pageSize: 8, hideOnSinglePage: true }}
          locale={{ emptyText: t('暂无记录') }}
          columns={[
            { title: t('时间'), dataIndex: 'created_at', width: 150 },
            { title: t('动作'), dataIndex: 'action', width: 90,
              render: (v: string) => t(AUDIT_LABELS[v] || v) },
            { title: t('操作人'), dataIndex: 'actor_name', width: 100,
              render: (v: string, r: api.AuditRow) => v || r.actor },
            { title: t('说明'), dataIndex: 'detail' },
          ]}
        />
      </Modal>

      {/* AI 生成 */}
      <Modal open={aiOpen} title="✨ AI 生成" width={720}
        onCancel={() => {
          setAiOpen(false)
          if (aiForNew) setEditor(null)
          setAiForNew(false)
        }} footer={null}>
        <div style={{ display: 'flex', gap: 8, marginBottom: 10 }}>
          <Input placeholder={t('课题或想法，如：算法初步，能画出流程图')} value={aiIdea}
            onChange={(e) => setAiIdea(e.target.value)} onPressEnter={runAiDraft} />
          <Button type="primary" loading={aiBusy} onClick={runAiDraft}>{t('生成流程')}</Button>
        </div>
        {aiDraft && (
          <Card size="small" title={t('生成结果')} style={{ marginBottom: 12 }}
            extra={(
              <Space size={6}>
                {!aiForNew && (
                  <Radio.Group size="small" value={aiApplyMode} onChange={(e) => setAiApplyMode(e.target.value)}>
                    <Radio.Button value="merge">{t('合并')}</Radio.Button>
                    <Radio.Button value="replace">{t('替换环节')}</Radio.Button>
                  </Radio.Group>
                )}
                <Button type="primary" size="small" onClick={applyAiDraft}>{t('应用到清单')}</Button>
              </Space>
            )}>
            <div style={{ fontSize: 13, marginBottom: 6 }}>
              <b>{aiDraft.title}</b>{aiDraft.note ? `：${aiDraft.note}` : ''}
            </div>
            <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap', marginBottom: 8 }}>
              {aiDraft.stages.map((s, i) => (
                <Tag key={i}>{STAGE_TYPE_META[s.type as StageType]?.emoji || '🧩'} {s.name}</Tag>
              ))}
            </div>
            {aiDraft.items.map((it, itIdx) => (
              <div key={itIdx} style={{ display: 'flex', gap: 8, alignItems: 'flex-start', padding: '4px 0', borderBottom: '1px solid var(--border-color, #f0f0f0)' }}>
                <Checkbox checked={!!aiChecked[it.title]}
                  onChange={(e) => setAiChecked({ ...aiChecked, [it.title]: e.target.checked })} />
                <div style={{ flex: 1 }}>
                  <div style={{ fontSize: 13 }}>{it.title}</div>
                  <div style={{ fontSize: 12, opacity: 0.55 }}>
                    {it.instruction}{it.hint ? ` · 资源词：${it.hint}` : ''}
                  </div>
                </div>
              </div>
            ))}
            <div style={{ fontSize: 12, opacity: 0.45, marginTop: 6 }}>
              {aiForNew
                ? '生成后点「应用到清单」进入编排，可继续调整；每条条目会自动匹配资源（找不到则生成便签）。'
                : '合并：同名环节复用、其余追加；替换：用生成环节覆盖当前环节。每条条目会自动匹配一个资源（找不到则生成便签）；应用后可撤销。'}
            </div>
          </Card>
        )}
        <Card size="small" title={t('推荐资源')}>
          <div style={{ display: 'flex', gap: 8, marginBottom: 8 }}>
            <AutoComplete
              style={{ flex: 1 }}
              value={aiQuery}
              options={titleKpOptions}
              placeholder={t('选择知识点或输入关键词，如：流程图 / 算法')}
              onChange={(v) => setAiQuery(String(v))}
              onSelect={(v) => { const s = String(v); setAiQuery(s); searchAiRec(s) }}
              allowClear
            />
            <Button loading={aiRecBusy} onClick={() => searchAiRec()}>{t('搜索')}</Button>
          </div>
          <div style={{ maxHeight: 220, overflow: 'auto' }}>
            {aiRec.map((r) => (
              <div key={`${r.resource_type}:${r.resource_id}`} style={{ display: 'flex', alignItems: 'center', gap: 8, padding: '5px 0', borderBottom: '1px solid var(--border-color, #f0f0f0)', fontSize: 13 }}>
                <span style={{ flex: 1 }}>{r.title}</span>
                <Tag>{KP_TYPE_LABELS[r.resource_type] || r.resource_type}</Tag>
                <Button size="small" onClick={() => appendItem({ resource_type: r.resource_type, resource_id: r.resource_id, title: r.title, instruction: '', minutes: 0, required: 1, done_kind: 'auto' })}>加入</Button>
              </div>
            ))}
            {!aiRec.length && <div style={{ fontSize: 12, opacity: 0.5 }}>推荐结果会加入当前选中环节。</div>}
          </div>
        </Card>
      </Modal>

      {/* AI 生成资源（即时备课）：生成后直接加入当前环节 */}
      <AiResourceModal
        open={genOpen}
        onClose={() => setGenOpen(false)}
        defaultSubject={editor?.subject}
        defaultTopic={recommendTopic}
        onCreated={(r) => {
          appendItem({
            resource_type: 'html', resource_id: r.resource_id, title: r.title,
            instruction: '', minutes: 0, required: 1, done_kind: 'auto',
          })
          message.success(t('已生成并加入当前环节：{{name}}', { name: r.title }))
        }}
      />

      <KpAiToolModal
        open={kpAiOpen}
        onClose={() => setKpAiOpen(false)}
        defaultSubject={editor?.subject}
        onCreated={(r) => {
          appendItem({
            resource_type: r.resource_type, resource_id: r.resource_id, title: r.title,
            instruction: '', minutes: 0, required: 1, done_kind: 'auto',
          })
          message.success(t('已生成并加入当前环节：{{name}}', { name: r.title }))
        }}
      />

      <ResourceRecommendModal
        open={recOpen}
        onClose={() => setRecOpen(false)}
        defaultSubject={editor?.subject}
        defaultTopic={recommendTopic}
        existingKeys={editor?.items.filter((it) => it.stage_idx === stageIdx).map((it) => `${it.resource_type}:${it.resource_id}`)}
        onAdd={(it) => appendItem({
          resource_type: it.resource_type, resource_id: it.resource_id, title: it.title,
          instruction: '', minutes: 0, required: 1, done_kind: 'auto',
        })}
      />

      {/* 清单体检 */}
      <Modal open={reviewOpen} title="清单体检" width={640} footer={null} onCancel={() => setReviewOpen(false)}>
        {reviewData && (
          <div>
            <div style={{ display: 'flex', gap: 14, alignItems: 'center', marginBottom: 12 }}>
              <Progress type="circle" size={68} percent={reviewData.score}
                strokeColor={reviewData.level === 'bad' ? '#ff4d4f' : reviewData.level === 'warn' ? '#faad14' : '#52c41a'} />
              <div style={{ fontSize: 13, lineHeight: 1.8 }}>
                <div style={{ fontWeight: 600 }}>
                  {reviewData.level === 'bad' ? '需要调整' : reviewData.level === 'warn' ? '可以再优化' : '结构良好'}
                  <span style={{ marginLeft: 8, opacity: 0.55, fontWeight: 400 }}>
                    {reviewData.stats.items} 条目 · 必做 {reviewData.stats.required} · 预计 {reviewData.stats.total_minutes} 分钟
                  </span>
                </div>
                <div style={{ opacity: 0.6 }}>目标 {reviewData.stats.target_minutes} 分钟 · 便签 {reviewData.stats.notes} 个</div>
              </div>
            </div>
            <div style={{ maxHeight: 380, overflow: 'auto' }}>
              {reviewData.findings.map((f, i) => (
                <div key={i} style={{
                  padding: '8px 10px', marginBottom: 6, borderRadius: 8,
                  background: f.level === 'bad' ? 'rgba(255,77,79,.07)' : f.level === 'warn' ? 'rgba(250,173,20,.08)' : 'rgba(22,119,255,.05)',
                  borderLeft: `3px solid ${f.level === 'bad' ? '#ff4d4f' : f.level === 'warn' ? '#faad14' : f.level === 'ok' ? '#52c41a' : '#1677ff'}`,
                }}>
                  <div style={{ fontSize: 13, fontWeight: 600 }}>{f.title}</div>
                  <div style={{ fontSize: 12, opacity: 0.68, marginTop: 2, lineHeight: 1.7 }}>{f.detail}</div>
                </div>
              ))}
            </div>
          </div>
        )}
      </Modal>

      {/* 进度 */}
      <Modal open={progressLoading || !!progress} title={t('完成进度')} width={800} footer={null}
        onCancel={() => { setProgress(null); setProgStudent(null) }}>
        {progressLoading && !progress && <Skeleton active paragraph={{ rows: 8 }} />}
        {progress && (
          <div>
            <div style={{ display: 'flex', alignItems: 'flex-start', gap: 14, marginBottom: 10 }}>
              <Progress type="circle" size={74}
                percent={progExpected ? Math.round(progFinished * 100 / progExpected) : 0} />
              <div style={{ flex: 1, minWidth: 0 }}>
                <div style={{ fontSize: 13, fontWeight: 600 }}>
                  筛选 {progExpected} 人
                  <span style={{ marginLeft: 8, opacity: 0.55, fontWeight: 400 }}>
                    / 全部 {progress.expected_count} 人
                  </span>
                  {progress.live_status !== 'running' && (
                    <Tag style={{ marginLeft: 8 }}>{statusOf({ status: progress.status || '', live_status: progress.live_status || '' } as ManageList) === 'ended' ? t('已结束') : t('未授课')}</Tag>
                  )}
                </div>
                <div style={{ display: 'flex', alignItems: 'center', gap: 4, marginTop: 7, flexWrap: 'wrap', fontSize: 12 }}>
                  {[
                    { label: '应完成', value: progExpected, color: '#595959' },
                    { label: '已开始', value: progStarted, color: '#1677ff' },
                    { label: '学习中', value: progLearning, color: '#1677ff' },
                    { label: '已完成', value: progFinished, color: '#389e0d' },
                    { label: '已发奖', value: progRewarded, color: '#d48806' },
                  ].map((x, i) => (
                    <span key={x.label} style={{ display: 'inline-flex', alignItems: 'center', gap: 4 }}>
                      {i > 0 && <span style={{ opacity: 0.35 }}>→</span>}
                      <span style={{ padding: '2px 8px', borderRadius: 6, background: 'rgba(0,0,0,.035)' }}>
                        <span style={{ fontSize: 11, opacity: 0.6 }}>{x.label} </span>
                        <b style={{ color: x.color }}>{x.value}</b>
                      </span>
                    </span>
                  ))}
                </div>
                <Space size={8} wrap style={{ marginTop: 8 }}
                  split={<span style={{ color: 'var(--text-secondary)', opacity: 0.45 }}>·</span>}>
                  {(progress.live_status === 'running' || progress.can_makeup) && (
                    <Button size="small" type="link" style={{ padding: 0 }} onClick={() => {
                      const unfinished = progFiltered.filter((s) => !s.finished)
                      if (!unfinished.length) { message.info('当前筛选下没有未完成学生'); return }
                      const isMakeup = progress.live_status !== 'running'
                      modalApi.confirm({
                        title: isMakeup ? '提醒补学未完成？' : '提醒未完成学生？',
                        content: isMakeup
                          ? `将提醒当前筛选下的 ${unfinished.length} 名学生，补学截止 ${String(progress.makeup_until || '').slice(0, 16)}。`
                          : `将提醒当前筛选下的 ${unfinished.length} 名学生。`,
                        okText: '提醒',
                        onOk: async () => {
                          try {
                            const r = await api.remindList(progress.list_id, unfinished.map((s) => s.username))
                            message.success(`已提醒 ${r.notified} 人`)
                          } catch { message.error('提醒失败') }
                        },
                      })
                    }}>{progress.live_status === 'running' ? t('一键提醒未完成') : '提醒补学未完成'}</Button>
                  )}
                  <Button size="small" type="link" style={{ padding: 0 }}
                    onClick={() => {
                      const qs = new URLSearchParams()
                      if (progGrade) qs.set('grade', progGrade)
                      if (progClass) qs.set('class', progClass)
                      if (progStatus !== 'all') qs.set('status', progStatus)
                      const q = qs.toString()
                      void downloadAuthedFile(`/api/lesson-lists/${progress.list_id}/progress/export${q ? `?${q}` : ''}`, 'progress.csv')
                    }}>
                    {t('导出 CSV')}
                  </Button>
                  <Button size="small" type="link" style={{ padding: 0 }} onClick={() => refreshProgress(progress.list_id)}>
                    {t('刷新')}
                  </Button>
                </Space>
              </div>
            </div>
            <div style={{ display: 'flex', gap: 8, marginBottom: 8, flexWrap: 'wrap', alignItems: 'center' }}>
              <Input allowClear placeholder={t('姓名 / 学号')} style={{ width: 180 }}
                value={progKw} onChange={(e) => setProgKw(e.target.value)} />
              <Select style={{ width: 120 }} value={progStatus}
                onChange={(v) => setProgStatus(v)}
                options={[
                  { label: t('全部状态'), value: 'all' },
                  { label: t('已完成'), value: 'done' },
                  { label: t('未完成'), value: 'undone' },
                ]} />
              <Select allowClear placeholder={t('全部年级')} style={{ width: 110 }}
                value={progGrade} onChange={setProgGrade}
                options={progGrades.map((g) => ({ label: g, value: g }))} />
              <Select allowClear placeholder={progGrade ? t('全部班级') : t('先选年级')} style={{ width: 120 }}
                value={progClass} onChange={setProgClass}
                disabled={!progGrade}
                options={progClasses.map((c) => ({ label: /^\d+$/.test(c) ? `${c}班` : c, value: c }))} />
              <Select allowClear placeholder="按条目筛未完成" style={{ width: 190 }}
                value={progItem} onChange={setProgItem}
                options={progress.items.map((it) => {
                  const n = progFiltered.filter((s) => (s.done_items || []).includes(it.item_id)).length
                  return { label: `${it.title}（${n} 人完成）`, value: it.item_id }
                })} />
              <span style={{ fontSize: 12, opacity: 0.55 }}>{t('共 {{n}} 人', { n: progFiltered.length })}</span>
            </div>

            <div style={{ fontSize: 12, fontWeight: 600, opacity: 0.65, margin: '2px 0 4px' }}>
              条目完成率
              {progItem ? <span style={{ marginLeft: 8, fontWeight: 400, color: 'var(--primary-color)' }}>已筛：未完成该条目</span> : null}
            </div>
            <div style={{ maxHeight: 150, overflow: 'auto', marginBottom: 8 }}>
              {progress.items.map((it) => {
                const done = progFiltered.filter((s) => (s.done_items || []).includes(it.item_id)).length
                const pct = progExpected ? Math.round(done * 100 / progExpected) : 0
                const vals = progFiltered
                  .map((s) => s.scores?.[String(it.item_id)])
                  .filter((v): v is number => typeof v === 'number')
                const avg = vals.length ? (vals.reduce((a, b) => a + b, 0) / vals.length).toFixed(1) : null
                return (
                  <div key={it.item_id}
                    onClick={() => setProgItem(progItem === it.item_id ? undefined : it.item_id)}
                    style={{ display: 'flex', alignItems: 'center', gap: 8, padding: '3px 0', fontSize: 12, cursor: 'pointer',
                      opacity: progItem && progItem !== it.item_id ? 0.4 : 1 }}>
                    <span style={{ width: 220, whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis' }}>
                      {it.required === false ? '选做 · ' : ''}{it.title}
                    </span>
                    <Progress percent={pct} size="small" showInfo={false} style={{ flex: 1, margin: 0 }} />
                    <span style={{ width: 112, textAlign: 'right' }}>
                      {done}/{progExpected} <span style={{ opacity: 0.55 }}>({pct}%)</span>
                    </span>
                    <span style={{ width: 62, textAlign: 'right', opacity: 0.65 }}>{avg != null ? `均 ${avg}` : ''}</span>
                  </div>
                )
              })}
            </div>

            <div style={{ maxHeight: 340, overflow: 'auto' }}>
              {progPaged.map((s) => {
                const doneSet = new Set(s.done_items || [])
                const checkSet = new Set(s.check_items || [])
                const missing = progress.items.filter((it) => it.required && !doneSet.has(it.item_id) && !checkSet.has(it.item_id))
                return (
                  <div key={s.username} onClick={() => setProgStudent(s)}
                    style={{ display: 'flex', gap: 8, alignItems: 'center', padding: '6px 4px',
                      borderBottom: '1px solid var(--border-color, #f0f0f0)', fontSize: 13, cursor: 'pointer' }}>
                    <span style={{ flex: 1, minWidth: 0 }}>
                      {s.name || s.username}
                      <span style={{ opacity: 0.45, marginLeft: 8, fontFamily: 'monospace' }}>{s.username}</span>
                      <span style={{ opacity: 0.5, marginLeft: 8 }}>{s.grade}{s.class_name}</span>
                    </span>
                    <span style={{ opacity: 0.6 }}>{s.done}/{s.total}</span>
                    {!s.finished && missing.length > 0 && <span style={{ fontSize: 12, color: '#ad6800' }}>缺 {missing.length} 项</span>}
                    {s.finished
                      ? <Tag color="success">{t('已完成')}</Tag>
                      : s.started ? <Tag color="processing">进行中</Tag> : <Tag>未开始</Tag>}
                    {s.rewarded && <Tag color="gold">已发奖</Tag>}
                    <span style={{ opacity: 0.35 }}>›</span>
                  </div>
                )
              })}
              {progPaged.length === 0 && (
                <div style={{ padding: '20px 0', textAlign: 'center', fontSize: 12, opacity: 0.45 }}>{t('没有符合条件的学生')}</div>
              )}
            </div>
            <div style={{ display: 'flex', justifyContent: 'flex-end', marginTop: 8 }}>
              <Pagination size="small" current={progPage} pageSize={progPageSize}
                total={progFiltered.length} showSizeChanger={false}
                onChange={setProgPage} />
            </div>
          </div>
        )}
      </Modal>

      <Drawer open={!!progStudent} onClose={() => setProgStudent(null)} width={560}
        title={progStudent ? `${progStudent.name || progStudent.username} · 学习记录` : ''}>
        {progStudent && progress && (
          <div>
            <div style={{ fontSize: 12, opacity: 0.65, marginBottom: 10 }}>
              {progStudent.username} · {progStudent.grade}{progStudent.class_name}
              {' · '}必做 {progStudent.done}/{progStudent.total}
              {progStudent.rewarded ? ' · 已发奖' : ''}
            </div>
            {progress.items.map((it) => {
              const iid = String(it.item_id)
              const ev = progStudent.evidence?.[iid]
              const learning = progStudent.learning_items?.[iid]
              const done = (progStudent.done_items || []).includes(it.item_id)
              const check = (progStudent.check_items || []).includes(it.item_id)
              const state = done ? '已完成'
                : check ? '待检测'
                : learning != null ? `学习中 ${learning}%`
                : ev?.state === 'opened' ? '已打开'
                : '未开始'
              return (
                <div key={it.item_id} style={{ padding: '7px 0', borderBottom: '1px solid var(--border-color, #f0f0f0)' }}>
                  <div style={{ fontSize: 13 }}>{it.required === false ? '选做 · ' : ''}{it.title}</div>
                  <div style={{ fontSize: 12, opacity: 0.7, marginTop: 2 }}>
                    {state}
                    {ev?.active_seconds ? ` · 有效 ${Math.round((ev.active_seconds || 0) / 60 * 10) / 10} 分钟` : ''}
                    {ev?.scroll_pct != null ? ` · 深度 ${Math.round(ev.scroll_pct)}%` : ''}
                    {ev?.media_pct ? ` · 媒体 ${Math.round(ev.media_pct)}%` : ''}
                    {ev?.check_score != null ? ` · 检测 ${ev.check_score} 分` : ''}
                    {progStudent.scores?.[iid] != null ? ` · 得分 ${progStudent.scores[iid]}` : ''}
                  </div>
                </div>
              )
            })}
          </div>
        )}
      </Drawer>

      <ResetActivityButton activityType="lesson" activityId={resetTarget?.id || ''}
        activityTitle={resetTarget?.title || ''} hideTrigger
        open={!!resetTarget}
        onOpenChange={(v) => { if (!v) setResetTarget(null) }}
        onSuccess={() => { void load(true) }} />

    </div>
  )
}

export default LessonAdminPage
