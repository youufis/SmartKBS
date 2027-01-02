/** 学伴状态管理 (Zustand) */
import { create } from 'zustand';
import i18n from '../i18n';
import apiClient from '../api/client';
import type { CompanionConfig, CompanionGoal, CompanionProfile, PushMessage } from '../api/companion';
import * as companionApi from '../api/companion';
import * as historyApi from '../api/history';
import { fileUploadCache } from './chatStore';
import { promoteChatAssets } from '../api/files';
import { buildAttachmentsComment } from '../utils/chatAttachments';
import type { ChatAttachment, KbReference } from '../types';

interface UploadBatch {
  uploaded: { path: string; name: string }[];
  failed: { name: string; detail: string }[];
}

async function uploadFiles(filePaths: string[]): Promise<UploadBatch> {
  const uploaded: { path: string; name: string }[] = [];
  const failed: { name: string; detail: string }[] = [];
  for (const fp of filePaths) {
    const fileObj = fileUploadCache.get(fp);
    const name = fileObj?.name || fp;
    if (!fileObj) {
      failed.push({ name, detail: i18n.t('chat:companionAttachmentExpired') });
      continue;
    }
    try {
      const formData = new FormData();
      formData.append('file', fileObj, fileObj.name);
      const { data } = await apiClient.post('/api/files/upload-temp', formData, {
        headers: { 'Content-Type': 'multipart/form-data' },
      });
      if (data.path) uploaded.push({ path: data.path, name });
      else failed.push({ name, detail: i18n.t('chat:companionUploadNoPath') });
    } catch (e: any) {
      failed.push({ name, detail: e?.response?.data?.detail || e?.message || i18n.t('chat:uploadFailed') });
    }
  }
  return { uploaded, failed };
}

export interface TeacherDashboardData {
  exam_stats?: { total: number; draft: number; published: number; ended: number }
  total_submissions?: number
  total_students?: number
  total_teachers?: number
  rollcall_this_week?: number
  today_chat_count?: number
  teacher_quiz_count?: number
  teacher_poll_count?: number
  teacher_question_count?: number
  practice_published?: number
  teacher_grade?: string
  teacher_classes?: string
}

interface CompanionStore {
  // 配置
  config: CompanionConfig | null;
  configLoading: boolean;

  // 画像（学生）
  profile: CompanionProfile['profile'] | null;
  profileLoading: boolean;

  // 教学数据（教师/管理员）
  teacherData: TeacherDashboardData | null;
  teacherDataLoading: boolean;

  // 推送
  pushes: PushMessage[];
  unreadCount: number;
  pushLoading: boolean;

  // 对话
  companionMessages: { role: 'user' | 'assistant'; content: string; attachments?: ChatAttachment[]; references?: KbReference[] }[];
  isStreaming: boolean;
  /** P2 · S3：教师助教联网搜索中（web_search 帧） */
  webSearching: boolean;
  /** P2 · 学伴目标闭环 */
  goals: CompanionGoal[];
  goalsLoading: boolean;
  loadGoals: () => Promise<void>;
  currentText: string;
  /** 直连记忆会话号：与智答模式共用 chat_memory，done 帧带回、下一轮凭它续上下文 */
  sessionId: string | null;

  // 操作
  loadConfig: () => Promise<void>;
  updateConfig: (cfg: Partial<CompanionConfig>) => Promise<void>;
  loadProfile: () => Promise<void>;
  refreshProfile: () => Promise<void>;
  loadPushes: () => Promise<void>;
  markPushRead: (pushId: number) => Promise<void>;
  markAllPushesRead: () => Promise<void>;
  loadTeacherData: () => Promise<void>;

  // 对话
  sendMessage: (prompt: string, file_paths?: string[], context_enhance?: boolean) => Promise<void>;
  stopStreaming: () => void;
  regenerate: () => Promise<void>;
  clearMessages: () => void;

  // 初始化
  checkMorningPush: () => Promise<void>;
}

let abortController: AbortController | null = null;

// ── 学伴对话自动保存到历史文件 ──
let _companionLastSavedCount = 0
let _companionSaveFilename: string | null = null
let _companionLoadingHistory = false  // 加载历史标记，阻止自动保存干扰

function _generateCompanionFilename(): string {
  const now = new Date()
  const ts = `${now.getFullYear()}${String(now.getMonth()+1).padStart(2,'0')}${String(now.getDate()).padStart(2,'0')}_${String(now.getHours()).padStart(2,'0')}${String(now.getMinutes()).padStart(2,'0')}${String(now.getSeconds()).padStart(2,'0')}`
  // 教师/管理员的「教学助手」用 assistant_ 前缀，历史列表里能和学生的「学伴」区分开。
  // 从 localStorage 读角色，避免 authStore ↔ companionStore 的循环 import。
  let role = ''
  try {
    role = JSON.parse(localStorage.getItem('smartkb_user') || '{}')?.role || ''
  } catch { /* 读不到就按学伴处理 */ }
  const prefix = role === 'teacher' || role === 'admin' ? 'assistant' : 'companion'
  return `${prefix}_${ts}.md`
}

/** 加载学伴历史对话（不触发自动保存） */
export function loadCompanionHistory(msgs: { role: 'user' | 'assistant'; content: string; attachments?: ChatAttachment[] }[]) {
  _companionLoadingHistory = true
  _companionSaveFilename = null
  _companionLastSavedCount = msgs.length
  useCompanionStore.setState({ companionMessages: msgs, currentText: '', sessionId: null })
  _companionLoadingHistory = false
}

export const useCompanionStore = create<CompanionStore>()((set, get) => ({
  config: null,
  configLoading: false,
  profile: null,
  profileLoading: false,
  teacherData: null,
  teacherDataLoading: false,
  pushes: [],
  unreadCount: 0,
  pushLoading: false,
  companionMessages: [],
  isStreaming: false,
  webSearching: false,
  goals: [],
  goalsLoading: false,
  currentText: '',
  sessionId: null,

  loadConfig: async () => {
    set({ configLoading: true });
    try {
      const config = await companionApi.getConfig();
      set({ config, configLoading: false });
    } catch {
      set({ configLoading: false });
    }
  },

  updateConfig: async (cfg) => {
    try {
      const result = await companionApi.updateConfig(cfg);
      set({ config: result.config });
    } catch (e: any) {
      console.error('更新学伴配置失败:', e);
      throw e;
    }
  },

  loadProfile: async () => {
    set({ profileLoading: true });
    try {
      const data = await companionApi.getProfile();
      set({ profile: data.profile, config: data.config, profileLoading: false });
    } catch {
      set({ profileLoading: false });
    }
  },

  refreshProfile: async () => {
    try {
      const result = await companionApi.refreshProfile();
      set({ profile: result.profile });
    } catch (e) {
      console.error('刷新画像失败:', e);
    }
  },

  loadPushes: async () => {
    set({ pushLoading: true });
    try {
      const [pushData, countData] = await Promise.all([
        companionApi.getPushes(),
        companionApi.getUnreadPushCount(),
      ]);
      set({ pushes: pushData.pushes, unreadCount: countData.count, pushLoading: false });
    } catch {
      set({ pushLoading: false });
    }
  },

  markPushRead: async (pushId) => {
    try {
      await companionApi.markPushRead(pushId);
      const { pushes, unreadCount } = get();
      set({
        pushes: pushes.filter((p) => p.id !== pushId),
        unreadCount: Math.max(0, unreadCount - 1),
      });
    } catch (e) {
      console.error('标记已读失败:', e);
    }
  },

  markAllPushesRead: async () => {
    try {
      await companionApi.markAllPushesRead();
      set({ pushes: [], unreadCount: 0 });
    } catch (e) {
      console.error('标记全部已读失败:', e);
    }
  },

  loadGoals: async () => {
    set({ goalsLoading: true });
    try {
      const data = await companionApi.getGoals();
      set({ goals: data.goals || [], goalsLoading: false });
    } catch {
      set({ goalsLoading: false });
    }
  },

  loadTeacherData: async () => {
    set({ teacherDataLoading: true });
    try {
      const { data } = await apiClient.get('/api/dashboard/summary');
      set({
        teacherData: {
          exam_stats: data.exam_stats,
          total_submissions: data.total_submissions,
          total_students: data.total_students,
          total_teachers: data.total_teachers,
          rollcall_this_week: data.rollcall_this_week,
          today_chat_count: data.today_chat_count,
          teacher_quiz_count: data.teacher_quiz_count,
          teacher_poll_count: data.teacher_poll_count,
          teacher_question_count: data.teacher_question_count,
          practice_published: data.practice_published,
          teacher_grade: data.teacher_grade,
          teacher_classes: data.teacher_classes,
        },
        teacherDataLoading: false,
      });
    } catch {
      set({ teacherDataLoading: false });
    }
  },

  sendMessage: async (prompt, file_paths, context_enhance) => {
    const { companionMessages, sessionId } = get();
    if (!prompt.trim() && (!file_paths || file_paths.length === 0)) return;

    // 上传到暂存区后立即入档（与智答模式同一套逻辑）
    let serverFilePaths: string[] = [];
    let attachments: ChatAttachment[] = [];
    if (file_paths && file_paths.length > 0) {
      const { uploaded, failed } = await uploadFiles(file_paths);
      if (failed.length) {
        const detail = failed.map((f) => `${f.name}: ${f.detail}`).join('；');
        set({
          companionMessages: [
            ...companionMessages,
            { role: 'user' as const, content: prompt },
            { role: 'assistant' as const, content: i18n.t('chat:companionAttachmentUploadFailed', { detail }) },
          ],
          isStreaming: false,
          currentText: '',
          sessionId,
        });
        abortController = null;
        return;
      }
      if (uploaded.length) {
        try {
          const promoted = await promoteChatAssets(uploaded.map((u) => ({ path: u.path, name: u.name })));
          const ok = promoted.filter((p) => p.f && p.path);
          attachments = ok.map((p) => ({ name: p.name, f: p.f, kind: p.kind || 'file', size: p.size }));
          serverFilePaths = ok.length ? ok.map((p) => p.path as string) : uploaded.map((u) => u.path);
        } catch (e) {
          console.error('附件入档失败', e);
          serverFilePaths = uploaded.map((u) => u.path);
        }
      }
    }

    const userMsg = { role: 'user' as const, content: prompt, attachments: attachments.length ? attachments : undefined };
    const aiMsg = { role: 'assistant' as const, content: '' };

    set({
      companionMessages: [...companionMessages, userMsg, aiMsg],
      isStreaming: true,
      webSearching: false,
      currentText: '',
    });

    abortController = new AbortController();

    // 后端 SSE 的 delta 帧只携带新增片段（与智答模式同一协议），前端负责累加并 ~60ms 节流落屏
    let acc = '';
    let lastFlush = 0;
    let flushTimer: ReturnType<typeof setTimeout> | null = null;
    const flush = () => {
      if (flushTimer) { clearTimeout(flushTimer); flushTimer = null; }
      lastFlush = Date.now();
      const msgs = get().companionMessages;
      const last = msgs[msgs.length - 1];
      if (last && last.role === 'assistant') {
        last.content = acc;
        set({ companionMessages: [...msgs], currentText: acc });
      }
    };
    const scheduleFlush = () => {
      if (flushTimer) return;
      const wait = Math.max(0, 60 - (Date.now() - lastFlush));
      flushTimer = setTimeout(() => { flushTimer = null; flush(); }, wait);
    };

    await companionApi.companionChat(
      prompt,
      (inc: string) => {
        acc += inc;
        scheduleFlush();
      },
      (newSessionId: string) => {
        flush();
        // 后端 done 帧带回直连记忆会话号（d_ 前缀），下一轮凭它续上多轮上下文
        set({ isStreaming: false, webSearching: false, currentText: '', ...(newSessionId ? { sessionId: newSessionId } : {}) });
        abortController = null;
      },
      (error) => {
        if (flushTimer) { clearTimeout(flushTimer); flushTimer = null; }
        const msgs = get().companionMessages;
        const last = msgs[msgs.length - 1];
        if (last && last.role === 'assistant') {
          last.content = error ? `❌ ${error}` : i18n.t('chat:companionChatFailed');
          set({ companionMessages: [...msgs], isStreaming: false, webSearching: false, currentText: '' });
        }
        abortController = null;
      },
      abortController.signal,
      serverFilePaths,
      context_enhance,
      sessionId,
      (items: KbReference[]) => {
        // 知识库引用帧先于正文到达：挂到本轮助手气泡，教师端 showRefs 可见
        const msgs = get().companionMessages;
        const last = msgs[msgs.length - 1];
        if (last && last.role === 'assistant') {
          last.references = items;
          set({ companionMessages: [...msgs] });
        }
      },
      (status: string) => {
        // P2 · S3：教师助教联网搜索中/完成（web_search 帧）
        set({ webSearching: status === 'searching' });
      },
    );
  },

  stopStreaming: () => {
    if (abortController) {
      abortController.abort();
      abortController = null;
    }
    set({ isStreaming: false, webSearching: false, currentText: '' });
  },

  regenerate: async () => {
    const { companionMessages, isStreaming } = get();
    if (isStreaming) return;
    let ui = -1;
    for (let i = companionMessages.length - 1; i >= 0; i--) {
      if (companionMessages[i].role === 'user') { ui = i; break; }
    }
    if (ui < 0) return;
    const prompt = companionMessages[ui].content;
    if (!prompt.trim()) return;
    // 截掉该用户消息及其后的回答，重新发问（会话号不变，上下文延续）
    set({ companionMessages: companionMessages.slice(0, ui) });
    await get().sendMessage(prompt);
  },

  clearMessages: () => {
    _companionLoadingHistory = false
    _companionLastSavedCount = 0
    _companionSaveFilename = null
    set({ companionMessages: [], currentText: '', sessionId: null });
  },

  checkMorningPush: async () => {
    try {
      await companionApi.checkMorningPush();
    } catch {
      // 静默失败
    }
  },
}));

// ── 自动保存学伴对话到历史文件（与智答模式共用同一套历史系统）──
useCompanionStore.subscribe((state) => {
  // 加载历史记录时不触发自动保存
  if (_companionLoadingHistory) return
  if (!state.isStreaming && state.companionMessages.length > 0
      && state.companionMessages.length !== _companionLastSavedCount) {
    // 避免空对话和仅错误消息的对话
    const hasContent = state.companionMessages.some(m => m.content && !m.content.startsWith('❌'))
    if (!hasContent) return

    _companionLastSavedCount = state.companionMessages.length
    if (!_companionSaveFilename) {
      _companionSaveFilename = _generateCompanionFilename()
    }

    const content = state.companionMessages.map((m) => {
      const head = `**${m.role === 'user' ? '用户' : '助手'}**: ${m.content}`
      const meta = buildAttachmentsComment(m.attachments)
      return meta ? `${head}\n\n${meta}` : head
    }).join('\n\n---\n\n')

    // 在文件名前添加 🧠 标记，方便前端识别
    historyApi.saveConversation(content, 'companion', _companionSaveFilename)
      .then(() => { window.dispatchEvent(new Event('chat:history-saved')) })
      .catch(() => {})
  }
})
