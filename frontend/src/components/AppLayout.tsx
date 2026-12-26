import React, { useState, useEffect, useMemo } from 'react'
import { Layout, Menu, Dropdown, Avatar, Space, Typography, Drawer } from 'antd'
import {
  HomeOutlined,
  MessageOutlined,
  TrophyOutlined,
  InfoCircleOutlined,
  UserOutlined,
  LogoutOutlined,
  TeamOutlined,
  FileOutlined,
  FolderOutlined,
  SettingOutlined,
  CheckCircleOutlined,
  DatabaseOutlined,
  AuditOutlined,
  MenuFoldOutlined,
  MenuUnfoldOutlined,
  FileAddOutlined,
  FileTextOutlined,
  BellOutlined,
  BarChartOutlined,
  ThunderboltOutlined,
  BookOutlined,
  StarOutlined,
  RobotOutlined,
  EditOutlined,
  SafetyCertificateOutlined,
  PictureOutlined,
  GlobalOutlined,
  CrownOutlined,
  RiseOutlined,
  DownloadOutlined,
  QuestionCircleOutlined,
  ReadOutlined,
  CompassOutlined,
  EyeOutlined,
} from '@ant-design/icons'
import { Outlet, useNavigate, useLocation } from 'react-router-dom'
import { useTranslation } from 'react-i18next'
import { useAuthStore } from '../stores/authStore'
import { fetchPluginNav } from '../api/plugins'
import apiClient from '../api/client'
import NotificationBell from './NotificationBell'
import TitleCelebration from './TitleCelebration'
import ThemeSwitcher from './ThemeSwitcher'
import LanguageSwitcher from './LanguageSwitcher'
import SecuritySetupModal from './SecuritySetupModal'
import { startPoller, stopPoller } from '../utils/poller'
import { loadQuestionTypes } from '../constants/questionTypes'
import { loadResourceKinds } from '../constants/resourceKinds'
import { useIsMobile } from '../hooks/useIsMobile'
import { isMobileAllowedPath } from '../constants/mobileNav'
import MobileTabBar from './MobileTabBar'
import DesktopOnlyGuide from './DesktopOnlyGuide'
import GuideDock from './guide/GuideDock'

const { Header, Sider, Content } = Layout

/** 自管滚动、需要铺满内容高的页面：聊天工作区、分组讨论房间 */
const FULL_HEIGHT_PREFIXES = ['/chat', '/discussion-room']
/**
 * 窄屏专注模式：画布工作台（/explore/:canvasId，注意带斜杠——列表页 /explore 不在此列）。
 * 这里要的是「一屏都是画布」：底部 TabBar 与预留的 72px 让位，返回走页面自己的左上角箭头。
 */
const FOCUS_PREFIXES = ['/explore/']

// 教师/管理员菜单项类型：分组（有子项）或平级条目
type TeacherMenuItem = {
  type: 'group';
  icon: React.ReactNode; label: string; key: string;
  children: { key: string; icon: React.ReactNode; label: string; adminOnly?: boolean; adminOrTeacherOnly?: boolean }[];
} | {
  type: 'item';
  key: string; icon: React.ReactNode; label: string;
}

/** 构建学生菜单（基于当前翻译） */
function buildStudentMenu(t: (k: string) => string) {
  const g = (key: string) => t(key)
  const m: { icon: React.ReactNode; label: string; key: string; children: { key: string; icon: React.ReactNode; label: string }[] }[] = [
    { icon: <HomeOutlined />, label: g('overview'), key: 'overview', children: [
      { key: '/dashboard', icon: <HomeOutlined />, label: g('dashboard') },
      { key: '/lesson-list', icon: <ReadOutlined />, label: g('lessonList') },
      { key: '/task-todo', icon: <CheckCircleOutlined />, label: g('taskTodo') },
    ]},
    { icon: <BookOutlined />, label: g('learnCenter'), key: 'learn', children: [
      { key: '/curriculum', icon: <BookOutlined />, label: g('curriculum') },
      { key: '/chat', icon: <MessageOutlined />, label: g('knowledgeQA') },
      { key: '/wrong-book', icon: <BookOutlined />, label: g('wrongBook') },
      { key: '/shared-center', icon: <FileOutlined />, label: g('sharedCenter') },
    ]},
    { icon: <StarOutlined />, label: g('explore'), key: 'explore', children: [
      { key: '/daily-discovery', icon: <StarOutlined />, label: g('dailyDiscovery') },
      { key: '/news-hub', icon: <GlobalOutlined />, label: g('newsHub') },
      { key: '/explore', icon: <EditOutlined />, label: g('exploreCanvas') },
      { key: '/quest', icon: <ThunderboltOutlined />, label: g('questChallenge') },
    ]},
    { icon: <FileAddOutlined />, label: g('examPractice'), key: 'exam-practice', children: [
      { key: '/exam', icon: <FileAddOutlined />, label: g('examCenter') },
      { key: '/tasks', icon: <CheckCircleOutlined />, label: g('taskCenter') },
      { key: '/practice', icon: <ThunderboltOutlined />, label: g('syncPractice') },
    ]},
    { icon: <FileAddOutlined />, label: g('coding'), key: 'coding', children: [
      { key: '/code-practice', icon: <FileAddOutlined />, label: g('codePractice') },
    ]},
    { icon: <ThunderboltOutlined />, label: g('interactive'), key: 'interactive', children: [
      { key: '/interaction', icon: <ThunderboltOutlined />, label: g('classQuiz') },
      { key: '/quick-poll', icon: <BarChartOutlined />, label: g('classPoll') },
      { key: '/quick-quiz', icon: <ThunderboltOutlined />, label: g('quickQuiz') },
      { key: '/discussion', icon: <TeamOutlined />, label: g('discussion') },
      { key: '/whiteboard', icon: <EditOutlined />, label: g('whiteboard') },
      { key: '/student-questions', icon: <MessageOutlined />, label: g('studentQuestions') },
      { key: '/class-live', icon: <EyeOutlined />, label: g('classLive') },
    ]},
    { icon: <TrophyOutlined />, label: g('growth'), key: 'growth', children: [
      { key: '/score', icon: <StarOutlined />, label: g('score') },
      { key: '/showcase', icon: <CrownOutlined />, label: g('showcase') },
      { key: '/portfolio', icon: <UserOutlined />, label: g('portfolio') },
      { key: '/portrait', icon: <PictureOutlined />, label: g('weeklyPortrait') },
    ]},
    { icon: <SettingOutlined />, label: g('system'), key: 'sys', children: [
      { key: '/user-mgmt', icon: <TeamOutlined />, label: g('changePassword') },
      { key: '/announcements', icon: <BellOutlined />, label: g('announcements') },
      { key: '/notifications', icon: <BellOutlined />, label: g('notifications') },
      { key: '/about', icon: <InfoCircleOutlined />, label: g('about') },
    ]},
  ]
  return m
}

/** 构建教师/管理员菜单（基于当前翻译） */
/** 主开关关闭 → 对应分区导航整体移除（含空组折叠） */
function applyPluginNav(items: any[], nav: { openmaic: boolean }): any[] {
  const hide = new Set<string>()
  if (!nav.openmaic) hide.add('/openmaic')
  if (hide.size === 0) return items
  return items
    .map((g: any) => (g && g.children
      ? { ...g, children: g.children.filter((c: any) => !hide.has(c.key)) }
      : g))
    .filter((g: any) => g && (!g.children || g.children.length > 0))
}

function buildTeacherMenu(t: (k: string) => string) {
  const g = (key: string) => t(key)
  const m: TeacherMenuItem[] = [
    { type: 'group', icon: <HomeOutlined />, label: g('overview'), key: 'overview', children: [
      { key: '/dashboard', icon: <HomeOutlined />, label: g('dashboard') },
      { key: '/briefing', icon: <FileTextOutlined />, label: g('briefing') },
    ]},
    { type: 'group', icon: <BookOutlined />, label: g('teacherMenu.teachingManagement'), key: 'teach', children: [
      { key: '/curriculum', icon: <BookOutlined />, label: g('curriculumManage') },
      { key: '/chat', icon: <MessageOutlined />, label: g('knowledgeQA') },
      { key: '/practice', icon: <ThunderboltOutlined />, label: g('syncPractice') },
      { key: '/question-bank', icon: <DatabaseOutlined />, label: g('questionBank') },
      { key: '/exam', icon: <FileAddOutlined />, label: g('examPublish') },
      { key: '/wrong-book', icon: <BookOutlined />, label: g('wrongBookManage') },
      { key: '/explore', icon: <EditOutlined />, label: g('exploreCanvas') },
      { key: '/shared-center', icon: <FolderOutlined />, label: g('resourceCenter'), adminOrTeacherOnly: true },
      { key: '/knowledge-base', icon: <DatabaseOutlined />, label: g('knowledgeBase'), adminOrTeacherOnly: true },
      { key: '/openmaic', icon: <RobotOutlined />, label: g('openmaicClassroom'), adminOrTeacherOnly: true },
    ]},
    { type: 'group', icon: <FileAddOutlined />, label: g('coding'), key: 'coding', children: [
      { key: '/code-practice', icon: <FileAddOutlined />, label: g('codePractice') },
    ]},
    { type: 'group', icon: <ThunderboltOutlined />, label: g('classroomActivities'), key: 'classroom', children: [
      { key: '/lesson-admin', icon: <ReadOutlined />, label: g('lessonAdmin') },
      { key: '/interaction', icon: <ThunderboltOutlined />, label: g('classQuiz') },
      { key: '/quick-poll', icon: <BarChartOutlined />, label: g('classPoll') },
      { key: '/quick-quiz', icon: <ThunderboltOutlined />, label: g('quickQuiz') },
      { key: '/discussion', icon: <TeamOutlined />, label: g('discussion') },
      { key: '/whiteboard', icon: <EditOutlined />, label: g('whiteboard') },
      { key: '/rollcall', icon: <AuditOutlined />, label: g('rollcallManage') },
      { key: '/class-question', icon: <QuestionCircleOutlined />, label: g('classQuestion') },
      { key: '/class-ladder', icon: <RiseOutlined />, label: g('classLadder') },
      { key: '/student-questions', icon: <MessageOutlined />, label: g('questionManage') },
      { key: '/tasks', icon: <CheckCircleOutlined />, label: g('taskManage') },
      { key: '/quest-records', icon: <TrophyOutlined />, label: g('questManage'), adminOrTeacherOnly: true },
    ]},
    { type: 'group', icon: <BarChartOutlined />, label: g('learningAnalytics'), key: 'analytics', children: [
      { key: '/analytics', icon: <BarChartOutlined />, label: g('analytics') },
      { key: '/reviews', icon: <FileTextOutlined />, label: g('myReviews') },
      { key: '/class-summary', icon: <RobotOutlined />, label: g('classSummary') },
      { key: '/activity-monitor', icon: <BarChartOutlined />, label: g('activityMonitor') },
      { key: '/summary-export', icon: <DownloadOutlined />, label: g('summaryExport') },
      { key: '/score', icon: <TrophyOutlined />, label: g('scoreManage') },
      { key: '/showcase', icon: <CrownOutlined />, label: g('showcase') },
      { key: '/portrait', icon: <PictureOutlined />, label: g('weeklyPortrait') },
    ]},
    { type: 'group', icon: <SettingOutlined />, label: g('systemManagement'), key: 'admin', children: [
      { key: '/user-mgmt', icon: <TeamOutlined />, label: g('userManagement') },
      { key: '/announcements', icon: <BellOutlined />, label: g('announcementsManage') },
      { key: '/daily-discovery-admin', icon: <StarOutlined />, label: g('dailyDiscoveryAdmin'), adminOrTeacherOnly: true },
      { key: '/news-admin', icon: <GlobalOutlined />, label: g('newsAdmin'), adminOrTeacherOnly: true },
      { key: '/system-config', icon: <SettingOutlined />, label: g('systemConfig'), adminOnly: true },
      { key: '/notifications', icon: <BellOutlined />, label: g('notifications') },
      { key: '/about', icon: <InfoCircleOutlined />, label: g('about') },
    ]},
  ]
  return m
}

const AppLayout: React.FC = () => {
  const { t } = useTranslation('menu')
  const navigate = useNavigate()
  const location = useLocation()
  // 聊天工作区：自己管滚动、铺满内容高（内容区不能再滚，否则刷新后顶栏被顶出视野）
  const fullHeightPage = FULL_HEIGHT_PREFIXES.some((p) => location.pathname.startsWith(p))
  const { user, onlineCount, logout, fetchOnlineCount, isLoggedIn } = useAuthStore()
  const [collapsed, setCollapsed] = React.useState(false)
  // 移动端地基：仅 <768px 生效，桌面/Electron(>=1024px) 恒走原分支
  const isMobile = useIsMobile()
  // 专注模式只在窄屏生效：桌面 /explore/23 的版式一点不动
  const focusMode = isMobile && FOCUS_PREFIXES.some((p) => location.pathname.startsWith(p))
  const [mobileMenuOpen, setMobileMenuOpen] = React.useState(false)
  const [openKeys, setOpenKeys] = useState<string[]>(() => {
    try {
      const saved = localStorage.getItem('smartkb_menu_openkeys')
      return saved ? JSON.parse(saved) : []
    } catch { return [] }
  })
  const [orgName, setOrgName] = useState('')

  // 基于翻译构建菜单
  const studentMenuGroups = useMemo(() => buildStudentMenu(t), [t])
  const teacherMenuItems = useMemo(() => buildTeacherMenu(t), [t])

  // 根据角色构建菜单项（分组分类）
  const isStudent = user?.role === 'student'
  const isTeacher = user?.role === 'teacher'
  const isAdmin = user?.role === 'admin'

  // 目录（题型/资源内容类型）需登录：进入鉴权布局后再加载，
  // 避免启动时在登录页打两条 401，也避免 SPA 登录不刷新导致目录停留兜底值
  useEffect(() => {
    loadQuestionTypes()
    loadResourceKinds()
  }, [])

  // 获取单位名称
  useEffect(() => {
    apiClient.get('/api/config/public').then(({ data }) => {
      if (data.ORG_NAME) setOrgName(data.ORG_NAME)
    }).catch(() => {})
  }, [])

  // 根据用户角色过滤菜单项并转为 Ant Design Menu 格式
  const [pluginNav, setPluginNav] = useState<{ openmaic: boolean }>({ openmaic: false })
  useEffect(() => {
    let dead = false
    fetchPluginNav().then(v => { if (!dead) setPluginNav(v) })
    return () => { dead = true }
  }, [])

  const buildMenuItems = () => {
    const raw: (TeacherMenuItem | typeof studentMenuGroups[number])[] = isStudent ? studentMenuGroups : teacherMenuItems
    return raw.map((item) => {
      // 平级条目（TeacherMenuItem type='item'）
      if ('type' in item && item.type === 'item') {
        return { key: item.key, icon: item.icon, label: item.label }
      }
      // 分组条目
      const group = item as { key: string; label: string; icon: React.ReactNode; children: Array<Record<string, unknown>> }
      const children = (group.children as Array<{ key: string; icon: React.ReactNode; label: string; adminOnly?: boolean; adminOrTeacherOnly?: boolean }>)
        .filter((child) => {
          if (child.adminOnly) return isAdmin
          if (child.adminOrTeacherOnly) return isAdmin || isTeacher
          return true
        })
        .map((child) => ({
          key: child.key,
          icon: child.icon,
          label: child.label,
        }))
      return { key: group.key, label: group.label, icon: group.icon, children }
    })
  }

  // ── 移动端抽屉菜单：仅白名单内路由（组内叶子过滤 + 丢空组） ──
  const buildMobileMenuItems = () =>
    buildMenuItems()
      .map((g) => {
        const group = g as unknown as { children?: Array<{ key: string }> }
        if (!group.children) return g
        return { ...g, children: group.children.filter((c) => isMobileAllowedPath(user?.role, c.key)) }
      })
      .filter((g) => {
        const group = g as unknown as { children?: unknown[] }
        return Array.isArray(group.children) ? group.children.length > 0 : true
      })

  // 记住展开状态到 localStorage
  useEffect(() => {
    localStorage.setItem('smartkb_menu_openkeys', JSON.stringify(openKeys))
  }, [openKeys])

  // 当前路径变化时，自动展开所在的分组
  useEffect(() => {
    const items: (TeacherMenuItem | typeof studentMenuGroups[number])[] = isStudent ? studentMenuGroups : teacherMenuItems
    for (const item of items) {
      if ('children' in item && item.children) {
        const group = item as { key: string; children: { key: string }[] }
        if (group.children.some(c => c.key === location.pathname)) {
          const timer = setTimeout(() => {
            setOpenKeys(prev => prev.includes(group.key) ? prev : [...prev, group.key])
          }, 0)
          return () => clearTimeout(timer)
        }
      }
    }
  }, [location.pathname, isStudent, studentMenuGroups, teacherMenuItems])

  // ── 代码练习页随机名言（仅在挂载时计算一次） ──
  // codeQuote 供 CodePracticePage 通过 context 或 props 获取
  // 当前暂未使用，保留以备后续扩展

  // ── 加载当前用户称号等级（用于顶栏头像） ──
  const [userTitleLevel, setUserTitleLevel] = useState(1)
  const [userTitleColor, setUserTitleColor] = useState('#1677ff')
  useEffect(() => {
    if (isLoggedIn) {
      apiClient.get('/api/rewards/my-title').then(({ data }) => {
        if (data?.main_title) {
          setUserTitleLevel(data.main_title.level || 1)
          const cMap: Record<string, string> = {
            lime: '#a0d911', green: '#52c41a', cyan: '#13c2c2',
            blue: '#1677ff', geekblue: '#2f54eb', purple: '#722ed1',
            magenta: '#eb2f96', gold: '#faad14', orange: '#fa8c16',
            volcano: '#fa541c', red: '#f5222d',
          }
          setUserTitleColor(cMap[data.main_title.color] || '#1677ff')
        }
      }).catch(() => {})
    }
  }, [isLoggedIn])

  // ── 等级头像 emoji 映射（与 PortfolioPage 保持一致） ──
  const getTitleEmoji = (level: number, role: string): string => {
    if (role === 'admin') return '⚜️'
    if (role === 'teacher') return '🎓'
    if (level <= 1) return '🪴'
    if (level <= 2) return '🌱'
    if (level <= 3) return '🌿'
    if (level <= 4) return '🌳'
    if (level <= 5) return '🎯'
    if (level <= 6) return '🔮'
    if (level <= 7) return '🚀'
    if (level <= 8) return '🌟'
    if (level <= 9) return '🌙'
    if (level <= 10) return '☀️'
    if (level <= 11) return '👑'
    return '💎'
  }
  const avatarEmoji = getTitleEmoji(userTitleLevel, user?.role || 'student')
  const avatarBg = isAdmin ? '#f5222d' : isTeacher ? '#722ed1' : userTitleColor

  React.useEffect(() => {
    // 在线人数是免鉴权接口，但仍收进全站轮询管理器：后台标签页不打扰服务器
    startPoller('online-count', fetchOnlineCount, 30000, { requireAuth: false })
    return () => stopPoller('online-count')
  }, [fetchOnlineCount])

  const [securitySetupOpen, setSecuritySetupOpen] = useState(false)

  const handleLogout = async () => {
    await logout()
    navigate('/login')
  }

  const userMenu = {
    items: [
      { key: 'info', label: `${user?.name || user?.username} (${user?.role})`, disabled: true },
      { type: 'divider' as const },
      { key: 'security', icon: <SafetyCertificateOutlined />, label: t('securitySettings') },
      { key: 'guide', icon: <CompassOutlined />, label: t('guide', { defaultValue: '小K' }) },
      { type: 'divider' as const },
      { key: 'logout', icon: <LogoutOutlined />, label: t('logout'), danger: true },
    ],
    onClick: ({ key }: { key: string }) => {
      if (key === 'logout') handleLogout()
      else if (key === 'security') setSecuritySetupOpen(true)
      else if (key === 'guide') window.dispatchEvent(new CustomEvent('smartkb:guide-open'))
    },
  }

  return (
    <Layout style={{ minHeight: '100vh' }}>
      {/* 称号升级/徽章解锁庆祝弹窗 */}
      <TitleCelebration />
      <Header
        style={{
          background: 'var(--bg-container)',
          ...(isMobile ? { padding: '0 12px', height: 48, lineHeight: '48px' } : { padding: '0 24px' }),
          display: 'flex',
          alignItems: 'center',
          justifyContent: 'space-between',
          borderBottom: '1px solid var(--border-color)',
          boxShadow: 'var(--header-shadow)',
          position: 'sticky',
          top: 0,
          zIndex: 100,
        }}
      >
        <Space>
          <Typography.Title level={4} style={{ margin: 0, color: 'var(--primary-color)', fontSize: isMobile ? 16 : undefined }}>
            🤖 SmartKBS
          </Typography.Title>
          {!isMobile && orgName && (
            <Typography.Text style={{ fontSize: 13, color: 'var(--text-tertiary)' }}>
              {orgName}
            </Typography.Text>
          )}
          {!isMobile && (
            <Typography.Text style={{ fontSize: 13, color: onlineCount > 0 ? 'var(--success-color)' : 'var(--text-tertiary)' }}>
              🟢 {t('onlineCount', { count: onlineCount })}
            </Typography.Text>
          )}
        </Space>

        <Space size={isMobile ? 10 : 16}>
          {!isMobile && <LanguageSwitcher />}
          {!isMobile && <ThemeSwitcher />}
          <NotificationBell />
          <Dropdown menu={userMenu} placement="bottomRight">
            <Space style={{ cursor: 'pointer' }}>
              <Avatar style={{ backgroundColor: avatarBg, verticalAlign: 'middle', fontSize: 18, lineHeight: '40px' }}>
                {avatarEmoji}
              </Avatar>
              {!isMobile && <span>{user?.name || user?.username}</span>}
            </Space>
          </Dropdown>
        </Space>
      </Header>

      <Layout
        style={
          isMobile
            // 窄屏两侧各留 8（内容区再给 8，合计 16），比原来 8+12=20 多回 8px 正文宽；
            // 底部 72 = TabBar 56 + 8 呼吸；专注模式（画布）不留底部，整块给画布。
            ? focusMode
              ? { height: 'calc(100dvh - 48px)', padding: 0, background: 'var(--bg-layout)' }
              : { height: 'calc(100dvh - 48px)', padding: '8px 8px 72px', background: 'var(--bg-layout)' }
            : { height: 'calc(100vh - 64px)', padding: 12, gap: 12, background: 'var(--bg-layout)' }
        }
      >
        {!isMobile && (
        <Sider
          className="app-nav-sider"
          width={200}
          collapsedWidth={64}
          collapsible
          collapsed={collapsed}
          onCollapse={setCollapsed}
          trigger={null}
          style={{
            background: 'var(--bg-container)',
            borderRight: '1px solid var(--border-color)',
            overflow: 'auto',
            height: '100%',
            position: 'sticky',
            top: 0,
            left: 0,
            borderRadius: 8,
          }}
        >
          {/* 折叠/展开切换按钮 */}
          <div
            style={{
              display: 'flex',
              alignItems: 'center',
              justifyContent: 'center',
              height: 48,
              borderBottom: collapsed ? 'none' : '1px solid var(--border-color)',
              cursor: 'pointer',
              color: 'var(--text-secondary)',
              fontSize: 16,
            }}
            onClick={() => setCollapsed(!collapsed)}
          >
            {collapsed ? <MenuUnfoldOutlined /> : <MenuFoldOutlined />}
          </div>
          <Menu
            mode="inline"
            inlineCollapsed={collapsed}
            selectedKeys={[location.pathname]}
            items={applyPluginNav(buildMenuItems(), pluginNav)}
            onClick={({ key }) => navigate(key)}
            openKeys={collapsed ? [] : openKeys}
            onOpenChange={setOpenKeys}
            style={{ height: '100%', borderRight: 0, padding: '4px 0' }}
          />
        </Sider>
        )}

        <Content style={{
          padding: isMobile ? (focusMode ? 0 : 8) : 24, background: 'var(--bg-layout)', height: '100%', borderRadius: 8, flex: 1,
          // 聊天工作区自己管滚动：内容区若还能滚，刷新时浏览器恢复上次滚动位置，顶栏会被顶出视野
          overflow: (fullHeightPage || focusMode) ? 'hidden' : 'auto',
        }}>
          {isMobile && !isMobileAllowedPath(user?.role, location.pathname) ? (
            <DesktopOnlyGuide />
          ) : (
          <>
            <Outlet />
            {!fullHeightPage && !focusMode && (
              <div style={{ textAlign: 'center', padding: '16px 0 0', color: 'var(--footer-text)', fontSize: 12 }}>
                © 2026 UNET. All rights reserved.
              </div>
            )}
          </>
          )}
        </Content>
      </Layout>

      {/* ── 移动端地基：底部 TabBar + 白名单抽屉菜单（仅窄屏渲染；画布专注模式让位） ── */}
      {isMobile && !focusMode && (
        <>
          <MobileTabBar
            role={user?.role || 'student'}
            activePath={location.pathname}
            onOpenMenu={() => setMobileMenuOpen(true)}
          />
          <Drawer
            placement="left"
            open={mobileMenuOpen}
            onClose={() => setMobileMenuOpen(false)}
            title={t('mobileDrawerTitle', { defaultValue: '全部功能' })}
            styles={{ wrapper: { width: '78%' }, body: { padding: '8px 0' } }}
            extra={<span style={{ fontSize: 12, color: onlineCount > 0 ? 'var(--success-color)' : 'var(--text-tertiary)' }}>🟢 {t('onlineCount', { count: onlineCount })}</span>}
          >
            <Menu
              mode="inline"
              items={applyPluginNav(buildMobileMenuItems(), pluginNav) as never}
              selectedKeys={[location.pathname]}
              defaultOpenKeys={['overview', 'learn', 'learnCenter', 'exam-practice', 'interactive', 'growth', 'explore', 'teach', 'classroom', 'analytics', 'coding']}
              onClick={({ key }) => {
                navigate(key)
                setMobileMenuOpen(false)
              }}
              style={{ borderRight: 0 }}
            />
            <div style={{ marginTop: 12, padding: '10px 16px', borderTop: '1px solid var(--border-color)', display: 'flex', gap: 14, alignItems: 'center' }}>
              <LanguageSwitcher />
              <ThemeSwitcher />
            </div>
          </Drawer>
        </>
      )}

      {/* 平台向导：全局悬浮入口（Ctrl+K），沉浸页由路由层排除 */}
      <GuideDock />

      {/* 密保设置弹窗 */}
      <SecuritySetupModal
        open={securitySetupOpen}
        onClose={() => setSecuritySetupOpen(false)}
        onSkip={() => setSecuritySetupOpen(false)}
      />
    </Layout>
  )
}

export default AppLayout
