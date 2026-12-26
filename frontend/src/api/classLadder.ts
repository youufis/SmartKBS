/**
 * 课堂闯关（大屏版）API
 *
 * 后端：backend/api/class_ladder_router.py（/api/class-ladder）
 * 规则与学生端「知识闯关」同口径；抽人/出题/计分复用课堂抽问与题库链路。
 */
import apiClient from './client'

export interface LadderLevel {
  level: number
  score: number
  difficulty: string
  safe: boolean
}

export interface LadderLifeline {
  type: string
  name: string
  discount: number
}



export interface LadderSkin {
  value: string
  label: string
  light: boolean
}

export interface LadderConfig {
  ai_enabled: boolean
  default_skin: string
  skins: LadderSkin[]
  default_lifelines: string[]
  max_lifelines: number
  sound_enabled: boolean
  ladder: LadderLevel[]
  full_score: number
  max_levels: number
  safe_levels: number[]
  lifelines: LadderLifeline[]
  question_types: { value: string; label: string }[]
  time_limits: number[]
  default_time_limit: number
  default_pool_size: number
}


export interface LadderPool {
  total: number
  bank: number
  ai: number
  by_level: Record<string, number>
}

export interface LadderSession {
  session_id: number
  grade: string
  class: string
  subject: string
  topic: string
  /** 知识点列表（多选真源）；topic 只是展示串 */
  topics: string[]
  ai_enabled: boolean
  question_type: string
  time_limit_sec: number
  pool_size: number
  safe_mode: number
  skin: string
  lifelines: string[]
  status: string
  total_students: number
  pool: LadderPool
  note: string
  created_at: string
  /** 发起教师（详情/战报视图带；投屏 /session 接口没有，故可选） */
  teacher?: string
  updated_at?: string
}

export interface LadderQuestion {
  level: number
  question_id: number | null
  type: string
  question: string
  options: string[]
  source: string
  svg_content?: string
  has_svg?: number
  media_files?: unknown
  media_placeholders?: unknown
  score: number
  difficulty: string
  lifelines: string[]
}

export interface LadderAnswer {
  level: number
  selected: string
  correct_answer: string
  correct: boolean
  score: number
  lifeline: string[]
  time_spent: number
  timeout?: boolean
  question_id?: number | null
}

export interface LadderRun {
  run_id: number
  session_id: number
  student: string
  status: 'playing' | 'win' | 'lost' | 'timeout' | string
  reached_level: number
  correct_count: number
  ladder_score: number
  points_awarded: number
  lifelines_used: string[]
  current_level: number
  time_limit_sec: number
  /** 服务端按发题时刻算好的剩余秒数（刷新/重连接续计时用） */
  remaining?: number
  answered: LadderAnswer[]
  question?: LadderQuestion
}

export interface LadderBoardRow {
  id: number
  student_name: string
  status: string
  reached_level: number
  correct_count: number
  ladder_score: number
  created_at: string
}

export interface LadderResultItem {
  level: number
  correct: boolean
  selected: string
  correct_answer: string
  score: number
  lifeline: string[]
  question: string
  options: string[]
  explanation: string
  source: string
  svg_content?: string
  has_svg?: number
  media_files?: unknown
  media_placeholders?: unknown
}

/** 逐关明细（记录页 / 战报用：在 LadderResultItem 之上多带超时、用时、难度档） */
export interface LadderRunDetailItem extends LadderResultItem {
  timeout?: boolean
  time_spent?: number
  difficulty?: string
}

/** 红榜 / 流水行：在 LadderBoardRow 之上多带名次、账号、积分、用时、锦囊（记录页与战报共用） */
export interface LadderReportBoardRow extends LadderBoardRow {
  rank?: number
  /** 所属场次已结束、该局却还停在 playing（老师没结算就关页/换场）→ 展示为「中断」 */
  is_stale?: boolean
  student_username?: string
  points_awarded?: number
  lifelines_used?: string[]
  ended_at?: string
  duration_sec?: number | null
  answered?: number
}

/** 一局（带逐关明细） */
export interface LadderReportRun extends LadderReportBoardRow {
  run_id: number
  student: string
  detail: LadderRunDetailItem[]
}

/** 一场活动的统计口径（只算终态局：通关 / 答错 / 超时 / 中断） */
export interface LadderSessionStats {
  runs: number
  participants: number
  best_score: number
  avg_level: number
  points_total: number
  answered: number
  accuracy: number
  win: number
  aborted: number
  playing: number
}

/** 一场活动的完整记录（GET /session/{id} 与 /session/report 同构） */
export interface LadderSessionDetail {
  session: LadderSession
  stats: LadderSessionStats
  board: LadderReportBoardRow[]
  runs: LadderReportRun[]
}

/** 活动记录列表的一行（GET /sessions?page=） */
export interface LadderSessionListItem {
  session_id: number
  teacher: string
  grade: string
  class: string
  subject: string
  topic: string
  topics: string[]
  status: string
  runs: number
  participants: number
  best_score: number
  avg_level: number
  points_total: number
  pool_total: number
  created_at: string
  updated_at: string
}

/** 活动记录列表的查询参数 */
export interface LadderSessionListQuery {
  page?: number
  page_size?: number
  grade?: string
  class?: string
  subject?: string
  status?: string
  teacher?: string
  date_from?: string
  date_to?: string
  keyword?: string
  only_with_runs?: number
  sort?: string
}

export async function getLadderConfig(): Promise<LadderConfig> {
  const { data } = await apiClient.get('/api/class-ladder/config')
  return data
}


export async function openLadderSession(payload: {
  lifelines?: string[]
  grade: string
  class: string
  subject?: string
  topic?: string
  /** 多选知识点名称数组（给了就以它为准，topic 只作展示） */
  topics?: string[]
  theme_id?: number
  allow_ai?: boolean
  question_type?: string
  time_limit_sec?: number
  pool_size?: number
  safe_mode?: number
  skin?: string
}): Promise<LadderSession> {
  const { data } = await apiClient.post('/api/class-ladder/session', payload)
  return data
}

export async function getLadderSession(
  grade: string, cls: string,
): Promise<{ session: LadderSession | null }> {
  const { data } = await apiClient.get('/api/class-ladder/session', { params: { grade, class: cls } })
  return data
}

export async function buildPool(
  grade: string, cls: string,
): Promise<{ added: number; notes: string[]; session: LadderSession }> {
  // 题库秒回；AI 补题可能需要一会儿，给足 3 分钟（后端 AI 超时另外兜底）
  const { data } = await apiClient.post('/api/class-ladder/session/pool',
    { grade, class: cls }, { timeout: 180000 })
  return data
}

export async function buildPoolAsync(
  grade: string, cls: string,
): Promise<{ task_id: string; accepted: boolean }> {
  const { data } = await apiClient.post('/api/class-ladder/session/pool/async', { grade, class: cls })
  return data
}


export async function getSessionReport(grade: string, cls: string): Promise<{
  session: LadderSession | null
  stats?: LadderSessionStats
  board: LadderReportBoardRow[]
  runs: LadderReportRun[]
}> {
  const { data } = await apiClient.get('/api/class-ladder/session/report', { params: { grade, class: cls } })
  return data
}

// ── 活动记录（查看 / 管理）────────────────────────────────────────────────

/** 历史场次列表（服务端分页 + 筛选 + 排序；教师=自己发起的，管理员=全部） */
export async function getLadderSessions(params: LadderSessionListQuery = {}): Promise<{
  total: number; page?: number; page_size?: number; sessions: LadderSessionListItem[]
}> {
  const { data } = await apiClient.get('/api/class-ladder/sessions', { params })
  return data
}

/** 一场活动的完整记录（摘要 + 统计 + 红榜 + 每局逐关）；admin 或场次属主可读 */
export async function getLadderSessionDetail(sessionId: number): Promise<LadderSessionDetail> {
  const { data } = await apiClient.get(`/api/class-ladder/session/${sessionId}`)
  return data
}

/** 删除一场记录（连同题池、局与抽人台账；已发放的课堂积分不撤回） */
export async function deleteLadderSession(sessionId: number): Promise<{
  success: boolean; deleted?: { runs: number; pool: number }
}> {
  const { data } = await apiClient.delete(`/api/class-ladder/session/${sessionId}`)
  return data
}

/** 批量删除场次记录（多选；连同题池、局与抽人台账；已发课堂积分不撤回） */
export async function batchDeleteLadderSessions(sessionIds: number[]): Promise<{
  success: boolean; deleted?: { sessions: number; runs: number; pool: number }
}> {
  const { data } = await apiClient.post('/api/class-ladder/sessions/batch-delete', { session_ids: sessionIds })
  return data
}

/** 清理中断局：把这一场里还停在 playing 的局标为 aborted（不结算、不补分） */
export async function abortStaleRuns(sessionId: number): Promise<{ success: boolean; aborted: number }> {
  const { data } = await apiClient.post(`/api/class-ladder/session/${sessionId}/abort-stale`, {})
  return data
}

export async function endSession(
  grade: string, cls: string,
): Promise<{ success: boolean; session_id?: number }> {
  const { data } = await apiClient.post('/api/class-ladder/session/end', { grade, class: cls })
  return data
}

export async function openRun(
  grade: string, cls: string, force = false,
): Promise<{ run: LadderRun; covered: number; total: number; round_no?: number }> {
  const { data } = await apiClient.post('/api/class-ladder/run',
    { grade, class: cls, ...(force ? { force: true } : {}) })
  return data
}

/** 当前班级是否有在途局（页面刷新后把对局接回来） */
export async function getCurrentRun(
  grade: string, cls: string,
): Promise<{ run: LadderRun | null }> {
  const { data } = await apiClient.get('/api/class-ladder/run/current',
    { params: { grade, class: cls } })
  return data
}

export async function getRun(runId: number): Promise<{ run: LadderRun }> {
  const { data } = await apiClient.get(`/api/class-ladder/run/${runId}`)
  return data
}

export async function answerRun(runId: number, payload: {
  level: number; selected: string; time_spent?: number; reason?: string
  /** 学生端揭晓层停留毫秒（自动推进 2.2s；手动推进给足老师讲解时间） */
  reveal_ms?: number
}): Promise<{ correct: boolean; correct_answer: string; selected: string; score_added: number; run: LadderRun }> {
  const { data } = await apiClient.post(`/api/class-ladder/run/${runId}/answer`, payload)
  return data
}

export async function timeoutRun(runId: number, level: number): Promise<{
  correct: boolean; correct_answer: string; score_added: number; run: LadderRun
}> {
  const { data } = await apiClient.post(`/api/class-ladder/run/${runId}/timeout`, { level })
  return data
}

export async function useLifeline(
  runId: number, type: string, votes?: Record<string, number>,
): Promise<{
  type: string; success: boolean; score_after?: number
  removed?: string; advice?: string; votes?: Record<string, number>
  counts?: Record<string, number>; total_voters?: number; student?: string
}> {
  const { data } = await apiClient.post(`/api/class-ladder/run/${runId}/lifeline`,
    { type, ...(votes ? { votes } : {}) }, { timeout: 60000 })
  return data
}

export async function getRunResult(runId: number): Promise<{
  run: LadderRun; detail: LadderResultItem[]
}> {
  const { data } = await apiClient.get(`/api/class-ladder/run/${runId}/result`)
  return data
}

export async function getBoard(
  grade: string, cls: string, limit = 12,
): Promise<{ session: LadderSession | null; rows: LadderBoardRow[]; best: LadderBoardRow | null }> {
  const { data } = await apiClient.get('/api/class-ladder/board',
    { params: { grade, class: cls, limit } })
  return data
}

export async function getLadderRecords(
  grade: string, cls: string, limit = 50,
): Promise<{ session: LadderSession | null; records: LadderBoardRow[] }> {
  const { data } = await apiClient.get('/api/class-ladder/records',
    { params: { grade, class: cls, limit } })
  return data
}