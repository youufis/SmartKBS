/**
 * 剪贴板取图 / 上传前预处理（「配图」面板与「智能提取」共用）。
 *
 * 取图要覆盖三个来源，少一个就会有人在某个工具上粘不上：
 *   1. clipboardData.files —— Win+Shift+S、微信、QQ 截图走这条；
 *   2. clipboardData.items（kind=file）—— 浏览器里「复制图片」走这条，而且还常常
 *      同时带一份 image/png 与 text/html，不去重同一张图会传两遍；
 *   3. text/html 里内嵌的 <img src="data:image/...;base64,..."> —— WPS / Office
 *      复制图表只有 HTML，压根没有 image 项。
 *
 * 注意：getData() 只在 paste 事件的同步阶段有效，调用方必须先取出 html 再 await。
 */

const IMAGE_EXT_RE = /\.(jpe?g|png|gif|webp|bmp)$/i

/** 后端白名单是 jpg/png/gif/webp/bmp；heic/avif 之类粘上来只会换一个 400 */
const SUPPORTED_MIME = new Set([
  'image/jpeg', 'image/jpg', 'image/png', 'image/gif', 'image/webp',
  'image/bmp', 'image/x-ms-bmp',
])

export function isSupportedImage(file: File): boolean {
  if (file.type) return SUPPORTED_MIME.has(file.type.toLowerCase())
  return IMAGE_EXT_RE.test(file.name)   // 有些拖拽源不填 type，退回看扩展名
}

function extForMime(type: string): string {
  const t = (type || '').toLowerCase()
  if (t.includes('png')) return '.png'
  if (t.includes('gif')) return '.gif'
  if (t.includes('webp')) return '.webp'
  if (t.includes('bmp')) return '.bmp'
  return '.jpg'
}

function sizeKey(f: File): string {
  return `${f.type}:${f.size}`
}

/**
 * 从 ClipboardEvent.clipboardData / DragEvent.dataTransfer 里取受支持的图片。
 * 同步函数：只读已解码好的 File，不做任何 await，能被 paste 事件直接调用。
 *
 * items 与 files 是**同一份剪贴板的两种视图**（同一张图会出现两次），必须去重；
 * 但去重不能只看"类型+字节数"——两张同尺寸截图的字节数完全可能相同，
 * 那样会把第二张误判成重复丢掉。所以按"每个 item 消耗一个同名同尺寸 file"配平：
 * 同一来源里的多个条目永远都保留。
 */
export function imagesFromDataTransfer(cd: DataTransfer | null | undefined): File[] {
  if (!cd) return []

  const fromItems: File[] = []
  for (const it of Array.from(cd.items || [])) {
    if (it.kind !== 'file' || !it.type.startsWith('image/')) continue
    const f = it.getAsFile()
    if (f && isSupportedImage(f)) fromItems.push(f)
  }

  const out = fromItems.slice()
  const quota = new Map<string, number>()
  for (const f of out) quota.set(sizeKey(f), (quota.get(sizeKey(f)) || 0) + 1)

  for (const f of Array.from(cd.files || [])) {
    if (!isSupportedImage(f)) continue
    const k = sizeKey(f)
    const left = quota.get(k) || 0
    if (left > 0) {           // 已被同名同尺寸的 item 代表过，跳过
      quota.set(k, left - 1)
      continue
    }
    out.push(f)
  }
  return out
}

/** 从 text/html 里抠 dataURL 图片（WPS/Office 复制图表的唯一来源） */
export async function imagesFromHtml(html: string): Promise<File[]> {
  if (!html || !html.includes('data:image')) return []
  let doc: Document
  try {
    doc = new DOMParser().parseFromString(html, 'text/html')
  } catch {
    return []
  }
  const out: File[] = []
  for (const [i, img] of Array.from(doc.querySelectorAll('img')).entries()) {
    const src = img.getAttribute('src') || ''
    if (!src.startsWith('data:image/')) continue
    try {
      const blob = await (await fetch(src)).blob()
      if (!blob.size || !SUPPORTED_MIME.has((blob.type || '').toLowerCase())) continue
      out.push(new File([blob], `pasted-${i + 1}${extForMime(blob.type)}`, {
        type: blob.type, lastModified: Date.now(),
      }))
    } catch {
      // 单个 dataURL 坏掉不影响其它张
    }
  }
  return out
}

/**
 * 主动读剪贴板（「粘贴」按钮用）。浏览器要求 HTTPS 或 localhost 且用户授权，
 * 失败时抛出，由调用方降级成「请按 Ctrl+V」的提示。
 */
export async function readClipboardImages(timeoutMs = 8000): Promise<File[]> {
  const nav = navigator as Navigator & {
    clipboard?: { read?: () => Promise<ClipboardItem[]> }
  }
  if (!nav.clipboard?.read) throw new Error('clipboard.read unsupported')
  // 读剪贴板会弹权限框：用户不点、或浏览器一直不给结果时 Promise 会永远挂着，
  // 表现为"点了「粘贴」什么也没发生"。加超时把它变成一句可读的提示。
  const items = await Promise.race([
    nav.clipboard.read(),
    new Promise<never>((_, reject) => setTimeout(() => reject(new Error('clipboard.read timeout')), timeoutMs)),
  ])
  const out: File[] = []
  const seen = new Set<string>()
  for (const item of items) {
    const type = (item.types || []).find((t) => SUPPORTED_MIME.has(t.toLowerCase()))
    if (!type) continue
    const blob = await item.getType(type)
    const k = `${blob.type}:${blob.size}`
    if (seen.has(k)) continue
    seen.add(k)
    out.push(new File([blob], `paste-${Date.now()}${extForMime(blob.type)}`, {
      type: blob.type, lastModified: Date.now(),
    }))
  }
  return out
}

/** 剪贴板里的文件名几乎都是 image.png；后端拿它当 alt，重名毫无信息量 */
const GENERIC_NAME = /^(image|blob|pasted-image|clipboard|unknown)([-_.\d]*)?(\.\w+)?$/i

export function nameForPasted(file: File, stamp = new Date()): File {
  if (file.name && !GENERIC_NAME.test(file.name)) return file
  const p = (n: number) => String(n).padStart(2, '0')
  const ts = `${stamp.getFullYear()}${p(stamp.getMonth() + 1)}${p(stamp.getDate())}`
    + `-${p(stamp.getHours())}${p(stamp.getMinutes())}${p(stamp.getSeconds())}`
  const ext = extForMime(file.type || file.name)
  return new File([file], `粘贴图片-${ts}${ext}`, {
    type: file.type || 'image/png', lastModified: Date.now(),
  })
}

type Drawable = ImageBitmap | HTMLImageElement

async function loadDrawable(file: File): Promise<Drawable> {
  if (typeof createImageBitmap === 'function') {
    try {
      return await createImageBitmap(file, { imageOrientation: 'from-image' } as ImageBitmapOptions)
    } catch {
      // Safari / 老浏览器回退到 <img>
    }
  }
  const url = URL.createObjectURL(file)
  try {
    const img = new Image()
    img.src = url
    await img.decode()
    return img
  } finally {
    setTimeout(() => URL.revokeObjectURL(url), 0)
  }
}

function canvasToBlob(canvas: HTMLCanvasElement, type: string, quality: number): Promise<Blob | null> {
  return new Promise((resolve) => canvas.toBlob(resolve, type, quality))
}

/**
 * 超限才重编码：4K 全屏截图 PNG 常有 5–9MB，直接撞后端 5MB 上限；
 * 缩到长边 2400 + 0.85 质量 JPEG 通常 300–800KB，题干文字仍然清楚。
 *
 * 只在"确实超限"时才动：没超的小图原样上传，不做无谓的画质损失。
 * GIF 一律不碰（重编码会丢动画），超限就交给后端报错，至少不会悄悄毁掉动图。
 */
export async function shrinkImageIfNeeded(
  file: File,
  maxBytes: number,
  maxEdge: number,
): Promise<File> {
  const isGif = file.type === 'image/gif' || /\.gif$/i.test(file.name)
  if (isGif) return file

  let drawable: Drawable
  try {
    drawable = await loadDrawable(file)
  } catch {
    return file
  }
  const w = drawable.width
  const h = drawable.height
  if (!w || !h) return file

  const scale = Math.min(1, maxEdge > 0 ? maxEdge / Math.max(w, h) : 1)
  if (file.size <= maxBytes && scale === 1) {
    if (typeof ImageBitmap !== 'undefined' && drawable instanceof ImageBitmap) drawable.close()
    return file
  }

  const outW = Math.max(1, Math.round(w * scale))
  const outH = Math.max(1, Math.round(h * scale))
  const canvas = document.createElement('canvas')
  canvas.width = outW
  canvas.height = outH
  const ctx = canvas.getContext('2d')
  if (!ctx) {
    if (typeof ImageBitmap !== 'undefined' && drawable instanceof ImageBitmap) drawable.close()
    return file
  }
  // JPEG 不支持透明：透明 PNG 直接转 JPEG 会出现黑块，先铺白底
  ctx.fillStyle = '#fff'
  ctx.fillRect(0, 0, outW, outH)
  ctx.imageSmoothingEnabled = true
  ctx.imageSmoothingQuality = 'high'
  ctx.drawImage(drawable, 0, 0, outW, outH)
  if (typeof ImageBitmap !== 'undefined' && drawable instanceof ImageBitmap) drawable.close()

  let best: Blob | null = null
  for (const quality of [0.85, 0.7, 0.55]) {
    const blob = await canvasToBlob(canvas, 'image/jpeg', quality)
    if (!blob) continue
    if (!best || blob.size < best.size) best = blob
    if (blob.size <= maxBytes) break
  }
  if (!best) return file

  // 重编码反而更大（极高压缩率的小 PNG）时保留原图，别把 80KB 变成 200KB
  if (best.size >= file.size) return file

  const base = file.name.replace(/\.[^.]+$/, '') || 'image'
  return new File([best], `${base}.jpg`, { type: 'image/jpeg', lastModified: Date.now() })
}