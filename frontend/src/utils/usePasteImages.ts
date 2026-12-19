import { useEffect, useRef } from 'react'
import { imagesFromDataTransfer, imagesFromHtml } from './imageClipboard'

/**
 * 粘贴截图 → 回调 File[]。
 *
 * 三个必须踩准的点：
 *   1. 只在面板激活时挂 document 监听。antd 的 Tabs 会把访问过的页签留在 DOM 里
 *      只是 display:none，常驻监听就会把老师往题干文本框里粘的图也吃掉；
 *   2. 剪贴板里**只有文本就完全放行**，不 preventDefault，文字粘贴照常；
 *   3. 同时可能有多个面板在监听（编辑弹窗的配图面板 + 题库页的智能提取面板）。
 *      后注册的优先，拿到的人 preventDefault，其余的在第一行就退出 ——
 *      否则同一张截图会同时传到两个地方。
 */

const stack: symbol[] = []

interface Options {
  /** 面板是否处于激活状态（页签切走就该摘掉监听） */
  active: boolean
  onFiles: (files: File[]) => void
  /** 剪贴板里看起来有图，但取不出受支持的格式（用于给一句提示） */
  onNothing?: () => void
}

export function usePasteImages({ active, onFiles, onNothing }: Options): void {
  const idRef = useRef<symbol>(Symbol('paste-images'))
  const onFilesRef = useRef(onFiles)
  const onNothingRef = useRef(onNothing)
  // 回调每次渲染都可能换，但要放进 effect 里更新：渲染期写 ref 会被
  // react-hooks/refs 判为副作用（也确实可能在并发渲染里被打断）
  useEffect(() => {
    onFilesRef.current = onFiles
    onNothingRef.current = onNothing
  })

  useEffect(() => {
    if (!active) return
    const id = idRef.current
    if (!stack.includes(id)) stack.push(id)
    let lastClaim = 0

    const handler = (e: ClipboardEvent) => {
      // 已经有人处理过这次粘贴（上层面板或浏览器自身的图片粘贴）
      if (e.defaultPrevented) return
      // 有更上层的面板在收：不抢
      if (stack[stack.length - 1] !== id) return
      const cd = e.clipboardData
      if (!cd) return

      const files = imagesFromDataTransfer(cd)
      // getData 只在 paste 事件的同步阶段有值，必须先取出 html 再 await
      const html = files.length ? '' : cd.getData('text/html')
      const htmlHasImage = !files.length && !!html && html.includes('data:image')
      if (!files.length && !htmlHasImage) return   // 纯文本：交给浏览器默认行为

      const now = Date.now()
      if (now - lastClaim < 150) return             // 同一份剪贴板别处理两遍
      lastClaim = now

      e.preventDefault()
      void (async () => {
        const picked = files.length ? files : await imagesFromHtml(html)
        if (!picked.length) {
          onNothingRef.current?.()
          return
        }
        onFilesRef.current(picked)
      })()
    }

    document.addEventListener('paste', handler)
    return () => {
      document.removeEventListener('paste', handler)
      const i = stack.indexOf(id)
      if (i >= 0) stack.splice(i, 1)
    }
  }, [active])
}