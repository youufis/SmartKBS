/** 对话 API（SSE 流式） */
import apiClient from './client';
import type { KbReference } from '../types';

export interface UsageInfo {
  enabled: boolean;
  used: number;
  max: number;
  remaining: number;
  multimodal_enabled?: boolean;
  model_name?: string;
  /** 云端知识库链路是否就绪（KB_ENABLED + 专属域名 + 检索服务 ID 配套） */
  kb_ready?: boolean;
  kb_reason?: string;
  /** 全局聊天模式（服务端裁决）：llm=大模型 kb=云端知识库 kb_local=本地文库 */
  chat_mode?: 'llm' | 'kb' | 'kb_local';
  /** 直连大模型时实际应答的引擎：cloud=百炼，local=Ollama，hybrid=本地优先（故障回落云端） */
  engine?: 'cloud' | 'local' | 'hybrid';
  /** AI 联网问答总闸（默认开启）：新前端不显示用户开关，保留给旧客户端/诊断 */
  web_search_enabled?: boolean;
  /** 单次对话最多附件数（系统配置 CHAT_MAX_ATTACHMENTS） */
  max_attachments?: number;
}

/** 获取当前用户的每日用量 */
export async function getUsage(): Promise<UsageInfo> {
  const { data } = await apiClient.get('/api/chat/usage');
  return data;
}

/** API Key 配置状态 */
export interface ApiKeyStatus {
  status: 'env' | 'config' | 'missing';
  source: string;
  hint: string;
  configured: boolean;
}

/** 检查 API Key 是否已配置 */
export async function checkApiKeyStatus(): Promise<ApiKeyStatus> {
  const { data } = await apiClient.get('/api/config/apikey-status');
  return data;
}

/** 获取多模态模型启用状态 */
export async function getMultimodalStatus(): Promise<{ multimodal_enabled: boolean }> {
  const { data } = await apiClient.get('/api/config/multimodal-status');
  return data;
}

export interface ChatParams {
  prompt: string;
  file_paths?: string[];
  session_id?: string | null;
  context_enhance?: boolean;
  /** 已废弃：旧客户端兼容；true=强制联网，false/缺省=按提示词自动判定 */
  web_search?: boolean;
  // V6.9：use_agent / rag_enabled 已废弃——聊天链路由系统配置全局裁决，服务端忽略客户端值
}

/**
 * SSE 流式对话
 * 使用 fetch 原生 API，因为 axios 对流式支持不够好
 */
export async function chatStream(
  params: ChatParams,
  onDelta: (text: string) => void,
  onDone: (sessionId: string) => void,
  onError: (error: string) => void,
  signal?: AbortSignal,
  onReferences?: (items: KbReference[]) => void,
  onWebSearch?: (status: string, reason: string, count?: number) => void
): Promise<void> {
  const token = localStorage.getItem('smartkb_token');

  try {
    const response = await fetch('/api/chat/stream', {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
        ...(token ? { Authorization: `Bearer ${token}` } : {}),
      },
      body: JSON.stringify(params),
      signal,
    });

    if (!response.ok) {
      const err = await response.json().catch(() => ({ detail: '请求失败' }));
      onError(err.detail || '请求失败');
      return;
    }

    const reader = response.body?.getReader();
    if (!reader) {
      onError('无法读取响应流');
      return;
    }

    const decoder = new TextDecoder();
    let buffer = '';

    while (true) {
      const { done, value } = await reader.read();
      if (done) break;

      buffer += decoder.decode(value, { stream: true });
      const lines = buffer.split('\n');
      buffer = lines.pop() || ''; // 保留未完成的行

      for (const line of lines) {
        if (line.startsWith('data: ')) {
          try {
            const data = JSON.parse(line.slice(6));
            switch (data.type) {
              case 'delta':
                onDelta(data.content || '');
                break;
              case 'done':
                onDone(data.session_id || '');
                break;
              case 'error':
                onError(data.content || '未知错误');
                break;
              case 'references':
                onReferences?.(data.items || []);
                break;
              case 'web_search':
                onWebSearch?.(data.status || '', data.reason || '', data.count);
                break;
            }
          } catch {
            // 忽略解析错误
          }
        }
      }
    }
  } catch (err: any) {
    if (err.name === 'AbortError') {
      onDone('');
    } else {
      onError(err.message || '网络连接错误');
    }
  }
}

export async function newTopic(): Promise<void> {
  await apiClient.post('/api/chat/new-topic');
}
