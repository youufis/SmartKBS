/**
 * ResourceViewStatsPage — 教师端资源浏览统计页面
 * 展示 HTML 资源和下载文件被学生查看的统计数据
 */
import React, { useState, useEffect } from 'react'
import { useTranslation } from 'react-i18next'
import { Card, Table, Select, Space, Typography, Row, Col, Statistic, Tag, Spin, Empty, Button, Modal, Input, Radio } from 'antd'
import { message } from '../utils/feedback'
import {
  EyeOutlined, ReloadOutlined, TeamOutlined,
  FileOutlined, DownloadOutlined, RobotOutlined,
} from '@ant-design/icons'
import apiClient from '../api/client'
import * as trackingApi from '../api/tracking'
import { useAuthStore } from '../stores/authStore'
import { reportLoadError } from '../utils/loadError'
import AiReportModal from '../components/AiReportModal'
import { pollAiTaskWithProgress } from '../api/aiTask'

const { Title, Text } = Typography

interface ResourceViewItem {
  id: number
  resource_name: string
  resource_type: string
  owner: string
  total_views: number
  unique_viewers: number
  last_view_time: string
  last_view_student: string
}

const ResourceViewStatsPage: React.FC = () => {
  const { t } = useTranslation('dashboard')
  const user = useAuthStore((s) => s.user)
  const isTeacherOrAdmin = user?.role === 'admin' || user?.role === 'teacher'

  const [loading, setLoading] = useState(false)
  // 概览时间范围（原来是写死的 30 天）
  const [overviewDays, setOverviewDays] = useState(30)

  // 课程列表（用于按知识点筛选）
  const [courses, setCourses] = useState<any[]>([])
  const [selectedCourseId, setSelectedCourseId] = useState<number | undefined>()
  const [selectedKpId, setSelectedKpId] = useState<number | undefined>()

  // 统计概览
  const [overview, setOverview] = useState({ active_students: 0, total_views: 0, viewed_resources: 0 })

  // 资源浏览明细
  const [resources, setResources] = useState<ResourceViewItem[]>([])
  const [viewDetail, setViewDetail] = useState<trackingApi.ResourceViewStudent[]>([])
  const [detailModalOpen, setDetailModalOpen] = useState(false)
  const [detailTitle, setDetailTitle] = useState('')
  const [detailLoading, setDetailLoading] = useState(false)
  const [detailSummary, setDetailSummary] = useState({ total: 0, total_views: 0 })
  // 已浏览 / 未浏览 / 全部（默认只看已浏览）
  const [detailFilter, setDetailFilter] = useState<'viewed' | 'unviewed' | 'all'>('viewed')
  const [detailCounts, setDetailCounts] = useState({ viewed: 0, unviewed: 0 })
  const [detailResource, setDetailResource] = useState<{ type: string; id: number; name: string } | null>(null)
  // 资源列表的本地搜索（原先只能靠翻页找某个资源）
  const [resourceKeyword, setResourceKeyword] = useState('')

  // 知识点浏览明细
  const [kpViewData, setKpViewData] = useState<trackingApi.KpResourceView[]>([])
  const [selectedKpName, setSelectedKpName] = useState('')

  // ── AI 资源使用诊断 ──
  const [aiOpen, setAiOpen] = useState(false)
  const [aiLoading, setAiLoading] = useState(false)
  const [aiReport, setAiReport] = useState('')
  const [aiReportId, setAiReportId] = useState<number | null>(null)
  const [aiSources, setAiSources] = useState<{ name: string; count?: number }[]>([])
  const [aiEmpty, setAiEmpty] = useState('')
  const [aiScopeText, setAiScopeText] = useState('')
  const [aiParams, setAiParams] = useState({ days: 30, course_id: 0, kp_id: 0 })

  if (!isTeacherOrAdmin) {
    return (
      <Card>
        <Empty description={t('activityMonitor.restricted')} />
      </Card>
    )
  }

  // 加载概览数据
  const openAiReport = async (refresh = false) => {
    const params = {
      days: overviewDays,
      course_id: selectedCourseId || 0,
      kp_id: selectedKpId || 0,
      refresh: refresh ? 1 : 0,
    }
    setAiParams({ days: params.days, course_id: params.course_id, kp_id: params.kp_id })
    setAiOpen(true)
    setAiLoading(true)
    setAiReport('')
    setAiReportId(null)
    setAiSources([])
    setAiEmpty('')
    setAiScopeText('')
    try {
      const { data } = await apiClient.get('/api/tracking/ai/resource-usage-report', { params, timeout: 180000 })
      if (data.empty) {
        setAiEmpty(String(data.message || t('activityMonitor.resourceViews.aiReport.empty')))
        setAiScopeText(String(data.scope?.scope_text || ''))
        return
      }
      setAiScopeText(String(data.scope?.scope_text || ''))
      if (data.cached) {
        setAiReport(String(data.report || ''))
        setAiReportId(Number(data.report_id) || null)
        setAiSources(Array.isArray(data.sources) ? data.sources : [])
        return
      }
      const state = await pollAiTaskWithProgress(data.task_id, undefined, 240000)
      const result: any = state.result || {}
      if (result.error) {
        setAiEmpty(String(result.error))
        return
      }
      setAiReport(String(result.result || ''))
      setAiReportId(Number(result.report_id) || null)
      setAiSources(Array.isArray(data.sources) ? data.sources : [])
    } catch (e: any) {
      if (e?.aiTaskTimeout) message.warning(t('activityMonitor.resourceViews.aiReport.stillRunning'))
      else message.error(String(e?.response?.data?.detail || e?.message || t('activityMonitor.resourceViews.aiReport.failed')))
      setAiEmpty(t('activityMonitor.resourceViews.aiReport.failed'))
    } finally {
      setAiLoading(false)
    }
  }

  const aiExportUrl = aiReportId != null
    ? `/api/tracking/ai/resource-usage-report/export?days=${aiParams.days}`
      + `&course_id=${aiParams.course_id}&kp_id=${aiParams.kp_id}&report_id=${aiReportId}`
    : undefined

  const loadOverview = async (days = overviewDays) => {
    try {
      const data = await trackingApi.getResourceViewDashboard({
        days,
      })
      setOverview(data)
    } catch (err) { reportLoadError(err, { key: 'viewStats.overview', retry: () => { void loadOverview(days) } }) }
  }

  useEffect(() => {
    loadOverview()
  }, [])

  // 加载课程列表
  useEffect(() => {
    apiClient.get('/api/curriculum/courses')
      .then(({ data }) => {
        if (data.courses) setCourses(data.courses)
      })
      .catch((err) => { reportLoadError(err, { key: 'viewStats.courses' }) })
  }, [])

  // 加载所有共享资源的浏览统计（服务端一次聚合查询；共享给自己的资源不参与统计）
  const loadResourceStats = async () => {
    setLoading(true)
    try {
      const data = await trackingApi.getAllResourceViewStats()
      setResources(Array.isArray(data?.resources) ? data.resources : [])
    } catch (e: unknown) {
      const err = e as { response?: { data?: { detail?: string } }; message?: string }
      message.error(err?.response?.data?.detail || err?.message || t('activityMonitor.resourceViews.loadFailed'))
    } finally {
      setLoading(false)
    }
  }

  useEffect(() => {
    loadResourceStats()
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  // 查看某个资源的学生明细
  const handleViewDetail = async (
    resourceType: string, resourceId: number, name: string,
    filter: 'viewed' | 'unviewed' | 'all' = detailFilter,
  ) => {
    setDetailTitle(name)
    setDetailResource({ type: resourceType, id: resourceId, name })
    setDetailFilter(filter)
    setDetailModalOpen(true)
    setDetailLoading(true)
    setViewDetail([])
    setDetailSummary({ total: 0, total_views: 0 })
    try {
      const data = await trackingApi.getResourceViewStudents(resourceType, resourceId, filter)
      setViewDetail(data.students)
      setDetailSummary({ total: data.total, total_views: data.total_views ?? 0 })
      setDetailCounts({
        viewed: data.viewed_count ?? 0,
        unviewed: data.unviewed_count ?? 0,
      })
    } catch (err: any) {
      // 旧写法静默吞掉错误，界面只会显示"暂无记录"，看不出是没数据还是没权限
      message.error(err?.response?.data?.detail || t('activityMonitor.loadStatusFailed'))
    } finally {
      setDetailLoading(false)
    }
  }

  // 查看知识点的浏览统计
  const handleKpSelect = async (kpId: number, kpName: string) => {
    setSelectedKpId(kpId)
    setSelectedKpName(kpName)
    if (!kpId) {
      setKpViewData([])
      return
    }
    try {
      const data = await trackingApi.getKpViewStats(kpId)
      setKpViewData(data.resources)
    } catch {
      setKpViewData([])
    }
  }

  const columns = [
    {
      title: t('activityMonitor.resourceViews.columns.resourceName'),
      dataIndex: 'resource_name',
      key: 'resource_name',
      ellipsis: true,
    },
    {
      title: t('activityMonitor.resourceViews.columns.type'),
      dataIndex: 'resource_type',
      key: 'resource_type',
      width: 80,
      render: (type: string) => type === 'html' ? <Tag icon={<FileOutlined />} color="blue">HTML</Tag> : <Tag icon={<DownloadOutlined />} color="green">{t('activityMonitor.resourceViews.fileType')}</Tag>,
    },
    {
      title: t('activityMonitor.resourceViews.columns.owner'),
      dataIndex: 'owner',
      key: 'owner',
      width: 100,
      ellipsis: true,
      render: (v: string) => v ? <Tag color="default">{v}</Tag> : '-',
    },
    {
      title: t('activityMonitor.resourceViews.columns.views'),
      dataIndex: 'total_views',
      key: 'total_views',
      width: 100,
      sorter: (a: ResourceViewItem, b: ResourceViewItem) => a.total_views - b.total_views,
    },
    {
      title: t('activityMonitor.resourceViews.columns.viewers'),
      dataIndex: 'unique_viewers',
      key: 'unique_viewers',
      width: 100,
      sorter: (a: ResourceViewItem, b: ResourceViewItem) => a.unique_viewers - b.unique_viewers,
    },
    {
      title: t('activityMonitor.resourceViews.columns.lastView'),
      dataIndex: 'last_view_time',
      key: 'last_view_time',
      width: 180,
      render: (t: string, r: ResourceViewItem) => t ? (
        <Space size={2} orientation="vertical" style={{ gap: 0 }}>
          <Text style={{ fontSize: 12 }}>{t}</Text>
          <Text type="secondary" style={{ fontSize: 11 }}>{r.last_view_student}</Text>
        </Space>
      ) : '-',
    },
    {
      title: t('activityMonitor.resourceViews.columns.action'),
      key: 'action',
      width: 100,
      render: (_: any, r: ResourceViewItem) => (
        <a onClick={() => handleViewDetail(r.resource_type, r.id, r.resource_name)}>{t('activityMonitor.resourceViews.viewStudents')}</a>
      ),
    },
  ]

  const kw = resourceKeyword.trim().toLowerCase()
  const visibleResources = kw
    ? resources.filter(r => `${r.resource_name || ''} ${r.owner || ''}`.toLowerCase().includes(kw))
    : resources

  return (
    <div>
      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 16, flexWrap: 'wrap', gap: 8 }}>
        <Title level={4} style={{ margin: 0 }}>
          <EyeOutlined /> {t('activityMonitor.resourceViews.title')}
        </Title>
        {/* 概览时间范围：原来是写死的 30 天 */}
        <Space size={8} wrap>
          <Radio.Group value={overviewDays} optionType="button" size="small"
            onChange={(e) => { const d = Number(e.target.value); setOverviewDays(d); void loadOverview(d) }}>
            <Radio.Button value={7}>{t('activityMonitor.resourceViews.days7')}</Radio.Button>
            <Radio.Button value={30}>{t('activityMonitor.resourceViews.days30')}</Radio.Button>
          </Radio.Group>
          <Button icon={<RobotOutlined />} onClick={() => openAiReport(false)}>
            {t('activityMonitor.resourceViews.aiReport.btn')}
          </Button>
        </Space>
      </div>

      {/* 概览卡片 */}
      <Row gutter={[16, 12]} style={{ marginBottom: 16 }}>
        <Col xs={24} sm={8}>
          <Card size="small">
            <Statistic title={t('activityMonitor.resourceViews.activeStudents')} value={overview.active_students} prefix={<TeamOutlined />} suffix={t('activityMonitor.stats.personSuffix')} />
          </Card>
        </Col>
        <Col xs={24} sm={8}>
          <Card size="small">
            <Statistic title={t('activityMonitor.resourceViews.totalViews')} value={overview.total_views} prefix={<EyeOutlined />} suffix={t('activityMonitor.resourceViews.viewSuffix')} />
          </Card>
        </Col>
        <Col xs={24} sm={8}>
          <Card size="small">
            <Statistic title={t('activityMonitor.resourceViews.viewedResources')} value={overview.viewed_resources} prefix={<FileOutlined />} suffix={t('activityMonitor.resourceViews.resourceSuffix')} />
          </Card>
        </Col>
      </Row>

      {/* 按知识点查看 */}
      <Card size="small" title={t('activityMonitor.resourceViews.byKnowledgePoint')} style={{ marginBottom: 16 }}>
        <Space orientation="vertical" style={{ width: '100%' }} size={12}>
          <Space>
            <Select
              value={selectedCourseId}
              onChange={v => { setSelectedCourseId(v); setSelectedKpId(undefined); setKpViewData([]) }}
              style={{ width: 250 }}
              placeholder={t('activityMonitor.resourceViews.selectCourse')}
              allowClear
              showSearch
              optionFilterProp="label"
            >
              {courses.map(c => (
                <Select.Option key={c.id} value={c.id} label={c.name}>{c.name}</Select.Option>
              ))}
            </Select>
            <KpSelect
              courseId={selectedCourseId}
              value={selectedKpId}
              onChange={handleKpSelect}
            />
            {selectedKpId && (
              <Button icon={<ReloadOutlined />} size="small" onClick={() => handleKpSelect(selectedKpId, selectedKpName)}>
                {t('activityMonitor.refresh')}
              </Button>
            )}
          </Space>
          {!selectedCourseId ? (
            <Text type="secondary">{t('activityMonitor.resourceViews.selectCourseFirst')}</Text>
          ) : !selectedKpId ? (
            <Text type="secondary">{t('activityMonitor.resourceViews.selectKpHint')}</Text>
          ) : (
            <div>
              <Text strong>{selectedKpName}</Text>
              {kpViewData.length === 0 ? (
                <Text type="secondary" style={{ marginLeft: 12 }}>{t('activityMonitor.resourceViews.noKpResources')}</Text>
              ) : (
                <Table
                  dataSource={kpViewData}
                  rowKey="binding_id"
                  size="small"
                  pagination={false}
                  columns={[
                    { title: t('activityMonitor.resourceViews.columns.resourceName'), dataIndex: 'resource_name', ellipsis: true },
                    {
                      title: t('activityMonitor.resourceViews.columns.type'), dataIndex: 'resource_type', width: 80,
                      render: (type: string) => type === 'html' ? <Tag color="blue">HTML</Tag> : <Tag color="green">{t('activityMonitor.resourceViews.fileType')}</Tag>,
                    },
                    { title: t('activityMonitor.resourceViews.columns.views'), dataIndex: 'total_views', width: 90 },
                    { title: t('activityMonitor.resourceViews.columns.viewers'), dataIndex: 'unique_viewers', width: 90 },
                    {
                      title: t('activityMonitor.resourceViews.columns.lastView'), dataIndex: 'last_view', width: 160,
                      render: (v: any) => v ? `${v.viewed_at} ${v.student_username}` : '-',
                    },
                  ]}
                />
              )}
            </div>
          )}
        </Space>
      </Card>

      {/* 资源浏览明细 */}
      <Card
        size="small"
        title={t('activityMonitor.resourceViews.sharedResources')}
        extra={
          <Space>
            <Input allowClear size="small" style={{ width: 220 }}
              placeholder={t('activityMonitor.resourceViews.searchPh')}
              value={resourceKeyword}
              onChange={(e) => setResourceKeyword(e.target.value)} />
            <Button size="small" icon={<ReloadOutlined />} onClick={loadResourceStats} loading={loading}>{t('activityMonitor.refresh')}</Button>
          </Space>
        }
      >
        {loading ? (
          <div style={{ textAlign: 'center', padding: '40px 0' }}><Spin /></div>
        ) : visibleResources.length === 0 ? (
          <Empty description={t('activityMonitor.resourceViews.empty')} />
        ) : (
          <Table
            dataSource={visibleResources}
            rowKey="id"
            size="small"
            columns={columns}
            pagination={{ pageSize: 20, showSizeChanger: true, showTotal: (total) => t('activityMonitor.resourceViews.pagination', { count: total }) }}
          />
        )}
      </Card>

      {/* 学生明细：宽弹窗（原来铺在页面最底部，点完还得往下滚） */}
      <Modal
        mask={{ closable: false }}
        open={detailModalOpen}
        onCancel={() => setDetailModalOpen(false)}
        footer={<Button onClick={() => setDetailModalOpen(false)}>{t('activityMonitor.close')}</Button>}
        width="min(980px, 94vw)"
        styles={{ body: { maxHeight: '70vh', overflowY: 'auto' } }}
        title={t('activityMonitor.resourceViews.detailTitle', { name: detailTitle })}
      >
        {detailLoading ? (
          <div style={{ textAlign: 'center', padding: '32px 0' }}><Spin /></div>
        ) : (
          <>
            <Space size={16} wrap style={{ marginBottom: 12 }}>
              <Text type="secondary">
                {t('activityMonitor.resourceViews.detailSummary', {
                  students: detailSummary.total, views: detailSummary.total_views,
                })}
              </Text>
              {/* 已浏览 / 未浏览 / 全部：一眼看出"谁还没看" */}
              <Radio.Group size="small" optionType="button" value={detailFilter}
                onChange={(e) => {
                  const f = e.target.value as 'viewed' | 'unviewed' | 'all'
                  if (detailResource) void handleViewDetail(detailResource.type, detailResource.id, detailResource.name, f)
                }}>
                <Radio.Button value="viewed">{t('activityMonitor.resourceViews.filterViewed')} {detailCounts.viewed}</Radio.Button>
                <Radio.Button value="unviewed">{t('activityMonitor.resourceViews.filterUnviewed')} {detailCounts.unviewed}</Radio.Button>
                <Radio.Button value="all">{t('activityMonitor.resourceViews.filterAll')}</Radio.Button>
              </Radio.Group>
            </Space>
            {viewDetail.length === 0 ? (
              <Empty description={detailFilter === 'unviewed'
                ? t('activityMonitor.resourceViews.allViewed')
                : t('activityMonitor.resourceViews.noRecords')} />
            ) : (
              <Table
                dataSource={viewDetail}
                rowKey="student_username"
                size="small"
                pagination={{
                  pageSize: 10, showSizeChanger: true, pageSizeOptions: ['10', '20', '50'],
                  showTotal: (total) => t('activityMonitor.pagination.totalStudents', { count: total }),
                }}
                columns={[
                  { title: t('activityMonitor.resourceViews.columns.student'), dataIndex: 'student_name', width: 120 },
                  { title: t('activityMonitor.resourceViews.columns.username'), dataIndex: 'student_username', width: 120 },
                  { title: t('activityMonitor.columns.grade'), dataIndex: 'student_grade', width: 90, render: (v: string) => v || '-' },
                  { title: t('activityMonitor.columns.class'), dataIndex: 'student_class_name', width: 110, render: (v: string) => v || '-' },
                  ...(detailFilter === 'all' ? [{
                    title: t('activityMonitor.resourceViews.statusCol'), key: 'viewed', width: 96,
                    render: (_: any, r: any) => r.viewed
                      ? <Tag color="green">{t('activityMonitor.resourceViews.filterViewed')}</Tag>
                      : <Tag>{t('activityMonitor.resourceViews.filterUnviewed')}</Tag>,
                  }] : []),
                  { title: t('activityMonitor.resourceViews.columns.viewCount'), dataIndex: 'view_count', width: 90,
                    render: (v: number) => (v ? v : '-') },
                  { title: t('activityMonitor.resourceViews.columns.lastView'), dataIndex: 'last_viewed', width: 180,
                    render: (v: string) => v || '-' },
                ]}
              />
            )}
          </>
        )}
      </Modal>

      <AiReportModal
        open={aiOpen}
        onClose={() => setAiOpen(false)}
        title={t('activityMonitor.resourceViews.aiReport.title', { scope: aiScopeText || t('activityMonitor.resourceViews.aiReport.defaultScope') })}
        subtitle={t('activityMonitor.resourceViews.aiReport.period', { days: aiParams.days })}
        loading={aiLoading}
        loadingText={t('activityMonitor.resourceViews.aiReport.generating')}
        emptyText={aiEmpty || t('activityMonitor.resourceViews.aiReport.empty')}
        content={aiReport}
        sources={aiSources}
        exportUrl={aiExportUrl}
        exportFilename={`资源使用诊断_${aiParams.days}天.docx`}
        onRegenerate={() => openAiReport(true)}
      />
    </div>
  )
}

/** 知识点下拉选择器（按课程过滤） */
const KpSelect: React.FC<{
  courseId?: number
  value?: number
  onChange: (kpId: number, kpName: string) => void
}> = ({ courseId, value, onChange }) => {
  const { t } = useTranslation('dashboard')
  const [kpList, setKpList] = useState<{ id: number; name: string; chapter_path: string }[]>([])
  const [loading, setLoading] = useState(false)

  useEffect(() => {
    if (!courseId) { setKpList([]); return }
    setLoading(true)
    apiClient.get(`/api/curriculum/courses/${courseId}`)
      .then(({ data }) => {
        const items: { id: number; name: string; chapter_path: string }[] = []
        const extractKp = (chapters: any[], parentPath = '') => {
          for (const ch of chapters) {
            const path = parentPath ? `${parentPath} > ${ch.name}` : ch.name
            if (ch.knowledge_points) {
              for (const kp of ch.knowledge_points) {
                items.push({ id: kp.id, name: kp.name, chapter_path: path })
              }
            }
            if (ch.children) extractKp(ch.children, path)
          }
        }
        extractKp(data.chapters || [])
        setKpList(items)
      })
      .catch(() => {})
      .finally(() => setLoading(false))
  }, [courseId])

  return (
    <Select
      value={value}
      onChange={v => {
        const kp = kpList.find(k => k.id === v)
        onChange(v, kp ? `${kp.chapter_path} > ${kp.name}` : '')
      }}
      style={{ width: 300 }}
      placeholder={t('activityMonitor.resourceViews.selectKp')}
      allowClear
      showSearch
      optionFilterProp="label"
      loading={loading}
      notFoundContent={loading ? <Spin size="small" /> : courseId ? t('activityMonitor.resourceViews.noKpForCourse') : t('activityMonitor.resourceViews.selectCourseFirstHint')}
    >
      {kpList.map(kp => (
        <Select.Option key={kp.id} value={kp.id} label={`${kp.chapter_path} > ${kp.name}`}>
          <span style={{ fontSize: 12 }}>{kp.chapter_path} &gt; </span>
          <span>{kp.name}</span>
        </Select.Option>
      ))}
    </Select>
  )
}

export default ResourceViewStatsPage
