import { downloadBlob, downloadAuthedFile } from '../utils/downloadBlob'
import React, { useState, useEffect, useCallback, useRef } from 'react'
import { Card, Table, Button, Space, Typography, Modal, Tag, Spin, Empty, Descriptions, Divider, Tooltip, Statistic, Row, Col, Select, Tabs, Input, DatePicker, Switch } from 'antd'
import { message, modalApi } from '../utils/feedback'
import {
  ReloadOutlined, DeleteOutlined, HistoryOutlined,
  TeamOutlined, BarChartOutlined, EyeOutlined,
  DownloadOutlined, AimOutlined, CheckOutlined,
  CloseOutlined, ForwardOutlined, RollbackOutlined,
  TrophyOutlined, UserOutlined, ClockCircleOutlined,
  LoginOutlined, StopOutlined, SoundOutlined, MutedOutlined, RobotOutlined,
} from '@ant-design/icons'
import { useTranslation } from 'react-i18next'
import { useNavigate } from 'react-router-dom'
import PageHeader from '../components/PageHeader'
import ClassLiveWatchControl from '../components/ClassLiveWatchControl'
import AiReportModal from '../components/AiReportModal'
import { pollAiTaskWithProgress } from '../api/aiTask'
import apiClient from '../api/client'
import { useAuthStore } from '../stores/authStore'
import { reportLoadError } from '../utils/loadError'
import useNameSpeech from '../hooks/useNameSpeech'
import { useClassLiveWatch } from '../hooks/useClassLiveWatch'

const { Text } = Typography

// ============================================================
// 类型定义
// ============================================================

/** 登录历史（管理员）——后端 /attendance/login-logs 的行结构 */
interface LoginLogRow {
  id: number; username: string; name: string; role: string; role_value: number | null
  account_exists: boolean; grade: string; class_name: string; login_time: string
  logout_time: string; is_online: boolean; duration_seconds: number | null
  login_ip: string; user_agent: string
}
interface LoginLogFilters {
  page: number; pageSize: number; keyword?: string; role?: string; grade?: string
  className?: string; from?: string; to?: string; onlyOnline?: boolean; orphanOnly?: boolean
}
interface LoginLogStats {
  rows: number; users: number; online: number; never_logged_in?: number
  time_from: string; time_to: string
}

interface Session {
  teacher: string
  grade: string
  class: string
  student_count: number
  history_count: number
}

interface SessionDetail {
  teacher: string
  grade: string
  class: string
  weights: Record<string, number>
  history: { student: string; time: string; result: string; points: number }[]
  picked_in_round: string[]
  last_time: number | null
  updated: string
  student_count: number
  history_count: number
}

interface HistoryItem {
  student: string
  time: string
  result: string
  points: number
  teacher?: string
}

/** 教师自己的播报偏好（不是系统配置：管理员的总开关在「系统配置 → AI 与模型 → 语音合成」） */
const SPEAK_PREF_KEY = 'rollcall_speak_on'

// ============================================================
// 智能点名工具组件
// ============================================================

const RollcallTool: React.FC = () => {
  const { t } = useTranslation('interaction')
  const user = useAuthStore((s) => s.user)
  const teacherUsername = user?.username || 'root'

  const [grades, setGrades] = useState<string[]>([])
  const [classes, setClasses] = useState<string[]>([])
  const [grade, setGrade] = useState<string>('')
  const [cls, setCls] = useState<string>('')
  const [studentNames, setStudentNames] = useState<string[]>([])

  const [picking, setPicking] = useState(false)
  const [displayName, setDisplayName] = useState<string>('🎯')
  const [displayClass, setDisplayClass] = useState<string>('')
  const [lastPicked, setLastPicked] = useState<string>('')
  // 本次抽人在统一台账里的那一行：标记结果时带回，台账才不会靠"猜最近一条"
  const [lastPickId, setLastPickId] = useState<number | null>(null)
  const [rolling, setRolling] = useState(false)
  const [revealed, setRevealed] = useState(false)
  const [resultType, setResultType] = useState<'correct' | 'participated' | ''>('')
  // 标记结果请求在途：三个按钮转圈并禁用，防连点重复提交
  const [marking, setMarking] = useState(false)
  const markingRef = useRef(false)

  const [history, setHistory] = useState<HistoryItem[]>([])
  const [historyVisible, setHistoryVisible] = useState(false)
  const [covered, setCovered] = useState(0)
  const [total, setTotal] = useState(0)
  const [correctCount, setCorrectCount] = useState(0)
  // 学生端实况：选班不算开始；只有教师真正点“开始点名（抽人）”才开播
  const [liveStarted, setLiveStarted] = useState(false)
  const live = useClassLiveWatch('rollcall', grade, cls, {
    ready: Boolean(grade && cls), active: liveStarted,
  })
  const ensureLiveStarted = live.ensureStarted
  const stopLiveNow = live.stopNow

  // ── 语音播报 ──
  const [ttsEnabled, setTtsEnabled] = useState(false)   // 管理员总开关（后端下发）
  const [speakOn, setSpeakOn] = useState(() => localStorage.getItem(SPEAK_PREF_KEY) !== '0')
  // 播报全部交给 useNameSpeech：失败只给一句人话 + 重试入口，不再弹 SDK 原文
  const {
    prepare: prepareSpeech, cancel: cancelSpeech, play: playSpeech,
    retry: retrySpeech, failure: speechFailure, clearFailure: clearSpeechFailure,
  } = useNameSpeech({
    grade, class: cls, enabled: ttsEnabled, speakOn,
    onDisabled: () => setTtsEnabled(false),
    onConfigIssue: (msg) => message.warning(msg, 6),
  })

  const rollInterval = useRef<number | null>(null)
  const decelTimers = useRef<number[]>([])
  const frameRef = useRef(0)

  // ── 清理动画定时器 ──
  const clearAllTimers = useCallback(() => {
    if (rollInterval.current) {
      clearInterval(rollInterval.current)
      rollInterval.current = null
    }
    decelTimers.current.forEach(clearTimeout)
    decelTimers.current = []
    // 动画被中断（重置/切班/卸载）时把待播的播报一起丢掉，免得事后突然念一个名字
    cancelSpeech()
  }, [cancelSpeech])

  useEffect(() => {
    return clearAllTimers
  }, [clearAllTimers])

  // ── 加载年级 ──
  useEffect(() => {
    apiClient.get('/api/rollcall/grades')
      .then(({ data }) => setGrades(Array.isArray(data) ? data : []))
      .catch(() => setGrades([]))
  }, [])

  // ── 年级变更 → 加载班级 ──
  const handleGradeChange = async (val: string) => {
    setGrade(val)
    setCls('')
    setClasses([])
    setDisplayName('🎯')
    setDisplayClass('')
    setRevealed(false)
    setResultType('')
    setLastPicked('')
    setLastPickId(null)
    setLiveStarted(false)
    if (!val) return
    try {
      const { data } = await apiClient.get('/api/rollcall/classes', {
        params: { grade: val, teacher: teacherUsername },
      })
      setClasses(Array.isArray(data) ? data : [])
    } catch { setClasses([]) }
  }

  // ── 班级变更 → 加载学生 + 历史 ──
  const handleClassChange = async (val: string) => {
    setCls(val)
    setDisplayName('🎯')
    setDisplayClass('')
    setRevealed(false)
    setResultType('')
    setLastPicked('')
    setLastPickId(null)
    setLiveStarted(false)
    if (!grade || !val) return
    try {
      const { data } = await apiClient.get('/api/rollcall/students', {
        params: { grade, class: val, teacher: teacherUsername },
      })
      const names = (Array.isArray(data) ? data : []).map((s: { name: string }) => s.name)
      setStudentNames(names)
    } catch {
      setStudentNames([])
    }
    loadHistoryData(grade, val)
  }

  // ── 加载点名历史和统计 ──
  const loadHistoryData = useCallback(async (g: string, c: string) => {
    if (!g || !c) return
    try {
      const { data } = await apiClient.get('/api/rollcall/history', {
        params: { grade: g, class: c, teacher: teacherUsername },
      })
      if (data) {
        setHistory(data.history || [])
        setCovered(data.covered || 0)
        setTotal(data.total || 0)
        setCorrectCount(data.correct_count || 0)
      }
    } catch (err) { reportLoadError(err, { key: 'RollcallManagePage.loadHistoryData' }) }
  }, [teacherUsername])

  const refreshHistory = useCallback(() => loadHistoryData(grade, cls), [grade, cls, loadHistoryData])

  // 管理员有没有开语音合成：决定 🔊 图标是否可用
  useEffect(() => {
    apiClient.get('/api/rollcall/speech-status')
      .then(({ data }) => setTtsEnabled(!!data?.enabled))
      .catch(() => {})
  }, [])

  // ── 点名（老虎机动画） ──
  const pickStudent = useCallback(async () => {
    if (!grade || !cls) { message.warning(t('selectGradeClass')); return }
    // 第一次点抽人才算活动开始：先把学生端频道开好（空白），再由 /pick 推到 rolling
    setLiveStarted(true)
    await ensureLiveStarted()
    setPicking(true)
    setRevealed(false)
    setResultType('')
    clearAllTimers()
    clearSpeechFailure()       // 上一轮的播报失败提示不带到这一轮

    const pool = studentNames.length > 0 ? studentNames
      : ['张同学', '李同学', '王同学', '赵同学', '刘同学', '陈同学']

    // 阶段1：快速滚动
    setRolling(true)
    frameRef.current = 0
    rollInterval.current = window.setInterval(() => {
      setDisplayName(pool[frameRef.current % pool.length])
      frameRef.current++
    }, 50)

    // 发请求
    let data: any
    try {
      const resp = await apiClient.post('/api/rollcall/pick', {
        grade, class: cls, teacher: teacherUsername, reveal_ms: 5000,
      })
      data = resp.data
    } catch {
      clearAllTimers()
      setRolling(false)
      setDisplayName('😅')
      setPicking(false)
      setLiveStarted(false)
      void stopLiveNow()
      message.error(t('rollFailed'))
      return
    }

    if (!data || data.error) {
      clearAllTimers()
      setRolling(false)
      setDisplayName('😅')
      setPicking(false)
      setLiveStarted(false)
      void stopLiveNow()
      message.error(data?.error || t('rollFailed'))
      return
    }

    // 姓名已定：马上去要播报音频。合成约 1 秒，完全藏得进下面 4~5 秒的滚动动画，教师无感
    prepareSpeech(data.student)

    // 停止快速滚动
    if (rollInterval.current) {
      clearInterval(rollInterval.current)
      rollInterval.current = null
    }

    // 阶段2：减速效果
    const decelSteps = [
      { ms: 120, count: 8 },
      { ms: 200, count: 6 },
      { ms: 350, count: 4 },
      { ms: 600, count: 2 },
    ]

    let stepIdx = 0
    let subFrame = 0

    const doDecelStep = () => {
      if (stepIdx >= decelSteps.length) {
        // 最终揭示
        setRolling(false)
        setDisplayName(data.student)
        setDisplayClass(`${data.grade || grade} · ${data.class || cls}`)
        setRevealed(true)
        setResultType('')
        setLastPicked(data.student)
        setLastPickId(Number(data.pick_id) || null)
        setPicking(false)
        setCovered(data.covered || 0)
        setTotal(data.total || 0)
        message.success(t('picked', { student: data.student }))
        refreshHistory()
        void playSpeech(data.student)
        return
      }

      const step = decelSteps[stepIdx]
      const timer = window.setInterval(() => {
        setDisplayName(pool[frameRef.current % pool.length])
        frameRef.current++
        subFrame++
        if (subFrame >= step.count) {
          clearInterval(timer)
          subFrame = 0
          stepIdx++
          doDecelStep()
        }
      }, step.ms)
      decelTimers.current.push(timer)
    }

    doDecelStep()

    // 安全兜底：5秒后强制揭示
    const safetyTimer = window.setTimeout(() => {
      clearAllTimers()
      if (!data) return
      setRolling(false)
      setDisplayName(data.student)
      setDisplayClass(`${data.grade || grade} · ${data.class || cls}`)
      setRevealed(true)
      setResultType('')
      setLastPicked(data.student)
      setLastPickId(Number(data.pick_id) || null)
      setPicking(false)
      message.success(t('picked', { student: data.student }))
      refreshHistory()
      void playSpeech(data.student)
    }, 5000)
    decelTimers.current.push(safetyTimer)
  }, [grade, cls, studentNames, teacherUsername, t, clearAllTimers, refreshHistory,
      prepareSpeech, playSpeech, clearSpeechFailure, ensureLiveStarted, stopLiveNow])

  // ── 纸屑动画 ──
  const launchConfetti = () => {
    const colors = ['#4fc3f7', '#66bb6a', '#ffa726', '#ef5350', '#ab47bc', '#ffd700', '#7c4dff']
    const container = document.getElementById('rollcall-confetti')
    if (!container) return
    for (let i = 0; i < 40; i++) {
      const el = document.createElement('div')
      el.className = 'confetti-piece'
      el.style.cssText = `
        position:absolute; top:-10px; left:${Math.random() * 100}%;
        width:${6 + Math.random() * 8}px; height:${6 + Math.random() * 8}px;
        background:${colors[Math.floor(Math.random() * colors.length)]};
        border-radius:${Math.random() > 0.5 ? '50%' : '2px'};
        animation: rollcallConfettiFall ${1.5 + Math.random() * 2}s linear forwards;
        animation-delay:${Math.random() * 0.5}s;
        pointer-events:none;
      `
      container.appendChild(el)
      setTimeout(() => el.remove(), 4000)
    }
  }

  // ── 标记结果 ──
  // 一次抽人只允许一条记录：请求一发出就清掉 lastPicked（三个按钮立刻变灰），
  // 再加一把同步的 in-flight 锁。旧实现只在 await 之后清状态，请求在途时连点/连按
  // 快捷键全都能再提交一次 —— 09:42 那次就是同一学生在 4 秒内被标了 4 次，
  // 历史 4 行、积分 +12。后端虽然也做了幂等，前端这一层是防"发得出去"。
  const markResult = useCallback(async (result: string) => {
    const target = lastPicked
    if (!target || markingRef.current) return
    markingRef.current = true
    setMarking(true)
    setLastPicked('')
    try {
      const { data } = await apiClient.post('/api/rollcall/mark', {
        grade, class: cls, student: target, result, teacher: teacherUsername,
        pick_id: lastPickId || undefined,
      })
      if (data?.duplicate) {
        // 后端认出这是同一次抽人的重复提交：不追加记录、不重复加分，安静收下
        message.info(t('alreadyMarked'))
      } else if (data?.corrected) {
        message.info(t('markCorrected', { name: target, points: data.points_added ?? 0 }))
      } else if (result === 'correct') {
        setResultType('correct')
        message.success(t('scorePlus', { name: target, points: data?.points_added ?? 5 }))
        launchConfetti()
      } else if (result === 'incorrect') {
        setResultType('participated')
        message.info(t('scorePlus', { name: target, points: data?.points_added ?? 2 }))
      } else {
        message.info(t('skipped'))
      }
      setRevealed(false)
    } catch {
      // 只有失败才把这次抽人还回去让老师重试；成功路径绝不回填，否则又能被连点
      setLastPicked(target)
      message.error(t('markFailed'))
    } finally {
      markingRef.current = false
      setMarking(false)
      refreshHistory()
    }
  }, [lastPicked, lastPickId, grade, cls, teacherUsername, t, refreshHistory])

  // ── 重置 ──
  const resetCurrent = useCallback(async () => {
    if (!grade || !cls) { message.warning(t('selectClassFirst')); return }
    await apiClient.post('/api/rollcall/reset', {
      grade, class: cls, teacher: teacherUsername,
    })
    setDisplayName('🎯')
    setDisplayClass('')
    setRevealed(false)
    setResultType('')
    setLastPicked('')
    setLastPickId(null)
    setLiveStarted(false)
    message.info(t('resetDone'))
    refreshHistory()
  }, [grade, cls, teacherUsername, t, refreshHistory])

  // ── 键盘快捷键 ──
  useEffect(() => {
    const handler = (e: KeyboardEvent) => {
      if ((e.target as HTMLElement)?.tagName === 'INPUT' || (e.target as HTMLElement)?.tagName === 'SELECT') return
      const key = e.key
      if (key === ' ' || key === 'Space') { e.preventDefault(); if (!picking) pickStudent() }
      else if (key === '1' && lastPicked) markResult('correct')
      else if (key === '2' && lastPicked) markResult('incorrect')
      else if (key === '3' && lastPicked) markResult('skip')
      else if (key === 'r' || key === 'R') resetCurrent()
    }
    window.addEventListener('keydown', handler)
    return () => window.removeEventListener('keydown', handler)
  }, [grade, cls, lastPicked, picking, teacherUsername, studentNames, pickStudent, markResult, resetCurrent])

  // ── 统计 ──
  const coverageRate = total > 0 ? Math.round((covered / total) * 100) : 0

  return (
    <Card
      title={
        <Space>
          <AimOutlined style={{ color: '#4fc3f7', fontSize: 20 }} />
          <span>{t('smartRollcall')}</span>
          <Tag color="geekblue" style={{ fontSize: 11 }}>{t('fairAlgorithm')}</Tag>
        </Space>
      }
      extra={
        <Space wrap>
          <ClassLiveWatchControl
            activity="rollcall" grade={grade} cls={cls}
            ready={Boolean(grade && cls)} live={live}
            disabledHint={t('selectGradeClass')}
          />
          <Button size="small" icon={<RollbackOutlined />} onClick={resetCurrent}>{t('resetWeights')}</Button>
          <Button size="small" icon={<ReloadOutlined />} onClick={refreshHistory}>{t('refreshData')}</Button>
        </Space>
      }
      style={{ marginBottom: 16, position: 'relative', overflow: 'hidden' }}
    >
      {/* 纸屑容器 */}
      <div id="rollcall-confetti" style={{ position: 'fixed', top: 0, left: 0, width: '100%', height: '100%', pointerEvents: 'none', zIndex: 9999, overflow: 'hidden' }} />

      <Space orientation="vertical" style={{ width: '100%' }} size="middle">
        {/* 选择器 */}
        <Space wrap>
          <Select
            placeholder={t('selectGradePlaceholder')}
            value={grade || undefined}
            onChange={handleGradeChange}
            options={grades.map(g => ({ label: g, value: g }))}
            style={{ width: 160 }}
            size="large"
          />
          <Select
            placeholder={t('selectClassPlaceholder')}
            value={cls || undefined}
            onChange={handleClassChange}
            options={classes.map(c => ({ label: c, value: c }))}
            style={{ width: 180 }}
            size="large"
            disabled={!grade}
          />
        </Space>

        {/* 名称展示区 */}
        <div style={{ textAlign: 'center', padding: '12px 0' }}>
          <Text type="secondary" style={{ fontSize: 14 }}>{displayClass || t('selectGradeClass')}</Text>
          <div style={{
            fontSize: rolling ? 64 : 80,
            fontWeight: 800,
            minHeight: 90,
            lineHeight: 1.2,
            margin: '8px 0',
            transition: 'all 0.3s',
            color: rolling ? '#4fc3f7' :
                   resultType === 'correct' ? '#52c41a' :
                   resultType === 'participated' ? '#faad14' :
                   revealed ? '#4fc3f7' : 'inherit',
            textShadow: revealed ? '0 0 40px rgba(79,195,247,0.4)' :
                        resultType === 'correct' ? '0 0 40px rgba(82,196,26,0.4)' :
                        resultType === 'participated' ? '0 0 40px rgba(250,173,20,0.4)' : 'none',
            animation: rolling ? 'rollcallRoll 0.08s infinite' :
                       revealed ? 'rollcallPopIn 0.4s ease' : 'none',
          }}>
            {displayName}
          </div>

          {/* 统计 */}
          {total > 0 && (
            <Row gutter={48} justify="center" style={{ marginTop: 8 }}>
              <Col><Statistic title={t('calledCount')} value={covered} suffix={`/ ${total}`} styles={{ content: { color: '#4fc3f7' } }} /></Col>
              <Col><Statistic title={t('coverageRate')} value={coverageRate} suffix="%" styles={{ content: { color: '#faad14' } }} /></Col>
              <Col><Statistic title={t('correctTimes')} value={correctCount} styles={{ content: { color: '#52c41a' } }} prefix={<TrophyOutlined />} /></Col>
            </Row>
          )}

          {/* 播报失败：一句话 + 一个重试入口就够，绝不弹窗打断课堂（点名本身照常进行） */}
          {speechFailure && (
            <div style={{ marginTop: 6 }}>
              <Text type="secondary" style={{ fontSize: 12 }}>
                {speechFailure.kind === 'network' ? t('speakFailed') : (speechFailure.message || t('speakFailed'))}
              </Text>{' '}
              <Button type="link" size="small" style={{ fontSize: 12, padding: 0 }}
                onClick={() => { void retrySpeech() }}>
                {t('speakRetry')}
              </Button>
            </div>
          )}
        </div>

        {/* 操作按钮 */}
        <div style={{ textAlign: 'center' }}>
          <Space wrap size="large">
            <Button
              type="primary"
              size="large"
              icon={<AimOutlined />}
              onClick={pickStudent}
              loading={picking}
              style={{ height: 48, minWidth: 140, fontSize: 18, fontWeight: 600,
                background: 'linear-gradient(135deg,#4fc3f7,#2196f3)',
                borderColor: '#4fc3f7' }}
            >
              {t('startRollcallEmoji')}
            </Button>
            <Button
              size="large"
              icon={<CheckOutlined />}
              onClick={() => markResult('correct')}
              loading={marking}
              disabled={!lastPicked || marking}
              style={{ height: 48, minWidth: 100, fontSize: 16,
                background: lastPicked ? 'linear-gradient(135deg,#66bb6a,#43a047)' : undefined,
                borderColor: '#66bb6a', color: lastPicked ? '#fff' : undefined }}
            >
              {t('correctWithEmoji')}
            </Button>
            <Button
              size="large"
              icon={<CloseOutlined />}
              onClick={() => markResult('incorrect')}
              loading={marking}
              disabled={!lastPicked || marking}
              style={{ height: 48, minWidth: 100, fontSize: 16,
                background: lastPicked ? 'linear-gradient(135deg,#ef5350,#e53935)' : undefined,
                borderColor: '#ef5350', color: lastPicked ? '#fff' : undefined }}
            >
              {t('participateWithEmoji')}
            </Button>
            <Button
              size="large"
              icon={<ForwardOutlined />}
              onClick={() => markResult('skip')}
              loading={marking}
              disabled={!lastPicked || marking}
              style={{ height: 48, minWidth: 100 }}
            >
              {t('skipWithEmoji')}
            </Button>
            <span>
              <Tooltip title={ttsEnabled ? (speakOn ? t('speakOnHint') : t('speakOffHint')) : t('speakDisabledByAdmin')}>
                <Button
                  size="large"
                  icon={speakOn && ttsEnabled ? <SoundOutlined /> : <MutedOutlined />}
                  disabled={!ttsEnabled}
                  onClick={() => setSpeakOn((v) => {
                    localStorage.setItem(SPEAK_PREF_KEY, v ? '0' : '1')
                    return !v
                  })}
                  style={{ height: 48, minWidth: 64 }}
                />
              </Tooltip>
            </span>
          </Space>
        </div>

        {/* 快捷键提示 */}
        <div style={{ textAlign: 'center' }}>
          <Space wrap size={8}>
            {[
              { key: 'Space', label: t('pickPerson') },
              { key: '1', label: t('correct') },
              { key: '2', label: t('participate') },
              { key: '3', label: t('skip') },
              { key: 'R', label: t('reset') },
            ].map(k => (
              <kbd key={k.key} style={{
                background: 'var(--bg-layout)', border: '1px solid var(--border-color-secondary)',
                borderRadius: 4, padding: '2px 8px', fontSize: 12,
                fontFamily: 'inherit', color: 'var(--text-tertiary)',
              }}>
                <span style={{ color: '#1677ff', fontWeight: 600 }}>{k.key}</span> {k.label}
              </kbd>
            ))}
          </Space>
        </div>

        {/* 历史记录 */}
        <Divider style={{ margin: '8px 0' }}>
          <Button type="link" onClick={() => setHistoryVisible(!historyVisible)} style={{ fontSize: 14 }}>
            <span style={{ display: 'inline-block', transition: 'transform 0.2s', transform: historyVisible ? 'rotate(90deg)' : 'none' }}>▶</span>
            {' '}📋 {t('rollcallRecords')} {history.length > 0 && <Text type="secondary">({t('totalCount', { count: history.length })} · {t('correctCount', { count: correctCount })})</Text>}
          </Button>
        </Divider>

        {historyVisible && (
          history.length === 0 ? (
            <Empty description={t('noRecords')} />
          ) : (
            <div style={{ maxHeight: 400, overflow: 'auto' }}>
              {[...history].reverse().map((h, i) => {
                const idx = history.length - i
                const label = { correct: t('correctWithEmoji'), incorrect: t('participateWithEmoji'), skip: t('skipWithEmoji') }[h.result] || h.result
                const pts = h.points > 0 ? <span style={{ color: '#52c41a', fontWeight: 700 }}>+{h.points}</span> : <span style={{ color: 'var(--text-tertiary)' }}>-</span>
                return (
                  <div key={i} style={{
                    display: 'flex', alignItems: 'center', padding: '6px 12px',
                    gap: 12, fontSize: 14, borderRadius: 6,
                    background: i % 2 === 0 ? 'rgba(0,0,0,0.02)' : 'transparent',
                  }}>
                    <Text type="secondary" style={{ width: 30 }}>#{idx}</Text>
                    <Text strong style={{ flex: 1 }}>{h.student}</Text>
                    <Text type="secondary" style={{ fontSize: 12 }}>{h.time || ''}</Text>
                    <Tag color={h.result === 'correct' ? 'green' : h.result === 'incorrect' ? 'orange' : 'default'}>{label}</Tag>
                    <span style={{ minWidth: 30, textAlign: 'right' }}>{pts}</span>
                  </div>
                )
              })}
            </div>
          )
        )}
      </Space>
    </Card>
  )
}

// ============================================================
// 数据管理组件（原有点名管理）
// ============================================================

const SessionsManager: React.FC = () => {
  const { t } = useTranslation('interaction')
  const [sessions, setSessions] = useState<Session[]>([])
  const [loading, setLoading] = useState(true)
  const [detailVisible, setDetailVisible] = useState(false)
  const [detail, setDetail] = useState<SessionDetail | null>(null)
  const [detailLoading, setDetailLoading] = useState(false)

  const loadSessions = useCallback(async () => {
    try {
      const { data } = await apiClient.get('/api/rollcall/admin/sessions')
      setSessions(data.sessions || [])
    } catch {
      message.error(t('loadSessionFailed'))
    } finally {
      setLoading(false)
    }
  }, [t])

  useEffect(() => {
    loadSessions()
  }, [loadSessions])

  const viewDetail = async (s: Session) => {
    setDetailLoading(true)
    // 先清掉上一个班的明细再打开：弹窗是"立即打开 + 转圈"，不清的话加载那段时间里
    // 表格显示的是另一个老师/另一个班的数据，标题却已经是这个班了
    setDetail(null)
    setDetailVisible(true)
    try {
      const { data } = await apiClient.get('/api/rollcall/admin/detail', {
        params: { teacher: s.teacher, grade: s.grade, class: s.class },
      })
      setDetail(data)
    } catch {
      message.error(t('loadDetailFailed'))
      setDetailVisible(false)
    } finally {
      setDetailLoading(false)
    }
  }

  const handleReset = async (s: Session) => {
    try {
      await apiClient.post('/api/rollcall/admin/reset', {
        teacher: s.teacher, grade: s.grade, class: s.class,
      })
      message.success(t('resetDoneFor', { grade: s.grade, cls: s.class }))
      loadSessions()
      if (detailVisible) setDetailVisible(false)
    } catch {
      message.error(t('resetFailed'))
    }
  }

  const columns = [
    {
      title: t('teacher'), dataIndex: 'teacher', key: 'teacher',
      render: (teacher: string) => <Tag color={teacher === 'root' ? 'blue' : 'default'}>{teacher}</Tag>,
    },
    { title: t('grade'), dataIndex: 'grade', key: 'grade' },
    { title: t('classLabel'), dataIndex: 'class', key: 'class' },
    {
      title: t('studentCount'), dataIndex: 'student_count', key: 'student_count',
      sorter: (a: Session, b: Session) => a.student_count - b.student_count,
    },
    {
      title: t('drawCount'), dataIndex: 'history_count', key: 'history_count',
      sorter: (a: Session, b: Session) => a.history_count - b.history_count,
    },
    {
      title: t('actions'), key: 'actions',
      render: (_: unknown, record: Session) => (
        <Space>
          <Tooltip title={t('viewDetails')}>
            <Button icon={<EyeOutlined />} size="small" onClick={() => viewDetail(record)} />
          </Tooltip>
          <Tooltip title={t('resetData')}>
            <Button icon={<DeleteOutlined />} size="small" danger
              onClick={() => {
                modalApi.confirm({
                  title: t('confirmReset'),
                  content: t('confirmResetContent', { grade: record.grade, class: record.class }),
                  onOk: () => handleReset(record),
                })
              }}
            />
          </Tooltip>
        </Space>
      ),
    },
  ]

  const resultColor = (r: string) => {
    switch (r) {
      case 'correct': return 'green'
      case 'incorrect': return 'red'
      case 'skip': return 'orange'
      default: return 'default'
    }
  }

  const resultLabel = (r: string) => {
    switch (r) {
      case 'correct': return t('correct')
      case 'incorrect': return t('wrong')
      case 'skip': return t('skip')
      default: return r
    }
  }

  return (
    <>
      <PageHeader
        icon={<HistoryOutlined />}
        title={t('rollcall')}
        subtitle={t('pageSubtitle')}
        extra={(
          <>
            <Button icon={<ReloadOutlined />} onClick={loadSessions} loading={loading} aria-label={t('refresh')} />
            <Button icon={<DownloadOutlined />} onClick={() => void downloadAuthedFile('/api/export/rollcall', 'rollcall.xlsx')}>
              {t('exportRecords')}
            </Button>
          </>
        )}
      />

      <Card>

        {sessions.length === 0 && !loading ? (
          <Empty description={t('noRollcallData')} />
        ) : (
          <Table
            dataSource={sessions}
            columns={columns}
            rowKey={(r) => `${r.teacher}|${r.grade}|${r.class}`}
            loading={loading}
            pagination={{ pageSize: 20, showSizeChanger: true, showTotal: (total) => t('totalSessionsCount', { count: total }), pageSizeOptions: ['10', '20', '50'] }}
            size="middle"
          />
        )}

        <Divider />
        <Row gutter={16}>
          <Col span={8}>
            <Statistic title={t('totalSessions')} value={sessions.length} prefix={<TeamOutlined />} />
          </Col>
          <Col span={8}>
            <Statistic title={t('totalStudents')} value={sessions.reduce((s, x) => s + x.student_count, 0)} prefix={<TeamOutlined />} />
          </Col>
          <Col span={8}>
            <Statistic title={t('totalDraws')} value={sessions.reduce((s, x) => s + x.history_count, 0)} prefix={<BarChartOutlined />} />
          </Col>
        </Row>
      </Card>

      {/* 详情弹窗 */}
      <Modal
        title={detail ? t('rollcallDetailTitle', { teacher: detail.teacher, grade: detail.grade, class: detail.class }) : t('loading')}
        open={detailVisible}
        onCancel={() => setDetailVisible(false)}
        footer={[
          <Button key="close" onClick={() => setDetailVisible(false)}>{t('close')}</Button>,
          detail && (
            <Button key="reset" danger onClick={() => {
              modalApi.confirm({
                title: t('confirmReset'),
                content: t('confirmResetContent', { grade: detail.grade, class: detail.class }),
                onOk: () => handleReset(detail),
              })
            }}>
              {t('resetClassData')}
            </Button>
          ),
        ]}
        width={800}
      >
        {detailLoading ? <Spin style={{ display: 'block', padding: 60 }} /> : detail ? (
          <div>
            <Descriptions column={3} size="small" bordered>
              <Descriptions.Item label={t('teacher')}><Tag>{detail.teacher}</Tag></Descriptions.Item>
              <Descriptions.Item label={t('grade')}>{detail.grade}</Descriptions.Item>
              <Descriptions.Item label={t('classLabel')}>{detail.class}</Descriptions.Item>
              <Descriptions.Item label={t('studentCount')}>{detail.student_count}</Descriptions.Item>
              <Descriptions.Item label={t('drawCount')}>{detail.history_count}</Descriptions.Item>
              <Descriptions.Item label={t('pickedInRound')}>{detail.picked_in_round.length} {t('people')}</Descriptions.Item>
              <Descriptions.Item label={t('lastUpdated')}>{detail.updated}</Descriptions.Item>
            </Descriptions>

            <Divider>{t('weightDistribution')}</Divider>
            {Object.keys(detail.weights).length === 0 ? (
              <Text type="secondary">{t('noWeightData')}</Text>
            ) : (
              <div style={{ maxHeight: 200, overflow: 'auto', marginBottom: 16 }}>
                <table style={{ width: '100%', borderCollapse: 'collapse' }}>
                  <thead>
                    <tr style={{ background: 'var(--bg-layout)' }}>
                      <th style={thStyle}>{t('student')}</th>
                      <th style={thStyle}>{t('weight')}</th>
                    </tr>
                  </thead>
                  <tbody>
                    {Object.entries(detail.weights)
                      .sort(([, a], [, b]) => b - a)
                      .map(([name, w]) => (
                        <tr key={name}>
                          <td style={tdStyle}>{name}</td>
                          <td style={tdStyle}>
                            <Tag color={w >= 8 ? 'green' : w >= 5 ? 'orange' : 'red'}>{w}</Tag>
                          </td>
                        </tr>
                      ))}
                  </tbody>
                </table>
              </div>
            )}

            <Divider>{t('drawHistory', { count: detail.history.length })}</Divider>
            {detail.history.length === 0 ? (
              <Text type="secondary">{t('noHistoryRecords')}</Text>
            ) : (
              <div style={{ maxHeight: 300, overflow: 'auto' }}>
                <table style={{ width: '100%', borderCollapse: 'collapse' }}>
                  <thead>
                    <tr style={{ background: 'var(--bg-layout)' }}>
                      <th style={thStyle}>{t('time')}</th>
                      <th style={thStyle}>{t('student')}</th>
                      <th style={thStyle}>{t('result')}</th>
                      <th style={thStyle}>{t('points')}</th>
                    </tr>
                  </thead>
                  <tbody>
                    {[...detail.history].reverse().map((h, i) => (
                      <tr key={i}>
                        <td style={tdStyle}>{h.time}</td>
                        <td style={tdStyle}>{h.student}</td>
                        <td style={tdStyle}>
                          <Tag color={resultColor(h.result)}>{resultLabel(h.result)}</Tag>
                        </td>
                        <td style={tdStyle}>{h.points > 0 ? `+${h.points}` : '-'}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </div>
        ) : null}
      </Modal>
    </>
  )
}

// ============================================================
// 考勤统计组件（v4.3）
// ============================================================

interface AttendanceStudent {
  name: string
  username: string
  grade: string
  class: string
  gender: string
  has_logged_in: boolean
  last_login_time: string
  last_login_ip: string
}

interface AttendanceSummary {
  grade: string
  class: string
  total_count: number
  logged_in_count: number
  not_logged_in_count: number
  login_rate: number
  students: AttendanceStudent[]
}

const AttendanceStats: React.FC = () => {
  const { t } = useTranslation('interaction')
  const user = useAuthStore((s) => s.user)

  const [grades, setGrades] = useState<string[]>([])
  const [classes, setClasses] = useState<string[]>([])
  const [grade, setGrade] = useState<string>('')
  const [cls, setCls] = useState<string>('')
  const [loading, setLoading] = useState(false)
  const [summary, setSummary] = useState<AttendanceSummary | null>(null)
  const [viewLogs, setViewLogs] = useState<AttendanceStudent | null>(null)
  const [logRecords, setLogRecords] = useState<any[]>([])
  const [logLoading, setLogLoading] = useState(false)
  const [logModalVisible, setLogModalVisible] = useState(false)
  const [onlineStudents, setOnlineStudents] = useState<AttendanceStudent[]>([])
  const [onlineLoading, setOnlineLoading] = useState(false)

  // ── 考勤统计视图：学生考勤 / 登录历史（后者仅管理员） ──
  // 原「教职工登录」子页已并入登录历史，视图枚举不再包含 'staff'
  const [viewMode, setViewMode] = useState<'student' | 'history'>('student')

  // ── 登录历史（仅管理员）：跨用户翻查 / 筛选 / 分页 / 导出 / 批量删除 ──
  const [logFilters, setLogFilters] = useState<LoginLogFilters>({ page: 1, pageSize: 20 })
  const [logRows, setLogRows] = useState<LoginLogRow[]>([])
  const [logTotal, setLogTotal] = useState(0)
  const [logStats, setLogStats] = useState<LoginLogStats | null>(null)
  // 命名避开上面明细弹窗已在用的 logLoading（同名会撞 block-scoped 报错）
  const [histLoading, setHistLoading] = useState(false)
  const [logSelected, setLogSelected] = useState<number[]>([])
  const [logExporting, setLogExporting] = useState(false)
  const [logDeleting, setLogDeleting] = useState(false)

  const buildLogParams = useCallback(() => {
    const f = logFilters
    const q: Record<string, string | number> = { page: f.page, page_size: f.pageSize }
    if (f.keyword) q.keyword = f.keyword
    if (f.role) q.role = f.role
    if (f.grade) q.grade = f.grade
    if (f.className) q.class_name = f.className
    if (f.from) q.login_from = f.from
    if (f.to) q.login_to = f.to
    if (f.onlyOnline) q.only_online = '1'
    if (f.orphanOnly) q.orphan_only = '1'
    return q
  }, [logFilters])

  const loadLoginLogs = useCallback(async (override?: Partial<LoginLogFilters>) => {
    setHistLoading(true)
    try {
      const f = { ...logFilters, ...override }
      const q: Record<string, string | number> = { page: f.page, page_size: f.pageSize }
      if (f.keyword) q.keyword = f.keyword
      if (f.role) q.role = f.role
      if (f.grade) q.grade = f.grade
      if (f.className) q.class_name = f.className
      if (f.from) q.login_from = f.from
      if (f.to) q.login_to = f.to
      if (f.onlyOnline) q.only_online = '1'
      if (f.orphanOnly) q.orphan_only = '1'
      const { data } = await apiClient.get('/api/rollcall/attendance/login-logs', { params: q })
      setLogRows(data.logs || [])
      setLogTotal(data.total || 0)
      setLogStats(data.stats || null)
      setLogFilters(f)
      setLogSelected([])
    } catch (err) {
      // 不给 retry：这里自引用会命中 react-hooks/immutability（协程声明尚未完成就被取用），
      // 重试入口就是卡片右上角的「刷新数据」，history 模式已接进它的 onClick
      reportLoadError(err, { key: 'Rollcall.loginLogs' })
      setLogRows([])
    } finally {
      setHistLoading(false)
    }
  }, [logFilters])

  const exportLoginLogs = async () => {
    setLogExporting(true)
    try {
      // 与列表同一套筛选参数：导出必须所见即所得
      const resp = await apiClient.get('/api/rollcall/attendance/login-logs/export', {
        params: buildLogParams(), responseType: 'arraybuffer',
      })
      const disp = resp.headers['content-disposition'] || ''
      const m = disp.match(/filename\*=(?:UTF-8'')?([^;\s]+)/i)
      const name = m ? decodeURIComponent(m[1]) : 'login_logs.xlsx'
      const blob = new Blob([resp.data], {
        type: 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
      })
      downloadBlob(blob, name)
      message.success(t('exportStarted'))
    } catch (err: any) {
      message.error(err?.response?.data?.detail || t('exportFailed'))
    } finally {
      setLogExporting(false)
    }
  }

  // 只按勾选 id 删：不提供"按当前筛选全删"，条件写错就能一键抹掉整段痕迹
  const deleteSelectedLogs = () => {
    if (!logSelected.length) return
    modalApi.confirm({
      title: t('confirmDeleteLogsTitle'),
      content: t('confirmDeleteLogsContent', { count: logSelected.length }),
      okText: t('confirmDelete'), okType: 'danger', cancelText: t('cancel'),
      onOk: async () => {
        setLogDeleting(true)
        try {
          const { data } = await apiClient.delete('/api/rollcall/attendance/login-logs/batch', {
            data: { ids: logSelected },
          })
          message.success(data?.message || t('deleteDone'))
          if (data?.missing) message.warning(t('deleteMissing', { count: data.missing }))
          await loadLoginLogs({ page: 1 })
        } catch (err: any) {
          message.error(err?.response?.data?.detail || t('deleteFailed'))
        } finally {
          setLogDeleting(false)
        }
      },
    })
  }

  // 默认加载全部在线学生
  const loadOnlineStudents = useCallback(async () => {
    setOnlineLoading(true)
    try {
      const { data } = await apiClient.get('/api/rollcall/attendance/online-students')
      setOnlineStudents(data.students || [])
    } catch {
      // ignore
    } finally {
      setOnlineLoading(false)
    }
  }, [])

  useEffect(() => {
    loadOnlineStudents()
  }, [loadOnlineStudents])

  // 加载年级
  useEffect(() => {
    apiClient.get('/api/rollcall/attendance/grades')
      .then(({ data }) => setGrades(Array.isArray(data) ? data : []))
      .catch(() => setGrades([]))
  }, [])

  const handleGradeChange = async (val: string) => {
    setGrade(val)
    setCls('')
    setClasses([])
    setSummary(null)
    if (!val) {
      loadOnlineStudents()
      return
    }
    try {
      const { data } = await apiClient.get('/api/rollcall/attendance/classes', {
        params: { grade: val },
      })
      setClasses(Array.isArray(data) ? data : [])
    } catch {
      setClasses([])
    }
  }

  const handleClassChange = async (val: string) => {
    setCls(val)
    setSummary(null)
    if (!grade || !val) {
      if (!val) loadOnlineStudents()
      return
    }
    setLoading(true)
    try {
      const { data } = await apiClient.get('/api/rollcall/attendance/summary', {
        params: { grade, class: val },
      })
      setSummary(data)
    } catch {
      message.error(t('loadAttendanceFailed'))
    } finally {
      setLoading(false)
    }
  }

  // ── 清除登录日志 ──
  const [clearTargetUsername, setClearTargetUsername] = useState<string>('')
  const [clearModalVisible, setClearModalVisible] = useState(false)
  const [clearAll, setClearAll] = useState(false)
  const [clearing, setClearing] = useState(false)
  const [keepDays, setKeepDays] = useState<number>(0)

  const showClearModal = (all: boolean, username?: string) => {
    setClearAll(all)
    setClearTargetUsername(username || '')
    setKeepDays(0)
    setClearModalVisible(true)
  }

  const handleClearLogs = async () => {
    setClearing(true)
    try {
      const params: Record<string, string> = {}
      if (!clearAll && clearTargetUsername) {
        params.username = clearTargetUsername
      }
      if (keepDays > 0) {
        params.keep_days = String(keepDays)
      }
      await apiClient.delete('/api/rollcall/attendance/login-logs', { params })
      const msg = keepDays > 0
        ? (clearAll
          ? t('clearLogSuccessKeep', { keepDays })
          : t('clearLogSuccessUserKeep', { keepDays, username: clearTargetUsername }))
        : clearAll
          ? t('clearLogSuccessAll')
          : t('clearLogSuccessUser', { username: clearTargetUsername })
      message.success(msg)
      setClearModalVisible(false)

    } catch {
      message.error(t('clearLogFailed'))
    } finally {
      setClearing(false)
    }
  }

  const viewStudentLogs = async (student: AttendanceStudent) => {
    if (!student.username) {
      message.info(t('noStudentRecord'))
      return
    }
    setViewLogs(student)
    setLogLoading(true)
    setLogModalVisible(true)
    // 弹窗先开、数据后到：不清的话加载期间显示的是上一位学生的点名记录
    setLogRecords([])
    try {
      const { data } = await apiClient.get('/api/rollcall/attendance/logs', {
        params: { username: student.username },
      })
      setLogRecords(data.logs || [])
    } catch {
      message.error(t('loadLoginDetailFailed'))
      setLogRecords([])
    } finally {
      setLogLoading(false)
    }
  }

  const columns = [
    {
      title: t('index'), key: 'index', width: 60,
      render: (_: unknown, __: unknown, i: number) => i + 1,
    },
    {
      title: t('name'), dataIndex: 'name', key: 'name',
      render: (name: string, record: AttendanceStudent) => (
        <Space>
          <span>{name}</span>
          {record.gender === '男' ? '♂' : record.gender === '女' ? '♀' : ''}
        </Space>
      ),
    },
    {
      title: t('grade'), dataIndex: 'grade', key: 'grade',
      render: (g: string) => g || <Text type="secondary">-</Text>,
    },
    {
      title: t('classLabel'), dataIndex: 'class', key: 'class',
      render: (c: string) => c || <Text type="secondary">-</Text>,
    },
    {
      title: t('username'), dataIndex: 'username', key: 'username',
      render: (u: string) => u ? <Text copyable={{ text: u }} style={{ fontSize: 12 }}>{u}</Text> : <Text type="secondary">-</Text>,
    },
    {
      title: t('loginStatus'), dataIndex: 'has_logged_in', key: 'has_logged_in',
      render: (logged: boolean) => logged
        ? <Tag icon={<LoginOutlined />} color="success">{t('loggedIn')}</Tag>
        : <Tag icon={<StopOutlined />} color="default">{t('notLoggedIn')}</Tag>,
    },
    {
      title: t('lastLoginTime'), dataIndex: 'last_login_time', key: 'last_login_time',
      render: (t: string) => t || <Text type="secondary">-</Text>,
    },
    {
      title: t('loginIP'), dataIndex: 'last_login_ip', key: 'last_login_ip',
      render: (ip: string) => ip || <Text type="secondary">-</Text>,
    },
    {
      title: t('actions'), key: 'actions', width: 100,
      render: (_: unknown, record: AttendanceStudent) => (
        <Button type="link" size="small" icon={<ClockCircleOutlined />}
          disabled={!record.has_logged_in}
          onClick={() => viewStudentLogs(record)}>
          {t('details')}
        </Button>
      ),
    },
  ]

  const isAdmin = user?.role === 'admin'

  return (
    <>
      <Card
        title={
          <Space>
            <UserOutlined style={{ color: '#52c41a', fontSize: 20 }} />
            <span>📋 {t('attendanceStats')}</span>
            {isAdmin && (
              <Space.Compact size="small" style={{ marginLeft: 12 }}>
                <Button
                  type={viewMode === 'student' ? 'primary' : 'default'}
                  icon={<TeamOutlined />}
                  onClick={() => { setViewMode('student'); setSummary(null); loadOnlineStudents() }}
                >
                  {t('studentAttendance')}
                </Button>
                <Button
                  type={viewMode === 'history' ? 'primary' : 'default'}
                  icon={<HistoryOutlined />}
                  onClick={() => { setViewMode('history'); loadLoginLogs({ page: 1, pageSize: logFilters.pageSize }) }}
                >
                  {t('loginHistory')}
                </Button>
              </Space.Compact>
            )}
          </Space>
        }
        extra={
          <Space>
            {viewMode === 'student' && summary && (
              <Tag color="blue" style={{ fontSize: 13 }}>
                {summary.grade} · {summary.class}
              </Tag>
            )}
            {viewMode === 'student' && !grade && !cls && onlineStudents.length > 0 && (
              <Tag icon={<LoginOutlined />} color="success" style={{ fontSize: 13 }}>
                {t('allOnline', { count: onlineStudents.length })}
              </Tag>
            )}
            {isAdmin && (
              <Button icon={<DeleteOutlined />} danger
                onClick={() => showClearModal(true)}>
                {t('clearAllRecords')}
              </Button>
            )}
            <Button icon={<ReloadOutlined />}
              onClick={() => {
                if (viewMode === 'history') loadLoginLogs()
                else if (grade && cls) handleClassChange(cls)
                else loadOnlineStudents()
              }}
              loading={loading || onlineLoading || histLoading}>
              {t('refreshData')}
            </Button>
          </Space>
        }
        style={{ marginBottom: 16 }}
      >
        <Space orientation="vertical" style={{ width: '100%' }} size="middle">
          {/* ── 登录历史模式（仅管理员）── */}
          {viewMode === 'history' && (
            <>
              <Space wrap style={{ marginBottom: 12 }}>
                <Input.Search
                  allowClear
                  style={{ width: 220 }}
                  placeholder={t('logSearchPlaceholder')}
                  onSearch={(v) => loadLoginLogs({ keyword: v.trim(), page: 1 })}
                />
                <Select
                  allowClear
                  style={{ width: 120 }}
                  placeholder={t('logRoleLabel')}
                  value={logFilters.role}
                  onChange={(v) => loadLoginLogs({ role: v || '', page: 1 })}
                  options={[
                    { label: t('roleStudent'), value: '2' },
                    { label: t('roleTeacher'), value: '1' },
                    { label: t('roleAdmin'), value: '0' },
                  ]}
                />
                <Select
                  allowClear
                  style={{ width: 140 }}
                  placeholder={t('selectGradePlaceholder')}
                  value={logFilters.grade}
                  onChange={(v) => loadLoginLogs({ grade: v || '', page: 1 })}
                  options={grades.map((g) => ({ label: g, value: g }))}
                />
                <DatePicker.RangePicker
                  showTime={false}
                  onChange={(_d, ds) => loadLoginLogs({
                    from: (ds && ds[0]) ? String(ds[0]) : '',
                    to: (ds && ds[1]) ? String(ds[1]) : '',
                    page: 1,
                  })}
                />
                <Space size={4}>
                  <Switch size="small" checked={!!logFilters.onlyOnline}
                    onChange={(c) => loadLoginLogs({ onlyOnline: c, page: 1 })} />
                  <Text style={{ fontSize: 13 }}>{t('onlyOnline')}</Text>
                </Space>
                <Space size={4}>
                  <Switch size="small" checked={!!logFilters.orphanOnly}
                    onChange={(c) => loadLoginLogs({ orphanOnly: c, page: 1 })} />
                  <Text style={{ fontSize: 13 }}>{t('onlyOrphan')}</Text>
                </Space>
                <Button onClick={() => loadLoginLogs({
                  keyword: '', role: '', grade: '', className: '', from: '', to: '',
                  onlyOnline: false, orphanOnly: false, page: 1,
                })}>{t('resetFilters')}</Button>
              </Space>

              <Space wrap style={{ marginBottom: 12 }}>
                <Button icon={<DownloadOutlined />} loading={logExporting} onClick={exportLoginLogs}>
                  {t('exportExcel')}
                </Button>
                <Button danger icon={<DeleteOutlined />} loading={logDeleting}
                  disabled={logSelected.length === 0} onClick={deleteSelectedLogs}>
                  {t('deleteSelected')}{logSelected.length ? ` (${logSelected.length})` : ''}
                </Button>
                {logStats && (
                  <Text type="secondary" style={{ fontSize: 13 }}>
                    {t('logStats', {
                      rows: logStats.rows, users: logStats.users, online: logStats.online,
                    })}
                    {/* 「谁从没用过系统」原先只有教职工登录页能回答，合并后留在这里 */}
                    {(logStats.never_logged_in ?? 0) > 0 && ` · ${t('neverLoggedIn', { count: logStats.never_logged_in ?? 0 })}`}
                  </Text>
                )}
              </Space>

              <Table<LoginLogRow>
                rowKey="id"
                size="small"
                dataSource={logRows}
                columns={[
                  { title: t('colPerson'), width: 156, render: (_v, r) => (
                    <div style={{ lineHeight: 1.35 }}>
                      <Space size={4}>
                        <Text strong style={{ fontSize: 13 }}>{r.name || '-'}</Text>
                        {!r.account_exists && <Tag color="orange" style={{ marginInlineEnd: 0 }}>{t('tagDeleted')}</Tag>}
                      </Space>
                      <div><Text type="secondary" style={{ fontSize: 12 }}>{r.username}</Text></div>
                    </div>
                  ) },
                  { title: t('colRole'), dataIndex: 'role', width: 74,
                    render: (v: string) => v ? <Tag>{v}</Tag> : '-' },
                  { title: t('colGradeClass'), width: 104, ellipsis: true,
                    render: (_v, r) => [r.grade, r.class_name].filter(Boolean).join('·') || '-' },
                  { title: t('colLoginTime'), dataIndex: 'login_time', width: 176, sorter: true,
                    render: (v: string, r) => (
                      <Space size={4}>
                        <span style={{ fontSize: 13 }}>{v || '-'}</span>
                        {r.is_online && <Tag color="success" icon={<LoginOutlined />}>{t('statusOnline')}</Tag>}
                      </Space>
                    ) },
                  { title: t('colDuration'), dataIndex: 'duration_seconds', width: 96,
                    render: (v: number | null, r) => {
                      if (!r.logout_time) return <Text type="secondary">{t('statusOnline')}</Text>
                      if (v === null || v === undefined) return r.logout_time
                      const h = Math.floor(v / 3600), m = Math.floor((v % 3600) / 60)
                      const text = h ? `${h}h${m}m` : m ? `${m}m` : `${v}s`
                      return <Tooltip title={`${t('colLogoutTime')}: ${r.logout_time}`}><span>{text}</span></Tooltip>
                    } },
                  { title: t('colIp'), dataIndex: 'login_ip', width: 122, ellipsis: true,
                    render: (v: string) => v ? <Tooltip title={v}><span style={{ fontSize: 13 }}>{v}</span></Tooltip> : '-' },
                ]}
                loading={histLoading}
                rowSelection={{
                  selectedRowKeys: logSelected,
                  onChange: (keys) => setLogSelected(keys as number[]),
                }}
                // 长文本（UA、登出时间、记录号）收进展开行：主表只留一眼要看的信息，
                // 否则一行拉到 1200px 以上，管理员得横向滚动才能看完一条
                expandable={{
                  expandedRowRender: (r) => (
                    <Descriptions size="small" column={1} labelStyle={{ width: 110 }}>
                      <Descriptions.Item label={t('colLogoutTime')}>{r.logout_time || '-'}</Descriptions.Item>
                      <Descriptions.Item label={t('colUa')}>{r.user_agent || '-'}</Descriptions.Item>
                      <Descriptions.Item label={t('colRecordId')}>#{r.id}</Descriptions.Item>
                      <Descriptions.Item label={t('actions')}>
                        {/* 原「教职工登录」页每行的"清除该用户记录"入口，删 tab 后挪到这里，
                            能力不减；管理员此刻正看着这个账号，误删面比原来更小 */}
                        <Button type="link" size="small" danger
                          onClick={() => showClearModal(false, r.username)}>
                          {t('clearUserRecords')}
                        </Button>
                      </Descriptions.Item>
                    </Descriptions>
                  ),
                }}
                pagination={{
                  current: logFilters.page, pageSize: logFilters.pageSize, total: logTotal,
                  showSizeChanger: true, pageSizeOptions: [20, 50, 100, 200],
                  showTotal: (n) => t('totalRecords', { count: n }),
                  onChange: (page, pageSize) => loadLoginLogs({ page, pageSize }),
                }}
                scroll={{ x: 780 }}
              />
              <Text type="secondary" style={{ fontSize: 12, display: 'block', marginTop: 8 }}>
                {t('loginHistoryNote')} {t('onlineBySession')}
              </Text>
            </>
          )}

          {/* ── 学生考勤模式 ── */}
          {viewMode === 'student' && (
            <>
              {/* 选择器 */}
              <Space wrap>
                <Select
                  placeholder={t('selectGradePlaceholder')}
                  value={grade || undefined}
                  onChange={handleGradeChange}
                  options={grades.map(g => ({ label: g, value: g }))}
                  style={{ width: 160 }}
                  size="large"
                  allowClear
                />
                <Select
                  placeholder={t('selectClassPlaceholder')}
                  value={cls || undefined}
                  onChange={handleClassChange}
                  options={classes.map(c => ({ label: c, value: c }))}
                  style={{ width: 180 }}
                  size="large"
                  disabled={!grade}
                  allowClear
                />
                <Text type="secondary" style={{ fontSize: 13 }}>
                  {t('attendanceHelperText')}
                </Text>
              </Space>

              {/* 统计概览 - 班级模式 */}
              {summary && (
                <>
                  <Row gutter={24}>
                    <Col span={6}>
                      <Card size="small" style={{ textAlign: 'center', background: '#f6ffed' }}>
                        <Statistic title={t('classTotalCount')} value={summary.total_count}
                          prefix={<TeamOutlined />} styles={{ content: { color: '#52c41a' } }} />
                      </Card>
                    </Col>
                    <Col span={6}>
                      <Card size="small" style={{ textAlign: 'center', background: '#e6f7ff' }}>
                        <Statistic title={t('loggedInCount')} value={summary.logged_in_count}
                          prefix={<LoginOutlined />} styles={{ content: { color: '#1890ff' } }} />
                      </Card>
                    </Col>
                    <Col span={6}>
                      <Card size="small" style={{ textAlign: 'center', background: '#fff7e6' }}>
                        <Statistic title={t('notLoggedInCount')} value={summary.not_logged_in_count}
                          prefix={<StopOutlined />} styles={{ content: { color: '#faad14' } }} />
                      </Card>
                    </Col>
                    <Col span={6}>
                      <Card size="small" style={{ textAlign: 'center', background: '#f0f5ff' }}>
                        <Statistic title={t('loginRate')} value={summary.login_rate} suffix="%"
                          prefix={<BarChartOutlined />} styles={{ content: { color: '#722ed1' } }} />
                      </Card>
                    </Col>
                  </Row>

                  <Divider>{t('attendanceDetails')}</Divider>

                  <Table
                    dataSource={summary.students}
                    columns={columns}
                    rowKey={(r) => r.username || r.name}
                    loading={loading}
                    pagination={{ pageSize: 20, showSizeChanger: true, showTotal: (total) => t('totalStudentsWithCount', { count: total }) }}
                    size="middle"
                  />
                </>
              )}

              {/* 全部在线学生模式（默认） */}
              {!summary && onlineStudents.length > 0 && (
                <>
                  <Divider>{t('currentOnlineStudents')}</Divider>
                  <Table
                    dataSource={onlineStudents}
                    columns={columns}
                    rowKey={(r) => r.username || r.name}
                    loading={onlineLoading}
                    pagination={{ pageSize: 20, showSizeChanger: true, showTotal: (total) => t('totalOnlineStudents', { count: total }) }}
                    size="middle"
                  />
                </>
              )}

              {!summary && onlineStudents.length === 0 && !onlineLoading && !loading && (
                <Empty description={grade || cls ? t('selectGradeClassHint') : t('noOnlineStudents')} />
              )}

              {(loading || onlineLoading) && (
                <div style={{ textAlign: 'center', padding: 40 }}>
                  <Spin>{t('loadingAttendance')}</Spin>
                </div>
              )}
            </>
          )}

        </Space>
      </Card>

      {/* 清除确认弹窗 */}
      <Modal mask={{ closable: false }}
        title={t('confirmClearLogTitle')}
        open={clearModalVisible}
        onOk={handleClearLogs}
        onCancel={() => setClearModalVisible(false)}
        confirmLoading={clearing}
        okText={t('confirmClear')}
        cancelText={t('cancel')}
        okButtonProps={{ danger: true }}
      >
        <Space orientation="vertical" style={{ width: '100%' }} size="middle">
          <p>
            {clearAll
              ? t('confirmClearLogContent')
              : t('confirmClearUserLogContent', { username: clearTargetUsername })
            }
          </p>
          {clearAll && (
            <Space>
              <span style={{ whiteSpace: 'nowrap' }}>{t('clearOnly')}</span>
              <Select
                value={keepDays}
                onChange={setKeepDays}
                style={{ width: 120 }}
                options={[
                  { label: t('allRecords'), value: 0 },
                  { label: t('keep7Days'), value: 7 },
                  { label: t('keep15Days'), value: 15 },
                  { label: t('keep30Days'), value: 30 },
                  { label: t('keep90Days'), value: 90 },
                ]}
              />
              <span style={{ whiteSpace: 'nowrap' }}>{t('beforeOldRecords')}</span>
            </Space>
          )}
        </Space>
      </Modal>

      {/* 登录明细弹窗 */}
      <Modal
        title={viewLogs ? t('loginRecordOf', { name: viewLogs.name }) : t('loginDetails')}
        open={logModalVisible}
        onCancel={() => setLogModalVisible(false)}
        footer={<Button onClick={() => setLogModalVisible(false)}>{t('close')}</Button>}
        width={700}
      >
        {logLoading ? (
          <div style={{ textAlign: 'center', padding: 40 }}><Spin /></div>
        ) : logRecords.length === 0 ? (
          <Empty description={t('noLoginRecords')} />
        ) : (
          <Table
            dataSource={logRecords}
            rowKey="id"
            size="small"
            pagination={{ pageSize: 10, showTotal: (total) => t('totalRecordCount', { count: total }) }}
            columns={[
              { title: t('index'), key: 'idx', width: 60, render: (_: unknown, __: unknown, i: number) => i + 1 },
              { title: t('loginTime'), dataIndex: 'login_time', key: 'login_time' },
              { title: t('loginIP'), dataIndex: 'login_ip', key: 'login_ip' },
              { title: t('browser'), dataIndex: 'user_agent', key: 'user_agent', ellipsis: true },
              {
                title: t('logoutTime'), dataIndex: 'logout_time', key: 'logout_time',
                render: (val: string) => val || <Tag color="processing">{t('online')}</Tag>,
              },
            ]}
          />
        )}
      </Modal>
    </>
  )
}

// ============================================================
// 页面主组件
// ============================================================

const RollcallManagePage: React.FC = () => {
  const { t } = useTranslation('interaction')
  return (
    <Card style={{ borderRadius: 8 }}>
      <Tabs
        defaultActiveKey="tool"
        items={[
          {
            key: 'tool',
            label: <span><AimOutlined /> 🎯 {t('randomRollcall')}</span>,
            children: <RollcallTool />,
          },
          {
            key: 'manage',
            label: <span><HistoryOutlined /> 📊 {t('dataManagement')}</span>,
            children: <SessionsManager />,
          },
          {
            key: 'picks',
            label: <span><BarChartOutlined /> 🧾 {t('pickLedgerTab')}</span>,
            children: <PickLedgerManager />,
          },
          {
            key: 'attendance',
            label: <span><UserOutlined /> 📋 {t('attendanceStats')}</span>,
            children: <AttendanceStats />,
          },
        ]}
      />
    </Card>
  )
}

// ============================================================
// 抽人记录（智能点名 / 课堂抽问 / 课堂闯关 统一台账）
// ============================================================

/** pick_ledger 的一行：一次抽人 = 一行，明细仍在各活动自己的表里 */
interface PickLedgerRow {
  id: number; activity: string; teacher_username: string; grade: string; class_name: string
  student_username: string; student_name: string; round_no: number; result: string
  points: number; ref_table: string; ref_id: number; note: string; created_at: string
}

const PICK_RESULT_KEYS: Record<string, string> = {
  pending: 'pickResultPending',
  correct: 'pickResultCorrect',
  incorrect: 'pickResultIncorrect',
  skip: 'pickResultSkip',
  win: 'pickResultWin',
  lost: 'pickResultLost',
  timeout: 'pickResultTimeout',
  helper: 'pickResultHelper',
  aborted: 'pickResultAborted',
}

const PickLedgerManager: React.FC = () => {
  const { t } = useTranslation('interaction')
  const navigate = useNavigate()
  const user = useAuthStore((s) => s.user)
  const [rows, setRows] = useState<PickLedgerRow[]>([])
  const [total, setTotal] = useState(0)
  const [byAct, setByAct] = useState<{ activity: string; c: number; ok: number; pending: number }[]>([])
  const [top, setTop] = useState<{ student_name: string; student_username: string; c: number }[]>([])
  const [loading, setLoading] = useState(true)
  const [activity, setActivity] = useState('')
  const [grade, setGrade] = useState('')
  const [cls, setCls] = useState('')
  const [grades, setGrades] = useState<string[]>([])
  const [classes, setClasses] = useState<string[]>([])
  const [from, setFrom] = useState('')
  const [to, setTo] = useState('')
  const [exporting, setExporting] = useState(false)
  const [roundLoading, setRoundLoading] = useState(false)
  const [aiOpen, setAiOpen] = useState(false)
  const [aiLoading, setAiLoading] = useState(false)
  const [aiReport, setAiReport] = useState('')
  const [aiReportId, setAiReportId] = useState<number | null>(null)
  const [aiSources, setAiSources] = useState<{ name: string; count?: number }[]>([])
  const [aiEmpty, setAiEmpty] = useState('')
  const [aiParams, setAiParams] = useState({ grade: '', cls: '', from: '', to: '' })

  const actLabel = (key: string) => (
    key === 'rollcall' ? t('pickActRollcall')
      : key === 'class_drill' ? t('pickActDrill')
        : key === 'class_ladder' ? t('pickActLadder') : key
  )
  const resLabel = (r: string) => (PICK_RESULT_KEYS[r] ? t(PICK_RESULT_KEYS[r]) : (r || t('pickResultUnmarked')))

  const load = useCallback(async () => {
    setLoading(true)
    try {
      const { data } = await apiClient.get('/api/rollcall/admin/pick-ledger', {
        params: {
          activity: activity || undefined,
          grade: grade || undefined,
          class: cls || undefined,
          start_date: from || undefined,
          end_date: to || undefined,
          limit: 200,
        },
      })
      setRows(data.records || [])
      setTotal(data.total || 0)
      setByAct(data.by_activity || [])
      setTop(data.top_students || [])
    } catch (err) {
      reportLoadError(err, { key: 'RollcallManagePage.pickLedger' })
      setRows([])
    } finally {
      setLoading(false)
    }
  }, [activity, grade, cls, from, to])

  useEffect(() => { load() }, [load])

  useEffect(() => {
    apiClient.get('/api/rollcall/grades')
      .then(({ data }) => setGrades((Array.isArray(data) ? data : []).map(String)))
      .catch(() => setGrades([]))
  }, [])

  useEffect(() => {
    if (!grade) { setClasses([]); return }
    apiClient.get('/api/rollcall/classes', { params: { grade } })
      .then(({ data }) => setClasses((Array.isArray(data) ? data : [])
        .map((x: any) => (typeof x === 'string' ? x : (x?.name || x?.display_name || '')))
        .filter(Boolean)))
      .catch(() => setClasses([]))
  }, [grade])

  // 列表与导出共用一套筛选参数：所见即所得，导出的是"我看到的那批"
  const filterParams = () => ({
    activity: activity || undefined,
    grade: grade || undefined,
    class: cls || undefined,
    start_date: from || undefined,
    end_date: to || undefined,
  })

  const exportLedger = async () => {
    setExporting(true)
    try {
      const resp = await apiClient.get('/api/export/pick-ledger', {
        params: filterParams(), responseType: 'arraybuffer',
      })
      const disp = String(resp.headers['content-disposition'] || '')
      const m = disp.match(/filename\*=(?:UTF-8'')?([^;\s]+)/i)
      const name = m ? decodeURIComponent(m[1]) : 'pick_ledger.xlsx'
      const blob = new Blob([resp.data], {
        type: 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
      })
      downloadBlob(blob, name)
    } catch (err: any) {
      // 404 = 这批筛选没有记录；400 = 超上限，后端给的原因要原样说清楚
      const detail = err?.response?.data
      const text = detail instanceof ArrayBuffer
        ? new TextDecoder().decode(detail)
        : String(detail?.detail || detail || '')
      message.error(err?.response?.status === 404 ? t('pickLedgerEmpty')
        : (text ? t('pickLedgerExportBlocked', { reason: text }) : t('pickLedgerExportFailed')))
    } finally {
      setExporting(false)
    }
  }

  const nextRound = async () => {
    if (!grade || !cls) { message.warning(t('pickRoundNeedClass')); return }
    setRoundLoading(true)
    try {
      const { data } = await apiClient.post('/api/rollcall/admin/pick-round/next', { grade, class: cls })
      message.success(t('pickRoundDone', { round: data.round_no }))
      load()
    } catch (err: any) {
      message.error(String(err?.response?.data?.detail || t('pickRoundFailed')))
    } finally {
      setRoundLoading(false)
    }
  }

  const openAiReport = async (refresh = false) => {
    if (!grade || !cls) { message.warning(t('aiReportNeedScope')); return }
    const pad = (n: number) => String(n).padStart(2, '0')
    const fmt = (d: Date) => `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`
    const end = to || fmt(new Date())
    const start = from || fmt(new Date(Date.now() - 6 * 86400000))
    setAiParams({ grade, cls, from: start, to: end })
    setAiOpen(true)
    setAiLoading(true)
    setAiReport('')
    setAiReportId(null)
    setAiSources([])
    setAiEmpty('')
    try {
      const { data } = await apiClient.get('/api/rollcall/ai/participation-report', {
        params: { grade, class: cls, from: start, to: end, refresh: refresh ? 1 : 0 },
        timeout: 120000,
      })
      if (data.empty) {
        setAiEmpty(String(data.message || t('aiReportEmpty')))
        return
      }
      if (data.cached) {
        setAiReport(String(data.report || ''))
        setAiReportId(Number(data.report_id) || null)
        setAiSources(Array.isArray(data.sources) ? data.sources : [])
        return
      }
      const state = await pollAiTaskWithProgress(data.task_id, undefined, 180000)
      const result: any = state.result || {}
      if (result.error) {
        setAiEmpty(String(result.error))
        return
      }
      setAiReport(String(result.result || ''))
      setAiReportId(Number(result.report_id) || null)
      setAiSources(Array.isArray(data.sources) ? data.sources : [])
    } catch (e: any) {
      if (e?.aiTaskTimeout) message.warning(t('aiReportStillRunning'))
      else message.error(String(e?.response?.data?.detail || e?.message || t('aiReportFailed')))
      setAiEmpty(t('aiReportFailed'))
    } finally {
      setAiLoading(false)
    }
  }

  const aiExportUrl = aiReportId != null && aiParams.grade && aiParams.cls
    ? `/api/rollcall/ai/participation-report/export?grade=${encodeURIComponent(aiParams.grade)}`
      + `&class=${encodeURIComponent(aiParams.cls)}&from=${aiParams.from}&to=${aiParams.to}`
      + `&report_id=${aiReportId}`
    : undefined

  const columns = [
    { title: t('pickColTime'), dataIndex: 'created_at', key: 'created_at', width: 150,
      render: (v: string) => <span style={{ fontSize: 12 }}>{v ? v.slice(0, 16) : '-'}</span> },
    { title: t('pickColActivity'), dataIndex: 'activity', key: 'activity', width: 96,
      render: (a: string) => <Tag color={a === 'rollcall' ? 'blue' : a === 'class_drill' ? 'green' : 'purple'}>{actLabel(a)}</Tag> },
    { title: t('pickColStudent'), dataIndex: 'student_name', key: 'student_name', width: 120,
      render: (n: string, r: PickLedgerRow) => (
        <Space size={4}>
          <span>{n}</span>
          {r.student_username ? <Text type="secondary" style={{ fontSize: 12 }}>{r.student_username}</Text> : null}
        </Space>
      ) },
    { title: t('pickColClass'), key: 'class', width: 150,
      render: (_: unknown, r: PickLedgerRow) => `${r.grade} · ${r.class_name}` },
    { title: t('pickColRound'), dataIndex: 'round_no', key: 'round_no', width: 72,
      render: (v: number) => v ? `#${v}` : '-' },
    { title: t('pickColResult'), dataIndex: 'result', key: 'result', width: 110,
      render: (v: string) => (
        <Tag color={v === 'correct' || v === 'win' ? 'green' : v === 'pending' ? 'default'
          : v === 'helper' ? 'cyan' : v === 'skip' ? 'gold' : 'red'}>{resLabel(v)}</Tag>
      ) },
    { title: t('pickColPoints'), dataIndex: 'points', key: 'points', width: 72,
      render: (v: number) => v ? <Text strong>+{v}</Text> : '-' },
    { title: t('pickColDetail'), key: 'detail', width: 120,
      render: (_: unknown, r: PickLedgerRow) => {
        const kind = r.ref_table === 'class_drill_records' ? t('pickRefDrill')
          : r.ref_table === 'class_ladder_runs' ? t('pickRefLadder')
            : r.ref_table === 'rollcall_history' ? t('pickActRollcall') : ''
        return (
          <Space size={4}>
            {r.ref_id ? (r.ref_table === 'class_ladder_runs'
              // 课堂闯关：点这枚标签直达「活动记录」那一场的逐关明细（?run_id= 由记录页定位场次）
              ? <Tooltip title={t('pickRefLadderTip')}><Button type="link" size="small" style={{ padding: 0, height: 'auto' }}
                  onClick={() => navigate(`/class-ladder?run_id=${r.ref_id}`)}>{`${kind} #${r.ref_id}`}</Button></Tooltip>
              : <Tag>{`${kind} #${r.ref_id}`}</Tag>) : <Text type="secondary">-</Text>}
            {r.note ? <Text type="secondary" style={{ fontSize: 12 }}>{r.note}</Text> : null}
          </Space>
        )
      } },
    { title: t('pickColTeacher'), dataIndex: 'teacher_username', key: 'teacher_username', width: 100,
      render: (v: string) => v || '-' },
  ]

  return (
    <Space orientation="vertical" size={12} style={{ width: '100%' }}>
      <Text type="secondary" style={{ fontSize: 13 }}>
        {t('pickLedgerHint')}{user?.role !== 'admin' ? ` ${t('pickLedgerTeacherTip')}` : ''}
      </Text>
      <Card size="small" style={{ borderRadius: 8 }}>
        <Space wrap size={8}>
          <Select allowClear placeholder={t('pickColActivity')} style={{ width: 130 }} value={activity || undefined}
            onChange={(v) => { setActivity(v || ''); setCls('') }}
            options={[
              { value: 'rollcall', label: t('pickActRollcall') },
              { value: 'class_drill', label: t('pickActDrill') },
              { value: 'class_ladder', label: t('pickActLadder') },
            ]} />
          <Select allowClear showSearch placeholder={t('grade')} style={{ width: 130 }} value={grade || undefined}
            onChange={(v) => { setGrade(v || ''); setCls('') }}
            options={grades.map(g => ({ label: g, value: g }))} />
          <Select allowClear placeholder={t('classLabel')} style={{ width: 140 }} value={cls || undefined}
            onChange={(v) => setCls(v || '')} disabled={!grade}
            options={classes.map(c => ({ label: c, value: c }))} />
          <DatePicker.RangePicker onChange={(_, strings) => { setFrom(strings?.[0] || ''); setTo(strings?.[1] || '') }} />
          <Button icon={<ReloadOutlined />} onClick={load} loading={loading}>{t('pickLedgerRefresh')}</Button>
          <Button icon={<DownloadOutlined />} onClick={exportLedger} loading={exporting}>{t('pickLedgerExport')}</Button>
          <Button icon={<RobotOutlined />} onClick={() => openAiReport(false)}>{t('aiReportBtn')}</Button>
          <Tooltip title={t('pickRoundTip')}>
            <Button icon={<RollbackOutlined />} disabled={!grade || !cls} loading={roundLoading} onClick={nextRound}>
              {t('pickRoundNext')}
            </Button>
          </Tooltip>
          <Text type="secondary" style={{ fontSize: 13 }}>{t('pickLedgerTotal', { count: total })}</Text>
        </Space>
      </Card>

      {(byAct.length > 0 || top.length > 0) && (
        <Row gutter={12}>
          <Col xs={24} md={12}>
            <Card size="small" title={t('pickLedgerByActivity')} style={{ borderRadius: 8 }}>
              <Space wrap size={12}>
                {byAct.map(a => (
                  <Text key={a.activity} style={{ fontSize: 13 }}>
                    {actLabel(a.activity)}：{a.c}
                    {a.pending ? <Text type="secondary">（{t('pickLedgerPending', { count: a.pending })}）</Text> : null}
                  </Text>
                ))}
              </Space>
            </Card>
          </Col>
          <Col xs={24} md={12}>
            <Card size="small" title={t('pickLedgerTop')} style={{ borderRadius: 8 }}>
              <Space wrap size={8}>
                {top.length === 0 ? <Text type="secondary">-</Text> : top.map(x => (
                  <Tag key={`${x.student_name}-${x.student_username}`}>{x.student_name} ×{x.c}</Tag>
                ))}
              </Space>
            </Card>
          </Col>
        </Row>
      )}

      <Table
        rowKey="id"
        size="small"
        loading={loading}
        dataSource={rows}
        columns={columns}
        scroll={{ x: 1120 }}
        pagination={{ pageSize: 20, showSizeChanger: true }}
        locale={{ emptyText: <Empty description={t('pickLedgerEmpty')} /> }}
      />

      <AiReportModal
        open={aiOpen}
        onClose={() => setAiOpen(false)}
        title={t('aiReportTitle', { cls: aiParams.cls || `${grade}${cls}` })}
        subtitle={aiParams.from && aiParams.to ? `${aiParams.from} ~ ${aiParams.to}` : undefined}
        loading={aiLoading}
        loadingText={t('aiReportGenerating')}
        emptyText={aiEmpty || t('aiReportEmpty')}
        content={aiReport}
        sources={aiSources}
        exportUrl={aiExportUrl}
        exportFilename={`课堂参与周报_${aiParams.cls || cls}_${aiParams.from}_${aiParams.to}.docx`}
        onRegenerate={() => openAiReport(true)}
      />
    </Space>
  )
}

const thStyle: React.CSSProperties = {
  padding: '8px 12px', textAlign: 'left', borderBottom: '1px solid var(--border-color)',
  fontWeight: 600, fontSize: 13,
}
const tdStyle: React.CSSProperties = {
  padding: '6px 12px', borderBottom: '1px solid var(--border-color)', fontSize: 13,
}

export default RollcallManagePage
