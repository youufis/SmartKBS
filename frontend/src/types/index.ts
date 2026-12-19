/** SmartKBS 全局类型定义 */

// 用户信息
export interface User {
  username: string;
  name: string;
  class: string;
  gender: string;
  role: 'admin' | 'teacher' | 'student';
  grade: string;
}

// 登录响应
export interface LoginResponse {
  token: string;
  user: User;
}

// 认证状态
export interface AuthState {
  isLoggedIn: boolean;
  user: User | null;
  token: string | null;
}

// 知识库引用来源（「直连 + 百炼知识库」模式随 SSE references 事件下发）
export interface KbReference {
  doc_name: string;
  score?: number;
  title?: string;
  /** cloud=百炼云端知识库；local=本地文库；web=联网检索来源 */
  source?: 'cloud' | 'local' | 'web';
  /** 联网来源直达链接（source=web 时携带） */
  url?: string;
  /** 联网检索序号：正文 [n] 角标与此对应（source=web 时携带） */
  index?: number;
}

// 聊天消息
/** 对话附件：已入档，与历史记录同寿命 */
export interface ChatAttachment {
  /** 原始文件名（展示用） */
  name: string;
  /** 相对 chat_assets/<用户>/ 的路径，如 2026-11/ab12.png */
  f: string;
  kind: 'image' | 'file';
  size?: number;
}

export interface Message {
  id: string;
  role: 'user' | 'assistant' | 'system';
  content: string;
  timestamp: number;
  references?: KbReference[];
  attachments?: ChatAttachment[];
}

// SSE 流式数据块
export interface SSEChunk {
  type: 'delta' | 'done' | 'error' | 'references' | 'web_search';
  content?: string;
  session_id?: string;
  items?: KbReference[];
  /** web_search：searching / done */
  status?: string;
  /** web_search：自动判定原因码 */
  reason?: string;
  /** web_search done：来源条数 */
  count?: number;
}

// 用户管理 - 用户列表项
export interface UserItem {
  username: string;
  /** 班级：学生为单个值如 "3"，教师可用 "1,2,3,4|1,2,7,8" 格式（| 分隔不同年级的班级列表） */
  class: string;
  name: string;
  gender: string;
  role: string;
  /** 年级：学生为 "高一" 或 "高二"，教师可用 "高一|高二" 格式（| 分隔多个年级） */
  grade: string;
  /** 教师任教学科列表 */
  subjects?: string[];
  /** V6.9 毕业归档：active=在校 graduated=毕业归档 */
  status?: string;
  /** V9.4 毕业届 = 学年结束年（如 "2026"），不再是执行当天的自然年 */
  graduated_year?: string;
  /** V9.4 归档时间 */
  graduated_at?: string;
}

// 历史记录 - 树节点
export interface TreeNode {
  title: string;
  key: string;
  isLeaf: boolean;
  children?: TreeNode[];
  size?: number;
  /** 更新时间 "YYYY-MM-DD HH:MM"（资源管理树，后端 _scan_tree 下发） */
  mtime?: string;
  /** 内容类型（资源管理树用）：显式标注优先，其次后端按文件名推断 */
  sub_kind?: string;
  sub_kind_set_by?: string;
  /** 呈现方式：'' = 普通网页，'three' = 3D 场景（生成时写入，不可手改） */
  render?: string;
  /** 磁盘文件名（含前缀），用于区分智答/学伴/作业存档 */
  filename?: string;
  /** 消息条数（历史记录列表用） */
  message_count?: number;
  /** 保存时间 "YYYY-MM-DD HH:MM:SS" */
  created_at?: string;
  /** 所属日期（分组用） */
  date?: string;
  /** 正文检索命中片段 */
  snippet?: string;
  /** 分组节点的条目数（标题右侧徽标） */
  count?: number;
  /** 分组节点（今天/昨天/按月） */
  isGroup?: boolean;
}

// 资源文件信息
export interface ResourceFile {
  name: string;
  path: string;
  url_path?: string;
  size: number;
  display_name: string;
  /** 内容类型（课件/动画讲解/…）：显式标注优先，其次后端按文件名推断 */
  sub_kind?: string;
  /** manual=人工标的（可撤销）；ai/rule=系统标的；空=没有标注 */
  sub_kind_set_by?: string;
}

// 任务信息
export interface TaskInfo {
  id: string;
  creator: string;
  name: string;
  description?: string;
  /** 学科（对话作业创建/编辑时选的；老数据为空） */
  subject?: string;
  status: 'active' | 'inactive';
  created_time: string;
  submissions: string[];
  /** 目标范围：后端一直在下发，以前类型里没写，各处只能靠 any 取（ScopeTag 首当其冲） */
  target_scope?: string;
  target_grade?: string;
  target_class?: string;
  target_users?: string;
  /** 教师端列表附带：已批改与待批改份数 */
  graded_count?: number;
  pending_grade_count?: number;
  /** 「批过之后学生又重交了」的份数（P0-3）：与待批改分开算，不混成一个数字 */
  stale_grade_count?: number;
  /** 「立即补批」真正会批的份数：未批 + 非教师改分的重交（教师改过的重交不算） */
  auto_pending_count?: number;
  /** 「绑定即授权」：false=他人创建但绑定到课程知识点的只读预览（提交/批改数据不透出） */
  is_owner?: boolean;
  /** 学生端：这份作业是否已有自己的有效分（决定"可查成绩"还是"批改中"） */
  my_graded?: boolean;
  /** 派生态：已过截止时间（服务器口径），与 status 是否"已结束"是两件事 */
  expired?: boolean;
  effective_status?: "active" | "expired" | "ended";
  // ── 文件提交类作业（方案 A：提交形态是同一类作业的一个维度）──
  /** conversation=交对话记录 | file=交文件 | mixed=文件+说明 */
  submit_mode?: 'conversation' | 'file' | 'mixed';
  allowed_exts?: string;
  max_files?: number;
  max_file_mb?: number;
  /** 截止时间 'YYYY-MM-DD HH:mm:ss'，空=不限 */
  deadline_at?: string;
  resubmit_limit?: number;
  allow_late?: number;
  total_score?: number;
  /** 评分维度 JSON 串 [{name,max}] */
  rubric?: string;
  grading_policy?: 'ai_then_review' | 'manual_only' | 'ai_auto_publish';
  /** 自动批改触发方式：off=关闭 | on_submit=提交后自动 | on_deadline=截止后自动 */
  auto_grade_mode?: 'off' | 'on_submit' | 'on_deadline';
  publish_status?: 'draft' | 'published';
}

// ── 试题库类型 ──

/** 图片占位符 */
export interface MediaPlaceholder {
  key: string;
  description: string;
  purpose?: string;
  /** 历史数据里可能没有这个字段（出题自动生图只回写过 media_files），前端按 url 兜底推断 */
  status?: 'pending' | 'generated' | 'uploaded' | 'failed';
}

/** 媒体文件记录 */
export interface MediaFile {
  key: string;
  type: 'image' | 'video' | 'audio';
  url: string;
  /** 仅服务正文内嵌图的标记（不进配图面板、不在题干下重复渲染） */
  role?: string;
  /** 后端读接口附带：图片文件是否还在磁盘上（false = 记录在但文件已丢失） */
  exists?: boolean;
  alt?: string;
  original_name?: string;
  size?: number;
  created_at?: string;
}

export type QuestionType = 'single' | 'multiple' | 'true_false' | 'short' | 'fill' | 'essay' | 'subjective';

export interface QuestionInfo {
  id: number;
  type: QuestionType;
  question_text: string;
  options: Record<string, string> | null;
  correct_answer: string;
  explanation: string;
  knowledge_points: string;
  subject: string;
  difficulty: 'easy' | 'medium' | 'hard';
  creator_username: string;
  creator_name: string;
  source: string;
  status: string;
  created_at: string;
  updated_at: string;
  /** SVG 配图代码 */
  svg_content?: string;
  /** 是否有 SVG 配图 */
  has_svg?: number;
  /** 图片占位符列表（AI 生成） */
  media_placeholders?: MediaPlaceholder[];
  /** 已上传/生成的媒体文件 */
  media_files?: MediaFile[];
  /** 被考试/练习引用的次数（列表 include_refs=1 时返回） */
  ref_count?: number;
  /** 引用明细：前端直接渲染成可跳转的考试/练习链接 */
  refs?: {
    exams: { id: number; title?: string; status?: string; creator_username?: string }[];
    practices: { id: number; title?: string; status?: string; creator_username?: string }[];
  };
  /** 配图统计（出题/生图接口返回，用于提示哪些图没成功） */
  media_summary?: { placeholders: number; media_files: number; done: number; pending: number; failed: number };
  /** 多图提取返回：这道题来自第几张图（"1"、"2"…），用于按图分组核对 */
  source_image?: string;
}

// ── AI 智能批改类型 ──

/** 维度评分（主观题/作文使用） */
export interface DimensionScore {
  score: number;
  comment: string;
  strengths: string[];
  weaknesses: string[];
}

/** 多维评分详情（主观题/作文） */
export interface EssayDimensions {
  content: DimensionScore;
  structure: DimensionScore;
  language: DimensionScore;
}

/** 单题批改结果（含 AI 评语） */
export interface GradedAnswerDetail {
  student_answer: string;
  correct_answer: string;
  score: number;
  max_score: number;
  is_correct: boolean;
  /** 简答题 AI 评语 */
  comment?: string;
  /** 简答题 AI 学习建议 */
  feedback?: string;
  /** 主观题/作文多维评分 */
  dimensions?: EssayDimensions;
  /** 主观题总评 */
  overall_comment?: string;
  /** 改进建议 */
  improvement_suggestions?: string[];
  /** 答对的关键点 */
  key_points_hit?: string[];
  /** 遗漏的关键点 */
  key_points_missed?: string[];
  /** 教师评语 */
  teacher_comment?: string;
  /** 教师是否手动调整 */
  teacher_adjusted?: boolean;
}

/** 教师复核请求 */
export interface TeacherReviewRequest {
  attempt_id: number;
  teacher_score?: number | null;
  teacher_comment?: string | null;
  question_scores?: Record<string, number> | null;
  question_comments?: Record<string, string> | null;
}

/** AI 批改复核详情 */
export interface GradingReviewDetail {
  exam: { id: number; title: string; subject: string };
  student: { username: string; name: string };
  attempt: {
    id: number;
    score: number;
    total_score: number;
    teacher_score: number;
    teacher_comment: string;
    teacher_reviewed: number;
    graded_by: string;
    submitted_at: string;
    auto_graded: number;
  };
  questions: Array<ExamQuestion & GradedAnswerDetail>;
}

export interface QuestionGenerateRequest {
  subject: string;
  knowledge_points: string;
  question_type: 'single' | 'multiple' | 'true_false' | 'short';
  count: number;
  difficulty: 'easy' | 'medium' | 'hard';
}

export interface QuestionGenerateResponse {
  message: string;
  questions: QuestionInfo[];
  total: number;
  /** 降级提示：配图部分失败、代码题不入题库等（前端需要显式提示，不能只报"成功 N 道"） */
  note?: string;
  /** 入库守门员回报的三个数量：老师要几道 / 实际新入库几道 / 题库已有几道 / 不合格几道 */
  requested?: number;
  saved?: number;
  duplicated?: number;
  rejected?: number;
  stats?: {
    requested: number; saved: number; duplicated: number; rejected: number;
    by_type?: Record<string, number>; by_difficulty?: Record<string, number>;
    normalize_notes?: string[]; in_batch_duplicates?: number; linked?: number;
    dry_run?: boolean;
  };
}

export interface QuestionListResponse {
  questions: QuestionInfo[];
  total: number;
  page: number;
  page_size: number;
}

export interface QuestionTypeOption {
  key: string;
  label: string;
}

// ── 考试发布类型 ──

export interface ExamInfo {
  id: number;
  title: string;
  description: string;
  subject: string;
  duration: number;
  total_score: number;
  pass_score: number;
  shuffle_questions: number;
  shuffle_options: number;
  show_result_immediately: number;
  max_attempts: number;
  start_time: string | null;
  end_time: string | null;
  status: 'draft' | 'published' | 'ended';
  creator_username: string;
  creator_name: string;
  question_count?: number;
  created_at: string;
  updated_at: string;
  /** 目标范围 */
  target_scope?: string;
  target_grade?: string;
  target_class?: string;
  target_users?: string;
  /** 学生端专用：我的答题记录 */
  my_attempt?: ExamAttempt | null;
  /** B1: 服务端按 started_at + duration 裁决的剩余秒数；未设时长为 null */
  remaining_seconds?: number | null;
  /** 详情接口返回的题目列表 */
  questions?: ExamQuestion[];
}

export interface ExamQuestion {
  eq_id: number;
  sort_order: number;
  question_score: number;
  id: number;
  type: string;
  question_text: string;
  options: Record<string, string> | null;
  correct_answer?: string;
  explanation?: string;
  difficulty: string;
  knowledge_points: string;
  /** SVG 配图 */
  svg_content?: string;
  has_svg?: number;
  /** 万相生图 / 上传的媒体文件 */
  media_files?: MediaFile[] | string | null;
  /** 代码题字段 */
  problem_id?: number;
  code_language?: string;
  template_code?: string;
  starter_code?: string;
}

export interface ExamAttempt {
  id: number;
  exam_id: number;
  student_username: string;
  student_name: string;
  started_at: string;
  submitted_at: string | null;
  status: 'in_progress' | 'submitted' | 'graded';
  score: number;
  total_score: number;
  answers: Record<string, any> | null;
  /** B1: 中途自动保存的草稿（交卷后清空），可能是 JSON 字符串或对象 */
  draft_answers?: string | Record<string, any> | null;
  draft_saved_at?: string;
  auto_graded: number;
  exam_title?: string;
  exam_subject?: string;
  pass_score?: number;
}

export interface ExamCreateRequest {
  title: string;
  description?: string;
  subject?: string;
  duration?: number;
  total_score?: number;
  pass_score?: number;
  shuffle_questions?: boolean;
  shuffle_options?: boolean;
  show_result_immediately?: boolean;
  max_attempts?: number;
  start_time?: string | null;
  end_time?: string | null;
  target_scope?: string;
  target_grade?: string;
  target_class?: string;
  target_users?: string;
}

export interface ExamListResponse {
  exams: ExamInfo[];
  total: number;
  page: number;
  page_size: number;
}

export interface ExamResultResponse {
  exam: ExamInfo;
  attempts: ExamAttempt[];
  statistics: {
    total_students: number;
    avg_score: number;
    pass_count: number;
    pass_rate: number;
    max_score: number;
    min_score: number;
  };
}

// ── 课程大纲类型 ──

export interface Course {
  id: number;
  name: string;
  code: string;
  description: string;
  grade: string;
  cover_image: string;
  sort_order: number;
  status: string;
  subject: string;
  created_at: string;
  updated_at: string;
  chapters?: ChapterTreeNode[];
  progress?: { total: number; completed: number };
}

export interface ChapterTreeNode {
  id: number;
  course_id: number;
  parent_id: number | null;
  name: string;
  description: string;
  sort_order: number;
  status: string;
  children?: ChapterTreeNode[];
  knowledge_points?: KnowledgePoint[];
}

export interface KnowledgePoint {
  id: number;
  chapter_id: number;
  name: string;
  description: string;
  learning_objectives: string;
  difficulty: string;
  estimated_minutes: number;
  sort_order: number;
  status: string;
  progress_status?: 'not_started' | 'in_progress' | 'completed';
  progress_score?: number;
  resource_count?: number;
  resources?: CurriculumResource[];
}

export interface CurriculumResource {
  binding_id: number;
  knowledge_point_id: number;
  resource_type: string;
  /** 主键按字符串：作业（tasks.id）是 TEXT 复合主键，数字类型也统一存字符串 */
  resource_id: string;
  resource_name: string;
  resource_url: string;
  sort_order: number;
  created_at: string;
  view_stats?: {
    total_views: number;
    unique_viewers: number;
  };
  viewed?: boolean;
}

// ── 协作白板类型 ──

export type WhiteboardMode = 'demo' | 'interactive'
export type WhiteboardRoomType = 'classroom' | 'course' | 'temporary'

export interface WhiteboardRoom {
  id: number
  room_code: string
  title: string
  room_type: WhiteboardRoomType
  mode: WhiteboardMode
  creator_username: string
  creator_name: string
  course_kp_id: number | null
  grade: string
  class_name: string
  allow_student_draw: number
  max_pages: number
  status: string
  student_count: number
  // 活动目标范围（与考试/测验/投票同一套）：接口一直有返回，只是类型里漏了，
  // 于是列表只能靠 `any` 读，换成卡片（强类型 record）才暴露出来
  target_scope?: string
  target_grade?: string
  target_class?: string
  target_users?: string
  created_at: string
  ended_at: string | null
}

export interface WhiteboardPage {
  page_number: number
  title: string
  snapshot_data: string
  thumbnail: string
  is_current: boolean
  duration_seconds: number
}

export interface WhiteboardMember {
  username: string
  role: string
  name: string
  class: string
  join_time: string
  self_snapshot?: string
  online?: boolean
  cursor?: { x: number; y: number }
  granted?: boolean
}

export interface WhiteboardWSMessage {
  type: string
  [key: string]: unknown
}

export interface CreateRoomRequest {
  title: string
  room_type?: WhiteboardRoomType
  mode?: WhiteboardMode
  course_kp_id?: number | null
  grade?: string
  class_name?: string
  max_pages?: number
}

export interface CourseCreateRequest {
  name: string;
  code?: string;
  description?: string;
  grade?: string;
  cover_image?: string;
  sort_order?: number;
  subject?: string;
}

/** 课程更新请求：比创建多一个 status，停用（inactive）后课程在学生端与 /api/curriculum/tree 中都不再出现 */
export interface CourseUpdateRequest extends Partial<CourseCreateRequest> {
  status?: 'active' | 'inactive';
}

export interface ChapterCreateRequest {
  course_id: number;
  parent_id?: number | null;
  name: string;
  description?: string;
  sort_order?: number;
}

export interface KnowledgePointCreateRequest {
  chapter_id: number;
  name: string;
  description?: string;
  learning_objectives?: string;
  difficulty?: string;
  estimated_minutes?: number;
  sort_order?: number;
}

export interface BindingCreateRequest {
  knowledge_point_id: number;
  resource_type: string;
  resource_id: string;
  sort_order?: number;
}

export interface ProgressStats {
  course_id: number;
  course_name?: string;
  total: number;
  completed: number;
  rate: number;
}
