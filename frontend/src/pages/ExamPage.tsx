import React, { useState, useEffect, useCallback, useMemo, useRef } from 'react'
import { Layout, Card, Table, Button, Modal, Form, Input, Select, InputNumber, Tag, Space, Typography, Tooltip, Popconfirm, Row, Col, Divider, Empty, Tabs, Spin, Statistic, Checkbox, Alert, Progress, Radio, Segmented, Pagination } from 'antd'
import { message, modalApi } from '../utils/feedback'
import { downloadAuthedFile } from '../utils/downloadBlob'
import {
  PlusOutlined, ReloadOutlined, DeleteOutlined, EditOutlined, SafetyCertificateOutlined,
  HolderOutlined,
  PlayCircleOutlined, PauseCircleOutlined,
  CheckCircleOutlined, BarChartOutlined,
  OrderedListOutlined, FileAddOutlined, SaveOutlined,
  DownloadOutlined, BulbOutlined, FileOutlined, RobotOutlined,
  FileTextOutlined, ThunderboltOutlined,
  WarningOutlined, UndoOutlined, PictureOutlined,
} from '@ant-design/icons'
import * as examsApi from '../api/exams'
import PageHeader from '../components/PageHeader'
import AiRuntimeChips from '../components/AiRuntimeChips'
import * as questionsApi from '../api/questions'
import apiClient, { authedFileUrl } from '../api/client'
import { pollAiTask } from '../api/aiTask'
import type { AiTaskProgress } from '../api/aiTask'
import { useAuthStore } from '../stores/authStore'
import type { ExamInfo, ExamAttempt } from '../types'

import { useTranslation } from 'react-i18next'
import { useNavigate, useSearchParams } from 'react-router-dom'
import FormulaRenderer from '../components/FormulaRenderer'
import ScopeTag from '../components/ScopeTag'
import NarrowTable from '../components/NarrowTable'
import MediaDisplay from '../components/MediaDisplay'
import { TYPE_OPTIONS, TYPE_LABELS } from '../constants/questionTypes'
import ActivityScopeSelector from '../components/ActivityScopeSelector'
import type { ActivityScopeValue } from '../components/ActivityScopeSelector'
import KnowledgePointSelect from '../components/KnowledgePointSelect'
import AiExamCreateModal from '../components/AiExamCreateModal'
import ResetActivityButton from '../components/ResetActivityButton'
import ReviewEntryButton from '../components/ReviewEntryButton'
import { closeWithDirtyGuard } from '../utils/dirtyClose'
import { reportLoadError } from '../utils/loadError'
import { RowList } from '../components/RowList'
import { DragSortList } from '../components/DragSortList'
import { toPercent, percentColor, percentStatus } from '../utils/score'

const { TextArea } = Input
const { Text } = Typography
const { Option } = Select

const STATUS_COLORS: Record<string, string> = {
  draft: 'default',
  published: 'green',
  ended: 'red',
}

// 课程列表将从后端动态加载
let subjectOptions: string[] = []

const ExamPage: React.FC = () => {
  const user = useAuthStore((s) => s.user)
  const navigate = useNavigate()
  const isTeacherOrAdmin = user?.role === 'admin' || user?.role === 'teacher'
  const isStudent = user?.role === 'student'
  const { t } = useTranslation('exam')
  const { t: tc } = useTranslation('common')

  // 题型标签映射
  const typeLabel = (type: string): string => {
    const map: Record<string, string> = {
      single: t('singleChoice'),
      multiple: t('multipleChoice'),
      true_false: t('trueFalse'),
      short: t('shortAnswer'),
      fill: t('fillBlank'),
      essay: t('essay'),
      subjective: t('subjective'),
    }
    return map[type] || TYPE_LABELS[type] || type
  }

  // 难度标签映射
  const difficultyLabel = (d: string): string => {
    const map: Record<string, string> = {
      easy: t('easy'),
      medium: t('medium'),
      hard: t('hard'),
    }
    return map[d] || d
  }

  const STATUS_LABELS: Record<string, string> = {
    draft: t('draft'),
    published: t('published'),
    ended: t('ended'),
  }

  // 从后端加载课程列表
  const [subjects, setSubjects] = useState<string[]>([])
  const [subjectDefault, setSubjectDefault] = useState('')
  useEffect(() => {
    apiClient.get('/api/config/subjects').then(({ data }) => {
      if (data?.subjects?.length > 0) {
        setSubjects(data.subjects)
        setSubjectDefault(data.default || data.subjects[0])
        subjectOptions = data.subjects
      }
    }).catch((err) => { reportLoadError(err, { key: 'exam.subjects' }) })
  }, [])

  // ── 考试列表 ──
  const [exams, setExams] = useState<ExamInfo[]>([])
  const [total, setTotal] = useState(0)
  const [loading, setLoading] = useState(false)
  const [page, setPage] = useState(1)
  const [pageSize, setPageSize] = useState(20)
  const [statusFilter, setStatusFilter] = useState<string | undefined>()
  // 学科筛选（后端一直支持 subject 参数，页面此前没给入口）
  const [subjectFilter, setSubjectFilter] = useState<string | undefined>()
  // 首页「待处理批阅」卡片带 ?grading=pending 进来时，列表只留仍有待批改答卷的考试，
  // 否则会出现「卡片 13（份答卷）/ 列表 9（场考试）」这种看着像丢数据的错位
  const [searchParams, setSearchParams] = useSearchParams()
  const [pendingOnly, setPendingOnly] = useState(() => searchParams.get('grading') === 'pending')
  // 列表默认按教师拖出来的顺序展示（一次取 100 条，不再分页）
  const [listOrderSaving, setListOrderSaving] = useState(false)
  // 关键字搜索（后端一直是支持的，页面此前没给入口）；学生另有「待参加 / 已参加」筛选
  const [keyword, setKeyword] = useState('')
  const [myStatus, setMyStatus] = useState<'all' | 'todo' | 'done'>('all')

  const togglePendingOnly = (v: boolean) => {
    setPendingOnly(v)
    setPage(1)
    const next = new URLSearchParams(searchParams)
    if (v) next.set('grading', 'pending')
    else next.delete('grading')
    setSearchParams(next, { replace: true })
  }

  // ── 创建/编辑弹窗 ──
  const [createModal, setCreateModal] = useState(false)
  const [aiCreateOpen, setAiCreateOpen] = useState(false)
  const [editModal, setEditModal] = useState(false)
  const [editingExam, setEditingExam] = useState<ExamInfo | null>(null)
  const [createForm] = Form.useForm()
  const [editForm] = Form.useForm()
  const [saving, setSaving] = useState(false)

  // ── 题目管理弹窗 ──
  const [questionModal, setQuestionModal] = useState(false)
  const [questionExam, setQuestionExam] = useState<ExamInfo | null>(null)
  const [examQuestions, setExamQuestions] = useState<any[]>([])
  const [allQuestions, setAllQuestions] = useState<any[]>([])
  const [selectedQIds, setSelectedQIds] = useState<number[]>([])
  const [qLoading, setQLoading] = useState(false)
  const [qPage, setQPage] = useState(1)
  const [qSubject, setQSubject] = useState<string>()
  const [qType, setQType] = useState<string>()
  const [qDifficulty, setQDifficulty] = useState<string>()
  const [qKeyword, setQKeyword] = useState('')
  // S-EXAM(问题2): 题库筛选补维度 —— 知识点(与智能选题同款)、排序、隐藏已加入
  const [qKp, setQKp] = useState('')
  const [qSort, setQSort] = useState<'created_at' | 'updated_at'>('created_at')
  const [qHideAdded, setQHideAdded] = useState(false)
  const [autoSelectForm] = Form.useForm()
  const [autoSelecting, setAutoSelecting] = useState(false)
  // 智能选题的知识点候选跟随所选学科过滤（下拉选课程知识点 + 手输关键词）
  const autoSelectSubject = Form.useWatch('subject', autoSelectForm) as string | undefined

  // ── 智能组卷（合并后：一套条件，规则/AI 两个引擎就地切换） ──
  const [composeEngine, setComposeEngine] = useState<'rules' | 'ai'>('rules')
  const [aiComposing, setAiComposing] = useState(false)
  const [aiComposeNote, setAiComposeNote] = useState('')

  // ── 成绩查看弹窗 ──
  const [resultModal, setResultModal] = useState(false)
  // E2: 成绩弹窗内层状态（页签 / 名册筛选 / AI 报告）
  const [resultTab, setResultTab] = useState('overview')
  const [resultFilter, setResultFilter] = useState<'all' | 'pending' | 'failed' | 'absent'>('all')
  const [examAiReport, setExamAiReport] = useState<string | null>(null)
  const [examAiLoading, setExamAiLoading] = useState(false)
  const [examAiCached, setExamAiCached] = useState(false)
  const resultPollTries = useRef(0)
  const [resultExam, setResultExam] = useState<ExamInfo | null>(null)
  const [resultData, setResultData] = useState<any>(null)
  const [resultSearch, setResultSearch] = useState('')
  const [resultLoading, setResultLoading] = useState(false)
  // S-GRADING(P2): 教师手动触发该考试的主观题批改
  const [gradingNow, setGradingNow] = useState(false)

  // ── 学生：我的成绩 ──
  const [myResults, setMyResults] = useState<ExamAttempt[]>([])
  const [myResultsLoading, setMyResultsLoading] = useState(false)

  // ── AI 错题讲解（学生端「我的成绩」）：查的是点击者本人的答卷 ──
  const [explainModal, setExplainModal] = useState(false)
  const [explainLoading, setExplainLoading] = useState(false)
  const [explainData, setExplainData] = useState<{ exam_title: string; explanations: any[]; total_wrong: number } | null>(null)
  // 导出要带考试 id：弹窗打开后成绩弹窗可能已经切走，不能依赖 resultExam
  const [explainExamId, setExplainExamId] = useState<number | null>(null)
  const handleExplainWrong = async (examId: number) => {
    setExplainExamId(examId)
    setExplainModal(true)
    setExplainLoading(true)
    setExplainData(null)
    try {
      const { data } = await apiClient.get(`/api/exams/${examId}/explain-wrong`)
      if (data.task_id) {
        const result = await pollAiTask(data.task_id)
        if (result) setExplainData(result)
        else message.error(t('aiExplainTimeout'))
      } else {
        setExplainData(data)
      }
    } catch (err: any) {
      message.error(err?.response?.data?.detail || t('aiExplainFailed'))
      setExplainModal(false)
    } finally {
      setExplainLoading(false)
    }
  }

  // ── 全班错因讲评（教师端）：按每题错误率挑高错题 → AI 出讲评稿 → 可导出 Word ──
  // 旧端点 /explain-wrong 查的是「点击者本人」的答卷，教师没有答卷必然 404，已不再从这里调用
  const [waOpen, setWaOpen] = useState(false)
  const [waLoading, setWaLoading] = useState(false)
  const [waText, setWaText] = useState('')
  const [waCount, setWaCount] = useState(0)
  const handleWrongAnalysis = async () => {
    const examId = resultExam?.id
    if (!examId) return
    setWaOpen(true)
    setWaLoading(true)
    setWaText('')
    try {
      const { data } = await apiClient.get(`/api/exams/${examId}/wrong-analysis`, { timeout: 60000 })
      // 没有高错题时后端直接回一段结论，不建 AI 任务
      if (!data?.task_id) {
        setWaText(data?.report || '')
        setWaCount(0)
        return
      }
      setWaCount(Number(data.question_count || 0))
      const out: any = await pollAiTask(data.task_id, 300000)
      const text = out?.result || out?.report || ''
      if (text) setWaText(text)
      else message.error(out?.error || t('wrongAnaTimeout'))
    } catch (err: any) {
      message.error(err?.response?.data?.detail || t('wrongAnaFailed'))
      setWaOpen(false)
    } finally {
      setWaLoading(false)
    }
  }

  // ── 学生查看答题详情 ──
  const [detailModal, setDetailModal] = useState(false)
  const [detailData, setDetailData] = useState<any>(null)
  const [detailAttempt, setDetailAttempt] = useState<any>(null)
  const [detailLoading, setDetailLoading] = useState(false)

  // 「绑定即授权」：课程知识点绑定资源卡片深链 /exam?open=<id> → 只读预览
  const [linkedExam, setLinkedExam] = useState<any>(null)
  const [linkedExamLoading, setLinkedExamLoading] = useState(false)
  const handleViewMyDetail = async (attempt: ExamAttempt) => {
    setDetailModal(true)
    setDetailLoading(true)
    setDetailData(null)
    setDetailAttempt(attempt)      // 弹窗标题要显示"考试名（学科）"，详情接口不带这两个字段
    try {
      const { data } = await apiClient.get(`/api/exams/attempt/${attempt.id}/exam/${attempt.exam_id}`)
      setDetailData(data)
    } catch (err: any) {
      message.error(err?.response?.data?.detail || t('loadDetailFailed'))
      setDetailModal(false)
    } finally {
      setDetailLoading(false)
    }
  }

  const isAdmin = user?.role === 'admin'

  // ── 加载考试列表 ──
  const loadExams = useCallback(async () => {
    setLoading(true)
    try {
      const scope = isStudent ? 'all' : 'all'
      const res = await examsApi.listExams({
        status: statusFilter,
        subject: subjectFilter,
        keyword: keyword.trim() || undefined,
        // 学生端按「我参没参加」筛（服务端在分页前过滤）；教师端不传
        my_status: isStudent && myStatus !== 'all' ? myStatus : undefined,
        // 「仅看待批改」是教师/管理员的批阅入口，学生列表不受它影响
        pending_grading: !isStudent && pendingOnly ? 1 : undefined,
        scope,
        sort: !isStudent ? 'custom' : undefined,
        // 教师端整页拉取：拖动排序需要知道完整顺序，不再分页
        page: isStudent ? page : 1,
        page_size: isStudent ? pageSize : 100,
      })
      setExams(res.exams)
      setTotal(res.total)
    } catch (err: any) {
      message.error(err?.response?.data?.detail || t('loadFailed'))
    } finally {
      setLoading(false)
    }
  }, [statusFilter, subjectFilter, keyword, myStatus, page, pageSize, isStudent, t, pendingOnly])

  useEffect(() => { const fn = async () => { loadExams() }; fn() }, [loadExams])

  // 有筛选时「拖动排序」的含义不明确（只看到子集），先禁用把手并提示
  const examListFiltered = !!(statusFilter || subjectFilter || keyword.trim() || pendingOnly)

  /** 手动排序落库：先本地生效，失败则回滚成服务端顺序 */
  const handleReorderExams = async (nextIds: Array<number | string>) => {
    const byId = new Map(exams.map((e) => [e.id, e]))
    const next = nextIds.map((id) => byId.get(Number(id))).filter(Boolean) as ExamInfo[]
    if (next.length !== exams.length) { loadExams(); return }
    setExams(next)
    setListOrderSaving(true)
    try {
      await examsApi.reorderExams(next.map((e) => e.id))
      message.success(t('listOrderSaved'))
    } catch (err: any) {
      message.error(err?.response?.data?.detail || t('listOrderFailed'))
      loadExams()
    } finally {
      setListOrderSaving(false)
    }
  }

  // 从课程导学「绑定资源」点进来：/exam?open=<考试id> 只读预览这场考试
  // （未绑定到课程知识点或无权的考试，后端 403 + detail，这里给友好提示）
  const examOpenRef = useRef(false)
  useEffect(() => {
    const target = searchParams.get('open')
    if (!target || examOpenRef.current) return
    examOpenRef.current = true
    setSearchParams({}, { replace: true })
    const eid = Number(target)
    if (!Number.isFinite(eid)) return
    setLinkedExamLoading(true)
    examsApi.getExam(eid)
      .then((exam: any) => setLinkedExam(exam))
      .catch((err: any) => {
        if (err?.response?.status === 403) {
          message.warning(err?.response?.data?.detail || t('loadDetailFailed'))
        } else {
          message.error(t('loadDetailFailed'))
        }
      })
      .finally(() => setLinkedExamLoading(false))
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [searchParams])

  // ── 加载学生成绩 ──
  const loadMyResults = useCallback(async () => {
    if (!isStudent) return
    setMyResultsLoading(true)
    try {
      const res = await examsApi.getMyResults()
      setMyResults(res.results)
    } catch (err: any) {
      console.error('加载考试成绩失败:', err)
      // 不弹出错误提示，静默失败
    } finally {
      setMyResultsLoading(false)
    }
  }, [isStudent])

  useEffect(() => {
    const fn = async () => { if (isStudent) loadMyResults() }
    fn()
  }, [isStudent, loadMyResults])

  // ── 创建考试 ──
  const handleCreate = async () => {
    try {
      const values = await createForm.validateFields()
      setSaving(true)
      const scope = values.activityScope || { target_scope: 'teacher_classes', target_grade: '', target_class: '', target_users: '' }
      const res = await examsApi.createExam({
        title: values.title,
        description: values.description || '',
        subject: values.subject,
        duration: values.duration,
        total_score: values.total_score,
        pass_score: values.pass_score,
        shuffle_questions: values.shuffle_questions !== false,
        shuffle_options: values.shuffle_options !== false,
        show_result_immediately: values.show_result_immediately || false,
        max_attempts: values.max_attempts || 1,
        target_scope: scope.target_scope,
        target_grade: scope.target_grade,
        target_class: scope.target_class,
        target_users: scope.target_users,
      })
      message.success(res.message)
      setCreateModal(false)
      createForm.resetFields()
      loadExams()
    } catch (err: any) {
      if (err?.response?.data?.detail) {
        message.error(err.response.data.detail)
      }
    } finally {
      setSaving(false)
    }
  }

  // ── 编辑考试 ──
  const handleEdit = (exam: ExamInfo) => {
    setEditingExam(exam)
    editForm.setFieldsValue({
      title: exam.title,
      description: exam.description,
      subject: exam.subject,
      duration: exam.duration,
      total_score: exam.total_score,
      pass_score: exam.pass_score,
      shuffle_questions: exam.shuffle_questions === 1,
      shuffle_options: exam.shuffle_options === 1,
      show_result_immediately: exam.show_result_immediately === 1,
      max_attempts: exam.max_attempts,
    })
    setEditModal(true)
  }

  const handleSaveEdit = async () => {
    if (!editingExam) return
    try {
      const values = await editForm.validateFields()
      setSaving(true)
      await examsApi.updateExam(editingExam.id, {
        title: values.title,
        description: values.description,
        subject: values.subject,
        duration: values.duration,
        total_score: values.total_score,
        pass_score: values.pass_score,
        shuffle_questions: values.shuffle_questions !== false,
        shuffle_options: values.shuffle_options !== false,
        show_result_immediately: values.show_result_immediately || false,
        max_attempts: values.max_attempts || 1,
      })
      message.success(t('editSuccess'))
      setEditModal(false)
      loadExams()
    } catch (err: any) {
      if (err?.response?.data?.detail) {
        message.error(err.response.data.detail)
      }
    } finally {
      setSaving(false)
    }
  }

  // ── 删除考试 ──
  const handleDelete = async (id: number) => {
    try {
      await examsApi.deleteExam(id)
      message.success(t('deleteSuccess'))
      loadExams()
    } catch (err: any) {
      message.error(err?.response?.data?.detail || t('deleteFailed'))
    }
  }

  // ── 发布/结束考试 ──
  const handlePublish = async (id: number): Promise<boolean> => {
    try {
      const res = await examsApi.publishExam(id)
      message.success(res.message)
      loadExams()
      return true
    } catch (err: any) {
      message.error(err?.response?.data?.detail || t('publishFailed'))
      return false
    }
  }

  // ── S-EXAM: 发布前确认单 / 零答卷撤回 ──
  const [pubCheck, setPubCheck] = useState<any | null>(null)
  const [pubCheckExam, setPubCheckExam] = useState<ExamInfo | null>(null)
  const [pubPublishing, setPubPublishing] = useState(false)
  const openPublishCheck = async (exam: ExamInfo) => {
    setPubCheckExam(exam)
    setPubCheck(null)
    try {
      setPubCheck(await examsApi.getPublishCheck(exam.id))
    } catch (err: any) {
      message.error(err?.response?.data?.detail || t('publishCheckFailed'))
      setPubCheckExam(null)
    }
  }
  const closePubCheck = () => { setPubCheck(null); setPubCheckExam(null) }
  const confirmPublish = async () => {
    if (!pubCheckExam) return
    setPubPublishing(true)
    try {
      // V1: 发布失败保持确认单打开 —— 清单就是排查上下文，跟着报错一起消失最气人
      if (await handlePublish(pubCheckExam.id)) closePubCheck()
    } finally { setPubPublishing(false) }
  }
  const handleUnpublish = async (id: number) => {
    try {
      const res = await examsApi.unpublishExam(id)
      message.success(res?.message || t('unpublishDone'))
      loadExams()
    } catch (err: any) {
      message.error(err?.response?.data?.detail || t('unpublishFailed'))
    }
  }

  const handleEnd = async (id: number) => {
    try {
      const res = await examsApi.endExam(id)
      message.success(res.message)
      loadExams()
    } catch (err: any) {
      message.error(err?.response?.data?.detail || t('operationFailed'))
    }
  }

  // ── 管理题目 ──
  const [scoreInputs, setScoreInputs] = useState<Record<string, number>>({})  // eq_id -> score
  const [scoreBaseline, setScoreBaseline] = useState<Record<string, number>>({})  // 已落库的对照
  const [savingScores, setSavingScores] = useState(false)
  const [balancing, setBalancing] = useState(false)

  const handleManageQuestions = async (exam: ExamInfo) => {
    setQuestionExam(exam)
    setQuestionModal(true)
    setSelectedQIds([])
    setQPage(1)
    setScoreInputs({})
    // 合并卡默认按考试学科起题（可手动清空）
    autoSelectForm.setFieldsValue({ subject: exam.subject || undefined })
    await loadExamQuestions(exam.id)
  }

  const loadExamQuestions = async (examId: number) => {
    setQLoading(true)
    try {
      const detail = await examsApi.getExam(examId)
      const questions = detail.questions || []
      setExamQuestions(questions)
      // 目标总分要跟着详情走：智能组卷会改它，用打开弹窗时的列表快照会显示成旧值
      if (detail && typeof detail.total_score === "number") setQuestionExam(detail)
      // 初始化可编辑分值映射 (使用 eq_id)，并留一份基线用来判断"有没有没保存的改动"
      const scores: Record<string, number> = {}
      questions.forEach((q: any) => { scores[String(q.eq_id)] = q.question_score })
      setScoreInputs(scores)
      setScoreBaseline(scores)
    } catch {
      setExamQuestions([])
    } finally {
      setQLoading(false)
    }
  }

  const [qTotal, setQTotal] = useState(0)

  const loadAllQuestions = async (page?: number) => {
    try {
      const targetPage = page ?? 1
      const res = await questionsApi.listQuestions({
        page: targetPage,
        page_size: 10,
        keyword: qKeyword || undefined,
        subject: qSubject || undefined,
        type: qType || undefined,
        difficulty: qDifficulty || undefined,
        knowledge_points: qKp || undefined,
        sort: qSort,
        order: 'desc',
      })
      setAllQuestions(res.questions || [])
      setQTotal(res.total || 0)
      setQPage(targetPage)
    } catch {
      setAllQuestions([])
      setQTotal(0)
    }
  }

  useEffect(() => {
    const fn = async () => { if (questionModal) { loadAllQuestions(1) } }
    fn()
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [questionModal, qSubject, qType, qDifficulty, qKp, qSort])

  // ── 计算当前总分 ──
  const currentTotal = Object.values(scoreInputs).reduce((s, v) => s + (Number(v) || 0), 0)
  const expectedTotal = questionExam?.total_score || 100
  const totalBalanced = Math.abs(currentTotal - expectedTotal) < 0.1
  const scoreGap = Math.round((currentTotal - expectedTotal) * 10) / 10   // 正=超出，负=还差
  const scoreSig = (m: Record<string, number>) =>
    Object.keys(m).sort().map((k) => `${k}:${Number(m[k]) || 0}`).join("|")
  const scoreDirty = scoreSig(scoreInputs) !== scoreSig(scoreBaseline)
  // 提示语：超出与不足要说反话，旧写法直接打印负数（"分数差值 -12.0 分"）读不懂
  const gapText = scoreGap > 0
    ? t("scoreOverBy", { n: Math.abs(scoreGap).toFixed(1) })
    : t("scoreShortBy", { n: Math.abs(scoreGap).toFixed(1) })
  // 服务端回报的影响面：有人在作答会被 409 拦住；有历史提交要提醒"不会重算成绩"
  const reportImpact = (res: any) => {
    if (res?.submitted_attempts > 0) {
      message.warning(t("submittedImpact", { count: res.submitted_attempts }))
    }
    // 配平后的真实每题分值：老师配的是"单选 3 分"，实际可能落成 3.4 分，
    // 不显示出来就只有总分对了、没人知道每题到底几分
    const ts = res?.type_scores as Record<string, number> | undefined
    if (ts && Object.keys(ts).length) {
      message.info(t("actualScores", {
        scores: Object.entries(ts).map(([k, v]) => `${typeLabel(k)} ${v}`).join("、"),
      }))
    }
  }

  // ── 更新单题分值 ──
  const handleScoreChange = (eqId: string, value: number | null) => {
    setScoreInputs(prev => ({ ...prev, [eqId]: value ?? 0 }))
  }

  // ── 自动均衡 ──
  const handleAutoBalance = async () => {
    if (!questionExam) return
    setBalancing(true)
    try {
      const res = await examsApi.autoBalanceScores(questionExam.id)
      message.success(res.message)
      reportImpact(res)
      await loadExamQuestions(questionExam.id)
    } catch (err: any) {
      message.error(err?.response?.data?.detail || t('autoBalanceFailed'))
    } finally {
      setBalancing(false)
    }
  }

  // ── 批量保存分值 ──
  const handleSaveScores = async () => {
    if (!questionExam) return
    setSavingScores(true)
    try {
      const res = await examsApi.batchUpdateScores(questionExam.id, scoreInputs)
      if (res.balanced) {
        message.success(res.message)
      } else {
        message.warning(t('scoreMismatch', { current: res.current_total, expected: res.expected_total }))
      }
      reportImpact(res)
      await loadExamQuestions(questionExam.id)
    } catch (err: any) {
      message.error(err?.response?.data?.detail || t('saveScoreFailed'))
    } finally {
      setSavingScores(false)
    }
  }

  // ── 已添加题目的 ID 集合（用于禁用重复选择） ──
  const existingQuestionIds = new Set(examQuestions.map((q: any) => q.id))

  // ── 过滤掉已存在的重复项 ──
  const newSelectedIds = selectedQIds.filter(id => !existingQuestionIds.has(id))
  const hasDuplicatesInSelection = newSelectedIds.length !== selectedQIds.length

  const handleAddQuestions = async () => {
    if (!questionExam || selectedQIds.length === 0) {
      message.warning(t('selectQuestionsFirst'))
      return
    }
    // 自动过滤掉已存在的题目
    const toAdd = newSelectedIds
    if (toAdd.length === 0) {
      message.warning(t('allQuestionsExist'))
      return
    }
    try {
      const res = await examsApi.addQuestionsToExam(questionExam.id, toAdd)
      if (res.skipped_existing) {
        message.warning(t('questionsAdded', { added: res.added, skipped: res.skipped_existing }))
      } else {
        message.success(res.message)
      }
      reportImpact(res)
      setSelectedQIds([])
      await loadExamQuestions(questionExam.id)
    } catch (err: any) {
      message.error(err?.response?.data?.detail || t('addFailed'))
    }
  }

  // 组卷说明 + 本次入卷结构（题型×题数、难度分布），只回一个 reason 老师看不出卷面长什么样
  const composePlanText = (res: any) => {
    const parts: string[] = [String(res?.reason || '')]
    const ts = res?.type_stats as Record<string, number> | undefined
    const ds = res?.difficulty_stats as Record<string, number> | undefined
    if (ts && Object.keys(ts).length) {
      parts.push(t('typeStatsLine', { stats: Object.entries(ts)
        .map(([k, v]) => `${typeLabel(k)} ${v}`).join('、') }))
    }
    if (ds && Object.keys(ds).length) {
      parts.push(t('difficultyStatsLine', { stats: Object.entries(ds)
        .filter(([, v]) => v > 0).map(([k, v]) => `${difficultyLabel(k)} ${v}`).join('、') }))
    }
    return parts.filter(Boolean).join('\n')
  }

  // 卷面结构：题型与难度分布（弹窗里直接可见，不用自己去数表格）
  const paperStats = useMemo(() => {
    const byType: Record<string, number> = {}
    const byDiff: Record<string, number> = {}
    examQuestions.forEach((q: any) => {
      byType[q.type] = (byType[q.type] || 0) + 1
      byDiff[q.difficulty] = (byDiff[q.difficulty] || 0) + 1
    })
    return { byType, byDiff }
  }, [examQuestions])

  const [removeIds, setRemoveIds] = useState<number[]>([])
  // ── 拖拽排序：sort_order 决定试卷/答案卷/答题卡的排版顺序，此前界面上没有入口能调 ──
  const [dragIdx, setDragIdx] = useState<number | null>(null)
  const [orderSaving, setOrderSaving] = useState(false)

  const handleRowDrop = async (toIdx: number) => {
    if (dragIdx === null || dragIdx === toIdx || !questionExam) { setDragIdx(null); return }
    const prev = examQuestions
    const next = [...prev]
    const [moved] = next.splice(dragIdx, 1)
    next.splice(toIdx, 0, moved)
    setDragIdx(null)
    setExamQuestions(next)                 // 先乐观更新，失败再拿服务端真相回滚
    setOrderSaving(true)
    try {
      const res = await examsApi.reorderExamQuestions(questionExam.id, next.map((q: any) => q.id))
      message.success(res.message)
      reportImpact(res)
      await loadExamQuestions(questionExam.id)
    } catch (err: any) {
      message.error(err?.response?.data?.detail || t('orderFailed'))
      setExamQuestions(prev)
    } finally {
      setOrderSaving(false)
    }
  }

  const removeQuestions = async (ids: number[]) => {
    if (!questionExam || !ids.length) return
    try {
      const res = await examsApi.removeQuestionsFromExam(questionExam.id, ids)
      message.success(res.message)
      reportImpact(res)
      setRemoveIds([])
      await loadExamQuestions(questionExam.id)
    } catch (err: any) {
      message.error(err?.response?.data?.detail || t('removeFailed'))
    }
  }

  const handleClearPaper = () => removeQuestions(examQuestions.map((q: any) => q.id))

  // ── 卷面体检 ──
  const [healthModal, setHealthModal] = useState(false)
  const [healthLoading, setHealthLoading] = useState(false)
  const [repairing, setRepairing] = useState(false)
  const [health, setHealth] = useState<any>(null)
  const [repairReport, setRepairReport] = useState<any>(null)

  const runHealthScan = useCallback(async () => {
    setHealthLoading(true)
    try {
      setHealth(await examsApi.scanPaperHealth())
      setRepairReport(null)
    } catch (err: any) {
      message.error(err?.response?.data?.detail || t('paperHealthFailed'))
    } finally {
      setHealthLoading(false)
    }
  }, [t])

  const openPaperHealth = () => { setHealthModal(true); void runHealthScan() }

  const runRepair = async (dryRun: boolean) => {
    setRepairing(true)
    try {
      const res = await examsApi.repairPaperHealth({ dry_run: dryRun })
      setRepairReport(res)
      if (!dryRun) {
        message.success(res.message)
        await runHealthScan()
        loadExams()
      }
    } catch (err: any) {
      message.error(err?.response?.data?.detail || t('paperHealthFailed'))
    } finally {
      setRepairing(false)
    }
  }

  const closeQModal = () => {
    closeWithDirtyGuard(scoreDirty, tc, () => setQuestionModal(false))
  }

  const handleRemoveQuestion = async (qId: number) => {
    if (!questionExam) return
    try {
      await examsApi.removeQuestionsFromExam(questionExam.id, [qId])
      message.success(t('removed'))
      await loadExamQuestions(questionExam.id)
    } catch (err: any) {
      message.error(err?.response?.data?.detail || t('removeFailed'))
    }
  }

  // ── 智能选题 ──
  const handleAutoSelect = async () => {
    if (!questionExam) return
    try {
      const values = await autoSelectForm.validateFields()
      setAutoSelecting(true)
      const res = await examsApi.autoSelectQuestions(questionExam.id, {
        subject: values.subject || undefined,
        question_types: values.question_types?.length ? values.question_types : undefined,
        difficulty: values.difficulty || undefined,
        knowledge_keyword: (values.knowledge_keyword || []).join('、') || undefined,
        knowledge_points: values.knowledge_keyword || undefined,
        count: values.count || 10,
        exclude_existing: true,
        fill_by_ai: values.fill_by_ai === true,
      })
      message.success(res.message)
      if (res.ai_filled) message.info(t('aiFilledNotice', { n: res.ai_filled }))
      if (res.notice) message.info(res.notice)        // 兜底题/放宽条件必须让老师看见
      if (res.reason) message.info(t('autoSelectReason', { reason: res.reason }))
      reportImpact(res)
      await loadExamQuestions(questionExam.id)
    } catch (err: any) {
      if (err?.response?.data?.detail) {
        message.error(err.response.data.detail)
      } else if (!err?.errorFields) {
        // 表单校验失败交给 antd 自己标红字段，其余异常不能一声不吭
        message.error(t('operationFailed'))
      }
    } finally {
      setAutoSelecting(false)
    }
  }

  // ── AI 智能组卷 ──
  const handleAiCompose = async () => {
    if (!questionExam) return
    let values: any
    try {
      values = await autoSelectForm.validateFields()
    } catch { return }   // 表单校验失败交给 antd 标红字段
    setAiComposing(true)
    try {
      const data = await examsApi.aiComposeExam(questionExam.id, {
        target_count: values.count || 10,
        knowledge_focus: (values.knowledge_keyword || []).join('、'),
        knowledge_points: values.knowledge_keyword || undefined,
        question_types: values.question_types?.length ? values.question_types : undefined,
        difficulty: values.difficulty || undefined,
        fill_by_ai: values.fill_by_ai === true,
        subject: values.subject || undefined,
      }, (p: AiTaskProgress) => setAiComposeNote(p?.message || ''))
      message.success(data.message || t('composeSuccess'))
      if (data.ai_filled) message.info(t('aiFilledNotice', { n: data.ai_filled }))
      if (data.notice) message.info(data.notice)      // 题从哪来：兜底/放宽情况要说清楚
      reportImpact(data)
      if (data.reason) {
        modalApi.info({
          title: t('cwPlanTitle'),
          content: composePlanText(data),
        })
      }
      await loadExamQuestions(questionExam.id)
    } catch (err: any) {
      // 超时不等于失败：后台还在跑。说"失败"会诱导老师重复点，结果是重复入卷
      if (err?.aiTaskTimeout) message.warning(t('aiComposeTimeout'))
      else if (err?.aiTaskFailed) message.error(err.message || t('composeFailed'))
      else message.error(err?.response?.data?.detail || err?.message || t('composeFailed'))
      await loadExamQuestions(questionExam.id)
    } finally {
      setAiComposing(false)
      setAiComposeNote('')
    }
  }

  // ── 查看成绩 ──
  const handleViewResults = async (exam: ExamInfo) => {
    setResultExam(exam)
    setResultModal(true)
    setResultLoading(true)
    // E2: 换一场考试时重置内层页签/筛选与 AI 报告，避免沿用上一场的状态
    // 成绩数据本身也要清 —— 弹窗是先打开再填的，不清的话加载期间显示的是上一场的分
    setResultData(null)
    setResultTab('overview')
    setResultFilter('all')
    setResultSearch('')
    setExamAiReport(null)
    setExamAiCached(false)
    resultPollTries.current = 0
    try {
      const res = await examsApi.getExamResults(exam.id)
      setResultData(res)
    } catch (err: any) {
      message.error(err?.response?.data?.detail || t('loadScoreFailed'))
    } finally {
      setResultLoading(false)
    }
  }

  /** E2: 静默刷新（不动页签/筛选；批改完成后自动更新用） */
  const refreshResults = useCallback(async () => {
    if (!resultExam?.id) return
    setResultLoading(true)
    try {
      const res = await examsApi.getExamResults(resultExam.id)
      setResultData(res)
    } catch { /* 静默：不打断教师正在看的表格 */ }
    finally { setResultLoading(false) }
  }, [resultExam?.id])

  // E2: 还有卷子在批改时，弹窗打开期间每 8 秒自动刷新一次（最多 12 次），批完即停
  useEffect(() => {
    const pending = Number(resultData?.statistics?.pending_count || 0)
    if (!resultModal || pending <= 0) { resultPollTries.current = 0; return }
    const id = window.setInterval(() => {
      if (++resultPollTries.current > 12) { window.clearInterval(id); return }
      void refreshResults()
    }, 8000)
    return () => window.clearInterval(id)
  }, [resultModal, resultData?.statistics?.pending_count, refreshResults])

  /** E2: 单次考试的 AI 分析（复用学情分析页那个端点），结果缓存 24h */
  const handleExamAiAnalysis = async (force = false) => {
    const examId = resultExam?.id
    if (!examId) return
    const cacheKey = `exam-ai:${examId}`
    if (!force) {
      try {
        const raw = sessionStorage.getItem(cacheKey)
        if (raw) {
          const cached = JSON.parse(raw)
          if (cached?.text && Date.now() - Number(cached.ts || 0) < 24 * 3600 * 1000) {
            setExamAiReport(cached.text)
            setExamAiCached(true)
            return
          }
        }
      } catch { /* 缓存坏了就当没有 */ }
    }
    setExamAiLoading(true)
    setExamAiReport(null)
    setExamAiCached(false)
    try {
      const { data } = await apiClient.get(`/api/analytics/exam/${examId}/report`, { timeout: 60000 })
      const out: any = data?.task_id ? await pollAiTask(data.task_id, 300000) : null
      const text = out?.result || out?.analysis || data?.report
      if (text) {
        setExamAiReport(text)
        try { sessionStorage.setItem(cacheKey, JSON.stringify({ text, ts: Date.now() })) } catch { /* 存不下就算了 */ }
      } else {
        message.error(out?.error || t('aiAnalyzeTimeout'))
      }
    } catch (err: any) {
      message.error(err?.response?.data?.detail || t('aiAnalyzeFailed'))
    } finally {
      setExamAiLoading(false)
    }
  }

  // ── S-GRADING(P2): 立即批改待判的主观题(进度走 AI 任务轮询) ──
  const handleGradeNow = async () => {
    if (!resultExam) return
    setGradingNow(true)
    try {
      const res = await examsApi.gradeExamNow(resultExam.id)
      if (!res.task_id) {
        message.info(res.message || t('exNoPendingGrading'))
        await handleViewResults(resultExam)
        return
      }
      message.info(t('exGradeNowStarted', { count: res.pending_attempts || 0 }))
      const out: any = await pollAiTask(res.task_id, 240000)
      if (out?.error) message.error(out.error)
      else if (out) {
        message.success(t('exGradeNowDone', { graded: out.graded ?? 0, review: out.to_review ?? 0 }))
        await handleViewResults(resultExam)
      } else {
        message.warning(t('exGradeNowTimeout'))
        await handleViewResults(resultExam)
      }
    } catch (err: any) {
      message.error(err?.response?.data?.detail || t('exGradeNowFailed'))
    } finally { setGradingNow(false) }
  }

  // ── 参加考试 ──
  const handleTakeExam = async (examId: number) => {
    navigate(`/exam-take/${examId}`)
  }

  // ── 智能组卷导航 ──
  const handleComposeExam = (examId: number) => {
    navigate(`/exam-compose/${examId}`)
  }

  // ── 导出 Word 试卷 ──
  const handleExportPaper = (examId: number) => {
    const url = examsApi.getExportPaperUrl(examId)
    void downloadAuthedFile(url, 'exam-paper.docx')
  }

  // ── 卡片列表（与随堂测验/抢答/同步练习/活动监控/白板同款） ──
  // 考试列表原来是 9 列表格（标题+状态/学科/范围/时长/总分/题数/待批改/创建者/6 个操作），
  // 宽度不够就得横向滚动；卡片不挑列宽，操作图标一定在同一行。
  // 教师卡片同时把原来藏在「展开行」里的简介直接摊出来（不再需要先展开才能看到）。
  const renderExamCardTeacher = (record: ExamInfo) => {
    const canEdit = isAdmin || record.creator_username === user?.username
    const pending = (record as ExamInfo & { pending_grading?: number }).pending_grading ?? 0
    return (
      <Card size="small" style={{ marginBottom: 8 }}>
        <div className="page-header-flex stack-row"
          style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'flex-start', gap: 12 }}>
          <div style={{ flex: 1, minWidth: 0 }}>
            <Space size={8} align="center" wrap>
              <Text strong={record.status === 'published'}>{record.title}</Text>
              <Tag color={STATUS_COLORS[record.status]}>{STATUS_LABELS[record.status]}</Tag>
              {pending > 0 && (
                <Tooltip title={t('exPendingTip', { count: pending })}>
                  {/* S-EXAM(P2): 徽标可点，直达该场成绩弹窗，不用再从操作列找「查看成绩」 */}
                  <Tag color="orange" style={{ cursor: 'pointer' }}
                    onClick={() => handleViewResults(record)}>{t('exPendingN', { count: pending })}</Tag>
                </Tooltip>
              )}
              {/* S-EXAM(P2): 截止已过而考试还在(草稿/已发布) —— 学生根本进不来，
                  旧界面只有学生端卡片有红标，教师端要到发布确认单才发现，前置到列表 */}
              {record.status !== 'ended' && record.end_time
                && new Date(String(record.end_time).replace(' ', 'T')) < new Date() && (
                <Tooltip title={t('exWindowExpiredTip')}>
                  <Tag color="red">{t('exWindowExpired')}</Tag>
                </Tooltip>
              )}
            </Space>
            <div style={{ marginTop: 4 }}>
              <Tag>{t('subject')}：{record.subject || '-'}</Tag>
              <ScopeTag scope={record.target_scope} grade={record.target_grade}
                classes={record.target_class} users={record.target_users} />
              <Text type="secondary" style={{ fontSize: 12 }}>
                {t('exDuration')} {record.duration}{t('minutes')}
                {' · '}{t('questionCount')} {record.question_count ?? 0}
                {' · '}{t('totalScore')} {record.total_score}{t('scoreUnit')}
                {' · '}{record.creator_username || record.creator_name || '-'}
                {' · '}{record.created_at ? record.created_at.slice(0, 16) : '-'}
              </Text>
            </div>
            {record.description && (
              <div style={{ marginTop: 4 }}>
                <Text type="secondary" style={{ fontSize: 12 }}>{record.description}</Text>
              </div>
            )}
          </div>
          <Space size={2} wrap={false} style={{ whiteSpace: 'nowrap' }}>
            {record.status === 'draft' && canEdit && (
              <>
                <Tooltip title={t('editExam')}>
                  <Button type="link" size="small" icon={<EditOutlined />}
                    onClick={() => handleEdit(record)} />
                </Tooltip>
                <Tooltip title={t('manageQuestions')}>
                  <Button type="link" size="small" icon={<OrderedListOutlined />}
                    onClick={() => handleManageQuestions(record)} />
                </Tooltip>
                <Tooltip title={t('composeExam')}>
                  <Button type="link" size="small" icon={<RobotOutlined />}
                    style={{ color: '#722ed1' }}
                    onClick={() => handleComposeExam(record.id)} />
                </Tooltip>
                {/* S-EXAM: 一按即发 → 发布前确认单（体检/时间窗/通知人数/Word 预览） */}
                <Tooltip title={t('publish')}>
                  <Button type="link" size="small" icon={<PlayCircleOutlined />}
                    style={{ color: '#52c41a' }} onClick={() => void openPublishCheck(record)} />
                </Tooltip>
                <Popconfirm title={t('confirmDelete')} onConfirm={() => handleDelete(record.id)}
                  okText={t('confirm')} cancelText={t('cancel')}>
                  <Tooltip title={t('deleteExam')}>
                    <Button type="link" size="small" danger icon={<DeleteOutlined />} />
                  </Tooltip>
                </Popconfirm>
              </>
            )}
            {record.status === 'published' && canEdit && (
              <>
                <Tooltip title={t('manageQuestions')}>
                  <Button type="link" size="small" icon={<OrderedListOutlined />}
                    onClick={() => handleManageQuestions(record)} />
                </Tooltip>
                <Tooltip title={t('exportPaper')}>
                  <Button type="link" size="small" icon={<FileTextOutlined />}
                    style={{ color: '#1677ff' }}
                    onClick={() => handleExportPaper(record.id)} />
                </Tooltip>
                <Tooltip title={t('reviewExam')}>
                  <Button type="link" size="small" icon={<BarChartOutlined />}
                    onClick={() => handleViewResults(record)} />
                </Tooltip>
                {/* S-EXAM(P1): 误发布救急 —— 零答卷才能撤回为草稿，后端二次校验 */}
                <Popconfirm title={t('confirmUnpublish')} description={t('unpublishDesc')}
                  onConfirm={() => handleUnpublish(record.id)} okText={t('confirm')} cancelText={t('cancel')}>
                  <Tooltip title={t('unpublish')}>
                    <Button type="link" size="small" icon={<UndoOutlined />} />
                  </Tooltip>
                </Popconfirm>
                <Popconfirm title={t('confirmEnd')} description={t('endDesc')}
                  onConfirm={() => handleEnd(record.id)} okText={t('end')} cancelText={t('cancel')}>
                  <Tooltip title={t('endExam')}>
                    <Button type="link" size="small" icon={<PauseCircleOutlined />}
                      style={{ color: '#ff4d4f' }} />
                  </Tooltip>
                </Popconfirm>
              </>
            )}
            {record.status === 'ended' && canEdit && (
              <>
                <Tooltip title={t('exportPaper')}>
                  <Button type="link" size="small" icon={<FileTextOutlined />}
                    style={{ color: '#1677ff' }}
                    onClick={() => handleExportPaper(record.id)} />
                </Tooltip>
                <Tooltip title={t('reviewExam')}>
                  <Button type="link" size="small" icon={<BarChartOutlined />}
                    onClick={() => handleViewResults(record)} />
                </Tooltip>
                <Popconfirm title={t('confirmDelete')} onConfirm={() => handleDelete(record.id)}
                  okText={t('confirm')} cancelText={t('cancel')}>
                  <Tooltip title={t('deleteExam')}>
                    <Button type="link" size="small" danger icon={<DeleteOutlined />} />
                  </Tooltip>
                </Popconfirm>
              </>
            )}
            {/* 重置数据：与活动状态无关（草稿/已发布/已结束都可），属主与角色由服务端校验 */}
            {canEdit && (
              <ResetActivityButton activityType="exam" activityId={record.id}
                iconOnly stopPropagation onSuccess={loadExams} />
            )}
          </Space>
        </div>
      </Card>
    )
  }

  // ── 卡片（学生视图）──
  const renderExamCardStudent = (record: ExamInfo) => {
    const attempt: any = record.my_attempt
    const ended = record.status === 'ended'
    const grading = !!attempt?.grading
    // 卡片整块可点：未交卷 → 去答题；已交卷/已结束 → 看详情；判分中不给入口
    const onCardClick = () => {
      if (grading) return
      if (ended || (attempt && attempt.status === 'submitted')) {
        if (attempt) handleViewMyDetail(attempt)
        return
      }
      handleTakeExam(record.id)
    }
    const overdue = record.end_time && new Date(String(record.end_time).replace(' ', 'T')) < new Date()
    return (
      <Card size="small" hoverable={!grading} style={{ marginBottom: 8, cursor: grading ? 'default' : 'pointer' }}
        onClick={onCardClick}>
        <div className="page-header-flex stack-row"
          style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'flex-start', gap: 12 }}>
          <div style={{ flex: 1, minWidth: 0 }}>
            <Space size={8} align="center" wrap>
              <Text strong>{record.title}</Text>
              {ended && <Tag color="red">{t('ended')}</Tag>}
              {attempt?.status === 'in_progress' && <Tag color="processing">{t('inProgress')}</Tag>}
            </Space>
            <div style={{ marginTop: 4 }}>
              <Tag>{t('subject')}：{record.subject || '-'}</Tag>
              <Tag color="blue">{record.creator_username || record.creator_name || '-'}</Tag>
              {/* 截止时间只在真设了时才出现（同旧列的取舍） */}
              {record.end_time && (
                <Tag color={overdue ? 'red' : 'default'}>{t('exDeadline')}：{String(record.end_time).slice(0, 16)}</Tag>
              )}
              {/* 我的状态：未参加 / 已交卷 / 判分中 / 得分 */}
              {!attempt ? (
                <Tag>{t('exNotAttempted')}</Tag>
              ) : grading ? (
                <>
                  <Tag color="processing">{t('exMySubmitted')}</Tag>
                  <Tag color="blue">{t('exGradingPending')}</Tag>
                </>
              ) : attempt.status === 'submitted' ? (
                (() => {
                  const pct = toPercent(attempt.score, attempt.total_score || record.total_score)
                  const passed = pct >= toPercent(record.pass_score || 60, record.total_score || 100)
                  return (
                    <>
                      <Typography.Text strong color={percentStatus(pct)} style={{ whiteSpace: 'nowrap' }}>
                        {pct}/100
                      </Typography.Text>
                      {passed
                        ? <Tag color="green">{t('pass')}</Tag>
                        : <Tag color="red">{t('fail')}</Tag>}
                    </>
                  )
                })()
              ) : null}
              <Text type="secondary" style={{ fontSize: 12 }}>
                {t('exDuration')} {record.duration}{t('minutes')}
                {' · '}{t('questionCount')} {record.question_count ?? 0}
                {' · '}{t('totalScore')} {record.total_score}{t('scoreUnit')}
              </Text>
            </div>
          </div>
          <span onClick={(e) => e.stopPropagation()}>
            <Space size={2} wrap={false} style={{ whiteSpace: 'nowrap' }}>
              {grading ? (
                <Text type="secondary" style={{ fontSize: 12 }}>{t('exGradingPending')}</Text>
              ) : ended ? (
                attempt ? (
                  <Tooltip title={t('reviewExam')}>
                    <Button size="small" icon={<BarChartOutlined />}
                      onClick={() => handleViewMyDetail(attempt)} />
                  </Tooltip>
                ) : (
                  <Tag>{t('ended')}</Tag>
                )
              ) : attempt?.status === 'submitted' ? (
                <>
                  <Button type="primary" size="small" icon={<PlayCircleOutlined />}
                    onClick={() => handleTakeExam(record.id)}>
                    {t('retake')}
                  </Button>
                  <Tooltip title={t('reviewExam')}>
                    <Button size="small" icon={<BarChartOutlined />}
                      onClick={() => handleViewMyDetail(attempt)} />
                  </Tooltip>
                </>
              ) : attempt?.status === 'in_progress' ? (
                <Button type="primary" size="small" icon={<PlayCircleOutlined />}
                  onClick={() => handleTakeExam(record.id)}>
                  {t('continueExam')}
                </Button>
              ) : (
                <Button type="primary" size="small" icon={<PlayCircleOutlined />}
                  onClick={() => handleTakeExam(record.id)}>
                  {t('startExam')}
                </Button>
              )}
            </Space>
          </span>
        </div>
      </Card>
    )
  }

  // ── 创建表单初始值 ──
  const createInitialValues = {
    subject: subjectDefault || subjects[0] || '',
    duration: 45,
    total_score: 100,
    pass_score: 60,
    shuffle_questions: true,
    shuffle_options: true,
    show_result_immediately: false,
    max_attempts: 1,
    activityScope: {
      target_scope: 'teacher_classes',
      target_grade: '',
      target_class: '',
      target_users: '',
    } as ActivityScopeValue,
  }

  return (
    <Layout style={{ height: 'calc(100vh - 112px)', background: 'var(--bg-container)', borderRadius: 8, overflow: 'auto', padding: 24 }}>
      <Space orientation="vertical" style={{ width: '100%' }} size={16}>
        {/* ── 统一页面头：标题 / 副标题 / 主次操作 ── */}
        <PageHeader
          icon={<FileTextOutlined />}
          title={t('title')}
          subtitle={isStudent ? t('studentDesc') : t('teacherDesc')}
          style={{ marginBottom: 0 }}
          extra={(
            <>
              {/* 考试发布：AI 组卷、错题讲解与自动判分 */}
              <AiRuntimeChips density="compact" />
              <Button icon={<ReloadOutlined />} onClick={loadExams} loading={loading}>
                {t('refresh')}
              </Button>
              {isTeacherOrAdmin && (
                <Tooltip title={t('paperHealthDesc')}>
                  <Button icon={<SafetyCertificateOutlined />}
                    onClick={openPaperHealth}>{t('paperHealth')}</Button>
                </Tooltip>
              )}
              {isTeacherOrAdmin && (
                <Button icon={<RobotOutlined />} onClick={() => setAiCreateOpen(true)}>
                  {t('aiCreate')}
                </Button>
              )}
              {isTeacherOrAdmin && (
                <Button type="primary" icon={<PlusOutlined />}
                  onClick={() => { setCreateModal(true); createForm.resetFields() }}>
                  {t('createExam')}
                </Button>
              )}
            </>
          )}
        />

        {/* ── 搜索 + 筛选（长的行自动换行，不做横向滚动） ── */}
        <Row gutter={[12, 8]} align="middle">
          <Col xs={24} sm={12} md={6}>
            <Input.Search allowClear placeholder={t('exSearchPh')} style={{ width: '100%' }}
              defaultValue={keyword}
              onSearch={(v) => { setKeyword(v); setPage(1); loadExams() }}
              onChange={(e) => {
                // 清空搜索框时也要把结果还原（onSearch 在点小叉时不触发）
                if (!e.target.value && keyword) { setKeyword(''); setPage(1) }
              }} />
          </Col>
          <Col>
            <Typography.Text type="secondary" style={{ fontSize: 13 }}>{t('status')}：</Typography.Text>
          </Col>
          <Col>
            {/* 状态改成并排的分类按钮：比下拉少一次点击，也一眼看得出有几类 */}
            <Segmented value={statusFilter || 'all'}
              onChange={(v) => { setStatusFilter(v === 'all' ? undefined : String(v)); setPage(1) }}
              options={[
                { value: 'all', label: t('all') },
                ...(isStudent ? [] : [{ value: 'draft', label: t('draft') }]),
                { value: 'published', label: t('published') },
                { value: 'ended', label: t('ended') },
              ]} />
          </Col>
          <Col xs={12} sm={6} md={3}>
            <Select allowClear placeholder={t('subject')} style={{ width: '100%' }}
              value={subjectFilter}
              onChange={(val) => { setSubjectFilter(val); setPage(1) }}>
              {subjects.map(s => <Option key={s} value={s}>{s}</Option>)}
            </Select>
          </Col>
          {(statusFilter || subjectFilter || keyword) && (
            <Col>
              <Button size="small" onClick={() => {
                setStatusFilter(undefined); setSubjectFilter(undefined); setKeyword(''); setPage(1)
              }}>{t('clearFilter')}</Button>
            </Col>
          )}
          {isStudent && (
            <Col>
              {/* 学生真正关心的是"我考没考"，而不是考试本身的草稿/发布状态 */}
              <Segmented value={myStatus}
                onChange={(v) => { setMyStatus(v as 'all' | 'todo' | 'done'); setPage(1) }}
                options={[
                  { value: 'all', label: t('exMyAll') },
                  { value: 'todo', label: t('exMyTodo') },
                  { value: 'done', label: t('exMyDone') },
                ]} />
            </Col>
          )}
          {/* 「仅看待批改」是教师/管理员的批阅入口，学生页面不该出现 */}
          {!isStudent && (
            <Col>
              <Checkbox checked={pendingOnly} onChange={(e) => togglePendingOnly(e.target.checked)}>
                <span style={{ fontSize: 13 }}>{t('exPendingOnly')}</span>
              </Checkbox>
            </Col>
          )}

          <Col>
            <Typography.Text type="secondary" style={{ fontSize: 13 }}>
              {!isStudent && pendingOnly ? t('exPendingHint', { count: total }) : t('totalExams', { count: total })}
            </Typography.Text>
          </Col>
        </Row>

        {/* ── 学生：我的成绩标签 ── */}
        {isStudent && (
          <Tabs defaultActiveKey="exams" onChange={(key) => {
            if (key === 'results') loadMyResults()
          }} items={[
            {
              key: 'exams',
              label: <Space><FileAddOutlined />{t('examList')}</Space>,
              children: (
                loading && exams.length === 0 ? (
                  <div style={{ textAlign: 'center', padding: 40 }}><Spin size="large" /></div>
                ) : exams.length === 0 ? (
                  <Empty description={t('noExams')} />
                ) : (
                  <>
                    <RowList items={exams} split={false} renderItem={renderExamCardStudent} />
                    <div style={{ marginTop: 12, textAlign: 'center' }}>
                      <Pagination
                        current={page} pageSize={pageSize} total={total}
                        showSizeChanger showTotal={(total) => t('totalExams', { count: total })}
                        pageSizeOptions={['10', '20', '50']}
                        onChange={(p, ps) => { setPage(p); setPageSize(ps) }}
                        size="small"
                      />
                    </div>
                  </>
                )
              ),
            },
            {
              key: 'results',
              label: <Space><BarChartOutlined />{t('result')}</Space>,
              children: (
                <NarrowTable
                  dataSource={myResults} rowKey="id" loading={myResultsLoading} size="small"
                  cardTitleKey="exam_title" cardPageSize={8}
                  columns={[
                    { title: t('examTitle'), dataIndex: 'exam_title', key: 'exam_title', ellipsis: true },
                    { title: t('subject'), dataIndex: 'exam_subject', key: 'exam_subject', width: 80 },
                    { title: t('publisher'), dataIndex: 'creator_username', key: 'creator_name', width: 90,
                      render: (name: string) => <Tag color="blue">{name || '-'}</Tag> },
                    {
                      title: t('score'), key: 'score', width: 140,
                      render: (_: any, r: any) => {
                        // S-GRADING(P2): 主观题还在后台批改时, 分数是临时值, 不下通过/未通过结论
                        const pend = Number(r.ai_pending || 0)
                        const passed = r.score >= (r.pass_score || 60)
                        return (
                          <Space>
                            <Typography.Text strong
                              style={{ color: pend ? '#1677ff' : (passed ? '#52c41a' : '#ff4d4f'), whiteSpace: 'nowrap' }}>
                              {toPercent(r.score, r.total_score)}/100
                            </Typography.Text>
                            {pend
                              ? <Tag color="blue" style={{ marginInlineEnd: 0 }}>{t('exGradingPending')}</Tag>
                              : (passed
                                ? <Tag color="green" style={{ marginInlineEnd: 0 }}>{t('pass')}</Tag>
                                : <Tag color="red" style={{ marginInlineEnd: 0 }}>{t('fail')}</Tag>)}
                          </Space>
                        )
                      },
                    },
                    {
                      title: t('startTime'), dataIndex: 'submitted_at', key: 'submitted_at', width: 160,
                      render: (t: string) => t ? t.slice(0, 16) : '-',
                    },
                    {
                      title: t('actions'), key: 'actions', width: 200,
                      render: (_: any, r: ExamAttempt) => (
                        <Space>
                          <Button type="link" size="small" icon={<FileOutlined />}
                            onClick={() => handleViewMyDetail(r)}>
                            {t('viewDetail')}
                          </Button>
                          <Button type="link" size="small" icon={<BulbOutlined />}
                            onClick={() => handleExplainWrong(r.exam_id)}>
                            {t('aiExplain')}
                          </Button>
                        </Space>
                      ),
                    },
                  ]}
                  locale={{ emptyText: <Empty description={t('noResults')} /> }}
                />
              ),
            },
          ]} />
        )}

        {/* ── 教师/管理员：考试列表 ── */}
        {!isStudent && (
          loading && exams.length === 0 ? (
            <div style={{ textAlign: 'center', padding: 40 }}><Spin size="large" /></div>
          ) : exams.length === 0 ? (
            <Empty description={t('noExams')} />
          ) : (
            <>
              {examListFiltered && (
                <Alert type="info" showIcon style={{ marginBottom: 8 }} title={t('dragSortFilterHint')} />
              )}
              {total > exams.length && (
                <Alert type="warning" showIcon style={{ marginBottom: 8 }}
                  title={t('dragSortTruncated', { shown: exams.length, total })} />
              )}
              <Spin spinning={listOrderSaving} tip={t('saving')}>
                <DragSortList items={exams} getId={(exam) => exam.id}
                  renderItem={(exam) => renderExamCardTeacher(exam)}
                  onReorder={handleReorderExams} handleHint={t('dragSortHint')}
                  disabled={examListFiltered} />
              </Spin>
            </>
          )
        )}
      </Space>

      {/* ── AI 创建考试：学科 + 知识点 → 生成模板 → 创建并组卷 ── */}
      <AiExamCreateModal
        open={aiCreateOpen}
        subjects={subjects}
        defaultSubject={subjectDefault}
        onClose={() => { setAiCreateOpen(false); loadExams() }}
        onCreated={(examId) => {
          setAiCreateOpen(false)
          loadExams()
          navigate(`/exam-compose/${examId}`)
        }}
      />

      {/* ── 创建考试弹窗 ── */}
      <Modal mask={{ closable: false }} title={t('createExam')} open={createModal}
        onCancel={() => closeWithDirtyGuard(createForm.isFieldsTouched(), tc, () => setCreateModal(false))}
        onOk={handleCreate} confirmLoading={saving}
        okText={t('createExam')} width={640}>
        <Form form={createForm} layout="vertical"
          initialValues={createInitialValues}>
          <Form.Item label={t('examTitle')} name="title"
            rules={[{ required: true, message: t('examTitleRequired') }]}>
            <Input placeholder={t('examTitlePlaceholder')} />
          </Form.Item>
          <Row gutter={16}>
            <Col span={8}>
              <Form.Item label={t('subject')} name="subject">
                <Select>
                  {subjectOptions.map(s => <Option key={s} value={s}>{s}</Option>)}
                </Select>
              </Form.Item>
            </Col>
            <Col span={8}>
              <Form.Item label={t('duration')} name="duration">
                <InputNumber min={1} max={180} style={{ width: '100%' }} />
              </Form.Item>
            </Col>
            <Col span={8}>
              <Form.Item label={t('maxAttempts')} name="max_attempts">
                <InputNumber min={1} max={10} style={{ width: '100%' }} />
              </Form.Item>
            </Col>
          </Row>
          <Row gutter={16}>
            <Col span={12}>
              <Form.Item label={t('totalScore')} name="total_score">
                <InputNumber min={1} max={1000} style={{ width: '100%' }} />
              </Form.Item>
            </Col>
            <Col span={12}>
              <Form.Item label={t('passScore')} name="pass_score">
                <InputNumber min={0} max={1000} style={{ width: '100%' }} />
              </Form.Item>
            </Col>
          </Row>
          <Form.Item label={t('description')} name="description">
            <TextArea rows={3} placeholder={t('descriptionPlaceholder')} />
          </Form.Item>

          {/* ── 活动目标范围 ── */}
          <Form.Item label={t('activityScope')} name="activityScope" style={{ marginBottom: 16 }}>
            <ActivityScopeSelector
              showAllOption={isTeacherOrAdmin && user?.role === 'admin'}
            />
          </Form.Item>

          <Row gutter={16}>
            <Col span={8}>
              {/* Select 上挂 valuePropName="checked" 是复制粘贴留下的错：Select 不认 checked，
                  控件显示空值、提交时又因 !== false 一律落 true，开关形同虚设 */}
              <Form.Item label={t('shuffleQuestions')} name="shuffle_questions"
                tooltip={t('shuffleQuestionsTip')}>
                <Select>
                  <Option value={true}>{t('yes')}</Option>
                  <Option value={false}>{t('no')}</Option>
                </Select>
              </Form.Item>
            </Col>
            <Col span={8}>
              <Form.Item label={t('shuffleOptions')} name="shuffle_options"
                tooltip={t('shuffleOptionsTip')}>
                <Select>
                  <Option value={true}>{t('yes')}</Option>
                  <Option value={false}>{t('no')}</Option>
                </Select>
              </Form.Item>
            </Col>
            <Col span={8}>
              <Form.Item label={t('showResults')} name="show_result_immediately">
                <Select>
                  <Option value={true}>{t('yes')}</Option>
                  <Option value={false}>{t('no')}</Option>
                </Select>
              </Form.Item>
            </Col>
          </Row>
        </Form>
      </Modal>

      {/* ── 编辑考试弹窗 ── */}
      <Modal mask={{ closable: false }} title={t('editExam')} open={editModal}
        onCancel={() => closeWithDirtyGuard(editForm.isFieldsTouched(), tc, () => setEditModal(false))}
        onOk={handleSaveEdit} confirmLoading={saving}
        okText={t('save')} width={640}>
        <Form form={editForm} layout="vertical">
          <Form.Item label={t('examTitle')} name="title"
            rules={[{ required: true, message: t('examTitleRequired') }]}>
            <Input />
          </Form.Item>
          <Row gutter={16}>
            <Col span={8}>
              <Form.Item label={t('subject')} name="subject">
                <Select>
                  {subjectOptions.map(s => <Option key={s} value={s}>{s}</Option>)}
                </Select>
              </Form.Item>
            </Col>
            <Col span={8}>
              <Form.Item label={t('duration')} name="duration">
                <InputNumber min={1} max={180} style={{ width: '100%' }} />
              </Form.Item>
            </Col>
            <Col span={8}>
              <Form.Item label={t('maxAttempts')} name="max_attempts">
                <InputNumber min={1} max={10} style={{ width: '100%' }} />
              </Form.Item>
            </Col>
          </Row>
          <Row gutter={16}>
            <Col span={12}>
              <Form.Item label={t('totalScore')} name="total_score">
                <InputNumber min={1} max={1000} style={{ width: '100%' }} />
              </Form.Item>
            </Col>
            <Col span={12}>
              <Form.Item label={t('passScore')} name="pass_score">
                <InputNumber min={0} max={1000} style={{ width: '100%' }} />
              </Form.Item>
            </Col>
          </Row>
          <Form.Item label={t('description')} name="description">
            <TextArea rows={3} />
          </Form.Item>
          <Row gutter={16}>
            <Col span={8}>
              <Form.Item label={t('shuffleQuestions')} name="shuffle_questions"
                tooltip={t('shuffleQuestionsTip')}>
                <Select>
                  <Option value={true}>{t('yes')}</Option>
                  <Option value={false}>{t('no')}</Option>
                </Select>
              </Form.Item>
            </Col>
            <Col span={8}>
              <Form.Item label={t('shuffleOptions')} name="shuffle_options"
                tooltip={t('shuffleOptionsTip')}>
                <Select>
                  <Option value={true}>{t('yes')}</Option>
                  <Option value={false}>{t('no')}</Option>
                </Select>
              </Form.Item>
            </Col>
            <Col span={8}>
              <Form.Item label={t('showResults')} name="show_result_immediately">
                <Select>
                  <Option value={true}>{t('yes')}</Option>
                  <Option value={false}>{t('no')}</Option>
                </Select>
              </Form.Item>
            </Col>
          </Row>
        </Form>
      </Modal>

      {/* ── S-EXAM: 发布前确认单 ── */}
      <Modal title={<Space><SafetyCertificateOutlined />{t('publishCheckTitle')}</Space>}
        open={!!pubCheckExam} onCancel={closePubCheck} width={720}
        footer={[
          <Button key="preview" icon={<FileTextOutlined />} disabled={!pubCheck?.structure?.length}
            onClick={() => pubCheckExam && window.open(authedFileUrl(examsApi.getExportPaperUrl(pubCheckExam.id)), '_blank')}>
            {t('previewPaper')}
          </Button>,
          <Button key="manage" icon={<OrderedListOutlined />}
            onClick={() => { const e = pubCheckExam; closePubCheck(); if (e) void handleManageQuestions(e) }}>
            {t('goManageQ')}
          </Button>,
          <Tooltip key="tip" title={pubCheck && !pubCheck.can_publish ? t('publishBlockedTip') : ''}>
            <Button type="primary" icon={<PlayCircleOutlined />} loading={pubPublishing}
              disabled={!pubCheck || !pubCheck.can_publish} onClick={confirmPublish}>
              {t('confirmPublishBtn')}
            </Button>
          </Tooltip>,
        ]}>
        <Spin spinning={!pubCheck}>
          {pubCheck && (
            <>
              {!!pubCheck.blockers?.length && (
                <Alert type="error" showIcon style={{ marginBottom: 10 }} message={t('pbBlockers')}
                  description={<ul style={{ margin: 0, paddingLeft: 18 }}>{pubCheck.blockers.map((b: string, i: number) => <li key={i}>{b}</li>)}</ul>} />
              )}
              {!!pubCheck.warnings?.length && (
                <Alert type="warning" showIcon style={{ marginBottom: 10 }} message={t('pbWarns')}
                  description={<ul style={{ margin: 0, paddingLeft: 18 }}>{pubCheck.warnings.map((w: string, i: number) => <li key={i}>{w}</li>)}</ul>} />
              )}
              {!pubCheck.blockers?.length && !pubCheck.warnings?.length && (
                <Alert type="success" showIcon style={{ marginBottom: 10 }} message={t('pbAllClear')} />
              )}
              <Space wrap size={8} style={{ marginBottom: 10 }}>
                <Tag>{t('duration')}: {pubCheck.duration}</Tag>
                <Tag>{t('pbWindow')}: {String(pubCheck.start_time || '').slice(0, 16) || '-'} ~ {String(pubCheck.end_time || '').slice(0, 16) || '-'}</Tag>
                <Tag color="blue">{t('pbTotals')}: {pubCheck.paper_total}/{pubCheck.target_total}{pubCheck.pass_score ? ` · ${t('passScoreShort')}${pubCheck.pass_score}` : ''}</Tag>
                <Tag color={pubCheck.target_count === 0 ? 'red' : pubCheck.target_count < 0 ? 'orange' : 'green'}>
                  {pubCheck.target_count < 0 ? t('notifyUnknown') : t('willNotifyN', { n: pubCheck.target_count })}
                </Tag>
              </Space>
              <Table dataSource={pubCheck.structure || []} rowKey="type" size="small" pagination={false}
                columns={[
                  { title: t('questionType'), dataIndex: 'label' },
                  { title: t('questionCount'), dataIndex: 'count', width: 90 },
                  { title: t('pbScoreSubtotal'), dataIndex: 'score_total', width: 120 },
                ]} />
            </>
          )}
        </Spin>
      </Modal>

      {/* ── 题目管理弹窗 ── */}
      <Modal title={`${t('manageQuestions')} - ${questionExam?.title || ''}`}
        open={questionModal}
        mask={{ closable: false }}
        onCancel={() => closeQModal()}
        width={960}
        footer={[
          <span key="dirty" style={{ float: 'left', lineHeight: '32px' }}>
            {scoreDirty && (
              <Tag color="orange" style={{ marginRight: 8 }}>⚠️ {t('unsavedScores')}</Tag>
            )}
            {t('paperTotal', { total: currentTotal.toFixed(1), target: expectedTotal.toFixed(1) })}
          </span>,
          <Button key="close" onClick={() => closeQModal()}>{t('close')}</Button>,
        ]}>
        <Spin spinning={qLoading}>
          {/* ── 总分指示器 ── */}
          {examQuestions.length > 0 && (
            <Card size="small" style={{ marginBottom: 12, background: totalBalanced ? '#f6ffed' : '#fff7e6', borderColor: totalBalanced ? '#b7eb8f' : '#ffd591' }}>
              <Space style={{ width: '100%', justifyContent: 'space-between' }}>
                <Space>
                  <Typography.Text strong>{t('currentScore')}：</Typography.Text>
                  <Typography.Text strong style={{
                    fontSize: 18, color: totalBalanced ? '#52c41a' : '#fa8c16'
                  }}>
                    {currentTotal.toFixed(1)}
                  </Typography.Text>
                  <Typography.Text> / {expectedTotal}（{t('targetScore')}）</Typography.Text>
                  {totalBalanced
                    ? <Tag color="green" style={{ marginLeft: 8 }}>✅ {t('scoreBalanced')}</Tag>
                    : <Tag color="orange" style={{ marginLeft: 8 }}>
                        ⚠️ {t('scoreDiff')} {gapText}
                      </Tag>
                  }
                  {scoreDirty && <Tag color="blue" style={{ marginLeft: 8 }}>{t('unsavedScores')}</Tag>}
                </Space>
                <Space>
                  {/* 旧写法在 disabled 里挂了一个永远求值为 false 的条件（把一个内置函数
                      toString 成真值再取反），"分数不平衡就别保存"的本意一行都没生效。
                      现在改为：不平衡也允许保存（服务端会回报缺口），但没改动时不给空点。 */}
                  <Button size="small" icon={<ReloadOutlined />} loading={balancing}
                    onClick={handleAutoBalance}>
                    {t('autoBalance')}
                  </Button>
                  <Button type="primary" size="small" icon={<SaveOutlined />}
                    loading={savingScores} onClick={handleSaveScores}
                    disabled={!scoreDirty}>
                    {t('saveScore')}
                  </Button>
                </Space>
              </Space>
            </Card>
          )}

          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 4 }}>
            <Typography.Title level={5} style={{ fontSize: 14, margin: 0 }}>
              {t('selectedQuestions', { count: examQuestions.length })}
              {examQuestions.length > 0 && (
                <Typography.Text type="secondary" style={{ fontSize: 12, marginLeft: 8, fontWeight: 'normal' }}>
                  {t('editableScoreHint')} · {t('expandQuestionHint')} · {t('dragOrderHint')}
                </Typography.Text>
              )}
            </Typography.Title>
            {examQuestions.length > 0 && (
              <Space size={4}>
                <Button size="small" danger icon={<DeleteOutlined />}
                  disabled={!removeIds.length}
                  onClick={() => removeQuestions(removeIds)}>
                  {t('removeSelectedCount', { count: removeIds.length })}
                </Button>
                <Popconfirm title={t('clearWholePaperConfirm', { count: examQuestions.length })}
                  onConfirm={handleClearPaper} okText={t('confirm')} cancelText={t('cancel')}
                  okButtonProps={{ danger: true }}>
                  <Button size="small" type="text" danger>{t('clearWholePaper')}</Button>
                </Popconfirm>
              </Space>
            )}
          </div>
          {examQuestions.length > 0 && (
            <Space wrap size={4} style={{ marginBottom: 8 }}>
              <Typography.Text type="secondary" style={{ fontSize: 12 }}>
                {t('paperStructure')}：
              </Typography.Text>
              {Object.entries(paperStats.byType).map(([k, v]) => (
                <Tag key={k}>{typeLabel(k)} × {v}</Tag>
              ))}
              <Typography.Text type="secondary" style={{ fontSize: 12, marginLeft: 8 }}>
                {t('difficulty')}：
              </Typography.Text>
              {Object.entries(paperStats.byDiff).map(([k, v]) => (
                <Tag key={k} color={k === 'hard' ? 'red' : k === 'easy' ? 'green' : 'blue'}>
                  {difficultyLabel(k)} × {v}
                </Tag>
              ))}
            </Space>
          )}
          {examQuestions.length === 0 ? (
            <Empty description={t('noQuestionsHint')} />
          ) : (
            <Spin spinning={orderSaving} tip={t('saving')}>
            <Table dataSource={examQuestions} rowKey="id" size="small" pagination={false}
              // 固定表格布局：展开区里出现超宽代码块/公式/表格时，列宽不再被内容撑爆，
              // 长内容在自己容器里横向滚动（旧写法表格实测被撑到 1648px，弹窗只有 960）
              tableLayout="fixed"
              onRow={(_: any, index?: number) => ({
                draggable: examQuestions.length > 1,
                onDragStart: (e: any) => {
                  // 从分值输入框/下拉里起手时不要触发拖拽，否则老师没法选文字改数字
                  const el = e.target as HTMLElement
                  if (el?.closest?.('input, textarea, .ant-select, .ant-input-number')) {
                    e.preventDefault()
                    return
                  }
                  setDragIdx(index ?? null)
                },
                onDragOver: (e: any) => e.preventDefault(),
                onDragEnd: () => setDragIdx(null),
                onDrop: (e: any) => { e.preventDefault(); void handleRowDrop(index ?? 0) },
                style: {
                  cursor: examQuestions.length > 1 ? 'move' : 'default',
                  opacity: dragIdx !== null && dragIdx === index ? 0.35 : 1,
                },
              })}
              rowSelection={{
                selectedRowKeys: removeIds,
                onChange: (keys) => setRemoveIds(keys as number[]),
              }}
              expandable={{
                // 展开即预览：此前弹窗里看不到选项与答案，老师要判断题目好坏只能回题库找
                expandedRowRender: (rec: any) => {
                  const opts = rec.options && typeof rec.options === 'object' ? rec.options : null
                  const correct = String(rec.correct_answer || '').split(',').map((s: string) => s.trim())
                  return (
                    <div className="question-rich-body" style={{ padding: '4px 8px', background: '#fafafa' }}>
                      <Typography.Paragraph style={{ marginBottom: 8 }}>
                        <FormulaRenderer content={rec.question_text} />
                      </Typography.Paragraph>
                      <MediaDisplay svgContent={rec.svg_content} hasSvg={rec.has_svg}
                        mediaFiles={rec.media_files} size="compact" />
                      {opts ? (
                        <div style={{ marginBottom: 8 }}>
                          {Object.entries(opts).map(([k, v]) => (
                            <div key={k} style={{ marginBottom: 2 }}>
                              <strong>{k}.</strong>{' '}
                              <FormulaRenderer content={String(v)} inline />
                              {correct.includes(k) && (
                                <Tag color="success" style={{ marginLeft: 6 }}>{t('xCorrect')}</Tag>
                              )}
                            </div>
                          ))}
                        </div>
                      ) : (
                        <Typography.Text type="secondary">{t('noOptionsHint')}</Typography.Text>
                      )}
                      <Space wrap size={4}>
                        {rec.correct_answer && (
                          <Tag color="success">{t('correctAnsColon')}{rec.correct_answer}</Tag>
                        )}
                        {rec.difficulty && <Tag>{difficultyLabel(rec.difficulty)}</Tag>}
                        {rec.knowledge_points && <Tag color="blue">{rec.knowledge_points}</Tag>}
                      </Space>
                      {!!rec.explanation && (
                        <Typography.Paragraph style={{ marginTop: 8, marginBottom: 0 }}>
                          <strong>{t('explanationColon')}</strong>
                          <FormulaRenderer content={rec.explanation} />
                        </Typography.Paragraph>
                      )}
                    </div>
                  )
                },
              }}
              columns={[
                { title: '#', key: 'index', width: 46,
                  render: (_: any, __: any, idx: number) => (
                    <Space size={2}>
                      <HolderOutlined style={{ color: '#bbb' }} />
                      <span>{idx + 1}</span>
                    </Space>
                  ) },
                { title: t('questionType'), dataIndex: 'type', width: 70,
                  // 题型是后台可配的，硬编码四种会把填空/作文/编程一律显示成"简答"
                  render: (v: string) => <Tag>{typeLabel(v)}</Tag> },
                // S-EXAM(问题2): 两行 clamp + 公式渲染 —— 不再把 $...$ 源码省略成一行
                { title: t('questionText'), dataIndex: 'question_text',
                  render: (v: string) => (
                    <div style={{ display: '-webkit-box', WebkitLineClamp: 2, WebkitBoxOrient: 'vertical', overflow: 'hidden', wordBreak: 'break-word' }}>
                      <FormulaRenderer content={String(v || '')} inline />
                    </div>
                  ) },
                { title: t('scorePerQuestion'), dataIndex: 'question_score', width: 100,
                  render: (_: any, rec: any) => (
                    <InputNumber
                      size="small"
                      min={0.5}
                      max={expectedTotal}
                      step={0.5}
                      value={scoreInputs[String(rec.eq_id)]}
                      onChange={(val) => handleScoreChange(String(rec.eq_id), val)}
                      style={{ width: 80 }}
                      variant="outlined"
                    />
                  ),
                },
                { title: t('actions'), width: 70,
                  render: (_: any, rec: any) => (
                    <Popconfirm title={t('removeQuestionConfirm')} onConfirm={() => handleRemoveQuestion(rec.id)}>
                      <Button type="link" size="small" danger icon={<DeleteOutlined />} />
                    </Popconfirm>
                  ),
                },
              ]}
            />
            </Spin>
          )}

          <Divider />

          {/* ── 智能组卷卡片（合并后：一套条件，规则/AI 双引擎） ── */}
          <Card
            size="small"
            title={<Space><FileAddOutlined />{t('smartSelect')}</Space>}
            style={{ marginBottom: 16, background: '#fafaff', border: '1px solid #1677ff22' }}
            extra={
              <Space size={8}>
                {/* S-EXAM(合并): 原先两张卡共用同一条 召回→配额→入卷→配平 流水线，
                    只差最后一步谁挑题，拆两卡是历史冗余 —— 合并为一卡，引擎就地切换 */}
                {/* W1: 任务在跑时禁切引擎 —— AI 组卷是后台任务+轮询，跑到一半切到规则
                    再点「自动选题」会两个选题并发写同一份卷（入卷有事务去重不会坏数据，
                    但提示交错、分值配平互相覆盖，教师看不出到底哪步干了什么） */}
                <Segmented size="small" value={composeEngine} disabled={aiComposing || autoSelecting}
                  onChange={(v) => setComposeEngine(v as 'rules' | 'ai')}
                  options={[{ value: 'rules', label: t('engineRules') },
                            { value: 'ai', label: t('engineAi') }]} />
                <Button type="primary" size="small"
                  icon={composeEngine === 'ai' ? <RobotOutlined /> : <FileAddOutlined />}
                  loading={composeEngine === 'ai' ? aiComposing : autoSelecting}
                  onClick={() => (composeEngine === 'ai' ? void handleAiCompose() : void handleAutoSelect())}>
                  {composeEngine === 'ai' ? t('aiComposeButton') : t('autoSelect')}
                </Button>
              </Space>
            }
          >
            {/* S-EXAM: 竖排网格（标签在上、控件在下、等宽自适应）—— 旧 inline 排版
                把「选题数量」的标签和输入框挤成两行，控件宽窄不一，整卡看着错乱 */}
            <Form form={autoSelectForm} layout="vertical" size="small" initialValues={{ count: 10 }}
              style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(150px, 1fr))', gap: '2px 12px' }}>
              <Form.Item name="subject" label={t('subject')} style={{ marginBottom: 8 }}>
                <Select allowClear placeholder={t('subjectAny')}>
                  {subjects.map(s => <Option key={s} value={s}>{s}</Option>)}
                </Select>
              </Form.Item>
              <Form.Item name="question_types" label={t('questionType')} style={{ marginBottom: 8 }}>
                <Select allowClear mode="multiple" placeholder={t('questionTypeAny')} maxTagCount={2}>
                  {TYPE_OPTIONS.map(opt => (
                    <Option key={opt.value} value={opt.value}>{opt.label}</Option>
                  ))}
                </Select>
              </Form.Item>
              <Form.Item name="difficulty" label={t('difficulty')} style={{ marginBottom: 8 }}>
                <Select allowClear placeholder={t('difficultyAny')}>
                  <Option value="easy">{t('easy')}</Option>
                  <Option value="medium">{t('medium')}</Option>
                  <Option value="hard">{t('hard')}</Option>
                </Select>
              </Form.Item>
              {/* 下拉选课程知识点 + 手输；多选。两引擎后端都按知识点列表做并集召回
                  （旧单选是"或/与"顾虑下的保守值，实际候选池语义就是并集） */}
              <Form.Item name="knowledge_keyword" label={t('knowledgePoints')} style={{ marginBottom: 8 }}>
                <KnowledgePointSelect
                  subject={autoSelectSubject || ''}
                  placeholder={t('keywordPlaceholder')}
                  style={{ width: '100%' }}
                />
              </Form.Item>
              <Form.Item name="count" label={t('selectCount')} style={{ marginBottom: 8 }}>
                <InputNumber min={1} max={100} style={{ width: '100%' }} />
              </Form.Item>
              {/* 默认不勾：组卷的老行为是"凑不够就只报缺口"，判分链路只碰存量题更稳；
                  勾上后缺额由 AI 出新题，题目照常过入库关口并连知识点边 */}
              <Form.Item name="fill_by_ai" valuePropName="checked"
                style={{ gridColumn: '1 / -1', marginBottom: 4 }}>
                <Checkbox>{t('fillByAi')}</Checkbox>
              </Form.Item>
            </Form>
            {composeEngine === 'ai' && aiComposing && (
              <Typography.Text type="secondary" style={{ fontSize: 12, display: 'block', marginTop: 6 }}>
                <ThunderboltOutlined spin /> {aiComposeNote || t('aiComposing')}
              </Typography.Text>
            )}
            <Typography.Text type="secondary" style={{ fontSize: 12, display: 'block', marginTop: 4 }}>
              {composeEngine === 'ai' ? t('aiComposeHint') : t('smartSelectHint')}
            </Typography.Text>
          </Card>

          <Typography.Title level={5} style={{ fontSize: 14 }}>
            {t('questionBank')}
          </Typography.Title>
          <Space wrap style={{ marginBottom: 8 }}>
            <Select allowClear placeholder={t('subject')} style={{ width: 120 }}
              value={qSubject} onChange={(v) => { setQSubject(v); setQPage(1) }}>
              {subjects.map(s => <Option key={s} value={s}>{s}</Option>)}
            </Select>
            <Select allowClear placeholder={t('questionType')} style={{ width: 110 }}
              value={qType} onChange={(v) => { setQType(v); setQPage(1) }}>
              {TYPE_OPTIONS.map(opt => (
                <Option key={opt.value} value={opt.value}>{opt.label}</Option>
              ))}
            </Select>
            <Select allowClear placeholder={t('difficulty')} style={{ width: 100 }}
              value={qDifficulty} onChange={(v) => { setQDifficulty(v); setQPage(1) }}>
              <Option value="easy">{t('easy')}</Option>
              <Option value="medium">{t('medium')}</Option>
              <Option value="hard">{t('hard')}</Option>
            </Select>
            <KnowledgePointSelect
              multiple={false}
              value={qKp}
              onChange={(v) => { setQKp(String(v || '')); setQPage(1) }}
              subject={qSubject || ''}
              placeholder={t('kpFilter')}
              style={{ width: 180 }}
            />
            <Select style={{ width: 110 }} value={qSort}
              onChange={(v) => { setQSort(v); setQPage(1) }}>
              <Option value="created_at">{t('sortCreatedDesc')}</Option>
              <Option value="updated_at">{t('sortUpdatedDesc')}</Option>
            </Select>
            <Checkbox checked={qHideAdded} onChange={(e) => setQHideAdded(e.target.checked)}>
              {t('hideAddedQs')}
            </Checkbox>
            <Input.Search placeholder={t('searchQuestions')} allowClear
              value={qKeyword}
              onChange={(e) => setQKeyword(e.target.value)}
              onSearch={(val) => { setQKeyword(val); loadAllQuestions(1) }}
              style={{ width: 220 }} />
            <Button type="primary" icon={<PlusOutlined />}
              disabled={selectedQIds.length === 0}
              onClick={handleAddQuestions}>
              {t('addSelected', { count: selectedQIds.length })}
              {hasDuplicatesInSelection && <Typography.Text style={{ marginLeft: 4, fontSize: 11, opacity: 0.8 }}>({t('newCount', { count: newSelectedIds.length })})</Typography.Text>}
            </Button>
          </Space>
          <Table dataSource={qHideAdded ? allQuestions.filter((q: any) => !existingQuestionIds.has(q.id)) : allQuestions} rowKey="id" size="small"
            pagination={{ current: qPage, pageSize: 10, total: qTotal, showSizeChanger: false, showTotal: (total) => t('totalQuestions', { count: total }),
              onChange: (page) => loadAllQuestions(page)
            }}
            rowSelection={{
              selectedRowKeys: selectedQIds,
              onChange: (keys) => setSelectedQIds(keys as number[]),
              getCheckboxProps: (record: any) => ({
                disabled: existingQuestionIds.has(record.id),
              }),
            }}
            columns={[
              { title: t('questionType'), dataIndex: 'type', width: 70,
                render: (t: string) => <Tag>{typeLabel(t)}</Tag> },
              { title: t('questionText'), dataIndex: 'question_text',
                render: (text: string, record: any) => (
                  <div style={{ display: '-webkit-box', WebkitLineClamp: 2, WebkitBoxOrient: 'vertical', overflow: 'hidden', wordBreak: 'break-word', color: existingQuestionIds.has(record.id) ? '#bbb' : undefined }}>
                    {existingQuestionIds.has(record.id) && <Tag color="default" style={{ marginRight: 4, fontSize: 11 }}>{t('added')}</Tag>}
                    {(record.has_svg || record.svg_content) && (
                      <Tooltip title={t('hasFigure')}><PictureOutlined style={{ marginRight: 4, color: '#722ed1' }} /></Tooltip>
                    )}
                    <FormulaRenderer content={String(text || '')} inline />
                  </div>
                ),
              },
              { title: t('knowledgePoints'), dataIndex: 'knowledge_points', width: 150, ellipsis: true },
              { title: t('difficulty'), dataIndex: 'difficulty', width: 70,
                render: (d: string) => <Tag>{difficultyLabel(d)}</Tag> },
            ]}
            onRow={(record: any) => ({
              style: { opacity: existingQuestionIds.has(record.id) ? 0.5 : 1, cursor: existingQuestionIds.has(record.id) ? 'not-allowed' : 'pointer' },
            })}
          />
        </Spin>
      </Modal>

      {/* ── 卷面体检弹窗 ── */}
      <Modal title={<Space><SafetyCertificateOutlined />{t('paperHealth')}</Space>}
        open={healthModal}
        mask={{ closable: false }}
        onCancel={() => setHealthModal(false)}
        width={860}
        footer={[
          <Button key="close" onClick={() => setHealthModal(false)}>{t('close')}</Button>,
          <Button key="dry" icon={<ReloadOutlined />} loading={repairing || healthLoading}
            onClick={() => runRepair(true)}>{t('phDryRun')}</Button>,
          <Popconfirm key="apply" title={t('phApplyConfirm', { n: health?.fixable_count ?? 0 })}
            disabled={!health?.fixable_count}
            onConfirm={() => runRepair(false)} okText={t('confirm')} cancelText={t('cancel')}
            okButtonProps={{ danger: true }}>
            <Button type="primary" danger icon={<CheckCircleOutlined />}
              loading={repairing} disabled={!health?.fixable_count}>
              {t('phApply')}
            </Button>
          </Popconfirm>,
        ]}>
        <Spin spinning={healthLoading}>
          {!health ? null : health.flagged === 0 ? (
            <Alert type="success" showIcon message={t('phNone')} />
          ) : (
            <>
              <Alert type="warning" showIcon style={{ marginBottom: 12 }}
                message={t('phFlagged', { flagged: health.flagged, total: health.total_scanned, fixable: health.fixable_count })}
                description={t('phHint')} />
              <Table dataSource={health.exams} rowKey="exam_id" size="small"
                pagination={false}
                columns={[
                  { title: t('phExam'), dataIndex: 'title', ellipsis: true, width: 200,
                    render: (v: string, r: any) => `#${r.exam_id} ${v}` },
                  { title: t('status'), dataIndex: 'status', width: 80,
                    render: (v: string) => <Tag>{v === 'draft' ? t('ecDraft') : v === 'published' ? t('ecPublished') : t('ecEnded')}</Tag> },
                  { title: t('questionCount'), dataIndex: 'question_count', width: 70 },
                  { title: t('targetScore'), dataIndex: 'target_total', width: 80 },
                  { title: t('phPaperTotal'), dataIndex: 'paper_total', width: 90,
                    render: (v: number, r: any) => (
                      <Typography.Text type={Math.abs(v - r.target_total) > 0.5 ? 'danger' : undefined}>
                        {v}
                      </Typography.Text>
                    ) },
                  { title: t('phProblems'), dataIndex: 'problems',
                    render: (ps: any[]) => (
                      <Space orientation="vertical" size={2}>
                        {ps.map((p) => (
                          <Typography.Text key={p.code} type={p.fixable ? 'warning' : 'danger'}
                            style={{ fontSize: 12 }}>
                            {p.message}{p.fixable ? `（${t('phAutoFixable')}）` : `（${t('phManual')}）`}
                          </Typography.Text>
                        ))}
                      </Space>
                    ) },
                ]}
              />
              {!!repairReport && (
                <Alert style={{ marginTop: 12 }} type={repairReport.dry_run ? 'info' : 'success'}
                  showIcon message={repairReport.message}
                  description={
                    <Space orientation="vertical" size={2}>
                      {(repairReport.results || []).map((x: any) => (
                        <Typography.Text key={x.exam_id} style={{ fontSize: 12 }}>
                          #{x.exam_id} {x.title}: {x.before_total} → {x.after_total}
                          {x.removed_duplicates > 0 ? ` （${t('phRemovedDupes', { n: x.removed_duplicates })}）` : ''}
                        </Typography.Text>
                      ))}
                      {(repairReport.skipped || []).map((s: any) => (
                        <Typography.Text key={s.exam_id} type="warning" style={{ fontSize: 12 }}>
                          #{s.exam_id} {s.title}: {s.reason}
                        </Typography.Text>
                      ))}
                    </Space>
                  }
                />
              )}
            </>
          )}
        </Spin>
      </Modal>

      {/* ── 成绩查看弹窗（E2：概览 / 每题 / 名册 三段；E3：宽度自适应 + 语义色） ── */}
      {/* 标题带上学科：同一场考试在不同学科下常常同名，光看标题分不清 */}
      <Modal title={`${t('result')} - ${resultExam?.title || ''}${resultExam?.subject ? `（${resultExam.subject}）` : ''}`}
        open={resultModal}
        onCancel={() => setResultModal(false)}
        width="min(1040px, 96vw)"
        footer={[
          <ReviewEntryButton key="review" sourceType="exam" sourceId={resultExam?.id || 0} />,
          // 底部这一个入口是「全班维度」：挑错误率最高的题给讲评稿，可存 Word；
          // 成绩 Excel 导出在「名册」页签就地下载，两者不再同名
          <Tooltip key="wrongAna" title={t('wrongAnaTip')}>
            <Button icon={<BulbOutlined />} loading={waLoading} onClick={() => void handleWrongAnalysis()}>
              {t('wrongAnaTitle')}
            </Button>
          </Tooltip>,
          <Button key="refresh" icon={<ReloadOutlined />} loading={resultLoading}
            onClick={() => { void refreshResults() }}>{t('refresh')}</Button>,
          <Button key="close" onClick={() => setResultModal(false)}>{t('close')}</Button>,
        ]}>
        {!resultData && !resultLoading ? (
          <Empty description={t('exLoadResultsFailed')}>
            <Button type="primary" onClick={() => resultExam && handleViewResults(resultExam)}>{t('retry')}</Button>
          </Empty>
        ) : (
        <Spin spinning={resultLoading}>
          {resultData && (() => {
            const st: any = resultData.statistics || {}
            const attempts: any[] = resultData.attempts || []
            const absent: any[] = resultData.absent || []
            const pendingCount = Number(st.pending_count || 0)
            const passScore = Number(st.pass_score || 60)
            // 排名：后端已按分数降序返回，这里给一个稳定的名次映射（批改中的名次是临时的）
            const rankMap = new Map<string, number>()
            attempts.forEach((r: any, i: number) => rankMap.set(r.student_username, i + 1))
            const kw = resultSearch.trim().toLowerCase()
            const rows = attempts.filter((r: any) => {
              if (kw && ![r.student_username, r.student_name, r.grade, r.class_name]
                .some((x: any) => String(x || '').toLowerCase().includes(kw))) return false
              if (resultFilter === 'pending') return !!r.grading_pending
              if (resultFilter === 'failed') return !r.grading_pending && Number(r.score || 0) < passScore
              if (resultFilter === 'absent') return false
              return true
            })
            return (
              <>
                <Tabs activeKey={resultTab} onChange={setResultTab} items={[
                  {
                    key: 'overview', label: t('exTabOverview'),
                    children: (
                      <>
                        <Row gutter={[16, 12]} style={{ marginBottom: 12 }}>
                          <Col xs={12} sm={8} md={4}>
                            <Statistic title={t('exSubmitted')} value={st.submitted_count ?? 0} />
                          </Col>
                          <Col xs={12} sm={8} md={4}>
                            <Statistic title={t('exGradedCount')} value={st.graded_count ?? 0}
                              suffix={pendingCount > 0 ? `/ ${st.submitted_count}` : undefined} />
                          </Col>
                          <Col xs={12} sm={8} md={4}>
                            <Statistic title={t('average')} value={st.avg_score ?? 0} precision={1}
                              suffix={`/ ${st.total_score ?? 0}`} />
                          </Col>
                          <Col xs={12} sm={8} md={4}>
                            <Statistic title={t('exAvgRate')} value={st.avg_rate ?? '-'} suffix="%" precision={1} />
                          </Col>
                          <Col xs={12} sm={8} md={4}>
                            <Statistic title={t('passRate')} value={st.pass_rate ?? '-'} suffix="%" precision={1} />
                          </Col>
                          <Col xs={12} sm={8} md={4}>
                            <div style={{ fontSize: 12, color: 'var(--text-tertiary)' }}>
                              {t('exMaxScore')}: {st.max_score ?? '-'} · {t('exMinScore')}: {st.min_score ?? '-'}
                            </div>
                            <div style={{ fontSize: 12, color: 'var(--text-tertiary)' }}>
                              {t('exPassCount')}: {st.pass_count ?? 0}/{st.graded_count ?? 0}
                            </div>
                          </Col>
                        </Row>
                        <Space size={6} wrap style={{ marginBottom: 12 }}>
                          {pendingCount > 0 && (
                            <Tag color="blue">{t('exPendingNotCounted', { count: pendingCount })}</Tag>
                          )}
                          {Number(st.pending_review_total || 0) > 0 && (
                            <Tag color="orange">{t('exPendingReviewN', { count: st.pending_review_total })}</Tag>
                          )}
                          {Number(st.pending_ai_total || 0) > 0 && (
                            <Popconfirm title={t('exGradeNowConfirm')} onConfirm={() => handleGradeNow()}>
                              <Button size="small" type="primary" ghost icon={<ThunderboltOutlined />}
                                loading={gradingNow}>{t('exGradeNow')}</Button>
                            </Popconfirm>
                          )}
                          {/* 这一对是「整场分析」：生成 + 把同一份报告存成 Word，说明写清各自产物 */}
                          <Tooltip title={t('exAiAnalyzeTip')}>
                            <Button size="small" icon={<RobotOutlined />} loading={examAiLoading}
                              onClick={() => handleExamAiAnalysis(!!(examAiReport || examAiCached))}>
                              {examAiReport ? t('aiReAnalyze') : t('exAiAnalyze')}
                            </Button>
                          </Tooltip>
                          <Tooltip title={examAiReport || examAiCached ? t('exAiReportWordTip') : t('exAiReportNeedFirst')}>
                            <span style={{ display: 'inline-block', cursor: examAiReport || examAiCached ? 'default' : 'not-allowed' }}>
                              <Button size="small" icon={<DownloadOutlined />} disabled={!examAiReport && !examAiCached}
                                onClick={() => void downloadAuthedFile(`/api/analytics/exam/${resultExam?.id}/report/export`, 'exam-ai-report.docx')}>
                                {t('exAiReportWord')}
                              </Button>
                            </span>
                          </Tooltip>
                        </Space>
                        {examAiReport ? (
                          <Card size="small" title={<Space><RobotOutlined />{t('exAiAnalyze')}</Space>}>
                            {examAiCached && (
                              <div style={{ marginBottom: 6 }}>
                                <Typography.Text type="secondary" style={{ fontSize: 12 }}>{t('aiAnalyzeCached')}</Typography.Text>
                              </div>
                            )}
                            <div className="markdown-content">
                              <FormulaRenderer content={examAiReport} />
                            </div>
                          </Card>
                        ) : (
                          <Typography.Text type="secondary" style={{ fontSize: 12 }}>{t('exAiHint')}</Typography.Text>
                        )}
                      </>
                    ),
                  },
                  {
                    key: 'questions', label: t('exTabQuestions'),
                    children: (
                      <Table
                        dataSource={resultData.question_stats || []}
                        rowKey="qid"
                        size="small"
                        tableLayout="fixed"
                        pagination={false}
                        locale={{ emptyText: t('noQuestionData') }}
                        expandable={{
                          expandedRowRender: (r: any) => (
                            <div className="question-rich-body">
                              {r.options && Object.keys(r.options).length > 0 && (
                                <div style={{ marginBottom: 4 }}>
                                  {Object.entries(r.options).map(([k, v]: any) => (
                                    <div key={k} style={{ fontSize: 12, color: 'var(--text-secondary)', whiteSpace: 'pre-wrap', wordBreak: 'break-word' }}>
                                      {k}. <FormulaRenderer content={v} inline />
                                    </div>
                                  ))}
                                </div>
                              )}
                              <Space size={8} wrap>
                                {String(r.correct_answer || '').length > 30 ? (
                                  /* E2: 填空/作文的长答案塞 Tag 会撑爆一行 —— 超 30 字独立成行换行展示 */
                                  <Typography.Paragraph style={{ margin: 0, maxWidth: 640, whiteSpace: 'pre-wrap', wordBreak: 'break-word' }}>
                                    <Typography.Text type="secondary">{t('correctAnsLabel')}：</Typography.Text>
                                    <FormulaRenderer content={String(r.correct_answer || '')} />
                                  </Typography.Paragraph>
                                ) : (
                                  <Tag color="blue">{t('correctAnsLabel')}: {r.correct_answer}</Tag>
                                )}
                                {r.knowledge_points && <Tag>{r.knowledge_points}</Tag>}
                                <Typography.Text type="secondary" style={{ fontSize: 12 }}>
                                  {t('exQuestionScoreCol')}: {r.question_score}
                                </Typography.Text>
                              </Space>
                            </div>
                          ),
                        }}
                        columns={[
                          { title: '#', key: 'idx', width: 56, render: (_: any, __: any, i: number) => i + 1 },
                          {
                            title: t('exQuestionCol'), key: 'q',
                            render: (_: any, r: any) => (
                              <Tooltip title={<div style={{ maxWidth: 460 }}><FormulaRenderer content={r.question_text} /></div>}>
                                <div style={{ display: '-webkit-box', WebkitLineClamp: 2, WebkitBoxOrient: 'vertical', overflow: 'hidden' }}>
                                  <FormulaRenderer content={r.question_text} inline />
                                </div>
                              </Tooltip>
                            ),
                          },
                          {
                            title: t('accuracy'), dataIndex: 'correct_rate', width: 168,
                            render: (v: number, r: any) => (
                              <Space size={6}>
                                <Progress type="circle" percent={Math.round(Number(v) || 0)} size={30}
                                  strokeColor={percentColor(Number(v) || 0)} format={(p) => `${p}%`} />
                                <Typography.Text type="secondary" style={{ fontSize: 12 }}>
                                  {r.correct_count}/{r.total_count}
                                  {r.pending_count > 0 ? ` (+${r.pending_count} ${t('exGradingPending')})` : ''}
                                </Typography.Text>
                              </Space>
                            ),
                          },
                        ] as any}
                      />
                    ),
                  },
                  {
                    key: 'roster', label: `${t('exTabRoster')} (${attempts.length})`,
                    children: (
                      <>
                        <Space style={{ marginBottom: 8 }} wrap>
                          <Input allowClear size="small" style={{ width: 220 }}
                            placeholder={t('exSearchStudent')} value={resultSearch}
                            onChange={(e) => setResultSearch(e.target.value)} />
                          <Radio.Group size="small" value={resultFilter} onChange={(e) => setResultFilter(e.target.value)}>
                            <Radio.Button value="all">{t('exFilterAll')}</Radio.Button>
                            <Radio.Button value="pending">{t('exFilterPending')}</Radio.Button>
                            <Radio.Button value="failed">{t('exFilterFailed')}</Radio.Button>
                            <Radio.Button value="absent">{t('exFilterAbsent', { count: absent.length })}</Radio.Button>
                          </Radio.Group>
                          <Typography.Text type="secondary" style={{ fontSize: 12 }}>
                            {t('exTotalStudents', { count: rows.length })}
                          </Typography.Text>
                          {/* 名册就是这张成绩表：导出明细放这儿，就地下载 */}
                          <Tooltip title={t('exportReportTip')}>
                            <Button size="small" icon={<DownloadOutlined />} disabled={!resultExam?.id}
                              onClick={() => void downloadAuthedFile(`/api/export/exam/${resultExam?.id}`, 'exam-report.xlsx')}>{t('exportReport')}</Button>
                          </Tooltip>
                        </Space>
                        <Table
                          dataSource={rows}
                          rowKey="id" size="small"
                          pagination={{ pageSize: 20, showSizeChanger: true, showTotal: (n: number) => t('exTotalStudents', { count: n }) }}
                          columns={[
                            { title: t('exRank'), key: 'rank', width: 56,
                              render: (_: any, r: any) => rankMap.get(r.student_username) ?? '-' },
                            { title: t('exName'), key: 'student', width: 128, ellipsis: true,
                              render: (_: any, r: any) => (
                                <div>
                                  <div>{r.student_name || '-'}</div>
                                  <div style={{ fontSize: 12, color: 'var(--text-tertiary)' }}>{r.student_username}</div>
                                </div>
                              ) },
                            { title: t('exGradeClass'), key: 'grade_class', width: 116,
                              render: (_: any, r: any) => (
                                <ScopeTag variant="text" grade={r.grade} classes={String(r.class_name ?? '')} />
                              ) },
                            { title: t('score'), key: 'score', width: 132,
                              sorter: (a: any, b: any) => Number(a.score || 0) - Number(b.score || 0),
                              render: (_: any, r: any) => {
                                if (r.grading_pending) {
                                  return <Tooltip title={t('exPendingNotCounted', { count: 1 })}>
                                    <Tag color="blue">{t('exGradingPending')}</Tag>
                                  </Tooltip>
                                }
                                const pct = Number(r.percentage ?? toPercent(r.score, r.total_score))
                                const total = Number(r.total_score ?? 0)
                                // 得分列就写得分（卷面分 / 满分），得分率放副行 ——
                                // 不再用「原始 x/y」这类注解（2026-10-16 口径统一）
                                return (
                                  <div>
                                    <Typography.Text strong color={percentStatus(pct)}>
                                      {total > 0 ? `${r.score ?? 0} / ${total}` : `${r.score ?? 0}`}
                                    </Typography.Text>
                                    <div style={{ fontSize: 12, color: 'var(--text-tertiary)' }}>
                                      {pct}%
                                    </div>
                                  </div>
                                )
                              } },
                            { title: t('exGradingState'), key: 'grading_state', width: 104,
                              render: (_: any, r: any) => {
                                if (r.teacher_reviewed) return <Tag color="green">{t('exGradedByTeacher')}</Tag>
                                if (r.pending_ai) return <Tag color="blue">{t('exGradingPendingN', { count: r.pending_ai })}</Tag>
                                if (r.pending_review) return <Tag color="orange">{t('exPendingReviewN', { count: r.pending_review })}</Tag>
                                return <Tag color="green">{t('exGradedDone')}</Tag>
                              } },
                            { title: t('submittedAt'), dataIndex: 'submitted_at', key: 'submitted_at', width: 138,
                              ellipsis: true, render: (v: string) => v ? v.slice(0, 16) : '-' },
                          ] as any}
                          expandable={{
                            expandedRowRender: (record: any) => <StudentExamDetail
                              examId={resultExam?.id ?? 0}
                              attemptId={record.id}
                              studentName={record.student_name}
                              showReview={true}
                            />,
                            rowExpandable: () => true,
                          }}
                        />
                        {absent.length > 0 && (
                          <Card size="small" style={{ marginTop: 12 }}
                            title={<Space><WarningOutlined />{t('exAbsentList', { count: absent.length })}</Space>}>
                            <Table
                              dataSource={absent} rowKey="student_username" size="small"
                              pagination={absent.length > 20 ? { pageSize: 20, showSizeChanger: true } : false}
                              columns={[
                                { title: t('exName'), dataIndex: 'student_name', width: 140, ellipsis: true },
                                { title: t('exStudentId'), dataIndex: 'student_username', width: 140, ellipsis: true },
                                { title: t('exGradeClass'), key: 'gc', width: 140,
                                  render: (_: any, r: any) => (
                                    <ScopeTag variant="text" grade={r.grade} classes={String(r.class_name ?? '')} />
                                  ) },
                              ] as any}
                            />
                          </Card>
                        )}
                      </>
                    ),
                  },
                ]} />
              </>
            )
          })()}
        </Spin>
        )}
      </Modal>

      {/* ── 学生端：我的错题讲解（逐题） ── */}
      <Modal title={<><BulbOutlined style={{ color: '#faad14' }} /> {t('aiExplainTitle')} - {explainData?.exam_title || t('loading')}</>}
        open={explainModal}
        onCancel={() => { if (explainLoading) return; setExplainModal(false) }}
        width={800}
        footer={explainLoading ? null : (
          <Space>
            <Tooltip title={explainData ? t('explainExportTip') : t('explainExportNeed')}>
              <span style={{ display: 'inline-block', cursor: explainData ? 'default' : 'not-allowed' }}>
                <Button icon={<DownloadOutlined />} disabled={!explainData}
                  onClick={() => void downloadAuthedFile(`/api/exams/${explainExamId || resultExam?.id}/explain-wrong/export`, 'explain-wrong.docx')}>
                  {t('explainExport')}
                </Button>
              </span>
            </Tooltip>
            <Button onClick={() => setExplainModal(false)}>{t('close')}</Button>
          </Space>
        )}
      >
        {explainLoading ? (
          <div style={{ textAlign: 'center', padding: '60px 0' }}>
            <Spin size="large" />
            <div style={{ marginTop: 16, color: 'var(--text-secondary)' }}>{t('aiAnalyzing')}</div>
          </div>
        ) : explainData ? (
          <div style={{ maxHeight: '70vh', overflow: 'auto' }}>
            {explainData.total_wrong === 0 ? (
              <Typography.Text type="success" style={{ fontSize: 16 }}>
                <CheckCircleOutlined /> {t('noWrongAnswers')}
              </Typography.Text>
            ) : (
              <Typography.Text type="secondary" style={{ display: 'block', marginBottom: 16 }}>
                {t('totalWrong')} {explainData.total_wrong} {t('questions')}
              </Typography.Text>
            )}
            {explainData.explanations.map((exp: any, idx: number) => (
              <Card key={idx} size="small" style={{ marginBottom: 12 }}
                title={<Space><Tag color="error">{t('wrongQuestion')} {idx + 1}</Tag><FormulaRenderer content={exp.question_text} /></Space>}>
                {exp.error ? (
                  <Typography.Text type="danger">{exp.error}</Typography.Text>
                ) : (
                  <div className="markdown-content">
                    <FormulaRenderer content={exp.explanation} />
                  </div>
                )}
              </Card>
            ))}
          </div>
        ) : null}
      </Modal>

      {/* ── 全班错因讲评弹窗：Markdown 讲评稿 + 导出 Word ── */}
      <Modal title={<><BulbOutlined style={{ color: '#faad14' }} /> {t('wrongAnaTitle')} - {resultExam?.title || ''}</>}
        open={waOpen}
        onCancel={() => { if (waLoading) return; setWaOpen(false) }}
        width={820}
        footer={waLoading ? null : (
          <Space>
            <Tooltip title={waText ? t('wrongAnaExportTip') : t('wrongAnaExportNeed')}>
              <span style={{ display: 'inline-block', cursor: waText ? 'default' : 'not-allowed' }}>
                <Button icon={<DownloadOutlined />} disabled={!waText}
                  onClick={() => void downloadAuthedFile(`/api/exams/${resultExam?.id}/wrong-analysis/export`, 'wrong-analysis.docx')}>
                  {t('wrongAnaExport')}
                </Button>
              </span>
            </Tooltip>
            <Button icon={<ReloadOutlined />} onClick={() => void handleWrongAnalysis()}>{t('wrongAnaRegenerate')}</Button>
            <Button onClick={() => setWaOpen(false)}>{t('close')}</Button>
          </Space>
        )}
      >
        {waLoading ? (
          <div style={{ textAlign: 'center', padding: '60px 0' }}>
            <Spin size="large" />
            <div style={{ marginTop: 16, color: 'var(--text-secondary)' }}>{t('wrongAnaLoading')}</div>
          </div>
        ) : waText ? (
          <div style={{ maxHeight: '70vh', overflow: 'auto' }}>
            {!!waCount && (
              <Typography.Text type="secondary" style={{ display: 'block', marginBottom: 12 }}>
                {t('wrongAnaCount', { n: waCount })}
              </Typography.Text>
            )}
            <div className="markdown-content"><FormulaRenderer content={waText} /></div>
          </div>
        ) : null}
      </Modal>

      {/* ── 答题详情弹窗（学生查看） ── */}
      <Modal title={`${t('detailTitle')}${detailAttempt?.exam_title ? ` - ${detailAttempt.exam_title}${detailAttempt.exam_subject ? `（${detailAttempt.exam_subject}）` : ''}` : ''}`}
        open={detailModal}
        onCancel={() => setDetailModal(false)}
        width={800}
        footer={<Button onClick={() => setDetailModal(false)}>{t('close')}</Button>}
      >
        <Spin spinning={detailLoading}>
          {detailData ? (
            <div style={{ maxHeight: '70vh', overflow: 'auto' }}>
              {detailData.attempt ? (
                <>
              <Card size="small" style={{ marginBottom: 16 }}>
                <Space wrap>
                  <Statistic title={t('score')} value={detailData.attempt.score} suffix={`/ ${detailData.attempt.total_score}`}
                    styles={{ content: { color: detailData.attempt.score >= (detailData.attempt.total_score || 100) * 0.6 ? '#52c41a' : '#ff4d4f' } }} />
                  {Number(detailData.attempt?.pending_ai || 0) > 0 && (
                    <Tag color="blue">{t('exGradingPendingN', { count: detailData.attempt.pending_ai })}</Tag>
                  )}
                </Space>
              </Card>
              {(!detailData.questions || detailData.questions.length === 0) ? (
                <Typography.Text type="secondary">{t('noQuestionData')}</Typography.Text>
              ) : detailData.questions.map((q: any, idx: number) => {
                const answers = detailData.attempt.answers || {}
                const ans = answers[String(q.id)] || {}
                // S-GRADING(P2): 还在后台批改的题不显示对错与得分
                const pendingItem = ans.grading === 'pending' || ans.graded_by === 'queued'
                const isCorrect = ans.is_correct
                const isEssay = !pendingItem
                  && (q.type === 'essay' || q.type === 'subjective' || ans.grading_type === 'essay')
                const options = q.options || {}
                const optionLabels = Object.keys(options)
                const TYPE_MAP2: Record<string, string> = {
                  single: t('q_short_single'), multiple: t('q_short_multi'), true_false: t('q_short_tf'), short: t('q_short_short'),
                  fill: t('q_short_fill'), essay: t('q_short_essay'), subjective: t('q_short_subj'),
                }
                return (
                  <Card key={q.id} size="small" style={{ marginBottom: 8 }}
                    title={<Space>{pendingItem
                        ? <Tag color="blue">{t('exGradingPending')}</Tag>
                        : <Tag color={isCorrect ? 'green' : 'red'}>{isCorrect ? t('xCorrect') : t('xWrong')}</Tag>}
                      {TYPE_MAP2[q.type] || q.type} | {t('qLabelIdx', { no: idx + 1 })}</Space>}>
                    <Typography.Paragraph style={{ fontWeight: 500, marginBottom: 8 }}><FormulaRenderer content={q.question_text} /></Typography.Paragraph>
                    <MediaDisplay svgContent={q.svg_content} hasSvg={q.has_svg} mediaFiles={(q as any).media_files} size="large" />
                    {optionLabels.length > 0 && (
                      <div style={{ marginBottom: 8, padding: 8, background: 'var(--bg-layout)', borderRadius: 4 }}>
                        {optionLabels.map((key: string) => {
                          const isSelected = ans.student_answer?.includes(key)
                          const isCorrectOpt = q.correct_answer?.includes(key)
                          return (
                            <div key={key} style={{
                              padding: '4px 8px', marginBottom: 2, borderRadius: 4,
                              background: isSelected && isCorrectOpt ? '#f6ffed' : isSelected ? '#fff2f0' : isCorrectOpt ? '#e6f7ff' : 'transparent',
                              border: isSelected ? '1px solid ' + (isCorrectOpt ? '#b7eb8f' : '#ffccc7') : isCorrectOpt ? '1px solid #91d5ff' : '1px solid transparent',
                              whiteSpace: 'pre-wrap', wordBreak: 'break-word',
                            }}>
                              <Typography.Text style={{ fontSize: 13 }}>
                                <strong>{key}.</strong> <FormulaRenderer content={options[key]} inline />
                                {isSelected && <Tag color={isCorrectOpt ? 'green' : 'red'} style={{ marginLeft: 6, fontSize: 10 }}>{isCorrectOpt ? '✓ ' + t('yourAns') : '✗ ' + t('yourAns')}</Tag>}
                                {!isSelected && isCorrectOpt && <Tag color="blue" style={{ marginLeft: 6, fontSize: 10 }}>{t("correctAnsLabel")}</Tag>}
                              </Typography.Text>
                            </div>
                          )
                        })}
                      </div>
                    )}
                    {/* E2: 学生答案保留换行并断开长串（essay 不再拉成一行）；参考答案过公式渲染 */}
                    <Space orientation="vertical" style={{ width: '100%' }} size={4}>
                      <Typography.Paragraph style={{ marginBottom: 2, whiteSpace: 'pre-wrap', wordBreak: 'break-word' }}>
                        <strong>{t('yourAnsColon')}</strong>{ans.student_answer || t('unanswered')}
                      </Typography.Paragraph>
                      <Typography.Paragraph style={{ marginBottom: 2, whiteSpace: 'pre-wrap', wordBreak: 'break-word' }}>
                        <strong>{t('correctAnsColon')}</strong><FormulaRenderer content={String(q.correct_answer || '')} />
                      </Typography.Paragraph>
                      <Typography.Text><strong>{t('scoreColon')}</strong>
                        <span style={{ color: pendingItem ? '#1677ff' : (isCorrect ? '#52c41a' : '#ff4d4f') }}>
                          {pendingItem ? t('exGradingPending') : `${ans.score || 0} / ${ans.max_score || q.question_score || 0}`}
                        </span>
                      </Typography.Text>
                      {q.explanation && (
                        <Typography.Paragraph style={{ marginBottom: 0, whiteSpace: 'pre-wrap', wordBreak: 'break-word' }}>
                          <strong>{t('explanationColon')}</strong><FormulaRenderer content={q.explanation} />
                        </Typography.Paragraph>
                      )}

                      {/* AI 简答评语 */}
                      {ans.comment && (
                        <div style={{ background: '#f6ffed', padding: 8, borderRadius: 4, marginTop: 4 }}>
                          <Typography.Text style={{ color: '#1677ff' }}><strong>{t('aiCommentColon')}</strong>{ans.comment}</Typography.Text>
                          {ans.feedback && <div style={{ marginTop: 4 }}><Typography.Text style={{ color: '#52c41a' }}><strong>{t('studyAdviceColon')}</strong>{ans.feedback}</Typography.Text></div>}
                        </div>
                      )}

                      {/* AI 主观题/作文 多维评分 */}
                      {isEssay && (ans.dimensions || q.dimensions) && (
                        <div style={{ background: 'var(--bg-layout)', padding: 10, borderRadius: 6, marginTop: 4 }}>
                          <div style={{ fontWeight: 'bold', marginBottom: 6, fontSize: 13 }}>{t('aiMultiScore')}</div>
                          <Row gutter={8}>
                            {['content', 'structure', 'language'].map((dim) => {
                              const dimData = ans.dimensions?.[dim] || q.dimensions?.[dim]
                              if (!dimData) return null
                              const labels2: Record<string, string> = { content: t('dimContent'), structure: t('dimStructure'), language: t('dimLanguage') }
                              return (
                                <Col span={8} key={dim}>
                                  <div style={{ textAlign: 'center', background: 'var(--bg-container)', borderRadius: 4, padding: 4 }}>
                                    <div style={{ fontSize: 18, fontWeight: 'bold', color: '#1677ff' }}>{dimData.score}</div>
                                    <div style={{ fontSize: 11, color: 'var(--text-secondary)' }}>{labels2[dim]}/10</div>
                                    <div style={{ fontSize: 11, color: 'var(--text-tertiary)' }}>{dimData.comment}</div>
                                  </div>
                                </Col>
                              )
                            })}
                          </Row>
                          {(ans.overall_comment || q.overall_comment) && (
                            <div style={{ marginTop: 6, fontSize: 12, color: 'var(--text-primary)' }}>
                              <strong>{t('overallColon')}</strong>{ans.overall_comment || q.overall_comment}
                            </div>
                          )}
                          {(ans.improvement_suggestions || q.improvement_suggestments)?.length > 0 && (
                            <div style={{ marginTop: 6, fontSize: 12 }}>
                              <strong>{t('improveColon')}</strong>
                              <ul style={{ margin: '4px 0 0 16px', padding: 0 }}>
                                {(ans.improvement_suggestions || q.improvement_suggestions || []).map((s: string, i: number) => (
                                  <li key={i} style={{ color: 'var(--text-secondary)' }}>{s}</li>
                                ))}
                              </ul>
                            </div>
                          )}
                        </div>
                      )}
                    </Space>
                  </Card>
                )
              })}
              </>
              ) : (
                <Typography.Text type="danger">{t('loadAnsFail')}</Typography.Text>
              )}
            </div>
          ) : (
            <Typography.Text type="secondary">{t('loadingDots')}</Typography.Text>
          )}
        </Spin>
      </Modal>

      {/* ── 「绑定即授权」考试只读预览（绑定资源卡片深链） ── */}
      <Modal
        title={<Space wrap>{linkedExam?.title}{linkedExam?.is_owner === false && <Tag color="orange">{t('readonlyPreview')}</Tag>}</Space>}
        open={!!linkedExam || linkedExamLoading}
        onCancel={() => setLinkedExam(null)}
        footer={<Button onClick={() => setLinkedExam(null)}>{t('close')}</Button>}
        width="min(860px, 94vw)"
        styles={{ body: { maxHeight: '68vh', overflowY: 'auto', paddingRight: 6 } }}
      >
        {linkedExamLoading && <Spin style={{ display: 'block', margin: '40px auto' }} />}
        {!linkedExamLoading && linkedExam && (
          <>
            <Typography.Paragraph type="secondary">{linkedExam.description || ''}</Typography.Paragraph>
            <Space wrap size={16} style={{ marginBottom: 12 }}>
              {linkedExam.is_owner === false && (
                <Typography.Text type="secondary">{t('creator')}：{linkedExam.creator_name || linkedExam.creator_username || '-'}</Typography.Text>
              )}
              <Typography.Text>{t('questions')}：{linkedExam.questions?.length ?? 0}</Typography.Text>
              <Typography.Text>{t('totalScore')}：{linkedExam.total_score}</Typography.Text>
              <Typography.Text>{t('duration')}：{linkedExam.duration}</Typography.Text>
            </Space>
            {(linkedExam.questions || []).map((q: any, i: number) => (
              <Card key={q.id || i} size="small" style={{ marginBottom: 8 }}
                title={<Space size={4}><Tag>{t('qLabelIdx', { no: i + 1 })}</Tag><Tag color="blue">{typeLabel(q.type)}</Tag></Space>}>
                <FormulaRenderer content={q.question_text} />
                {q.options && Object.entries(q.options).map(([k, v]: [string, any]) => (
                  <div key={k} style={{ margin: '2px 0' }}>
                    <Typography.Text>{k}. <FormulaRenderer content={v} inline /></Typography.Text>
                  </div>
                ))}
                <div style={{ marginTop: 4 }}>
                  <Typography.Text type="secondary" style={{ whiteSpace: 'pre-wrap', wordBreak: 'break-word' }}>
                    {t('correctAnswerLbl')}：<FormulaRenderer content={String(q.correct_answer || '')} inline />
                  </Typography.Text>
                </div>
              </Card>
            ))}
            {!(linkedExam.questions || []).length && <Empty description={t('noQuestions')} />}
          </>
        )}
      </Modal>
    </Layout>
  )
}

/** 学生答题详情子组件（教师端展开时按需加载） */
const StudentExamDetail: React.FC<{
  examId: number; attemptId: number; studentName: string;
  showReview?: boolean;
}> = ({ examId, attemptId, studentName, showReview = false }) => {
  const { t } = useTranslation('exam')
  const [loading, setLoading] = useState(true)
  const [detail, setDetail] = useState<any>(null)
  const user = useAuthStore((s) => s.user)
  const isTeacherOrAdmin = user?.role === 'admin' || user?.role === 'teacher'

  // 教师复核状态
  const [reviewModal, setReviewModal] = useState(false)
  const [reviewScore, setReviewScore] = useState<number | null>(null)
  const [reviewComment, setReviewComment] = useState('')
  const [reviewing, setReviewing] = useState(false)
  // E2: 主观题多时逐题卡很长，给教师一个「只看错题」开关
  const [onlyWrong, setOnlyWrong] = useState(false)

  const loadDetail = useCallback(async () => {
    setLoading(true)
    try {
      const { data } = await apiClient.get(`/api/exams/${examId}/attempt/${attemptId}/detail`)
      setDetail(data)
      if (data.attempt?.teacher_score > 0) setReviewScore(data.attempt.teacher_score)
      if (data.attempt?.teacher_comment) setReviewComment(data.attempt.teacher_comment)
    } catch {
      message.error(t('loadDetailFailed'))
    } finally {
      setLoading(false)
    }
  }, [examId, attemptId, t])

  useEffect(() => { loadDetail() }, [loadDetail])

  // 教师提交复核
  const handleReviewSubmit = async () => {
    setReviewing(true)
    try {
      await examsApi.teacherReviewGrading({
        attempt_id: attemptId,
        teacher_score: reviewScore,
        teacher_comment: reviewComment || null,
      })
      message.success(t('reviewComplete'))
      setReviewModal(false)
      loadDetail()
    } catch (err: any) {
      message.error(err?.response?.data?.detail || t('reviewFailed'))
    } finally {
      setReviewing(false)
    }
  }

  if (loading) return <Spin size="small" style={{ display: 'block', textAlign: 'center', padding: 24 }} />
  if (!detail) return <Typography.Text type="danger">{t('loadFail')}</Typography.Text>

  const answers = detail.attempt?.answers || {}
  const questions = detail.questions || []
  const isReviewed = detail.attempt?.teacher_reviewed

  const TYPE_MAP: Record<string, string> = {
    single: t('q_short_single'), multiple: t('q_short_multi'), true_false: t('q_short_tf'), short: t('q_short_short'),
    fill: t('q_short_fill'), essay: t('q_short_essay'), subjective: t('q_short_subj'),
  }

  return (
    <div style={{ maxHeight: 500, overflow: 'auto' }}>
      <div style={{ marginBottom: 8, display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
        <Space>
          <Typography.Text strong>{studentName}</Typography.Text>
          <Tag>{detail.attempt.score} / {detail.attempt.total_score} {t('fenUnit')}</Tag>
          {isReviewed ? <Tag color="blue">{t('recheckDone')}</Tag> : <Tag color="orange">{t('aiGraded')}</Tag>}
          {Number(detail.attempt?.pending_ai || 0) > 0 && (
            <Tag color="blue">{t('exGradingPendingN', { count: detail.attempt.pending_ai })}</Tag>
          )}
        </Space>
        <Space size={8}>
          <Checkbox checked={onlyWrong} onChange={(e) => setOnlyWrong(e.target.checked)}>
            {t('exOnlyWrong')}
          </Checkbox>
          {isTeacherOrAdmin && showReview && (
            <Button size="small" icon={<EditOutlined />} onClick={() => setReviewModal(true)}>
              {isReviewed ? t('modifyRecheck') : t('recheck')}
            </Button>
          )}
        </Space>
      </div>

      {questions.length === 0 ? (
        <Typography.Text type="secondary">{t('noQData')}</Typography.Text>
      ) : questions.filter((q: any) => {
        if (!onlyWrong) return true
        const a = answers[String(q.id)] || {}
        const pend = a.grading === 'pending' || a.graded_by === 'queued'
        return !pend && !a.is_correct
      }).map((q: any, idx: number) => {
        const ans = answers[String(q.id)] || {}
        // S-GRADING(P2): 后台还没判完的题不显示对错
        const pendingItem = ans.grading === 'pending' || ans.graded_by === 'queued'
        const isCorrect = ans.is_correct
        const isEssay = !pendingItem && (q.type === 'essay' || q.type === 'subjective')
        const options = q.options || {}
        const optionLabels = Object.keys(options)

        return (
          <Card key={q.id} size="small" style={{ marginBottom: 6 }}
            title={<Space>
              {pendingItem
                ? <Tag color="blue">{t('exGradingPending')}</Tag>
                : <Tag color={isCorrect ? 'green' : 'red'}>{isCorrect ? t('xCorrect') : t('xWrong')}</Tag>}
              {TYPE_MAP[q.type] || q.type} | {t('qLabelIdx', { no: idx + 1 })}
              {ans.teacher_adjusted && <Tag color="purple">{t('adjusted')}</Tag>}
            </Space>}>
            <Typography.Paragraph style={{ fontWeight: 500, marginBottom: 8, fontSize: 13 }}>
              <FormulaRenderer content={q.question_text} />
            </Typography.Paragraph>
            <MediaDisplay svgContent={q.svg_content} hasSvg={q.has_svg} mediaFiles={(q as any).media_files} size="large" />

            {/* 选择题选项 */}
            {optionLabels.length > 0 && (
              <div style={{ marginBottom: 8, padding: 8, background: 'var(--bg-layout)', borderRadius: 4 }}>
                {optionLabels.map((key: string) => {
                  const isSelected = ans.student_answer?.includes(key)
                  const isCorrectOpt = q.correct_answer?.includes(key)
                  return (
                    <div key={key} style={{
                      padding: '3px 8px', marginBottom: 2, borderRadius: 4, fontSize: 13,
                      background: isSelected && isCorrectOpt ? '#f6ffed' : isSelected ? '#fff2f0' : isCorrectOpt ? '#e6f7ff' : 'transparent',
                      border: isSelected ? '1px solid ' + (isCorrectOpt ? '#b7eb8f' : '#ffccc7') : isCorrectOpt ? '1px solid #91d5ff' : '1px solid transparent',
                      whiteSpace: 'pre-wrap', wordBreak: 'break-word',
                    }}>
                      <Typography.Text style={{ fontSize: 13 }}>
                        <strong>{key}.</strong> <FormulaRenderer content={options[key]} inline />
                        {isSelected && <Tag color={isCorrectOpt ? 'green' : 'red'} style={{ marginLeft: 6, fontSize: 10 }}>{isCorrectOpt ? '✓ ' + t('studentAns') : '✗ ' + t('studentAns')}</Tag>}
                        {!isSelected && isCorrectOpt && <Tag color="blue" style={{ marginLeft: 6, fontSize: 10 }}>{t("correctAnsLabel")}</Tag>}
                      </Typography.Text>
                    </div>
                  )
                })}
              </div>
            )}

            <Space orientation="vertical" size={2} style={{ fontSize: 13, width: '100%' }}>
              <Typography.Text style={{ fontSize: 13 }}><strong>{t('studentAnsColon')}</strong>{ans.student_answer || t('unanswered')}</Typography.Text>
              <Typography.Text style={{ fontSize: 13 }}><strong>{t('correctAnsColon')}</strong>{q.correct_answer}</Typography.Text>
              <Typography.Text style={{ fontSize: 13 }}><strong>{t('scoreColon')}</strong>
                <span style={{ color: pendingItem ? '#1677ff' : (isCorrect ? '#52c41a' : '#ff4d4f') }}>
                  {pendingItem ? t('exGradingPending') : `${ans.score || 0} / ${ans.max_score || q.question_score || 0}`}
                </span>
              </Typography.Text>

              {/* AI 简答评语 */}
              {ans.comment && (
                <Typography.Text style={{ fontSize: 13, color: '#1677ff' }}>
                  <strong>{t('aiCommentColon')}</strong>{ans.comment}
                </Typography.Text>
              )}
              {ans.feedback && (
                <Typography.Text style={{ fontSize: 13, color: '#52c41a' }}>
                  <strong>{t('studyAdviceColon')}</strong>{ans.feedback}
                </Typography.Text>
              )}

              {/* AI 主观题/作文 多维评分 */}
              {isEssay && (ans.dimensions?.content || q.dimensions?.content) && (
                <div style={{ background: 'var(--bg-layout)', padding: 10, borderRadius: 6, marginTop: 4 }}>
                  <div style={{ fontWeight: 'bold', marginBottom: 6, fontSize: 13 }}>{t('aiMultiScore')}</div>
                  <Row gutter={8}>
                    {['content', 'structure', 'language'].map((dim) => {
                      const dimData = ans.dimensions?.[dim] || q.dimensions?.[dim]
                      if (!dimData) return null
                      const labels: Record<string, string> = { content: t('dimContent'), structure: t('dimStructure'), language: t('dimLanguage') }
                      return (
                        <Col span={8} key={dim}>
                          <div style={{ textAlign: 'center', background: 'var(--bg-container)', borderRadius: 4, padding: 4 }}>
                            <div style={{ fontSize: 18, fontWeight: 'bold', color: '#1677ff' }}>{dimData.score}</div>
                            <div style={{ fontSize: 11, color: 'var(--text-secondary)' }}>{labels[dim]}/10</div>
                            <div style={{ fontSize: 11, color: 'var(--text-tertiary)' }}>{dimData.comment}</div>
                          </div>
                        </Col>
                      )
                    })}
                  </Row>
                  {(ans.overall_comment || q.overall_comment) && (
                    <div style={{ marginTop: 6, fontSize: 12, color: 'var(--text-primary)' }}>
                      <strong>{t('overallColon')}</strong>{ans.overall_comment || q.overall_comment}
                    </div>
                  )}
                </div>
              )}

              {q.explanation && (
                <Typography.Text style={{ fontSize: 13 }}><strong>{t('explanationColon')}</strong><FormulaRenderer content={q.explanation} /></Typography.Text>
              )}

              {/* 教师评语 */}
              {ans.teacher_comment && (
                <Typography.Text style={{ fontSize: 13, color: '#722ed1' }}>
                  <strong>{t('teacherCommentColon')}</strong>{ans.teacher_comment}
                </Typography.Text>
              )}
            </Space>
          </Card>
        )
      })}

      {/* ── 教师复核弹窗 ── */}
      <Modal mask={{ closable: false }} title={t('reviewAiTitle')} open={reviewModal} onCancel={() => setReviewModal(false)}
        onOk={handleReviewSubmit} confirmLoading={reviewing}
        okText={t('confirmRecheck')} cancelText={t('cancel')}>
        <Space orientation="vertical" style={{ width: '100%' }}>
          <div>
            <Typography.Text>{t('curAiScoreColon')}</Typography.Text>
            <Tag color="blue">{detail.attempt.score} / {detail.attempt.total_score}</Tag>
          </div>
          <div>
            <Typography.Text>{t('adjustTotalColon')}</Typography.Text>
            <InputNumber
              min={0} max={detail.attempt.total_score}
              value={reviewScore}
              onChange={(v) => setReviewScore(v)}
              style={{ width: 120 }}
              placeholder={t('blankKeep')}
            />
            <Typography.Text type="secondary" style={{ marginLeft: 8 }}> / {detail.attempt.total_score}</Typography.Text>
          </div>
          <div style={{ width: '100%' }}>
            <Typography.Text>{t('teacherCommentColon')}</Typography.Text>
            <TextArea rows={3} value={reviewComment}
              onChange={(e) => setReviewComment(e.target.value)}
              placeholder={t('teacherCommentPh')} style={{ width: '100%' }} />
          </div>
        </Space>
      </Modal>
    </div>
  )
}

export default ExamPage
