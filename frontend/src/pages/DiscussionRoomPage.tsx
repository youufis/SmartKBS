import { downloadBlob } from '../utils/downloadBlob'
import React, { useState, useEffect, useRef, useCallback, useMemo } from 'react'
import { Card, Button, Space, Typography, Input, Tag, Spin, Empty, Tooltip, Modal, Rate, Collapse, Drawer, List, Avatar } from 'antd'
import { message } from '../utils/feedback'
import {
  SendOutlined, RobotOutlined, ArrowLeftOutlined,
  UserOutlined, BellOutlined, BulbOutlined,
  ThunderboltOutlined, DownloadOutlined,
} from '@ant-design/icons'
import { useParams, useNavigate, useSearchParams } from 'react-router-dom'
import apiClient from '../api/client'
import { isNonRetryableClose } from '../utils/wsClose'
import { useAuthStore } from '../stores/authStore'
import { useTranslation } from 'react-i18next'
import AiRuntimeChips from '../components/AiRuntimeChips'
import FormulaRenderer from '../components/FormulaRenderer'

const { Text } = Typography
const { TextArea } = Input

interface Message {
  id: number
  username: string
  content: string
  msg_type: string
  created_at: string
  pending?: boolean
  name?: string
  grade?: string
  class_name?: string
}

async function downloadWord(url: string, filename: string) {
  const { data } = await apiClient.get(url, { responseType: 'blob', timeout: 180000 })
  downloadBlob(data, filename)
}

const DiscussionRoomPage: React.FC = () => {
  const { t } = useTranslation('discussion')
  const { groupId } = useParams<{ groupId: string }>()
  const [searchParams] = useSearchParams()
  const discussionId = searchParams.get('discussion_id')
  const navigate = useNavigate()
  const user = useAuthStore((s) => s.user)
  const isTeacherOrAdmin = user?.role === 'admin' || user?.role === 'teacher'

  const [messages, setMessages] = useState<Message[]>([])
  const [input, setInput] = useState('')
  const [sending, setSending] = useState(false)
  const [loading, setLoading] = useState(true)
  const [discussionInfo, setDiscussionInfo] = useState<any>(null)
  const [groupInfo, setGroupInfo] = useState<any>(null)
  const [members, setMembers] = useState<any[]>([])
  const [aiLoading, setAiLoading] = useState(false)
  const [summaryModal, setSummaryModal] = useState(false)
  const [summaryData, setSummaryData] = useState<any>(null)
  const [summaryLoading, setSummaryLoading] = useState(false)
  const [generatingSummary, setGeneratingSummary] = useState(false)
  const [exportingSummary, setExportingSummary] = useState(false)
  const [broadcastOpen, setBroadcastOpen] = useState(false)
  const [broadcastText, setBroadcastText] = useState('')
  const [broadcasting, setBroadcasting] = useState(false)
  const [membersOpen, setMembersOpen] = useState(false)

  const messagesEndRef = useRef<HTMLDivElement>(null)
  const wsRef = useRef<WebSocket | null>(null)

  // 滚动到底部
  const scrollToBottom = () => {
    setTimeout(() => {
      messagesEndRef.current?.scrollIntoView({ behavior: 'smooth' })
    }, 50)
  }

  // 加载讨论和小组信息
  useEffect(() => {
    if (!discussionId || !groupId) return

    const loadInfo = async () => {
      try {
        const { data } = await apiClient.get(`/api/interaction/discussions/${discussionId}`)
        setDiscussionInfo(data)
        const g = data.groups?.find((grp: any) => grp.id === parseInt(groupId!))
        if (g) {
          setGroupInfo(g)
          setMembers(g.members || [])
        }
      } catch {
        // 忽略
      }
    }
    loadInfo()
  }, [discussionId, groupId])

  // 最新消息 ID 用 ref 保存：消息更新不能触发 WebSocket effect 重建
  const lastIdRef = useRef(0)

  // 加载历史消息（初始）
  const loadInitialMessages = useCallback(async () => {
    if (!groupId) return
    try {
      const { data } = await apiClient.get(
        `/api/interaction/groups/${groupId}/messages`,
        { params: { after_id: 0 } }
      )
      if (Array.isArray(data)) {
        setMessages(data)
        const maxId = data.reduce((m: number, x: any) => Math.max(m, Number(x.id) || 0), 0)
        lastIdRef.current = Math.max(lastIdRef.current, maxId)
        setTimeout(scrollToBottom, 50)
      }
    } catch {
      // 忽略
    } finally {
      setLoading(false)
    }
  }, [groupId])

  // 切换小组必须先清空旧消息，避免新小组里短暂显示上一个小组的内容
  useEffect(() => {
    setMessages([])
    lastIdRef.current = 0
    setLoading(true)
    void loadInitialMessages()
  }, [loadInitialMessages])

  // WebSocket + 轮询兜底；依赖只保留 groupId
  useEffect(() => {
    if (!groupId) return

    const protocol = window.location.protocol === 'https:' ? 'wss:' : 'ws:'
    const token = localStorage.getItem('smartkb_token') || ''
    const host = window.location.host
    const wsUrl = `${protocol}//${host}/api/interaction/ws/${groupId}?token=${encodeURIComponent(token)}`
    const aiAssistantName = t('aiAssistant')
    let reconnectTimer: ReturnType<typeof setTimeout>
    let reconnectAttempts = 0
    const MAX_RECONNECT = 5
    let pingTimer: ReturnType<typeof setInterval> | null = null

    const updatePollId = (newId: number) => {
      if (Number.isFinite(newId) && newId > lastIdRef.current) {
        lastIdRef.current = newId
      }
    }

    const connectWs = () => {
      try {
        const ws = new WebSocket(wsUrl)
        wsRef.current = ws

        ws.onopen = () => {
          reconnectAttempts = 0
          if (pingTimer) clearInterval(pingTimer)
          pingTimer = setInterval(() => {
            if (ws.readyState === WebSocket.OPEN) ws.send('ping')
          }, 25000)
        }

        ws.onmessage = (event) => {
          try {
            const data = JSON.parse(event.data)
            if (data.type === 'new_message') {
              const msgId = Number(data.id) || Date.now()
              const newMsg: Message = {
                id: msgId,
                username: data.username || aiAssistantName,
                content: data.content,
                msg_type: data.msg_type || 'text',
                created_at: data.created_at || new Date().toISOString(),
                name: data.name,
                grade: data.grade,
                class_name: data.class_name,
              }
              updatePollId(msgId)
              setMessages(prev => {
                if (prev.some(m => m.id === newMsg.id)) return prev
                return [...prev, newMsg]
              })
              scrollToBottom()
            }
          } catch {
            // 忽略
          }
        }

        ws.onclose = (event) => {
          wsRef.current = null
          if (pingTimer) { clearInterval(pingTimer); pingTimer = null }
          // 服务端鉴权失败是"先 accept 再 close(4401)"：浏览器照样触发 onopen，
          // 上面刚把 reconnectAttempts 清零；不按关闭码停手就是无限 3 秒重连
          if (isNonRetryableClose(event.code)) return
          if (reconnectAttempts >= MAX_RECONNECT) return
          reconnectAttempts++
          reconnectTimer = setTimeout(connectWs, 3000)
        }

        ws.onerror = () => {
          ws.close()
        }
      } catch {
        reconnectTimer = setTimeout(connectWs, 3000)
      }
    }

    connectWs()

    // 轮询 fallback：每 3 秒拉取新消息（WebSocket 的补充，确保 IIS 下也能实时同步）
    const pollInterval = setInterval(async () => {
      try {
        const { data } = await apiClient.get(
          `/api/interaction/groups/${groupId}/messages`,
          { params: { after_id: lastIdRef.current } }
        )
        if (Array.isArray(data) && data.length > 0) {
          setMessages(prev => {
            const existingIds = new Set(prev.map(m => m.id))
            const newMsgs = data.filter(m => !existingIds.has(m.id))
            if (newMsgs.length > 0) {
              setTimeout(scrollToBottom, 50)
              return [...prev, ...newMsgs]
            }
            return prev
          })
          const maxId = data.reduce((m: number, x: any) => Math.max(m, Number(x.id) || 0), 0)
          updatePollId(maxId)
        }
      } catch {
        // 忽略轮询错误
      }
    }, 2000)

    return () => {
      if (reconnectTimer) clearTimeout(reconnectTimer)
      if (pingTimer) clearInterval(pingTimer)
      if (wsRef.current) {
        wsRef.current.close()
        wsRef.current = null
      }
      clearInterval(pollInterval)
    }
  }, [groupId, t])

  // 发送消息
  const handleSend = async () => {
    const content = input.trim()
    if (!content || !groupId || sending) return

    const clientId = (globalThis.crypto as any)?.randomUUID?.()
      || `dm_${Date.now()}_${Math.random().toString(36).slice(2, 10)}`
    const tempId = -Date.now()
    const now = new Date()
    const createdAt = `${now.getFullYear()}-${String(now.getMonth() + 1).padStart(2, '0')}-${String(now.getDate()).padStart(2, '0')} ${String(now.getHours()).padStart(2, '0')}:${String(now.getMinutes()).padStart(2, '0')}:${String(now.getSeconds()).padStart(2, '0')}`
    const optimistic: Message = {
      id: tempId,
      username: user?.username || '',
      content,
      msg_type: 'text',
      created_at: createdAt,
      pending: true,
    }
    setMessages(prev => [...prev, optimistic])
    setInput('')
    scrollToBottom()
    setSending(true)
    try {
      const { data } = await apiClient.post(
        `/api/interaction/groups/${groupId}/messages`,
        { content, client_request_id: clientId },
      )
      const realId = Number(data?.id)
      if (Number.isFinite(realId) && realId > 0) {
        lastIdRef.current = Math.max(lastIdRef.current, realId)
        setMessages(prev => {
          const next = prev.map(m => (m.id === tempId ? { ...m, id: realId, pending: false } : m))
          const seen = new Set<number>()
          return next.filter(m => {
            if (seen.has(m.id)) return false
            seen.add(m.id)
            return true
          })
        })
      } else {
        setMessages(prev => prev.map(m => (m.id === tempId ? { ...m, pending: false } : m)))
      }
    } catch (err: any) {
      setMessages(prev => prev.filter(m => m.id !== tempId))
      setInput(cur => cur || content)
      const detail = err?.response?.data?.detail
      message.error(detail || t('sendFailed'))
    } finally {
      setSending(false)
    }
  }

  // 快捷键发送
  const handleKeyDown = (e: React.KeyboardEvent) => {
    if (e.key === 'Enter' && !e.shiftKey) {
      e.preventDefault()
      handleSend()
    }
  }

  // AI 助教建议
  const handleAiSuggest = async () => {
    if (!groupId) return
    setAiLoading(true)
    try {
      const { data } = await apiClient.post(`/api/interaction/groups/${groupId}/ai-suggest`, null, { timeout: 180000 })
      if (data.status === 'ok' && data.content) {
        // 不本地追加，由 WebSocket/轮询带回消息（避免重复）
        message.success(t('aiTutorReplied'))
      } else {
        message.info(data.content || t('aiNoSuggestions'))
      }
    } catch {
      message.error(t('aiCallFailed'))
    } finally {
      setAiLoading(false)
    }
  }

  // AI 归纳总结
  const handleAiSummary = async () => {
    if (!groupId) return
    setGeneratingSummary(true)
    try {
      const { data } = await apiClient.post(`/api/interaction/groups/${groupId}/ai-summary`, null, { timeout: 120000 })
      if (data.status === 'ok') {
        message.success(t('aiSummarySuccess'))
        setSummaryData(data)
        setHasExistingSummary(true)
        setSummaryModal(true)
      } else {
        message.error(data.content || t('summaryGenerateFailed'))
      }
    } catch (err: any) {
      message.error(t('aiSummaryFailed') + ': ' + (err?.response?.data?.detail || err?.message))
    } finally {
      setGeneratingSummary(false)
    }
  }

  // 查看已有总结
  const handleViewSummary = async () => {
    if (!groupId) return
    setSummaryLoading(true)
    setSummaryModal(true)
    // 弹窗是先打开再填的：不清掉上一场讨论的报告，加载那段时间里看到的就是别人的总结
    setSummaryData(null)
    try {
      const { data } = await apiClient.get(`/api/interaction/groups/${groupId}/summary`)
      if (data.has_summary) {
        setSummaryData(data)
      } else {
        setSummaryData(null)
      }
    } catch {
      setSummaryData(null)
    } finally {
      setSummaryLoading(false)
    }
  }

  const handleBroadcast = async () => {
    if (!discussionId || !broadcastText.trim()) return
    setBroadcasting(true)
    try {
      await apiClient.post(`/api/interaction/discussions/${discussionId}/broadcast`, {
        content: broadcastText.trim(),
      })
      message.success(t('broadcastSent'))
      setBroadcastOpen(false)
      setBroadcastText('')
    } catch (e: any) {
      message.error(e?.response?.data?.detail || t('broadcastFailed'))
    } finally {
      setBroadcasting(false)
    }
  }

  // 返回
  const handleBack = () => {
    if (discussionId) {
      navigate(`/discussion?discussion_id=${discussionId}`)
    } else {
      navigate('/discussion')
    }
  }

  const isTeacherInGroup = isTeacherOrAdmin

  const memberNameMap = useMemo(() => {
    const map: Record<string, string> = {}
    for (const m of members) {
      if (m?.username) map[String(m.username)] = String(m.name || m.username)
    }
    return map
  }, [members])

  // 检查是否有总结
  const [hasExistingSummary, setHasExistingSummary] = useState(false)
  useEffect(() => {
    if (!groupId) return
    apiClient.get(`/api/interaction/groups/${groupId}/summary`).then(({ data }) => {
      setHasExistingSummary(data.has_summary)
    }).catch(() => {})
  }, [groupId])

  return (
    <div className="chat-layout" style={{ height: '100%', display: 'flex', flexDirection: 'column', borderRadius: 8, overflow: 'hidden', background: 'var(--bg-container)' }}>
      {/* 顶部栏 */}
      <Card
        style={{ marginBottom: 0, borderRadius: 0 }}
        styles={{ body: { padding: '12px 16px' } }}
      >
        <div className="page-header-flex" style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
          <Space>
            <Button type="text" icon={<ArrowLeftOutlined />} onClick={handleBack} />
            <div>
              <Text strong style={{ fontSize: 16 }}>
                {groupInfo?.name || (discussionInfo?.group_mode === 'none' ? t('noGroup') : `${t('groupMode')}${t('roomList')}`)}
              </Text>
              {discussionInfo && (
                <div className="markdown-content" style={{ fontSize: 13, color: 'var(--text-tertiary)' }}>
                  <FormulaRenderer content={discussionInfo.title} components={{ p: ({children}) => <>{children}</> }} />
                </div>
              )}
            </div>
          </Space>
          <Space>
            {/* 房间里的 AI 助教/小结用的是全局链路，先在这里交代清楚 */}
            <AiRuntimeChips density="compact" />
            {/* 成员列表（点击查看明细） */}
            <Tooltip title={t('viewMembers')}>
              <Tag
                icon={<UserOutlined />}
                style={{ cursor: 'pointer', marginInlineEnd: 0 }}
                onClick={() => setMembersOpen(true)}
              >
                {members.length}{t('people')}
              </Tag>
            </Tooltip>

            {/* AI 助教按钮（仅教师/管理员可主动触发） */}
            {isTeacherOrAdmin && discussionInfo?.ai_role !== 'observer' && (
              <Button
                size="small"
                icon={<RobotOutlined />}
                loading={aiLoading}
                onClick={handleAiSuggest}
              >
                {t('aiAssistant')}
              </Button>
            )}

            {/* 教师广播 */}
            {isTeacherInGroup && discussionId && (
              <Button
                size="small"
                icon={<BellOutlined />}
                onClick={() => setBroadcastOpen(true)}
              >
                {t('broadcast')}
              </Button>
            )}

            {/* AI 归纳总结 (仅教师/管理员) */}
            {isTeacherOrAdmin && (
              <Button
                size="small"
                type={hasExistingSummary ? 'default' : 'primary'}
                icon={<BulbOutlined />}
                loading={generatingSummary}
                onClick={async () => {
                  if (hasExistingSummary) {
                    await handleViewSummary()
                  } else {
                    await handleAiSummary()
                  }
                }}
              >
                {generatingSummary ? t('generating') : hasExistingSummary ? t('viewSummary') : t('aiSummary')}
              </Button>
            )}
          </Space>
        </div>
      </Card>

      {/* 讨论主题折叠面板 */}
      {discussionInfo?.description && (
        <Collapse
          ghost
          size="small"
          items={[
            {
              key: 'topic',
              label: <span style={{ fontSize: 13, color: 'var(--text-tertiary)' }}>{t('viewTopic')}</span>,
              children: (
                <div className="markdown-content" style={{ fontSize: 13, color: '#555', padding: '4px 0 8px 0' }}>
                  <FormulaRenderer content={discussionInfo.description} />
                </div>
              ),
            },
          ]}
          style={{ background: 'var(--bg-layout)', borderBottom: '1px solid var(--border-color)' }}
        />
      )}

      {/* 消息列表 */}
      <div
        style={{
          flex: 1,
          overflow: 'auto',
          background: 'var(--bg-layout)',
          padding: '12px 16px',
          minHeight: 0,
        }}
      >
        <Spin spinning={loading}>
          {messages.length === 0 ? (
            <Empty description={t('noMessages')} style={{ marginTop: 60 }} />
          ) : (
            messages.map((msg) => {
              const isAi = msg.msg_type === 'ai_suggest' || msg.username === t('aiAssistant')
              const isMe = msg.username === user?.username
              const isBroadcast = msg.msg_type === 'broadcast'
              const isSystem = msg.msg_type === 'system'
              // 学生身份展示：优先消息自带字段（后端已附 name/grade/class_name），再降级成员映射
              const _msgName = msg.name || memberNameMap[msg.username] || msg.username
              const _msgGrade = msg.grade || ''
              const _msgCls = msg.class_name || ''
              const _where = _msgGrade && _msgCls
                ? (_msgCls.startsWith(_msgGrade) ? _msgCls : `${_msgGrade}·${_msgCls}`)
                : (_msgGrade || _msgCls)
              const displayName = _where ? `${_msgName}（${_where}）` : _msgName

              if (isBroadcast) {
                return (
                  <div key={msg.id} style={{ textAlign: 'center', margin: '8px 0' }}>
                    <Tag color="gold" style={{ fontSize: 12, padding: '2px 12px' }}>
                      {t('teacherBroadcast', { message: msg.content })}
                    </Tag>
                  </div>
                )
              }

              if (isSystem) {
                return (
                  <div key={msg.id} style={{ textAlign: 'center', margin: '8px 0' }}>
                    <Text type="secondary" style={{ fontSize: 12 }}>{msg.content}</Text>
                  </div>
                )
              }

              return (
                <div
                  key={msg.id}
                  style={{
                    display: 'flex',
                    flexDirection: isMe ? 'row-reverse' : 'row',
                    marginBottom: 12,
                    gap: 8,
                  }}
                >
                  <div
                    style={{
                      maxWidth: '70%',
                      background: isAi ? '#fff7e6' : isMe ? '#1677ff' : '#fff',
                      color: isMe ? '#fff' : '#333',
                      borderRadius: 12,
                      padding: '8px 14px',
                      boxShadow: '0 1px 2px rgba(0,0,0,0.06)',
                      borderTopLeftRadius: isMe ? 12 : 4,
                      borderTopRightRadius: isMe ? 4 : 12,
                    opacity: msg.pending ? 0.65 : 1,
                    }}
                  >
                    {!isMe && (
                      <div style={{ fontSize: 12, marginBottom: 4 }}>
                        {isAi ? (
                          <Tag icon={<RobotOutlined />} color="orange" style={{ fontSize: 11 }}>{t('aiAssistant')}</Tag>
                        ) : (
                          <Text type="secondary" style={{ fontSize: 12 }}>{displayName}</Text>
                        )}
                      </div>
                    )}
                    {isAi ? (
                      /* AI 助教的发言按 Markdown + 公式渲染；学生发言仍是纯文本，避免把 # 和 - 当语法 */
                      <div className="markdown-content" style={{ wordBreak: 'break-word' }}>
                        <FormulaRenderer content={msg.content} breaks />
                      </div>
                    ) : (
                      <div style={{ whiteSpace: 'pre-wrap', wordBreak: 'break-word' }}>
                        {msg.content}
                      </div>
                    )}
                    <div
                      style={{
                        fontSize: 11,
                        color: isMe ? 'rgba(255,255,255,0.7)' : '#bbb',
                        textAlign: 'right',
                        marginTop: 4,
                      }}
                    >
                      {msg.pending ? t('sending') : (msg.created_at?.split(' ')[1]?.slice(0, 5) || '')}
                    </div>
                  </div>
                </div>
              )
            })
          )}
          <div ref={messagesEndRef} />
        </Spin>
      </div>

      {/* 输入区 */}
      <Card
        style={{ borderRadius: '0 0 8px 8px', borderTop: '1px solid var(--border-color)' }}
        styles={{ body: { padding: '12px 16px' } }}
      >
        <Space.Compact style={{ width: '100%' }}>
          <TextArea
            value={input}
            onChange={(e) => setInput(e.target.value)}
            onKeyDown={handleKeyDown}
            placeholder={`${t('inputPlaceholder')} (Enter ${t('send')}, Shift+Enter ${t('newline')})`}
            rows={2}
            maxLength={1000}
            showCount
          />
          <Button
            type="primary"
            icon={<SendOutlined />}
            onClick={handleSend}
            loading={sending}
            disabled={!input.trim() || sending}
            style={{ height: 50 }}
          >
            {t('send')}
          </Button>
        </Space.Compact>
      </Card>

      {/* AI 归纳总结弹窗 */}
      <Modal
        title={
          <Space>
            <BulbOutlined style={{ color: '#faad14' }} />
            <span>{t('aiSummaryTitle')}</span>
          </Space>
        }
        open={summaryModal}
        onCancel={() => setSummaryModal(false)}
        footer={[
          <Button key="close" onClick={() => setSummaryModal(false)}>{t('close')}</Button>,
          <Button key="export" icon={<DownloadOutlined />}
            disabled={!summaryData?.content && !summaryData?.parsed}
            loading={exportingSummary}
            onClick={async () => {
              if (!groupId) return
              setExportingSummary(true)
              try {
                await downloadWord(
                  `/api/interaction/groups/${groupId}/summary/export`,
                  `讨论总结_${groupInfo?.name || groupId}.docx`,
                )
              } catch (e: any) {
                message.error(e?.response?.data?.detail || t('exportFailed'))
              } finally {
                setExportingSummary(false)
              }
            }}>
            {t('exportWord')}
          </Button>,
          <Button key="regenerate" type="primary" icon={<ThunderboltOutlined />}
            loading={generatingSummary}
            onClick={handleAiSummary}>
            {t('regenerate')}
          </Button>,
        ]}
        width={700}
      >
        <Spin spinning={summaryLoading || generatingSummary}>
          {(() => {
            // 统一两种数据格式：生成后(data.parsed) vs 查看已有(data.content.parsed)
            const parsed = summaryData?.content?.parsed || summaryData?.parsed || null
            const raw = summaryData?.content?.raw_content ||
                        (typeof summaryData?.content === 'string' ? summaryData.content : null) ||
                        null
            if (parsed) {
              return (
                <div style={{ padding: '8px 0' }}>
                  {/* 总体总结 */}
                  <div style={{ marginBottom: 20 }}>
                    <Text strong style={{ fontSize: 16, color: '#1677ff' }}>{t('overallSummary')}</Text>
                    <div style={{
                      marginTop: 8, padding: 12, background: '#f6ffed',
                      borderRadius: 8, border: '1px solid #b7eb8f', lineHeight: 1.8,
                      fontSize: 14, color: 'var(--text-primary)',
                    }}>
                      {parsed.summary || t('noContent')}
                    </div>
                  </div>

                  {/* 关键观点 */}
                  {parsed.key_points?.length > 0 && (
                    <div style={{ marginBottom: 20 }}>
                      <Text strong style={{ fontSize: 16, color: '#1677ff' }}>{t('keyPoints')}</Text>
                      <div style={{ marginTop: 8 }}>
                        {parsed.key_points.map((point: string, i: number) => (
                          <div key={i} style={{
                            padding: '8px 12px', marginBottom: 6,
                            background: '#fff7e6', borderRadius: 6,
                            border: '1px solid #ffd591',
                            fontSize: 14,
                          }}>
                            <Text strong style={{ color: '#fa8c16' }}>{t('pointN', { n: i + 1 })}</Text>
                            {point}
                          </div>
                        ))}
                      </div>
                    </div>
                  )}

                  {/* AI 评价 */}
                  {parsed.ai_comment && (
                    <div style={{ marginBottom: 20 }}>
                      <Text strong style={{ fontSize: 16, color: '#1677ff' }}>{t('aiComment')}</Text>
                      <div style={{
                        marginTop: 8, padding: 12, background: '#e6f7ff',
                        borderRadius: 8, border: '1px solid #91d5ff',
                        fontSize: 14, lineHeight: 1.8,
                      }}>
                        {parsed.ai_comment}
                      </div>
                    </div>
                  )}

                  {/* 评分 */}
                  {parsed.score && (
                    <div style={{ marginBottom: 12 }}>
                      <Text strong style={{ fontSize: 16, color: '#1677ff' }}>{t('overallScore')}</Text>
                      <div style={{ marginTop: 8, display: 'flex', alignItems: 'center', gap: 12 }}>
                        <Rate
                          disabled
                          value={Math.round(parseInt(parsed.score) / 2)}
                          count={5}
                          style={{ fontSize: 20 }}
                        />
                        <Text style={{ fontSize: 20, fontWeight: 'bold', color: '#fa8c16' }}>
                          {parsed.score}/10
                        </Text>
                      </div>
                    </div>
                  )}

                  {/* 原始 AI 回复 */}
                  {raw && (
                    <details style={{ marginTop: 16 }}>
                      <summary style={{ cursor: 'pointer', color: 'var(--text-tertiary)', fontSize: 13 }}>
                        {t('viewRawAIResponse')}
                      </summary>
                      <pre style={{
                        marginTop: 8, padding: 12, background: 'var(--bg-layout)',
                        borderRadius: 6, fontSize: 12, color: 'var(--text-secondary)',
                        whiteSpace: 'pre-wrap', wordBreak: 'break-word',
                        maxHeight: 300, overflow: 'auto',
                      }}>
                        {raw}
                      </pre>
                    </details>
                  )}
                </div>
              )
            }
            // 有原始文本但没有解析结构
            if (raw) {
              return (
                <div style={{ padding: '8px 0' }}>
                  <div style={{
                    padding: 16, background: '#f6ffed',
                    borderRadius: 8, border: '1px solid #b7eb8f',
                    lineHeight: 1.8, fontSize: 14,
                    whiteSpace: 'pre-wrap',
                  }}>
                    {raw}
                  </div>
                </div>
              )
            }
            return (
              <div style={{ textAlign: 'center', padding: '40px 0' }}>
                <Text type="secondary">{t('noSummaryHint')}</Text>
              </div>
            )
          })()}
        </Spin>
      </Modal>

      <Modal
        mask={{ closable: false }}
        title={t('broadcast')}
        open={broadcastOpen}
        onCancel={() => setBroadcastOpen(false)}
        onOk={handleBroadcast}
        confirmLoading={broadcasting}
        okText={t('send')}
        okButtonProps={{ disabled: !broadcastText.trim() }}
      >
        <TextArea
          value={broadcastText}
          onChange={(e) => setBroadcastText(e.target.value)}
          rows={4}
          maxLength={1000}
          showCount
          placeholder={t('broadcastPlaceholder')}
        />
      </Modal>

      {/* 成员明细抽屉 */}
      <Drawer
        title={t('members')}
        open={membersOpen}
        onClose={() => setMembersOpen(false)}
        width={360}
      >
        {members.length === 0 ? (
          <Empty description={t('noMembers')} />
        ) : (
          <List
            dataSource={members}
            renderItem={(m: any) => (
              <List.Item>
                <List.Item.Meta
                  avatar={<Avatar icon={<UserOutlined />} />}
                  title={m.name || m.username}
                  description={m.grade || m.class_name ? `${m.grade || ''}${m.grade && m.class_name ? '·' : ''}${m.class_name || ''}` : m.username}
                />
              </List.Item>
            )}
          />
        )}
      </Drawer>
    </div>
  )
}

export default DiscussionRoomPage
