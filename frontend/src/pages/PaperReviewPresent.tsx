import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { useNavigate, useParams } from 'react-router-dom'
import {
  Button, Drawer, Empty, Input, Modal, Segmented, Space, Spin, Tag, Tooltip, Typography, message,
} from 'antd'
import {
  BgColorsOutlined, BookOutlined, BulbOutlined,
  CheckCircleOutlined, CloseOutlined, DesktopOutlined, DownloadOutlined, EditOutlined,
  EyeInvisibleOutlined, FullscreenOutlined, LeftOutlined, MinusOutlined,
  PlusOutlined, RightOutlined, RobotOutlined, SendOutlined, ThunderboltOutlined,
} from '@ant-design/icons'
import { useTranslation } from 'react-i18next'
import FormulaRenderer from '../components/FormulaRenderer'
import MediaDisplay from '../components/MediaDisplay'
import { authedFileUrl } from '../api/client'
import { tidyMathText } from '../utils/reviewMath'
import { downloadAuthedFile } from '../utils/downloadBlob'
import { pollAiTaskWithProgress } from '../api/aiTask'
import { generateReviewAi, getReview, getVariantCandidates, updateReview } from '../api/reviews'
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

function isCorrectOption(snap: any, key: string, text: string) {
  const answer = String(snap?.answer || '').trim()
  if (!answer) return false
  const parts = answer.split(/[,，、;；\s]+/).filter(Boolean)
  if (parts.some((p) => p.toUpperCase() === key.toUpperCase())) return true
  return parts.some((p) => text.trim().startsWith(p))
}

export default function PaperReviewPresent() {
  const { reviewId } = useParams()
  const navigate = useNavigate()
  const { t } = useTranslation('review')
  const rid = Number(reviewId) || 0
  const [review, setReview] = useState<any>(null)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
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
  const aiTried = useRef(false)
  const liveRef = useRef<any>({})
  const cmdRef = useRef<any>({})

  const items = useMemo(() => (review?.items || []).filter((x: any) => x.included), [review])
  const taughtCount = useMemo(() => (review?.items || []).filter((x: any) => x.included && x.taught_at).length, [review])
  const item = items[current] || null
  const snap = useMemo(() => item?.snapshot || {}, [item])
  const stats = item?.stats || {}
  const options = useMemo(() => optionEntries(snap), [snap])

  const load = useCallback(async () => {
    if (!rid) return
    setLoading(true)
    setError('')
    try {
      const data = await getReview(rid)
      setReview(data)
      if (data.status === 'draft' || data.status === 'ready') {
        updateReview(rid, { status: 'live' }).catch(() => {})
      }
    } catch (e: any) {
      setError(String(e?.response?.data?.detail || e?.message || t('present.loadFailed')))
    } finally {
      setLoading(false)
    }
  }, [rid, t])

  useEffect(() => { void load() }, [load])

  useEffect(() => {
    const timer = window.setInterval(() => {
      setTotalSeconds((v) => v + 1)
      setQuestionSeconds((v) => v + 1)
    }, 1000)
    return () => window.clearInterval(timer)
  }, [])

  useEffect(() => { setQuestionSeconds(0) }, [current])
  useEffect(() => { setVariants([]); setShowVariant(false) }, [current])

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

  const finish = useCallback(async () => {
    if (!review) return
    if (item && !item.taught_at) await markTaught()
    try {
      const fresh = await updateReview(review.id, { status: 'done' })
      setReview(fresh)
    } catch { /* 状态保存失败不挡结束页 */ }
    setFinishOpen(true)
  }, [review, item, markTaught])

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
      const target = e.target as HTMLElement | null
      if (target && ['INPUT', 'TEXTAREA', 'SELECT'].includes(target.tagName)) return
      if (e.key === 'Escape') {
        if (blank) { setBlank(false); return }
        if (notesOpen) { setNotesOpen(false); return }
        if (overviewOpen) { setOverviewOpen(false); return }
        if (finishOpen) { setFinishOpen(false); return }
        return
      }
      if (blank) { setBlank(false); return }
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
      if (k === 'v') { void openVariant(); return }
      if (k === 'f') { void toggleFullscreen(); return }
      if (k === 'b') { setBlank(true); return }
      if (k === 'n') { openNotes(); return }
      if (k === 't') { markTaught(); return }
    }
    window.addEventListener('keydown', handler)
    return () => window.removeEventListener('keydown', handler)
  }, [blank, notesOpen, overviewOpen, finishOpen, go, openVariant, openNotes, markTaught])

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
    }
    push()
    const timer = window.setInterval(push, 1000)
    return () => {
      window.clearInterval(timer)
      ch.close()
    }
  }, [review?.id])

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
  return (
    <div className={`pr-root ${light ? 'pr-light' : ''}`}>
      <header className="pr-head">
        <Space size={10} wrap>
          <Tag className="pr-tag">{review.source_label}</Tag>
          <Typography.Text strong className="pr-title">{review.title}</Typography.Text>
          {review.class_scope ? <Tag>{review.class_scope}</Tag> : null}
          <Tag color="blue">{review.mode === 'full' ? t('present.modeFull') : t('present.modeQuick')}</Tag>
        </Space>
        <Space size={6} wrap>
          <Tag className="pr-timer">{fmtTime(totalSeconds)}</Tag>
          <Tooltip title={t('present.overview')}><Button size="small" icon={<BookOutlined />} onClick={() => setOverviewOpen(true)} /></Tooltip>
          <Tooltip title={t('present.notes')}><Button size="small" icon={<EditOutlined />} onClick={openNotes} /></Tooltip>
          <Tooltip title={t('present.theme')}><Button size="small" icon={<BgColorsOutlined />} onClick={() => setLight((v) => !v)} /></Tooltip>
          <Tooltip title={t('present.presenter')}><Button size="small" icon={<DesktopOutlined />} onClick={openPresenter} /></Tooltip>
          <Tooltip title={t('present.fullscreen')}><Button size="small" icon={<FullscreenOutlined />} onClick={() => void toggleFullscreen()} /></Tooltip>
          <Button size="small" danger icon={<CloseOutlined />} onClick={() => navigate(-1)}>{t('present.exit')}</Button>
        </Space>
      </header>

      <div className="pr-progress">
        {items.map((x: any, i: number) => (
          <button
            key={x.question_key}
            type="button"
            className={`pr-dot ${i === current ? 'active' : ''} ${x.taught_at ? 'done' : ''}`}
            onClick={() => { setCurrent(i); setShowData(false); setShowAnswer(false); setShowExplain(false); setShowVariant(false); setNotesOpen(false) }}
          >
            {i + 1}
          </button>
        ))}
        <span className="pr-muted">{t('present.progress', { current: current + 1, total: items.length })}</span>
      </div>

      <main className="pr-main">
        {items.length === 0 ? (
          <div className="pr-card pr-empty">
            <CheckCircleOutlined className="pr-empty-icon" />
            <h2>{t('present.noItemsTitle')}</h2>
            <p className="pr-muted">{t('present.noItemsHint')}</p>
            <Space wrap>
              <Button icon={<BookOutlined />} onClick={() => setOverviewOpen(true)}>{t('present.overview')}</Button>
              <Button icon={<DownloadOutlined />} onClick={() => void exportDocx()}>{t('present.exportDocx')}</Button>
              <Button onClick={() => navigate(-1)}>{t('present.exit')}</Button>
            </Space>
          </div>
        ) : (
          <div className="pr-card">
            <div className="pr-qmeta">
              <Space size={8} wrap>
                <Tag color="geekblue">{t('present.questionN', { n: current + 1 })}</Tag>
                <Tag>{TYPE_LABELS[snap.type] || snap.type}</Tag>
                <Tag>{t('present.score', { score: snap.score })}</Tag>
                {stats.pending_count > 0 ? <Tag color="blue">{t('present.pending', { n: stats.pending_count })}</Tag> : null}
                {item.taught_at ? <Tag color="green">{t('present.taught')}</Tag> : null}
              </Space>
              <Space size={4}>
                <Button size="small" icon={<MinusOutlined />} onClick={() => setScale((v) => Math.max(0.8, Number((v - 0.1).toFixed(1))))} />
                <span className="pr-muted">{Math.round(scale * 100)}%</span>
                <Button size="small" icon={<PlusOutlined />} onClick={() => setScale((v) => Math.min(1.6, Number((v + 0.1).toFixed(1))))} />
                <Tooltip title={t('present.blankHint')}><Button size="small" icon={<EyeInvisibleOutlined />} onClick={() => setBlank(true)} /></Tooltip>
              </Space>
            </div>

            <div className="pr-stem" style={{ fontSize: `${scale * 1.35}rem` }}>
              <FormulaRenderer content={snap.text || ''} />
            </div>
            <MediaDisplay svgContent={snap.svg_content} hasSvg={snap.has_svg} mediaFiles={snap.media_files} size="large" />

            {options.length > 0 && (
              <div className="pr-options">
                {options.map((opt) => {
                  const correct = isCorrectOption(snap, opt.key, opt.text)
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

            {showData && (
              <div className="pr-panel">
                <div className="pr-panel-title"><ThunderboltOutlined /> {t('present.dataTitle')}</div>
                <div className="pr-data-head">
                  <div className="pr-big">{stats.correct_rate ?? 0}%</div>
                  <div className="pr-muted">{t('present.answered', { correct: stats.correct_count ?? 0, total: stats.total_count ?? 0 })}</div>
                </div>
                {Object.keys(stats.option_stats || {}).length > 0 ? (
                  <div className="pr-bars">
                    {Object.entries(stats.option_stats || {}).map(([key, count]: any) => {
                      const max = Math.max(...Object.values(stats.option_stats || {}).map((x: any) => Number(x) || 0), 1)
                      const pct = Math.round((Number(count) || 0) / max * 100)
                      const correct = isCorrectOption(snap, key, options.find((o) => o.key === key)?.text || '')
                      return (
                        <div key={key} className="pr-bar-row">
                          <span className="pr-bar-key">{key}</span>
                          <div className="pr-bar-track"><div className={`pr-bar-fill ${correct ? 'correct' : ''}`} style={{ width: `${pct}%` }} /></div>
                          <span className="pr-bar-num">{count}</span>
                        </div>
                      )
                    })}
                  </div>
                ) : (
                  <div className="pr-clusters">
                    {(stats.answer_clusters || []).map((x: any) => (
                      <Tag key={x.answer}>{x.answer} × {x.count}</Tag>
                    ))}
                  </div>
                )}
                <div className="pr-wrong">
                  <span className="pr-muted">{t('present.typicalWrong')}：</span>
                  {(stats.wrong_answers || []).length ? (stats.wrong_answers || []).slice(0, 3).map((w: any) => (
                    <Tag key={w.answer} color="volcano">{w.answer} × {w.count}</Tag>
                  )) : <span className="pr-muted">{t('present.noWrong')}</span>}
                </div>
              </div>
            )}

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
                    {variants.map((v) => (
                      <div key={v.id} className="pr-variant">
                        <div><b>#{v.id}</b> <Tag>{TYPE_LABELS[v.type] || v.type}</Tag> <Tag>{v.knowledge_points}</Tag></div>
                        <div className="pr-variant-text"><FormulaRenderer content={v.question_text || ''} /></div>
                        <div className="pr-muted">{t('present.answerTitle')}：<FormulaRenderer content={tidyMathText(v.correct_answer)} inline /></div>
                      </div>
                    ))}
                  </Space>
                ) : <div className="pr-muted">{t('present.variantEmpty')}</div>}
              </div>
            )}
          </div>
        )}
      </main>

      <footer className="pr-foot">
        <Space size={6} wrap>
          <Button icon={<LeftOutlined />} onClick={() => go(-1)} disabled={current <= 0}>{t('present.prev')}</Button>
          <Button icon={<ThunderboltOutlined />} onClick={() => setShowData((v) => !v)} type={showData ? 'primary' : 'default'}>{t('present.data')}</Button>
          <Button icon={<CheckCircleOutlined />} onClick={() => setShowAnswer((v) => !v)} type={showAnswer ? 'primary' : 'default'}>{t('present.answer')}</Button>
          <Button icon={<BulbOutlined />} onClick={() => setShowExplain((v) => !v)} type={showExplain ? 'primary' : 'default'}>{t('present.explain')}</Button>
          <Button icon={<SendOutlined />} onClick={() => void openVariant()} type={showVariant ? 'primary' : 'default'}>{t('present.variant')}</Button>
          <Button icon={<CheckCircleOutlined />} onClick={() => markTaught(false)} disabled={!item || !!item.taught_at}>{t('present.markTaught')}</Button>
        </Space>
        <Space size={6}>
          <Button
            type={items.length > 0 && current >= items.length - 1 ? 'primary' : 'default'}
            icon={items.length > 0 && current >= items.length - 1 ? <CheckCircleOutlined /> : undefined}
            onClick={() => void finish()}
          >
            {t('present.finish')}
          </Button>
          <Button
            type="primary"
            icon={<RightOutlined />}
            onClick={() => go(1)}
            disabled={!items.length || current >= items.length - 1}
          >
            {t('present.next')}
          </Button>
        </Space>
      </footer>

      <Drawer title={t('present.notes')} open={notesOpen} onClose={() => setNotesOpen(false)} width={420}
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
        )}>
        {item ? (
          notesPreview ? (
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
          )
        ) : null}
      </Drawer>

      <Drawer title={t('present.overview')} open={overviewOpen} onClose={() => setOverviewOpen(false)} width={420}>
        <div className="pr-stat-grid">
          <div><div className="pr-stat-num">{st.submitted_count ?? 0}</div><div className="pr-muted">{t('present.submitted')}</div></div>
          <div><div className="pr-stat-num">{st.graded_count ?? 0}</div><div className="pr-muted">{t('present.graded')}</div></div>
          <div><div className="pr-stat-num">{st.avg_rate ?? '-'}%</div><div className="pr-muted">{t('present.avgRate')}</div></div>
          <div><div className="pr-stat-num">{st.pass_rate ?? '-'}%</div><div className="pr-muted">{t('present.passRate')}</div></div>
        </div>
        {storageNotice(st)}
        <div style={{ marginTop: 16 }}>
          <div className="pr-field-label">{t('present.weakPoints')}</div>
          <Space wrap>{(review.weak_points || []).map((w: any) => <Tag key={w.name}>{w.name}</Tag>)}</Space>
        </div>
        <div style={{ marginTop: 16 }}>
          <div className="pr-field-label">{t('present.classes')}</div>
          <Space wrap>{(review.classes || []).map((c: string) => <Tag key={c}>{c}</Tag>)}</Space>
        </div>
      </Drawer>

      <Modal
        title={t('present.finishTitle')}
        open={finishOpen}
        onCancel={() => setFinishOpen(false)}
        footer={[
          <Button key="close" onClick={() => setFinishOpen(false)}>{t('present.close')}</Button>,
          <Button key="export" icon={<DownloadOutlined />} onClick={() => void exportDocx()}>{t('present.exportDocx')}</Button>,
          <Button key="exit" type="primary" onClick={() => navigate(-1)}>{t('present.exit')}</Button>,
        ]}
      >
        <Space direction="vertical" size={10} style={{ width: '100%' }}>
          <div>{t('present.covered', { done: taughtCount, total: items.length })}</div>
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

function storageNotice(st: any) {
  if (!st) return null
  return (
    <div className="pr-muted" style={{ marginTop: 10, fontSize: 12 }}>
      参与 {st.submitted_count ?? 0} 人 · 已判 {st.graded_count ?? 0} 人
      {st.pending_count ? ` · 批改中 ${st.pending_count} 人` : ''}
    </div>
  )
}
