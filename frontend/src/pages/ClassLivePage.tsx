/**
 * ClassLivePage — 学生端「课堂实况」只读舞台
 *
 * 仅观看本班当前老师开启同步的课堂抽问 / 课堂闯关 / 智能点名 / 教师评讲；无任何作答、抽人、判分入口。
 * 数据来自 /api/classroom-live/state 的安全投影：未公布答案、后续题目、题池、权重
 * 均不会进入接口响应。页面按当前阶段自适应轮询（直播活跃 0.8s，空闲 2~3.5s）。
 */
import React, { useCallback, useEffect, useMemo, useState } from 'react'
import {
  Alert, Button, Card, Empty, Segmented, Space, Spin, Tag, Typography,
} from 'antd'
import {
  ClockCircleOutlined, EyeOutlined, ReloadOutlined, RiseOutlined,
  ThunderboltOutlined, TrophyOutlined, WifiOutlined,
} from '@ant-design/icons'
import { useSearchParams } from 'react-router-dom'
import { useTranslation } from 'react-i18next'
import { useAuthStore } from '../stores/authStore'
import FormulaRenderer from '../components/FormulaRenderer'
import MediaDisplay from '../components/MediaDisplay'
import {
  getClassroomLiveState,
  type ClassroomLiveState, type DrillLiveState, type LadderLiveState,
  type LiveChannel, type LiveQuestion, type ReviewLiveState, type RollcallLiveState,
} from '../api/classroomLive'
import './ClassLivePage.css'

const { Text, Title } = Typography

function optionKey(opt: string, idx: number, qtype: string): string {
  if (qtype === 'true_false') return String(opt || '').trim()
  const m = String(opt || '').trim().match(/^([A-Ha-h])[.、．]/)
  return m ? m[1].toUpperCase() : String.fromCharCode(65 + idx)
}

function normAnswer(value: string | undefined | null, qtype: string): string {
  const s = String(value || '').trim()
  return qtype === 'true_false' ? s : s.toUpperCase()
}

function sameAnswer(a: string | undefined | null, b: string | undefined | null, qtype: string): boolean {
  const x = normAnswer(a, qtype)
  return Boolean(x) && x === normAnswer(b, qtype)
}

function reviewAnswerKeys(answer: string | null | undefined, options: { key: string; text: string }[]): Set<string> {
  const raw = String(answer || '').trim()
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

function fmtClock(sec: number): string {
  const n = Math.max(0, Math.ceil(sec))
  const m = Math.floor(n / 60)
  const s = n % 60
  return `${String(m).padStart(2, '0')}:${String(s).padStart(2, '0')}`
}

function channelKey(ch: LiveChannel): string {
  return `${ch.id}|${ch.activity}|${ch.teacher_name}`
}

function isBusyChannel(ch: LiveChannel): boolean {
  if (ch.status !== 'live') return false
  if (ch.activity === 'drill') {
    const st = (ch.state as DrillLiveState).stage
    return st !== 'idle'
  }
  if (ch.activity === 'rollcall') {
    return (ch.state as RollcallLiveState).stage !== 'idle'
  }
  if (ch.activity === 'review') return true
  const ph = (ch.state as LadderLiveState).phase
  return ph === 'playing' || ph === 'revealed'
}

/** 只读选项：没有任何 click / 键盘交互；结果公布后标出所选与正确项。 */
function ReadOnlyOptions({
  question, selectedAnswer, correctAnswer, revealed,
}: {
  question: LiveQuestion
  selectedAnswer?: string
  correctAnswer?: string
  revealed?: boolean
}) {
  const { t } = useTranslation('classLive')
  return (
    <div className="cl-live-options" aria-readonly="true">
      {(question.options || []).map((opt, i) => {
        const key = optionKey(opt, i, question.type)
        const selected = sameAnswer(key, selectedAnswer, question.type)
        const correct = Boolean(revealed) && sameAnswer(key, correctAnswer, question.type)
        const cls = correct
          ? 'is-correct'
          : selected
            ? (revealed ? 'is-wrong' : 'is-selected')
            : ''
        return (
          <div key={i} className={`cl-live-option ${cls}`}>
            <span className="cl-live-option-text">
              <FormulaRenderer content={opt} inline />
            </span>
            {correct && <Tag color="green" style={{ marginInlineEnd: 0 }}>✓ {t('answer.correct')}</Tag>}
            {selected && !correct && (
              <Tag color={revealed ? 'red' : 'blue'} style={{ marginInlineEnd: 0 }}>{t('answer.selected')}</Tag>
            )}
          </div>
        )
      })}
    </div>
  )
}

function QuestionMedia({ question }: { question: LiveQuestion }) {
  return (
    <MediaDisplay
      svgContent={question.svg_content}
      hasSvg={question.has_svg}
      mediaFiles={question.media_files}
      size="fluid"
      maxHeight={260}
    />
  )
}

function DrillLiveView({ channel }: { channel: LiveChannel }) {
  const { t } = useTranslation('classLive')
  const st = channel.state as DrillLiveState
  const q = st.question
  const result = st.result
  const revealed = Boolean(st.answer_revealed && result?.correct_answer)
  const pickingName = st.pick?.name || result?.student || ''
  const showName = st.stage === 'picked' || st.stage === 'judged'
  const currentStats = st.stats

  return (
    <div className="cl-live-layout">
      <div className="cl-live-main">
        <Card className="cl-live-stage" variant="borderless">
          <div className="cl-live-stage-top">
            <Space wrap size={6}>
              <Tag color="blue" icon={<ThunderboltOutlined />}>{t('activity.drill')}</Tag>
              {st.subject && <Tag>{st.subject}</Tag>}
              {st.topic && <Tag color="cyan">{st.topic}</Tag>}
              <Tag icon={<EyeOutlined />}>{t('readonly')}</Tag>
            </Space>
            {q && (
              <Space size={4} wrap>
                <Tag color={q.source === 'ai' ? 'purple' : 'default'}>
                  {q.source === 'ai' ? t('source.ai') : t('source.bank')}
                </Tag>
                <Tag>{q.type === 'true_false' ? t('qt.true_false') : t('qt.single')}</Tag>
              </Space>
            )}
          </div>

          {st.stage === 'idle' && (
            <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description={t('drill.waiting')} />
          )}
          {st.stage === 'drawing' && (
            <div className="cl-live-center"><Spin /><Text type="secondary">{t('drill.drawing')}</Text></div>
          )}

          {q && st.stage !== 'idle' && st.stage !== 'drawing' && (
            <>
              <div className="cl-live-question"><FormulaRenderer content={q.question} /></div>
              <QuestionMedia question={q} />
              <ReadOnlyOptions
                question={q}
                selectedAnswer={result?.student_answer}
                correctAnswer={result?.correct_answer}
                revealed={revealed}
              />
            </>
          )}

          {st.stage === 'rolling' && (
            <div className="cl-live-picker is-rolling">
              <Spin />
              <div><Text strong>{t('drill.rolling')}</Text></div>
            </div>
          )}
          {showName && pickingName && (
            <div className="cl-live-picker">
              <Text type="secondary">{t('drill.pickedLabel')}</Text>
              <div className="cl-live-picker-name">{pickingName}</div>
            </div>
          )}

          {result && (
            <Alert
              className="cl-live-result"
              showIcon
              type={result.result === 'correct' ? 'success' : result.result === 'skip' ? 'info' : 'warning'}
              title={t('drill.resultLine', {
                name: result.student,
                verdict: result.result === 'correct' ? t('drill.correct')
                  : result.result === 'incorrect' ? t('drill.incorrect') : t('drill.skip'),
                points: result.points,
              })}
              description={
                revealed ? (
                  <div className="cl-live-answer-reveal">
                    <div>
                      {t('answer.answerIs')} <b>{result.correct_answer}</b>
                    </div>
                    {result.explanation && (
                      <div className="question-rich-body cl-live-explanation">
                        <FormulaRenderer content={result.explanation} />
                      </div>
                    )}
                  </div>
                ) : (
                  <Text type="secondary">{t('drill.answerHidden')}</Text>
                )
              }
            />
          )}
        </Card>
      </div>

      <aside className="cl-live-side">
        <Card size="small" title={t('drill.statsTitle')}>
          <div className="cl-live-stats">
            <div><span>{t('drill.covered')}</span><b>{currentStats.covered}/{currentStats.total_students}</b></div>
            <div><span>{t('drill.correct')}</span><b className="ok">{currentStats.correct_count}</b></div>
            <div><span>{t('drill.incorrect')}</span><b className="warn">{currentStats.incorrect_count}</b></div>
            <div><span>{t('drill.skip')}</span><b>{currentStats.skip_count}</b></div>
          </div>
        </Card>
        <Card size="small" title={t('drill.recentTitle')}>
          {st.recent.length === 0 ? (
            <Text type="secondary">{t('drill.noRecent')}</Text>
          ) : (
            <div className="cl-live-recent">
              {st.recent.map((r, i) => (
                <div className="cl-live-recent-row" key={`${r.created_at}-${i}`}>
                  <Text strong ellipsis style={{ maxWidth: 110 }}>{r.student_name}</Text>
                  <Tag color={r.result === 'correct' ? 'green' : r.result === 'incorrect' ? 'orange' : 'default'}>
                    {r.result === 'correct' ? t('drill.correct')
                      : r.result === 'incorrect' ? t('drill.incorrect') : t('drill.skip')}
                  </Tag>
                  <span className={r.points > 0 ? 'cl-live-points-ok' : 'cl-live-points-zero'}>
                    {r.points > 0 ? `+${r.points}` : '—'}
                  </span>
                </div>
              ))}
            </div>
          )}
        </Card>
      </aside>
    </div>
  )
}

function LadderRungs({ state, currentLevel }: { state: LadderLiveState; currentLevel: number }) {
  return (
    <div className="cl-live-rungs" aria-hidden="true">
      {state.score_table.map((r) => (
        <div
          key={r.level}
          className={`cl-live-rung ${r.level === currentLevel ? 'is-current' : ''} ${r.safe ? 'is-safe' : ''}`}
          title={`${r.level} · ${r.score}`}
        >
          <span>{r.level}</span>
        </div>
      ))}
    </div>
  )
}

function LadderLiveView({ channel, pollServerTime, serverNow }: {
  channel: LiveChannel; pollServerTime: number; serverNow: number
}) {
  const { t } = useTranslation('classLive')
  const st = channel.state as LadderLiveState
  const run = st.run
  const reveal = st.reveal
  const phase = st.phase
  const deadline = run && run.remaining != null ? pollServerTime + Number(run.remaining) : null
  const remaining = deadline != null ? Math.max(0, deadline - serverNow) : null
  const currentLevel = phase === 'playing' && run ? run.current_level
    : phase === 'revealed' && reveal ? reveal.level
      : phase === 'finished' && reveal ? reveal.level
        : phase === 'ended' ? 0 : (run?.reached_level || 0)

  const verdict = (() => {
    if (!reveal) return ''
    if (reveal.timeout) return t('ladder.timeout')
    if (reveal.run_status === 'win') return t('ladder.win')
    return reveal.correct ? t('ladder.correctOne') : t('ladder.wrongOne')
  })()

  return (
    <div className="cl-live-layout">
      <div className="cl-live-main">
        <Card className="cl-live-stage" variant="borderless">
          <div className="cl-live-stage-top">
            <Space wrap size={6}>
              <Tag color="purple" icon={<RiseOutlined />}>{t('activity.ladder')}</Tag>
              {st.subject && <Tag>{st.subject}</Tag>}
              {st.topic && <Tag color="cyan">{st.topic}</Tag>}
              <Tag icon={<EyeOutlined />}>{t('readonly')}</Tag>
            </Space>
            <Tag color={st.time_limit_sec > 0 ? 'gold' : 'default'}>
              {st.time_limit_sec > 0 ? t('ladder.limited', { n: st.time_limit_sec }) : t('ladder.unlimited')}
            </Tag>
          </div>

          <LadderRungs state={st} currentLevel={currentLevel} />

          {phase === 'idle' && (
            <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description={t('ladder.waiting')} />
          )}

          {phase === 'playing' && run && (
            <>
              <div className="cl-live-player-bar">
                <div>
                  <Text type="secondary">{t('ladder.currentPlayer')}</Text>
                  <div className="cl-live-picker-name">{run.student}</div>
                </div>
                <div className="cl-live-player-metrics">
                  <div><span>{t('ladder.level')}</span><b>{run.current_level}/{st.max_levels}</b></div>
                  <div><span>{t('ladder.score')}</span><b>{run.ladder_score}</b></div>
                  {remaining != null && (
                    <div className={remaining <= 10 ? 'is-danger' : ''}>
                      <span><ClockCircleOutlined /> {t('ladder.remaining')}</span>
                      <b>{fmtClock(remaining)}</b>
                    </div>
                  )}
                </div>
              </div>
              {run.lifelines_used.length > 0 && (
                <Space wrap size={4} style={{ marginBottom: 10 }}>
                  {run.lifelines_used.map((k) => (
                    <Tag key={k} color="gold">{t('ladder.lifelineUsed', { name: st.lifeline_names?.[k] || k })}</Tag>
                  ))}
                </Space>
              )}
              {run.question ? (
                <>
                  <div className="cl-live-question"><FormulaRenderer content={run.question.question} /></div>
                  <QuestionMedia question={run.question} />
                  <ReadOnlyOptions question={run.question} />
                </>
              ) : (
                <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description={t('ladder.waitingQuestion')} />
              )}
            </>
          )}

          {reveal && (phase === 'revealed' || phase === 'finished') && (
            <>
              <div className="cl-live-player-bar">
                <div>
                  <Text type="secondary">{t('ladder.currentPlayer')}</Text>
                  <div className="cl-live-picker-name">{reveal.student}</div>
                </div>
                <div className="cl-live-player-metrics">
                  <div><span>{t('ladder.level')}</span><b>{reveal.level}/{st.max_levels}</b></div>
                  <div><span>{t('ladder.score')}</span><b>{reveal.ladder_score}</b></div>
                  <div><span>{t('ladder.correctCount')}</span><b>{reveal.correct_count}</b></div>
                </div>
              </div>
              <Alert
                className="cl-live-result"
                showIcon
                type={reveal.correct ? 'success' : 'warning'}
                title={t('ladder.revealTitle', { name: reveal.student, verdict, points: reveal.score_added })}
                description={(
                  <div className="cl-live-answer-reveal">
                    <div>{t('ladder.selectedLabel')} <b>{reveal.timeout ? t('ladder.timeoutShort') : (reveal.selected || '—')}</b>
                      <span className="cl-live-dot">·</span>
                      {t('answer.answerIs')} <b>{reveal.correct_answer}</b>
                    </div>
                    {reveal.question?.explanation && (
                      <div className="question-rich-body cl-live-explanation">
                        <FormulaRenderer content={reveal.question.explanation} />
                      </div>
                    )}
                  </div>
                )}
              />
              {reveal.question && (
                <>
                  <div className="cl-live-question"><FormulaRenderer content={reveal.question.question} /></div>
                  <QuestionMedia question={reveal.question} />
                  <ReadOnlyOptions
                    question={reveal.question}
                    selectedAnswer={reveal.selected}
                    correctAnswer={reveal.correct_answer}
                    revealed
                  />
                </>
              )}
              {phase === 'finished' && (
                <Alert
                  className="cl-live-finished"
                  type={reveal.run_status === 'win' ? 'success' : 'info'}
                  showIcon
                  title={reveal.run_status === 'win' ? t('ladder.runWin') : t('ladder.runEnd')}
                  description={t('ladder.finishedHint', {
                    level: reveal.reached_level, score: reveal.ladder_score, points: reveal.points_awarded,
                  })}
                />
              )}
            </>
          )}

          {phase === 'ended' && (
            <Alert
              className="cl-live-finished" type="info" showIcon
              title={t('ended')} description={t('ladder.endedHint')}
            />
          )}
        </Card>
      </div>

      <aside className="cl-live-side">
        <Card size="small" title={<span><TrophyOutlined /> {t('ladder.boardTitle')}</span>}>
          {st.board.length === 0 ? (
            <Text type="secondary">{t('ladder.noBoard')}</Text>
          ) : (
            <div className="cl-live-board">
              {st.board.slice(0, 8).map((r) => (
                <div className="cl-live-board-row" key={`${r.rank}-${r.student}`}>
                  <span className={`cl-live-rank rank-${Math.min(r.rank, 4)}`}>{r.rank}</span>
                  <Text strong ellipsis style={{ flex: 1, minWidth: 0 }}>{r.student}</Text>
                  <span className="cl-live-board-level">{t('ladder.levelShort', { n: r.reached_level })}</span>
                  <b>{r.score}</b>
                </div>
              ))}
            </div>
          )}
        </Card>
        <Card size="small" title={t('ladder.recordsTitle')}>
          {st.records.length === 0 ? (
            <Text type="secondary">{t('ladder.noRecords')}</Text>
          ) : (
            <div className="cl-live-recent">
              {st.records.map((r, i) => (
                <div className="cl-live-recent-row" key={`${r.created_at}-${i}`}>
                  <Text strong ellipsis style={{ maxWidth: 110 }}>{r.student}</Text>
                  <Tag color={r.status === 'win' ? 'green' : r.status === 'playing' ? 'blue' : 'default'}>
                    {r.status === 'win' ? t('ladder.win')
                      : r.status === 'timeout' ? t('ladder.timeout')
                        : r.status === 'playing' ? t('ladder.playing') : t('ladder.lost')}
                  </Tag>
                  <span className="cl-live-points-zero">{t('ladder.levelShort', { n: r.reached_level })} · {r.score}</span>
                </div>
              ))}
            </div>
          )}
        </Card>
      </aside>
    </div>
  )
}

function RollcallLiveView({ channel }: { channel: LiveChannel }) {
  const { t } = useTranslation('classLive')
  const st = channel.state as RollcallLiveState
  const result = st.result
  const resultColor = result?.result === 'correct' ? 'success' : result?.result === 'skip' ? 'info' : 'warning'
  const resultText = result?.result === 'correct' ? t('rollcall.correct')
    : result?.result === 'incorrect' ? t('rollcall.participated') : t('rollcall.skip')
  const displayName = result?.student || st.pick?.name || ''

  return (
    <div className="cl-live-layout">
      <div className="cl-live-main">
        <Card className="cl-live-stage" variant="borderless">
          <div className="cl-live-stage-top">
            <Space wrap size={6}>
              <Tag color="cyan" icon={<EyeOutlined />}>{t('activity.rollcall')}</Tag>
              <Tag icon={<EyeOutlined />}>{t('readonly')}</Tag>
            </Space>
          </div>

          {st.stage === 'idle' && (
            <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description={t('rollcall.waiting')} />
          )}
          {st.stage === 'rolling' && (
            <div className="cl-live-picker is-rolling">
              <Spin />
              <div><Text strong>{t('rollcall.rolling')}</Text></div>
            </div>
          )}
          {st.stage === 'picked' && displayName && (
            <div className="cl-live-picker">
              <Text type="secondary">{t('rollcall.pickedLabel')}</Text>
              <div className="cl-live-picker-name">{displayName}</div>
              <Text type="secondary">{t('rollcall.waitingJudge')}</Text>
            </div>
          )}
          {st.stage === 'result' && result && (
            <>
              <div className="cl-live-picker">
                <Text type="secondary">{t('rollcall.pickedLabel')}</Text>
                <div className="cl-live-picker-name">{result.student}</div>
              </div>
              <Alert
                className="cl-live-result"
                showIcon
                type={resultColor}
                title={t('rollcall.resultLine', { name: result.student, verdict: resultText, points: result.points })}
                description={t('rollcall.resultHint')}
              />
            </>
          )}
        </Card>
      </div>

      <aside className="cl-live-side">
        <Card size="small" title={t('rollcall.statsTitle')}>
          <div className="cl-live-stats">
            <div><span>{t('rollcall.covered')}</span><b>{st.stats.covered}/{st.stats.total}</b></div>
            <div><span>{t('rollcall.correct')}</span><b className="ok">{st.stats.correct_count}</b></div>
          </div>
        </Card>
        <Card size="small" title={t('rollcall.recentTitle')}>
          {st.recent.length === 0 ? (
            <Text type="secondary">{t('rollcall.noRecent')}</Text>
          ) : (
            <div className="cl-live-recent">
              {st.recent.map((r, i) => (
                <div className="cl-live-recent-row" key={`${r.created_at}-${i}`}>
                  <Text strong ellipsis style={{ maxWidth: 110 }}>{r.student_name}</Text>
                  <Tag color={r.result === 'correct' ? 'green' : r.result === 'incorrect' ? 'orange' : 'default'}>
                    {r.result === 'correct' ? t('rollcall.correct')
                      : r.result === 'incorrect' ? t('rollcall.participated') : t('rollcall.skip')}
                  </Tag>
                  <span className={r.points > 0 ? 'cl-live-points-ok' : 'cl-live-points-zero'}>
                    {r.points > 0 ? `+${r.points}` : '—'}
                  </span>
                </div>
              ))}
            </div>
          )}
        </Card>
      </aside>
    </div>
  )
}

function ReviewLiveView({ channel }: { channel: LiveChannel }) {
  const { t } = useTranslation('classLive')
  const st = channel.state as ReviewLiveState
  const q = st.question
  const data = st.data
  const explain = st.explain
  const variants = st.variants || []
  const correctKeys = reviewAnswerKeys(st.answer, q?.options || [])
  const total = Number(st.total || 0)
  const currentNo = total ? Math.min(total, Number(st.current || 0) + 1) : 0

  if (st.ended) {
    return (
      <div className="cl-live-layout">
        <div className="cl-live-main">
          <Card className="cl-live-stage" variant="borderless">
            <Alert type="info" showIcon title={t('review.ended')} description={t('review.endedHint')} />
          </Card>
        </div>
      </div>
    )
  }

  return (
    <div className="cl-live-layout">
      <div className="cl-live-main">
        <Card className="cl-live-stage" variant="borderless">
          <div className="cl-live-stage-top">
            <Space wrap size={6}>
              <Tag color="geekblue">{t(`source.${st.source_type}`, { defaultValue: st.source_label || st.source_type })}</Tag>
              {st.subject && <Tag>{st.subject}</Tag>}
              <Tag icon={<EyeOutlined />}>{t('readonly')}</Tag>
            </Space>
            <Tag color="blue">{st.mode === 'full' ? t('review.modeFull') : t('review.modeQuick')}</Tag>
          </div>

          {st.blank ? (
            <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description={t('review.blank')} />
          ) : !q ? (
            <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description={t('review.waiting')} />
          ) : (
            <>
              <div className="cl-live-review-title">{st.title}</div>
              <div className="cl-live-review-qmeta">
                <Tag color="geekblue">{t('review.questionN', { n: currentNo, total })}</Tag>
                <Tag>{t(`qt.${q.type}`, { defaultValue: q.type })}</Tag>
                {q.score !== undefined && q.score !== '' && <Tag>{q.score} {t('review.points')}</Tag>}
                {st.taught && <Tag color="green">{t('review.taught')}</Tag>}
                {q.knowledge_points && <Tag color="cyan">{q.knowledge_points}</Tag>}
              </div>
              <div className="cl-live-question"><FormulaRenderer content={q.text} /></div>
              <QuestionMedia question={{
                question: q.text, options: q.options.map((o) => o.text), type: q.type,
                svg_content: q.svg_content, has_svg: q.has_svg,
                media_files: q.media_files, media_placeholders: q.media_placeholders,
              }} />
              {q.options.length > 0 && (
                <div className="cl-live-options" aria-readonly="true">
                  {q.options.map((opt) => {
                    const correct = st.show_answer && correctKeys.has(opt.key)
                    return (
                      <div key={opt.key} className={`cl-live-option ${correct ? 'is-correct' : ''}`}>
                        <span className="cl-live-option-key">{opt.key}</span>
                        <span className="cl-live-option-text"><FormulaRenderer content={opt.text} inline /></span>
                        {correct && <Tag color="green" style={{ marginInlineEnd: 0 }}>✓ {t('answer.correct')}</Tag>}
                      </div>
                    )
                  })}
                </div>
              )}

              {st.show_answer && st.answer && (
                <Alert
                  className="cl-live-result" type="success" showIcon
                  title={<>{t('review.answerTitle')}：<b>{st.answer}</b></>}
                />
              )}

              {st.show_explain && explain && (
                <div className="cl-live-review-panel">
                  <div className="cl-live-review-panel-title">{t('review.explainTitle')}</div>
                  {explain.explanation ? (
                    <div className="question-rich-body cl-live-explanation">
                      <FormulaRenderer content={explain.explanation} />
                    </div>
                  ) : <Text type="secondary">{t('review.noExplanation')}</Text>}
                  {explain.ai?.diagnosis && (
                    <div className="cl-live-review-line">
                      <b>{t('review.diagnosis')}：</b><FormulaRenderer content={explain.ai.diagnosis} inline />
                    </div>
                  )}
                  {(explain.ai?.teaching_steps || []).length > 0 && (
                    <div className="cl-live-review-line">
                      <b>{t('review.teachingSteps')}：</b>
                      <ol className="cl-live-review-steps">
                        {explain.ai.teaching_steps.map((x, i) => (
                          <li key={i}><FormulaRenderer content={x} inline /></li>
                        ))}
                      </ol>
                    </div>
                  )}
                  {explain.ai?.key_question && (
                    <div className="cl-live-review-line">
                      <b>{t('review.keyQuestion')}：</b><FormulaRenderer content={explain.ai.key_question} inline />
                    </div>
                  )}
                  {(explain.ai?.board_notes || []).length > 0 && (
                    <div className="cl-live-review-line">
                      <b>{t('review.boardNotes')}：</b>
                      <FormulaRenderer content={explain.ai.board_notes.join('；')} inline />
                    </div>
                  )}
                  {explain.teacher_note && (
                    <div className="cl-live-review-line">
                      <b>{t('review.teacherNote')}：</b><FormulaRenderer content={explain.teacher_note} inline />
                    </div>
                  )}
                </div>
              )}

              {st.show_variant && (
                <div className="cl-live-review-panel">
                  <div className="cl-live-review-panel-title">{t('review.variantTitle')}</div>
                  {variants.length === 0 ? (
                    <Text type="secondary">{t('review.noVariants')}</Text>
                  ) : (
                    <div className="cl-live-review-variants">
                      {variants.map((v, i) => (
                        <div key={v.id || i} className="cl-live-review-variant">
                          <div className="cl-live-review-variant-q">
                            <Tag>{i + 1}</Tag>
                            <FormulaRenderer content={v.question_text} inline />
                          </div>
                          {v.revealed && v.correct_answer ? (
                            <div className="cl-live-review-variant-a">
                              <b>{t('review.variantAnswer')}：</b><FormulaRenderer content={v.correct_answer} inline />
                            </div>
                          ) : (
                            <Text type="secondary">{t('review.variantHidden')}</Text>
                          )}
                        </div>
                      ))}
                    </div>
                  )}
                </div>
              )}
            </>
          )}
        </Card>
      </div>

      <aside className="cl-live-side">
        <Card size="small" title={t('review.progressTitle')}>
          <div className="cl-live-stats">
            <div><span>{t('review.current')}</span><b>{currentNo}/{total}</b></div>
            <div><span>{t('review.mode')}</span><b style={{ fontSize: 16 }}>{st.mode === 'full' ? t('review.modeFull') : t('review.modeQuick')}</b></div>
          </div>
        </Card>
        {st.show_data && data && (
          <Card size="small" title={t('review.dataTitle')}>
            <div className="cl-live-review-data-head">
              <b>{data.correct_rate ?? 0}%</b>
              <span>{t('review.answered', { correct: data.correct_count ?? 0, total: data.total_count ?? 0 })}</span>
            </div>
            {Object.keys(data.option_stats || {}).length > 0 && (
              <div className="cl-live-review-bars">
                {Object.entries(data.option_stats).map(([key, count]) => {
                  const pct = Number(data.total_count) > 0 ? Math.min(100, Math.round(Number(count) * 100 / Number(data.total_count))) : 0
                  return (
                    <div key={key} className="cl-live-review-bar-row">
                      <span>{key}</span>
                      <div className="cl-live-review-bar-track"><div style={{ width: `${pct}%` }} /></div>
                      <em>{count}</em>
                    </div>
                  )
                })}
              </div>
            )}
            <div className="cl-live-review-wrong">
              <span>{t('review.typicalWrong')}：</span>
              {(data.wrong_answers || []).length > 0 ? data.wrong_answers.slice(0, 3).map((w) => (
                <Tag key={w.answer} color="volcano">{w.answer} × {w.count}</Tag>
              )) : <Text type="secondary">{t('review.noWrong')}</Text>}
            </div>
          </Card>
        )}
      </aside>
    </div>
  )
}

export default function ClassLivePage() {
  const { t, i18n } = useTranslation('classLive')
  const user = useAuthStore((s) => s.user)
  const isStudent = user?.role === 'student'
  const [sp] = useSearchParams()
  const previewGrade = isStudent ? '' : (sp.get('grade') || '').trim()
  const previewCls = isStudent ? '' : (sp.get('class') || '').trim()
  const urlActivity = sp.get('activity') || ''

  // 语言包版本更新后，常驻页面/热更新可能仍持有旧 namespace 资源（新键变成裸键）。
  // 进入本页与切换语言时主动刷新一次 classLive（以及侧栏 menu），避免缓存旧 JSON。
  useEffect(() => {
    const lng = i18n.language || 'zh-CN'
    void i18n.reloadResources(lng, 'classLive').catch(() => {})
    void i18n.reloadResources(lng, 'menu').catch(() => {})
  }, [i18n.language, i18n])

  const [payload, setPayload] = useState<ClassroomLiveState | null>(null)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState(false)
  const [selectedKey, setSelectedKey] = useState('')
  const [retryNonce, setRetryNonce] = useState(0)
  const [clockOffset, setClockOffset] = useState(0)
  const [nowMs, setNowMs] = useState(() => Date.now())

  // 平滑倒计时：服务端时间基准只在每次轮询后校正，本地 250ms 一跳只用于展示。
  useEffect(() => {
    const id = window.setInterval(() => setNowMs(Date.now()), 250)
    return () => window.clearInterval(id)
  }, [])

  const previewParams = useMemo(
    () => (!isStudent && previewGrade && previewCls ? { grade: previewGrade, class: previewCls } : undefined),
    [isStudent, previewGrade, previewCls],
  )

  useEffect(() => {
    let cancelled = false
    let timer: number | undefined
    let failures = 0
    const schedule = (ms: number) => {
      if (cancelled) return
      timer = window.setTimeout(() => { void run() }, ms)
    }
    const run = async () => {
      if (cancelled) return
      if (typeof document !== 'undefined' && document.hidden) { schedule(2500); return }
      try {
        const data = await getClassroomLiveState(previewParams)
        if (cancelled) return
        failures = 0
        setClockOffset(data.server_time - Date.now() / 1000)
        setPayload(data)
        setError(false)
        setLoading(false)
        const liveChannels = data.channels.filter((c) => c.status === 'live')
        const busy = liveChannels.some(isBusyChannel)
        schedule(liveChannels.length ? (busy ? 800 : 1800) : 3500)
      } catch {
        if (cancelled) return
        failures += 1
        setError(true)
        setLoading(false)
        schedule(Math.min(8000, 1000 * (2 ** Math.min(failures, 3))))
      }
    }
    void run()
    const onVisible = () => {
      if (document.hidden) return
      if (timer != null) window.clearTimeout(timer)
      void run()
    }
    document.addEventListener('visibilitychange', onVisible)
    return () => {
      cancelled = true
      if (timer != null) window.clearTimeout(timer)
      document.removeEventListener('visibilitychange', onVisible)
    }
  }, [previewParams, retryNonce])

  const channels = payload?.channels || []
  const channelsSig = channels.map((c) => `${channelKey(c)}:${c.status}:${c.seq}`).join('|')

  useEffect(() => {
    if (!channels.length) { setSelectedKey(''); return }
    const keys = channels.map(channelKey)
    if (keys.includes(selectedKey)) return
    const pref = urlActivity ? channels.find((c) => c.activity === urlActivity) : null
    setSelectedKey(channelKey(pref || channels[0]))
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [channelsSig, selectedKey, urlActivity])

  const channel = channels.find((c) => channelKey(c) === selectedKey) || channels[0] || null
  const pollServerTime = payload?.server_time || 0
  const serverNow = nowMs / 1000 + clockOffset
  const isTeacherPreviewMissing = !isStudent && !(previewGrade && previewCls)

  const reload = useCallback(() => { setRetryNonce((n) => n + 1) }, [])

  if (loading) {
    return <div className="cl-live-page cl-live-loading"><Spin size="large" /></div>
  }

  return (
    <div className="cl-live-page">
      <div className="cl-live-head">
        <div>
          <Title level={3} style={{ margin: 0 }}>
            <EyeOutlined /> {t('title')}
          </Title>
          <Text type="secondary">{t('subtitle')}</Text>
        </div>
        <Space wrap>
          {!isStudent && <Tag color="geekblue">{t('previewBadge')}</Tag>}
          <Tag color="green" icon={<WifiOutlined />}>{t('readonly')}</Tag>
        </Space>
      </div>

      {error && (
        <Alert
          banner showIcon type="warning" className="cl-live-alert"
          title={t('reconnect')}
          action={<Button size="small" icon={<ReloadOutlined />} onClick={reload}>{t('retry')}</Button>}
        />
      )}

      {isTeacherPreviewMissing ? (
        <Card variant="borderless" className="cl-live-empty-card">
          <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description={t('previewNeed')} />
        </Card>
      ) : payload && payload.class_bound === false ? (
        <Card variant="borderless" className="cl-live-empty-card">
          <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description={t('notBound')} />
        </Card>
      ) : !channel ? (
        <Card variant="borderless" className="cl-live-empty-card">
          <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description={t('noActivityTitle')}>
            <Text type="secondary">{t('noActivityHint')}</Text>
          </Empty>
        </Card>
      ) : (
        <>
          <Card size="small" variant="borderless" className="cl-live-channel-bar">
            <Space wrap size={10} separator={<span className="cl-live-sep">|</span>}>
              <Text strong>{channel.class_name || previewCls || (isStudent ? '' : t('previewClass'))}</Text>
              {channel.teacher_name ? <Text>{t('teacherLabel', { name: channel.teacher_name })}</Text> : <Text>{t('teacherFallback')}</Text>}
              {(channel.subject || channel.topic) && <Text type="secondary">{[channel.subject, channel.topic].filter(Boolean).join(' · ')}</Text>}
              {channels.length > 1 && (
                <Segmented
                  size="small"
                  value={selectedKey}
                  onChange={(v) => setSelectedKey(String(v))}
                  options={channels.map((c) => ({
                    value: channelKey(c),
                    label: `${t(`activity.${c.activity}`)}${c.teacher_name ? ` · ${c.teacher_name}` : ''}`,
                  }))}
                />
              )}
            </Space>
          </Card>

          {channel.status === 'final' && (
            <Alert
              banner showIcon type="info" className="cl-live-alert"
              title={t('ended')} description={t('endingHint')}
            />
          )}

          {channel.activity === 'drill'
            ? <DrillLiveView channel={channel} />
            : channel.activity === 'rollcall'
              ? <RollcallLiveView channel={channel} />
              : channel.activity === 'review'
                ? <ReviewLiveView channel={channel} />
                : <LadderLiveView channel={channel} pollServerTime={pollServerTime} serverNow={serverNow} />}
        </>
      )}
    </div>
  )
}
