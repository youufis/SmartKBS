// 一场课堂闯关的记录详情（活动记录弹窗里的一屏）：摘要 + KPI + 红榜 + 每局逐关 + 管理动作。
// 外层壳（弹窗标题 / 返回列表 / 放大还原）在 LadderRecordsModal。
import { useCallback, useEffect, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { App, Button, Col, Empty, Popconfirm, Row, Space, Spin, Statistic, Tag, Typography } from 'antd'
import { ClearOutlined, DeleteOutlined } from '@ant-design/icons'
import {
  abortStaleRuns, deleteLadderSession, getLadderSessionDetail,
} from '../../../api/classLadder'
import type { LadderSessionDetail as LadderSessionDetailData } from '../../../api/classLadder'
import { reportLoadError } from '../../../utils/loadError'
import LadderSessionReport from './LadderSessionReport'
import { classChipLabel } from '../utils'

interface Props {
  sessionId: number
  /** 深链定位（抽人台账 ?run_id=）：默认展开这一局 */
  focusRunId?: number | null
  /** 清理中断局后通知列表刷新 */
  onChanged?: () => void
  /** 删除成功：回到列表并刷新 */
  onDeleted?: () => void
}

export default function LadderSessionDetail({ sessionId, focusRunId, onChanged, onDeleted }: Props) {
  const { t } = useTranslation('classLadder')
  const { message, modal } = App.useApp()
  const [detail, setDetail] = useState<LadderSessionDetailData | null>(null)
  const [loading, setLoading] = useState(false)
  const [busy, setBusy] = useState(false)

  const load = useCallback(async (id: number) => {
    setLoading(true)
    try {
      setDetail(await getLadderSessionDetail(id))
    } catch (e) {
      setDetail(null)
      reportLoadError(e, { key: 'classladder-records-detail' })
    } finally {
      setLoading(false)
    }
  }, [])

  useEffect(() => {
    setDetail(null)
    void load(sessionId)
  }, [sessionId, load])

  const doAbort = useCallback(async () => {
    if (!detail) return
    setBusy(true)
    try {
      const res = await abortStaleRuns(detail.session.session_id)
      message.success(t('recordsReapStaleDone', { count: res.aborted }))
      await load(detail.session.session_id)
      onChanged?.()
    } catch (e: any) {
      message.error(String(e?.response?.data?.detail || t('recordsReapFailed')))
    } finally {
      setBusy(false)
    }
  }, [detail, load, message, onChanged, t])

  const doDelete = useCallback(() => {
    if (!detail) return
    const s = detail.session
    const st = detail.stats
    modal.confirm({
      title: t('recordsDeleteTitle'),
      content: t('recordsDeleteText', { runs: st.runs, pool: s.pool?.total ?? 0 }),
      okText: t('recordsDeleteOk'),
      okButtonProps: { danger: true },
      cancelText: t('cancel'),
      onOk: async () => {
        setBusy(true)
        try {
          await deleteLadderSession(s.session_id)
          message.success(t('recordsDeleteDone'))
          onChanged?.()
          onDeleted?.()
        } catch (e: any) {
          message.error(String(e?.response?.data?.detail || t('recordsDeleteFailed')))
        } finally {
          setBusy(false)
        }
      },
    })
  }, [detail, modal, message, onChanged, onDeleted, t])

  if (loading && !detail) {
    return <div style={{ padding: 48, textAlign: 'center' }}><Spin /></div>
  }
  if (!detail) {
    return <Empty description={t('recordsDetailFailed')} />
  }

  const s = detail.session
  const st = detail.stats
  const titleText = s.topics && s.topics.length ? s.topics.join('、') : (s.topic || s.subject || t('scopeAny'))

  return (
    <div className="cl-records-scope">
      <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
        <Typography.Title level={5} style={{ margin: 0 }}>{titleText}</Typography.Title>
        <Tag color={s.status === 'ready' ? 'processing' : 'default'}>
          {s.status === 'ready' ? t('recordsStatusRunning') : t('recordsStatusEnded')}
        </Tag>
        <span style={{ marginLeft: 'auto' }} />
        {st.playing > 0 ? (
          <Popconfirm
            title={t('recordsReapStaleTitle')}
            description={t('recordsReapStaleText', { count: st.playing })}
            okText={t('recordsReapStale')} cancelText={t('cancel')} onConfirm={doAbort}
          >
            <Button size="small" icon={<ClearOutlined />} loading={busy}>{t('recordsReapStale')}</Button>
          </Popconfirm>
        ) : null}
        <Button size="small" danger icon={<DeleteOutlined />} loading={busy} onClick={doDelete}>
          {t('recordsDelete')}
        </Button>
      </div>

      <Space wrap size={14} style={{ marginTop: 6, color: 'var(--text-secondary)', fontSize: 13 }}>
        <span>{classChipLabel(s)}</span>
        <span>{t('recordsColTeacher')}：{s.teacher || '—'}</span>
        <span>{t('recordsColTime')}：{s.created_at || '—'}</span>
        <span>{t('recordsColPool')}：{(s.pool?.total ?? 0)}</span>
      </Space>

      <Row gutter={[12, 12]} style={{ margin: '14px 0 10px' }}>
        <Col xs={8} md={4}><Statistic title={t('recordsKpiRuns')} value={st.runs} /></Col>
        <Col xs={8} md={4}><Statistic title={t('recordsKpiParticipants')} value={st.participants} /></Col>
        <Col xs={8} md={4}><Statistic title={t('recordsKpiBest')} value={st.best_score} /></Col>
        <Col xs={8} md={4}>
          <Statistic title={t('recordsKpiAvgLevel')} value={st.avg_level ? st.avg_level.toFixed(1) : '—'} />
        </Col>
        <Col xs={8} md={4}><Statistic title={t('recordsKpiPoints')} value={st.points_total} /></Col>
        <Col xs={8} md={4}>
          <Statistic title={t('recordsKpiAccuracy')} value={st.answered ? `${Math.round(st.accuracy * 100)}%` : '—'} />
        </Col>
      </Row>

      <LadderSessionReport board={detail.board} runs={detail.runs} defaultOpenRunId={focusRunId} />
    </div>
  )
}
