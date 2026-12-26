import React, { useState, useEffect } from 'react'
import { useParams, useNavigate } from 'react-router-dom'
import { Layout, Typography, Spin, Button, Dropdown, Modal, Space, Tag } from 'antd'
import { message } from '../utils/feedback'
import { downloadAuthedFile } from '../utils/downloadBlob'
import { ArrowLeftOutlined, RobotOutlined, DownloadOutlined } from '@ant-design/icons'
import ComposeWizard from '../components/ComposeWizard'
import AiRuntimeChips from '../components/AiRuntimeChips'
import * as examsApi from '../api/exams'
import apiClient from '../api/client'
import { useAuthStore } from '../stores/authStore'
import { useTranslation } from 'react-i18next'
import { fetchGrades } from '../api/gradeClass'
import { reportLoadError } from '../utils/loadError'
import { TYPE_LABELS } from '../constants/questionTypes'

const ExamComposePage: React.FC = () => {
  const { t } = useTranslation('exam')
  const { examId } = useParams<{ examId: string }>()
  const navigate = useNavigate()
  const user = useAuthStore((s) => s.user)
  const isTeacherOrAdmin = user?.role === 'admin' || user?.role === 'teacher'

  const [exam, setExam] = useState<any>(null)
  const [loading, setLoading] = useState(true)
  const [subjects, setSubjects] = useState<string[]>([])
  const [subjectDefault, setSubjectDefault] = useState('')
  const [grades, setGrades] = useState<string[]>([])
  const [wizardVisible, setWizardVisible] = useState(false)

  useEffect(() => {
    if (!examId || !isTeacherOrAdmin) {
      navigate('/exam')
      return
    }
    loadExam()
    loadSubjects()
    loadGrades()
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [examId])

  async function loadExam() {
    try {
      const id = Number(examId)
      const data = await examsApi.getExam(id)
      if (data.status !== 'draft') {
        message.warning(t('paperLockedWarning'))
        navigate('/exam', { replace: true })
        return
      }
      setExam(data)
    } catch {
      message.error(t('loadExamFailed'))
      navigate('/exam')
    } finally {
      setLoading(false)
    }
  }

  async function loadSubjects() {
    try {
      const { data } = await apiClient.get('/api/config/subjects')
      if (data?.subjects?.length > 0) {
        setSubjects(data.subjects)
        setSubjectDefault(data.default || data.subjects[0])
      }
    } catch (err) { reportLoadError(err, { key: 'ExamComposePage.loadSubjects', retry: () => { void loadSubjects() } }) }
  }

  async function loadGrades() {
    try {
      // 动态取实际有学生的年级（如仅 高一/高二），不再用 K12 主数据预设
      const list = await fetchGrades()
      if (list.length > 0) setGrades(list)
    } catch { /* ignore */ }
  }

  // ── 快捷导出 ──
  const handleQuickExport = (type: 'paper' | 'answer-key' | 'answer-sheet') => {
    const id = Number(examId)
    let url = ''
    switch (type) {
      case 'paper':
        url = examsApi.getExportPaperUrl(id)
        break
      case 'answer-key':
        url = examsApi.getExportAnswerKeyUrl(id)
        break
      case 'answer-sheet':
        url = examsApi.getExportAnswerSheetUrl(id)
        break
    }
    if (url) void downloadAuthedFile(url, 'exam-export')
  }

  if (loading) {
    return (
      <Layout style={{
        height: 'calc(100vh - 112px)',
        background: '#fff',
        borderRadius: 8,
        display: 'flex',
        justifyContent: 'center',
        alignItems: 'center',
      }}>
        <Spin size="large" />
      </Layout>
    )
  }

  if (!exam) {
    return null
  }

  return (
    <Layout style={{
      height: 'calc(100vh - 112px)',
      background: '#fff',
      borderRadius: 8,
      overflow: 'auto',
      padding: 24,
    }}>
      {/* ── 页面头部 ── */}
      <div style={{ marginBottom: 24 }}>
        <Space>
          <Button
            icon={<ArrowLeftOutlined />}
            onClick={() => navigate('/exam')}
            type="text"
          >
            {t('backBtn')}
          </Button>
        </Space>
        <div style={{ marginTop: 8 }}>
          <Typography.Title level={4} style={{ margin: 0, fontSize: 20 }}>
            <RobotOutlined style={{ marginRight: 8, color: '#1677ff' }} />
            {t('ecTitle')}
          </Typography.Title>
          <Typography.Text type="secondary" style={{ fontSize: 13 }}>
            {t('ecExamPrefix')}<strong>{exam.title}</strong>
            <Tag style={{ marginLeft: 8 }}>{exam.subject}</Tag>
            <Tag>{exam.status === 'draft' ? t('ecDraft') : exam.status === 'published' ? t('ecPublished') : t('ecEnded')}</Tag>
          </Typography.Text>
          <div style={{ marginTop: 8 }}>
            {/* 智能组卷走的是全局 AI 链路：这里给一次一眼可见的口径 */}
            <AiRuntimeChips density="compact" />
          </div>
        </div>
      </div>

      {/* 从题库中选择的题目统计：直接用页面已加载的 exam.questions，组件内不再
          自己发一次请求（旧写法既重复请求，又因依赖只有 examId 而在组卷成功后
          仍显示"当前考试还没有题目"） */}
      <div style={{ marginBottom: 24 }}>
        <ExamQuestionsSummary questions={exam.questions || []} />
      </div>

      {/* ── 主操作区 ── */}
      <div
        style={{
          background: '#f6f8fa',
          border: '1px dashed #d9d9d9',
          borderRadius: 12,
          padding: 40,
          textAlign: 'center',
        }}
      >
        <RobotOutlined style={{ fontSize: 48, color: '#1677ff', marginBottom: 16 }} />
        <Typography.Title level={4} style={{ marginBottom: 8 }}>
          {t('ecOpen')}
        </Typography.Title>
        <Typography.Text type="secondary" style={{ display: 'block', marginBottom: 24, maxWidth: 500, margin: '0 auto 24px' }}>
          {t('ecDesc')}
        </Typography.Text>
        <Space size={16}>
          <Button
            type="primary"
            size="large"
            icon={<RobotOutlined />}
            onClick={() => setWizardVisible(true)}
          >
            {t('ecStart')}
          </Button>
          <Dropdown.Button
            size="large"
            icon={<DownloadOutlined />}
            menu={{
              items: [
                { key: 'paper', icon: <DownloadOutlined />, label: t('ecExportPaper'), onClick: () => handleQuickExport('paper') },
                { key: 'answer-key', icon: <DownloadOutlined />, label: t('ecExportAnswerKey'), onClick: () => handleQuickExport('answer-key') },
                { key: 'answer-sheet', icon: <DownloadOutlined />, label: t('ecExportSheet'), onClick: () => handleQuickExport('answer-sheet') },
              ],
            }}
          >
            {t('ecExport')}
          </Dropdown.Button>
        </Space>
      </div>

      {/* ── 组卷向导弹窗 ── */}
      <Modal
        title={
          <Space>
            <RobotOutlined />
            <span>{t('ecWizard')} - {exam.title}</span>
          </Space>
        }
        open={wizardVisible}
        onCancel={() => setWizardVisible(false)}
        width={900}
        footer={null}
        destroyOnHidden
      >
        <ComposeWizard
          examId={Number(examId)}
          examTitle={exam.title}
          subjects={subjects}
          defaultSubject={subjectDefault}
          grades={grades}
          existingCount={(exam.questions || []).length}
          initialSchool={exam.school_name || ''}
          initialSemester={exam.semester || ''}
          onClose={() => {
            setWizardVisible(false)
            loadExam() // 刷新
          }}
        />
      </Modal>
    </Layout>
  )
}

/** 考试现有题目统计组件（纯展示，数据由页面下发） */
const ExamQuestionsSummary: React.FC<{ questions: any[] }> = ({ questions }) => {
  const { t } = useTranslation('exam')

  if (questions.length === 0) {
    return (
      <Typography.Text type="secondary">
        {t('ecNoQHint')}
      </Typography.Text>
    )
  }

  const typeCount: Record<string, number> = {}
  let totalScore = 0
  questions.forEach((q: any) => {
    typeCount[q.type] = (typeCount[q.type] || 0) + 1
    totalScore += q.question_score || 0
  })

  return (
    <Space wrap size={[8, 4]}>
      <Typography.Text strong>{t('ecHaveQ')}</Typography.Text>
      {Object.entries(typeCount).map(([type, count]) => (
        <Tag key={type}>
          {TYPE_LABELS[type] || type}: {count} {t('pcPointsUnit')}
        </Tag>
      ))}
      <Tag color="blue">{t('ecTotalQ', { count: questions.length })}</Tag>
      <Tag color="green">{t('pvTotalScore')}: {totalScore.toFixed(1)}</Tag>
    </Space>
  )
}

export default ExamComposePage
