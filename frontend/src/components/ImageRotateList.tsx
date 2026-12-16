import React, { useEffect, useState } from 'react'
import { Button, Space, Tooltip, Typography } from 'antd'
import {
  DeleteOutlined, FileOutlined, RotateLeftOutlined, RotateRightOutlined,
} from '@ant-design/icons'
import { useTranslation } from 'react-i18next'
import { message } from '../utils/feedback'
import { canRotateImage, isImageFile, rotateImageFile } from '../utils/imageRotate'

interface Props {
  files: File[]
  onChange: (files: File[]) => void
  onRemove?: (index: number) => void
  /** 缩略图最大高度，默认 90 */
  previewHeight?: number
  /** 只读：不显示删除/旋转（例如仅展示） */
  readonly?: boolean
  /** 是否连非图片文件也渲染成卡片（默认 true；聊天附件区只看图） */
  showNonImages?: boolean
  /** 是否显示文件大小（作业提交需要；聊天预览不需要） */
  showSize?: boolean
}

function formatBytes(n: number): string {
  if (n < 1024) return `${n} B`
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KB`
  return `${(n / 1024 / 1024).toFixed(1)} MB`
}

const FileCard: React.FC<{
  file: File
  rotating: boolean
  previewHeight: number
  readonly?: boolean
  showSize?: boolean
  onRotate?: (degrees: number) => void
  onRemove?: () => void
}> = ({ file, rotating, previewHeight, readonly, showSize, onRotate, onRemove }) => {
  const { t, i18n } = useTranslation('common')
  const isEn = i18n.language?.startsWith('en')
  const tr = (key: string, zh: string, en: string) => t(key, { defaultValue: isEn ? en : zh })
  const [url, setUrl] = useState('')
  const image = isImageFile(file)
  const rotatable = canRotateImage(file)

  useEffect(() => {
    if (!image) return
    const next = URL.createObjectURL(file)
    setUrl(next)
    return () => URL.revokeObjectURL(next)
  }, [file, image])

  return (
    <div className="image-rotate-card" style={{
      width: 174,
      padding: 6,
      border: '1px solid var(--border-color)',
      borderRadius: 8,
      background: 'var(--bg-container)',
      display: 'flex',
      flexDirection: 'column',
      alignItems: 'center',
      gap: 4,
    }}>
      <div style={{
        width: '100%',
        height: previewHeight,
        display: 'flex',
        alignItems: 'center',
        justifyContent: 'center',
        overflow: 'hidden',
        borderRadius: 4,
        background: 'var(--bg-layout)',
      }}>
        {image && url ? (
          <img
            src={url}
            alt={file.name}
            style={{ maxWidth: '100%', maxHeight: '100%', objectFit: 'contain' }}
          />
        ) : (
          <FileOutlined style={{ fontSize: 24, color: 'var(--text-tertiary)' }} />
        )}
      </div>
      <Typography.Text ellipsis style={{ width: '100%', fontSize: 12, textAlign: 'center' }} title={file.name}>
        {file.name}
      </Typography.Text>
      {showSize && file.size > 0 && (
        <Typography.Text type="secondary" style={{ fontSize: 11 }}>
          {formatBytes(file.size)}
        </Typography.Text>
      )}
      {!readonly && (image || onRemove) && (
        <Space size={2} className="image-rotate-actions" style={rotating ? { opacity: 1 } : undefined}>
          {image && (
            <>
              <Tooltip title={rotatable ? tr('rotateLeft', '左转 90°', 'Rotate left 90°') : tr('rotateGifUnsupported', 'GIF 动图不支持手动旋转', 'Animated GIFs cannot be rotated')}>
                <Button
                  size="small"
                  type="text"
                  aria-label={tr('rotateLeft', '左转 90°', 'Rotate left 90°')}
                  icon={<RotateLeftOutlined />}
                  disabled={!rotatable || rotating}
                  loading={rotating}
                  onClick={() => onRotate?.(-90)}
                />
              </Tooltip>
              <Tooltip title={rotatable ? tr('rotateRight', '右转 90°', 'Rotate right 90°') : tr('rotateGifUnsupported', 'GIF 动图不支持手动旋转', 'Animated GIFs cannot be rotated')}>
                <Button
                  size="small"
                  type="text"
                  aria-label={tr('rotateRight', '右转 90°', 'Rotate right 90°')}
                  icon={<RotateRightOutlined />}
                  disabled={!rotatable || rotating}
                  onClick={() => onRotate?.(90)}
                />
              </Tooltip>
            </>
          )}
          {onRemove && (
            <Tooltip title={tr('remove', '移除', 'Remove')}>
              <Button
                size="small"
                type="text"
                danger
                aria-label={tr('remove', '移除', 'Remove')}
                icon={<DeleteOutlined />}
                onClick={onRemove}
              />
            </Tooltip>
          )}
        </Space>
      )}
    </div>
  )
}

/** 本地选择的图片/文件预览 + 手动旋转（方案三兜底）。 */
const ImageRotateList: React.FC<Props> = ({
  files, onChange, onRemove, previewHeight = 90, readonly = false, showNonImages = true, showSize = false,
}) => {
  const { t, i18n } = useTranslation('common')
  const isEn = i18n.language?.startsWith('en')
  const tr = (key: string, zh: string, en: string) => t(key, { defaultValue: isEn ? en : zh })
  const [rotating, setRotating] = useState<number | null>(null)

  const rotate = async (index: number, degrees: number) => {
    if (rotating !== null) return
    setRotating(index)
    try {
      const nextFile = await rotateImageFile(files[index], degrees)
      const next = files.slice()
      next[index] = nextFile
      onChange(next)
    } catch {
      message.error(tr('rotateFailed', '图片旋转失败，请重试', 'Failed to rotate image. Please retry.'))
    } finally {
      setRotating(null)
    }
  }

  const visibleCount = showNonImages ? files.length : files.filter(isImageFile).length
  if (!visibleCount) return null
  return (
    <>
      <style>{`
        .image-rotate-card .image-rotate-actions { opacity: 0; pointer-events: none; transition: opacity .15s ease; }
        .image-rotate-card:hover .image-rotate-actions,
        .image-rotate-card:focus-within .image-rotate-actions { opacity: 1; pointer-events: auto; }
        @media (hover: none), (pointer: coarse) {
          .image-rotate-card .image-rotate-actions { opacity: 1; pointer-events: auto; }
        }
      `}</style>
      <div style={{ display: 'flex', flexWrap: 'wrap', gap: 8 }}>
      {files.map((file, index) => {
        if (!showNonImages && !isImageFile(file)) return null
        return (
        <FileCard
          key={`${file.name}:${file.lastModified}:${file.size}:${index}`}
          file={file}
          rotating={rotating === index}
          previewHeight={previewHeight}
          readonly={readonly}
          showSize={showSize}
          onRotate={(degrees) => void rotate(index, degrees)}
          onRemove={onRemove ? () => onRemove(index) : undefined}
        />
        )
      })}
      </div>
    </>
  )
}

export default ImageRotateList
