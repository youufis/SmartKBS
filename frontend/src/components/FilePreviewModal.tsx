/**
 * FilePreviewModal — 通用文件预览弹窗（ResizableModal + FilePreview）
 *
 * 共享资源、文件中心、课程绑定的资源列表都用它。
 * 以前这些入口各自 `window.open('/api/files/...')`：
 *   · 桌面版 main.js 的 setWindowOpenHandler 会把它甩给系统浏览器，而那边没有登录态
 *     （URL 里也没带 token）→ 401；
 *   · PDF 还依赖浏览器/Electron 的内置查看器，桌面版默认没开插件 → 变成下载。
 * 统一走弹窗预览：PDF 用 pdf.js，图片/音视频/文本用原生标签，office 明确提示下载。
 */
import React from 'react'
import { Button, Space } from 'antd'
import { DownloadOutlined } from '@ant-design/icons'
import { useTranslation } from 'react-i18next'
import ResizableModal from './ResizableModal'
import FilePreview from './FilePreview'

export interface PreviewFile {
  /** 已带鉴权参数的完整 URL（调用方用 authedFileUrl 包好） */
  url: string
  name: string
}

interface Props {
  file: PreviewFile | null
  onClose: () => void
  /** 尺寸/位置记忆键：多个入口各自独立，互不覆盖 */
  storageKey?: string
}

const FilePreviewModal: React.FC<Props> = ({ file, onClose, storageKey = 'smartkb_file_preview_v1' }) => {
  const { t } = useTranslation('common')
  return (
    <ResizableModal
      title={file?.name || ''}
      open={!!file}
      onClose={onClose}
      storageKey={storageKey}
      flush
      footer={(
        <Space>
          {file && (
            <a href={file.url} download style={{ textDecoration: 'none' }}>
              <Button icon={<DownloadOutlined />}>{t('download')}</Button>
            </a>
          )}
          <Button onClick={onClose}>{t('close')}</Button>
        </Space>
      )}
    >
      {file && <FilePreview url={file.url} name={file.name} />}
    </ResizableModal>
  )
}

export default FilePreviewModal