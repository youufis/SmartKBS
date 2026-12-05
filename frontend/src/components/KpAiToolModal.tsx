/** 知识点工具弹窗：在课堂清单编排台里直接生成课件/练习并加入当前环节 */
import React, { useEffect, useState } from 'react'
import { Button, Modal, Space } from 'antd'
import {
  FileOutlined, FormOutlined,
} from '@ant-design/icons'
import { useTranslation } from 'react-i18next'
import apiClient from '../api/client'
import { pollAiTask } from '../api/aiTask'
import { pickResources, type PickItem } from '../api/lessonList'
import { message } from '../utils/feedback'
import KnowledgePointSelect, { loadKnowledgePoints, type KpOption } from './KnowledgePointSelect'
import useSubjectOptions from '../hooks/useSubjectOptions'

export interface CreatedKpResource {
  resource_type: string
  resource_id: string
  title: string
}

interface Props {
  open: boolean
  onClose: () => void
  defaultSubject?: string
  onCreated: (resource: CreatedKpResource) => void | Promise<void>
}

type ToolKind = 'courseware' | 'practice'

const KpAiToolModal: React.FC<Props> = ({ open, onClose, defaultSubject, onCreated }) => {
  const { t } = useTranslation('lessonAdmin')
  const { defaultSubject: sysDefault } = useSubjectOptions()
  const [kpOptions, setKpOptions] = useState<KpOption[]>([])
  const [kpName, setKpName] = useState('')
  const [subject, setSubject] = useState('')
  const [busy, setBusy] = useState<ToolKind | ''>('')

  useEffect(() => {
    loadKnowledgePoints().then(setKpOptions).catch(() => { /* 下拉失败仍可手输 */ })
  }, [])

  useEffect(() => {
    if (!open) return
    setKpName('')
    setSubject(defaultSubject || '')
    setBusy('')
  }, [open, defaultSubject])

  // 学科列表是异步的：弹窗先开、默认学科后到，只补空值，不覆盖已选状态
  useEffect(() => {
    if (open && !subject && sysDefault) setSubject(sysDefault)
  }, [open, subject, sysDefault])

  const pickKp = (v: string | string[]) => {
    const name = String(Array.isArray(v) ? (v[v.length - 1] || '') : (v || '')).trim()
    setKpName(name)
    const sub = kpOptions.find((o) => o.value === name)?.subject
    if (sub) setSubject(sub)
  }

  const addHtml = async (fileName: string) => {
    const base = fileName.replace(/\.html$/i, '')
    let hit: PickItem | undefined
    for (let i = 0; i < 6 && !hit; i++) {
      const { items } = await pickResources({ type: 'html', scope: 'me', sort: 'recent', page: 1, page_size: 20 })
      hit = items.find((x) => (base && x.title.includes(base)) || (base && base.includes(x.title))) || items[0]
      if (!hit) await new Promise((r) => setTimeout(r, 500))
    }
    if (!hit) throw new Error(t('资源已生成，但没能自动定位到条目，请到「资源库检索」里手动加入'))
    await onCreated({ resource_type: 'html', resource_id: hit.resource_id, title: hit.title || base })
  }

  const run = async (kind: ToolKind) => {
    if (busy) return
    const kp = kpOptions.find((o) => o.value === kpName)
    if (!kp?.id) { message.warning(t('请从下拉里选择课程知识点（手输的名称无法定位）')); return }
    setBusy(kind)
    message.loading({ content: t('AI 正在生成资源，通常需要 30 秒～几分钟…'), key: 'kp_ai', duration: 0 })
    try {
      if (kind === 'courseware') {
        const { data } = await apiClient.post(`/api/curriculum/ai-courseware/${kp.id}`, null, { timeout: 300000 })
        const result: any = await pollAiTask(data.task_id, 300000)
        if (!result?.file_url) throw new Error(result?.error || t('课件生成失败'))
        await addHtml(result.filename || kp.value)
      } else if (kind === 'practice') {
        const { data } = await apiClient.post(`/api/curriculum/ai-practice/${kp.id}`, {
          topic: kp.value, subject: subject || undefined,
        }, { timeout: 60000 })
        const result: any = await pollAiTask(data.task_id, 360000)
        if (!result?.file_url) throw new Error(result?.error || t('练习生成失败'))
        await addHtml(result.filename || kp.value)
      }
      onClose()
    } catch (e: any) {
      const detail = e?.response?.data?.detail || e?.message || ''
      message.error(detail ? `${t('生成失败')}：${detail}` : t('生成失败，请重试'))
    } finally {
      message.destroy('kp_ai')
      setBusy('')
    }
  }

  return (
    <Modal
      open={open}
      title={`✨ ${t('知识点工具')}`}
      width={620}
      onCancel={() => { if (!busy) onClose() }}
      footer={[<Button key="close" disabled={!!busy} onClick={onClose}>{t('关闭')}</Button>]}
    >
      <Space orientation="vertical" size={12} style={{ width: '100%' }}>
        <div>
          <div style={{ fontSize: 12, opacity: 0.6, marginBottom: 4 }}>{t('知识点')}</div>
          <KnowledgePointSelect
            multiple={false}
            subject={subject}
            value={kpName}
            onChange={pickKp}
            placeholder={t('知识点（可输入或下拉选择）')}
            style={{ width: '100%' }}
          />
          {subject && <div style={{ fontSize: 12, opacity: 0.55, marginTop: 4 }}>{t('学科')}：{subject}</div>}
        </div>
        <Space wrap size={8}>
          <Button icon={<FileOutlined />} loading={busy === 'courseware'} disabled={!!busy && busy !== 'courseware'} onClick={() => run('courseware')}>AI 课件</Button>
          <Button icon={<FormOutlined />} loading={busy === 'practice'} disabled={!!busy && busy !== 'practice'} onClick={() => run('practice')}>AI 练习</Button>
        </Space>
        <div style={{ fontSize: 12, opacity: 0.55 }}>
          {t('生成后直接加入当前环节：课件/练习均为网页资源。')}
        </div>
      </Space>
    </Modal>
  )
}

export default KpAiToolModal
