/** 研学伙伴 · DeepTutor 引擎 API（后端命名空间 /api/deeptutor，默认关闭） */
import apiClient from './client'

export interface DtRun {
  id: string
  assignment_id?: string
  kind: 'research' | 'visualize'
  topic: string
  depth?: string
  status: 'queued' | 'running' | 'done' | 'failed' | 'cancelled'
  stage?: string
  outline_count?: number
  result_len?: number
  error?: string
  owner_user?: string
  owner_name?: string
  created_at?: number
  started_at?: number
  finished_at?: number
  result?: string
}

export interface DtAssignment {
  id: string
  topic: string
  brief?: string
  depth?: string
  target_grades?: string
  target_classes?: string
  status?: string
  target_scope?: string
  scope_desc?: string
  owner_name?: string
  created_at?: number
  run_total?: number
  run_done?: number
  run_running?: number
  run_failed?: number
  my_run?: DtRun | null
  done?: boolean
}

export interface DtStatus {
  enabled: boolean
  for_teacher: boolean
  for_student: boolean
  ready: boolean
  binary: string
  home: string
  queued: number
  running: number
  concurrent: number
  timeout_min: number
  worker: boolean
  reachable?: boolean | null
  version?: string
  probe_error?: { kind: string; message: string } | null
}

export const dtApi = {
  getStatus: (refresh = false) =>
    apiClient.get<DtStatus>('/api/deeptutor/status', { params: { refresh } }).then(r => r.data),
  testEngine: () =>
    apiClient.post<{ ok: boolean; kind: string; message: string }>('/api/deeptutor/test', {}).then(r => r.data),
  createRun: (kind: string, topic: string, depth: string) =>
    apiClient.post<{ run: DtRun }>('/api/deeptutor/runs', { kind, topic, depth }).then(r => r.data.run),
  listRuns: (page = 1, pageSize = 10, status = '') =>
    apiClient.get<{ runs: DtRun[]; total: number; page: number; page_size: number; summary: DtStatus }>(
      '/api/deeptutor/runs', { params: { page, page_size: pageSize, status } }).then(r => r.data),
  getRun: (id: string) =>
    apiClient.get<DtRun & { result?: string }>(`/api/deeptutor/runs/${id}`).then(r => r.data),
  cancelRun: (id: string) => apiClient.post(`/api/deeptutor/runs/${id}/cancel`),
  deleteRun: (id: string) => apiClient.delete(`/api/deeptutor/runs/${id}`),
  assistDraft: (idea: string, grade?: string) =>
    apiClient.post<{ status: string; topic: string; brief: string }>('/api/deeptutor/assist-draft', { idea, grade }).then(r => r.data),

  createAssignment: (body: { topic: string; brief?: string; depth: string; target_scope: string; target_grade: string; target_class: string; target_users: string }) =>
    apiClient.post<{ assignment: DtAssignment }>('/api/deeptutor/assignments', body).then(r => r.data.assignment),
  listAssignments: (page = 1, pageSize = 10) =>
    apiClient.get<{ assignments: DtAssignment[]; total: number }>('/api/deeptutor/assignments',
      { params: { page, page_size: pageSize } }).then(r => r.data),
  closeAssignment: (id: string) => apiClient.post(`/api/deeptutor/assignments/${id}/close`),
  assignmentRuns: (id: string) =>
    apiClient.get<{ runs: DtRun[] }>(`/api/deeptutor/assignments/${id}/runs`).then(r => r.data.runs),
  studentAssignments: () =>
    apiClient.get<{ assignments: DtAssignment[]; open: boolean }>('/api/deeptutor/student/assignments').then(r => r.data),
  studentStart: (assignment_id: string) =>
    apiClient.post<{ run: DtRun; reused?: boolean }>('/api/deeptutor/student/runs', { assignment_id }).then(r => r.data),
}
