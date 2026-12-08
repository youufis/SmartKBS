/** 资源选择器：分组页签 + 细分小类 + 输入即搜 + 分页 */
import React, { useEffect, useMemo, useState } from 'react'
import { Button, Empty, Input, Modal, Pagination, Select, Spin, Tabs, Tag } from 'antd'
import { SearchOutlined } from '@ant-design/icons'
import { getResourceTypes, pickResources, type PickItem, type ResourceTypeCatalog } from '../api/lessonList'
import { resourceIcon } from '../utils/resourceType'
import { useAuthStore } from '../stores/authStore'

const LOCAL_ICON: Record<string, string> = { link: '🔗', note: '📝', activity: '🎯' }

const HTML_SUBKINDS: [string, string][] = [
  ['courseware', '课件'], ['animation', '动画讲解'], ['quiz', '互动答题'],
  ['course_practice', '课程练习'], ['chapter_practice', '章节练习'], ['podcast', '播客'],
  ['interactive', '实验交互'], ['custom', '自定义页面'], ['activity', '互动活动'],
  ['handout', '讲义纲要'], ['openmaic', '互动课堂'], ['other', '未归类'],
]
const FILE_KINDS: [string, string][] = [
  ['img', '图片'], ['video', '视频'], ['audio', '音频'], ['pdf', 'PDF'],
  ['word', 'Word'], ['excel', '表格'], ['ppt', '演示文稿'], ['zip', '压缩包'],
  ['text', '文本/代码'], ['other', '其他'],
]

const SUB_LABEL: Record<string, string> = Object.fromEntries([...HTML_SUBKINDS, ...FILE_KINDS])

interface Props {
  open: boolean
  onClose: () => void
  onAdd: (items: PickItem[]) => void
  /** 外链/便签不是可选资源：点对应标签时交给父组件打开新建弹窗 */
  onCreateLocal?: (kind: 'link' | 'note') => void
}

const ResourcePickerModal: React.FC<Props> = ({ open, onClose, onAdd, onCreateLocal }) => {
  const me = useAuthStore((s) => s.user?.username || '')
  const [group, setGroup] = useState('')
  const [type, setType] = useState('')
  const [subkind, setSubkind] = useState('')
  const [days, setDays] = useState(0)
  const [scope, setScope] = useState('')
  const [sort, setSort] = useState<'recent' | 'name'>('recent')
  const [kw, setKw] = useState('')
  const [items, setItems] = useState<PickItem[]>([])
  const [total, setTotal] = useState(0)
  const [page, setPage] = useState(1)
  const [catalog, setCatalog] = useState<ResourceTypeCatalog | null>(null)
  const [loading, setLoading] = useState(false)
  const [selected, setSelected] = useState<Record<string, PickItem>>({})

  const PAGE_SIZE = 10

  const load = async (g: string, ty: string, sub: string, k: string, pg: number) => {
    setLoading(true)
    try {
      const d = await pickResources({ group: g, type: ty, subkind: sub, kw: k, days, scope, sort, page: pg, page_size: PAGE_SIZE })
      setItems(d.items || [])
      setTotal(d.total || 0)
      setPage(d.page || pg)
    } catch {
      setItems([]); setTotal(0)
    } finally {
      setLoading(false)
    }
  }

  useEffect(() => {
    if (open) {
      setSelected({})
      setGroup(''); setType(''); setSubkind(''); setKw('')
      setDays(0); setScope(''); setSort('recent')
      getResourceTypes().then(setCatalog).catch(() => setCatalog(null))
      setLoading(true)
      pickResources({ group: '', type: '', subkind: '', kw: '', days: 0, scope: '', sort: 'recent', page: 1, page_size: PAGE_SIZE })
        .then((d) => { setItems(d.items || []); setTotal(d.total || 0); setPage(1) })
        .catch(() => { setItems([]); setTotal(0) })
        .finally(() => setLoading(false))
    }
  }, [open])

  // 输入即搜（350ms 防抖）
  useEffect(() => {
    if (!open) return
    const id = window.setTimeout(() => { load(group, type, subkind, kw, 1) }, 350)
    return () => window.clearTimeout(id)
    /* eslint-disable-next-line react-hooks/exhaustive-deps */
  }, [kw])

  const typeChips = useMemo(() => {
    if (!catalog) return []
    return [...catalog.types, ...catalog.local].filter((x) => !group || x.group === group)
  }, [catalog, group])

  const subChips = type === 'html' ? HTML_SUBKINDS : type === 'download' ? FILE_KINDS : []
  const keyOf = (it: PickItem) => `${it.resource_type}:${it.resource_id}`
  const selCount = Object.keys(selected).length

  const refresh = (g = group, ty = type, sub = subkind, k = kw, pg = 1) => load(g, ty, sub, k, pg)

  // 筛选变化：改状态后按新值重新查（setState 异步，直接传参）
  const applyFilter = (patch: { days?: number; scope?: string; sort?: 'recent' | 'name' }) => {
    const nd = patch.days !== undefined ? patch.days : days
    const ns = patch.scope !== undefined ? patch.scope : scope
    const so = patch.sort !== undefined ? patch.sort : sort
    if (patch.days !== undefined) setDays(nd)
    if (patch.scope !== undefined) setScope(ns)
    if (patch.sort !== undefined) setSort(so)
    setLoading(true)
    pickResources({ group, type, subkind, kw, days: nd, scope: ns, sort: so, page: 1, page_size: PAGE_SIZE })
      .then((d) => { setItems(d.items || []); setTotal(d.total || 0); setPage(1) })
      .catch(() => { setItems([]); setTotal(0) })
      .finally(() => setLoading(false))
  }

  return (
    <Modal
      open={open}
      title="添加资源"
      width={720}
      onCancel={onClose}
      footer={[
        <span key="tip" style={{ marginRight: 'auto', fontSize: 12, opacity: 0.55 }}>
          已选 {selCount} 项{selCount ? ' → 加入当前环节' : ''}
        </span>,
        <Button key="cancel" onClick={onClose}>取消</Button>,
        <Button key="ok" type="primary" disabled={!selCount} onClick={() => { onAdd(Object.values(selected)); setSelected({}); onClose() }}>
          加入
        </Button>,
      ]}
    >
      <Tabs
        size="small"
        activeKey={group}
        onChange={(k) => {
          const nextType = k === 'courseware' ? 'html' : ''
          setGroup(k); setType(nextType); setSubkind(''); refresh(k, nextType, '', kw, 1)
        }}
        items={[{ key: '', label: '全部' }, ...(catalog?.groups || []).map((g) => ({ key: g.key, label: g.label }))]}
      />
      <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap', marginBottom: 6 }}>
        <Tag.CheckableTag checked={!type} onChange={() => { setType(''); setSubkind(''); refresh(group, '', '', kw, 1) }}>全部类型</Tag.CheckableTag>
        {typeChips.map((x) => {
          const local = x.key === 'link' || x.key === 'note'
          return (
            <Tag.CheckableTag key={x.key} checked={type === x.key}
              onChange={() => {
                if (local) { onCreateLocal?.(x.key as 'link' | 'note'); return }
                const next = type === x.key ? '' : x.key
                setType(next)
                setSubkind('')
                refresh(group, next, '', kw, 1)
              }}>
              {x.label}{local ? ' ＋' : ''}
            </Tag.CheckableTag>
          )
        })}
      </div>
      {subChips.length > 0 && (
        <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap', marginBottom: 6, paddingLeft: 2 }}>
          <span style={{ fontSize: 12, opacity: 0.5, lineHeight: '24px' }}>细分：</span>
          <Tag.CheckableTag checked={!subkind} onChange={() => { setSubkind(''); refresh(group, type, '', kw, 1) }}>全部</Tag.CheckableTag>
          {subChips.map(([k, label]) => (
            <Tag.CheckableTag key={k} checked={subkind === k}
              onChange={() => { setSubkind(k); refresh(group, type, k, kw, 1) }}>
              {label}
            </Tag.CheckableTag>
          ))}
        </div>
      )}
      <div style={{ display: 'flex', gap: 8, marginBottom: 8, flexWrap: 'wrap' }}>
        <Select size="small" style={{ width: 110 }} value={days}
          onChange={(v) => applyFilter({ days: v })}
          options={[{ label: '全部时间', value: 0 }, { label: '近 7 天', value: 7 }, { label: '近 30 天', value: 30 }]} />
        {(type === 'html' || type === 'download') && (
          <Select size="small" style={{ width: 120 }} value={scope}
            onChange={(v) => applyFilter({ scope: v })}
            options={[{ label: '全部来源', value: '' }, { label: '我上传的', value: 'me' }, { label: '他人共享', value: 'shared' }]} />
        )}
        <Select size="small" style={{ width: 110 }} value={sort}
          onChange={(v) => applyFilter({ sort: v })}
          options={[{ label: '最新优先', value: 'recent' }, { label: '按名称', value: 'name' }]} />
        <span style={{ fontSize: 12, opacity: 0.5, lineHeight: '24px' }}>共 {total} 项</span>
        <span style={{ marginLeft: 'auto' }} />
      </div>
      <Input
        allowClear
        prefix={<SearchOutlined />}
        placeholder="输入关键词自动检索（名称）…"
        value={kw}
        onChange={(e) => setKw(e.target.value)}
        style={{ marginBottom: 8 }}
      />
      <Spin spinning={loading}>
        <div style={{ maxHeight: 340, overflow: 'auto', minHeight: 160 }}>
          {items.length === 0 && !loading && (
            <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="没有可用的资源（作业/练习等只列本人创建；课件/文件含共享给全体教师的）" />
          )}
          {items.map((it) => {
            const k = keyOf(it)
            const checked = !!selected[k]
            return (
              <div
                key={k}
                onClick={() => setSelected((s) => {
                  const n = { ...s }
                  if (n[k]) delete n[k]; else n[k] = it
                  return n
                })}
                style={{
                  display: 'flex', alignItems: 'center', gap: 10, padding: '8px 6px',
                  borderBottom: '1px solid var(--border-color, #f0f0f0)', cursor: 'pointer',
                  background: checked ? 'color-mix(in srgb, var(--primary-color) 5%, transparent)' : undefined,
                }}
              >
                <input type="checkbox" checked={checked} readOnly />
                <span>{LOCAL_ICON[it.resource_type] || resourceIcon(it.resource_type)}</span>
                <span style={{ flex: 1, minWidth: 0, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
                  {it.title}
                </span>
                <Tag style={{ marginInlineEnd: 0 }}>
                  {(catalog ? [...catalog.types, ...catalog.local] : []).find((x) => x.key === it.resource_type)?.label || it.resource_type}
                </Tag>
                {it.subkind && SUB_LABEL[it.subkind] && (
                  <Tag color="default" style={{ marginInlineEnd: 0 }}>{SUB_LABEL[it.subkind]}</Tag>
                )}
                {it.owner_name && (it.resource_type === 'html' || it.resource_type === 'download') && (
                  <Tag color={it.owner_username === me ? 'green' : 'blue'} style={{ marginInlineEnd: 0 }}>
                    {it.owner_username === me ? '我上传' : `来自 ${it.owner_name}`}
                  </Tag>
                )}
                {(it.resource_type === 'html' || it.resource_type === 'download')
                  && ['teacher', 'staff'].includes(String(it.share_scope || '')) && (
                  <Tag color="orange" style={{ marginInlineEnd: 0 }}>未共享·随清单授权</Tag>
                )}
              </div>
            )
          })}
        </div>
      </Spin>
      <div style={{ display: 'flex', alignItems: 'center', marginTop: 8, gap: 8 }}>
        <span style={{ marginLeft: 'auto' }} />
        <Pagination size="small" current={page} pageSize={PAGE_SIZE} total={total}
          showSizeChanger={false} onChange={(pg) => refresh(group, type, subkind, kw, pg)} />
      </div>
    </Modal>
  )
}

export default ResourcePickerModal
