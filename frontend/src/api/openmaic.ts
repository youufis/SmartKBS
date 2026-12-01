/** 互动课堂 · OpenMAIC 云引擎 API（后端命名空间 /api/openmaic，默认关闭） */
import apiClient from './client';

export interface OpenmaicClassroom {
  id: string;
  job_id?: string;
  run_id?: string;
  stage_id?: string;
  requirement: string;
  status: 'queued' | 'running' | 'succeeded' | 'failed';
  step?: string;
  scenes_done?: number;
  scenes_total?: number;
  result_url?: string;
  warning?: string;
  error?: string;
  retryable?: number;
  archive_state?: string;
  owner_user?: string;
  owner_name?: string;
  course_node_id?: number | null;
  view_count?: number;
  viewer_count?: number;
  cloud_view_count?: number;
  title?: string;
  published?: number;
  share_desc?: string;
  share_state?: 'none' | 'registered' | 'shared';
  last_error?: string;
  queue_position?: number;
  material_count?: number;
  created_at?: number;
  updated_at?: number;
  finished_at?: number;
}

export interface OpenmaicMaterialFormat {
  id: string;
  mime: string;
  extensions: string[];
}

/** 云端素材能力（附件生成课堂用）：格式白名单 + 体积/数量上限 */
export interface OpenmaicMaterialCaps {
  status?: string;
  maxCount: number;
  maxTotalBytes: number;
  maxDocumentBytes: number;
  maxMediaBytes: number;
  accept: string;
  formats: OpenmaicMaterialFormat[];
}

export interface OpenmaicMaterial {
  material_id: string;
  name: string;
  bytes: number;
  mime: string;
  media_kind: string;
  /** extracting | ready | failed | unknown */
  extraction: string;
  page_count?: number;
  text_chars?: number;
  image_count?: number;
}

export interface OpenmaicCloudStage {
  stage_id: string;
  name: string;
  scene_count: number;
  view_count: number;
  created_at: number;
  updated_at: number;
  is_owner: boolean;
  imported: boolean;
  row_id: string;
  owner_name: string;
  source_url: string;
}

export interface OpenmaicAssistResult {
  status: string;
  requirement: string;
  chars: number;
  mode: string;
}

export interface OpenmaicStatus {
  enabled: boolean;
  configured: boolean;
  reachable: boolean | null;
  probe_error?: { kind: string; message: string } | null;
  today_used: number;
  today_limit: number;
  queued: number;
  running: number;
  polling: boolean;
  caps?: Record<string, boolean> | null;
  cloud_stages?: number | null;
  material_formats?: string[];
}

export const openmaicApi = {
  getStatus: (refresh = false) =>
    apiClient.get<OpenmaicStatus>('/api/openmaic/status', { params: { refresh } }).then(r => r.data),

  testConnection: (api_key?: string) =>
    apiClient.post<{ ok: boolean; kind: string; message: string; trimmed_hint?: string | null }>(
      '/api/openmaic/test', { api_key: api_key || '' }).then(r => r.data),

  list: (page = 1, pageSize = 10, status = '') =>
    apiClient.get<{ classrooms: OpenmaicClassroom[]; total: number; page: number;
                    page_size: number; summary: OpenmaicStatus }>(
      '/api/openmaic/classrooms', { params: { page, page_size: pageSize, status } }).then(r => r.data),

  reconcile: () =>
    apiClient.post<{ status: string; checked: number; updated: number }>(
      '/api/openmaic/reconcile').then(r => r.data),

  create: (requirement: string, course_node_id?: number | null, material_ids?: string[]) =>
    apiClient.post<{ status: string; classroom: OpenmaicClassroom }>(
      '/api/openmaic/classrooms', { requirement, course_node_id, material_ids }).then(r => r.data.classroom),

  /** 附件生成课堂：先问云端支持哪些格式/上限，再据此校验与 accept */
  materialCaps: () =>
    apiClient.get<OpenmaicMaterialCaps>('/api/openmaic/materials/capabilities').then(r => r.data),

  uploadMaterial: (file: File, onProgress?: (p: number) => void) => {
    const fd = new FormData();
    fd.append('file', file, file.name);
    return apiClient.post<OpenmaicMaterial>('/api/openmaic/materials', fd, {
      timeout: 300000,
      onUploadProgress: (e) => { if (e.total) onProgress?.(Math.round((e.loaded / e.total) * 100)) },
    }).then(r => r.data);
  },

  materialStatus: (materialId: string) =>
    apiClient.get<OpenmaicMaterial>(`/api/openmaic/materials/${materialId}`).then(r => r.data),

  deleteMaterial: (materialId: string) =>
    apiClient.delete(`/api/openmaic/materials/${materialId}`).then(r => r.data),

  /** 云端已有课程列表（导入选择器）：含 workspace 里直接做的课 */
  cloudStages: () =>
    apiClient.get<{ status: string; total: number; imported: number; stages: OpenmaicCloudStage[] }>(
      '/api/openmaic/stages').then(r => r.data),

  /** 导入一门云端现成的课程：本地登记 + 回收正文，不消耗生成额度 */
  importStage: (stageId: string) =>
    apiClient.post<{ status: string; classroom: OpenmaicClassroom; message: string }>(
      '/api/openmaic/import', { stage_id: stageId }).then(r => r.data),

  /** AI 辅助写需求（走系统配置的本地大模型，不占 OpenMAIC 额度） */
  assist: (payload: { mode: 'draft' | 'polish'; idea: string; template?: string; with_kb?: boolean }) =>
    apiClient.post<OpenmaicAssistResult>('/api/openmaic/assist', payload, { timeout: 180000 }).then(r => r.data),

  retry: (id: string) =>
    apiClient.post<{ status: string; classroom: OpenmaicClassroom }>(
      `/api/openmaic/classrooms/${id}/retry`).then(r => r.data.classroom),

  publish: (id: string) =>
    apiClient.post<{ status: string; publish: { resource_id: number; share_desc: string; file_path: string }; classroom: OpenmaicClassroom }>(
      `/api/openmaic/classrooms/${id}/publish`, {}).then(r => r.data),

  unpublish: (id: string) =>
    apiClient.delete<{ status: string; classroom?: OpenmaicClassroom }>(`/api/openmaic/classrooms/${id}/publish`).then(r => r.data),

  remove: (id: string, purgeCloud = false) =>
    apiClient.delete<{ status: string; cloud?: string }>(`/api/openmaic/classrooms/${id}`,
      { params: { purge_cloud: purgeCloud } }),

  archive: (id: string) =>
    apiClient.get<{ index?: any; stage?: any; manifest?: any; scenes?: any }>(
      `/api/openmaic/classrooms/${id}/archive`).then(r => r.data),

  runArchive: (id: string) =>
    apiClient.post<{ status: string }>(`/api/openmaic/classrooms/${id}/archive`).then(r => r.data),

  /** 进度流：fetch + Bearer（与 chat.ts 同款）；返回取消函数 */
  subscribe: (id: string, onEvent: (row: OpenmaicClassroom) => void): (() => void) => {
    const token = localStorage.getItem('smartkb_token');
    const ac = new AbortController();
    (async () => {
      try {
        const resp = await fetch(`/api/openmaic/classrooms/${id}/events`, {
          headers: token ? { Authorization: `Bearer ${token}` } : {},
          signal: ac.signal,
        });
        if (!resp.ok || !resp.body) return;
        const reader = resp.body.getReader();
        const decoder = new TextDecoder();
        let buf = '';
        while (true) {
          const { done, value } = await reader.read();
          if (done) break;
          buf += decoder.decode(value, { stream: true });
          const parts = buf.split('\n\n');
          buf = parts.pop() || '';
          for (const p of parts) {
            for (const line of p.split('\n')) {
              if (!line.startsWith('data: ')) continue;
              try { onEvent(JSON.parse(line.slice(6)) as OpenmaicClassroom); } catch { /* 忽略坏帧 */ }
            }
          }
        }
      } catch { /* 断开由上层轮询兜底 */ }
    })();
    return () => ac.abort();
  },
};
