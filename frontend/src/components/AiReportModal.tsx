import React from 'react'
import { Button, Empty, Modal, Space, Spin, Tag, Typography } from 'antd'
import { DownloadOutlined, ReloadOutlined } from '@ant-design/icons'
import { useTranslation } from 'react-i18next'
import FormulaRenderer from './FormulaRenderer'
import AiRuntimeChips from './AiRuntimeChips'
import { downloadAuthedFile } from '../utils/downloadBlob'

export interface AiReportSource {
  name: string
  count?: number
}

export interface AiReportModalProps {
  open: boolean
  onClose: () => void
  title: React.ReactNode
  subtitle?: React.ReactNode
  loading: boolean
  loadingText?: string
  emptyText?: string
  content?: string
  sources?: AiReportSource[]
  exportUrl?: string
  exportFilename?: string
  onRegenerate?: () => void
  width?: number
}

/**
 * AI 只读报告弹窗：报告类页面共用。
 * 只负责展示/导出，不发起生成请求；生成与轮询由页面控制。
 */
const AiReportModal: React.FC<AiReportModalProps> = ({
  open,
  onClose,
  title,
  subtitle,
  loading,
  loadingText,
  emptyText,
  content,
  sources,
  exportUrl,
  exportFilename,
  onRegenerate,
  width = 860,
}) => {
  const { t } = useTranslation('common')
  const hasContent = Boolean(content && content.trim())

  return (
    <Modal
      open={open}
      onCancel={onClose}
      width={width}
      destroyOnHidden
      title={(
        <Space orientation="vertical" size={2} style={{ width: '100%' }}>
          <span>{title}</span>
          <Space size={8} wrap>
            {subtitle ? <Typography.Text type="secondary" style={{ fontSize: 12 }}>{subtitle}</Typography.Text> : null}
            <AiRuntimeChips show="model" density="compact" />
          </Space>
        </Space>
      )}
      footer={[
        onRegenerate ? (
          <Button key="regen" icon={<ReloadOutlined />} onClick={onRegenerate} disabled={loading}>
            {t('aiRegenerate')}
          </Button>
        ) : null,
        exportUrl ? (
          <Button
            key="export"
            icon={<DownloadOutlined />}
            onClick={() => downloadAuthedFile(exportUrl, exportFilename || 'AI报告.docx')}
            disabled={loading || !hasContent}
          >
            {t('export')}
          </Button>
        ) : null,
        <Button key="close" type="primary" onClick={onClose}>{t('close')}</Button>,
      ].filter(Boolean)}
    >
      {sources && sources.length > 0 ? (
        <Space size={6} wrap style={{ marginBottom: 10 }}>
          <Typography.Text type="secondary" style={{ fontSize: 12 }}>{t('aiReportSources')}:</Typography.Text>
          {sources.map((s) => (
            <Tag key={s.name} style={{ marginInlineEnd: 0 }}>
              {s.name}{typeof s.count === 'number' ? ` ${s.count}` : ''}
            </Tag>
          ))}
        </Space>
      ) : null}

      <div style={{ maxHeight: '62vh', overflowY: 'auto', paddingRight: 4 }}>
        {loading ? (
          <div style={{ textAlign: 'center', padding: '56px 0' }}>
            <Spin size="large" />
            <div style={{ marginTop: 12 }}>
              <Typography.Text type="secondary">{loadingText || t('loading')}</Typography.Text>
            </div>
          </div>
        ) : hasContent ? (
          <div className="markdown-content">
            <FormulaRenderer content={content || ''} />
          </div>
        ) : (
          <Empty description={emptyText || t('noData')} />
        )}
      </div>

      <Typography.Text type="secondary" style={{ display: 'block', marginTop: 10, fontSize: 12 }}>
        {t('aiReportNote')}
      </Typography.Text>
    </Modal>
  )
}

export default AiReportModal