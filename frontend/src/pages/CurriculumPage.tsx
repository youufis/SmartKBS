import React, { useState, useEffect, useLayoutEffect, useCallback, useMemo, useRef } from 'react'
import { useNavigate } from 'react-router-dom'
import { fetchGrades } from '../api/gradeClass'
import { useTranslation } from 'react-i18next'
import PageHeader from '../components/PageHeader'
import AiRuntimeChips from '../components/AiRuntimeChips'
import ResizableModal from '../components/ResizableModal'
import { previewSrc } from '../api/files'
import { Layout, Card, Tree, Button, Modal, Form, Input, Select, InputNumber, Tag, Space, Typography, Tooltip, Popconfirm, Row, Col, Spin, Empty, Progress, Collapse, Segmented, Drawer, Grid, Alert, Switch } from 'antd'
import { message, modalApi } from '../utils/feedback'
import { downloadAuthedFile } from '../utils/downloadBlob'

const { Sider, Content } = Layout
import type { DataNode } from 'antd/es/tree'
import {
  BookOutlined, ReadOutlined, PlusOutlined, EditOutlined, DeleteOutlined, ReloadOutlined,
  FileOutlined, FileTextOutlined, DownloadOutlined, FormOutlined,
  MenuOutlined, NodeIndexOutlined, RobotOutlined,
  MenuFoldOutlined, MenuUnfoldOutlined,
  RightOutlined, DownOutlined, SettingOutlined,
  ArrowUpOutlined, ArrowDownOutlined,
  EyeOutlined, BulbOutlined, SoundOutlined, ThunderboltOutlined, PlayCircleOutlined,
  RestOutlined, InboxOutlined, StopOutlined,
  ExpandAltOutlined, CompressOutlined, HolderOutlined,
} from '@ant-design/icons'
import FormulaRenderer from '../components/FormulaRenderer'
import * as curriculumApi from '../api/curriculum'
import apiClient from '../api/client'
import { pollAiTask } from '../api/aiTask'
import { useAuthStore } from '../stores/authStore'
import ResourceBinder from '../components/ResourceBinder'
import AICurriculumGenerator from '../components/AICurriculumGenerator'
import type { Course, ChapterTreeNode, KnowledgePoint, CurriculumResource } from '../types'
import KpDetailPanel from '../components/KpDetailPanel'
import { CastGenerateModal } from '../components/lessoncast/CastGenerateModal'
import { getCastBatch, type CastBatch } from '../api/lessonCast'
import { reportLoadError } from '../utils/loadError'
import { getSubjectEmoji } from '../utils/subjectEmoji'

const { TextArea } = Input
const { Option } = Select

const DIFFICULTY_COLORS: Record<string, string> = {
  easy: 'green',
  medium: 'gold',
  hard: 'red',
}

const DIFFICULTY_LABELS: Record<string, string> = {
  easy: 'difficultyEasy',
  medium: 'difficultyMedium',
  hard: 'difficultyHard',
}

const STATUS_LABELS: Record<string, string> = {
  not_started: 'statusNotStarted',
  in_progress: 'statusInProgress',
  completed: 'statusCompleted',
}

const STATUS_COLORS: Record<string, string> = {
  not_started: 'default',
  in_progress: 'processing',
  completed: 'success',
}

// ── 章节下拉选项 ──
// 把章节树拍平成「父章 / 子节」，让每一级章节都进得了下拉、显示得出名字。
// 此前只列顶层章节：知识点挂在子章节（如「第一章 / 一、技术的发展」）下时，
// 选项里根本没有对应的 value，antd 只能退回显示裸 chapter_id 数字。
interface ChapterOption { value: number; label: string }

const flattenChapterOptions = (
  list: ChapterTreeNode[] | undefined,
  trail: string[] = [],
  out: ChapterOption[] = [],
): ChapterOption[] => {
  for (const ch of list || []) {
    const path = [...trail, ch.name]
    out.push({ value: ch.id, label: path.join(' / ') })
    if (ch.children?.length) flattenChapterOptions(ch.children, path, out)
  }
  return out
}

// 章节自身 + 其全部后代 id：改父章节时要排除，否则能把章节挂进自己的子树
const collectChapterIds = (ch: ChapterTreeNode | null | undefined): number[] =>
  ch ? [ch.id, ...(ch.children || []).flatMap(collectChapterIds)] : []

// 课程树「展开全部」用的章节 key（知识点是叶子，展开所属章节即可见）
const collectAllChapterKeys = (list: ChapterTreeNode[] | undefined): React.Key[] =>
  (list || []).flatMap((ch) => [`ch_${ch.id}`, ...collectAllChapterKeys(ch.children)])

const CurriculumPage: React.FC = () => {
  const { t } = useTranslation('curriculum')
  const navigate = useNavigate()
  const user = useAuthStore((s) => s.user)
  const isTeacherOrAdmin = user?.role === 'admin' || user?.role === 'teacher'
  const isStudent = user?.role === 'student'
  // 学科顺序是全校口径（学生端课程中心与全站学科下拉都会跟随），只放开给管理员；
  // 课程顺序按任教范围放开给教师，越界由后端 _course_edit_denial 拒绝。
  const isAdmin = user?.role === 'admin'
  // 知识点详情两种形态：内容区够宽 → 右栏内联卡片并排；不够宽 → 右侧**非模态**浮层。
  // 判据必须是实测宽度而不是窗口断点：全局导航 200 + 学科侧栏 260 会先吃掉 460px，
  // 1536（1920 @125%）实测只剩 1064，按 xxl=1600 判等于主流笔记本全都退化成遮罩抽屉。
  const screens = Grid.useBreakpoint()
  const [gridW, setGridW] = useState(0)
  const roRef = useRef<ResizeObserver | null>(null)
  // 回调 ref：Row 挂载/卸载时自动接上，不依赖任何在其之后声明的状态（早先用
  // useEffect + [activeCourseId] 会踩 TDZ——那段代码比 activeCourseId 的声明更靠前）
  const measureGrid = useCallback((el: HTMLDivElement | null) => {
    roRef.current?.disconnect()
    roRef.current = null
    if (!el || typeof ResizeObserver === 'undefined') return
    const ro = new ResizeObserver((entries) => setGridW(entries[0].contentRect.width))
    ro.observe(el)
    roRef.current = ro
  }, [])
  useEffect(() => () => roRef.current?.disconnect(), [])
  // 分栏下限 1100：13/24 给树约 590px，刚好容下「标题 + 3 个徽标 + 时长」。
  // 注意：这里只能用 span，不能写成 xs={24} span={13}——antd v6 的断点类是 min-width，
  // ant-col-xs-24 从 0px 起就覆盖 span，实测两列会竖着堆叠（flex: 0 0 100%）
  const splitKp = gridW >= 1100

  // ── 从系统配置加载学科列表（SUBJECTS，不是 courses 表的课程） ──
  const [subjectOptions, setSubjectOptions] = useState<string[]>([])
  const [gradeOptions, setGradeOptions] = useState<string[]>([])
  useEffect(() => {
    apiClient.get('/api/config/subjects').then(({ data }) => {
      if (data?.subjects?.length > 0) setSubjectOptions(data.subjects)
    }).catch((err) => { reportLoadError(err, { key: 'curriculum.subjects' }) })
    // 年级下拉取实际有在读学生的年级（/config/grades 是 K12 主数据，含本校没有的年级）
    fetchGrades().then((list) => { if (list.length > 0) setGradeOptions(list) }).catch((err) => { reportLoadError(err, { key: 'curriculum.grades' }) })
  }, [])

  // ── 课程树数据 ──
  const [courses, setCourses] = useState<Course[]>([])
  const [loading, setLoading] = useState(false)
  const [activeCourseId, setActiveCourseId] = useState<number | null>(() => {
    try {
      const saved = localStorage.getItem('curriculum_active_course_id')
      return saved ? JSON.parse(saved) : null
    } catch { return null }
  })

  // ── 课程创建/编辑 ──
  const [courseModal, setCourseModal] = useState(false)
  const [editingCourse, setEditingCourse] = useState<Course | null>(null)
  const [courseForm] = Form.useForm()
  const [savingCourse, setSavingCourse] = useState(false)

  // ── AI 资源推荐 ──
  const [recModal, setRecModal] = useState(false)
  const [recLoading, setRecLoading] = useState(false)
  const [recResults, setRecResults] = useState<any[]>([])
  const [recBindLoading, setRecBindLoading] = useState<Record<number, boolean>>({})

  // ── AI 课件生成 ──
  const [cwModal, setCwModal] = useState(false)
  const [cwLoading, setCwLoading] = useState(false)
  const [cwUrl, setCwUrl] = useState('')

  // ── AI 练习生成 ──
  const [practiceModal, setPracticeModal] = useState(false)
  const [practiceLoading, setPracticeLoading] = useState(false)
  const [practiceHtmlUrl, setPracticeHtmlUrl] = useState('')
  const [practiceDone, setPracticeDone] = useState<{ fileUrl: string; fileName: string } | null>(null)
  const [practiceMode, setPracticeMode] = useState<'ai' | 'bank' | 'mixed'>('ai')
  // 题库选取模式
  const [bankKeyword, setBankKeyword] = useState('')
  const [bankQuestions, setBankQuestions] = useState<any[]>([])
  const [bankLoading, setBankLoading] = useState(false)
  const [selectedBankIds, setSelectedBankIds] = useState<number[]>([])
  // 混合模式
  const [mixedAiQuestions, setMixedAiQuestions] = useState<any[]>([])
  const [mixedBankIds, setMixedBankIds] = useState<number[]>([])
  const [mixedAiCount, setMixedAiCount] = useState(5)
  const [mixedGenLoading, setMixedGenLoading] = useState(false)
  const [mixedBankSearch, setMixedBankSearch] = useState('')
  const [mixedBankResults, setMixedBankResults] = useState<any[]>([])
  const [mixedBankLoading, setMixedBankLoading] = useState(false)
  // 主题选择
  const [practiceThemes, setPracticeThemes] = useState<curriculumApi.AiPracticeTheme[]>([])
  const [practiceTheme, setPracticeTheme] = useState('')
  // 学科/年级
  const [practiceSubjectOptions, setPracticeSubjectOptions] = useState<string[]>([])
  const [practiceGradeOptions, setPracticeGradeOptions] = useState<string[]>([])
  const [practiceSubject, setPracticeSubject] = useState('')
  const [practiceGrade, setPracticeGrade] = useState('')
  // 可编辑的知识点名称
  const [practiceTopic, setPracticeTopic] = useState('')

  // ── 章节/知识点管理 ──
  const [chapterModal, setChapterModal] = useState(false)
  const [kpModal, setKpModal] = useState(false)
  const [editingChapter, setEditingChapter] = useState<ChapterTreeNode | null>(null)
  const [editingKp, setEditingKp] = useState<KnowledgePoint | null>(null)
  const [chapterForm] = Form.useForm()
  const [kpForm] = Form.useForm()
  const [savingChapter, setSavingChapter] = useState(false)
  const [savingKp, setSavingKp] = useState(false)

  // ── 课程树展开/收起 ──
  // 受控 expandedKeys：支持「展开全部 / 收起全部」和章节级「展开本章」。
  // treeCourseRef 用来区分「切课程」和「同一课程数据刷新」，后者不能把用户手动收起的状态重置掉。
  const [expandedKeys, setExpandedKeys] = useState<React.Key[]>([])
  const treeCourseRef = useRef<number | null>(null)

  // ── 知识点详情（右侧面板） ──
  const [selectedKp, setSelectedKp] = useState<KnowledgePoint | null>(null)
  // AI 讲演生成弹窗（两步式：大纲 → 音频）
  const [castModalOpen, setCastModalOpen] = useState(false)
  const [castKp, setCastKp] = useState<KnowledgePoint | null>(null)
  // 哪些知识点已经有讲演：行内播放按钮与面板按钮文案都看它
  const [castMap, setCastMap] = useState<CastBatch>({})
  // ── 挂接教材知识点（一对多；只到知识点级，不允许挂章节） ──
  const [linkOpen, setLinkOpen] = useState(false)
  const [linkKp, setLinkKp] = useState<KnowledgePoint | null>(null)
  const [linkCands, setLinkCands] = useState<curriculumApi.KpLinkCandidate[]>([])
  const [linkIds, setLinkIds] = useState<number[]>([])
  const [linkLoading, setLinkLoading] = useState(false)
  const [linkSaving, setLinkSaving] = useState(false)

  const openKpLink = async (kp: KnowledgePoint) => {
    // 先清空再打开。不清的话：linkKp 已经是这个知识点了，面板里的候选与勾选却还是
    // 上一个知识点的，而那份勾选就是保存时要写回去的内容 —— 教师手快按一次确定，
    // 上一个知识点的资源绑定就被原样写到这个知识点上。这不是显示问题，是会改坏数据。
    setLinkCands([])
    setLinkIds([])
    setLinkKp(kp); setLinkOpen(true); setLinkLoading(true)
    try {
      const res = await curriculumApi.getKpLinks(kp.id)
      setLinkIds((res.linked || []).map((x) => x.id))
      setLinkCands(res.candidates || [])
    } catch {
      message.error(t('kpLinkLoadFailed'))
      // 没拿到这个知识点真实的勾选就把面板关掉：留在"空勾选/旧勾选"上点保存同样会写错
      setLinkOpen(false)
    } finally {
      setLinkLoading(false)
    }
  }

  const saveKpLink = async () => {
    if (!linkKp) return
    if (linkLoading) return   // 双保险：真实勾选还没回来之前一律不允许保存
    setLinkSaving(true)
    try {
      const res = await curriculumApi.setKpLinks(linkKp.id, linkIds)
      if (res?.ok) {
        message.success(res.notice || t('kpLinkSaved'))
        if (res.rejected?.length) {
          message.warning(t('kpLinkRejected') + ': ' + res.rejected.map((r) => r.reason).join('; '))
        }
        setLinkOpen(false)
      } else {
        message.error(t('kpLinkFailed'))
      }
    } catch {
      message.error(t('kpLinkFailed'))
    } finally {
      setLinkSaving(false)
    }
  }
  const [kpResources, setKpResources] = useState<CurriculumResource[]>([])
  const [kpLoading, setKpLoading] = useState(false)

  // ── AI 备课 ──
  const [lessonPlanLoading, setLessonPlanLoading] = useState(false)
  const [lessonPlanModal, setLessonPlanModal] = useState(false)
  const [lessonPlanData, setLessonPlanData] = useState<{ knowledge_point: string; lesson_plan: string } | null>(null)
  const handleAiLessonPlan = async (kpId: number) => {
    setLessonPlanLoading(true)
    setLessonPlanData(null)
    setLessonPlanModal(true)  // 立即打开弹窗，显示加载状态
    try {
      const { data } = await apiClient.get('/api/curriculum/ai-lesson-plan', { params: { knowledge_point_id: kpId }, timeout: 300000 })
      if (data.task_id) {
        const result = await pollAiTask(data.task_id)
        if (result && result.lesson_plan) {
          setLessonPlanData(result)
        } else {
          message.error(result?.error || t('aiLessonPlanFailed'))
          setLessonPlanModal(false)
        }
      } else {
        setLessonPlanData(data)
      }
    } catch (err: any) {
      message.error(err?.response?.data?.detail || t('aiLessonPlanFailed'))
      setLessonPlanModal(false)
    } finally {
      setLessonPlanLoading(false)
    }
  }

  // ── AI 资源推荐 ──
  const handleAiRecommend = async (kpId: number) => {
    setRecLoading(true)
    setRecResults([])
    setRecModal(true)
    try {
      const { data } = await apiClient.post(`/api/recommend/knowledge-point/${kpId}`, null, { timeout: 120000 })
      setRecResults(data.recommendations || [])
      if (!data.recommendations?.length) {
        message.info(data.message || t('noRecommendations'))
      }
    } catch (err: any) {
      message.error(err?.response?.data?.detail || t('aiRecommendFailed'))
      setRecModal(false)
    } finally {
      setRecLoading(false)
    }
  }

  const handleBindRecommended = async (resourceType: string, resourceId: number) => {
    if (!selectedKp) return
    setRecBindLoading(prev => ({ ...prev, [resourceId]: true }))
    try {
      const bindRes = await curriculumApi.bindResource({
        knowledge_point_id: selectedKp.id,
        resource_type: resourceType,
        // 绑定表主键已统一为字符串（作业的主键本来就是 TEXT）
        resource_id: String(resourceId),
      })
      message.success(t('resourceBound'))
      // M7: 自动放开共享范围必须让教师看见, 不能静默共享私有文件
      if (bindRes.scope_changes?.length) {
        const grades = Array.from(new Set(bindRes.scope_changes.flatMap(c => c.grades || [])))
        if (grades.length) message.info(t('scopeAutoOpened', { grades: grades.join('、') }))
      }
      // 刷新资源列表
      try {
        const res = await curriculumApi.getKpResources(selectedKp.id)
        setKpResources(res.resources)
      } catch { /* ignore */ }
    } catch (err: any) {
      message.error(err?.response?.data?.detail || t('bindFailed'))
    } finally {
      setRecBindLoading(prev => ({ ...prev, [resourceId]: false }))
    }
  }

  // ── AI 课件生成 ──
  const handleAiCourseware = async (kpId: number) => {
    setCwLoading(true)
    setCwUrl('')
    setCwModal(true)
    try {
      const { data } = await apiClient.post(`/api/curriculum/ai-courseware/${kpId}`, null, { timeout: 300000 })
      const result = await pollAiTask(data.task_id, 120000)
      if (result && result.file_url) {
        setCwUrl(result.file_url)
      } else if (result && result.error) {
        message.error(result.error)
        setCwModal(false)
      } else {
        message.error(t('aiCoursewareFailedTimeout'))
        setCwModal(false)
      }
    } catch (err: any) {
      message.error(err?.response?.data?.detail || t('aiCoursewareFailed'))
      setCwModal(false)
    } finally {
      setCwLoading(false)
    }
  }

  // ── AI 播客（双主播对话式） ──
  const [podcastMeta, setPodcastMeta] = useState<curriculumApi.PodcastMeta | null>(null)
  const [podcastModal, setPodcastModal] = useState(false)
  const [podcastLoading, setPodcastLoading] = useState(false)
  const [podcastUrl, setPodcastUrl] = useState('')
  const [podcastKpId, setPodcastKpId] = useState<number | null>(null)
  const [podcastTopic, setPodcastTopic] = useState('')
  const [podcastMinutes, setPodcastMinutes] = useState(3)
  const [podcastTopics, setPodcastTopics] = useState<string[]>([])
  const [podcastTopicsLoading, setPodcastTopicsLoading] = useState(false)
  const [podcastResult, setPodcastResult] = useState<curriculumApi.PodcastTaskResult | null>(null)
  const [podcastTheme, setPodcastTheme] = useState('')
  // 语音合成总闸（与点名播报同一个开关）：关闭时入口置灰、点了也不发请求
  const podcastDisabled = podcastMeta ? !podcastMeta.tts_enabled : false

  useEffect(() => {
    curriculumApi.getPodcastMeta()
      .then((meta) => {
        setPodcastMeta(meta)
        setPodcastMinutes(meta.default_minutes || meta.duration_options?.[0] || 3)
        setPodcastTheme((prev) => prev || meta.default_theme || meta.themes?.[0]?.id || '')
      })
      .catch(() => { /* 元信息拿不到时不拦入口，真正的拦截在后端（409） */ })
  }, [])

  const loadPodcastTopics = useCallback(async (kpId: number) => {
    setPodcastTopicsLoading(true)
    try {
      const data = await curriculumApi.getPodcastTopics(kpId)
      const list = data.topics || []
      setPodcastTopics(list)
      setPodcastTopic((prev) => prev || list[0] || '')
    } catch (err: any) {
      message.error(err?.response?.data?.detail || t('podcastTopicsFailed'))
    } finally {
      setPodcastTopicsLoading(false)
    }
  }, [t])

  const handleAiPodcast = (kpId: number) => {
    if (podcastDisabled) { message.warning(t('podcastTtsDisabled')); return }
    setPodcastKpId(kpId)
    setPodcastUrl('')
    setPodcastResult(null)
    setPodcastTopic('')
    setPodcastTopics([])
    setPodcastModal(true)
    loadPodcastTopics(kpId)
  }

  const handlePodcastGenerate = async () => {
    if (!podcastKpId) return
    const topic = podcastTopic.trim()
    if (!topic) { message.warning(t('podcastTopicRequired')); return }
    setPodcastLoading(true)
    setPodcastUrl('')
    setPodcastResult(null)
    try {
      const { task_id } = await curriculumApi.generatePodcast(podcastKpId, {
        topic, minutes: podcastMinutes, theme: podcastTheme || undefined,
      })
      // 5 分钟档最坏情况：出稿（含检索）+ 8~11 段逐段合成，给足 5 分钟预算
      const result = await pollAiTask(task_id, 300000) as curriculumApi.PodcastTaskResult | null
      if (result && result.file_url) {
        setPodcastUrl(result.file_url)
        setPodcastResult(result)
      } else {
        message.error(result?.error || t('podcastFailedTimeout'))
      }
    } catch (err: any) {
      message.error(err?.response?.data?.detail || t('podcastFailed'))
    } finally {
      setPodcastLoading(false)
    }
  }

  // ── AI 练习生成 ──
  // 打开弹窗时加载主题、学科、年级选项
  useEffect(() => {
    if (!practiceModal) return
    setPracticeDone(null)
    setPracticeHtmlUrl('')
    setPracticeTheme('')
    setPracticeTopic(selectedKp?.name || '')
    // 加载主题
    curriculumApi.getAiPracticeThemes().then(themes => {
      setPracticeThemes(themes)
      if (themes.length > 0) setPracticeTheme(themes[0].id)
    }).catch((err) => { reportLoadError(err, { key: 'curriculum.practiceThemes' }) })
    // 加载学科
    apiClient.get('/api/config/subjects').then(({ data }) => {
      if (data?.subjects?.length > 0) setPracticeSubjectOptions(data.subjects)
    }).catch((err) => { reportLoadError(err, { key: 'curriculum.practiceSubjects' }) })
    // 加载年级
    apiClient.get('/api/scores/my-grades').then(({ data }) => {
      if (Array.isArray(data) && data.length > 0) setPracticeGradeOptions(data)
    }).catch((err) => { reportLoadError(err, { key: 'curriculum.practiceGrades' }) })
    if (activeCourse?.subject) setPracticeSubject(activeCourse.subject)
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [practiceModal])

  // 点击 AI 练习按钮：打开配置弹窗
  const handleAiPractice = async (_kpId: number) => {
    void _kpId;
    setPracticeLoading(false)
    setPracticeHtmlUrl('')
    setPracticeDone(null)
    setPracticeModal(true)
  }

  // 执行 AI 练习生成
  const handleAiPracticeGenerate = async () => {
    if (!selectedKp) return
    setPracticeLoading(true)
    setPracticeDone(null)
    setPracticeHtmlUrl('')
    try {
      // 教师手改的知识点/学科/年级必须发出去，否则后端只会按课程里的知识点名出题
      const { data } = await apiClient.post(`/api/curriculum/ai-practice/${selectedKp.id}`, {
        theme: practiceTheme || undefined,
        topic: practiceTopic.trim() || undefined,
        subject: practiceSubject || undefined,
        grade: practiceGrade || undefined,
      })
      message.info(t('aiGeneratingPractice'))
      const result = await pollAiTask(data.task_id, 180000)
      if (result && result.file_url) {
        const fileUrl = result.file_url
        setPracticeHtmlUrl(fileUrl)
        setPracticeDone({ fileUrl, fileName: result.filename || '' })
        message.success(`${t('practiceGenerated', { count: result.total || 10 })}，${t('practiceNotBoundHint')}`, 5)
      } else if (result && result.error) {
        message.error(result.error)
      } else {
        message.error(t('aiPracticeFailedTimeout'))
      }
    } catch (err: any) {
      message.error(err?.response?.data?.detail || t('aiPracticeFailed'))
    } finally {
      setPracticeLoading(false)
    }
  }

  // 从题库选取模式
  const searchBankQuestions = async () => {
    if (!selectedKp) return
    setBankLoading(true)
    try {
      const { data } = await apiClient.get('/api/questions', {
        params: { type: 'single', keyword: bankKeyword || selectedKp.name, page_size: 50 }
      })
      setBankQuestions(data.questions || [])
    } catch (err: any) {
      message.error(err?.response?.data?.detail || t('searchBankFailed'))
    } finally {
      setBankLoading(false)
    }
  }

  const toggleBankQuestion = (qid: number) => {
    setSelectedBankIds(prev =>
      prev.includes(qid) ? prev.filter(id => id !== qid) : prev.length < 10 ? [...prev, qid] : prev
    )
  }

  const generateFromBank = async () => {
    if (!selectedKp || selectedBankIds.length === 0) return
    setPracticeLoading(true)
    try {
      const { data } = await apiClient.post(`/api/curriculum/ai-practice/${selectedKp.id}/from-bank`, {
        question_ids: selectedBankIds,
      }, { timeout: 180000 })
      if (data.file_url) {
        setPracticeHtmlUrl(data.file_url)
        setPracticeMode('ai')
        message.success(data.message)
      } else {
        // 请求 200 但没给出文件：走不到 catch，不兜这一句就是"点了生成、转圈结束、什么都没发生"
        message.error(data?.message || t('practiceGenerateEmpty'))
      }
    } catch (err: any) {
      message.error(err?.response?.data?.detail || t('generatePracticeFailed'))
    } finally {
      setPracticeLoading(false)
    }
  }

  // ── 混合模式 ──
  const generateMixedAi = async () => {
    if (!selectedKp || mixedAiCount < 1) return
    setMixedGenLoading(true)
    try {
      // 改为异步出题 + 轮询: 同步端点会在一个请求里串完 AI 出题与配图, 容易超时
      const { data } = await apiClient.post('/api/practice/generate-async', {
        knowledge_points: selectedKp.name,
        subject: activeCourse?.subject || '',
        question_type: 'single',
        count: Math.min(mixedAiCount, 20),
        difficulty: selectedKp.difficulty || 'medium',
      })
      const result = await pollAiTask(data.task_id, 120000)
      const questions = (result?.questions as any[]) || []
      if (questions.length > 0) {
        setMixedAiQuestions(questions)
        message.success(t('aiGeneratedCount', { count: questions.length }))
      } else {
        message.error(result?.error || t('aiGenerateFailed'))
      }
    } catch (err: any) {
      message.error(err?.response?.data?.detail || t('aiGenerateFailed'))
    } finally {
      setMixedGenLoading(false)
    }
  }

  const searchMixedBank = async () => {
    if (!selectedKp) return
    setMixedBankLoading(true)
    try {
      const { data } = await apiClient.get('/api/questions', {
        params: { type: 'single', keyword: mixedBankSearch || selectedKp.name, page_size: 50 }
      })
      setMixedBankResults(data.questions || [])
    } catch { /* ignore */ }
    finally { setMixedBankLoading(false) }
  }

  const toggleMixedBank = (qid: number) => {
    const totalSelected = mixedAiQuestions.length + mixedBankIds.length
    const already = mixedBankIds.includes(qid)
    if (already) {
      setMixedBankIds(prev => prev.filter(id => id !== qid))
    } else if (totalSelected < 10) {
      setMixedBankIds(prev => [...prev, qid])
    } else {
      message.warning(t('maxSelect10'))
    }
  }

  const removeMixedQuestion = (source: 'ai' | 'bank', id: number) => {
    if (source === 'ai') {
      setMixedAiQuestions(prev => prev.filter(q => q.id !== id))
    } else {
      setMixedBankIds(prev => prev.filter(qid => qid !== id))
    }
  }

  const generateMixedPractice = async () => {
    if (!selectedKp) return
    const allIds = [...mixedAiQuestions.map(q => q.id), ...mixedBankIds]
    if (allIds.length === 0) { message.warning(t('selectAtLeastOne')); return }
    setPracticeLoading(true)
    try {
      const { data } = await apiClient.post(`/api/curriculum/ai-practice/${selectedKp.id}/from-bank`, {
        question_ids: allIds,
      }, { timeout: 180000 })
      if (data.file_url) {
        setPracticeHtmlUrl(data.file_url)
        message.success(data.message)
      } else {
        message.error(data?.message || t('practiceGenerateEmpty'))
      }
    } catch (err: any) {
      message.error(err?.response?.data?.detail || t('generatePracticeFailed'))
    } finally {
      setPracticeLoading(false)
    }
  }

  // ── 同步练习（增强混合模式，自动组合AI+题库，无需用户干预） ──
  const handleSmartPractice = async (kpId: number) => {
    setPracticeLoading(true)
    setPracticeHtmlUrl('')
    setPracticeMode('mixed')
    setPracticeModal(true)
    const kp = selectedKp
    if (!kp) { setPracticeModal(false); return }

    try {
      // 调用后端增强智能生成端点，由服务端完成：
      // 1. 多渠道搜索题库（knowledge_points + question_text 双重匹配）
      // 2. AI 补全差额（最多10题）
      // 3. 去重合并、创建练习、生成HTML
      const { data } = await apiClient.post(`/api/curriculum/ai-practice/${kpId}/smart-generate`, {
        topic: practiceTopic.trim() || undefined,
        subject: practiceSubject || undefined,
        grade: practiceGrade || undefined,
      }, { timeout: 180000 })
      if (data.file_url) {
        setPracticeHtmlUrl(data.file_url)
        setMixedAiQuestions([])
        setMixedBankIds([])
        message.success(`${data.message || t('smartPracticeGenerated', { total: data.total })}，${t('practiceNotBoundHint')}`, 5)
      } else {
        message.error(data?.message || t('practiceGenerateEmpty'))
      }
    } catch (err: any) {
      // 如果后端返回了详细错误，直接显示
      const detail = err?.response?.data?.detail
      if (detail) {
        message.error(detail)
      } else {
        message.error(t('smartPracticeFailed'))
      }
      setPracticeModal(false)
    } finally {
      setPracticeLoading(false)
    }
  }
  const [binderOpen, setBinderOpen] = useState(false)
  const [binderKpId, setBinderKpId] = useState(0)
  const [binderKpName, setBinderKpName] = useState('')

  // ── AI 生成课程弹窗 ──
  const [aiGeneratorOpen, setAiGeneratorOpen] = useState(false)

  // ── 教师操作图标显隐 ──
  const [showActions, setShowActions] = useState(false)

  // ── 侧栏折叠 & 分类展开状态（localStorage 持久化） ──
  const [siderCollapsed, setSiderCollapsed] = useState(() => {
    try { return JSON.parse(localStorage.getItem('curriculum_sider_collapsed') || 'false') } catch { return false }
  })
  const [expandedSubjects, setExpandedSubjects] = useState<string[]>(() => {
    try {
      const saved = localStorage.getItem('curriculum_expanded_subjects')
      return saved ? JSON.parse(saved) : []
    } catch { return [] }
  })

  // ── 已停用课程（回收站）：默认不加载，教师/管理员显式打开开关才拉 ──
  // 停用课程既不在学生端也不在 /api/curriculum/tree 里，没有这个开关就等于"看不见的死数据"，
  // 只能靠 API 或改库处理；这里把它们连同恢复 / 彻底删除两个出口一起摆进管理页。
  const [showInactive, setShowInactive] = useState<boolean>(() => {
    try { return !!JSON.parse(localStorage.getItem('curriculum_show_inactive') || 'false') } catch { return false }
  })
  const [inactiveCourses, setInactiveCourses] = useState<Course[]>([])
  const [inactiveLoading, setInactiveLoading] = useState(false)
  // 正在恢复 / 彻底删除的课程 id：按钮 loading，顺带防重复点击
  const [courseBusyId, setCourseBusyId] = useState<number | null>(null)

  // 专注模式：CSS 隐藏全局顶栏与导航侧栏，学科侧栏折叠成图标条（不是隐藏——课程还得能切）。
  // 纯视图开关，不动任何数据；Esc 或再点一次退出，档位记进 localStorage。
  const [zen, setZen] = useState(() => {
    try { return JSON.parse(localStorage.getItem('curriculum_zen') || 'false') === true } catch { return false }
  })
  const preZenSiderRef = useRef<boolean | null>(null)

  // 持久化侧栏折叠状态
  useEffect(() => {
    localStorage.setItem('curriculum_sider_collapsed', JSON.stringify(siderCollapsed))
  }, [siderCollapsed])

  useEffect(() => { localStorage.setItem('curriculum_zen', JSON.stringify(zen)) }, [zen])

  useLayoutEffect(() => {
    document.body.classList.toggle('cur-zen', zen)
    if (zen) {
      if (preZenSiderRef.current === null) preZenSiderRef.current = siderCollapsed
      setSiderCollapsed(true)
    } else if (preZenSiderRef.current !== null) {
      setSiderCollapsed(preZenSiderRef.current)   // 退回来时还原用户原来的折叠选择
      preZenSiderRef.current = null
    }
    if (!zen) return
    return () => document.body.classList.remove('cur-zen')
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [zen])

  // 窄屏（<960）没有侧栏可收，专注只会把顶栏藏掉、退出按钮又不在，平板上没 Esc 就出不去
  useEffect(() => {
    if (zen && Object.keys(screens).length > 0 && !screens.md) setZen(false)
  }, [zen, screens.md])

  // 有二级弹层时 Esc 归弹层自己处理，别顺手把视野档位也改了
  useEffect(() => {
    if (!zen) return
    const onKey = (e: KeyboardEvent) => {
      if (e.key !== 'Escape') return
      // 只看「有没有还看得见的弹层」：关闭后的 .ant-modal-wrap 会以 display:none 残留
      const overlayVisible = ['.ant-modal-wrap', '.ant-drawer-open'].some((sel) =>
        [...document.querySelectorAll(sel)].some((el) => {
          const cs = getComputedStyle(el)
          return cs.display !== 'none' && cs.visibility !== 'hidden'
        }))
      if (overlayVisible) return
      setZen(false)
    }
    document.addEventListener('keydown', onKey)
    return () => document.removeEventListener('keydown', onKey)
  }, [zen])

  // 持久化分类展开状态
  useEffect(() => {
    localStorage.setItem('curriculum_expanded_subjects', JSON.stringify(expandedSubjects))
  }, [expandedSubjects])

  // 持久化「显示已停用课程」开关
  useEffect(() => {
    localStorage.setItem('curriculum_show_inactive', JSON.stringify(showInactive))
  }, [showInactive])

  // 拉取已停用课程：列表接口不带章节树，逐条取详情 hydrate。
  // 停用记录一般是改名重建留下的零星课程（个位数），并行取详情代价可忽略，
  // 但侧栏的章节/知识点统计和右侧课程树渲染都依赖这份 chapters 数据。
  const loadInactiveCourses = useCallback(async () => {
    setInactiveLoading(true)
    try {
      const { courses: rows } = await curriculumApi.listCourses({ status: 'inactive' })
      const hydrated = await Promise.all(
        rows.map(async (c) => {
          try { return await curriculumApi.getCourse(c.id) } catch { return c }
        }),
      )
      setInactiveCourses(hydrated)
    } catch (err: unknown) {
      const detail = (err as { response?: { data?: { detail?: string } } })?.response?.data?.detail
      message.error(detail || t('loadInactiveCoursesFailed'))
      setInactiveCourses([])
    } finally {
      setInactiveLoading(false)
    }
  }, [t])

  useEffect(() => {
    if (isTeacherOrAdmin && showInactive) {
      loadInactiveCourses()
    } else {
      setInactiveCourses([])
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [showInactive, isTeacherOrAdmin])

  // 在「在用 + （开关打开时的）已停用」两个列表里找课程：树区标题、拖拽排序、上移下移都要用，
  // 否则选中停用课程时这些逻辑会找不到课程而静默失效。
  const findCourseById = useCallback((courseId: number | null | undefined): Course | undefined => {
    if (courseId == null) return undefined
    return courses.find((c) => c.id === courseId)
      ?? (showInactive ? inactiveCourses.find((c) => c.id === courseId) : undefined)
  }, [courses, inactiveCourses, showInactive])

  // 统计一门课下的章节数 / 知识点数 / 挂接资源数：停用与彻底删除的确认框都要写清"会连带影响什么"
  const countCourseNodes = (course?: Course) => {
    let chapters = 0
    let kps = 0
    let resources = 0
    const walk = (list?: ChapterTreeNode[]) => {
      for (const node of list || []) {
        chapters += 1
        for (const kp of node.knowledge_points || []) {
          kps += 1
          resources += kp.resource_count || 0
        }
        if (node.children?.length) walk(node.children)
      }
    }
    walk(course?.chapters)
    return { chapters, kps, resources }
  }

  // 用户手动点击课程时保存到 localStorage
  const handleSelectCourse = (courseId: number) => {
    setActiveCourseId(courseId)
    localStorage.setItem('curriculum_active_course_id', JSON.stringify(courseId))
  }

  // 切换分类展开/收起
  const toggleSubject = (subject: string) => {
    setExpandedSubjects((prev) =>
      prev.includes(subject) ? prev.filter((s) => s !== subject) : [...prev, subject]
    )
  }

  // 客户端推断课程所属大类（兼容旧数据）
  const getCourseSubject = useCallback((course: Course): string => {
    if (course.subject) return course.subject
    const nameMap: [string, string][] = [
      ['技术与设计', '通用技术'],
      ['数据与计算', '信息科技'],
      ['信息系统与社会', '信息科技'],
      ['人工智能', '人工智能'],
    ]
    for (const [kw, subj] of nameMap) {
      if (course.name.includes(kw)) return subj
    }
    return ''
  }, [])

  // 当选中的课程变化时，自动展开其所属分类
  useEffect(() => {
    if (!activeCourseId) return
    const course = findCourseById(activeCourseId)
    if (!course) return
    const subj = course.subject || getCourseSubject(course) || t('uncategorized')
    if (!expandedSubjects.includes(subj)) {
      setTimeout(() => setExpandedSubjects((prev) => [...prev, subj]), 0)
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [activeCourseId])

  // ── 加载课程树 ──
  const loadTree = useCallback(async () => {
    setLoading(true)
    try {
      const data = await curriculumApi.getCurriculumTree()
      setCourses(data)
      // 顺带问一句"哪些知识点已有讲演"，供行内播放按钮使用（不阻塞列表渲染）
      const kpIds: number[] = []
      const walk = (ch: ChapterTreeNode) => {
        ;(ch.knowledge_points || []).forEach((k) => kpIds.push(k.id))
        ;(ch.children || []).forEach(walk)
      }
      (data || []).forEach((c: Course) => (c.chapters || []).forEach(walk))
      if (kpIds.length) {
        getCastBatch(kpIds)
          .then((r) => setCastMap(r.items || {}))
          .catch(() => { /* 拿不到就不显示播放按钮，不影响课程列表 */ })
      }
      // 开关开着时一起刷新：否则编辑停用课程的章节/知识点后，侧栏与统计不会跟进
      if (showInactive && isTeacherOrAdmin) await loadInactiveCourses()
    } catch (err: unknown) {
      const detail = (err as { response?: { data?: { detail?: string } } })?.response?.data?.detail
      message.error(detail || t('loadCourseDataFailed'))
    } finally {
      setLoading(false)
    }
  }, [t, showInactive, isTeacherOrAdmin, loadInactiveCourses])

  useEffect(() => {
    const fetchData = async () => {
      await loadTree()
    }
    fetchData()
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  // 当课程列表变化时，确保有选中课程（兜底优先落在在用课程上，停用课程只在手动点选时选中；
  // 关掉开关或彻底删除当前选中的停用课程时，也会由这里回落到第一门在用课程）
  useEffect(() => {
    if (courses.length === 0 && inactiveCourses.length === 0) return
    if (!findCourseById(activeCourseId)) {
      setTimeout(() => setActiveCourseId(courses[0]?.id ?? inactiveCourses[0]?.id ?? null), 0)
    }
  }, [courses, inactiveCourses, activeCourseId, findCourseById])

  // 切换课程时收起右侧详情面板，避免上一门课的知识点残留在面板里
  useEffect(() => {
    setSelectedKp(null)
    setKpResources([])
  }, [activeCourseId])

  // ── 选中知识点并拉关联资源（树点击、上一个/下一个都走这里） ──
  const selectKp = (kpData: KnowledgePoint) => {
    setKpLoading(true)
    setSelectedKp(kpData)
    ;(async () => {
      try {
        const res = await curriculumApi.getKpResources(kpData.id)
        setKpResources(res.resources)
      } catch {
        setKpResources([])
      } finally {
        setKpLoading(false)
      }
    })()
  }

  // ── 树节点选择 ──
  const handleTreeSelect = (_selectedKeys: React.Key[], info: Record<string, unknown>) => {
    const node = info.node as Record<string, unknown> | undefined
    if (node?.isKp) {
      const kpData = node.data as KnowledgePoint
      // 再点一次已选中的知识点 = 收起面板（面板本身也有收起按钮）
      if (selectedKp?.id === kpData.id) {
        setSelectedKp(null)
        setKpResources([])
        return
      }
      selectKp(kpData)
    }
  }

  // ── 课程 CRUD ──
  const handleCreateCourse = () => {
    setEditingCourse(null)
    courseForm.resetFields()
    setCourseModal(true)
  }

  const handleEditCourse = (course: Course) => {
    setEditingCourse(course)
    // grade 存的是 "高一|高二" 字符串；tags 模式的 Select 必须给数组，
    // 否则整串会显示成一个粘住的标签，并且 antd 会报 value-should-be-array
    courseForm.setFieldsValue({
      ...course,
      grade: String(course.grade || '').split('|').map((s) => s.trim()).filter(Boolean),
    })
    setCourseModal(true)
  }

  const handleSaveCourse = async () => {
    try {
      const values = await courseForm.validateFields()
      // 表单里 grade 是数组，入库/本地 patch 统一回 "高一|高二"（后端 _split_grades 认这个格式）
      const payload = { ...values, grade: Array.isArray(values.grade) ? values.grade.join('|') : values.grade }
      setSavingCourse(true)
      if (editingCourse) {
        await curriculumApi.updateCourse(editingCourse.id, payload)
        // 只改当前课程对象：侧栏名称、课程头、分组都会跟着变，章节树不重拉
        const patch: Partial<Course> = {}
        for (const [key, value] of Object.entries(payload)) {
          if (value !== undefined) (patch as Record<string, unknown>)[key] = value
        }
        // 只改名称/描述/学科等展示字段时局部更新；改排序号会影响侧栏顺序，退回一次全量
        if (values.sort_order !== undefined && Number(values.sort_order) !== Number(editingCourse.sort_order)) {
          await loadTree()
        } else {
          patchCourseLocal(editingCourse.id, patch)
        }
        message.success(t('courseUpdated'))
      } else {
        await curriculumApi.createCourse(payload)
        message.success(t('courseCreated'))
      }
      setCourseModal(false)
      if (!editingCourse) await loadTree()
    } catch (err: unknown) {
      const detail = (err as { response?: { data?: { detail?: string } } })?.response?.data?.detail
      if (detail) {
        message.error(detail)
      }
    } finally {
      setSavingCourse(false)
    }
  }

  // ── 已停用课程：恢复为在用 ──
  const handleRestoreCourse = async (course: Course) => {
    setCourseBusyId(course.id)
    try {
      await curriculumApi.updateCourse(course.id, { status: 'active' })
      message.success(t('courseRestored'))
      setInactiveCourses((prev) => prev.filter((c) => c.id !== course.id))
      await loadTree()   // 恢复后它出现在在用列表里，选中状态保持不变
    } catch (err: unknown) {
      const detail = (err as { response?: { data?: { detail?: string } } })?.response?.data?.detail
      message.error(detail || t('operationFailed'))
    } finally {
      setCourseBusyId(null)
    }
  }

  // ── 停用课程（软下架）：改名重建、临时下线都走这里，而不是删掉再重建、留下一堆看不见的孤儿记录 ──
  const handleDisableCourse = (course: Course) => {
    modalApi.confirm({
      title: t('confirmDisableCourse'),
      content: t('confirmDisableCourseDesc', { name: course.name }),
      okText: t('disableCourse'),
      cancelText: t('cancel'),
      mask: { closable: false },
      onOk: async () => {
        setCourseBusyId(course.id)
        try {
          await curriculumApi.updateCourse(course.id, { status: 'inactive' })
          // 开关开着时它会就地挪进「已停用课程」分组；关着时要提醒一句去哪儿找回来
          message.success(showInactive ? t('courseDisabled') : t('courseDisabledHidden'))
          await loadTree()
        } catch (err: unknown) {
          const detail = (err as { response?: { data?: { detail?: string } } })?.response?.data?.detail
          message.error(detail || t('operationFailed'))
        } finally {
          setCourseBusyId(null)
        }
      },
    })
  }

  // ── 彻底删除（后端硬删除，级联章节/知识点/资源挂接，不可撤销）：停用课程与在用课程共用 ──
  const handleHardDeleteCourse = (course: Course) => {
    const { chapters, kps, resources } = countCourseNodes(course)
    const vars = { name: course.name, chapters, kps, resources }
    modalApi.confirm({
      title: t('confirmHardDeleteCourse'),
      // 在用课程额外提示一句"只是不想让学生看到就用停用"，防止把误删当清理
      content: course.status === 'inactive'
        ? t('confirmHardDeleteCourseDesc', vars)
        : t('confirmHardDeleteCourseDescActive', vars),
      okText: t('hardDeleteCourse'),
      okButtonProps: { danger: true },
      cancelText: t('cancel'),
      mask: { closable: false },
      onOk: async () => {
        setCourseBusyId(course.id)
        try {
          await curriculumApi.deleteCourse(course.id)
          message.success(t('courseDeleted'))
          setInactiveCourses((prev) => prev.filter((c) => c.id !== course.id))
          if (activeCourseId === course.id) setActiveCourseId(null)
          await loadTree()   // 删在用课程时刷新树；删停用课程时顺带同步侧栏统计
        } catch (err: unknown) {
          const detail = (err as { response?: { data?: { detail?: string } } })?.response?.data?.detail
          message.error(detail || t('deleteFailed'))
        } finally {
          setCourseBusyId(null)
        }
      },
    })
  }

  // ── 章节 CRUD ──
  const handleCreateChapter = (courseId: number, parentId?: number | null) => {
    setEditingChapter(null)
    chapterForm.resetFields()
    chapterForm.setFieldsValue({ course_id: courseId, parent_id: parentId ?? null })
    setChapterModal(true)
  }

  const handleEditChapter = (chapter: ChapterTreeNode) => {
    setEditingChapter(chapter)
    chapterForm.setFieldsValue(chapter)
    setChapterModal(true)
  }

  const handleSaveChapter = async () => {
    try {
      const values = await chapterForm.validateFields()
      setSavingChapter(true)
      if (editingChapter) {
        await curriculumApi.updateChapter(editingChapter.id, values)
        const sameCourse = Number(values.course_id) === editingChapter.course_id
        const sameParent = (values.parent_id ?? null) === (editingChapter.parent_id ?? null)
        if (sameCourse && sameParent) {
          const patch: Partial<ChapterTreeNode> = { name: values.name }
          if (values.description !== undefined) patch.description = values.description
          if (values.sort_order !== undefined) patch.sort_order = values.sort_order
          patchChaptersLocal(
            editingChapter.course_id,
            (list) => sortChapterTree(patchChapterNode(list, editingChapter.id, patch)),
          )
        } else {
          // 换课程/换父章节属于结构移动，局部拼接容易出错，退回一次全量
          await loadTree()
        }
        message.success(t('chapterUpdated'))
      } else {
        await curriculumApi.createChapter(values)
        message.success(t('chapterCreated'))
        await loadTree()
      }
      setChapterModal(false)
    } catch (err: unknown) {
      const detail = (err as { response?: { data?: { detail?: string } } })?.response?.data?.detail
      if (detail) {
        message.error(detail)
      }
    } finally {
      setSavingChapter(false)
    }
  }

  const handleDeleteChapter = async (chapterId: number) => {
    try {
      const courseId = findCourseIdOfChapter(chapterId)
      const owner = [...courses, ...inactiveCourses].find((c) => c.id === courseId)
      const removed = owner ? findChapterById(owner.chapters || [], chapterId) : null
      await curriculumApi.deleteChapter(chapterId)
      message.success(t('chapterDeleted'))
      if (courseId) {
        patchChaptersLocal(courseId, (list) => removeChapterNode(list, chapterId))
      } else {
        await loadTree()
      }
      // 删掉的章节里正好包含当前打开的知识点：面板一并收起
      if (selectedKp && collectKpIds(removed).includes(selectedKp.id)) {
        setSelectedKp(null)
        setKpResources([])
      }
      // 清掉被删章节及其后代的展开键，避免 expandedKeys 里留死 key
      const removedKeys = collectChapterIds(removed).map((id) => `ch_${id}`)
      if (removedKeys.length) {
        setExpandedKeys((prev) => prev.filter((k) => !removedKeys.includes(String(k))))
      }
    } catch (err: unknown) {
      const detail = (err as { response?: { data?: { detail?: string } } })?.response?.data?.detail
      message.error(detail || t('deleteFailed'))
    }
  }

  // ── 排序公共逻辑（拖拽与上移/下移共用）──
  // 同级序号留间隔：移动一条只需要改这一条（取前后中值），不再整组重写；
  // 源组留个空洞无所谓，少一次批量写入就少一次"部分失败留下重复序号"的机会。
  const SORT_GAP = 100
  const reorderingRef = useRef(false)

  // 容器定位：返回同级数组 + 该数组所属的父章节（顶级为 null）
  const findContainer = (
    items: any[], searchKey: string, parentId: number | null = null,
  ): { list: any[]; parentId: number | null } | null => {
    for (const item of items) {
      if (`ch_${item.id}` === searchKey) return { list: items, parentId }
      if (item.children?.length) {
        const found = findContainer(item.children, searchKey, item.id)
        if (found) return found
      }
      if (searchKey.startsWith('kp_') && item.knowledge_points?.some((k: any) => `kp_${k.id}` === searchKey)) {
        return { list: item.knowledge_points, parentId: item.id }
      }
    }
    return null
  }

  const findChapterById = (items: any[], id: number): any | null => {
    for (const ch of items) {
      if (ch.id === id) return ch
      if (ch.children) {
        const found = findChapterById(ch.children, id)
        if (found) return found
      }
    }
    return null
  }

  // ── 局部更新工具：编辑单个课程/章节/知识点时只改对应节点，不整树重拉 ──
  const patchCourseLocal = (courseId: number, patch: Partial<Course>) => {
    const apply = (c: Course) => (c.id === courseId ? { ...c, ...patch } : c)
    setCourses((prev) => prev.map(apply))
    setInactiveCourses((prev) => prev.map(apply))
  }

  const patchChaptersLocal = (
    courseId: number,
    updater: (chapters: ChapterTreeNode[]) => ChapterTreeNode[],
  ) => {
    const apply = (c: Course) => (c.id === courseId ? { ...c, chapters: updater(c.chapters || []) } : c)
    setCourses((prev) => prev.map(apply))
    setInactiveCourses((prev) => prev.map(apply))
  }

  // 章节/KP 列表按 sort_order 排一下，手工改排序号后本地顺序也能立刻对上
  const sortChapterTree = (list: ChapterTreeNode[]): ChapterTreeNode[] =>
    [...list]
      .sort((a, b) => Number(a.sort_order ?? 0) - Number(b.sort_order ?? 0))
      .map((ch) => ({
        ...ch,
        children: ch.children ? sortChapterTree(ch.children) : ch.children,
        knowledge_points: ch.knowledge_points
          ? [...ch.knowledge_points].sort((a, b) => Number(a.sort_order ?? 0) - Number(b.sort_order ?? 0))
          : ch.knowledge_points,
      }))

  const patchChapterNode = (
    list: ChapterTreeNode[], chapterId: number, patch: Partial<ChapterTreeNode>,
  ): ChapterTreeNode[] =>
    list.map((ch) => (
      ch.id === chapterId
        ? { ...ch, ...patch }
        : { ...ch, children: ch.children ? patchChapterNode(ch.children, chapterId, patch) : ch.children }
    ))

  const removeChapterNode = (list: ChapterTreeNode[], chapterId: number): ChapterTreeNode[] =>
    list
      .filter((ch) => ch.id !== chapterId)
      .map((ch) => ({ ...ch, children: ch.children ? removeChapterNode(ch.children, chapterId) : ch.children }))

  const patchKpNode = (
    list: ChapterTreeNode[], kpId: number, patch: Partial<KnowledgePoint>,
  ): ChapterTreeNode[] =>
    list.map((ch) => ({
      ...ch,
      knowledge_points: (ch.knowledge_points || []).map((kp) => (kp.id === kpId ? { ...kp, ...patch } : kp)),
      children: ch.children ? patchKpNode(ch.children, kpId, patch) : ch.children,
    }))

  const removeKpNode = (list: ChapterTreeNode[], kpId: number): ChapterTreeNode[] =>
    list.map((ch) => ({
      ...ch,
      knowledge_points: (ch.knowledge_points || []).filter((kp) => kp.id !== kpId),
      children: ch.children ? removeKpNode(ch.children, kpId) : ch.children,
    }))

  const findCourseIdOfChapter = (chapterId: number): number | null => {
    const hasChapter = (list: ChapterTreeNode[]): boolean =>
      list.some((ch) => ch.id === chapterId || (ch.children ? hasChapter(ch.children) : false))
    return [...courses, ...inactiveCourses].find((c) => hasChapter(c.chapters || []))?.id ?? null
  }

  const findCourseIdOfKp = (kpId: number): number | null => {
    const hasKp = (list: ChapterTreeNode[]): boolean =>
      list.some((ch) => (ch.knowledge_points || []).some((kp) => kp.id === kpId)
        || (ch.children ? hasKp(ch.children) : false))
    return [...courses, ...inactiveCourses].find((c) => hasKp(c.chapters || []))?.id ?? null
  }

  const collectKpIds = (chapter: ChapterTreeNode | null | undefined): number[] =>
    chapter
      ? [
          ...(chapter.knowledge_points || []).map((kp) => kp.id),
          ...(chapter.children || []).flatMap(collectKpIds),
        ]
      : []

  const orderBetween = (prev: number | null, next: number | null): number => {
    if (prev === null && next === null) return SORT_GAP
    if (prev === null) return (next as number) - SORT_GAP
    if (next === null) return (prev as number) + SORT_GAP
    return Math.round(((prev as number) + (next as number)) / 2)
  }

  /** 目标顺序数组 -> 最小改动计划（缝隙不够时整组按步长重排，且只提交有变化的行） */
  const planForMove = (
    type: 'chapter' | 'knowledge_point' | 'course',
    targetList: any[], movedId: number, parentId: number | null,
    /** 仅 type='course' 且真的在改归属时传：跨学科移动课程 */
    subject?: string,
  ): curriculumApi.ReorderItem[] => {
    const idx = targetList.findIndex(x => x.id === movedId)
    if (idx < 0) return []
    const prev = idx > 0 ? Number(targetList[idx - 1].sort_order ?? 0) : null
    const next = idx < targetList.length - 1 ? Number(targetList[idx + 1].sort_order ?? 0) : null
    const mk = (id: number, order: number): curriculumApi.ReorderItem => (
      type === 'chapter'
        ? { type: 'chapter', id, sort_order: order, parent_id: parentId }
        : type === 'knowledge_point'
          ? { type: 'knowledge_point', id, sort_order: order, chapter_id: parentId }
          : (subject ? { type: 'course', id, sort_order: order, subject } : { type: 'course', id, sort_order: order })
    )
    const want = orderBetween(prev, next)
    const fits = (prev === null || want > prev) && (next === null || want < next)
    if (fits) return [mk(movedId, want)]
    const items: curriculumApi.ReorderItem[] = []
    targetList.forEach((x, i) => {
      const order = i * SORT_GAP
      if (Number(x.sort_order ?? -1) !== order) items.push(mk(x.id, order))
    })
    return items
  }

  const submitReorder = async (orderedList: curriculumApi.ReorderItem[]) => {
    if (!orderedList.length) return
    if (reorderingRef.current) { message.warning(t('sortInProgress')); return }
    reorderingRef.current = true
    try {
      await curriculumApi.reorderNodes(orderedList)
      message.success(t('sortUpdated'))
    } catch (err: unknown) {
      // 后端"整批校验、要么全改要么都不改"，被拒时把原因原样回给教师
      const detail = (err as { response?: { data?: { detail?: string } } })?.response?.data?.detail
      message.error(detail || t('operationFailed'))
    } finally {
      reorderingRef.current = false
      loadTree()   // 无论成败都以服务端为准刷新
    }
  }

  /** 上移 / 下移：不依赖拖拽，触屏与键盘也能精确定位 */
  const moveSibling = async (kind: 'ch' | 'kp', node: any, dir: -1 | 1) => {
    const course = findCourseById(activeCourseId)
    if (!course) return
    const container = findContainer(course.chapters || [], `${kind}_${node.id}`)
    if (!container) return
    const list = container.list
    const idx = list.findIndex(x => x.id === node.id)
    const to = idx + dir
    if (idx < 0 || to < 0 || to >= list.length) return
    const swapped = [...list]
    swapped[idx] = list[to]
    swapped[to] = list[idx]
    await submitReorder(planForMove(kind === 'ch' ? 'chapter' : 'knowledge_point', swapped, node.id, container.parentId))
  }

  // ── 拖动排序（同级重排 + 跨层级移动）──
  const handleTreeDrop = async (info: { dragNode: DataNode; node: DataNode; dropPosition: number; dropToGap: boolean }) => {
    if (!isTeacherOrAdmin) return
    const { dragNode, node, dropPosition, dropToGap } = info
    const dragKey = dragNode.key as string
    const dropKey = node.key as string
    const [dragPrefix] = dragKey.split('_')
    const [dropPrefix] = dropKey.split('_')
    const dragId = parseInt(dragKey.split('_')[1], 10)
    const course = findCourseById(activeCourseId)
    if (!course) return
    const roots = course.chapters || []
    const isCh = dragPrefix === 'ch'
    const keyOf = (x: any) => (isCh ? `ch_${x.id}` : `kp_${x.id}`)

    // CASE 1：拖到间隙 = 重排（同父级或跨父级都支持）
    if (dropToGap) {
      if (dragPrefix !== dropPrefix) {
        message.warning(t('cannotDragDifferentType'))
        return
      }
      const source = findContainer(roots, dragKey)
      const target = findContainer(roots, dropKey)
      if (!source || !target) return
      const moved = source.list.find((x: any) => keyOf(x) === dragKey)
      if (!moved) return
      const sameList = source.list === target.list
      const rest = source.list.filter((x: any) => x.id !== dragId)
      const base = sameList ? rest : target.list
      const toIdx = base.findIndex((x: any) => keyOf(x) === dropKey)
      if (toIdx < 0) {
        message.warning(t('cannotDragDifferentType'))
        return
      }
      const insertAt = dropPosition === -1 ? toIdx : toIdx + 1
      const targetList = [...base.slice(0, insertAt), moved, ...base.slice(insertAt)]
      await submitReorder(planForMove(isCh ? 'chapter' : 'knowledge_point', targetList, dragId, target.parentId))
      return
    }

    // CASE 2：拖进节点内部 = 改变层级（追加到该章末尾）
    if (dropPrefix !== 'ch') {
      message.warning(t('canOnlyDragToChapter'))
      return
    }
    const targetChapterId = parseInt(dropKey.split('_')[1], 10)
    const source = findContainer(roots, dragKey)
    if (!source) return
    const moved = source.list.find((x: any) => keyOf(x) === dragKey)
    if (!moved) return

    if (isCh) {
      const wouldCycle = (parentId: number, searchId: number): boolean => {
        if (parentId === searchId) return true
        const parent = findChapterById(roots, parentId)
        if (!parent?.children) return false
        return parent.children.some((c: any) => c.id === searchId || wouldCycle(c.id, searchId))
      }
      if (wouldCycle(targetChapterId, dragId)) {
        message.warning(t('cannotDragToSelf'))
        return
      }
      const targetChildren = (findChapterById(roots, targetChapterId)?.children || []).filter((c: any) => c.id !== dragId)
      await submitReorder(planForMove('chapter', [...targetChildren, moved], dragId, targetChapterId))
      return
    }

    if (source.parentId === targetChapterId) {
      message.info(t('kpAlreadyInChapter'))
      return
    }
    const targetKps = (findChapterById(roots, targetChapterId)?.knowledge_points || []).filter((k: any) => k.id !== dragId)
    await submitReorder(planForMove('knowledge_point', [...targetKps, moved], dragId, targetChapterId))
  }
  // ── 知识点 CRUD ──
  const handleCreateKp = (chapterId: number) => {
    setEditingKp(null)
    kpForm.resetFields()
    kpForm.setFieldsValue({ chapter_id: chapterId })
    setKpModal(true)
  }

  const handleEditKp = (kp: KnowledgePoint) => {
    setEditingKp(kp)
    kpForm.setFieldsValue(kp)
    setKpModal(true)
  }

  // AI 工具下拉：统一入口，原本内联在面板 JSX 里
  const handleAiTool = (key: string) => {
    if (!selectedKp) return
    if (key === 'lesson-plan') handleAiLessonPlan(selectedKp.id)
    else if (key === 'recommend') handleAiRecommend(selectedKp.id)
    else if (key === 'courseware') handleAiCourseware(selectedKp.id)
    else if (key === 'podcast') handleAiPodcast(selectedKp.id)
    else if (key === 'cast') {
      // 方案 1：不是自己创建的讲演只能看，直接进播放页，不打开编辑弹窗
      const brief = castMap[String(selectedKp.id)]
      const editable = !(brief?.duo || brief?.single)
        || !!(brief?.duo?.mine || brief?.single?.mine)
      if (editable) {
        setCastKp(selectedKp)
        setCastModalOpen(true)
      } else {
        navigate(`/learn/${selectedKp.id}`)
      }
    }
  }

  // 收起右侧知识点详情面板
  const handleCloseKpPanel = () => {
    setSelectedKp(null)
    setKpResources([])
  }

  // 面板内改动资源（解绑/排序/重置）后刷新列表
  const reloadKpResources = useCallback(async () => {
    if (!selectedKp) return
    try {
      const res = await curriculumApi.getKpResources(selectedKp.id)
      setKpResources(res.resources)
    } catch { /* 刷新失败就保留现有列表 */ }
  }, [selectedKp])

  const handleSaveKp = async () => {
    try {
      const values = await kpForm.validateFields()
      setSavingKp(true)
      if (editingKp) {
        await curriculumApi.updateKnowledgePoint(editingKp.id, values)
        const sameChapter = Number(values.chapter_id) === editingKp.chapter_id
        const courseId = findCourseIdOfKp(editingKp.id)
        if (sameChapter && courseId) {
          const patch: Partial<KnowledgePoint> = { name: values.name }
          for (const field of ['description', 'learning_objectives', 'difficulty', 'estimated_minutes'] as const) {
            if (values[field] !== undefined) patch[field] = values[field]
          }
          if (values.sort_order !== undefined) patch.sort_order = values.sort_order
          patchChaptersLocal(
            courseId,
            (list) => sortChapterTree(patchKpNode(list, editingKp.id, patch)),
          )
        } else {
          // 换章节属于结构移动，退回一次全量
          await loadTree()
        }
        message.success(t('kpUpdated'))
      } else {
        await curriculumApi.createKnowledgePoint(values)
        message.success(t('kpCreated'))
        await loadTree()
      }
      setKpModal(false)
      // 编辑的正是当前打开的知识点时，刷新右侧面板，别显示旧内容
      if (editingKp && selectedKp?.id === editingKp.id) {
        try {
          const fresh = await curriculumApi.getKnowledgePoint(editingKp.id)
          setSelectedKp(fresh)
        } catch { /* 面板保持原样 */ }
      }
    } catch (err: unknown) {
      const detail = (err as { response?: { data?: { detail?: string } } })?.response?.data?.detail
      if (detail) {
        message.error(detail)
      }
    } finally {
      setSavingKp(false)
    }
  }

  const handleDeleteKp = async (kpId: number) => {
    try {
      const courseId = findCourseIdOfKp(kpId)
      await curriculumApi.deleteKnowledgePoint(kpId)
      message.success(t('kpDeleted'))
      if (courseId) {
        patchChaptersLocal(courseId, (list) => removeKpNode(list, kpId))
      } else {
        await loadTree()
      }
      if (selectedKp?.id === kpId) {
        setSelectedKp(null)
        setKpResources([])
      }
    } catch (err: unknown) {
      const detail = (err as { response?: { data?: { detail?: string } } })?.response?.data?.detail
      message.error(detail || t('deleteFailed'))
    }
  }

  // ── 学习进度 ──
  const handleUpdateProgress = async (kpId: number, status: string) => {
    try {
      await curriculumApi.updateProgress(kpId, status)
      message.success(status === 'completed' ? t('markedCompleted') : t('statusUpdated'))
      loadTree()
      // 刷新当前知识点详情
      if (selectedKp?.id === kpId) {
        const kp = await curriculumApi.getKnowledgePoint(kpId)
        setSelectedKp(kp)
      }
    } catch (err: unknown) {
      const detail = (err as { response?: { data?: { detail?: string } } })?.response?.data?.detail
      message.error(detail || t('updateFailed'))
    }
  }

  // ── 构建 Ant Design Tree 数据 ──
  const buildTreeData = (course: Course) => {
    const chapters = course.chapters || []
    return chapters.map((ch) => buildChapterNode(ch))
  }

  const buildChapterNode = (ch: ChapterTreeNode): Record<string, unknown> => {
    const isLeaf = !ch.children?.length && !ch.knowledge_points?.length
    const node: Record<string, unknown> = {
      title: renderChapterTitle(ch),
      key: `ch_${ch.id}`,
      isLeaf,
      data: ch,
    }
    const children: Record<string, unknown>[] = []

    // 子章节
    if (ch.children?.length) {
      children.push(...ch.children.map((c) => buildChapterNode(c)))
    }
    // 知识点
    if (ch.knowledge_points?.length) {
      children.push(...ch.knowledge_points.map((kp) => ({
        title: renderKpTitle(kp),
        key: `kp_${kp.id}`,
        isLeaf: true,
        isKp: true,
        data: kp,
      })))
    }
    if (children.length) {
      node.children = children
    }
    return node
  }

  // 上移 / 下移：不依赖拖拽，触屏和键盘也能精确定位
  const renderMoveButtons = (kind: 'ch' | 'kp', node: any) => (
    <>
      <Tooltip title={t('moveUp')}>
        <Button
          type="text"
          size="small"
          icon={<ArrowUpOutlined />}
          onClick={(ev) => { ev.stopPropagation(); void moveSibling(kind, node, -1) }}
        />
      </Tooltip>
      <Tooltip title={t('moveDown')}>
        <Button
          type="text"
          size="small"
          icon={<ArrowDownOutlined />}
          onClick={(ev) => { ev.stopPropagation(); void moveSibling(kind, node, 1) }}
        />
      </Tooltip>
    </>
  )

  // 某一章是否已「展开到最深层」：本章 + 所有子章节都在 expandedKeys 里
  const isChapterFullyOpen = (ch: ChapterTreeNode) =>
    collectChapterIds(ch).every((id) => expandedKeys.includes(`ch_${id}`))

  // 章节级展开/收起：一次展开本章所有子章节；知识点是叶子，随所属章节展开
  const toggleChapterExpand = (ch: ChapterTreeNode) => {
    const keys = collectChapterIds(ch).map((id) => `ch_${id}`)
    const allOpen = keys.every((k) => expandedKeys.includes(k))
    setExpandedKeys((prev) => (
      allOpen
        ? prev.filter((k) => !keys.includes(String(k)))
        : Array.from(new Set([...prev, ...keys]))
    ))
  }

  const renderChapterTitle = (ch: ChapterTreeNode) => (
    <Space size="small">
      <MenuOutlined style={{ fontSize: 12, opacity: 0.5 }} />
      <Typography.Text strong>{ch.name}</Typography.Text>
      {(ch.children?.length || ch.knowledge_points?.length) ? (
        <Tooltip title={isChapterFullyOpen(ch) ? t('collapseChapter') : t('expandChapter')}>
          <Button
            type="text"
            size="small"
            icon={isChapterFullyOpen(ch) ? <DownOutlined /> : <RightOutlined />}
            onClick={(e) => { e.stopPropagation(); toggleChapterExpand(ch) }}
          />
        </Tooltip>
      ) : null}
      {isTeacherOrAdmin && showActions && (
        <Space size="small" style={{ marginLeft: 8 }}>
          {renderMoveButtons('ch', ch)}
          <Tooltip title={t('addSubChapter')}>
            <Button
              type="text"
              size="small"
              icon={<PlusOutlined />}
              onClick={(e) => { e.stopPropagation(); handleCreateChapter(ch.course_id, ch.id) }}
            />
          </Tooltip>
          <Tooltip title={t('addKnowledgePoint')}>
            <Button
              type="text"
              size="small"
              icon={<NodeIndexOutlined />}
              onClick={(e) => { e.stopPropagation(); handleCreateKp(ch.id) }}
            />
          </Tooltip>
          <Tooltip title={t('editTitle')}>
            <Button
              type="text"
              size="small"
              icon={<EditOutlined />}
              onClick={(e) => { e.stopPropagation(); handleEditChapter(ch) }}
            />
          </Tooltip>
          <Popconfirm title={t('confirmDeleteChapter')} onConfirm={(e) => { e?.stopPropagation(); handleDeleteChapter(ch.id) }} okText={t('confirm')} cancelText={t('cancel')}>
            <Button
              type="text"
              size="small"
              danger
              icon={<DeleteOutlined />}
              onClick={(e) => e.stopPropagation()}
            />
          </Popconfirm>
        </Space>
      )}
    </Space>
  )

  const renderKpTitle = (kp: KnowledgePoint) => {
    const brief = castMap[String(kp.id)]
    const hasCast = !!(brief?.duo || brief?.single)
    const castMinutes = Math.max(1, Math.round(
      ((brief?.duo || brief?.single)?.total_seconds || 0) / 60,
    ))
    return (
    <Space size="small" style={{ width: '100%' }}>
      <span style={{ fontSize: 12 }}>•</span>
      <Typography.Text>{kp.name}</Typography.Text>
      {hasCast && (
        <Tooltip title={`播放 AI 讲演（约 ${castMinutes} 分钟）`}>
          <Button
            type="text"
            size="small"
            className="kp-cast-play"
            icon={<PlayCircleOutlined />}
            style={{ color: 'var(--primary-color)' }}
            onClick={(e) => { e.stopPropagation(); navigate(`/learn/${kp.id}`) }}
          />
        </Tooltip>
      )}
      <Tag color={DIFFICULTY_COLORS[kp.difficulty]} style={{ fontSize: 11, lineHeight: '18px' }}>
        {t(DIFFICULTY_LABELS[kp.difficulty]) || kp.difficulty}
      </Tag>
      {(kp.resource_count ?? 0) > 0 && (
        <Tooltip title={t('boundResources', { count: kp.resource_count })}>
          <Tag color="blue" style={{ fontSize: 11, lineHeight: '18px', cursor: 'default' }}>
            {kp.resource_count}
          </Tag>
        </Tooltip>
      )}
      {kp.estimated_minutes > 0 && (
        <Typography.Text type="secondary" style={{ fontSize: 12 }}>
          {t('minutes', { minutes: kp.estimated_minutes })}
        </Typography.Text>
      )}
      {isStudent && kp.progress_status && (
        <Tag color={STATUS_COLORS[kp.progress_status]} style={{ fontSize: 11, lineHeight: '18px' }}>
          {t(STATUS_LABELS[kp.progress_status])}
        </Tag>
      )}
      {isTeacherOrAdmin && showActions && (
        <Space size="small" style={{ marginLeft: 4 }}>
          {renderMoveButtons('kp', kp)}
          <Tooltip title={t('cyEditKp')}>
            <Button
              type="text"
              size="small"
              icon={<EditOutlined />}
              onClick={(e) => { e.stopPropagation(); handleEditKp(kp) }}
            />
          </Tooltip>
          <Popconfirm title={t('confirmDeleteKp')} onConfirm={() => handleDeleteKp(kp.id)} okText={t('confirm')} cancelText={t('cancel')}>
            <Button
              type="text"
              size="small"
              danger
              icon={<DeleteOutlined />}
              onClick={(e) => e.stopPropagation()}
            />
          </Popconfirm>
        </Space>
      )}
    </Space>
    )
  }

  // ── 当前课程 ──
  const activeCourse = findCourseById(activeCourseId)
  // 停用提示条要用这份统计，别再对同一棵树遍历两遍
  const activeCourseCounts = countCourseNodes(activeCourse)

  // 切换到新课程（或课程章节首次加载完成）时默认展开全部；
  // 同一课程后续刷新数据时保留用户手动收起的状态。
  useEffect(() => {
    if (!activeCourse) {
      treeCourseRef.current = null
      setExpandedKeys([])
      return
    }
    if (treeCourseRef.current === activeCourse.id) return
    const keys = collectAllChapterKeys(activeCourse.chapters)
    if (keys.length) {
      setExpandedKeys(keys)
      treeCourseRef.current = activeCourse.id
    }
  }, [activeCourse])

  // 顶栏「展开/收起」用：当前课程全部章节 key；全部已展开时按钮变成「收起全部」
  const allChapterKeys = collectAllChapterKeys(activeCourse?.chapters)
  const allChaptersExpanded = allChapterKeys.length > 0
    && allChapterKeys.every((k) => expandedKeys.includes(k))

  // 章节下拉：所属章节、父章节都用拍平后的整棵树，保证任何 chapter_id 都能显示成名字而不是数字
  const chapterOptions = flattenChapterOptions(activeCourse?.chapters)
  // 父章节要排除自己和自己往下挂的分支（后端同样会拒，这里是不给选错的机会）
  const excludedAsParent = new Set(collectChapterIds(editingChapter))
  const parentChapterOptions = chapterOptions.filter((o) => !excludedAsParent.has(o.value))

  // Suppress unused warnings for bank/mixed practice mode (reserved for future use)
  void [practiceHtmlUrl, practiceMode, bankKeyword, bankQuestions, bankLoading, selectedBankIds, mixedAiQuestions, mixedBankIds, mixedAiCount, mixedGenLoading, mixedBankSearch, mixedBankResults, mixedBankLoading, setBankKeyword, setBankQuestions, setBankLoading, setSelectedBankIds, setMixedAiQuestions, setMixedBankIds, setMixedAiCount, setMixedGenLoading, setMixedBankSearch, setMixedBankResults, setMixedBankLoading, searchBankQuestions, toggleBankQuestion, generateFromBank, generateMixedAi, searchMixedBank, toggleMixedBank, removeMixedQuestion, generateMixedPractice, handleSmartPractice];

  // ── 按大类分组 ──
  const groupedCourses: { subject: string; courses: Course[] }[] = subjectOptions
    .map((subject) => ({
      subject,
      courses: courses.filter((c) => {
        const cs = getCourseSubject(c)
        return cs === subject
      }),
    }))
    .filter((g) => g.courses.length > 0)
  // 未匹配到任何大类的课程归入「未分类」
  const unmatchedCourses = courses.filter((c) => {
    const cs = getCourseSubject(c)
    return !cs || !subjectOptions.includes(cs)
  })
  if (unmatchedCourses.length > 0) {
    groupedCourses.push({ subject: t('uncategorized'), courses: unmatchedCourses })
  }

  // ── 侧栏拖动排序：学科（仅管理员）+ 课程（教师/管理员，可跨学科）──
  // 与右侧章节树共用同一套中值算法（orderBetween/planForMove）。课程顺序只影响侧栏
  // 和各处课程下拉，不必整树重拉，所以成功就地把新序号写回本地 courses（顺序判据与
  // /tree 的 ORDER BY sort_order, id 一致）；失败才 loadTree 以服务端为准回滚。
  type SideDrag =
    | { kind: 'subject'; name: string }
    | { kind: 'course'; id: number; subject: string }
  const [sideDrag, setSideDrag] = useState<SideDrag | null>(null)
  const [sideDrop, setSideDrop] = useState<{ key: string; pos: 'before' | 'after' | 'into' } | null>(null)
  // 上移/下移默认不显示：满屏箭头既难看又抢宽度，悬停或键盘聚焦才出现
  const [sideHover, setSideHover] = useState<string | null>(null)
  const endSideDrag = () => { setSideDrag(null); setSideDrop(null) }
  const uncategorizedLabel = t('uncategorized')
  /** 可排序的学科分组：「未分类」是前端合成的桶，不在 SUBJECTS 里，
   *  混进顺序表会被后端整批拒绝（"以下学科不在系统学科配置中：未分类"） */
  const sortableSubjects = () =>
    groupedCourses.map((g) => g.subject).filter((x) => x !== uncategorizedLabel)

  /** 一门课当前落在哪个分组（与上面 groupedCourses 的判据保持同一份逻辑） */
  const courseGroupOf = (course: Course): string => getCourseSubject(course) || uncategorizedLabel

  /** 手柄/整行的拖起属性：key 用 kind 区分，落点判定只看 sideDrag，不读 dataTransfer */
  const sideHandle = (payload: SideDrag) => ({
    draggable: true,
    onDragStart: (e: React.DragEvent) => {
      setSideDrag(payload)
      e.dataTransfer.effectAllowed = 'move'
      // Firefox 不给 setData 就不认这次拖拽
      e.dataTransfer.setData('text/plain', payload.kind === 'subject' ? `s:${payload.name}` : `c:${payload.id}`)
    },
    onDragEnd: endSideDrag,
  })

  /** 落点没变就别 setState：dragover 每移动一像素都触发，整页重渲染会拖成卡顿 */
  const markDrop = (key: string, pos: 'before' | 'after' | 'into') => {
    setSideDrop((prev) => (prev && prev.key === key && prev.pos === pos ? prev : { key, pos }))
  }

  /** 落点：拖学科时按标题行上下半区插入；拖课程时标题行整体是「并入该组」，课程行按上下半区 */
  const sideOver = (key: string, zone: 'subject' | 'course') => (e: React.DragEvent) => {
    const payload = sideDrag
    if (!payload) return
    if (zone === 'subject') {
      if (payload.kind === 'subject') {
        if (!isAdmin || payload.name === key || key === uncategorizedLabel) return
        e.preventDefault()
        e.dataTransfer.dropEffect = 'move'
        const r = e.currentTarget.getBoundingClientRect()
        markDrop(key, e.clientY < r.top + r.height / 2 ? 'before' : 'after')
      } else if (isTeacherOrAdmin && key !== uncategorizedLabel) {
        e.preventDefault()
        e.dataTransfer.dropEffect = 'move'
        markDrop(key, 'into')
      }
      return
    }
    if (payload.kind !== 'course' || !isTeacherOrAdmin) return
    e.preventDefault()
    e.dataTransfer.dropEffect = 'move'
    const r = e.currentTarget.getBoundingClientRect()
    markDrop(key, e.clientY < r.top + r.height / 2 ? 'before' : 'after')
  }

  /** 排序按钮默认不显示：满屏箭头既难看又抢宽度，改成悬停 / 触屏按下 / 键盘聚焦才显形。
   *  隐藏用 width:0 + opacity:0 而不是 display:none —— 后者会把按钮从 Tab 序列里删掉，
   *  键盘用户就再也够不到上移/下移；按钮拿到焦点时 onFocus 会把这一组展开回来。 */
  const sideActionsStyle = (key: string): React.CSSProperties => {
    const on = sideHover === key
    return {
      display: 'flex',
      gap: 0,
      flex: '0 0 auto',
      width: on ? 'auto' : 0,
      minWidth: on ? 'auto' : 0,
      opacity: on ? 1 : 0,
      overflow: 'hidden',
      pointerEvents: on ? 'auto' : 'none',
    }
  }

  const sideDropStyle = (key: string): React.CSSProperties => {
    if (!sideDrop || sideDrop.key !== key) return {}
    if (sideDrop.pos === 'into') return { background: '#e6f4ff', boxShadow: 'inset 0 0 0 1px #1677ff' }
    return { boxShadow: sideDrop.pos === 'before' ? 'inset 0 2px 0 #1677ff' : 'inset 0 -2px 0 #1677ff' }
  }

  /** 学科顺序整表提交：侧栏只显示有课的分组，没课的学科按现有顺序补在尾部 */
  const commitSubjectOrder = async (orderedVisible: string[]) => {
    if (reorderingRef.current) { message.warning(t('sortInProgress')); endSideDrag(); return }
    const visible = orderedVisible.filter((x) => x !== uncategorizedLabel)
    const payload = [...visible, ...subjectOptions.filter((x) => !visible.includes(x))]
    reorderingRef.current = true
    try {
      const { subjects } = await curriculumApi.reorderSubjects(payload)
      setSubjectOptions(subjects)
      message.success(t('subjectOrderUpdated'))
    } catch (err: unknown) {
      const detail = (err as { response?: { data?: { detail?: string } } })?.response?.data?.detail
      message.error(detail || t('operationFailed'))
    } finally {
      reorderingRef.current = false
      endSideDrag()
    }
  }

  /** 课程顺序：targetList 是目标分组排好序后的数组（含被拖那条）；newSubject 仅在改归属时传 */
  const commitCourseOrder = async (targetList: Course[], movedId: number, newSubject?: string) => {
    if (reorderingRef.current) { message.warning(t('sortInProgress')); endSideDrag(); return }
    const items = planForMove('course', targetList, movedId, null, newSubject)
    if (!items.length) { endSideDrag(); return }
    reorderingRef.current = true
    try {
      await curriculumApi.reorderNodes(items)
      const byId = new Map(items.map((i) => [i.id, i] as const))
      setCourses((prev) => prev
        .map((c) => {
          const it = byId.get(c.id)
          if (!it) return c
          return { ...c, sort_order: it.sort_order, ...(it.subject ? { subject: it.subject } : {}) }
        })
        .sort((a, b) => Number(a.sort_order ?? 0) - Number(b.sort_order ?? 0) || a.id - b.id))
      message.success(t('sortUpdated'))
    } catch (err: unknown) {
      const detail = (err as { response?: { data?: { detail?: string } } })?.response?.data?.detail
      message.error(detail || t('operationFailed'))
      await loadTree()   // 失败以服务端为准，本地不猜
    } finally {
      reorderingRef.current = false
      endSideDrag()
    }
  }

  /** 跨学科 = 改归属，会连带影响出题学科与「谁还能维护这门课」，所以先确认再落库 */
  const confirmCourseMove = (course: Course, target: string, targetList: Course[]) => {
    if (target === uncategorizedLabel) {
      message.warning(t('cannotDragToUncategorized'))
      endSideDrag()
      return
    }
    modalApi.confirm({
      title: t('moveCourseToSubjectTitle', { name: course.name, subject: target }),
      content: t('moveCourseToSubjectDesc'),
      onOk: () => commitCourseOrder(targetList, course.id, target),
      onCancel: endSideDrag,
    })
  }

  const handleSubjectDrop = async (target: string, e: React.DragEvent) => {
    e.preventDefault()
    e.stopPropagation()
    const payload = sideDrag
    if (!payload || !isTeacherOrAdmin) { endSideDrag(); return }
    if (payload.kind === 'subject' && !isAdmin) { endSideDrag(); return }
    if (payload.kind === 'subject') {
      const list = sortableSubjects().filter((x) => x !== payload.name)
      const idx = list.indexOf(target)
      if (idx < 0) { endSideDrag(); return }
      list.splice(sideDrop?.pos === 'before' ? idx : idx + 1, 0, payload.name)
      await commitSubjectOrder(list)
      return
    }
    const course = findCourseById(payload.id)
    if (!course) { endSideDrag(); return }
    if (courseGroupOf(course) === target) { endSideDrag(); return }
    const group = groupedCourses.find((g) => g.subject === target)
    confirmCourseMove(course, target, [...(group?.courses || []), course])
  }

  const handleCourseDrop = async (target: Course, groupSubject: string, e: React.DragEvent) => {
    e.preventDefault()
    e.stopPropagation()
    const payload = sideDrag
    if (!payload || payload.kind !== 'course' || payload.id === target.id || !isTeacherOrAdmin) {
      endSideDrag(); return
    }
    const course = findCourseById(payload.id)
    if (!course) { endSideDrag(); return }
    const base = (groupedCourses.find((g) => g.subject === groupSubject)?.courses || [])
      .filter((c) => c.id !== payload.id)
    const idx = base.findIndex((c) => c.id === target.id)
    if (idx < 0) { endSideDrag(); return }
    const at = sideDrop?.pos === 'before' ? idx : idx + 1
    const list = [...base.slice(0, at), course, ...base.slice(at)]
    if (courseGroupOf(course) !== groupSubject) {
      confirmCourseMove(course, groupSubject, list)
      return
    }
    await commitCourseOrder(list, course.id)
  }

  /** 触屏与键盘保底：HTML5 拖拽在移动端不触发，这里给上移/下移（与右侧树同一套语义） */
  const moveSubjectSibling = (name: string, dir: -1 | 1) => {
    const list = sortableSubjects()
    const idx = list.indexOf(name)
    const to = idx + dir
    if (idx < 0 || to < 0 || to >= list.length) return
    const next = [...list]
    next[idx] = list[to]
    next[to] = list[idx]
    void commitSubjectOrder(next)
  }

  const moveCourseSibling = (course: Course, groupSubject: string, dir: -1 | 1) => {
    const list = groupedCourses.find((g) => g.subject === groupSubject)?.courses || []
    const idx = list.findIndex((c) => c.id === course.id)
    const to = idx + dir
    if (idx < 0 || to < 0 || to >= list.length) return
    const next = [...list]
    next[idx] = list[to]
    next[to] = list[idx]
    void commitCourseOrder(next, course.id)
  }

  // 知识点详情面板的公共 props（宽屏内联 / 窄屏 Drawer 共用一份）
  // 知识点在当前课程树里的显示顺序（子章节在前、本章知识点在后，与 buildChapterNode 同序），
  // 连同祖先章节 key —— 跳转后要把路径展开，否则会"跳到了一个看不见的节点"
  const kpSequence = useMemo(() => {
    const list: KnowledgePoint[] = []
    const ancestors: Record<number, React.Key[]> = {}
    const walk = (chapters: ChapterTreeNode[] | undefined, chain: React.Key[]) => {
      for (const ch of chapters || []) {
        const myChain = [...chain, `ch_${ch.id}`]
        walk(ch.children, myChain)
        for (const kp of ch.knowledge_points || []) {
          list.push(kp)
          ancestors[kp.id] = myChain
        }
      }
    }
    walk(activeCourse?.chapters, [])
    return { list, ancestors }
  }, [activeCourse])

  const stepKp = (delta: number) => {
    const idx = kpSequence.list.findIndex((k) => k.id === selectedKp?.id)
    const target = kpSequence.list[idx + delta]
    if (idx < 0 || !target) return
    setExpandedKeys((prev) => Array.from(new Set([...prev, ...(kpSequence.ancestors[target.id] || [])])))
    selectKp(target)
  }

  const kpPanelProps = selectedKp ? {
    kp: selectedKp,
    resources: kpResources,
    loading: kpLoading,
    isTeacherOrAdmin,
    isStudent,
    lessonPlanLoading,
    podcastDisabled,
    hasCast: !!(castMap[String(selectedKp.id)]?.duo || castMap[String(selectedKp.id)]?.single),
    castEditable: (() => {
      const b = castMap[String(selectedKp.id)]
      if (!b?.duo && !b?.single) return true
      return !!(b.duo?.mine || b.single?.mine)
    })(),
    kpNav: (() => {
      const i = kpSequence.list.findIndex((k) => k.id === selectedKp.id)
      return i < 0
        ? undefined
        : { index: i + 1, total: kpSequence.list.length, prev: i > 0, next: i < kpSequence.list.length - 1 }
    })(),
    onStepKp: stepKp,
    onClose: handleCloseKpPanel,
    onEdit: handleEditKp,
    onLink: openKpLink,
    onAiPractice: handleAiPractice,
    onAiTool: handleAiTool,
    onProgress: handleUpdateProgress,
    onManageBindings: () => {
      setBinderKpId(selectedKp.id)
      setBinderKpName(selectedKp.name)
      setBinderOpen(true)
    },
    onResourcesChanged: reloadKpResources,
  } : null

  return (
    <div style={{
      // 用父级给定高度，避免多出 24px 触发整页滚动条（滚动条会把页头挤窄、看着像没对齐）
      padding: 12, height: '100%', boxSizing: 'border-box',
      background: 'var(--bg-layout)', display: 'flex', flexDirection: 'column',
    }}>
      <div style={{ flex: '0 0 auto' }}>
        <PageHeader
          icon={<ReadOutlined />}
          title={isStudent ? t('studentGuide') : t('courseTitle')}
          subtitle={t('pageSubtitle')}
          extra={(
            <>
              {/* AI 生成大纲/知识点：教师端在这里核对生成链路（学生端组件自身不渲染） */}
              <AiRuntimeChips />
              <Button icon={<ReloadOutlined />} onClick={loadTree} aria-label={t('refresh')} />
              {isTeacherOrAdmin && (
                <>
                  <Button icon={<RobotOutlined />} onClick={() => setAiGeneratorOpen(true)}>
                    {t('aiImport')}
                  </Button>
                  <Button type="primary" icon={<PlusOutlined />} onClick={handleCreateCourse}>
                    {t('newCourse')}
                  </Button>
                </>
              )}
            </>
          )}
          style={{ marginBottom: 12 }}
        />
      </div>

      {/* ── 加载中 ── */}
      {loading && (
        <div style={{ textAlign: 'center', padding: 80 }}>
          <Spin size="large" description={t('loadingData')} />
        </div>
      )}

      {!loading && courses.length === 0 && inactiveCourses.length === 0 && (
        <Card>
          <Empty
            description={
              subjectOptions.length === 0
                ? t('noSubjectsConfigured')
                : t('noCourses')
            }
          >
            {isTeacherOrAdmin && (
              <Space orientation="vertical" style={{ width: '100%' }}>
                {subjectOptions.length === 0 && isAdmin && (
                  <Button
                    icon={<SettingOutlined />}
                    onClick={() => navigate('/system-config')}
                  >
                    {t('goToSystemConfig')}
                  </Button>
                )}
                <Space>
                  <Button type="primary" icon={<PlusOutlined />} onClick={handleCreateCourse}>
                    {t('createCourse')}
                  </Button>
                  <Button icon={<RobotOutlined />} onClick={() => setAiGeneratorOpen(true)}>
                    {t('aiImport')}
                  </Button>
                </Space>
              </Space>
            )}
          </Empty>
        </Card>
      )}

      {!loading && (courses.length > 0 || inactiveCourses.length > 0) && (
        <Layout style={{ flex: '1 1 auto', minHeight: 0, background: 'transparent', overflow: 'hidden', borderRadius: 10 }}>
          {/* ── 左侧：课程分类导航（可折叠） ── */}
          <Sider
            width={260}
            collapsedWidth={64}
            collapsible
            collapsed={siderCollapsed}
            onCollapse={setSiderCollapsed}
            trigger={null}
            style={{
              background: 'var(--bg-container)',
              borderRight: '1px solid var(--border-color)',
              overflow: 'auto',
              height: '100%',
            }}
          >
            {/* 顶栏：折叠按钮 + 「显示已停用课程」开关。
               开关原先独占一行（48px + 一条分隔线），在 260px 宽的侧栏里很浪费；
               折叠按钮那行本来就空着，合并后列表多出一行课程的空间。 */}
            <div
              style={{
                display: 'flex',
                alignItems: 'center',
                height: 48,
                borderBottom: '1px solid var(--border-color)',
                color: 'var(--text-secondary)',
                fontSize: 16,
                // 课程树很长时顶栏钉住，滚动时折叠与开关都不丢
                position: 'sticky',
                top: 0,
                zIndex: 6,
                background: 'var(--bg-container)',
                justifyContent: siderCollapsed ? 'center' : 'space-between',
                gap: 8,
              }}
            >
              <div
                onClick={() => setSiderCollapsed(!siderCollapsed)}
                style={{
                  width: siderCollapsed ? '100%' : 48,
                  height: '100%',
                  flex: '0 0 auto',
                  display: 'flex',
                  alignItems: 'center',
                  justifyContent: 'center',
                  cursor: 'pointer',
                }}
              >
                {siderCollapsed ? <MenuUnfoldOutlined /> : <MenuFoldOutlined />}
              </div>
              {!siderCollapsed && isTeacherOrAdmin && (
                <Tooltip title={`${t('showInactiveCourses')}：${t('showInactiveCoursesHint')}`}>
                  <div style={{ display: 'flex', alignItems: 'center', gap: 6, paddingRight: 4 }}>
                    <InboxOutlined
                      onClick={() => setShowInactive((v) => !v)}
                      style={{
                        fontSize: 15,
                        cursor: 'pointer',
                        color: showInactive ? '#1677ff' : 'var(--text-tertiary)',
                      }}
                    />
                    {inactiveCourses.length > 0 && (
                      <Typography.Text type="secondary" style={{ fontSize: 11, lineHeight: 1 }}>
                        {inactiveCourses.length}
                      </Typography.Text>
                    )}
                    <Switch
                      size="small"
                      checked={showInactive}
                      loading={inactiveLoading}
                      onChange={setShowInactive}
                    />
                  </div>
                </Tooltip>
              )}
            </div>

            {/* 未折叠时显示完整导航 */}
            {!siderCollapsed && (
              <>

                {/* 课程分类列表 */}
                <div style={{ padding: '8px 0' }}>
                  {groupedCourses.map(({ subject, courses: subjectCourses }) => {
                    const isExpanded = expandedSubjects.includes(subject)
                    // 学科图标：全站共用一份映射；未配置的「未分类」桶保持中性 📂
                    const subjectIcon = subjectOptions.includes(subject) ? getSubjectEmoji(subject) : '📂'
                    // 学科顺序影响全校（含学生端），手柄只给管理员；「未分类」是合成桶，不参与排序
                    const canSortSubject = isAdmin && subject !== uncategorizedLabel

                    return (
                      <div key={subject} style={{ marginBottom: 2 }}>
                        {/* 大类标题 — 点击展开/收起；管理员从手柄拖动排序，同时是课程的落点 */}
                        <div
                          onClick={() => toggleSubject(subject)}
                          onDragOver={sideOver(subject, 'subject')}
                          onDrop={(e) => { void handleSubjectDrop(subject, e) }}
                          style={{
                            padding: '11px 12px 11px 16px',
                            cursor: 'pointer',
                            display: 'flex',
                            alignItems: 'center',
                            gap: 6,
                            fontSize: 15,
                            fontWeight: 700,
                            color: 'var(--text-primary)',
                            userSelect: 'none',
                            borderRadius: 0,
                            transition: 'all 0.2s',
                            ...sideDropStyle(subject),
                          }}
                          onPointerDown={() => setSideHover(subject)}
                          onMouseEnter={(e) => { e.currentTarget.style.background = 'var(--bg-layout)'; setSideHover(subject) }}
                          onMouseLeave={(e) => { e.currentTarget.style.background = 'transparent'; setSideHover(null) }}
                        >
                          {canSortSubject && (
                            <span
                              {...sideHandle({ kind: 'subject', name: subject })}
                              onClick={(e) => e.stopPropagation()}
                              title={t('dragSubjectHint')}
                              style={{ cursor: 'grab', fontSize: 12, color: 'var(--text-tertiary)', opacity: 0.55 }}
                            >
                              <HolderOutlined />
                            </span>
                          )}
                          <span style={{ fontSize: 13, width: 16, textAlign: 'center', color: 'var(--text-tertiary)' }}>
                            {isExpanded ? <DownOutlined /> : <RightOutlined />}
                          </span>
                          <span style={{ fontSize: 18 }}>{subjectIcon}</span>
                          <span style={{ flex: 1, minWidth: 0, letterSpacing: 1, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
                            {subject}
                          </span>
                          {canSortSubject && (
                            <span
                              onClick={(e) => e.stopPropagation()}
                              onFocus={() => setSideHover(subject)}
                              onBlur={() => setSideHover(null)}
                              style={sideActionsStyle(subject)}
                            >
                              <Tooltip title={t('moveUp')}>
                                <Button
                                  type="text"
                                  size="small"
                                  aria-label={t('moveUp')}
                                  icon={<ArrowUpOutlined style={{ fontSize: 11 }} />}
                                  onClick={() => moveSubjectSibling(subject, -1)}
                                />
                              </Tooltip>
                              <Tooltip title={t('moveDown')}>
                                <Button
                                  type="text"
                                  size="small"
                                  aria-label={t('moveDown')}
                                  icon={<ArrowDownOutlined style={{ fontSize: 11 }} />}
                                  onClick={() => moveSubjectSibling(subject, 1)}
                                />
                              </Tooltip>
                            </span>
                          )}
                          <Typography.Text type="secondary" style={{ fontSize: 12, flex: '0 0 auto' }}>
                            {subjectCourses.length}
                          </Typography.Text>
                        </div>

                        {/* 课程列表（展开时显示）：整行可拖（与文件页分组同风格），也可上移/下移 */}
                        {isExpanded && subjectCourses.map((course) => (
                          <div
                            key={course.id}
                            onClick={(e) => { e.stopPropagation(); handleSelectCourse(course.id) }}
                            onDragOver={sideOver(`c_${course.id}`, 'course')}
                            onDrop={(e) => { void handleCourseDrop(course, subject, e) }}
                            {...(isTeacherOrAdmin
                              ? sideHandle({ kind: 'course', id: course.id, subject })
                              : {})}
                            style={{
                              padding: '9px 12px 9px 48px',
                              cursor: 'pointer',
                              display: 'flex',
                              alignItems: 'center',
                              gap: 6,
                              fontSize: 14,
                              color: activeCourseId === course.id ? '#1677ff' : '#333',
                              background: activeCourseId === course.id ? '#e6f4ff' : 'transparent',
                              borderRight: activeCourseId === course.id ? '3px solid #1677ff' : '3px solid transparent',
                              transition: 'all 0.2s',
                              ...sideDropStyle(`c_${course.id}`),
                            }}
                            onPointerDown={() => setSideHover(`c_${course.id}`)}
                            onMouseEnter={(e) => {
                              if (activeCourseId !== course.id) {
                                e.currentTarget.style.background = 'var(--bg-layout)'
                              }
                              setSideHover(`c_${course.id}`)
                            }}
                            onMouseLeave={(e) => {
                              if (activeCourseId !== course.id) {
                                e.currentTarget.style.background = 'transparent'
                              }
                              setSideHover(null)
                            }}
                          >
                            <BookOutlined style={{ fontSize: 14 }} />
                            <span style={{ flex: 1, minWidth: 0, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
                              {course.name}
                            </span>
                            {isStudent && course.progress && (
                              <Typography.Text type="secondary" style={{ fontSize: 11, whiteSpace: 'nowrap' }}>
                                {course.progress.completed}/{course.progress.total}
                              </Typography.Text>
                            )}
                            {isTeacherOrAdmin && (
                              <span
                                onClick={(e) => e.stopPropagation()}
                                onFocus={() => setSideHover(`c_${course.id}`)}
                                onBlur={() => setSideHover(null)}
                                style={sideActionsStyle(`c_${course.id}`)}
                              >
                                <Tooltip title={t('moveUp')}>
                                  <Button
                                    type="text"
                                    size="small"
                                    aria-label={t('moveUp')}
                                    icon={<ArrowUpOutlined style={{ fontSize: 11 }} />}
                                    onClick={() => moveCourseSibling(course, subject, -1)}
                                  />
                                </Tooltip>
                                <Tooltip title={t('moveDown')}>
                                  <Button
                                    type="text"
                                    size="small"
                                    aria-label={t('moveDown')}
                                    icon={<ArrowDownOutlined style={{ fontSize: 11 }} />}
                                    onClick={() => moveCourseSibling(course, subject, 1)}
                                  />
                                </Tooltip>
                              </span>
                            )}
                          </div>
                        ))}
                      </div>
                    )
                  })}

                  {/* ── 已停用课程：学生端不可见，只在开关打开时出现，不参与学科分组计数 ── */}
                  {isTeacherOrAdmin && showInactive && (
                    <div style={{ marginTop: 10, borderTop: '1px dashed var(--border-color)', paddingTop: 6 }}>
                      <div
                        style={{
                          padding: '6px 16px',
                          display: 'flex',
                          alignItems: 'center',
                          gap: 8,
                          fontSize: 13,
                          fontWeight: 600,
                          color: 'var(--text-tertiary)',
                          userSelect: 'none',
                        }}
                      >
                        <InboxOutlined />
                        <span style={{ flex: 1 }}>{t('inactiveCoursesGroup')}</span>
                        <Typography.Text type="secondary" style={{ fontSize: 12 }}>
                          {inactiveCourses.length}
                        </Typography.Text>
                      </div>
                      {inactiveCourses.length === 0 && (
                        <div style={{ padding: '2px 16px 8px 48px' }}>
                          <Typography.Text type="secondary" style={{ fontSize: 12 }}>
                            {inactiveLoading ? t('loadingData') : t('inactiveCoursesEmpty')}
                          </Typography.Text>
                        </div>
                      )}
                      {inactiveCourses.map((course) => (
                        <Tooltip key={`inactive_${course.id}`} title={t('inactiveCourseTooltip')} placement="right">
                          <div
                            onClick={() => handleSelectCourse(course.id)}
                            style={{
                              padding: '9px 16px 9px 48px',
                              cursor: 'pointer',
                              display: 'flex',
                              alignItems: 'center',
                              gap: 8,
                              fontSize: 14,
                              opacity: 0.75,
                              color: activeCourseId === course.id ? '#1677ff' : 'var(--text-secondary)',
                              background: activeCourseId === course.id ? '#e6f4ff' : 'transparent',
                              borderRight: activeCourseId === course.id ? '3px solid #1677ff' : '3px solid transparent',
                              transition: 'all 0.2s',
                            }}
                            onMouseEnter={(e) => {
                              if (activeCourseId !== course.id) e.currentTarget.style.background = 'var(--bg-layout)'
                            }}
                            onMouseLeave={(e) => {
                              if (activeCourseId !== course.id) e.currentTarget.style.background = 'transparent'
                            }}
                          >
                            <BookOutlined style={{ fontSize: 14 }} />
                            <span style={{ flex: 1, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
                              {course.name}
                            </span>
                            <Tag color="default" style={{ marginInlineEnd: 0, fontSize: 11, lineHeight: '18px', padding: '0 4px' }}>
                              {t('inactiveCourseTag')}
                            </Tag>
                          </div>
                        </Tooltip>
                      ))}
                    </div>
                  )}
                </div>
              </>
            )}

            {/* 折叠时只显示分类图标 */}
            {siderCollapsed && (
              <div style={{ padding: '8px 0' }}>
                {groupedCourses.map(({ subject, courses: subjectCourses }) => {
                  const subjectIcon = subjectOptions.includes(subject) ? getSubjectEmoji(subject) : '📂'
                  const isActive = subjectCourses.some((c) => c.id === activeCourseId)

                  return (
                    <Tooltip key={subject} title={subject} placement="right">
                      <div
                        onClick={() => {
                          // 折叠时点击图标展开该分类
                          setExpandedSubjects((prev) =>
                            prev.includes(subject) ? prev : [...prev, subject]
                          )
                          setSiderCollapsed(false)
                        }}
                        style={{
                          padding: '12px 0',
                          textAlign: 'center',
                          cursor: 'pointer',
                          fontSize: 20,
                          color: isActive ? '#1677ff' : '#999',
                          background: isActive ? '#e6f4ff' : 'transparent',
                          borderLeft: isActive ? '3px solid #1677ff' : '3px solid transparent',
                          transition: 'all 0.2s',
                        }}
                        onMouseEnter={(e) => { e.currentTarget.style.background = 'var(--bg-layout)' }}
                        onMouseLeave={(e) => {
                          e.currentTarget.style.background = isActive ? '#e6f4ff' : 'transparent'
                        }}
                      >
                        {subjectIcon}
                      </div>
                    </Tooltip>
                  )
                })}
              </div>
            )}
          </Sider>

          {/* ── 右侧：课程内容区域 ── */}
          <Content style={{ padding: '0 0 0 12px', overflow: 'auto', height: '100%' }}>
            {!activeCourse ? (
              <div style={{ textAlign: 'center', padding: '120px 40px' }}>
                <BookOutlined style={{ fontSize: 64, color: 'var(--border-color-secondary)', marginBottom: 24 }} />
                <Typography.Title level={4} type="secondary" style={{ margin: '0 0 8px' }}>
                  {t('selectCourseFromLeft')}
                </Typography.Title>
                <Typography.Text type="secondary">
                  {t('clickCourseToView')}
                </Typography.Text>
              </div>
            ) : (
              <Row gutter={16} ref={measureGrid}>
                {/* ── 课程树区域 ── */}
                <Col span={splitKp && selectedKp ? 13 : 24}>
                  {/* 停用课程：先说清楚"学生看不到"，再就地给恢复 / 彻底删除两个出口 */}
                  {activeCourse.status === 'inactive' && (
                    <Alert
                      type="warning"
                      showIcon
                      style={{ marginBottom: 12 }}
                      message={t('inactiveCourseBannerTitle')}
                      description={t('inactiveCourseBannerDesc', {
                        ...activeCourseCounts,
                        updatedAt: activeCourse.updated_at || '-',
                      })}
                      action={
                        <Space orientation="vertical" size={4}>
                          <Button
                            size="small"
                            type="primary"
                            icon={<RestOutlined />}
                            loading={courseBusyId === activeCourse.id}
                            onClick={() => handleRestoreCourse(activeCourse)}
                          >
                            {t('restoreCourse')}
                          </Button>
                          <Button
                            size="small"
                            danger
                            icon={<DeleteOutlined />}
                            disabled={courseBusyId === activeCourse.id}
                            onClick={() => handleHardDeleteCourse(activeCourse)}
                          >
                            {t('hardDeleteCourse')}
                          </Button>
                        </Space>
                      }
                    />
                  )}
                  <Card
                    className="sticky-card-head"
                    title={
                      <Space>
                        <BookOutlined />
                        <span>{activeCourse.name}</span>
                        {activeCourse.status === 'inactive' && (
                          <Tag color="default">{t('inactiveCourseTag')}</Tag>
                        )}
                        {isStudent && activeCourse.progress && activeCourse.progress.total > 0 && (
                          <Typography.Text type="secondary" style={{ fontSize: 13 }}>
                            ({activeCourse.progress.completed}/{activeCourse.progress.total})
                          </Typography.Text>
                        )}
                      </Space>
                    }
                    extra={
                      <Space wrap>
                        {allChapterKeys.length > 0 && (
                          <Tooltip title={allChaptersExpanded ? t('collapseAll') : t('expandAll')}>
                            <Button
                              size="small"
                              icon={allChaptersExpanded ? <RightOutlined /> : <DownOutlined />}
                              onClick={() => setExpandedKeys(allChaptersExpanded ? [] : allChapterKeys)}
                            >
                              {allChaptersExpanded ? t('collapseShort') : t('expandShort')}
                            </Button>
                          </Tooltip>
                        )}
                        {screens.md && (
                          <Tooltip title={zen ? t('exitZenTip') : t('zenTip')}>
                            <Button
                              size="small"
                              icon={zen ? <CompressOutlined /> : <ExpandAltOutlined />}
                              onClick={() => setZen((v) => !v)}
                            >
                              {zen ? t('exitZen') : t('zenMode')}
                            </Button>
                          </Tooltip>
                        )}
                        {isTeacherOrAdmin && (
                          <>
                            <Button size="small" icon={<EditOutlined />} onClick={() => handleEditCourse(activeCourse)}>
                              {t('edit')}
                            </Button>
                            <Tooltip title={t('disableCourseTooltip')}>
                              <Button
                                size="small"
                                icon={<StopOutlined />}
                                disabled={activeCourse.status === 'inactive'}
                                loading={courseBusyId === activeCourse.id}
                                onClick={() => handleDisableCourse(activeCourse)}
                              >
                                {t('disableCourse')}
                              </Button>
                            </Tooltip>
                            <Button
                              size="small"
                              danger
                              icon={<DeleteOutlined />}
                              disabled={courseBusyId === activeCourse.id}
                              onClick={() => handleHardDeleteCourse(activeCourse)}
                            >
                              {t('delete')}
                            </Button>
                            <Tooltip title={t('addChapterSection')}>
                              <Button size="small" icon={<PlusOutlined />} onClick={() => handleCreateChapter(activeCourse.id)}>
                                {t('addChapterShort')}
                              </Button>
                            </Tooltip>
                            <Tooltip title={showActions ? t('hideActionTooltip') : t('showActionTooltip')}>
                              <Button
                                size="small"
                                icon={<EditOutlined />}
                                type={showActions ? 'primary' : 'default'}
                                onClick={() => setShowActions(!showActions)}
                              >
                                {t('nodeActionsShort')}
                              </Button>
                            </Tooltip>
                          </>
                        )}
                      </Space>
                    }
                    style={{ marginBottom: 16 }}
                  >
                    {/* 进度条（学生视图） */}
                    {isStudent && activeCourse.progress && activeCourse.progress.total > 0 && (
                      <Progress
                        percent={Math.round(activeCourse.progress.completed / activeCourse.progress.total * 100)}
                        size="small"
                        format={() => activeCourse.progress ? `${activeCourse.progress.completed}/${activeCourse.progress.total}` : ''}
                        style={{ marginBottom: 12 }}
                      />
                    )}
                    {/* 课程描述 */}
                    {activeCourse.description && (
                      <Typography.Paragraph type="secondary" style={{ marginBottom: 12 }}>
                        {activeCourse.description}
                      </Typography.Paragraph>
                    )}
                    {/* 课程树：顶栏「展开全部/收起全部」，章节级展开在章节名旁 */}
                    <Tree
                      treeData={buildTreeData(activeCourse)}
                      expandedKeys={expandedKeys}
                      selectedKeys={selectedKp ? [`kp_${selectedKp.id}`] : []}
                      onExpand={(keys) => setExpandedKeys(keys)}
                      showLine={{ showLeafIcon: false }}
                      onSelect={handleTreeSelect}
                      draggable={isTeacherOrAdmin}
                      onDrop={handleTreeDrop}
                      style={{ background: 'transparent' }}
                    />
                  </Card>
                </Col>

                {/* ── 挂接教材知识点：多选、带候选命中题数（提示不拦截） ── */}
                <Modal mask={{ closable: false }}
                  open={linkOpen}
                  title={`${t('kpLinkTitle')}${linkKp ? ' · ' + linkKp.name : ''}`}
                  onCancel={() => setLinkOpen(false)}
                  onOk={saveKpLink}
                  okButtonProps={{ disabled: linkLoading }}
                  confirmLoading={linkSaving}
                  width={680}
                >
                  <Typography.Text type="secondary" style={{ display: 'block', marginBottom: 8 }}>
                    {t('kpLinkHint')}
                  </Typography.Text>
                  <Select
                    mode="multiple"
                    style={{ width: '100%' }}
                    allowClear
                    showSearch
                    optionFilterProp="label"
                    loading={linkLoading}
                    placeholder={t('kpLinkPlaceholder')}
                    value={linkIds}
                    onChange={(v: number[]) => setLinkIds(v)}
                    options={linkCands.map((c) => ({
                      value: c.id,
                      label: `${c.name}${c.subject ? ' [' + c.subject + ']' : ''} · ${c.hits} ${t('kpLinkQuestions')}`,
                    }))}
                  />
                  <div style={{ marginTop: 10 }}>
                    {linkIds.length === 0 ? (
                      <Typography.Text type="warning">{t('kpLinkEmptyTip')}</Typography.Text>
                    ) : (
                      <Space wrap size={4}>
                        {linkIds.map((id) => {
                          const c = linkCands.find((x) => x.id === id)
                          return <Tag key={id} color={c && c.hits ? 'green' : 'default'}>{c ? c.name : id}</Tag>
                        })}
                      </Space>
                    )}
                  </div>
                </Modal>

                {/* ── 知识点详情：宽屏内联右栏；窄屏右侧抽屉（见 components/KpDetailPanel.tsx） ── */}
                {selectedKp && kpPanelProps && (
                  splitKp ? (
                    <Col span={11}>
                      <KpDetailPanel {...kpPanelProps} />
                    </Col>
                  ) : (
                    <Drawer
                      open
                      placement="right"
                      // 非模态：antd v6 抽屉根节点 pointerEvents:none、面板 auto，
                      // 所以不遮罩时目录照常可点，切知识点一下到位（旧版遮罩要先点掉才能选下一个）
                      mask={false}
                      size={screens.sm ? 520 : '88%'}   // antd v6：width 已废弃，size 支持数字/百分比
                      title={
                        <Space size={6}>
                          <NodeIndexOutlined />
                          <span>{selectedKp.name}</span>
                        </Space>
                      }
                      onClose={handleCloseKpPanel}
                    >
                      <KpDetailPanel {...kpPanelProps} variant="plain" />
                    </Drawer>
                  )
                )}
              </Row>
            )}
          </Content>
        </Layout>
      )}

      {/* ── 课程编辑弹窗 ── */}
      <Modal mask={{ closable: false }}
        title={editingCourse ? t('editCourse') : t('newCourse')}
        open={courseModal}
        onOk={handleSaveCourse}
        onCancel={() => setCourseModal(false)}
        confirmLoading={savingCourse}
      >
        <Form form={courseForm} layout="vertical">
          <Form.Item name="subject" label={t('subject')} rules={[{ required: true, message: t('selectSubjectRequired') }]}>
            <Select placeholder={t('selectSubjectPlaceholder')}>
              {subjectOptions.length > 0 ? subjectOptions.map(s => <Option key={s} value={s}>{s}</Option>) : (
                <Option value="" disabled>{t('noSubjectConfig')}</Option>
              )}
            </Select>
          </Form.Item>
          <Form.Item name="name" label={t('courseName')} rules={[{ required: true, message: t('courseNameRequired') }]}>
            <Input placeholder={t('courseNamePlaceholder')} />
          </Form.Item>
          <Form.Item name="code" label={t('courseCode')}>
            <Input placeholder={t('codePlaceholder')} />
          </Form.Item>
          <Form.Item name="description" label={t('courseDescription')}>
            <TextArea rows={3} placeholder={t('descriptionPlaceholder')} />
          </Form.Item>
          <Form.Item name="grade" label={t('gradeApplicable')}>
            <Select
              mode="tags"
              placeholder={t('gradePlaceholder')}
              tokenSeparators={[',', '|', '，', '、']}
            >
              {gradeOptions.map(g => <Option key={g} value={g}>{g}</Option>)}
            </Select>
          </Form.Item>
          <Collapse
            ghost
            size="small"
            items={[{
              key: 'advanced',
              label: <Typography.Text type="secondary" style={{ fontSize: 12 }}>{t('advancedOptions')}</Typography.Text>,
              children: (
                <Form.Item name="sort_order" label={t('sortOrder')} style={{ marginBottom: 0 }}>
                  <InputNumber min={0} style={{ width: '100%' }} placeholder={t('sortOrderAutoHint')} />
                </Form.Item>
              ),
            }]}
          />
        </Form>
      </Modal>

      {/* ── 章节编辑弹窗 ── */}
      <Modal mask={{ closable: false }}
        title={editingChapter ? t('editChapter') : t('addChapter')}
        open={chapterModal}
        onOk={handleSaveChapter}
        onCancel={() => setChapterModal(false)}
        confirmLoading={savingChapter}
      >
        <Form form={chapterForm} layout="vertical">
          <Form.Item name="course_id" label={t('belongingCourse')} rules={[{ required: true }]}>
            <Select placeholder={t('selectCourse')}>
              {courses.map((c) => (
                <Option key={c.id} value={c.id}>{c.name}</Option>
              ))}
            </Select>
          </Form.Item>
          <Form.Item name="parent_id" label={t('parentChapter')}>
            <Select
              allowClear
              placeholder={t('parentChapterPlaceholder')}
              showSearch={{ optionFilterProp: 'label' }}
              options={parentChapterOptions}
            />
          </Form.Item>
          <Form.Item name="name" label={t('name')} rules={[{ required: true, message: t('nameRequired') }]}>
            <Input placeholder={t('chapterNamePlaceholder')} />
          </Form.Item>
          <Form.Item name="description" label={t('description')}>
            <TextArea rows={2} />
          </Form.Item>
          <Collapse
            ghost
            size="small"
            items={[{
              key: 'advanced',
              label: <Typography.Text type="secondary" style={{ fontSize: 12 }}>{t('advancedOptions')}</Typography.Text>,
              children: (
                <Form.Item name="sort_order" label={t('cySortOrder')} style={{ marginBottom: 0 }}>
                  <InputNumber min={0} style={{ width: '100%' }} placeholder={t('sortOrderAutoHint')} />
                </Form.Item>
              ),
            }]}
          />
        </Form>
      </Modal>

      {/* ── 知识点编辑弹窗 ── */}
      <Modal mask={{ closable: false }}
        title={editingKp ? t('editKnowledgePoint') : t('addKnowledgePoint')}
        open={kpModal}
        onOk={handleSaveKp}
        onCancel={() => setKpModal(false)}
        confirmLoading={savingKp}
      >
        <Form form={kpForm} layout="vertical">
          <Form.Item name="chapter_id" label={t('belongingChapter')} rules={[{ required: true }]}>
            <Select
              placeholder={t('selectChapter')}
              showSearch={{ optionFilterProp: 'label' }}
              options={chapterOptions}
            />
          </Form.Item>
          <Form.Item name="name" label={t('kpName')} rules={[{ required: true, message: t('kpNameRequired') }]}>
            <Input placeholder={t('kpNamePlaceholder')} />
          </Form.Item>
          <Form.Item name="description" label={t('description')}>
            <TextArea rows={2} placeholder={t('kpDescriptionPlaceholder')} />
          </Form.Item>
          <Form.Item name="learning_objectives" label={t('learningObjectives')}>
            <TextArea rows={2} placeholder={t('learningObjectivesPlaceholder')} />
          </Form.Item>
          <Form.Item name="difficulty" label={t('difficulty')}>
            <Select>
              <Option value="easy">{t('difficultyEasy')}</Option>
              <Option value="medium">{t('difficultyMedium')}</Option>
              <Option value="hard">{t('difficultyHard')}</Option>
            </Select>
          </Form.Item>
          <Form.Item name="estimated_minutes" label={t('estimatedMinutes')}>
            <InputNumber min={0} style={{ width: '100%' }} />
          </Form.Item>
          <Collapse
            ghost
            size="small"
            items={[{
              key: 'advanced',
              label: <Typography.Text type="secondary" style={{ fontSize: 12 }}>{t('advancedOptions')}</Typography.Text>,
              children: (
                <Form.Item name="sort_order" label={t('sortOrder')} style={{ marginBottom: 0 }}>
                  <InputNumber min={0} style={{ width: '100%' }} placeholder={t('sortOrderAutoHint')} />
                </Form.Item>
              ),
            }]}
          />
        </Form>
      </Modal>
      {/* ── AI 生成课程弹窗 ── */}
      <AICurriculumGenerator
        open={aiGeneratorOpen}
        onClose={() => setAiGeneratorOpen(false)}
        onSuccess={() => {
          setAiGeneratorOpen(false)
          loadTree()
        }}
      />

      {/* ── 资源绑定弹窗 ── */}
      <ResourceBinder
        kpId={binderKpId}
        kpName={binderKpName}
        open={binderOpen}
        onClose={() => setBinderOpen(false)}
        onRefresh={() => {
          // 刷新课程树和当前知识点的资源列表
          loadTree()
          if (selectedKp) {
            curriculumApi.getKpResources(selectedKp.id).then((res) => {
              setKpResources(res.resources)
            }).catch(() => {})
          }
        }}
      />

      {/* ── AI 备课结果弹窗 ── */}
      <Modal
        title={<><RobotOutlined style={{ color: '#1677ff' }} /> {t('aiLessonPlanTitle')} - {lessonPlanData?.knowledge_point || t('generating')}</>}
        open={lessonPlanModal}
        onCancel={() => { if (lessonPlanLoading) return; setLessonPlanModal(false) }}
        width={800}
        footer={
          lessonPlanLoading ? null : (
            <Space style={{ display: 'flex', justifyContent: 'space-between', width: '100%' }}>
              <Button icon={<DownloadOutlined />} onClick={() => {
                if (!lessonPlanData) { message.warning(t('generateLessonPlanFirst')); return }
                if (!selectedKp) { message.warning(t('noKpSelected')); return }
                void downloadAuthedFile(`/api/curriculum/ai-lesson-plan/${selectedKp.id}/export`, 'lesson-plan.docx')
              }}>{t('exportWord')}</Button>
              <Button onClick={() => setLessonPlanModal(false)}>{t('close')}</Button>
            </Space>
          )
        }
      >
        {lessonPlanLoading ? (
          <div style={{ textAlign: 'center', padding: '60px 0' }}>
            <Spin size="large" />
            <div style={{ marginTop: 16, color: 'var(--text-secondary)' }}>{t('aiGeneratingLessonPlan')}</div>
          </div>
        ) : lessonPlanData ? (
          <div style={{ maxHeight: '70vh', overflow: 'auto', fontSize: 14, lineHeight: 1.8, padding: '0 4px' }}>
            <div className="markdown-content">
              <FormulaRenderer content={lessonPlanData.lesson_plan} />
            </div>
          </div>
        ) : null}
      </Modal>

      {/* ── AI 资源推荐弹窗 ── */}
      <Modal
        title={<><RobotOutlined style={{ color: '#1677ff' }} /> {t('aiRecommendTitle')}</>}
        open={recModal}
        onCancel={() => { if (recLoading) return; setRecModal(false) }}
        width={700}
        footer={recLoading ? null : <Button onClick={() => setRecModal(false)}>{t('close')}</Button>}
      >
        {recLoading ? (
          <div style={{ textAlign: 'center', padding: '60px 0' }}>
            <Spin size="large" />
            <div style={{ marginTop: 16, color: 'var(--text-secondary)' }}>{t('aiAnalyzing')}</div>
          </div>
        ) : recResults.length === 0 ? (
          <Empty description={t('noRecommendations')} />
        ) : (
          <div style={{ maxHeight: '70vh', overflow: 'auto', padding: '0 4px' }}>
            <Space style={{ marginBottom: 16 }} wrap>
              <Tag icon={<RobotOutlined />} color="blue">{t('totalRecommendations', { count: recResults.length })}</Tag>
              {recResults.filter(r => r.relevance === 'high').length > 0 && (
                <Tag color="green">{t('highRelevanceCount', { count: recResults.filter(r => r.relevance === 'high').length })}</Tag>
              )}
            </Space>
            {recResults.map((r, i) => {
              const relevanceColor = r.relevance === 'high' ? '#52c41a' : r.relevance === 'medium' ? '#faad14' : '#d9d9d9'
              const relevanceLabel = r.relevance === 'high' ? t('highRelevance') : r.relevance === 'medium' ? t('mediumRelevance') : t('lowRelevance')
              return (
                <Card key={i} size="small" style={{ marginBottom: 8 }}>
                  <Space orientation="vertical" style={{ width: '100%' }}>
                    <Space>
                      <span style={{ fontSize: 18 }}>{r.resource_icon}</span>
                      <Typography.Text strong>{r.title}</Typography.Text>
                      <Tag>{r.resource_type_label}</Tag>
                      <Tag color={relevanceColor}>{relevanceLabel}</Tag>
                    </Space>
                    <Typography.Text type="secondary" style={{ fontSize: 13 }}>{r.reason}</Typography.Text>
                    <Button
                      size="small"
                      type="primary"
                      ghost
                      icon={<PlusOutlined />}
                      loading={recBindLoading[r.resource_id]}
                      onClick={() => handleBindRecommended(r.resource_type, r.resource_id)}
                    >
                      {t('cyBindToKp')}
                    </Button>
                  </Space>
                </Card>
              )
            })}
          </div>
        )}
      </Modal>

      {/* ── AI 课件生成弹窗 ── */}
      <ResizableModal
        title={<><FileOutlined style={{ color: '#1677ff' }} /> {t('aiCoursewareTitle')}</>}
        open={cwModal}
        onClose={() => setCwModal(false)}
        cancelDisabled={cwLoading}
        storageKey="smartkb_preview_courseware_v2"
        flush
        footer={
          cwLoading ? null : (
            <Space>
              <a href={cwUrl} download style={{ textDecoration: 'none' }}>
                <Button type="primary" icon={<DownloadOutlined />} disabled={!cwUrl}>
                  {t('cyDownloadCourseware')}
                </Button>
              </a>
              <Button onClick={() => setCwModal(false)}>{t('cyClose')}</Button>
            </Space>
          )
        }
      >
        {cwLoading ? (
          <div style={{ textAlign: 'center', padding: '60px 0' }}>
            <Spin size="large" />
            <div style={{ marginTop: 16, color: 'var(--text-secondary)' }}>{t('aiGeneratingCourseware')}</div>
          </div>
        ) : cwUrl ? (
          <div style={{ height: '100%', border: 'none', borderRadius: 0, overflow: 'hidden' }}>
            <iframe src={previewSrc(cwUrl)} sandbox="allow-scripts allow-forms allow-popups allow-modals allow-same-origin" style={{ width: '100%', height: '100%', border: 'none' }} title={t('cyCoursewarePreview')} />
          </div>
        ) : null}
      </ResizableModal>

      {/* ── AI 播客弹窗（双主播对话式） ── */}
      <ResizableModal
        title={<><SoundOutlined style={{ color: '#1677ff' }} /> {t('aiPodcastTitle')} - {selectedKp?.name || ''}</>}
        open={podcastModal}
        onClose={() => setPodcastModal(false)}
        cancelDisabled={podcastLoading}
        storageKey="smartkb_preview_podcast_v2"
        flush
        footer={
          podcastLoading ? null : (
            <Space>
              <Button type="primary" icon={<ThunderboltOutlined />} onClick={handlePodcastGenerate}>
                {podcastUrl ? t('podcastRegenerate') : t('podcastGenerate')}
              </Button>
              <a href={podcastUrl || undefined} download style={{ textDecoration: 'none' }}>
                <Button icon={<DownloadOutlined />} disabled={!podcastUrl}>
                  {t('cyDownloadPage')}
                </Button>
              </a>
              <Button onClick={() => setPodcastModal(false)}>{t('cyClose')}</Button>
            </Space>
          )
        }
      >
        {podcastLoading ? (
          <div style={{ textAlign: 'center', padding: '60px 0' }}>
            <Spin size="large" />
            <div style={{ marginTop: 16, color: 'var(--text-secondary)' }}>{t('podcastGenerating')}</div>
            <div style={{ marginTop: 6, fontSize: 13, color: 'var(--text-tertiary)' }}>{t('podcastGeneratingHint')}</div>
          </div>
        ) : (
          <Space orientation="vertical" style={{ width: '100%' }} size={14}>
            {/* 话题：可点候选，也可手输 */}
            <div>
              <Typography.Text strong>{t('podcastTopic')} <span style={{ color: '#ff4d4f' }}>*</span></Typography.Text>
              <Input
                value={podcastTopic}
                onChange={(e) => setPodcastTopic(e.target.value)}
                placeholder={t('podcastTopicPlaceholder')}
                maxLength={60} showCount
                style={{ marginTop: 6 }}
              />
              <div style={{ marginTop: 8 }}>
                {podcastTopicsLoading ? (
                  <Space size={8}><Spin size="small" /><Typography.Text type="secondary" style={{ fontSize: 13 }}>{t('podcastTopicsLoading')}</Typography.Text></Space>
                ) : (
                  <Space wrap size={8}>
                    {podcastTopics.map((x) => (
                      <Tag
                        key={x}
                        color={podcastTopic === x ? 'blue' : 'default'}
                        style={{ cursor: 'pointer' }}
                        onClick={() => setPodcastTopic(x)}
                      >
                        {x}
                      </Tag>
                    ))}
                    <Button size="small" icon={<ReloadOutlined />}
                      onClick={() => { if (podcastKpId) loadPodcastTopics(podcastKpId) }}>
                      {t('podcastTopicsRefresh')}
                    </Button>
                  </Space>
                )}
              </div>
            </div>

            {/* 时长档位 */}
            <div>
              <Typography.Text strong>{t('podcastDuration')}</Typography.Text>
              <div style={{ marginTop: 6 }}>
                <Segmented
                  value={podcastMinutes}
                  onChange={(v) => setPodcastMinutes(Number(v))}
                  options={(podcastMeta?.duration_options || [3, 4, 5]).map((m) => ({
                    label: t('podcastMinutes', { n: m }), value: m,
                  }))}
                />
              </div>
            </div>

            {/* 页面主题（生成后读者也能在页面右上角自己切） */}
            {(podcastMeta?.themes?.length || 0) > 0 && (
              <div>
                <Typography.Text strong>{t('podcastTheme')}</Typography.Text>
                <div style={{ marginTop: 6 }}>
                  <Segmented
                    value={podcastTheme}
                    onChange={(v) => setPodcastTheme(String(v))}
                    options={(podcastMeta?.themes || []).map((th) => {
                      const key = `theme_${th.id}`
                      const label = t(key)
                      return { label: label === key ? th.name : label, value: th.id, title: th.hint }
                    })}
                  />
                </div>
              </div>
            )}

            {/* 双主播音色（只读展示，改音色去系统配置） */}
            <div style={{ background: 'var(--bg-layout, #fafafa)', borderRadius: 8, padding: '10px 12px', fontSize: 13 }}>
              <Space orientation="vertical" size={2}>
                <Typography.Text type="secondary">{t('podcastVoicesNote')}</Typography.Text>
                <span>🎙 {t('podcastVoiceA')}：{podcastMeta?.voices?.A?.label || '—'}</span>
                <span>🎧 {t('podcastVoiceB')}：{podcastMeta?.voices?.B?.label || '—'}</span>
              </Space>
            </div>

            {podcastUrl && (
              <div>
                <Space size={8} style={{ marginBottom: 6 }}>
                  <Typography.Text type="success">✅ {t('podcastReady')}</Typography.Text>
                  {podcastResult?.seconds ? (
                    <Typography.Text type="secondary" style={{ fontSize: 12 }}>
                      {t('podcastResultInfo', {
                        segments: podcastResult.segments || 0,
                        time: `${Math.floor((podcastResult.seconds || 0) / 60)}:${String(Math.round((podcastResult.seconds || 0) % 60)).padStart(2, '0')}`,
                      })}
                    </Typography.Text>
                  ) : null}
                  {podcastResult?.truncated ? (
                    <Typography.Text type="warning" style={{ fontSize: 12 }}>{t('podcastTruncated')}</Typography.Text>
                  ) : null}
                </Space>
                <div style={{ height: 'calc(100% - 44px)', border: 'none', borderRadius: 0, overflow: 'hidden' }}>
                  <iframe src={previewSrc(podcastUrl)} sandbox="allow-scripts allow-forms allow-popups allow-modals allow-same-origin" style={{ width: '100%', height: '100%', border: 'none' }} title={t('aiPodcastTitle')} />
                </div>
              </div>
            )}
          </Space>
        )}
      </ResizableModal>

      {/* ── AI 练习弹窗（参考资源中心 AI 生成样式） ── */}
      <Modal
        title={<><FormOutlined style={{ color: '#1677ff' }} /> 🤖 {t('aiPracticeTitle')} - {selectedKp?.name || ''}</>}
        open={practiceModal}
        onCancel={() => { if (practiceLoading) return; setPracticeModal(false); setPracticeDone(null); setPracticeHtmlUrl(''); }}
        width={620}
        footer={null}
        destroyOnHidden
      >
        {practiceLoading ? (
          <div style={{ textAlign: 'center', padding: '60px 0' }}>
            <Spin size="large" />
            <div style={{ marginTop: 16, color: 'var(--text-secondary)' }}>
              {t('cyGenPracticeWait')}
              <br /><span style={{ fontSize: 13 }}>{t('autoGenerateHtml')}</span>
            </div>
          </div>
        ) : practiceDone ? (
          <div style={{ textAlign: 'center', padding: '24px 0' }}>
            <Typography.Text type="success" style={{ fontSize: 16, display: 'block', marginBottom: 16 }}>
              ✅ {t('cyPracticeReady')}
            </Typography.Text>
            <Space orientation="vertical" size={12} style={{ width: '100%' }}>
              <Button type="primary" size="large" icon={<EyeOutlined />}
                href={practiceDone.fileUrl} target="_blank" rel="noopener noreferrer"
                block>
                {t('cyOpenPreview')}
              </Button>
              <Typography.Text type="secondary" style={{ fontSize: 13 }}>
                {t('cyPracticeHint')}
              </Typography.Text>
              <Button onClick={() => { setPracticeModal(false); setPracticeDone(null); setPracticeHtmlUrl(''); }} block>
                {t('cyDone')}
              </Button>
            </Space>
          </div>
        ) : (
          <Space orientation="vertical" style={{ width: '100%' }} size={16}>
            {/* 知识点 */}
            <div>
              <Typography.Text strong style={{ marginBottom: 4, display: 'block' }}>{t('kpLabel')} <span style={{ color: '#ff4d4f' }}>*</span></Typography.Text>
              <Input value={practiceTopic} onChange={(e) => setPracticeTopic(e.target.value)} placeholder={t('enterKpName')} />
            </div>

            {/* 学科 & 年级 */}
            <Space>
              <div>
                <Typography.Text strong style={{ marginBottom: 4, display: 'block' }}>{t('practiceSubject')}</Typography.Text>
                <Select
                  value={practiceSubject || undefined}
                  onChange={(v) => setPracticeSubject(v || '')}
                  allowClear
                  placeholder={t('selectSubjectOptional')}
                  style={{ width: 180 }}
                  options={practiceSubjectOptions.map(s => ({ value: s, label: s }))}
                />
              </div>
              <div>
                <Typography.Text strong style={{ marginBottom: 4, display: 'block' }}>{t('practiceGrade')}</Typography.Text>
                <Select
                  value={practiceGrade || undefined}
                  onChange={(v) => setPracticeGrade(v || '')}
                  allowClear
                  placeholder={t('selectGradeOptional')}
                  style={{ width: 140 }}
                  options={practiceGradeOptions.map(g => ({ value: g, label: g }))}
                />
              </div>
            </Space>

            {/* 视觉主题选择 */}
            {practiceThemes.length > 0 && (
              <div>
                <Typography.Text strong style={{ marginBottom: 4, display: 'block' }}>{t('visualTheme')}</Typography.Text>
                <Select
                  value={practiceTheme || undefined}
                  onChange={(v) => setPracticeTheme(v || '')}
                  style={{ width: '100%' }}
                  placeholder={t('selectTheme')}
                  options={practiceThemes.map(t => ({
                    value: t.id,
                    label: `${t.icon} ${t.name} — ${t.desc}`,
                  }))}
                />
              </div>
            )}

            {/* 生成按钮 */}
            <Button type="primary" block size="large"
              icon={<BulbOutlined />}
              onClick={handleAiPracticeGenerate}
            >
              🚀 {t('cyGenPractice')}
            </Button>
          </Space>
        )}
      </Modal>
      {/* ── AI 讲演生成（两步式：先大纲、后音频）── */}
      <CastGenerateModal
        open={castModalOpen}
        kp={castKp ? {
          id: castKp.id,
          name: castKp.name,
          description: castKp.description || '',
          learning_objectives: castKp.learning_objectives || '',
        } : null}
        onClose={() => setCastModalOpen(false)}
        onDone={(kpId) => navigate(`/learn/${kpId}`)}
        onChanged={loadTree}
      />

    </div>
  )
}

export default CurriculumPage
