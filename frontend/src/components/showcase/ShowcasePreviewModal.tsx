import { useTranslation } from 'react-i18next'
import React, { useEffect, useState } from 'react'
import { Button, Descriptions, Divider, Input, Modal, Space, Tag, Typography } from 'antd'
import { EditOutlined, EyeOutlined, ReloadOutlined, RobotOutlined, SaveOutlined } from '@ant-design/icons'
import { message } from '../../utils/feedback'
import { useAuthStore } from '../../stores/authStore'
import { generateShowcaseCitation, saveShowcaseCitation } from '../../api/showcase'
import type { ShowcaseCard } from '../../api/showcase'
import LikeButton from './LikeButton'

const { Text } = Typography

const COLOR_MAP: Record<string, string> = {
  lime: '#a0d911', green: '#52c41a', cyan: '#13c2c2',
  blue: '#1677ff', geekblue: '#2f54eb', purple: '#722ed1',
  magenta: '#eb2f96', gold: '#faad14', orange: '#fa8c16',
  volcano: '#fa541c', red: '#f5222d', default: '#d9d9d9',
}

interface Props {
  card: ShowcaseCard | null;
  open: boolean;
  onClose: () => void;
  onLikeChange: (id: number, liked: boolean, count: number) => void;
  onCitationChange?: (id: number, citation: string) => void;
}

const ShowcasePreviewModal: React.FC<Props> = ({ card, open, onClose, onLikeChange, onCitationChange }) => {
  const { t } = useTranslation('dashboard')
  const user = useAuthStore((s) => s.user)
  const isTeacher = user?.role === 'admin' || user?.role === 'teacher'
  const [citation, setCitation] = useState(card?.ai_citation || '')
  const [draft, setDraft] = useState(card?.ai_citation || '')
  const [editing, setEditing] = useState(false)
  const [genLoading, setGenLoading] = useState(false)
  const [saveLoading, setSaveLoading] = useState(false)

  useEffect(() => {
    setCitation(card?.ai_citation || '')
    setDraft(card?.ai_citation || '')
    setEditing(false)
  }, [card?.id, card?.ai_citation])

  const handleGenerate = async () => {
    if (!card) return
    setGenLoading(true)
    try {
      const res = await generateShowcaseCitation(card.id)
      setDraft(res.citation || '')
      setEditing(true)
    } catch (e: any) {
      message.error(String(e?.response?.data?.detail || t('scAiCitationFailed')))
    } finally {
      setGenLoading(false)
    }
  }

  const handleSave = async () => {
    if (!card) return
    setSaveLoading(true)
    try {
      await saveShowcaseCitation(card.id, draft)
      const text = draft.trim()
      setCitation(text)
      onCitationChange?.(card.id, text)
      setEditing(false)
      message.success(t('scAiCitationSaved'))
    } catch (e: any) {
      message.error(String(e?.response?.data?.detail || t('scAiCitationFailed')))
    } finally {
      setSaveLoading(false)
    }
  }

  if (!card) return null
  const { snapshot_data } = card
  if (!snapshot_data) return null

  const { main_title, progress, subject_titles, badges, total_points } = snapshot_data
  const color = COLOR_MAP[main_title.color] || '#d9d9d9'
  const unlockedBadges = badges.filter((b) => b.unlocked)

  return (
    <Modal
      title={
        <span style={{ fontSize: 18 }}>
          {main_title.emoji} {card.student_name} · {t('scHonorArchive')}
        </span>
      }
      open={open}
      onCancel={onClose}
      footer={null}
      width={560}
    >
      <div style={{ textAlign: 'center', marginBottom: 16 }}>
        <Tag color={main_title.color !== 'default' ? main_title.color : undefined}
          style={{ fontSize: 16, padding: '4px 16px', borderRadius: 12 }}>
          Lv.{main_title.level} {main_title.emoji} {main_title.name}
        </Tag>
        <div style={{ marginTop: 4, color: '#888', fontSize: 13 }}>
          {card.grade} · {card.class_name || card.snapshot_data?.student_info?.class}
        </div>
      </div>

      {(citation || isTeacher) && (
        <div style={{ marginBottom: 14, padding: '10px 12px', borderRadius: 10, background: 'rgba(250,173,20,0.08)', border: '1px dashed rgba(250,173,20,0.45)' }}>
          <div style={{ fontSize: 12, fontWeight: 600, color: '#ad6800', marginBottom: 6 }}>
            🏅 {t('scAiCitation')}
          </div>
          {editing ? (
            <>
              <Input.TextArea
                value={draft}
                onChange={(e) => setDraft(e.target.value)}
                maxLength={200}
                autoSize={{ minRows: 2, maxRows: 5 }}
                placeholder={t('scAiCitationPlaceholder')}
              />
              <Space style={{ marginTop: 8 }}>
                <Button type="primary" size="small" icon={<SaveOutlined />} loading={saveLoading} onClick={handleSave}>
                  {t('scAiCitationSave')}
                </Button>
                <Button size="small" onClick={() => { setDraft(citation); setEditing(false) }}>
                  {t('scAiCitationCancel')}
                </Button>
              </Space>
            </>
          ) : citation ? (
            <>
              <div style={{ fontSize: 14, lineHeight: 1.7, color: '#614700' }}>“{citation}”</div>
              {isTeacher && (
                <Space style={{ marginTop: 6 }}>
                  <Button size="small" icon={<EditOutlined />} onClick={() => { setDraft(citation); setEditing(true) }}>
                    {t('scAiCitationEdit')}
                  </Button>
                  <Button size="small" icon={<ReloadOutlined />} loading={genLoading} onClick={handleGenerate}>
                    {t('scAiCitationRegenerate')}
                  </Button>
                </Space>
              )}
            </>
          ) : (
            <Button size="small" icon={<RobotOutlined />} loading={genLoading} onClick={handleGenerate}>
              {t('scAiCitationGenerate')}
            </Button>
          )}
        </div>
      )}

      <Descriptions column={2} size="small" bordered>
        <Descriptions.Item label={t('scTotalPoints')} span={2}>
          <span style={{ fontSize: 24, fontWeight: 700, color }}>{total_points.toLocaleString()}</span>
          <span style={{ marginLeft: 8, color: '#999' }}>{t('scPointsUnit')}</span>
        </Descriptions.Item>
        {progress?.next && (
          <Descriptions.Item label={t('scNextLevel')} span={2}>
            {progress.next.emoji} {progress.next.name}{t('scNeedPoints', { count: progress.points_needed })}
          </Descriptions.Item>
        )}
        <Descriptions.Item label={t('scBadges')} span={2}>
          {unlockedBadges.length > 0 ? (
            <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
              {unlockedBadges.map((b) => (
                <Tag key={b.badge_id} style={{ fontSize: 13, padding: '2px 8px' }}>
                  {b.icon} {b.name}
                </Tag>
              ))}
            </div>
          ) : (
            <Text type="secondary">{t('scNone')}</Text>
          )}
        </Descriptions.Item>
        <Descriptions.Item label={t('scSubjectTitles')} span={2}>
          {subject_titles?.length > 0 ? (
            <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap' }}>
              {subject_titles.map((st) => (
                <Tag key={st.subject} color={st.color !== 'default' ? st.color : undefined}>
                  {st.emoji || '📚'} Lv.{st.level} {st.name}
                </Tag>
              ))}
            </div>
          ) : (
            <Text type="secondary">{t('scNone')}</Text>
          )}
        </Descriptions.Item>
      </Descriptions>

      <Divider />

      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
        <LikeButton
          showcaseId={card.id}
          liked={card.liked}
          count={card.like_count}
          onLikeChange={(liked, count) => onLikeChange(card.id, liked, count)}
        />
        <span style={{ color: '#888' }}>
          <EyeOutlined style={{ marginRight: 4 }} />
          {t('scViews', { count: card.view_count })}
        </span>
      </div>
    </Modal>
  )
}

export default ShowcasePreviewModal
