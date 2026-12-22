import React, { useState, useEffect, useCallback, useMemo, useRef } from 'react'
import { useTranslation } from 'react-i18next'
import AnswerLine from '../components/AnswerLine'
import { Card, Button, Input, InputNumber, Select, Tag, Spin, Radio, Space, Typography, Divider, Progress, Table, Modal, Result, Pagination, Checkbox, Switch, Tooltip, Tabs, Statistic, Row, Col, Skeleton, Alert, Segmented, Dropdown, Popconfirm, theme } from 'antd'
import { message, modalApi } from '../utils/feedback'
import { downloadAuthedFile } from '../utils/downloadBlob'
import {
  RobotOutlined, ReloadOutlined, CheckCircleOutlined,
  FormOutlined, FileTextOutlined, DeleteOutlined,
  ThunderboltOutlined, DownloadOutlined, BellOutlined,
  SearchOutlined, EyeOutlined, PlayCircleOutlined, PauseCircleOutlined, RedoOutlined, EditOutlined, ExportOutlined, MoreOutlined,
  PlusOutlined,
} from '@ant-design/icons'
import FormulaRenderer from '../components/FormulaRenderer'
import { RowList } from '../components/RowList'
import { DragSortList } from '../components/DragSortList'
import KnowledgePointSelect, { splitKps, joinKps } from '../components/KnowledgePointSelect'
import MediaDisplay from '../components/MediaDisplay'
import apiClient from '../api/client'
import { pollAiTask } from '../api/aiTask'
import { useAuthStore } from '../stores/authStore'
import { ExamWatermark, GUARD_PROPS, useExamProtect } from '../components/ExamProtect'
import { classText } from '../utils/studentLabel'
import ScopeTag from '../components/ScopeTag'
import QuestionMixEditor from '../components/QuestionMixEditor'
import ManualPracticeCreateModal from '../components/ManualPracticeCreateModal'
import type { MixMode } from '../utils/questionMix'
import { splitRatio31 } from '../utils/questionMix'
import { TYPE_LABELS as typeLabel, TYPE_OPTIONS } from '../constants/questionTypes'

/** 详情/答卷里显示题型名(与做题页同一份映射) */
const TYPE_LABELS_LOCAL: Record<string, string> = typeLabel as Record<string, string>
import ResetActivityButton from '../components/ResetActivityButton'
import ActivityScopeSelector from '../components/ActivityScopeSelector'
import type { ActivityScopeValue } from '../components/ActivityScopeSelector'
import { reportLoadError } from '../utils/loadError'
import { relativeTime } from '../utils/relativeTime'
import AnswerNav from '../components/AnswerNav'
import SessionRoster from '../components/SessionRoster'
import ReviewEntryButton from '../components/ReviewEntryButton'
import { confirmUnanswered, unansweredIndexes } from '../utils/submitGuard'
import PageHeader from '../components/PageHeader'
import AiRuntimeChips from '../components/AiRuntimeChips'
import { draftKey, loadDraft, clearDraft, useDebouncedDraft, countAnswered } from '../utils/answerDraft'
import { toPercent, percentStatus, percentColor, percentLevelKey } from '../utils/score'
import { useNavigate, useSearchParams } from 'react-router-dom'

const { Title, Text } = Typography
const { TextArea } = Input

/** S-GRADE: 每题判分来源, 让学生和教师一眼看出这个分数是谁给的 */
const GRADED_BY_KEYS: Record<string, string> = {
  ai: "gradedByAi", keyword: "gradedByKeyword", exact: "gradedByExact",
  none: "gradedByNone", teacher: "gradedByTeacher", queued: "gradedByQueued",
  empty: "gradedByEmpty",
}
const gradedByKey = (v: unknown) => GRADED_BY_KEYS[String(v ?? "")] || "gradedByUnknown"

/** 得分率(无满分字段时退回对错) */
const scoreRatio = (r: any) => {
  const mx = Number(r?.max_score ?? 0)
  if (!mx) return r?.is_correct ? 1 : 0
  return Number(r?.score ?? 0) / mx
}
const scoreColor = (ratio: number) => (ratio >= 0.999 ? "green" : ratio > 0 ? "orange" : "red")
/** 主观题题型(后端 AI_GRADED_TYPES + 填空题) */
const SUBJ_TYPES = ["short", "fill", "essay", "subjective"]
/** S-GRADING: 主观题已转后台批改队列 —— 分数未定, 先不显示得分与对错 */
const isGradingPending = (r: any) => r?.grading === "pending" || r?.graded_by === "queued"

// ════════════════════════════════════════
// 学生端
// ════════════════════════════════════════
const StudentView: React.FC = () => {
  const { t, i18n } = useTranslation('practice')
  const protect = useExamProtect()   // 防复制与水印开关（系统配置，默认全关）

  const navigate = useNavigate()
  const [searchParams, setSearchParams] = useSearchParams()
  const openedRef = useRef(false)
  const [loading, setLoading] = useState(true)
  const [sessions, setSessions] = useState<any[]>([])
  const [activeSession, setActiveSession] = useState<any>(null)
  const [questions, setQuestions] = useState<any[]>([])
  const [answers, setAnswers] = useState<Record<string, string>>({})
  const [submitting, setSubmitting] = useState(false)
  const [result, setResult] = useState<any>(null)
  const [submittedView, setSubmittedView] = useState<any>(null)
  // S-GRADING: 自动刷新次数上限, 避免后台一直判不完时前端无限轮询
  const refreshTries = useRef(0)
  const [stuPage, setStuPage] = useState(1)
  const [stuPageSize, setStuPageSize] = useState(10)
  // 列表工具条：练习一多，靠翻页找就太累了（搜索/筛选/排序都在已加载的本页数据里做，不动接口）
  const [stuKeyword, setStuKeyword] = useState('')
  const [stuStatus, setStuStatus] = useState<'all' | 'todo' | 'draft' | 'done'>('all')
  const [stuSort, setStuSort] = useState<'newest' | 'oldest' | 'title'>('newest')
  // A1: 未提交的作答会存本机草稿；进入答题页时若发现草稿，先让学员选「继续 / 重新开始」
  const currentUser = useAuthStore(s => s.user)
  const [draftInfo, setDraftInfo] = useState<{ answers: Record<string, string>; ts: number } | null>(null)
  // P2: 提交失败的可见重试（答案都还在，只差再点一次）
  const [submitError, setSubmitError] = useState<string | null>(null)
  const practiceDraftKey = activeSession?.id ? draftKey('practice', activeSession.id, currentUser?.username) : ''

  const loadSessions = useCallback(async () => {
    setLoading(true)
    try {
      const { data } = await apiClient.get('/api/practice/my-sessions')
      setSessions(data.sessions || [])
    } catch { message.error(i18n.t('loadFailed')) }
    finally { setLoading(false) }
  }, [i18n])

  // 初始加载：不在 effect 中同步调用 setLoading，直接从 true→false
  useEffect(() => {
    apiClient.get('/api/practice/my-sessions')
      .then(({ data }) => setSessions(data.sessions || []))
      .catch(() => message.error(i18n.t('loadFailed')))
      .finally(() => setLoading(false))
  }, [i18n])

  const startPractice = async (sid: number) => {
    try {
      const { data } = await apiClient.get(`/api/practice/my-sessions/${sid}`)
      if (data.attempt) {
        setSubmittedView(data)
      } else {
        setActiveSession(data.session)
        setQuestions(data.questions || [])
        setAnswers({})
        setResult(null)
        // A1: 有草稿就提示恢复（题量对不上会自动丢弃）
        const draft = loadDraft<Record<string, string>>(
          draftKey('practice', sid, currentUser?.username), (data.questions || []).length)
        setDraftInfo(draft && countAnswered(draft.answers) > 0 ? draft : null)
      }
    } catch { message.error(t('loadPracticeFailed')) }
  }

  // 从课程导学「绑定资源」点进来：/practice?open=<练习id> 直接开始这份练习
  useEffect(() => {
    const target = searchParams.get('open')
    if (!target || openedRef.current || loading) return
    openedRef.current = true
    setSearchParams({}, { replace: true })
    const sid = Number(target)
    if (Number.isFinite(sid)) void startPractice(sid)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [searchParams, loading])

  // A1: 作答防抖落盘（草稿提示还挂着时先别写，否则会把旧草稿覆盖成空）
  useDebouncedDraft(practiceDraftKey, answers,
    !!activeSession && !submittedView && !draftInfo, questions.length)

  // A1: 有未提交作答时，离开/关闭页面前拦一下（答案已在草稿里，提示只是让学员安心）
  const answeredCount = countAnswered(answers)
  useEffect(() => {
    const onBeforeUnload = (e: BeforeUnloadEvent) => {
      if (!activeSession || submittedView || answeredCount === 0) return
      e.preventDefault()
      e.returnValue = ''
    }
    window.addEventListener('beforeunload', onBeforeUnload)
    return () => window.removeEventListener('beforeunload', onBeforeUnload)
  }, [activeSession, submittedView, answeredCount])

  // retry=true 表示「提交失败后的重新提交」：不再重复问一次未答确认
  const submitAnswers = async (retry = false) => {
    // A2: 未答完也能提交 —— 卡在一道不会的题上不该彻底交不了卷（原先按钮直接禁用）
    if (!retry) {
      const missing = unansweredIndexes(questions, (q) => !!(answers[String(q.id)] || '').trim())
      if (missing.length) {
        const ok = await confirmUnanswered({ missing, total: questions.length })
        if (!ok) return
      }
    }
    setSubmitError(null)
    setSubmitting(true)
    try {
      // S-GRADE: 含主观题时后端要逐题调 AI 批改, 默认 30s 超时会让「提交失败」误报
      const { data } = await apiClient.post(
        `/api/practice/my-sessions/${activeSession.id}/submit`,
        { answers },
        { timeout: 120000 },
      )
      setResult(data)
      clearDraft(practiceDraftKey)          // A1: 提交成功即清草稿，重进不再提示恢复
      setDraftInfo(null)
      // S-GRADING: 主观题不再卡在提交里, 明确告知成绩稍后自动更新
      if (Number(data?.pending_ai || 0) > 0) message.info(t('gradingQueuedToast', { count: data.pending_ai }))
    } catch (e: any) {
      // P2: 失败只弹一条 toast，学员刷新一下就白做了 —— 作答留在页面上，并给一个看得见的「重试」
      const msg = e.response?.data?.detail || t('submitFailed')
      message.error(msg)
      setSubmitError(msg)
    } finally { setSubmitting(false) }
  }

  // S-GRADING: 仍有题在后台批改 → 8 秒后静默重取一次, 判完自动显示真实得分
  useEffect(() => {
    const sid = submittedView?.session?.id
    const left = Number(submittedView?.attempt?.pending_ai || 0)
    if (!sid || left <= 0) { refreshTries.current = 0; return }
    if (refreshTries.current >= 12) return          // 最多再刷 12 次(约 96 秒)
    const timer = setTimeout(() => {
      refreshTries.current += 1
      apiClient.get(`/api/practice/my-sessions/${sid}`)
        .then(({ data }) => { if (data?.attempt) setSubmittedView(data) })
        .catch(() => { /* 本轮没判完, 下次进入页面再看 */ })
    }, 8000)
    return () => clearTimeout(timer)
  }, [submittedView])

  // A3: "下一道还没答的题" —— 进度文案与题号导航的当前高亮共用（全答完则为 -1）
  const nextUnanswered = questions.findIndex(q => !(answers[String(q.id)] || '').trim())

  if (submittedView) {
    return (
      <div>
        <Title level={4}><CheckCircleOutlined /> {submittedView.session?.title} — {t('practiceComplete')}</Title>
        <Card style={{ textAlign: 'center', marginBottom: 16 }}>
          {/* R2: 与随堂测验同一套百分制口径; 等级与原始分并列展示 */}
          {(() => {
            const pct = toPercent(submittedView.attempt?.score, submittedView.attempt?.total_score)
            return (
              <>
                <Progress type="circle" percent={Math.round(pct)} format={p => `${p}%`} />
                <div style={{ marginTop: 8 }}>
                  <Space size={8} wrap>
                    <Text strong>{t('scoreLabel', {
                      score: toPercent(submittedView.attempt?.score, submittedView.attempt?.total_score),
                      total: 100,
                    })}</Text>
                    <Tag color={percentStatus(pct)}>{t(percentLevelKey(pct))}</Tag>
                  </Space>
                </div>
              </>
            )
          })()}
          {Number(submittedView.attempt?.pending_ai || 0) > 0 && (
            <div style={{ marginTop: 8 }}>
              <Space size={6} wrap>
                <Tag color="processing">{t('gradingPending')}</Tag>
                <Text type="secondary" style={{ fontSize: 12 }}>
                  {t('pendingAiHint', { count: submittedView.attempt.pending_ai })}
                </Text>
              </Space>
            </div>
          )}
        </Card>
        {submittedView.results?.map((r: any, i: number) => (
          <Card key={i} size="small" style={{ marginBottom: 8 }}
            title={t('questionN', { n: i+1 })}
            extra={
              <Space size={4} wrap>
                {/* S-GRADE: 每题得分必须显示 —— 以前只给「正确/错误」, 简答题被扣几分学生看不到 */}
                {!isGradingPending(r) && (
                  <Tag color={scoreColor(scoreRatio(r))}>{t('questionScore')} {Number(r.score ?? 0)}/{Number(r.max_score ?? 0)}</Tag>
                )}
                {isGradingPending(r)
                  ? <Tag color="processing">{t('gradingPending')}</Tag>
                  : r.needs_review
                  ? <Tag color="orange">{t('pendingReview')}</Tag>
                  : (r.is_correct ? <Tag color="success">{t('correct')}</Tag> : <Tag color="error">{t('incorrect')}</Tag>)}
                <Tag>{t(gradedByKey(r.graded_by))}</Tag>
              </Space>
            }
          >
            <FormulaRenderer content={r.question_text} />
            <MediaDisplay svgContent={r.svg_content} hasSvg={r.has_svg} mediaFiles={(r as any).media_files} />
            <div style={{ marginTop: 8 }}>
              <Text>{t('yourAnswer')}：<Text type={isGradingPending(r) ? undefined : (r.is_correct ? 'success' : 'danger')}>{r.student_answer || t('noHistory')}</Text></Text>
              {/* 参考答案常显: 主观题即使判对也值得对照, 不再只在判错时才给看 */}
              <div><Text type="secondary">{t('correctAnswer')}：{r.correct_answer || '-'}</Text></div>
              {!!r.feedback && (
                <div style={{ marginTop: 4 }}>
                  <Text type="secondary">{t('aiComment')}：<FormulaRenderer content={r.feedback} inline /></Text>
                </div>
              )}
              {!!r.teacher_comment && (
                <div style={{ marginTop: 4 }}>
                  <Text type="success">{t('teacherComment')}：{r.teacher_comment}</Text>
                </div>
              )}
              {!!r.needs_review && (
                <div style={{ marginTop: 4 }}><Text type="warning">{t('needsReviewHint')}</Text></div>
              )}
            </div>
            {r.explanation && (
              <div style={{ marginTop: 8, padding: 8, background: 'var(--bg-layout)', borderRadius: 4 }}>
                <div style={{ color: 'var(--text-secondary)', fontSize: 14, lineHeight: 1.7 }}>
                  <FormulaRenderer content={r.explanation} />
                </div>
              </div>
            )}
          </Card>
        ))}
        <Space style={{ marginTop: 16 }} wrap>
          {/* P1-7: 错题已随本次提交进入错题本, 这里给一个闭环入口 */}
          {(submittedView.results || []).some((r: any) => r && r.is_correct === false && !isGradingPending(r)) && (
            <Button icon={<FileTextOutlined />} onClick={() => navigate('/wrong-book')}>
              {t('goWrongBook')}
            </Button>
          )}
          <Button icon={<FormOutlined />} onClick={() => { setSubmittedView(null); loadSessions() }}>
            {t('practiceHistory')}
          </Button>
        </Space>
      </div>
    )
  }

  if (activeSession) {
    return (
      <div>
        <Title level={4}><FormOutlined /> {activeSession.title}</Title>
        <Text type="secondary">{t('knowledgePoints')}：{activeSession.knowledge_points}</Text>
        {/* A1: 发现未提交的本机草稿 → 让学员选"继续 / 重新开始"，而不是静默清空 */}
        {draftInfo && (
          <Alert
            type="info" showIcon style={{ marginTop: 12 }}
            title={t('common:draftFound', { done: countAnswered(draftInfo.answers), total: questions.length })}
            action={
              <Space>
                <Button size="small" type="primary"
                  onClick={() => { setAnswers(draftInfo.answers as Record<string, string>); setDraftInfo(null) }}>
                  {t('common:draftResume')}
                </Button>
                <Button size="small"
                  onClick={() => { clearDraft(practiceDraftKey); setDraftInfo(null) }}>
                  {t('common:draftRestart')}
                </Button>
              </Space>
            }
          />
        )}
        {/* A3: 进度 + 题号导航（点击滚动到该题） */}
        <div style={{ marginTop: 12 }}>
          <Text type="secondary" style={{ fontSize: 12 }}>
            {t('common:answerProgressLine', {
              current: nextUnanswered >= 0 ? nextUnanswered + 1 : questions.length,
              total: questions.length, done: answeredCount,
            })}
          </Text>
          <Progress percent={questions.length ? Math.round(answeredCount / questions.length * 100) : 0}
            size="small" showInfo={false} style={{ marginTop: 4 }} />
          <AnswerNav
            answered={questions.map(q => !!(answers[String(q.id)] || '').trim())}
            current={nextUnanswered}
            onJump={(i) => document.getElementById(`practice-q-${i}`)?.scrollIntoView({ behavior: 'smooth', block: 'center' })}
          />
        </div>
        <Divider />
        <ExamWatermark show={protect.watermark} />
        {questions.map((q, i) => (
          <Card key={q.id} id={`practice-q-${i}`} size="small" {...(protect.antiCopy ? GUARD_PROPS : {})} title={t('questionNWithType', { n: i+1, type: typeLabel[q.type] || q.type })}
            style={{ marginBottom: 12 }}>
            <FormulaRenderer content={q.question_text} />
            <MediaDisplay svgContent={q.svg_content} hasSvg={q.has_svg} mediaFiles={(q as any).media_files} />
            {q.type === 'single' && q.options && (
              <Radio.Group value={answers[String(q.id)]} onChange={e => setAnswers(p => ({...p, [String(q.id)]: e.target.value}))}>
                <Space orientation="vertical">
                  {Object.entries(q.options).map(([k, v]) => (
                    <Radio key={k} value={k} style={{ whiteSpace: 'pre-wrap', wordBreak: 'break-word' }}>{k}. <FormulaRenderer content={v as string} inline /></Radio>
                  ))}
                </Space>
              </Radio.Group>
            )}
            {q.type === 'true_false' && (
              <Radio.Group value={answers[String(q.id)]} onChange={e => setAnswers(p => ({...p, [String(q.id)]: e.target.value}))}>
                <Radio value="对">{t('true')}</Radio>
                <Radio value="错" style={{ marginLeft: 24 }}>{t('false')}</Radio>
              </Radio.Group>
            )}
            {q.type === 'multiple' && q.options && (
              <Checkbox.Group
                value={answers[String(q.id)] ? String(answers[String(q.id)]).split('') : []}
                onChange={(v: any) => setAnswers(p => ({ ...p, [String(q.id)]: [...(v as string[])].sort().join('') }))}>
                <Space orientation="vertical">
                  {Object.entries(q.options).map(([k, v]) => (
                    <Checkbox key={k} value={k} style={{ whiteSpace: 'pre-wrap', wordBreak: 'break-word' }}>{k}. <FormulaRenderer content={v as string} inline /></Checkbox>
                  ))}
                </Space>
              </Checkbox.Group>
            )}
            {!['single', 'multiple', 'true_false'].includes(q.type) && (
              <TextArea rows={q.type === 'short' || q.type === 'fill' ? 3 : 5} placeholder={t('inputAnswer')}
                value={answers[String(q.id)] || ''}
                onChange={e => setAnswers(p => ({...p, [String(q.id)]: e.target.value}))} />
            )}
          </Card>
        ))}
        {/* P2: 提交失败 → 就地重试，不用刷新页面重做一遍 */}
        {submitError && (
          <Alert
            type="error" showIcon closable style={{ marginBottom: 12, textAlign: 'left' }}
            title={t('submitFailed')}
            description={submitError}
            onClose={() => setSubmitError(null)}
            action={
              <Button size="small" type="primary" danger loading={submitting}
                onClick={() => { void submitAnswers(true) }}>
                {t('common:retry')}
              </Button>
            }
          />
        )}
        {/* P2-17: 提交按钮原来压在长列表末端，5~20 题答完要滚到底（移动端尤甚）—— 改吸底条 */}
        <div style={{
          position: 'sticky', bottom: 0, zIndex: 5, marginTop: 16,
          padding: '10px 12px', display: 'flex', justifyContent: 'center', alignItems: 'center',
          gap: 12, flexWrap: 'wrap',
          background: 'var(--bg-container)', borderTop: '1px solid var(--border-color)',
        }}>
          {/* A2: 未答完也能提交（点击后走 confirmUnanswered 二次确认） */}
          <Button type="primary" size="large" loading={submitting}
            onClick={() => { void submitAnswers() }}>
            {`${t('submit')} (${answeredCount}/${questions.length})`}
          </Button>
          {/* A1: 有未提交作答时，离开前确认一次（草稿已存本机，不会真丢） */}
          <Button onClick={() => {
            const leave = () => { setActiveSession(null); setDraftInfo(null); loadSessions() }
            if (!answeredCount) { leave(); return }
            modalApi.confirm({
              title: t('common:leaveTitle'),
              content: t('common:leaveBody', { done: answeredCount }),
              okText: t('common:leaveConfirmOk'),
              cancelText: t('common:draftResume'),
              onOk: leave,
            })
          }}>{t('practiceHistory')}</Button>
        </div>
        {questions.some(q => SUBJ_TYPES.includes(q.type)) && (
          <div style={{ textAlign: 'center', marginTop: 8 }}>
            <Text type="secondary" style={{ fontSize: 12 }}>{t('aiGradingWait')}</Text>
          </div>
        )}
        {result && (
          <Card style={{ marginTop: 16, textAlign: 'center' }}>
            <Title level={4}>{t('submit')}</Title>
            <Progress type="circle" percent={Math.round(toPercent(result.score, result.total_score))}
              format={p => `${p}%`} />
            <div style={{ marginTop: 8 }}>
              <Text>{t('score')}：{toPercent(result.score, result.total_score)}/100</Text>
            </div>
            {Number(result.pending_ai || 0) > 0 && (
              <div style={{ marginTop: 8 }}>
                <Text type="secondary" style={{ fontSize: 12 }}>{t('pendingAiHint', { count: result.pending_ai })}</Text>
              </div>
            )}
            <Space style={{ marginTop: 12 }}>
              <Button type="primary" icon={<CheckCircleOutlined />}
                onClick={() => startPractice(activeSession.id)}>{t('detail')}</Button>
              <Button icon={<ReloadOutlined />}
                onClick={() => { setActiveSession(null); setResult(null); loadSessions() }}>{t('practiceHistory')}</Button>
            </Space>
          </Card>
        )}
      </div>
    )
  }

  // 学生列表三态：已提交 / 作答中（本机有草稿） / 未开始。
  // 草稿直接在这里读 —— 交卷返回列表时不需要额外状态就能立刻反映成「已提交」。
  const stuDraftOf = (s: any) => (s?.attempted ? null
    : loadDraft<Record<string, string>>(draftKey('practice', s.id, currentUser?.username), s.question_count))
  const stuStateOf = (s: any): 'todo' | 'draft' | 'done' =>
    (s?.attempted ? 'done' : (stuDraftOf(s) ? 'draft' : 'todo'))
  const doneCount = sessions.filter(s => s.attempted).length
  const draftCount = sessions.filter(s => stuStateOf(s) === 'draft').length
  const todoCount = Math.max(sessions.length - doneCount - draftCount, 0)
  // 工具条三个控件都只在「已加载的这页数据」里筛/排，接口不用动；切筛选时页码回到第 1 页
  const kw = stuKeyword.trim().toLowerCase()
  const visibleSessions = [...sessions]
    .filter(s => {
      if (stuStatus !== 'all' && stuStateOf(s) !== stuStatus) return false
      if (!kw) return true
      return `${s.title || ''} ${s.knowledge_points || ''}`.toLowerCase().includes(kw)
    })
    .sort((a, b) => stuSort === 'title'
      ? String(a.title || '').localeCompare(String(b.title || ''), 'zh-Hans-CN')
      : stuSort === 'oldest'
      ? String(a.created_at || '').localeCompare(String(b.created_at || ''))
      : String(b.created_at || '').localeCompare(String(a.created_at || '')))

  return (
    <div>
      <PageHeader
        icon={<FormOutlined />}
        title={t('practiceHistory')}
        subtitle={t('stuListSummary', { total: sessions.length, todo: todoCount, done: doneCount })}
        extra={(
          <Tooltip title={t('refresh')}>
            <Button icon={<ReloadOutlined />} onClick={() => void loadSessions()} />
          </Tooltip>
        )}
      />

      <Card>
      {loading ? <Spin style={{ display: 'block', margin: '40px auto' }} />
        : sessions.length === 0
        ? <Result icon={<FileTextOutlined />} title={t('noPracticeTitle')} subTitle={t('noPracticeHint')} />
        : <>
            {/* 工具条：练习一多，靠翻页找太累（长的行自动换行，不做横向滚动） */}
            <div style={{ display: 'flex', flexWrap: 'wrap', gap: 8, alignItems: 'center', marginBottom: 12 }}>
              <Input allowClear prefix={<SearchOutlined />} placeholder={t('stuSearchPh')}
                value={stuKeyword} style={{ width: 240 }}
                onChange={e => { setStuKeyword(e.target.value); setStuPage(1) }} />
              <Segmented value={stuStatus}
                onChange={(v) => { setStuStatus(v as 'all' | 'todo' | 'draft' | 'done'); setStuPage(1) }}
                options={[
                  { value: 'all', label: t('all') },
                  { value: 'todo', label: t('notStarted') },
                  { value: 'draft', label: t('answering') },
                  { value: 'done', label: t('submitted') },
                ]} />
              <Select value={stuSort} style={{ width: 140 }}
                onChange={(v) => { setStuSort(v); setStuPage(1) }}
                options={[
                  { value: 'newest', label: t('sortNewest') },
                  { value: 'oldest', label: t('sortOldest') },
                  { value: 'title', label: t('sortByTitle') },
                ]} />
            </div>
            {visibleSessions.length === 0
              ? <Result icon={<FileTextOutlined />} title={t('noMatch')}
                  extra={<Button onClick={() => { setStuKeyword(''); setStuStatus('all'); setStuPage(1) }}>
                    {t('clearFilter')}
                  </Button>} />
              : <>
                  {visibleSessions.slice((stuPage - 1) * stuPageSize, stuPage * stuPageSize).map(s => {
                    const state = stuStateOf(s)
                    return (
                      /* 标题放进 title、状态与得分放进 extra：原先 title 空着却带 extra，
                         卡片顶部会留出一条没有内容的页眉（截图里的空带） */
                      <Card key={s.id} size="small" style={{ marginBottom: 8, cursor: 'pointer' }}
                        hoverable onClick={() => startPractice(s.id)}
                        title={<Text strong>{s.title}</Text>}
                        extra={state === 'done'
                          ? <Space size={6} wrap>
                              {/* 已提交的直接显示百分制得分, 不用再点进去看 */}
                              {s.score != null && (
                                <Text strong color={percentStatus(toPercent(s.score, s.total_score))}>
                                  {toPercent(s.score, s.total_score)}/100
                                </Text>
                              )}
                              <Tag color="processing">{t('submitted')}</Tag>
                              {/* 已结束的练习仍保留在列表里（只读），别让学生以为白做了 */}
                              {s.status && s.status !== 'active' && <Tag>{t('endedSuccess')}</Tag>}
                            </Space>
                          : state === 'draft'
                          ? <Space size={6} wrap>
                              <Tag color="warning">{t('answering')}</Tag>
                              <Text type="secondary" style={{ fontSize: 12 }}>
                                {t('draftProgress', {
                                  done: countAnswered(stuDraftOf(s)?.answers ?? null),
                                  total: s.question_count,
                                })}
                              </Text>
                            </Space>
                          : <Tag color="default">{t('notStarted')}</Tag>}>
                        <div><Text type="secondary">{s.knowledge_points}</Text></div>
                        <div><Text type="secondary">{t('publisher')}：{s.creator_username || s.creator_name} · {s.question_count} {t('questionCount')}
                          {s.source === 'wrong_book' && <Tag color="purple" style={{ marginLeft: 6 }}>{t('sourceWrongBook')}</Tag>}
                        </Text></div>
                        <div><Text type="secondary" style={{ fontSize: 12 }}>
                          {t('createdAt')} {relativeTime(s.created_at)}
                        </Text></div>
                        {/* 明确给一个入口：原先整卡可点，但没有任何按钮，学生看不出能点 */}
                        <div style={{ marginTop: 8 }}>
                          <Button size="small" type="primary" ghost
                            icon={state === 'done' ? <FileTextOutlined /> : <FormOutlined />}
                            onClick={(e) => { e.stopPropagation(); startPractice(s.id) }}>
                            {state === 'done' ? t('viewResult') : state === 'draft' ? t('continuePractice') : t('startPractice')}
                          </Button>
                        </div>
                      </Card>
                    )
                  })}
                  <div style={{ marginTop: 12, textAlign: 'center' }}>
                    <Pagination
                      current={stuPage} pageSize={stuPageSize} total={visibleSessions.length}
                      showSizeChanger showTotal={(total) => t('totalItems', { count: total })}
                      pageSizeOptions={['5', '10', '20', '50']}
                      onChange={(p, ps) => { setStuPage(p); setStuPageSize(ps) }}
                      size="small"
                    />
                  </div>
                </>}
          </>}
      </Card>
    </div>
  )
}

// ════════════════════════════════════════
// 教师端
// ════════════════════════════════════════
const TeacherView: React.FC = () => {
  const { t } = useTranslation('practice')
  const { token } = theme.useToken()   // P3-21: 发布/结束图标用语义色
  const [searchParams, setSearchParams] = useSearchParams()
  const openedRef = useRef(false)
  // 默认落在「已发布练习」：教师进页面多是看/管已有练习，AI 生成是想建新练习时才点
  // wrongbook = 错题巩固（系统按人推送，source='wrong_book'），单独一页，不和普通练习混排
  const [tab, setTab] = useState<'sessions' | 'wrongbook'>('sessions')
  const [aiGenOpen, setAiGenOpen] = useState(false)
  const [manualOpen, setManualOpen] = useState(false)
  const [kpInput, setKpInput] = useState('')
  const [subject, setSubject] = useState('')
  const [subjectOptions, setSubjectOptions] = useState<string[]>([])
  const [difficulty, setDifficulty] = useState('medium')
  const [mixMode, setMixMode] = useState<MixMode>('mixed')
  const [qType, setQType] = useState('single')
  const [count, setCount] = useState(5)
  const [typeCounts, setTypeCounts] = useState<Record<string, number>>(() => splitRatio31(5))
  const [typeStats, setTypeStats] = useState<any>(null)
  // 题库优先(与随堂测验同口径): 先复用题库匹配题, 不足才 AI 新生成
  const [preferBank, setPreferBank] = useState(true)
  const [generating, setGenerating] = useState(false)
  const [questions, setQuestions] = useState<any[]>([])
  const [title, setTitle] = useState('')
  const typeOptionsKey = TYPE_OPTIONS.map(o => o.value).join(',')
  const typePlan = useMemo(() => {
    // 过滤管理员已停用的题型：控件可能还保留着旧选择，提交前必须清掉。
    const allowed = new Set(typeOptionsKey.split(',').filter(Boolean))
    if (mixMode === 'single') {
      return qType && allowed.has(qType) && count > 0 ? [{ type: qType, count }] : []
    }
    return Object.entries(typeCounts)
      .filter(([type, n]) => allowed.has(type) && Number(n) > 0)
      .map(([type, count]) => ({ type, count: Number(count) }))
  }, [mixMode, qType, count, typeCounts, typeOptionsKey])
  const totalTypeCount = useMemo(
    () => typePlan.reduce((sum, item) => sum + item.count, 0), [typePlan])
  const actualTypeCounts = useMemo(() => {
    const out: Record<string, number> = {}
    questions.forEach((q: any) => {
      const t = String(q?.type || '')
      if (t) out[t] = (out[t] || 0) + 1
    })
    return out
  }, [questions])
  // 统一活动范围选择器(与随堂测验/投票/抢答一致): 任教班级/年级/班级/指定学生
  const [publishScope, setPublishScope] = useState<ActivityScopeValue>({
    target_scope: 'teacher_classes', target_grade: '', target_class: '', target_users: '',
  })
  const [publishing, setPublishing] = useState(false)
  const [sessions, setSessions] = useState<any[]>([])
  const [sessionPage, setSessionPage] = useState(1)
  /** 错题巩固独立分页，和普通练习互不影响 */
  const [wrongBookPage, setWrongBookPage] = useState(1)
  const [loadingSessions, setLoadingSessions] = useState(false)
  const user = useAuthStore(s => s.user)
  const navigate = useNavigate()
  const isAdmin = user?.role === 'admin'
  // S-GRADE: 练习详情改用抽屉(原 Modal.info 塞不下二级交互), 并支持逐题查看答卷/改分
  const [detail, setDetail] = useState<any>(null)
  const [detailOpen, setDetailOpen] = useState(false)
  const [detailLoading, setDetailLoading] = useState(false)
  const [detailSid, setDetailSid] = useState<number | null>(null)
  const [sheetAttempt, setSheetAttempt] = useState<any>(null)
  const [draft, setDraft] = useState<Record<string, { score: number; comment: string }>>({})
  const [savingReview, setSavingReview] = useState(false)
  // S-GRADING: 手动触发该练习的主观题批改(不等后台节拍)
  const [gradingNow, setGradingNow] = useState(false)
  // 抽屉是否还开着：批改是异步的，闭包里的 detailOpen 会过期，只能靠 ref 判断
  const detailOpenRef = useRef(false)
  // ref 只在 effect 里同步：render 期写 ref 违反 React Compiler 规则（eslint 报 error）
  useEffect(() => { detailOpenRef.current = detailOpen }, [detailOpen])
  // R1: 详情页的 AI 学情分析(缓存到 sessionStorage, 避免每次打开都烧一次 token)
  const [detailAiAnalysis, setDetailAiAnalysis] = useState<string | null>(null)
  const [detailAiLoading, setDetailAiLoading] = useState(false)
  const [detailAiCached, setDetailAiCached] = useState(false)
  const [notifying, setNotifying] = useState(false)

  useEffect(() => {
    // 加载学科列表
    apiClient.get('/api/config/subjects').then(({ data }) => {
      if (data?.subjects?.length > 0) {
        setSubjectOptions(data.subjects)
        setSubject(data.default || data.subjects[0])
      }
    }).catch((err) => { reportLoadError(err, { key: 'practice.subjects' }) })
  }, [])

  const generateQuestions = async () => {
    if (!kpInput.trim()) { message.warning(t('inputKp')); return }
    if (!typePlan.length || totalTypeCount < 1 || totalTypeCount > 20) {
      message.warning(t('mixNoQuestions'))
      return
    }
    setGenerating(true)
    setQuestions([])
    setTypeStats(null)
    try {
      const { data } = await apiClient.post('/api/practice/generate-async', {
        knowledge_points: kpInput.trim(), subject,
        question_type: mixMode === 'single' ? qType : 'mixed',
        count: totalTypeCount,
        type_plan: typePlan,
        difficulty, prefer_bank: preferBank,
      })
      message.info(t('aiGeneratingWait'))
      const result = await pollAiTask(data.task_id, 120000)
      if (result?.error) {
        message.error(result.error)
      } else if (result) {
        setQuestions(result.questions || [])
        setTypeStats(result.type_stats || null)
        setTitle(`${kpInput.trim()}${t('practiceSuffix')}`)
        message.success(t('generatedCount', { count: result.total || result.questions?.length || 0 }))
        if (result.note) message.info(result.note)
      } else {
        message.error(t('aiTimeout'))
      }
    } catch (e: any) { message.error(e.response?.data?.detail || t('generateFailed')) }
    finally { setGenerating(false) }
  }

  // 重试回调不能直接引用 loadSessions 自身（编译器报"声明前访问"），用 ref 间接调用
  const loadSessionsRef = useRef<() => Promise<void>>(async () => {})
  const loadSessions = useCallback(async () => {
    setLoadingSessions(true)
    try {
      // sort=custom：手动调过顺序的排前面，没调过的仍按创建时间倒序
      const { data } = await apiClient.get('/api/practice/sessions', { params: { sort: 'custom' } })
      setSessions(data.sessions || [])
    } catch (err) {
      reportLoadError(err, { key: 'PracticePage.loadSessions', retry: () => { void loadSessionsRef.current() } })
    } finally { setLoadingSessions(false) }
  }, [])
  useEffect(() => { loadSessionsRef.current = loadSessions }, [loadSessions])

  /** 拖动排序落库：本地立即生效，失败回滚成服务端顺序 */
  const handleReorderClassSessions = async (nextIds: Array<number | string>) => {
    const byId = new Map(classSessions.map((s: any) => [s.id, s]))
    const ordered = nextIds.map((id) => byId.get(Number(id))).filter(Boolean) as any[]
    if (ordered.length !== classSessions.length) { void loadSessions(); return }
    setSessions([...ordered, ...wrongBookAll])
    setOrderSaving(true)
    try {
      await apiClient.post('/api/practice/sessions/reorder', { ids: ordered.map((s) => s.id) })
      message.success(t('listOrderSaved'))
    } catch (err: any) {
      message.error(err?.response?.data?.detail || t('listOrderFailed'))
      void loadSessions()
    } finally {
      setOrderSaving(false)
    }
  }

  // publish=false → 存为草稿（学生看不到），之后在列表里用「发布」开关放出去
  const publishSession = async (publish = true) => {
    if (!title.trim()) { message.warning(t('inputTitle')); return }
    setPublishing(true)
    try {
      const { data } = await apiClient.post('/api/practice/sessions', {
        title: title.trim(),
        knowledge_points: kpInput.trim(),
        question_ids: questions.map((q: any) => q.id),
        target_scope: publishScope.target_scope,
        target_grade: publishScope.target_grade,
        target_class: publishScope.target_class,
        target_users: publishScope.target_users,
        subject,
        publish,
      })
      message.success(data.message)
      setQuestions([])
      setAiGenOpen(false)
      setTab('sessions')
      setSessionPage(1)
      loadSessions()
    } catch (e: any) { message.error(e.response?.data?.detail || t('publishFailed')) }
    finally { setPublishing(false) }
  }

  useEffect(() => { if (tab === 'sessions') loadSessions() }, [tab, loadSessions])

  const viewSessionDetail = async (id: number) => {
    setDetailSid(id)
    setDetailOpen(true)
    setDetailLoading(true)
    // 换了一场练习, AI 分析结果不能沿用上一场的；详情本身同理（先打开后填充）
    setDetail(null)
    setDetailAiAnalysis(null)
    setDetailAiCached(false)
    try {
      const { data } = await apiClient.get(`/api/practice/sessions/${id}`)
      setDetail(data)
    } catch (err: any) {
      if (err?.response?.status === 403) {
        // 未绑定到课程知识点的他人练习：后端 detail 已说明原因，友好提示后收起弹窗，
        // 不再弹通用"加载失败"再跳回列表
        message.warning(err?.response?.data?.detail || t('loadDetailFailed'))
        setDetailOpen(false)
        setDetailSid(null)
      } else {
        message.error(t('loadDetailFailed'))
      }
    } finally { setDetailLoading(false) }
  }

  // 从课程导学「绑定资源」点进来：/practice?open=<练习id> 直接看这场练习的详情
  useEffect(() => {
    const target = searchParams.get('open')
    if (!target || openedRef.current) return
    openedRef.current = true
    setSearchParams({}, { replace: true })
    setTab('sessions')
    const sid = Number(target)
    if (Number.isFinite(sid)) void viewSessionDetail(sid)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [searchParams])

  // 「绑定即授权」只读预览：非创建者教师可看题目内容，批改/提醒/导出/学情统计不下发
  const detailReadonly = detail?.is_owner === false

  /** R1: 详情页 AI 学情分析(异步任务 → 轮询), 结果按练习 id 缓存 24h */
  const runDetailAiAnalysis = async (force = false) => {
    if (!detailSid) return
    const cacheKey = `practice-ai:${detailSid}`
    if (!force) {
      try {
        const raw = sessionStorage.getItem(cacheKey)
        if (raw) {
          const cached = JSON.parse(raw)
          if (cached?.text && Date.now() - Number(cached.ts || 0) < 24 * 3600 * 1000) {
            setDetailAiAnalysis(cached.text)
            setDetailAiCached(true)
            return
          }
        }
      } catch { /* 缓存坏了就当没有 */ }
    }
    setDetailAiLoading(true)
    setDetailAiAnalysis(null)
    setDetailAiCached(false)
    try {
      const { data } = await apiClient.get(
        `/api/practice/sessions/${detailSid}/ai-analysis`, { timeout: 180000 })
      let text: string | null = null
      if (data.task_id) {
        const out: any = await pollAiTask(data.task_id, 180000)
        if (out?.analysis) text = out.analysis
        else if (out) text = out.analysis
        else message.error(t('aiAnalyzeTimeout'))
      } else {
        text = data.analysis
      }
      if (text) {
        setDetailAiAnalysis(text)
        try { sessionStorage.setItem(cacheKey, JSON.stringify({ text, ts: Date.now() })) } catch { /* 存不下就算了 */ }
      }
    } catch (e: any) {
      message.error(e?.response?.data?.detail || t('aiAnalyzeFailed'))
    } finally {
      setDetailAiLoading(false)
    }
  }

  /** P1-6: 一键提醒未提交学生 */
  const notifyUnsubmitted = async () => {
    if (!detailSid) return
    setNotifying(true)
    try {
      const { data } = await apiClient.post(
        `/api/practice/sessions/${detailSid}/notify-unsubmitted`)
      if (data?.notified > 0) message.success(t('notifySent', { count: data.notified }))
      else message.info(t('notifyNone'))
    } catch (e: any) {
      message.error(e?.response?.data?.detail || t('notifyFailed'))
    } finally {
      setNotifying(false)
    }
  }

  /** S-GRADING: 立刻批改该练习待判的主观题，进度走 AI 任务轮询 */
  const gradeNow = async () => {
    if (!detailSid) return
    setGradingNow(true)
    try {
      const { data } = await apiClient.post(`/api/practice/sessions/${detailSid}/grade-now`)
      if (!data?.task_id) {
        message.info(data?.message || t('noPendingToGrade'))
        if (detailOpenRef.current) await viewSessionDetail(detailSid)
        return
      }
      message.info(t('gradingStarted', { count: data.pending_sessions || 0 }))
      const res = await pollAiTask(data.task_id, 240000)
      if (res?.error) message.error(res.error)
      else if (res) {
        message.success(t('gradingDone', { graded: res.graded ?? 0, review: res.to_review ?? 0 }))
        // 教师可能已经把抽屉关掉了, 别再把抽屉强行打开
        if (detailOpenRef.current) await viewSessionDetail(detailSid)
        loadSessions()
      } else {
        message.warning(t('gradingTimeoutRefresh'))
        if (detailOpenRef.current) await viewSessionDetail(detailSid)
      }
    } catch (e: any) {
      message.error(e.response?.data?.detail || t('gradingFailed'))
    } finally { setGradingNow(false) }
  }

  /** 打开某个学生的答卷：草稿初值取当前逐题得分与已有教师评语 */
  const openSheet = (a: any) => {
    const g: Record<string, any> = a?.graded || {}
    const d: Record<string, { score: number; comment: string }> = {}
    Object.keys(g).forEach((qid: string) => {
      d[qid] = { score: Number(g[qid]?.score ?? 0), comment: String(g[qid]?.teacher_comment ?? '') }
    })
    setDraft(d)
    setSheetAttempt(a)
  }

  const saveReview = async () => {
    if (!sheetAttempt) return
    // 只提交真正改过的题: 未动过的题保持原判分来源(否则 AI/系统判的题会被误标成「教师批改」)
    const stored: Record<string, any> = sheetAttempt.graded || {}
    const scores: Record<string, number> = {}
    const comments: Record<string, string> = {}
    Object.entries(draft).forEach(([qid, v]) => {
      const old = stored[qid]
      if (!old) return
      if (Number(v.score) !== Number(old.score ?? 0)) scores[qid] = v.score
      const oldComment = String(old.teacher_comment ?? '')
      if (v.comment.trim() !== oldComment.trim()) comments[qid] = v.comment
    })
    if (Object.keys(scores).length === 0 && Object.keys(comments).length === 0) {
      message.info(t('noChangeToSave'))
      return
    }
    setSavingReview(true)
    try {
      await apiClient.post('/api/practice/review', {
        attempt_id: sheetAttempt.id,
        question_scores: scores,
        question_comments: comments,
      })
      message.success(t('reviewSaved'))
      setSheetAttempt(null)
      if (detailSid) await viewSessionDetail(detailSid)
      loadSessions()
    } catch (e: any) {
      message.error(e.response?.data?.detail || t('reviewSaveFailed'))
    } finally { setSavingReview(false) }
  }

  const endSession = async (sid: number) => {
    try {
      await apiClient.put(`/api/practice/sessions/${sid}/end`)
      message.success(t('endedSuccess'))
      loadSessions()
    } catch (e: any) { message.error(e.response?.data?.detail || t('operationFailed')) }
  }

  // 发布开关：草稿 → 发布；进行中 → 结束（确认后）；已结束 → 重新开启
  const [statusBusy, setStatusBusy] = useState<number | null>(null)
  // 改名称：任何状态都能改，不影响已收的答卷
  const [renameTarget, setRenameTarget] = useState<any>(null)
  const [renameValue, setRenameValue] = useState('')
  const [renaming, setRenaming] = useState(false)
  const submitRename = async () => {
    if (!renameTarget) return
    if (!renameValue.trim()) { message.warning(t('inputTitle')); return }
    setRenaming(true)
    try {
      await apiClient.put(`/api/practice/sessions/${renameTarget.id}`, { title: renameValue.trim() })
      message.success(t('renamedOk'))
      setRenameTarget(null)
      await loadSessions()
    } catch (e: any) {
      message.error(e.response?.data?.detail || t('updateFailed'))
    } finally { setRenaming(false) }
  }
  const publishOrReopen = async (r: any) => {
    setStatusBusy(r.id)
    try {
      const action = r.status === 'draft' ? 'publish' : 'reopen'
      await apiClient.post(`/api/practice/sessions/${r.id}/${action}`)
      message.success(action === 'publish' ? t('publishedOk') : t('reopenedOk'))
      await loadSessions()
    } catch (e: any) {
      message.error(e.response?.data?.detail || t('updateFailed'))
    } finally { setStatusBusy(null) }
  }

  const deleteSession = async (sid: number) => {
    try {
      await apiClient.delete(`/api/practice/sessions/${sid}`)
      message.success(t('deletedSuccess'))
      loadSessions()
    } catch (e: any) { message.error(e.response?.data?.detail || t('deleteFailed')) }
  }

  // ── 错题巩固（source='wrong_book'，系统按人推送）与普通练习分开列，各自分页 ──
  const isWrongBook = (r: any) => r?.source === 'wrong_book'
  const wrongBookAll = useMemo(() => sessions.filter(isWrongBook), [sessions])
  const classSessions = useMemo(() => sessions.filter((r: any) => !isWrongBook(r)), [sessions])

  // 已发布练习的查找：标题关键词 + 状态 + 学科（列表本来是全量下发，本地筛即可）
  const [pKw, setPKw] = useState('')
  const [pStatus, setPStatus] = useState<'all' | 'draft' | 'active' | 'ended'>('all')
  const [pSubject, setPSubject] = useState('')
  // 默认按教师拖出来的顺序展示；拖动排序不分页
  const [orderSaving, setOrderSaving] = useState(false)

  const pSubjects = useMemo(
    () => Array.from(new Set(classSessions.map((s: any) => String(s.subject || '').trim()).filter(Boolean)))
      .sort((a, b) => a.localeCompare(b, 'zh-Hans-CN'))
      .map((s) => ({ value: s, label: s })),
    [classSessions],
  )

  /** 关键词 + 学科命中（不算状态），状态页签的条数基于它统计 */
  const pMatched = useMemo(() => {
    const k = pKw.trim().toLowerCase()
    return classSessions.filter((s: any) => {
      if (pSubject && String(s.subject || '').trim() !== pSubject) return false
      if (!k) return true
      return `${s.title || ''} ${s.knowledge_points || ''} ${s.creator_username || ''}`
        .toLowerCase().includes(k)
    })
  }, [classSessions, pKw, pSubject])

  const pStatusCount = useMemo(() => ({
    draft: pMatched.filter((s: any) => s.status === 'draft').length,
    active: pMatched.filter((s: any) => s.status === 'active').length,
    ended: pMatched.filter((s: any) => s.status === 'ended').length,
  }), [pMatched])

  const classFiltered = useMemo(
    () => (pStatus === 'all' ? pMatched : pMatched.filter((s: any) => s.status === pStatus)),
    [pMatched, pStatus],
  )

  // 错题巩固的细分：按天筛 + 按学生筛 + 分组展示（练习一多，混在一起根本找不到）
  const [wbDays, setWbDays] = useState<'all' | '7' | '30'>('all')
  const [wbStudent, setWbStudent] = useState('')
  const [wbGroup, setWbGroup] = useState<'date' | 'student' | 'none'>('date')

  /** 错题巩固里出现过的学生（用户名 → 姓名），用于"按学生"筛选/分组 */
  const wbStudents = useMemo(() => {
    const m = new Map<string, string>()
    wrongBookAll.forEach((s: any) => {
      ;(s.target_students || []).forEach((u: string) => {
        m.set(u, s.target_student_names?.[u] || m.get(u) || u)
      })
    })
    return Array.from(m, ([value, label]) => ({ value, label }))
      .sort((a, b) => a.label.localeCompare(b.label, 'zh-Hans-CN'))
  }, [wrongBookAll])

  // 「最近 N 天」的基准时间：随 sessions 一起刷新，避免长时间挂页时一直用挂载时的 now
  const [nowTs, setNowTs] = useState(0)
  useEffect(() => { setNowTs(Date.now()) }, [sessions])

  const wrongBookSessions = useMemo(() => {
    const days = wbDays === 'all' ? 0 : Number(wbDays)
    const limit = days ? days * 86400000 : 0
    const now = nowTs
    return wrongBookAll.filter((s: any) => {
      if (wbStudent && !(s.target_students || []).includes(wbStudent)) return false
      if (limit) {
        // created_at 形如 "2026-10-30 18:55"（无时区），补 T 才能被 Date.parse 认
        const t = Date.parse(String(s.created_at || '').replace(' ', 'T'))
        if (!Number.isFinite(t) || now - t > limit) return false
      }
      return true
    })
  }, [wrongBookAll, wbDays, wbStudent, nowTs])

  const PAGE_SIZE = 10
  const listSessions = tab === 'wrongbook' ? wrongBookSessions : classFiltered
  const listPage = tab === 'wrongbook' ? wrongBookPage : sessionPage
  const setListPage = tab === 'wrongbook' ? setWrongBookPage : setSessionPage
  // 删除/筛选后当前页可能越界，渲染前夹一下，避免翻到空白页
  const maxPage = Math.max(1, Math.ceil(listSessions.length / PAGE_SIZE))
  const safePage = Math.min(listPage, maxPage)

  /** 当前页按「日期 / 学生」分组，分组头 + 卡片；不分组时返回单个匿名组 */
  const pageGroups = useMemo(() => {
    const items = listSessions.slice((safePage - 1) * PAGE_SIZE, safePage * PAGE_SIZE)
    if (tab !== 'wrongbook' || wbGroup === 'none') return [{ key: '', label: '', items }]
    const gmap = new Map<string, any[]>()
    items.forEach((r: any) => {
      const key = wbGroup === 'date'
        ? (String(r.created_at || '').slice(0, 10) || '-')
        : (r.target_student_names?.[r.target_students?.[0]] || r.target_students?.[0] || t('unknownStudent'))
      if (!gmap.has(key)) gmap.set(key, [])
      gmap.get(key)!.push(r)
    })
    return Array.from(gmap, ([key, items]) => ({ key, label: key, items }))
  }, [listSessions, safePage, tab, wbGroup, t])

  const renderSessionCard = (r: any) => {
    const students: string[] = r.target_students || []
    const scope = students.length
      ? 'individual'
      : (r.target_scope || (String(r.target_grade || '').trim() ? 'grade' : 'teacher_classes'))
    return (
      <Card size="small" hoverable style={{ marginBottom: 8, cursor: 'pointer' }}
        onClick={() => viewSessionDetail(r.id)}>
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'flex-start', gap: 12 }}>
          <div style={{ flex: 1, minWidth: 0 }}>
            <Text strong>{r.title}</Text>
            <div style={{ marginTop: 4 }}>
              {r.status === 'draft'
                ? <Tag>{t('draft')}</Tag>
                : r.status === 'active'
                ? <Tag color="green">{t('inProgress')}</Tag>
                : <Tag color="red">{t('endedSuccess')}</Tag>}
              <Tag color="blue">
                {r.creator_username === 'system' ? t('systemGenerated') : r.creator_username}
              </Tag>
              <Tag>{t('subject')}：{r.subject || '-'}</Tag>
              <ScopeTag scope={scope} grade={r.target_grade} classes={r.target_class}
                users={students.join(',')} />
              {r.source === 'wrong_book' && students.length > 0 && (
                <Tag color="green">
                  {students.map((u: string) => r.target_student_names?.[u] || u).join('、')}
                </Tag>
              )}
              {r.source === 'wrong_book' && <Tag color="purple">{t('sourceWrongBook')}</Tag>}
              <Text type="secondary" style={{ fontSize: 12 }}>
                {t('questionCountTitle')} {r.question_count} · {t('totalScoreTitle')} {r.total_score}
                {/* P2-18: 草稿学生根本看不到，"已提交 0/N"是噪音 */}
                {r.status !== 'draft' && ` · ${t('submitted')} ${r.submitted_count}/${r.student_count}`}
                {/* 创建时间：与抢答/白板/测验的卡片同口径，方便按时间找最近布置的那份 */}
                {' · '}{t('createdAt')} {relativeTime(r.created_at)}
              </Text>
            </div>
          </div>
          <span onClick={(e) => e.stopPropagation()}>
            <Space size={2} wrap={false} style={{ whiteSpace: 'nowrap' }}>
              {/* 发布 / 结束 / 重开：与考试中心同一套。P3-21: 颜色走主题 token（写死 #52c41a/#ff4d4f
                  在暗夜星空主题下刺眼，也违反第一轮"颜色用 CSS 变量"硬约束）。P2-16: 补 aria-label。 */}
              {r.status === 'draft' && (
                <Tooltip title={t('publishAction')}>
                  <Button size="small" aria-label={t('publishAction')} icon={<PlayCircleOutlined />}
                    style={{ color: token.colorSuccess }} loading={statusBusy === r.id}
                    onClick={() => publishOrReopen(r)} />
                </Tooltip>
              )}
              {r.status === 'active' && (
                <Tooltip title={t('endAction')}>
                  <Button size="small" aria-label={t('endAction')} icon={<PauseCircleOutlined />}
                    style={{ color: token.colorError }}
                    onClick={() => modalApi.confirm({
                      title: t('endConfirm'), okText: t('endAction'), cancelText: t('cancel'),
                      okButtonProps: { danger: true },
                      onOk: () => endSession(r.id),
                    })} />
                </Tooltip>
              )}
              {r.status === 'ended' && (
                <Tooltip title={t('reopenAction')}>
                  <Button size="small" aria-label={t('reopenAction')} icon={<RedoOutlined />}
                    loading={statusBusy === r.id} onClick={() => publishOrReopen(r)} />
                </Tooltip>
              )}
              <Tooltip title={t('detail')}>
                <Button size="small" aria-label={t('detail')} icon={<EyeOutlined />} onClick={() => viewSessionDetail(r.id)} />
              </Tooltip>
              {/* 改名称：任何状态都能改（学生看到的标题同步更新） */}
              <Tooltip title={t('renameTitle')}>
                <Button size="small" aria-label={t('renameTitle')} icon={<EditOutlined />}
                  onClick={() => { setRenameTarget(r); setRenameValue(r.title || '') }} />
              </Tooltip>
              <ResetActivityButton activityType="practice" activityId={r.id} iconOnly onSuccess={loadSessions} />
              {/* P2-16: 导出/删除收进「更多」—— 一行 6-7 个纯图标里"重置(红)/删除(红)"最难分，
                  删除这种不可逆操作也不该和"详情"平铺同级 */}
              <Dropdown
                trigger={['click']}
                menu={{
                  items: [
                    {
                      key: 'export', icon: <DownloadOutlined />, label: t('exportResult'),
                      onClick: () => void downloadAuthedFile(`/api/export/practice/${r.id}`, 'practice-result.csv'),
                    },
                    {
                      key: 'delete', icon: <DeleteOutlined />, danger: true, label: t('delete'),
                      onClick: () => modalApi.confirm({
                        title: t('deleteConfirm'), okText: t('delete'), okButtonProps: { danger: true },
                        cancelText: t('cancel'), onOk: () => deleteSession(r.id),
                      }),
                    },
                  ],
                }}>
                <Tooltip title={t('moreActions')}>
                  <Button size="small" aria-label={t('moreActions')} icon={<MoreOutlined />} />
                </Tooltip>
              </Dropdown>
            </Space>
          </span>
        </div>
      </Card>
    )
  }

  return (
    <div>
      <PageHeader
        icon={<FormOutlined />}
        title={t('syncPractice')}
        subtitle={t('teacherSubtitle')}
        extra={(
          <Space wrap size={8}>
            <AiRuntimeChips />
            <Button icon={<RobotOutlined />} onClick={() => setAiGenOpen(true)}>
              {t('aiGenerate')}
            </Button>
            <Button type="primary" icon={<PlusOutlined />} onClick={() => setManualOpen(true)}>
              {t('manualCreate')}
            </Button>
          </Space>
        )}
      >
        <Segmented
          value={tab}
          onChange={(v) => setTab(v as 'sessions' | 'wrongbook')}
          options={[
            { value: 'sessions', label: `${t('publishedPractices')}${classSessions.length > 0 ? ` (${classSessions.length})` : ''}` },
            { value: 'wrongbook', label: `${t('wrongBookPractices')}${wrongBookSessions.length > 0 ? ` (${wrongBookSessions.length})` : ''}` },
          ]}
        />
      </PageHeader>

      <Card>
      <Modal
        open={aiGenOpen}
        onCancel={() => setAiGenOpen(false)}
        footer={null}
        width="min(980px, 96vw)"
        title={<Space><RobotOutlined />{t('aiGenerate')}</Space>}
        destroyOnHidden
      >
      {aiGenOpen && (
        <>
          <Card size="small" style={{ marginBottom: 16 }}>
            <Space orientation="vertical" style={{ width: '100%' }}>
              {/* 知识点：与试题管理同款控件（下拉选课程知识点 + 直接手输，逗号/顿号分词） */}
              <KnowledgePointSelect
                subject={subject}
                value={splitKps(kpInput)}
                onChange={(v) => setKpInput(joinKps(v as string[]))}
                style={{ width: '100%' }}
              />
              <QuestionMixEditor
                mode={mixMode}
                onModeChange={setMixMode}
                singleType={qType}
                onSingleTypeChange={setQType}
                singleCount={count}
                onSingleCountChange={setCount}
                counts={typeCounts}
                onCountsChange={setTypeCounts}
                options={TYPE_OPTIONS}
                max={20}
              />
              <Space wrap>
                <Select value={subject} onChange={setSubject} style={{ width: 130 }}>
                  {subjectOptions.map(s => <Select.Option key={s} value={s}>{s}</Select.Option>)}
                </Select>
                <Select value={difficulty} onChange={setDifficulty} style={{ width: 100 }}>
                  <Select.Option value="easy">{t('easy')}</Select.Option>
                  <Select.Option value="medium">{t('medium')}</Select.Option>
                  <Select.Option value="hard">{t('hard')}</Select.Option>
                </Select>
                <Tooltip title={t('preferBankTip')}>
                  <Space size={4}>
                    <Switch size="small" checked={preferBank} onChange={setPreferBank} />
                    <Text style={{ fontSize: 12 }}>{t('preferBank')}</Text>
                  </Space>
                </Tooltip>
                <Button type="primary" icon={<RobotOutlined />} loading={generating} onClick={generateQuestions}>
                  {t('aiGenerate')}
                </Button>
              </Space>
            </Space>
          </Card>

          {generating && <Spin description={t('aiGeneratingWait')} style={{ display: 'block', margin: '40px auto' }} />}

          {questions.length > 0 && typeStats && (() => {
            const requested: Record<string, number> = typeStats.requested || {}
            const detail = Object.entries(actualTypeCounts)
              .filter(([, n]) => n > 0)
              .map(([type, n]) => `${TYPE_LABELS_LOCAL[type] || type} ${n}`)
              .join(' · ')
            const shortages = Object.entries(requested)
              .filter(([type, n]) => Number(actualTypeCounts[type] || 0) < Number(n))
              .map(([type, n]) => t('mixShortage', {
                type: TYPE_LABELS_LOCAL[type] || type,
                actual: actualTypeCounts[type] || 0,
                requested: n,
              }))
            return (
              <Alert
                type={shortages.length ? 'warning' : 'success'}
                showIcon
                style={{ marginBottom: 12 }}
                title={t('mixActualSummary', { detail: detail || '—' })}
                description={shortages.length ? shortages.join('；') : undefined}
              />
            )
          })()}

          {questions.map((q, i) => (
            <Card key={q.id} size="small" title={t('questionNWithType', { n: i+1, type: typeLabel[q.type] || q.type })}
              extra={
                <Space size={4}>
                  <Tag>{q.difficulty === 'easy' ? t('easy') : q.difficulty === 'hard' ? t('hard') : t('medium')}</Tag>
                  {/* P1-7: 整卷接受或整卷重来 —— 1 题坏了要再烧一次 token。单题可直接剔除 */}
                  <Popconfirm title={t('removeQuestionConfirm')}
                    onConfirm={() => {
                      setQuestions((prev: any[]) => prev.filter((_, x) => x !== i))
                      message.success(t('questionRemoved'))
                    }}>
                    <Button size="small" type="text" danger aria-label={t('removeQuestion')} icon={<DeleteOutlined />} />
                  </Popconfirm>
                </Space>
              }
              style={{ marginBottom: 8, overflowX: 'auto' }}>
              <div style={{ overflowX: 'auto' }}>
                <FormulaRenderer content={q.question} />
              </div>
              <MediaDisplay svgContent={q.svg_content} hasSvg={q.has_svg} mediaFiles={(q as any).media_files} />
              {q.options && Object.entries(q.options).map(([k, v]) => (
                <div key={k} style={{ whiteSpace: 'pre-wrap', wordBreak: 'break-word' }}><Text type="secondary">{k}. <FormulaRenderer content={v as string} inline /></Text></div>
              ))}
              <div style={{ marginTop: 8 }}><Tag color="blue">{t('correctAnswer')}：{q.answer}</Tag></div>
            </Card>
          ))}

          {questions.length > 0 && (
            <Card size="small" style={{ marginTop: 16 }}>
              <Space orientation="vertical" style={{ width: '100%' }}>
                <Input placeholder={t('title')} value={title} onChange={e => setTitle(e.target.value)} />
                <ActivityScopeSelector value={publishScope} onChange={setPublishScope} showAllOption={isAdmin} />
                <Space wrap>
                  {/* 默认存草稿（与考试一致）：确认无误后再在列表里点「发布」 */}
                  <Button type="primary" loading={publishing} onClick={() => publishSession(false)}>
                    {t('saveDraft')}
                  </Button>
                  <Button loading={publishing} onClick={() => publishSession(true)}>
                    {t('publishNow')}
                  </Button>
                </Space>
              </Space>
            </Card>
          )}
        </>
      )}
      </Modal>

      {/* 已发布练习的查找：关键词 / 状态 / 学科 */}
      {tab === 'sessions' && (
        <Space wrap style={{ marginBottom: 12 }} size={8}>
          <Input allowClear prefix={<SearchOutlined />} placeholder={t('pSearchPh')}
            style={{ width: 220 }} value={pKw}
            onChange={(e) => { setPKw(e.target.value); setSessionPage(1) }} />
          <Segmented size="small" value={pStatus}
            onChange={(v) => { setPStatus(v as 'all' | 'draft' | 'active' | 'ended'); setSessionPage(1) }}
            options={[
              { value: 'all', label: `${t('all')} (${pMatched.length})` },
              { value: 'draft', label: `${t('draft')} (${pStatusCount.draft})` },
              { value: 'active', label: `${t('inProgress')} (${pStatusCount.active})` },
              { value: 'ended', label: `${t('endedSuccess')} (${pStatusCount.ended})` },
            ]} />
          <Select size="small" style={{ width: 130 }} allowClear
            placeholder={t('subject')} value={pSubject || undefined}
            onChange={(v) => { setPSubject(v || ''); setSessionPage(1) }}
            options={pSubjects} />

          {(pKw || pStatus !== 'all' || pSubject) && (
            <Button size="small"
              onClick={() => { setPKw(''); setPStatus('all'); setPSubject(''); setSessionPage(1) }}>
              {t('clearFilter')}
            </Button>
          )}
        </Space>
      )}

      {/* 错题巩固细分：时间范围（最近 N 天）/ 指定学生 / 分组方式 */}
      {tab === 'wrongbook' && (
        <Space wrap style={{ marginBottom: 12 }} size={8}>
          <Text type="secondary" style={{ fontSize: 12 }}>{t('wbTimeRange')}</Text>
          <Segmented size="small" value={wbDays}
            onChange={(v) => { setWbDays(v as 'all' | '7' | '30'); setWrongBookPage(1) }}
            options={[
              { value: 'all', label: t('wbAllTime') },
              { value: '7', label: t('wbLast7') },
              { value: '30', label: t('wbLast30') },
            ]} />
          <Select size="small" style={{ width: 150 }} allowClear
            placeholder={t('wbAllStudents')}
            value={wbStudent || undefined}
            onChange={(v) => { setWbStudent(v || ''); setWrongBookPage(1) }}
            options={wbStudents} />
          <Text type="secondary" style={{ fontSize: 12 }}>{t('wbGroupBy')}</Text>
          <Segmented size="small" value={wbGroup}
            onChange={(v) => setWbGroup(v as 'date' | 'student' | 'none')}
            options={[
              { value: 'date', label: t('wbGroupDate') },
              { value: 'student', label: t('wbGroupStudent') },
              { value: 'none', label: t('wbGroupNone') },
            ]} />
          {(wbDays !== 'all' || wbStudent) && (
            <Button size="small" onClick={() => { setWbDays('all'); setWbStudent(''); setWrongBookPage(1) }}>
              {t('clearFilter')}
            </Button>
          )}
        </Space>
      )}

      {(tab === 'sessions' || tab === 'wrongbook') && (
        loadingSessions ? <Spin style={{ display: 'block', margin: '40px auto' }} />
        : listSessions.length === 0
          ? <Result icon={<FileTextOutlined />}
              title={tab === 'wrongbook' ? t('noWrongBookPractices') : t('publishedRecords')}
              subTitle={tab === 'wrongbook'
                ? (wrongBookAll.length > 0 ? t('wbNoMatch') : undefined)
                : (classSessions.length > 0 ? t('noMatchFilter') : undefined)} />
          // 卡片列表（与随堂测验/快速投票同款）：列宽不用斤斤计较，操作图标也一定在同一行
          : tab === 'sessions' && !pKw && pStatus === 'all' && !pSubject ? (
            // 未筛选时整页展示、可直接拖动（筛选后顺序含义不明确，回落到普通分页列表）
            <Spin spinning={orderSaving} tip={t('saving')}>
              <DragSortList
                items={listSessions}
                getId={(s: any) => s.id}
                renderItem={(s: any) => renderSessionCard(s)}
                onReorder={handleReorderClassSessions}
                handleHint={t('dragSortHint')}
              />
            </Spin>
          ) : <>
            {pageGroups.map((g) => (
              <div key={g.key || 'all'}>
                {/* 分组头：日期（2026-10-30）或学生姓名，右挂条数 */}
                {g.key && (
                  <div style={{ display: 'flex', alignItems: 'center', gap: 6, margin: '4px 0 8px' }}>
                    <Text strong style={{ fontSize: 13 }}>{g.label}</Text>
                    <Tag style={{ marginInlineEnd: 0 }}>{g.items.length}</Tag>
                  </div>
                )}
                <RowList items={g.items} split={false} renderItem={renderSessionCard} />
              </div>
            ))}
            <div style={{ marginTop: 12, textAlign: 'center' }}>
              <Pagination current={safePage} pageSize={PAGE_SIZE} total={listSessions.length}
                onChange={(p) => setListPage(p)}
                showTotal={(total: number) => t('totalItems', { count: total })} />
            </div>
          </>
      )}
      {/* ── 修改名称（草稿/进行中/已结束都可改，学生看到的标题同步更新） ── */}
      <Modal mask={{ closable: false }}
        title={t('renameTitle')}
        open={!!renameTarget}
        onCancel={() => setRenameTarget(null)}
        onOk={submitRename}
        confirmLoading={renaming}
        okText={t('save')}
        cancelText={t('cancel')}
      >
        <Input value={renameValue} maxLength={100} showCount
          onChange={(e) => setRenameValue(e.target.value)}
          onPressEnter={submitRename}
          placeholder={t('title')} />
      </Modal>

      {/* ── S-GRADE: 练习详情(题目 + 名册 + 逐个看答卷批改) —— 居中弹窗，与随堂测验结果一致 ── */}
      <Modal
        title={<Space wrap>{detail?.session?.title || t('detail')}{detailReadonly && <Tag color="orange">{t('readonlyPreview')}</Tag>}</Space>}
        open={detailOpen}
        onCancel={() => { setDetailOpen(false); setSheetAttempt(null) }}
        width="min(920px, 94vw)"
        styles={{ body: { maxHeight: '68vh', overflowY: 'auto', paddingRight: 6 } }}
        footer={
          <Space wrap>
            {/* 只读预览：批改/提醒/导出/学情分析均为创建者专属，非创建者教师不显示 */}
            {/* 还有主观题在后台批改时, 教师可以立刻催批 */}
            {!detailReadonly && Number(detail?.pending_ai_total || 0) > 0 && !detailLoading && (
              <Button type="primary" ghost icon={<ThunderboltOutlined />} loading={gradingNow} onClick={gradeNow}>
                {t('gradeNow')}
              </Button>
            )}
            {/* R1: AI 学情分析(结果缓存, 再点即重新分析) */}
            {!detailReadonly && !detailLoading && !!detail?.question_stats?.length && (
              <ReviewEntryButton sourceType="practice" sourceId={detailSid || detail?.session?.id || 0} />
            )}
            {!detailReadonly && !detailLoading && !!detail?.question_stats?.length && (
              <Button icon={<RobotOutlined />} loading={detailAiLoading}
                onClick={() => runDetailAiAnalysis(!!(detailAiAnalysis || detailAiCached))}>
                {detailAiAnalysis ? t('aiReAnalyze') : t('aiAnalyze')}
              </Button>
            )}
            {/* P1-6: 一键提醒未交（草稿学生看不到，提醒只会变成噪音——后端同样有 400 闸） */}
            {!detailReadonly && !detailLoading && detail?.session?.status !== 'draft'
              && (detail?.students || []).some((s: any) => !s.submitted) && (
              <Button icon={<BellOutlined />} loading={notifying} onClick={notifyUnsubmitted}>
                {t('notifyUnsubmitted')}
              </Button>
            )}
            {/* 分析稿生成后才能存 Word：导出只读缓存，不再二次调用模型 */}
            {!detailReadonly && (
              <Tooltip title={detailAiAnalysis ? t('exportWordTip') : t('exportWordNeed')}>
                <span style={{ display: 'inline-block', cursor: detailAiAnalysis ? 'default' : 'not-allowed' }}>
                  <Button icon={<FileTextOutlined />} disabled={!detailAiAnalysis}
                    onClick={() => void downloadAuthedFile(`/api/practice/sessions/${detailSid}/ai-analysis/export`, 'ai-analysis.docx')}>
                    {t('exportWord')}
                  </Button>
                </span>
              </Tooltip>
            )}
            {!detailReadonly && (
              <Tooltip title={t('exportResultTip')}>
                <Button icon={<DownloadOutlined />}
                  onClick={() => void downloadAuthedFile(`/api/export/practice/${detailSid}`, 'practice-result.csv')}>
                  {t('exportResult')}
                </Button>
              </Tooltip>
            )}
            <Button onClick={() => { setDetailOpen(false); setSheetAttempt(null) }}>{t('close')}</Button>
          </Space>
        }
      >
        {detailLoading && <Skeleton active paragraph={{ rows: 8 }} />}
        {!detailLoading && detail && (
          <>
            {detailReadonly && (
              <p><Text type="secondary">{t('creator')}：{detail.session?.creator_name || detail.session?.creator_username || '-'}</Text></p>
            )}
            <p>{t('knowledgePoints')}：{detail.session?.knowledge_points}</p>
            <p>{t('questionCountTitle')}：{detail.session?.question_count} · {t('totalScoreTitle')}：{detail.session?.total_score}</p>
            <Divider />
            {/* R1/UI: 竖向长条拆成三段页签 —— 概览(统计+AI) / 题目 / 名册 */}
            <Tabs
              items={[
                {
                  key: 'overview',
                  label: t('tabOverview'),
                  children: (
                    <>
                      <Row gutter={[16, 12]} style={{ marginBottom: 12 }}>
                        <Col xs={12} sm={8} md={6}>
                          <Statistic title={t('statParticipation')}
                            value={detail.stats?.participation_rate ?? 0} suffix="%" />
                          <Text type="secondary" style={{ fontSize: 12 }}>
                            {detail.stats?.submitted_count ?? 0}/{detail.stats?.student_count ?? 0}
                          </Text>
                        </Col>
                        <Col xs={12} sm={8} md={6}>
                          <Statistic title={t('statAvgScore')} value={detail.stats?.avg_score ?? 0}
                            suffix={`/ ${detail.stats?.total_score ?? detail.session?.total_score ?? 0}`} />
                        </Col>
                        <Col xs={12} sm={8} md={6}>
                          <Statistic title={t('statAvgRate')} value={detail.stats?.avg_rate ?? 0} suffix="%" />
                        </Col>
                        <Col xs={12} sm={8} md={6}>
                          <Statistic title={t('statPassRate')} value={detail.stats?.pass_rate ?? 0} suffix="%" />
                          <Text type="secondary" style={{ fontSize: 12 }}>
                            {t('statHighRate')} {detail.stats?.high_rate ?? '-'}% · {t('statLowRate')} {detail.stats?.low_rate ?? '-'}%
                          </Text>
                        </Col>
                      </Row>
                      <Text strong>{t('questionStatsTitle')}</Text>
                      <Table size="small" rowKey="question_id" style={{ marginTop: 8 }}
                        dataSource={detail.question_stats || []}
                        pagination={false}
                        locale={{ emptyText: t('statsNoData') }}
                        columns={[
                          { title: '#', key: 'idx', width: 56,
                            render: (_: any, __: any, i: number) => i + 1 },
                          { title: t('questionListTitle'), key: 'q',
                            render: (_: any, r: any) => {
                              const q = (detail.questions || [])[r.index] || {}
                              return (
                                <Tooltip title={<div style={{ maxWidth: 420 }}><FormulaRenderer content={q.question_text} /></div>}>
                                  <div style={{ display: '-webkit-box', WebkitLineClamp: 2, WebkitBoxOrient: 'vertical', overflow: 'hidden' }}>
                                    <FormulaRenderer content={q.question_text} />
                                  </div>
                                </Tooltip>
                              )
                            } },
                          { title: t('colCorrectRate'), dataIndex: 'correct_rate', width: 150,
                            render: (v: number, r: any) => (
                              <Space size={6}>
                                <Progress type="circle" percent={Math.round(Number(v) || 0)} size={30}
                                  strokeColor={percentColor(Number(v) || 0)} format={(p) => `${p}%`} />
                                <Text type="secondary" style={{ fontSize: 12 }}>
                                  {r.correct_count}/{r.total_count}
                                  {r.pending_count > 0 ? ` (+${r.pending_count} ${t('gradingPending')})` : ''}
                                </Text>
                              </Space>
                            ) },
                        ] as any} />
                      {detailAiAnalysis && (
                        <Card size="small" style={{ marginTop: 12 }} title={<Space><RobotOutlined />{t('aiAnalyze')}</Space>}>
                          {detailAiCached && (
                            <div style={{ marginBottom: 6 }}>
                              <Text type="secondary" style={{ fontSize: 12 }}>{t('aiAnalyzeCached')}</Text>
                            </div>
                          )}
                          <div className="markdown-content">
                            <FormulaRenderer content={detailAiAnalysis} />
                          </div>
                        </Card>
                      )}
                    </>
                  ),
                },
                {
                  key: 'questions',
                  label: t('tabQuestions'),
                  children: (
                    <>
                      {detail.questions?.map((q: any, i: number) => (
                        <Card key={q.question_id || i} size="small" style={{ marginBottom: 8 }}
                          title={t('questionN', { n: i + 1 })}
                          extra={(
                            <Space size={4}>
                              <Tag>{TYPE_LABELS_LOCAL[q.type] || q.type}</Tag>
                              <Tag color="blue">{t('fullScore')} {q.score}</Tag>
                              {q.question_id && user?.role !== 'student' && (
                                <Tooltip title={t('openInBankTip')}>
                                  <Button
                                    type="link" size="small" icon={<ExportOutlined />}
                                    aria-label={t('openInBankTip')}
                                    onClick={() => navigate(`/question-bank?id=${q.question_id}`)}
                                  />
                                </Tooltip>
                              )}
                            </Space>
                          )}
                        >
                          <FormulaRenderer content={q.question_text} />
                          <MediaDisplay svgContent={q.svg_content} hasSvg={q.has_svg} mediaFiles={q.media_files} size="normal" />
                          {q.options && Object.entries(q.options).map(([k, v]: [string, any]) => (
                            <div key={k} style={{ margin: '2px 0' }}>
                              <Text>{k}. <FormulaRenderer content={v as string} inline /></Text>
                            </div>
                          ))}
                          <div style={{ marginTop: 4 }}>
                            <AnswerLine color="blue" label={t('answerColon')} value={q.correct_answer} />
                          </div>
                        </Card>
                      ))}
                    </>
                  ),
                },
                {
                  key: 'roster',
                  label: t('tabRoster'),
                  children: (
                    <>
                      <Text strong>{t('submissionStatus', { count: detail.attempts?.length || 0 })}</Text>
                      <div style={{ marginTop: 8 }}>
                        <SessionRoster attempts={detail.attempts || []} students={detail.students || []} onShowSheet={openSheet} />
                      </div>
                    </>
                  ),
                },
              // 只读预览：概览统计与名册为创建者的教学数据，不展示
              ].filter((ti: any) => !(detailReadonly && (ti.key === 'overview' || ti.key === 'roster')))}
            />
          </>
        )}
      </Modal>

      {/* ── 学生答卷: 逐题作答/批改明细, 主观题可直接改分写评语 ── */}
      <Modal
        title={sheetAttempt
          ? `${sheetAttempt.student_name || sheetAttempt.student_username} · ${t('viewSheet')}`
          : t('viewSheet')}
        open={!!sheetAttempt}
        onCancel={() => setSheetAttempt(null)}
        onOk={saveReview}
        okText={t('saveReview')}
        cancelText={t('cancel')}
        okButtonProps={{ loading: savingReview }}
        width="min(900px, 94vw)"
      >
        {sheetAttempt && (
          <div>
            <Space wrap style={{ marginBottom: 8 }}>
              <Tag>{t('studentId')}：{sheetAttempt.student_username}</Tag>
              <Tag>{t('grade')}：{sheetAttempt.student_grade || '-'}</Tag>
              <Tag>{t('studentClass')}：{classText(sheetAttempt.student_class) || '-'}</Tag>
              <Tag color="blue">{t('totalScoreLabel')}：{sheetAttempt.score}/{sheetAttempt.total_score}</Tag>
              {!!sheetAttempt.teacher_reviewed && <Tag color="green">{t('gradedByTeacher')}</Tag>}
            </Space>
            <div style={{ maxHeight: '60vh', overflow: 'auto' }}>
              {(detail?.questions || []).map((q: any, i: number) => {
                const qid = String(q.question_id ?? q.id)
                const g = (sheetAttempt.graded || {})[qid] || {}
                const d = draft[qid] || { score: Number(g.score ?? 0), comment: '' }
                const mx = Number(g.max_score ?? q.score ?? 0)
                return (
                  <Card key={qid} size="small" style={{ marginBottom: 8 }}
                    title={t('questionN', { n: i + 1 })}
                    extra={
                      <Space size={4} wrap>
                        <Tag>{TYPE_LABELS_LOCAL[q.type] || q.type}</Tag>
                        <Tag color="blue">{t('fullScore')} {mx}</Tag>
                        {isGradingPending(g)
                          ? <Tag color="processing">{t('gradingPending')}</Tag>
                          : (!!g.needs_review && <Tag color="orange">{t('pendingReview')}</Tag>)}
                        <Tag>{t(gradedByKey(g.graded_by))}</Tag>
                      </Space>
                    }
                  >
                    <FormulaRenderer content={q.question_text} />
                    {q.options && Object.entries(q.options).map(([k, v]: [string, any]) => (
                      <div key={k}><Text type="secondary">{k}. <FormulaRenderer content={v as string} inline /></Text></div>
                    ))}
                    <div style={{ marginTop: 6, whiteSpace: 'pre-wrap' }}>
                      <Text>{t('yourAnswer')}：</Text>
                      <Text type={g.is_correct ? 'success' : 'danger'}>{g.student_answer || t('noHistory')}</Text>
                    </div>
                    <div><Text type="secondary">{t('correctAnswer')}：{g.correct_answer ?? q.correct_answer ?? '-'}</Text></div>
                    {!!g.feedback && (
                      <div style={{ marginTop: 4 }}>
                        <Text type="secondary">{t('aiComment')}：{g.feedback}</Text>
                      </div>
                    )}
                    {!!q.explanation && (
                      <div style={{ marginTop: 4 }}><Text type="secondary">{t('explanationColon')}<FormulaRenderer content={q.explanation} inline /></Text></div>
                    )}
                    <Space align="baseline" style={{ marginTop: 8 }} wrap>
                      <Text>{t('questionScore')}</Text>
                      <InputNumber min={0} max={mx || undefined} step={0.5} value={d.score}
                        style={{ width: 90 }}
                        onChange={(v: any) => setDraft(prev => ({ ...prev, [qid]: { ...d, score: Number(v ?? 0) } }))} />
                      <Text type="secondary">/ {mx}</Text>
                    </Space>
                    <div style={{ marginTop: 6 }}>
                      <Text>{t('teacherComment')}</Text>
                      <TextArea rows={2} value={d.comment} placeholder={t('teacherCommentPlaceholder')}
                        onChange={e => setDraft(prev => ({ ...prev, [qid]: { ...d, comment: e.target.value } }))} />
                    </div>
                  </Card>
                )
              })}
            </div>
            <Text type="secondary" style={{ fontSize: 12 }}>{t('reviewNote')}</Text>
          </div>
        )}
      </Modal>
      <ManualPracticeCreateModal
        open={manualOpen}
        subjects={subjectOptions}
        defaultSubject={subject || subjectOptions[0] || ''}
        isAdmin={isAdmin}
        onClose={() => setManualOpen(false)}
        onCreated={() => { setTab('sessions'); setSessionPage(1); void loadSessions() }}
      />
      </Card>
    </div>
  )
}

// ════════════════════════════════════════
// 主入口 — 同时导出供其他组件使用
// ════════════════════════════════════════
const PracticePage: React.FC = () => {
  const user = useAuthStore(s => s.user)
  const isTeacher = user?.role === 'admin' || user?.role === 'teacher'
  return (
    <div>
      {isTeacher ? <TeacherView /> : <StudentView />}
    </div>
  )
}

export default PracticePage
export { StudentView, TeacherView }
