/** 本节课学习清单 API */
import apiClient from './client'
import type { StageType } from '../utils/lessonStageTemplates'

export interface LessonItem {
  item_id: number
  type: string
  title: string
  instruction: string
  minutes: number
  required: boolean
  done: boolean
  status_text: string
  score: number | null
  /** 百分制得分（0-100），用于按 80/60 阈值着色；无分/未批改时 null */
  score_pct: number | null
  payload: Record<string, any>
  url: string
}

export interface LessonStage {
  id: number
  seq: number
  type: StageType
  name: string
  minutes: number
  note: string
  state: 'done' | 'now' | 'todo'
  done: boolean
  items: LessonItem[]
}

export interface LessonList {
  id: string
  subject: string
  title: string
  note: string
  teacher: { username: string; name: string }
  target_scope: string
  published_at: string
  closed_at: string
  version: number
  live: { status: '' | 'running' | 'ended'; stage_id: number; started_at: string }
  progress: { done: number; total: number; extra_done: number; extra_total: number }
  reward_points?: number
  stages: LessonStage[]
}

export interface ManageList {
  id: string
  creator_username: string
  subject: string
  title: string
  note: string
  target_scope: string
  target_grade: string
  target_class: string
  target_users: string
  status: 'draft' | 'active' | 'closed'
  live_status: '' | 'running' | 'ended'
  current_stage_id: number
  live_started_at: string
  version: number
  published_at: string
  closed_at: string
  created_at: string
  updated_at: string
  sort_order?: number
  stage_count: number
  item_count: number
  required_count: number
  student_count: number
  teacher_name?: string
  course_name?: string
  scope_text?: string
  finished_count?: number
  expected_count?: number
}

export interface StageDraft {
  id?: number
  type: StageType
  name: string
  minutes: number
  note?: string
}

export interface ItemDraft {
  id?: number
  stage_idx: number
  resource_type: string
  resource_id: string
  payload?: Record<string, any>
  title: string
  instruction: string
  minutes: number
  required: number
  done_kind: string
}

export interface SaveListPayload {
  version?: number
  subject: string
  title: string
  note: string
  course_id: number
  kp_ids: string
  target_scope: string
  target_grade: string
  target_class: string
  target_users: string
  stages: StageDraft[]
  items: ItemDraft[]
  publish?: boolean
}

export interface ProgressResp {
  list_id: string
  expected_count: number
  finished_count: number
  rewarded_count?: number
  truncated?: boolean
  items: { item_id: number; title: string; done_count: number; avg_score?: number | null }[]
  students: {
    username: string; name: string; grade: string; class_name: string
    done: number; total: number; finished: boolean
    /** 条目级百分制得分：item_id -> 0-100（无分/未批改的条目不出现） */
    scores?: Record<string, number>
  }[]
}

export async function getCurrent(): Promise<{ lists: LessonList[]; server_time: string }> {
  const { data } = await apiClient.get('/api/lesson-lists/current')
  return data
}

export async function getHistory(limit = 20): Promise<{ lists: LessonList[] }> {
  const { data } = await apiClient.get('/api/lesson-lists/history', { params: { limit } })
  return data
}

export async function markItemDone(itemId: number, done = true) {
  const { data } = await apiClient.post(`/api/lesson-lists/item/${itemId}/done`, { done })
  return data
}

export async function getManage(opts: { progress?: boolean } = {}): Promise<{ lists: ManageList[] }> {
  const { data } = await apiClient.get('/api/lesson-lists/manage', {
    params: opts.progress ? { progress: 1 } : undefined,
  })
  return data
}

export async function reorderLists(ids: string[]) {
  const { data } = await apiClient.post('/api/lesson-lists/manage/reorder', { ids })
  return data
}

export interface ListDetail {
  list: {
    id: string
    subject: string
    title: string
    note: string
    course_id: number
    kp_ids: string
    target_scope: string
    target_grade: string
    target_class: string
    target_users: string
    status: string
    live_status: string
    current_stage_id: number
    auto_minutes?: number | null
    version: number
    published_at: string
    stages: { id: number; seq: number; type: StageType; name: string; minutes: number; note: string }[]
    items: {
      id: number; stage_id: number; seq: number; resource_type: string; resource_id: string
      payload: Record<string, any>; title: string; instruction: string; minutes: number
      required: number; done_kind: string
    }[]
  }
}

export async function getListDetail(id: string): Promise<ListDetail> {
  const { data } = await apiClient.get(`/api/lesson-lists/detail/${id}`)
  return data
}

export async function saveList(payload: SaveListPayload, id?: string) {
  if (id) {
    const { data } = await apiClient.put(`/api/lesson-lists/${id}`, payload)
    return data
  }
  const { data } = await apiClient.post('/api/lesson-lists', payload)
  return data
}

export async function publishList(id: string) {
  const { data } = await apiClient.post(`/api/lesson-lists/${id}/publish`, { confirm_replace: true })
  return data
}

export async function startLive(id: string) {
  const { data } = await apiClient.post(`/api/lesson-lists/${id}/start`)
  return data
}

export async function endLive(id: string) {
  const { data } = await apiClient.post(`/api/lesson-lists/${id}/end`)
  return data
}

export async function closeList(id: string) {
  const { data } = await apiClient.post(`/api/lesson-lists/${id}/close`)
  return data
}

export async function cloneList(id: string, body?: Record<string, any>) {
  const { data } = await apiClient.post(`/api/lesson-lists/${id}/clone`, body || {})
  return data
}

export async function deleteList(id: string) {
  const { data } = await apiClient.delete(`/api/lesson-lists/${id}`)
  return data
}

export async function getProgress(id: string): Promise<ProgressResp> {
  const { data } = await apiClient.get(`/api/lesson-lists/${id}/progress`)
  return data
}

export async function remindList(id: string) {
  const { data } = await apiClient.post(`/api/lesson-lists/${id}/remind`)
  return data
}

export interface PickItem {
  resource_type: string
  resource_id: string
  title: string
  url: string
  subkind?: string
  owner_username?: string
  owner_name?: string
  share_scope?: string
}

export interface PickResp {
  items: PickItem[]
  total: number
  page: number
  page_size: number
}

export async function pickResources(params: {
  type?: string; group?: string; subkind?: string; kw?: string
  days?: number; scope?: string; sort?: string; page?: number; page_size?: number
}): Promise<PickResp> {
  const { data } = await apiClient.get('/api/lesson-lists/pick', { params })
  return data
}

export interface ResourceTypeMeta { key: string; label: string; group: string }
export interface ResourceTypeCatalog {
  groups: { key: string; label: string }[]
  types: ResourceTypeMeta[]
  local: ResourceTypeMeta[]
}

export async function getResourceTypes(): Promise<ResourceTypeCatalog> {
  const { data } = await apiClient.get('/api/lesson-lists/types')
  return data
}

export async function getKpCandidates(params: { kp_id?: number; kp_name?: string }): Promise<{ items: PickItem[] }> {
  const { data } = await apiClient.get('/api/lesson-lists/kp-candidates', { params })
  return data
}


export interface AiDraftStage { type: StageType; name: string; minutes: number }
export interface AiDraftItem { stage: number; title: string; instruction: string; minutes: number; required: boolean; hint: string }
export interface AiDraft { title: string; note: string; stages: AiDraftStage[]; items: AiDraftItem[] }

export async function aiDraft(payload: {
  idea: string; subject?: string; grade?: string; klass?: string; minutes?: number
}): Promise<AiDraft> {
  const { data } = await apiClient.post('/api/lesson-lists/ai-draft', payload)
  return data
}

export async function recommendResources(params: {
  subject?: string; kp?: string; q?: string; limit?: number
}): Promise<{ items: PickItem[]; keyword: string }> {
  const { data } = await apiClient.get('/api/lesson-lists/recommend', { params })
  return data
}


export async function aiNote(payload: { idea: string; subject?: string }): Promise<{ note: string }> {
  const { data } = await apiClient.post('/api/lesson-lists/ai-note', payload)
  return data
}



export async function getPreview(id: string): Promise<{ list: LessonList }> {
  const { data } = await apiClient.get(`/api/lesson-lists/preview/${id}`)
  return data
}



export async function aiNoteBody(payload: { idea: string; subject?: string; hint?: string }): Promise<{ text: string }> {
  const { data } = await apiClient.post('/api/lesson-lists/ai-note-body', payload)
  return data
}


export interface StageTemplate {
  subject: string
  stages: { type: StageType; name: string; minutes: number }[]
  updated_at?: string
}

export async function getTemplates(): Promise<{ templates: StageTemplate[] }> {
  const { data } = await apiClient.get('/api/lesson-lists/templates')
  return data
}

export async function saveTemplate(subject: string, stages: { type: StageType; name: string; minutes: number }[], scope: 'personal' | 'global' = 'personal') {
  const { data } = await apiClient.put(`/api/lesson-lists/templates/${encodeURIComponent(subject)}`, { stages }, { params: { scope } })
  return data
}

export async function deleteTemplate(subject: string, scope: 'personal' | 'global' = 'personal') {
  const { data } = await apiClient.delete(`/api/lesson-lists/templates/${encodeURIComponent(subject)}`, { params: { scope } })
  return data
}


export async function aiInstruction(payload: { title: string; subject?: string; resource_type?: string }): Promise<{ text: string }> {
  const { data } = await apiClient.post('/api/lesson-lists/ai-instruction', payload)
  return data
}


export async function getCurrentVersions(): Promise<{ versions: Record<string, number> }> {
  const { data } = await apiClient.get('/api/lesson-lists/current/version')
  return data
}


export interface AuditRow {
  actor: string
  actor_name: string
  action: string
  detail: string
  created_at: string
}

export async function getAudit(listId: string): Promise<{ list_id: string; audit: AuditRow[] }> {
  const { data } = await apiClient.get(`/api/lesson-lists/${encodeURIComponent(listId)}/audit`)
  return data
}
