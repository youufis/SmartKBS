// 场次记录展示（红榜 + 每局逐关）：投屏页「本场战报」弹窗与活动记录页共用同一份渲染。
// 后端 /session/report（在途场次）与 /session/{id}（任意场次）返回同构数据，所以这里只吃结构。
import { Collapse, Table, Tag, Tooltip, Typography } from 'antd'
import { useTranslation } from 'react-i18next'
import FormulaRenderer from '../../../components/FormulaRenderer'
import type { LadderReportBoardRow, LadderReportRun } from '../../../api/classLadder'
import { LF_ICON, LF_I18N } from '../constants'

const { Text } = Typography

interface Props {
  board: LadderReportBoardRow[]
  runs: LadderReportRun[]
  /** 深链定位：默认展开这一局（抽人台账 ?run_id= 跳进来时用） */
  defaultOpenRunId?: number | null
}

export default function LadderSessionReport({ board, runs, defaultOpenRunId }: Props) {
  const { t } = useTranslation('classLadder')

  /** 挂在已结束场次上的 playing 局其实是「中断」（老师没结算就关页/换场），按 aborted 展示 */
  const effStatus = (s: string, r: { is_stale?: boolean }): string => (s === 'playing' && r.is_stale ? 'aborted' : s)

  /** 局的结果 → 文案 + 颜色（win / timeout / aborted / playing / 其余按答错止步） */
  const statusMeta = (s: string): { color: string; label: string } => {
    if (s === 'win') return { color: 'green', label: t('winTitle') }
    if (s === 'timeout') return { color: 'orange', label: t('timeoutTitle') }
    if (s === 'aborted') return { color: 'default', label: t('recordsRunStatusAborted') }
    if (s === 'playing') return { color: 'processing', label: t('recordsRunStatusPlaying') }
    return { color: 'volcano', label: t('loseTitle') }
  }

  /** 用时：<60 秒按「N 秒」，否则「m 分 s 秒」 */
  const fmtDur = (sec: number | null | undefined): string => {
    if (sec === null || sec === undefined) return '—'
    const n = Math.max(0, Math.round(sec))
    if (n < 60) return t('secondUnit', { n })
    return t('recordsDurationMin', { m: Math.floor(n / 60), s: n % 60 })
  }

  const lifelineNames = (keys: string[] | undefined): string =>
    (keys || []).map((k) => (LF_I18N[k] ? t(LF_I18N[k]) : k)).join(' / ')

  return (
    <>
      <Table
        size="small" rowKey="run_id" pagination={false}
        dataSource={board}
        columns={[
          { title: '#', key: 'rank', width: 44, render: (_x, r, i) => r.rank ?? i + 1 },
          { title: t('nameCol'), dataIndex: 'student_name', width: 96 },
          { title: t('reachedLevel'), dataIndex: 'reached_level', width: 84, render: (n: number) => t('boardReached', { n }) },
          { title: t('correctCount'), dataIndex: 'correct_count', width: 72 },
          { title: t('ladderScore'), dataIndex: 'ladder_score', width: 76 },
          {
            title: t('pointsAwarded'), dataIndex: 'points_awarded', width: 86,
            render: (n?: number) => (n ? `+${n}` : '—'),
          },
          {
            title: t('resultCol'), dataIndex: 'status', width: 92,
            render: (s: string, r) => { const m = statusMeta(effStatus(s, r)); return <Tag color={m.color}>{m.label}</Tag> },
          },
          {
            title: t('recordsColDuration'), dataIndex: 'duration_sec', width: 88,
            render: (v: number | null | undefined) => fmtDur(v),
          },
          {
            title: t('recordsColLifelines'), dataIndex: 'lifelines_used', width: 86,
            render: (keys?: string[]) => (keys && keys.length
              ? (
                <span style={{ display: 'inline-flex', gap: 4 }}>
                  {keys.map((k) => (
                    <Tooltip key={k} title={LF_I18N[k] ? t(LF_I18N[k]) : k}>
                      <span>{LF_ICON[k] || '💡'}</span>
                    </Tooltip>
                  ))}
                </span>
              )
              : <Text type="secondary">—</Text>),
          },
        ]}
        locale={{ emptyText: t('boardEmpty') }}
      />
      {runs.length > 0 && (
        <Collapse
          ghost style={{ marginTop: 12 }}
          defaultActiveKey={defaultOpenRunId ? [String(defaultOpenRunId)] : []}
          items={runs.map((r) => ({
            key: String(r.run_id),
            label: (
              <span>
                <b>{r.student}</b>
                {' · ' + t('boardReached', { n: r.reached_level })}
                {' · ' + t('ladderScore') + ' ' + r.ladder_score}
                {' · ' + t('pointsAwarded') + ' +' + (r.points_awarded ?? 0)}
                {' · ' + statusMeta(effStatus(r.status, r)).label}
                {r.duration_sec !== null && r.duration_sec !== undefined ? ' · ' + fmtDur(r.duration_sec) : ''}
              </span>
            ),
            children: r.detail.length === 0
              ? <Text type="secondary">{t('recordsNoneAnswered')}</Text>
              : (
                <div className="cl-report-detail">
                  {r.detail.map((d) => (
                    <div key={d.level} className="cl-ovreview-row">
                      <b>{t('levelLabel', { n: d.level })}</b>
                      <span style={{ color: d.correct ? 'var(--cl-ok)' : 'var(--cl-bad)' }}>
                        {d.correct ? t('correctTxt') : (d.timeout ? t('timeoutTxt') : t('incorrectTxt'))}
                      </span>
                      <span>{t('answerIs') + '：' + (d.correct_answer || '—')}</span>
                      {d.selected ? <span>{' · ' + t('yourPick') + '：' + d.selected}</span> : null}
                      {d.time_spent ? <span>{' · ' + fmtDur(d.time_spent)}</span> : null}
                      {d.lifeline && d.lifeline.length > 0 ? <span>{' · ' + lifelineNames(d.lifeline)}</span> : null}
                      {d.question ? <div className="exp"><FormulaRenderer content={d.question} /></div> : null}
                      {d.explanation ? <div className="exp">{'💡 '}<FormulaRenderer content={d.explanation} /></div> : null}
                    </div>
                  ))}
                </div>
              ),
          }))}
        />
      )}
    </>
  )
}
