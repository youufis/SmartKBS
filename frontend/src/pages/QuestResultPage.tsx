/**
 * QuestResultPage — 闯关结算页面
 * 显示战果、每题回顾、奖励信息
 */
import React, { useState, useEffect } from 'react'
import { Card, Button, Typography, Space, Row, Col, Tag, Spin, Collapse, Divider, Empty, Result } from 'antd'
import { message } from '../utils/feedback'
import {
  TrophyOutlined, ReloadOutlined, HomeOutlined,
  CheckCircleOutlined, CloseCircleOutlined,
  CrownOutlined, FireOutlined, StarOutlined,
  ClockCircleOutlined, TeamOutlined, PhoneOutlined,
  DeleteOutlined,
} from '@ant-design/icons'
import { useNavigate, useParams } from 'react-router-dom'
import { useTranslation } from 'react-i18next'
import apiClient from '../api/client'
import FormulaRenderer from '../components/FormulaRenderer'
import MediaDisplay from '../components/MediaDisplay'
import './QuestResultPage.css'

const { Title, Text } = Typography

interface QuestionReview {
  sort_order: number
  category: string
  question_text: string
  options: Record<string, string>
  correct_answer: string
  student_answer: string | null
  is_correct: number
  lifeline_used: string
  svg_content?: string
  has_svg?: number
  media_files?: string
  media_placeholders?: string
  time_spent: number
  score: number
  explanation: string
}

interface QuestResult {
  quest_id: number
  completed: number
  total_questions?: number
  correct_count: number
  answered_count: number
  total_score: number
  wrong_question_index: number
  lifelines_used: string[]
  questions: QuestionReview[]
  badge_count: number
  total_badges: number
  unlocked?: { id: string; name: string; emoji?: string; kind?: string }[]
  created_at: string
  completed_at: string
}

const LIFELINE_KEYS: Record<string, string> = {
  remove_one: 'lifelineRemoveOne',
  phone_friend: 'lifelinePhoneFriend',
  audience_vote: 'lifelineAudienceVote',
}
const LIFELINE_EMOJI: Record<string, string> = {
  remove_one: '🎯', phone_friend: '📞', audience_vote: '👥',
}

const CATEGORY_COLORS: Record<string, string> = {
  '文学': '#eb2f96', '历史': '#fa8c16', '地理': '#52c41a',
  '科技': '#1677ff', '天文': '#722ed1', '自然科学': '#13c2c2',
  '人物传记': '#fa541c', '艺术': '#f5222d', '体育': '#faad14',
  '生活常识': '#2f54eb', '传统文化': '#a0d911', '时事百科': '#08979c',
}

const SCORE_COLORS = ['#ff4d4f', '#fa8c16', '#fadb14', '#52c41a', '#1677ff', '#722ed1']

const getScoreColor = (correct: number) => {
  if (correct >= 12) return SCORE_COLORS[5]
  if (correct >= 8) return SCORE_COLORS[4]
  if (correct >= 4) return SCORE_COLORS[3]
  if (correct >= 1) return SCORE_COLORS[2]
  return SCORE_COLORS[0]
}

const QuestResultPage: React.FC = () => {
  const { t } = useTranslation('questions')
  const { questId } = useParams<{ questId: string }>()
  const navigate = useNavigate()
  const [result, setResult] = useState<QuestResult | null>(null)
  const [loading, setLoading] = useState(true)
  // 三轮审查：判级以该局固化的题数为准（config 兜底）
  const [starting, setStarting] = useState(false)
  // 题量以服务端配置为准（旧版硬编码 15，改配置后判级会失真）
  const [maxQ, setMaxQ] = useState(15)
  // M2/D6：再来一次冷却（配合服务端 session_cap，防秒点刷局）
  const [cd, setCd] = useState(3)

  useEffect(() => {
    loadResult()
  }, [questId])

  useEffect(() => {
    if (cd <= 0) return
    const t2 = setInterval(() => setCd((v) => Math.max(0, v - 1)), 1000)
    return () => clearInterval(t2)
  }, [cd])

  useEffect(() => {
    apiClient.get('/api/quest/config')
      .then(({ data }) => { if (typeof data?.max_questions === 'number' && data.max_questions > 0) setMaxQ(data.max_questions) })
      .catch(() => {})
  }, [])

  const loadResult = async () => {
    setLoading(true)
    try {
      const { data } = await apiClient.get(`/api/quest/${questId}/result`)
      setResult(data)
    } catch {
      message.error(t('loadResultFailed'))
    } finally {
      setLoading(false)
    }
  }

  const handlePlayAgain = async () => {
    setStarting(true)
    try {
      const { data } = await apiClient.post('/api/quest/start', null, { timeout: 90000 })
      navigate(`/quest/battle/${data.quest_id}`, { state: { initialData: data } })
    } catch (e: any) {
      const d = e?.response?.data?.detail
      message.error((typeof d === 'string' && d) || t('quest.startFailed'))
    } finally { setStarting(false) }
  }

  if (loading) {
    return (
      <div style={{ display: 'flex', justifyContent: 'center', alignItems: 'center', height: '70vh' }}>
        <Spin size="large" description={t('quest.loadingResult')} />
      </div>
    )
  }

  if (!result) {
    return (
      <Empty description={t('quest.resultNotFound')} style={{ paddingTop: 80 }}>
        <Button type="primary" onClick={() => navigate('/quest')}>{t('quest.backBtn')}</Button>
      </Empty>
    )
  }

  // 闯关成功 = 后端标记 completed=1（完成全部题目）；-2 = 中途放弃（B4）
  const isSuccess = result.completed === 1
  const isAbandoned = result.completed === -2
  const qMax = result.total_questions && result.total_questions > 0 ? result.total_questions : maxQ
  const scoreColor = getScoreColor(result.correct_count)

  const getGradeTag = () => {
    if (result.correct_count >= qMax) return <Tag color="gold" style={{ fontSize: 16, padding: '4px 16px' }}>{t('quest.gradeStandTough')}</Tag>
    if (result.correct_count >= Math.round(qMax * 0.8)) return <Tag color="purple" style={{ fontSize: 14, padding: '4px 14px' }}>{t('quest.gradeExcellent')}</Tag>
    if (result.correct_count >= Math.round(qMax * 0.53)) return <Tag color="blue" style={{ fontSize: 14, padding: '4px 14px' }}>{t('quest.gradeGood')}</Tag>
    if (result.correct_count >= Math.round(qMax * 0.27)) return <Tag color="green" style={{ fontSize: 14, padding: '4px 14px' }}>{t('quest.gradePass')}</Tag>
    if (result.correct_count >= 1) return <Tag color="orange" style={{ fontSize: 14, padding: '4px 14px' }}>{t('quest.gradeFirstTry')}</Tag>
    return <Tag color="red" style={{ fontSize: 14, padding: '4px 14px' }}>{t('quest.gradeKeepTrying')}</Tag>
  }

  const confettiEmojis = ['🎉', '⭐', '🌟', '✨', '🎊', '💫', '🏅']
  const confettiAnimation = isSuccess ? (
    <style>{`
      @keyframes resultConfetti {
        0% { transform: translateY(-10px) rotate(0deg); opacity: 0; }
        50% { opacity: 1; }
        100% { transform: translateY(30px) rotate(360deg); opacity: 0; }
      }
      .confetti-particle {
        display: inline-block;
        animation: resultConfetti 1.5s ease-in-out infinite;
        font-size: 24px;
      }
      .confetti-particle:nth-child(2) { animation-delay: 0.2s; }
      .confetti-particle:nth-child(3) { animation-delay: 0.4s; }
      .confetti-particle:nth-child(4) { animation-delay: 0.6s; }
      .confetti-particle:nth-child(5) { animation-delay: 0.8s; }
      .confetti-particle:nth-child(6) { animation-delay: 1.0s; }
      .confetti-particle:nth-child(7) { animation-delay: 1.2s; }
    `}</style>
  ) : null

  return (
    <div>
      {confettiAnimation}

      {/* ── 结算卡片 ── */}
      <Card
        style={{
          borderRadius: 16,
          textAlign: 'center',
          marginBottom: 24,
          background: isSuccess
            ? 'linear-gradient(135deg, #667eea 0%, #764ba2 100%)'
            : 'linear-gradient(135deg, #f5f7fa 0%, #c3cfe2 100%)',
          border: 'none',
        }}
      >
        <Space orientation="vertical" size={12}>
          {isSuccess && (
            <div>
              {confettiEmojis.map((emoji, i) => (
                <span key={i} className="confetti-particle">{emoji}</span>
              ))}
            </div>
          )}
          <Title level={2} style={{ color: isSuccess ? '#fff' : '#666', margin: 0 }}>
            {isSuccess ? t('quest.resultSuccess') : isAbandoned ? t('quest.resultAbandoned') : t('quest.resultEnd')}
          </Title>
          {isAbandoned ? <Tag>{t('quest.abandonedTag')}</Tag> : getGradeTag()}

          <div style={{ marginTop: 8 }}>
            <Title level={1} style={{ color: isSuccess ? '#ffd700' : '#999', margin: 0, fontSize: 56 }}>
              {result.correct_count}
            </Title>
            <Text style={{ color: isSuccess ? 'rgba(255,255,255,0.8)' : '#999', fontSize: 18 }}>
              {t('quest.correctOf', { count: result.answered_count })}
            </Text>
            {/* M2/D7：失败叙事——"止步第 N 题"比一个红色标签更有进度感 */}
            {!isSuccess && !isAbandoned && result.wrong_question_index > 0 && (
              <div style={{ marginTop: 2 }}>
                <Text style={{ color: '#999', fontSize: 14 }}>{t('quest.stoppedAt', { n: result.wrong_question_index, max: qMax })}</Text>
              </div>
            )}
          </div>

          <Row gutter={[24, 16]} justify="center" style={{ marginTop: 8 }}>
            <Col>
              <StatisticItem
                title={t('quest.totalScore')}
                value={result.total_score}
                suffix={t('quest.points')}
                color={isSuccess ? '#ffd700' : '#d48806'}
                light={!isSuccess}
              />
            </Col>
            <Col>
              <StatisticItem
                title={t('quest.badgeCount')}
                value={result.badge_count}
                suffix={t('quest.units')}
                color={isSuccess ? '#ffd700' : '#d48806'}
                light={!isSuccess}
              />
            </Col>
            <Col>
              <StatisticItem
                title={t('quest.totalBadges')}
                value={result.total_badges}
                suffix={t('quest.units')}
                color={isSuccess ? '#ffd700' : '#d48806'}
                light={!isSuccess}
              />
            </Col>
          </Row>
          {result.unlocked && result.unlocked.length > 0 && (
            <div style={{ marginTop: 12 }}>
              <Text style={{ color: isSuccess ? 'rgba(255,255,255,0.85)' : 'var(--text-secondary)', marginRight: 6 }}>
                {t('quest.unlockedBadges')}
              </Text>
              {result.unlocked.map((b) => (
                <Tag key={b.kind + '-' + b.id} color="gold" style={{ marginBottom: 4 }}>
                  {b.emoji} {b.name}
                </Tag>
              ))}
            </div>
          )}
        </Space>
      </Card>

      {/* ── 操作按钮 ── */}
      <Row gutter={16} style={{ marginBottom: 24 }} justify="center">
        <Col>
          <Button
            type="primary"
            size="large"
            icon={<ReloadOutlined />}
            loading={starting}
            disabled={cd > 0}
            onClick={handlePlayAgain}
            style={{ borderRadius: 20, paddingLeft: 24, paddingRight: 24 }}
          >
            {cd > 0 ? t('quest.playAgainIn', { s: cd }) : t('quest.playAgain')}
          </Button>
        </Col>
        <Col>
          <Button
            size="large"
            icon={<HomeOutlined />}
            onClick={() => navigate('/quest')}
            style={{ borderRadius: 20, paddingLeft: 24, paddingRight: 24 }}
          >
            {t('quest.backToHome')}
          </Button>
        </Col>
      </Row>

      {/* ── 每题回顾 ── */}
      <Card title={t('quest.reviewTitle')} style={{ borderRadius: 12 }}>
        {result.questions.length === 0 ? (
          <Empty description={t('quest.noRecords')} />
        ) : (
          <Collapse
            items={result.questions.map((q) => ({
              key: String(q.sort_order),
              label: (
                <div className="quest-review-head">
                  <div className="quest-review-meta">
                    <Text strong className="quest-review-no">{t('questionNo', { n: q.sort_order })}</Text>
                    <Tag color={CATEGORY_COLORS[q.category] || '#1677ff'}>{q.category}</Tag>
                    {q.is_correct === 1 ? (
                      <Tag color="success" icon={<CheckCircleOutlined />}>{t('quest.correctScore', { score: q.score })}</Tag>
                    ) : q.is_correct === 0 ? (
                      <Tag color="error" icon={<CloseCircleOutlined />}>{t('quest.wrong')}</Tag>
                    ) : (
                      <Tag color="default">{t('quest.notAnswered')}</Tag>
                    )}
                    {!!q.time_spent && (
                      <Tag icon={<ClockCircleOutlined />}>{q.time_spent}s</Tag>
                    )}
                    {q.lifeline_used && (
                      <Tag color="orange">
                        {q.lifeline_used.split(',').filter(Boolean)
                          .map((l) => (LIFELINE_KEYS[l] ? LIFELINE_EMOJI[l] + ' ' + t(LIFELINE_KEYS[l]) : l)).join(', ')}
                      </Tag>
                    )}
                  </div>
                  <div className="quest-review-stem">
                    <FormulaRenderer content={q.question_text} inline />
                  </div>
                </div>
              ),
              children: (
                <div>
                  <div className="quest-question-stem">
                    {q.sort_order}. <FormulaRenderer content={q.question_text} />
                  </div>
                  <MediaDisplay
                    svgContent={q.svg_content}
                    hasSvg={q.has_svg}
                    mediaFiles={q.media_files}
                  />
                  <Space orientation="vertical" style={{ width: '100%' }} size={4}>
                    {Object.entries(q.options).map(([k, v]) => {
                      const isStudentAns = q.student_answer === k
                      const isCorrectAns = q.correct_answer === k
                      let color = 'default'
                      if (isCorrectAns) color = 'success'
                      else if (isStudentAns && q.is_correct === 0) color = 'error'
                      return (
                        <Tag key={k} color={color} style={{ padding: '4px 8px', fontSize: 14 }}>
                          {k}. <FormulaRenderer content={v as string} inline />
                          {isCorrectAns && ' ✓'}
                          {isStudentAns && q.is_correct === 0 && ' ✗'}
                        </Tag>
                      )
                    })}
                  </Space>
                  {q.student_answer === '__timeout__' && (
                    <Tag color="warning" style={{ marginTop: 8 }}>{t('quest.timeout')}</Tag>
                  )}
                  <div style={{ marginTop: 8, padding: 8, background: 'var(--bg-layout)', border: '1px solid var(--border-color)', borderRadius: 6 }}>
                    <Text type="secondary">💡 </Text>
                    <FormulaRenderer content={q.explanation} />
                  </div>
                </div>
              ),
            }))}
          />
        )}
      </Card>
    </div>
  )
}

const StatisticItem: React.FC<{ title: string; value: number; suffix?: string; color?: string; light?: boolean }> = ({
  title, value, suffix, color, light
}) => (
  <div style={{ textAlign: 'center' }}>
    <div style={{ color: light ? 'var(--text-tertiary)' : 'rgba(255,255,255,0.7)', fontSize: 13 }}>{title}</div>
    <div style={{ color: color || (light ? 'var(--text-primary)' : '#fff'), fontSize: 28, fontWeight: 700 }}>
      {value}
      {suffix && <span style={{ fontSize: 14, opacity: 0.8 }}> {suffix}</span>}
    </div>
  </div>
)

export default QuestResultPage
