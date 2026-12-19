/**
 * 文件中心：教师/管理员管理自己名下的共享文件，接收方（学生 / 其他教师）浏览「共享文件」
 * 接收侧统一走 ResourceBrowser（与「共享资源」同一套分类栏 + 统计条 + 网格/列表 + 偏好记忆），
 * 目录型共享（一个共享指向整个文件夹）在这里点开是浏览文件夹，单个文件点开是下载。
 */
import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { Badge, Button, Card, Dropdown, Drawer, Empty, Input, Layout, Space, Tooltip, Typography, theme } from 'antd'
import { message, modalApi as Modal } from '../utils/feedback'
import {
  DeleteOutlined, DownloadOutlined, FolderOpenOutlined, FolderOutlined, ReloadOutlined,
  SearchOutlined, ShareAltOutlined, UploadOutlined, EyeOutlined, DownOutlined, HistoryOutlined,
} from '@ant-design/icons'
import { useTranslation } from 'react-i18next'
import { useNavigate } from 'react-router-dom'
import PageHeader from '../components/PageHeader'
import * as sharingApi from '../api/sharing'
import * as resourcesApi from '../api/resources'
import apiClient, { authedFileUrl } from '../api/client'
import FilePreviewModal, { type PreviewFile } from '../components/FilePreviewModal'
import ShareDialog from '../components/ShareDialog'
import ResourceTrashDrawer from '../components/ResourceTrashDrawer'
import ResourceBrowser, { type BrowserItem } from '../components/ResourceBrowser'
import { getFileIcon } from '../utils/fileIcon'
import { formatBytes, getFileKind, KIND_COLOR } from '../utils/fileKind'
import { useAuthStore } from '../stores/authStore'
import { reportLoadError } from '../utils/loadError'
import NarrowTable from '../components/NarrowTable'
import { useIsMobile } from '../hooks/useIsMobile'
import { relativeTime, fullTime } from '../utils/relativeTime'

interface DownloadFile {
  name: string
  path: string
  size: number
  mtime: string
  is_dir?: boolean
}

/** 后端没给 is_dir 时的兜底（旧版本产物）：末段没有扩展名就按目录处理 */
const looksLikeDir = (p: string) => {
  const clean = String(p || '').replace(/\/+$/, '')
  const last = clean.split('/').pop() || ''
  return !/\.[a-zA-Z0-9]+$/.test(last)
}

/** embedded = 嵌在「资源管理」的页签里：外层卡片已经有 24px 内边距，自己再加一层就空了 */
const DownloadsPage: React.FC<{ embedded?: boolean }> = ({ embedded }) => {
  const { t } = useTranslation('system')
  const navigate = useNavigate()
  const { token } = theme.useToken()
  const user = useAuthStore((s) => s.user)
  const username = user?.username || ''
  const isStudent = user?.role === 'student'
  const isMobile = useIsMobile()

  // ── 我的文件（教师/管理员） ──
  const [files, setFiles] = useState<DownloadFile[]>([])
  const [loading, setLoading] = useState(false)
  const [usage, setUsage] = useState(0)
  const [quota, setQuota] = useState(0)
  const [usageStr, setUsageStr] = useState('')
  const [quotaStr, setQuotaStr] = useState('')
  /** 存储用量：桌面挂在表格 footer；窄屏走卡片没有 footer，就单独渲染一行 */
  const storageLine = (
    <Typography.Text type="secondary" style={{ fontSize: 12, display: 'block', padding: '8px 12px 0' }}>
      {t('storageUsed')} {usageStr}
      {quota > 0 ? ` / ${t('quota')} ${quotaStr}（${(usage / quota * 100).toFixed(1)}%）` : ` / ${t('quota')} ${quotaStr}`}
    </Typography.Text>
  )
  const [uploadDir, setUploadDir] = useState('')
  const dirInputRef = useRef<HTMLInputElement>(null)
  const fileInputRef = useRef<HTMLInputElement>(null)
  const [ownPage, setOwnPage] = useState(1)
  const [ownPageSize, setOwnPageSize] = useState(50)
  // 回收站：和「网页管理」共用一套（后端按 scope 区分来源），这里只需要开关与计数
  const [trashOpen, setTrashOpen] = useState(false)
  const [trashCount, setTrashCount] = useState(0)

  const refreshTrashCount = async () => {
    try {
      setTrashCount(await resourcesApi.listTrash().then((r) => r.count))
    } catch {
      /* 回收站计数拿不到不算错 */
    }
  }

  // ── 共享 ──
  const [shareDialogOpen, setShareDialogOpen] = useState(false)
  const [shareFile, setShareFile] = useState<{ path: string; name: string }>({ path: '', name: '' })
  const [shareExisting, setShareExisting] = useState<sharingApi.ShareItem | null>(null)
  const [shareInherited, setShareInherited] = useState(false)
  const [myShares, setMyShares] = useState<sharingApi.ShareItem[]>([])
  const [receivedShares, setReceivedShares] = useState<sharingApi.ShareItem[]>([])

  // ── 搜索（只作用于「我的文件」表格，接收侧的搜索由 ResourceBrowser 自管） ──
  const [searchText, setSearchText] = useState('')
  const [selectedPaths, setSelectedPaths] = useState<string[]>([])
  const handleSearchChange = (e: React.ChangeEvent<HTMLInputElement>) => {
    setSearchText(e.target.value)
    setOwnPage(1)
  }

  // ── 浏览共享目录 ──
  const [browseDirOpen, setBrowseDirOpen] = useState(false)
  /** 统一预览弹窗：PDF / 图片 / 音视频 / 文本都在应用内看，不再 window.open */
  const [previewFile, setPreviewFile] = useState<PreviewFile | null>(null)
  const [browseDirInfo, setBrowseDirInfo] = useState<{ owner: string; dirPath: string; dirName: string } | null>(null)
  const [browseDirFiles, setBrowseDirFiles] = useState<DownloadFile[]>([])
  const [browseDirLoading, setBrowseDirLoading] = useState(false)
  const openBrowseDir = async (owner: string, dirPath: string, dirName: string) => {
    setBrowseDirInfo({ owner, dirPath, dirName })
    setBrowseDirOpen(true)
    setBrowseDirLoading(true)
    // 先清掉上一个目录的文件：标题已经换成这个目录了，列表还是上一个的话就是串数据
    setBrowseDirFiles([])
    try {
      const { data } = await apiClient.get('/api/downloads/shared-list', {
        params: { owner, dir_path: dirPath },
      })
      if (data.error) {
        // 目录被删 / 共享被撤时给个明确提示，别让抽屉空着让人以为没文件
        message.error(data.error)
        setBrowseDirFiles([])
      } else {
        setBrowseDirFiles(data.files || [])
      }
    } catch {
      setBrowseDirFiles([])
    } finally {
      setBrowseDirLoading(false)
    }
  }

  const loadShares = async () => {
    try {
      const [myRes, receivedRes] = await Promise.all([
        sharingApi.getMyShares(),
        sharingApi.getReceivedShares(),
      ])
      setMyShares(myRes.shares)
      setReceivedShares(receivedRes.shares.filter((s) => s.resource_type === 'download'))
    } catch (err) { reportLoadError(err, { key: 'DownloadsPage.loadShares', retry: () => { void loadShares() } }) }
  }

  // 检查文件/目录是否已共享（精确匹配或继承自目录共享）
  const isFileShared = (filePath: string) => {
    return myShares.some((s) => {
      // 规范化路径，去掉末尾的 /
      const sp = s.file_path.replace(/\/+$/, '')
      const fp = filePath.replace(/\/+$/, '')
      return sp === fp || fp.startsWith(sp + '/')
    })
  }

  // 查找文件最相关的共享记录：优先精确匹配，其次找最近的父目录共享
  const findShareRecord = (filePath: string): { record: sharingApi.ShareItem | null; inherited: boolean } => {
    const fp = filePath.replace(/\/+$/, '')
    // 精确匹配优先
    const exact = myShares.find((s) => s.file_path.replace(/\/+$/, '') === fp)
    if (exact) return { record: exact, inherited: false }
    // 按路径深度排序，找最匹配的目录共享（路径最长的前缀）
    const dirShares = myShares
      .filter((s) => fp.startsWith(s.file_path.replace(/\/+$/, '') + '/'))
      .sort((a, b) => b.file_path.length - a.file_path.length)
    if (dirShares[0]) return { record: dirShares[0], inherited: true }
    return { record: null, inherited: false }
  }

  const openShare = (filePath: string, fileName: string) => {
    setShareFile({ path: filePath, name: fileName })
    const { record, inherited } = findShareRecord(filePath)
    setShareExisting(record)
    setShareInherited(inherited)
    setShareDialogOpen(true)
  }

  const loadData = useCallback(async () => {
    setSelectedPaths([])
    setLoading(true)
    try {
      if (!isStudent) {
        const { data } = await apiClient.get('/api/downloads/list')
        setFiles(data.files || [])
        setUsage(data.usage || 0)
        setQuota(data.quota || 0)
        setUsageStr(data.usage_str || '')
        setQuotaStr(data.quota_str || '')
      }
      await loadShares()
    } catch {
      // 单条失败不阻断整体流程
    } finally {
      setLoading(false)
    }
  }, [isStudent])

  const loadFilesRef = useRef(loadData)
  useEffect(() => { loadFilesRef.current = loadData })
  useEffect(() => {
    const timer = setTimeout(() => loadFilesRef.current(), 0)
    refreshTrashCount()
    return () => clearTimeout(timer)
  }, [])

  // 上传单个文件到指定子目录
  const uploadSingleFile = async (file: File, subPath: string): Promise<string> => {
    const formData = new FormData()
    formData.append('file0', file)
    formData.append('path0', subPath)
    try {
      const token = localStorage.getItem('smartkb_token')
      const resp = await fetch('/api/downloads/upload', {
        method: 'POST',
        headers: token ? { Authorization: `Bearer ${token}` } : {},
        body: formData,
      })
      const data = await resp.json()
      if (!resp.ok) {
        return data.detail || t('requestFailed', { status: resp.status })
      }
      if (data.errors && data.errors.length > 0) {
        return data.errors[0]
      }
      return data.success ? '' : t('uploadFailed')
    } catch (err: unknown) {
      return err instanceof Error ? err.message : t('networkError')
    }
  }

  // 上传多个文件
  const handleUploadFiles = async (e: React.ChangeEvent<HTMLInputElement>) => {
    const fileList = e.target.files
    if (!fileList || fileList.length === 0) return
    const basePath = uploadDir.trim().replace(/\\/g, '/')
    const total = fileList.length
    let success = 0
    let fail = 0
    message.loading({ content: t('uploadingFiles', { count: total }), key: 'fileUpload' })
    const errors: string[] = []
    for (let i = 0; i < total; i++) {
      // 逐文件推进度：多文件时「上传中」不再是个黑盒
      message.loading({ content: t('uploadingProgress', { done: i + 1, total }), key: 'fileUpload', duration: 0 })
      const err = await uploadSingleFile(fileList[i], basePath)
      if (err) {
        fail++
        errors.push(err)
      } else {
        success++
      }
    }
    e.target.value = ''
    message.destroy('fileUpload')
    if (errors.length > 0) {
      message.warning(t('uploadResultWithError', { success, fail, error: errors[0] }))
    } else {
      message.success(t('uploadComplete', { count: success }))
    }
    loadData()
  }

  // 上传整个目录
  const handleUploadDir = async (e: React.ChangeEvent<HTMLInputElement>) => {
    const fileList = e.target.files
    if (!fileList || fileList.length === 0) return

    const basePath = uploadDir.trim().replace(/\\/g, '/')
    const total = fileList.length
    let success = 0
    let fail = 0
    const errors: string[] = []

    message.loading({ content: t('uploadingFiles', { count: total }), key: 'dirUpload' })

    for (let i = 0; i < total; i++) {
      message.loading({ content: t('uploadingProgress', { done: i + 1, total }), key: 'dirUpload', duration: 0 })
      const file = fileList[i]
      // 获取相对于选定目录的路径
      // webkitRelativePath 格式: "subdir/filename"
      const relPath = (file as File & { webkitRelativePath?: string }).webkitRelativePath || file.name
      const dirParts = relPath.split('/')
      // 去掉文件名，只保留目录部分
      dirParts.pop()
      const subDir = dirParts.length > 0 ? dirParts.join('/') : ''
      // 拼接基础目录和相对子目录
      const fullSubPath = basePath ? `${basePath}/${subDir}` : subDir

      const err = await uploadSingleFile(file, fullSubPath)
      if (err) {
        fail++
        errors.push(err)
      } else {
        success++
      }
    }

    e.target.value = ''
    message.destroy('dirUpload')
    if (errors.length > 0) {
      message.warning(t('uploadResultWithError', { success, fail, error: errors[0] }))
    } else {
      message.success(t('uploadComplete', { count: success }))
    }
    loadData()
  }

  const handleBatchDelete = () => {
    const names = selectedPaths.slice()
    if (!names.length) return
    const picked = files.filter((f) => names.includes(f.path))
    const totalBytes = picked.reduce((n, f) => n + (f.is_dir ? 0 : (f.size || 0)), 0)
    Modal.confirm({
      title: t('batchDeleteConfirmTitle', { count: names.length }),
      // 只勾选目录时体积为 0，"共 0 B" 读起来像出了错，改用无体积后缀的文案
      content: totalBytes > 0
        ? t('batchDeleteConfirmHint', { size: formatBytes(totalBytes) })
        : t('batchDeleteConfirmHintNoSize'),
      okButtonProps: { danger: true },
      onOk: async () => {
        try {
          const { data } = await apiClient.post('/api/downloads/batch-delete', { filenames: names })
          if (data && data.success === false && data.error) {
            message.error(data.error)
            return
          }
          const failed: any[] = (data.results || []).filter((r: any) => !r.ok)
          if (failed.length) {
            Modal.warning({
              title: t('batchDeletePartial', { ok: data.deleted, fail: data.failed }),
              content: (
                <ul style={{ margin: 0, paddingLeft: 18, maxHeight: 240, overflow: 'auto' }}>
                  {failed.slice(0, 10).map((r: any) => (
                    <li key={r.path}><Typography.Text style={{ fontSize: 12 }}>{r.path}: {r.error}</Typography.Text></li>
                  ))}
                </ul>
              ),
            })
          } else {
            message.success(t('batchDeleteDone', { count: data.deleted }))
          }
        } catch (err: any) {
          message.error(err?.response?.data?.detail || t('deleteFailed'))
        } finally {
          setSelectedPaths([])
          void loadData()
        }
      },
    })
  }

  const handleDelete = (filename: string) => {
    Modal.confirm({
      // 旧代码用的是 system.confirmDelete（"确认删除此用户？"，那是用户管理页的文案），
      // 顺手换成文件自己的文案，并说明先进回收站
      title: t('deleteFileTitle'),
      content: t('confirmDeleteFileContent', { filename }),
      onOk: async () => {
        try {
          const { data } = await apiClient.post('/api/downloads/delete', { filename })
          if (data.success) {
            if (data.message) message.success(data.message)
            loadData()
            refreshTrashCount()
          } else {
            message.error(data.error || t('deleteFailed'))
          }
        } catch {
          // 删除失败已由接口返回提示，这里不再重复弹窗
        }
      },
    })
  }

  // 构造下载链接（按用户隔离）
  const buildDownloadUrl = (record: DownloadFile) => {
    // 如果 path 就是文件名本身（根目录），sep 直接使用 name
    // 如果 path 包含子目录（如 "subdir/文件.png"），则保留子目录路径
    const sep = record.path
    return `/api/files/${encodeURIComponent(`${username}/downloads/${sep}`)}`
  }

  // ── 接收侧：条目映射 ──
  const browserItems = useMemo<BrowserItem[]>(() => receivedShares.map((s) => {
    const isDir = typeof s.is_dir === 'boolean'
      ? s.is_dir
      : looksLikeDir(s.file_path)
    const size = formatBytes(s.total_size || 0)
    return {
      id: s.id,
      name: s.file_name,
      urlPath: s.url_path || s.file_path,
      filePath: s.file_path,
      resourceType: 'download',
      entryType: isDir ? ('dir' as const) : ('file' as const),
      sub: isDir
        ? ((s.file_count || 0) > 0 ? t('dirStat', { count: s.file_count, size }) : undefined)
        : ((s.total_size || 0) > 0 ? size : undefined),
      ownerUsername: s.owner_username,
      ownerName: s.owner_name,
      ownerRole: s.owner_role,
      shareScope: s.share_scope,
      targetGrade: s.target_grade,
      targetClass: s.target_class,
      createdAt: s.created_at,
      viewedAt: s.viewed_at,
      viewCount: s.view_count,
      courseName: s.course_name,
      kpName: s.kp_name,
      bindingCount: s.binding_count,
      subKind: s.sub_kind,
      shareCount: s.share_count,
      sharedBy: s.shared_by,
    }
  }), [receivedShares, t])

  /** 自己名下也有同一份文件时，「再共享给学生」才有意义（否则会把别人目录里的路径当成自己的文件共享） */
  const ownPathSet = useMemo(
    () => new Set(files.map((f) => f.path.replace(/\/+$/, ''))),
    [files],
  )

  const openItem = (it: BrowserItem) => {
    if (it.entryType === 'dir') {
      void openBrowseDir(it.ownerUsername, it.filePath, it.name)
      return
    }
    // 学生点开文件时后端 serve_static_file 会记浏览日志（含目录型共享的归属），无需前端再埋点
    // 桌面版里 window.open 会被 setWindowOpenHandler 甩给系统浏览器（没有登录态 → 401），
    // 所以统一走应用内预览弹窗
    setPreviewFile({ url: authedFileUrl(`/api/files/${it.urlPath}`), name: it.name })
  }

  const columns = [
    {
      title: t('filePath'),
      dataIndex: 'path',
      key: 'path',
      render: (path: string, record: DownloadFile) => (
        <Space>
          {record.is_dir
            ? <FolderOutlined style={{ color: KIND_COLOR.dir }} />
            : getFileIcon(record.name || path)}
          {record.is_dir ? (
            <Typography.Text strong>{record.name}/</Typography.Text>
          ) : (
            <Typography.Text
              style={{ cursor: 'pointer' }}
              onClick={() => setPreviewFile({ url: authedFileUrl(buildDownloadUrl(record)), name: record.name || path })}
            >
              {path}
            </Typography.Text>
          )}
        </Space>
      ),
    },
    {
      title: t('fileSize'),
      dataIndex: 'size',
      key: 'size',
      width: 110,
      render: (size: number, record: DownloadFile) => (record.is_dir ? '-' : formatBytes(size)),
    },
    {
      title: t('updateTime'),
      dataIndex: 'mtime',
      key: 'mtime',
      width: 150,
      render: (mtime: string) => mtime ? (
        <Tooltip title={fullTime(mtime)}><Typography.Text type="secondary" style={{ fontSize: 12 }}>{relativeTime(mtime)}</Typography.Text></Tooltip>
      ) : '-',
    },
    {
      title: t('actions'),
      key: 'actions',
      width: 180,
      render: (_: unknown, record: DownloadFile) => (
        <Space>
          {!record.is_dir && (
            <Tooltip title={t('download')}>
              <Button type="link" icon={<DownloadOutlined />}
                href={authedFileUrl(buildDownloadUrl(record))}
                target="_blank" />
            </Tooltip>
          )}
          <Tooltip title={record.is_dir ? t('shareDir') : (isFileShared(record.path) ? t('sharedClickManage') : t('clickToShare'))}>
            <Button type="link" size="small"
              icon={<ShareAltOutlined />}
              style={{ color: isFileShared(record.path) ? token.colorError : token.colorTextDescription }}
              onClick={() => openShare(record.path, record.name)} />
          </Tooltip>
          <Tooltip title={t('delete')}>
            <Button type="link" danger icon={<DeleteOutlined />}
              onClick={() => handleDelete(record.path)} />
          </Tooltip>
        </Space>
      ),
    },
  ]

  // 我的文件：文件按更新时间倒序排前面，目录收在最后（按名称）。
  // 后端是按文件名扫描的顺序，新传的文件常常落在列表末尾，用户得靠搜索才找得到；
  // 目录压在最上面又会把刚传的文件推到下面，所以放到末尾。
  const ownShown = files
    .filter((f) => {
      if (f.name === 'index.html') return false
      if (!searchText.trim()) return true
      const kw = searchText.trim().toLowerCase()
      return f.name.toLowerCase().includes(kw) || f.path.toLowerCase().includes(kw)
    })
    .sort((a, b) => {
      const aDir = !!a.is_dir
      const bDir = !!b.is_dir
      if (aDir !== bDir) return aDir ? 1 : -1
      if (aDir) return a.name.localeCompare(b.name, 'zh-CN')
      return (b.mtime || '').localeCompare(a.mtime || '')
    })

  return (
    <Layout style={{ height: 'calc(100vh - 112px)', background: token.colorBgContainer, borderRadius: 8, overflow: 'auto', padding: embedded ? 0 : 24 }}>
      {/* 隐藏的文件选择器：上传入口统一在页头，这里只是它们的落点。
          放在 Space 外面 —— 放进 Space 会变成两个零高度的 item，白白多出 2 个 16px 间距，
          页头卡片被往下顶一截（之前比「网页管理」多空出 ~30px）。 */}
      {!isStudent && (
        <>
          <input ref={fileInputRef} type="file" multiple onChange={handleUploadFiles} style={{ display: 'none' }} />
          <input ref={dirInputRef} type="file" multiple
            {...({ webkitdirectory: '', directory: '' } as React.InputHTMLAttributes<HTMLInputElement>)}
            onChange={handleUploadDir} style={{ display: 'none' }} />
        </>
      )}

      <Space orientation="vertical" style={{ width: '100%' }} size={16}>
        <PageHeader
          icon={<FolderOpenOutlined />}
          title={isStudent ? t('sharedFiles') : t('fileCenter')}
          subtitle={t('downloadsSubtitle')}
          extra={(
            <>
              {!isStudent && (
                <>
                  {/* 目标子目录跟上传按钮绑在一起：以前这两件事分在两张卡里，改目录还得先滚回去 */}
                  <Space size={6} align="center" wrap>
                    <Typography.Text type="secondary" style={{ fontSize: 12 }}>{t('uploadToSubdir')}</Typography.Text>
                    <Typography.Text
                      editable={{ onChange: (val) => setUploadDir(val), tooltip: t('uploadToSubdir') }}
                      style={{
                        fontFamily: 'monospace', background: token.colorFillTertiary,
                        padding: '2px 8px', borderRadius: 4, fontSize: 12,
                      }}
                    >
                      {uploadDir || t('rootDir')}
                    </Typography.Text>
                  </Space>
                  {/* Dropdown.Button 在 antd 6 已废弃，用 Space.Compact 拼一个同款分裂按钮 */}
                  <Space.Compact>
                    <Button type="primary" icon={<UploadOutlined />} onClick={() => fileInputRef.current?.click()}>
                      {t('uploadFileBtn')}
                    </Button>
                    <Dropdown
                      trigger={['click']}
                      menu={{
                        items: [
                          { key: 'dir', icon: <FolderOpenOutlined />, label: t('uploadDirBtn') },
                          { type: 'divider' as const },
                          { key: 'hint', disabled: true, label: t('uploadOtherHint') },
                        ],
                        onClick: ({ key }) => {
                          if (key === 'dir') dirInputRef.current?.click();
                        },
                      }}
                    >
                      <Button type="primary" icon={<DownOutlined />} aria-label={t('uploadDirBtn')} />
                    </Dropdown>
                  </Space.Compact>
                  {selectedPaths.length > 0 && (
                    <Button danger icon={<DeleteOutlined />} onClick={handleBatchDelete}>
                      {t('batchDelete', { count: selectedPaths.length })}
                    </Button>
                  )}
                </>
              )}
              {!isStudent && (
                <Tooltip title={trashCount > 0
                  ? t('common:resource.trashWithCount', { count: trashCount })
                  : t('common:resource.trash')}>
                  <Badge count={trashCount} size="small" offset={[-2, 2]}>
                    <Button onClick={() => setTrashOpen(true)}>{t('common:resource.trash')}</Button>
                  </Badge>
                </Tooltip>
              )}
              <Button icon={<ReloadOutlined />} onClick={loadData} loading={loading}
                aria-label={t('refresh')} />
            </>
          )}
        />

        {!isStudent && (
          <>
            <Card
              size="small"
              title={<Space size={6}><FolderOutlined style={{ color: KIND_COLOR.dir }} />{t('myFiles')}</Space>}
              extra={(
                <Input
                  placeholder={t('searchFileName')}
                  prefix={<SearchOutlined style={{ color: token.colorTextDescription }} />}
                  value={searchText}
                  onChange={handleSearchChange}
                  allowClear
                  size="small"
                  style={{ width: 220 }}
                />
              )}
              styles={{ body: { padding: '0 8px 8px' } }}
            >
              {/* 4 列文件表在 390px 下要横滑 457px 才能看到「操作」列，窄屏改卡片 */}
              {isMobile && storageLine}
              <NarrowTable
                dataSource={ownShown}
                columns={columns}
                rowKey="path"
                rowSelection={{
                  selectedRowKeys: selectedPaths,
                  // antd 默认 preserveSelectedRowKeys=false：翻页后在新页勾选时 onChange 只回传当前页的键，
                  // 第一页已选会被静默丢掉 —— 跨页多选必须显式保留
                  preserveSelectedRowKeys: true,
                  onChange: (keys: React.Key[]) => setSelectedPaths(keys.map(String)),
                  getCheckboxProps: (record: DownloadFile) => ({ disabled: record.name === 'index.html' }),
                }}
                loading={loading}
                size="small"
                cardTitleKey="path"
                cardPageSize={ownPageSize}
                pagination={{
                  current: ownPage,
                  pageSize: ownPageSize,
                  size: 'small',
                  showSizeChanger: true,
                  pageSizeOptions: ['20', '50', '100'],
                  showTotal: (n) => t('totalFiles', { count: n }),
                  onChange: (p, ps) => {
                    if (ps !== ownPageSize) { setOwnPageSize(ps); setOwnPage(1) } else { setOwnPage(p) }
                  },
                }}
                locale={{
                  emptyText: (
                    <Empty
                      image={Empty.PRESENTED_IMAGE_SIMPLE}
                      description={<Typography.Text type="secondary">{searchText.trim() ? t('noMatchFiles') : t('noOwnFiles')}</Typography.Text>}
                    >
                      {!searchText.trim() && (
                        <Space wrap>
                          <Button type="primary" icon={<UploadOutlined />} onClick={() => fileInputRef.current?.click()}>
                            {t('uploadFileBtn')}
                          </Button>
                          <Button type="link" onClick={() => navigate('/shared-center?tab=manage')}>
                            {t('goWebManage')}
                          </Button>
                        </Space>
                      )}
                    </Empty>
                  ),
                }}
                footer={() => storageLine}
              />
            </Card>
          </>
        )}

        {/* ── 共享给我的文件（学生端 = 「共享文件」标签页本体） ── */}
        <Card
          size="small"
          title={<Space size={6}><ShareAltOutlined style={{ color: token.colorPrimary }} />{t('receivedFiles')}</Space>}
          extra={(
            <Typography.Text type="secondary" style={{ fontSize: 12 }}>
              {t('totalFiles', { count: browserItems.length })}
            </Typography.Text>
          )}
        >
          <ResourceBrowser
            variant="files"
            mode={isStudent ? 'student' : 'teacher'}
            items={browserItems}
            loading={loading}
            onOpen={openItem}
            onReshare={isStudent ? undefined : (it) => openShare(it.filePath, it.name)}
            canReshare={(it) => ownPathSet.has(it.filePath.replace(/\/+$/, ''))}
            onRefresh={loadData}
          />
        </Card>

        {/* 浏览共享目录抽屉 */}
        {browseDirInfo && (
          <Drawer
            title={<><FolderOpenOutlined style={{ color: KIND_COLOR.dir, marginRight: 8 }} />{browseDirInfo.dirName || t('sharedDir')}</>}
            open={browseDirOpen}
            onClose={() => setBrowseDirOpen(false)}
            size={600}
            extra={(
              <Button type="text" icon={<ReloadOutlined />} onClick={() => {
                void openBrowseDir(browseDirInfo.owner, browseDirInfo.dirPath, browseDirInfo.dirName)
              }} loading={browseDirLoading}>{t('refresh')}</Button>
            )}
          >
            <Typography.Text type="secondary" style={{ display: 'block', marginBottom: 12 }}>
              {t('sharedDirFromPrefix')} <strong>{browseDirInfo.owner}</strong> {t('sharedDirFromSuffix')}
            </Typography.Text>
            {browseDirFiles.length === 0 && !browseDirLoading ? (
              <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description={(
                <Typography.Text type="secondary">{t('noFilesInDir')}</Typography.Text>
              )} />
            ) : (
              <div style={{ border: `1px solid ${token.colorBorderSecondary}`, borderRadius: 8, overflow: 'hidden' }}>
                {browseDirFiles.map((item, idx) => {
                  const fileUrl = `/api/files/${encodeURIComponent(`${browseDirInfo.owner}/downloads/${item.path}`)}`
                  const kind = getFileKind(item.path || item.name)
                  return (
                    <div
                      key={item.path}
                      style={{
                        display: 'flex', alignItems: 'center', gap: 10, padding: '9px 12px', minWidth: 0,
                        background: idx % 2 ? token.colorFillQuaternary : 'transparent',
                        borderBottom: idx === browseDirFiles.length - 1 ? 'none' : `1px solid ${token.colorBorderSecondary}`,
                      }}
                    >
                      <span style={{ flexShrink: 0, color: KIND_COLOR[kind] }}>{getFileIcon(item.path || item.name, { fontSize: 16 })}</span>
                      <div style={{ flex: 1, minWidth: 0 }}>
                        <Typography.Text
                          style={{ fontSize: 13, cursor: 'pointer' }}
                          ellipsis
                          onClick={() => setPreviewFile({ url: authedFileUrl(fileUrl), name: item.name })}
                        >
                          {item.name}
                        </Typography.Text>
                        <div>
                          <Typography.Text type="secondary" style={{ fontSize: 11.5 }}>
                            {formatBytes(item.size)}{item.mtime ? ` · ${item.mtime}` : ''}
                          </Typography.Text>
                        </div>
                      </div>
                      <Button size="small" icon={<EyeOutlined />} onClick={() => setPreviewFile({ url: authedFileUrl(fileUrl), name: item.name })}>
                        {t('preview')}
                      </Button>
                      <Button size="small" type="primary" ghost icon={<DownloadOutlined />} href={authedFileUrl(fileUrl)} download>
                        {t('download')}
                      </Button>
                    </div>
                  )
                })}
              </div>
            )}
          </Drawer>
        )}

        {/* 统一文件预览弹窗（PDF 走 pdf.js，office 明确提示下载） */}
        <FilePreviewModal file={previewFile} onClose={() => setPreviewFile(null)} storageKey="smartkb_preview_download_v1" />

        {/* 回收站（与「网页管理」共用） */}
        <ResourceTrashDrawer
          open={trashOpen}
          onClose={() => setTrashOpen(false)}
          onChanged={() => { refreshTrashCount(); loadData() }}
        />

        {/* 共享弹窗 */}
        <ShareDialog
          open={shareDialogOpen}
          onClose={() => setShareDialogOpen(false)}
          filePath={shareFile.path}
          fileName={shareFile.name}
          resourceType="download"
          existingShare={shareExisting}
          inheritedFromDir={shareInherited}
          onSuccess={loadShares}
        />
      </Space>
    </Layout>
  )
}

export default DownloadsPage
