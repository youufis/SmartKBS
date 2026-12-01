/** 互动课堂 · AI 辅助写需求。
 *  老师普遍卡在"对着空框不知道怎么写才让云端生成得准"，这里用系统配置的本地大模型
 *  把一句话想法扩写（draft）或把已有草稿润色（polish）成规范需求描述。
 *  注意：这一步不消耗 OpenMAIC 云端额度，产物只是文本，老师确认后才提交生成。 */
import { useEffect, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { Alert, Button, Checkbox, Input, Modal, Segmented, Space, Tooltip, Typography } from 'antd'
import { ThunderboltOutlined } from '@ant-design/icons'
import { message } from '../../utils/feedback'
import { openmaicApi } from '../../api/openmaic'

const { Text } = Typography

export interface Props {
  open: boolean
  /** 需求框里的现有内容：非空时默认走"润色" */
  seed: string
  /** 当前选中的课型模板 key（new/exercise/review/lab），空则不提示课型 */
  template: string
  onClose: () => void
  onUse: (text: string) => void
}

export default function RequirementAssistModal({ open, seed, template, onClose, onUse }: Props) {
  const { t } = useTranslation('openmaic')
  const [mode, setMode] = useState<'draft' | 'polish'>('draft')
  const [idea, setIdea] = useState('')
  const [withKb, setWithKb] = useState(false)
  const [busy, setBusy] = useState(false)
  const [result, setResult] = useState('')
  const [error, setError] = useState('')

  // 每次打开都按当前草稿重置：有内容就默认润色，空着就默认起草
  useEffect(() => {
    if (!open) return
    setIdea(seed || '')
    setMode((seed || '').trim().length >= 4 ? 'polish' : 'draft')
    setResult('')
    setError('')
  }, [open, seed])

  const run = async () => {
    const text = idea.trim()
    if (text.length < 2) { message.warning(t('assistNeedIdea', '先写一句想法：讲什么、给谁上')); return }
    setBusy(true)
    setError('')
    try {
      const r = await openmaicApi.assist({ mode, idea: text, template, with_kb: withKb })
      setResult(r.requirement || '')
      if (!r.requirement) setError(t('assistEmpty', 'AI 没给出可用内容，请重试'))
    } catch (e: any) {
      setError(String(e?.response?.data?.detail || e?.message || t('assistFail', 'AI 辅助失败')))
    } finally { setBusy(false) }
  }

  const use = () => {
    if (!result) return
    onUse(result)
    message.success(t('assistApplied', '已填入需求描述，可继续修改'))
    onClose()
  }

  return (
    <Modal
      open={open}
      onCancel={onClose}
      title={t('assistTitle', 'AI 辅助写课堂需求')}
      width={620}
      footer={[
        <Button key="again" onClick={run} loading={busy} icon={<ThunderboltOutlined />}>
          {result ? t('assistAgain', '换一个说法') : t('assistRun', '生成')}
        </Button>,
        <Button key="cancel" onClick={onClose}>{t('cancel', '取消')}</Button>,
        <Button key="use" type="primary" disabled={!result || busy} onClick={use}>
          {t('assistUse', '填入需求描述')}
        </Button>,
      ]}
    >
      <Space direction="vertical" size={10} style={{ width: '100%' }}>
        <Segmented
          value={mode}
          onChange={v => setMode(v as 'draft' | 'polish')}
          options={[
            { value: 'draft', label: t('assistDraft', '从一句话想法起草') },
            { value: 'polish', label: t('assistPolish', '润色我写的') },
          ]}
        />

        <div>
          <Text type="secondary" style={{ fontSize: 12 }}>
            {mode === 'draft'
              ? t('assistHintDraft', '随手写就行：学科/知识点、年级、想讲透什么、要不要随堂检测')
              : t('assistHintPolish', '把你写的原话贴在这里，AI 只补全结构、不改动你的本意')}
          </Text>
          <Input.TextArea
            rows={4}
            value={idea}
            maxLength={1200}
            style={{ marginTop: 4 }}
            placeholder={t('assistPh', '例：高一信息技术，数据、信息与知识第一节，想让学生分清数据信息和知识，随堂来两道判断题')}
            onChange={e => setIdea(e.target.value)}
          />
        </div>

        <Tooltip title={t('assistKbTip', '先检索你的教材知识库再写，知识点表述更贴教材，但会慢十几秒')}>
          <Checkbox checked={withKb} onChange={e => setWithKb(e.target.checked)}>
            <span style={{ fontSize: 13 }}>{t('assistKb', '结合我的教材知识库')}</span>
          </Checkbox>
        </Tooltip>

        {error && <Alert type="error" showIcon message={error} />}

        {busy && !result && (
          <Text type="secondary" style={{ fontSize: 12 }}>{t('assistBusy', '正在写，稍等…')}</Text>
        )}

        {result && (
          <div style={{
            border: '1px solid rgba(0,0,0,.1)', borderRadius: 6, padding: '10px 12px',
            background: 'rgba(0,0,0,.02)', fontSize: 13, lineHeight: 1.75, maxHeight: '30vh', overflow: 'auto',
          }}>
            {result}
            <div style={{ marginTop: 6 }}>
              <Text type="secondary" style={{ fontSize: 12 }}>
                {t('assistChars', '{{n}} 字 · 提交前请核对年级与教材版本', { n: result.length })}
              </Text>
            </div>
          </div>
        )}
      </Space>
    </Modal>
  )
}