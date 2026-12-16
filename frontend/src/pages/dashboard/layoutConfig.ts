/**
 * 首页版式配置：只描述「有哪些版式、每个版式按什么顺序排区块」。
 * 区块本身仍由 StudentDashboard / TeacherDashboard 渲染，避免复制三份页面。
 *
 * 自动轮换只换编排，不换数据口径；每个角色先上两套，第三套后续再加。
 */

export type StudentLayoutId = 'focus' | 'insight'
export type TeacherLayoutId = 'inbox' | 'cockpit'
export type DashboardRole = 'student' | 'teacher'
export type LayoutPeriod = 'week' | 'day'

export interface LayoutOption<Id extends string> {
  id: Id
  /** i18n key：layout.focus.name */
  nameKey: string
  descKey: string
}

export const STUDENT_LAYOUTS: readonly LayoutOption<StudentLayoutId>[] = [
  { id: 'focus', nameKey: 'layout.focus.name', descKey: 'layout.focus.desc' },
  { id: 'insight', nameKey: 'layout.insight.name', descKey: 'layout.insight.desc' },
]

export const TEACHER_LAYOUTS: readonly LayoutOption<TeacherLayoutId>[] = [
  { id: 'inbox', nameKey: 'layout.inbox.name', descKey: 'layout.inbox.desc' },
  { id: 'cockpit', nameKey: 'layout.cockpit.name', descKey: 'layout.cockpit.desc' },
]

export type StudentSectionKey = 'focusTop' | 'actionStrip' | 'kpiStrip' | 'charts' | 'mainFeed'
export type TeacherSectionKey = 'actionGroup' | 'kpi' | 'charts' | 'feedSide'

/** 学生 A 今日聚焦：先行动，数据下沉；B 学情驾驶舱：KPI + 图表优先。 */
export const STUDENT_SECTION_ORDER: Record<StudentLayoutId, StudentSectionKey[]> = {
  focus: ['focusTop', 'charts', 'mainFeed'],
  insight: ['actionStrip', 'kpiStrip', 'charts', 'mainFeed'],
}

/** 教师 A 待办优先：批阅/课堂在前；C 教学驾驶舱：KPI + 图表在前。 */
export const TEACHER_SECTION_ORDER: Record<TeacherLayoutId, TeacherSectionKey[]> = {
  inbox: ['actionGroup', 'kpi', 'charts', 'feedSide'],
  cockpit: ['kpi', 'charts', 'actionGroup', 'feedSide'],
}
