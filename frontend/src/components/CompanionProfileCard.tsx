/** 学伴画像卡片（教师视角 · 只读）—— P2 · B9
 *
 * 复用 GET /api/companion/profile?student_username=（后端已带 C6 任教范围校验：越权 403）。
 * 只展示学伴画像里对教师有用的部分：称号/积分/连续学习、薄弱知识点（待巩固 N 道）、
 * 近 10 次考试平均得分率（趋势）、里程碑、学伴建议。
 * 口径与学伴自己看到的一致：不摆「裸平均分」、不排名；无权限 / 无数据 → 静默隐藏。
 */
import React, { useEffect, useState } from 'react'
import { Tag, Typography, Spin, theme } from 'antd'
import { useTranslation } from 'react-i18next'
import * as companionApi from '../api/companion'

const { Text } = Typography

interface Props {
  studentUsername: string
}

const CompanionProfileCard: React.FC<Props> = ({ studentUsername }) => {
  const { token } = theme.useToken()
  const { t } = useTranslation('chat')
  const [data, setData] = useState<any>(null)
  const [loading, setLoading] = useState(true)
  const [hidden, setHidden] = useState(false)

  useEffect(() => {
    let alive = true
    setLoading(true); setHidden(false); setData(null)
    companionApi.getProfile(studentUsername)
      .then((res) => { if (alive) setData(res) })
      .catch(() => { if (alive) setHidden(true) })   // 403 / 网络失败：不打断原页面
      .finally(() => { if (alive) setLoading(false) })
    return () => { alive = false }
  }, [studentUsername])

  if (hidden) return null
  if (loading) return <div style={{ marginTop: 10, padding: '8px 0' }}><Spin size="small" /></div>
  const profile = data?.profile
  if (!profile) return null

  const weakness = (profile.weakness || []).slice(0, 3) as { kp: string; wrong_count: number; question_count?: number }[]
  const ex = profile.recent_exams || {}
  const milestones = (profile.milestones || []).slice(0, 2) as string[]
  const maxQ = Math.max(1, ...weakness.map((w) => w.question_count ?? w.wrong_count ?? 0))
  const trendIcon = ex.trend === '上升' ? '📈' : ex.trend === '下降' ? '📉' : '➡️'
  const hasAny = (profile.titles && profile.titles.main) || weakness.length || ex.count || milestones.length || profile.recommendation
  if (!hasAny) {
    return (
      <div style={{ marginTop: 10, padding: '8px 12px', borderRadius: 8, background: token.colorFillQuaternary }}>
        <Text type="secondary" style={{ fontSize: 12 }}>{t('cpcEmpty')}</Text>
      </div>
    )
  }

  return (
    <div style={{
      marginTop: 10, padding: '10px 12px', borderRadius: 8,
      border: `1px solid ${token.colorBorderSecondary}`, background: token.colorFillQuaternary,
    }}>
      <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 8, flexWrap: 'wrap' }}>
        <Text strong style={{ fontSize: 13 }}>{t('cpcTitle')}</Text>
        <Text type="secondary" style={{ fontSize: 11 }}>{t('cpcSubtitle')}</Text>
      </div>

      <div style={{ marginTop: 6, display: 'flex', gap: 8, flexWrap: 'wrap', alignItems: 'center' }}>
        {profile.titles?.main && <Tag color="gold">🏆 {profile.titles.main}</Tag>}
        {typeof profile.total_points === 'number' && <Tag>{t('cpcPoints', { n: profile.total_points })}</Tag>}
        {profile.streak_days > 0 && <Tag color="volcano">{t('cpcStreak', { n: profile.streak_days })}</Tag>}
      </div>

      {weakness.length > 0 && (
        <div style={{ marginTop: 8 }}>
          <Text type="secondary" style={{ fontSize: 12 }}>{t('cpcWeakTitle')}</Text>
          {weakness.map((w, i) => {
            const q = w.question_count ?? w.wrong_count ?? 0
            return (
              <div key={`${w.kp}-${i}`} style={{ marginTop: 4 }}>
                <div style={{ display: 'flex', justifyContent: 'space-between', fontSize: 12, gap: 8 }}>
                  <span style={{ overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>{w.kp}</span>
                  <span style={{ color: token.colorTextSecondary, flex: 'none' }}>{t('cpcPending', { n: q })}</span>
                </div>
                <div style={{ height: 5, borderRadius: 3, background: token.colorFillSecondary, marginTop: 2 }}>
                  <div style={{ height: 5, borderRadius: 3, width: `${Math.max(6, Math.round(q / maxQ * 100))}%`, background: token.colorError }} />
                </div>
              </div>
            )
          })}
        </div>
      )}

      {ex.count > 0 && (
        <div style={{ marginTop: 8, fontSize: 12 }}>
          <Text type="secondary">{t('cpcExamAvg', { n: ex.count })}</Text>
          <Text strong>{ex.avg}%</Text>
          <span style={{ marginLeft: 6 }}>{trendIcon} {ex.trend || ''}</span>
        </div>
      )}

      {milestones.length > 0 && (
        <div style={{ marginTop: 6, fontSize: 12, color: token.colorTextSecondary }}>
          🏅 {milestones.join(' · ')}
        </div>
      )}

      {profile.recommendation && (
        <div style={{ marginTop: 6, fontSize: 12, color: token.colorTextSecondary }}>
          💡 {profile.recommendation}
        </div>
      )}
    </div>
  )
}

export default CompanionProfileCard
