import React, { useState, useEffect } from 'react'
import { Layout, Card, Space, Button, Typography } from 'antd'
import { message } from '../utils/feedback'
import { ReloadOutlined } from '@ant-design/icons'
import { getFileIcon } from '../utils/fileIcon'
import * as resourcesApi from '../api/resources'
import { authedFileUrl } from '../api/client'
import FilePreviewModal, { type PreviewFile } from '../components/FilePreviewModal'
import type { ResourceFile } from '../types'
import { useTranslation } from 'react-i18next'

// 子目录名 → 中文标题映射
const CATEGORY_MAP: Record<string, string> = {
  gt: '通用技术',
  it: '信息技术',
  ai: '人工智能通识',
  puzzle: 'PUZZLE益智',
  AIGK: '课堂互动',
  downloads: '文件中心',
}

const ResourceCategoryPage: React.FC<{ subdir: string; title?: string }> = ({ subdir, title }) => {
  const { t } = useTranslation('system')
  const displayTitle = title || CATEGORY_MAP[subdir] || subdir
  const [files, setFiles] = useState<ResourceFile[]>([])
  const [loading, setLoading] = useState(false)
  /** 统一预览弹窗：以前是 <a target="_blank">，桌面版会跳系统浏览器且没有登录态 */
  const [previewFile, setPreviewFile] = useState<PreviewFile | null>(null)

  const loadData = async () => {
    setLoading(true)
    try {
      const res = await resourcesApi.listResources()
      // 筛选出属于该子目录的文件（url_path 以 root/html/{subdir}/ 开头）
      const filtered = res.files.filter((f: ResourceFile) =>
        f.url_path?.startsWith(`root/html/${subdir}/`)
      )
      // 也包含子目录下 index.html 但不显示目录本身
      setFiles(filtered)
    } catch {
    } finally {
      setLoading(false)
    }
  }

  useEffect(() => { loadData() }, [subdir])

  return (
    <Layout style={{ height: 'calc(100vh - 112px)', background: 'var(--bg-container)', borderRadius: 8, overflow: 'auto', padding: 24 }}>
      <Space orientation="vertical" style={{ width: '100%' }} size={16}>
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
          <Typography.Title level={4} style={{ margin: 0 }}>📂 {displayTitle}</Typography.Title>
          <Button icon={<ReloadOutlined />} onClick={loadData} loading={loading}>{t('refresh')}</Button>
        </div>
        <div style={{ display: 'flex', flexWrap: 'wrap', gap: 8 }}>
          {files.map((f) => {
            const fileUrl = `/api/files/${f.url_path || f.name}`
            return (
            <Card key={f.path} size="small" hoverable style={{ width: 280 }}>
              <Card.Meta
                avatar={getFileIcon(f.url_path || f.name, { fontSize: 18})}
                title={
                  <Typography.Text
                    style={{ wordBreak: 'break-all', whiteSpace: 'normal', cursor: 'pointer', color: '#1677ff' }}
                    onClick={() => setPreviewFile({ url: authedFileUrl(fileUrl), name: f.display_name || f.name })}
                  >
                    {f.display_name}
                  </Typography.Text>
                }
              />
            </Card>
            )
          })}
          {files.length === 0 && <Typography.Text type="secondary">{t('noFiles')}</Typography.Text>}
        </div>
      </Space>
      <FilePreviewModal file={previewFile} onClose={() => setPreviewFile(null)} storageKey="smartkb_preview_category_v1" />
    </Layout>
  )
}

export default ResourceCategoryPage
