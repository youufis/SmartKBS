import React, { useEffect, useMemo, useState } from 'react'
import {
  Modal, Steps, Form, Select, Input, InputNumber, Button, Space, Row, Col,
  Typography, Tag, Alert, Checkbox, Divider, Spin, Result, Progress,
} from 'antd'
import type { FormInstance } from 'antd'
import {
  RobotOutlined, PlusOutlined, DeleteOutlined, ReloadOutlined,
  CheckCircleOutlined, ThunderboltOutlined,
} from '@ant-design/icons'
import { useTranslation } from 'react-i18next'
import KnowledgePointSelect from './KnowledgePointSelect'
import ActivityScopeSelector from './ActivityScopeSelector'
import type { ActivityScopeValue } from './ActivityScopeSelector'
import * as examsApi from '../api/exams'
import type { ExamAIPlan, TypeConfigItem } from '../api/exams'
import { getKnowledgePoints } from '../api/exams'
import { fetchGrades } from '../api/gradeClass'
import { TYPE_LABELS, TYPE_OPTIONS } from '../constants/questionTypes'
import { useAuthStore } from '../stores/authStore'
import { message } from '../utils/feedback'

const { TextArea } = Input
const { Text } = Typography
const { Option } = Select

const GRADABLE_TYPES = new Set(['single', 'multiple', 'true_false', 'short', 'fill', 'essay', 'subjective'])
const gradableOptions = () => TYPE_OPTIONS.filter((o) => GRADABLE_TYPES.has(o.value))
const templateKey = (examId: number) => `smartkb_ai_exam_template_${examId}`

interface Props {
  open: boolean
  subjects: string[]
  defaultSubject?: string
  onClose: () => void
  onCreated: (examId: number) => void
}

/** 单行题型配置：题型 / 题数 / 每题分值 / 小计 / 题库供给 */
const PlanTypeRow: React.FC<{
  field: any
  form: FormInstance
  supply: Record<string, number>
  canRemove: boolean
  onRemove: () => void
}> = ({ field, form, supply, canRemove, onRemove }) => {
  const { t } = useTranslation('exam')
  const { key: fieldKey, name: fieldName, ...restField } = field
  const type = Form.useWatch(['type_configs', field.name, 'type'], form) as string | undefined
  const count = Number(Form.useWatch(['type_configs', field.name, 'count'], form) || 0)
  const score = Number(Form.useWatch(['type_configs', field.name, 'score_per_question'], form) || 0)
  const avail = type ? Number(supply[type] || 0) : 0
  const options = gradableOptions()
  if (type && !options.some((o) => o.value === type)) {
    options.push({ value: type, label: TYPE_LABELS[type] || type })
  }

  return (
    <Row key={fieldKey} gutter={10} align="middle" style={{ marginBottom: 8 }}>
      <Col span={5}>
        <Form.Item {...restField} name={[fieldName, 'type']} style={{ margin: 0 }}
          rules={[{ required: true, message: t('pcPickType') }]}>
          <Select options={options} placeholder={t('pcPickType')} />
        </Form.Item>
      </Col>
      <Col span={4}>
        <Form.Item {...restField} name={[fieldName, 'count']} style={{ margin: 0 }}
          rules={[{ required: true, message: t('pcCountReq') }]}>
          <InputNumber min={0} max={100} style={{ width: '100%' }} placeholder={t('pcCountPh')} />
        </Form.Item>
      </Col>
      <Col span={4}>
        <Form.Item {...restField} name={[fieldName, 'score_per_question']} style={{ margin: 0 }}
          rules={[{ required: true, message: t('pcScoreReq') }]}>
          <InputNumber min={0.5} max={100} step={0.5} style={{ width: '100%' }} placeholder={t('pcScorePh')} />
        </Form.Item>
      </Col>
      <Col span={4}>
        <Text type="secondary">{(count * score).toFixed(1)} {t('pcPoints')}</Text>
      </Col>
      <Col span={5}>
        {type && (
          avail <= 0
            ? <Tag color="error">{t('aiSupplyNone')}</Tag>
            : count > avail
              ? <Tag color="error">{t('aiSupplyShort', { n: avail })}</Tag>
              : <Tag color="success">{t('aiSupplyOk', { n: avail })}</Tag>
        )}
      </Col>
      <Col span={2}>
        <Button type="text" danger icon={<DeleteOutlined />} disabled={!canRemove} onClick={onRemove} />
      </Col>
    </Row>
  )
}

const AiExamCreateModal: React.FC<Props> = ({ open, subjects, defaultSubject, onClose, onCreated }) => {
  const { t } = useTranslation('exam')
  const user = useAuthStore((s) => s.user)
  const [reqForm] = Form.useForm()
  const [planForm] = Form.useForm()

  const reqSubject = Form.useWatch('subject', reqForm) as string | undefined
  const reqKps = Form.useWatch('knowledge_points', reqForm) as string[] | undefined
  const planSubject = Form.useWatch('subject', planForm) as string | undefined
  const planConfigs = Form.useWatch('type_configs', planForm) as TypeConfigItem[] | undefined
  const planTotal = Form.useWatch('total_score', planForm) as number | undefined
  const easyR = Number(Form.useWatch('difficulty_easy_ratio', planForm) || 0)
  const mediumR = Number(Form.useWatch('difficulty_medium_ratio', planForm) || 0)
  const hardR = Number(Form.useWatch('difficulty_hard_ratio', planForm) || 0)

  const [grades, setGrades] = useState<string[]>([])
  const [kpOptions, setKpOptions] = useState<string[]>([])
  const [step, setStep] = useState(0)
  const [plan, setPlan] = useState<ExamAIPlan | null>(null)
  const [planning, setPlanning] = useState(false)
  const [planNote, setPlanNote] = useState('')
  const [generatingReq, setGeneratingReq] = useState(false)
  const [creating, setCreating] = useState(false)
  const [createdExamId, setCreatedExamId] = useState<number | null>(null)
  const [composeState, setComposeState] = useState<'idle' | 'running' | 'done' | 'failed'>('idle')
  const [composeMsg, setComposeMsg] = useState('')
  const [composePercent, setComposePercent] = useState(0)
  const [composeError, setComposeError] = useState('')
  const [composeResult, setComposeResult] = useState<any>(null)
  const [composeValues, setComposeValues] = useState<any>(null)

  useEffect(() => {
    if (!open) return
    setStep(0)
    setPlan(null)
    setPlanning(false)
    setPlanNote('')
    setGeneratingReq(false)
    setCreating(false)
    setCreatedExamId(null)
    setComposeState('idle')
    setComposeMsg('')
    setComposePercent(0)
    setComposeError('')
    setComposeResult(null)
    setComposeValues(null)
    reqForm.resetFields()
    reqForm.setFieldsValue({
      subject: defaultSubject || subjects[0] || '',
      exam_type: 'unit',
      duration: 45,
      total_score: 100,
      question_count: 20,
      difficulty: 'mixed',
    })
    planForm.resetFields()
    fetchGrades().then(setGrades).catch(() => {})
  }, [open, defaultSubject, subjects, reqForm, planForm])

  useEffect(() => {
    if (!open || !reqSubject) {
      setKpOptions([])
      return
    }
    let alive = true
    getKnowledgePoints(reqSubject)
      .then((r) => { if (alive) setKpOptions(r.knowledge_points || []) })
      .catch(() => { if (alive) setKpOptions([]) })
    return () => { alive = false }
  }, [open, reqSubject])

  const handleGenerate = async () => {
    let values: any
    try {
      values = await reqForm.validateFields()
    } catch {
      return
    }
    setPlanning(true)
    setPlanNote('')
    try {
      const p = await examsApi.aiPlanExam({
        subject: values.subject,
        knowledge_points: values.knowledge_points || [],
        grade: values.grade || '',
        exam_type: values.exam_type || '',
        duration: values.duration,
        total_score: values.total_score,
        question_count: values.question_count,
        difficulty: values.difficulty || '',
        extra_requirements: values.extra_requirements || '',
      }, (pg) => setPlanNote(pg?.message || ''))
      setPlan(p)
      setStep(1)
      planForm.setFieldsValue({
        title: p.title,
        description: p.description,
        subject: p.subject,
        grade: p.grade || '',
        duration: p.duration,
        total_score: p.total_score,
        pass_score: p.pass_score,
        type_configs: p.type_configs,
        difficulty_easy_ratio: p.difficulty_easy_ratio,
        difficulty_medium_ratio: p.difficulty_medium_ratio,
        difficulty_hard_ratio: p.difficulty_hard_ratio,
        knowledge_points: p.knowledge_points,
        activityScope: {
          target_scope: 'teacher_classes', target_grade: '', target_class: '', target_users: '',
        } as ActivityScopeValue,
        auto_compose: true,
        fill_by_ai: p.engine === 'ai',
        shuffle_questions: true,
        shuffle_options: true,
        show_result_immediately: false,
        max_attempts: 1,
      })
      if (p.warnings?.length) message.warning(p.warnings[0])
    } catch (e: any) {
      if (!e?.errorFields) {
        const msg = e?.aiTaskTimeout
          ? t('aiPlanTimeout')
          : (e?.response?.data?.detail || e?.message || t('aiPlanFailed'))
        message.error(msg)
      }
    } finally {
      setPlanning(false)
    }
  }

  const handleGenerateRequirements = async () => {
    const values = reqForm.getFieldsValue()
    if (!values.subject || !(values.knowledge_points || []).length) {
      message.warning(t('aiRequirementsNeed'))
      return
    }
    setGeneratingReq(true)
    try {
      const r = await examsApi.aiGenerateRequirements({
        subject: values.subject,
        knowledge_points: values.knowledge_points || [],
        grade: values.grade || '',
        exam_type: values.exam_type || '',
        duration: values.duration,
        total_score: values.total_score,
        question_count: values.question_count,
        difficulty: values.difficulty || '',
      })
      reqForm.setFieldsValue({ extra_requirements: r.requirements })
      if (r.engine === 'rules' && r.message) message.info(r.message)
      else message.success(t('aiRequirementsDone'))
    } catch (e: any) {
      const msg = e?.aiTaskTimeout
        ? t('aiRequirementsTimeout')
        : (e?.response?.data?.detail || e?.message || t('aiRequirementsFailed'))
      message.error(msg)
    } finally {
      setGeneratingReq(false)
    }
  }

  const runCompose = async (examId: number, values: any) => {
    setComposeState('running')
    setComposeMsg('')
    setComposePercent(0)
    setComposeError('')
    try {
      const configs: TypeConfigItem[] = values.type_configs || []
      // 模板是规则兜底（通常=没配 API Key）时走同步规则组卷，别让“能生成模板却组不了卷”
      if (plan?.engine === 'rules') {
        setComposeMsg(t('aiCreateComposingRules'))
        const result = await examsApi.composeExam(examId, {
          target_grade: values.grade || '',
          type_configs: configs,
          knowledge_points: values.knowledge_points || [],
          difficulty_easy_ratio: values.difficulty_easy_ratio,
          difficulty_medium_ratio: values.difficulty_medium_ratio,
          difficulty_hard_ratio: values.difficulty_hard_ratio,
          total_score: values.total_score,
          replace_existing: false,
          use_ai: false,
          fill_by_ai: false,
        })
        setComposeResult(result)
        setComposeState('done')
        try { sessionStorage.removeItem(templateKey(examId)) } catch { /* ignore */ }
        message.success(result.message || t('aiCreateComposeDone'))
        return
      }
      const result = await examsApi.aiComposeExam(examId, {
        target_count: configs.reduce((s, c) => s + (Number(c.count) || 0), 0),
        knowledge_focus: (values.knowledge_points || []).join('、'),
        knowledge_points: values.knowledge_points || [],
        question_types: configs.map((c) => c.type),
        fill_by_ai: values.fill_by_ai === true,
        subject: values.subject,
        grade: values.grade,
        type_configs: configs,
        difficulty_easy_ratio: values.difficulty_easy_ratio,
        difficulty_medium_ratio: values.difficulty_medium_ratio,
        difficulty_hard_ratio: values.difficulty_hard_ratio,
      }, (p) => {
        setComposeMsg(p?.message || '')
        if (p?.total && p?.done != null) {
          setComposePercent(Math.min(100, Math.round((Number(p.done) / Number(p.total)) * 100)))
        }
      })
      setComposeResult(result)
      setComposeState('done')
      try { sessionStorage.removeItem(templateKey(examId)) } catch { /* ignore */ }
      message.success(result.message || t('aiCreateComposeDone'))
    } catch (e: any) {
      const msg = e?.aiTaskTimeout
        ? t('aiCreateComposeTimeout')
        : (e?.message || e?.response?.data?.detail || t('aiCreateComposeFailed'))
      setComposeError(msg)
      setComposeState('failed')
    }
  }

  const handleCreate = async () => {
    let values: any
    try {
      values = await planForm.validateFields()
    } catch {
      return
    }
    const typeList = (values.type_configs || [])
      .map((c: TypeConfigItem) => c.type)
      .filter(Boolean)
    if (new Set(typeList).size !== typeList.length) {
      message.warning(t('aiDuplicateType'))
      return
    }
    const totalCount = (values.type_configs || []).reduce(
      (sum: number, c: TypeConfigItem) => sum + (Number(c.count) || 0), 0)
    if (totalCount <= 0) {
      message.warning(t('aiNeedQuestions'))
      return
    }
    if (totalCount > 100) {
      message.warning(t('aiTooManyQuestions'))
      return
    }
    setCreating(true)
    try {
      const scope: ActivityScopeValue = values.activityScope
        || { target_scope: 'teacher_classes', target_grade: '', target_class: '', target_users: '' }
      const res = await examsApi.createExam({
        title: values.title,
        description: values.description || '',
        subject: values.subject,
        duration: values.duration,
        total_score: values.total_score,
        pass_score: values.pass_score,
        shuffle_questions: values.shuffle_questions !== false,
        shuffle_options: values.shuffle_options !== false,
        show_result_immediately: values.show_result_immediately === true,
        max_attempts: values.max_attempts || 1,
        target_scope: scope.target_scope,
        target_grade: scope.target_grade,
        target_class: scope.target_class,
        target_users: scope.target_users,
      })
      const examId = res.exam_id
      setCreatedExamId(examId)
      setComposeValues(values)
      // 把 AI 模板留给试卷页：即便老师取消自动组卷，打开组卷向导也能看到这套配置
      try {
        sessionStorage.setItem(templateKey(examId), JSON.stringify({
          subject: values.subject,
          grade: values.grade,
          duration: values.duration,
          type_configs: values.type_configs,
          difficulty_easy_ratio: values.difficulty_easy_ratio,
          difficulty_medium_ratio: values.difficulty_medium_ratio,
          difficulty_hard_ratio: values.difficulty_hard_ratio,
          knowledge_points: values.knowledge_points,
          total_score: values.total_score,
          fill_by_ai: values.fill_by_ai === true,
        }))
      } catch { /* private mode / quota：不影响创建 */ }
      if (!values.auto_compose) {
        message.success(t('aiCreated', { title: values.title }))
        onCreated(examId)
        return
      }
      await runCompose(examId, values)
    } catch (e: any) {
      if (!createdExamId) {
        message.error(e?.response?.data?.detail || e?.message || t('aiCreateFailed'))
      }
    } finally {
      setCreating(false)
    }
  }

  const handleRetryCompose = async () => {
    if (!createdExamId || !composeValues) return
    setCreating(true)
    await runCompose(createdExamId, composeValues)
    setCreating(false)
  }

  const closeModal = () => {
    if (creating || composeState === 'running') return
    onClose()
  }

  const configTotal = useMemo(
    () => (planConfigs || []).reduce((s, c) => s + (Number(c.count) || 0) * (Number(c.score_per_question) || 0), 0),
    [planConfigs],
  )
  const configCount = useMemo(
    () => (planConfigs || []).reduce((s, c) => s + (Number(c.count) || 0), 0),
    [planConfigs],
  )
  const totalScore = Number(planTotal) || 0

  // ── 组卷中 ──
  if (composeState === 'running') {
    return (
      <Modal open={open} title={t('aiCreateTitle')} width={640} footer={null}
        closable={false} mask={{ closable: false }}>
        <div style={{ textAlign: 'center', padding: '50px 0 40px' }}>
          <Spin size="large" />
          <div style={{ marginTop: 16, fontSize: 15 }}>
            {composeMsg || t('aiCreateComposing')}
          </div>
          {composePercent > 0 && (
            <Progress percent={composePercent} style={{ maxWidth: 420, margin: '16px auto 0' }} />
          )}
          <div style={{ marginTop: 12, color: '#888', fontSize: 12 }}>
            {t('aiComposingHint')}
          </div>
        </div>
      </Modal>
    )
  }

  // ── 组卷完成 / 失败 ──
  if (composeState === 'done' || composeState === 'failed') {
    const done = composeState === 'done'
    return (
      <Modal open={open} title={t('aiCreateTitle')} width={640} footer={null}
        onCancel={closeModal} mask={{ closable: false }}>
        <Result
          status={done ? 'success' : 'warning'}
          title={done ? t('aiCreateComposeDone') : t('aiCreateComposeFailed')}
          subTitle={done ? (composeResult?.message || '') : composeError}
          extra={[
            <Button key="view" type="primary" icon={<CheckCircleOutlined />}
              onClick={() => createdExamId && onCreated(createdExamId)}>
              {t('aiViewPaper')}
            </Button>,
            !done && <Button key="retry" icon={<ReloadOutlined />} loading={creating}
              onClick={handleRetryCompose}>{t('aiRetryCompose')}</Button>,
            <Button key="back" onClick={closeModal}>{t('aiBackList')}</Button>,
          ]}
        />
        {!done && (
          <Alert type="info" showIcon title={t('aiCreateComposeFailedHint')} style={{ marginTop: 8 }} />
        )}
        {done && (composeResult?.notice || composeResult?.reason) && (
          <Alert type="info" showIcon
            title={composeResult?.notice || composeResult?.reason}
            style={{ marginTop: 8 }} />
        )}
      </Modal>
    )
  }

  return (
    <Modal
      open={open}
      title={<Space><RobotOutlined style={{ color: '#1677ff' }} /><span>{t('aiCreateTitle')}</span></Space>}
      width={900}
      onCancel={closeModal}
      mask={{ closable: false }}
      footer={null}
      destroyOnHidden
    >
      <Steps
        current={step}
        size="small"
        style={{ marginBottom: 20 }}
        items={[{ title: t('aiStepDemand') }, { title: t('aiStepPreview') }]}
      />

      {step === 0 && (
        <Form form={reqForm} layout="vertical">
          <Row gutter={16}>
            <Col span={12}>
              <Form.Item label={t('subject')} name="subject" rules={[{ required: true, message: t('aiSubjectRequired') }]}>
                <Select placeholder={t('aiSubjectPh')}>
                  {subjects.map((s) => <Option key={s} value={s}>{s}</Option>)}
                </Select>
              </Form.Item>
            </Col>
            <Col span={12}>
              <Form.Item label={t('aiGrade')} name="grade">
                <Select allowClear placeholder={t('aiGradePh')}>
                  {grades.map((g) => <Option key={g} value={g}>{g}</Option>)}
                </Select>
              </Form.Item>
            </Col>
          </Row>

          <Form.Item label={t('aiKnowledgePoints')} name="knowledge_points"
            rules={[{ required: true, message: t('aiKpRequired') }]}>
            <KnowledgePointSelect subject={reqSubject || ''} extraOptions={kpOptions} style={{ width: '100%' }} />
          </Form.Item>

          <Row gutter={16}>
            <Col span={8}>
              <Form.Item label={t('aiExamType')} name="exam_type">
                <Select>
                  <Option value="unit">{t('aiExamTypeUnit')}</Option>
                  <Option value="mid">{t('aiExamTypeMid')}</Option>
                  <Option value="final">{t('aiExamTypeFinal')}</Option>
                  <Option value="quiz">{t('aiExamTypeQuiz')}</Option>
                  <Option value="custom">{t('aiExamTypeCustom')}</Option>
                </Select>
              </Form.Item>
            </Col>
            <Col span={8}>
              <Form.Item label={t('duration')} name="duration">
                <InputNumber min={5} max={180} style={{ width: '100%' }} />
              </Form.Item>
            </Col>
            <Col span={8}>
              <Form.Item label={t('totalScore')} name="total_score">
                <InputNumber min={1} max={1000} style={{ width: '100%' }} />
              </Form.Item>
            </Col>
          </Row>

          <Row gutter={16}>
            <Col span={8}>
              <Form.Item label={t('aiQuestionCount')} name="question_count">
                <InputNumber min={1} max={100} style={{ width: '100%' }} />
              </Form.Item>
            </Col>
            <Col span={8}>
              <Form.Item label={t('aiDifficulty')} name="difficulty">
                <Select>
                  <Option value="mixed">{t('aiDifficultyMixed')}</Option>
                  <Option value="easy">{t('aiDifficultyEasy')}</Option>
                  <Option value="medium">{t('aiDifficultyMedium')}</Option>
                  <Option value="hard">{t('aiDifficultyHard')}</Option>
                </Select>
              </Form.Item>
            </Col>
          </Row>

          <Form.Item
            label={(
              <Space size={6}>
                <span>{t('aiExtra')}</span>
                <Button
                  size="small"
                  type="link"
                  icon={<RobotOutlined />}
                  loading={generatingReq}
                  disabled={planning || !reqSubject || !(reqKps || []).length}
                  onClick={handleGenerateRequirements}
                >
                  {t('aiRequirementsGenerate')}
                </Button>
              </Space>
            )}
            name="extra_requirements"
            tooltip={t('aiRequirementsTip')}
          >
            <TextArea rows={3} placeholder={t('aiExtraPh')} maxLength={500} showCount />
          </Form.Item>

          <Alert type="info" showIcon title={t('aiDemandHint')} style={{ marginBottom: 16 }} />

          <div style={{ textAlign: 'right' }}>
            <Space>
              <Button onClick={closeModal}>{t('cancelBtn')}</Button>
              <Button type="primary" icon={<RobotOutlined />} loading={planning} onClick={handleGenerate}>
                {planning ? (planNote || t('aiCreateGenerating')) : t('aiCreateGenerate')}
              </Button>
            </Space>
          </div>
        </Form>
      )}

      {step === 1 && plan && (
        <Form form={planForm} layout="vertical">
          {/* 隐藏字段：subject/grade 在第二步没有可见控件，但 createExam/组卷都要用，
              必须注册进 Form，否则 validateFields() 不会带回它们 */}
          <Form.Item name="subject" hidden><Input /></Form.Item>
          <Form.Item name="grade" hidden><Input /></Form.Item>
          {plan.engine === 'rules' && (
            <Alert type="warning" showIcon title={t('aiRulesFallback')} style={{ marginBottom: 12 }} />
          )}
          {(plan.warnings || []).length > 0 && (
            <Alert
              type="warning"
              showIcon
              style={{ marginBottom: 8 }}
              title={(
                <div>
                  {plan.warnings.map((w, i) => <div key={i}>• {w}</div>)}
                </div>
              )}
            />
          )}

          <Form.Item label={t('examTitle')} name="title" rules={[{ required: true, message: t('examTitleRequired') }]}>
            <Input maxLength={80} showCount />
          </Form.Item>
          <Form.Item label={t('description')} name="description">
            <TextArea rows={2} maxLength={300} showCount />
          </Form.Item>

          <Row gutter={16}>
            <Col span={8}>
              <Form.Item label={t('duration')} name="duration"
                rules={[{ required: true, type: 'number', min: 5, message: t('aiDurationRequired') }]}>
                <InputNumber min={5} max={180} style={{ width: '100%' }} />
              </Form.Item>
            </Col>
            <Col span={8}>
              <Form.Item label={t('totalScore')} name="total_score"
                rules={[{ required: true, type: 'number', min: 1, message: t('aiTotalScoreRequired') }]}>
                <InputNumber min={1} max={1000} style={{ width: '100%' }} />
              </Form.Item>
            </Col>
            <Col span={8}>
              <Form.Item label={t('passScore')} name="pass_score"
                rules={[
                  { required: true, type: 'number', min: 0, message: t('aiPassScoreRequired') },
                  ({ getFieldValue }) => ({
                    validator(_, value) {
                      const total = Number(getFieldValue('total_score') || 0)
                      if (value != null && total > 0 && Number(value) > total) {
                        return Promise.reject(new Error(t('aiPassScoreTooHigh')))
                      }
                      return Promise.resolve()
                    },
                  }),
                ]}>
                <InputNumber min={0} max={1000} style={{ width: '100%' }} />
              </Form.Item>
            </Col>
          </Row>

          <Divider plain>{t('aiAdvanced')}</Divider>
          <Row gutter={16}>
            <Col span={6}>
              <Form.Item label={t('shuffleQuestions')} name="shuffle_questions" tooltip={t('shuffleQuestionsTip')}>
                <Select>
                  <Option value={true}>{t('yes')}</Option>
                  <Option value={false}>{t('no')}</Option>
                </Select>
              </Form.Item>
            </Col>
            <Col span={6}>
              <Form.Item label={t('shuffleOptions')} name="shuffle_options" tooltip={t('shuffleOptionsTip')}>
                <Select>
                  <Option value={true}>{t('yes')}</Option>
                  <Option value={false}>{t('no')}</Option>
                </Select>
              </Form.Item>
            </Col>
            <Col span={6}>
              <Form.Item label={t('showResults')} name="show_result_immediately">
                <Select>
                  <Option value={true}>{t('yes')}</Option>
                  <Option value={false}>{t('no')}</Option>
                </Select>
              </Form.Item>
            </Col>
            <Col span={6}>
              <Form.Item label={t('maxAttempts')} name="max_attempts">
                <InputNumber min={1} max={10} style={{ width: '100%' }} />
              </Form.Item>
            </Col>
          </Row>

          <Divider plain>{t('aiTypeTable')}</Divider>
          <Row gutter={10} style={{ marginBottom: 4 }}>
            <Col span={5}><Text type="secondary">{t('questionType')}</Text></Col>
            <Col span={4}><Text type="secondary">{t('aiCount')}</Text></Col>
            <Col span={4}><Text type="secondary">{t('aiScoreEach')}</Text></Col>
            <Col span={4}><Text type="secondary">{t('aiSubtotal')}</Text></Col>
            <Col span={5}><Text type="secondary">{t('aiSupply')}</Text></Col>
            <Col span={2} />
          </Row>
          <Form.List name="type_configs">
            {(fields, { add, remove }) => (
              <>
                {fields.map((field) => (
                  <PlanTypeRow
                    key={field.key}
                    field={field}
                    form={planForm}
                    supply={plan.supply?.available_by_type || {}}
                    canRemove={fields.length > 1}
                    onRemove={() => remove(field.name)}
                  />
                ))}
                <Button type="dashed" block icon={<PlusOutlined />} style={{ marginBottom: 12 }}
                  onClick={() => {
                    const used = new Set(fields.map((f) => planForm.getFieldValue(['type_configs', f.name, 'type'])))
                    const next = gradableOptions().find((o) => !used.has(o.value))?.value || 'single'
                    add({ type: next, count: 5, score_per_question: 5 })
                  }}>
                  {t('aiAddType')}
                </Button>
              </>
            )}
          </Form.List>

          <Row justify="space-between" align="middle" style={{ marginBottom: 8 }}>
            <Col>
              <Space wrap>
                <Text strong>{t('aiConfigTotal')}</Text>
                <Text style={{ fontSize: 18, color: '#1677ff', fontWeight: 600 }}>{configTotal.toFixed(1)}</Text>
                <Text type="secondary">{t('pcPoints')}</Text>
                <Text type="secondary">/ {t('aiTargetTotal')} {totalScore.toFixed(1)}</Text>
                <Tag>{t('aiQuestionCountShort', { n: configCount })}</Tag>
              </Space>
            </Col>
          </Row>
          {totalScore > 0 && Math.abs(configTotal - totalScore) > 0.05 && (
            <Text type="warning" style={{ display: 'block', marginBottom: 8 }}>
              {t('aiTotalMismatch', { config: configTotal.toFixed(1), target: totalScore.toFixed(1) })}
            </Text>
          )}

          <Divider plain>{t('pcDifficulty')}</Divider>
          <Row gutter={16}>
            <Col span={8}>
              <Form.Item label={t('pcEasy')} name="difficulty_easy_ratio">
                <InputNumber min={0} max={100} style={{ width: '100%' }} suffix="%" />
              </Form.Item>
            </Col>
            <Col span={8}>
              <Form.Item label={t('pcMedium')} name="difficulty_medium_ratio">
                <InputNumber min={0} max={100} style={{ width: '100%' }} suffix="%" />
              </Form.Item>
            </Col>
            <Col span={8}>
              <Form.Item label={t('pcHard')} name="difficulty_hard_ratio">
                <InputNumber min={0} max={100} style={{ width: '100%' }} suffix="%" />
              </Form.Item>
            </Col>
          </Row>
          {easyR + mediumR + hardR !== 100 && (
            <Text type="warning" style={{ display: 'block', marginBottom: 8 }}>
              {t('aiDifficultySum', { sum: easyR + mediumR + hardR })}
            </Text>
          )}

          <Form.Item label={t('aiKnowledgePoints')} name="knowledge_points">
            <KnowledgePointSelect subject={planSubject || plan.subject} extraOptions={plan.supply?.available_knowledge_points || []} style={{ width: '100%' }} />
          </Form.Item>

          <Form.Item label={t('aiScope')} name="activityScope">
            <ActivityScopeSelector showAllOption={user?.role === 'admin'} />
          </Form.Item>

          <Space orientation="vertical" size={6} style={{ marginBottom: 16 }}>
            <Form.Item name="auto_compose" valuePropName="checked" noStyle>
              <Checkbox>{t('aiAutoCompose')}</Checkbox>
            </Form.Item>
            <Form.Item name="fill_by_ai" valuePropName="checked" noStyle>
              <Checkbox disabled={plan.engine === 'rules'}>{t('aiFillByAi')}</Checkbox>
            </Form.Item>
          </Space>

          {plan.reason && (
            <Alert type="info" showIcon title={<span><ThunderboltOutlined /> {t('aiPlanReason')}：{plan.reason}</span>} style={{ marginBottom: 16 }} />
          )}

          <div style={{ textAlign: 'right' }}>
            <Space>
              <Button onClick={() => setStep(0)} disabled={creating}>{t('cwPrev')}</Button>
              <Button icon={<ReloadOutlined />} loading={planning} disabled={creating} onClick={handleGenerate}>{t('aiRegenerate')}</Button>
              <Button type="primary" icon={<CheckCircleOutlined />} loading={creating} onClick={handleCreate}>
                {t('aiCreateBtn')}
              </Button>
            </Space>
          </div>
        </Form>
      )}
    </Modal>
  )
}

export default AiExamCreateModal
