/** 图片手动旋转工具：先把 EXIF 方向应用到像素，再按 90° 步进旋转。 */

const IMAGE_RE = /\.(jpe?g|png|gif|webp|bmp)$/i

export function isImageFile(file: File): boolean {
  return file.type.startsWith('image/') || IMAGE_RE.test(file.name)
}

/** GIF 动图旋转会丢动画，直接禁止；其他常见位图都支持。 */
export function canRotateImage(file: File): boolean {
  return isImageFile(file) && file.type !== 'image/gif' && !/\.gif$/i.test(file.name)
}

type Drawable = ImageBitmap | HTMLImageElement

async function loadDrawable(file: File): Promise<Drawable> {
  if (typeof createImageBitmap === 'function') {
    try {
      // from-image：先把手机照片的 EXIF 方向应用到像素，旋转才不会基于“看起来是正的”假象
      return await createImageBitmap(file, { imageOrientation: 'from-image' } as ImageBitmapOptions)
    } catch {
      // Safari / 老浏览器回退到 <img>，浏览器渲染同样会应用 EXIF 方向
    }
  }
  const url = URL.createObjectURL(file)
  try {
    const img = new Image()
    img.src = url
    await img.decode()
    return img
  } finally {
    // decode 完成后图像已进内存，object URL 可以释放
    setTimeout(() => URL.revokeObjectURL(url), 0)
  }
}

function canvasToBlob(canvas: HTMLCanvasElement, type: string, quality: number): Promise<Blob | null> {
  return new Promise((resolve) => canvas.toBlob(resolve, type, quality))
}

/**
 * 返回一个新的 File（像素已旋转、无 EXIF），原 File 不变。
 * degrees：顺时针为正，通常传 ±90；也支持 180。
 */
export async function rotateImageFile(file: File, degrees: number): Promise<File> {
  const deg = ((Math.round(degrees) % 360) + 360) % 360
  if (!deg) return file
  if (!canRotateImage(file)) throw new Error('unsupported image type')

  const drawable = await loadDrawable(file)
  const w = drawable.width
  const h = drawable.height
  if (!w || !h) throw new Error('empty image')

  const swap = deg === 90 || deg === 270
  const canvas = document.createElement('canvas')
  canvas.width = swap ? h : w
  canvas.height = swap ? w : h
  const ctx = canvas.getContext('2d')
  if (!ctx) throw new Error('canvas unavailable')

  const lower = file.name.toLowerCase()
  const outType = file.type === 'image/png' || lower.endsWith('.png')
    ? 'image/png'
    : file.type === 'image/webp' || lower.endsWith('.webp')
      ? 'image/webp'
      : 'image/jpeg'

  // JPEG 不支持透明，透明 PNG 转 JPEG 时铺白底，避免出现黑块
  if (outType === 'image/jpeg') {
    ctx.fillStyle = '#fff'
    ctx.fillRect(0, 0, canvas.width, canvas.height)
  }
  ctx.imageSmoothingEnabled = true
  ctx.imageSmoothingQuality = 'high'
  ctx.translate(canvas.width / 2, canvas.height / 2)
  ctx.rotate((deg * Math.PI) / 180)
  ctx.drawImage(drawable, -w / 2, -h / 2, w, h)
  if (typeof ImageBitmap !== 'undefined' && drawable instanceof ImageBitmap) drawable.close()

  let blob = await canvasToBlob(canvas, outType, 0.92)
  if (!blob && outType !== 'image/jpeg') blob = await canvasToBlob(canvas, 'image/jpeg', 0.92)
  if (!blob) throw new Error('encode failed')

  const finalType = blob.type || outType
  const originalExt = (file.name.match(/\.[^.]+$/)?.[0] || '').toLowerCase()
  let ext = finalType === 'image/png' ? '.png' : finalType === 'image/webp' ? '.webp' : '.jpg'
  // 同格式家族保留原扩展名，避免作业白名单只允许 .jpeg 时旋转后变成 .jpg 被拒
  if (finalType === 'image/jpeg' && (originalExt === '.jpg' || originalExt === '.jpeg')) ext = originalExt
  else if (finalType === 'image/png' && originalExt === '.png') ext = '.png'
  else if (finalType === 'image/webp' && originalExt === '.webp') ext = '.webp'
  const base = file.name.replace(/\.[^.]+$/, '') || 'image'
  return new File([blob], `${base}${ext}`, { type: finalType, lastModified: Date.now() })
}
