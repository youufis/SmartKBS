import React, { useCallback, useEffect, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { Card, Typography, Switch, Input, Button, Space, Spin, Tag, Alert, Radio, Row, Col, Divider, theme, Select, Popconfirm, DatePicker } from 'antd'
import { message } from '../utils/feedback'
import { ArrowLeftOutlined, ReloadOutlined, CheckOutlined } from '@ant-design/icons'
import { useTranslation } from 'react-i18next'
import dayjs, { type Dayjs } from 'dayjs'
import AiRuntimeChips from '../components/AiRuntimeChips'
import { useCompanionStore } from '../stores/companionStore'
import * as companionApi from '../api/companion'
import type { CompanionGoal } from '../api/companion'
const { Title, Text, Paragraph } = Typography

const AVATAR_MAP: Record<string, string> = {
  encouraging: '🌟',
  rigorous: '📐',
  humorous: '😄',
}

const CompanionSettings: React.FC = () => {
  const { t, i18n } = useTranslation('system')
  // 人格实时预览的示例文案（原来写死中文，现在走 i18n）
  const PREVIEW_TEXT: Record<string, string> = {
    encouraging: t('previewEncouraging'),
    rigorous: t('previewRigorous'),
    humorous: t('previewHumorous'),
  }
  const { token } = theme.useToken()
  const navigate = useNavigate()
  const { config, loadConfig, loadProfile, updateConfig, refreshProfile, profile } = useCompanionStore()

  const [loading, setLoading] = useState(false)
  const [saving, setSaving] = useState(false)
  const [enabled, setEnabled] = useState(true)
  const [personality, setPersonality] = useState('encouraging')
  const [companionName, setCompanionName] = useState('小智')
  // B6d：唤醒时间（之前不推问候）+ 分类型推送开关（旧页面只有总开关，这两个字段有列无 UI）
  const [wakeupTime, setWakeupTime] = useState('08:00')
  const [pushPrefs, setPushPrefs] = useState({ morning: true, reminder: true, achievement: true })
  // P2 · 学伴目标闭环：学生自设目标（最多 3 个进行中）
  const [goals, setGoals] = useState<CompanionGoal[]>([])
  const [goalDraft, setGoalDraft] = useState({ title: '', metric: 'exam_rate', target: '', due: '' })
  const [goalBusy, setGoalBusy] = useState(false)
  const reloadGoals = useCallback(() => {
    companionApi.getGoals().then((d) => setGoals(d.goals || [])).catch(() => {})
  }, [])

  useEffect(() => {
    setLoading(true)
    Promise.all([loadConfig(), loadProfile()]).finally(() => setLoading(false))
    reloadGoals()
  }, [loadConfig, loadProfile, reloadGoals])

  useEffect(() => {
    if (config) {
      setEnabled(config.enabled ?? true)
      setPersonality(config.personality || 'encouraging')
      setCompanionName(config.companion_name || '小智')
      setWakeupTime(config.wakeup_time || '08:00')
      setPushPrefs({
        morning: config.push_prefs?.morning ?? true,
        reminder: config.push_prefs?.reminder ?? true,
        achievement: config.push_prefs?.achievement ?? true,
      })
    }
  }, [config])

  // 开关拨了也要算「未保存」（旧实现漏了 enabled → 拨完开关不提示未保存）
  const hasChanges = enabled !== (config?.enabled ?? true)
    || personality !== (config?.personality || 'encouraging')
    || companionName !== (config?.companion_name || '小智')
    || wakeupTime !== (config?.wakeup_time || '08:00')
    || pushPrefs.morning !== (config?.push_prefs?.morning ?? true)
    || pushPrefs.reminder !== (config?.push_prefs?.reminder ?? true)
    || pushPrefs.achievement !== (config?.push_prefs?.achievement ?? true)

  const handleSave = async () => {
    if (!companionName.trim() || companionName.trim().length > 10) {
      return
    }
    setSaving(true)
    try {
      await updateConfig({
        enabled, personality, companion_name: companionName.trim(),
        wakeup_time: wakeupTime, push_prefs: pushPrefs,
      })
    } catch (e: any) {
      message.error(e?.response?.data?.detail || e?.message || t('saveFailed'))
    } finally {
      setSaving(false)
    }
  }

  const handleRefresh = async () => {
    try {
      await refreshProfile()
    } catch { /* ignore */ }
  }

  // ── P2 · 学伴目标 ──
  const GOAL_METRICS = [
    { value: 'exam_rate', label: t('goalMetricExamRate'), hint: t('goalHintExamRate'), unit: '%' },
    { value: 'wrong_pending', label: t('goalMetricWrongPending'), hint: t('goalHintWrongPending'), unit: t('goalUnitWrong') },
    { value: 'streak', label: t('goalMetricStreak'), hint: t('goalHintStreak'), unit: t('goalUnitStreak') },
    { value: 'manual', label: t('goalMetricManual'), hint: t('goalHintManual'), unit: '' },
  ]
  const metricMeta = (m: string) => GOAL_METRICS.find((x) => x.value === m) || GOAL_METRICS[3]
  // 进度单位（进度里的 unit 由后端按中文给，这里按指标重新本地化）
  const unitOf = (metric: string) => (metric === 'exam_rate' ? '%' : metric === 'wrong_pending' ? t('goalUnitWrong') : metric === 'streak' ? t('goalUnitStreak') : '')

  const handleAddGoal = async () => {
    const title = goalDraft.title.trim()
    if (!title) { message.warning(t('goalNeedTitle')); return }
    if (goalDraft.metric !== 'manual' && !(Number(goalDraft.target) > 0)) { message.warning(t('goalNeedTarget')); return }
    setGoalBusy(true)
    try {
      await companionApi.createGoal({
        title, metric: goalDraft.metric,
        target_value: goalDraft.metric === 'manual' ? 1 : Number(goalDraft.target),
        due_date: goalDraft.due || '',
      })
      setGoalDraft({ title: '', metric: 'exam_rate', target: '', due: '' })
      reloadGoals()
      message.success(t('goalAdded'))
    } catch (e: any) {
      message.error(e?.response?.data?.detail || e?.message || t('goalAddFail'))
    } finally { setGoalBusy(false) }
  }
  const handleGoalAction = async (id: number, action: string) => {
    try { await companionApi.updateGoal(id, { action }); reloadGoals() }
    catch (e: any) { message.error(e?.response?.data?.detail || t('goalOpFail')) }
  }
  const handleGoalDelete = async (id: number) => {
    try { await companionApi.deleteGoal(id); reloadGoals() }
    catch { message.error(t('goalDelFail')) }
  }

  if (loading) {
    return (
      <div style={{ display: 'flex', justifyContent: 'center', alignItems: 'center', height: '60vh' }}>
        <Spin size="large" description={t('loading')} />
      </div>
    )
  }

  return (
    <Card style={{ borderRadius: 8 }}>
      {/* ── 顶部导航 ── */}
      <div style={{ display: 'flex', alignItems: 'center', gap: 12, marginBottom: 16 }}>
        <Button type="text" icon={<ArrowLeftOutlined />} onClick={() => navigate('/chat?companion=1')}>
          {t('back')}
        </Button>
        <Divider type="vertical" />
        <span style={{ fontSize: 20 }}>🧠</span>
        <Title level={4} style={{ margin: 0 }}>{t('aiCompanionSettings')}</Title>
        {/* 学伴/助手实际吃的就是这条链路，配置页直接标出来 */}
        <AiRuntimeChips density="compact" />
      </div>

      <Row gutter={[16, 16]}>
        {/* ═══ 左栏：设置项 ═══ */}
        <Col xs={24} md={14}>
          {/* ── 启用开关 ── */}
          <Card size="small" style={{ marginBottom: 16 }}>
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
              <div>
                <Text strong>{t('enableAiCompanion')}</Text>
                <br />
                <Text type="secondary" style={{ fontSize: 12 }}>
                  {t('enableAiCompanionDesc')}
                </Text>
              </div>
              <Switch checked={enabled} onChange={setEnabled} checkedChildren={t('enabled')} unCheckedChildren={t('disabled')} />
            </div>
          </Card>

          {/* ── 学伴名称 ── */}
          <Card size="small" style={{ marginBottom: 16 }}>
            <Text strong>{t('companionName')}</Text>
            <Text type="secondary" style={{ fontSize: 12, marginLeft: 8 }}>{t('charLimit1to10')}</Text>
            <Input
              value={companionName}
              onChange={(e) => setCompanionName(e.target.value)}
              maxLength={10} showCount
              style={{ marginTop: 8 }}
              prefix="🧠" placeholder={t('companionNamePlaceholder')}
            />
          </Card>

          {/* ── 唤醒时间 + 分类型推送开关（B6d） ── */}
          <Card size="small" style={{ marginBottom: 16 }}>
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 12, flexWrap: 'wrap' }}>
              <div>
                <Text strong>{t('wakeupTime', { defaultValue: '每日唤醒时间' })}</Text>
                <br />
                <Text type="secondary" style={{ fontSize: 12 }}>
                  {t('wakeupTimeDesc', { defaultValue: '这个时间之前不会发问候推送；到点后首次进入平台时送达' })}
                </Text>
              </div>
              <input
                type="time"
                aria-label={t('wakeupTime', { defaultValue: '每日唤醒时间' })}
                value={wakeupTime}
                onChange={(e) => setWakeupTime(e.target.value || '08:00')}
                style={{
                  fontSize: 14, padding: '4px 8px', borderRadius: 6,
                  border: `1px solid ${token.colorBorder}`, background: token.colorBgContainer,
                  color: token.colorText,
                }}
              />
            </div>
            <Divider style={{ margin: '12px 0' }} />
            <Text strong>{t('pushPrefsTitle', { defaultValue: '主动推送' })}</Text>
            <div style={{ marginTop: 8, display: 'flex', flexDirection: 'column', gap: 8 }}>
              {([
                { key: 'morning' as const, label: t('pushPrefMorning', { defaultValue: '每日问候' }), desc: t('pushPrefMorningDesc', { defaultValue: '到点后的第一次进入，送一条今日待办与鼓励' }) },
                { key: 'reminder' as const, label: t('pushPrefReminder', { defaultValue: '薄弱点提醒' }), desc: t('pushPrefReminderDesc', { defaultValue: '待巩固错题≥3 道的知识点，同一知识点 7 天最多提醒一次' }) },
                { key: 'achievement' as const, label: t('pushPrefAchievement', { defaultValue: '成就与考试结果' }), desc: t('pushPrefAchievementDesc', { defaultValue: '称号升级、里程碑、考试成绩分析' }) },
              ]).map((p) => (
                <div key={p.key} style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 12 }}>
                  <div>
                    <Text style={{ fontSize: 13 }}>{p.label}</Text>
                    <br />
                    <Text type="secondary" style={{ fontSize: 12 }}>{p.desc}</Text>
                  </div>
                  <Switch
                    size="small"
                    checked={pushPrefs[p.key]}
                    onChange={(v) => setPushPrefs((prev) => ({ ...prev, [p.key]: v }))}
                  />
                </div>
              ))}
            </div>
          </Card>

          {/* ── 学伴人格 ── */}
          <Card size="small" style={{ marginBottom: 16 }}>
            <Text strong>{t('companionPersonality')}</Text>
            <Text type="secondary" style={{ fontSize: 12, marginLeft: 8 }}>{t('personalityDesc')}</Text>
            <div style={{ marginTop: 10 }}>
              <Radio.Group value={personality} onChange={(e) => setPersonality(e.target.value)} style={{ width: '100%' }}>
                <Space orientation="vertical" style={{ width: '100%' }} size={8}>
                  {[
                    { value: 'encouraging', emoji: '🎉', label: t('encouraging'), desc: t('encouragingDesc') },
                    { value: 'rigorous', emoji: '📐', label: t('rigorous'), desc: t('rigorousDesc') },
                    { value: 'humorous', emoji: '😄', label: t('humorous'), desc: t('humorousDesc') },
                  ].map((p) => (
                    <Radio
                      key={p.value} value={p.value}
                      style={{
                        display: 'flex', alignItems: 'center', padding: '10px 14px', width: '100%',
                        borderRadius: 10,
                        border: personality === p.value ? `2px solid ${token.colorPrimary}` : `1px solid ${token.colorBorderSecondary}`,
                        background: personality === p.value ? token.colorPrimaryBg : token.colorBgContainer,
                        transition: 'all 0.2s',
                      }}
                    >
                      <div style={{ display: 'flex', alignItems: 'center', gap: 10, width: '100%' }}>
                        <span style={{ fontSize: 24 }}>{p.emoji}</span>
                        <div>
                          <Text strong style={{ fontSize: 14 }}>{p.label}</Text>
                          <Paragraph type="secondary" style={{ fontSize: 12, margin: 0 }}>{p.desc}</Paragraph>
                        </div>
                      </div>
                    </Radio>
                  ))}
                </Space>
              </Radio.Group>
            </div>
          </Card>

          {/* ── 人格实时预览 ── */}
          <Card
            size="small"
            style={{
              marginBottom: 16,
              backgroundColor: token.colorBgContainer,
              backgroundImage: 'linear-gradient(135deg, rgba(102,126,234,0.07), rgba(118,75,162,0.05))',
              border: `1px solid ${token.colorBorderSecondary}`,
            }}
          >
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 12 }}>
              <Text strong style={{ color: token.colorPrimary }}>👁️ {t('personalityPreview')}</Text>
              {hasChanges && <Text type="warning" style={{ fontSize: 11 }}>⚡ {t('unsavedChanges')}</Text>}
            </div>
            <div style={{ display: 'flex', alignItems: 'flex-start', gap: 10 }}>
              <div style={{
                width: 44, height: 44, borderRadius: '50%',
                background: 'linear-gradient(135deg, #667eea, #764ba2)',
                display: 'flex', alignItems: 'center', justifyContent: 'center',
                fontSize: 22, flexShrink: 0,
                boxShadow: '0 2px 8px rgba(102,126,234,0.3)',
              }}>
                {AVATAR_MAP[personality] || '🧠'}
              </div>
              <div style={{
                flex: 1, padding: '10px 14px', borderRadius: '16px 16px 16px 4px',
                background: token.colorBgElevated, border: `1px solid ${token.colorBorderSecondary}`,
                boxShadow: '0 2px 8px rgba(102,126,234,0.08)',
                fontSize: 13, lineHeight: 1.6, color: 'var(--text-primary)',
              }}>
                {PREVIEW_TEXT[personality]}
              </div>
            </div>
          </Card>

          {/* ── P2 · 学习目标（学生自设；最多 3 个进行中；不排名不惩罚） ── */}
          <Card size="small" style={{ marginBottom: 16 }}>
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
              <Text strong>{t('goalCardTitle')}</Text>
              <Text type="secondary" style={{ fontSize: 12 }}>{t('goalCardHint')}</Text>
            </div>
            <div style={{ marginTop: 10 }}>
              {goals.length === 0 && (
                <Text type="secondary" style={{ fontSize: 12 }}>{t('goalEmpty')}</Text>
              )}
              {goals.map((g) => {
                const pr = g.progress || { current: 0, target: 0, pct: 0, achieved: false, unit: '' }
                const done = g.status === 'done'
                const dropped = g.status === 'dropped'
                return (
                  <div key={g.id} style={{
                    padding: '8px 10px', borderRadius: 8, marginTop: 6,
                    border: `1px solid ${token.colorBorderSecondary}`,
                    opacity: dropped ? 0.55 : 1,
                  }}>
                    <div style={{ display: 'flex', justifyContent: 'space-between', gap: 8, alignItems: 'center' }}>
                      <Text strong style={{ fontSize: 13 }}>{g.title}</Text>
                      <Space size={4}>
                        {g.status === 'active' && !pr.achieved && (
                          <Button size="small" type="text" onClick={() => handleGoalAction(g.id, 'drop')}>{t('goalDrop')}</Button>
                        )}
                        {g.status === 'active' && (
                          <Button size="small" type="primary" ghost onClick={() => handleGoalAction(g.id, 'done')}>{t('goalDone')}</Button>
                        )}
                        {done && <Tag color="success">{t('goalAchieved')}</Tag>}
                        {dropped && (
                          <Button size="small" type="text" onClick={() => handleGoalAction(g.id, 'reopen')}>{t('goalReopen')}</Button>
                        )}
                        <Popconfirm title={t('goalDeleteConfirm')} onConfirm={() => handleGoalDelete(g.id)}>
                          <Button size="small" type="text" danger>{t('goalDelete')}</Button>
                        </Popconfirm>
                      </Space>
                    </div>
                    {g.metric !== 'manual' && (
                      <div style={{ marginTop: 4 }}>
                        <div style={{ height: 6, background: token.colorFillSecondary, borderRadius: 3 }}>
                          <div style={{ height: 6, width: `${Math.max(3, Math.min(100, pr.pct))}%`, borderRadius: 3, background: pr.achieved ? '#52c41a' : token.colorPrimary }} />
                        </div>
                        <Text type="secondary" style={{ fontSize: 11 }}>
                          {t('goalCurrentTarget', { current: pr.current, unit: unitOf(g.metric), target: pr.target })}
                          {g.due_date ? ' · ' + t('goalDueOn', { date: g.due_date }) : ''}
                          {pr.achieved ? t('goalReachedHint') : ''}
                        </Text>
                      </div>
                    )}
                    {g.metric === 'manual' && g.due_date && (
                      <Text type="secondary" style={{ fontSize: 11 }}>{t('goalDueOn', { date: g.due_date })}</Text>
                    )}
                  </div>
                )
              })}
            </div>
            <Divider style={{ margin: '10px 0' }} />
            <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap', alignItems: 'center' }}>
              <Input style={{ width: 200 }} maxLength={30} placeholder={t('goalTitlePlaceholder')}
                value={goalDraft.title} onChange={(e) => setGoalDraft({ ...goalDraft, title: e.target.value })} />
              <Select style={{ width: 150 }} value={goalDraft.metric}
                options={GOAL_METRICS.map((m) => ({ value: m.value, label: m.label }))}
                onChange={(v) => setGoalDraft({ ...goalDraft, metric: v })} />
              {goalDraft.metric !== 'manual' && (
                <Input style={{ width: 110 }} type="number" placeholder={metricMeta(goalDraft.metric).unit ? t('goalTargetPlaceholder', { unit: metricMeta(goalDraft.metric).unit }) : t('goalTargetPlain')}
                  value={goalDraft.target} onChange={(e) => setGoalDraft({ ...goalDraft, target: e.target.value })} />
              )}
              <DatePicker
                style={{ width: 160 }}
                placeholder={t('goalDuePlaceholder')}
                allowClear
                // 中文显示「YYYY年MM月DD日」，英文显示「YYYY-MM-DD」；提交给后端的仍是 YYYY-MM-DD
                format={i18n.language?.startsWith('en') ? 'YYYY-MM-DD' : 'YYYY年MM月DD日'}
                value={goalDraft.due ? dayjs(goalDraft.due) : null}
                onChange={(d: Dayjs | null) => setGoalDraft({ ...goalDraft, due: d ? d.format('YYYY-MM-DD') : '' })}
              />
              <Button type="primary" loading={goalBusy} onClick={handleAddGoal}>{t('goalAdd')}</Button>
            </div>
            <div style={{ marginTop: 6 }}>
              <Text type="secondary" style={{ fontSize: 12 }}>{t('goalTip', { hint: metricMeta(goalDraft.metric).hint })}</Text>
            </div>
          </Card>

          {/* ── 操作按钮 ── */}
          <div style={{ display: 'flex', gap: 10, flexWrap: 'wrap' }}>
            <Button
              type="primary" onClick={handleSave} loading={saving}
              icon={<CheckOutlined />} size="large"
              style={hasChanges ? { background: 'linear-gradient(135deg, #667eea, #764ba2)', borderColor: 'transparent' } : {}}
            >
              {t('saveSettings')}
            </Button>
            <Button icon={<ReloadOutlined />} onClick={handleRefresh} size="large">
              {t('refreshProfile')}
            </Button>
          </div>
        </Col>

        {/* ═══ 右栏：画像预览 ═══ */}
        <Col xs={24} md={10}>
          <Card
            title={<span style={{ fontSize: 14 }}>📊 {t('currentLearningProfile')}</span>}
            size="small"
            style={{
              backgroundColor: token.colorBgContainer,
              backgroundImage: 'linear-gradient(180deg, rgba(102,126,234,0.06), rgba(0,0,0,0) 160px)',
              border: `1px solid ${token.colorBorderSecondary}`,
              position: 'sticky', top: 16,
            }}
          >
            {profile ? (
              <>
                {/* 称号与积分 */}
                <div style={{ textAlign: 'center', marginBottom: 16 }}>
                  <span style={{ fontSize: 40 }}>{profile.titles?.main === '初窥门径' ? '🥚' : '🏆'}</span>
                  <div style={{ fontWeight: 600, fontSize: 16, marginTop: 4 }}>{profile.titles?.main || t('companionDefaultTitle')}</div>
                  <div style={{ display: 'flex', justifyContent: 'center', gap: 8, marginTop: 4 }}>
                    <Tag color="orange">⭐ {profile.total_points || 0} {t('points')}</Tag>
                    {profile.streak_days > 0 && <Tag color="red">{t('companionStreakDays', { count: profile.streak_days })}</Tag>}
                  </div>
                </div>

                <Divider style={{ margin: '8px 0' }} />

                {/* 薄弱知识点 */}
                {profile.weakness && profile.weakness.length > 0 && (
                  <div style={{ marginBottom: 12 }}>
                    <Text type="danger" style={{ fontSize: 12, fontWeight: 600 }}>⚠️ {t('weakness')}</Text>
                    <div style={{ marginTop: 4 }}>
                      {profile.weakness.slice(0, 3).map((w, i) => (
                        <div key={i} style={{
                          fontSize: 12, padding: '4px 8px', marginTop: 4,
                          background: token.colorErrorBg, borderRadius: 6,
                        }}>
                          {w.kp} <Tag color="error" style={{ fontSize: 10 }}>{t('wrongCount', { count: w.wrong_count })}</Tag>
                        </div>
                      ))}
                    </div>
                  </div>
                )}

                {/* 考试趋势 */}
                {profile.recent_exams && profile.recent_exams.count > 0 && (
                  <div style={{ marginBottom: 12 }}>
                    <Text style={{ fontSize: 12, fontWeight: 600 }}>📈 {t('examTrend')}</Text>
                    <div style={{ marginTop: 4, fontSize: 13 }}>
                      {t('companionExamAvg', { n: profile.recent_exams.count })} <Text strong>{profile.recent_exams.avg}%</Text>
                      <span style={{ marginLeft: 8 }}>
                        {profile.recent_exams.trend === '上升' ? '📈' : profile.recent_exams.trend === '下降' ? '📉' : '➡️'}
                        <Text style={{ color: profile.recent_exams.trend === '上升' ? '#52c41a' : profile.recent_exams.trend === '下降' ? '#ff4d4f' : '#999' }}>
                          {profile.recent_exams.trend}
                        </Text>
                      </span>
                    </div>
                  </div>
                )}

                {/* 里程碑 */}
                {profile.milestones && profile.milestones.length > 0 && (
                  <div style={{ marginBottom: 12 }}>
                    <Text style={{ fontSize: 12, fontWeight: 600 }}>🏅 {t('recentAchievements')}</Text>
                    {profile.milestones.slice(0, 2).map((m, i) => (
                      <div key={i} style={{ fontSize: 12, marginTop: 4, color: 'var(--text-secondary)' }}>• {m}</div>
                    ))}
                  </div>
                )}

                {/* 学习建议 */}
                {profile.recommendation && (
                  <Alert
                    type="info"
                    showIcon
                    title={`💡 ${t('companionSuggestion')}`}
                    description={profile.recommendation}
                    style={{ fontSize: 12 }}
                  />
                )}
              </>
            ) : (
              <div style={{ textAlign: 'center', padding: '24px 0', color: 'var(--text-tertiary)' }}>
                <Spin size="small" />
                <div style={{ marginTop: 8 }}>{t('noProfileData')}</div>
              </div>
            )}
          </Card>
        </Col>
      </Row>
    </Card>
  )
}

export default CompanionSettings
