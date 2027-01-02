import { downloadBlob } from '../utils/downloadBlob'
import React, { useState, useRef, useEffect, useCallback, useMemo } from 'react'
import { useNavigate } from 'react-router-dom'
import { Layout, Input, Button, Space, Checkbox, Modal, Typography, Tooltip, Tree, Drawer, Spin, Popconfirm, Card, Tag, Empty, theme, Dropdown, Popover } from 'antd'
import { message } from '../utils/feedback'
import { cyan } from '@ant-design/colors'
import {
  SendOutlined, StopOutlined, PlusOutlined,
  EyeOutlined, UploadOutlined,
  DeleteOutlined, CheckOutlined, RightOutlined, HistoryOutlined, FileOutlined, FolderOutlined,
  CopyOutlined, CameraOutlined, ReloadOutlined, SearchOutlined, DownOutlined, UpOutlined,
  MoreOutlined, EditOutlined, DownloadOutlined, MessageOutlined, LeftOutlined,
} from '@ant-design/icons'
import type { ChatAttachment, Message, TreeNode, TaskInfo } from '../types'
import FormulaRenderer from '../components/FormulaRenderer'
import { useChatStore, fileUploadCache, loadHistoryAsNewTopic, setTaskFilename } from '../stores/chatStore'
import { useAuthStore } from '../stores/authStore'
import { useCompanionStore, loadCompanionHistory } from '../stores/companionStore'
import * as historyApi from '../api/history'
import * as tasksApi from '../api/tasks'
import * as chatApi from '../api/chat'
import * as companionApi from '../api/companion'
import * as assistantApi from '../api/assistant'
import * as examsApi from '../api/exams'
import { useTranslation } from 'react-i18next'
import CameraCapture from '../components/CameraCapture'
import ImageRotateList from '../components/ImageRotateList'
import { isImageFile } from '../utils/imageRotate'
import VoiceInput from '../components/VoiceInput'
import { RowList, RowItem } from '../components/RowList'
import AiRuntimeChips from '../components/AiRuntimeChips'
import apiClient, { authedFileUrl } from '../api/client'
import { chatAssetUrl, formatSize, parseAttachments, stripAttachmentsComment } from '../utils/chatAttachments'
import { getFileIcon } from '../utils/fileIcon'

const { TextArea } = Input

/** 聊天附件上限兜底值；实际以 /api/chat/usage 的系统配置为准 */
const DEFAULT_MAX_CHAT_ATTACHMENTS = 10

// 打字光标组件
const TypingCursor: React.FC = () => (
  <span className="typing-cursor" style={{
    display: 'inline-block', width: 2, height: '1em',
    backgroundColor: 'var(--primary-color)', marginLeft: 2,
    animation: 'blink 1s step-end infinite',
  }} />
)

// ── 学伴头像映射 ──
const COMPANION_AVATARS: Record<string, string> = {
  encouraging: '🌟',
  rigorous: '📐',
  humorous: '😄',
}

/** 引用来源：知识库与联网来源分两组，各自编号，避免 [1] 撞号 */
const KbRefSources: React.FC<{ refs: Message['references'] }> = ({ refs }) => {
  const { t } = useTranslation('chat')
  if (!refs || refs.length === 0) return null
  const webRefs = refs.filter((r) => r.source === 'web')
  const kbRefs = refs.filter((r) => r.source !== 'web')

  const renderRef = (r: NonNullable<Message['references']>[number], i: number, webGroup: boolean) => {
    const badge = webGroup ? t('refWeb') : r.source === 'local' ? t('refLocal') : t('refCloud')
    const c = webGroup ? ['#e6f4ff', '#1677ff', '#91caff']
      : r.source === 'local' ? ['#e6fffb', '#13a8a8', '#87e8de'] : ['#f9f0ff', '#722ed1', '#d3adf7']
    const idx = webGroup && typeof r.index === 'number' ? r.index : i + 1
    return (
      <span key={`${r.source || 'kb'}-${i}`} style={{ marginRight: 10 }}>
        {webGroup ? `[${idx}]` : `〔${t('refKbIndex', { n: idx })}〕`} <span style={{
          fontSize: 11, padding: '0 4px', borderRadius: 3, marginRight: 4,
          background: c[0], color: c[1], border: '1px solid', borderColor: c[2],
        }}>{badge}</span>
        {webGroup && r.url ? (
          <a href={r.url} target="_blank" rel="noopener noreferrer" title={r.title || r.url}
            style={{ color: 'inherit', textDecoration: 'underline', textUnderlineOffset: 2 }}>
            {(r.title || r.doc_name || r.url).slice(0, 40)}
          </a>
        ) : (
          <>{r.doc_name}{typeof r.score === 'number' ? ` (${r.score.toFixed(2)})` : ''}</>
        )}
      </span>
    )
  }

  return (
    <div style={{ marginTop: 8, paddingTop: 6, borderTop: '1px dashed var(--border-color-secondary)', fontSize: 12, color: 'var(--text-tertiary)', lineHeight: 1.8 }}>
      {kbRefs.length > 0 && (
        <div>📖 {t('refKbSources')}：{kbRefs.map((r, i) => renderRef(r, i, false))}</div>
      )}
      {webRefs.length > 0 && (
        <div style={{ marginTop: kbRefs.length ? 4 : 0 }}>
          🌐 {t('webSearched')}：{webRefs.map((r, i) => renderRef(r, i, true))}
        </div>
      )}
    </div>
  )
}

const MessageBubble: React.FC<{
  msg: Message
  isStreaming?: boolean
  onPreviewHtml?: (htmlContent: string) => void
  companionMode?: boolean
  companionName?: string
  companionPersonality?: string
  /** 是否渲染引用来源（KB 摘录 P0 仅教师/管理员；联网来源全员可见） */
  showRefs?: boolean
  /** 实际渲染的引用列表（学生端过滤为仅 web 来源，避免 KB 文档名泄露） */
  visibleRefs?: Message['references']
  /** 本轮是否正在联网检索（仅当前流式消息显示） */
  webSearching?: boolean
}> = ({ msg, isStreaming, onPreviewHtml, companionMode, companionName, companionPersonality, showRefs, visibleRefs, webSearching }) => {
  const { t } = useTranslation('chat')
  const { token } = theme.useToken()
  const isUser = msg.role === 'user'
  const companionAvatar = COMPANION_AVATARS[companionPersonality || 'encouraging'] || '🧠'

  // 自定义 Markdown 渲染，为 HTML 代码块添加预览按钮
  const renderCode = (props: { className?: string; children?: React.ReactNode }) => {
    const { children, className } = props
    const isHtmlBlock = className === 'language-html'
    const codeContent = String(children).replace(/\n$/, '')
    return (
      <div style={{ position: 'relative' }}>
        <pre style={{ background: 'var(--bg-layout)', padding: '8px 12px', borderRadius: 4, overflowX: 'auto', fontSize: 13 }}>
          <code className={className}>{codeContent}</code>
        </pre>
        {isHtmlBlock && onPreviewHtml && (
          <Button
            size="small"
            type="primary"
            ghost
            icon={<EyeOutlined />}
            onClick={() => onPreviewHtml(codeContent)}
            style={{ position: 'absolute', top: 4, right: 4, fontSize: 12, lineHeight: '20px', height: 26 }}
          >
            {t('preview')}
          </Button>
        )}
      </div>
    )
  }

  if (companionMode) {
    // ── 学伴模式专属气泡样式 ──
    if (isUser) {
      return (
        <div style={{ display: 'flex', justifyContent: 'flex-end', marginBottom: 16 }}>
          <div style={{
            maxWidth: '70%', padding: '10px 16px', borderRadius: '16px 16px 4px 16px',
            background: token.colorPrimaryBg,
            border: `1px solid ${token.colorPrimaryBorder}`,
            boxShadow: '0 2px 4px rgba(22,119,255,0.08)',
          }}>
            <Typography.Text style={{ fontSize: 14, lineHeight: 1.6 }}>{msg.content}</Typography.Text>
          </div>
        </div>
      )
    }
    return (
      <div style={{ display: 'flex', marginBottom: 16, alignItems: 'flex-start', gap: 10 }}>
        {/* 学伴头像 */}
        <div style={{
          width: 36, height: 36, borderRadius: '50%',
          background: 'linear-gradient(135deg, #667eea 0%, #764ba2 100%)',
          display: 'flex', alignItems: 'center', justifyContent: 'center',
          fontSize: 18, flexShrink: 0,
          boxShadow: '0 2px 6px rgba(102,126,234,0.3)',
        }}>
          {companionAvatar}
        </div>
        <div style={{ flex: 1, minWidth: 0 }}>
          <div style={{ fontSize: 12, color: token.colorPrimary, fontWeight: 600, marginBottom: 4, paddingLeft: 4 }}>
            {companionName || t('assistant')}
          </div>
          <div style={{
            maxWidth: '85%', padding: '12px 16px', borderRadius: '16px 16px 16px 4px',
            background: token.colorBgElevated,
            border: `1px solid ${token.colorBorderSecondary}`,
            boxShadow: '0 2px 8px rgba(102,126,234,0.08)',
            display: 'inline-block',
          }}>
            <div className="markdown-content" style={{ fontSize: 14, lineHeight: 1.7 }}>
              <FormulaRenderer content={msg.content || ''} components={{ code: renderCode }} />
              {isStreaming && (msg.content ? <TypingCursor /> : (
                <span style={{ display: 'inline-flex', alignItems: 'center', gap: 6, color: 'var(--text-tertiary)', fontSize: 13 }}>
                  <Spin size="small" /> {t('aiThinking')}
                </span>
              ))}
            </div>
            <AttachmentStrip items={msg.attachments} />
            {!companionMode && !isUser && isStreaming && webSearching && (
              <div style={{ marginTop: 8, fontSize: 12, color: 'var(--text-tertiary)' }}>
                🌐 {t('webSearching')}
              </div>
            )}
            {!isUser && showRefs && <KbRefSources refs={visibleRefs ?? msg.references} />}
          </div>
        </div>
      </div>
    )
  }

  // ── 普通模式气泡样式 ──
  return (
    <div style={{
      display: 'flex', justifyContent: isUser ? 'flex-end' : 'flex-start', marginBottom: 16,
    }}>
      <div style={{
        maxWidth: '75%', padding: '10px 16px', borderRadius: 12,
        backgroundColor: isUser ? token.colorPrimaryBg : token.colorBgElevated,
        border: isUser ? 'none' : `1px solid ${token.colorBorderSecondary}`,
        boxShadow: '0 1px 2px rgba(0,0,0,0.05)',
      }}>
        {isUser ? (
          <>
            <Typography.Text>{msg.content}</Typography.Text>
            <AttachmentStrip items={msg.attachments} />
          </>
        ) : (
          <div className="markdown-content">
            <FormulaRenderer content={msg.content || ''} components={{ code: renderCode }} />
            {isStreaming && (msg.content ? <TypingCursor /> : (
                <span style={{ display: 'inline-flex', alignItems: 'center', gap: 6, color: 'var(--text-tertiary)', fontSize: 13 }}>
                  <Spin size="small" /> {t('aiThinking')}
                </span>
              ))}
          </div>
        )}
        {!companionMode && !isUser && isStreaming && webSearching && (
          <div style={{ marginTop: 8, fontSize: 12, color: 'var(--text-tertiary)' }}>
            🌐 {t('webSearching')}
          </div>
        )}
        {!isUser && showRefs && <KbRefSources refs={visibleRefs ?? msg.references} />}
      </div>
    </div>
  )
}

/** 附件区：图片缩略图（点击看大图）+ 文件卡片；文件已回收时显示占位 */
const AttachmentStrip: React.FC<{ items?: ChatAttachment[]; thumbSize?: number }> = ({ items, thumbSize = 120 }) => {
  const { t } = useTranslation('chat')
  const [broken, setBroken] = useState<Record<string, boolean>>({})
  const [viewer, setViewer] = useState('')
  if (!items || items.length === 0) return null
  const imgs = items.filter((a) => a.kind === 'image')
  const files = items.filter((a) => a.kind !== 'image')
  return (
    <div style={{ display: 'flex', flexWrap: 'wrap', gap: 8, marginTop: 8 }}>
      {imgs.map((a) => {
        const url = authedFileUrl(chatAssetUrl(a.f))
        if (broken[a.f]) {
          return (
            <span key={a.f} style={{
              display: 'inline-flex', alignItems: 'center', height: 32, padding: '0 10px', borderRadius: 6,
              border: '1px dashed var(--border-color)', color: 'var(--text-tertiary)', fontSize: 12,
            }}>{t('attachmentExpired')}</span>
          )
        }
        return (
          <img key={a.f} src={url} alt={a.name} title={a.name}
            onClick={() => setViewer(url)}
            onError={() => setBroken((p) => ({ ...p, [a.f]: true }))}
            style={{
              width: thumbSize, height: Math.round(thumbSize * 0.72), objectFit: 'cover',
              borderRadius: 8, border: '1px solid var(--border-color)',
              background: 'var(--bg-layout)', cursor: 'zoom-in',
            }} />
        )
      })}
      {files.map((a) => (
        <a key={a.f} href={authedFileUrl(chatAssetUrl(a.f, true))} target="_blank" rel="noreferrer"
          title={a.name}
          style={{
            display: 'inline-flex', alignItems: 'center', gap: 6, maxWidth: 240,
            padding: '6px 10px', borderRadius: 8, border: '1px solid var(--border-color)',
            fontSize: 12, color: 'var(--text-secondary)', textDecoration: 'none', background: 'var(--bg-container, #fff)',
          }}>
          <FileOutlined />
          <span style={{ overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>{a.name}</span>
          {a.size ? <span style={{ color: 'var(--text-tertiary)', flexShrink: 0 }}>{formatSize(a.size)}</span> : null}
        </a>
      ))}
      {viewer && (
        <div onClick={() => setViewer('')} style={{
          position: 'fixed', inset: 0, zIndex: 2100, background: 'rgba(0,0,0,0.7)',
          display: 'flex', alignItems: 'center', justifyContent: 'center', cursor: 'zoom-out',
        }}>
          <img src={viewer} alt="" style={{ maxWidth: '88vw', maxHeight: '86vh', borderRadius: 8 }} />
        </div>
      )}
    </div>
  )
}

// 字节数换算成一位小数的 MB（历史文件截断提示用）
const toMB = (bytes: number) => (bytes / 1048576).toFixed(1)

const ChatPage: React.FC = () => {
  const { t, i18n } = useTranslation('chat')
  const { token } = theme.useToken()
  // 智能教育助手 - SmartKBS
  const {
    messages, isStreaming, currentText, filePaths,
    contextEnhance, sendMessage, stopStreaming, newTopic,
    setFilePaths, setContextEnhance, webSearching,
    historyTree, historyLoading,
    loadHistoryTree,
  } = useChatStore()

  const curUser = useAuthStore((s) => s.user)
  const curRole = curUser?.role

  // 学伴模式
  const companionConfig = useCompanionStore((s) => s.config)
  const companionProfile = useCompanionStore((s) => s.profile)
  const companionMessages = useCompanionStore((s) => s.companionMessages)
  const companionIsStreaming = useCompanionStore((s) => s.isStreaming)
  const companionSendMsg = useCompanionStore((s) => s.sendMessage)
  const companionStop = useCompanionStore((s) => s.stopStreaming)
  const companionLoadConfig = useCompanionStore((s) => s.loadConfig)
  const companionLoadProfile = useCompanionStore((s) => s.loadProfile)
  const companionLoadTeacherData = useCompanionStore((s) => s.loadTeacherData)
  const companionTeacherData = useCompanionStore((s) => s.teacherData)
  const companionUnreadCount = useCompanionStore((s) => s.unreadCount)
  const companionPushes = useCompanionStore((s) => s.pushes)
  const companionMarkPushRead = useCompanionStore((s) => s.markPushRead)
  const companionMarkAllPushesRead = useCompanionStore((s) => s.markAllPushesRead)
  const companionLoadPushes = useCompanionStore((s) => s.loadPushes)
  const companionRegenerate = useCompanionStore((s) => s.regenerate)
  const companionWebSearching = useCompanionStore((s) => s.webSearching)
  const companionGoals = useCompanionStore((s) => s.goals)
  const companionLoadGoals = useCompanionStore((s) => s.loadGoals)

  const [companionMode, setCompanionMode] = useState(() => {
    // 初始化：?companion=1 / =0 优先；否则读上次的选择（B7：旧实现刷新即掉回智答模式）
    const params = new URLSearchParams(window.location.search);
    const q = params.get('companion');
    if (q === '1') return true;
    if (q === '0') return false;
    try { return window.localStorage.getItem('smartkb_chat_companion_mode') === '1' } catch { return false }
  })
  const [companionSidebar, setCompanionSidebar] = useState(false)
  const [pushModalOpen, setPushModalOpen] = useState(false)
  const [importingQuestions, setImportingQuestions] = useState(false)
  const [importedQuestionKeys, setImportedQuestionKeys] = useState<Set<string>>(new Set())
  // P2 · T4：每条消息导入题库后拿到的题目 id（用于「用这 N 道题组卷」）
  const [importedQuestionIds, setImportedQuestionIds] = useState<Record<string, number[]>>({})
  // P2 · T4：已存为资源 / 存资源弹窗 / 忙碌态
  const [savedArtifactKeys, setSavedArtifactKeys] = useState<Set<string>>(new Set())
  const [artifactDraft, setArtifactDraft] = useState<{ key: string; title: string; content: string; kind: string } | null>(null)
  const [artifactBusy, setArtifactBusy] = useState(false)
  // P2 · T5：助教模板 / 模板管理 / 占位符填充 / 最近使用
  const [assistantTemplates, setAssistantTemplates] = useState<{ title: string; body: string }[]>([])
  const [tplManagerOpen, setTplManagerOpen] = useState(false)
  const [tplDraft, setTplDraft] = useState({ title: '', body: '' })
  // AI 帮写模板：一句话需求 → 自动填标题 + 正文（可改）
  const [tplIdea, setTplIdea] = useState('')
  const [tplAiBusy, setTplAiBusy] = useState(false)
  // P2 · T5：助教偏好（学段 / 默认学科 / 默认卷面时长与总分）——后端已注入 system 提示词，这里补编辑入口
  const [assistantPrefs, setAssistantPrefs] = useState<{ stage: string; subject: string; default_duration: number; default_total: number }>({ stage: '', subject: '', default_duration: 0, default_total: 0 })
  const [prefsSaving, setPrefsSaving] = useState(false)
  const [tplFill, setTplFill] = useState<{ title: string; body: string; values: Record<string, string> } | null>(null)
  // 占位符推荐值（本班学生 / 薄弱知识点 / 默认时长…）：打开填表时按正文向平台要候选
  const [tplFillSuggest, setTplFillSuggest] = useState<Record<string, string[]>>({})
  const [recentPrompts, setRecentPrompts] = useState<string[]>(() => {
    try { const v = JSON.parse(window.localStorage.getItem('smartkb_assistant_recent') || '[]'); return Array.isArray(v) ? v : [] } catch { return [] }
  })
  const navigate = useNavigate()

  // 组件挂载时预加载学伴配置（保证从设置页返回时 config 最新）
  useEffect(() => {
    if (curRole === 'student') {
      companionLoadConfig()
    }
  }, [curRole, companionLoadConfig])

  // 切入学伴/助手模式时加载数据
  useEffect(() => {
    if (!companionMode) return
    if (curRole === 'student') {
      companionLoadProfile()
      companionLoadPushes()
      companionLoadGoals()          // P2 · 学伴目标（侧栏进度）
    } else if (curRole === 'teacher' || curRole === 'admin') {
      companionLoadTeacherData()
      // P2 · T5：我的模板（教师助教）
      assistantApi.getAssistantPrefs().then((d) => {
        setAssistantTemplates(d.templates || [])
        setAssistantPrefs(d.prefs || { stage: '', subject: '', default_duration: 0, default_total: 0 })
      }).catch(() => {})
    }
  }, [companionMode, curRole, companionLoadProfile, companionLoadPushes, companionLoadTeacherData, companionLoadGoals])

  // P2 · T5：助教「最近使用」——记住最近 5 条已成功发出的提问（localStorage）
  useEffect(() => {
    if (!companionMode || (curRole !== 'teacher' && curRole !== 'admin')) return
    const msgs = companionMessages
    if (!msgs.length) return
    const last = msgs[msgs.length - 1]
    if (last.role !== 'user') return
    const text = (last.content || '').trim()
    if (!text) return
    setRecentPrompts((prev) => {
      if (prev[0] === text) return prev
      const next = [text, ...prev.filter((p) => p !== text)].slice(0, 5)
      try { window.localStorage.setItem('smartkb_assistant_recent', JSON.stringify(next)) } catch { /* ignore */ }
      return next
    })
  }, [companionMessages, companionMode, curRole])

  // 记住学伴/助手模式（localStorage + URL）：刷新后不再掉回智答模式（B7）
  useEffect(() => {
    try { window.localStorage.setItem('smartkb_chat_companion_mode', companionMode ? '1' : '0') } catch { /* 隐私模式忽略 */ }
    try {
      const url = new URL(window.location.href);
      if (companionMode) url.searchParams.set('companion', '1');
      else url.searchParams.delete('companion');
      const next = url.pathname + (url.search || '');
      if (next !== window.location.pathname + window.location.search) {
        window.history.replaceState({}, '', next);
      }
    } catch { /* ignore */ }
  }, [companionMode]);

  const [input, setInput] = useState('')
  const [showPreview, setShowPreview] = useState(false)
  const [previewHtml, setPreviewHtml] = useState('')
  const [historyOpen, setHistoryOpen] = useState(false)
  // 载入历史前确认：旧实现点一下就替换当前面板，用户以为对话丢了
  const [historySelected, setHistorySelected] = useState<React.Key[]>([])
  const [pendingHistoryNode, setPendingHistoryNode] = useState<TreeNode | null>(null)
  const [historyDontAsk, setHistoryDontAsk] = useState(() => {
    try { return localStorage.getItem('smartkb_chat_history_replace_tip') === '0' } catch { return false }
  })
  const [askAgain, setAskAgain] = useState(false)
  // 历史列表的视图状态：搜索 / 仅看今天 / 展开项 / 正文命中
  const [historyQuery, setHistoryQuery] = useState('')
  const [historyOnlyToday, setHistoryOnlyToday] = useState(false)
  const [historyExpanded, setHistoryExpanded] = useState<React.Key[]>([])
  const [historyHits, setHistoryHits] = useState<TreeNode[]>([])
  const [historySearching, setHistorySearching] = useState(false)
  const historyInitExpandRef = useRef(true)
  // 预览 / 重命名 / 删除：行内 ⋯ 菜单与悬浮预览的临时状态
  const previewCacheRef = useRef<Record<string, string>>({})
  const [hoverPreview, setHoverPreview] = useState<{ key: string; text: string } | null>(null)
  const [previewNode, setPreviewNode] = useState<TreeNode | null>(null)
  const [previewText, setPreviewText] = useState('')
  const [previewAttachments, setPreviewAttachments] = useState<ChatAttachment[]>([])
  const [previewLoading, setPreviewLoading] = useState(false)
  const [renameNode, setRenameNode] = useState<TreeNode | null>(null)
  const [renameValue, setRenameValue] = useState('')
  const [deleteNode, setDeleteNode] = useState<TreeNode | null>(null)
  // 批量管理：进入后每条记录前出现复选框，退出时清空选择
  const [historyBatchMode, setHistoryBatchMode] = useState(false)
  const [historyChecked, setHistoryChecked] = useState<string[]>([])
  const [batchConfirmOpen, setBatchConfirmOpen] = useState(false)
  const [batchDeleting, setBatchDeleting] = useState(false)
  // 历史抽屉宽度：可拖拽并记住；窄屏直接铺满
  // 桌面端把历史做成常驻侧栏（推挤布局），窄屏仍用抽屉
  const [isWide, setIsWide] = useState(() => window.innerWidth >= 1200)
  const [historySideOpen, setHistorySideOpen] = useState(() => localStorage.getItem('chat:history:side') !== '0')
  const [sideW, setSideW] = useState(() => {
    const saved = Number(localStorage.getItem('chat:history:width'))
    return saved >= 176 && saved <= 300 ? saved : 200
  })
  const [historyWidth, setHistoryWidth] = useState(() => {
    if (window.innerWidth < 768) return window.innerWidth
    const saved = Number(window.localStorage.getItem('smartkb_history_drawer_width'))
    const max = Math.max(280, window.innerWidth - 80)
    return Math.min(Math.max(saved || 360, 280), max)
  })
  const historyDragRef = useRef<{ startX: number; startW: number; last: number } | null>(null)
  const [selectedFiles, setSelectedFiles] = useState<File[]>([])
  const [cameraOpen, setCameraOpen] = useState(false)
  // 多任务选择弹窗
  const [taskSelectOpen, setTaskSelectOpen] = useState(false)
  const [pendingTasks, setPendingTasks] = useState<TaskInfo[]>([])
  const messagesEndRef = useRef<HTMLDivElement>(null)
  const messagesRef = useRef<HTMLDivElement>(null)
  const inputRef = useRef<React.ComponentRef<typeof TextArea>>(null)
  const [usage, setUsage] = useState<chatApi.UsageInfo | null>(null)
  const maxAttachments = Math.max(1, Number(usage?.max_attachments) || DEFAULT_MAX_CHAT_ATTACHMENTS)

  // 加载用量信息
  useEffect(() => {
    chatApi.getUsage().then(setUsage).catch(() => {})
  }, [])

  // 检测最后一条 AI 回复是否有 HTML（派生状态）
  const hasHtmlInResponse = useMemo(() => {
    if (messages.length > 0) {
      const last = messages[messages.length - 1];
      if (last.role === 'assistant') {
        return /```html/i.test(last.content) || /<!DOCTYPE html/i.test(last.content) || /<html>/i.test(last.content);
      }
    }
    return false;
  }, [messages]);

  // 解析历史内容为消息列表
  // B7：文件头「创建时间: …」与其他无角色块不是消息（旧实现当 system，学伴历史再被
  // map 成 assistant → 载入后开头多一条「助手：创建时间…」气泡，续聊还会被自动保存固化）；
  // 空助手块（中途停止留下的空占位）同样丢弃。
  const parseHistoryContent = useCallback((content: string): Message[] => {
    const blocks = content.split(/\n\n---\n\n/);
    const out: Message[] = [];
    blocks.forEach((block, i) => {
      const userMatch = block.match(/^\*\*用户\*\*:\s*(.*)/s);
      const assistantMatch = block.match(/^\*\*助手\*\*:\s*(.*)/s);
      if (userMatch) {
        out.push({
          id: `hist-${i}`, role: 'user' as const,
          content: stripAttachmentsComment(userMatch[1]),
          attachments: parseAttachments(block),
          timestamp: Date.now(),
        });
      } else if (assistantMatch) {
        const text = assistantMatch[1].trim();
        if (text) out.push({ id: `hist-${i}`, role: 'assistant' as const, content: text, timestamp: Date.now() });
      }
    });
    return out;
  }, []);

  // 历史列表右侧摘要：保存时间 + 消息条数（大小不放，一行挤不下）
  const historyMeta = useCallback((node: TreeNode) => {
    const parts: string[] = []
    const hm = /\d{2}:\d{2}:\d{2}$/.exec(node.created_at || '')
    if (hm) parts.push(hm[0].slice(0, 5))
    if (node.message_count) parts.push(t('historyMetaMessages', { n: node.message_count }))
    return parts.join(' · ')
  }, [t])

  // 日期 → 分组标签：今天 / 昨天 / 一周内按日 / 更早按月（后端只给裸日期）
  const historyGroupLabel = useCallback((date: string) => {
    const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(date || '')
    if (!m) return date || t('historyUndated')
    const base = new Date()
    const noon = new Date(base.getFullYear(), base.getMonth(), base.getDate()).getTime()
    const day = new Date(Number(m[1]), Number(m[2]) - 1, Number(m[3])).getTime()
    const diff = Math.round((noon - day) / 86400000)
    if (diff === 0) return t('historyToday')
    if (diff === 1) return t('historyYesterday')
    if (diff > 1 && diff <= 6) return t('historyMonthDay', { month: Number(m[2]), day: Number(m[3]) })
    return t('historyMonth', { m: Number(m[2]) })
  }, [t])

  const leafDate = useCallback((node: TreeNode) => {
    if (node.date) return node.date
    const seg = (node.key || '').split('/')[0]
    if (/^\d{4}-\d{2}-\d{2}$/.test(seg)) return seg
    return (node.created_at || '').slice(0, 10)
  }, [])

  // 视图树：过滤 + 重新分组（后端仍按日期返回，这里只做展示层的事）
  const historyView = useMemo<TreeNode[]>(() => {
    const q = historyQuery.trim().toLowerCase()
    const now = new Date()
    const todayStr = `${now.getFullYear()}-${String(now.getMonth() + 1).padStart(2, '0')}-${String(now.getDate()).padStart(2, '0')}`
    const groups: TreeNode[] = []
    const index = new Map<string, TreeNode>()
    for (const folder of historyTree) {
      for (const leaf of folder.children || []) {
        const date = leafDate(leaf)
        if (historyOnlyToday && date !== todayStr) continue
        if (q && !`${leaf.title || ''} ${leaf.filename || ''}`.toLowerCase().includes(q)) continue
        const label = historyGroupLabel(date)
        let group = index.get(label)
        if (!group) {
          group = { title: label, key: `group:${date}`, isLeaf: false, children: [], count: 0, isGroup: true }
          index.set(label, group)
          groups.push(group)
        }
        group.children = [...(group.children || []), { ...leaf, date }]
        group.count = (group.count || 0) + 1
      }
    }
    // 分组按日期倒序（新→旧）：历史树来自 DB 时已是倒序，落盘扫描兜底时是正序，
    // 这里统一一次，保证「默认展开前两组」永远是今天/昨天，而不是最老的两个月
    groups.sort((a, b) => {
      const da = String((a.children && a.children[0] && a.children[0].date) || '')
      const db = String((b.children && b.children[0] && b.children[0].date) || '')
      return db.localeCompare(da)
    })
    if (historyHits.length > 0) {
      groups.push({
        title: t('historyContentHits', { count: historyHits.length }),
        key: 'group:__content__', isLeaf: false, children: historyHits,
        count: historyHits.length, isGroup: true,
      })
    }
    return groups
  }, [historyTree, historyQuery, historyOnlyToday, historyHits, historyGroupLabel, leafDate, t])

  // 展开/收起合成一个开关：全展开时再点就是收起，省一个按钮位
  const historyAllExpanded = historyView.length > 0 && historyView.every(g => historyExpanded.includes(g.key))

  // ── 批量管理：选中项存的是历史文件相对路径（= Tree node.key）──
  // 当前视图的可见叶子，用于「全选当前列表」；正文命中组可能与日期组重复，按 key 去重
  const historyVisibleLeaves = useMemo(() => {
    const keys: string[] = []
    const seen = new Set<string>()
    for (const g of historyView) {
      for (const leaf of g.children || []) {
        if (leaf.isLeaf && leaf.key && !seen.has(leaf.key)) { seen.add(leaf.key); keys.push(leaf.key) }
      }
    }
    return keys
  }, [historyView])

  // 标题字典覆盖全量树（含搜索命中），筛选变化后确认框仍能看到已选项的名称
  const historyLeafTitles = useMemo(() => {
    const map = new Map<string, string>()
    for (const folder of historyTree) {
      for (const leaf of folder.children || []) {
        if (leaf.key) map.set(leaf.key, leaf.title || leaf.filename || leaf.key)
      }
    }
    for (const hit of historyHits) {
      if (hit.key && !map.has(hit.key)) map.set(hit.key, hit.title || hit.key)
    }
    return map
  }, [historyTree, historyHits])

  const historyCheckedSet = useMemo(() => new Set(historyChecked), [historyChecked])

  const exitHistoryBatch = useCallback(() => {
    setHistoryBatchMode(false)
    setHistoryChecked([])
    setBatchConfirmOpen(false)
  }, [])

  const toggleHistoryCheck = useCallback((key: string) => {
    setHistoryChecked(prev => prev.includes(key) ? prev.filter(k => k !== key) : [...prev, key])
  }, [])

  const toggleHistoryGroup = useCallback((node: TreeNode) => {
    const keys = (node.children || []).filter(c => c.isLeaf && c.key).map(c => c.key)
    if (!keys.length) return
    setHistoryChecked(prev => {
      const next = new Set(prev)
      const allChecked = keys.every(k => next.has(k))
      keys.forEach(k => { if (allChecked) next.delete(k); else next.add(k) })
      return Array.from(next)
    })
  }, [])

  const toggleHistoryCheckAll = useCallback(() => {
    setHistoryChecked(prev => {
      const next = new Set(prev)
      const allChecked = historyVisibleLeaves.length > 0 && historyVisibleLeaves.every(k => next.has(k))
      historyVisibleLeaves.forEach(k => { if (allChecked) next.delete(k); else next.add(k) })
      return Array.from(next)
    })
  }, [historyVisibleLeaves])

  const doBatchDelete = useCallback(async () => {
    const paths = historyChecked
    if (!paths.length) return
    if (paths.length > 200) { message.warning(t('historyBatchLimit')); return }
    setBatchDeleting(true)
    try {
      const res = await historyApi.deleteHistoryBatch(paths)
      const failedKeys = (res.failed || []).map(f => f.path)
      paths.filter(p => !failedKeys.includes(p)).forEach(p => { delete previewCacheRef.current[p] })
      if (res.deleted > 0) message.success(t('historyBatchDeleted', { n: res.deleted }))
      if (failedKeys.length > 0) message.warning(t('historyBatchPartial', { n: failedKeys.length }), 6)
      // 失败项留在选中列表里可重试；全部成功则退出批量模式
      setHistoryChecked(failedKeys)
      setBatchConfirmOpen(false)
      if (failedKeys.length === 0) exitHistoryBatch()
      await loadHistoryTree()
    } catch (e: unknown) {
      const err = e as { response?: { data?: { detail?: string } }; message?: string }
      message.error(err?.response?.data?.detail || err?.message || t('deleteFailed'))
    } finally {
      setBatchDeleting(false)
    }
  }, [historyChecked, loadHistoryTree, t, exitHistoryBatch])

  const runHistoryContentSearch = useCallback(async () => {
    const q = historyQuery.trim()
    if (q.length < 2) { setHistoryHits([]); return }
    setHistorySearching(true)
    try {
      const hits = await historyApi.searchHistory(q)
      setHistoryHits(hits.map(h => ({
        title: h.title, key: h.key, isLeaf: true, filename: h.filename, date: h.date,
        created_at: h.created_at, size: h.size, message_count: h.message_count, snippet: h.snippet,
      })))
      setHistoryExpanded(prev => (prev.includes('group:__content__') ? prev : [...prev, 'group:__content__']))
    } catch {
      setHistoryHits([])
    } finally {
      setHistorySearching(false)
    }
  }, [historyQuery])

  // 刚打开时默认展开今天 + 昨天两组：打开就能看到最新两条记录，而不是一排空文件夹。
  // 只抢一次展开权，用户手动收起后不再干预。
  useEffect(() => {
    const visible = historyOpen || (isWide && historySideOpen)
    if (!visible) { historyInitExpandRef.current = true; return }
    if (historyInitExpandRef.current && historyView.length > 0) {
      setHistoryExpanded(historyView.slice(0, 2).map((g) => g.key!))
      historyInitExpandRef.current = false
    }
  }, [historyOpen, isWide, historySideOpen, historyView])

  // 打开一条历史记录（会替换当前面板，调用前先经过 handleHistorySelect 的确认）
  const openHistoryNode = useCallback(async (node: TreeNode) => {
    const key = node.key;
    if (key) {
      setSelectedFiles([])
      fileUploadCache.clear()
      message.loading({ content: t('loadingHistory'), key: 'history' });
      try {
        const result = await historyApi.readHistoryFile(key);
        if (!result) {
          message.error({ content: t('loadingHistoryFailed'), key: 'history' });
          return;
        }
        const msgs = parseHistoryContent(result.content);
        // 文件名带前缀（assistant_/companion_/task_/conversation_），标题改成中文后不能再拿 title 判类型
        const fname = node.filename || result.filename || (node.title as string) || '';
        // 教师的「教学助手」用 assistant_ 前缀，和学生的「学伴」走同一个 store
        const isCompanionFile = fname.startsWith('companion_') || fname.startsWith('assistant_');

        if (isCompanionFile) {
          // 学伴/助手模式的对话 → 载入 companionStore（通过 loadCompanionHistory 避免重复保存）
          const companionMsgs = msgs.map(m => ({
            role: m.role === 'user' ? 'user' as const : 'assistant' as const,
            content: m.content,
            attachments: m.attachments,
          }));
          loadCompanionHistory(companionMsgs);
          // 切换到智答模式时自动清理学伴消息，反之亦然
          if (companionMode === false) {
            useChatStore.getState().newTopic();
          }
          // 自动切换到学伴/助手模式
          if (!companionMode) {
            setCompanionMode(true);
          }
        } else {
          // 智答模式的对话 → 载入 chatStore
          loadHistoryAsNewTopic(msgs);
          // 切换到智答模式时自动清理学伴消息
          if (companionMode) {
            setCompanionMode(false);
            useCompanionStore.getState().clearMessages();
          }
        }

        setHistorySelected([key]);
        setHistoryOpen(false);          // 载入后收起抽屉，直接看对话
        message.success({ content: t('historyLoaded'), key: 'history' });
        // 大文件只载入前一段：单独一条警告，别让人以为对话少了
        if (result.truncated) {
          message.warning({
            content: t('historyTruncated', {
              loaded: toMB(new Blob([result.content || '']).size),
              total: toMB(result.total_size || 0),
            }),
            key: 'historyTrunc',
            duration: 6,
          })
        }
      } catch (e: unknown) {
        console.error(t('errorLoad'), e);
        const err = e as { response?: { data?: { detail?: string } }; message?: string };
        message.error({ content: err?.response?.data?.detail || err?.message || t('errorLoad'), key: 'history' });
      }
    }
  }, [parseHistoryContent, companionMode, t]);

  // 点击历史文件：面板里还有对话时先确认，再替换
  const showBigPreviewRef = useRef<(n: TreeNode) => void>(() => {})

  /** 真正载入某条历史（会替换当前对话）：只有「⋯ → 打开」和预览里的「打开」走这里 */
  const loadHistoryNode = useCallback(async (node: TreeNode) => {
    const hasCurrent = useChatStore.getState().messages.length > 0
      || useCompanionStore.getState().companionMessages.length > 0;
    if (hasCurrent && !historyDontAsk) {
      setAskAgain(false);
      setPendingHistoryNode(node);
      return;
    }
    await openHistoryNode(node);
  }, [openHistoryNode, historyDontAsk]);

  // 单击只预览：先看清内容再决定要不要替换当前对话
  const handleHistorySelect = useCallback((selectedKeys: React.Key[], info: { node: TreeNode }) => {
    if (historyBatchMode) return;   // 批量模式下点行不载入也不预览，只由复选框接管
    const node = info.node as TreeNode;
    const key = node.key || (selectedKeys.length > 0 ? String(selectedKeys[0]) : '');
    if (!node.isLeaf || !key) return;
    showBigPreviewRef.current({ ...node, key });
  }, [historyBatchMode]);

  // 删除历史文件或目录
  const handleHistoryDelete = useCallback(async (path: string) => {
    try {
      const msg = await historyApi.deleteHistoryFile(path);
      message.success(msg || t('deleted'));
      await loadHistoryTree();
    } catch (e: unknown) {
      console.error(t('deleteFailed'), e);
      const err = e as { response?: { data?: { detail?: string } }; message?: string };
      message.error(err?.response?.data?.detail || err?.message || t('deleteFailed'));
    }
  }, [loadHistoryTree, t]);

  // 拖右边缘改宽度：拖拽中只更新 state，松手才落盘（避免在 setState 里写 localStorage）
  const startHistoryResize = useCallback((e: React.MouseEvent) => {
    e.preventDefault()
    historyDragRef.current = { startX: e.clientX, startW: historyWidth, last: historyWidth }
  }, [historyWidth])

  useEffect(() => {
    const onMove = (e: MouseEvent) => {
      const drag = historyDragRef.current
      if (!drag) return
      const max = Math.max(280, window.innerWidth - 80)
      const next = Math.min(Math.max(drag.startW + (e.clientX - drag.startX), 280), max)
      drag.last = next
      setHistoryWidth(next)
    }
    const onUp = () => {
      const drag = historyDragRef.current
      if (!drag) return
      historyDragRef.current = null
      try { window.localStorage.setItem('smartkb_history_drawer_width', String(drag.last)) } catch { /* 隐私模式忽略 */ }
    }
    window.addEventListener('mousemove', onMove)
    window.addEventListener('mouseup', onUp)
    return () => {
      window.removeEventListener('mousemove', onMove)
      window.removeEventListener('mouseup', onUp)
    }
  }, [])

  // 窗口尺寸变化时重新夹取：窄屏铺满，宽屏不低于 280 且留出可视区
  useEffect(() => {
    const onResize = () => {
      setIsWide(window.innerWidth >= 1200)
      if (window.innerWidth < 768) { setHistoryWidth(window.innerWidth); return }
      setHistoryWidth(prev => Math.min(Math.max(prev, 280), Math.max(280, window.innerWidth - 80)))
    }
    window.addEventListener('resize', onResize)
    return () => window.removeEventListener('resize', onResize)
  }, [])

  const handleOpenHistory = useCallback(() => {
    if (window.innerWidth >= 1200) {
      // 宽屏：侧栏是常驻的，按钮变成"显示/收起"
      setHistorySideOpen((v) => { localStorage.setItem('chat:history:side', v ? '0' : '1'); return !v });
      loadHistoryTree();
      return;
    }
    setHistoryOpen(true);
    setHistoryQuery('');
    setHistoryHits([]);
    setHistoryOnlyToday(false);
    exitHistoryBatch();
    loadHistoryTree();
  }, [loadHistoryTree, exitHistoryBatch]);

  // 对话落盘后自动刷新历史列表：否则新对话要等用户手动点刷新才出现
  useEffect(() => {
    let timer: number | undefined
    const onSaved = () => {
      window.clearTimeout(timer)
      timer = window.setTimeout(() => {
        void loadHistoryTree(true)
        // 新对话按日期归组：最新一组若被收起，刷新了也看不见，顺手展开
        const d = new Date()
        const today = `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`
        const key = `group:${today}`
        setHistoryExpanded((prev) => (prev.includes(key) ? prev : [key, ...prev]))
      }, 600)
    }
    window.addEventListener('chat:history-saved', onSaved)
    return () => {
      window.removeEventListener('chat:history-saved', onSaved)
      window.clearTimeout(timer)
    }
  }, [loadHistoryTree])

  // 宽屏侧栏是常驻的：进来就该有数据，不能等用户点「历史记录」或刷新才加载
  useEffect(() => {
    if (isWide && historySideOpen) void loadHistoryTree()
  }, [isWide, historySideOpen, loadHistoryTree])

  // 悬浮预览：懒读开头一段并缓存，避免"只想看一眼"却把当前对话换掉
  const onHoverPreview = useCallback(async (node: TreeNode, open: boolean) => {
    if (!open) { setHoverPreview(null); return }
    const path = node.key
    if (!path) return
    const cached = previewCacheRef.current[path]
    if (cached !== undefined) { setHoverPreview({ key: path, text: cached }); return }
    try {
      const res = await historyApi.previewHistory(path, 300)
      const text = res.preview || t('historyEmptyPreview')
      previewCacheRef.current[path] = text
      setHoverPreview({ key: path, text })
    } catch {
      setHoverPreview({ key: path, text: t('historyEmptyPreview') })
    }
  }, [t]);

  const showBigPreview = useCallback(async (node: TreeNode) => {
    setPreviewNode(node)
    setPreviewText('')
    setPreviewAttachments([])
    setPreviewLoading(true)
    try {
      const res = await historyApi.previewHistory(node.key, 2000)
      setPreviewAttachments(res.attachments || [])
      setPreviewText(res.preview || t('historyEmptyPreview'))
    } catch (e: unknown) {
      const err = e as { response?: { data?: { detail?: string } } }
      setPreviewText(err?.response?.data?.detail || t('errorLoad'))
    } finally {
      setPreviewLoading(false)
    }
  }, [t]);

  showBigPreviewRef.current = (n: TreeNode) => { void showBigPreview(n) }

  // 行内 ⋯ 菜单的动作分发
  const handleHistoryAction = useCallback(async (action: string, node: TreeNode) => {
    const path = node.key
    if (!path) return
    if (action === 'open') { await loadHistoryNode(node); return }
    if (action === 'preview') { void showBigPreview(node); return }
    if (action === 'rename') { setRenameNode(node); setRenameValue(node.title || ''); return }
    if (action === 'del') { setDeleteNode(node); return }
    try {
      const file = await historyApi.readHistoryFile(path)
      if (file.truncated && (action === 'copy' || action === 'download')) {
        message.warning(t('historyDownloadTruncated', { loaded: toMB(new Blob([file.content || '']).size) }), 6)
      }
      if (action === 'copy') {
        await navigator.clipboard.writeText(file.content || '')
        message.success(t('copied'))
        return
      }
      if (action === 'download') {
        const blob = new Blob([file.content || ''], { type: 'text/markdown;charset=utf-8' })
        downloadBlob(blob, file.filename || node.filename || 'history.md')
        return
      }
    } catch (e: unknown) {
      const err = e as { response?: { data?: { detail?: string } }; message?: string }
      message.error(err?.response?.data?.detail || err?.message || t('errorLoad'))
    }
  }, [handleHistorySelect, showBigPreview, t]);

  const doRenameHistory = useCallback(async () => {
    const node = renameNode
    if (!node) return
    const title = renameValue.trim()
    if (!title) { message.warning(t('historyRenamePh')); return }
    try {
      await historyApi.renameHistoryTitle(node.key, title)
      message.success(t('historyRenamed'))
      setRenameNode(null)
      delete previewCacheRef.current[node.key]
      await loadHistoryTree()
    } catch (e: unknown) {
      const err = e as { response?: { data?: { detail?: string } }; message?: string }
      message.error(err?.response?.data?.detail || err?.message || t('errorSave'))
    }
  }, [renameNode, renameValue, loadHistoryTree, t]);

  useEffect(() => {
    messagesEndRef.current?.scrollIntoView({ behavior: 'smooth' })
  }, [messages, currentText])

  // 提交对话到指定任务
  const submitToTask = useCallback(async (task: TaskInfo) => {
    const msgs = useChatStore.getState().messages;
    const content = msgs.map(m =>
      `**${m.role === 'user' ? t('you') : t('assistant')}**: ${m.content}`
    ).join('\n\n---\n\n');
    if (!content.trim()) {
      message.warning(t('taskContentEmpty'));
      return;
    }
    try {
      const res = await tasksApi.submitTask(task.id, content);
      message.success(res.message);
      setTaskFilename(task.name);
      useChatStore.getState().addSystemMessage(t('submittingToTask', { name: task.name }));
    } catch (err: unknown) {
      const e = err as { response?: { data?: { detail?: string } }; message?: string };
      message.error(e?.response?.data?.detail || e?.message || t('submitFailed'));
    }
  }, [t]);

  // 检测并处理任务关键词
  const handleTaskCommand = useCallback(async (text: string): Promise<boolean> => {
    // 模式1: "提交xxx作业/任务" 或 "提交xxx作业：说明" → 创建作业（可选说明）
    // 现名「AI 对话作业」，历史叫法「任务」继续兼容
    const createMatch = text.match(/^提交(.+?)(?:作业|任务)(?:[：:]\s*(.*))?$/);
    if (createMatch) {
      const taskName = createMatch[1].trim();
      const taskDesc = (createMatch[2] || '').trim();
      if (!taskName) return false;
      if (curUser?.role !== 'admin' && curUser?.role !== 'teacher') {
        message.warning(t('onlyTeacherCreate'));
        return true;
      }
      try {
        const res = await tasksApi.createTask(taskName, taskDesc || undefined);
        message.success(res.message);
        const descText = taskDesc ? `（${taskDesc}）` : '';
        useChatStore.getState().addSystemMessage(t('taskCreated', { name: taskName, desc: descText }));
        return true;
      } catch (err: unknown) {
        const e = err as { response?: { data?: { detail?: string } }; message?: string };
        message.error(e?.response?.data?.detail || e?.message || t('createFailed'));
        return true;
      }
    }

    // 模式2: "提交到xxx作业" 或 "完成xxx作业" → 提交到指定名称的作业
    const submitMatch = text.match(/^(?:提交到|完成)(.+?)(?:作业|任务)$/);
    if (submitMatch) {
      const taskName = submitMatch[1].trim();
      if (!taskName) return false;
      try {
        const { tasks } = await tasksApi.getActiveTasks();
        const target = tasks.find(t => t.status === 'active' && t.name === taskName);
        if (!target) {
          message.warning(t('taskNotFound', { name: taskName }));
          return true;
        }
        await submitToTask(target);
        return true;
      } catch (err: unknown) {
        const e = err as { response?: { data?: { detail?: string } }; message?: string };
        message.error(e?.response?.data?.detail || e?.message || t('submitFailed'));
        return true;
      }
    }

    // 模式3: "完成" 或 "结束" → 提交任务（多任务时弹出选择）
    if (/^(完成|结束)$/.test(text.trim())) {
      try {
        const { tasks } = await tasksApi.getActiveTasks();
        const activeTasks = tasks.filter(t => t.status === 'active');
        if (activeTasks.length === 0) {
          message.info(t('noActiveTask'));
          return false;
        }
        if (activeTasks.length === 1) {
          // 只有一个任务，直接提交
          await submitToTask(activeTasks[0]);
          return true;
        }
        // 多个任务，弹出选择框让用户选择
        setPendingTasks(activeTasks);
        setTaskSelectOpen(true);
        return true;
      } catch (err: unknown) {
        const e = err as { response?: { data?: { detail?: string } }; message?: string };
        message.error(e?.response?.data?.detail || e?.message || t('submitFailed'));
        return true;
      }
    }
    return false;
  }, [curUser, submitToTask, t]);

  const handleSend = async () => {
    if (!input.trim() && filePaths.length === 0) return
    // 先检测是否是任务命令
    const handled = await handleTaskCommand(input);
    if (handled) {
      setInput('');
      return;
    }
    if (companionMode) {
      companionSendMsg(input, filePaths, contextEnhance)
    } else {
      sendMessage(input)
    }
    setInput('')
    // 发送后刷新当日用量
    chatApi.getUsage().then(setUsage).catch(() => {})
  }

  const handleKeyDown = (e: React.KeyboardEvent) => {
    if (e.key === 'Enter' && (e.ctrlKey || e.metaKey)) {
      e.preventDefault()
      handleSend()
    }
  }

  // 文件上传 - 用 hidden input 替代 Upload 组件（避免文件累积）
  const fileInputRef = useRef<HTMLInputElement>(null);

  /** 选中文件/旋转/删除后，同时维护 chatStore 的路径和上传缓存 */
  const syncSelectedFiles = useCallback((next: File[]) => {
    const keep = new Set(next.map((f) => f.name))
    for (const f of selectedFiles) {
      if (!keep.has(f.name)) fileUploadCache.delete(f.name)
    }
    for (const f of next) fileUploadCache.set(f.name, f)
    setSelectedFiles(next)
    setFilePaths(next.map((f) => f.name))
  }, [selectedFiles, setFilePaths])

  /** 追加选择：同名文件覆盖，其余保留；超过上限只追加到 N 个 */
  const mergeSelectedFiles = useCallback((incoming: File[]) => {
    const next = [...selectedFiles]
    let hitLimit = false
    for (const file of incoming) {
      const sameName = next.findIndex((f) => f.name === file.name)
      if (sameName >= 0) {
        next[sameName] = file
        continue
      }
      if (next.length >= maxAttachments) {
        hitLimit = true
        break
      }
      next.push(file)
    }
    if (hitLimit) message.warning(t('attachmentsMax', { n: maxAttachments }))
    if (next.length !== selectedFiles.length || next.some((f, i) => f !== selectedFiles[i])) {
      syncSelectedFiles(next)
    }
  }, [selectedFiles, syncSelectedFiles, t, maxAttachments])

  const handleNativeFileSelect = (e: React.ChangeEvent<HTMLInputElement>) => {
    const fileList = e.target.files;
    if (!fileList || fileList.length === 0) return;
    mergeSelectedFiles(Array.from(fileList))
    // 清空 input，保证再次选择同一文件也能触发 onChange
    e.target.value = '';
  };

  // 处理语音输入
  const handleVoiceTranscript = useCallback((text: string) => {
    setInput((prev) => prev + text)
    inputRef.current?.focus({ preventScroll: true })
  }, [])

  // 处理摄像头拍照
  const handleCameraCapture = useCallback((file: File) => {
    mergeSelectedFiles([file]);
  }, [mergeSelectedFiles]);

  // 非图片附件用紧凑行展示：文件名 + 类型图标 + 大小，比只显示“1 个文件”可核对
  const docFiles = useMemo(
    () => selectedFiles
      .map((file, index) => ({ file, index }))
      .filter(({ file }) => !isImageFile(file)),
    [selectedFiles],
  )

  // 提取 HTML 预览
  const extractHtmlPreview = useCallback(() => {
    const fullContent = messages.map((m: Message) => m.content).join('\n');
    const match = fullContent.match(/```html\n?([\s\S]*?)\n?```/);
    if (match) {
      setPreviewHtml(match[1]);
      setShowPreview(true);
    } else if (/<!DOCTYPE html/i.test(fullContent) || /<html>/i.test(fullContent)) {
      setPreviewHtml(fullContent);
      setShowPreview(true);
    } else {
      message.info(t('noHtmlFound'));
    }
  }, [messages, t]);

  // 复制对话内容
  const handleCopy = useCallback(() => {
    const copyMsgs = companionMode ? companionMessages : messages
    if (!copyMsgs.length) { message.warning(t('noContentToCopy')); return }

    // 优先使用 DOM 选取方式复制渲染后的内容（保留完整样式，Word 友好）
    const container = messagesRef.current
    if (container && container.children.length > 0 && document.createRange) {
      try {
        const range = document.createRange()
        range.selectNodeContents(container)
        const sel = window.getSelection()
        sel?.removeAllRanges()
        sel?.addRange(range)
        const ok = document.execCommand('copy')
        sel?.removeAllRanges()
        if (ok) { message.success(t('copied')); return }
      } catch { /* 降级到 HTML clipboard */ }
    }

    // 降级方案：ClipboardItem API（text + html 双格式）
    const text = copyMsgs.map(m => `${m.role === 'user' ? '👤' : '🤖'} ${m.content}`).join('\n\n---\n\n')
    const html = copyMsgs.map(m => {
      const role = m.role === 'user' ? `👤 ${t('you')}` : `🤖 ${t('assistant')}`
      const bg = m.role === 'user' ? '#f0f5ff' : '#f6ffed'
      return `<div style="margin:8px 0;padding:10px 14px;background:${bg};border-radius:6px;border-left:3px solid ${m.role === 'user' ? '#1677ff' : '#52c41a'}">\n        <div style="font-weight:600;font-size:14px;margin-bottom:4px;color:#333">${role}</div>\n        <div style="font-size:14px;line-height:1.7;color:#1a1a1a;white-space:pre-wrap">${m.content.replace(/</g, '&lt;').replace(/>/g, '&gt;')}</div>\n      </div>`
    }).join('\n')
    if (navigator.clipboard?.write) {
      navigator.clipboard.write([
        new ClipboardItem({
          'text/plain': new Blob([text], { type: 'text/plain' }),
          'text/html': new Blob([`<div style="font-family:'Microsoft YaHei',sans-serif">${html}</div>`], { type: 'text/html' }),
        }),
      ]).then(() => message.success(t('copied')), () => message.error(t('copyFailed')))
    } else {
      const ta = document.createElement('textarea')
      ta.value = text
      ta.style.position = 'fixed'
      ta.style.opacity = '0'
      document.body.appendChild(ta)
      ta.select()
      try { document.execCommand('copy'); message.success(t('copied')) } catch { message.error(t('copyFailed')) }
      document.body.removeChild(ta)
    }
  }, [messages, companionMode, companionMessages, t]);

  // 助手模式结构化出题：提取回答末尾的 ```json:questions 块
  const extractQuestionsJson = (content: string): string => {
    const m = content.match(/```json:questions\s*([\s\S]*?)```/)
    return m ? m[1].trim() : ''
  }

  // 题块从展示文本里剥离（T3：此前 ```json:questions 以原始 JSON 代码块裸露在气泡里）
  const stripQuestionsBlock = (content: string): string =>
    content.replace(/\n*```json:questions[\s\S]*?```\s*$/, '').trimEnd()

  const handleImportQuestions = async (raw: string, msgKey?: string) => {
    let items: any[]
    try { items = JSON.parse(raw) } catch { message.error(t('importParseFail')); return }
    if (!Array.isArray(items) || items.length === 0) { message.warning(t('importNone')); return }
    setImportingQuestions(true)
    let ok = 0, fail = 0, lastErr = ''
    const newIds: number[] = []      // P2 · T4：导入成功拿到的题目 id → 「用这 N 道题组卷」
    const seen = new Set<string>()   // 批内去重：同一题（题型+题干）只入库一次
    const TYPE_ALIAS: Record<string, string> = { multi: 'multiple', judge: 'true_false', tf: 'true_false', tfq: 'true_false' }
    const TYPES = ['single', 'multiple', 'true_false', 'fill', 'short', 'essay', 'subjective']
    for (const raw of items) {
      try {
        // 归一化：兼容模型常见的 multi/judge 写法、"A. xxx" 数组选项、"正确/错误" 答案
        const it: any = { ...(raw || {}) }
        let type = String(it.type || 'single').trim().toLowerCase()
        type = TYPE_ALIAS[type] || type
        if (!TYPES.includes(type)) type = 'single'
        let answer = String(it.correct_answer ?? '').trim()
        if (type === 'true_false') {
          answer = ({ '正确': '对', '错误': '错', '是的': '对', '错': '错', '对': '对', 'true': '对', 'false': '错', 't': '对', 'f': '错' } as Record<string, string>)[answer.toLowerCase ? answer.toLowerCase() : answer] || answer
          if (answer !== '对' && answer !== '错') answer = answer.includes('错') ? '错' : '对'
        }
        let options = it.options
        if (Array.isArray(options)) {
          if (type === 'true_false' || type === 'fill' || type === 'short') options = {}
          else {
            const map: Record<string, string> = {}
            options.forEach((op: any, idx: number) => {
              const m = String(op ?? '').match(/^\s*([A-Ha-h])[.、．]\s*([\s\S]*)$/)
              if (m) map[m[1].toUpperCase()] = m[2].trim()
              else map[String.fromCharCode(65 + idx)] = String(op ?? '')
            })
            options = map
          }
        } else if (options == null) options = {}
        const questionText = String(it.question_text || '').trim()
        if (!questionText) { fail++; lastErr = lastErr || i18n.t('chat:asstImportEmptyStem'); continue }
        const dupeKey = `${type}|${questionText}`
        if (seen.has(dupeKey)) continue
        seen.add(dupeKey)
        const impResp = await apiClient.post('/api/questions/import', {
          type,
          question_text: questionText,
          options,
          correct_answer: answer,
          explanation: String(it.explanation || ''),
          knowledge_points: String(it.knowledge_points || ''),
          difficulty: ['easy', 'medium', 'hard'].includes(it.difficulty) ? it.difficulty : 'medium',
          source: 'ai',
        })
        const newId = Number(impResp?.data?.id)
        if (newId) newIds.push(newId)
        ok++
      } catch (e: any) {
        fail++
        lastErr = String(e?.response?.data?.detail || e?.message || '')
      }
    }
    setImportingQuestions(false)
    if (ok) {
      message.success(t('importDone', { ok }) + (fail ? t('importFailSuffix', { fail }) : ''))
      // 已导入的消息标记为「已导入」并禁用按钮：防手滑连点重复入库
      if (msgKey) {
        setImportedQuestionKeys((prev) => new Set(prev).add(msgKey))
        if (newIds.length) setImportedQuestionIds((prev) => ({ ...prev, [msgKey]: [...(prev[msgKey] || []), ...newIds] }))
      }
    } else message.error(t('importFailed') + (lastErr ? `：${lastErr}` : ''))
  }

  // ── P2 · T4：用已导入的题目一键组卷（建草稿卷 → 跳到组卷编辑页）──
  const handleComposeFromQuestions = async (ids: number[]) => {
    if (!ids.length) return
    try {
      const now = new Date()
      const pad = (n: number) => String(n).padStart(2, '0')
      const stamp = `${pad(now.getMonth() + 1)}-${pad(now.getDate())} ${pad(now.getHours())}:${pad(now.getMinutes())}`
      const title = t('asstComposeTitle', { time: stamp })
      const created = await examsApi.createExam({ title, duration: 40, total_score: 100, target_scope: 'teacher_classes' })
      await examsApi.addQuestionsToExam(created.exam_id, ids)
      message.success(t('asstComposeOk', { n: ids.length }))
      navigate(`/exam-compose/${created.exam_id}`)
    } catch (e: any) {
      const detail = e?.response?.data?.detail || e?.message || t('asstUnknownError')
      message.error(t('asstComposeFail', { detail }))
    }
  }

  // ── P2 · T4：存为「我的网页」资源 / 下载 Markdown / 导出 Word ──
  const artifactTitleOf = (content: string): string => {
    const fallback = t('asstArtifactDefaultTitle')
    const first = (content.split('\n').find((l) => l.trim()) || fallback)
    return first.replace(/^#+\s*/, '').replace(/[*`]/g, '').trim().slice(0, 24) || fallback
  }
  const openArtifactModal = (key: string, content: string) => {
    const dTitle = artifactTitleOf(content)
    setArtifactDraft({ key, title: dTitle, content, kind: /试卷|试题|测验|练习/.test(dTitle) ? 'paper' : 'lesson_plan' })
  }
  const submitArtifact = async () => {
    if (!artifactDraft) return
    setArtifactBusy(true)
    try {
      const res = await companionApi.saveArtifact({ title: artifactDraft.title, content_md: artifactDraft.content, kind: artifactDraft.kind })
      setSavedArtifactKeys((prev) => new Set(prev).add(artifactDraft.key))
      setArtifactDraft(null)
      message.success(t('asstSavedTo', { name: res.filename }))
    } catch (e: any) {
      message.error(t('asstSaveFail', { detail: e?.response?.data?.detail || e?.message || '' }))
    } finally { setArtifactBusy(false) }
  }
  const downloadMarkdown = (title: string, content: string) => {
    try { downloadBlob(new Blob([content], { type: 'text/markdown;charset=utf-8' }), (title || t('asstArtifactDefaultTitle')) + '.md') }
    catch { message.error(t('asstDownloadFail')) }
  }
  const exportDocx = async (title: string, content: string) => {
    try { const blob = await companionApi.exportArtifactDocx({ title, content_md: content }); downloadBlob(blob, (title || t('asstArtifactDefaultTitle')) + '.docx') }
    catch (e: any) { message.error(t('asstDocxFail', { detail: e?.message || '' })) }
  }

  // ── P2 · T5：助教模板（{{占位符}} → 小表单填充）──
  const tplPlaceholders = (body: string): string[] => {
    const out: string[] = []
    const re = /\{\{\s*([^{}]{1,20}?)\s*\}\}/g
    let m: RegExpExecArray | null
    while ((m = re.exec(body))) { if (!out.includes(m[1])) out.push(m[1]) }
    return out
  }
  // 模板标题应只是纯文本（占位符写在正文里）。历史/脏数据里标题带 {{…}} 时，展示层兜底剥掉，
  // 免得按钮/列表里露出原始花括号（如「教案 · {{课题}}」→「教案」）。
  const cleanTplTitle = (title: string): string => {
    const cleaned = String(title || '')
      .replace(/\{\{\s*[^{}]{1,20}?\s*\}\}/g, '')
      .replace(/[\s·\-—_:：,，]+$/, '')
      .trim()
    return cleaned || t('asstTplFallbackTitle')
  }
  // 模板正文预览：把 {{占位符}} 渲染成小标签（灰框里的原文 → 蓝色小标签），不再裸露花括号
  const renderTplPreview = (body: string) =>
    String(body || '').split(/(\{\{\s*[^{}]{1,20}?\s*\}\})/g).map((part, i) => {
      const m = part.match(/^\{\{\s*([^{}]{1,20}?)\s*\}\}$/)
      if (!m) return <React.Fragment key={i}>{part}</React.Fragment>
      return (
        <span key={i} style={{
          display: 'inline-block', padding: '0 6px', margin: '0 2px', borderRadius: 4,
          background: '#e6f4ff', color: '#1677ff', fontSize: 11, lineHeight: '18px',
        }}>{m[1]}</span>
      )
    })
  const runAssistantTemplate = (tpl: { title: string; body: string }) => {
    const ph = tplPlaceholders(tpl.body)
    if (!ph.length) { companionSendMsg(tpl.body); return }
    setTplFill({ title: cleanTplTitle(tpl.title), body: tpl.body, values: Object.fromEntries(ph.map((p) => [p, ''])) })
    setTplFillSuggest({})
    assistantApi.suggestTemplateFill(tpl.body)
      .then((d) => setTplFillSuggest(d.suggestions || {}))
      .catch(() => { /* 推荐失败不影响手填 */ })
  }
  const submitTplFill = () => {
    if (!tplFill) return
    // 有占位符没填就不发（否则会把原始 {{姓名}} 原样发给模型）
    const missing = Object.keys(tplFill.values).filter((k) => !(tplFill.values[k] || '').trim())
    if (missing.length) { message.warning(t('asstTplFillNeed', { names: missing.join(' / ') })); return }
    const text = tplFill.body.replace(/\{\{\s*([^{}]{1,20}?)\s*\}\}/g, (_s: string, k: string) => (tplFill.values[k] || '').trim() || `{{${k}}}`)
    setTplFill(null)
    setTplFillSuggest({})
    companionSendMsg(text)
  }
  const handleAiWriteTemplate = async () => {
    const idea = tplIdea.trim()
    if (!idea) { message.warning(t('asstTplAiNeedIdea')); return }
    setTplAiBusy(true)
    try {
      const res = await assistantApi.suggestAssistantTemplate(idea)
      setTplDraft({ title: res.title || '', body: res.body || '' })
      message.success(t('asstTplAiDone'))
    } catch (e: any) {
      message.error(e?.response?.data?.detail || e?.message || t('asstTplAiFail'))
    } finally { setTplAiBusy(false) }
  }
  const saveAssistantTemplates = async (list: { title: string; body: string }[]): Promise<boolean> => {
    try {
      const res = await assistantApi.putAssistantTemplates(list)
      setAssistantTemplates(res.templates || [])
      return true
    } catch (e: any) { message.error(e?.response?.data?.detail || t('asstTplSaveFail')); return false }
  }

  // 判断是否处于流式状态（普通模式或学伴模式）
  const isAnyStreaming = companionMode ? companionIsStreaming : isStreaming
  const activeMessages = companionMode ? companionMessages : messages
  const ICON_BTN: React.CSSProperties = { width: 22, minWidth: 22, height: 22, padding: 0 }

  // 空态随机样例：从词库抽 4 条，刷新/切语言才重抽，避免每次渲染都在跳
  const samplePrompts = useMemo(() => {
    const raw = t('emptySamples', { returnObjects: true }) as unknown
    const pool = Array.isArray(raw) ? (raw as string[]) : []
    const copy = [...pool]
    for (let i = copy.length - 1; i > 0; i--) {
      const j = Math.floor(Math.random() * (i + 1))
      ;[copy[i], copy[j]] = [copy[j], copy[i]]
    }
    return copy.slice(0, 4)
  }, [i18n.language])   // eslint-disable-line react-hooks/exhaustive-deps

  const historyContent = (
    <>
        {/* 右边缘拖拽改宽度；窄屏铺满时不显示 */}
        {historyOpen && historyWidth < window.innerWidth - 1 && (
          <div
            onMouseDown={startHistoryResize}
            title={t('historyResizeHint')}
            style={{
              position: 'fixed', left: historyWidth - 4, top: 0,
              width: 8, height: '100vh', cursor: 'col-resize', zIndex: 1001,
            }}
          >
            <span style={{
              position: 'absolute', top: '50%', left: 3, transform: 'translateY(-50%)',
              width: 2, height: 36, borderRadius: 1, background: 'var(--border-color-secondary)',
            }} />
          </div>
        )}

        {/* 工具条吸顶：列表一长就不怕按钮滚出视野 */}
        <div className="hist-toolbar">
        <Space orientation="vertical" size={8} style={{
          width: '100%', marginBottom: 10,
          position: 'sticky', top: 0, zIndex: 2,
          background: 'var(--bg-container)', paddingTop: 10, paddingBottom: 6,
        }}>
          <div style={{ display: 'flex', alignItems: 'center', gap: 2 }}>
            <Input
              allowClear
              size="small"
              style={{ flex: 1, minWidth: 0 }}
              prefix={<SearchOutlined style={{ fontSize: 12, color: 'var(--text-tertiary)' }} />}
              placeholder={t('historySearchPlaceholder')}
              value={historyQuery}
              onChange={(e) => { setHistoryQuery(e.target.value); if (!e.target.value) setHistoryHits([]) }}
              onPressEnter={() => { void runHistoryContentSearch() }}
            />
            {isWide && historySideOpen && (
              <Tooltip title={t('historyCollapsePanel')} placement="left">
                <Button type="text" size="small" style={{ ...ICON_BTN, flex: '0 0 auto', color: 'var(--text-tertiary)' }}
                  onClick={() => { setHistorySideOpen(false); localStorage.setItem('chat:history:side', '0') }}>
                  <LeftOutlined />
                </Button>
              </Tooltip>
            )}
          </div>
          <Space size={2} wrap={false}>
            <span style={{ display: 'inline-flex', gap: 4, flexShrink: 0 }}>
              {[
                { k: false, label: t('historyRangeAll') },
                { k: true, label: t('historyRangeToday') },
              ].map((it) => {
                const on = historyOnlyToday === it.k
                return (
                  <span key={String(it.k)} onClick={() => setHistoryOnlyToday(it.k)}
                    style={{
                      fontSize: 14, padding: '1px 8px', borderRadius: 999, cursor: 'pointer', lineHeight: '20px',
                      border: '1px solid ' + (on ? 'transparent' : 'var(--border-color)'),
                      background: on ? 'var(--primary-color-bg, #e6f4ff)' : 'transparent',
                      color: on ? 'var(--primary-color, #1677ff)' : 'var(--text-secondary)',
                    }}>{it.label}</span>
                )
              })}
            </span>
            <Tooltip title={t('historyRefresh')}>
              <Button size="small" type="text" style={ICON_BTN} icon={<ReloadOutlined />} onClick={() => { void loadHistoryTree() }} />
            </Tooltip>
            <Tooltip title={t(historyAllExpanded ? 'historyCollapseAll' : 'historyExpandAll')}>
              <Button size="small" type="text" style={ICON_BTN}
                icon={historyAllExpanded ? <UpOutlined /> : <DownOutlined />}
                onClick={() => setHistoryExpanded(historyAllExpanded ? [] : historyView.map(g => g.key))} />
            </Tooltip>
            <Tooltip title={t(historyBatchMode ? 'historyBatchExit' : 'historyBatchMode')}>
              <Button size="small" style={ICON_BTN} type={historyBatchMode ? 'primary' : 'text'} icon={<CheckOutlined />}
                onClick={() => { if (historyBatchMode) exitHistoryBatch(); else setHistoryBatchMode(true) }} />
            </Tooltip>
          </Space>
        </Space>
        </div>
        <div className="hist-scroll">

        {historyLoading && historyView.length === 0 && (
          <div style={{ padding: '6px 4px' }}>
            {[92, 70, 84, 62, 88, 74].map((w, i) => (
              <div key={i} style={{ padding: '8px 6px', marginBottom: 6, borderRadius: 8, background: 'var(--bg-layout)' }}>
                <div style={{ width: `${w}%`, height: 10, borderRadius: 4, background: 'var(--border-color)' }} />
                <div style={{ width: '42%', height: 8, marginTop: 6, borderRadius: 4, background: 'var(--border-color)' }} />
              </div>
            ))}
          </div>
        )}
        <Spin spinning={historySearching || (historyLoading && historyView.length > 0)}>
          {historyView.length > 0 ? (
            <div style={{ padding: '2px 0' }}>
              {historyView.map((group, gi) => {
                const kids = (group.children || []).filter((c) => c.isLeaf && c.key)
                const gYear = String((kids[0] && kids[0].date) || '').slice(0, 4)
                const prevGroup = gi > 0 ? historyView[gi - 1] : null
                const prevYear = String(((prevGroup?.children || []).find((c) => c.isLeaf)?.date) || '').slice(0, 4)
                const showYear = !!gYear && gYear !== prevYear
                const opened = historyExpanded.includes(group.key!)
                const dates = Array.from(new Set(kids.map((c) => c.date || '').filter(Boolean)))
                const checkedN = kids.filter((c) => historyCheckedSet.has(c.key!)).length
                return (
                  <div key={group.key}>
                    {showYear && <div className="hist-year">{t('historyYearLabel', { year: gYear })}</div>}
                    <div className="hist-row hist-group" onClick={() => setHistoryExpanded(
                      opened ? historyExpanded.filter((k) => k !== group.key) : [...historyExpanded, group.key!])}>
                      {historyBatchMode && (
                        <span onClick={(e) => e.stopPropagation()} style={{ display: 'flex' }}>
                          <Checkbox checked={kids.length > 0 && checkedN === kids.length}
                            indeterminate={checkedN > 0 && checkedN < kids.length}
                            onChange={() => toggleHistoryGroup(group)} />
                        </span>
                      )}
                      <span style={{ width: 12, flexShrink: 0, display: 'flex', alignItems: 'center', color: 'var(--text-tertiary)' }}>
                        {opened ? <DownOutlined style={{ fontSize: 10 }} /> : <RightOutlined style={{ fontSize: 10 }} />}
                      </span>
                      <span className="hist-title" style={{ fontSize: 14, color: 'var(--text-secondary)' }}>{group.title}</span>
                      <span style={{ fontSize: 14, color: 'var(--text-tertiary)', flexShrink: 0 }}>{group.count ?? kids.length}</span>
                      {!historyBatchMode && (
                        <span className="hist-del" onClick={(e) => e.stopPropagation()} style={{ flexShrink: 0, display: 'flex' }}>
                          <Popconfirm
                            title={dates.length > 1
                              ? t('confirmDeleteGroupDays', { count: kids.length, days: dates.length })
                              : t('confirmDeleteDirCount', { count: kids.length })}
                            onConfirm={() => handleHistoryDelete(dates[0])}>
                            <Button type="text" size="small" danger style={{ height: 22, padding: '0 2px' }} icon={<DeleteOutlined />} />
                          </Popconfirm>
                        </span>
                      )}
                    </div>
                    {opened && kids.map((node) => {
                      const fname = (node.filename || node.title || '') as string
                      const isCompanion = fname.startsWith('companion_')
                      const isAssistant = fname.startsWith('assistant_')
                      const isTask = fname.startsWith('task_')
                      return (
                        <div key={node.key} className="hist-row hist-leaf"
                          onClick={() => { if (!historyBatchMode) showBigPreviewRef.current(node) }}>
                          {historyBatchMode && (
                            <span onClick={(e) => e.stopPropagation()} style={{ display: 'flex' }}>
                              <Checkbox checked={historyCheckedSet.has(node.key!)} onChange={() => toggleHistoryCheck(node.key!)} />
                            </span>
                          )}
                          <div style={{ flex: '1 1 auto', minWidth: 0 }}>
                            <div className="hist-title" title={node.title}>{node.title}</div>
                            <div className="hist-sub">
                              <span style={{
                                width: 6, height: 6, borderRadius: 3, flexShrink: 0,
                                background: isAssistant ? '#13a8a8' : isCompanion ? '#722ed1' : isTask ? '#1677ff' : 'var(--border-color)',
                              }} />
                              <span>{historyMeta(node)}</span>
                            </div>
                          </div>
                          {!historyBatchMode && (
                            <Dropdown trigger={['click']} menu={{
                              items: [
                                { key: 'open', icon: <HistoryOutlined />, label: t('historyOpen') },
                                { key: 'preview', icon: <EyeOutlined />, label: t('historyPreview') },
                                { key: 'copy', icon: <CopyOutlined />, label: t('copy') },
                                { key: 'download', icon: <DownloadOutlined />, label: t('historyDownload') },
                                { key: 'rename', icon: <EditOutlined />, label: t('historyRename') },
                                { type: 'divider' },
                                { key: 'del', danger: true, icon: <DeleteOutlined />, label: t('delete') },
                              ],
                              onClick: ({ key }) => { void handleHistoryAction(key as string, node) },
                            }}>
                              <Button type="text" size="small" className="hist-more"
                                onClick={(e) => e.stopPropagation()}
                                style={{ height: 22, width: 22, minWidth: 22, padding: 0, flexShrink: 0 }}
                                icon={<MoreOutlined />} />
                            </Dropdown>
                          )}
                        </div>
                      )
                    })}
                  </div>
                )
              })}
            </div>
          ) : (
            <Typography.Text type="secondary">
              {historyQuery || historyOnlyToday || historyHits.length > 0 ? t('noHistoryMatch') : t('noHistory')}
            </Typography.Text>
          )}
        </Spin>

        {historyBatchMode && (
          <div style={{
            position: 'sticky', bottom: 0, zIndex: 2, marginTop: 6, padding: '8px 4px 6px',
            borderTop: '1px solid var(--border-color)', background: 'var(--bg-container, #fff)',
          }}>
            <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', fontSize: 13, color: 'var(--text-secondary)' }}>
              <span>{t('historyBatchSelected', { n: historyChecked.length })}</span>
              <span style={{ display: 'inline-flex', gap: 10 }}>
                <a onClick={toggleHistoryCheckAll} style={{ color: historyVisibleLeaves.length ? 'var(--primary-color)' : 'var(--text-disabled)' }}>
                  {t('historyBatchAllShort')}
                </a>
                <a onClick={() => setHistoryChecked([])} style={{ color: historyChecked.length ? 'var(--primary-color)' : 'var(--text-disabled)' }}>
                  {t('historyBatchClearShort')}
                </a>
              </span>
            </div>
            <Button danger block size="small" icon={<DeleteOutlined />}
              style={{ marginTop: 6 }} disabled={!historyChecked.length}
              onClick={() => setBatchConfirmOpen(true)}>
              {t('historyBatchDelShort')}
            </Button>
          </div>
        )}
        </div>
    </>
  )

  return (
    <Layout className="chat-layout" style={{ height: '100%', background: token.colorBgContainer, borderRadius: 8, overflow: 'hidden' }}>
      {/* 顶部模式切换 */}
      <div className="chat-mode-bar" style={{
        padding: '8px 24px',
        borderBottom: `1px solid ${token.colorBorderSecondary}`,
        display: 'flex', alignItems: 'center', gap: 12,
        backgroundColor: token.colorBgContainer,
        backgroundImage: companionMode
          ? 'linear-gradient(90deg, rgba(102,126,234,0.10) 0%, rgba(118,75,162,0.07) 50%, rgba(102,126,234,0.05) 100%)'
          : 'none',
        transition: 'all 0.3s ease',
      }}>
        {/* 页面标识：聊天页是全高工作区，不额外压一条页头，标题并进这条模式栏 */}
        <Space size={8} style={{ marginRight: 4, flexShrink: 0 }}>
          <MessageOutlined style={{ color: 'var(--primary-color)', fontSize: 16 }} />
          <span style={{ fontSize: 15, fontWeight: 600, color: 'var(--text-primary)' }}>
            {t('pageTitle')}
          </span>
        </Space>
        <span style={{ width: 1, height: 16, background: 'var(--border-color)', flexShrink: 0 }} />

        {(curRole === 'student' || curRole === 'teacher' || curRole === 'admin') && (
          <>
            <Button
              type={companionMode ? 'primary' : 'default'}
              size="small"
              icon={<span>{companionMode ? (curRole === 'teacher' || curRole === 'admin' ? '🎓' : '🧠') : '💬'}</span>}
              onClick={() => {
                if (!companionMode) {
                  if (curRole === 'student') {
                    if (companionConfig === null) {
                      companionLoadConfig()
                    } else if (!companionConfig.enabled) {
                      message.warning(t('companionDisabled'))
                      return
                    }
                  }
                }
                setCompanionMode(!companionMode)
                if (!companionMode) {
                  // 学伴画像 / 推送推送是学生专属（教师端接口已 403）；教师只拉教学数据
                  if (curRole === 'student') {
                    companionLoadProfile()
                    companionLoadPushes()
                  } else if (curRole === 'teacher' || curRole === 'admin') {
                    companionLoadTeacherData()
                  }
                }
              }}
              style={companionMode ? { background: 'linear-gradient(135deg, #667eea, #764ba2)', borderColor: 'transparent' } : {}}
            >
              {companionMode ? (curRole === 'teacher' || curRole === 'admin' ? t('assistantMode') : t('companionMode')) : t('smartMode')}
            </Button>
            {companionMode && (
              <>
                {/* 学伴/教学助手头像 */}
                <div style={{
                  width: 28, height: 28, borderRadius: '50%',
                  background: curRole === 'teacher' || curRole === 'admin'
                    ? 'linear-gradient(135deg, #52c41a, #13c2c2)'
                    : 'linear-gradient(135deg, #667eea, #764ba2)',
                  display: 'flex', alignItems: 'center', justifyContent: 'center',
                  fontSize: 14, flexShrink: 0,
                }}>
                  {curRole === 'teacher' || curRole === 'admin' ? '🎓' : (COMPANION_AVATARS[companionConfig?.personality || 'encouraging'] || '🧠')}
                </div>
                <div className="chat-companion-id">
                  <Typography.Text strong style={{ fontSize: 14, color: curRole === 'teacher' || curRole === 'admin' ? cyan[5] : token.colorPrimary }}>
                    {curRole === 'teacher' || curRole === 'admin' ? t('assistant') : (companionConfig?.companion_name || t('companionName'))}
                  </Typography.Text>
                  <Typography.Text type="secondary" style={{ fontSize: 11, marginLeft: 6, color: '#8c7fbf' }}>
                    {curRole === 'teacher' || curRole === 'admin' ? `🎓 ${t('assistantTagline', { defaultValue: '备课 · 出题 · 批改 · 学情' })}` : (companionConfig?.personality_label || t('companionName'))}
                  </Typography.Text>
                </div>
                <div style={{ flex: 1 }} />
                <Button size="small" type="text" onClick={() => setCompanionSidebar(!companionSidebar)}
                  style={{ color: curRole === 'teacher' || curRole === 'admin' ? cyan[5] : token.colorPrimary }}>
                  {curRole === 'teacher' || curRole === 'admin' ? t('teachingData') : t('learningProfile')}
                </Button>
                {curRole === 'student' && (
                  <Button size="small" type="text" icon={<span>⚙️</span>}
                    onClick={() => navigate('/companion-settings')}
                    style={{ color: token.colorPrimary }}
                  />
                )}
              </>
            )}
          </>
        )}
        {(!curRole || (curRole !== 'student' && curRole !== 'teacher' && curRole !== 'admin')) && (
          <Typography.Text strong style={{ fontSize: 14 }}>{t('modeLabelSmart')}</Typography.Text>
        )}
      </div>

      <div className="chat-body" style={{ display: 'flex', flex: 1, overflow: 'hidden', position: 'relative' }}>
        {/* 桌面端历史侧栏：推挤布局（不遮罩），窄屏仍走抽屉 */}
        {isWide && historySideOpen && (
          <aside style={{
            width: sideW, flex: '0 0 auto', minWidth: 0, minHeight: 0, alignSelf: 'stretch', position: 'relative',
            background: token.colorBgContainer, borderRight: '1px solid var(--border-color)',
            display: 'flex', flexDirection: 'column', overflow: 'hidden',
          }}>
            <div className="chat-history-panel" style={{ flex: 1, minHeight: 0, display: 'flex', flexDirection: 'column' }}>{historyContent}</div>
            <div title={t('historyResizeHint')}
              onMouseDown={(e) => {
                e.preventDefault()
                const startX = e.clientX
                let last = sideW
                const move = (ev: MouseEvent) => {
                  last = Math.min(300, Math.max(176, sideW + ev.clientX - startX))
                  setSideW(last)
                }
                const up = () => {
                  document.removeEventListener('mousemove', move)
                  document.removeEventListener('mouseup', up)
                  localStorage.setItem('chat:history:width', String(last))
                }
                document.addEventListener('mousemove', move)
                document.addEventListener('mouseup', up)
              }}
              style={{ position: 'absolute', right: 0, top: 0, width: 6, height: '100%', cursor: 'col-resize', zIndex: 3 }} />
          </aside>
        )}
        {isWide && !historySideOpen && (
          <div style={{
            width: 52, flex: '0 0 auto', background: token.colorBgContainer, borderRight: '1px solid var(--border-color)',
            display: 'flex', flexDirection: 'column', alignItems: 'center', gap: 6, padding: '10px 0',
          }}>
            <Tooltip title={t('chatHistory')} placement="right">
              <Button type="text" onClick={() => { setHistorySideOpen(true); localStorage.setItem('chat:history:side', '1'); loadHistoryTree() }}>›</Button>
            </Tooltip>
            <Tooltip title={t('newTopic')} placement="right">
              <Button type="text" icon={<PlusOutlined />} onClick={() => {
                setSelectedFiles([])
                setFilePaths([])
                fileUploadCache.clear()
                if (companionMode) useCompanionStore.getState().clearMessages()
                else newTopic()
              }} />
            </Tooltip>
          </div>
        )}
        {/* 消息列表 */}
        <div ref={messagesRef} className="chat-messages" style={{
          flex: 1, overflow: 'auto', padding: 24,
          backgroundColor: token.colorBgLayout,
          backgroundImage: companionMode
            ? 'linear-gradient(135deg, rgba(102,126,234,0.08) 0%, rgba(118,75,162,0.05) 50%, rgba(102,126,234,0.04) 100%)'
            : 'none',
          transition: 'background 0.3s ease',
        }}>
          {activeMessages.length === 0 ? (
            companionMode ? (
              (curRole === 'teacher' || curRole === 'admin') ? (
                // ── 教师/管理员空态 ──
                <div style={{
                  textAlign: 'center', paddingTop: 60,
                  display: 'flex', flexDirection: 'column', alignItems: 'center',
                }}>
                  <div style={{
                    width: 80, height: 80, borderRadius: '50%',
                    background: 'linear-gradient(135deg, #52c41a 0%, #13c2c2 100%)',
                    display: 'flex', alignItems: 'center', justifyContent: 'center',
                    fontSize: 40, marginBottom: 16,
                    boxShadow: '0 4px 16px rgba(82,196,26,0.3)',
                  }}>
                    🎓
                  </div>
                  <Typography.Title level={4} style={{ color: cyan[5], margin: 0 }}>
                    {t('greetingTeacher')}
                  </Typography.Title>
                  <Typography.Text style={{ color: token.colorTextTertiary, marginTop: 8, maxWidth: 520, fontSize: 14 }}>
                    {t('greetingTeacherDesc')}
                  </Typography.Text>
                  <div style={{ marginTop: 20, display: 'flex', gap: 8, flexWrap: 'wrap', justifyContent: 'center' }}>
                    <Button size="small" style={{ borderColor: cyan[5], color: cyan[5] }}
                      onClick={() => companionSendMsg(t('quickPromptLessonPlan'))}
                    >
                      {t('genLessonPlan')}
                    </Button>
                    <Button size="small" style={{ borderColor: cyan[5], color: cyan[5] }}
                      onClick={() => companionSendMsg(t('quickPromptExam'))}
                    >
                      {t('genExam')}
                    </Button>
                    <Button size="small" style={{ borderColor: cyan[5], color: cyan[5] }}
                      onClick={() => companionSendMsg(t('quickPromptClassAnalysis'))}
                    >
                      {t('classAnalysis')}
                    </Button>
                    <Button size="small" style={{ borderColor: cyan[5], color: cyan[5] }}
                      onClick={() => companionSendMsg(t('quickPromptActivityPlan'))}
                    >
                      {t('activityPlan')}
                    </Button>
                  </div>
                  {/* P2 · T5：我的模板（可带 {{占位符}}，点击弹小表单） */}
                  {assistantTemplates.length > 0 && (
                    <div style={{ marginTop: 14, display: 'flex', gap: 8, flexWrap: 'wrap', justifyContent: 'center', maxWidth: 640 }}>
                      {assistantTemplates.map((tpl, idx) => (
                        <Button key={`${tpl.title}-${idx}`} size="small" style={{ borderColor: '#13a8a8', color: '#13a8a8' }}
                          onClick={() => runAssistantTemplate(tpl)}>
                          {cleanTplTitle(tpl.title)}
                        </Button>
                      ))}
                    </div>
                  )}
                  <Button size="small" type="text" style={{ marginTop: 8, color: token.colorTextTertiary }}
                    onClick={() => setTplManagerOpen(true)}>
                    {t('asstManageTemplates')}
                  </Button>
                </div>
              ) : (
                // ── 学生空态 ──
                <div style={{
                  textAlign: 'center', paddingTop: 60,
                  display: 'flex', flexDirection: 'column', alignItems: 'center',
                }}>
                  <div style={{
                    width: 80, height: 80, borderRadius: '50%',
                    background: 'linear-gradient(135deg, #667eea 0%, #764ba2 100%)',
                    display: 'flex', alignItems: 'center', justifyContent: 'center',
                    fontSize: 40, marginBottom: 16,
                    boxShadow: '0 4px 16px rgba(102,126,234,0.3)',
                  }}>
                    {COMPANION_AVATARS[companionConfig?.personality || 'encouraging'] || '🧠'}
                  </div>
                  <Typography.Title level={4} style={{ color: token.colorPrimary, margin: 0 }}>
                    {t('greetingStudent', { name: companionConfig?.companion_name || t('companionName') })}
                  </Typography.Title>
                  <Typography.Text style={{ color: token.colorTextTertiary, marginTop: 8, maxWidth: 400, fontSize: 14 }}>
                    {'<'}{companionConfig?.personality_label || t('companionName')}{'>'} {t('companionTagline', { label: '' })}
                  </Typography.Text>
                  <div style={{ marginTop: 20, display: 'flex', gap: 8, flexWrap: 'wrap', justifyContent: 'center' }}>
                    {companionProfile?.weakness?.length ? (
                      <Button size="small" type="primary" ghost
                        onClick={() => companionSendMsg(t('quickPromptReviewWeakness'))}
                      >
                        {t('reviewWeakness')}
                      </Button>
                    ) : null}
                    <Button size="small" type="primary" ghost
                      onClick={() => companionSendMsg(t('quickPromptMakePlan'))}
                    >
                      {t('makePlan')}
                    </Button>
                    <Button size="small" type="primary" ghost
                      onClick={() => companionSendMsg(t('quickPromptTodayAdvice'))}
                    >
                      {t('todayAdvice')}
                    </Button>
                  </div>
                  {companionProfile && (
                    <div style={{ marginTop: 16, display: 'flex', gap: 16, fontSize: 13, color: token.colorTextTertiary }}>
                      {companionProfile.titles?.main && (
                        <span>🏆 {companionProfile.titles.main}</span>
                      )}
                      {companionProfile.total_points !== undefined && (
                        <span>{t('pointsWithStar', { count: companionProfile.total_points })}</span>
                      )}
                      {companionProfile.streak_days > 0 && (
                        <span>🔥 {t('daysStreak', { count: companionProfile.streak_days })}</span>
                      )}
                    </div>
                  )}
                </div>
              )
            ) : (
              <div style={{
                minHeight: '100%', display: 'flex', flexDirection: 'column',
                alignItems: 'center', justifyContent: 'center', textAlign: 'center',
                color: token.colorTextTertiary,
              }}>
                <Typography.Title level={4} type="secondary" style={{ margin: 0 }}>{t('emptyChatTitle')}</Typography.Title>
                <Typography.Text type="secondary">{t('emptyChatDesc')}</Typography.Text>
                {samplePrompts.length > 0 && (
                  <>
                    <div style={{ marginTop: 28, fontSize: 13, color: token.colorTextTertiary }}>{t('emptyTryLabel')}</div>
                    <div style={{ marginTop: 10, display: 'flex', flexWrap: 'wrap', gap: 8, justifyContent: 'center', maxWidth: 640 }}>
                      {samplePrompts.map((sp) => (
                        <span key={sp} className="sample-chip"
                          onClick={() => { setInput(sp); inputRef.current?.focus({ preventScroll: true }) }}
                        >{sp}</span>
                      ))}
                    </div>
                  </>
                )}
              </div>
            )
          ) : (
          activeMessages.map((msg: { role: string; content: string; id?: string }, i: number) => {
            const isLastAssistant = companionMode && msg.role === 'assistant'
              && i === activeMessages.length - 1 && !isAnyStreaming
            const streamingThis = isAnyStreaming && i === activeMessages.length - 1 && msg.role === 'assistant'
            const isTeacherSide = curRole === 'teacher' || curRole === 'admin'
            // T3：题块按「每条助手消息」各自提取（旧实现只看最后一条 → 再问一句/载入历史按钮就消失）；
            // 解析到闭合题块就从气泡正文里剥掉，导入按钮挂在对应消息下方。
            const qJson = (companionMode && isTeacherSide && msg.role === 'assistant' && !streamingThis)
              ? extractQuestionsJson(msg.content || '') : ''
            const qKey = `q-${i}`
            const qImported = importedQuestionKeys.has(qKey)
            // P2 · T4：已导入 id（可组卷）/ 已存资源 / 长回答的动作条
            const qIds = importedQuestionIds[qKey] || []
            const aKey = `a-${i}`
            const savedArt = savedArtifactKeys.has(aKey)
            const rawText = msg.content || ''
            const canArtifact = companionMode && isTeacherSide && msg.role === 'assistant' && !streamingThis
              && rawText.trim().length >= 50 && !rawText.startsWith('❌')
            const artContent = qJson ? stripQuestionsBlock(rawText) : rawText
            const bubbleMsg = qJson
              ? ({ ...(msg as Message), content: stripQuestionsBlock(msg.content || '') } as Message)
              : (msg as Message)
            return (
            <React.Fragment key={msg.id || i}>
              <MessageBubble
                msg={bubbleMsg}
                isStreaming={isAnyStreaming && i === activeMessages.length - 1 && msg.role === 'assistant'}
                onPreviewHtml={(html) => {
                  setPreviewHtml(html);
                  setShowPreview(true);
                }}
                companionMode={companionMode}
                companionName={curRole === 'teacher' || curRole === 'admin' ? t('assistant') : (companionConfig?.companion_name || t('companionName'))}
                companionPersonality={companionConfig?.personality}
                webSearching={companionMode ? companionWebSearching : webSearching}
                showRefs={curRole === 'teacher' || curRole === 'admin'
                  || (msg as Message).references?.some((r) => r.source === 'web')}
                visibleRefs={(curRole === 'teacher' || curRole === 'admin')
                  ? (msg as Message).references
                  : (msg as Message).references?.filter((r) => r.source === 'web')}
              />
              {(isLastAssistant || qJson || qIds.length > 0 || canArtifact) && (
                <div style={{ display: 'flex', gap: 6, margin: '-8px 0 14px 46px', flexWrap: 'wrap' }}>
                  {isLastAssistant && (
                    <>
                      <Button size="small" type="text" icon={<CopyOutlined />}
                        onClick={() => {
                          navigator.clipboard?.writeText(msg.content || '')
                            .then(() => message.success(t('copied')))
                            .catch(() => message.error(t('copyFailed')))
                        }}>
                        {t('copy')}
                      </Button>
                      <Button size="small" type="text" icon={<ReloadOutlined />} onClick={() => companionRegenerate()}>
                        {t('regenerate')}
                      </Button>
                    </>
                  )}
                  {qJson && (
                    <Button size="small" type="primary" ghost
                      icon={qImported ? <CheckOutlined /> : <PlusOutlined />}
                      disabled={qImported}
                      loading={importingQuestions && !qImported}
                      onClick={() => handleImportQuestions(qJson, qKey)}>
                      {t('importToBank')}
                    </Button>
                  )}
                  {qIds.length > 0 && (
                    <Button size="small" type="primary" ghost icon={<FileOutlined />}
                      onClick={() => handleComposeFromQuestions(qIds)}>
                      {t('asstComposeBtn', { n: qIds.length })}
                    </Button>
                  )}
                  {canArtifact && (
                    <>
                      <Button size="small" type="text" icon={savedArt ? <CheckOutlined /> : <FolderOutlined />}
                        disabled={savedArt} onClick={() => openArtifactModal(aKey, artContent)}>
                        {savedArt ? t('asstSavedArtifact') : t('asstSaveArtifact')}
                      </Button>
                      <Button size="small" type="text" icon={<DownloadOutlined />}
                        onClick={() => downloadMarkdown(artifactTitleOf(artContent), artContent)}>
                        .md
                      </Button>
                      <Button size="small" type="text" icon={<FileOutlined />}
                        onClick={() => exportDocx(artifactTitleOf(artContent), artContent)}>
                        Word
                      </Button>
                    </>
                  )}
                </div>
              )}
            </React.Fragment>
            )
          })
        )}
        <div ref={messagesEndRef} />
      </div>

      {/* 学伴侧边栏：移动端浮层遮罩，点击关闭 */}
      {companionMode && companionSidebar && !isWide && (
        <div onClick={() => setCompanionSidebar(false)} style={{
          position: 'fixed', inset: 0, background: 'rgba(0,0,0,0.35)', zIndex: 49,
        }} />
      )}
      {/* 学伴侧边栏 */}
      {companionMode && companionSidebar && (
        <div className="companion-sidebar" style={{
          width: isWide ? 280 : 300, padding: 16, overflow: 'auto',
          borderLeft: isWide ? `1px solid ${token.colorBorderSecondary}` : 'none',
          backgroundColor: token.colorBgContainer,
          backgroundImage: 'linear-gradient(180deg, rgba(102,126,234,0.06) 0%, rgba(0,0,0,0) 240px)',
          position: isWide ? 'relative' : 'absolute',
          right: 0, top: 0, bottom: 0, zIndex: isWide ? 'auto' : 50,
          boxShadow: isWide ? 'none' : token.boxShadow,
        }}>
          <Typography.Text strong style={{ fontSize: 14, display: 'block', marginBottom: 12, color: curRole === 'teacher' || curRole === 'admin' ? cyan[5] : token.colorPrimary }}>
            {curRole === 'teacher' || curRole === 'admin' ? t('teachingData') : t('learningProfile')}
          </Typography.Text>

          {(curRole === 'teacher' || curRole === 'admin') ? (
            // ── 教师/管理员侧边栏 ──
            <>
              {/* 头部信息 */}
              <div style={{ display: 'flex', alignItems: 'center', gap: 10, marginBottom: 16 }}>
                <div style={{
                  width: 44, height: 44, borderRadius: '50%',
                  background: 'linear-gradient(135deg, #52c41a, #13c2c2)',
                  display: 'flex', alignItems: 'center', justifyContent: 'center',
                  fontSize: 22, flexShrink: 0,
                  boxShadow: '0 2px 8px rgba(82,196,26,0.25)',
                }}>🎓</div>
                <div>
                  <div style={{ fontWeight: 600, fontSize: 14, color: cyan[5] }}>{t('assistantMode')}</div>
                  <div style={{ fontSize: 11, color: token.colorTextTertiary }}>{t('greetingTeacherDesc')}</div>
                </div>
              </div>

              {/* 教学数据概览 */}
              {companionTeacherData ? (
                <>
                  {/* 核心指标卡片 */}
                  <div style={{
                    background: 'linear-gradient(135deg, #f0faf0, #f5fffa)',
                    borderRadius: 10, padding: 12, marginBottom: 12,
                    border: '1px solid #d9f0d9',
                  }}>
                    <div style={{ display: 'flex', justifyContent: 'space-around', textAlign: 'center' }}>
                      {companionTeacherData.total_students !== undefined && (
                        <div>
                          <div style={{ fontSize: 22, fontWeight: 700, color: token.colorSuccess }}>{companionTeacherData.total_students}</div>
                          <div style={{ fontSize: 11, color: token.colorTextTertiary }}>{t('students')}</div>
                        </div>
                      )}
                      {companionTeacherData.exam_stats && (
                        <div>
                          <div style={{ fontSize: 22, fontWeight: 700, color: token.colorPrimary }}>{companionTeacherData.exam_stats.total}</div>
                          <div style={{ fontSize: 11, color: token.colorTextTertiary }}>{t('exams')}</div>
                        </div>
                      )}
                      {companionTeacherData.total_submissions !== undefined && (
                        <div>
                          <div style={{ fontSize: 22, fontWeight: 700, color: token.colorWarning }}>{companionTeacherData.total_submissions}</div>
                          <div style={{ fontSize: 11, color: token.colorTextTertiary }}>{t('submitted')}</div>
                        </div>
                      )}
                      {companionTeacherData.rollcall_this_week !== undefined && (
                        <div>
                          <div style={{ fontSize: 22, fontWeight: 700, color: '#722ed1' }}>{companionTeacherData.rollcall_this_week}</div>
                          <div style={{ fontSize: 11, color: token.colorTextTertiary }}>{t('rollcall')}</div>
                        </div>
                      )}
                    </div>
                  </div>

                  {/* 今日概况 */}
                  <div style={{ fontSize: 12, color: token.colorTextSecondary, marginBottom: 12, lineHeight: 1.8 }}>
                    <div style={{ display: 'flex', justifyContent: 'space-between' }}>
                      <span>{t('todayChats')}</span>
                      <span style={{ fontWeight: 600 }}>{companionTeacherData.today_chat_count ?? 0} {t('times')}</span>
                    </div>
                    {companionTeacherData.teacher_grade && (
                      <div style={{ display: 'flex', justifyContent: 'space-between' }}>
                        <span>{t('grade')}</span>
                        <span style={{ fontWeight: 600 }}>{companionTeacherData.teacher_grade} {companionTeacherData.teacher_classes || ''}</span>
                      </div>
                    )}
                  </div>

                  {/* 考试状态 + 课堂互动 */}
                  <div style={{
                    background: token.colorFillQuaternary, borderRadius: 8, padding: 10,
                    border: '1px solid var(--border-color)',
                  }}>
                    {companionTeacherData.exam_stats && (
                      <div style={{ marginBottom: 8 }}>
                        <div style={{ fontSize: 11, fontWeight: 600, color: token.colorTextSecondary, marginBottom: 4 }}>📋 {t('exams')}</div>
                        <div style={{ display: 'flex', gap: 4, flexWrap: 'wrap' }}>
                          <Tag color="default" style={{ fontSize: 11 }}>{t('status.draft')} {companionTeacherData.exam_stats.draft}</Tag>
                          <Tag color="blue" style={{ fontSize: 11 }}>{t('status.published')} {companionTeacherData.exam_stats.published}</Tag>
                          <Tag color="green" style={{ fontSize: 11 }}>{t('status.ended')} {companionTeacherData.exam_stats.ended}</Tag>
                        </div>
                      </div>
                    )}
                    {(companionTeacherData.teacher_quiz_count !== undefined || companionTeacherData.teacher_poll_count !== undefined) && (
                      <div>
                        <div style={{ fontSize: 11, fontWeight: 600, color: token.colorTextSecondary, marginBottom: 4 }}>🎯 {t('activity')}</div>
                        <div style={{ display: 'flex', gap: 4, flexWrap: 'wrap' }}>
                          {companionTeacherData.teacher_quiz_count !== undefined && <Tag color="purple" style={{ fontSize: 11 }}>{t('quiz')} {companionTeacherData.teacher_quiz_count}</Tag>}
                          {companionTeacherData.teacher_poll_count !== undefined && <Tag color="orange" style={{ fontSize: 11 }}>{t('poll')} {companionTeacherData.teacher_poll_count}</Tag>}
                          {companionTeacherData.teacher_question_count !== undefined && <Tag color="cyan" style={{ fontSize: 11 }}>{t('question')} {companionTeacherData.teacher_question_count}</Tag>}
                        </div>
                      </div>
                    )}
                  </div>
                  <div style={{ marginTop: 10, fontSize: 11, color: token.colorTextTertiary, lineHeight: 1.6 }}>
                    💡 {t('assistantAutoSnapshot')}
                  </div>
                </>
              ) : (
                <div style={{ textAlign: 'center', padding: '12px 0', color: token.colorTextDescription, fontSize: 12 }}>
                  {t('loadingTeachingData')}
                </div>
              )}
            </>
          ) : (
            // ── 学生侧边栏 ──
            companionProfile && (
            <>
              <div style={{ textAlign: 'center', marginBottom: 16 }}>
                <span style={{ fontSize: 32 }}>{companionProfile.titles?.main === '初窥门径' ? '🥚' : '🏆'}</span>
                <div style={{ fontWeight: 600 }}>{companionProfile.titles?.main || t('companionName')}</div>
                <div style={{ fontSize: 12, color: token.colorTextTertiary }}>{companionProfile.total_points || 0} {t('points')}</div>
              </div>

              {/* 薄弱点 */}
              {companionProfile.weakness && companionProfile.weakness.length > 0 && (
                <div style={{ marginBottom: 16 }}>
                  <Typography.Text type="danger" style={{ fontSize: 12, fontWeight: 600 }}>{t('weaknessKnowledge')}</Typography.Text>
                  {companionProfile.weakness.slice(0, 3).map((w, i) => (
                    <div key={i} style={{
                      fontSize: 12, padding: '4px 8px', marginTop: 4,
                      background: token.colorErrorBg, borderRadius: 4,
                    }}>
                      {w.kp}
                      <span style={{ color: token.colorError, marginLeft: 4 }}>
                        {'❌'.repeat(Math.min(w.wrong_count, 3))}
                      </span>
                    </div>
                  ))}
                </div>
              )}

              {/* 考试趋势 */}
              {companionProfile.recent_exams && companionProfile.recent_exams.count > 0 && (
                <div style={{ marginBottom: 16 }}>
                  <Typography.Text style={{ fontSize: 12, fontWeight: 600 }}>{t('examTrend')}</Typography.Text>
                  <div style={{ fontSize: 12, marginTop: 4 }}>
                    {t('cpcExamAvg', { n: companionProfile.recent_exams.count })}{companionProfile.recent_exams.avg}%
                    <span style={{ marginLeft: 8, color: companionProfile.recent_exams.trend === '上升' ? '#52c41a' : companionProfile.recent_exams.trend === '下降' ? '#ff4d4f' : '#999' }}>
                      {companionProfile.recent_exams.trend === '上升' ? '📈' : companionProfile.recent_exams.trend === '下降' ? '📉' : '➡️'}
                      {companionProfile.recent_exams.trend === '上升' ? t('trendUp') : companionProfile.recent_exams.trend === '下降' ? t('trendDown') : ''}
                    </span>
                  </div>
                </div>
              )}

              {/* 连续学习 */}
              {companionProfile.streak_days > 0 && (
                <div style={{ marginBottom: 16 }}>
                  <Typography.Text style={{ fontSize: 12, fontWeight: 600 }}>{t('streakDays')}</Typography.Text>
                  <div style={{ fontSize: 20, fontWeight: 700, color: token.colorWarning }}>
                    {companionProfile.streak_days} {t('days')}
                  </div>
                </div>
              )}

              {/* 学习建议 */}
              {companionProfile.recommendation && (
                <div style={{
                  padding: 8, background: token.colorSuccessBg, borderRadius: 4,
                  fontSize: 12, marginBottom: 16,
                }}>
                  <Typography.Text style={{ color: token.colorSuccess, fontWeight: 600 }}>{t('companionAdvice')}</Typography.Text>
                  <div style={{ marginTop: 4, color: token.colorTextSecondary }}>{companionProfile.recommendation}</div>
                </div>
              )}

              {/* P2 · 学伴目标（学生自设，最多 3 个进行中） */}
              {companionGoals.filter((g) => g.status === 'active').length > 0 && (
                <div style={{ marginBottom: 16 }}>
                  <Typography.Text style={{ fontSize: 12, fontWeight: 600 }}>{t('asstGoalTitle')}</Typography.Text>
                  {companionGoals.filter((g) => g.status === 'active').slice(0, 3).map((g) => {
                    const pr = g.progress || { current: 0, target: 0, pct: 0, achieved: false, unit: '' }
                    return (
                      <div key={g.id} style={{ marginTop: 6, fontSize: 12 }}>
                        <div style={{ display: 'flex', justifyContent: 'space-between', gap: 6 }}>
                          <span style={{ overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>{g.title}</span>
                          <span style={{ color: token.colorTextTertiary }}>{pr.achieved ? t('asstGoalAchieved') : `${pr.pct}%`}</span>
                        </div>
                        <div style={{ height: 5, background: token.colorFillSecondary, borderRadius: 3, marginTop: 3 }}>
                          <div style={{ height: 5, width: `${Math.max(4, Math.min(100, pr.pct))}%`, background: pr.achieved ? '#52c41a' : token.colorPrimary, borderRadius: 3 }} />
                        </div>
                      </div>
                    )
                  })}
                  <Button size="small" type="link" style={{ padding: 0, fontSize: 12 }} onClick={() => navigate('/companion-settings')}>
                    {t('asstManageGoals')}
                  </Button>
                </div>
              )}

              {/* 推送消息 */}
              {companionUnreadCount > 0 && (
                <div
                  onClick={() => { setPushModalOpen(true); companionLoadPushes(); }}
                  style={{
                    padding: 8, background: token.colorWarningBg, borderRadius: 4,
                    fontSize: 12, cursor: 'pointer',
                    transition: 'background 0.2s',
                  }}
                  onMouseEnter={(e) => { (e.currentTarget as HTMLElement).style.background = token.colorWarningBgHover; }}
                  onMouseLeave={(e) => { (e.currentTarget as HTMLElement).style.background = token.colorWarningBg; }}
                >
                  <Typography.Text style={{ color: token.colorWarning, fontWeight: 600 }}>
                    {t('unreadMessages')}
                    <span style={{ float: 'right', fontSize: 11, fontWeight: 400, color: token.colorWarning }}>{t('viewAll')}</span>
                  </Typography.Text>
                  <div style={{ marginTop: 4, color: token.colorTextSecondary }}>
                    {t('unreadCountMessage', { count: companionUnreadCount })}
                  </div>
                </div>
              )}
            </>
          ))}
        </div>
      )}

      </div>

      {/* 输入区域 */}
      <div style={{
        padding: '12px 24px',
        borderTop: `1px solid ${token.colorBorderSecondary}`,
        backgroundColor: token.colorBgContainer,
        backgroundImage: companionMode ? 'linear-gradient(0deg, rgba(102,126,234,0.06) 0%, rgba(0,0,0,0) 120px)' : 'none',
        transition: 'all 0.3s ease',
      }}>
        <Space orientation="vertical" style={{ width: '100%' }} size={6}>
          {/* 附件预览：图片可直接手动旋转，兜底 EXIF 漏网/截屏方向 */}
          {selectedFiles.some(isImageFile) && (
            <div style={{ borderBottom: '1px solid var(--border-color)', padding: '4px 0' }}>
              <ImageRotateList
                files={selectedFiles}
                onChange={syncSelectedFiles}
                onRemove={(i) => syncSelectedFiles(selectedFiles.filter((_, j) => j !== i))}
                previewHeight={70}
                showNonImages={false}
              />
            </div>
          )}

          {/* 文档附件：文件名/类型/大小，支持单个移除 */}
          {docFiles.length > 0 && (
            <div style={{
              borderBottom: '1px solid var(--border-color)',
              padding: '4px 0',
              display: 'flex',
              flexWrap: 'wrap',
              gap: 6,
            }}>
              {docFiles.map(({ file, index }) => (
                <div
                  key={`${file.name}:${file.size}:${index}`}
                  style={{
                    display: 'flex',
                    alignItems: 'center',
                    gap: 6,
                    maxWidth: '100%',
                    padding: '4px 8px',
                    border: '1px solid var(--border-color)',
                    borderRadius: 6,
                    background: 'var(--bg-container)',
                  }}
                >
                  {getFileIcon(file.name, { fontSize: 16 })}
                  <span
                    title={file.name}
                    style={{
                      maxWidth: 260,
                      overflow: 'hidden',
                      textOverflow: 'ellipsis',
                      whiteSpace: 'nowrap',
                      fontSize: 12,
                    }}
                  >
                    {file.name}
                  </span>
                  {formatSize(file.size) && (
                    <Typography.Text type="secondary" style={{ fontSize: 11 }}>
                      {formatSize(file.size)}
                    </Typography.Text>
                  )}
                  <Button
                    size="small"
                    type="text"
                    danger
                    aria-label={t('delete')}
                    icon={<DeleteOutlined />}
                    onClick={() => syncSelectedFiles(selectedFiles.filter((_, j) => j !== index))}
                  />
                </div>
              ))}
            </div>
          )}

          {/* 隐藏的文件上传 input */}
          <input
            ref={fileInputRef}
            type="file"
            multiple
            accept=".jpg,.jpeg,.png,.gif,.bmp,.webp,.txt,.md,.pdf,.csv,.json,.html,.doc,.docx,.xls,.xlsx,.ppt,.pptx"
            onChange={handleNativeFileSelect}
            style={{ display: 'none' }}
          />

          {companionMode && (curRole === 'teacher' || curRole === 'admin') && recentPrompts.length > 0 && (
            <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap', alignItems: 'center' }}>
              <Typography.Text type="secondary" style={{ fontSize: 12 }}>{t('asstRecentPrompts')}</Typography.Text>
              {recentPrompts.map((rp) => (
                <span key={rp} className="sample-chip" style={{ fontSize: 12, padding: '3px 10px' }}
                  onClick={() => { setInput(rp); inputRef.current?.focus({ preventScroll: true }) }}>
                  {rp.length > 18 ? rp.slice(0, 18) + '…' : rp}
                </span>
              ))}
            </div>
          )}

          <Space.Compact style={{ width: '100%' }}>
            <VoiceInput
              onTranscript={handleVoiceTranscript}
              disabled={isStreaming}
            />
            <TextArea
              ref={inputRef}
              value={input}
              onChange={(e) => setInput(e.target.value)}
              onKeyDown={handleKeyDown}
              placeholder={companionMode ? (curRole === 'teacher' || curRole === 'admin' ? t('placeholderTeacher') : t('placeholderStudent', { name: companionConfig?.companion_name || t('companionName') })) : t('placeholderNormal')}
              autoSize={{ minRows: 1, maxRows: 4 }}
              disabled={isAnyStreaming}
              style={{ flex: 1 }}
            />
            {isAnyStreaming ? (
              <Button icon={<StopOutlined />} onClick={companionMode ? companionStop : stopStreaming} danger>
                {t('stop')}
              </Button>
            ) : (
              <Button
                type="primary"
                icon={<SendOutlined />}
                onClick={handleSend}
              >
                {t('send')}
              </Button>
            )}
            <Button icon={<CopyOutlined />} onClick={handleCopy} title={t('copy')} />
          </Space.Compact>

          <div style={{ display: 'flex', alignItems: 'center', gap: 6, flexWrap: 'wrap' }}>
            <Tooltip title={t('upload')}>
              <Button icon={<UploadOutlined />} size="small" onClick={() => fileInputRef.current?.click()} />
            </Tooltip>
            <Tooltip title={t('cameraInput')}>
              <Button icon={<CameraOutlined />} size="small" onClick={() => setCameraOpen(true)} />
            </Tooltip>
            {filePaths.length > 0 && (
              <>
                <Typography.Text type="secondary" style={{ fontSize: 12 }}>
                  {t('filesCountLimit', { count: filePaths.length, max: maxAttachments })}
                </Typography.Text>
                <Button type="link" size="small" danger icon={<DeleteOutlined />}
                  onClick={() => {
                    setFilePaths([]);
                    setSelectedFiles([]);
                    fileUploadCache.clear();
                  }} />
              </>
            )}
            <Tooltip title={
              <span style={{ fontSize: 12, lineHeight: 1.6 }}>
                {t('contextEnhanceTip')}
              </span>
            }>
              <Checkbox checked={contextEnhance}
                onChange={(e) => setContextEnhance(e.target.checked)}>
                {t('summary')}
              </Checkbox>
            </Tooltip>
            {hasHtmlInResponse && (
              <Button size="small" icon={<EyeOutlined />} onClick={extractHtmlPreview}>
                {t('previewHtml')}
              </Button>
            )}
            <div style={{ width: 1, height: 20, background: token.colorBorderSecondary, margin: '0 2px' }} />
            <Button size="small" icon={<PlusOutlined />} onClick={() => {
              // 清除图片预览和文件缓存
              setSelectedFiles([])
              setFilePaths([])
              fileUploadCache.clear()
              if (companionMode) {
                useCompanionStore.getState().clearMessages()
              } else {
                newTopic()
              }
            }}>
              {t('newTopic')}
            </Button>
            <Button size="small" icon={<HistoryOutlined />} onClick={handleOpenHistory}>
              {t('chatHistory')}
            </Button>
            {/* 模型接入 + 知识库选用：统一状态胶囊（学生端不显示，明细含模型名与降级原因） */}
            <AiRuntimeChips />
            <div style={{ flex: 1, minWidth: 0 }} />
            {usage && isWide && (
              <div style={{ fontSize: 12, color: token.colorTextTertiary, whiteSpace: 'nowrap' }}>
                {usage.remaining === -1 ? (
                  <span style={{ color: token.colorTextDescription }}>{t('adminUnlimited')}</span>
                ) : usage.enabled ? (
                  <span>
                    <span style={{ color: usage.remaining > 5 ? '#52c41a' : usage.remaining > 0 ? '#faad14' : '#ff4d4f', marginRight: 4 }}>●</span>
                    {t('todayUsed', { used: usage.used, max: usage.max })}
                    {usage.remaining > 0
                      ? <span style={{ marginLeft: 4, color: token.colorTextDescription }}>{t('remaining')} {usage.remaining}</span>
                      : <span style={{ marginLeft: 4, color: token.colorError, fontWeight: 600 }}>{t('usedUp')}</span>}
                  </span>
                ) : (
                  <span style={{ color: token.colorTextDescription }}>{t('rateLimitDisabled')}</span>
                )}
              </div>
            )}
          </div>
        </Space>
      </div>

      {/* 推送消息弹窗 */}
      <Modal
        open={pushModalOpen}
        onCancel={() => setPushModalOpen(false)}
        footer={null}
        width={420}
        styles={{ body: { padding: 0 } }}
      >
        <div style={{ maxHeight: 420, display: 'flex', flexDirection: 'column' }}>
          {/* 头部 */}
          <div style={{
            display: 'flex', justifyContent: 'space-between', alignItems: 'center',
            padding: '8px 12px', borderBottom: '1px solid var(--border-color)',
          }}>
            <Typography.Text strong style={{ fontSize: 14 }}>{t('pushModalTitle')}</Typography.Text>
            <Space size={4}>
              {companionPushes.length > 0 && (
                <Button type="text" size="small" icon={<CheckOutlined />}
                  onClick={async () => {
                    await companionMarkAllPushesRead();
                    setPushModalOpen(false);
                  }}
                >
                  {t('markAllRead')}
                </Button>
              )}
            </Space>
          </div>
          {/* 列表 */}
          <div style={{ flex: 1, overflow: 'auto', minHeight: 100 }}>
            {companionPushes.length === 0 ? (
              <Empty description={t('noUnread')} style={{ padding: 24 }} />
            ) : (
              <RowList
                items={companionPushes}
                renderItem={(item) => {
                  const PUSH_TYPES: Record<string, { color: string; icon: string; label: string }> = {
                    morning: { color: '#fa8c16', icon: '☀️', label: t('pushMorning') },
                    achievement: { color: '#52c41a', icon: '🏆', label: t('pushAchievement') },
                    encourage: { color: '#1677ff', icon: '💪', label: t('pushEncourage') },
                    reminder: { color: '#ff4d4f', icon: '📌', label: t('pushReminder') },
                    milestone: { color: '#722ed1', icon: '⭐', label: t('pushMilestone') },
                  }
                  const cfg = PUSH_TYPES[item.push_type] || { color: 'var(--text-tertiary)', icon: '💌', label: item.push_type_label }
                  const isUnread = !item.is_read
                  return (
                    <RowItem
                      style={{
                        padding: '8px 12px',
                        background: isUnread ? token.colorPrimaryBg : 'transparent',
                        cursor: 'default',
                      }}
                      onMouseEnter={(e) => { e.currentTarget.style.background = token.colorFillTertiary }}
                      onMouseLeave={(e) => {
                        e.currentTarget.style.background = isUnread ? token.colorPrimaryBg : 'transparent'
                      }}
                      actions={[
                        isUnread ? (
                          <Button key="read" type="text" size="small" icon={<CheckOutlined />}
                            onClick={async () => {
                              await companionMarkPushRead(item.id);
                              companionLoadPushes();
                            }}
                          />
                        ) : null,
                        <Popconfirm key="delete" title={t('deleteConfirm')} placement="left"
                          onConfirm={async () => {
                            const { deletePush } = await import('../api/companion');
                            await deletePush(item.id);
                            companionLoadPushes();
                          }}
                        >
                          <Button type="text" size="small" danger icon={<DeleteOutlined />} />
                        </Popconfirm>,
                      ].filter(Boolean)}
                      avatar={<span style={{ fontSize: 18, lineHeight: '36px' }}>{cfg.icon}</span>}
                        title={
                          <Space size={4}>
                            <Typography.Text strong={isUnread} style={{ fontSize: 13 }}>{item.title}</Typography.Text>
                            <Tag color={cfg.color} style={{ fontSize: 10, lineHeight: '16px', padding: '0 4px', border: 'none' }}>{cfg.label}</Tag>
                            {isUnread && <Tag color="blue" style={{ fontSize: 10, lineHeight: '16px', padding: '0 4px' }}>{t('pushNew')}</Tag>}
                          </Space>
                        }
                        description={
                          <div>
                            {item.content && <Typography.Text type="secondary" style={{ fontSize: 12 }}>{item.content}</Typography.Text>}
                            <br />
                            <Typography.Text type="secondary" style={{ fontSize: 11 }}>
                              {item.created_at ? new Date(item.created_at).toLocaleString('zh-CN') : ''}
                            </Typography.Text>
                          </div>
                        }
                    />
                  )
                }}
              />
            )}
          </div>
          {/* 底部 */}
          {companionPushes.length > 0 && (
            <div style={{ borderTop: '1px solid var(--border-color)', padding: '6px 12px', textAlign: 'center' }}>
              <Button type="link" size="small"
                onClick={() => { setPushModalOpen(false); navigate('/notifications') }}
              >
                {t('viewAllMessages')} <RightOutlined />
              </Button>
            </div>
          )}
        </div>
      </Modal>

      {/* 历史记录侧栏（点击文件加载到对话面板） */}
      <Drawer
        title={`📋 ${t('chatHistory')}`}
        placement="left"
        size={historyWidth}
        open={historyOpen}
        onClose={() => { setHistoryOpen(false); exitHistoryBatch(); }}
      >
        {historyContent}

      </Drawer>

      {/* 载入历史前的确认：当前对话已自动存盘，说清楚免得以为被删了 */}
      <Modal
        mask={{ closable: false }}
        open={!!pendingHistoryNode}
        title={t('historyReplaceTitle')}
        width={460}
        onCancel={() => setPendingHistoryNode(null)}
        footer={[
          <Button key="cancel" onClick={() => setPendingHistoryNode(null)}>{t('historyCancel')}</Button>,
          <Button key="ok" type="primary" onClick={async () => {
            const node = pendingHistoryNode;
            if (askAgain) {
              setHistoryDontAsk(true);
              try { localStorage.setItem('smartkb_chat_history_replace_tip', '0') } catch { /* 隐私模式忽略 */ }
            }
            setPendingHistoryNode(null);
            if (node) await openHistoryNode(node);
          }}>{t('historyReplaceOk')}</Button>,
        ]}
      >
        <Space orientation="vertical" size={8} style={{ width: '100%' }}>
          <Typography.Text style={{ fontSize: 13 }}>{t('historyReplaceDesc')}</Typography.Text>
          {pendingHistoryNode && (
            <Typography.Text type="secondary" style={{ fontSize: 12 }}>
              → {pendingHistoryNode.title}
            </Typography.Text>
          )}
          <Checkbox checked={askAgain} onChange={(e) => setAskAgain(e.target.checked)}>
            {t('historyDontAsk')}
          </Checkbox>
        </Space>
      </Modal>

      {/* 内容预览：不用替换当前对话就能看到开头 */}
      <Modal
        open={!!previewNode}
        width={680}
        title={<span style={{ fontSize: 14 }}>{previewNode?.title}</span>}
        onCancel={() => setPreviewNode(null)}
        footer={[
          <Button key="close" onClick={() => setPreviewNode(null)}>{t('historyCancel')}</Button>,
          <Button key="open" type="primary" icon={<HistoryOutlined />} onClick={() => {
            const node = previewNode;
            setPreviewNode(null);
            if (node) void loadHistoryNode(node);
          }}>{t('historyOpen')}</Button>,
        ]}
      >
        <Spin spinning={previewLoading}>
          <Typography.Text type="secondary" style={{ fontSize: 12, display: 'block', marginBottom: 6 }}>
            {t('historyPreviewHint')}
          </Typography.Text>
          <AttachmentStrip items={previewAttachments} thumbSize={96} />
          {/* 预览与正文同一套渲染：Markdown 表格、公式、列表都要认，
              否则 AI 排好的表格在这里只剩一堆竖线 */}
          <div className="markdown-content" style={{
            maxHeight: 420, overflow: 'auto',
            fontSize: 13, lineHeight: 1.7, padding: 10, borderRadius: 4,
            background: 'var(--bg-layout)', wordBreak: 'break-word',
          }}>
            <FormulaRenderer content={previewText} />
          </div>
        </Spin>
      </Modal>

      {/* 重命名：只改列表显示标题，不动磁盘文件名 */}
      <Modal
        mask={{ closable: false }}
        open={!!renameNode}
        width={480}
        title={t('historyRename')}
        onCancel={() => setRenameNode(null)}
        onOk={() => { void doRenameHistory() }}
        okText={t('historySave')}
        cancelText={t('historyCancel')}
      >
        <Input
          autoFocus
          maxLength={60}
          showCount
          value={renameValue}
          placeholder={t('historyRenamePh')}
          onChange={(e) => setRenameValue(e.target.value)}
        />
      </Modal>

      {/* 删除单条历史 */}
      <Modal
        mask={{ closable: false }}
        open={!!deleteNode}
        width={420}
        title={t('historyConfirmDelete')}
        onCancel={() => setDeleteNode(null)}
        okText={t('delete')}
        okButtonProps={{ danger: true }}
        cancelText={t('historyCancel')}
        onOk={async () => {
          const node = deleteNode;
          setDeleteNode(null);
          if (node) await handleHistoryDelete(node.key);
        }}
      >
        <Typography.Text style={{ fontSize: 13 }}>{deleteNode?.title}</Typography.Text>
      </Modal>

      {/* 批量删除确认：列出待删条目，避免筛选切换后误删看不见的记录 */}
      <Modal
        mask={{ closable: false }}
        open={batchConfirmOpen}
        width={460}
        title={t('historyBatchConfirmTitle')}
        okText={t('delete')}
        okButtonProps={{ danger: true, loading: batchDeleting }}
        cancelText={t('historyCancel')}
        onCancel={() => { if (!batchDeleting) setBatchConfirmOpen(false) }}
        onOk={() => { void doBatchDelete() }}
      >
        <Space orientation="vertical" size={6} style={{ width: '100%' }}>
          <Typography.Text style={{ fontSize: 13 }}>
            {t('historyBatchConfirmDesc', { n: historyChecked.length })}
          </Typography.Text>
          <div style={{
            maxHeight: 180, overflow: 'auto', padding: 8, borderRadius: 4,
            background: 'var(--bg-layout)',
          }}>
            {historyChecked.slice(0, 8).map(k => (
              <Typography.Text key={k} style={{ fontSize: 12, display: 'block' }} ellipsis>
                · {historyLeafTitles.get(k) || k}
              </Typography.Text>
            ))}
            {historyChecked.length > 8 && (
              <Typography.Text type="secondary" style={{ fontSize: 12 }}>
                {t('historyBatchMore', { n: historyChecked.length - 8 })}
              </Typography.Text>
            )}
          </div>
        </Space>
      </Modal>

      {/* 摄像头拍照 Modal */}
      <CameraCapture
        open={cameraOpen}
        onClose={() => setCameraOpen(false)}
        onCapture={handleCameraCapture}
      />

      {/* HTML 预览 Modal */}
      <Modal
        title={t('htmlPreview')}
        open={showPreview}
        onCancel={() => setShowPreview(false)}
        width="90%"
        footer={null}
        destroyOnHidden
      >
        <iframe
          srcDoc={previewHtml}
          style={{ width: '100%', height: '70vh', border: 'none' }}
          title={t('htmlPreview')}
          sandbox="allow-scripts allow-same-origin"
        />
      </Modal>

      {/* 多任务选择 Modal */}
      <Modal
        title={t('selectTaskTitle')}
        open={taskSelectOpen}
        onCancel={() => setTaskSelectOpen(false)}
        footer={null}
        destroyOnHidden
      >
        <Typography.Text type="secondary" style={{ marginBottom: 16, display: 'block' }}>
          {t('selectTaskDesc')}
        </Typography.Text>
        <Space orientation="vertical" style={{ width: '100%' }}>
          {pendingTasks.map(task => (
            <Card
              key={task.id}
              size="small"
              hoverable
              onClick={async () => {
                setTaskSelectOpen(false);
                await submitToTask(task);
              }}
              style={{ cursor: 'pointer' }}
            >
              <Space align="center">
                <SendOutlined style={{ fontSize: 18, color: token.colorPrimary }} />
                <div>
                  <Typography.Text strong>{task.name}</Typography.Text>
                  {task.description && (
                    <Typography.Paragraph
                      ellipsis={{ rows: 1 }}
                      style={{ margin: 0, fontSize: 12, color: token.colorTextTertiary, maxWidth: 260 }}
                    >
                      {task.description}
                    </Typography.Paragraph>
                  )}
                  <Typography.Text type="secondary" style={{ fontSize: 12 }}>
                    {t('creator')}: {task.creator} ｜ {t('submitted')}: {task.submissions?.length || 0} {t('people')}
                  </Typography.Text>
                </div>
              </Space>
            </Card>
          ))}
        </Space>
      </Modal>

      {/* P2 · T4：存为资源（填标题） */}
      <Modal
        open={!!artifactDraft}
        title={t('asstArtifactModalTitle')}
        okText={t('asstSave')} cancelText={t('asstCancel')}
        confirmLoading={artifactBusy}
        onOk={submitArtifact}
        onCancel={() => { if (!artifactBusy) setArtifactDraft(null) }}
      >
        {artifactDraft && (
          <Space orientation="vertical" style={{ width: '100%' }}>
            <Typography.Text type="secondary" style={{ fontSize: 12 }}>
              {t('asstArtifactModalDesc')}
            </Typography.Text>
            <Input value={artifactDraft.title} maxLength={40} showCount
              onChange={(e) => setArtifactDraft({ ...artifactDraft, title: e.target.value })} placeholder={t('asstArtifactTitlePlaceholder')} />
            <div style={{ display: 'flex', gap: 8, alignItems: 'center' }}>
              <span style={{ fontSize: 12, color: token.colorTextTertiary }}>{t('asstArtifactKind')}</span>
              <select value={artifactDraft.kind}
                onChange={(e) => setArtifactDraft({ ...artifactDraft, kind: e.target.value })}
                style={{ padding: '3px 8px', borderRadius: 6, border: `1px solid ${token.colorBorder}`, background: token.colorBgContainer, color: token.colorText }}>
                <option value="lesson_plan">{t('asstKindLessonPlan')}</option>
                <option value="activity">{t('asstKindActivity')}</option>
                <option value="paper">{t('asstKindPaper')}</option>
                <option value="other">{t('asstKindOther')}</option>
              </select>
            </div>
          </Space>
        )}
      </Modal>

      {/* P2 · T5：模板占位符填充 */}
      <Modal
        open={!!tplFill}
        title={tplFill ? t('asstTplFillTitle', { title: tplFill.title }) : ''}
        okText={t('asstSend')} cancelText={t('asstCancel')}
        onOk={submitTplFill}
        onCancel={() => { setTplFill(null); setTplFillSuggest({}) }}
      >
        {tplFill && (
          <Space orientation="vertical" style={{ width: '100%' }}>
            {Object.keys(tplFill.values).map((k) => (
              <div key={k}>
                <div style={{ fontSize: 12, color: token.colorTextSecondary, marginBottom: 4 }}>{k}</div>
                <Input value={tplFill.values[k]}
                  onChange={(e) => setTplFill({ ...tplFill, values: { ...tplFill.values, [k]: e.target.value } })}
                  placeholder={t('asstTplFillPlaceholder', { name: k })} />
                {(tplFillSuggest[k] || []).length > 0 && (
                  <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap', marginTop: 5 }}>
                    {(tplFillSuggest[k] || []).map((v) => (
                      <span key={v} className="sample-chip" style={{ fontSize: 12, padding: '2px 10px' }}
                        onClick={() => setTplFill({ ...tplFill, values: { ...tplFill.values, [k]: v } })}>
                        {v}
                      </span>
                    ))}
                  </div>
                )}
              </div>
            ))}
          </Space>
        )}
      </Modal>

      {/* P2 · T5：模板管理（新建 / 删除；支持 {{占位符}}） */}
      <Modal
        open={tplManagerOpen}
        title={t('asstTplManagerTitle')}
        footer={null} width={620}
        onCancel={() => setTplManagerOpen(false)}
      >
        <Space orientation="vertical" style={{ width: '100%' }} size={10}>
          <Typography.Text type="secondary" style={{ fontSize: 12 }}>
            {t('asstTplHint', { example: i18n.language?.startsWith('en') ? '{{topic}}' : '{{课题}}' })}
          </Typography.Text>
          {assistantTemplates.length === 0 && (
            <Typography.Text type="secondary" style={{ fontSize: 12 }}>{t('asstTplEmpty')}</Typography.Text>
          )}
          {assistantTemplates.map((tpl, idx) => (
            <div key={`${tpl.title}-${idx}`} style={{ display: 'flex', gap: 8, alignItems: 'flex-start', border: `1px solid ${token.colorBorderSecondary}`, borderRadius: 8, padding: '8px 10px' }}>
              <div style={{ flex: 1, minWidth: 0 }}>
                <div style={{ fontWeight: 600, fontSize: 13 }}>{cleanTplTitle(tpl.title)}</div>
                <div style={{ fontSize: 12, color: token.colorTextTertiary, whiteSpace: 'pre-wrap', wordBreak: 'break-all' }}>{renderTplPreview(tpl.body)}</div>
              </div>
              <Button size="small" danger onClick={() => saveAssistantTemplates(assistantTemplates.filter((_, j) => j !== idx))}>{t('asstTplDelete')}</Button>
            </div>
          ))}
          <div style={{ borderTop: `1px dashed ${token.colorBorderSecondary}`, paddingTop: 10 }}>
            <div style={{ fontSize: 12, color: token.colorTextSecondary, marginBottom: 6 }}>{t('asstTplNew')}</div>
            {/* AI 帮写：说一句需求 → 自动写好标题与正文（填进下面两个框，可继续改） */}
            <div style={{ display: 'flex', gap: 6, marginBottom: 6 }}>
              <Input placeholder={t('asstTplAiIdea')} maxLength={120} value={tplIdea}
                onChange={(e) => setTplIdea(e.target.value)}
                onPressEnter={() => { if (!tplAiBusy) handleAiWriteTemplate() }} />
              <Button size="small" loading={tplAiBusy} onClick={handleAiWriteTemplate}>{t('asstTplAiBtn')}</Button>
            </div>
            <Input placeholder={t('asstTplTitlePlaceholder')} maxLength={30} value={tplDraft.title}
              onChange={(e) => setTplDraft({ ...tplDraft, title: e.target.value })} style={{ marginBottom: 6 }} />
            <TextArea placeholder={t('asstTplBodyPlaceholder', { example: i18n.language?.startsWith('en') ? '{{topic}}' : '{{课题}}' })} maxLength={500} rows={3}
              value={tplDraft.body} onChange={(e) => setTplDraft({ ...tplDraft, body: e.target.value })} />
            <Button type="primary" size="small" style={{ marginTop: 8 }}
              onClick={async () => {
                const title = tplDraft.title.trim(); const body = tplDraft.body.trim()
                if (!title || !body) { message.warning(t('asstTplNeedTitleBody')); return }
                if (assistantTemplates.length >= 20) { message.warning(t('asstTplMax')); return }
                if (await saveAssistantTemplates([...assistantTemplates, { title, body }])) {
                  setTplDraft({ title: '', body: '' }); message.success(t('asstTplSaved'))
                }
              }}>
              {t('asstTplSaveBtn')}
            </Button>
          </div>
          {/* 助教偏好：注入 system 的「教师偏好」段（学段 / 默认学科 / 默认卷面） */}
          <div style={{ borderTop: `1px dashed ${token.colorBorderSecondary}`, paddingTop: 10 }}>
            <div style={{ fontSize: 12, color: token.colorTextSecondary, marginBottom: 4 }}>{t('asstPrefsTitle')}</div>
            <Typography.Text type="secondary" style={{ fontSize: 12 }}>{t('asstPrefsHint')}</Typography.Text>
            <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap', marginTop: 6 }}>
              <Input style={{ width: 96 }} placeholder={t('asstPrefsStage')} value={assistantPrefs.stage}
                onChange={(e) => setAssistantPrefs({ ...assistantPrefs, stage: e.target.value })} />
              <Input style={{ width: 120 }} placeholder={t('asstPrefsSubject')} value={assistantPrefs.subject}
                onChange={(e) => setAssistantPrefs({ ...assistantPrefs, subject: e.target.value })} />
              <Input style={{ width: 108 }} type="number" placeholder={t('asstPrefsDuration')} value={assistantPrefs.default_duration || ''}
                onChange={(e) => setAssistantPrefs({ ...assistantPrefs, default_duration: Number(e.target.value) || 0 })} />
              <Input style={{ width: 108 }} type="number" placeholder={t('asstPrefsTotal')} value={assistantPrefs.default_total || ''}
                onChange={(e) => setAssistantPrefs({ ...assistantPrefs, default_total: Number(e.target.value) || 0 })} />
              <Button size="small" type="primary" loading={prefsSaving} onClick={async () => {
                setPrefsSaving(true)
                try {
                  const res = await assistantApi.putAssistantPrefs(assistantPrefs)
                  setAssistantPrefs(res.prefs)
                  message.success(t('asstPrefsSaved'))
                } catch (e: any) {
                  message.error(e?.response?.data?.detail || t('asstPrefsSaveFail'))
                } finally { setPrefsSaving(false) }
              }}>{t('asstPrefsSave')}</Button>
            </div>
          </div>
        </Space>
      </Modal>

      {/* 全局动画 */}
      <style>{`
        @keyframes blink {
          0%, 100% { opacity: 1; }
          50% { opacity: 0; }
        }
        @keyframes voice-pulse {
          0% { box-shadow: 0 0 0 0 rgba(255, 77, 79, 0.6); }
          50% { box-shadow: 0 0 0 6px rgba(255, 77, 79, 0); }
          100% { box-shadow: 0 0 0 0 rgba(255, 77, 79, 0); }
        }
        .markdown-content p { margin-bottom: 4px; }
        .markdown-content pre { background: #f5f5f5; padding: 8px; border-radius: 4px; overflow-x: auto; }
        .markdown-content code { background: #f5f5f5; padding: 2px 4px; border-radius: 3px; font-size: 0.9em; }
        .markdown-content pre code.language-html {
          border-left: 3px solid #1677ff;
          padding-left: 8px;
        }
        /* 面板内部自己滚：头部与工具条固定，只有列表区滚动。
           注意别给 .chat-history-panel 设 height:100%——它上面还有 40px 的面板头，
           设了会把列表顶出可视区底部 40px。抽屉里没有面板头，单独补高度。 */
        .chat-history-panel { display: flex; flex-direction: column; flex: 1 1 auto; min-height: 0; overflow: hidden; }
        .ant-drawer-body .chat-history-panel { height: 100%; }
        .hist-toolbar { flex: 0 0 auto; }
        .hist-scroll { flex: 1 1 auto; min-height: 0; overflow-y: auto; overflow-x: hidden; padding-bottom: 4px; }
        .chat-history-panel .ant-spin-nested-loading { flex: 1 1 auto; min-height: 0; overflow: hidden; }
        .chat-history-panel .ant-spin-container { height: 100%; overflow-y: auto; overflow-x: hidden; padding-bottom: 4px; }
        .sample-chip { cursor: pointer; font-size: 13px; padding: 6px 12px; border-radius: 999px;
          border: 1px solid var(--border-color); background: var(--bg-container, #fff);
          color: var(--text-secondary); line-height: 20px; transition: border-color .15s, color .15s, background .15s; }
        .sample-chip:hover { border-color: var(--primary-color); color: var(--primary-color); background: var(--primary-color-bg, #e6f4ff); }
        .hist-year { padding: 10px 8px 2px; font-size: 12px; color: var(--text-tertiary); letter-spacing: 0.3px; }
        .hist-row { display: flex; align-items: center; gap: 6px; min-height: 34px; padding: 0 6px; border-radius: 8px; cursor: pointer; }
        .hist-leaf { align-items: flex-start; padding: 6px 6px 6px 14px; }
        .hist-sub { display: flex; align-items: center; gap: 5px; margin-top: 1px; font-size: 14px; color: var(--text-tertiary); }
        .hist-leaf .hist-more { align-self: center; }
        .hist-row:hover { background: var(--bg-layout); }
        .hist-title { flex: 1 1 auto; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; font-size: 12px; }
        .hist-meta { flex: 0 0 auto; font-size: 14px; color: var(--text-tertiary); }
        .hist-leaf .hist-title { line-height: 1.45; }
        .hist-del { opacity: 0; transition: opacity .15s; }
        .hist-row:hover .hist-del { opacity: 1; }
        .hist-leaf .hist-more { opacity: 0.55; }
        .hist-leaf:hover .hist-more { opacity: 1; }
        .history-tree-node:hover .history-delete-btn {
          opacity: 1 !important;
        }
      `}</style>
    </Layout>
  )
}

export default ChatPage
