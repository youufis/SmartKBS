/** 统一 blob 下载：挂载锚点 + 延迟 revoke。
 * Electron 异步解析 blob URL，click 后立即 revoke 会回退成 blob UUID 文件名（无扩展名）；
 * 浏览器同步解析虽不受影响，统一走安全写法。 */
import { authedFileUrl, AUTH_UNAUTHORIZED_EVENT, type UnauthorizedDetail } from '../api/client'
import { message } from './feedback'
import i18n from '../i18n'

export function downloadBlob(blob: Blob, filename: string): void {
  const href = URL.createObjectURL(blob)
  const a = document.createElement('a')
  a.href = href
  a.download = filename
  a.style.display = 'none'
  document.body.appendChild(a)
  a.click()
  window.setTimeout(() => {
    URL.revokeObjectURL(href)
    a.remove()
  }, 10_000)
}

/** 从 Content-Disposition 里取文件名（优先 RFC 5987 的 filename*=UTF-8''...） */
function filenameFromDisposition(disposition: string | null, fallback: string): string {
  if (!disposition) return fallback
  const star = /filename\*=UTF-8''([^;]+)/i.exec(disposition)
  if (star?.[1]) {
    try { return decodeURIComponent(star[1]) } catch { return star[1] }
  }
  const plain = /filename="?([^";]+)"?/i.exec(disposition)
  return plain?.[1]?.trim() || fallback
}

/**
 * 带鉴权的文件下载（报表 / 导出）——全站统一出口。
 *
 * 为什么不再用 window.open('/api/export/...')：
 *   · 桌面版 main.js 的 setWindowOpenHandler 会把 http(s) 新窗口交给系统浏览器；
 *     系统浏览器没有应用内登录态（导出接口只认 cookie 或 ?token=），直接 401；
 *   · 浏览器里新开标签下载会闪一下空白页，失败时用户只看到一坨 JSON。
 * 这里 fetch（带 token）→ blob → downloadBlob；文件名优先取 Content-Disposition。
 */
export interface DownloadRequestOptions {
  method?: 'GET' | 'POST'
  /** POST 时自动 JSON 序列化，并补 Content-Type */
  body?: unknown
  headers?: Record<string, string>
}

export async function downloadAuthedFile(
  url: string,
  fallbackName = 'download',
  options?: DownloadRequestOptions,
): Promise<boolean> {
  try {
    const headers: Record<string, string> = { ...(options?.headers || {}) }
    let body: BodyInit | undefined
    if (options?.body !== undefined) {
      if (!headers['Content-Type']) headers['Content-Type'] = 'application/json'
      body = JSON.stringify(options.body)
    }
    const res = await fetch(authedFileUrl(url), {
      credentials: 'include',
      method: options?.method || 'GET',
      headers,
      body,
    })
    if (!res.ok) {
      // 导出接口的 400（超上限/无匹配）带 detail，优先展示给用户，而不是统一的"下载失败"
      let detail = ''
      try {
        const data = await res.clone().json() as { detail?: unknown }
        if (typeof data?.detail === 'string') detail = data.detail
      } catch { /* 非 JSON 响应按状态码处理 */ }
      const err: Error & { status?: number; detail?: string } = new Error(detail || `HTTP ${res.status}`)
      err.status = res.status
      err.detail = detail
      throw err
    }
    const blob = await res.blob()
    downloadBlob(blob, filenameFromDisposition(res.headers.get('Content-Disposition'), fallbackName))
    return true
  } catch (e) {
    const status = (e as { status?: number })?.status
    if (status === 401) {
      // 与 axios 拦截器同一套失效处理：交给 App 的全局监听去 forceLogout + 跳登录，
      // 这里不再重复弹一次错误
      const detail: UnauthorizedDetail = {
        code: 'token_expired',
        message: String(i18n.t('common:sessionExpired')),
        kicked: false,
        source: 'download',
      }
      window.dispatchEvent(new CustomEvent(AUTH_UNAUTHORIZED_EVENT, { detail }))
      return false
    }
    const detail = (e as { detail?: string })?.detail
    message.error(detail || String(i18n.t('common:downloadFailed')))
    return false
  }
}

export default downloadBlob