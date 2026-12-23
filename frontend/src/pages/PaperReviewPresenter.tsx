import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { useParams } from 'react-router-dom'
import { Button, Drawer, Empty, Input, Segmented, Space, Spin, Tag, Typography, message } from 'antd'
import {
  CheckCircleOutlined, LeftOutlined, RightOutlined, ThunderboltOutlined, BulbOutlined,
  CloseOutlined, DesktopOutlined, EditOutlined, LinkOutlined,
} from '@ant-design/icons'
import { useTranslation } from 'react-i18next'
import FormulaRenderer from '../components/FormulaRenderer'
import { getReview, updateReview } from '../api/reviews'
import { authedFileUrl } from '../api/client'
import { tidyMathText } from '../utils/reviewMath'
import { TYPE_LABELS as QUESTION_TYPE_LABELS } from '../constants/questionTypes'
import './PaperReviewPresent.css'

const CHANNEL = 'smartkb-review'
const TYPE_LABELS: Record<string, string> = {
  single: '单选', multiple: '多选', true_false: '判断', short: '简答',
  fill: '填空', essay: '作文', subjective: '主观题',
}
function typeLabel(type: string) {
  return QUESTION_TYPE_LABELS[type] || TYPE_LABELS[type] || type || ''
}

const MD_COMPONENTS: any = {
  img: ({ src, alt }: any) => {
    const raw = String(src || '')
    const resolved = /^(https?:|data:|blob:)/i.test(raw) ? raw : authedFileUrl(raw)
    return <img src={resolved} alt={alt || ''} style={{ maxWidth: '100%', maxHeight: 220, borderRadius: 8 }} />
  },
}

function MathText({ content, inline = false }: { content?: string; inline?: boolean }) {
  const text = tidyMathText(content || '')
  if (!text.trim()) return null
  return <FormulaRenderer content={text} inline={inline} breaks components={MD_COMPONENTS} />
}

function fmt(sec: number) {
  const s = Math.max(0, Math.round(sec || 0))
  return `${String(Math.floor(s / 60)).padStart(2, '0')}:${String(s % 60).padStart(2, '0')}`
}

export default function PaperReviewPresenter() {
  const { reviewId } = useParams()
  const rid = Number(reviewId) || 0
  const { t } = useTranslation('review')
  const [review, setReview] = useState<any>(null)
  const [live, setLive] = useState<any>(null)
  const [connected, setConnected] = useState(false)
  const [loading, setLoading] = useState(true)
  const [loadError, setLoadError] = useState('')
  const [notesOpen, setNotesOpen] = useState(false)
  const [notesPreview, setNotesPreview] = useState(true)
  const [notesSaving, setNotesSaving] = useState(false)
  const [notesKey, setNotesKey] = useState('')
  const [draft, setDraft] = useState<any>({ teacher_note: '', diagnosis: '', steps: ['', '', ''], key_question: '', board_notes: '' })
  const notesBaseAi = useRef<any>({})
  const chRef = useRef<BroadcastChannel | null>(null)
  const lastRef = useRef(0)

  const loadReview = useCallback(async () => {
    if (!rid) {
      setLoading(false)
      setLoadError(t('presenter.invalid'))
      return
    }
    setLoading(true)
    setLoadError('')
    try {
      setReview(await getReview(rid))
    } catch (e: any) {
      const status = Number(e?.response?.status || 0)
      setLoadError(status === 403
        ? t('presenter.noPermission')
        : status === 404
          ? t('presenter.notFound')
          : String(e?.response?.data?.detail || e?.message || t('presenter.loadFailed')))
    } finally {
      setLoading(false)
    }
  }, [rid, t])

  useEffect(() => { void loadReview() }, [loadReview])

  useEffect(() => {
    if (!rid || typeof BroadcastChannel === 'undefined') return
    const ch = new BroadcastChannel(CHANNEL)
    chRef.current = ch
    ch.onmessage = (e) => {
      const msg = e.data
      if (Number(msg?.reviewId) !== rid) return
      if (msg?.type === 'state') {
        lastRef.current = Date.now()
        setConnected(true)
        setLive(msg)
      }
    }
    ch.postMessage({ type: 'hello', reviewId: rid })
    const hello = window.setInterval(() => ch.postMessage({ type: 'hello', reviewId: rid }), 3000)
    const alive = window.setInterval(() => {
      if (Date.now() - lastRef.current > 6500) setConnected(false)
    }, 2000)
    return () => {
      window.clearInterval(hello)
      window.clearInterval(alive)
      ch.close()
      chRef.current = null
    }
  }, [rid])

  const send = useCallback((cmd: string) => {
    if (!connected) return
    chRef.current?.postMessage({ type: 'cmd', reviewId: rid, cmd })
  }, [rid, connected])

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      // 抽屉打开时只处理 Esc 关闭，避免编辑讲稿时方向键/空格把主屏切题，
      // 也避免 Esc 直接关掉整个演讲者窗口。
      if (notesOpen) {
        if (e.key === 'Escape') { e.preventDefault(); setNotesOpen(false) }
        return
      }
      const tag = (e.target as HTMLElement | null)?.tagName
      if (tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT') return
      if (e.key === 'ArrowLeft' || e.key === 'PageUp') { e.preventDefault(); send('prev') }
      else if (e.key === 'ArrowRight' || e.key === 'PageDown' || e.code === 'Space') { e.preventDefault(); send('next') }
      else if (e.key.toLowerCase() === 'd') send('data')
      else if (e.key.toLowerCase() === 'a') send('answer')
      else if (e.key.toLowerCase() === 'e' || e.key.toLowerCase() === 'm') send('explain')
      else if (e.key.toLowerCase() === 't') send('taught')
      else if (e.key === 'Escape') window.close()
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [rid, send, notesOpen])

  const fallbackItems = useMemo(() => (review?.items || []).filter((x: any) => x.included), [review])
  const item = live?.item || fallbackItems[0] || null
  const snap = item?.snapshot || {}
  const stats = live?.stats || item?.stats || {}
  const ai = live?.ai || item?.ai || {}
  const current = live?.current ?? 0
  const fallbackNext = fallbackItems[current + 1] || null
  const next = live?.next || (fallbackNext ? {
    text: fallbackNext.snapshot?.text || '',
    correct_rate: fallbackNext.stats?.correct_rate ?? 0,
    knowledge_points: fallbackNext.snapshot?.knowledge_points || '',
  } : null)
  const total = live?.total ?? fallbackItems.length
  const taughtCount = live?.taughtCount ?? fallbackItems.filter((x: any) => x.taught_at).length
  const taught = live?.taught ?? !!item?.taught_at
  const teacherNote = live?.teacherNote || item?.teacher_note || ''
  const offline = !connected

  const openNotes = () => {
    const qk = String(item?.question_key || '')
    if (!item || !qk) return
    const baseAi = item.ai || {}
    notesBaseAi.current = baseAi
    setNotesKey(qk)
    setDraft({
      teacher_note: item.teacher_note || '',
      diagnosis: baseAi.diagnosis || '',
      steps: [0, 1, 2].map((i) => (baseAi.teaching_steps || [])[i] || ''),
      key_question: baseAi.key_question || '',
      board_notes: (baseAi.board_notes || []).join('\n'),
    })
    setNotesPreview(true)
    setNotesOpen(true)
  }

  const saveNotes = async () => {
    const qk = notesKey || String(item?.question_key || '')
    if (!qk) return
    setNotesSaving(true)
    try {
      const ai = {
        ...(notesBaseAi.current || {}),
        diagnosis: draft.diagnosis,
        teaching_steps: (draft.steps || []).map((x: string) => x.trim()).filter(Boolean).slice(0, 3),
        key_question: draft.key_question,
        board_notes: String(draft.board_notes || '').split('\n').map((x: string) => x.trim()).filter(Boolean).slice(0, 4),
      }
      const fresh = await updateReview(review?.id || rid, {
        items: [{ question_key: qk, teacher_note: draft.teacher_note, ai }],
      })
      setReview(fresh)
      setNotesOpen(false)
      message.success(t('present.saved'))
      send('reload')
    } catch (e: any) {
      message.error(String(e?.response?.data?.detail || e?.message || t('present.saveFailed')))
    } finally {
      setNotesSaving(false)
    }
  }

  if (!review && !live) {
    if (loading) {
      return <div className="pr-root pr-center"><Spin /><div className="pr-muted">{t('presenter.loading')}</div></div>
    }
    return (
      <div className="pr-root pr-center">
        <Empty description={loadError || t('presenter.waitingHint')} />
        <div className="pr-muted" style={{ maxWidth: 560, textAlign: 'center', lineHeight: 1.7 }}>
          {t('presenter.openFromMain')}
        </div>
        <Space style={{ marginTop: 16 }}>
          <Button type="primary" onClick={() => void loadReview()}>{t('presenter.retry')}</Button>
          <Button onClick={() => window.close()}>{t('presenter.close')}</Button>
        </Space>
      </div>
    )
  }

  return (
    <div className="pr-root prp-root">
      <header className="pr-head">
        <Space size={8} wrap>
          <span className={`prp-dot ${connected ? 'on' : ''}`} />
          <Tag className="pr-tag">{connected ? t('presenter.connected') : t('presenter.waiting')}</Tag>
          <Typography.Text strong className="pr-title">{live?.title || review?.title || t('presenter.title')}</Typography.Text>
          {live?.classScope ? <Tag>{live.classScope}</Tag> : null}
          <Tag color="blue">{live?.mode === 'full' ? t('present.modeFull') : t('present.modeQuick')}</Tag>
        </Space>
        <Space size={6} wrap>
          <Tag className="pr-timer">{fmt(live?.totalSeconds || 0)}</Tag>
          <Tag className="pr-timer">{t('presenter.thisQuestion')} {fmt(live?.questionSeconds || 0)}</Tag>
          <Button size="small" icon={<EditOutlined />} onClick={openNotes} disabled={offline || !item}>{t('present.notes')}</Button>
          <Button size="small" icon={<CloseOutlined />} onClick={() => window.close()}>{t('presenter.close')}</Button>
        </Space>
      </header>

      {offline ? (
        <div className="prp-offline" role="status">
          <b>{t('presenter.offline')}</b> {t('presenter.offlineHint')}
        </div>
      ) : null}

      <main className={`prp-body ${offline ? 'is-stale' : ''}`}>
        <section className="prp-now">
          <div className="prp-label"><DesktopOutlined /> {t('presenter.current')} · {t('presenter.progress', { current: current + 1, total })}</div>
          {item ? (
            <>
              <div className="prp-qmeta">
                <Space size={6} wrap>
                  <Tag color="geekblue">{t('present.questionN', { n: current + 1 })}</Tag>
                  <Tag>{typeLabel(snap.type)}</Tag>
                  <Tag>{t('present.score', { score: snap.score })}</Tag>
                  {taught ? <Tag color="green">{t('present.taught')}</Tag> : null}
                </Space>
                <div className="prp-rate">{stats.correct_rate ?? 0}%</div>
              </div>
              <div className="prp-stem"><MathText content={snap.text} /></div>
              <div className="prp-stats">
                <span>{t('present.answered', { correct: stats.correct_count ?? 0, total: stats.total_count ?? 0 })}</span>
                {stats.pending_count ? <Tag color="blue">{t('present.pending', { n: stats.pending_count })}</Tag> : null}
                {(stats.wrong_answers || []).slice(0, 3).map((w: any) => (
                  <Tag key={w.answer} color="volcano">{w.answer} × {w.count}</Tag>
                ))}
              </div>
              <div className="prp-teacher-sheet">
                <div className="prp-label">{t('presenter.teacherSheet')}</div>
                {snap.answer ? <div><b>{t('present.answerTitle')}：</b><MathText content={snap.answer} inline /></div> : null}
                {snap.explanation ? <div><b>{t('present.explainTitle')}：</b><MathText content={snap.explanation} /></div> : null}
                {teacherNote ? <div><b>{t('present.teacherNote')}：</b><MathText content={teacherNote} inline /></div> : null}
              </div>
              <div className="prp-ai">
                {ai.diagnosis ? <div><b>{t('present.diagnosis')}：</b><MathText content={ai.diagnosis} inline /></div> : <div className="pr-muted">{t('present.aiEmpty')}</div>}
                {(ai.teaching_steps || []).length ? (
                  <div className="prp-steps">
                    <b>{t('present.teachingSteps')}：</b>
                    <ol>
                      {(ai.teaching_steps || []).map((x: string, i: number) => (
                        <li key={i}><MathText content={x} inline /></li>
                      ))}
                    </ol>
                  </div>
                ) : null}
                {ai.key_question ? <div><b>{t('present.keyQuestion')}：</b><MathText content={ai.key_question} inline /></div> : null}
                {(ai.board_notes || []).length ? (
                  <div><b>{t('present.boardNotes')}：</b><MathText content={(ai.board_notes || []).join('\n')} /></div>
                ) : null}
              </div>
            </>
          ) : <div className="pr-muted">{t('presenter.waitingHint')}</div>}
        </section>

        <section className="prp-next">
          <div className="prp-label"><RightOutlined /> {t('presenter.next')}</div>
          {next ? (
            <>
              <div className="prp-next-title">{t('present.questionN', { n: current + 2 })} · {next.correct_rate ?? 0}%</div>
              <div className="prp-next-text"><MathText content={next.text} /></div>
              {next.knowledge_points ? <Tag>{next.knowledge_points}</Tag> : null}
            </>
          ) : <div className="pr-muted">{t('presenter.last')}</div>}
          <div className="prp-summary">
            <div>{t('present.covered', { done: taughtCount, total })}</div>
            <div>{t('present.totalTime')}：{fmt(live?.totalSeconds || 0)}</div>
          </div>
        </section>
      </main>

      <footer className="pr-foot prp-foot">
        <Space size={6} wrap>
          <Button icon={<LeftOutlined />} onClick={() => send('prev')} disabled={offline || current <= 0}>{t('present.prev')}</Button>
          <Button type={live?.panels?.data ? 'primary' : 'default'} icon={<ThunderboltOutlined />} disabled={offline} onClick={() => send('data')}>{live?.panels?.data ? t('present.hideData') : t('present.data')}</Button>
          <Button type={live?.panels?.answer ? 'primary' : 'default'} icon={<CheckCircleOutlined />} disabled={offline} onClick={() => send('answer')}>{live?.panels?.answer ? t('present.hideAnswer') : t('present.answer')}</Button>
          <Button type={live?.panels?.explain ? 'primary' : 'default'} icon={<BulbOutlined />} disabled={offline} onClick={() => send('explain')}>{live?.panels?.explain ? t('present.hideExplain') : t('present.explain')}</Button>
          <Button icon={<CheckCircleOutlined />} onClick={() => send('taught')} disabled={offline || !live || taught}>{t('present.markTaught')}</Button>
        </Space>
        <Space size={6}>
          <Button onClick={() => send('finish')} disabled={offline}>{t('present.finish')}</Button>
          <Button type="primary" icon={<RightOutlined />} onClick={() => send('next')} disabled={offline || !total || current >= total - 1}>{t('present.next')}</Button>
        </Space>
      </footer>

      <div className="prp-tip"><LinkOutlined /> {t('presenter.tip')}</div>

      <Drawer
        title={t('present.notes')}
        open={notesOpen}
        onClose={() => setNotesOpen(false)}
        width={420}
        rootClassName="pr-portal"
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
            <Button type="primary" size="small" loading={notesSaving} onClick={() => void saveNotes()}>{t('present.save')}</Button>
          </Space>
        )}
      >
        {item ? (
          notesPreview ? (
            <Space direction="vertical" size={14} style={{ width: '100%' }}>
              <NotePreviewP label={t('present.diagnosis')} content={draft.diagnosis} />
              <div>
                <div className="pr-field-label">{t('present.teachingSteps')}</div>
                {(draft.steps || []).some((x: string) => String(x || '').trim()) ? (
                  (draft.steps || []).map((step: string, i: number) => String(step || '').trim() ? (
                    <div key={i} className="pr-preview-step">
                      <b>{t('present.stepN', { n: i + 1 })}</b>
                      <MathText content={step} />
                    </div>
                  ) : null)
                ) : <span className="pr-muted">—</span>}
              </div>
              <NotePreviewP label={t('present.keyQuestion')} content={draft.key_question} />
              <NotePreviewP label={t('present.boardNotes')} content={draft.board_notes} />
              <NotePreviewP label={t('present.teacherNote')} content={draft.teacher_note} />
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
            </Space>
          )
        ) : null}
      </Drawer>
    </div>
  )
}

function NotePreviewP({ label, content }: { label: string; content?: string }) {
  const text = String(content || '').trim()
  return (
    <div>
      <div className="pr-field-label">{label}</div>
      {text ? (
        <div className="pr-preview-body">
          {text.split(/\r?\n/).filter((line) => line.trim()).map((line, i) => (
            <div key={i}><MathText content={line} /></div>
          ))}
        </div>
      ) : <span className="pr-muted">—</span>}
    </div>
  )
}
