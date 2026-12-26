/**
 * 课堂抽问（随机抽问）API
 *
 * 后端：backend/api/class_drill_router.py（/api/class-drill）
 * 抽人算法与积分口径复用「智能点名」，但会话与流水独立，不写进点名单。
 */
import apiClient from './client'
import type { MediaFile } from '../types'

export interface DrillQuestion {
  id: number | null
  type: string
  question: string
  options: string[]
  answer: string
  explanation: string
  source: string
  /** 配图：SVG 源码（流程图/电路图等），has_svg=1 时才渲染 */
  svg_content?: string
  has_svg?: number
  /** 配图：万相生图 / 上传图（JSON 字符串或数组，交给 MediaDisplay 解析） */
  media_files?: MediaFile[] | string | null
  media_placeholders?: MediaFile[] | string | null
}

export interface DrillSession {
  session_id: number
  grade: string
  class: string
  subject: string
  topic: string
  /** 知识点列表（多选真源）；topic 只是展示串 */
  topics: string[]
  ai_enabled: boolean
  status: string
  total_students: number
  covered: number
  picked_in_round: number
  correct_count: number
  incorrect_count: number
  skip_count: number
  created_at: string
}

export interface DrillRecord {
  id: number
  student_name: string
  question_id: number | null
  question_type: string
  question_text: string
  options: string[]
  correct_answer: string
  student_answer: string
  source: string
  result: 'correct' | 'incorrect' | 'skip' | string
  points: number
  created_at: string
}

export interface DrillSessionSummary extends DrillSession {
  teacher: string
  total_count: number
  ended_at: string
}

export interface DrillConfig {
  ai_enabled: boolean
  points: { correct: number; incorrect: number; skip: number }
  question_types: { value: string; label: string }[]
}

export async function getDrillConfig(): Promise<DrillConfig> {
  const { data } = await apiClient.get('/api/class-drill/config')
  return data
}

export async function getDrillSession(
  grade: string,
  cls: string,
): Promise<{ session: DrillSession | null }> {
  const { data } = await apiClient.get('/api/class-drill/session', {
    params: { grade, class: cls },
  })
  return data
}

export async function openDrillSession(payload: {
  grade: string
  class: string
  subject?: string
  topic?: string
  topics?: string[]
  allow_ai?: boolean
}): Promise<DrillSession> {
  const { data } = await apiClient.post('/api/class-drill/session', payload)
  return data
}

export async function resetDrillSession(payload: {
  grade: string
  class: string
  subject?: string
  topic?: string
  topics?: string[]
  allow_ai?: boolean
}): Promise<DrillSession> {
  const { data } = await apiClient.post('/api/class-drill/session/reset', payload)
  return data
}

export async function drawDrillQuestion(payload: {
  grade: string
  class: string
  subject?: string
  topic: string
  /** 多选知识点名称数组；留空＝不限知识点 */
  topics?: string[]
  question_type?: string
  allow_ai?: boolean
  exclude_ids?: number[]
}): Promise<{ question: DrillQuestion; source: string; note: string; session: DrillSession }> {
  // AI 现出题可能要几十秒，这里给足 3 分钟（后端 AI_REQUEST_TIMEOUT 另外兜底）
  const { data } = await apiClient.post('/api/class-drill/draw', payload, { timeout: 180000 })
  return data
}

export async function pickDrillStudent(
  grade: string,
  cls: string,
  revealMs = 3000,
): Promise<{
  student: string
  /** 统一台账里这次抽人的行号：判定时带回，同名学生才不会回填错行 */
  pick_id?: number
  student_username?: string
  covered: number
  round_covered?: number
  round_no?: number
  total: number
}> {
  const { data } = await apiClient.post('/api/class-drill/pick', { grade, class: cls, reveal_ms: revealMs })
  return data
}

export async function judgeDrillAnswer(payload: {
  grade: string
  class: string
  student: string
  /** /pick 返回的台账行号 */
  pick_id?: number
  /** 学生所选项（字母或「对/错」）：给了就由服务端判对错 */
  selected?: string
  result?: 'correct' | 'incorrect' | 'skip'
}): Promise<{
  success: boolean
  student: string
  result: string
  correct_answer: string
  student_answer: string
  points_added: number
  total_score: number
  session: DrillSession
}> {
  const { data } = await apiClient.post('/api/class-drill/judge', payload)
  return data
}

export async function getDrillRecords(
  grade: string,
  cls: string,
): Promise<{ session: DrillSession | null; records: DrillRecord[] }> {
  const { data } = await apiClient.get('/api/class-drill/records', {
    params: { grade, class: cls },
  })
  return data
}

export async function listDrillSessions(
  limit = 30,
): Promise<{ sessions: DrillSessionSummary[]; total: number }> {
  const { data } = await apiClient.get('/api/class-drill/sessions', { params: { limit } })
  return data
}

export async function deleteDrillSession(sessionId: number): Promise<{ success: boolean }> {
  const { data } = await apiClient.delete(`/api/class-drill/session/${sessionId}`)
  return data
}
