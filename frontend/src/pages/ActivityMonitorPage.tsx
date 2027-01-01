import React, { useState, useEffect } from 'react';
import { useTranslation } from 'react-i18next';
import { Card, Table, Select, Input, Tag, Space, Typography, Row, Col, Statistic, Button, Radio, Empty, Spin, Tabs, Tooltip, Pagination, Modal } from 'antd'
import { message } from '../utils/feedback';
import {
  ReloadOutlined, FileTextOutlined,
  CheckCircleOutlined, CloseCircleOutlined, BarChartOutlined,
  ExperimentOutlined, ThunderboltOutlined,
  CheckSquareOutlined, QuestionCircleOutlined, CodeOutlined,
  TeamOutlined, HighlightOutlined, BookOutlined, EyeOutlined, RiseOutlined, CompassOutlined, RobotOutlined,
} from '@ant-design/icons';
import type { ColumnsType } from 'antd/es/table';
import * as activityMonitorApi from '../api/activityMonitor';
import UsageStatsPanel from '../components/explore/UsageStatsPanel'
import type {
  ActivityItem, StudentStatus, ActivityStatusDetail,
} from '../api/activityMonitor';
import { useAuthStore } from '../stores/authStore';
import ResourceViewStatsPage from './ResourceViewStatsPage';
import ResetActivityButton from '../components/ResetActivityButton';
import { reportLoadError } from '../utils/loadError'
import ScopeTag from '../components/ScopeTag'
import { RowList } from '../components/RowList'
import AiReportModal from '../components/AiReportModal'
import apiClient from '../api/client'
import { pollAiTaskWithProgress } from '../api/aiTask'

const { Title, Text } = Typography;

const getActivityTypeOptions = (t: (key: string) => string) => [
  { value: 'all', label: t('activityMonitor.activityType.all') },
  { value: 'exam', label: t('activityMonitor.activityType.exam') },
  { value: 'practice', label: t('activityMonitor.activityType.practice') },
  { value: 'quick_quiz', label: t('activityMonitor.activityType.quickQuiz') },
  { value: 'task', label: t('activityMonitor.activityType.task') },
  { value: 'quiz', label: t('activityMonitor.activityType.quiz') },
  { value: 'code', label: t('activityMonitor.activityType.code') },
  { value: 'discussion', label: t('activityMonitor.activityType.discussion') },
  { value: 'poll', label: t('activityMonitor.activityType.poll') },
  { value: 'course', label: t('activityMonitor.activityType.course') },
  { value: 'class_ladder', label: t('activityMonitor.activityType.classLadder') },
];

const ACTIVITY_TYPE_ICONS: Record<string, React.ReactNode> = {
  exam: <FileTextOutlined />,
  practice: <ExperimentOutlined />,
  quick_quiz: <ThunderboltOutlined />,
  task: <CheckSquareOutlined />,
  quiz: <QuestionCircleOutlined />,
  code: <CodeOutlined />,
  discussion: <TeamOutlined />,
  poll: <HighlightOutlined />,
  course: <BookOutlined />,
  class_ladder: <RiseOutlined />,
};

const ACTIVITY_TYPE_COLORS: Record<string, string> = {
  exam: 'blue',
  practice: 'green',
  quick_quiz: 'purple',
  task: 'cyan',
  quiz: 'orange',
  code: 'red',
  discussion: 'geekblue',
  poll: 'gold',
  course: 'lime',
  class_ladder: 'volcano',
};

const getStatusLabels = (t: (key: string) => string): Record<string, string> => ({
  draft: t('activityMonitor.status.draft'),
  published: t('activityMonitor.status.published'),
  ended: t('activityMonitor.status.ended'),
  active: t('activityMonitor.status.active'),
  available: t('activityMonitor.status.available'),
  inactive: t('activityMonitor.status.inactive'),
  waiting: t('activityMonitor.status.waiting'),
  playing: t('activityMonitor.status.playing'),
  finished: t('activityMonitor.status.finished'),
  pending: t('activityMonitor.status.pending'),
});

const STATUS_COLORS: Record<string, string> = {
  draft: 'default',
  published: 'green',
  ended: 'red',
  active: 'processing',
  available: 'green',
  inactive: 'default',
  waiting: 'orange',
  playing: 'green',
  finished: 'red',
  pending: 'orange',
};

const ActivityMonitorPage: React.FC = () => {
  const user = useAuthStore((s) => s.user);
  const { t } = useTranslation('dashboard');
  const isTeacherOrAdmin = user?.role === 'admin' || user?.role === 'teacher';

  // 关怀提醒的通知把管理员带到 ?tab=explore-usage：直接落到探索画布那一栏，
  // 否则点进来还要自己找标签页，紧急场景下多花的时间都是成本。
  const tabKey = React.useMemo(() => {
    const q = new URLSearchParams(window.location.search).get('tab') || '';
    return ['activity', 'resource-views', 'explore-usage'].includes(q) ? q : 'activity';
  }, []);

  // ── 活动列表状态 ──
  const [activities, setActivities] = useState<ActivityItem[]>([]);
  const [total, setTotal] = useState(0);
  const [loading, setLoading] = useState(false);
  const [page, setPage] = useState(1);
  const [pageSize, setPageSize] = useState(20);
  const [activityType, setActivityType] = useState<string>('all');
  const [keyword, setKeyword] = useState('');

  // ── 年级班级筛选 ──
  const [gradeClasses, setGradeClasses] = useState<{ grade_id: number; grade_name: string; classes: { class_id: number; display_name: string }[] }[]>([]);
  const [selectedGradeId, setSelectedGradeId] = useState<number | undefined>();
  const [selectedClassId, setSelectedClassId] = useState<number | undefined>();

  // ── 活动详情状态 ──
  const [selectedActivity, setSelectedActivity] = useState<ActivityItem | null>(null);
  const [statusDetail, setStatusDetail] = useState<ActivityStatusDetail | null>(null);
  const [statusLoading, setStatusLoading] = useState(false);
  const [statusFilter, setStatusFilter] = useState<'all' | 'completed' | 'incomplete'>('all');
  const [statusPage, setStatusPage] = useState(1);
  const [studentKeyword, setStudentKeyword] = useState('');
  // 弹窗内独立的年级/班级筛选（undefined=全部）：打开时以页面筛选为初值，弹窗内改动不回写页面。
  // 统计（应完成/已完成/完成率/平均分）由后端按「查看者权限 ∩ 活动对象范围 ∩ 这份筛选」重算。
  const [statusGradeId, setStatusGradeId] = useState<number | undefined>();
  const [statusClassId, setStatusClassId] = useState<number | undefined>();

  // ── AI 督导简报 ──
  const [aiOpen, setAiOpen] = useState(false);
  const [aiLoading, setAiLoading] = useState(false);
  const [aiReport, setAiReport] = useState('');
  const [aiReportId, setAiReportId] = useState<number | null>(null);
  const [aiSources, setAiSources] = useState<{ name: string; count?: number }[]>([]);
  const [aiEmpty, setAiEmpty] = useState('');
  const [aiScopeText, setAiScopeText] = useState('');
  const [aiParams, setAiParams] = useState({ grade_id: 0, class_id: 0, activity_type: 'all', keyword: '', days: 30 });

  // ── 加载年级班级 ──
  useEffect(() => {
    if (!isTeacherOrAdmin) return;
    activityMonitorApi.getTeacherGradesClasses().then((res) => {
      setGradeClasses(res.grades);
    }).catch((err) => { reportLoadError(err, { key: 'activityMonitor.grades' }) });
  }, [isTeacherOrAdmin]);

  // ── 刷新计数器（用于触发重新加载）──
  const [refreshKey, setRefreshKey] = useState(0);
  const handleRefresh = () => setRefreshKey((k) => k + 1);

  const openAiReport = async (refresh = false) => {
    const params = {
      grade_id: selectedGradeId || 0,
      class_id: selectedClassId || 0,
      activity_type: activityType || 'all',
      keyword: keyword || '',
      days: 30,
      refresh: refresh ? 1 : 0,
    };
    setAiParams({ grade_id: params.grade_id, class_id: params.class_id, activity_type: params.activity_type, keyword: params.keyword, days: params.days });
    setAiOpen(true);
    setAiLoading(true);
    setAiReport('');
    setAiReportId(null);
    setAiSources([]);
    setAiEmpty('');
    setAiScopeText('');
    try {
      const { data } = await apiClient.get('/api/activity-monitor/ai/supervision-report', { params, timeout: 180000 });
      if (data.empty) {
        setAiEmpty(String(data.message || t('activityMonitor.aiReport.empty')));
        setAiScopeText(String(data.scope?.scope_text || ''));
        return;
      }
      setAiScopeText(String(data.scope?.scope_text || ''));
      if (data.cached) {
        setAiReport(String(data.report || ''));
        setAiReportId(Number(data.report_id) || null);
        setAiSources(Array.isArray(data.sources) ? data.sources : []);
        return;
      }
      const state = await pollAiTaskWithProgress(data.task_id, undefined, 240000);
      const result: any = state.result || {};
      if (result.error) {
        setAiEmpty(String(result.error));
        return;
      }
      setAiReport(String(result.result || ''));
      setAiReportId(Number(result.report_id) || null);
      setAiSources(Array.isArray(data.sources) ? data.sources : []);
    } catch (e: any) {
      if (e?.aiTaskTimeout) message.warning(t('activityMonitor.aiReport.stillRunning'));
      else message.error(String(e?.response?.data?.detail || e?.message || t('activityMonitor.aiReport.failed')));
      setAiEmpty(t('activityMonitor.aiReport.failed'));
    } finally {
      setAiLoading(false);
    }
  };

  const aiExportUrl = aiReportId != null
    ? `/api/activity-monitor/ai/supervision-report/export?grade_id=${aiParams.grade_id}`
      + `&class_id=${aiParams.class_id}&activity_type=${encodeURIComponent(aiParams.activity_type)}`
      + `&keyword=${encodeURIComponent(aiParams.keyword)}&days=${aiParams.days}&report_id=${aiReportId}`
    : undefined;

  // ── 加载活动列表 ──
  useEffect(() => {
    let cancelled = false;
    (async () => {
      setLoading(true);
      try {
        const res = await activityMonitorApi.listActivities({
          activity_type: activityType as any,
          keyword: keyword || undefined,
          page,
          page_size: pageSize,
          // 选了班级就让列表也按这个班统计（显示 已完成 X/Y）；没选则只显示"已提交 N"
          grade_id: selectedGradeId,
          class_id: selectedClassId,
        });
        if (!cancelled) {
          setActivities(res.activities);
          setTotal(res.total);
        }
      } catch (err: any) {
        if (!cancelled) {
          // 加载失败时静默返回空列表
          setActivities([]);
          setTotal(0);
        }
      } finally {
        if (!cancelled) setLoading(false);
      }
    })();
    return () => { cancelled = true; };
  }, [activityType, keyword, page, pageSize, refreshKey, selectedGradeId, selectedClassId]);

  // ── 加载活动完成数据 ──
  // 只选年级、或什么都不选（= 本人任教范围内全部班级）也能看：
  // 后端 get_students_in_scope 本来就支持"不传班级"（教师=本人任教范围，管理员=全校）。
  const loadStatusData = async (
    activity: ActivityItem,
    gradeId?: number,
    classId?: number,
    filter: 'all' | 'completed' | 'incomplete' = 'all',
    p: number = 1,
    kw?: string
  ) => {
    setStatusLoading(true);
    try {
      const res = await activityMonitorApi.getActivityStatus(
        activity.activity_type as any,
        activity.id,
        { grade_id: gradeId, class_id: classId, status_filter: filter, student_kw: (kw ?? studentKeyword) || undefined, page: p, page_size: 20 }
      );
      setStatusDetail(res);
      setStatusPage(p);
    } catch (err: any) {
      // detail 已被 client.ts 的拦截器归一成字符串；这里再 String() 一道，杜绝把对象交给 React 渲染
      message.error(String(err?.response?.data?.detail || t('activityMonitor.loadStatusFailed')));
    } finally {
      setStatusLoading(false);
    }
  };

  // ── 选择活动：弹窗筛选以页面筛选为初值（都不选 = 全部年级/全部班级）；
  //    状态、页码、学生关键字一起归零，不带上一个活动的残留 ──
  const handleViewStatus = (activity: ActivityItem) => {
    setSelectedActivity(activity);
    setStatusDetail(null);
    setStatusPage(1);
    setStatusFilter('all');
    setStudentKeyword('');
    setStatusGradeId(selectedGradeId);
    setStatusClassId(selectedClassId);
    loadStatusData(activity, selectedGradeId, selectedClassId, 'all', 1, '');
  };

  // ── 页面级：切换年级（只影响背后的列表；弹窗内的年级/班级另有一套）──
  const handleGradeChange = (gradeId: number | undefined) => {
    setSelectedGradeId(gradeId);
    setSelectedClassId(undefined);
    setPage(1);          // 换范围后列表的完成口径也变了，回到第 1 页
  };

  // ── 页面级：切换班级 ──
  const handleClassChange = (classId: number | undefined) => {
    setSelectedClassId(classId);
    setPage(1);
  };

  // ── 弹窗内：切换年级/班级（只刷新弹窗的统计与名单，不动背后列表）──
  const reloadStatusScope = (gradeId: number | undefined, classId: number | undefined) => {
    if (!selectedActivity) return;
    setStatusGradeId(gradeId);
    setStatusClassId(classId);
    setStatusPage(1);
    loadStatusData(selectedActivity, gradeId, classId, statusFilter, 1, studentKeyword);
  };
  const handleStatusGradeChange = (gradeId: number | undefined) => {
    reloadStatusScope(gradeId, undefined);     // 换年级必清班级：班级选项跟着年级走
  };
  const handleStatusClassChange = (classId: number | undefined) => {
    reloadStatusScope(statusGradeId, classId);
  };

  // ── 切换状态筛选 ──
  const handleStatusFilterChange = async (newFilter: 'all' | 'completed' | 'incomplete') => {
    if (!selectedActivity) return;
    setStatusFilter(newFilter);
    setStatusPage(1);
    loadStatusData(selectedActivity, statusGradeId, statusClassId, newFilter, 1);
  };

  const closeStatus = () => { setSelectedActivity(null); setStatusDetail(null); };

  // ── 活动列表列定义 ──

  // ── 学生状态列定义 ──
  const studentColumns: ColumnsType<StudentStatus> = [
    {
      title: t('activityMonitor.columns.index'),
      key: 'index',
      width: 60,
      render: (_: any, __: any, index: number) =>
        (statusPage - 1) * 20 + index + 1,
    },
    {
      title: t('activityMonitor.columns.name'),
      dataIndex: 'name',
      key: 'name',
      width: 120,
    },
    {
      title: t('activityMonitor.columns.gradeClass'),
      key: 'grade_class',
      width: 120,
      render: (_: any, record: StudentStatus) =>
        <ScopeTag variant="text" grade={record.grade} classes={String(record.class_name ?? '')} />,
    },
    {
      title: t('activityMonitor.columns.completionStatus'),
      dataIndex: 'status',
      key: 'status',
      width: 100,
      render: (status: string) =>
        status === 'completed' ? (
          <Tag icon={<CheckCircleOutlined />} color="success">{t('activityMonitor.completed')}</Tag>
        ) : (
          <Tag icon={<CloseCircleOutlined />} color="error">{t('activityMonitor.incomplete')}</Tag>
        ),
    },
    {
      title: t('activityMonitor.columns.score'),
      dataIndex: 'score',
      key: 'score',
      width: 120,
      render: (score: number, record: StudentStatus) => {
        if (record.status !== 'completed') return <Text type="secondary">-</Text>
        // 主观题还在后台批改：分数未定，不能拿半个分当最终成绩（与随堂测验页一致）
        if (record.pending_ai) return <Tag color="processing">{t('activityMonitor.grading')}</Tag>
        // 讨论/投票这类本来就没有分数：显示 "0 / 0" 只会让人以为考了 0 分
        if (!record.total_score) return <Text type="secondary">-</Text>
        // 及格线用后端下发的真实 pass_score（随堂测验 = 满分 × 60%），回退才用 60
        const pass = statusDetail?.activity?.pass_score || record.total_score * 0.6
        return (
          <Text strong title={record.percentage != null ? `${record.percentage}%` : undefined}
                style={{ color: score >= pass ? '#52c41a' : '#f5222d' }}>
            {score} / {record.total_score}
          </Text>
        )
      },
    },
    {
      title: t('activityMonitor.columns.submittedAt'),
      dataIndex: 'submitted_at',
      key: 'submitted_at',
      width: 150,
      render: (v: string) => v || '-',
    },
  ];

  const gradeOptions = gradeClasses.map(g => ({
    value: g.grade_id,
    label: g.grade_name,
  }));

  const classOptions = selectedGradeId
    ? (gradeClasses.find(g => g.grade_id === selectedGradeId)?.classes || []).map(c => ({
        value: c.class_id,
        label: c.display_name,
      }))
    : [];

  // 弹窗内的班级选项：跟弹窗自己选的年级级联（与页面筛选同款：没选年级不能选班）
  const statusClassOptions = statusGradeId
    ? (gradeClasses.find(g => g.grade_id === statusGradeId)?.classes || []).map(c => ({
        value: c.class_id,
        label: c.display_name,
      }))
    : [];

  // 完成情况当前的统计范围：弹窗筛选（班级 → 年级）→ 活动自己的对象范围 → 兜底。
  // "应完成人数"按 活动范围 ∩ 查看者权限 ∩ 弹窗筛选 计算，所以标签也要跟着筛选走。
  const scopeGradeName = gradeClasses.find(g => g.grade_id === statusGradeId)?.grade_name || '';
  const scopeClassName = statusClassOptions.find(c => c.value === statusClassId)?.label || '';
  const actScope = statusDetail?.activity;
  const actScopeText = actScope
    ? (actScope.target_scope === 'individual'
        ? t('activityMonitor.scopeIndividuals', {
            count: String(actScope.target_users || '').split(/[,，]/).filter(Boolean).length,
          })
        : actScope.target_scope === 'class'
        ? [actScope.target_grade, actScope.target_class].filter(Boolean).join(' ')
        : actScope.target_scope === 'grade'
        ? (actScope.target_grade || '')
        : actScope.target_scope === 'all'
        ? t('activityMonitor.scopeAllSchool')
        : t('activityMonitor.scopeTeacherClasses'))
    : '';
  const scopeText = scopeClassName || scopeGradeName || actScopeText
    || (user?.role === 'admin'
      ? t('activityMonitor.scopeAllSchool')
      : t('activityMonitor.scopeAllClasses'));

  if (!isTeacherOrAdmin) {
    return (
      <Card>
        <Empty description={t('activityMonitor.restricted')} />
      </Card>
    );
  }

  return (
    <Card style={{ borderRadius: 8 }}>
      <Tabs defaultActiveKey={tabKey} items={[
        {
          key: 'activity',
          label: <span><BarChartOutlined />{t('activityMonitor.tabActivity')}</span>,
          children: (<>
      <Title level={4} style={{ marginBottom: 16 }}>
        <BarChartOutlined /> {t('activityMonitor.title')}
      </Title>

      {/* ── 顶部筛选栏 ── */}
      <Card size="small" style={{ marginBottom: 16 }}>
        <Row gutter={[16, 12]} align="middle">
          <Col>
            <Text strong>{t('activityMonitor.filters.activityType')}</Text>
            <Select
              value={activityType}
              onChange={(v) => { setActivityType(v); setPage(1); }}
              style={{ width: 140 }}
              options={getActivityTypeOptions(t)}
            />
          </Col>
          <Col>
            <Text strong>{t('activityMonitor.filters.grade')}</Text>
            <Select
              allowClear
              placeholder={t('activityMonitor.filters.selectGrade')}
              value={selectedGradeId}
              onChange={handleGradeChange}
              style={{ width: 120 }}
              options={gradeOptions}
            />
          </Col>
          <Col>
            <Text strong>{t('activityMonitor.filters.class')}</Text>
            <Select
              allowClear
              placeholder={t('activityMonitor.filters.selectClass')}
              value={selectedClassId}
              onChange={handleClassChange}
              style={{ width: 120 }}
              options={classOptions}
              disabled={!selectedGradeId}
            />
          </Col>
          <Col flex="auto">
            <Input.Search
              placeholder={t('activityMonitor.filters.searchActivity')}
              value={keyword}
              onChange={(e) => setKeyword(e.target.value)}
              onSearch={() => { setPage(1); handleRefresh(); }}
              style={{ maxWidth: 250 }}
              enterButton
            />
          </Col>
          <Col>
            <Button icon={<ReloadOutlined />} onClick={handleRefresh}>{t('activityMonitor.refresh')}</Button>
          </Col>
          <Col>
            <Button type="primary" ghost icon={<RobotOutlined />} onClick={() => openAiReport(false)}>
              {t('activityMonitor.aiReport.btn')}
            </Button>
          </Col>
        </Row>
      </Card>

      {/* ── 活动列表 ── */}
      <Card title={t('activityMonitor.activityList')} size="small" style={{ marginBottom: 16 }}>
        {loading ? (
          <Spin style={{ display: 'block', margin: '32px auto' }} />
        ) : activities.length === 0 ? (
          <Empty />
        ) : (
          <>
            {/* 卡片列表：与同步练习/随堂测验/快速投票同款，列宽不再需要博弈 */}
            <RowList
              items={activities}
              split={false}
              renderItem={(record: ActivityItem) => (
                <Card size="small" style={{ marginBottom: 8 }}>
                  <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'flex-start', gap: 12 }}>
                    <div style={{ flex: 1, minWidth: 0 }}>
                      <Space size={6} wrap>
                        {ACTIVITY_TYPE_ICONS[record.activity_type] || <FileTextOutlined />}
                        <Text strong>{record.title}</Text>
                        <Tag color={ACTIVITY_TYPE_COLORS[record.activity_type]}>
                          {getActivityTypeOptions(t).find(o => o.value === record.activity_type)?.label}
                        </Tag>
                      </Space>
                      <div style={{ marginTop: 4 }}>
                        <Tag>{record.subject || '-'}</Tag>
                        <ScopeTag scope={record.target_scope} grade={record.target_grade}
                          classes={record.target_class} users={record.target_users} />
                        <Tag color="blue">{record.creator_username || '-'}</Tag>
                        <Tag color={STATUS_COLORS[record.status] || 'default'}>
                          {getStatusLabels(t)[record.status] || record.status}
                        </Tag>
                        <Text type="secondary" style={{ fontSize: 12 }}>
                          {/* 选了班级才给分母（与「完成情况」同一个后端函数算出来），
                              没选班级只显示"已提交 N"，不造一个看不出真假的完成率 */}
                          {record.student_count
                            ? <>
                                {t('activityMonitor.completed')} {record.submitted_count ?? 0}/{record.student_count}
                                {typeof record.completion_rate === 'number' ? `（${record.completion_rate}%）` : ''}
                                {' · '}{t('activityMonitor.incomplete')} {record.incomplete_count ?? 0}
                              </>
                            : <>{t('activityMonitor.columns.submitted')} {record.submitted_count ?? 0}</>}
                          {' · '}
                          {/* 课程练习显示"布置于"（绑定时间）；其它活动显示创建时间 */}
                          {record.activity_type === 'course' && t('activityMonitor.assignedAt') + ' '}
                          {record.created_at ? String(record.created_at).slice(0, 16) : '-'}
                        </Text>
                      </div>
                    </div>
                    <Space size={2} wrap={false} style={{ whiteSpace: 'nowrap' }}>
                      <Tooltip title={t('activityMonitor.viewCompletion')}>
                        <Button type="primary" size="small" icon={<BarChartOutlined />}
                          onClick={() => handleViewStatus(record)} />
                      </Tooltip>
                      {/* 课程练习没有 creator 列：只有资源属主或管理员能重置（后端同样校验，
                          这里先藏起来，避免老师点了才吃 403） */}
                      {(record.activity_type !== 'course'
                        || user?.role === 'admin'
                        || record.creator_username === user?.username) && (
                        <ResetActivityButton activityType={record.activity_type} activityId={record.id}
                          activityTitle={record.title} iconOnly onSuccess={handleRefresh} />
                      )}
                    </Space>
                  </div>
                </Card>
              )}
            />
            <div style={{ marginTop: 12, textAlign: 'center' }}>
              <Pagination current={page} pageSize={pageSize} total={total} showSizeChanger
                showTotal={(total: number) => t('activityMonitor.pagination.totalActivities', { count: total })}
                onChange={(p2, ps) => { setPage(p2); setPageSize(ps) }} />
            </div>
          </>
        )}
      </Card>

      {/* ── 活动完成详情：弹窗展示（原来排在整张列表下面，点完还得往下滚） ── */}
      {selectedActivity && (
        <Modal
          mask={{ closable: false }}
          open={!!selectedActivity}
          onCancel={closeStatus}
          footer={<Button onClick={closeStatus}>{t('activityMonitor.close')}</Button>}
          width="min(980px, 94vw)"
          styles={{ body: { maxHeight: '70vh', overflowY: 'auto', paddingTop: 8 } }}
          title={
            <Space>
              <span>{t('activityMonitor.completionDetail')}{selectedActivity.title}</span>
              <Tag color={ACTIVITY_TYPE_COLORS[selectedActivity.activity_type]}>
                {getActivityTypeOptions(t).find(o => o.value === selectedActivity.activity_type)?.label}
              </Tag>
              {/* 范围说清楚：不选年级/班级时统计的是"全部班级"，别让人误以为是某个班 */}
              <Tag>{t('activityMonitor.scopeLabel')}：{scopeText}</Tag>
            </Space>
          }
        >
          {statusLoading ? (
            /* ── 加载中 ── */
            <div style={{ textAlign: 'center', padding: '40px 0' }}>
              <Spin />
              <div style={{ marginTop: 8, color: 'var(--text-tertiary)' }}>{t('activityMonitor.loading')}</div>
            </div>
          ) : statusDetail ? (
            /* ── 有数据时 ── */
            <>
              {/* 统计概览：窄屏两列，宽屏五列一行（弹窗里不再挤成一条） */}
              <Row gutter={[24, 12]} style={{ marginBottom: 16 }}>
                <Col xs={12} sm={8} md={4}>
                  <Statistic title={t('activityMonitor.stats.totalStudents')} value={statusDetail.statistics.total_students} suffix={t('activityMonitor.stats.personSuffix')} />
                </Col>
                <Col xs={12} sm={8} md={4}>
                  <Statistic title={t('activityMonitor.stats.completed')} value={statusDetail.statistics.completed_count} suffix={t('activityMonitor.stats.personSuffix')} styles={{ content: { color: '#52c41a' } }} />
                </Col>
                <Col xs={12} sm={8} md={4}>
                  <Statistic title={t('activityMonitor.stats.incomplete')} value={statusDetail.statistics.incomplete_count} suffix={t('activityMonitor.stats.personSuffix')} styles={{ content: { color: '#f5222d' } }} />
                </Col>
                <Col xs={12} sm={8} md={4}>
                  {/* 名册为空（筛选范围与活动对象范围不相交）时比率/均分没有意义：显示 "-" 而不是 0.0% */}
                  {statusDetail.statistics.total_students === 0 ? (
                    <Statistic title={t('activityMonitor.stats.completionRate')} value="-" />
                  ) : (
                    <Statistic title={t('activityMonitor.stats.completionRate')} value={statusDetail.statistics.completion_rate} suffix="%" precision={1} />
                  )}
                </Col>
                <Col xs={12} sm={8} md={4}>
                  {/* 满分跟着活动走：随堂测验的老卷满分等于题数，"平均分 2.0"不写满分没人看得懂 */}
                  {statusDetail.statistics.total_students === 0 ? (
                    <Statistic title={t('activityMonitor.stats.avgScore')} value="-" />
                  ) : (
                    <Statistic title={t('activityMonitor.stats.avgScore')} value={statusDetail.statistics.avg_score} precision={1}
                      suffix={statusDetail.activity.total_score ? `/ ${statusDetail.activity.total_score}` : undefined} />
                  )}
                </Col>
              </Row>

              {/* 状态筛选 */}
              <Space style={{ marginBottom: 12 }} wrap>
                <Text strong>{t('activityMonitor.filter')}</Text>
                <Radio.Group
                  value={statusFilter}
                  onChange={(e) => handleStatusFilterChange(e.target.value)}
                  optionType="button"
                  buttonStyle="solid"
                >
                  <Radio.Button value="all">{t('activityMonitor.all')}</Radio.Button>
                  <Radio.Button value="completed"><CheckCircleOutlined /> {t('activityMonitor.completed')}</Radio.Button>
                  <Radio.Button value="incomplete"><CloseCircleOutlined /> {t('activityMonitor.incomplete')}</Radio.Button>
                </Radio.Group>
                {/* 弹窗自带的年级 / 班级筛选：10 类活动统一；改完只刷新本弹窗，不动背后的列表 */}
                <Select
                  allowClear
                  size="small"
                  showSearch
                  optionFilterProp="label"
                  style={{ width: 112 }}
                  placeholder={t('common:rosterAllGrades')}
                  value={statusGradeId}
                  onChange={handleStatusGradeChange}
                  options={gradeOptions}
                />
                <Select
                  allowClear
                  size="small"
                  showSearch
                  optionFilterProp="label"
                  style={{ width: 132 }}
                  placeholder={t('common:rosterAllClasses')}
                  value={statusClassId}
                  onChange={handleStatusClassChange}
                  options={statusClassOptions}
                  disabled={!statusGradeId}
                />
                <Input allowClear size="small" style={{ width: 220 }}
                  placeholder={t('activityMonitor.studentSearchPh')}
                  value={studentKeyword}
                  onChange={(e) => {
                    const v = e.target.value
                    setStudentKeyword(v)
                    if (selectedActivity) {
                      loadStatusData(selectedActivity, statusGradeId, statusClassId, statusFilter, 1, v)
                    }
                  }} />
              </Space>

              {/* 学生列表 */}
              <Table
                dataSource={statusDetail.students}
                columns={studentColumns}
                rowKey="username"
                size="small"
                locale={statusDetail.statistics.total_students === 0 ? { emptyText: t('activityMonitor.emptyScope') } : undefined}
                pagination={{
                  current: statusDetail.page,
                  pageSize: statusDetail.page_size,
                  total: statusDetail.total,
                  showSizeChanger: true,
                  showTotal: (total) => t('activityMonitor.pagination.totalStudents', { count: total }),
                  onChange: (p) => {
                    setStatusPage(p);
                    if (selectedActivity) {
                      loadStatusData(selectedActivity, statusGradeId, statusClassId, statusFilter, p);
                    }
                  },
                }}
              />
            </>
          ) : null}
        </Modal>
      )}

      <AiReportModal
        open={aiOpen}
        onClose={() => setAiOpen(false)}
        title={t('activityMonitor.aiReport.title', { scope: aiScopeText || t('activityMonitor.aiReport.defaultScope') })}
        subtitle={t('activityMonitor.aiReport.period', { days: aiParams.days })}
        loading={aiLoading}
        loadingText={t('activityMonitor.aiReport.generating')}
        emptyText={aiEmpty || t('activityMonitor.aiReport.empty')}
        content={aiReport}
        sources={aiSources}
        exportUrl={aiExportUrl}
        exportFilename={`活动督导简报_${aiParams.days}天.docx`}
        onRegenerate={() => openAiReport(true)}
      />
        </>),
        },
        {
          key: 'resource-views',
          label: <span><EyeOutlined />{t('activityMonitor.tabResourceViews')}</span>,
          children: <ResourceViewStatsPage />,
        },
        {
          key: 'explore-usage',
          label: <span><CompassOutlined />{t('activityMonitor.tabExplore')}</span>,
          children: <UsageStatsPanel />,
        },
      ]} />
    </Card>
  );
};

export default ActivityMonitorPage;
