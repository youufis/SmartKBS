/**
 * 表格题干预览用的安全截断。
 *
 * 直接 `text.slice(0, 120)` 会把 `$...$` 切成半截，KaTeX 只能把后半段当纯文本
 * 或报错渲染。这里在超长时优先退到公式边界 / 空白 / 标点之前再补省略号。
 */
export function truncateRichText(src: string, max: number, ellipsis = '…'): string {
  const text = src || ''
  if (text.length <= max) return text

  let cut = text.slice(0, max)

  // 切点落在行内公式内部：前面未闭合的 $ 为奇数个，退到最后一个 $ 之前
  const dollars = (cut.match(/\$/g) || []).length
  if (dollars % 2 === 1) {
    const last = cut.lastIndexOf('$')
    if (last > 0) cut = cut.slice(0, last)
  }

  // 尽量退到空白或中文标点，避免把半个词切掉
  const boundary = Math.max(
    cut.lastIndexOf(' '),
    cut.lastIndexOf('，'),
    cut.lastIndexOf('。'),
    cut.lastIndexOf('；'),
    cut.lastIndexOf('、'),
    cut.lastIndexOf('\n'),
  )
  if (boundary > max * 0.6) cut = cut.slice(0, boundary)

  return cut.trimEnd() + ellipsis
}
