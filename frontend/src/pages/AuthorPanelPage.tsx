import React, { useCallback, useEffect, useMemo, useState } from 'react'
import {
  Button, Card, Col, Input, Modal, Popconfirm, Progress, Row, Select,
  Space, Statistic, Table, Tag, Tooltip, Typography, theme,
} from 'antd'
import {
  ApiOutlined, ClearOutlined, CompressOutlined, DeleteOutlined, DownloadOutlined,
  EnvironmentOutlined, EyeOutlined, GlobalOutlined, LoginOutlined, ReloadOutlined, TeamOutlined,
} from '@ant-design/icons'
import {
  CartesianGrid, Line, LineChart, ResponsiveContainer, Tooltip as RechartsTooltip, XAxis, YAxis,
} from 'recharts'
import apiClient from '../api/client'
import { downloadBlob } from '../utils/downloadBlob'
import { message } from '../utils/feedback'
import { useTranslation } from 'react-i18next'

interface Deployment {
  id: number
  node_id: string
  node_key?: string
  hostname: string
  caller_ip: string
  public_ip: string
  country: string
  region: string
  city: string
  isp: string
  app_version: string
  platform: string
  first_sync: string
  last_sync: string
  sync_count: number
  online: boolean
  minutes_ago: number
  active_days?: number | null
  ledger_first_seen?: string
  total_hits?: number
  ip_count?: number
  ip_list?: string[]
  ip_active_days?: number | null
  is_test?: boolean
}

interface CountryItem { country: string; count: number; unknown?: boolean }
interface TrendItem { day: string; active: number }
interface VersionItem { version: string; count: number }

interface Stats {
  as_of: string
  total_deployments: number
  today_active: number
  last7_active: number
  last24h_heartbeat: number
  latest_version: string
  latest_version_ratio: number
  country_count: number
  country_distribution: CountryItem[]
  trend_7d: TrendItem[]
  version_distribution: VersionItem[]
  unknown_version_count: number
}

const versionParts = (v: string) => String(v).split(/[^\d]+/).filter(Boolean).map((x) => Number(x) || 0)

const compareVersions = (a: string, b: string) => {
  const pa = versionParts(a)
  const pb = versionParts(b)
  for (let i = 0; i < Math.max(pa.length, pb.length); i += 1) {
    const d = (pb[i] || 0) - (pa[i] || 0)
    if (d) return d
  }
  return 0
}

const fmtAgo = (minutes: number | undefined, t: any) => {
  if (minutes === undefined || minutes === null || minutes < 0) return '-'
  if (minutes < 60) return t('agoMinutes', { n: minutes })
  if (minutes < 1440) return t('agoHours', { n: Math.floor(minutes / 60) })
  return t('agoDays', { n: Math.floor(minutes / 1440) })
}

const AuthorPanelPage: React.FC = () => {
  const { t } = useTranslation('system')
  const { token } = theme.useToken()
  const [loading, setLoading] = useState(false)
  const [deployments, setDeployments] = useState<Deployment[]>([])
  const [total, setTotal] = useState(0)
  const [page, setPage] = useState(1)
  const [pageSize, setPageSize] = useState(20)
  const [stats, setStats] = useState<Stats | null>(null)
  const [mapModalOpen, setMapModalOpen] = useState(false)
  const [versionExpanded, setVersionExpanded] = useState(false)
  const [deleting, setDeleting] = useState<string | null>(null)
  const [selectedKeys, setSelectedKeys] = useState<React.Key[]>([])

  // 同步记录筛选
  const [keyword, setKeyword] = useState('')
  const [statusFilter, setStatusFilter] = useState('')
  const [countryFilter, setCountryFilter] = useState('')
  const [versionFilter, setVersionFilter] = useState('')

  const loadStats = useCallback(async () => {
    try {
      const { data } = await apiClient.get('/api/config-sync/summary')
      setStats(data)
    } catch (err) {
      console.error('加载统计失败', err)
    }
  }, [])

  const loadNodes = useCallback(async (p: number, ps: number) => {
    setLoading(true)
    try {
      const { data } = await apiClient.get('/api/config-sync/nodes', {
        params: {
          page: p,
          page_size: ps,
          status: statusFilter,
          country: countryFilter,
          version: versionFilter,
          keyword,
        },
      })
      setDeployments(data.nodes || [])
      setTotal(data.total || 0)
    } catch (err) {
      console.error('加载数据失败', err)
    } finally {
      setLoading(false)
    }
  }, [statusFilter, countryFilter, versionFilter, keyword])

  useEffect(() => { void loadStats() }, [loadStats])
  useEffect(() => { void loadNodes(page, pageSize) }, [page, pageSize, loadNodes])
  useEffect(() => { setPage(1) }, [statusFilter, countryFilter, versionFilter, keyword])

  const refreshAll = () => {
    void loadStats()
    void loadNodes(page, pageSize)
  }

  const handleDelete = async (r: Deployment) => {
    setDeleting(r.node_key || String(r.id))
    try {
      await apiClient.delete(`/api/config-sync/record/${r.id || 0}`, {
        params: { node_key: r.node_key || '' },
      })
      await Promise.all([loadNodes(page, pageSize), loadStats()])
    } catch {
      // 错误由全局反馈处理
    } finally {
      setDeleting(null)
    }
  }

  const handleBatchDelete = async () => {
    const keys = selectedKeys.map(String)
    if (!keys.length) return
    try {
      const { data } = await apiClient.post('/api/config-sync/delete-batch', { node_keys: keys })
      message.success(t('batchDeleted', { count: data?.deleted ?? keys.length }))
      setSelectedKeys([])
      setPage(1)
      await Promise.all([loadNodes(1, pageSize), loadStats()])
    } catch {
      message.error(t('batchDeleteFailed'))
    }
  }

  const handleClearAll = async () => {
    try {
      await apiClient.delete('/api/config-sync/clear')
      setPage(1)
      await Promise.all([loadNodes(1, pageSize), loadStats()])
    } catch {
      // ignore
    }
  }

  const handleDeduplicate = async () => {
    try {
      const { data } = await apiClient.post('/api/config-sync/deduplicate')
      await Promise.all([loadNodes(1, pageSize), loadStats()])
      setPage(1)
      // message 由全局 feedback 处理不统一，这里保持原行为：成功后在按钮旁无提示
      console.info('节点去重完成', data?.remaining)
    } catch {
      // ignore
    }
  }

  const handleExport = async () => {
    try {
      const { data } = await apiClient.get('/api/config-sync/export')
      const blob = new Blob([JSON.stringify(data.nodes, null, 2)], { type: 'application/json' })
      downloadBlob(blob, `sync-logs-${new Date().toISOString().slice(0, 10)}.json`)
    } catch {
      // ignore
    }
  }

  const handleTableChange = (pagination: any) => {
    setPage(pagination.current)
    setPageSize(pagination.pageSize)
  }

  const shortPlatform = (pv?: string) => {
    if (!pv) return ''
    const parts = pv.split(/[-/\s]+/).filter(Boolean)
    const v = parts.slice(0, 2).join(' ')
    return v.length > 16 ? v.slice(0, 16) : v
  }

  const countryOptions = useMemo(
    () => (stats?.country_distribution || []).map((x) => ({ value: x.country, label: x.country })),
    [stats],
  )
  const versionOptions = useMemo(() => {
    const opts = (stats?.version_distribution || []).map((x) => ({ value: x.version, label: x.version }))
    if ((stats?.unknown_version_count || 0) > 0) {
      opts.push({ value: '未知', label: t('versionUnknown') })
    }
    return opts
  }, [stats, t])
  const sortedVersions = useMemo(
    () => [...(stats?.version_distribution || [])].sort((a, b) => compareVersions(a.version, b.version)),
    [stats],
  )
  const shownVersions = versionExpanded ? sortedVersions : sortedVersions.slice(0, 3)
  const versionMax = useMemo(
    () => Math.max(1, ...sortedVersions.map((x) => x.count)),
    [sortedVersions],
  )

  const columns = [
    {
      title: t('status'), key: 'online', width: 126, fixed: 'left' as const,
      render: (_: any, r: Deployment) => (
        <div>
          <Tag color={r.online ? 'green' : 'default'} style={{ marginRight: 0 }}>
            {r.online ? t('statusActive') : t('statusOffline')}
          </Tag>
          <div style={{ fontSize: 11, color: 'var(--text-tertiary)', marginTop: 2 }}>{fmtAgo(r.minutes_ago, t)}</div>
        </div>
      ),
    },
    {
      title: t('device'), key: 'device', width: 170,
      render: (_: any, r: Deployment) => (
        <Tooltip title={`${t('nodeId')}: ${r.node_id}`}>
          <div>
            <div style={{ fontWeight: 500 }}>
              {r.hostname || '-'}
            </div>
            <div style={{ fontSize: 11, color: 'var(--text-tertiary)' }}>{(r.node_id || '').slice(0, 8)}</div>
          </div>
        </Tooltip>
      ),
    },
    {
      title: t('region'), key: 'region', width: 150,
      render: (_: any, r: Deployment) => (
        <div style={{ fontSize: 12.5 }}>
          {[r.country, r.region, r.city].filter((x) => x && x !== '未知').join(' / ') || t('geoUnknown')}
        </div>
      ),
    },
    {
      title: t('network'), key: 'network', width: 230,
      render: (_: any, r: Deployment) => {
        const diff = !!r.public_ip && r.public_ip !== r.caller_ip
        return (
          <div>
            <span style={{ fontFamily: 'monospace' }}>{r.caller_ip || '-'}</span>
            {(r.ip_count ?? 1) > 1 && (
              <Tooltip title={`${t('ipMultiTip')}：${(r.ip_list || []).join('、')}`}>
                <Tag color="blue" style={{ marginLeft: 6, fontSize: 10, lineHeight: '16px', padding: '0 4px', marginRight: 0 }}>
                  {t('ipMulti', { n: r.ip_count })}
                </Tag>
              </Tooltip>
            )}
            {diff && (
              <Tooltip title={`${t('publicIp')}: ${r.public_ip}`}>
                <Tag color="orange" style={{ marginLeft: 6, fontSize: 10, lineHeight: '16px', padding: '0 4px', marginRight: 0 }}>
                  {t('ipDiff')}
                </Tag>
              </Tooltip>
            )}
            {r.isp && <div style={{ fontSize: 11, color: 'var(--text-tertiary)', marginTop: 2 }}>{r.isp}</div>}
          </div>
        )
      },
    },
    {
      title: t('version'), key: 'version', width: 120,
      render: (_: any, r: Deployment) => (
        <Tooltip title={r.platform || '-'}>
          <div>
            <div>{r.app_version || '-'}</div>
            <div style={{ fontSize: 11, color: 'var(--text-tertiary)' }}>{shortPlatform(r.platform)}</div>
          </div>
        </Tooltip>
      ),
    },
    {
      title: t('activeDays'), key: 'active', width: 100,
      sorter: (a: Deployment, b: Deployment) => (a.active_days ?? 0) - (b.active_days ?? 0),
      render: (_: any, r: Deployment) => (
        <Tooltip title={`${t('firstSeen')}: ${r.ledger_first_seen || r.first_sync} · ${t('heartbeatTimes', { n: r.total_hits ?? r.sync_count })}`}>
          <div>
            <span style={{ fontWeight: 500 }}>{r.active_days ?? '-'}</span>
            <span style={{ fontSize: 11, color: 'var(--text-tertiary)', marginLeft: 2 }}>{t('unitDay')}</span>
          </div>
        </Tooltip>
      ),
    },
    {
      title: t('actions'), key: 'action', width: 60, fixed: 'right' as const,
      render: (_: any, r: Deployment) => (
        <Popconfirm
          title={t('confirmDeleteRecord')}
          onConfirm={() => handleDelete(r)}
          okText={t('confirmOk')}
          cancelText={t('cancel')}
        >
          <Button type="link" danger size="small" icon={<DeleteOutlined />} loading={deleting === (r.node_key || String(r.id))} />
        </Popconfirm>
      ),
    },
  ]

  const countryColumns = [
    {
      title: t('country'), dataIndex: 'country', key: 'country',
      render: (v: string, r: CountryItem) => (
        <Space size={4}>
          <span>{v}</span>
          {r.unknown && <Tag>{t('unknownNotCounted')}</Tag>}
        </Space>
      ),
    },
    { title: t('deploymentCount'), dataIndex: 'count', key: 'count', width: 120 },
  ]

  return (
    <Card style={{ borderRadius: 8 }}>
      <Typography.Title level={4} style={{ marginBottom: 4 }}>
        <ApiOutlined /> {t('console')}
      </Typography.Title>
      <Space size={10} style={{ marginBottom: 12 }} wrap>
        <Typography.Text type="secondary">{t('systemOverview')}</Typography.Text>
        {stats?.as_of && <Tag>{t('consoleAsOf', { time: stats.as_of })}</Tag>}
      </Space>

      {stats && (
        <>
          <Row gutter={[10, 10]} style={{ marginBottom: 10 }}>
            {[
              { key: 'total', title: t('totalEffective'), value: stats.total_deployments, icon: <GlobalOutlined />, hint: t('totalEffectiveHint') },
              { key: 'today', title: t('todayActive'), value: stats.today_active, icon: <LoginOutlined />, hint: t('todayActiveHint') },
              { key: 'week', title: t('last7Active'), value: stats.last7_active, icon: <TeamOutlined />, hint: t('last7ActiveHint') },
              { key: 'country', title: t('countryRegion'), value: stats.country_count, icon: <EnvironmentOutlined />, hint: t('countryHint'), suffix: t('unitCount'), onClick: () => setMapModalOpen(true) },
            ].map((c) => (
              <Col key={c.key} flex="1 1 0" style={{ minWidth: 150 }}>
                <Card size="small" hoverable={!!c.onClick} onClick={c.onClick} style={c.onClick ? { cursor: 'pointer' } : undefined}>
                  <Statistic
                    title={(
                      <Tooltip title={c.hint}>
                        <span style={{ fontSize: 12, cursor: 'help' }}>{c.title}</span>
                      </Tooltip>
                    )}
                    value={c.value}
                    prefix={c.icon}
                    suffix={c.suffix}
                    valueStyle={{ fontSize: 20 }}
                  />
                </Card>
              </Col>
            ))}
          </Row>

          <Row gutter={[10, 10]} style={{ marginBottom: 12 }}>
            <Col xs={24} lg={14}>
              <Card
                size="small"
                title={t('activeTrend')}
                extra={(
                  <Space size={6}>
                    <ApiOutlined />
                    <Typography.Text type="secondary" style={{ fontSize: 12 }}>
                      {t('last24hHeartbeat')}: <b>{stats.last24h_heartbeat}</b>
                    </Typography.Text>
                  </Space>
                )}
              >
                <ResponsiveContainer width="100%" height={180}>
                  <LineChart data={stats.trend_7d} margin={{ top: 8, right: 8, left: -18, bottom: 0 }}>
                    <CartesianGrid strokeDasharray="3 3" stroke="var(--border-color-secondary)" />
                    <XAxis dataKey="day" tickFormatter={(v) => String(v).slice(5)} fontSize={11} />
                    <YAxis allowDecimals={false} fontSize={11} />
                    <RechartsTooltip formatter={(v: any) => [v, t('activeNodesShort')]} labelFormatter={(v) => String(v)} />
                    <Line type="monotone" dataKey="active" stroke={token.colorPrimary} strokeWidth={2} dot={{ r: 3 }} />
                  </LineChart>
                </ResponsiveContainer>
              </Card>
            </Col>
            <Col xs={24} lg={10}>
              <Card
                size="small"
                title={t('versionDistribution')}
                extra={<Typography.Text type="secondary" style={{ fontSize: 12 }}>{t('latestVersionRatio', { pct: Math.round((stats.latest_version_ratio || 0) * 100) })}</Typography.Text>}
              >
                <div style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
                  {shownVersions.map((v) => (
                    <div key={v.version}>
                      <div style={{ display: 'flex', justifyContent: 'space-between', fontSize: 12 }}>
                        <span>{v.version}</span>
                        <span style={{ color: 'var(--text-secondary)' }}>{v.count}</span>
                      </div>
                      <Progress
                        percent={(v.count / versionMax) * 100}
                        showInfo={false}
                        size="small"
                        strokeColor={v.version === stats.latest_version ? token.colorPrimary : token.colorTextTertiary}
                      />
                    </div>
                  ))}
                  {sortedVersions.length === 0 && (
                    <Typography.Text type="secondary">{t('common:noData')}</Typography.Text>
                  )}
                  {sortedVersions.length > 3 && (
                    <Button
                      type="link"
                      size="small"
                      style={{ padding: 0, height: 'auto', alignSelf: 'flex-start' }}
                      onClick={() => setVersionExpanded((v) => !v)}
                    >
                      {versionExpanded ? t('common:collapse') : `${t('common:expand')} (${sortedVersions.length})`}
                    </Button>
                  )}
                  {(stats.unknown_version_count || 0) > 0 && (
                    <Tag
                      color="default"
                      style={{ cursor: 'pointer' }}
                      onClick={() => setVersionFilter('未知')}
                    >
                      {t('unknownVersionCount', { n: stats.unknown_version_count })}
                    </Tag>
                  )}
                </div>
              </Card>
            </Col>
          </Row>
        </>
      )}

      <Card
        title={(
          <Space>
            <EyeOutlined />
            <span>{t('syncRecords')}</span>
            <Tag color="blue">{t('totalRecords', { count: total })}</Tag>
          </Space>
        )}
        extra={(
          <Space>
            <Button size="small" icon={<DownloadOutlined />} onClick={handleExport}>{t('export')}</Button>
            <Popconfirm
              title={t('batchDeleteConfirm', { count: selectedKeys.length })}
              onConfirm={handleBatchDelete}
              okText={t('confirmOk')}
              cancelText={t('cancel')}
              disabled={!selectedKeys.length}
            >
              <Button size="small" danger icon={<DeleteOutlined />} disabled={!selectedKeys.length}>
                {t('batchDelete')} ({selectedKeys.length})
              </Button>
            </Popconfirm>
            <Popconfirm title={t('confirmClearAll')} onConfirm={handleClearAll} okText={t('confirmOk')} cancelText={t('cancel')}>
              <Button size="small" danger icon={<ClearOutlined />}>{t('clearAll')}</Button>
            </Popconfirm>
            <Popconfirm title={t('confirmDeduplicate')} onConfirm={handleDeduplicate} okText={t('confirmOk')} cancelText={t('cancel')}>
              <Button size="small" icon={<CompressOutlined />}>{t('ipDeduplicate')}</Button>
            </Popconfirm>
            <Button size="small" icon={<ReloadOutlined />} onClick={refreshAll}>{t('refresh')}</Button>
          </Space>
        )}
      >
        <div style={{ display: 'flex', flexWrap: 'wrap', gap: 8, marginBottom: 10 }}>
          <Input.Search
            allowClear
            placeholder={t('searchNode')}
            onSearch={setKeyword}
            style={{ width: 220 }}
          />
          <Select
            value={statusFilter}
            onChange={setStatusFilter}
            style={{ width: 150 }}
            options={[
              { value: '', label: t('all') },
              { value: 'active', label: t('statusActive') },
              { value: 'offline', label: t('statusOffline') },
            ]}
          />
          <Select
            value={countryFilter || undefined}
            onChange={(v) => setCountryFilter(v || '')}
            allowClear
            placeholder={t('filterCountry')}
            style={{ width: 150 }}
            options={countryOptions}
          />
          <Select
            value={versionFilter || undefined}
            onChange={(v) => setVersionFilter(v || '')}
            allowClear
            placeholder={t('filterVersion')}
            style={{ width: 140 }}
            options={versionOptions}
          />
        </div>

        <Table
          dataSource={deployments}
          columns={columns}
          rowKey={(r: Deployment) => r.node_key || String(r.id)}
          rowSelection={{
            selectedRowKeys: selectedKeys,
            onChange: setSelectedKeys,
            preserveSelectedRowKeys: true,
          }}
          size="small"
          pagination={{
            current: page,
            pageSize,
            total,
            showSizeChanger: true,
            pageSizeOptions: ['10', '20', '50', '100'],
            showTotal: (n: number) => t('totalRecords', { count: n }),
          }}
          onChange={handleTableChange}
          scroll={{ x: 1000 }}
          loading={loading}
        />
      </Card>

      <Modal
        title={t('countryDistribution')}
        open={mapModalOpen}
        onCancel={() => setMapModalOpen(false)}
        footer={null}
        width={520}
      >
        {stats && (
          <Table
            dataSource={stats.country_distribution}
            columns={countryColumns}
            rowKey="country"
            size="small"
            pagination={false}
          />
        )}
      </Modal>
    </Card>
  )
}

export default AuthorPanelPage
