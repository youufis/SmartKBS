/**
 * 练习/测验提交名册 — 已交/未交 + 年级/班级 + 按学生查询（P1-6 起随堂测验结果共用）。
 *
 * 数据形状与 practice get_session_detail / interaction quizzes results 对齐：
 *   students: [{username,name,grade,class,submitted,score,total_score,submitted_at}]
 *   attempts: [{student_username,pending_ai,pending_review,teacher_reviewed?,score,total_score,submitted_at}]
 */
import React, { useEffect, useMemo, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { Button, Input, Radio, Space, Table, Tag, Typography } from 'antd'
import ScopeTag from './ScopeTag'
import { RosterScopeFilter, RosterScopeNotice, type RosterScopeValue } from './RosterScopeFilter'
import { getRosterScopeInfo, matchesRosterScope } from '../utils/rosterScope'
import { toPercent, percentStatus } from '../utils/score'

const { Text } = Typography

// ════════════════════════════════════════
// 练习提交名册 — 已交/未交 + 班级 + 按学生查询
// ════════════════════════════════════════
const SessionRoster: React.FC<{
  attempts: any[]
  students: any[]
  /** 换练习/测验时重置年级、班级、搜索与页码，避免沿用上一场筛选 */
  resetKey?: string | number
  /** 练习页保留「提交情况（当前范围已交人数）」标题；测验页签本身已有标题，不重复显示 */
  showSubmissionHeader?: boolean
  /** S-GRADE: 点开某个学生的答卷(含主观题作答与批改, 可逐题改分) */
  onShowSheet?: (attempt: any) => void
}> = ({ attempts, students, resetKey, showSubmissionHeader = false, onShowSheet }) => {
  const { t } = useTranslation('practice')
  const [kw, setKw] = useState('')
  const [filter, setFilter] = useState<'all' | 'done' | 'undone'>('all')
  const [scope, setScope] = useState<RosterScopeValue>({ grade: '', classKey: '' })
  const [page, setPage] = useState(1)
  const [pageSize, setPageSize] = useState(10)

  useEffect(() => {
    setKw('')
    setFilter('all')
    setScope({ grade: '', classKey: '' })
    setPage(1)
  }, [resetKey])

  const attMap = useMemo(() => {
    const m = new Map<string, any>()
    ;(attempts || []).forEach((a: any) => m.set(a.student_username, a))
    return m
  }, [attempts])

  /** 完整名册：目标学生打底，已有答卷但不在目标名单里的学生补进来。 */
  const allRows = useMemo(() => {
    const map = new Map<string, any>()
    ;(students || []).forEach((x: any) => map.set(x.username, { ...x }))
    ;(attempts || []).forEach((a: any) => {
      if (!map.has(a.student_username)) {
        map.set(a.student_username, {
          username: a.student_username,
          name: a.student_name || a.student_username,
          grade: a.student_grade || '',
          class: a.student_class || '',
          submitted: true, score: a.score, total_score: a.total_score, submitted_at: a.submitted_at,
        })
      }
    })
    return Array.from(map.values())
  }, [students, attempts])

  const scopedRows = useMemo(
    () => allRows.filter((r: any) => matchesRosterScope(r, scope)),
    [allRows, scope],
  )

  const doneCount = useMemo(
    () => scopedRows.filter((r: any) => !!r.submitted).length,
    [scopedRows],
  )
  const undoneCount = scopedRows.length - doneCount

  /** 批改状态标签也只统计当前年级/班级，避免范围和徽标数字互相打架。 */
  const scopedUsernames = useMemo(
    () => new Set(scopedRows.map((r: any) => r.username)),
    [scopedRows],
  )
  const scopedAttempts = useMemo(
    () => (attempts || []).filter((a: any) => scopedUsernames.has(a.student_username)),
    [attempts, scopedUsernames],
  )

  const rows = useMemo(() => {
    const k = kw.trim().toLowerCase()
    return scopedRows.filter((r: any) => {
      if (filter === 'done' && !r.submitted) return false
      if (filter === 'undone' && r.submitted) return false
      if (!k) return true
      // 学号/姓名/年级/班级都可搜；班级用归一化后的可读名，裸数字「1」也能用「高一1班」搜到
      const info = getRosterScopeInfo(r)
      return [r.name, r.username, info.grade, info.classLabel, r.grade, r.class, r.class_name]
        .some(v => String(v || '').toLowerCase().includes(k))
    })
  }, [scopedRows, kw, filter])

  const pendingCount = scopedAttempts.reduce((n: number, a: any) => n + (a.pending_review || 0), 0)
  // S-GRADING: 还在后台批改的题数, 教师据此决定要不要「立即批改」
  const aiPending = scopedAttempts.reduce((n: number, a: any) => n + (a.pending_ai || 0), 0)
  const reviewedCount = scopedAttempts.filter((a: any) => a.teacher_reviewed).length

  return (
    <div>
      {showSubmissionHeader && (
        <Text strong style={{ display: 'block', marginBottom: 8 }}>
          {t('submissionStatus', { count: doneCount })}
        </Text>
      )}
      <Space style={{ marginBottom: 8 }} wrap>
        <RosterScopeFilter
          rows={allRows}
          value={scope}
          onChange={(next) => { setScope(next); setPage(1) }}
        />
        <Input allowClear size="small" style={{ width: 220 }} value={kw}
          onChange={e => { setKw(e.target.value); setPage(1) }}
          placeholder={`${t('studentId')} / ${t('studentName')} / ${t('grade')}`} />
        <Radio.Group size="small" value={filter}
          onChange={e => { setFilter(e.target.value); setPage(1) }}>
          <Radio.Button value="all">{t('all')} ({scopedRows.length})</Radio.Button>
          <Radio.Button value="done">{t('submitted')} ({doneCount})</Radio.Button>
          <Radio.Button value="undone">{t('notStarted')} ({undoneCount})</Radio.Button>
        </Radio.Group>
        <Text type="secondary">{t('totalItems', { count: rows.length })}</Text>
        {reviewedCount > 0 && <Tag color="green">{t('reviewedStudents', { count: reviewedCount })}</Tag>}
        {aiPending > 0 && <Tag color="processing">{t('pendingAiN', { count: aiPending })}</Tag>}
        {pendingCount > 0 && <Tag color="orange">{t('pendingReviewTotal', { count: pendingCount })}</Tag>}
      </Space>
      <RosterScopeNotice rows={allRows} value={scope} />
      <Table size="small" rowKey="username" dataSource={rows}
        locale={{ emptyText: t('noStudentSubmissions') }}
        pagination={{
          current: page,
          pageSize,
          showSizeChanger: true,
          showTotal: (total: number) => t('totalItems', { count: total }),
          onChange: (nextPage: number, nextSize: number) => {
            const sizeChanged = nextSize !== pageSize
            setPageSize(nextSize)
            setPage(sizeChanged ? 1 : nextPage)
          },
        }}
        columns={[
          // 姓名只留一行（下面那行学号去掉）：名册本来就要短，学号对老师是噪音
          { title: t('studentName'), key: 'student', width: 104,
            render: (_: any, r: any) => <div>{r.name || '-'}</div> },
          { title: t('gradeClass'), key: 'grade_class', width: 116,
            render: (_: any, r: any) => (
              <ScopeTag variant="text" grade={r.grade} classes={String(r.class ?? '')} />
            ) },
          {
            title: t('status'), dataIndex: 'submitted', width: 84,
            render: (v: boolean) => (v ? <Tag color="success">{t('submitted')}</Tag> : <Tag>{t('notStarted')}</Tag>),
          },
          {
            title: t('questionScore'), key: 'score', width: 104,
            render: (_: any, r: any) => {
              if (!r.submitted) return '-'
              const pct = toPercent(r.score, r.total_score)
              // 得分统一 100 分制: 按 x/y 展示（满分即 100），不再附"原始得分 x/y"
              return (
                <Text strong color={percentStatus(pct)}>
                  {r.score ?? 0} / {r.total_score ?? 100}
                </Text>
              )
            },
          },
          {
            // S-GRADE: 谁判的分、还剩几题待批改, 教师一眼可见
            title: t('gradingState'), key: 'grading', width: 124,
            render: (_: any, r: any) => {
              const a = attMap.get(r.username)
              if (!a) return '-'
              if (a.teacher_reviewed) return <Tag color="green">{t('gradedByTeacher')}</Tag>
              if (a.pending_ai) return <Tag color="processing">{t('pendingAiN', { count: a.pending_ai })}</Tag>
              if (a.pending_review) return <Tag color="orange">{t('pendingReviewN', { count: a.pending_review })}</Tag>
              // 判分来源(AI/系统/要点)已经在逐题标签里显示, 这一列只说「判完没判完」,
              // 三处(练习/考试/测验)口径统一用「已批改」
              return <Tag color="green">{t('gradedDone')}</Tag>
            },
          },
          { title: t('submitTime'), dataIndex: 'submitted_at', width: 138, ellipsis: true, render: (v: string) => v || '-' },
          {
            title: t('actions'), key: 'op', width: 88,
            render: (_: any, r: any) => {
              const a = attMap.get(r.username)
              return a && onShowSheet
                ? <Button size="small" onClick={() => onShowSheet(a)}>{t('viewSheet')}</Button>
                : <Text type="secondary">-</Text>
            },
          },
        ] as any}
      />
    </div>
  )
}

export default SessionRoster
