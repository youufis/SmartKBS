/**
 * FilePreview — 共享资源弹窗里按文件类型选择预览方式
 *
 * 之前所有文件都塞进 sandbox iframe，导致 PDF 被浏览器判为“不支持内嵌”而直接下载。
 * 现在按扩展名分流：
 *   pdf          → pdf.js 渲染（Web/桌面一致，不依赖浏览器插件）
 *   image        → <img>（antd Image 可缩放）
 *   video/audio  → 原生播放器
 *   text/markdown→ 读取文本后显示
 *   office/zip   → 浏览器无法内嵌，提示下载
 *   html/其它    → 保持原沙箱 iframe（安全边界不变）
 */
import React, { useEffect, useState } from 'react'
import { Alert, Button, Image, Spin } from 'antd'
import { FileOutlined } from '@ant-design/icons'
import { useTranslation } from 'react-i18next'
import PdfPreview from './PdfPreview'
import { previewSrc } from '../api/files'

interface Props {
  url: string
  name?: string
}

const extOf = (name: string) => (name.split('.').pop() || '').toLowerCase()

const IMAGE_EXT = new Set(['png', 'jpg', 'jpeg', 'gif', 'bmp', 'webp', 'svg', 'ico', 'avif'])
const VIDEO_EXT = new Set(['mp4', 'webm', 'ogv', 'm4v'])
const AUDIO_EXT = new Set(['mp3', 'wav', 'ogg', 'm4a', 'aac', 'flac'])
const TEXT_EXT = new Set(['txt', 'md', 'markdown', 'json', 'csv', 'log', 'yaml', 'yml'])
const OFFICE_EXT = new Set(['doc', 'docx', 'xls', 'xlsx', 'ppt', 'pptx', 'zip', 'rar', '7z', 'tar', 'gz'])

/** 文本文件：读取后展示，避免 iframe 里的默认字体/缩放体验差 */
const TextPreview: React.FC<{ url: string }> = ({ url }) => {
  const { t } = useTranslation('common')
  const [text, setText] = useState('')
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')

  useEffect(() => {
    let alive = true
    setLoading(true)
    setError('')
    fetch(url, { credentials: 'include' })
      .then(async (r) => {
        if (!r.ok) throw new Error(`HTTP ${r.status}`)
        return r.text()
      })
      .then((txt) => { if (alive) { setText(txt); setLoading(false) } })
      .catch((e) => { if (alive) { setError(e?.message || t('pdfLoadFail')); setLoading(false) } })
    return () => { alive = false }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [url])

  if (loading) {
    return <div style={{ height: '100%', display: 'flex', alignItems: 'center', justifyContent: 'center', gap: 10 }}><Spin /><span>{t('pdfLoading')}</span></div>
  }
  if (error) {
    return <div style={{ padding: 24 }}><Alert type="error" showIcon message={t('pdfLoadFail')} description={error} /></div>
  }
  return (
    <pre style={{
      margin: 0, padding: 20, height: '100%', overflow: 'auto',
      whiteSpace: 'pre-wrap', wordBreak: 'break-word',
      fontFamily: 'ui-monospace, SFMono-Regular, Consolas, "Liberation Mono", monospace',
      fontSize: 13, lineHeight: 1.7, background: 'var(--bg-container)',
    }}>{text}</pre>
  )
}

const FilePreview: React.FC<Props> = ({ url, name = '' }) => {
  const { t } = useTranslation('common')
  // 资源列表里的 display_name 通常不带扩展名，必须优先按 URL 路径判断类型
  const pathOnly = decodeURIComponent(url.split(/[?#]/)[0])
  const ext = extOf(pathOnly) || extOf(name)

  if (ext === 'pdf') return <PdfPreview url={url} name={name} />

  if (IMAGE_EXT.has(ext)) {
    return (
      <div style={{ height: '100%', overflow: 'auto', display: 'flex', alignItems: 'center', justifyContent: 'center', background: '#f0f0f0', padding: 16 }}>
        <Image
          src={url}
          alt={name}
          style={{ maxWidth: '100%', maxHeight: '100%', objectFit: 'contain' }}
          preview={{ mask: t('preview') }}
        />
      </div>
    )
  }

  if (VIDEO_EXT.has(ext)) {
    return (
      <div style={{ height: '100%', display: 'flex', alignItems: 'center', justifyContent: 'center', background: '#000' }}>
        <video src={url} controls style={{ maxWidth: '100%', maxHeight: '100%' }} />
      </div>
    )
  }

  if (AUDIO_EXT.has(ext)) {
    return (
      <div style={{ height: '100%', display: 'flex', alignItems: 'center', justifyContent: 'center', padding: 24 }}>
        <audio src={url} controls style={{ width: 'min(640px, 100%)' }} />
      </div>
    )
  }

  if (TEXT_EXT.has(ext)) return <TextPreview url={url} />

  if (OFFICE_EXT.has(ext)) {
    return (
      <div style={{ height: '100%', display: 'flex', alignItems: 'center', justifyContent: 'center', padding: 24 }}>
        <div style={{ textAlign: 'center', maxWidth: 460 }}>
          <FileOutlined style={{ fontSize: 56, color: 'var(--text-tertiary)' }} />
          <div style={{ margin: '14px 0 6px', fontWeight: 500 }}>{name}</div>
          <div style={{ fontSize: 13, color: 'var(--text-secondary)', marginBottom: 16 }}>
            {t('previewNotSupported')}
          </div>
          <Button type="primary" href={url} download>{t('download')}</Button>
        </div>
      </div>
    )
  }

  // HTML 与未知类型：走 iframe。注意 allow-same-origin 是**必须**的 ——
  // 课件要调 /api/*、要显示登录态图片，靠的就是同源 Cookie；去掉它课件全 401。
  // 代价：allow-scripts + allow-same-origin 等于没有隔离，只防跨站、不防课件自身
  // （它能读 parent.localStorage）。因此绝不能把令牌放进这里加载的 URL ——
  // 见 api/client.ts 的 authedFileUrl 对 HTML/SVG 不拼 token。
  return (
    <iframe
      src={previewSrc(url)}
      sandbox="allow-scripts allow-forms allow-popups allow-modals allow-same-origin"
      style={{ width: '100%', height: '100%', border: 'none' }}
      title={name}
    />
  )
}

export default FilePreview