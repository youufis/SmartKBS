/**
 * QuickQuizConsole — 抢答活动教师控制台
 * 实时监控学生答题进度
 */
import { studentLabel } from '../utils/studentLabel'
import React, { useState, useEffect, useRef } from 'react'
import { Card, Button, Typography, Space, Table, Tag, Spin, Progress, Row, Col, Statistic, Modal, Input, Select, Form, Popconfirm, Tooltip } from 'antd'
import { message, modalApi } from '../utils/feedback'
import {
  ThunderboltOutlined, PlayCircleOutlined, StepForwardOutlined,
  TrophyOutlined, CheckCircleOutlined, CloseCircleOutlined,
  TeamOutlined, ClockCircleOutlined, BarChartOutlined,
  StopOutlined, ReloadOutlined, DatabaseOutlined,
} from '@ant-design/icons'
import { useNavigate, useParams } from 'react-router-dom'
import apiClient from '../api/client'
import { isNonRetryableClose } from '../utils/wsClose'
import { useAuthStore } from '../stores/authStore'
import { useTranslation } from 'react-i18next'
import useSubjectOptions from '../hooks/useSubjectOptions'
import FormulaRenderer from '../components/FormulaRenderer'
import MediaDisplay from '../components/MediaDisplay'
import { reportLoadError } from '../utils/loadError'

const { Title, Text } = Typography

interface RankingEntry {
  rank: number
  student_name: string
  student_username: string
  total_score: number
  correct_count: number
  wrong_count?: number
}

const QuickQuizConsole: React.FC = () => {
  const { t } = useTranslation('interaction')
  const { roomId } = useParams<{ roomId: string }>()
  const navigate = useNavigate()
  const user = useAuthStore((s) => s.user)

  const [room, setRoom] = useState<any>(null)
  const [loading, setLoading] = useState(true)
  const [currentQuestion, setCurrentQuestion] = useState(0)
  const [totalQuestions, setTotalQuestions] = useState(0)
  const [phase, setPhase] = useState<'waiting' | 'question' | 'reveal' | 'ended'>('waiting')
  const [players, setPlayers] = useState<any[]>([])
  const [ranking, setRanking] = useState<RankingEntry[]>([])
  const [answeredCount, setAnsweredCount] = useState(0)
  const [totalPlayers, setTotalPlayers] = useState(0)
  const [optionStats, setOptionStats] = useState<Record<string, number>>({})
  const [firstBlood, setFirstBlood] = useState<string | null>(null)
  const [questionText, setQuestionText] = useState('')
  const [correctAnswer, setCorrectAnswer] = useState('')
  const [explanation, setExplanation] = useState('')
  const [options, setOptions] = useState<Record<string, string>>({})
  const [svgContent, setSvgContent] = useState('')
  const [hasSvg, setHasSvg] = useState(0)
  const [mediaFiles, setMediaFiles] = useState('')
  const [actionLoading, setActionLoading] = useState(false)
  const [answeredUsers, setAnsweredUsers] = useState<string[]>([])
  const [holdLeft, setHoldLeft] = useState(0)
  const { subjects: subjectOptions } = useSubjectOptions()
  const [bankModalOpen, setBankModalOpen] = useState(false)
  const [bankQuestions, setBankQuestions] = useState<any[]>([])
  const [bankTotal, setBankTotal] = useState(0)
  const [bankLoading, setBankLoading] = useState(false)
  const [bankType, setBankType] = useState('academic')
  const [bankFilter, setBankFilter] = useState({ subject: '', difficulty: '', keyword: '', category: '' })
  const [bankPage, setBankPage] = useState(1)
  const [selectedBankIds, setSelectedBankIds] = useState<number[]>([])
  const [addingBankQ, setAddingBankQ] = useState(false)

  const wsRef = useRef<WebSocket | null>(null)
  const reconnectRef = useRef(false)
  const autoNextRef = useRef<ReturnType<typeof setTimeout> | null>(null)
  const currentQuestionRef = useRef(0)
  const totalQuestionsRef = useRef(0)
  const phaseRef = useRef(phase)
  // 保持 ref 同步
  useEffect(() => { currentQuestionRef.current = currentQuestion }, [currentQuestion])
  useEffect(() => { totalQuestionsRef.current = totalQuestions }, [totalQuestions])
  useEffect(() => { phaseRef.current = phase }, [phase])
  // 公布停留倒计时仅作展示；推进由服务端单一时钟负责
  useEffect(() => {
    if (holdTimerRef.current) { clearInterval(holdTimerRef.current); holdTimerRef.current = null }
    if (holdLeft > 0) {
      holdTimerRef.current = setInterval(() => setHoldLeft((n) => (n > 0 ? n - 1 : 0)), 1000)
    }
    return () => { if (holdTimerRef.current) { clearInterval(holdTimerRef.current); holdTimerRef.current = null } }
  }, [holdLeft])

  const pollTimerRef = useRef<ReturnType<typeof setInterval> | null>(null)
  const holdTimerRef = useRef<ReturnType<typeof setInterval> | null>(null)

  useEffect(() => {
    loadRoom()
    connectWebSocket()
    // 轮询检测当前题目变化 + 答题情况
    pollTimerRef.current = setInterval(async () => {
      try {
        // 检测题目变化
        const qRes = await apiClient.get(`/api/quick-quiz/room/${roomId}/current-question`)
        if (qRes.data.question && qRes.data.current_question !== currentQuestionRef.current) {
          loadCurrentQuestionFromData(qRes.data)
        }
        if (qRes.data.phase === 'ended') {
          setPhase('ended')
        }
        // 本轮已答名单以服务端为准（旧口径按整场累计 correct+wrong 估算，第 2 题起几乎恒等于全员已答）
        if (Array.isArray(qRes.data.answered_usernames)) {
          setAnsweredUsers(qRes.data.answered_usernames)
          setAnsweredCount(qRes.data.answered_count ?? qRes.data.answered_usernames.length)
          if (qRes.data.total_players) setTotalPlayers(qRes.data.total_players)
        }
        const rRes = await apiClient.get(`/api/quick-quiz/room/${roomId}`)
        if (rRes.data?.players) {
          setPlayers(rRes.data.players)
          setTotalPlayers(rRes.data.players.length)
        }
        // 刷新排行
        if (phaseRef.current === 'reveal' || phaseRef.current === 'question') {
          try {
            const rankRes = await apiClient.get(`/api/quick-quiz/room/${roomId}/ranking`)
            if (rankRes.data?.ranking) setRanking(rankRes.data.ranking)
          } catch { /* ignore */ }
        }
      } catch { /* ignore */ }
    }, 2000)
    return () => {
      if (wsRef.current) wsRef.current.close()
      if (pollTimerRef.current) clearInterval(pollTimerRef.current)
    }
  }, [roomId])

  const loadRoom = async () => {
    try {
      const { data } = await apiClient.get(`/api/quick-quiz/room/${roomId}`)
      setRoom(data)
      setPlayers(data.players || [])
      if (data.status === 'ended') {
        setPhase('ended')
      } else if (data.phase === 'question' && data.current_question > 0) {
        // 已经出题了，拉取当前题目
        loadCurrentQuestion()
      }
    } catch {
      message.error(t('loadRoomFailed'))
      navigate('/quick-quiz')
    } finally {
      setLoading(false)
    }
  }

  const loadCurrentQuestionFromData = (data: any) => {
    if (!data.question) return
    setCurrentQuestion(data.current_question)
    setTotalQuestions(data.total_questions)
    setPhase(data.phase || 'question')
    setQuestionText(data.question.question_text)
    setOptions(data.question.options || {})
    setSvgContent(data.question.svg_content || '')
    setHasSvg(data.question.has_svg || 0)
    setMediaFiles(data.question.media_files || '')
    setAnsweredCount(0)
    setOptionStats({})
    setFirstBlood(null)
    setCorrectAnswer('')
    setExplanation('')
  }

  const loadCurrentQuestion = async () => {
    try {
      const res = await apiClient.get(`/api/quick-quiz/room/${roomId}/current-question`)
      loadCurrentQuestionFromData(res.data)
    } catch (err) { reportLoadError(err, { key: 'quickQuiz.currentQuestion', retry: () => { void loadCurrentQuestion() } }) }
  }

  const connectWebSocket = () => {
    if (!roomId) return
    const protocol = window.location.protocol === 'https:' ? 'wss:' : 'ws:'
    const token = localStorage.getItem('smartkb_token') || ''
    // S1: WS 现在必须带有效 token, 无凭证时不再反复重连(旧代码会 3 秒一次无限重试)
    if (!token) {
      console.warn('[quick-quiz] 缺少登录凭证, 跳过 WebSocket 连接')
      return
    }
    const wsUrl = `${protocol}//${window.location.host}/api/ws/quick-quiz/${roomId}?token=${encodeURIComponent(token)}`
    const ws = new WebSocket(wsUrl)
    wsRef.current = ws

    ws.onopen = () => {
      // 允许下一次断线继续重连（旧实现只重连一次）
      reconnectRef.current = false
      ws.send(JSON.stringify({
        type: 'register',
        data: { username: user?.username || '' }
      }))
    }

    ws.onmessage = (event) => {
      try {
        const msg = JSON.parse(event.data)
        handleWsMessage(msg)
      } catch { /* ignore */ }
    }

    ws.onclose = (event) => {
      // 鉴权失败走的是"accept 后 close(4401)"，onopen 已经把 reconnectRef 复位；
      // 不看关闭码就会 3 秒一轮无限重连（终端满屏 connection open）
      if (isNonRetryableClose(event.code)) return
      if (!reconnectRef.current) {
        reconnectRef.current = true
        setTimeout(connectWebSocket, 3000)
      }
    }

    ws.onerror = () => ws.close()
  }

  const handleWsMessage = (msg: any) => {
    switch (msg.type) {
      case 'player_list':
        setPlayers(msg.data.players || [])
        break
      case 'new_question':
        setPhase('question')
        setCurrentQuestion(msg.data.sort_order)
        setTotalQuestions(msg.data.total_questions)
        setQuestionText(msg.data.question_text)
        setOptions(msg.data.options || {})
        setSvgContent(msg.data.svg_content || '')
        setHasSvg(msg.data.has_svg || 0)
        setMediaFiles(msg.data.media_files || '')
        setAnsweredCount(0)
        setAnsweredUsers([])
        setHoldLeft(0)
        setOptionStats({})
        setFirstBlood(null)
        setCorrectAnswer('')
        setExplanation('')
        break
      case 'someone_answered':
        setAnsweredCount(msg.data.answered_count)
        break
      case 'answer_reveal':
        setPhase('reveal')
        setCorrectAnswer(msg.data.correct_answer)
        setExplanation(msg.data.explanation || '')
        setOptionStats(msg.data.option_stats || {})
        setFirstBlood(msg.data.first_blood)
        setRanking(msg.data.ranking || [])
        // 公布停留：next_in 仅用于展示倒计时；推进/结算由服务端单一时钟负责（旧版自设定时器抢先 /next 会跳题）
        setHoldLeft(msg.data.next_in || 0)
        if (msg.data.waiting_teacher) message.info(t('qqManualHold'), 4)
        break
      case 'game_end':
        setPhase('ended')
        setRanking(msg.data.final_ranking || [])
        message.success(t('quizEnded'))
        break
    }
  }

  const handleReveal = async () => {
    if (autoNextRef.current) clearTimeout(autoNextRef.current)
    setActionLoading(true)
    try {
      await apiClient.post(`/api/quick-quiz/room/${roomId}/reveal`)
      setHoldLeft(0)
    } catch (err: any) {
      const d = err.response?.data?.detail
      message.error((typeof d === 'string' && d) || t('operationFailed'))
    } finally { setActionLoading(false) }
  }

  const handleNext = async () => {
    if (autoNextRef.current) clearTimeout(autoNextRef.current)
    setActionLoading(true)
    try {
      await apiClient.post(`/api/quick-quiz/room/${roomId}/next`)
    } catch (err: any) {
      message.error(err.response?.data?.detail || t('operationFailed'))
    } finally {
      setActionLoading(false)
    }
  }

  const handleEnd = () => {
    if (autoNextRef.current) clearTimeout(autoNextRef.current)
    modalApi.confirm({
      title: t('confirmEndQuiz'),
      content: t('endQuizHint'),
      okText: t('confirmEnd'),
      cancelText: t('cancel'),
      onOk: async () => {
        try {
          await apiClient.post(`/api/quick-quiz/room/${roomId}/end`)
          setPhase('ended')
          message.success(t('activityEnded'))
        } catch (err: any) {
          message.error(err.response?.data?.detail || t('endFailed'))
        }
      },
    })
  }

  const handleViewResult = async () => {
    // 末题讲解后教师直接看成绩：顺手结束活动，别把学生晾在讲解页
    if (room && room.status === 'playing') {
      try { await apiClient.post(`/api/quick-quiz/room/${roomId}/end`) } catch { /* 已结束/已重置都不挡跳转 */ }
    }
    navigate(`/quick-quiz/result/${roomId}`)
  }

  const loadBankQuestions = async (pageNum = 1) => {
    setBankLoading(true)
    setBankPage(pageNum)
    try {
      const params: any = {
        bank_type: bankType,
        keyword: bankFilter.keyword,
        page: pageNum,
        page_size: 20,
      }
      if (bankType === 'academic') {
        params.subject = bankFilter.subject
        params.difficulty = bankFilter.difficulty
      } else {
        params.category = bankFilter.category
      }
      const { data } = await apiClient.get(`/api/quick-quiz/room/${roomId}/bank-questions`, { params })
      setBankQuestions(data.questions || [])
      setBankTotal(data.total || 0)
    } catch (err: any) {
      message.error(err.response?.data?.detail || t('loadBankFailed'))
    } finally {
      setBankLoading(false)
    }
  }

  const handleAddBankQuestions = async () => {
    if (selectedBankIds.length === 0) { message.warning(t('selectQuestionsFirst')); return }
    setAddingBankQ(true)
    try {
      const { data } = await apiClient.post(`/api/quick-quiz/room/${roomId}/add-bank-questions`, {
        question_ids: selectedBankIds,
        bank_type: bankType,
      })
      setTotalQuestions(data.total_questions)
      message.success(t('questionsAdded', { count: data.added_count }))
      setBankModalOpen(false)
      setSelectedBankIds([])
    } catch (err: any) {
      message.error(err.response?.data?.detail || t('addFailed'))
    } finally {
      setAddingBankQ(false)
    }
  }

  if (loading) {
    return (
      <div style={{ display: 'flex', justifyContent: 'center', alignItems: 'center', height: '70vh' }}>
        <Spin size="large" description={t('loading')} />
      </div>
    )
  }

  if (!room) {
    return (
      <div style={{ textAlign: 'center', paddingTop: 120 }}>
        <Title level={4}>{t('roomNotFound')}</Title>
        <Button type="primary" onClick={() => navigate('/quick-quiz')}>{t('back')}</Button>
      </div>
    )
  }

  const answeredColor = totalPlayers > 0
    ? (answeredCount / totalPlayers >= 0.8 ? '#52c41a' : answeredCount / totalPlayers >= 0.5 ? '#faad14' : '#1677ff')
    : '#1677ff'

  return (
    <Card style={{ borderRadius: 8 }}>
      {/* 顶栏 */}
      <Card style={{
        borderRadius: 12, marginBottom: 16,
        background: 'linear-gradient(135deg, #667eea 0%, #764ba2 100%)',
      }} styles={{ body: { padding: '16px 24px' } }}>
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: 12 }}>
          <Space>
            <ThunderboltOutlined style={{ fontSize: 24, color: '#fff' }} />
            <div>
              <Title level={4} style={{ color: '#fff', margin: 0 }}>{room.title}</Title>
              <Text style={{ color: 'rgba(255,255,255,0.8)' }}>
                {t('roomCodeLabel')}<Text code style={{ color: '#fff', background: 'rgba(255,255,255,0.2)' }}>{room.room_code}</Text>
              </Text>
            </div>
          </Space>
          <Space>
            {phase !== 'ended' ? (
              <>
                {phase === 'question' && (
                  <Popconfirm title={t('revealNowConfirm')}
                    description={t('revealNowHint', { left: Math.max(0, totalPlayers - answeredCount) })}
                    okText={t('confirmEnd')} cancelText={t('cancel')}
                    onConfirm={handleReveal}>
                    <Button type="primary" ghost icon={<CheckCircleOutlined />}
                      style={{ borderColor: '#fff', color: '#fff' }}>
                      {t('revealNow')}
                    </Button>
                  </Popconfirm>
                )}
                <Tooltip title={t('selectFromBank')}>
                  <Button type="primary" ghost icon={<DatabaseOutlined />}
                    onClick={() => { void loadBankQuestions(1); setBankModalOpen(true) }}
                    style={{ borderColor: '#fff', color: '#fff' }} />
                </Tooltip>
                {phase === 'reveal' && currentQuestion < totalQuestions && (
                  <Button type="primary" ghost icon={<StepForwardOutlined />}
                    onClick={handleNext} loading={actionLoading}
                    style={{ borderColor: '#fff', color: '#fff' }}>
                    {t('nextQuestion')}
                  </Button>
                )}
                <Button danger icon={<StopOutlined />} onClick={handleEnd}
                  style={{ borderColor: '#ff4d4f', color: '#ff4d4f' }}>
                  {t('endActivity')}
                </Button>
              </>
            ) : (
              <Button icon={<TrophyOutlined />} onClick={handleViewResult}
                style={{ borderColor: '#fff', color: '#fff' }} ghost>
                {t('viewResults')}
              </Button>
            )}
          </Space>
        </div>
      </Card>

      {/* 实时状态 */}
      <Row gutter={16} style={{ marginBottom: 16 }}>
        <Col span={6}>
          <Card size="small" style={{ borderRadius: 8, textAlign: 'center' }}>
            <Statistic
              title={t('currentQuestionNumber')}
              value={currentQuestion}
              suffix={`/ ${totalQuestions}`}
              styles={{ content: { color: '#1677ff' } }}
              prefix={<BarChartOutlined />}
            />
          </Card>
        </Col>
        <Col span={6}>
          <Card size="small" style={{ borderRadius: 8, textAlign: 'center' }}>
            <Statistic
              title={t('statusTitle')}
              value={phase === 'question' ? t('phaseAnswering') : phase === 'reveal' ? t('phaseRevealed') : phase === 'ended' ? t('ended') : t('phaseWaiting')}
              styles={{ content: {
                color: phase === 'question' ? '#faad14' : phase === 'reveal' ? '#52c41a' : phase === 'ended' ? '#888' : '#1677ff'
              } }}
              prefix={<ClockCircleOutlined />}
            />
          </Card>
        </Col>
        <Col span={6}>
          <Card size="small" style={{ borderRadius: 8, textAlign: 'center' }}>
            <Statistic
              title={t('answeredTitle')}
              value={answeredCount}
              suffix={`/ ${totalPlayers}`}
              styles={{ content: { color: answeredColor } }}
              prefix={<TeamOutlined />}
            />
          </Card>
        </Col>
        <Col span={6}>
          <Card size="small" style={{ borderRadius: 8, textAlign: 'center' }}>
            <Statistic
              title={t('players')}
              value={players.length}
              styles={{ content: { color: '#722ed1' } }}
              prefix={<TeamOutlined />}
            />
          </Card>
        </Col>
      </Row>

      {/* 当前题目 */}
      {phase !== 'waiting' && (
        <Card title={t('currentQuestionTitle', { n: currentQuestion })} style={{ borderRadius: 12, marginBottom: 16 }}>
          {questionText && (
            <div className="qq-question-stem qq-question-stem--sm">
              <FormulaRenderer content={questionText} />
            </div>
          )}
          {/* 配图（SVG + 万相图片） */}
          <MediaDisplay
            svgContent={svgContent}
            hasSvg={hasSvg}
            mediaFiles={mediaFiles}
          />
          {Object.keys(options).length > 0 && (
            <div style={{ marginBottom: 16 }}>
              {Object.entries(options).map(([k, v]) => (
                <Tag key={k} color={phase === 'reveal' && k === correctAnswer ? '#52c41a' : 'default'}
                  style={{ margin: 4, padding: '4px 12px', fontSize: 14 }}>
                  {k}. <FormulaRenderer content={v as string} inline />
                  {phase === 'reveal' && k === correctAnswer && ' ✅'}
                </Tag>
              ))}
            </div>
          )}

          {phase === 'reveal' && (
            <>
              <div style={{ marginTop: 8, padding: 12, background: '#f6ffed', borderRadius: 8 }}>
                <Space>
                  <CheckCircleOutlined style={{ color: '#52c41a' }} />
                  <Text strong style={{ color: '#52c41a', fontSize: 16 }}>
                    {t('correctAnswerColon')}{correctAnswer}
                  </Text>
                </Space>
                {firstBlood && (
                  <div style={{ marginTop: 4 }}>
                    <Text>{t('firstBloodLabel')}</Text>
                    <Text strong style={{ color: '#fa8c16' }}>{firstBlood}</Text>
                  </div>
                )}
                {explanation && (
                  <div style={{ marginTop: 8 }}>
                    <Text type="secondary">💡 </Text>
                    <FormulaRenderer content={explanation} />
                  </div>
                )}
              </div>

              {/* 选项统计 */}
              {Object.keys(optionStats).length > 0 && (
                <div style={{ marginTop: 12 }}>
                  <Text strong>{t('optionDistribution')}</Text>
                  {Object.entries(optionStats).map(([k, v]) => {
                    const total = Object.values(optionStats).reduce((a, b) => a + b, 0)
                    const pct = total > 0 ? Math.round(v / total * 100) : 0
                    return (
                      <div key={k} style={{ marginTop: 4 }}>
                        <div style={{ display: 'flex', justifyContent: 'space-between', marginBottom: 2 }}>
                          <Text>
                            {k}. {options[k] || ''}
                            {k === correctAnswer && ' ✅'}
                          </Text>
                          <Text strong>{t('qqPeoplePercent', { v, pct })}</Text>
                        </div>
                        <Progress
                          percent={pct}
                          showInfo={false}
                          strokeColor={k === correctAnswer ? '#52c41a' : '#1677ff'}
                          size="small"
                        />
                      </div>
                    )
                  })}
                </div>
              )}
            </>
          )}
        </Card>
      )}

      {phase === 'reveal' && holdLeft > 0 && (
        <div style={{ textAlign: 'center', marginBottom: 8 }}>
          <Text type="secondary">{t('qqAutoNextIn', { n: holdLeft })}</Text>
        </div>
      )}
      {phase === 'reveal' && holdLeft === 0 && currentQuestion < totalQuestions && (
        <div style={{ textAlign: 'center', marginBottom: 8 }}>
          <Text type="secondary">{t('qqManualHold')}</Text>
        </div>
      )}

      {/* 实时排行榜 */}
      <Card title={<Space><TrophyOutlined /> {t('liveLeaderboard')}</Space>}
        style={{ borderRadius: 12, marginBottom: 16 }}
        extra={phase === 'ended' ? <Button type="primary" onClick={handleViewResult}>{t('viewFullResults')}</Button> : null}
      >
        <Table
          dataSource={ranking.length > 0 ? ranking : players.map((p: any, i: number) => ({
            rank: i + 1,
            student_username: p.student_username,
            student_name: p.student_name || p.student_username,
            student_grade: p.student_grade,
            student_class_name: p.student_class_name,
            total_score: p.total_score || 0,
            correct_count: p.correct_count || 0,
            wrong_count: p.wrong_count || 0,
          }))}
          rowKey="student_username"
          pagination={false}
          size="small"
          columns={[
            {
              title: t('rank'), key: 'rank', width: 60,
              render: (_: any, __: any, idx: number) => (
                <Text strong style={{ fontSize: 16, color: idx < 3 ? ['#ff4d4f', '#fa8c16', '#faad14'][idx] : '#666' }}>
                  {idx === 0 ? '🥇' : idx === 1 ? '🥈' : idx === 2 ? '🥉' : `#${idx + 1}`}
                </Text>
              ),
            },
            { title: t('name'), key: 'name', render: (_: any, r: any) => studentLabel(r) },
            {
              title: t('totalScore'), dataIndex: 'total_score', key: 'score',
              render: (s: number) => <Text strong style={{ color: '#faad14' }}>{s}</Text>,
            },
            {
              title: t('correct'), dataIndex: 'correct_count', key: 'correct',
              render: (c: number) => <Text style={{ color: '#52c41a' }}>{c}</Text>,
            },
            {
              title: t('wrong'), dataIndex: 'wrong_count', key: 'wrong',
              render: (w: number) => <Text style={{ color: '#ff4d4f' }}>{w}</Text>,
            },
          ]}
        />
      </Card>

      {/* 学生列表 */}
      <Card title={<Space><TeamOutlined /> {t('playerListWithCount', { count: players.length })}</Space>}
        extra={phase === 'question' ? <Text type="secondary" style={{ fontSize: 12 }}>{t('qqAnsweredLegend')}</Text> : undefined}
        style={{ borderRadius: 12 }} size="small">
        <Space wrap>
          {players.map((p: any, i: number) => {
            const done = answeredUsers.includes(p.student_username)
            return (
              <Tag key={p.student_username}
                color={done ? '#52c41a' : ['#1677ff', '#52c41a', '#fa8c16', '#eb2f96', '#722ed1'][i % 5]}
                icon={done ? <CheckCircleOutlined /> : undefined}
                style={{ borderRadius: 12, padding: '2px 10px',
                         opacity: phase === 'question' && !done ? 0.6 : 1 }}>
                {studentLabel(p)}
              </Tag>
            )
          })}
          {players.length === 0 && <Text type="secondary">{t('noPlayers')}</Text>}
        </Space>
      </Card>

      {/* 底部操作 */}
      {phase !== 'ended' && (
        <div style={{ marginTop: 16, textAlign: 'center' }}>
          <Space>
            {phase === 'reveal' && currentQuestion < totalQuestions && (
              <Button type="primary" size="large" icon={<StepForwardOutlined />}
                onClick={handleNext} loading={actionLoading}
                style={{ height: 44, borderRadius: 22, paddingLeft: 24, paddingRight: 24 }}>
                {t('nextQuestionProgress', { current: currentQuestion, total: totalQuestions })}
              </Button>
            )}
            {phase === 'reveal' && currentQuestion >= totalQuestions && (
              <Button type="primary" size="large" icon={<TrophyOutlined />}
                onClick={handleViewResult}
                style={{ height: 44, borderRadius: 22, paddingLeft: 24, paddingRight: 24 }}>
                {t('viewFinalResults')}
              </Button>
            )}
            <Button icon={<StopOutlined />} danger onClick={handleEnd}>{t('endActivity')}</Button>
          </Space>
        </div>
      )}

      {/* ── 从题库选题弹窗 ── */}
      <Modal mask={{ closable: false }}
        title={<Space><DatabaseOutlined style={{ color: '#1677ff' }} /> {t('selectFromBank')}</Space>}
        open={bankModalOpen}
        onCancel={() => { setBankModalOpen(false); setSelectedBankIds([]) }}
        onOk={handleAddBankQuestions}
        okText={t('bankTotalSelected', { total: '?', selected: selectedBankIds.length })}
        okButtonProps={{ disabled: selectedBankIds.length === 0, loading: addingBankQ }}
        width={800}
      >
        {/* 题库来源切换 + 筛选区 */}
        <div style={{ marginBottom: 12 }}>
          <Space>
            <Text strong>{t('questionSource')}：</Text>
            <Select
              value={bankType}
              onChange={v => {
                setBankType(v)
                setBankFilter({ subject: '', difficulty: '', keyword: '', category: '' })
                setSelectedBankIds([])
                setBankPage(1)
              }}
              style={{ width: 160 }}
              options={[
                { value: 'academic', label: t('bankAcademicLabel') },
                { value: 'general', label: t('bankGeneralLabel') },
              ]}
            />
          </Space>
        </div>
        <div style={{ display: 'flex', gap: 12, marginBottom: 16 }}>
          {bankType === 'academic' ? (
            <>
              <Select
                style={{ width: 140 }}
                placeholder={t('allSubjects')}
                allowClear
                value={bankFilter.subject || undefined}
                onChange={v => setBankFilter(f => ({ ...f, subject: v || '' }))}
                options={subjectOptions.map(s => ({ value: s, label: s }))}
              />
              <Select
                style={{ width: 100 }}
                placeholder={t('allDifficulties')}
                allowClear
                value={bankFilter.difficulty || undefined}
                onChange={v => setBankFilter(f => ({ ...f, difficulty: v || '' }))}
                options={[
                  { value: 'easy', label: t('difficultyEasy') },
                  { value: 'medium', label: t('difficultyMedium') },
                  { value: 'hard', label: t('difficultyHard') },
                ]}
              />
            </>
          ) : (
            <Input
              style={{ width: 200 }}
              placeholder={t('categoryFilterPlaceholder')}
              value={bankFilter.category}
              onChange={e => setBankFilter(f => ({ ...f, category: e.target.value }))}
              onPressEnter={() => loadBankQuestions(1)}
            />
          )}
          <Input
            style={{ flex: 1 }}
            placeholder={t('searchKeywordPlaceholder')}
            value={bankFilter.keyword}
            onChange={e => setBankFilter(f => ({ ...f, keyword: e.target.value }))}
            onPressEnter={() => loadBankQuestions(1)}
          />
          <Button onClick={() => loadBankQuestions(1)}>{t('search')}</Button>
        </div>

        {bankLoading ? (
          <div style={{ textAlign: 'center', padding: 40 }}><Spin /></div>
        ) : bankQuestions.length === 0 ? (
          <div style={{ textAlign: 'center', padding: 40, color: 'var(--text-tertiary)' }}>
            {bankTotal === 0 ? t('noMatchingQuestions') : t('noMoreQuestions')}
          </div>
        ) : (
          <>
            <div style={{ marginBottom: 8 }}>
              <Text type="secondary">{t('bankTotalSelected', { total: bankTotal, selected: selectedBankIds.length })}</Text>
            </div>
            <div style={{ maxHeight: 420, overflowY: 'auto' }}>
              {bankQuestions.map((q: any) => {
                const selected = selectedBankIds.includes(q.id)
                return (
                  <Card
                    key={q.id}
                    size="small"
                    style={{
                      marginBottom: 8,
                      borderRadius: 8,
                      cursor: 'pointer',
                      border: selected ? '2px solid #1677ff' : '1px solid #f0f0f0',
                      background: selected ? '#f0f5ff' : '#fff',
                    }}
                    onClick={() => {
                      setSelectedBankIds(prev =>
                        prev.includes(q.id)
                          ? prev.filter(id => id !== q.id)
                          : [...prev, q.id]
                      )
                    }}
                  >
                    <div style={{ display: 'flex', gap: 8, alignItems: 'flex-start' }}>
                      <div>
                        <CheckCircleOutlined
                          style={{
                            fontSize: 18,
                            color: selected ? '#1677ff' : '#d9d9d9',
                            marginTop: 2,
                          }}
                        />
                      </div>
                      <div style={{ flex: 1 }}>
                        <div>
                          <Text strong>{q.question_text}</Text>
                        </div>
                        <div style={{ marginTop: 4 }}>
                          {Object.entries(q.options || {}).map(([k, v]) => (
                            <Tag key={k} color={k === q.correct_answer ? '#52c41a' : 'default'}
                              style={{ margin: 2 }}>
                              {k}. {v as string}
                            </Tag>
                          ))}
                        </div>
                        <div style={{ marginTop: 4 }}>
                          {q.difficulty && (
                            <Tag color={q.difficulty === 'easy' ? 'green' : q.difficulty === 'medium' ? 'orange' : 'red'}>
                              {q.difficulty === 'easy' ? t('difficultyEasy') : q.difficulty === 'medium' ? t('difficultyMedium') : t('difficultyHard')}
                            </Tag>
                          )}
                          {q.subject && <Tag>{q.subject}</Tag>}
                          {q.knowledge_points && <Tag>{q.knowledge_points}</Tag>}
                        </div>
                      </div>
                    </div>
                  </Card>
                )
              })}
            </div>
            {/* 分页 */}
            {bankTotal > 20 && (
              <div style={{ textAlign: 'center', marginTop: 12 }}>
                <Space>
                  <Button size="small" disabled={bankPage <= 1}
                    onClick={() => loadBankQuestions(bankPage - 1)}>{t('prevPage')}</Button>
                  <Text>{t('pageInfo', { page: bankPage, total: Math.ceil(bankTotal / 20) })}</Text>
                  <Button size="small" disabled={bankPage * 20 >= bankTotal}
                    onClick={() => loadBankQuestions(bankPage + 1)}>{t('nextPage')}</Button>
                </Space>
              </div>
            )}
          </>
        )}
      </Modal>
    </Card>
  )
}

export default QuickQuizConsole
