import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { useParams } from 'react-router-dom'
import { Button, Empty, Space, Spin, Tag, Typography } from 'antd'
import {
  CheckCircleOutlined, LeftOutlined, RightOutlined, ThunderboltOutlined, BulbOutlined,
  CloseOutlined, DesktopOutlined, LinkOutlined,
} from '@ant-design/icons'
import { useTranslation } from 'react-i18next'
import FormulaRenderer from '../components/FormulaRenderer'
import { getReview } from '../api/reviews'
import { authedFileUrl } from '../api/client'
import { tidyMathText } from '../utils/reviewMath'
import './PaperReviewPresent.css'

const CHANNEL = 'smartkb-review'
const TYPE_LABELS: Record<string, string> = {
  single: '单选', multiple: '多选', true_false: '判断', short: '简答',
  fill: '填空', essay: '作文', subjective: '主观题',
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
    chRef.current?.postMessage({ type: 'cmd', reviewId: rid, cmd })
  }, [rid])

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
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
  }, [rid, send])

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
          <Tag className="pr-timer">本题 {fmt(live?.questionSeconds || 0)}</Tag>
          <Button size="small" icon={<CloseOutlined />} onClick={() => window.close()}>{t('presenter.close')}</Button>
        </Space>
      </header>

      <main className="prp-body">
        <section className="prp-now">
          <div className="prp-label"><DesktopOutlined /> {t('presenter.current')} · {t('presenter.progress', { current: current + 1, total })}</div>
          {item ? (
            <>
              <div className="prp-qmeta">
                <Space size={6} wrap>
                  <Tag color="geekblue">{t('present.questionN', { n: current + 1 })}</Tag>
                  <Tag>{TYPE_LABELS[snap.type] || snap.type}</Tag>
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
          <Button icon={<LeftOutlined />} onClick={() => send('prev')} disabled={current <= 0}>{t('present.prev')}</Button>
          <Button type={live?.panels?.data ? 'primary' : 'default'} icon={<ThunderboltOutlined />} onClick={() => send('data')}>{t('present.data')}</Button>
          <Button type={live?.panels?.answer ? 'primary' : 'default'} icon={<CheckCircleOutlined />} onClick={() => send('answer')}>{t('present.answer')}</Button>
          <Button type={live?.panels?.explain ? 'primary' : 'default'} icon={<BulbOutlined />} onClick={() => send('explain')}>{t('present.explain')}</Button>
          <Button icon={<CheckCircleOutlined />} onClick={() => send('taught')} disabled={!live || taught}>{t('present.markTaught')}</Button>
        </Space>
        <Space size={6}>
          <Button onClick={() => send('finish')}>{t('present.finish')}</Button>
          <Button type="primary" icon={<RightOutlined />} onClick={() => send('next')} disabled={!total || current >= total - 1}>{t('present.next')}</Button>
        </Space>
      </footer>

      <div className="prp-tip"><LinkOutlined /> {t('presenter.tip')}</div>
    </div>
  )
}
