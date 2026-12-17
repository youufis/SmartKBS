/** 对话状态管理 (Zustand) */
import i18n from '../i18n'
import { create } from 'zustand';
import type { ChatAttachment, KbReference, Message, TreeNode } from '../types';
import { chatStream, checkApiKeyStatus } from '../api/chat';
import * as historyApi from '../api/history';
import apiClient from '../api/client';
import { promoteChatAssets } from '../api/files';
import { buildAttachmentsComment } from '../utils/chatAttachments';

interface UploadBatch {
  uploaded: { path: string; name: string }[];
  failed: { name: string; detail: string }[];
}

/** 上传文件列表到服务器；失败的附件不再静默丢弃 */
async function uploadFiles(filePaths: string[]): Promise<UploadBatch> {
  const uploaded: { path: string; name: string }[] = [];
  const failed: { name: string; detail: string }[] = [];
  for (const fp of filePaths) {
    // filePaths 可能是浏览器 File 对象的 name 或临时路径
    // 尝试通过已保存的 fileMap 获取 File 对象
    const fileObj = fileUploadCache.get(fp);
    const name = fileObj?.name || fp;
    if (!fileObj) {
      failed.push({ name, detail: '附件已失效，请重新选择' });
      continue;
    }
    try {
      const formData = new FormData();
      formData.append('file', fileObj, fileObj.name);
      const { data } = await apiClient.post('/api/files/upload-temp', formData, {
        headers: { 'Content-Type': 'multipart/form-data' },
      });
      if (data.path) uploaded.push({ path: data.path, name });
      else failed.push({ name, detail: '服务端未返回文件路径' });
    } catch (e: any) {
      failed.push({ name, detail: e?.response?.data?.detail || e?.message || '上传失败' });
    }
  }
  return { uploaded, failed };
}

/** 文件上传缓存：文件名 -> File 对象 */
export const fileUploadCache = new Map<string, File>();

interface ChatStore {
  // 状态
  messages: Message[];
  sessionId: string | null;
  isStreaming: boolean;
  currentText: string;
  filePaths: string[];
  contextEnhance: boolean;
  webSearching: boolean;
  historyTree: TreeNode[];
  historyLoading: boolean;
  historyContent: string;
  historyFilename: string | null;

  // 操作
  sendMessage: (prompt: string) => Promise<void>;
  stopStreaming: () => void;
  newTopic: () => void;
  setFilePaths: (paths: string[]) => void;
  setContextEnhance: (v: boolean) => void;
  addSystemMessage: (content: string) => void;
  loadHistoryTree: (silent?: boolean) => Promise<void>;
  loadHistoryFile: (path: string) => Promise<void>;
  deleteHistoryFile: (path: string) => Promise<void>;
}

let abortController: AbortController | null = null;

export const useChatStore = create<ChatStore>()((set, get) => ({
  messages: [],
  sessionId: null,
  isStreaming: false,
  currentText: '',
  filePaths: [],
  contextEnhance: false,
  webSearching: false,
  historyTree: [],
  historyLoading: false,
  historyContent: '',
  historyFilename: null,

  sendMessage: async (prompt: string) => {
    const { sessionId, filePaths, contextEnhance, messages } = get();
    if (!prompt.trim() && filePaths.length === 0) return;

    const userMsg: Message = {
      id: Date.now().toString(),
      role: 'user',
      content: prompt || i18n.t('chat:fileTag'),
      timestamp: Date.now(),
    };
    const aiMsg: Message = {
      id: (Date.now() + 1).toString(),
      role: 'assistant',
      content: '',
      timestamp: Date.now(),
    };

    set({ messages: [...messages, userMsg, aiMsg], isStreaming: true, currentText: '', webSearching: false });

    // 发送前检查 API Key 是否已配置
    try {
      const keyStatus = await checkApiKeyStatus();
      if (!keyStatus.configured) {
        const msgs = get().messages;
        const last = msgs[msgs.length - 1];
        if (last && last.role === 'assistant') {
          last.content = `❌ API Key 未配置\n\n请管理员在 **系统配置** 中填写 DashScope API Key，或联系管理员在服务器设置环境变量 \`DASHSCOPE_API_KEY\``;
          set({ messages: [...msgs], isStreaming: false, currentText: '' });
        }
        abortController = null;
        return;
      }
    } catch {
      // 检查失败时继续尝试发送，由后端兜底
    }

    // 上传到暂存区，再立刻「入档」到长期目录（temp_uploads 只留未发送的草稿）
    let serverFilePaths: string[] = [];
    let attachments: ChatAttachment[] = [];
    if (filePaths.length > 0) {
      const { uploaded, failed } = await uploadFiles(filePaths);
      if (failed.length) {
        const detail = failed.map((f) => `${f.name}: ${f.detail}`).join('；');
        const msgs = get().messages;
        const last = msgs[msgs.length - 1];
        if (last && last.role === 'assistant') last.content = `❌ 附件上传失败：${detail}`;
        set({ messages: [...msgs], isStreaming: false, currentText: '' });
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
          // 入档失败（比如超出配额）：退回暂存路径，这次问答照常，但附件不入档
          console.error('附件入档失败', e);
          serverFilePaths = uploaded.map((u) => u.path);
        }
      }
      if (attachments.length) {
        set({
          messages: get().messages.map((m) =>
            m.id === userMsg.id ? { ...m, attachments } : m),
        });
      }
    }

    abortController = new AbortController();

    // S1: 后端按「增量」推送，前端累积并节流渲染（约 ≤16 次/秒），结束/出错时最终落屏
    let acc = '';
    // 知识库引用来源：随 SSE references 事件到达，挂在当条 assistant 消息下
    const kbRefs: KbReference[] = [];
    let lastFlush = 0;
    let flushTimer: ReturnType<typeof setTimeout> | null = null;
    const flush = () => {
      if (flushTimer) { clearTimeout(flushTimer); flushTimer = null; }
      lastFlush = Date.now();
      const msgs = get().messages;
      const last = msgs[msgs.length - 1];
      if (last && last.role === 'assistant') {
        last.content = acc;
        if (kbRefs.length) last.references = kbRefs;
        set({ messages: [...msgs], currentText: acc });
      }
    };
    const scheduleFlush = () => {
      if (flushTimer) return;
      const wait = Math.max(0, 60 - (Date.now() - lastFlush));
      flushTimer = setTimeout(() => { flushTimer = null; flush(); }, wait);
    };

    await chatStream(
      { prompt, file_paths: serverFilePaths, session_id: sessionId, context_enhance: contextEnhance },
      (inc: string) => {
        acc += inc;
        scheduleFlush();
      },
      (newSessionId: string) => {
        flush();
        set({ isStreaming: false, sessionId: newSessionId || null, currentText: '', webSearching: false });
        abortController = null;
      },
      (error: string) => {
        if (flushTimer) { clearTimeout(flushTimer); flushTimer = null; }
        const msgs = get().messages;
        const last = msgs[msgs.length - 1];
        if (last && last.role === 'assistant') {
          last.content = `❌ ${error}`;
          set({ messages: [...msgs], isStreaming: false, currentText: '', webSearching: false });
        }
        abortController = null;
      },
      abortController.signal,
      (items) => { kbRefs.push(...items); },
      (status) => {
        if (status === 'searching') set({ webSearching: true });
        else if (status === 'done') set({ webSearching: false });
      }
    );
  },

  stopStreaming: () => {
    if (abortController) {
      abortController.abort();
      abortController = null;
    }
    set({ isStreaming: false, webSearching: false });
  },

  newTopic: () => {
    set({ messages: [], sessionId: null, currentText: '', filePaths: [], webSearching: false });
  },

  setFilePaths: (paths: string[]) => set({ filePaths: paths }),
  setContextEnhance: (v: boolean) => set({ contextEnhance: v }),

  addSystemMessage: (content: string) => {
    const msg: Message = {
      id: Date.now().toString(),
      role: 'system',
      content,
      timestamp: Date.now(),
    };
    set((state) => ({ messages: [...state.messages, msg] }));
  },

  loadHistoryTree: async (silent?: boolean) => {
    // silent：对话刚存完的后台刷新，不闪骨架屏也不转圈
    if (!silent) set({ historyLoading: true });
    try {
      const { tree } = await historyApi.getHistoryTree();
      set({ historyTree: tree });
    } catch {
      // 忽略错误
    } finally {
      if (!silent) set({ historyLoading: false });
    }
  },

  loadHistoryFile: async (path: string) => {
    try {
      const result = await historyApi.readHistoryFile(path);
      console.log('历史文件加载成功:', result.filename, '长度:', result.content.length);
      set({ historyContent: result.content, historyFilename: result.filename });
    } catch (e: any) {
      console.error('历史文件加载失败:', e);
      const detail = e?.response?.data?.detail || e.message || i18n.t('chat:unknownError');
      set({ historyContent: `\u274c ${i18n.t('chat:loadFailed')}: ${detail}`, historyFilename: null });
    }
  },

  deleteHistoryFile: async (path: string) => {
    try {
      await historyApi.deleteHistoryFile(path);
      // 刷新树
      const { tree } = await historyApi.getHistoryTree();
      set({ historyTree: tree, historyContent: '', historyFilename: null });
    } catch (e: any) {
      throw new Error(e.message);
    }
  },
}));

// 自动保存历史到文件（每个话题只保存一个文件）
let lastSavedMessageCount = 0;
let currentSaveFilename: string | null = null;
let _loadingHistory = false;  // 加载历史标记，阻止自动保存干扰

/** 设置下次自动保存使用任务相关文件名 */
export function setTaskFilename(taskName: string) {
  const now = new Date();
  const ts = `${now.getFullYear()}${String(now.getMonth()+1).padStart(2,'0')}${String(now.getDate()).padStart(2,'0')}_${String(now.getHours()).padStart(2,'0')}${String(now.getMinutes()).padStart(2,'0')}${String(now.getSeconds()).padStart(2,'0')}`;
  currentSaveFilename = `task_${taskName}_${ts}.md`;
}

function generateTopicFilename(): string {
  const now = new Date();
  const ts = `${now.getFullYear()}${String(now.getMonth()+1).padStart(2,'0')}${String(now.getDate()).padStart(2,'0')}_${String(now.getHours()).padStart(2,'0')}${String(now.getMinutes()).padStart(2,'0')}${String(now.getSeconds()).padStart(2,'0')}`;
  return `conversation_${ts}.md`;
}

useChatStore.subscribe((state) => {
  // 加载历史记录时不触发自动保存
  if (_loadingHistory) return;
  if (!state.isStreaming && state.messages.length > 0 && state.messages.length !== lastSavedMessageCount) {
    if (!currentSaveFilename) {
      currentSaveFilename = generateTopicFilename();
    }
    lastSavedMessageCount = state.messages.length;
    const content = state.messages.map((m) => {
      const head = `**${m.role === 'user' ? '用户' : '助手'}**: ${m.content}`;
      const meta = buildAttachmentsComment(m.attachments);
      return meta ? `${head}\n\n${meta}` : head;
    }).join('\n\n---\n\n');
    historyApi.saveConversation(content, state.sessionId || undefined, currentSaveFilename || undefined)
      .then(() => {
        // 通知历史面板：新对话已落盘，立即刷新列表（否则要手动点刷新才看得到）
        window.dispatchEvent(new Event('chat:history-saved'));
      })
      .catch(() => { /* 保存失败不打扰用户，下一条消息会再存一次 */ });
  }
});

// 重置话题时重置文件名和计数（在 newTopic 中处理）
// 用 monkey-patch 方式在 newTopic 被调用时同步重置
const origNewTopic = useChatStore.getState().newTopic;
useChatStore.setState({
  newTopic: () => {
    currentSaveFilename = null;
    lastSavedMessageCount = 0;
    origNewTopic();
  },
});

// 加载历史消息为新话题（不触发自动保存）
export function loadHistoryAsNewTopic(msgs: Message[]) {
  _loadingHistory = true;
  currentSaveFilename = null;
  const store = useChatStore.getState();
  store.newTopic();
  lastSavedMessageCount = msgs.length;
  useChatStore.setState({
    messages: msgs,
    sessionId: null,
    currentText: '',
    filePaths: [],
  });
  _loadingHistory = false;
}

// ChatPage 中加载历史时调用此函数设置标记
export function beginHistoryLoad() { _loadingHistory = true; }
export function endHistoryLoad() { _loadingHistory = false; }
