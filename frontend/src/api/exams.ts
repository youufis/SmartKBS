/** 考试发布 API */
import apiClient from './client'
import { runAiTaskJob, type AiTaskProgress } from './aiTask';
import type {
  ExamInfo,
  ExamCreateRequest,
  ExamListResponse,
  ExamResultResponse,
  ExamAttempt,
  TeacherReviewRequest,
  GradingReviewDetail,
} from '../types';

/** 创建考试 */
export async function createExam(req: ExamCreateRequest): Promise<{ message: string; exam_id: number }> {
  const { data } = await apiClient.post('/api/exams', req);
  return data;
}

/** 获取考试列表 */
export async function listExams(params?: {
  status?: string;
  subject?: string;
  keyword?: string;
  /** 1 = 仅看仍有待批改答卷的考试（与首页「待处理批阅」同口径） */
  pending_grading?: number;
  /** 学生端：todo = 只看我还没参加的，done = 只看我已交卷的（服务端在分页前过滤） */
  my_status?: 'todo' | 'done';
  scope?: string;
  /** latest=创建时间倒序（默认）；custom=教师手动调整过的顺序 */
  sort?: 'latest' | 'custom';
  page?: number;
  page_size?: number;
}): Promise<ExamListResponse> {
  const { data } = await apiClient.get('/api/exams', { params });
  return data;
}

/** 手动调整考试列表顺序（教师/管理员；ids 为目标顺序） */
export async function reorderExams(ids: number[]): Promise<{ updated: number }> {
  const { data } = await apiClient.post('/api/exams/reorder', { ids });
  return data;
}

/** 获取考试详情 */
export async function getExam(examId: number): Promise<ExamInfo> {
  const { data } = await apiClient.get(`/api/exams/${examId}`);
  return data;
}

/** 更新考试 */
export async function updateExam(
  examId: number,
  updates: Partial<ExamCreateRequest>
): Promise<{ message: string }> {
  const { data } = await apiClient.put(`/api/exams/${examId}`, updates);
  return data;
}

/** 删除考试 */
export async function deleteExam(examId: number): Promise<{ message: string }> {
  const { data } = await apiClient.delete(`/api/exams/${examId}`);
  return data;
}

/** 发布考试 */
export async function publishExam(examId: number): Promise<{ message: string }> {
  const { data } = await apiClient.put(`/api/exams/${examId}/publish`);
  return data;
}

/** 发布前确认单：卷面体检 + 时间窗 + 通知人数（与后端 publish 同源判定） */
export async function getPublishCheck(examId: number): Promise<any> {
  const { data } = await apiClient.get(`/api/exams/${examId}/publish-check`);
  return data;
}

/** 撤回发布：仅零答卷时允许，回到草稿 */
export async function unpublishExam(examId: number): Promise<{ message: string; status: string }> {
  const { data } = await apiClient.put(`/api/exams/${examId}/unpublish`);
  return data;
}

/** 结束考试 */
export async function endExam(examId: number): Promise<{ message: string }> {
  const { data } = await apiClient.put(`/api/exams/${examId}/end`);
  return data;
}

/**
 * 会改动卷子的端点共同回报的字段（2026-10 分值修复后新增）：
 *   score_gap          卷面合计 - 目标总分（正=超出，负=还差）
 *   rebalanced         是否已按目标总分自动配平全卷分值
 *   submitted_attempts 已提交份数：>0 时界面要提示"历史成绩不会重算"
 *   有人在作答时这些端点一律 409，detail 里写明原因
 */
export interface PaperMutationResult {
  message: string;
  added?: number;
  removed?: number;
  updated?: number;
  score_gap?: number;
  target_total?: number;
  rebalanced?: boolean;
  submitted_attempts?: number;
}

/** 向考试添加试题 */
export async function addQuestionsToExam(
  examId: number,
  questionIds: number[],
  scores?: number[]
): Promise<PaperMutationResult & {
    skipped_existing?: number; skipped_invalid?: number; skipped_ungradable?: number;
  }> {
  const { data } = await apiClient.post(`/api/exams/${examId}/questions`, {
    question_ids: questionIds,
    scores,
  });
  return data;
}

/** 从考试移除试题 */
export async function removeQuestionsFromExam(
  examId: number,
  questionIds: number[]
): Promise<PaperMutationResult> {
  const { data } = await apiClient.delete(`/api/exams/${examId}/questions`, {
    params: { question_ids: questionIds.join(',') },
  });
  return data;
}

/** 调整试卷题目顺序（sort_order 决定试卷/答案卷/答题卡的排版顺序） */
export async function reorderExamQuestions(
  examId: number,
  questionIds: number[]
): Promise<PaperMutationResult & { ordered_question_ids?: number[]; applied?: number }> {
  const { data } = await apiClient.put(`/api/exams/${examId}/questions/order`, {
    question_ids: questionIds,
  });
  return data;
}

/** 批量更新试题分值 */
export async function batchUpdateScores(
  examId: number,
  scores: Record<string, number>
): Promise<PaperMutationResult & {
    current_total: number; expected_total: number; balanced: boolean;
  }> {
  const { data } = await apiClient.put(`/api/exams/${examId}/questions/batch-scores`, { scores });
  return data;
}

/** 自动均衡分配总分到所有题目 */
export async function autoBalanceScores(
  examId: number
): Promise<PaperMutationResult & { count: number; score_per_question: number }> {
  const { data } = await apiClient.post(`/api/exams/${examId}/questions/auto-balance`);
  return data;
}

/** 智能选题：根据条件自动从题库选取试题 */
export async function autoSelectQuestions(
  examId: number,
  params: {
    subject?: string;
    question_types?: string[];
    difficulty?: string;
    knowledge_keyword?: string;
    /** 知识点数组（优先于 knowledge_keyword；名称含顿号时不会被拆碎） */
    knowledge_points?: string[];
    count?: number;
    exclude_existing?: boolean;
    /** 题库凑不够配额时是否让 AI 按缺口补题（默认关，与后端同名字段一致） */
    fill_by_ai?: boolean;
  }
): Promise<PaperMutationResult & {
    questions: any[]; short_by?: number; notice?: string; fallback_only?: boolean;
    reason?: string; ai_filled?: number; ai_fill_notes?: string[];
    type_stats?: Record<string, number>;
    difficulty_stats?: Record<string, number>;
  }> {
  const { data } = await apiClient.post(`/api/exams/${examId}/auto-select-questions`, params, { timeout: 300000 });
  return data;
}

export interface AiComposeResult extends PaperMutationResult {
  recommended?: number; reason?: string; notice?: string;
  ai_filled?: number; ai_fill_notes?: string[];
  type_stats?: Record<string, number>; difficulty_stats?: Record<string, number>;
}

/**
 * AI 智能组卷（与「自动选题」共用后端组卷引擎）。
 *
 * 后端已改成异步任务：这一步要过一遍大模型，旧写法同步 await、前端把超时拉到 300 秒
 * 挂长连接干等。这里提交后轮询任务进度，与站内其它 AI 功能同一套机制
 * （连点与刷新重试由后端 dedupe_key 挡住，不会重复烧 token）。
 */
export async function aiComposeExam(
  examId: number,
  params: {
    target_count?: number;
    knowledge_focus?: string;
    /** 知识点数组（优先于 knowledge_focus；名称含顿号时不会被拆碎） */
    knowledge_points?: string[];
    question_types?: string[];
    difficulty?: string;
    /** 同「自动选题」：勾选后题库不够的部分由 AI 补题并入题库 */
    fill_by_ai?: boolean;
    /** 合并卡带入的学科；留空=跟随考试学科 */
    subject?: string;
    /** AI 创建考试带入的年级；留空=沿用考试记录 */
    grade?: string;
    /** AI 创建考试生成的精确题型配额；传了它就不再按 target_count 平均分题型 */
    type_configs?: TypeConfigItem[];
    /** AI 创建考试生成的难度配比；不传则回落到 difficulty 单档偏好 */
    difficulty_easy_ratio?: number;
    difficulty_medium_ratio?: number;
    difficulty_hard_ratio?: number;
  },
  onProgress?: (p: AiTaskProgress) => void,
): Promise<AiComposeResult> {
  return runAiTaskJob<AiComposeResult>(`/api/exams/${examId}/ai-compose`, params, onProgress, 300000);
}

/** 学生开始考试 */
export async function startExam(examId: number): Promise<{
  message: string;
  attempt_id: number;
  existing: boolean;
  /** B1: 倒计时一律以服务端为准（刷新/换设备不再从头计） */
  remaining_seconds?: number | null;
}> {
  const { data } = await apiClient.post(`/api/exams/${examId}/start`);
  return data;
}

/** B1: 保存答题草稿（不判分、不改状态，交卷后服务端自动清空） */
export async function saveExamDraft(
  examId: number,
  answers: Record<string, string>
): Promise<{ message: string; saved_at: string; remaining_seconds?: number | null }> {
  const { data } = await apiClient.post(`/api/exams/${examId}/save`, { answers }, { timeout: 15000 });
  return data;
}

/** 学生提交答案 */
export async function submitExam(
  examId: number,
  answers: Record<string, string>
): Promise<{
  message: string;
  attempt_id: number;
  score: number;
  total_score: number;
  passed: boolean;
  details?: Record<string, any>;
  /** S-GRADING(P2): >0 表示还有主观题在后台批改，成绩稍后自动更新 */
  pending_ai?: number;
}> {
  // 主观题 AI 批改在一个请求内完成, 可能远超全局 30s 超时;
  // 超时后即使服务端批改成功前端也会误报"提交失败"。给足 5 分钟。
  const { data } = await apiClient.post(`/api/exams/${examId}/submit`, { answers }, { timeout: 300000 });
  return data;
}

/** 获取考试成绩统计 */
/** S-GRADING(P2): 主观题后台批改进度（轻量接口，不下发题面与参考答案） */
export async function getAttemptGradingStatus(attemptId: number): Promise<{
  attempt_id: number;
  score: number;
  total_score: number;
  passed: boolean;
  pending_ai: number;
  pending_review: number;
  teacher_reviewed: number;
  graded_by: string;
  show_details: boolean;
  items: Record<string, any>;
}> {
  const { data } = await apiClient.get(`/api/exams/attempt/${attemptId}/grading-status`);
  return data;
}

/** S-GRADING(P2): 教师立即批改该考试待判的主观题（不等后台节拍），进度走 AI 任务轮询 */
export async function gradeExamNow(examId: number): Promise<{
  task_id: string;
  message: string;
  pending_attempts: number;
}> {
  const { data } = await apiClient.post(`/api/exams/${examId}/grade-now`);
  return data;
}

export async function getExamResults(examId: number): Promise<ExamResultResponse> {
  const { data } = await apiClient.get(`/api/exams/${examId}/results`);
  return data;
}

/** 获取我的考试成绩 */
export async function getMyResults(): Promise<{ results: ExamAttempt[] }> {
  const { data } = await apiClient.get('/api/exams/student/results');
  return data;
}

// ── 智能组卷相关 ──

/** 题型配置项 */
export interface TypeConfigItem {
  type: 'single' | 'multiple' | 'true_false' | 'short';
  count: number;
  score_per_question: number;
}

/** 智能组卷请求 */
export interface ComposeRequest {
  school_name?: string;
  semester?: string;
  target_grade?: string;
  type_configs: TypeConfigItem[];
  difficulty_easy_ratio?: number;
  difficulty_medium_ratio?: number;
  difficulty_hard_ratio?: number;
  knowledge_points?: string[];
  total_score?: number;
  replace_existing?: boolean;
  /** 题库不足时按缺口让 AI 补题（默认关） */
  fill_by_ai?: boolean;
  use_ai?: boolean;
}

/** 智能组卷响应 */
export interface ComposeResponse {
  message: string;
  added: number;
  total_questions: number;
  type_stats: Record<string, number>;
  difficulty_stats: Record<string, number>;
  total_score: number;
  reason: string;
  /** 以下由"总分单一事实源"改造新增 */
  score_gap?: number;
  config_total?: number;
  target_total?: number;
  type_scores?: Record<string, number>;
  warnings?: string[];
  submitted_attempts?: number;
  /** 勾选"题库不足时用 AI 补差"时：本次由 AI 新出并入题库的题数与说明 */
  ai_filled?: number;
  ai_fill_notes?: string[];
}

/** 智能组卷：按配置从题库选题 */
export async function composeExam(
  examId: number,
  req: ComposeRequest
): Promise<ComposeResponse> {
  const { data } = await apiClient.post(`/api/exams/${examId}/compose`, req);
  return data;
}

/** 题库供给量：与组卷引擎同口径（学科族归一 + 排除卷内已有 + 折叠近重复） */
export interface PaperSupply {
  subject: string;
  subject_family?: string;
  subject_writes?: string[];
  pool_size: number;
  already_in_paper: number;
  available_by_type: Record<string, number>;
  available_by_difficulty: Record<string, number>;
  knowledge_point_total?: number;
}

/** 卷面体检：单个卷子的诊断结果 */
export interface PaperHealthItem {
  exam_id: number;
  title: string;
  status: string;
  question_count: number;
  target_total: number;
  paper_total: number;
  fixable: boolean;
  problems: { code: string; message: string; fixable: boolean }[];
}

/** 扫描存量卷子的结构问题（只读，不改数据） */
export async function scanPaperHealth(): Promise<{
  total_scanned: number; flagged: number; fixable_count: number; exams: PaperHealthItem[];
}> {
  const { data } = await apiClient.get('/api/exams/paper-health');
  return data;
}

/** 修复存量卷面。dry_run 默认 true：先让老师看清要改什么，再决定真写 */
export async function repairPaperHealth(params: {
  exam_ids?: number[]; dry_run?: boolean;
}): Promise<{
  dry_run: boolean; repaired: number; planned: number; removed_duplicates: number;
  results: { exam_id: number; title: string; before_total: number; after_total: number;
             target: number; removed_duplicates: number; fixed: string[]; remaining: string[] }[];
  skipped: { exam_id: number; title: string; reason: string }[];
  message: string;
}> {
  const { data } = await apiClient.post('/api/exams/paper-health/repair', params);
  return data;
}

/** 获取默认组卷配置 */
export async function getDefaultComposeConfig(
  examId: number
): Promise<PaperSupply & {
  question_stats: { type: string; difficulty: string; cnt: number }[];
  available_knowledge_points: string[];
  default_config: {
    type_configs: TypeConfigItem[];
    difficulty_easy_ratio: number;
    difficulty_medium_ratio: number;
    difficulty_hard_ratio: number;
  };
}> {
  const { data } = await apiClient.get(`/api/exams/compose-config/defaults`, {
    params: { exam_id: examId },
  });
  return data;
}

/** ── AI 创建考试：先生成可编辑的考试模板 ── */

export interface ExamAIPlanRequest {
  subject: string;
  knowledge_points: string[];
  grade?: string;
  exam_type?: string;
  duration?: number;
  total_score?: number;
  question_count?: number;
  difficulty?: string;
  extra_requirements?: string;
}

export interface ExamAIPlan {
  title: string;
  description: string;
  subject: string;
  grade?: string;
  exam_type?: string;
  duration: number;
  total_score: number;
  pass_score: number;
  type_configs: TypeConfigItem[];
  difficulty_easy_ratio: number;
  difficulty_medium_ratio: number;
  difficulty_hard_ratio: number;
  knowledge_points: string[];
  question_count: number;
  supply: {
    pool_size: number;
    available_by_type: Record<string, number>;
    available_by_difficulty?: Record<string, number>;
    available_knowledge_points?: string[];
    tiers?: Record<string, number>;
    relevant_count?: number;
    fallback_count?: number;
  };
  engine: 'ai' | 'rules';
  warnings: string[];
  reason?: string;
}

/** 生成考试模板（异步任务，前端轮询；不会创建考试、不会写题目） */
export async function aiPlanExam(
  req: ExamAIPlanRequest,
  onProgress?: (p: AiTaskProgress) => void,
): Promise<ExamAIPlan> {
  return runAiTaskJob<ExamAIPlan>('/api/exams/ai-plan', req, onProgress, 180000);
}

/** AI 生成「附加要求」文案：只返回一段文字，不创建考试 */
export interface ExamAIRequirementsRequest {
  subject: string;
  knowledge_points: string[];
  grade?: string;
  exam_type?: string;
  duration?: number;
  total_score?: number;
  question_count?: number;
  difficulty?: string;
}

export interface ExamAIRequirements {
  requirements: string;
  engine: 'ai' | 'rules';
  message?: string;
}

export async function aiGenerateRequirements(
  req: ExamAIRequirementsRequest,
  onProgress?: (p: AiTaskProgress) => void,
): Promise<ExamAIRequirements> {
  return runAiTaskJob<ExamAIRequirements>('/api/exams/ai-requirements', req, onProgress, 120000);
}

/** 获取知识点列表（传 subject 则按学科族过滤，并按"挂了几道题"排序） */
export async function getKnowledgePoints(subject = ""): Promise<{
  knowledge_points: string[];
  total: number;
}> {
  const { data } = await apiClient.get('/api/exams/knowledge-points/list', {
    params: subject ? { subject } : undefined,
  });
  return data;
}

/** 导出 Word 试卷（学生用） */
export function getExportPaperUrl(examId: number, schoolName?: string, semester?: string): string {
  const params = new URLSearchParams();
  if (schoolName) params.set('school_name', schoolName);
  if (semester) params.set('semester', semester);
  return `/api/exams/${examId}/export-paper?${params.toString()}`;
}

/** 导出 Word 答案卷（教师用） */
export function getExportAnswerKeyUrl(examId: number, schoolName?: string, semester?: string): string {
  const params = new URLSearchParams();
  if (schoolName) params.set('school_name', schoolName);
  if (semester) params.set('semester', semester);
  return `/api/exams/${examId}/export-answer-key?${params.toString()}`;
}

/** 导出 Word 答题卡 */
export function getExportAnswerSheetUrl(examId: number): string {
  const params = new URLSearchParams();
  return `/api/exams/${examId}/export-answer-sheet?${params.toString()}`;
}

// ═══════════════════════════════════════════════════════════
// AI 智能批改 & 教师复核
// ═══════════════════════════════════════════════════════════

/** 教师复核 AI 批改 */
export async function teacherReviewGrading(
  req: TeacherReviewRequest
): Promise<{ message: string; attempt_id: number; score: number; total_score: number }> {
  const { data } = await apiClient.post('/api/exams/review', req);
  return data;
}

/** 获取 AI 批改复核详情（含多维评分明细） */
export async function getGradingReviewDetail(
  attemptId: number
): Promise<GradingReviewDetail> {
  const { data } = await apiClient.get(`/api/exams/review/${attemptId}`);
  return data;
}
