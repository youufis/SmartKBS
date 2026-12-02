/** 用户管理 API */
import { downloadBlob } from '../utils/downloadBlob'
import apiClient from './client';
import type { UserItem } from '../types';

/** 从后端错误响应中取出可读错误信息（detail 可能是字符串，也可能是结构化对象） */
export function extractApiErrorDetail(errData: unknown): string {
  const detail = (errData as { detail?: unknown } | undefined)?.detail;
  if (typeof detail === 'string') return detail;
  if (detail && typeof detail === 'object') {
    const d = detail as { message?: string; error?: string };
    return d.message || d.error || '';
  }
  return '';
}

export interface RegisterParams {
  username: string;
  password: string;
  class_val?: string;
  name?: string;
  gender?: number;
  role?: number;
  grade?: string;
  subjects?: string[];
}

export async function registerUser(params: RegisterParams): Promise<string> {
  const { data } = await apiClient.post('/api/users/register', params);
  return data.message;
}

export async function updateUserInfo(username: string, class_val?: string, name?: string, gender?: number, grade?: string, subjects?: string[]): Promise<string> {
  const { data } = await apiClient.put('/api/users/update', { username, class_val, name, gender, grade, subjects });
  return data.message;
}

export async function changePassword(username: string, new_password: string): Promise<string> {
  const { data } = await apiClient.put('/api/users/password', { username, new_password });
  return data.message;
}

export async function deleteUser(username: string): Promise<string> {
  const { data } = await apiClient.delete(`/api/users/${encodeURIComponent(username)}`);
  return data.message;
}

export async function getUserInfo(username: string): Promise<any> {
  const { data } = await apiClient.get(`/api/users/${encodeURIComponent(username)}`);
  return data;
}

export async function getAllUsers(keyword?: string, status?: string): Promise<{ users: UserItem[]; total: number }> {
  const params: Record<string, string> = {};
  if (keyword) params.keyword = keyword;
  // 学生状态：不传=仅在校生；graduated=仅毕业归档；all=全部
  if (status) params.status = status;
  const { data } = await apiClient.get('/api/users', { params });
  return data;
}

/** 用户台账查询参数（服务端筛选 + 分页） */
export interface UserQuery {
  keyword?: string;
  /** 学生状态：不传=仅在校生；graduated=仅毕业归档；all=全部 */
  status?: 'active' | 'graduated' | 'all';
  /** V9.4 按毕业届筛选（如 '2026'）；传空串=无届标记的归档生 */
  graduated_year?: string;
  grade?: string;
  class_id?: number;
  /** 0=管理员 1=教师 2=学生 */
  role?: number;
  page?: number;
  page_size?: number;
}

/**
 * 分页查询用户台账。
 * page 从 1 开始；后端 page>0 时才 LIMIT，total 走独立 COUNT，可直接用来算总页数。
 */
export async function queryUsers(q: UserQuery = {}): Promise<{ users: UserItem[]; total: number }> {
  const params: Record<string, string | number> = {};
  if (q.keyword?.trim()) params.keyword = q.keyword.trim();
  if (q.status) params.status = q.status;
  if (q.graduated_year !== undefined) params.graduated_year = q.graduated_year;
  if (q.grade) params.grade = q.grade;
  if (q.class_id) params.class_id = q.class_id;
  if (q.role !== undefined && q.role !== null) params.role = q.role;
  if (q.page && q.page > 0) {
    params.page = q.page;
    params.page_size = q.page_size || 20;
  }
  const { data } = await apiClient.get('/api/users', { params });
  return data;
}

/** 台账顶部统计与筛选下拉的数据源 */
export interface UserStats {
  total: number;
  admins: number;
  teachers: number;
  students: number;
  active_students: number;
  graduated: number;
  /** V9.4 毕业归档按届分布（届=学年结束年） */
  graduated_by_year?: Array<{ graduated_year: string; count: number }>;
  grades: Array<{ grade: string; count: number }>;
  classes: Array<{ class_id: number; grade: string; display_name: string; students: number }>;
}

export async function getUserStats(): Promise<UserStats> {
  const { data } = await apiClient.get<UserStats>('/api/users/stats');
  return data;
}

/** 修改角色（仅管理员；后端拒绝降级最后一个管理员） */
export async function updateUserRole(
  username: string, role: number,
): Promise<{ message: string; role: number; changed: boolean }> {
  const { data } = await apiClient.patch(`/api/users/${encodeURIComponent(username)}/role`, { role });
  return data;
}

/** 恢复毕业归档账号为在校（仅管理员） */
export async function restoreGraduatedUser(username: string): Promise<{ message: string }> {
  const { data } = await apiClient.post(`/api/users/${encodeURIComponent(username)}/restore`);
  return data;
}

/** 按届（或按勾选账号）批量恢复毕业归档账号（仅管理员） */
export async function restoreGraduatedBulk(params: {
  graduated_year?: string;
  usernames?: string[];
  confirm?: boolean;
}): Promise<{ message: string; restored: number }> {
  const { data } = await apiClient.post('/api/users/graduated/restore-bulk', {
    confirm: true,
    ...params,
  });
  return data;
}

/** 批量删除的用户名匹配模式：前缀 / 包含 / 精确 */
export type BulkMatchMode = 'prefix' | 'contains' | 'exact';

/** 批量删除预览结果（后端 /bulk-delete/preview 返回，不会删除任何数据） */
export interface BulkDeletePreview {
  pattern: string;
  match_mode: BulkMatchMode;
  match_mode_label?: string;
  matched_count: number;
  preview: string[];
  skipped_admin_count: number;
  message: string;
}

/** 预览批量删除将命中的用户，用于删除前的二次确认 */
export async function previewBulkDelete(
  pattern: string,
  matchMode: BulkMatchMode = 'prefix',
): Promise<BulkDeletePreview> {
  const { data } = await apiClient.post('/api/users/bulk-delete/preview', {
    pattern,
    match_mode: matchMode,
  });
  return data;
}

/**
 * 批量删除（非流式）。
 * 后端要求 confirm=true 才会真正删除；confirm=false 只返回匹配预览并报 400。
 */
export async function bulkDeleteUsers(
  pattern: string,
  matchMode: BulkMatchMode = 'prefix',
  confirm = true,
): Promise<string> {
  const { data } = await apiClient.post('/api/users/bulk-delete', {
    pattern,
    match_mode: matchMode,
    confirm,
  });
  return data.message;
}

/** 流式批量删除用户（支持进度回调） */
export interface BulkDeleteProgressEvent {
  type: 'start' | 'progress' | 'done';
  pattern?: string;
  match_mode?: BulkMatchMode;
  skipped_admin_count?: number;
  total?: number;
  current?: number;
  deleted?: number;
  error_count?: number;
  percent?: number;
  errors?: string[];
  message?: string;
}

export async function bulkDeleteUsersStream(
  pattern: string,
  onProgress: (event: BulkDeleteProgressEvent) => void,
  matchMode: BulkMatchMode = 'prefix',
  confirm = true,
): Promise<BulkDeleteProgressEvent> {
  const token = localStorage.getItem('smartkb_token');

  const response = await fetch('/api/users/bulk-delete', {
    method: 'POST',
    headers: {
      'Content-Type': 'application/json',
      ...(token ? { 'Authorization': `Bearer ${token}` } : {}),
    },
    // confirm 必须为 true：否则后端只会回“请确认”的 400，不会真的删除任何用户
    body: JSON.stringify({ pattern, match_mode: matchMode, confirm }),
  });

  if (!response.ok) {
    const errData = await response.json().catch(() => ({}));
    throw new Error(extractApiErrorDetail(errData) || `批量删除失败 (${response.status})`);
  }

  const reader = response.body!.getReader();
  const decoder = new TextDecoder();
  let buffer = '';

  const readStream = async (): Promise<BulkDeleteProgressEvent> => {
    let lastEvent: BulkDeleteProgressEvent = { type: 'done' };

    const processBuffer = () => {
      const lines = buffer.split('\n');
      buffer = lines.pop() || '';

      for (const line of lines) {
        const trimmed = line.trim();
        if (!trimmed.startsWith('data: ')) continue;
        try {
          const event = JSON.parse(trimmed.slice(6)) as BulkDeleteProgressEvent;
          lastEvent = event;
          onProgress(event);
        } catch { /* skip malformed */ }
      }
    };

    while (true) {
      const { done, value } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });
      processBuffer();
    }
    // 处理剩余 buffer
    processBuffer();

    return lastEvent;
  };

  return readStream();
}

export async function importUsers(file: File): Promise<{ message: string; imported: number; errors: string[] }> {
  const formData = new FormData();
  formData.append('file', file);
  // 不手动设置 Content-Type，让 axios 自动添加 multipart boundary
  const { data } = await apiClient.post('/api/users/import', formData);
  return data;
}

/** 流式导入用户（支持进度回调） */
/** 单条导入错误：行号 + 账号 + 原因码 + 人话 */
export interface ImportErrorItem {
  row: number;
  username?: string;
  code: string;
  message: string;
  /** 后端拼好的整句（第 N 行 账号 xxx：原因），前端可直接展示 */
  text?: string;
}

export interface ImportErrorCode {
  code: string;
  label: string;
  count: number;
}

export interface ImportProgressEvent {
  type: 'start' | 'progress' | 'done';
  total?: number;
  current?: number;
  imported?: number;
  error_count?: number;
  percent?: number;
  errors?: string[];
  /** 结构化错误明细（done 事件，最多回传前 100 条） */
  error_items?: ImportErrorItem[];
  /** 按原因码汇总，用于"8 行重复 / 3 行缺密码"这类总览 */
  error_codes?: ImportErrorCode[];
  /** 错误总数是否超过回传上限 */
  truncated?: boolean;
  error_preview_limit?: number;
  /** 整批回滚：本次一个账号都没写进去 */
  aborted?: boolean;
  warnings?: string[];
  message?: string;
}

export async function importUsersStream(
  file: File,
  onProgress: (event: ImportProgressEvent) => void,
): Promise<ImportProgressEvent> {
  const token = localStorage.getItem('smartkb_token');
  const formData = new FormData();
  formData.append('file', file);

  const response = await fetch('/api/users/import', {
    method: 'POST',
    headers: token ? { 'Authorization': `Bearer ${token}` } : {},
    body: formData,
  });

  if (!response.ok) {
    const errData = await response.json().catch(() => ({}));
    throw new Error(errData.detail || `导入失败 (${response.status})`);
  }

  const reader = response.body!.getReader();
  const decoder = new TextDecoder();
  let buffer = '';

  const readStream = async (): Promise<ImportProgressEvent> => {
    while (true) {
      const { done, value } = await reader.read();
      if (done) break;

      buffer += decoder.decode(value, { stream: true });
      const lines = buffer.split('\n');
      buffer = lines.pop() || '';

      for (const line of lines) {
        if (line.startsWith('data: ')) {
          try {
            const data = JSON.parse(line.slice(6)) as ImportProgressEvent;
            onProgress(data);
            if (data.type === 'done') {
              return data;
            }
          } catch { /* ignore parse errors */ }
        }
      }
    }
    throw new Error('导入中断：连接已关闭');
  };

  return readStream();
}

/** 导出用户为 CSV 文件（可按毕业归档届别导出） */
export async function exportUsersCsv(
  keyword?: string, opts: { status?: string; graduated_year?: string } = {},
): Promise<void> {
  const sp = new URLSearchParams();
  if (keyword) sp.set('keyword', keyword);
  if (opts.status) sp.set('status', opts.status);
  if (opts.graduated_year !== undefined) sp.set('graduated_year', opts.graduated_year);
  const params = sp.toString() ? `?${sp.toString()}` : '';
  // 先用默认 responseType 请求，成功再转 blob 下载
  const response = await apiClient.get(`/api/users/export${params}`, {
    responseType: 'arraybuffer',
  });
  const disp = response.headers['content-disposition'] || '';
  const match = disp.match(/filename\*?=(?:UTF-8'')?([^;\s]+)/i);
  const filename = match ? decodeURIComponent(match[1]) : 'users_export.csv';
  const blob = new Blob([response.data], { type: 'text/csv;charset=utf-8-sig' });
  downloadBlob(blob, filename);
}

// ── 批量升年级（V9.4：预检计划 / 执行 / 运行记录 / 按次回滚）──

/** 预检告警：blocking 必须处理，warn 需确认，info 仅说明 */
export interface PromotionWarning {
  level: 'blocking' | 'warn' | 'info';
  code: string;
  text: string;
}

/** 班级对位移（数据表随迁的单位） */
export interface PromotionMove {
  from_grade: string;
  from_grade_id: number;
  from_class: string;
  from_class_id: number | null;
  from_display: string;
  to_grade: string;
  to_grade_id: number;
  to_class: string;
  to_class_id: number | null;
  to_display: string;
  to_class_missing: boolean;
  to_class_will_create: boolean;
  students: number;
}

export interface SchoolYearState {
  data_school_year: number;
  data_school_year_label: string;
  expected_school_year: number;
  expected_school_year_label: string;
  target_school_year: number;
  target_school_year_label: string;
  graduation_year: string;
  lagging: boolean;
}

export async function getSchoolYearState(): Promise<SchoolYearState> {
  const { data } = await apiClient.get('/api/users/promote-grades/school-year');
  return data;
}

/** 只改「数据停在哪个学年」这个状态量，不搬学生；级标签会随之重算 */
export async function setSchoolYearState(schoolYear: number): Promise<{
  message: string; data_school_year: number; cohorts_synced: number;
}> {
  const { data } = await apiClient.post('/api/users/promote-grades/school-year', {
    school_year: schoolYear, confirm: true,
  });
  return data;
}

export interface PromotionRunBrief {
  id: number;
  operator_username: string;
  direction: 'up' | 'down';
  school_year: string;
  graduation_year: string;
  students_affected: number;
  archived_students: number;
  restored_students: number;
  classes_created: number;
  created_at: string;
  rolled_back_at?: string | null;
  rolled_back_by?: string | null;
}

export interface GradePromotionPreview {
  promotion_map: Record<string, string | null>;
  grade_details: Array<{
    grade: string;
    grade_id: number;
    count: number;
    classes: string[];
    next_grade: string | null;
    next_grade_id: number | null;
  }>;
  /** 仅在校生（已归档毕业生不再混入计数） */
  total_students: number;
  archived_students?: number;
  skipped?: string[];
  moves?: PromotionMove[];
  missing_classes?: PromotionMove[];
  classes_to_create?: Array<{ grade_id: number; grade: string; name: string; display_name: string; students: number }>;
  /** 系统数据实际停在哪个学年（起始年） */
  data_school_year?: number;
  /** 按今天应该在哪个学年 */
  expected_school_year?: number;
  /** 本次执行会把数据推进到的学年 */
  target_school_year?: number;
  target_school_year_label?: string;
  /** 预计随迁的数据行数（按表） */
  data_rows?: Record<string, number>;
  teacher_rows?: number;
  warnings?: PromotionWarning[];
  school_year?: string;
  school_year_label?: string;
  /** 本届毕业年份 = 学年结束年 */
  graduation_year?: string;
  last_run?: PromotionRunBrief | null;
  /** 升年级方向的拦下原因：数据已走到本次应有的学年 */
  already_run_this_year?: boolean;
  /** 降级方向的拦下原因：数据并未超前于应有学年，没有东西可撤 */
  demote_unneeded?: boolean;
  /** 与当前方向无关的两个事实：界面据此分别控制两个按钮 */
  up_blocked?: boolean;
  down_blocked?: boolean;
  /** 「强行继续」勾选框文案，与后端告警引用的同一串 */
  force_continue_hint?: string;
}

export interface PromotionConflict {
  table: string;
  grade?: string;
  cls?: string;
  count: number;
  text?: string;
}

export interface GradePromotionResult {
  success: boolean;
  direction: 'up' | 'down';
  dry_run?: boolean;
  run_id?: number | null;
  school_year?: string;
  graduation_year?: string;
  promoted: Record<string, number>;
  not_moved: Record<string, number>;
  updated_users: number;
  updated_scores: number;
  updated_rollcall: number;
  data_rows?: Record<string, number>;
  errors: string[];
  skipped?: string[];
  /** 毕业年级自动归档统计 */
  graduated?: Record<string, number>;
  /** 降级时恢复的毕业归档账号数 */
  restored?: number;
  /** 恢复口径：last_run=只恢复最近一批；legacy_all=旧数据退回全量 */
  restore_mode?: string;
  /** 同名班级匹配失败且未自动建班的人数（class_id 已置空待归班） */
  unmatched_class?: number;
  classes_created?: number;
  teacher_assignments_moved?: number;
  teacher_assignments_merged?: number;
  conflicts?: PromotionConflict[];
  warnings?: PromotionWarning[];
}

export interface PromotionOptions {
  sync_scores?: boolean;
  sync_rollcall?: boolean;
  sync_activities?: boolean;
  sync_teacher_scope?: boolean;
  match_class?: boolean;
  auto_create_classes?: boolean;
  allow_repeat_this_year?: boolean;
  dry_run?: boolean;
}

/** 升/降级预检（只读）：返回的就是后端将要做的 */
export async function previewPromoteGrades(direction: 'up' | 'down' = 'up'): Promise<GradePromotionPreview> {
  const { data } = await apiClient.get('/api/users/promote-grades/preview', { params: { direction } });
  return data;
}

/** 执行批量升年级 */
export async function executePromoteGrades(
  options: PromotionOptions & { confirm: boolean },
): Promise<GradePromotionResult> {
  const { data } = await apiClient.post('/api/users/promote-grades', options);
  return data;
}

/** 反向降级（升年级的逆操作） */
export async function reversePromoteGrades(
  options: PromotionOptions & { confirm: boolean },
): Promise<GradePromotionResult> {
  const { data } = await apiClient.post('/api/users/promote-grades/reverse', options);
  return data;
}

export interface PromotionRun extends PromotionRunBrief {
  options?: PromotionOptions;
  summary?: Record<string, any>;
}

/** 升/降级运行记录（审计 + 回滚入口） */
export async function listPromotionRuns(limit = 20): Promise<PromotionRun[]> {
  const { data } = await apiClient.get<{ runs: PromotionRun[] }>('/api/users/promote-grades/runs', {
    params: { limit },
  });
  return data.runs || [];
}

/** 按次回滚：只撤销这一次运行 */
export async function rollbackPromotionRun(runId: number): Promise<{
  success: boolean; run_id: number; users_restored: number;
  teacher_legacy_restored?: number; data_rows?: Record<string, number>;
  teacher_assignments_restored?: boolean; unplaceable_moves?: number;
  conflicts?: PromotionConflict[]; notes?: string[]; message: string;
}> {
  const { data } = await apiClient.post(`/api/users/promote-grades/${runId}/rollback`, { confirm: true });
  return data;
}


// ── 年级/班级维护 (仅管理员) ──────────────────────────────
export interface ClassMgmtRow {
  class_id: number
  grade_id: number
  grade_name: string
  grade_active: number
  class_name: string
  display_name: string
  /** V9.5 cohort：这一路孩子是几级，如 "2025级3班" */
  cohort_label?: string
  entry_year?: number
  students: number
  teachers: number
  deletable: boolean
}

export async function listClassMgmt(): Promise<ClassMgmtRow[]> {
  const { data } = await apiClient.get<{ classes: ClassMgmtRow[] }>('/api/users/class-mgmt/list')
  return data.classes || []
}

export async function deleteClassMgmt(classId: number): Promise<string> {
  const { data } = await apiClient.delete<{ message: string }>(`/api/users/class-mgmt/${classId}`)
  return data.message
}
