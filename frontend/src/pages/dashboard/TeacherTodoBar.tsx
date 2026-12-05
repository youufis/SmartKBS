/**
 * 教师/管理员"今日待办"行动条
 *
 * 单层：今日待办（待批阅 / 进行中的细粒度入口），不再单独放汇总数字行。
 * 原来只有一层六七个同权重标签，最该突出的"待批阅"淹没在中间；
 * 下一场考试原本单独占一条黄色 Alert，和这里的指标说的是同一件事，已合并。
 */
import React from 'react'
import { useNavigate } from 'react-router-dom'
import { useTranslation } from 'react-i18next'
import { Card, Space, Tag, Tooltip, Typography } from 'antd'
import {
  AuditOutlined, BarChartOutlined, CheckCircleOutlined, ClockCircleOutlined,
  FileDoneOutlined, FireOutlined, FormOutlined, MessageOutlined,
  QuestionCircleOutlined, TeamOutlined, ThunderboltOutlined,
} from '@ant-design/icons'
import type { TeacherTodo } from '../../api/dashboard'
import { useChartTheme, type ChartColorToken } from './chartTheme'

const { Text } = Typography

interface ChipDef {
  key: keyof TeacherTodo
  labelKey: string
  icon: React.ReactNode
  color: ChartColorToken
  route: string
  actionable?: boolean
}

const CHIPS: ChipDef[] = [
  { key: 'pending_exam_grading', labelKey: 'teacherTodo.grading', icon: <FormOutlined />, color: 'danger', route: '/exam?grading=pending', actionable: true },
  { key: 'pending_practice_grading', labelKey: 'teacherTodo.practiceGrading', icon: <FormOutlined />, color: 'danger', route: '/practice', actionable: true },
  { key: 'pending_quiz_grading', labelKey: 'teacherTodo.quizGrading', icon: <FileDoneOutlined />, color: 'danger', route: '/interaction', actionable: true },
  { key: 'pending_task_grades', labelKey: 'teacherTodo.taskGrades', icon: <FileDoneOutlined />, color: 'warning', route: '/tasks?grading=pending', actionable: true },
  { key: 'pending_questions', labelKey: 'teacherTodo.questions', icon: <QuestionCircleOutlined />, color: 'purple', route: '/student-questions', actionable: true },
  { key: 'pending_answer_reviews', labelKey: 'teacherTodo.answers', icon: <MessageOutlined />, color: 'magenta', route: '/student-questions', actionable: true },
  { key: 'active_quizzes', labelKey: 'teacherTodo.quizzes', icon: <ThunderboltOutlined />, color: 'primary', route: '/interaction' },
  { key: 'active_quick_quiz_rooms', labelKey: 'teacherTodo.quickQuiz', icon: <FireOutlined />, color: 'cyan', route: '/quick-quiz' },
  { key: 'active_discussions', labelKey: 'teacherTodo.discussions', icon: <TeamOutlined />, color: 'primary', route: '/discussion' },
  { key: 'active_polls', labelKey: 'teacherTodo.polls', icon: <BarChartOutlined />, color: 'success', route: '/quick-poll' },
  { key: 'active_tasks', labelKey: 'teacherTodo.tasks', icon: <CheckCircleOutlined />, color: 'success', route: '/tasks' },
  { key: 'in_progress_exam_count', labelKey: 'teacherTodo.exams', icon: <ClockCircleOutlined />, color: 'gold', route: '/exam' },
]

const TeacherTodoBar: React.FC<{ data: TeacherTodo | null }> = ({ data }) => {
  const navigate = useNavigate()
  const { t } = useTranslation('dashboard')
  const ct = useChartTheme()
  if (!data) return null

  const pendingCount =
    data.pending_exam_grading + (data.pending_practice_grading ?? 0) + (data.pending_quiz_grading ?? 0)
    + data.pending_task_grades + data.pending_questions + data.pending_answer_reviews
  // 两类分开：待办是要动手的（彩色标签、逐个可点），进行中只是"课堂正在发生"（一行灰字）
  const pendingChips = CHIPS.filter((c) => c.actionable && ((data[c.key] as number) ?? 0) > 0)
  const ongoingChips = CHIPS.filter((c) => !c.actionable && ((data[c.key] as number) ?? 0) > 0)

  return (
    <Card size="small" style={{ marginBottom: 16 }} styles={{ body: { padding: '10px 16px' } }}>
      <Space orientation="vertical" size={9} style={{ width: '100%' }}>
        <div style={{ display: 'flex', alignItems: 'center', gap: 10, flexWrap: 'wrap' }}>
          <Text strong style={{ fontSize: 13, flexShrink: 0 }}>
            {t('teacherTodo.title')}
            <AuditOutlined style={{ marginLeft: 4, color: '#1677ff' }} />
          </Text>
          {pendingChips.map((chip) => {
            const n = (data[chip.key] as number) ?? 0
            return (
              <Tooltip key={chip.key} title={t('teacherTodo.pendingHint')}>
                <Tag
                  onClick={() => navigate(chip.route)}
                  style={{
                    cursor: 'pointer', margin: 0, padding: '2px 10px', borderRadius: 8, userSelect: 'none',
                    borderColor: ct[chip.color],
                  }}
                >
                  <Space size={4} style={{ color: ct[chip.color] }}>
                    {chip.icon}
                    <span>{t(chip.labelKey)}</span>
                    <Text strong style={{ color: ct[chip.color] }}>{n}</Text>
                  </Space>
                </Tag>
              </Tooltip>
            )
          })}
          {pendingCount === 0 && (
            <Text type="success" style={{ fontSize: 13 }}>{t('teacherTodo.clear')}</Text>
          )}
          {ongoingChips.length > 0 && (
            <>
              <span style={{ width: 1, height: 14, background: 'rgba(128,128,128,0.25)' }} />
              {/* 每个分类各跳各的页面。原来整串灰字共用一个 onClick，点"分组讨论"也会去随堂测验 */}
              <span style={{
                display: 'inline-flex', alignItems: 'center', gap: 8, flexWrap: 'wrap',
                fontSize: 12, color: 'rgba(128,128,128,0.95)',
              }}>
                {ongoingChips.map((c, idx) => (
                  <React.Fragment key={c.key}>
                    {idx > 0 && <span style={{ color: 'rgba(128,128,128,0.4)' }}>·</span>}
                    <Tooltip title={t('teacherTodo.ongoingHint')}>
                      <span
                        className="dash-inline-link"
                        role="button"
                        tabIndex={0}
                        onClick={() => navigate(c.route)}
                        onKeyDown={(ev) => {
                          if (ev.key === 'Enter' || ev.key === ' ') { ev.preventDefault(); navigate(c.route) }
                        }}
                      >
                        {t(c.labelKey)} {Number(data[c.key]) || 0}
                      </span>
                    </Tooltip>
                  </React.Fragment>
                ))}
              </span>
            </>
          )}
        </div>
      </Space>
    </Card>
  )
}

export default TeacherTodoBar
