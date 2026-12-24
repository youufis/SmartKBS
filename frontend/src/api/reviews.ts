/** 试卷评讲 API */
import apiClient from './client';

export type ReviewSourceType = 'exam' | 'practice' | 'quiz';

export interface ReviewOptions {
  classes: string[];
  grades: { grade_id: number; grade: string; classes: string[] }[];
  default_class: string;
  quick_count: number;
  full_count: number;
  existing_id: number | null;
  existing_status: string;
  existing_mode?: string;
  graded_count?: number;
  submitted_count?: number;
  pending_count?: number;
  expected_count?: number;
  participation_rate?: number | null;
  has_graded?: boolean;
  sample_low?: boolean;
}

export async function getReviewOptions(sourceType: ReviewSourceType, sourceId: number, classScope = ''): Promise<ReviewOptions> {
  const { data } = await apiClient.get('/api/reviews/options', {
    params: { source_type: sourceType, source_id: sourceId, class_scope: classScope || undefined },
  });
  return data;
}

export async function ensureReview(req: {
  source_type: ReviewSourceType;
  source_id: number;
  class_scope?: string;
  mode?: 'quick' | 'full';
}): Promise<any> {
  const { data } = await apiClient.post('/api/reviews', req);
  return data;
}

export async function getReview(reviewId: number): Promise<any> {
  const { data } = await apiClient.get(`/api/reviews/${reviewId}`);
  return data;
}

export async function updateReview(reviewId: number, patch: any): Promise<any> {
  const { data } = await apiClient.put(`/api/reviews/${reviewId}`, patch);
  return data;
}

export async function reselectReview(reviewId: number, mode: 'quick' | 'full', count?: number): Promise<any> {
  const { data } = await apiClient.post(`/api/reviews/${reviewId}/reselect`, { mode, count });
  return data;
}

export async function generateReviewAi(reviewId: number, questionKey = '', force = false): Promise<{
  task_id: string;
  message: string;
}> {
  const { data } = await apiClient.post(`/api/reviews/${reviewId}/ai`, {
    question_key: questionKey,
    force,
  });
  return data;
}

export async function getVariantCandidates(reviewId: number, questionKey: string, limit = 5): Promise<any[]> {
  const { data } = await apiClient.get(`/api/reviews/${reviewId}/variant-candidates`, {
    params: { question_key: questionKey, limit },
  });
  return data.questions || [];
}

export async function refreshReviewStats(reviewId: number): Promise<any> {
  const { data } = await apiClient.post(`/api/reviews/${reviewId}/refresh-stats`);
  return data;
}

export interface ReviewTeacherFacet {
  username: string;
  name: string;
}

export interface ReviewListFacets {
  subjects: string[];
  grades: string[];
  classes: string[];
  teachers: ReviewTeacherFacet[];
}

export interface ReviewListItem {
  id: number;
  source_type: ReviewSourceType;
  source_id: number;
  source_label?: string;
  class_scope?: string;
  title: string;
  subject?: string;
  grade?: string;
  teacher_username?: string;
  teacher_name?: string;
  status: string;
  mode: string;
  created_at?: string;
  started_at?: string;
  finished_at?: string;
  updated_at?: string;
  included_count?: number;
  taught_count?: number;
}

export interface ReviewListParams {
  source_type?: ReviewSourceType | '';
  source_id?: number;
  limit?: number;
  /** 传 page 走服务端分页（page_size 默认 12，上限 48）；不传兼容旧的 limit 用法 */
  page?: number;
  page_size?: number;
  q?: string;
  /** 状态筛选，多选逗号分隔：draft,ready / live / done */
  status?: string;
  subject?: string;
  grade?: string;
  /** "__none__" 表示 class_scope 为空的那批（「全部班级」） */
  class_scope?: string;
  teacher?: string;
  date_from?: string;
  date_to?: string;
  sort?: string;
}

export interface ReviewListResult {
  reviews: ReviewListItem[];
  total: number;
  page: number;
  page_size: number;
  facets: ReviewListFacets;
}

const EMPTY_FACETS: ReviewListFacets = { subjects: [], grades: [], classes: [], teachers: [] };

export async function listReviews(params?: ReviewListParams): Promise<ReviewListResult> {
  const { data } = await apiClient.get('/api/reviews', {
    params: {
      source_type: params?.source_type || undefined,
      source_id: params?.source_id || undefined,
      limit: params?.page ? undefined : (params?.limit || undefined),
      page: params?.page,
      page_size: params?.page ? (params?.page_size || 12) : undefined,
      q: params?.q || undefined,
      status: params?.status || undefined,
      subject: params?.subject || undefined,
      grade: params?.grade || undefined,
      class_scope: params?.class_scope || undefined,
      teacher: params?.teacher || undefined,
      date_from: params?.date_from || undefined,
      date_to: params?.date_to || undefined,
      sort: params?.sort || undefined,
    },
  });
  return {
    reviews: data.reviews || [],
    total: Number(data.total ?? (data.reviews || []).length),
    page: Number(data.page ?? 1),
    page_size: Number(data.page_size ?? params?.page_size ?? 12),
    facets: data.facets || EMPTY_FACETS,
  };
}

/** 删除一条评讲（创建者或管理员） */
export async function deleteReview(reviewId: number): Promise<{ message: string }> {
  const { data } = await apiClient.delete(`/api/reviews/${reviewId}`);
  return data;
}

export interface ReviewBatchDeleteResult {
  deleted: number;
  deleted_ids: number[];
  skipped: { id: number; reason: string }[];
}

/** 批量删除评讲：逐条校验归属，无权/不存在的进 skipped（部分成功不报错） */
export async function batchDeleteReviews(ids: number[]): Promise<ReviewBatchDeleteResult> {
  const { data } = await apiClient.post('/api/reviews/batch-delete', { ids });
  return data;
}
