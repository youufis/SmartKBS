/** 互动课堂 · 存档正文的公共解析件（阅读视图与 HTML 导出共用，避免两套逻辑跑偏）。 */

export const TYPE_CN: Record<string, string> = {
  slide: '幻灯片', quiz: '测验', interactive: '互动组件',
  simulation: '仿真', pbl: '项目式', whiteboard: '白板',
}

export const Q_TYPE_CN: Record<string, string> = {
  single: '单选', multiple: '多选', judge: '判断', true_false: '判断', blank: '填空', text: '主观题',
}

/** 富文本 → 纯文本行。幻灯片正文都在 content.canvas.elements[].content 里，是 HTML。 */
export function htmlToLines(html: unknown): string[] {
  const raw = String(html ?? '')
  if (!raw) return []
  const text = raw
    .replace(/<(style|script)[^>]*>[\s\S]*?<\/(style|script)>/gi, ' ')
    .replace(/<br\s*\/?>/gi, '\n')
    .replace(/<\/(p|div|li|h[1-6]|tr|section)>/gi, '\n')
    .replace(/<[^>]+>/g, ' ')
    .replace(/&nbsp;/gi, ' ')
    .replace(/&amp;/gi, '&')
    .replace(/&lt;/gi, '<')
    .replace(/&gt;/gi, '>')
    .replace(/&quot;/gi, '"')
    .replace(/&#x([0-9a-f]+);/gi, (_, h) => String.fromCharCode(parseInt(h, 16)))
    .replace(/&#(\d+);/g, (_, d) => String.fromCharCode(Number(d)))
    .replace(/&apos;/gi, "'")
  return text.split('\n').map(s => s.replace(/\s+/g, ' ').trim()).filter(Boolean)
}

/** 一段 HTML 里最大的 font-size（px），用来判断是不是标题 */
export function maxFontSize(html: unknown): number {
  let max = 0
  const re = /font-size:\s*(\d+(?:\.\d+)?)px/gi
  let m: RegExpExecArray | null
  while ((m = re.exec(String(html ?? ''))) !== null) max = Math.max(max, Number(m[1]))
  return max
}

export interface SlideLine { key: string; line: string; size: number }

/** 幻灯片正文：按版面上自上而下、自左而右的阅读顺序摊平 */
export function slideLines(scene: any): SlideLine[] {
  const els = ((scene?.content?.canvas?.elements || []) as any[])
    .filter(e => e && e.type === 'text' && typeof e.content === 'string')
    .map(e => ({
      top: Number(e.top) || 0,
      left: Number(e.left) || 0,
      size: maxFontSize(e.content),
      html: String(e.content),
    }))
    .sort((a, b) => a.top - b.top || a.left - b.left)
  return els.flatMap((e, i) => htmlToLines(e.html).map((line, k) => ({
    key: `${i}-${k}`, line, size: e.size,
  })))
}

export const slideImageCount = (scene: any) => ((scene?.content?.canvas?.elements || []) as any[])
  .filter(e => e && e.type === 'image').length

/** 场景按 order 排好序（存档接口不保证顺序） */
export const sortedScenes = (data: any): any[] => [...((data?.scenes?.scenes || []) as any[])]
  .sort((a, b) => (a.order || 0) - (b.order || 0))

export const fmtDate = (ms?: number) => (ms ? new Date(ms).toLocaleString('zh-CN', { hour12: false }) : '')

/** 兜底：未知场景类型，把 content 里的文案类字段捞出来 */
export function looseLines(scene: any): string[] {
  const out: string[] = []
  const walk = (v: any, depth = 0) => {
    if (depth > 4 || out.length > 40) return
    if (typeof v === 'string') { out.push(...htmlToLines(v)); return }
    if (Array.isArray(v)) { v.forEach(x => walk(x, depth + 1)); return }
    if (v && typeof v === 'object') {
      Object.entries(v).forEach(([k, x]) => {
        if (['id', 'createdAt', 'updatedAt', 'stageId', 'order', 'type', 'html', 'url'].includes(k)) return
        walk(x, depth + 1)
      })
    }
  }
  walk(scene?.content)
  return Array.from(new Set(out)).slice(0, 30)
}