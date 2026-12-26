import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { useNavigate, useParams } from 'react-router-dom'
import {
  Alert, Button, Checkbox, Drawer, Empty, Input, Modal, Popconfirm, Segmented, Space, Spin, Tag, Tooltip, Typography, message,
} from 'antd'
import {
  AppstoreOutlined, ArrowDownOutlined, ArrowUpOutlined, BgColorsOutlined, BookOutlined, BulbOutlined,
  CheckCircleOutlined, CloseOutlined, DesktopOutlined, DownloadOutlined,
  EyeInvisibleOutlined, FullscreenOutlined, LeftOutlined, MinusOutlined,
  PlusOutlined, ReloadOutlined, RightOutlined, RobotOutlined, SendOutlined, StarFilled, StarOutlined, ThunderboltOutlined,
} from '@ant-design/icons'
import { useTranslation } from 'react-i18next'
import FormulaRenderer from '../components/FormulaRenderer'
import MediaDisplay from '../components/MediaDisplay'
import apiClient, { authedFileUrl } from '../api/client'
import { tidyMathText } from '../utils/reviewMath'
import { downloadAuthedFile } from '../utils/downloadBlob'
import { pollAiTaskWithProgress } from '../api/aiTask'
import { generateReviewAi, getReview, getVariantCandidates, refreshReviewStats, reselectReview, updateReview } from '../api/reviews'
import { finishReviewLive, syncReviewLive } from '../api/classroomLive'
import ClassLiveWatchControl from '../components/ClassLiveWatchControl'
import { useClassLiveWatch } from '../hooks/useClassLiveWatch'
import { TYPE_LABELS as QUESTION_TYPE_LABELS } from '../constants/questionTypes'
import './PaperReviewPresent.css'

const TYPE_LABELS: Record<string, string> = {
  single: '单选', multiple: '多选', true_false: '判断', short: '简答',
  fill: '填空', essay: '作文', subjective: '主观题',
}

function pad2(n: number) { return String(n).padStart(2, '0') }
function fmtTime(sec: number) { return `${pad2(Math.floor(sec / 60))}:${pad2(sec % 60)}` }
function nowText() {
  const d = new Date()
  return `${d.getFullYear()}-${pad2(d.getMonth() + 1)}-${pad2(d.getDate())} ${pad2(d.getHours())}:${pad2(d.getMinutes())}:${pad2(d.getSeconds())}`
}
const LETTERS = 'ABCDEFGHIJKLMNOPQRSTUVWXYZ'

function optionEntries(snap: any) {
  const clean = (v: any) => String(v || '').replace(/^[A-Za-z][.、]\s*/, '')
  const raw = snap?.options
  if (Array.isArray(raw)) {
    return raw.map((text: any, i: number) => ({ key: LETTERS[i] || String(i + 1), text: clean(text) }))
  }
  if (raw && typeof raw === 'object') {
    return Object.entries(raw).map(([key, text]) => ({ key, text: clean(text) }))
  }
  return []
}

function typeLabel(type: string) {
  return QUESTION_TYPE_LABELS[type] || TYPE_LABELS[type] || type || ''
}

function answerKeys(snap: any, options: { key: string; text: string }[]) {
  const raw = String(snap?.answer || '').trim()
  const out = new Set<string>()
  if (!raw || !options.length) return out
  const upper = new Map(options.map((o) => [o.key.toUpperCase(), o.key]))
  const compact = raw.replace(/[\s,，、;；/]+/g, '').toUpperCase()
  if (compact && [...compact].every((ch) => upper.has(ch))) {
    for (const ch of compact) {
      const key = upper.get(ch)
      if (key) out.add(key)
    }
    return out
  }
  for (const part of raw.split(/[,，、;；/\s]+/).filter(Boolean)) {
    const exact = upper.get(part.toUpperCase())
    if (exact) { out.add(exact); continue }
    const hit = options.find((o) => o.text.trim() && (o.text.trim() === part || o.text.trim().startsWith(part)))
    if (hit) out.add(hit.key)
  }
  return out
}

function isCorrectOption(snap: any, key: string, _text: string, options: { key: string; text: string }[]) {
  return answerKeys(snap, options).has(key)
}

function clip(value: any, n = 40) {
  const text = String(value ?? '').replace(/\s+/g, ' ').trim()
  return text.length > n ? `${text.slice(0, n)}…` : text
}

function isLowSample(st: any) {
  const graded = Number(st?.graded_count || 0)
  const expected = Number(st?.expected_count || 0)
  const rate = st?.participation_rate
  if (graded <= 0) return false
  if (graded < 5) return true
  return expected > 0 && Number(rate != null ? rate : graded / expected * 100) < 20
}

function diffEligible(prev: any, next: any) {
  const prevMap = new Map((prev?.items || []).map((x: any) => [String(x.question_key), x]))
  return (next?.items || []).filter((n: any) => {
    if (n.included) return false
    const st = n.stats || {}
    if (!(Number(st.total_count) > 0) || Number(st.pending_count) > 0) return false
    if (!(Number(st.review_value) > 0)) return false
    const old: any = prevMap.get(String(n.question_key))
    if (!old) return true
    const os = old.stats || {}
    return !(Number(os.total_count) > 0) || Number(os.pending_count) > 0 || !(Number(os.review_value) > 0)
  })
}

export default function PaperReviewPresent() {
  const { reviewId } = useParams()
  const navigate = useNavigate()
  const { t } = useTranslation('review')
  const rid = Number(reviewId) || 0
  const [review, setReview] = useState<any>(null)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [liveEnded, setLiveEnded] = useState(false)
  const [current, setCurrent] = useState(0)
  const [showData, setShowData] = useState(false)
  const [showAnswer, setShowAnswer] = useState(false)
  const [showExplain, setShowExplain] = useState(false)
  const [showVariant, setShowVariant] = useState(false)
  const [notesOpen, setNotesOpen] = useState(false)
  const [notesPreview, setNotesPreview] = useState(true)
  const [overviewOpen, setOverviewOpen] = useState(false)
  const [finishOpen, setFinishOpen] = useState(false)
  const [blank, setBlank] = useState(false)
  const [scale, setScale] = useState(1)
  const [light, setLight] = useState(false)
  const [questionSeconds, setQuestionSeconds] = useState(0)
  const [totalSeconds, setTotalSeconds] = useState(0)
  const [aiBusy, setAiBusy] = useState(false)
  const [aiUnavailable, setAiUnavailable] = useState(false)
  const [variants, setVariants] = useState<any[]>([])
  const [variantLoading, setVariantLoading] = useState(false)
  const [draft, setDraft] = useState<any>({ teacher_note: '', diagnosis: '', steps: ['', '', ''], key_question: '', board_notes: '' })
  const [selectOpen, setSelectOpen] = useState(false)
  const [pickItems, setPickItems] = useState<any[]>([])
  const [selectSaving, setSelectSaving] = useState(false)
  const [revealedVariants, setRevealedVariants] = useState<Record<string, boolean>>({})
  const [refreshBusy, setRefreshBusy] = useState(false)
  const [newlyEligible, setNewlyEligible] = useState<any[]>([])
  const [notesPromptOpen, setNotesPromptOpen] = useState(false)
  const [finishUntaught, setFinishUntaught] = useState(0)
  const [waReport, setWaReport] = useState('')
  const [waLoading, setWaLoading] = useState(false)
  const [waCount, setWaCount] = useState(0)
  const [waError, setWaError] = useState('')
  const aiTried = useRef(false)
  const aiStampRef = useRef('')
  const liveRef = useRef<any>({})
  const cmdRef = useRef<any>({})

  const items = useMemo(() => (review?.items || []).filter((x: any) => x.included), [review])
  const taughtCount = useMemo(() => (review?.items || []).filter((x: any) => x.included && x.taught_at).length, [review])
  const item = items[current] || null
  const snap = useMemo(() => item?.snapshot || {}, [item])
  const stats = item?.stats || {}
  const options = useMemo(() => optionEntries(snap), [snap])

  // 学生端课堂实况：打开评讲大屏即视为开始；done 的旧评讲不自动开播
  const liveReady = Boolean(
    review?.id && review?.grade && review?.class_scope && review?.status !== 'done' && !liveEnded,
  )
  const live = useClassLiveWatch('review', review?.grade || '', review?.class_scope || '', {
    ready: liveReady, active: liveReady, scopeKey: review?.id || '',
  })
  const stopLiveNow = live.stopNow

  const rememberNewly = useCallback((prev: any, fresh: any) => {
    const additions = diffEligible(prev, fresh)
    if (!additions.length) return
    setNewlyEligible((old) => {
      const map = new Map<string, any>(old.map((x: any) => [String(x.question_key), x]))
      additions.forEach((x: any) => map.set(String(x.question_key), x))
      return [...map.values()]
    })
  }, [])

  const load = useCallback(async () => {
    if (!rid) return
    setLoading(true)
    setError('')
    try {
      let data = await getReview(rid)
      if (data.status !== 'done') {
        try {
          const fresh = await refreshReviewStats(rid)
          rememberNewly(data, fresh)
          data = fresh
        } catch { /* 刷新失败不挡开讲，仍展示快照 */ }
      }
      setReview(data)
      if (data.status === 'draft' || data.status === 'ready') {
        updateReview(rid, { status: 'live' }).catch(() => {})
      }
    } catch (e: any) {
      setError(String(e?.response?.data?.detail || e?.message || t('present.loadFailed')))
    } finally {
      setLoading(false)
    }
  }, [rid, t, rememberNewly])

  useEffect(() => { void load() }, [load])

  useEffect(() => {
    const timer = window.setInterval(() => {
      setTotalSeconds((v) => v + 1)
      setQuestionSeconds((v) => v + 1)
    }, 1000)
    return () => window.clearInterval(timer)
  }, [])

  useEffect(() => { setQuestionSeconds(0) }, [current])
  useEffect(() => { setLiveEnded(false) }, [rid])
  useEffect(() => { setVariants([]); setShowVariant(false); setRevealedVariants({}) }, [current])

  // 大屏本地揭示状态（看数据/答案/解析/变式/黑屏/已讲）同步到学生端只读频道
  useEffect(() => {
    if (!review?.id || !live.live) return
    const payload = {
      review_id: Number(review.id),
      current,
      show_data: showData,
      show_answer: showAnswer,
      show_explain: showExplain,
      show_variant: showVariant,
      blank,
      revealed_variants: revealedVariants,
      variants: showVariant ? variants.map((v: any) => ({
        id: String(v.id || ''), type: v.type || '', knowledge_points: v.knowledge_points || '',
        question_text: v.question_text || '', correct_answer: v.correct_answer || '',
      })) : [],
    }
    void syncReviewLive(payload).catch(() => {})
  }, [live.live, review, current, showData, showAnswer, showExplain, showVariant, blank,
      revealedVariants, variants])

  useEffect(() => {
    const onFs = () => setBlank(false)
    document.addEventListener('fullscreenchange', onFs)
    return () => document.removeEventListener('fullscreenchange', onFs)
  }, [])

  const includedMissingAi = useMemo(
    () => (review?.items || []).filter((x: any) => x.included && !(x.ai?.diagnosis)).length,
    [review],
  )

  useEffect(() => {
    if (!review || aiTried.current || includedMissingAi === 0) return
    aiTried.current = true
    setAiBusy(true)
    generateReviewAi(review.id)
      .then(async (r) => {
        if (!r?.task_id) return
        await pollAiTaskWithProgress(r.task_id, undefined, 300000)
        const fresh = await getReview(review.id)
        setReview(fresh)
      })
      .catch((e: any) => {
        if (e?.response?.status === 400) setAiUnavailable(true)
        else message.warning(String(e?.response?.data?.detail || e?.message || t('present.aiFailed')))
      })
      .finally(() => setAiBusy(false))
  }, [review, includedMissingAi, t])

  const markTaught = useCallback((silent = true) => {
    if (!review || !item?.question_key) return
    const stamp = nowText()
    setReview((prev: any) => {
      if (!prev) return prev
      return {
        ...prev,
        items: (prev.items || []).map((x: any) => x.question_key === item.question_key
          ? { ...x, taught_at: x.taught_at || stamp, taught_seconds: Math.max(Number(x.taught_seconds || 0), questionSeconds) }
          : x),
      }
    })
    return updateReview(review.id, {
      items: [{ question_key: item.question_key, taught_at: stamp, taught_seconds: questionSeconds }],
    }).catch(() => { if (!silent) message.warning(t('present.saveFailed')) })
  }, [review, item, questionSeconds, t])

  const go = useCallback((delta: number) => {
    if (!items.length) return
    if (delta > 0 && item && !item.taught_at) markTaught()
    const next = Math.max(0, Math.min(items.length - 1, current + delta))
    if (next === current && delta > 0) { setFinishOpen(true); return }
    setCurrent(next)
    setShowData(false); setShowAnswer(false); setShowExplain(false); setShowVariant(false)
    setNotesOpen(false)
  }, [items.length, item, current, markTaught])

  const toggleFullscreen = async () => {
    try {
      if (document.fullscreenElement) await document.exitFullscreen()
      else await document.documentElement.requestFullscreen()
    } catch { /* 浏览器不允许时保持当前页 */ }
  }

  const openPresenter = useCallback(() => {
    if (!review) return
    window.open(`/review/${review.id}/presenter`, 'review-presenter',
      'width=1040,height=780,menubar=no,toolbar=no')
  }, [review])

  const promptNotes = useCallback(() => {
    if (!item) return
    setNotesPromptOpen(true)
  }, [item])

  const openNotes = useCallback(() => {
    if (!item) return
    const ai = item.ai || {}
    setDraft({
      teacher_note: item.teacher_note || '',
      diagnosis: ai.diagnosis || '',
      steps: [0, 1, 2].map((i) => (ai.teaching_steps || [])[i] || ''),
      key_question: ai.key_question || '',
      board_notes: (ai.board_notes || []).join('\n'),
    })
    setNotesPreview(true)
    setNotesOpen(true)
  }, [item])

  const saveNotes = async () => {
    if (!review || !item) return
    try {
      const ai = {
        ...(item.ai || {}),
        diagnosis: draft.diagnosis,
        teaching_steps: (draft.steps || []).map((x: string) => x.trim()).filter(Boolean).slice(0, 3),
        key_question: draft.key_question,
        board_notes: String(draft.board_notes || '').split('\n').map((x) => x.trim()).filter(Boolean).slice(0, 4),
      }
      const fresh = await updateReview(review.id, {
        items: [{ question_key: item.question_key, teacher_note: draft.teacher_note, ai }],
      })
      setReview(fresh)
      setNotesOpen(false)
      message.success(t('present.saved'))
    } catch (e: any) {
      message.error(String(e?.response?.data?.detail || e?.message || t('present.saveFailed')))
    }
  }

  const genOne = async () => {
    if (!review || !item) return
    setAiBusy(true)
    try {
      const r = await generateReviewAi(review.id, item.question_key, true)
      if (r?.task_id) {
        await pollAiTaskWithProgress(r.task_id, undefined, 300000)
        const fresh = await getReview(review.id)
        setReview(fresh)
      }
    } catch (e: any) {
      if (e?.response?.status === 400) setAiUnavailable(true)
      message.warning(String(e?.response?.data?.detail || e?.message || t('present.aiFailed')))
    } finally {
      setAiBusy(false)
    }
  }

  const openVariant = useCallback(async () => {
    if (!review || !item) return
    setShowVariant(true)
    if (variants.length) return
    setVariantLoading(true)
    try {
      setVariants(await getVariantCandidates(review.id, item.question_key, 5))
    } catch {
      setVariants([])
    } finally {
      setVariantLoading(false)
    }
  }, [review, item, variants.length])

  const toggleVariant = useCallback(() => {
    if (showVariant) { setShowVariant(false); return }
    void openVariant()
  }, [showVariant, openVariant])

  useEffect(() => {
    const stamp = String(item?.ai?.generated_at || '')
    if (!stamp) { aiStampRef.current = ''; return }
    if (stamp === aiStampRef.current) return
    aiStampRef.current = stamp
    if (!notesOpen) return
    setDraft((d: any) => ({
      ...d,
      diagnosis: String(d.diagnosis || '').trim() ? d.diagnosis : (item.ai?.diagnosis || ''),
      steps: (d.steps || []).some((x: string) => String(x || '').trim())
        ? d.steps : [0, 1, 2].map((i) => item.ai?.teaching_steps?.[i] || ''),
      key_question: String(d.key_question || '').trim() ? d.key_question : (item.ai?.key_question || ''),
      board_notes: String(d.board_notes || '').trim() ? d.board_notes : (item.ai?.board_notes || []).join('\n'),
    }))
  }, [item?.ai?.generated_at, item?.ai?.diagnosis, item?.ai?.teaching_steps, item?.ai?.key_question, item?.ai?.board_notes, notesOpen])

  const unmarkTaught = useCallback(async () => {
    if (!review || !item?.question_key) return
    const key = item.question_key
    setReview((prev: any) => prev ? {
      ...prev,
      items: (prev.items || []).map((x: any) => x.question_key === key ? { ...x, taught_at: '', taught_seconds: 0 } : x),
    } : prev)
    try {
      const fresh = await updateReview(review.id, { items: [{ question_key: key, taught_at: '', taught_seconds: 0 }] })
      setReview(fresh)
    } catch {
      message.warning(t('present.saveFailed'))
      void load()
    }
  }, [review, item, t, load])

  const finish = useCallback(async () => {
    if (!review) return
    if (!items.length) { setFinishUntaught(0); setFinishOpen(true); return }
    const remain = items.filter((x: any) => !x.taught_at && x.question_key !== item?.question_key).length
    setFinishUntaught(remain)
    if (item && !item.taught_at) await markTaught()
    // 先锁定「本页评讲已结束」，避免收尾接口失败时心跳把旧评讲重新拉起来
    setLiveEnded(true)
    try { await finishReviewLive(review.id) } catch { await stopLiveNow() }
    try {
      const fresh = await updateReview(review.id, { status: 'done' })
      setReview(fresh)
    } catch { /* 状态保存失败不挡结束页 */ }
    setFinishOpen(true)
  }, [review, item, items, markTaught, stopLiveNow])

  const refreshData = useCallback(async () => {
    if (!review || refreshBusy) return
    setRefreshBusy(true)
    try {
      const fresh = await refreshReviewStats(review.id)
      rememberNewly(review, fresh)
      setReview(fresh)
      message.success(t('present.refreshed'))
    } catch (e: any) {
      message.warning(String(e?.response?.data?.detail || e?.message || t('present.refreshFailed')))
    } finally {
      setRefreshBusy(false)
    }
  }, [review, refreshBusy, rememberNewly, t])

  useEffect(() => {
    setWaReport(''); setWaCount(0); setWaError('')
  }, [rid])

  const loadOverallAnalysis = useCallback(async () => {
    if (!review || review.source_type !== 'exam') return
    setWaLoading(true)
    setWaError('')
    try {
      const { data } = await apiClient.get(`/api/exams/${review.source_id}/wrong-analysis`, {
        params: review.class_scope ? { class_scope: review.class_scope } : undefined,
        timeout: 60000,
      })
      if (!data?.task_id) {
        setWaReport(String(data?.report || ''))
        setWaCount(0)
        return
      }
      setWaCount(Number(data.question_count || 0))
      const task: any = await pollAiTaskWithProgress(data.task_id, undefined, 300000)
      const out: any = task?.result
      const text = typeof out === 'string' ? out : (out?.result || out?.report || '')
      if (text) setWaReport(String(text))
      else setWaError(t('present.aiFailed'))
    } catch (e: any) {
      setWaError(String(e?.response?.data?.detail || e?.message || t('present.aiFailed')))
    } finally {
      setWaLoading(false)
    }
  }, [review, t])

  const includeNewly = useCallback(async () => {
    if (!review || !newlyEligible.length) return
    const currentKey = item?.question_key
    try {
      const fresh = await updateReview(review.id, {
        items: newlyEligible.map((x: any) => ({ question_key: x.question_key, included: true, must_teach: false })),
      })
      setReview(fresh)
      setNewlyEligible([])
      aiTried.current = false
      const nextItems = (fresh.items || []).filter((x: any) => x.included)
      const idx = nextItems.findIndex((x: any) => x.question_key === currentKey)
      setCurrent(idx >= 0 ? idx : 0)
      message.success(t('present.includedNew', { n: newlyEligible.length }))
    } catch (e: any) {
      message.warning(String(e?.response?.data?.detail || e?.message || t('present.joinFailed')))
    }
  }, [review, item, newlyEligible, t])

  const openSelect = useCallback(() => {
    if (!review) return
    const all = [...(review.items || [])]
    const picked = all.filter((x: any) => x.included)
      .sort((a: any, b: any) => Number(a.sort_order || 0) - Number(b.sort_order || 0))
    const rest = all.filter((x: any) => !x.included)
      .sort((a: any, b: any) => Number(a.sort_order || 0) - Number(b.sort_order || 0))
    setPickItems([...picked, ...rest].map((x: any) => ({ ...x })))
    setSelectOpen(true)
  }, [review])

  const togglePick = (key: string, include: boolean) => {
    setPickItems((prev) => {
      const target = prev.find((x: any) => String(x.question_key) === key)
      if (!target) return prev
      const inc = prev.filter((x: any) => x.included && String(x.question_key) !== key)
      const exc = prev.filter((x: any) => !x.included && String(x.question_key) !== key)
      if (include) return [...inc, { ...target, included: true }, ...exc]
      return [...inc, ...exc, { ...target, included: false, must_teach: false }]
    })
  }

  const movePick = (key: string, delta: number) => {
    setPickItems((prev) => {
      const inc = prev.filter((x: any) => x.included)
      const exc = prev.filter((x: any) => !x.included)
      const i = inc.findIndex((x: any) => String(x.question_key) === key)
      const j = i + delta
      if (i < 0 || j < 0 || j >= inc.length) return prev
      const next = [...inc]
      ;[next[i], next[j]] = [next[j], next[i]]
      return [...next, ...exc]
    })
  }

  const toggleMustTeach = (key: string) => {
    setPickItems((prev) => prev.map((x: any) => String(x.question_key) === key
      ? { ...x, must_teach: !x.must_teach, included: true }
      : x))
  }

  const saveSelection = async () => {
    if (!review) return
    const included = pickItems.filter((x: any) => x.included)
    if (!included.length) { message.warning(t('present.pickAtLeastOne')); return }
    setSelectSaving(true)
    const currentKey = item?.question_key
    try {
      const payload = [
        ...included.map((x: any, i: number) => ({
          question_key: x.question_key, included: true, must_teach: !!x.must_teach, sort_order: i,
        })),
        ...pickItems.filter((x: any) => !x.included).map((x: any, i: number) => ({
          question_key: x.question_key, included: false, must_teach: false, sort_order: 1000 + i,
        })),
      ]
      const fresh = await updateReview(review.id, { items: payload })
      setReview(fresh)
      setSelectOpen(false)
      setNewlyEligible([])
      aiTried.current = false
      const nextItems = (fresh.items || []).filter((x: any) => x.included)
      const idx = nextItems.findIndex((x: any) => x.question_key === currentKey)
      setCurrent(idx >= 0 ? idx : 0)
      setShowData(false); setShowAnswer(false); setShowExplain(false); setShowVariant(false)
      message.success(t('present.saved'))
    } catch (e: any) {
      message.error(String(e?.response?.data?.detail || e?.message || t('present.saveFailed')))
    } finally {
      setSelectSaving(false)
    }
  }

  const restoreRecommended = async () => {
    if (!review) return
    setSelectSaving(true)
    const currentKey = item?.question_key
    try {
      const fresh = await reselectReview(review.id, review.mode === 'full' ? 'full' : 'quick')
      setReview(fresh)
      setSelectOpen(false)
      setNewlyEligible([])
      aiTried.current = false
      const nextItems = (fresh.items || []).filter((x: any) => x.included)
      const idx = nextItems.findIndex((x: any) => x.question_key === currentKey)
      setCurrent(idx >= 0 ? idx : 0)
      setShowData(false); setShowAnswer(false); setShowExplain(false); setShowVariant(false)
      message.success(t('present.saved'))
    } catch (e: any) {
      message.error(String(e?.response?.data?.detail || e?.message || t('present.saveFailed')))
    } finally {
      setSelectSaving(false)
    }
  }

  const pickedDraft = useMemo(() => pickItems.filter((x: any) => x.included), [pickItems])
  const unpickedDraft = useMemo(() => pickItems.filter((x: any) => !x.included), [pickItems])

  const exportDocx = async () => {
    if (!review) return
    try {
      await downloadAuthedFile(`/api/reviews/${review.id}/export.docx`, `评讲稿-${review.title || review.id}.docx`)
    } catch (e: any) {
      message.error(String(e?.detail || e?.message || t('present.exportFailed')))
    }
  }

  useEffect(() => {
    const handler = (e: KeyboardEvent) => {
      if (e.defaultPrevented) return
      const target = e.target as HTMLElement | null
      if (e.key === 'Escape') {
        if (blank) { setBlank(false); return }
        if (notesPromptOpen) { setNotesPromptOpen(false); return }
        if (notesOpen) { setNotesOpen(false); return }
        if (overviewOpen) { setOverviewOpen(false); return }
        if (selectOpen) { setSelectOpen(false); return }
        if (finishOpen) { setFinishOpen(false); return }
        return
      }
      if (blank) { setBlank(false); return }
      // 按钮 / 链接 / 输入框里的 Enter、空格必须先交给控件本身；
      // 弹窗和抽屉打开时也不让翻页快捷键穿透。
      if (target?.closest('input, textarea, select, button, a, [role="button"], [contenteditable="true"], .ant-modal, .ant-drawer')) return
      if (notesPromptOpen || notesOpen || overviewOpen || selectOpen || finishOpen) return
      if (e.repeat) return
      if (e.key === 'ArrowRight' || e.key === 'PageDown' || e.key === 'Enter' || e.key === ' ') {
        e.preventDefault(); go(1); return
      }
      if (e.key === 'ArrowLeft' || e.key === 'PageUp' || e.key === 'Backspace') {
        e.preventDefault(); go(-1); return
      }
      const k = e.key.toLowerCase()
      if (k === 'd') { setShowData((v) => !v); return }
      if (k === 'a') { setShowAnswer((v) => !v); return }
      if (k === 'e' || k === 'm') { setShowExplain((v) => !v); return }
      if (k === 'v') { toggleVariant(); return }
      if (k === 'f') { void toggleFullscreen(); return }
      if (k === 'b') { setBlank(true); return }
      if (k === 'n') { promptNotes(); return }
      if (k === 't') { markTaught(); return }
    }
    window.addEventListener('keydown', handler)
    return () => window.removeEventListener('keydown', handler)
  }, [blank, notesPromptOpen, notesOpen, overviewOpen, selectOpen, finishOpen, go, toggleVariant, promptNotes, markTaught])

  // 第二屏：主屏只推送状态，副屏只发命令；不经过服务端。
  // 写入 ref 放在 effect 里：render 阶段只读派生值，避免 React 并发渲染下读到半成品。
  useEffect(() => {
    const nextItem = items[current + 1] || null
    liveRef.current = {
      reviewId: review?.id,
      title: review?.title,
      classScope: review?.class_scope,
      mode: review?.mode,
      current,
      total: items.length,
      item,
      stats: item?.stats || {},
      ai: item?.ai || {},
      teacherNote: item?.teacher_note || '',
      taught: !!item?.taught_at,
      taughtCount,
      totalSeconds,
      questionSeconds,
      panels: { data: showData, answer: showAnswer, explain: showExplain },
      next: nextItem ? {
        text: nextItem.snapshot?.text || '',
        correct_rate: nextItem.stats?.correct_rate ?? 0,
        knowledge_points: nextItem.snapshot?.knowledge_points || '',
      } : null,
    }
    cmdRef.current = { go, markTaught, finish, setShowData, setShowAnswer, setShowExplain }
  }, [items, current, review?.id, review?.title, review?.class_scope, review?.mode,
      item, taughtCount, totalSeconds, questionSeconds, showData, showAnswer, showExplain,
      go, markTaught, finish])

  useEffect(() => {
    if (typeof BroadcastChannel === 'undefined' || !review?.id) return
    const ch = new BroadcastChannel('smartkb-review')
    const push = () => ch.postMessage({ type: 'state', ...liveRef.current })
    ch.onmessage = (e) => {
      const msg = e.data
      if (Number(msg?.reviewId) !== Number(review.id)) return
      if (msg?.type === 'hello') {
        push()
        return
      }
      if (msg?.type !== 'cmd') return
      const cmd = cmdRef.current
      if (msg.cmd === 'prev') cmd.go?.(-1)
      else if (msg.cmd === 'next') cmd.go?.(1)
      else if (msg.cmd === 'data') cmd.setShowData?.((v: boolean) => !v)
      else if (msg.cmd === 'answer') cmd.setShowAnswer?.((v: boolean) => !v)
      else if (msg.cmd === 'explain') cmd.setShowExplain?.((v: boolean) => !v)
      else if (msg.cmd === 'taught') cmd.markTaught?.(false)
      else if (msg.cmd === 'finish') void cmd.finish?.()
      else if (msg.cmd === 'reload') void load()
    }
    push()
    const timer = window.setInterval(push, 1000)
    return () => {
      window.clearInterval(timer)
      ch.close()
    }
  }, [review?.id, load])

  if (loading) {
    return <div className="pr-root pr-center"><Spin size="large" /><div className="pr-muted">{t('present.loading')}</div></div>
  }
  if (error) {
    return (
      <div className="pr-root pr-center">
        <Empty description={error} />
        <Space style={{ marginTop: 16 }}>
          <Button onClick={() => void load()}>{t('present.retry')}</Button>
          <Button onClick={() => navigate(-1)}>{t('present.exit')}</Button>
        </Space>
      </div>
    )
  }
  if (!review) return null

  const st = review.stats || {}
  const overlayClass = light ? 'pr-portal pr-portal-light' : 'pr-portal'
  const lowSample = isLowSample(st)
  const scopeClasses = review.class_scope ? [review.class_scope] : (review.classes || [])
  const expectedCount = Number(st.expected_count || 0)
  return (
    <div className={`pr-root ${light ? 'pr-light' : ''}`}>
      <header className="pr-head">
        <Space size={10} wrap className="pr-head-title">
          <Tag className="pr-tag">{review.source_label}</Tag>
          <Typography.Text strong className="pr-title">{review.title}</Typography.Text>
          {review.class_scope ? <Tag>{review.class_scope}</Tag> : null}
          <Tag color="blue">{review.mode === 'full' ? t('present.modeFull') : t('present.modeQuick')}</Tag>
        </Space>
        <Space size={6} wrap>
          <ClassLiveWatchControl
            activity="review" compact live={live}
            grade={review.grade || ''} cls={review.class_scope || ''}
            ready={liveReady}
            disabledHint={t('present.liveNeedClass')}
          />
          <Tag className="pr-timer">{fmtTime(totalSeconds)}</Tag>
          <Tooltip title={t('present.overview')}>
            <Button size="small" className="pr-icon-btn" aria-label={t('present.overview')} icon={<BookOutlined />} onClick={() => setOverviewOpen(true)} />
          </Tooltip>
          <Tooltip title={t('present.pickQuestions')}>
            <Button size="small" className="pr-icon-btn" aria-label={t('present.pickQuestions')} icon={<AppstoreOutlined />} onClick={openSelect} />
          </Tooltip>
          <Tooltip title={t('present.theme')}>
            <Button size="small" className="pr-icon-btn" aria-label={t('present.theme')} icon={<BgColorsOutlined />} onClick={() => setLight((v) => !v)} />
          </Tooltip>
          <Tooltip title={t('present.presenter')}>
            <Button size="small" className="pr-icon-btn" aria-label={t('present.presenter')} icon={<DesktopOutlined />} onClick={openPresenter} />
          </Tooltip>
          <Tooltip title={t('present.fullscreen')}>
            <Button size="small" className="pr-icon-btn" aria-label={t('present.fullscreen')} icon={<FullscreenOutlined />} onClick={() => void toggleFullscreen()} />
          </Tooltip>
          <Button size="small" danger icon={<CloseOutlined />} onClick={() => navigate(-1)}>{t('present.exit')}</Button>
        </Space>
      </header>

      <div className="pr-progress">
        {items.length > 0 ? (
          <>
            {items.map((x: any, i: number) => (
              <button
                key={x.question_key}
                type="button"
                className={`pr-dot ${i === current ? 'active' : ''} ${x.taught_at ? 'done' : ''}`}
                onClick={() => {
                  setCurrent(i); setShowData(false); setShowAnswer(false); setShowExplain(false)
                  setShowVariant(false); setRevealedVariants({}); setNotesOpen(false)
                }}
              >
                {i + 1}
              </button>
            ))}
            <span className="pr-muted">{t('present.progress', { current: current + 1, total: items.length })}</span>
          </>
        ) : <span className="pr-muted">{t('present.noItemsProgress')}</span>}
      </div>

      {newlyEligible.length > 0 ? (
        <div className="pr-update-bar" role="status">
          <span>{t('present.newQuestions', { n: newlyEligible.length })}</span>
          <Space size={6}>
            <Button size="small" type="primary" onClick={() => void includeNewly()}>{t('present.includeNew')}</Button>
            <Button size="small" type="text" onClick={() => setNewlyEligible([])}>{t('present.ignore')}</Button>
          </Space>
        </div>
      ) : null}

      <main className="pr-main">
        {items.length === 0 ? (
          <div className="pr-card pr-empty">
            <CheckCircleOutlined className="pr-empty-icon" />
            <h2>{t('present.noItemsTitle')}</h2>
            <p className="pr-muted">{t('present.noItemsHint')}</p>
            <Space wrap>
              <Button type="primary" icon={<AppstoreOutlined />} onClick={openSelect}>{t('present.pickQuestions')}</Button>
              <Button icon={<BookOutlined />} onClick={() => setOverviewOpen(true)}>{t('present.overview')}</Button>
              <Button icon={<DownloadOutlined />} onClick={() => void exportDocx()}>{t('present.exportDocx')}</Button>
              <Button onClick={() => navigate(-1)}>{t('present.exit')}</Button>
            </Space>
          </div>
        ) : (
          <div
            className={`pr-card ${(showData || showAnswer || showExplain || showVariant) ? 'pr-card-split' : ''}`}
            style={{ '--pr-scale': scale } as any}
          >
            <div className="pr-qmeta">
              <Space size={8} wrap>
                <Tag color="geekblue">{t('present.questionN', { n: current + 1 })}</Tag>
                <Tag>{typeLabel(snap.type)}</Tag>
                <Tag>{t('present.score', { score: snap.score })}</Tag>
                {stats.pending_count > 0 ? <Tag color="blue">{t('present.pending', { n: stats.pending_count })}</Tag> : null}
                {item.taught_at ? <Tag color="green">{t('present.taught')}</Tag> : null}
                {item.taught_at ? (
                  <Button type="text" size="small" className="pr-undo-btn" onClick={() => void unmarkTaught()}>
                    {t('present.unmarkTaught')}
                  </Button>
                ) : null}
              </Space>
              <Space size={4}>
                <Button size="small" icon={<MinusOutlined />} aria-label={t('present.shrink')} onClick={() => setScale((v) => Math.max(0.8, Number((v - 0.1).toFixed(1))))} />
                <span className="pr-muted">{Math.round(scale * 100)}%</span>
                <Button size="small" icon={<PlusOutlined />} aria-label={t('present.enlarge')} onClick={() => setScale((v) => Math.min(1.6, Number((v + 0.1).toFixed(1))))} />
                <Tooltip title={t('present.blankHint')}><Button size="small" aria-label={t('present.blank')} icon={<EyeInvisibleOutlined />} onClick={() => setBlank(true)} /></Tooltip>
              </Space>
            </div>

            <div className="pr-stage">
              <div className="pr-stem">
                <FormulaRenderer content={snap.text || ''} />
              </div>
              <MediaDisplay svgContent={snap.svg_content} hasSvg={snap.has_svg} mediaFiles={snap.media_files} size="large" />

              {options.length > 0 && (
                <div className="pr-options">
                  {options.map((opt) => {
                    const correct = isCorrectOption(snap, opt.key, opt.text, options)
                    return (
                      <div key={opt.key} className={`pr-option ${showAnswer && correct ? 'correct' : ''}`}>
                        <span className="pr-option-key">{opt.key}</span>
                        <span className="pr-option-text"><FormulaRenderer content={opt.text} inline /></span>
                        {showAnswer && correct ? <CheckCircleOutlined className="pr-correct-icon" /> : null}
                      </div>
                    )
                  })}
                </div>
              )}
            </div>

            {(showData || showAnswer || showExplain || showVariant) ? (
              <aside className="pr-side">
                {showData && (() => {
                  const gradedTotal = Number(stats.total_count) || 0
                  return (
                    <div className="pr-panel">
                      <div className="pr-panel-title"><ThunderboltOutlined /> {t('present.dataTitle')}</div>
                      <div className="pr-data-head">
                        <div className="pr-big">{stats.correct_rate ?? 0}%</div>
                        <div className="pr-muted">{t('present.answered', { correct: stats.correct_count ?? 0, total: gradedTotal })}</div>
                      </div>
                      {Object.keys(stats.option_stats || {}).length > 0 ? (
                        <div className="pr-bars">
                          {Object.entries(stats.option_stats || {}).map(([key, count]: any) => {
                            const rawCount = Number(count) || 0
                            const pct = gradedTotal > 0 ? Math.min(100, Math.round(rawCount / gradedTotal * 100)) : 0
                            const correct = showAnswer && isCorrectOption(snap, key, options.find((o) => o.key === key)?.text || '', options)
                            return (
                              <div key={key} className="pr-bar-row">
                                <span className="pr-bar-key">{key}</span>
                                <div className="pr-bar-track"><div className={`pr-bar-fill ${correct ? 'correct' : ''}`} style={{ width: `${pct}%` }} /></div>
                                <span className="pr-bar-num">{rawCount}{gradedTotal > 0 ? ` · ${pct}%` : ''}</span>
                              </div>
                            )
                          })}
                        </div>
                      ) : (
                        <div className="pr-clusters">
                          {(stats.answer_clusters || []).map((x: any) => (
                            <Tag key={x.answer}>{clip(x.answer, 28)} × {x.count}</Tag>
                          ))}
                        </div>
                      )}
                      <div className="pr-muted pr-bar-hint">{t('present.barHint')}</div>
                      <div className="pr-wrong">
                        <span className="pr-muted">{t('present.typicalWrong')}：</span>
                        {(stats.wrong_answers || []).length ? (stats.wrong_answers || []).slice(0, 3).map((w: any) => (
                          <Tag key={w.answer} color="volcano">{clip(w.answer, 24)} × {w.count}</Tag>
                        )) : <span className="pr-muted">{t('present.noWrong')}</span>}
                      </div>
                    </div>
                  )
                })()}

                {showAnswer && (
                  <div className="pr-panel pr-answer">
                    <div className="pr-panel-title"><CheckCircleOutlined /> {t('present.answerTitle')}</div>
                    <div className="pr-answer-text"><FormulaRenderer content={String(snap.answer || '-')} /></div>
                  </div>
                )}

                {showExplain && (
                  <div className="pr-panel">
                    <div className="pr-panel-title"><BulbOutlined /> {t('present.explainTitle')}</div>
                    {snap.explanation ? (
                      <div className="pr-explain"><FormulaRenderer content={snap.explanation} /></div>
                    ) : <div className="pr-muted">{t('present.noExplanation')}</div>}
                    <div className="pr-ai">
                      <div className="pr-ai-head">
                        <span><RobotOutlined /> {t('present.aiTitle')}</span>
                        {aiBusy ? <Tag color="processing">{t('present.aiThinking')}</Tag> : null}
                        {!item.ai?.diagnosis && !aiBusy ? (
                          <Button size="small" icon={<RobotOutlined />} onClick={() => void genOne()} disabled={aiUnavailable}>
                            {aiUnavailable ? t('present.aiDisabled') : t('present.aiGenerate')}
                          </Button>
                        ) : null}
                      </div>
                      {item.ai?.diagnosis ? (
                        <Space direction="vertical" size={8} style={{ width: '100%' }}>
                          <div><b>{t('present.diagnosis')}：</b><FormulaRenderer content={tidyMathText(item.ai.diagnosis)} inline /></div>
                          {(item.ai.error_types || []).length ? (
                            <Space wrap>{(item.ai.error_types || []).map((x: any) => <Tag key={x.type} color="orange">{x.type}</Tag>)}</Space>
                          ) : null}
                          {(item.ai.teaching_steps || []).length ? (
                            <div>
                              <b>{t('present.teachingSteps')}：</b>
                              <ol className="pr-steps">{(item.ai.teaching_steps || []).map((x: string, i: number) => <li key={i}><FormulaRenderer content={tidyMathText(x)} inline /></li>)}</ol>
                            </div>
                          ) : null}
                          {item.ai.key_question ? <div><b>{t('present.keyQuestion')}：</b><FormulaRenderer content={tidyMathText(item.ai.key_question)} inline /></div> : null}
                          {(item.ai.board_notes || []).length ? <div><b>{t('present.boardNotes')}：</b><FormulaRenderer content={tidyMathText((item.ai.board_notes || []).join('；'))} inline /></div> : null}
                        </Space>
                      ) : <div className="pr-muted">{aiBusy ? t('present.aiThinking') : t('present.aiEmpty')}</div>}
                    </div>
                    {item.teacher_note ? <div className="pr-note"><b>{t('present.teacherNote')}：</b><FormulaRenderer content={tidyMathText(item.teacher_note)} inline /></div> : null}
                  </div>
                )}

                {showVariant && (
                  <div className="pr-panel">
                    <div className="pr-panel-title"><SendOutlined /> {t('present.variantTitle')}</div>
                    {variantLoading ? <Spin /> : variants.length ? (
                      <Space direction="vertical" size={10} style={{ width: '100%' }}>
                        {variants.map((v: any) => {
                          const vid = String(v.id)
                          const revealed = !!revealedVariants[vid]
                          return (
                            <div key={vid} className="pr-variant">
                              <div><Tag>{typeLabel(v.type)}</Tag> <Tag>{v.knowledge_points}</Tag></div>
                              <div className="pr-variant-text"><FormulaRenderer content={v.question_text || ''} /></div>
                              {revealed ? (
                                <div className="pr-variant-answer">
                                  <span className="pr-muted">{t('present.answerTitle')}：</span>
                                  <FormulaRenderer content={tidyMathText(v.correct_answer)} inline />
                                  <Button type="link" size="small" onClick={() => setRevealedVariants((p) => ({ ...p, [vid]: false }))}>
                                    {t('present.hideVariantAnswer')}
                                  </Button>
                                </div>
                              ) : (
                                <Button size="small" onClick={() => setRevealedVariants((p) => ({ ...p, [vid]: true }))}>
                                  {t('present.showVariantAnswer')}
                                </Button>
                              )}
                            </div>
                          )
                        })}
                      </Space>
                    ) : <div className="pr-muted">{t('present.variantEmpty')}</div>}
                  </div>
                )}
              </aside>
            ) : null}
          </div>
        )}
      </main>

      {items.length > 0 ? (
        <footer className="pr-foot">
          <Space size={6} wrap>
            <Button icon={<LeftOutlined />} onClick={() => go(-1)} disabled={current <= 0}>{t('present.prev')}</Button>
            <Button icon={<ThunderboltOutlined />} onClick={() => setShowData((v) => !v)} type={showData ? 'primary' : 'default'}>
              {showData ? t('present.hideData') : t('present.data')}
            </Button>
            <Button icon={<CheckCircleOutlined />} onClick={() => { setShowAnswer((v) => !v); setShowExplain(false) }} type={showAnswer ? 'primary' : 'default'}>
              {showAnswer ? t('present.hideAnswer') : t('present.answer')}
            </Button>
            <Button icon={<BulbOutlined />} onClick={() => setShowExplain((v) => !v)} type={showExplain ? 'primary' : 'default'}>
              {showExplain ? t('present.hideExplain') : t('present.explain')}
            </Button>
            <Button icon={<SendOutlined />} onClick={toggleVariant} type={showVariant ? 'primary' : 'default'}>{t('present.variant')}</Button>
            <Button icon={<CheckCircleOutlined />} onClick={() => markTaught(false)} disabled={!item || !!item.taught_at}>{t('present.markTaught')}</Button>
          </Space>
          <Space size={6}>
            <Button
              type={current >= items.length - 1 ? 'primary' : 'default'}
              icon={current >= items.length - 1 ? <CheckCircleOutlined /> : undefined}
              onClick={() => void finish()}
            >
              {t('present.finish')}
            </Button>
            <Button
              type="primary"
              icon={<RightOutlined />}
              onClick={() => go(1)}
              disabled={current >= items.length - 1}
            >
              {t('present.next')}
            </Button>
          </Space>
        </footer>
      ) : null}

      <Drawer
        title={t('present.pickTitle')}
        open={selectOpen}
        onClose={() => { if (!selectSaving) setSelectOpen(false) }}
        width={520}
        rootClassName={overlayClass}
        extra={(
          <Space size={8}>
            <Popconfirm
              title={t('present.pickRecommendedConfirm')}
              onConfirm={() => void restoreRecommended()}
              disabled={selectSaving}
            >
              <Button size="small" icon={<ReloadOutlined />} disabled={selectSaving}>{t('present.pickRecommended')}</Button>
            </Popconfirm>
            <Button type="primary" size="small" loading={selectSaving} disabled={!pickedDraft.length} onClick={() => void saveSelection()}>
              {t('present.pickSave')}
            </Button>
          </Space>
        )}
      >
        <div className="pr-pick-hint">{t('present.pickHint')}</div>
        <div className="pr-pick-section-title">{t('present.pickSelected', { n: pickedDraft.length })}</div>
        {pickedDraft.length ? pickedDraft.map((x: any, idx: number) => (
          <div key={x.question_key} className="pr-pick-row">
            <Checkbox checked onChange={(e) => togglePick(String(x.question_key), e.target.checked)} />
            <div className="pr-pick-main">
              <div className="pr-pick-head">
                <b>{idx + 1}.</b>
                <Tag>{typeLabel(x.snapshot?.type)}</Tag>
                <Tag>{Number(x.stats?.correct_rate ?? 0)}%</Tag>
                {Number(x.stats?.pending_count || 0) > 0 ? <Tag color="blue">{t('present.pending', { n: x.stats.pending_count })}</Tag> : null}
                {x.taught_at ? <Tag color="green">{t('present.taught')}</Tag> : null}
              </div>
              <div className="pr-pick-text">{clip(x.snapshot?.text, 80)}</div>
            </div>
            <Space size={2}>
              <Tooltip title={t('present.pickMustTeach')}>
                <Button
                  size="small"
                  type={x.must_teach ? 'primary' : 'text'}
                  icon={x.must_teach ? <StarFilled /> : <StarOutlined />}
                  aria-label={t('present.pickMustTeach')}
                  onClick={() => toggleMustTeach(String(x.question_key))}
                />
              </Tooltip>
              <Button
                size="small" icon={<ArrowUpOutlined />} aria-label={t('present.moveUp')}
                disabled={idx === 0} onClick={() => movePick(String(x.question_key), -1)}
              />
              <Button
                size="small" icon={<ArrowDownOutlined />} aria-label={t('present.moveDown')}
                disabled={idx === pickedDraft.length - 1} onClick={() => movePick(String(x.question_key), 1)}
              />
            </Space>
          </div>
        )) : <div className="pr-muted">{t('present.pickEmptySelected')}</div>}

        <div className="pr-pick-section-title" style={{ marginTop: 18 }}>
          {t('present.pickAvailable', { n: unpickedDraft.length })}
        </div>
        {unpickedDraft.length ? unpickedDraft.map((x: any) => (
          <div key={x.question_key} className="pr-pick-row pr-pick-row-off">
            <Checkbox checked={false} onChange={(e) => togglePick(String(x.question_key), e.target.checked)} />
            <div className="pr-pick-main">
              <div className="pr-pick-head">
                <Tag>{typeLabel(x.snapshot?.type)}</Tag>
                <Tag>{Number(x.stats?.correct_rate ?? 0)}%</Tag>
                {Number(x.stats?.pending_count || 0) > 0 ? <Tag color="blue">{t('present.pending', { n: x.stats.pending_count })}</Tag> : null}
                {Number(x.stats?.review_value || 0) > 0 ? <Tag color="orange">{t('present.priority')}</Tag> : null}
              </div>
              <div className="pr-pick-text">{clip(x.snapshot?.text, 80)}</div>
            </div>
            <Button size="small" onClick={() => togglePick(String(x.question_key), true)}>{t('present.include')}</Button>
          </div>
        )) : <div className="pr-muted">{t('present.pickEmptyAvailable')}</div>}
      </Drawer>

      <Drawer
        title={t('present.notes')}
        open={notesOpen}
        onClose={() => setNotesOpen(false)}
        width={420}
        rootClassName={overlayClass}
        extra={(
          <Space size={8}>
            <Segmented
              size="small"
              value={notesPreview ? 'preview' : 'edit'}
              onChange={(v) => setNotesPreview(v === 'preview')}
              options={[
                { label: t('present.preview'), value: 'preview' },
                { label: t('present.edit'), value: 'edit' },
              ]}
            />
            <Button type="primary" size="small" onClick={() => void saveNotes()}>{t('present.save')}</Button>
          </Space>
        )}
      >
        {item ? (
          <>
            <Alert type="warning" showIcon message={t('present.notesOnMainWarn')} style={{ marginBottom: 12 }} />
            {notesPreview ? (
              <Space direction="vertical" size={14} style={{ width: '100%' }}>
                <NotePreview label={t('present.diagnosis')} content={draft.diagnosis} />
                <div>
                  <div className="pr-field-label">{t('present.teachingSteps')}</div>
                  {(draft.steps || []).some((x: string) => String(x || '').trim()) ? (
                    (draft.steps || []).map((step: string, i: number) => String(step || '').trim() ? (
                      <div key={i} className="pr-preview-step">
                        <b>{t('present.stepN', { n: i + 1 })}</b>
                        <FormulaRenderer content={step} breaks components={NOTE_MD_COMPONENTS as any} />
                      </div>
                    ) : null)
                  ) : <span className="pr-muted">—</span>}
                </div>
                <NotePreview label={t('present.keyQuestion')} content={draft.key_question} />
                <NotePreview label={t('present.boardNotes')} content={draft.board_notes} />
                <NotePreview label={t('present.teacherNote')} content={draft.teacher_note} />
                <div className="pr-muted" style={{ fontSize: 12 }}>{t('present.previewHint')}</div>
              </Space>
            ) : (
              <Space direction="vertical" size={12} style={{ width: '100%' }}>
                <div>
                  <div className="pr-field-label">{t('present.diagnosis')}</div>
                  <Input.TextArea rows={3} value={draft.diagnosis} onChange={(e) => setDraft((d: any) => ({ ...d, diagnosis: e.target.value }))} />
                </div>
                {(draft.steps || []).map((step: string, i: number) => (
                  <div key={i}>
                    <div className="pr-field-label">{t('present.stepN', { n: i + 1 })}</div>
                    <Input.TextArea rows={2} value={step}
                      onChange={(e) => setDraft((d: any) => ({ ...d, steps: d.steps.map((x: string, j: number) => j === i ? e.target.value : x) }))} />
                  </div>
                ))}
                <div>
                  <div className="pr-field-label">{t('present.keyQuestion')}</div>
                  <Input value={draft.key_question} onChange={(e) => setDraft((d: any) => ({ ...d, key_question: e.target.value }))} />
                </div>
                <div>
                  <div className="pr-field-label">{t('present.boardNotes')}</div>
                  <Input.TextArea rows={3} value={draft.board_notes} onChange={(e) => setDraft((d: any) => ({ ...d, board_notes: e.target.value }))} />
                </div>
                <div>
                  <div className="pr-field-label">{t('present.teacherNote')}</div>
                  <Input.TextArea rows={3} value={draft.teacher_note} onChange={(e) => setDraft((d: any) => ({ ...d, teacher_note: e.target.value }))} />
                </div>
                <div className="pr-muted" style={{ fontSize: 12 }}>{t('present.editHint')}</div>
              </Space>
            )}
          </>
        ) : null}
      </Drawer>

      <Drawer
        title={t('present.overviewTitle')}
        open={overviewOpen}
        onClose={() => setOverviewOpen(false)}
        width={440}
        rootClassName={overlayClass}
      >
        <div className="pr-stat-grid">
          <div><div className="pr-stat-num">{st.submitted_count ?? 0}</div><div className="pr-muted">{t('present.submitted')}</div></div>
          <div><div className="pr-stat-num">{st.graded_count ?? 0}</div><div className="pr-muted">{t('present.graded')}</div></div>
          <div><div className="pr-stat-num">{st.avg_rate ?? '-'}%</div><div className="pr-muted">{t('present.avgRate')}</div></div>
          <div><div className="pr-stat-num">{st.pass_rate ?? '-'}%</div><div className="pr-muted">{t('present.passRate')}</div></div>
        </div>
        {lowSample ? (
          <Alert
            type="warning" showIcon style={{ marginTop: 12 }}
            message={t('present.sampleLow', { graded: st.graded_count ?? 0, expected: expectedCount || 0 })}
          />
        ) : null}
        <div className="pr-overview-meta">
          {expectedCount > 0
            ? t('present.overviewMeta', { submitted: st.submitted_count ?? 0, graded: st.graded_count ?? 0, expected: expectedCount })
            : t('present.overviewMetaNoExpected', { submitted: st.submitted_count ?? 0, graded: st.graded_count ?? 0 })}
          {Number(st.pending_count || 0) > 0 ? ` · ${t('present.pending', { n: st.pending_count })}` : ''}
        </div>
        <Space wrap style={{ marginTop: 10 }}>
          <Button size="small" icon={<ReloadOutlined />} loading={refreshBusy} onClick={() => void refreshData()}>
            {t('present.refreshData')}
          </Button>
          <Button size="small" icon={<DownloadOutlined />} onClick={() => void exportDocx()}>{t('present.exportDocx')}</Button>
        </Space>
        <div style={{ marginTop: 16 }}>
          <div className="pr-field-label">{t('present.weakPoints')}</div>
          <Space wrap>{(review.weak_points || []).map((w: any) => <Tag key={w.name}>{w.name}</Tag>)}</Space>
        </div>
        <div style={{ marginTop: 16 }}>
          <div className="pr-field-label">{review.class_scope ? t('present.classScope') : t('present.classes')}</div>
          <Space wrap>{scopeClasses.map((c: string) => <Tag key={c}>{c}</Tag>)}</Space>
        </div>
        {review.source_type === 'exam' ? (
          <div style={{ marginTop: 18 }}>
            <div className="pr-field-label">{t('present.overallAnalysis')}</div>
            {waReport ? (
              <>
                {waCount > 0 ? <div className="pr-muted" style={{ fontSize: 12, marginBottom: 6 }}>{t('present.analysisCount', { n: waCount })}</div> : null}
                <div className="pr-overall-report"><FormulaRenderer content={waReport} /></div>
                <Space wrap style={{ marginTop: 8 }}>
                  <Button size="small" icon={<DownloadOutlined />}
                    onClick={() => {
                      const qs = review.class_scope ? `?class_scope=${encodeURIComponent(review.class_scope)}` : ''
                      void downloadAuthedFile(`/api/exams/${review.source_id}/wrong-analysis/export${qs}`, 'wrong-analysis.docx').catch(() => message.error(t('present.exportFailed')))
                    }}>
                    {t('present.exportAnalysis')}
                  </Button>
                  <Button size="small" loading={waLoading} onClick={() => void loadOverallAnalysis()}>{t('present.regenerateAnalysis')}</Button>
                </Space>
              </>
            ) : (
              <Button size="small" icon={<RobotOutlined />} loading={waLoading} onClick={() => void loadOverallAnalysis()}>
                {t('present.generateAnalysis')}
              </Button>
            )}
            {waError ? <Alert type="warning" showIcon message={waError} style={{ marginTop: 8 }} /> : null}
          </div>
        ) : null}
      </Drawer>

      <Modal
        title={t('present.notesPromptTitle')}
        open={notesPromptOpen}
        onCancel={() => setNotesPromptOpen(false)}
        rootClassName={overlayClass}
        footer={[
          <Button key="cancel" onClick={() => setNotesPromptOpen(false)}>{t('present.cancel')}</Button>,
          <Button key="presenter" icon={<DesktopOutlined />} onClick={() => { setNotesPromptOpen(false); openPresenter() }}>
            {t('present.openPresenter')}
          </Button>,
          <Button key="go" type="primary" onClick={() => { setNotesPromptOpen(false); openNotes() }}>
            {t('present.openNotesAnyway')}
          </Button>,
        ]}
      >
        <div>{t('present.notesPromptBody')}</div>
      </Modal>

      <Modal
        title={t('present.finishTitle')}
        open={finishOpen}
        onCancel={() => setFinishOpen(false)}
        rootClassName={overlayClass}
        footer={[
          <Button key="close" onClick={() => setFinishOpen(false)}>{t('present.close')}</Button>,
          <Button key="export" icon={<DownloadOutlined />} onClick={() => void exportDocx()}>{t('present.exportDocx')}</Button>,
          <Button key="exit" type="primary" onClick={() => navigate(-1)}>{t('present.exit')}</Button>,
        ]}
      >
        <Space direction="vertical" size={10} style={{ width: '100%' }}>
          <div>{t('present.covered', { done: taughtCount, total: items.length })}</div>
          {finishUntaught > 0 ? (
            <Alert type="warning" showIcon message={t('present.untaughtWarn', { n: finishUntaught })} />
          ) : null}
          <div>{t('present.totalTime')}：{fmtTime(totalSeconds)}</div>
          <div>{t('present.avgRate')}：{st.avg_rate ?? '-'}% · {t('present.passRate')}：{st.pass_rate ?? '-'}%</div>
          <div className="pr-muted">{t('present.exportHint')}</div>
        </Space>
      </Modal>

      {blank ? <div className="pr-blank" onClick={() => setBlank(false)}><span>{t('present.blankHint')}</span></div> : null}
    </div>
  )
}

const NOTE_MD_COMPONENTS = {
  img: ({ src, alt }: any) => {
    const raw = String(src || '')
    const resolved = /^(https?:|data:|blob:)/i.test(raw) ? raw : authedFileUrl(raw)
    return <img src={resolved} alt={alt || ''} style={{ maxWidth: '100%', maxHeight: 260, borderRadius: 8, margin: '6px 0' }} />
  },
}

function NotePreview({ label, content }: { label: string; content?: string }) {
  const text = String(content || '').trim()
  return (
    <div>
      <div className="pr-field-label">{label}</div>
      {text ? (
        <div className="pr-preview-body">
          {text.split(/\r?\n/).filter((line) => line.trim()).map((line, i) => (
            <div key={i}>
              <FormulaRenderer content={tidyMathText(line)} breaks components={NOTE_MD_COMPONENTS as any} />
            </div>
          ))}
        </div>
      ) : <span className="pr-muted">—</span>}
    </div>
  )
}
