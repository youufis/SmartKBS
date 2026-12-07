/**
 * PdfPreview — 用 pdf.js 在应用内渲染 PDF（不依赖浏览器/Electron 的 PDF 插件）
 *
 * 为什么不用 <iframe src="*.pdf">：
 *   1. Chromium 的 PDF 查看器在 sandbox iframe 里会被禁用，只能退回下载；
 *   2. Electron（desktop/main.js）默认不启用 plugins，打包版里即使去掉 sandbox 也看不了。
 * 这里用 fetch + pdf.js 把页面画到 canvas，Web / 桌面 / 手机行为一致。
 */
import React, { useCallback, useEffect, useRef, useState } from 'react'
import { Alert, Button, InputNumber, Space, Spin, Tooltip } from 'antd'
import {
  ExportOutlined, LeftOutlined, RightOutlined, ZoomInOutlined, ZoomOutOutlined,
} from '@ant-design/icons'
import * as pdfjs from 'pdfjs-dist/legacy/build/pdf.mjs'
import pdfWorkerUrl from 'pdfjs-dist/legacy/build/pdf.worker.min.mjs?url'
import type { PDFDocumentProxy } from 'pdfjs-dist'
import { useTranslation } from 'react-i18next'

pdfjs.GlobalWorkerOptions.workerSrc = pdfWorkerUrl

interface Props {
  url: string
  /** 文件名，用于“新标签打开”时的提示 */
  name?: string
}

const MIN_SCALE = 0.5
const MAX_SCALE = 4

const PdfPreview: React.FC<Props> = ({ url, name }) => {
  const { t } = useTranslation('common')
  const wrapRef = useRef<HTMLDivElement>(null)
  const canvasRef = useRef<HTMLCanvasElement>(null)
  const docRef = useRef<PDFDocumentProxy | null>(null)
  const taskRef = useRef<{ cancel: () => void } | null>(null)

  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [pages, setPages] = useState(0)
  const [page, setPage] = useState(1)
  const [scale, setScale] = useState(1.2)
  const [fitDone, setFitDone] = useState(false)

  // 加载文档：用 fetch 带 cookie 取二进制，交给 pdf.js（避免 worker 自己再发一次请求）
  useEffect(() => {
    let alive = true
    setLoading(true)
    setError('')
    setPages(0)
    setPage(1)
    setFitDone(false)

    ;(async () => {
      try {
        const resp = await fetch(url, { credentials: 'include' })
        if (!resp.ok) throw new Error(`HTTP ${resp.status}`)
        const data = await resp.arrayBuffer()
        const doc = await pdfjs.getDocument({ data }).promise
        if (!alive) { void doc.destroy(); return }
        docRef.current = doc
        setPages(doc.numPages)
        setLoading(false)
      } catch (e: any) {
        if (!alive) return
        setError(e?.message || t('pdfLoadFail'))
        setLoading(false)
      }
    })()

    return () => {
      alive = false
      try { taskRef.current?.cancel() } catch { /* ignore */ }
      taskRef.current = null
      void docRef.current?.destroy()
      docRef.current = null
    }
    // t 不进依赖：切换语言不应重新下载 PDF
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [url])

  // 首次加载后按容器宽度适配缩放
  useEffect(() => {
    if (!docRef.current || pages <= 0 || fitDone) return
    let alive = true
    ;(async () => {
      try {
        const pg = await docRef.current!.getPage(1)
        if (!alive) return
        const base = pg.getViewport({ scale: 1 })
        const avail = Math.max(320, (wrapRef.current?.clientWidth || 900) - 48)
        const next = Math.min(2, Math.max(MIN_SCALE, avail / base.width))
        setScale(Number(next.toFixed(3)))
        setFitDone(true)
      } catch {
        setFitDone(true)
      }
    })()
    return () => { alive = false }
  }, [pages, fitDone])

  // 渲染当前页
  useEffect(() => {
    if (!docRef.current || pages <= 0) return
    let cancelled = false
    ;(async () => {
      try {
        try { taskRef.current?.cancel() } catch { /* ignore */ }
        const pg = await docRef.current!.getPage(page)
        if (cancelled) return
        const vp = pg.getViewport({ scale })
        const canvas = canvasRef.current
        if (!canvas) return
        const dpr = Math.min(2, window.devicePixelRatio || 1)
        canvas.width = Math.floor(vp.width * dpr)
        canvas.height = Math.floor(vp.height * dpr)
        canvas.style.width = `${Math.floor(vp.width)}px`
        canvas.style.height = `${Math.floor(vp.height)}px`
        const task = pg.render({
          canvas,
          viewport: vp,
          transform: dpr !== 1 ? [dpr, 0, 0, dpr, 0, 0] : undefined,
        })
        taskRef.current = task
        await task.promise
      } catch (e: any) {
        if (cancelled || e?.name === 'RenderingCancelledException') return
        console.warn('[pdf] render failed', e)
        setError(e?.message || t('pdfLoadFail'))
      }
    })()
    return () => {
      cancelled = true
      // 翻页/缩放要立刻中止上一次绘制，否则同一个 canvas 上会有两个 render 打架
      try { taskRef.current?.cancel() } catch { /* ignore */ }
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [page, scale, pages])

  const zoom = useCallback((dir: 1 | -1) => {
    setScale(s => {
      const next = dir > 0 ? s * 1.2 : s / 1.2
      return Number(Math.min(MAX_SCALE, Math.max(MIN_SCALE, next)).toFixed(3))
    })
  }, [])

  const jump = (p: number) => {
    const next = Math.min(pages, Math.max(1, Math.round(p || 1)))
    setPage(next)
  }

  if (loading) {
    return (
      <div style={{ height: '100%', display: 'flex', alignItems: 'center', justifyContent: 'center', gap: 10 }}>
        <Spin />
        <span style={{ color: 'var(--text-secondary)' }}>{t('pdfLoading')}</span>
      </div>
    )
  }

  if (error) {
    return (
      <div style={{ padding: 24 }}>
        <Alert
          type="error"
          showIcon
          message={t('pdfLoadFail')}
          description={error}
          action={(
            <Space orientation="vertical">
              <Button size="small" href={url} target="_blank" rel="noreferrer">{t('pdfOpenNewTab')}</Button>
              <Button size="small" href={url} download>{t('download') || '下载'}</Button>
            </Space>
          )}
        />
      </div>
    )
  }

  return (
    <div style={{ height: '100%', display: 'flex', flexDirection: 'column', background: '#f0f0f0' }}>
      {/* 工具栏 */}
      <div style={{
        flex: 'none', display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap',
        padding: '6px 10px', background: 'var(--bg-container)', borderBottom: '1px solid var(--border-color-secondary)',
      }}>
        <Space size={4}>
          <Tooltip title={t('pdfPrevPage')}>
            <Button size="small" icon={<LeftOutlined />} disabled={page <= 1} onClick={() => setPage(p => Math.max(1, p - 1))} />
          </Tooltip>
          <InputNumber
            size="small"
            min={1}
            max={pages}
            value={page}
            onChange={(v) => jump(Number(v) || 1)}
            style={{ width: 64 }}
            controls={false}
          />
          <span style={{ fontSize: 12, color: 'var(--text-secondary)' }}>/ {pages}</span>
          <Tooltip title={t('pdfNextPage')}>
            <Button size="small" icon={<RightOutlined />} disabled={page >= pages} onClick={() => setPage(p => Math.min(pages, p + 1))} />
          </Tooltip>
        </Space>
        <Space size={4}>
          <Tooltip title={t('pdfZoomOut')}>
            <Button size="small" icon={<ZoomOutOutlined />} onClick={() => zoom(-1)} />
          </Tooltip>
          <span style={{ fontSize: 12, minWidth: 42, textAlign: 'center', color: 'var(--text-secondary)' }}>
            {Math.round(scale * 100)}%
          </span>
          <Tooltip title={t('pdfZoomIn')}>
            <Button size="small" icon={<ZoomInOutlined />} onClick={() => zoom(1)} />
          </Tooltip>
        </Space>
        <span style={{ flex: 1 }} />
        <Tooltip title={name || t('pdfOpenNewTab')}>
          <Button size="small" icon={<ExportOutlined />} href={url} target="_blank" rel="noreferrer">
            {t('pdfOpenNewTab')}
          </Button>
        </Tooltip>
      </div>

      {/* 页面画布 */}
      <div ref={wrapRef} style={{ flex: 1, minHeight: 0, overflow: 'auto', padding: 16 }}>
        <div style={{ display: 'flex', justifyContent: 'center', minWidth: 'min-content' }}>
          <canvas
            ref={canvasRef}
            style={{ boxShadow: '0 1px 6px rgba(0,0,0,0.18)', background: '#fff' }}
          />
        </div>
      </div>
    </div>
  )
}

export default PdfPreview