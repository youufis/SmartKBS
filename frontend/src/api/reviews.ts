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
