/** 学生端首页看板：同一批区块按「今日聚焦 / 学情驾驶舱」两种顺序编排 */
import React, { useCallback, useEffect, useMemo, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { useTranslation } from 'react-i18next'
import { Button, Col, Empty, Row } from 'antd'
import {
  BookOutlined, CheckCircleOutlined, FireOutlined, RiseOutlined,
} from '@ant-design/icons'
import { computeTodayDone, computeTodayMust, computeWeeklyDone } from './encourage'
import { getTaskTodo, type TaskTodoResponse } from '../../api/taskTodo'
import { useAuthStore } from '../../stores/authStore'
import { useCompanionStore } from '../../stores/companionStore'
import { useDashboardData } from './useDashboardData'
import { useAutoRefresh } from './useAutoRefresh'
import { useNow } from './useNow'
import RefreshHint from './RefreshHint'
import WelcomeBanner from './WelcomeBanner'
import TodoFocusCard from './TodoFocusCard'
import LessonEntryCard from '../../components/LessonEntryCard'
import TrendCard from './TrendCard'
import AbilityRadarCard from './AbilityRadarCard'
import ExamScoresCard from './ExamScoresCard'
import GrowthCard from './GrowthCard'
import CompanionCard from './CompanionCard'
import AnnouncementsCard from './AnnouncementsCard'
import QuickActionsCard from './QuickActionsCard'
import ActivityTimelineCard from './ActivityTimelineCard'
import PendingExamsCard from './PendingExamsCard'
import DailyQuoteCard from './DailyQuoteCard'
import { reportLoadError } from '../../utils/loadError'
import DashboardSkeleton from './DashboardSkeleton'
import { useChartTheme } from './chartTheme'
import StatCard from './StatCard'
import LayoutPicker from './LayoutPicker'
import { useDashboardLayout } from './useDashboardLayout'
import { STUDENT_LAYOUTS, STUDENT_SECTION_ORDER, type StudentSectionKey } from './layoutConfig'
import './dashboard.css'

const StudentDashboard: React.FC = () => {
  const navigate = useNavigate()
  const { t } = useTranslation('dashboard')
  const ct = useChartTheme()
  const username = useAuthStore((s) => s.user?.username)
  const { summary, activities, announcements, loading, activityLoading, activityError, fetchActivities, refresh, refreshing, updatedAt } = useDashboardData()
  const [todo, setTodo] = useState<TaskTodoResponse | null>(null)
  const [todoLoading, setTodoLoading] = useState(true)

  const { layout, mode, period, choose, resetAuto, setPeriod } = useDashboardLayout({
    role: 'student',
    username,
    options: STUDENT_LAYOUTS,
    defaultId: 'focus',
    autoByDefault: true,
  })
  const fetchTodo = useCallback(() => {
    getTaskTodo().then((d) => {
      setTodo(d)
      setTodoLoading(false)
    }).catch((err) => {
      reportLoadError(err, { key: 'dashboard.StudentTodo' })
      setTodoLoading(false)
    })
  }, [])

  useEffect(() => {
    fetchTodo()
    // 学伴初始化（问候推送 + 留言列表）
    const companionStore = useCompanionStore.getState()
    companionStore.checkMorningPush()
    companionStore.loadPushes()
  }, [fetchTodo])
  useAutoRefresh(fetchTodo)

  // 逾期/紧急随时间走动（原来在数据回调里算一次，长开页面冻结）
  const now = useNow()
  /** 降噪口径（与任务清单一致）：今天要做 N / 本周完成 X / 今日完成 X */
  const todayMust = useMemo(() => (todo ? computeTodayMust(todo.items, now) : 0), [todo, now])
  const weekly = useMemo(() => computeWeeklyDone(todo, now), [todo, now])
  const todayDone = useMemo(() => computeTodayDone(todo, now), [todo, now])

  if (loading) return <DashboardSkeleton isStudent layout={layout} />
  if (!summary) return (
    <Empty description={t('loadFailed')}>
      <Button type="primary" onClick={refresh}>{t('retry')}</Button>
    </Empty>
  )

  const todoTotal = todo ? Object.values(todo.counts ?? {}).reduce((a, b) => a + b, 0) : 0

  /** 四张数字卡：A 版式 2×2，B 版式一行四个。 */
  const stats = (span: { xs?: number; md?: number; lg?: number; xl?: number }) => (
    <>
      <StatCard
        span={span}
        title={t('statsS2.todayDone')} value={todayDone} zeroText={t('statsS2.todayDoneZero')}
        color={ct.primary} icon={<CheckCircleOutlined />} onGo={() => navigate('/task-todo?tab=done')}
      />
      <StatCard
        span={span}
        title={t('statsS2.weekDone')} value={weekly.thisWeek} zeroText={t('statsS2.weekDoneZero')}
        parts={[weekly.deltaVsLastWeek > 0 && t('statsS2.weekVs', { n: weekly.deltaVsLastWeek })]}
        color={ct.success} icon={<RiseOutlined />} onGo={() => navigate('/task-todo')}
      />
      <StatCard
        span={span}
        title={t('statsS2.streak')} value={summary.streak_days ?? 0} zeroText={t('statsS2.streakZero')}
        parts={[(summary.streak_days ?? 0) > 0 && t('statsS2.streakDayUnit')]}
        color={ct.warning} icon={<FireOutlined />} onGo={() => navigate('/task-todo?simple=1')}
      />
      {/* 称号已由横幅 + 成长卡承载，这里换成可行动的错题数，避免同一称号出现三次 */}
      <StatCard
        span={span}
        title={t('statsS2.wrongPending')} value={summary.wrong_book_pending ?? 0}
        zeroText={t('statsS2.wrongPendingZero')}
        parts={[(summary.wrong_book_pending ?? 0) > 0 && t('statsS2.wrongPendingUnit')]}
        color={ct.danger} icon={<BookOutlined />} onGo={() => navigate('/wrong-book')}
      />
    </>
  )

  const focusTop = (
    <>
      <LessonEntryCard />
      <TodoFocusCard loading={todoLoading} todayMust={todayMust} />
      <Row gutter={[16, 16]} className="dash-stagger" style={{ marginTop: 16, marginBottom: 16 }}>
        {stats({ xs: 12, md: 12, lg: 6, xl: 6 })}
      </Row>
    </>
  )

  const actionStrip = (
    <Row gutter={[16, 16]} align="stretch" className="dash-stagger dash-action-strip" style={{ marginBottom: 16 }}>
      <Col xs={24} lg={14}><LessonEntryCard /></Col>
      <Col xs={24} lg={10}><TodoFocusCard loading={todoLoading} todayMust={todayMust} /></Col>
    </Row>
  )

  const kpiStrip = (
    <Row gutter={[16, 16]} className="dash-stagger" style={{ marginBottom: 16 }}>
      {stats({ xs: 12, md: 12, lg: 6 })}
    </Row>
  )

  const charts = (
    <div style={{ marginBottom: 16 }}>
      <div className="dash-section-title">📊 {t('sections.learningData')}</div>
      <Row gutter={[16, 16]} className="dash-stagger">
        <Col xs={24} lg={8} xl={10}><TrendCard /></Col>
        <Col xs={24} md={12} lg={8} xl={6}><AbilityRadarCard summary={summary} /></Col>
        <Col xs={24} md={12} lg={8} xl={8}><ExamScoresCard summary={summary} /></Col>
      </Row>
    </div>
  )

  /** 主列 + 侧栏：待考单独占一行；左列放公告/快捷入口/每日一句，右列放成长/学伴；
   *  动态时间线独占一行。这样左右两列高度接近，不会在快捷导航下方留一大段空白。 */
  const mainFeed = (
    <>
      <PendingExamsCard summary={summary} />
      <Row gutter={[16, 16]}>
        <Col xs={24} lg={16}>
          <AnnouncementsCard announcements={announcements} />
          <QuickActionsCard isStudent isAdmin={false} />
          <DailyQuoteCard />
        </Col>
        <Col xs={24} lg={8}>
          <div className="dash-side-stack">
            <GrowthCard summary={summary} />
            <CompanionCard />
          </div>
        </Col>
      </Row>
      <div style={{ marginTop: 16 }}>
        <ActivityTimelineCard activities={activities} loading={activityLoading} error={activityError} onRefresh={fetchActivities} />
      </div>
    </>
  )

  const sections: Record<StudentSectionKey, React.ReactNode> = {
    focusTop, actionStrip, kpiStrip, charts, mainFeed,
  }
  const order = STUDENT_SECTION_ORDER[layout] ?? STUDENT_SECTION_ORDER.focus

  return (
    <div className="dash-page">
      <WelcomeBanner summary={summary} todoTotal={todoTotal} isStudent isTeacher={false} isAdmin={false} compact={layout !== 'focus'} />
      <RefreshHint
        updatedAt={updatedAt}
        refreshing={refreshing}
        onRefresh={refresh}
        extra={(
          <LayoutPicker
            options={STUDENT_LAYOUTS}
            value={layout}
            mode={mode}
            period={period}
            onChoose={choose}
            onResetAuto={resetAuto}
            onPeriodChange={setPeriod}
          />
        )}
      />

      {order.map((key) => <React.Fragment key={key}>{sections[key]}</React.Fragment>)}
    </div>
  )
}

export default StudentDashboard
