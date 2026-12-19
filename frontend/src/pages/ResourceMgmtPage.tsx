import React, { useState, useEffect, useRef, useMemo } from 'react'
import { Layout, Card, Space, Button, Table, Modal, Typography, Dropdown, Tooltip, Input, Tabs, Tag, Empty, Segmented, Select, Radio, Switch, Pagination, InputNumber, Checkbox, DatePicker, Drawer, Badge, Spin } from 'antd'
import { message, modalApi } from '../utils/feedback'
import { UploadOutlined, DeleteOutlined, ReloadOutlined, FolderOutlined, FolderOpenOutlined, EditOutlined, SearchOutlined, AppstoreOutlined, UnorderedListOutlined, BulbOutlined, LoadingOutlined, EyeOutlined, FolderAddOutlined, DownOutlined, FileTextOutlined, HistoryOutlined } from '@ant-design/icons'
import * as resourcesApi from '../api/resources'
import apiClient, { authedFileUrl } from '../api/client'
import FilePreviewModal, { type PreviewFile } from '../components/FilePreviewModal'
import ResourceTrashDrawer from '../components/ResourceTrashDrawer'
import type { TreeNode } from '../types'
import KindTag from '../components/KindTag'
import RenderTag from '../components/RenderTag'
import { getFileIcon } from '../utils/fileIcon'
import { useAuthStore } from '../stores/authStore'
import { useTranslation } from 'react-i18next'
import { useNavigate } from 'react-router-dom'
import PageHeader from '../components/PageHeader'
import AiRuntimeChips from '../components/AiRuntimeChips'
import { reportLoadError } from '../utils/loadError'
import KnowledgePointSelect, { splitKps, joinKps } from '../components/KnowledgePointSelect'
import { relativeTime, fullTime } from '../utils/relativeTime'
import { KIND_LABELS, resourceKindLabel } from '../constants/resourceKinds'
import type { Dayjs } from 'dayjs'

// 展平树节点为文件列表
function flattenTree(nodes: TreeNode[], basePath = ''): { name: string; path: string; isLeaf: boolean; size?: number; mtime?: string; sub_kind?: string; sub_kind_set_by?: string; render?: string }[] {
  const result: { name: string; path: string; isLeaf: boolean; size?: number; mtime?: string; sub_kind?: string; sub_kind_set_by?: string; render?: string }[] = []
  for (const node of nodes) {
    const fullPath = basePath ? `${basePath}/${node.title}` : node.title
    if (node.isLeaf) {
      result.push({
        name: node.title, path: node.key || fullPath, isLeaf: true,
        size: node.size, mtime: node.mtime,
        sub_kind: node.sub_kind, sub_kind_set_by: node.sub_kind_set_by, render: node.render,
      })
    }
    if (node.children) {
      result.push(...flattenTree(node.children, fullPath))
    }
  }
  return result
}

// 递归数叶子文件：树视图筛选后的结果提示用
function countLeaves(nodes: TreeNode[]): number {
  return nodes.reduce((n, x) => n + (x.isLeaf ? 1 : countLeaves(x.children || [])), 0)
}

/**
 * 目录结构默认顺序：文件按更新时间倒序排在前面，目录收在最后（按名称）。
 * 刚上传、刚 AI 生成的文件直接顶到第一行 —— 以前按文件名排序，
 * 新资源常常沉到几十行之后，找自己刚做的东西只能靠搜索。
 * 目录放到末尾：一层目录会把最新文件往下压，看起来反而更乱。
 */
function sortTreeNewestFirst(nodes: TreeNode[]): TreeNode[] {
  const dirs = nodes.filter((n) => !n.isLeaf)
  const leaves = nodes.filter((n) => n.isLeaf)
  dirs.sort((a, b) => a.title.localeCompare(b.title, 'zh-CN'))
  leaves.sort((a, b) => (b.mtime || '').localeCompare(a.mtime || ''))
  return [
    ...leaves,
    ...dirs.map((d) => ({ ...d, children: d.children ? sortTreeNewestFirst(d.children) : d.children })),
  ]
}

/** embedded = 嵌在「资源管理」的页签里：外层卡片已经有 24px 内边距，自己再加一层就空了 */
const ResourceMgmtPage: React.FC<{ embedded?: boolean }> = ({ embedded }) => {
  const { t } = useTranslation('common')
  const navigate = useNavigate()
  const user = useAuthStore((s: { user: { role: string; username: string } | null }) => s.user)
  const isAdminOrTeacher = user?.role === 'admin' || user?.role === 'teacher'
  const username = user?.username || ''
  const [treeData, setTreeData] = useState<TreeNode[]>([])
  const [loading, setLoading] = useState(false)
  const [usage, setUsage] = useState<resourcesApi.ResourceUsage | null>(null)
  const [checkedKeys, setCheckedKeys] = useState<string[]>([])
  const fileInputRef = useRef<HTMLInputElement>(null)
  const dirInputRef = useRef<HTMLInputElement>(null)

  const handleBatchDelete = () => {
    const paths = checkedKeys.slice()
    if (!paths.length) return
    modalApi.confirm({
      title: t('resource.batchDeleteConfirmTitle', { count: paths.length }),
      content: (
        <div>
          <Typography.Paragraph type="secondary">{t('resource.batchDeleteConfirmHint')}</Typography.Paragraph>
          <ul style={{ maxHeight: 200, overflow: 'auto', margin: 0, paddingLeft: 18 }}>
            {paths.slice(0, 15).map((p) => (
              <li key={p}><Typography.Text code style={{ fontSize: 12 }}>{p}</Typography.Text></li>
            ))}
            {paths.length > 15 && <li>…</li>}
          </ul>
        </div>
      ),
      okButtonProps: { danger: true },
      onOk: async () => {
        try {
          const res = await resourcesApi.batchDeleteResources(paths)
          const failed = (res.results || []).filter((r) => !r.ok)
          if (failed.length) {
            modalApi.warning({
              title: t('resource.batchDeletePartial', { ok: res.deleted, fail: res.failed }),
              content: (
                <ul style={{ margin: 0, paddingLeft: 18, maxHeight: 240, overflow: 'auto' }}>
                  {failed.slice(0, 10).map((f) => (
                    <li key={f.path}><Typography.Text style={{ fontSize: 12 }}>{f.path}: {f.error}</Typography.Text></li>
                  ))}
                </ul>
              ),
            })
          } else {
            message.success(t('resource.batchDeleteDone', { count: res.deleted }))
          }
        } catch (err: any) {
          message.error(err?.response?.data?.detail || t('deleteFailed'))
        } finally {
          setCheckedKeys([])
          loadTree()
          loadUsage()
          refreshTrashCount()
        }
      },
    })
  }

  const loadTree = async () => {
    setLoading(true)
    try {
      const res = await resourcesApi.getResourceTree()
      setTreeData(res.tree)
      setTreeTruncated(!!res.truncated)
      setCheckedKeys([])
    } catch {
      message.error(t('loadFailed'))
    } finally {
      setLoading(false)
    }
  }

  useEffect(() => {
    (async () => {
      setLoading(true)
      try {
        const res = await resourcesApi.getResourceTree()
        setTreeData(res.tree)
      } catch {
        message.error(t('loadFailed'))
      } finally {
        setLoading(false)
      }
    })()
    // 占用与回收站计数：一次拉齐，别让上传按钮在「未知上限」的状态下工作
    loadUsage()
    refreshTrashCount()
  }, [])

  // ── 上传：目标目录 + 上限预检 + 进度 ──
  // uploadTarget 记录这次点「上传」是往哪个目录传（根目录 = ''，目录行 = 该目录 key）
  const uploadTargetRef = useRef('')

  const loadUsage = async () => {
    try {
      setUsage(await resourcesApi.getResourceUsage())
    } catch {
      /* 占用统计拿不到不影响主流程 */
    }
  }

  const openUpload = (kind: 'file' | 'dir', target = '') => {
    uploadTargetRef.current = target
    if (kind === 'dir') dirInputRef.current?.click()
    else fileInputRef.current?.click()
  }

  const uploadFiles = async (fileList: FileList | File[], basePath = '') => {
    const files = Array.from(fileList as ArrayLike<File>)
    if (!files.length) return
    // 前端先拦一遍超限文件：以前是整批传完再红字报「超过 5MB 限制」
    const maxMb = usage?.max_upload_mb ?? 200
    const maxBytes = maxMb * 1024 * 1024
    const tooBig = files.filter((f) => f.size > maxBytes)
    const okFiles = files.filter((f) => f.size <= maxBytes)
    if (tooBig.length) {
      message.warning(t('resource.uploadTooBig', {
        max: maxMb,
        names: tooBig.slice(0, 3).map((f) => f.name).join('、') + (tooBig.length > 3 ? ' 等' : ''),
      }))
    }
    if (!okFiles.length) return

    const formData = new FormData()
    okFiles.forEach((file, i) => {
      formData.append(`file${i}`, file, file.name)
      // 子目录路径：选文件夹时保留其相对结构，否则落到本次的目标目录
      const relPath = (file as any).webkitRelativePath || ''
      const dirPath = relPath ? relPath.substring(0, relPath.lastIndexOf('/')) : basePath
      formData.append(`path${i}`, dirPath)
    })

    const key = 'res_upload'
    message.loading({ key, content: t('resource.uploading', { percent: 0 }), duration: 0 })
    try {
      const { data } = await apiClient.post('/api/resources/upload', formData, {
        headers: { 'Content-Type': 'multipart/form-data' },
        onUploadProgress: (evt) => {
          if (!evt.total) return
          const percent = Math.min(99, Math.round((evt.loaded / evt.total) * 100))
          message.loading({ key, content: t('resource.uploading', { percent }), duration: 0 })
        },
      })
      message.destroy(key)
      if (data.errors?.length > 0) {
        message.warning(t('resource.uploadErrors', { msg: data.message, count: data.errors.length }))
      } else {
        message.success(data.message || t('resource.uploadSuccess', { count: okFiles.length }))
      }
      loadTree()
      loadUsage()
    } catch (err: any) {
      message.destroy(key)
      message.error(err?.response?.data?.detail || t('uploadFailed'))
    }
  }

  // 选择文件上传
  const handleFileSelect = (e: React.ChangeEvent<HTMLInputElement>) => {
    if (!e.target.files?.length) return
    uploadFiles(e.target.files, uploadTargetRef.current)
    e.target.value = ''
  }

  // 选择目录上传
  const handleDirSelect = (e: React.ChangeEvent<HTMLInputElement>) => {
    if (!e.target.files?.length) return
    uploadFiles(e.target.files, uploadTargetRef.current)
    e.target.value = ''
  }

  // 新建空目录
  const [folderModalOpen, setFolderModalOpen] = useState(false)
  const [folderName, setFolderName] = useState('')
  const folderParentRef = useRef('')

  const openNewFolder = (parent = '') => {
    folderParentRef.current = parent
    setFolderName('')
    setFolderModalOpen(true)
  }

  const handleCreateFolder = async () => {
    const name = folderName.trim()
    if (!name) { message.warning(t('resource.folderNameRequired')); return }
    try {
      const r = await resourcesApi.createResourceDir(name, folderParentRef.current)
      message.success(r.message)
      setFolderModalOpen(false)
      setFolderName('')
      loadTree()
    } catch (err: any) {
      message.error(err?.response?.data?.detail || t('operationFailed'))
    }
  }

  const handleDelete = (path: string) => {
    modalApi.confirm({
      title: t('resource.confirmDeleteTitle'),
      content: t('resource.confirmTrashContent'),
      okButtonProps: { danger: true },
      onOk: async () => {
        try {
          const msg = await resourcesApi.deleteResource(path)
          message.success(msg)
          loadTree()
          loadUsage()
          refreshTrashCount()
        } catch (err: any) {
          message.error(err?.response?.data?.detail || t('deleteFailed'))
        }
      },
    })
  }

  // ── 回收站（与「文件中心」共用一套，见 components/ResourceTrashDrawer） ──
  const [trashOpen, setTrashOpen] = useState(false)
  const [trashCount, setTrashCount] = useState(0)

  const refreshTrashCount = async () => {
    try {
      setTrashCount(await resourcesApi.listTrash().then((r) => r.count))
    } catch {
      /* 回收站计数拿不到不算错 */
    }
  }

  const openTrash = () => setTrashOpen(true)


  // ── 重命名 ──
  const [renameModal, setRenameModal] = useState(false)
  const [renamePath, setRenamePath] = useState('')
  const [renameOld, setRenameOld] = useState('')
  const [renameNew, setRenameNew] = useState('')

  const handleRename = async () => {
    if (!renameNew.trim()) { message.warning(t('nameRequired')); return }
    try {
      const msg = await resourcesApi.renameResource(renamePath, renameNew.trim())
      message.success(msg)
      setRenameModal(false)
      loadTree()
    } catch (err: any) {
      message.error(err?.response?.data?.detail || t('renameFailed'))
    }
  }

  const openRename = (path: string, oldName: string) => {
    setRenamePath(path)
    setRenameOld(oldName)
    setRenameNew(oldName)
    setRenameModal(true)
  }

  // ── AI 生成 HTML ──
  // 3D 占比：只读展示，口径是「已标注内容类型的网页」，不是磁盘文件总数
  const [threeStats, setThreeStats] = useState<resourcesApi.ThreeStats | null>(null)
  const [aiModalOpen, setAiModalOpen] = useState(false)
  const [aiGenType, setAiGenType] = useState<'animation' | 'quiz' | 'practice' | 'custom' | 'interactive'>('animation')
  const [aiTopic, setAiTopic] = useState('')
  const [aiSubject, setAiSubject] = useState('')
  const [aiGrade, setAiGrade] = useState('')
  const [aiCustomPrompt, setAiCustomPrompt] = useState('')
  const [aiWorking, setAiWorking] = useState(false)  // 生成+保存中
  const [aiDone, setAiDone] = useState<{ fileUrl: string; fileName: string; path: string; locate: string } | null>(null)
  // ── 主题选择 ──
  const [aiThemes, setAiThemes] = useState<resourcesApi.AiTheme[]>([])
  const [aiTheme, setAiTheme] = useState('')
  // ── 学科/年级动态选项 ──
  const [aiSubjectOptions, setAiSubjectOptions] = useState<string[]>([])
  const [aiGradeOptions, setAiGradeOptions] = useState<string[]>([])
  // ── 交互式实验专用状态 ──
  const [aiExpCategory, setAiExpCategory] = useState<string>('algorithm')
  // ── 3D 互动（three.js）──
  // 呈现方式挂在「实验交互」里，而不是新起一个资源类型：新增内容小类要同时动 6 处口径
  //（见 backend/resource_registry.py 顶部注释），第一期不值当，产物仍归「实验交互」。
  const [aiRenderMode, setAiRenderMode] = useState<'canvas2d' | 'three'>('canvas2d')
  const [aiSceneRecipe, setAiSceneRecipe] = useState<string>('geometry_section')
  // 形态清单以后端为准（接口失败就用打包进去的兜底清单）；老师手动选过就不再自动改
  const [aiRecipes, setAiRecipes] = useState<resourcesApi.SceneRecipe[]>(resourcesApi.SCENE_RECIPES)
  const [aiRecipeTouched, setAiRecipeTouched] = useState(false)
  // ── 配图增强开关 ──
  const [enableMediaGen, setEnableMediaGen] = useState(true)
  // 题目数量：以前页面题量在 prompt 与检索里各写一套、界面上根本没有入口，
  // 老师想少几道题只能自己在页面上删。这里给它一个真入参（默认值与后端一致）。
  const [aiQuestionCount, setAiQuestionCount] = useState<number>(10)
  // 老师手动改过题量后，切换类型不再把它重置回默认值
  const [aiQuestionCountTouched, setAiQuestionCountTouched] = useState(false)

  useEffect(() => {
    resourcesApi.getThreeStats().then(setThreeStats).catch(() => { /* 拿不到就不显示，别在工具栏挂个错误 */ })
  }, [])

  // 打开弹窗时加载学科、年级（只在打开时拉一次，不随类型重复请求）
  useEffect(() => {
    if (!aiModalOpen) return
    apiClient.get('/api/config/subjects').then(({ data }) => {
      if (data?.subjects?.length > 0) {
        setAiSubjectOptions(data.subjects)
        // 默认带出首个学科（与同步练习一致，方便知识点下拉按学科联动过滤）；已有选择则不覆盖
        setAiSubject((prev) => prev || data.default || data.subjects[0])
      }
    }).catch((err) => { reportLoadError(err, { key: 'resourceMgmt.subjects' }) })
    apiClient.get('/api/scores/my-grades').then(({ data }) => {
      // 返回格式: string[]，如 ["高一", "高二"]
      if (Array.isArray(data) && data.length > 0) {
        setAiGradeOptions(data)
      }
    }).catch((err) => { reportLoadError(err, { key: 'resourceMgmt.grades' }) })
  }, [aiModalOpen])

  // 形态清单与学科建议：弹窗打开、学科变化时各拉一次
  useEffect(() => {
    if (!aiModalOpen) return
    resourcesApi.getThreeRecipes(aiSubject).then(({ recipes, suggest }) => {
      setAiRecipes(recipes)
      // 没手动选过才跟着学科走 —— 老师选定的东西不能被界面悄悄改掉。
      // 用函数式更新读当前值：把 aiSceneRecipe 放进依赖会自触发循环，不放进依赖又会读到旧值。
      if (!aiRecipeTouched && suggest.length) {
        setAiSceneRecipe((prev) => (suggest[0] !== prev ? suggest[0] : prev))
      }
    }).catch((err) => { reportLoadError(err, { key: 'resourceMgmt.threeRecipes' }) })
  }, [aiModalOpen, aiSubject, aiRecipeTouched])

  // 按学科大类分组：15 个形态平铺会把真正相关的那一两个埋掉
  const aiRecipeOptions = useMemo(() => {
    const order: string[] = []
    const byGroup = new Map<string, resourcesApi.SceneRecipe[]>()
    aiRecipes.forEach((r) => {
      if (!byGroup.has(r.group)) { byGroup.set(r.group, []); order.push(r.group) }
      byGroup.get(r.group)!.push(r)
    })
    return order.map((g) => ({
      label: g,
      options: (byGroup.get(g) || []).map(r => ({ value: r.value, label: `${r.label} — ${r.desc}` })),
    }))
  }, [aiRecipes])

  // 主题随资源类型联动（弹窗打开或切换类型各拉一次，不再重复请求）
  // 3D 单独走 'three' 那份清单：底色由场景接管，沿用 2D 的深色主题在投影仪上会糊成一片
  const aiThemeType = aiGenType === 'interactive' && aiRenderMode === 'three' ? 'three' : aiGenType
  useEffect(() => {
    if (!aiModalOpen) return
    resourcesApi.getAiThemes(aiThemeType).then(themes => {
      setAiThemes(themes)
      // 只有「当前选的主题在新清单里不存在了」才回落首个，否则老师刚挑的主题
      // 会因为切了一下呈现方式/类型被悄悄重置（2D↔3D 的主题 id 本来就不同，
      // 这种回落是必要的；同一份清单内重复拉取则不该动它）
      setAiTheme((prev) => (prev && themes.some(x => x.id === prev)) ? prev : (themes[0]?.id ?? prev))
    }).catch((err) => { reportLoadError(err, { key: 'resourceMgmt.themes' }) })
  }, [aiModalOpen, aiThemeType])

  // 切换类型：题量只在老师没手动改过时跟随类型默认值
  const handleAiTypeChange = (type: 'animation' | 'quiz' | 'practice' | 'custom' | 'interactive') => {
    setAiGenType(type)
    if (!aiQuestionCountTouched) setAiQuestionCount(type === 'practice' ? 15 : 10)
  }

  // ── AI 生成+保存（一步完成）──
  const handleAiGenerate = async () => {
    setAiWorking(true)
    setAiDone(null)
    try {
      // 构建通用参数
      const params: resourcesApi.AiPreviewParams = {
        type: aiGenType,
        topic: aiTopic,
        subject: aiSubject || undefined,
        grade: aiGrade || undefined,
        custom_prompt: aiGenType === 'custom' || aiGenType === 'interactive' ? aiCustomPrompt : undefined,
        theme: aiTheme || undefined,
        // 配图增强只在交互式/自定义类型生效，其它类型不发送，避免"开着没接线"；
        // 3D 场景靠几何与文字标注表达，往里塞 SVG 配图只会挡画面，直接关掉
        enable_media: (aiGenType === 'interactive' || aiGenType === 'custom')
          ? (aiRenderMode === 'three' ? false : enableMediaGen)
          : false,
      }
      // 只有答题/练习两类页面有"题目"概念，其它类型不发这个字段
      if (aiGenType === 'quiz' || aiGenType === 'practice') {
        params.question_count = aiQuestionCount
      }
      if (aiGenType === 'interactive') {
        params.render_mode = aiRenderMode
        if (aiRenderMode === 'three') {
          // 3D 只要「场景形态 + 老师的要求」：2D 那套实验分类口径不参与，免得两边打架
          params.scene_recipe = aiSceneRecipe
          params.custom_prompt = aiCustomPrompt || aiTopic
        } else {
          params.experiment_params = {
            实验分类: resourcesApi.EXPERIMENT_CATEGORIES.find(c => c.value === aiExpCategory)?.label || aiExpCategory,
            参数要求: aiCustomPrompt,
          }
        }
      }

      // 交互式/复杂资源 → 异步生成（默认单文件，AI 自动决定是否拆分为多文件）
      if (aiGenType === 'interactive' || aiGenType === 'custom') {
        // 启动异步任务
        const task = await resourcesApi.aiGenerateAsync(params)
        const startTime = Date.now()
        const maxWaitMs = 20 * 60 * 1000  // 最多等 20 分钟
        let lastStage = ''

        message.loading({
          content: t('rmGeneratingPhase'),
          key: 'ai_async', duration: 0,
        })

        // 轮询任务状态
        let taskResult: resourcesApi.AsyncGenResult
        while (true) {
          await new Promise(r => setTimeout(r, 3000))  // 每 3 秒轮询
          taskResult = await resourcesApi.getAiTaskStatus(task.task_id)

          // 显示进展阶段
          const elapsed = Math.round((Date.now() - startTime) / 1000)
          const stage = taskResult.status === 'running'
            ? elapsed < 60
              ? t('resource.stage1')
              : elapsed < 180
                ? t('resource.stage2')
                : t('resource.stage3')
            : ''
          if (stage && stage !== lastStage) {
            lastStage = stage
            message.loading({
              content: t('resource.waitingStage', { stage, minutes: Math.round(elapsed / 60) }),
              key: 'ai_async', duration: 0,
            })
          }

          if (taskResult.status === 'completed' || taskResult.status === 'failed') break

          // 超时保护：超过 20 分钟强制终止
          if (Date.now() - startTime > maxWaitMs) {
            message.destroy('ai_async')
            message.error(t('genTimeout'))
            return
          }
        }
        message.destroy('ai_async')

        // 检查错误（兼容 status='failed' 和 result.error 两种情况）
        const errMsg = taskResult.error || taskResult.result?.error
        if (taskResult.status === 'failed' || errMsg) {
          message.error(errMsg || t('aiGenerateFailed'))
          return
        }

        const saved = taskResult.result?.saved
        if (!saved) {
          message.error(t('genResultError'))
          return
        }

        // 显示结果
        if (saved.is_subdir) {
          const fileUrl = `/api/files/${saved.url_path}`
          setAiDone({ fileUrl, fileName: saved.main_entry || 'index.html', path: saved.url_path || '', locate: saved.dir_name || '' })
          message.success(t('resource.generatedWithCount', { count: saved.file_count, dir: saved.dir_name }))
        } else {
          const fileUrl = `/api/files/${saved.url_path}`
          setAiDone({ fileUrl, fileName: saved.file_name || '', path: saved.url_path || '', locate: saved.file_name || '' })
          if (taskResult.result?.render === 'three') {
            message.success(t(
              taskResult.result?.scene_mode === 'json' ? 'resource.threeDoneJson' : 'resource.threeDone',
            ))
          } else {
            message.success(t('resource.generatedSuccess'))
          }
          const warns = taskResult.result?.warnings
          if (Array.isArray(warns) && warns.length) message.warning(warns.slice(0, 2).join('；'), 8)
        }
        loadTree()
        return
      }

      // 简单资源 → 同步生成（原有逻辑）
      const genResult = await resourcesApi.aiPreviewHtml(params)
      if (!genResult.html_content || genResult.html_content.length < 50) {
          message.error(t('aiContentEmpty'))
        return
      }
      if (genResult.db_saved && genResult.db_saved > 0) {
        message.success(t('resource.questionsSaved', { count: genResult.db_saved }))
      } else if (genResult.db_warning) {
        // 真失败：页面里没解析出题目
        message.warning({ content: genResult.db_warning, duration: 6 })
      } else if (genResult.db_note) {
        // 正常：题目全部复用现有题库，只是说明，不算异常
        message.info({ content: genResult.db_note, duration: 4 })
      }
      // 尝试解析多文件格式保存
      const fileName = genResult.suggested_name.replace(/\.html$/i, '')
      const saveResult = await resourcesApi.aiSaveMultiHtml(
        genResult.html_content, fileName, genResult.html_content,
      )
      if (saveResult.is_subdir) {
        const fileUrl = `/api/files/${saveResult.url_path}`
        setAiDone({ fileUrl, fileName: saveResult.main_entry || 'index.html', path: saveResult.url_path, locate: saveResult.dir_name || '' })
        message.success(t('resource.generatedWithCount', { count: saveResult.file_count, dir: saveResult.dir_name }))
      } else {
        const fileUrl = `/api/files/${saveResult.url_path}`
        setAiDone({ fileUrl, fileName: saveResult.file_name || fileName, path: saveResult.url_path, locate: saveResult.file_name || '' })
        message.success(t('resource.generatedSuccess'))
      }
      loadTree()
    } catch (err: any) {
      console.error('[AI生成+保存] 失败', err)
      message.destroy('ai_async')
      const status = err?.response?.status
      const detail = err?.response?.data?.detail || ''
      if (status === 400 && detail.includes('API Key')) {
        message.error(t('apiKeyNotConfigured'))
      } else if (status === 504) {
        message.error(t('aiGenTimeout'))
      } else if (status === 502) {
        message.error(t('aiServiceFailed') + ': ' + (detail.replace('AI 生成失败: ', '') || t('retryLater')))
      } else if (status === 401) {
        message.error(t('sessionExpired'))
      } else if (detail) {
        message.error('⚠️ ' + detail)
      } else {
        message.error(t('requestFailed'))
      }
    } finally {
      setAiWorking(false)
    }
  }

  // ── 视图切换 & 搜索 ──
  const [viewMode, setViewMode] = useState<'tree' | 'grid'>('tree')
  /** 统一预览弹窗：PDF / 图片 / 音视频 / 文本在应用内看，不再 window.open（桌面版会跳系统浏览器且没有登录态） */
  const [previewFile, setPreviewFile] = useState<PreviewFile | null>(null)
  const [searchText, setSearchText] = useState('')
  const [kindFilter, setKindFilter] = useState<string[]>([])
  const [timeFilter, setTimeFilter] = useState<'all' | '7d' | '30d' | 'semester' | 'custom'>('all')
  const [range, setRange] = useState<[Dayjs | null, Dayjs | null] | null>(null)
  const [gridSort, setGridSort] = useState<'time' | 'name' | 'size'>('time')
  const [gridPage, setGridPage] = useState(1)
  const [treePage, setTreePage] = useState(1)
  const [treePageSize, setTreePageSize] = useState(100)
  const [treeExpanded, setTreeExpanded] = useState<React.Key[]>([])
  const [treeTruncated, setTreeTruncated] = useState(false)
  const GRID_PAGE_SIZE = 30

  // 搜索/筛选变化时重置分页（树视图与网格视图各一套）
  useEffect(() => {
    setGridPage(1)
    setTreePage(1)
  }, [searchText, kindFilter, timeFilter, range])

  // 学期起点：3~8 月归春季学期（3/1 起），9~12 月归秋季学期（9/1 起），1~2 月归属上一个秋季学期
  const semesterStart = () => {
    const now = new Date()
    const m = now.getMonth() + 1
    if (m >= 3 && m <= 8) return new Date(now.getFullYear(), 2, 1)
    if (m >= 9) return new Date(now.getFullYear(), 8, 1)
    return new Date(now.getFullYear() - 1, 8, 1)
  }
  const fmtLocal = (d: Date) => {
    const p = (n: number) => String(n).padStart(2, '0')
    return d.getFullYear() + '-' + p(d.getMonth() + 1) + '-' + p(d.getDate()) + ' ' + p(d.getHours()) + ':' + p(d.getMinutes())
  }

  // 展平所有文件用于 grid 视图：搜索（文件名+路径）· 内容类型 · 时间范围 三层过滤
  // mtime 是定长 "YYYY-MM-DD HH:MM"，字典序即时间序，直接字符串比较
  const allFiles = useMemo(() => {
    let files = flattenTree(treeData)
    const kw = searchText.trim().toLowerCase()
    if (kw) files = files.filter(f => f.name.toLowerCase().includes(kw) || f.path.toLowerCase().includes(kw))
    if (kindFilter.length) files = files.filter(f => !!f.sub_kind && kindFilter.includes(f.sub_kind))
    if (timeFilter === 'custom') {
      const [rs, re] = range || []
      if (rs && re) {
        const lo = rs.format('YYYY-MM-DD') + ' 00:00'
        const hi = re.format('YYYY-MM-DD') + ' 23:59'
        files = files.filter(f => f.mtime && f.mtime >= lo && f.mtime <= hi)
      }
    } else if (timeFilter !== 'all') {
      const th = timeFilter === '7d'
        ? fmtLocal(new Date(Date.now() - 7 * 86400000))
        : timeFilter === '30d'
          ? fmtLocal(new Date(Date.now() - 30 * 86400000))
          : fmtLocal(semesterStart())
      files = files.filter(f => f.mtime && f.mtime >= th)
    }
    return files
  }, [treeData, searchText, kindFilter, timeFilter, range])

  const filterActive = !!searchText.trim() || kindFilter.length > 0 || timeFilter !== 'all'
  const clearFilters = () => { setSearchText(''); setKindFilter([]); setTimeFilter('all'); setRange(null) }

  // grid 视图排序（树形表格走列头排序器）
  const gridFiles = useMemo(() => {
    const arr = allFiles.slice()
    if (gridSort === 'name') arr.sort((a, b) => a.name.localeCompare(b.name, 'zh-CN'))
    else if (gridSort === 'size') arr.sort((a, b) => (b.size || 0) - (a.size || 0))
    else arr.sort((a, b) => (b.mtime || '').localeCompare(a.mtime || ''))
    return arr
  }, [allFiles, gridSort])

  // 过滤后的树节点：搜索（文件名+路径）· 内容类型 · 时间范围 —— 与网格视图 allFiles 同口径。
  // 命中子文件保留父链；仅搜索态下目录名命中保留整棵子树（旧行为）；类型/时间生效时目录名命中不再放行无关文件
  const filteredTree = useMemo(() => {
    const kw = searchText.trim().toLowerCase()
    if (!kw && !kindFilter.length && timeFilter === 'all') return treeData
    const timeOk = (mtime?: string) => {
      if (timeFilter === 'custom') {
        const [rs, re] = range || []
        if (!rs || !re) return true
        if (!mtime) return false
        return mtime >= rs.format('YYYY-MM-DD') + ' 00:00' && mtime <= re.format('YYYY-MM-DD') + ' 23:59'
      }
      if (timeFilter === 'all') return true
      const th = timeFilter === '7d'
        ? fmtLocal(new Date(Date.now() - 7 * 86400000))
        : timeFilter === '30d'
          ? fmtLocal(new Date(Date.now() - 30 * 86400000))
          : fmtLocal(semesterStart())
      return !!mtime && mtime >= th
    }
    const leafPass = (n: TreeNode) => {
      const path = String(n.key || n.title)
      if (kw && !n.title.toLowerCase().includes(kw) && !path.toLowerCase().includes(kw)) return false
      if (kindFilter.length && !(n.sub_kind && kindFilter.includes(n.sub_kind))) return false
      return timeOk(n.mtime)
    }
    function filterNode(node: TreeNode): TreeNode | null {
      if (node.isLeaf) return leafPass(node) ? node : null
      if (kw && node.title.toLowerCase().includes(kw) && !kindFilter.length && timeFilter === 'all') return node
      const kids = node.children?.map(filterNode).filter(Boolean) as TreeNode[] | undefined
      if (kids && kids.length) return { ...node, children: kids }
      return null
    }
    return treeData.map(filterNode).filter(Boolean) as TreeNode[]
  }, [treeData, searchText, kindFilter, timeFilter, range])

  // 默认展示顺序 = 最新在上（目录仍在前），见 sortTreeNewestFirst
  const displayTree = useMemo(() => sortTreeNewestFirst(filteredTree), [filteredTree])

  // 搜索/筛选变化那一刻，自动展开所有命中目录（复刻旧 Tree defaultExpandAll 的意图）；
  // 此后展开态完全归用户手动控制。注意不能把"全部展开"做成常驻受控覆盖值——
  // 那样搜索期间用户每次点折叠都会被顶回去（上一版的回归点，注释留此防再犯）
  useEffect(() => {
    const out: React.Key[] = []
    const walk = (ns: TreeNode[]) => ns.forEach((n) => {
      if (!n.isLeaf) { out.push(n.key); if (n.children) walk(n.children) }
    })
    if (searchText.trim() || kindFilter.length > 0 || timeFilter !== 'all') walk(filteredTree)
    setTreeExpanded(out)
    // 依赖刻意不含 filteredTree：只在搜索/筛选变化时重置展开态；数据刷新本身不强制展开
  }, [searchText, kindFilter, timeFilter])

  // 空态：这里没有内容时，告诉用户"下一步能做什么、该去哪个页签"，而不是只写一句「暂无文件」
  const renderEmptyState = () => (
    <Empty description={filterActive ? t('resource.filteredEmpty') : t('resource.noFiles')}>
      {filterActive ? (
        <Button onClick={clearFilters}>{t('resource.clearFilters')}</Button>
      ) : (
        <Space wrap>
          <Button type="primary" icon={<BulbOutlined />}
            onClick={() => { setAiModalOpen(true); setAiDone(null) }}>
            {t('resource.aiGenerate')}
          </Button>
          <Button icon={<UploadOutlined />} onClick={() => openUpload('file')}>
            {t('resource.upload')}
          </Button>
          <Button type="link" onClick={() => navigate('/shared-center?tab=downloads')}>
            {t('goFileCenter')}
          </Button>
        </Space>
      )}
    </Empty>
  )

  if (!isAdminOrTeacher) {
    return (
      <Layout style={{ height: 'calc(100vh - 112px)', background: 'var(--bg-container)', borderRadius: 8, padding: 24 }}>
        <Typography.Text type="secondary">{t('resource.accessDenied')}</Typography.Text>
      </Layout>
    )
  }

  return (
    <Layout className="resource-shell" style={{ height: 'calc(100vh - 112px)', background: 'var(--bg-container)', borderRadius: 8, overflow: 'auto', padding: embedded ? 0 : 24 }}>
      <PageHeader
        icon={<FolderOutlined />}
        title={t('resource.title')}
        subtitle={t('resource.subtitle')}
        extra={(
          <>
            {/* 主操作全部上首行：AI 生成 + 上传。用户滚到列表底部也一眼看得见 */}
            <Button type="primary" icon={<BulbOutlined />}
              onClick={() => { setAiModalOpen(true); setAiDone(null); }}>
              {t('resource.aiGenerate')}
            </Button>
            <Dropdown
              trigger={['click']}
              menu={{
                items: [
                  { key: 'file', icon: <UploadOutlined />, label: t('resource.uploadFiles') },
                  { key: 'dir', icon: <FolderOpenOutlined />, label: t('resource.uploadDir') },
                  { type: 'divider' as const },
                  { key: 'mkdir', icon: <FolderAddOutlined />, label: t('resource.newFolder') },
                  { type: 'divider' as const },
                  { key: 'hint', disabled: true, label: t('resource.uploadOtherHint') },
                  {
                    key: 'limit', disabled: true,
                    label: t('resource.uploadLimitHint', {
                      max: usage?.max_upload_mb ?? 200, used: usage?.used_str || '-',
                    }),
                  },
                ],
                onClick: ({ key }) => {
                  if (key === 'file') openUpload('file')
                  else if (key === 'dir') openUpload('dir')
                  else if (key === 'mkdir') openNewFolder('')
                },
              }}
            >
              <Button icon={<UploadOutlined />}>
                {t('resource.upload')} <DownOutlined style={{ fontSize: 10, marginInlineStart: 2 }} />
              </Button>
            </Dropdown>
            <AiRuntimeChips density="compact" />
            <Tooltip title={trashCount > 0 ? t('resource.trashWithCount', { count: trashCount }) : t('resource.trash')}>
              <Badge count={trashCount} size="small" offset={[-2, 2]}>
                <Button onClick={openTrash}>{t('resource.trash')}</Button>
              </Badge>
            </Tooltip>
            <Button icon={<ReloadOutlined />} onClick={loadTree} loading={loading}>{t('refresh')}</Button>
          </>
        )}
      />
      <Tabs defaultActiveKey="files" items={[
        {
          key: 'files',
          label: <Space><FolderOutlined />{t('resource.fileManagement')}</Space>,
          children: (
            <Space orientation="vertical" style={{ width: '100%' }} size={16}>
              {/* 单行工具栏：左侧筛选（类型·时间·排序·清除），右侧搜索 + 视图切换；窄屏自动换行 */}
              <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: 12 }}>
                <Space wrap size={8}>
                  <Select
                    mode="multiple"
                    allowClear
                    placeholder={t('resource.filterKind')}
                    value={kindFilter}
                    onChange={setKindFilter}
                    maxTagCount="responsive"
                    style={{ minWidth: 180 }}
                    options={Object.keys(KIND_LABELS).map((k) => ({ value: k, label: resourceKindLabel(k) }))}
                  />
                  {threeStats && threeStats.three_total > 0 && (
                    <Tooltip title={t('resource.threeStatsTip', {
                        n: threeStats.three_total, total: threeStats.marked_total,
                      })}>
                      <Tag color="geekblue" style={{ marginInlineEnd: 0 }}>
                        {t('resource.threeStats', { n: threeStats.three_total })}
                      </Tag>
                    </Tooltip>
                  )}
                  <Segmented
                    value={timeFilter}
                    onChange={(v) => {
                      const next = v as 'all' | '7d' | '30d' | 'semester' | 'custom'
                      setTimeFilter(next)
                      if (next !== 'custom') setRange(null)
                    }}
                    options={[
                      { value: 'all', label: t('resource.timeAll') },
                      { value: '7d', label: t('resource.time7d') },
                      { value: '30d', label: t('resource.time30d') },
                      { value: 'semester', label: t('resource.timeSemester') },
                      { value: 'custom', label: t('resource.timeCustom') },
                    ]}
                  />
                  {/* 日期区间只在选了「自定义」时才占地方：常态下工具栏保持一行 */}
                  {timeFilter === 'custom' && (
                    <DatePicker.RangePicker
                      value={range as any}
                      onChange={(v) => { setRange(v as any); setTimeFilter(v && v[0] && v[1] ? 'custom' : 'all') }}
                    />
                  )}
                  {viewMode === 'grid' && (
                    <Select
                      value={gridSort}
                      onChange={(v) => setGridSort(v)}
                      style={{ width: 110 }}
                      options={[
                        { value: 'time', label: t('resource.sortTime') },
                        { value: 'name', label: t('resource.sortName') },
                        { value: 'size', label: t('resource.sortSize') },
                      ]}
                    />
                  )}
                  {filterActive && (
                    <Button size="small" type="link" onClick={clearFilters}>{t('resource.clearFilters')}</Button>
                  )}
                </Space>
                <Space wrap>
                  <Input
                    placeholder={t('resource.searchPlaceholder')}
                    prefix={<SearchOutlined />}
                    value={searchText}
                    onChange={(e) => setSearchText(e.target.value)}
                    allowClear
                    style={{ width: 200 }}
                  />
                  {checkedKeys.length > 0 && (
                    <Button danger icon={<DeleteOutlined />} onClick={handleBatchDelete}>
                      {t('resource.batchDelete', { count: checkedKeys.length })}
                    </Button>
                  )}
                  <Segmented
                    value={viewMode}
                    onChange={(v) => setViewMode(v as 'tree' | 'grid')}
                    options={[
                      { value: 'tree', icon: <UnorderedListOutlined /> },
                      { value: 'grid', icon: <AppstoreOutlined /> },
                    ]}
                  />
                </Space>
              </div>

              {/* 隐藏的文件选择器：上传入口统一在页头下拉里，这里只是它们的落点 */}
              <input ref={fileInputRef} type="file" multiple
                onChange={handleFileSelect} style={{ display: 'none' }} />
              <input ref={dirInputRef} type="file" multiple
                {...({ webkitdirectory: '', directory: '' } as any)}
                onChange={handleDirSelect} style={{ display: 'none' }} />

              {/* 筛选结果提示 + 截断警示（树/网格两视图通用） */}
              {(filterActive || treeTruncated) && (
                <Space wrap size={12}>
                  {filterActive && (
                    <Typography.Text type="secondary">
                      {t('resource.filterResult', { count: viewMode === 'tree' ? countLeaves(filteredTree) : allFiles.length })}
                    </Typography.Text>
                  )}
                  {treeTruncated && (
                    <Typography.Text type="warning" style={{ fontSize: 12 }}>
                      {t('resource.treeTruncated')}
                    </Typography.Text>
                  )}
                </Space>
              )}

              {/* 树视图 */}
              {viewMode === 'tree' && (
                filteredTree.length > 0 ? (
                  <Card size="small" title={t('resource.dirStructure')}>
                    <Table
                      dataSource={displayTree}
                      rowKey="key"
                      size="small"
                      pagination={{
                        // 目录排在文件之后，默认一页 100 条，尽量让目录留在第一页尾部。
                        // 注意必须受控 + onChange：只写 pageSize 的话，用户改每页条数会被
                        // 这个写死的 prop 立刻覆盖回去，表现就是"改了没反应"。
                        current: treePage,
                        pageSize: treePageSize,
                        showSizeChanger: true,
                        pageSizeOptions: ['20', '50', '100', '200'],
                        showTotal: (n: number) => t('resource.pageTotal', { count: n }),
                        size: 'small' as const,
                        onChange: (page: number, size: number) => {
                          if (size !== treePageSize) { setTreePageSize(size); setTreePage(1) }
                          else setTreePage(page)
                        },
                      }}
                      scroll={{ x: 680 }}
                      expandable={{
                        expandedRowKeys: treeExpanded,
                        onExpandedRowsChange: (keys: any) => setTreeExpanded(keys as React.Key[]),
                      }}
                      rowSelection={{
                        selectedRowKeys: checkedKeys,
                        // 级联勾选：勾目录=整棵子树进选中集（与旧树视图一致），
                        // 父子键同时提交也没问题——批量删除后端先删父目录、子项标"已随所在目录删除"
                        checkStrictly: false,
                        preserveSelectedRowKeys: true,
                        onChange: (keys: any) => setCheckedKeys((keys || []).map(String)),
                      }}
                      columns={[
                        {
                          title: t('resource.colName'), dataIndex: 'title', key: 'title',
                          render: (name: string, node: any) => node.isLeaf ? (
                            <Space style={{ cursor: 'pointer' }}
                              onClick={() => setPreviewFile({ url: authedFileUrl('/api/files/' + username + '/html/' + node.key), name })}>
                              {getFileIcon(name)}
                              <Tooltip title={name}>
                                <span style={{ overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap', display: 'inline-block', maxWidth: 380, verticalAlign: 'bottom' }}>{name}</span>
                              </Tooltip>
                            </Space>
                          ) : (
                            <Space><FolderOutlined /><Typography.Text strong>{name}/</Typography.Text></Space>
                          ),
                        },
                        {
                          title: t('resource.colKind'), key: 'kind', width: 140,
                          render: (_: unknown, node: any) => (node.isLeaf && node.sub_kind)
                            ? <Space size={4}>
                              <KindTag path={node.key} kind={node.sub_kind} setBy={node.sub_kind_set_by} onChanged={loadTree} />
                              <RenderTag render={node.render} />
                            </Space>
                            : <Typography.Text type="secondary" style={{ fontSize: 12 }}>-</Typography.Text>,
                        },
                        {
                          title: t('resource.colSize'), dataIndex: 'size', key: 'size', width: 90,
                          sorter: (a: any, b: any) => (a.size || 0) - (b.size || 0),
                          render: (sz: number, node: any) => (!node.isLeaf || sz == null) ? '-' : sz < 1024 ? sz + 'B' : sz < 1048576 ? (sz / 1024).toFixed(1) + 'KB' : (sz / 1048576).toFixed(1) + 'MB',
                        },
                        {
                          title: t('resource.colMtime'), dataIndex: 'mtime', key: 'mtime', width: 110,
                          sorter: (a: any, b: any) => (a.mtime || '').localeCompare(b.mtime || ''),
                          render: (m: string, node: any) => (node.isLeaf && m)
                            ? <Tooltip title={fullTime(m)}><Typography.Text type="secondary" style={{ fontSize: 12 }}>{relativeTime(m)}</Typography.Text></Tooltip>
                            : '-',
                        },
                        {
                          title: t('resource.colActions'), key: 'actions', width: 150,
                          render: (_: unknown, node: any) => (
                            <Space>
                              {!node.isLeaf && (
                                <>
                                  <Tooltip title={t('resource.uploadHere')}>
                                    <Button type="link" size="small" icon={<UploadOutlined />}
                                      onClick={(e) => { e.stopPropagation(); openUpload('file', String(node.key)) }} />
                                  </Tooltip>
                                  <Tooltip title={t('resource.newSubFolder')}>
                                    <Button type="link" size="small" icon={<FolderAddOutlined />}
                                      onClick={(e) => { e.stopPropagation(); openNewFolder(String(node.key)) }} />
                                  </Tooltip>
                                </>
                              )}
                              <Tooltip title={t('resource.rename')}>
                                <Button type="link" size="small" icon={<EditOutlined />}
                                  onClick={(e) => { e.stopPropagation(); openRename(node.key, node.title) }} />
                              </Tooltip>
                              <Tooltip title={t('resource.delete')}>
                                <Button type="link" size="small" danger icon={<DeleteOutlined />}
                                  onClick={(e) => { e.stopPropagation(); handleDelete(node.key) }} />
                              </Tooltip>
                            </Space>
                          ),
                        },
                      ]}
                    />
                  </Card>
                ) : renderEmptyState()
              )}

              {/* 网格视图 */}
              {viewMode === 'grid' && (
                allFiles.length > 0 ? (
                  <>
                    <div className="resource-grid" style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fill, minmax(180px, 1fr))', gap: 12 }}>
                      {gridFiles.slice((gridPage - 1) * GRID_PAGE_SIZE, gridPage * GRID_PAGE_SIZE).map((file) => (
                        <Card
                          key={file.path}
                          onClick={() => setPreviewFile({ url: authedFileUrl(`/api/files/${username}/html/${file.path}`), name: file.name })}
                          size="small"
                          hoverable
                          style={{ position: 'relative' }}
                          styles={{ body: { padding: 16, textAlign: 'center' as const } }}
                          actions={[
                            <Tooltip title={t('resource.preview')} key="preview">
                              <EyeOutlined onClick={(e) => {
                                e.stopPropagation()
                                setPreviewFile({ url: authedFileUrl(`/api/files/${username}/html/${file.path}`), name: file.name })
                              }} />
                            </Tooltip>,
                            <Tooltip title={t('resource.rename')} key="rename">
                              <EditOutlined onClick={(e) => { e.stopPropagation(); openRename(file.path, file.name); }} />
                            </Tooltip>,
                            <Tooltip title={t('resource.delete')} key="delete">
                              <DeleteOutlined style={{ color: '#ff4d4f' }} onClick={(e) => { e.stopPropagation(); handleDelete(file.path); }} />
                            </Tooltip>,
                          ]}
                        >
                          <Checkbox
                            checked={checkedKeys.includes(file.path)}
                            onClick={(e) => e.stopPropagation()}
                            onChange={(e) => setCheckedKeys((prev) => e.target.checked
                              ? [...prev, file.path]
                              : prev.filter((k) => k !== file.path))}
                            style={{ position: 'absolute', top: 8, left: 8, zIndex: 1 }}
                          />
                          <div style={{ fontSize: 36, lineHeight: 1, marginBottom: 8 }}>
                            {getFileIcon(file.name)}
                          </div>
                          <Tooltip title={file.name}>
                            <div className="resource-file-name" style={{ fontSize: 13, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
                              {file.name}
                            </div>
                          </Tooltip>
                          <div style={{ marginTop: 2, minHeight: 16, fontSize: 11 }}>
                            {file.mtime && (
                              <Tooltip title={fullTime(file.mtime)}>
                                <Typography.Text type="secondary">{relativeTime(file.mtime)}</Typography.Text>
                              </Tooltip>
                            )}
                          </div>
                          <div style={{ marginTop: 4, minHeight: 18 }}>
                            {file.sub_kind && (
                              <Space size={4}>
                                <KindTag path={file.path} kind={file.sub_kind} setBy={file.sub_kind_set_by} onChanged={loadTree} />
                                <RenderTag render={file.render} />
                              </Space>
                            )}
                          </div>
                        </Card>
                      ))}
                    </div>
                    <div style={{ display: 'flex', justifyContent: 'center', marginTop: 16 }}>
                      <Pagination
                        current={gridPage}
                        total={gridFiles.length}
                        pageSize={GRID_PAGE_SIZE}
                        showSizeChanger
                        showTotal={(total) => t('resource.totalFiles', { count: total })}
                        pageSizeOptions={['10', '20', '30', '50']}
                        onChange={(p) => setGridPage(p)}
                      />
                    </div>
                  </>
                ) : renderEmptyState()
              )}
            </Space>
          ),
        },
      ]} />

      {/* ── AI 生成 HTML 弹窗 ── */}
      <Modal mask={{ closable: false }} title={t('resource.aiModalTitle')} open={aiModalOpen}
        onCancel={() => setAiModalOpen(false)}
        width={640}
        footer={null}
        destroyOnHidden>
        <Space orientation="vertical" style={{ width: '100%' }} size={16}>
          {/* 类型选择 */}
          <div>
            <Typography.Text strong style={{ marginBottom: 8, display: 'block' }}>{t('resource.resourceType')}</Typography.Text>
              <Radio.Group value={aiGenType} onChange={(e) => handleAiTypeChange(e.target.value)}
              className="ai-gen-type-group">
              <Radio.Button value="animation">{t('resource.typeAnimation')}</Radio.Button>
              <Radio.Button value="quiz">{t('resource.typeQuiz')}</Radio.Button>
              <Radio.Button value="practice">{t('resource.typePractice')}</Radio.Button>
              <Radio.Button value="interactive">{t('resource.typeInteractive')}</Radio.Button>
              <Radio.Button value="custom">{t('resource.typeCustom')}</Radio.Button>
            </Radio.Group>
          </div>

          {/* 学科 & 年级（放在知识点之前：知识点下拉按学科联动过滤） */}
          <Space>
            <div>
              <Typography.Text strong style={{ marginBottom: 4, display: 'block' }}>{t('resource.subjectLabel')}</Typography.Text>
              <Select
                value={aiSubject || undefined}
                onChange={(v) => setAiSubject(v || '')}
                allowClear
                placeholder={t('resource.subjectPlaceholder')}
                style={{ width: 180 }}
                loading={aiSubjectOptions.length === 0}
                options={aiSubjectOptions.map(s => ({ value: s, label: s }))}
              />
            </div>
            <div>
              <Typography.Text strong style={{ marginBottom: 4, display: 'block' }}>{t('resource.gradeLabel')}</Typography.Text>
              <Select
                value={aiGrade || undefined}
                onChange={(v) => setAiGrade(v || '')}
                allowClear
                placeholder={t('resource.gradePlaceholder')}
                style={{ width: 140 }}
                loading={aiGradeOptions.length === 0}
                options={aiGradeOptions.map(g => ({ value: g, label: g }))}
              />
            </div>
          </Space>

          {/* 交互式实验 - 呈现方式（2D 画布 / 3D 场景）+ 各自的形态选择 */}
          {aiGenType === 'interactive' && (
            <>
              <div>
                <Typography.Text strong style={{ marginBottom: 4, display: 'block' }}>
                  {t('resource.renderMode')}
                </Typography.Text>
                <Segmented
                  value={aiRenderMode}
                  onChange={(v) => setAiRenderMode(v as 'canvas2d' | 'three')}
                  options={[
                    { value: 'canvas2d', label: t('resource.renderCanvas') },
                    { value: 'three', label: t('resource.renderThree') },
                  ]}
                />
                {aiRenderMode === 'three' && (
                  <Typography.Text type="secondary" style={{ fontSize: 12, display: 'block', marginTop: 6, lineHeight: 1.6 }}>
                    {t('resource.threeHint')}
                  </Typography.Text>
                )}
              </div>
              {aiRenderMode === 'three' ? (
                <div>
                  <Typography.Text strong style={{ marginBottom: 4, display: 'block' }}>
                    {t('resource.sceneRecipe')} <span style={{ color: '#ff4d4f' }}>*</span>
                  </Typography.Text>
                  <Select
                    value={aiSceneRecipe}
                    onChange={(v) => { setAiSceneRecipe(v); setAiRecipeTouched(true) }}
                    style={{ width: '100%' }}
                    placeholder={t('resource.sceneRecipePlaceholder')}
                    optionFilterProp="label"
                    showSearch
                    options={aiRecipeOptions}
                  />
                </div>
              ) : (
              <div>
                <Typography.Text strong style={{ marginBottom: 4, display: 'block' }}>
                  {t('resource.expCategory')} <span style={{ color: '#ff4d4f' }}>*</span>
                </Typography.Text>
                <Select
                  value={aiExpCategory}
                  onChange={(v) => setAiExpCategory(v)}
                  style={{ width: '100%' }}
                  placeholder={t('resource.expCategoryPlaceholder')}
                  options={resourcesApi.EXPERIMENT_CATEGORIES.map(cat => ({
                    value: cat.value,
                    label: `${cat.label} — ${cat.desc}`,
                  }))}
                />
              </div>
              )}
              <div>
                <Typography.Text strong style={{ marginBottom: 4, display: 'block' }}>
                  {t('resource.expTopic')} <span style={{ color: '#ff4d4f' }}>*</span>
                </Typography.Text>
                <KnowledgePointSelect
                  subject={aiSubject}
                  value={splitKps(aiTopic)}
                  onChange={(v) => setAiTopic(joinKps(v as string[]))}
                  placeholder={t('resource.expTopicPlaceholder')}
                  style={{ width: '100%' }}
                />
              </div>
              <div>
                <Typography.Text strong style={{ marginBottom: 4, display: 'block' }}>
                  {t('resource.expCustomReq')} <span style={{ color: 'var(--text-tertiary)', fontWeight: 400 }}>{t('resource.expCustomReqOptional')}</span>
                </Typography.Text>
                <Input.TextArea
                  rows={3}
                  placeholder={t('resource.expCustomReqPlaceholder')}
                  value={aiCustomPrompt}
                  onChange={(e) => setAiCustomPrompt(e.target.value)}
                />
              </div>
            </>
          )}

          {/* 知识点（非交互式且非自定义）：与同步练习同款统一控件（下拉选课程知识点 + 手输） */}
          {aiGenType !== 'custom' && aiGenType !== 'interactive' ? (
            <div>
              <Typography.Text strong style={{ marginBottom: 4, display: 'block' }}>
                {t('resource.topicLabel')} <span style={{ color: '#ff4d4f' }}>*</span>
              </Typography.Text>
              <KnowledgePointSelect
                subject={aiSubject}
                value={splitKps(aiTopic)}
                onChange={(v) => setAiTopic(joinKps(v as string[]))}
                style={{ width: '100%' }}
              />
            </div>
          ) : null}

          {/* 自定义 HTML */}
          {aiGenType === 'custom' ? (
            <div>
              <Typography.Text strong style={{ marginBottom: 4, display: 'block' }}>
                {t('resource.customReqLabel')} <span style={{ color: '#ff4d4f' }}>*</span>
              </Typography.Text>
              <Input.TextArea
                rows={5}
                placeholder={t('resource.customReqPlaceholder')}
                value={aiCustomPrompt}
                onChange={(e) => setAiCustomPrompt(e.target.value)}
              />
            </div>
          ) : null}

          {/* 主题选择 */}
          {aiThemes.length > 0 && (
            <div>
              <Typography.Text strong style={{ marginBottom: 4, display: 'block' }}>{t('resource.themeLabel')}</Typography.Text>
              <Select
                value={aiTheme || undefined}
                onChange={(v) => setAiTheme(v || '')}
                style={{ width: '100%' }}
                placeholder={t('resource.themePlaceholder')}
                options={aiThemes.map(t => ({
                  value: t.id,
                  label: `${t.icon} ${t.name} — ${t.desc}`,
                }))}
              />
            </div>
          )}

          {/* 题目数量（只有答题/练习两类页面有"题目"概念） */}
          {(aiGenType === 'quiz' || aiGenType === 'practice') && (
            <Space size={8} align="center" wrap>
              <Typography.Text strong style={{ fontSize: 13 }}>{t('resource.questionCountLabel')}</Typography.Text>
              <InputNumber
                size="small"
                min={1}
                max={aiGenType === 'practice' ? 50 : 30}
                value={aiQuestionCount}
                onChange={(v) => {
                  setAiQuestionCountTouched(true)
                  setAiQuestionCount(v || (aiGenType === 'practice' ? 15 : 10))
                }}
                style={{ width: 84 }}
              />
              <Tooltip title={t('resource.questionCountHint')}>
                <Typography.Text type="secondary" style={{ fontSize: 12 }}>({t('resource.bankFirstNote')})</Typography.Text>
              </Tooltip>
            </Space>
          )}

          {/* ── 配图增强开关（仅交互式/自定义类型生效，其它类型隐藏，避免"开着没接线"） ── */}
          {(aiGenType === 'interactive' || aiGenType === 'custom') && (
            <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between',
              padding: '10px 14px', background: '#f6f8fa', borderRadius: 8, border: '1px solid #e8ecf0' }}>
              <div>
                <Typography.Text strong style={{ fontSize: 13 }}>{t('resource.autoMediaLabel')}</Typography.Text>
                <Typography.Text type="secondary" style={{ fontSize: 12, display: 'block', marginTop: 2 }}>
                  {t('resource.autoMediaDesc')}
                </Typography.Text>
              </div>
              <Switch checked={enableMediaGen} onChange={setEnableMediaGen} size="small" />
            </div>
          )}

          {/* 生成按钮 / 完成状态 */}
          {aiDone ? (
            <div style={{ textAlign: 'center', padding: '16px 0' }}>
              <Typography.Text type="success" style={{ fontSize: 16, display: 'block', marginBottom: 8 }}>
                {t('resource.generatedSuccess')}
              </Typography.Text>
              {aiDone.fileName && aiDone.fileName !== 'index.html' && (
                <Typography.Text type="secondary" style={{ fontSize: 12, display: 'block', marginBottom: 4 }}>
                  {t('resource.fileLabel')}{aiDone.fileName}
                </Typography.Text>
              )}
              {aiDone.path && (
                <Typography.Text type="secondary" style={{ fontSize: 12, display: 'block', marginBottom: 16, wordBreak: 'break-all' }}>
                  {t('resource.resultPathLabel')}{aiDone.path}
                </Typography.Text>
              )}
              <Button type="primary" size="large" icon={<EyeOutlined />}
                href={aiDone.fileUrl} target="_blank" rel="noopener noreferrer"
                style={{ marginBottom: 12 }}>
                {t('resource.openPreview')}
              </Button>
              <br />
              <Space>
                <Button icon={<SearchOutlined />}
                  onClick={() => {
                    setAiModalOpen(false)
                    setAiDone(null)
                    setViewMode('tree')
                    setSearchText(aiDone.locate || aiDone.fileName)
                  }}>
                  {t('resource.locateInTree')}
                </Button>
                <Button onClick={() => { setAiModalOpen(false); setAiDone(null) }}>
                  {t('resource.finish')}
                </Button>
              </Space>
            </div>
          ) : (
            // 吸底：弹窗内容再长，「生成并保存」也不用滚动去找
            <div className="res-gen-footer">
              <Button type="primary" block size="large"
                icon={aiWorking ? <LoadingOutlined /> : <BulbOutlined />}
                loading={aiWorking}
                disabled={aiWorking || (aiGenType === 'custom'
                  ? !aiCustomPrompt.trim()
                  : aiGenType === 'interactive'
                    ? !(aiTopic.trim() || aiCustomPrompt.trim())
                    : !aiTopic.trim())}
                onClick={handleAiGenerate}
              >
                {aiWorking ? t('resource.generating') : t('resource.generateAndSave')}
              </Button>
            </div>
          )}
        </Space>
      </Modal>

      {/* 重命名弹窗 */}
      <Modal mask={{ closable: false }} title={t('resource.renameModalTitle')} open={renameModal}
        onOk={handleRename} onCancel={() => setRenameModal(false)}
        okText={t('resource.renameOk')} cancelText={t('resource.renameCancel')}>
        <Space orientation="vertical" style={{ width: '100%' }}>
          <Typography.Text type="secondary">{t('resource.renameOriginalName')}{renameOld}</Typography.Text>
          <Input value={renameNew} onChange={(e) => setRenameNew(e.target.value)}
            onPressEnter={handleRename} placeholder={t('resource.renamePlaceholder')} />
        </Space>
      </Modal>

      {/* 新建目录弹窗 */}
      <Modal mask={{ closable: false }} title={t('resource.newFolder')} open={folderModalOpen}
        onOk={handleCreateFolder} onCancel={() => setFolderModalOpen(false)}
        okText={t('resource.create')} cancelText={t('resource.renameCancel')}>
        <Space orientation="vertical" style={{ width: '100%' }}>
          {folderParentRef.current && (
            <Typography.Text type="secondary">
              {t('resource.newFolderIn', { path: folderParentRef.current })}
            </Typography.Text>
          )}
          <Input value={folderName} onChange={(e) => setFolderName(e.target.value)}
            onPressEnter={handleCreateFolder} placeholder={t('resource.folderNamePlaceholder')}
            autoFocus maxLength={60} />
        </Space>
      </Modal>

      {/* 回收站：与「文件中心」共用，抽屉里按来源打标签 */}
      <ResourceTrashDrawer
        open={trashOpen}
        onClose={() => setTrashOpen(false)}
        onChanged={() => { refreshTrashCount(); loadTree(); loadUsage() }}
      />

      <style>{`
        .guide-markdown-content h1 { font-size: 1.6em; margin-top: 1.2em; margin-bottom: 0.5em; padding-bottom: 0.3em; border-bottom: 1px solid #eee; }
        .guide-markdown-content h2 { font-size: 1.35em; margin-top: 1.2em; margin-bottom: 0.5em; }
        .guide-markdown-content h3 { font-size: 1.15em; margin-top: 1em; }
        .guide-markdown-content p { line-height: 1.8; margin-bottom: 0.8em; color: #333; }
        .guide-markdown-content code { background: #f5f5f5; padding: 2px 6px; border-radius: 3px; font-size: 0.9em; color: #d63384; }
        .guide-markdown-content pre { background: #1e1e1e; color: #d4d4d4; padding: 16px; border-radius: 6px; overflow-x: auto; margin: 12px 0; }
        .guide-markdown-content pre code { background: none; color: inherit; padding: 0; font-size: 0.88em; }
        .guide-markdown-content table { border-collapse: collapse; width: 100%; margin: 12px 0; }
        .guide-markdown-content th, .guide-markdown-content td { border: 1px solid #e0e0e0; padding: 8px 12px; text-align: left; }
        .guide-markdown-content th { background: #fafafa; font-weight: 600; }
        .guide-markdown-content ul, .guide-markdown-content ol { line-height: 1.8; padding-left: 2em; margin-bottom: 0.8em; }
        .guide-markdown-content blockquote { border-left: 4px solid #8b5cf6; padding: 8px 16px; margin: 12px 0; background: #f8f6ff; color: #555; }
        .guide-markdown-content hr { border: none; border-top: 1px solid #eee; margin: 1.5em 0; }
        .guide-markdown-content img { max-width: 100%; }
        .resource-tree-node:hover .resource-tree-actions {
          opacity: 1 !important;
        }
        .res-gen-footer {
          position: sticky;
          bottom: -24px;
          margin: 0 -24px -24px;
          padding: 12px 24px 16px;
          background: var(--bg-container);
          border-top: 1px solid var(--border-color);
        }
        .ai-gen-type-group .ant-radio-button-wrapper {
          flex: 1;
          text-align: center;
          height: 48px;
          line-height: 48px;
          padding: 0 8px;
          white-space: nowrap;
        }
        .ai-gen-type-group {
          display: flex;
          width: 100%;
          gap: 8px;
        }
        .ai-gen-type-group .ant-radio-button-wrapper:not(:first-child)::before {
          display: none !important;
        }
      `}</style>
      <FilePreviewModal file={previewFile} onClose={() => setPreviewFile(null)} storageKey="smartkb_preview_mgmt_v1" />
    </Layout>
  )
}

export default ResourceMgmtPage
