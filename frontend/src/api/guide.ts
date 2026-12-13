/** 平台向导 API：目录、问答、埋点 */
import apiClient from './client'

export interface GuideFeature {
  id: string
  path: string
  route?: string
  title: string
  title_en?: string
  group: string
  menu_path: string[]
  breadcrumb?: string[]
  summary: string
  aliases?: string[]
  parent?: string
  level?: number
  ui_text?: string
  order?: number
  mobile?: boolean
  usage?: string
  actions?: { title: string; question?: string }[]
  requires?: string[]
}

export interface GuideAction {
  type: 'navigate' | 'prefill' | 'handoff'
  to: string
  q?: string
  ui_text?: string
}

export interface GuideAnswer {
  mode: 'catalog' | 'doc' | 'llm' | 'handoff' | 'none' | 'smalltalk' | 'permission' | 'clarify' | 'out_of_scope'
  title: string
  lead: string
  notice?: string
  steps: string[]
  checks: string[]
  features: GuideFeature[]
  action: GuideAction | null
  followups: { title: string; question?: string }[]
  sources: { id: string; title: string; updated?: string }[]
  confidence: number
  engine: string
  lang?: string
  intent?: string
  elapsed_ms?: number
}

export interface GuideCatalog {
  version: number
  role: string
  count: number
  features: GuideFeature[]
}

export async function getGuideStatus(): Promise<{ enabled: boolean; features: number; docs: number }> {
  const { data } = await apiClient.get('/api/guide/status')
  return data
}

export async function getGuideCatalog(): Promise<GuideCatalog> {
  const { data } = await apiClient.get('/api/guide/catalog')
  return data
}

export async function askGuide(question: string, path: string, locale: string, contextId = ''): Promise<GuideAnswer> {
  const { data } = await apiClient.post('/api/guide/ask', { question, path, locale, context_id: contextId }, { timeout: 10000 })
  return data
}

export interface GuideSuggestions {
  role: string
  questions: { title: string; question?: string }[]
  page: GuideFeature | null
}

export async function getGuideSuggestions(path: string): Promise<GuideSuggestions> {
  const { data } = await apiClient.get('/api/guide/suggestions', { params: { path }, timeout: 5000 })
  return data
}

export async function suggestGuide(q: string): Promise<{ features: GuideFeature[]; docs: { id: string; title: string }[] }> {
  const { data } = await apiClient.get('/api/guide/suggest', { params: { q }, timeout: 5000 })
  return data
}

/** 埋点：失败不影响使用，统一吞掉异常 */
export function trackGuide(event: string, payload: Record<string, unknown> = {}): void {
  apiClient.post('/api/guide/feedback', { event, ...payload }).catch(() => {})
}