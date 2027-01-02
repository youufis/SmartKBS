/** 教学助手（教师/管理员）模板与偏好 API（P2 · T5） */
import apiClient from './client';

export interface AssistantTemplate {
  id?: number;
  title: string;
  body: string;
  sort_order?: number;
}

export interface AssistantPrefs {
  stage: string;
  subject: string;
  default_duration: number;
  default_total: number;
}

export async function getAssistantPrefs(): Promise<{ templates: AssistantTemplate[]; prefs: AssistantPrefs }> {
  const { data } = await apiClient.get('/api/assistant/prefs');
  return data;
}

export async function putAssistantTemplates(templates: { title: string; body: string }[]): Promise<{ templates: AssistantTemplate[] }> {
  const { data } = await apiClient.put('/api/assistant/templates', { templates });
  return data;
}

export async function putAssistantPrefs(patch: Partial<AssistantPrefs>): Promise<{ prefs: AssistantPrefs }> {
  const { data } = await apiClient.put('/api/assistant/prefs', patch);
  return data;
}

/** AI 帮写模板：一句话需求 → { title, body }（含 {{占位符}}，可改后保存） */
export async function suggestAssistantTemplate(idea: string): Promise<{ title: string; body: string }> {
  const { data } = await apiClient.post('/api/assistant/templates/suggest', { idea });
  return data;
}

/** 模板占位符推荐值（平台数据，不调模型）：{占位符: [候选…]} */
export async function suggestTemplateFill(body: string): Promise<{ suggestions: Record<string, string[]> }> {
  const { data } = await apiClient.post('/api/assistant/templates/fill-suggest', { body });
  return data;
}
