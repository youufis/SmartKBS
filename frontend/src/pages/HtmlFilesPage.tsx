import React, { useState, useEffect, useMemo, useCallback, useRef } from 'react'
import { Alert, Layout, Card, Space, Button, Typography, Tabs, Tag, Tooltip, Pagination, Modal, Input, Popconfirm, Radio, Select, Spin, theme } from 'antd'
import { message } from '../utils/feedback'
import { AppstoreOutlined, ReloadOutlined, FileOutlined, ShareAltOutlined, FolderOutlined, PlusOutlined, DeleteOutlined, EditOutlined, InboxOutlined, MinusCircleOutlined, MenuFoldOutlined, MenuUnfoldOutlined, SearchOutlined, ThunderboltOutlined, DownloadOutlined, GlobalOutlined } from '@ant-design/icons'
import { authedFileUrl } from '../api/client'
import { getFileIcon } from '../utils/fileIcon'
import * as resourcesApi from '../api/resources'
import * as sharingApi from '../api/sharing'
import type { ResourceFile } from '../types'
import { useAuthStore } from '../stores/authStore'
import ShareDialog from '../components/ShareDialog'
import ResourceBrowser, { type BrowserItem } from '../components/ResourceBrowser'
import { subKindLabel } from '../utils/resourceType'
import KindTag from '../components/KindTag'
import { useTranslation } from 'react-i18next'
import PageHeader from '../components/PageHeader'
import ResizableModal from '../components/ResizableModal'
import FilePreview from '../components/FilePreview'

/** embedded = 嵌在「资源管理」的页签里：外层卡片已经有 24px 内边距，自己再加一层就空了 */
const HtmlFilesPage: React.FC<{ embedded?: boolean }> = ({ embedded }) => {
  const { t } = useTranslation(['menu', 'curriculum', 'common'])
  const { token } = theme.useToken()
  const user = useAuthStore((s) => s.user)
  const isAdminOrTeacher = user?.role === 'admin' || user?.role === 'teacher'
  const isAdmin = user?.role === 'admin'
  const [files, setFiles] = useState<ResourceFile[]>([])
  const [receivedShares, setReceivedShares] = useState<sharingApi.ShareItem[]>([])
  const [myShares, setMyShares] = useState<sharingApi.ShareItem[]>([])
  const [loading, setLoading] = useState(false)

  // ── 共享弹窗状态 ──
  const [shareDialogOpen, setShareDialogOpen] = useState(false)
  const [shareFile, setShareFile] = useState<{ path: string; name: string }>({ path: '', name: '' })
  const [shareExisting, setShareExisting] = useState<sharingApi.ShareItem | null>(null)
  const [shareType, setShareType] = useState<'html' | 'download'>('html')

  // ── H2: 沙箱预览（不再 window.open 同源打开, 脚本拿不到主站令牌）──
  const [previewRes, setPreviewRes] = useState<{ url: string; name: string } | null>(null)

  // ── 分页状态 ──
  const PAGE_SIZE = 24
  const [groupPages, setGroupPages] = useState<Record<string, number>>({})
  // 共享给我的：分类 / 分页 / 视图由 ResourceBrowser 自管
  // 每页条数受分页器控制，切片与分页必须用同一个值，否则「共 N 条」与实际卡片数对不上
  const [pageSize, setPageSize] = useState(PAGE_SIZE)

  /** 'all' = 全部网页；null = 未分组；数字 = 某个分组 */
  type GroupScope = number | null | 'all'
  const scopeKey = (scope: GroupScope) =>
    scope === 'all' ? '__all__' : scope === null ? '__ungrouped__' : `g${scope}`

  const getGroupPage = (scope: GroupScope) => groupPages[scopeKey(scope)] || 1

  const setGroupPage = (scope: GroupScope, page: number) => {
    setGroupPages(prev => ({ ...prev, [scopeKey(scope)]: page }))
  }

  // ── 搜索 ──
  const [searchText, setSearchText] = useState('')
  // 内容类型筛选（'' = 不限）。声明放在翻页 effect 之前，否则 effect 里引用不到
  const [kindFilter, setKindFilter] = useState('')

  // 搜索词变化时把「我的资源」各分组翻回第一页（共享给我的由 ResourceBrowser 自管分页）
  useEffect(() => {
    setGroupPages({})
  }, [searchText, kindFilter])

  // ── 分组状态 ──
  const [groups, setGroups] = useState<resourcesApi.ResourceGroup[]>([])
  // 默认「全部网页」：以前默认停在「未分组」，一旦所有网页都归了组，进来就是空列表，
  // 再叠加内容类型筛选就成了「筛出来 0 份」，看起来像筛选坏了。
  const [activeGroup, setActiveGroup] = useState<GroupScope>(() => {
    const saved = localStorage.getItem('resource_active_group')
    if (!saved || saved === 'all') return 'all'
    const n = parseInt(saved, 10)
    return Number.isFinite(n) ? n : 'all'
  })
  const [groupModalOpen, setGroupModalOpen] = useState(false)
  const [groupModalTitle, setGroupModalTitle] = useState('')
  const [editingGroup, setEditingGroup] = useState<resourcesApi.ResourceGroup | null>(null)
  const [groupInput, setGroupInput] = useState('')
  const [dragOverGroup, setDragOverGroup] = useState<number | null>(null) // 资源拖入：存 group_id
  // 窄屏默认折叠分组栏：200px 面板在 390px 屏上会把文件卡片挤出屏幕，文件名与发布者看不见。
  // 桌面(>=768px)仍为 false，行为不变。
  const [groupCollapsed, setGroupCollapsed] = useState(() => typeof window !== 'undefined' && window.innerWidth < 768) // 分组列表折叠

  // ── 自动归类（只处理「未分组」，先预览再落库）──
  const [classifyOpen, setClassifyOpen] = useState(false)
  const [classifyBy, setClassifyBy] = useState<resourcesApi.AutoClassifyBy>('subkind')
  const [classifyData, setClassifyData] = useState<resourcesApi.AutoClassifyResult | null>(null)
  const [classifyLoading, setClassifyLoading] = useState(false)
  const [classifyApplying, setClassifyApplying] = useState(false)

  // ── 拖拽状态 ──
  const [draggedFile, setDraggedFile] = useState<string | null>(null)
  const dragGroupIndexRef = useRef<number | null>(null) // 分组拖拽：源位置 index
  const dragGroupTargetRef = useRef<number | null>(null) // 分组拖拽：目标位置 index
  const dragGroupsRef = useRef<resourcesApi.ResourceGroup[]>([]) // 拖拽中的分组顺序

  // 初始化 ref
  useEffect(() => {
    dragGroupsRef.current = groups
  }, [groups])

  // 记住当前分组
  useEffect(() => {
    if (activeGroup === null) {
      localStorage.removeItem('resource_active_group')
    } else {
      localStorage.setItem('resource_active_group', String(activeGroup))
    }
  }, [activeGroup])

  const loadData = async () => {
    setLoading(true)
    try {
      if (isAdminOrTeacher) {
        const [res, shareRes, myRes, groupsRes] = await Promise.all([
          resourcesApi.listResources(),
          sharingApi.getReceivedShares(),
          sharingApi.getMyShares(),
          resourcesApi.listGroups(),
        ])
        setFiles(res.files)
        setMyShares(myRes.shares)
        setReceivedShares(shareRes.shares.filter(s => s.resource_type === 'html'))
        setGroups(groupsRes.groups)
      } else {
        setFiles([])
        const shareRes = await sharingApi.getReceivedShares()
        setReceivedShares(shareRes.shares.filter(s => s.resource_type === 'html'))
      }
    } catch {
      // 静默：拉取失败时保留空列表，页面仍可重试
    } finally {
      setLoading(false)
    }
  }

  useEffect(() => { loadData() }, [isAdminOrTeacher])

  const isFileShared = (nodeKey: string) => myShares.some(s => s.file_path === nodeKey)

  /**
   * 打开共享弹窗。existing = 要编辑的那条共享记录（自带属主），不传就是新建共享。
   * 三个入口各自喂自己名下 / 同事名下的记录，弹窗据此区分「管理共享」「代管共享」「再共享」。
   */
  const openShare = (
    filePath: string,
    fileName: string,
    type: 'html' | 'download' = 'html',
    existing?: sharingApi.ShareItem | null,
  ) => {
    setShareFile({ path: filePath, name: fileName })
    setShareType(type)
    setShareExisting(existing || null)
    setShareDialogOpen(true)
  }

  /** 我名下、指向这个文件的那条共享记录（「我的资源」卡片用） */
  const myShareFor = (filePath: string) =>
    myShares.find((s) => s.file_path === filePath && s.owner_username === user?.username) || null

  // ── 分组路径集合（后端已统一为「相对项目根」的路径，与 files.url_path 同格式） ──
  const fileKeyOf = (f: ResourceFile) => f.url_path || f.name

  const getAllGroupedPaths = useCallback((): Set<string> => {
    const paths = new Set<string>()
    groups.forEach(g => g.files.forEach(fp => paths.add(fp)))
    return paths
  }, [groups])

  const getGroupFilePaths = useCallback((groupId: number): Set<string> => {
    const g = groups.find(gr => gr.id === groupId)
    return new Set(g?.files || [])
  }, [groups])

  // ── 统一口径：侧栏「个数」与右侧卡片走同一套过滤条件，数字永远等于能看到的内容 ──
  const kw = searchText.trim().toLowerCase()
  const matchesSearch = (f: ResourceFile) => !kw || (f.display_name || f.name).toLowerCase().includes(kw)
  const matchesKind = (f: ResourceFile) => !kindFilter || (f.sub_kind || 'other') === kindFilter
  const filesInSet = (pathSet: Set<string>) => files.filter(f => pathSet.has(fileKeyOf(f)) && matchesSearch(f) && matchesKind(f))
  const groupedPaths = getAllGroupedPaths()
  const ungroupedFiles = files.filter(f => !groupedPaths.has(fileKeyOf(f)) && matchesSearch(f) && matchesKind(f))
  // 当前作用域下的全部网页（不含内容类型过滤）：分组 / 未分组 / 全部
  const scopedFiles = activeGroup === 'all'
    ? files
    : activeGroup === null
      ? files.filter(f => !groupedPaths.has(fileKeyOf(f)))
      : filesInSet(getGroupFilePaths(activeGroup))
  const filteredFiles = scopedFiles.filter(f => matchesSearch(f) && matchesKind(f))
  // 分组个数只统计「仍然存在且当前可见」的资源（后端已剔除失效引用，避免虚高）
  const visibleGroupCount = (g: resourcesApi.ResourceGroup) => filesInSet(new Set(g.files)).length

  // 内容类型下拉：计数按「已搜索、未过类型」的集合算，点进去看到的条数才和数字一致
  // 计数口径 = 当前作用域（分组/未分组/全部）+ 搜索词，不含内容类型本身；
  // 这样下拉里的数字与点进去看到的条数永远一致（以前按全量算，分组内选出来是 0 份）。
  const kindOptions = useMemo(() => {
    const k = searchText.trim().toLowerCase()
    const base = activeGroup === 'all'
      ? files
      : activeGroup === null
        ? files.filter(f => !getAllGroupedPaths().has(fileKeyOf(f)))
        : files.filter(f => getGroupFilePaths(activeGroup).has(fileKeyOf(f)))
    const m = new Map<string, number>()
    for (const f of base) {
      if (k && !(f.display_name || f.name).toLowerCase().includes(k)) continue
      const key = f.sub_kind || 'other'
      m.set(key, (m.get(key) || 0) + 1)
    }
    return [...m.entries()].sort((a, b) => b[1] - a[1])
      .map(([key, n]) => ({ value: key, label: `${subKindLabel(t, key)} ${n}` }))
  }, [files, activeGroup, groups, searchText, t])

  // 切了分组/搜索后，如果当前选中的类型在这个作用域里没有，自动取消筛选，避免"死过滤"
  useEffect(() => {
    if (kindFilter && files.length && !kindOptions.some(o => o.value === kindFilter)) setKindFilter('')
  }, [kindFilter, kindOptions, files.length])

  // ── 分组管理 ──
  const openCreateGroup = () => {
    setEditingGroup(null)
    setGroupModalTitle(t('newGroup'))
    setGroupInput('')
    setGroupModalOpen(true)
  }

  const openRenameGroup = (g: resourcesApi.ResourceGroup) => {
    setEditingGroup(g)
    setGroupModalTitle(t('renameGroup'))
    setGroupInput(g.group_name)
    setGroupModalOpen(true)
  }

  const handleGroupSubmit = async () => {
    const name = groupInput.trim()
    if (!name) { message.warning(t('nameRequired')); return }
    try {
      if (editingGroup) {
        await resourcesApi.renameGroup(editingGroup.id, name)
      } else {
        await resourcesApi.createGroup(name)
      }
      setGroupModalOpen(false)
      await loadData()
    } catch (e: unknown) {
      const err = e as { response?: { data?: { detail?: string } }; message?: string }
      message.error(err?.response?.data?.detail || err?.message || t('operationFailed'))
    }
  }

  const handleDeleteGroup = async (g: resourcesApi.ResourceGroup) => {
    try {
      await resourcesApi.deleteGroup(g.id)
      if (activeGroup === g.id) setActiveGroup('all')
      await loadData()
    } catch (e: unknown) {
      const err = e as { response?: { data?: { detail?: string } }; message?: string }
      message.error(err?.response?.data?.detail || err?.message || t('deleteFailed'))
    }
  }

  // ── 自动归类：换口径就重新预览，确认后才写库 ──
  const previewClassify = useCallback(async (by: resourcesApi.AutoClassifyBy) => {
    setClassifyLoading(true)
    try {
      setClassifyData(await resourcesApi.autoClassify(by, false))
    } catch (e: unknown) {
      const err = e as { response?: { data?: { detail?: string } }; message?: string }
      message.error(err?.response?.data?.detail || err?.message || t('operationFailed'))
      setClassifyData(null)
    } finally {
      setClassifyLoading(false)
    }
  }, [t])

  const openClassify = () => {
    setClassifyOpen(true)
    void previewClassify(classifyBy)
  }

  const applyClassify = async () => {
    setClassifyApplying(true)
    try {
      const res = await resourcesApi.autoClassify(classifyBy, true)
      message.success(res.message || t('autoClassifyDone', { count: res.added ?? 0 }))
      setClassifyOpen(false)
      await loadData()
    } catch (e: unknown) {
      const err = e as { response?: { data?: { detail?: string } }; message?: string }
      message.error(err?.response?.data?.detail || err?.message || t('operationFailed'))
    } finally {
      setClassifyApplying(false)
    }
  }

  // ── 拖拽处理 ──
  const handleDragStart = (e: React.DragEvent, filePath: string) => {
    setDraggedFile(filePath)
    e.dataTransfer.effectAllowed = 'move'
    e.dataTransfer.setData('text/plain', filePath)
  }

  const handleDragOver = (e: React.DragEvent, groupId: number) => {
    e.preventDefault()
    e.dataTransfer.dropEffect = 'move'
    setDragOverGroup(groupId)
  }

  const handleDragLeave = () => {
    setDragOverGroup(null)
  }

  const handleDrop = async (e: React.DragEvent, groupId: number) => {
    e.preventDefault()
    setDragOverGroup(null)
    const filePath = e.dataTransfer.getData('text/plain') || draggedFile
    if (!filePath) return

    try {
      // 先检查是否已在分组中
      const g = groups.find(gr => gr.id === groupId)
      if (g?.files.includes(filePath)) {
        return
      }
      await resourcesApi.addToGroup(groupId, filePath)
      await loadData()
    } catch (e: unknown) {
      const err = e as { response?: { data?: { detail?: string } }; message?: string }
      message.error(err?.response?.data?.detail || err?.message || t('addFailed'))
    }
    setDraggedFile(null)
  }

  const handleRemoveFromGroup = async (filePath: string) => {
    if (typeof activeGroup !== 'number') return
    try {
      await resourcesApi.removeFromGroup(activeGroup, filePath)
      await loadData()
    } catch (e: unknown) {
      const err = e as { response?: { data?: { detail?: string } }; message?: string }
      message.error(err?.response?.data?.detail || err?.message || t('removeFailed'))
    }
  }

  // ── 分组拖拽排序 ──
  const handleGroupDragStart = (e: React.DragEvent, index: number) => {
    dragGroupIndexRef.current = index
    e.dataTransfer.effectAllowed = 'move'
    e.dataTransfer.setData('text/plain', 'group-drag')
    console.log('🔵 group drag start:', index)
  }

  const handleGroupDrop = async (e: React.DragEvent, targetIdx: number) => {
    e.preventDefault()
    const fromIdx = dragGroupIndexRef.current
    console.log('🟢 group drop: from=', fromIdx, 'to=', targetIdx)
    dragGroupIndexRef.current = null
    if (fromIdx === null || fromIdx === targetIdx) return

    const arr = [...dragGroupsRef.current]
    const [moved] = arr.splice(fromIdx, 1)
    arr.splice(targetIdx, 0, moved)
    setGroups(arr)
    dragGroupsRef.current = arr

    const groupIds = arr.map(g => g.id)
    try {
      await resourcesApi.reorderGroups(groupIds)
    } catch {
      await loadData()
    }
  }

  const isStudent = user?.role === 'student'

  const handleOpenResource = (urlPath: string, name: string, owner?: string, resourceId?: number, resourceType?: string) => {
    // 学生查看时记录追踪事件
    if (isStudent) {
      import('../api/tracking').then(mod => {
        mod.logResourceView({
          // file_name 入库时不带扩展名，按后缀猜类型会把 HTML 全部误标成 download，
          // 导致这些浏览记录既进不了课程页统计也进不了资源中心统计，必须用真实类型
          resource_type: resourceType || 'html',
          resource_id: resourceId || 0,
          source: 'sharing',
          file_path: urlPath,
          owner_username: owner || '',
        });
      });
    }
    setPreviewRes({ url: authedFileUrl(`/api/files/${urlPath}`), name })
  }

  const renderFileCard = (name: string, urlPath: string, isShared: boolean, owner?: string, showShareBtn = false, showGroupActions = false, resourceId?: number, resourceType?: string, subKind?: string, subKindSetBy?: string) => (
    <Card
      key={urlPath}
      size="small"
      hoverable
      draggable
      onDragStart={(e) => handleDragStart(e, urlPath)}
      style={{ fontSize: 14, cursor: 'pointer' }}
      className="resource-file-card"
      onClick={() => {
        if (isShared) {
          handleOpenResource(urlPath, name, owner, resourceId, resourceType)
        } else {
          setPreviewRes({ url: authedFileUrl(`/api/files/${urlPath}`), name })
        }
      }}
    >
      <Card.Meta
        avatar={getFileIcon(urlPath || name, { fontSize: 16, color: isShared ? '#ff4d4f' : undefined })}
        title={
          <div style={{ display: 'flex', alignItems: 'center', gap: 4, overflow: 'hidden' }}>
            <span style={{ overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap', flex: 1, minWidth: 0, fontSize: 14, color: isShared ? '#1677ff' : undefined }}>
              {name}
            </span>
            {showShareBtn && (
              <Tooltip title={isFileShared(urlPath) ? t('sharedClickToCancel') : t('clickToShare')}>
                <ShareAltOutlined
                  style={{ color: isFileShared(urlPath) ? '#ff4d4f' : '#999', cursor: 'pointer', fontSize: 14, flexShrink: 0 }}
                  onClick={(e) => { e.preventDefault(); e.stopPropagation(); openShare(urlPath, name, 'html', myShareFor(urlPath)); }}
                />
              </Tooltip>
            )}
            {showGroupActions && typeof activeGroup === 'number' && (
              <Tooltip title={t('removeFromGroup')}>
                <MinusCircleOutlined
                  style={{ color: 'var(--text-tertiary)', cursor: 'pointer', fontSize: 13, flexShrink: 0, opacity: 0, transition: 'opacity 0.2s' }}
                  className="resource-card-remove-btn"
                  onClick={(e) => { e.preventDefault(); e.stopPropagation(); handleRemoveFromGroup(urlPath); }}
                />
              </Tooltip>
            )}
          </div>
        }
        description={
          <Space size={4}>
            {isShared && owner ? <Tag color="blue" style={{ fontSize: 11 }}>{t('fromOwner', { owner })}</Tag> : null}
            {/* 内容类型：点标签直接改标。金色带 · 的是人工标的（压过文件名推断、跟着改名走），
                灰色的是系统按文件名推出来的，标一次就不再会因为改名而掉类。 */}
            {subKind && (
              <KindTag path={urlPath} kind={subKind} setBy={subKindSetBy} onChanged={loadData} />
            )}
          </Space>
        }
      />
    </Card>
  )

  // 「我共享的」（教师）/「全部共享」（管理员）：与「共享给我的」共用同一个浏览器组件，
  // 字段由后端 _build_share_items 统一装配，两个标签页的标签与计数不会各说各话。
  const myShareItems: BrowserItem[] = myShares
    .filter((s) => s.resource_type === 'html')
    .map((s) => ({
      id: s.id,
      name: s.file_name,
      urlPath: s.url_path || s.file_path,
      filePath: s.file_path,
      resourceType: s.resource_type,
      ownerUsername: s.owner_username,
      ownerName: s.owner_name,
      ownerRole: s.owner_role,
      shareScope: s.share_scope,
      targetGrade: s.target_grade,
      targetClass: s.target_class,
      targetUserNames: s.target_user_names,
      createdAt: s.created_at,
      viewCount: s.total_view_count,
      courseName: s.course_name,
      kpName: s.kp_name,
      bindingCount: s.binding_count,
      subKind: s.sub_kind,
      kindPath: s.kind_path,
      kindSetBy: s.kind_set_by,
      shareCount: s.share_count,
      sharedBy: s.shared_by,
    }))

  const browserItems: BrowserItem[] = receivedShares.map((s) => ({
    id: s.id,
    name: s.file_name,
    urlPath: s.url_path || s.file_path,
    filePath: s.file_path,
    resourceType: s.resource_type,
    ownerUsername: s.owner_username,
    ownerName: s.owner_name,
    ownerRole: s.owner_role,
    shareScope: s.share_scope,
    targetGrade: s.target_grade,
    targetClass: s.target_class,
    targetUserNames: s.target_user_names,
    createdAt: s.created_at,
    viewedAt: s.viewed_at,
    viewCount: s.view_count,
    courseName: s.course_name,
    kpName: s.kp_name,
    bindingCount: s.binding_count,
    subKind: s.sub_kind,
    kindPath: s.kind_path,
    kindSetBy: s.kind_set_by,
    shareCount: s.share_count,
    sharedBy: s.shared_by,
  }))

  return (
    <Layout style={{ height: 'calc(100vh - 112px)', background: token.colorBgContainer, borderRadius: 8, overflow: 'auto', fontSize: 14, padding: embedded ? 0 : 24 }}>
      <Space orientation="vertical" style={{ width: '100%' }} size={14}>
        <PageHeader
          icon={<GlobalOutlined />}
          title={isAdminOrTeacher ? t('common:resourceBrowse') : t('common:sharedResources')}
          subtitle={isAdminOrTeacher ? t('htmlFilesSubtitle') : t('common:sharedHtmlSubtitle')}
          extra={(
            <>
              <Input
                placeholder={t('searchResource')}
                prefix={<SearchOutlined />}
                value={searchText}
                onChange={(e) => setSearchText(e.target.value)}
                allowClear
                style={{ width: 220 }}
              />
              <Button icon={<ReloadOutlined />} onClick={loadData} loading={loading}
                aria-label={t('refresh')} />
            </>
          )}
        />

        {isAdminOrTeacher ? (
          <Tabs defaultActiveKey="mine" onChange={() => { setGroupPages({}); setActiveGroup('all'); }} items={[
            {
              key: 'mine',
              label: <span><FileOutlined /> {t('myResources')}</span>,
              children: (
                <div style={{ display: 'flex', gap: 16 }}>
                  {/* 左侧分组列表 */}
                  <div style={{ width: groupCollapsed ? 40 : 200, flexShrink: 0, transition: 'width 0.3s' }}>
                    <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 8 }}>
                      {!groupCollapsed && <Typography.Text strong style={{ fontSize: 13 }}>{t('resourceGroups')}</Typography.Text>}
                      <Space size={2}>
                        {!groupCollapsed && (
                          <Tooltip title={t('autoClassify')}>
                            <Button type="link" size="small" icon={<ThunderboltOutlined />} onClick={openClassify} />
                          </Tooltip>
                        )}
                        {!groupCollapsed && <Button type="link" size="small" icon={<PlusOutlined />} onClick={openCreateGroup} title={t('newGroup')} />}
                        <Button type="text" size="small"
                          icon={groupCollapsed ? <MenuUnfoldOutlined /> : <MenuFoldOutlined />}
                          onClick={() => setGroupCollapsed(!groupCollapsed)}
                          title={groupCollapsed ? t('expandGroups') : t('collapseGroups')}
                        />
                      </Space>
                    </div>
                    {!groupCollapsed && (
                    <div style={{ display: 'flex', flexDirection: 'column', gap: 2 }}>
                      <div
                        onClick={() => setActiveGroup('all')}
                        style={{
                          padding: '6px 10px', borderRadius: 6, cursor: 'pointer', fontSize: 13,
                          background: activeGroup === 'all' ? token.colorPrimaryBg : 'transparent',
                          color: activeGroup === 'all' ? token.colorPrimary : token.colorText,
                          border: '2px solid transparent',
                          transition: 'all 0.2s',
                        }}
                      >
                        <AppstoreOutlined style={{ marginRight: 6 }} />{t('allResources')} ({files.filter(f => matchesSearch(f) && matchesKind(f)).length})
                      </div>
                      <div
                        onClick={() => setActiveGroup(null)}
                        onDragOver={(e) => { e.preventDefault(); setDragOverGroup(-1); }}
                        onDragLeave={handleDragLeave}
                        onDrop={async (e) => {
                          e.preventDefault(); setDragOverGroup(null)
                          // 分组排序拖拽到未分组：忽略
                          if (dragGroupIndexRef.current !== null) { dragGroupIndexRef.current = null; return }
                          const fp = e.dataTransfer.getData('text/plain') || draggedFile
                          setDraggedFile(null)
                          if (!fp || typeof activeGroup !== 'number') return
                          // 资源卡片拖到「未分组」= 从当前分组移出，否则分组个数与列表会对不上
                          try {
                            await resourcesApi.removeFromGroup(activeGroup, fp)
                            await loadData()
                            message.success(t('addedToUngrouped'))
                          } catch (err: unknown) {
                            const e2 = err as { response?: { data?: { detail?: string } }; message?: string }
                            message.error(e2?.response?.data?.detail || e2?.message || t('removeFailed'))
                          }
                        }}
                        style={{
                          padding: '6px 10px', borderRadius: 6, cursor: 'pointer', fontSize: 13,
                          background: activeGroup === null ? token.colorPrimaryBg : 'transparent',
                          color: activeGroup === null ? token.colorPrimary : token.colorText,
                          border: dragOverGroup === -1 ? '2px dashed #1677ff' : '2px solid transparent',
                          transition: 'all 0.2s',
                        }}
                      >
                          <InboxOutlined style={{ marginRight: 6 }} />{t('ungrouped')} ({ungroupedFiles.length})
                      </div>
                      {groups.map((g, idx) => (
                        <div
                          key={g.id}
                          draggable
                          onClick={() => setActiveGroup(g.id)}
                          onDragStart={(e) => handleGroupDragStart(e, idx)}
                          onDragOver={(e) => {
                            e.preventDefault()
                            e.dataTransfer.dropEffect = 'move'
                            // 如果是分组拖拽（ref不为null），记录目标位置
                            if (dragGroupIndexRef.current !== null) {
                              dragGroupTargetRef.current = idx
                            } else {
                              // 否则是资源拖入
                              handleDragOver(e, g.id)
                            }
                          }}
                          onDragLeave={() => setDragOverGroup(null)}
                          onDrop={(e) => {
                            e.preventDefault()
                            setDragOverGroup(null)
                            // 如果是分组拖拽，走排序
                            if (dragGroupIndexRef.current !== null) {
                              handleGroupDrop(e, idx)
                            } else {
                              // 否则是资源拖入
                              handleDrop(e, g.id)
                            }
                          }}
                          onDragEnd={() => { dragGroupIndexRef.current = null }}
                          className="resource-group-item"
                          style={{
                            padding: '6px 10px', borderRadius: 6, cursor: 'grab', fontSize: 13,
                            background: activeGroup === g.id ? '#e6f4ff'
                              : dragOverGroup === g.id ? '#f0f5ff'
                              : 'transparent',
                            color: activeGroup === g.id ? token.colorPrimary : token.colorText,
                            border: dragOverGroup === g.id ? '2px dashed #1677ff' : '2px solid transparent',
                            transition: 'all 0.2s',
                            display: 'flex', alignItems: 'center', justifyContent: 'space-between',
                          }}
                        >
                          <span style={{ overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap', flex: 1 }}>
                            <FolderOutlined style={{ marginRight: 6 }} />{g.group_name} ({visibleGroupCount(g)})
                          </span>
                          <span onClick={(e) => e.stopPropagation()} className="resource-group-actions" style={{ flexShrink: 0, display: 'flex', gap: 2, opacity: 0, transition: 'opacity 0.2s' }}>
                            <Tooltip title={t('rename')}>
                              <EditOutlined style={{ fontSize: 11, cursor: 'pointer', color: 'var(--text-tertiary)' }}
                                onClick={() => openRenameGroup(g)} />
                            </Tooltip>
                            <Popconfirm title={t('confirmDeleteGroup')} onConfirm={() => handleDeleteGroup(g)}>
                              <DeleteOutlined style={{ fontSize: 11, cursor: 'pointer', color: 'var(--text-tertiary)' }} />
                            </Popconfirm>
                          </span>
                        </div>
                      ))}
                      {groups.length === 0 && (
                        <Typography.Text type="secondary" style={{ fontSize: 12, padding: '8px 10px' }}>
                          {t('noGroups')}
                        </Typography.Text>
                      )}
                    </div>
                    )}
                  </div>

                  {/* 右侧资源卡片 */}
                  <div style={{ flex: 1, minWidth: 0 }}>
                    {files.length > 0 && (
                      <Space size={8} wrap style={{ marginBottom: 10 }}>
                        <Select
                          allowClear size="small" style={{ width: 200 }}
                          placeholder={t('kindFilter')}
                          value={kindFilter || undefined}
                          onChange={(v) => setKindFilter(v || '')}
                          options={kindOptions}
                        />
                        {kindFilter && (
                          <Typography.Text type="secondary" style={{ fontSize: 12 }}>
                            {t('kindFilterCount', { count: filteredFiles.length })}
                          </Typography.Text>
                        )}
                      </Space>
                    )}
                    <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fill, minmax(260px, 1fr))', gap: 10 }}>
                      {(() => {
                        const currentPage = getGroupPage(activeGroup)
                        return filteredFiles.slice((currentPage - 1) * pageSize, currentPage * pageSize).map((f) =>
                          renderFileCard(f.display_name, f.url_path || f.name, false, undefined, true, true, undefined, undefined, f.sub_kind, f.sub_kind_set_by)
                        )
                      })()}
                      {filteredFiles.length === 0 && (
                        <Typography.Text type="secondary">
                          {kindFilter
                            ? t('noFilesOfKind')
                            : (typeof activeGroup === 'number' ? t('noResourcesInGroup') : t('noResourceFiles'))}
                        </Typography.Text>
                      )}
                    </div>
                    {(() => {
                      if (filteredFiles.length === 0) return null
                      const currentPage = getGroupPage(activeGroup)
                      return (
                        <div style={{ display: 'flex', justifyContent: 'center', marginTop: 16 }}>
                          <Pagination
                            current={currentPage}
                            total={filteredFiles.length}
                            pageSize={pageSize}
                            pageSizeOptions={['12', '24', '48', '96']}
                            showSizeChanger
                            onChange={(p, ps) => {
                              if (ps && ps !== pageSize) { setPageSize(ps); setGroupPages({}) }
                              else { setGroupPage(activeGroup, p) }
                            }}
                            showTotal={(num) => t('totalResources', { count: num })}
                          />
                        </div>
                      )
                    })()}
                  </div>
                </div>
              ),
            },
            {
              key: 'mine-shared',
              label: (
                <Tooltip title={t('mySharesTip')}>
                  <span><ShareAltOutlined /> {t('mySharesTab')} ({myShareItems.length})</span>
                </Tooltip>
              ),
              children: (
                <ResourceBrowser
                  mode="teacher"
                  items={myShareItems}
                  loading={loading}
                  showStatus={false}
                  editableKinds
                  prefScope="mine"
                  shareTooltip={t('rb.manageShare')}
                  onOpen={(it) => handleOpenResource(it.urlPath, it.name, it.ownerUsername, it.id, it.resourceType)}
                  onReshare={(it) => openShare(it.filePath, it.name,
                    it.resourceType === 'download' ? 'download' : 'html',
                    myShares.find((s) => s.id === it.id))}
                  onRefresh={loadData}
                />
              ),
            },
            {
              key: 'shared',
              label: (
                <Tooltip title={isAdmin ? t('sharedFromOthersTipAdmin') : t('sharedFromOthersTip')}>
                  <span><ShareAltOutlined /> {t('sharedFromOthers')} ({browserItems.length})</span>
                </Tooltip>
              ),
              children: (
                <ResourceBrowser
                  mode="teacher"
                  items={browserItems}
                  loading={loading}
                  editableKinds
                  prefScope="received"
                  onOpen={(it) => handleOpenResource(it.urlPath, it.name, it.ownerUsername, it.id, it.resourceType)}
                  onReshare={(it) => openShare(it.filePath, it.name,
                    it.resourceType === 'download' ? 'download' : 'html',
                    receivedShares.find((s) => s.id === it.id))}
                  onRefresh={loadData}
                />
              ),
            },
          ]} />
        ) : (
          <ResourceBrowser
            mode="student"
            items={browserItems}
            loading={loading}
            onOpen={(it) => handleOpenResource(it.urlPath, it.name, it.ownerUsername, it.id, it.resourceType)}
            onRefresh={loadData}
          />
        )}

        {/* 共享弹窗 */}
        <ShareDialog
          open={shareDialogOpen}
          onClose={() => setShareDialogOpen(false)}
          filePath={shareFile.path}
          fileName={shareFile.name}
          resourceType={shareType}
          existingShare={shareExisting}
          onSuccess={loadData}
        />

        {/* 新建/重命名分组弹窗 */}
        <Modal mask={{ closable: false }}
          title={groupModalTitle}
          open={groupModalOpen}
          onOk={handleGroupSubmit}
          onCancel={() => setGroupModalOpen(false)}
          okText={t('confirm')}
          cancelText={t('cancel')}
        >
          <Input
            value={groupInput}
            onChange={(e) => setGroupInput(e.target.value)}
            onPressEnter={handleGroupSubmit}
            placeholder={t('enterGroupName')}
            autoFocus
          />
        </Modal>

        {/* 自动归类：先看清要建哪些组、各收多少份，确认后才写库 */}
        <Modal mask={{ closable: false }}
          title={<span><ThunderboltOutlined /> {t('autoClassify')}</span>}
          open={classifyOpen}
          onCancel={() => setClassifyOpen(false)}
          onOk={applyClassify}
          okText={t('autoClassifyApply', { count: classifyData?.matched ?? 0 })}
          okButtonProps={{ disabled: classifyLoading || (classifyData?.matched ?? 0) === 0 }}
          confirmLoading={classifyApplying}
          cancelText={t('cancel')}
          width={620}
        >
          <Alert
            type="info" showIcon style={{ marginBottom: 12 }}
            message={t('autoClassifyTip', { count: classifyData?.candidates ?? 0 })}
            description={t('autoClassifyScopeTip') + (classifyBy === 'subkind' ? t('autoClassifyMarkTip') : '')}
          />
          <Radio.Group
            optionType="button"
            style={{ marginBottom: 12 }}
            value={classifyBy}
            onChange={(e) => {
              const by = e.target.value as resourcesApi.AutoClassifyBy
              setClassifyBy(by)
              void previewClassify(by)
            }}
            options={[
              { value: 'subkind', label: t('autoClassifyBySubkind') },
              { value: 'chapter', label: t('autoClassifyByChapter') },
              { value: 'section', label: t('autoClassifyBySection') },
            ]}
          />
          {classifyLoading ? (
            <div style={{ textAlign: 'center', padding: 32 }}><Spin /></div>
          ) : (classifyData?.groups.length ?? 0) > 0 ? (
            <div style={{ display: 'flex', flexDirection: 'column', gap: 6, maxHeight: 320, overflowY: 'auto' }}>
              {classifyData!.groups.map(g => (
                <div key={g.group_name} style={{ padding: '8px 10px', borderRadius: 6, background: token.colorFillQuaternary }}>
                  <Space size={6} wrap>
                    <FolderOutlined style={{ color: token.colorPrimary }} />
                    <Typography.Text strong>{g.group_name}</Typography.Text>
                    <Tag color={g.reused ? 'blue' : 'green'} style={{ marginInlineEnd: 0 }}>
                      {g.reused ? t('autoClassifyReuse') : t('autoClassifyNew')}
                    </Tag>
                    <Typography.Text type="secondary">{t('autoClassifyCount', { count: g.count })}</Typography.Text>
                  </Space>
                  <div>
                    <Typography.Text type="secondary" style={{ fontSize: 12 }}>{g.samples.join('、')}</Typography.Text>
                  </div>
                </div>
              ))}
              {(classifyData?.unmatched ?? 0) > 0 && (
                <Typography.Text type="secondary" style={{ fontSize: 12 }}>
                  {t('autoClassifyUnmatched', { count: classifyData!.unmatched })}
                </Typography.Text>
              )}
            </div>
          ) : (
            <Typography.Text type="secondary">{t('autoClassifyEmpty')}</Typography.Text>
          )}
        </Modal>
      </Space>

      <style>{`
        .resource-file-card:hover {
          box-shadow: 0 2px 8px rgba(0,0,0,0.1);
        }
        .resource-file-card:hover .resource-card-remove-btn {
          opacity: 1 !important;
        }
        .resource-file-card:active {
          cursor: grabbing !important;
        }
        .resource-group-item:hover .resource-group-actions {
          opacity: 1 !important;
        }
      `}</style>

      {/* H2: HTML 资源沙箱预览 —— 无 allow-same-origin, 页面脚本无法读取主站 localStorage/令牌;
          练习页通过 URL ?token= 取令牌提交（getToken 已兼容） */}
      <ResizableModal
        title={previewRes?.name || ''}
        open={!!previewRes}
        onClose={() => setPreviewRes(null)}
        storageKey="smartkb_preview_html_v2"
        flush
        footer={
          <Space>
            <a href={previewRes?.url} download style={{ textDecoration: 'none' }}>
              <Button icon={<DownloadOutlined />}>{t('common:download')}</Button>
            </a>
            <Button onClick={() => setPreviewRes(null)}>{t('curriculum:cyClose')}</Button>
          </Space>
        }
      >
        {previewRes && (
          <FilePreview url={previewRes.url} name={previewRes.name} />
        )}
      </ResizableModal>
    </Layout>
  )
}

export default HtmlFilesPage
