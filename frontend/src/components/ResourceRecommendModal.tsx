/** 资源推荐弹窗：按知识点/关键词召回已有资源，先复用再决定是否生成，避免重复烧 AI */
import React, { useEffect, useRef, useState } from 'react'
import { Button, Empty, Input, Modal, Select, Space, Spin, Tag } from 'antd'
import { PlusOutlined, SearchOutlined } from '@ant-design/icons'
import { useTranslation } from 'react-i18next'
import { recommendResources, type PickItem } from '../api/lessonList'
import { message } from '../utils/feedback'
import { resourceIcon, resourceTypeLabel } from '../utils/resourceType'
import useSubjectOptions from '../hooks/useSubjectOptions'

interface Props {
  open: boolean
  onClose: () => void
  defaultSubject?: string
  defaultTopic?: string
  /** 当前环节/清单里已有的资源，进弹窗就标成「已加入」，避免重复添加 */
  existingKeys?: string[]
  onAdd: (item: PickItem) => void
}

const keyOf = (it: PickItem) => `${it.resource_type}:${it.resource_id}`

const ResourceRecommendModal: React.FC<Props> = ({ open, onClose, defaultSubject, defaultTopic, existingKeys, onAdd }) => {
  const { t } = useTranslation('lessonAdmin')
  const { t: tc } = useTranslation('curriculum')
  const { subjects, defaultSubject: sysDefault } = useSubjectOptions()
  const [q, setQ] = useState('')
  const [subject, setSubject] = useState('')
  const [items, setItems] = useState<PickItem[]>([])
  const [busy, setBusy] = useState(false)
  const [added, setAdded] = useState<Set<string>>(new Set())
  const existingRef = useRef<string[]>([])

  useEffect(() => { existingRef.current = existingKeys || [] }, [existingKeys])

  useEffect(() => {
    if (!open) return
    const kw = defaultTopic || ''
    const sub = defaultSubject || ''
    setQ(kw); setSubject(sub); setItems([]); setAdded(new Set(existingRef.current))
    if (kw.trim()) {
      setBusy(true)
      recommendResources({ q: kw.trim(), subject: sub || undefined, limit: 30 })
        .then((d) => setItems(d.items || []))
        .catch(() => setItems([]))
        .finally(() => setBusy(false))
    }
  }, [open, defaultTopic, defaultSubject])

  // 学科列表异步返回：只补空值，避免把用户已输入的关键词/结果重置
  useEffect(() => {
    if (open && !subject && sysDefault) setSubject(sysDefault)
  }, [open, subject, sysDefault])

  const search = async () => {
    const kw = q.trim()
    if (!kw) { message.warning(t('输入知识点或关键词')); return }
    setBusy(true)
    try {
      const d = await recommendResources({ q: kw, subject: subject || undefined, limit: 30 })
      setItems(d.items || [])
    } catch (e: any) {
      message.error(e?.response?.data?.detail || t('推荐失败，请重试'))
    } finally {
      setBusy(false)
    }
  }

  const add = (it: PickItem) => {
    onAdd(it)
    setAdded((prev) => new Set(prev).add(keyOf(it)))
    message.success(t('已加入当前环节：{{name}}', { name: it.title }))
  }

  return (
    <Modal
      open={open}
      title={`✨ ${t('资源推荐')}`}
      width={720}
      onCancel={onClose}
      footer={[<Button key="close" onClick={onClose}>{t('关闭')}</Button>]}
    >
      <Space orientation="vertical" size={10} style={{ width: '100%' }}>
        <div style={{ display: 'flex', gap: 8 }}>
          <Input
            value={q} onChange={(e) => setQ(e.target.value)} onPressEnter={search}
            placeholder={t('知识点 / 关键词，如：技术的性质')}
            prefix={<SearchOutlined />} allowClear
          />
          <Select
            style={{ width: 140 }} value={subject || undefined} placeholder={t('学科')}
            onChange={setSubject}
            options={subjects.map((x) => ({ value: x, label: x }))}
          />
          <Button type="primary" loading={busy} onClick={search}>{t('搜索')}</Button>
        </div>
        <div style={{ fontSize: 12, opacity: 0.55 }}>
          {t('先在这里找现成资源，找不到再生成，避免重复生成。')}
        </div>
        <Spin spinning={busy}>
          <div style={{ maxHeight: 360, overflowY: 'auto', minHeight: 120 }}>
            {!busy && items.length === 0 && (
              <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description={t('没有匹配资源')} />
            )}
            {items.map((it) => {
              const k = keyOf(it)
              const done = added.has(k)
              return (
                <div key={k} style={{
                  display: 'flex', alignItems: 'center', gap: 10, padding: '8px 4px',
                  borderBottom: '1px solid var(--border-color, #f0f0f0)',
                }}>
                  <span style={{ fontSize: 16, color: 'var(--text-secondary)' }}>{resourceIcon(it.resource_type)}</span>
                  <span style={{ flex: 1, minWidth: 0, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }} title={it.title}>
                    {it.title}
                  </span>
                  <Tag style={{ marginInlineEnd: 0 }}>{resourceTypeLabel(tc, it.resource_type)}</Tag>
                  <Button size="small" type={done ? 'default' : 'primary'} ghost={done}
                    icon={<PlusOutlined />} disabled={done} onClick={() => add(it)}>
                    {done ? t('已加入') : t('加入')}
                  </Button>
                </div>
              )
            })}
          </div>
        </Spin>
      </Space>
    </Modal>
  )
}

export default ResourceRecommendModal
