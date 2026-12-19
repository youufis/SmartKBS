import React, { useEffect, useRef, useState } from 'react'
import { Button, Dropdown, Space, Tag, Tooltip, Typography, type MenuProps } from 'antd'
import { SnippetsOutlined, UploadOutlined } from '@ant-design/icons'
import { useTranslation } from 'react-i18next'
import apiClient from '../api/client'
import { runAiTaskJob } from '../api/aiTask'
import { describeProgress } from '../utils/aiProgress'
import { message } from '../utils/feedback'
import { rotateQuestionMedia, uploadQuestionMedia } from '../api/questions'
import { imagesFromDataTransfer, nameForPasted, readClipboardImages, shrinkImageIfNeeded } from '../utils/imageClipboard'
import { usePasteImages } from '../utils/usePasteImages'
import PlaceholderManager from './PlaceholderManager'
import FormulaRenderer from './FormulaRenderer'
import type { QuestionInfo } from '../types'

interface Props {
  /** 当前题目（含 svg_content / media_placeholders / media_files） */
  question: QuestionInfo
  /** 任一配图动作完成后回传最新详情，供外层同步角标与列表 */
  onChanged: (q: QuestionInfo) => void
  /** 成功动作后是否顺手刷新外层列表（默认 true） */
  reloadList?: () => void
  /** 页签是否激活：决定是否接收 Ctrl+V 粘贴（切到「题目内容」后必须关掉） */
  active?: boolean
}

/**
 * 配图管理面板（从原「编辑弹窗 → 再开一个配图弹窗」的嵌套结构里抽出来）。
 *
 * 抽成独立组件的原因：
 *   1. 嵌套 Modal 在暗色主题和窄屏下都很别扭，而且关闭上层后状态不刷新；
 *   2. 它自带一套「提交异步任务 + 轮询进度 + 回读详情」的逻辑，体积比表单还大，
 *      留在页面里会让页面继续失控；
 *   3. 上层只需要传一个 question 和 onChanged，状态同步路径只有一条。
 */
const QuestionMediaPanel: React.FC<Props> = ({ question, onChanged, reloadList, active = true }) => {
  const { t, i18n } = useTranslation('questions')
  const isEn = i18n.language?.startsWith('en')
  const tr = (key: string, zh: string, en: string) => t(key, { defaultValue: isEn ? en : zh })
  const [svgLoading, setSvgLoading] = useState(false)
  const [wanxiangLoading, setWanxiangLoading] = useState(false)
  const [progress, setProgress] = useState('')
  const [blockUploading, setBlockUploading] = useState(false)
  /** 批量上传时的「正在上传 i/N」，单张上传时留空 */
  const [uploadNote, setUploadNote] = useState('')
  const fileInputRef = useRef<HTMLInputElement>(null)

  const refresh = async () => {
    const { data } = await apiClient.get(`/api/questions/${question.id}`)
    onChanged(data)
    reloadList?.()
  }

  /**
   * 配图类动作统一走后台任务 + 轮询进度。同步等待叠加「最多 3 个模型 × 3 次重试」
   * 能到几分钟，反代必断；断连后老师看到「失败」，图其实已经生成并计费。
   */
  const runTask = async (
    url: string,
    okKey: string,
    failKey: string,
    setLoading?: (v: boolean) => void,
  ) => {
    setLoading?.(true)
    setProgress(t('pmProgWorking'))
    try {
      await runAiTaskJob(url, null, (p) => setProgress(describeProgress(p, t)))
      message.success(t(okKey))
      await refresh()
    } catch (e: any) {
      if (e?.aiTaskTimeout) {
        // 超时 ≠ 失败：后台还在生成，提示失败会诱导重复点击、重复烧配额
        message.warning(t('generateStillRunning'))
        await refresh()
      } else {
        message.error(e?.response?.data?.detail || e?.message || t(failKey))
      }
    } finally {
      setProgress('')
      setLoading?.(false)
    }
  }

  const handleRegenerateSVG = () =>
    runTask(`/api/questions/${question.id}/generate-svg-async`, 'svgRegenerated', 'svgGenFail', setSvgLoading)

  const handleGenerateImage = () =>
    runTask(`/api/questions/${question.id}/generate-image-async`, 'imageGenerated', 'imageGenFail', setWanxiangLoading)

  const handleGenerateMedia = (key: string) =>
    runTask(`/api/questions/${question.id}/generate-media/${key}/async`, 'imageGenerated', 'imageGenFail')

  const handleDeleteSVG = async () => {
    try {
      await apiClient.delete(`/api/questions/${question.id}/svg`)
      message.success(t('svgDeleted'))
      await refresh()
    } catch (e: any) {
      message.error(e?.response?.data?.detail || t('deleteFail'))
    }
  }

  const handleUploadMedia = async (key: string, file: File) => {
    const formData = new FormData()
    formData.append('file', file)
    try {
      await apiClient.post(`/api/questions/${question.id}/upload-media/${key}`, formData, {
        headers: { 'Content-Type': 'multipart/form-data' },
      })
      message.success(t('imageUploaded'))
      await refresh()
    } catch (e: any) {
      message.error(e?.response?.data?.detail || t('uploadFail'))
    }
  }

  /** 一批传几张、单张多大由系统配置下发（管理员可调），读不到时用保守默认 */
  const [maxBatch, setMaxBatch] = useState(10)
  const [maxBytes, setMaxBytes] = useState(4.5 * 1024 * 1024)
  /** 长边上限：超过就等比缩小再上传（服务端也会压，前端先压是为了省上传时间） */
  const [maxEdge, setMaxEdge] = useState(2400)

  useEffect(() => {
    let alive = true
    apiClient.get('/api/questions/media-upload-limits')
      .then(({ data }) => {
        if (!alive) return
        const b = Math.floor(Number(data?.max_batch))
        if (Number.isFinite(b) && b > 0) setMaxBatch(b)
        const bytes = Math.floor(Number(data?.max_bytes))
        // 留 10% 余量给 multipart 头，别卡在服务端上限的边界上
        if (Number.isFinite(bytes) && bytes > 0) setMaxBytes(Math.floor(bytes * 0.9))
        const edge = Math.floor(Number(data?.max_edge))
        if (Number.isFinite(edge) && edge > 0) setMaxEdge(edge)
      })
      .catch(() => { /* 读不到就用默认值，不打扰老师 */ })
    return () => { alive = false }
  }, [])

  /** 大图先在浏览器里缩一次：4K 全屏截图 PNG 常有 5–9MB，直接传必然 400 */
  const prepareForUpload = async (raw: File) => {
    const shrunk = await shrinkImageIfNeeded(raw, maxBytes, maxEdge)
    return nameForPasted(shrunk)
  }

  /**
   * 手动上传：不依赖 AI 占位符，直接作为题干下方的块级配图。
   * 串行上传 + 全部结束后只 refresh 一次 —— 10 张并发会占满后端 worker，
   * 每张都 refresh 又会多打 N 次详情请求。
   */
  const uploadImages = async (files: File[]) => {
    const list = files.slice(0, maxBatch)
    if (files.length > list.length) message.warning(t('imageLimitHit', { max: maxBatch }))
    setBlockUploading(true)
    let ok = 0
    const errors: string[] = []
    try {
      for (const [i, raw] of list.entries()) {
        if (list.length > 1) setUploadNote(t('uploadingCount', { done: i + 1, total: list.length }))
        try {
          await uploadQuestionMedia(question.id, await prepareForUpload(raw))
          ok += 1
        } catch (e: any) {
          errors.push(`${raw.name}：${e?.response?.data?.detail || e?.message || t('uploadFail')}`)
        }
      }
    } finally {
      setUploadNote('')
      setBlockUploading(false)
    }
    if (ok) {
      message.success(t('uploadedCount', { count: ok }))
      await refresh()
    }
    if (errors.length) {
      // 逐张报错太吵：只报前 3 条，剩下的只报总数
      const head = errors.slice(0, 3).join('；')
      message.error(errors.length > 3 ? `${head}…等 ${errors.length} 条` : head)
    }
  }

  // 只在配图页签生效：切到「题目内容」后 active=false，粘到题干里的图不会被这里抢走
  usePasteImages({
    active,
    onFiles: (files) => { void uploadImages(files) },
    onNothing: () => message.warning(t('pasteEmpty')),
  })

  /** 「粘贴」按钮：浏览器不给读剪贴板（HTTP/未授权）时降级成按键提示 */
  const handlePasteClick = async () => {
    try {
      const files = await readClipboardImages()
      if (!files.length) {
        message.warning(t('pasteEmpty'))
        return
      }
      await uploadImages(files)
    } catch {
      message.warning(t('pasteManualHint'))
    }
  }

  const handleRotateMedia = async (key: string, degrees: number) => {
    try {
      await rotateQuestionMedia(question.id, key, degrees)
      message.success(tr('imageRotated', '配图已旋转', 'Image rotated'))
      await refresh()
    } catch (e: any) {
      message.error(e?.response?.data?.detail || e?.message || tr('rotateFail', '配图旋转失败，请重试', 'Failed to rotate image. Please retry.'))
    }
  }

  /** 拖拽上传：系统文件选择框被策略禁用时的兜底入口 */
  const handleDrop = (e: React.DragEvent) => {
    e.preventDefault()
    const files = imagesFromDataTransfer(e.dataTransfer)
    if (!files.length) {
      message.warning(t('dropImageOnly'))
      return
    }
    void uploadImages(files)
  }

  const handleDeleteMedia = async (key: string) => {
    try {
      await apiClient.delete(`/api/questions/${question.id}/media/${key}`)
      message.success(t('imageDeleted'))
      await refresh()
    } catch (e: any) {
      message.error(e?.response?.data?.detail || t('deleteFail'))
    }
  }

  const blockCount = Array.isArray(question.media_files)
    ? question.media_files.filter(f => f.role !== 'inline').length
    : 0
  // 历史遗留的正文内嵌图：统一在这里看得见、删得掉（新图不再从正文插入）
  const inlineCount = Array.isArray(question.media_files)
    ? question.media_files.filter(f => f.role === 'inline').length
    : 0

  /**
   * 右键菜单：浏览器自带的右键「粘贴」只出现在 input/textarea/contenteditable 上，
   * 这块是普通 div，原生菜单里压根没有粘贴项。这里自己造两个入口，
   * 「粘贴图片」走 navigator.clipboard.read()（需要 https/localhost + 用户授权）。
   */
  const contextMenu: MenuProps = {
    items: [
      { key: 'paste', label: t('contextPasteImage'), icon: <SnippetsOutlined /> },
      { key: 'upload', label: t('manualUploadImage'), icon: <UploadOutlined /> },
    ],
    onClick: ({ key, domEvent }) => {
      domEvent.preventDefault()
      if (key === 'paste') void handlePasteClick()
      if (key === 'upload') fileInputRef.current?.click()
    },
  }

  return (
    <Dropdown trigger={['contextMenu']} menu={contextMenu}>
      <div onDragOver={(e) => e.preventDefault()} onDrop={handleDrop}>
        {/* 先给出题目上下文：原来只显示 #id，老师得靠记忆确认在给哪道题配图 */}
        <div style={{ marginBottom: 12, fontSize: 13, color: 'var(--text-secondary)' }}>
          <Tag style={{ marginInlineEnd: 8 }}>#{question.id}</Tag>
          <span style={{ display: 'inline-block', maxWidth: '100%', verticalAlign: 'bottom' }}>
            <FormulaRenderer
              content={(() => {
                const plain = question.question_text.replace(/!\[[^\]]*\]\([^)]*\)/g, '[图片]')
                return plain.length > 90 ? `${plain.slice(0, 90)}…` : plain
              })()}
              inline
            />
          </span>
        </div>
        <Space size={8} wrap style={{ marginBottom: 12 }}>
          <Tag color={question.has_svg ? 'blue' : 'default'}>{question.has_svg ? t('hasSvg') : t('noSvg')}</Tag>
          <Tag color={blockCount > 0 ? 'green' : 'default'}>{t('imageCount', { count: blockCount })}</Tag>
          {inlineCount > 0 && (
            <Tag color="purple">{t('inlineImageCount', { count: inlineCount })}</Tag>
          )}
          {(question.media_placeholders?.length || 0) > 0 && (
            <Tag color="orange">{t('placeholderCount', { count: question.media_placeholders?.length || 0 })}</Tag>
          )}
          <input
            ref={fileInputRef}
            type="file"
            accept=".jpg,.jpeg,.png,.gif,.webp,.bmp"
            multiple
            style={{ display: 'none' }}
            onChange={(e) => {
              const list = Array.from(e.target.files || [])
              e.target.value = ''
              if (list.length) void uploadImages(list)
            }}
          />
          <Button
            size="small"
            type="primary"
            ghost
            icon={<UploadOutlined />}
            loading={blockUploading}
            title={t('manualUploadHint', { mb: Math.max(1, Math.round(maxBytes / 1024 / 1024)) })}
            onClick={() => fileInputRef.current?.click()}
          >
            {t('manualUploadImage')}
          </Button>
          <Tooltip title={t('pasteImageHint')}>
            <Button size="small" icon={<SnippetsOutlined />} disabled={blockUploading} onClick={() => void handlePasteClick()}>
              {t('pasteImage')}
            </Button>
          </Tooltip>
          <Typography.Text type="secondary" style={{ fontSize: 12 }}>
            {blockUploading && uploadNote ? uploadNote : t('manualUploadOrDrop')}
          </Typography.Text>
        </Space>
        <PlaceholderManager
          questionId={question.id}
          svgContent={question.svg_content}
          hasSvg={question.has_svg}
          placeholders={question.media_placeholders}
          mediaFiles={question.media_files}
          svgLoading={svgLoading}
          wanxiangLoading={wanxiangLoading}
          onRegenerateSVG={handleRegenerateSVG}
          onDeleteSVG={handleDeleteSVG}
          onGenerateImage={handleGenerateImage}
          onGenerateMedia={handleGenerateMedia}
          onUploadMedia={handleUploadMedia}
          onRotateMedia={handleRotateMedia}
          onDeleteMedia={handleDeleteMedia}
          progressText={progress}
        />
      </div>
    </Dropdown>
  )
}

export default QuestionMediaPanel
