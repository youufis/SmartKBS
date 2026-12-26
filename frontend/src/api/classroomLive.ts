/**
 * 课堂实况（学生端只读）API
 *
 * 后端：backend/api/classroom_live_router.py（/api/classroom-live）
 *
 * 学生端只用 getClassroomLiveState()；其余 start/heartbeat/stop 仅教师端调用。
 */
import apiClient from './client'
import type { MediaFile } from '../types'

export type LiveActivity = 'drill' | 'ladder' | 'rollcall' | 'review'

export interface LiveQuestion {
  id?: number | null
  question_id?: number | null
  question: string
  options: string[]
  type: string
  source?: string
  svg_content?: string
  has_svg?: number
  media_files?: MediaFile[] | string | null
  media_placeholders?: MediaFile[] | string | null
  level?: number
  score?: number
  difficulty?: string
  lifelines?: string[]
  explanation?: string
  correct_answer?: string
}

export interface DrillLiveStats {
  total_students: number
  covered: number
  correct_count: number
  incorrect_count: number
  skip_count: number
}

export interface DrillLiveRecent {
  student_name: string
  question_type: string
  result: string
  points: number
  created_at: string
}

export interface DrillLiveState {
  kind?: 'drill'
  stage: 'idle' | 'drawing' | 'question' | 'rolling' | 'picked' | 'judged' | string
  question: LiveQuestion | null
  pick: { name: string } | null
  result: {
    student: string
    result: string
    student_answer: string
    points: number
    created_at: string
    correct_answer?: string
    explanation?: string
  } | null
  answer_revealed: boolean
  stats: DrillLiveStats
  recent: DrillLiveRecent[]
  subject: string
  topic: string
  teacher_name: string
}

export interface LadderLiveRun {
  student: string
  status: string
  reached_level: number
  correct_count: number
  ladder_score: number
  points_awarded: number
  lifelines_used: string[]
  current_level: number
  time_limit_sec: number
  remaining: number | null
  question: LiveQuestion | null
}

export interface LadderLiveReveal {
  student: string
  level: number
  correct: boolean
  selected: string
  correct_answer: string
  score_added: number
  timeout: boolean
  finished: boolean
  run_status: string
  reached_level: number
  ladder_score: number
  correct_count: number
  points_awarded: number
  next_level?: number | null
  until?: number | null
  question: LiveQuestion
}

export interface LadderLiveBoardRow {
  rank: number
  student: string
  status: string
  reached_level: number
  correct_count: number
  score: number
}

export interface LadderLiveRecord {
  student: string
  status: string
  reached_level: number
  score: number
  created_at: string
}

export interface LadderLiveState {
  kind?: 'ladder'
  phase: 'idle' | 'playing' | 'revealed' | 'finished' | 'ended' | string
  subject: string
  topic: string
  skin: string
  question_type: string
  time_limit_sec: number
  max_levels: number
  safe_levels: number[]
  score_table: { level: number; score: number; safe: boolean }[]
  lifeline_names: Record<string, string>
  teacher_name: string
  board: LadderLiveBoardRow[]
  records: LadderLiveRecord[]
  run: LadderLiveRun | null
  reveal: LadderLiveReveal | null
  ended?: boolean
}

export interface RollcallLiveState {
  kind?: 'rollcall'
  stage: 'idle' | 'rolling' | 'picked' | 'result' | string
  pick: { name: string } | null
  result: {
    student: string
    result: string
    points: number
    created_at: string
  } | null
  stats: {
    covered: number
    total: number
    correct_count: number
  }
  recent: {
    student_name: string
    result: string
    points: number
    created_at: string
  }[]
  subject: string
  topic: string
  teacher_name: string
}

export interface ReviewLiveOption {
  key: string
  text: string
}

export interface ReviewLiveQuestion {
  question_key: string
  type: string
  text: string
  score: number | string
  options: ReviewLiveOption[]
  knowledge_points: string
  difficulty: string
  svg_content?: string
  has_svg?: number
  media_files?: MediaFile[] | string | null
  media_placeholders?: MediaFile[] | string | null
}

export interface ReviewLiveData {
  correct_rate: number
  correct_count: number
  total_count: number
  submitted_count: number
  pending_count: number
  wrong_count: number
  option_stats: Record<string, number>
  wrong_answers: { answer: string; count: number }[]
  answer_clusters: { answer: string; count: number }[]
}

export interface ReviewLiveVariant {
  id: string
  type: string
  knowledge_points: string
  question_text: string
  revealed: boolean
  correct_answer?: string
}

export interface ReviewLiveState {
  kind?: 'review'
  review_id: number
  source_type: 'exam' | 'practice' | 'quiz' | string
  source_label: string
  title: string
  subject: string
  grade: string
  class_scope: string
  mode: string
  teacher_name: string
  current: number
  total: number
  ended: boolean
  blank: boolean
  question: ReviewLiveQuestion | null
  taught: boolean
  show_data: boolean
  show_answer: boolean
  show_explain: boolean
  show_variant: boolean
  data: ReviewLiveData | null
  answer: string | null
  explain: {
    explanation: string
    ai: {
      diagnosis: string
      teaching_steps: string[]
      key_question: string
      board_notes: string[]
    }
    teacher_note: string
  } | null
  variants: ReviewLiveVariant[]
}

export interface LiveChannel {
  /** 频道行号（仅作前端列表 key；不涉及账号信息） */
  id: number
  activity: LiveActivity
  status: 'live' | 'final' | string
  seq: number
  teacher_name: string
  grade: string
  class_name: string
  subject: string
  topic: string
  updated_at: number
  expires_at: number
  state: DrillLiveState | LadderLiveState | RollcallLiveState | ReviewLiveState
}

export interface ClassroomLiveState {
  server_time: number
  class_bound: boolean
  channels: LiveChannel[]
}

export async function getClassroomLiveState(params?: { grade?: string; class?: string }): Promise<ClassroomLiveState> {
  const { data } = await apiClient.get('/api/classroom-live/state', {
    params: params && params.grade && params.class ? { grade: params.grade, class: params.class } : undefined,
    timeout: 10000,
  })
  return data
}

function liveBody(grade: string, cls: string, scopeKey?: string | number) {
  return {
    grade, class: cls,
    ...(scopeKey !== undefined && scopeKey !== '' ? { scope_key: scopeKey } : {}),
  }
}

export async function startClassLive(
  activity: LiveActivity, grade: string, cls: string, scopeKey?: string | number,
): Promise<{ live: boolean; seq?: number }> {
  const { data } = await apiClient.post(`/api/classroom-live/${activity}/start`, liveBody(grade, cls, scopeKey))
  return data
}

export async function heartbeatClassLive(
  activity: LiveActivity, grade: string, cls: string, scopeKey?: string | number,
): Promise<{ live: boolean }> {
  const { data } = await apiClient.post(`/api/classroom-live/${activity}/heartbeat`, liveBody(grade, cls, scopeKey))
  return data
}

export async function stopClassLive(
  activity: LiveActivity, grade: string, cls: string, scopeKey?: string | number,
): Promise<{ live: boolean }> {
  const { data } = await apiClient.post(`/api/classroom-live/${activity}/stop`, liveBody(grade, cls, scopeKey))
  return data
}

export async function syncReviewLive(payload: {
  review_id: number
  current: number
  show_data: boolean
  show_answer: boolean
  show_explain: boolean
  show_variant: boolean
  blank: boolean
  revealed_variants?: Record<string, boolean>
  variants?: { id: string | number; type?: string; knowledge_points?: string; question_text?: string; correct_answer?: string }[]
}): Promise<{ live: boolean }> {
  const { data } = await apiClient.post('/api/classroom-live/review/sync', payload)
  return data
}

export async function finishReviewLive(reviewId: number): Promise<{ live: boolean; finalized: boolean }> {
  const { data } = await apiClient.post('/api/classroom-live/review/finish', { review_id: reviewId })
  return data
}

export async function advanceLadderLive(grade: string, cls: string): Promise<{ live: boolean }> {
  const { data } = await apiClient.post('/api/classroom-live/ladder/advance', { grade, class: cls })
  return data
}
