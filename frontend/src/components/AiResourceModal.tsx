/** AI 生成资源弹窗（课堂清单编排台）
 *  生成 → 保存到「资源中心 · 我的资源」→ 定位到新资源 → 交给调用方加入当前环节。 */
import React, { useEffect, useState } from 'react'
import { Button, Input, InputNumber, Modal, Select, Space } from 'antd'
import { useTranslation } from 'react-i18next'
import * as resourcesApi from '../api/resources'
import { pickResources, type PickItem } from '../api/lessonList'
import { message } from '../utils/feedback'
import useSubjectOptions from '../hooks/useSubjectOptions'
import KnowledgePointSelect, { loadKnowledgePoints, type KpOption } from './KnowledgePointSelect'

type GenType = 'animation' | 'quiz' | 'practice' | 'interactive' | 'custom'

interface Props {
  open: boolean
  onClose: () => void
  defaultSubject?: string
  defaultTopic?: string
  /** 生成并保存成功后回调；由调用方决定加入环节 / 绑定知识点 */
  onCreated: (resource: PickItem) => void | Promise<void>
}

const AiResourceModal: React.FC<Props> = ({ open, onClose, defaultSubject, defaultTopic, onCreated }) => {
  const { t } = useTranslation('lessonAdmin')
  const { defaultSubject: sysDefault } = useSubjectOptions()
  const [genType, setGenType] = useState<GenType>('animation')
  const [genTopic, setGenTopic] = useState('')
  const [genSubject, setGenSubject] = useState('')
  const [genPrompt, setGenPrompt] = useState('')
  const [genCount, setGenCount] = useState(10)
  const [genBusy, setGenBusy] = useState(false)
  const [suppBusy, setSuppBusy] = useState(false)
  const [kpOptions, setKpOptions] = useState<KpOption[]>([])

  useEffect(() => {
    loadKnowledgePoints().then(setKpOptions).catch(() => { /* 手动输入仍可用 */ })
  }, [])

  useEffect(() => {
    if (!open) return
    setGenType('animation')
    setGenTopic(defaultTopic || '')
    setGenPrompt('')
    setGenCount(10)
    setGenSubject(defaultSubject || '')
  }, [open, defaultTopic, defaultSubject])

  // 学科列表是异步的：弹窗先开、默认学科后到，只补空值，不覆盖用户输入
  useEffect(() => {
    if (open && !genSubject && sysDefault) setGenSubject(sysDefault)
  }, [open, genSubject, sysDefault])

  // 选了知识点就顺带用它的学科；手输一个不在树里的主题则沿用默认学科
  const pickKp = (v: string | string[]) => {
    const name = String(Array.isArray(v) ? (v[v.length - 1] || '') : (v || '')).trim()
    setGenTopic(name)
    const sub = kpOptions.find((o) => o.value === name)?.subject
    if (sub) setGenSubject(sub)
  }

  const runSupplement = async () => {
    if (!genTopic.trim()) { message.warning(t('先选知识点或填写主题')); return }
    setSuppBusy(true)
    try {
      const { text } = await resourcesApi.aiSupplement({
        topic: genTopic.trim(), subject: genSubject || undefined, type: genType,
      })
      if (text) setGenPrompt(text)
    } catch (e: any) {
      message.error(e?.response?.data?.detail || t('AI 生成失败'))
    } finally {
      setSuppBusy(false)
    }
  }

  const run = async () => {
    if (genBusy) return
    const topic = genTopic.trim()
    if (!topic && genType !== 'custom' && genType !== 'interactive') {
      message.warning(t('先写主题或知识点')); return
    }
    if (genType === 'custom' && !genPrompt.trim()) { message.warning(t('自定义页面需要填写要求')); return }
    if (genType === 'interactive' && !topic && !genPrompt.trim()) {
      message.warning(t('先写主题或知识点')); return
    }
    setGenBusy(true)
    message.loading({ content: t('AI 正在生成资源，通常需要 30 秒～几分钟…'), key: 'ai_res', duration: 0 })
    try {
      const params: resourcesApi.AiPreviewParams = {
        type: genType,
        topic,
        subject: genSubject || undefined,
        custom_prompt: (genType === 'custom' || genType === 'interactive')
          ? (genPrompt.trim() || topic) : undefined,
        enable_media: genType === 'custom' || genType === 'interactive',
      }
      if (genType === 'quiz' || genType === 'practice') params.question_count = genCount
      const gen = await resourcesApi.aiPreviewHtml(params)
      if (!gen.html_content || gen.html_content.length < 50) throw new Error(t('AI 生成内容为空'))
      const fileName = (gen.suggested_name || topic).replace(/\.html$/i, '')
      await resourcesApi.aiSaveMultiHtml(gen.html_content, fileName, gen.html_content)
      // 保存后在「我的资源」里定位刚生成的这条（created_at 最新）
      let hit: PickItem | undefined
      for (let i = 0; i < 5 && !hit; i++) {
        const { items } = await pickResources({ type: 'html', scope: 'me', sort: 'recent', page: 1, page_size: 20 })
        hit = items.find((x) => x.title.includes(fileName) || fileName.includes(x.title)) || items[0]
        if (!hit) await new Promise((r) => setTimeout(r, 500))
      }
      if (!hit) {
        message.warning(t('资源已生成，但没能自动定位到条目，请到「资源库检索」里手动加入'))
        return
      }
      await onCreated(hit)
      onClose()
    } catch (e: any) {
      const detail = e?.response?.data?.detail || e?.message || ''
      message.error(detail ? `${t('生成失败')}：${detail}` : t('生成失败，请重试'))
    } finally {
      message.destroy('ai_res')
      setGenBusy(false)
    }
  }

  return (
    <Modal
      open={open}
      title={`✨ ${t('AI生成资源')}`}
      width={620}
      onCancel={() => { if (!genBusy) onClose() }}
      footer={[
        <Button key="cancel" disabled={genBusy} onClick={onClose}>{t('取消')}</Button>,
        <Button key="ok" type="primary" loading={genBusy} onClick={run}>{t('生成并加入')}</Button>,
      ]}
    >
      <Space orientation="vertical" size={10} style={{ width: '100%' }}>
        <div style={{ display: 'flex', gap: 8, alignItems: 'center' }}>
          <Select
            style={{ width: 160 }} value={genType}
            onChange={(v) => { setGenType(v); setGenCount(v === 'practice' ? 15 : 10) }}
            options={[
              { value: 'animation', label: t('动画讲解') },
              { value: 'quiz', label: t('互动答题') },
              { value: 'practice', label: t('章节练习') },
              { value: 'interactive', label: t('实验交互') },
              { value: 'custom', label: t('自定义页面') },
            ]}
          />
          <KnowledgePointSelect
            multiple={false}
            subject={genSubject}
            value={genTopic}
            onChange={pickKp}
            placeholder={t('知识点（可输入或下拉选择）')}
            style={{ flex: 1 }}
          />
        </div>
        {genSubject && (
          <div style={{ fontSize: 12, opacity: 0.55 }}>{t('学科')}：{genSubject}</div>
        )}
        {(genType === 'quiz' || genType === 'practice') && (
          <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
            <span style={{ fontSize: 13 }}>{t('题量')}</span>
            <InputNumber min={1} max={genType === 'practice' ? 50 : 30} value={genCount}
              onChange={(v) => setGenCount(Number(v) || 10)} />
          </div>
        )}
        {(genType === 'custom' || genType === 'interactive') && (
          <div>
            <div style={{ display: 'flex', alignItems: 'center', marginBottom: 4 }}>
              <span style={{ fontSize: 12, opacity: 0.6 }}>{t('补充要求')}</span>
              <Button size="small" type="link" loading={suppBusy}
                style={{ marginLeft: 'auto', padding: 0, height: 'auto' }}
                onClick={runSupplement}>✨ {t('AI 生成')}</Button>
            </div>
            <Input.TextArea rows={3} value={genPrompt} onChange={(e) => setGenPrompt(e.target.value)}
              placeholder={t('补充要求：希望学生看到什么、怎么交互（自定义页面必填）')} maxLength={600} />
          </div>
        )}
        <div style={{ fontSize: 12, opacity: 0.55 }}>
          {t('生成会保存到「资源中心 · 我的资源」，并直接加入当前环节；通常需要 30 秒～几分钟。')}
        </div>
      </Space>
    </Modal>
  )
}

export default AiResourceModal
