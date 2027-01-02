import React, { useState, useEffect, useCallback, useMemo, useRef } from 'react'
import { useTranslation, Trans } from 'react-i18next'
import { useNavigate, useSearchParams } from 'react-router-dom'
import { Card, Tabs, Form, Input, InputNumber, Button, Switch, Radio, Spin, Typography, Divider, Space, Alert, Tag, Checkbox, Select, Tooltip, Collapse } from 'antd'
import { message, modalApi } from '../utils/feedback'
import { swallowLoadError } from '../utils/loadError'
import {
  SaveOutlined, SettingOutlined, ReloadOutlined, WarningOutlined, ExclamationCircleOutlined,
  SyncOutlined, DownloadOutlined, RollbackOutlined, SearchOutlined, DeleteOutlined, EyeOutlined,
  CheckCircleOutlined, CloseCircleOutlined, EditOutlined, DownOutlined, BarChartOutlined,
  DesktopOutlined, AppstoreOutlined, CloudUploadOutlined, ControlOutlined, InfoCircleOutlined,
  PlusOutlined, HistoryOutlined,
} from '@ant-design/icons'
import { Modal, Timeline, Progress, Descriptions, Table } from 'antd'
import apiClient from '../api/client'
import { authedFileUrl } from '../api/client'
import BackupPanel from '../components/BackupPanel'
import OpenmaicEngineStatus from '../components/OpenmaicEngineStatus'
import { TagListInput, DurationPicker, SuggestionInput } from '../components/systemConfig/FieldControls'
import { useAuthStore } from '../stores/authStore'
import { asrSelfCheck, type AsrCheckResult } from '../api/explore'
import StoragePanel from '../components/explore/StoragePanel'
import { TLDrawLicenseStatus } from '../components/TLDrawLicenseGate'
import PageHeader from '../components/PageHeader'
import { useAiRuntimeStore } from '../stores/aiRuntimeStore'
import {
  fetchSkills, fetchSkillDetail, updateEnabledSkills, reloadSkills, updateSkillContent,
  fetchSkillStats,
  type SkillInfo, type SkillDetail, type SkillStatsResponse,
} from '../api/skills'
import {
  checkVersion, startUpgrade, getUpgradeStatus,
  rollback as apiRollback, getHistory, deleteHistory, deleteHistoryBatch,
  cancelUpgrade, createBackup, ackMigrations,
  type VersionInfo, type UpgradeProgress,
} from '../api/upgrade'

const { Title, Text } = Typography

// ── 全局配置表单 ──
//
// 三级结构：分区(zone) → 小节(section) → 字段。渲染顺序就是 GLOBAL_CONFIG_FIELDS 的声明顺序，
// 新增一项只要挑一个小节加一行，左侧导航、搜索、脏值统计都会自动跟上。
//
// 关于「生效方式」：所有配置都是运行时经 backend get_config_value() 读取（走 mtime 缓存），
// 保存即生效、不需要重启服务。以下三类例外用 scope 标注：
//   nextRound = 下一轮后台任务生效（后台节拍到了才重读）
//   nextLogin = 只对新的登录会话生效
//   restart   = 进程内缓存的资源（如 AI 线程池）在启动时建好，改完要重启服务
//
// 关于「常用/高级」：level='advanced' 的项默认收在「高级参数」里。判定口径是
// 「改它需要懂实现原理」——不含业务决策的调参项（token 预算、后台节拍、审计阈值）一律进高级。

type EffScope = 'nextRound' | 'nextLogin' | 'restart'

/** 枚举/二选一：options 直接给出候选值（保存值 -> 展示文案 key） */
interface FieldOption {
  value: string | boolean
  labelKey: string
}

interface ConfigField {
  key: string
  labelKey: string
  descKey?: string
  /** 完整说明（原理、注意事项、取值范围）。说明行只放一句话，长文进 label 旁的 ⓘ */
  longDescKey?: string
  type: 'text' | 'password' | 'number' | 'float' | 'boolean' | 'kv' | 'tags' | 'roles' | 'notifications' | 'question_types' | 'wrong_book_sources' | 'model_select' | 'tts_model' | 'tts_voice' | 'image_size' | 'select' | 'radio' | 'login_gate' | 'tags_select' | 'duration' | 'combobox'
  /** 字段旁的附加动作按钮（目前只有语音识别自检） */
  action?: 'asr_check' | 'news_discover' | 'tldraw_license'
  group: string
  /** 面向管理员的常用项，默认可见；未标注 = advanced */
  level?: 'basic' | 'advanced'
  /**
   * 小节内的二级分类（i18n key）。同一小节参数太多时（AI 输出与解析有 30+ 项）
   * 按用途归组、**默认收起**，标题行直接显示当前取值，不用点开就能核对。
   * 归了组的项不再进 basic/advanced 两个列表，避免重复渲染。
   */
  bucket?: string
  /**
   * 存储形态（提交给后端的 JSON 类型）。**与控件无关**：
   * list = string[]，csv = "3,4,5"，其余按 type 推导成纯量。
   * 换控件只改渲染，提交形态由这里决定 —— 后端读取/校验不用跟着改。
   */
  storage?: 'list' | 'csv'
  /** tags_select 的候选值（可点选，也可自填） */
  presets?: string[]
  /** tags_select 的扩展名模式：补前导点、转小写、按 ^\.[A-Za-z0-9]{1,10}$ 校验 */
  extMode?: boolean
  required?: boolean
  placeholderKey?: string
  /** 数字单位（i18n key）：渲染成输入框后缀，配合后端 /api/config/meta 下发的范围 */
  unitKey?: string
  /** 生效方式，未标注即保存后立即生效 */
  scope?: EffScope
  /** model_select 用：向 /api/config/model-options 取哪一类候选 */
  optionsKind?: 'chat' | 'long' | 'vl' | 'image' | 'ollama' | 'ollama_embed'
  /** tts_voice 用：置顶一个「自动（按模型挑选）」空值选项（播客音色留空 = 交给后端自选） */
  autoOption?: boolean
  /** select / radio 的候选值 */
  options?: FieldOption[]
  /** 改动会影响安全面或难以挽回，保存前统一二次确认 */
  danger?: boolean
}

interface ConfigZone {
  id: string
  titleKey: string
  descKey: string
  sections: string[]
}

// 分区口径：按「谁在什么场景下改」切，而不是按技术模块切。
// 学校与展示 = 管理员首次部署填一次；教学与激励 = 教务处/年级主任日常调；
// AI 能力 = 需要懂模型与计费；存储与安全 = 运维/安全。
const CONFIG_ZONES: ConfigZone[] = [
  {
    id: 'school',
    titleKey: 'zone_school',
    descKey: 'zone_school_desc',
    sections: ['brand', 'curriculum', 'notify', 'showcase'],
  },
  {
    id: 'teaching',
    titleKey: 'zone_teaching',
    descKey: 'zone_teaching_desc',
    sections: ['incentive', 'reward', 'wrongbook', 'portrait', 'classdrill', 'classladder', 'news', 'briefing'],
  },
  {
    id: 'ai',
    titleKey: 'zone_ai',
    descKey: 'zone_ai_desc',
    sections: ['credentials', 'models', 'ollama', 'knowledgebase', 'imagegen', 'tts', 'asr', 'chat', 'quality', 'aioutput', 'memory', 'grading', 'explore', 'docx'],
  },
  {
    id: 'plugins',
    titleKey: 'zone_plugins',
    descKey: 'zone_plugins_desc',
    sections: ['openmaic'],
  },
  {
    id: 'storage',
    titleKey: 'zone_storage',
    descKey: 'zone_storage_desc',
    sections: ['upload', 'quota', 'session', 'guard', 'logs', 'upgrade'],
  },
]

// 小节总数由 sections 累加得出，不再手写（曾出现「5 个小节」其实传的是分区数）
const TOTAL_SECTIONS = CONFIG_ZONES.reduce((n, z) => n + z.sections.length, 0)

const SECTION_TITLES: Record<string, string> = {
  brand: 'group_brand',
  curriculum: 'group_curriculum',
  notify: 'group_notify',
  incentive: 'group_incentive',
  reward: 'group_reward',
  wrongbook: 'group_wrongbook',
  showcase: 'group_showcase',
  credentials: 'group_credentials',
  models: 'group_models',
  ollama: 'group_ollama',
  knowledgebase: 'group_knowledgebase',
  openmaic: 'group_openmaic',
  chat: 'group_chat',
  quality: 'group_quality',
  aioutput: 'group_aioutput',
  memory: 'group_memory',
  grading: 'group_grading',
  docx: 'group_docx',
  imagegen: 'group_imagegen',
  tts: 'group_tts',
  asr: 'group_asr',
  explore: 'group_explore',
  classdrill: 'group_classdrill',
  classladder: 'group_classladder',
  news: 'group_news',
  briefing: 'group_briefing',
  portrait: 'group_portrait',
  upload: 'group_upload',
  quota: 'group_quota',
  session: 'group_session',
  guard: 'group_guard',
  logs: 'group_logs',
  upgrade: 'group_upgrade',
}

// 锚点导航与小节 DOM id 的前缀
const SECTION_DOM_ID = 'cfg-sec-'

/** 语音识别自检：后端用 1 秒静音样本探活（不烧 token），结果逐项列明 */
const AsrCheckButton: React.FC = () => {
  const { t } = useTranslation('system')
  const [busy, setBusy] = useState(false)
  const [res, setRes] = useState<AsrCheckResult | null>(null)
  const run = async () => {
    setBusy(true)
    try {
      setRes(await asrSelfCheck())
    } catch (e: any) {
      setRes({
        ok: false, model: '', enabled: false, api_base: '', latency_ms: 0, http_status: 0, text: '',
        error: e?.response?.data?.detail || t('asrCheckReqFail'),
      })
    } finally {
      setBusy(false)
    }
  }
  const row = (k: string, v: React.ReactNode) => (
    <div style={{ display: 'flex', gap: 10, padding: '4px 0', fontSize: 13 }}>
      <span style={{ width: 104, flex: '0 0 auto', color: 'var(--text-tertiary)' }}>{k}</span>
      <span style={{ flex: 1, wordBreak: 'break-all' }}>{v}</span>
    </div>
  )
  return (
    <>
      <Button size="small" type="link" style={{ padding: '0 4px', height: 20 }} loading={busy}
        onClick={(e) => { e.preventDefault(); void run() }}>{t('asrCheckBtn')}</Button>
      <Modal open={!!res} title={t('asrCheckTitle')} onCancel={() => setRes(null)} footer={null} width={560}>
        {res && (
          <div>
            <div style={{ marginBottom: 10, fontWeight: 600, color: res.ok ? '#389e0d' : '#cf1322' }}>
              {res.ok ? t('asrCheckOk') : t('asrCheckFail')}
            </div>
            {row(t('asrCheckModel'), res.model || '—')}
            {row(t('asrCheckEnabled'), res.enabled ? t('switchOn') : t('asrCheckOff'))}
            {row(t('asrCheckLatency'), res.latency_ms ? res.latency_ms + ' ms' : '—')}
            {row(t('asrCheckHttp'), res.http_status || '—')}
            {row(t('asrCheckApiBase'), res.api_base || '—')}
            {row(t('asrCheckText'), res.text || '—')}
            {res.error ? row(t('asrCheckError'), <span style={{ color: '#cf1322' }}>{res.error}</span>) : null}
          </div>
        )}
      </Modal>
    </>
  )
}

// 生效方式 -> 徽标文案（未标注 scope 的项保存后立即生效，不加徽标）
const SCOPE_TAG_KEYS: Record<NonNullable<ConfigField['scope']>, string> = {
  nextRound: 'scopeNextRound',
  nextLogin: 'scopeNextLogin',
  restart: 'scopeRestart',
}

// 枚举字段的候选值集中在这里，避免散落在 JSX 里
const BANK_MODE_OPTIONS: FieldOption[] = [
  { value: true, labelKey: 'optBankModeBank' },
  { value: false, labelKey: 'optBankModeAi' },
]
const RANK_MODE_OPTIONS: FieldOption[] = [
  { value: 'top30', labelKey: 'optRankTop30' },
  { value: 'top10', labelKey: 'optRankTop10' },
  { value: 'all', labelKey: 'optRankAll' },
  { value: 'none', labelKey: 'optRankNone' },
]

const LOG_ROTATION_OPTIONS: FieldOption[] = [
  { value: 'size', labelKey: 'optLogRotationSize' },
  { value: 'day', labelKey: 'optLogRotationDay' },
  { value: 'both', labelKey: 'optLogRotationBoth' },
]
const MC_SCORING_OPTIONS: FieldOption[] = [
  { value: 'strict', labelKey: 'optMcStrict' },
  { value: 'partial', labelKey: 'optMcPartial' },
]

const DOCX_FONT_OPTIONS: FieldOption[] = [
  { value: '宋体', labelKey: 'optFontSong' },
  { value: '黑体', labelKey: 'optFontHei' },
  { value: '楷体', labelKey: 'optFontKai' },
  { value: '仿宋', labelKey: 'optFontFang' },
  { value: '微软雅黑', labelKey: 'optFontYaHei' },
  { value: '等线', labelKey: 'optFontDeng' },
]
const SKILL_SEGMENT_OPTIONS: FieldOption[] = [
  { value: 'system', labelKey: 'optSegmentSystem' },
  { value: 'inline', labelKey: 'optSegmentInline' },
]
const LADDER_SKIN_OPTIONS: FieldOption[] = [
  { value: 'cloud', labelKey: 'optSkinCloud' },
  { value: 'sunrise', labelKey: 'optSkinSunrise' },
  { value: 'mint', labelKey: 'optSkinMint' },
  { value: 'star', labelKey: 'optSkinStar' },
  { value: 'cyber', labelKey: 'optSkinCyber' },
  { value: 'academy', labelKey: 'optSkinAcademy' },
  { value: 'classic', labelKey: 'optSkinClassic' },
]
const PORTRAIT_PERIOD_OPTIONS: FieldOption[] = [
  { value: false, labelKey: 'optPeriodWeekly' },
  { value: true, labelKey: 'optPeriodMonthly' },
]
const BRIEFING_YEAR_MODE_OPTIONS: FieldOption[] = [
  { value: 'school_year', labelKey: 'optBriefingSchoolYear' },
  { value: 'calendar', labelKey: 'optBriefingCalendar' },
]

// ── 列表型字段的候选值 ──
// 只作"点一下就能加"的快捷项，清单外的值一律允许自填（与后端 _STRLIST_KEYS 的语义一致）。
const IMAGE_EXT_PRESETS = ['.jpg', '.jpeg', '.png', '.gif', '.bmp', '.webp', '.tiff']
const DOC_EXT_PRESETS = ['.txt', '.md', '.pdf', '.doc', '.docx', '.xls', '.xlsx', '.ppt', '.pptx', '.csv', '.json', '.html', '.htm']
const HOMEWORK_EXT_PRESETS = ['.docx', '.pdf', '.txt', '.md', '.xlsx', '.pptx', '.jpg', '.jpeg', '.png', '.webp', '.bmp']
// 百炼 OpenAI 兼容端点：国内站 / 国际站。自建网关、私有代理照旧手填
const QWEN_ENDPOINT_PRESETS = [
  'https://dashscope.aliyuncs.com/compatible-mode/v1',
  'https://dashscope-intl.aliyuncs.com/compatible-mode/v1',
]
// ── 本地引擎（Ollama）── 三档模式文案与 backend/llm_provider.py 注释同口径
const AI_MODE_OPTIONS: FieldOption[] = [
  { value: 'cloud', labelKey: 'optAiModeCloud' },
  { value: 'hybrid', labelKey: 'optAiModeHybrid' },
  { value: 'local', labelKey: 'optAiModeLocal' },
]
const LOCAL_KB_EXT_PRESETS = ['.md', '.txt', '.docx', '.pdf']
// 云端向量模型推荐（百炼 OpenAI 兼容接口实测支持以下四代）
const LOCAL_KB_CLOUD_EMBED_PRESETS = ['text-embedding-v4', 'text-embedding-v3', 'text-embedding-v2', 'text-embedding-v1']
const LOCAL_KB_PROVIDER_OPTIONS: FieldOption[] = [
  { value: 'auto', labelKey: 'optLocalKbAuto' },
  { value: 'cloud', labelKey: 'optLocalKbCloud' },
  { value: 'local', labelKey: 'optLocalKbLocal' },
]
const OLLAMA_THINKING_OPTIONS: FieldOption[] = [
  { value: 'off', labelKey: 'optOllamaThinkingOff' },
  { value: 'on', labelKey: 'optOllamaThinkingOn' },
]
// 互动课堂 · 知识库资料包在 materialIds 里的位置（云端按给定顺序把素材当源文档）
const OMAI_KB_ORDER_OPTIONS: FieldOption[] = [
  { value: 'first', labelKey: 'optOmaiKbOrderFirst' },
  { value: 'last', labelKey: 'optOmaiKbOrderLast' },
]
const OLLAMA_ENDPOINT_PRESETS = ['http://localhost:11434/v1', 'http://127.0.0.1:11434/v1']

// 后端下发的校验元数据（GET /api/config/meta），前端不再自己复制一份取值范围
interface ConfigMeta {
  num_ranges: Record<string, [number, number]>
  float_ranges?: Record<string, [number, number]>
  bool_keys: string[]
  str_limits: Record<string, number>
  strlist_keys: Record<string, number>
  /** 通知类型目录（后端单一来源）：value = 存储值，in_use = 当前代码里是否真有调用点 */
  notification_types?: { value: string; in_use?: boolean }[]
  /** 标签候选（后端单一来源）：key = 配置键（如 SUBJECTS），前端不再自己抄一份 */
  presets?: Record<string, string[]>
}

// 语音合成可选音色（后端只下发**实测出声成功**的音色，跨模型混用会报 411）
interface TtsVoice {
  voice: string
  name: string
  style: string
  gender: string
  /** 3.0 基础音色表有年龄，3.1 系统音色表没有 —— 没有就是空串 */
  age: string
  lang: string
  group: 'main' | 'alt'
  is_default?: boolean
  note?: string
}

// 合成模型（音色必须与模型配对，实测跨模型报 411，所以下拉与音色清单联动）
interface TtsModel {
  id: string
  label: string
  note: string
  default_voice: string
  default_voice_name: string
  voice_count: number
  is_default?: boolean
}

// 某模型的尺寸目录：档位 + 实测规则（side 按边长判、area 按宽×高 总面积判）
interface ImageSizeConf {
  presets: { value: string; label: string }[]
  rule: { kind: 'side' | 'area'; lo: number; hi: number }
  hint: string
}

// 后端下发的模型候选（visible=false 只是"没在账号清单里查到"，不代表下线，故只标灰）
interface ModelOption {
  id: string
  note: string
  tier: '' | 'recommended' | 'alternative' | 'premium' | 'legacy'
  visible: boolean | null
  endpoint?: string
}

// 有专属管理入口、不算「本表单漏收」的配置键
const MANAGED_ELSEWHERE_KEYS = ['enabled_skills', 'skill_scene_map', 'TITLE_CONFIG', 'SUBJECT_TITLE_CONFIG', 'BADGE_CONFIG']

const GLOBAL_CONFIG_FIELDS: ConfigField[] = [
  // ══ ① 学校与展示 ══
  // 品牌与单位
  { key: 'AGENT_EDITION', labelKey: 'field_AGENT_EDITION', descKey: 'field_AGENT_EDITION_desc', longDescKey: 'field_AGENT_EDITION_tip', type: 'text', group: 'brand', level: 'basic', required: false, placeholderKey: 'placeholder_agentEdition' },
  { key: 'ORG_NAME', labelKey: 'field_ORG_NAME', descKey: 'field_ORG_NAME_desc', type: 'text', group: 'brand', level: 'basic', required: false, placeholderKey: 'placeholder_ORG_NAME' },
  // 课程与题型
  { key: 'SUBJECTS', labelKey: 'field_SUBJECTS', descKey: 'field_SUBJECTS_desc', longDescKey: 'field_SUBJECTS_tip', type: 'tags_select', group: 'curriculum', level: 'basic' },
  { key: 'QUESTION_TYPES', labelKey: 'field_QUESTION_TYPES', descKey: 'field_QUESTION_TYPES_desc', type: 'question_types', group: 'curriculum', level: 'basic' },
  // 消息通知
  { key: 'enabled_notification_types', labelKey: 'field_enabled_notification_types', descKey: 'field_enabled_notification_types_desc', type: 'notifications', group: 'notify', level: 'basic' },
  // 荣耀殿堂（backend/showcase_auto.py + api/showcase_router.py）：自动建卡与名次展示策略
  { key: 'SHOWCASE_AUTO_ENABLED', labelKey: 'field_SHOWCASE_AUTO_ENABLED', descKey: 'field_SHOWCASE_AUTO_ENABLED_desc', longDescKey: 'field_SHOWCASE_AUTO_ENABLED_tip', type: 'boolean', group: 'showcase', level: 'basic', required: false },
  { key: 'SHOWCASE_MIN_POINTS', labelKey: 'field_SHOWCASE_MIN_POINTS', descKey: 'field_SHOWCASE_MIN_POINTS_desc', type: 'number', group: 'showcase', unitKey: 'unitPoint', required: false },
  { key: 'SHOWCASE_AUTO_INTERVAL_MIN', labelKey: 'field_SHOWCASE_AUTO_INTERVAL_MIN', descKey: 'field_SHOWCASE_AUTO_INTERVAL_MIN_desc', type: 'number', group: 'showcase', required: false, unitKey: 'unitMinute' },
  { key: 'SHOWCASE_RANK_MODE', labelKey: 'field_SHOWCASE_RANK_MODE', descKey: 'field_SHOWCASE_RANK_MODE_desc', type: 'select', group: 'showcase', required: false, options: RANK_MODE_OPTIONS },

  // ══ ② 教学与激励 ══
  // 激励与闯关（后端 ENABLE_BADGES / ENABLE_SUBJECT_TITLES / QUEST_USE_BANK）
  { key: 'ENABLE_BADGES', labelKey: 'field_ENABLE_BADGES', descKey: 'field_ENABLE_BADGES_desc', type: 'boolean', group: 'incentive', level: 'basic', required: false },
  { key: 'ENABLE_SUBJECT_TITLES', labelKey: 'field_ENABLE_SUBJECT_TITLES', descKey: 'field_ENABLE_SUBJECT_TITLES_desc', type: 'boolean', group: 'incentive', level: 'basic', required: false },
  { key: 'QUEST_USE_BANK', labelKey: 'field_QUEST_USE_BANK', descKey: 'field_QUEST_USE_BANK_desc', type: 'radio', group: 'incentive', level: 'basic', options: BANK_MODE_OPTIONS },
  { key: 'QUEST_TIME_LIMIT', labelKey: 'field_QUEST_TIME_LIMIT', descKey: 'field_QUEST_TIME_LIMIT_desc', type: 'number', group: 'incentive', level: 'basic', required: false },
  { key: 'QUEST_MAX_QUESTIONS', labelKey: 'field_QUEST_MAX_QUESTIONS', descKey: 'field_QUEST_MAX_QUESTIONS_desc', type: 'number', group: 'incentive', level: 'basic', required: false },
  { key: 'QUEST_LIVES', labelKey: 'field_QUEST_LIVES', descKey: 'field_QUEST_LIVES_desc', type: 'number', group: 'incentive', level: 'basic', required: false },
  // 积分与每日上限：分池额度先给，总封顶与场次限制收进高级
  { key: 'REWARD_DAILY_CHAT_POINTS', labelKey: 'field_REWARD_DAILY_CHAT_POINTS', descKey: 'field_REWARD_DAILY_CHAT_POINTS_desc', type: 'number', group: 'reward', level: 'basic', required: false, unitKey: 'unitPoint' },
  { key: 'REWARD_DAILY_ACADEMIC_POINTS', labelKey: 'field_REWARD_DAILY_ACADEMIC_POINTS', descKey: 'field_REWARD_DAILY_ACADEMIC_POINTS_desc', type: 'number', group: 'reward', level: 'basic', required: false, unitKey: 'unitPoint' },
  { key: 'REWARD_DAILY_CLASS_POINTS', labelKey: 'field_REWARD_DAILY_CLASS_POINTS', descKey: 'field_REWARD_DAILY_CLASS_POINTS_desc', type: 'number', group: 'reward', level: 'basic', required: false, unitKey: 'unitPoint' },
  { key: 'REWARD_DAILY_QUIZ_SESSIONS', labelKey: 'field_REWARD_DAILY_QUIZ_SESSIONS', descKey: 'field_REWARD_DAILY_QUIZ_SESSIONS_desc', type: 'number', group: 'reward', required: false, unitKey: 'unitSession' },
  { key: 'REWARD_DAILY_FUN_POINTS', labelKey: 'field_REWARD_DAILY_FUN_POINTS', descKey: 'field_REWARD_DAILY_FUN_POINTS_desc', type: 'number', group: 'reward', required: false, unitKey: 'unitPoint' },
  { key: 'REWARD_DAILY_TOTAL_POINTS', labelKey: 'field_REWARD_DAILY_TOTAL_POINTS', descKey: 'field_REWARD_DAILY_TOTAL_POINTS_desc', type: 'number', group: 'reward', required: false, unitKey: 'unitPoint' },
  // 错题本：自动错题巩固（backend/api/wrong_book_router.py 的 wrong_practice_policy）
  { key: 'wrong_practice_threshold', labelKey: 'field_wrong_practice_threshold', descKey: 'field_wrong_practice_threshold_desc', type: 'number', group: 'wrongbook', level: 'basic', required: false, unitKey: 'unitItem' },
  { key: 'wrong_book_sources', labelKey: 'field_wrong_book_sources', descKey: 'field_wrong_book_sources_desc', type: 'wrong_book_sources', group: 'wrongbook', level: 'basic', required: false },
  { key: 'wrong_practice_per_set', labelKey: 'field_wrong_practice_per_set', descKey: 'field_wrong_practice_per_set_desc', type: 'number', group: 'wrongbook', required: false, unitKey: 'unitItem' },
  { key: 'wrong_practice_interval_days', labelKey: 'field_wrong_practice_interval_days', descKey: 'field_wrong_practice_interval_days_desc', type: 'number', group: 'wrongbook', required: false, unitKey: 'unitDay' },
  { key: 'wrong_practice_avoid_recent_sets', labelKey: 'field_wrong_practice_avoid_recent_sets', descKey: 'field_wrong_practice_avoid_recent_sets_desc', type: 'number', group: 'wrongbook', required: false, unitKey: 'unitSet' },
  // AI 画像（backend/api/portrait_router.py）：周期决定"免费额度"与"画像吃哪一段数据"
  { key: 'PORTRAIT_ENABLED', labelKey: 'field_PORTRAIT_ENABLED', descKey: 'field_PORTRAIT_ENABLED_desc', type: 'boolean', group: 'portrait', level: 'basic', required: false },
  { key: 'PORTRAIT_PERIOD_MONTHLY', labelKey: 'field_PORTRAIT_PERIOD_MONTHLY', descKey: 'field_PORTRAIT_PERIOD_MONTHLY_desc', type: 'radio', group: 'portrait', level: 'basic', required: false, options: PORTRAIT_PERIOD_OPTIONS },
  { key: 'PORTRAIT_EXTRA_POINTS', labelKey: 'field_PORTRAIT_EXTRA_POINTS', descKey: 'field_PORTRAIT_EXTRA_POINTS_desc', type: 'number', group: 'portrait', required: false, unitKey: 'unitPoint' },
  { key: 'PORTRAIT_EXTRA_MAX', labelKey: 'field_PORTRAIT_EXTRA_MAX', descKey: 'field_PORTRAIT_EXTRA_MAX_desc', type: 'number', group: 'portrait', required: false, unitKey: 'unitTime' },
  { key: 'PORTRAIT_STAFF_MAX', labelKey: 'field_PORTRAIT_STAFF_MAX', descKey: 'field_PORTRAIT_STAFF_MAX_desc', type: 'number', group: 'portrait', required: false, unitKey: 'unitTime' },
  { key: 'PORTRAIT_AUTO_PUSH', labelKey: 'field_PORTRAIT_AUTO_PUSH', descKey: 'field_PORTRAIT_AUTO_PUSH_desc', longDescKey: 'field_PORTRAIT_AUTO_PUSH_tip', type: 'boolean', group: 'portrait', required: false },
  // 课堂抽问（backend/api/class_drill_router.py）：总闸关掉后该页只从题库取题，零 AI 计费
  { key: 'CLASS_DRILL_AI_ENABLED', labelKey: 'field_CLASS_DRILL_AI_ENABLED', descKey: 'field_CLASS_DRILL_AI_ENABLED_desc', type: 'boolean', group: 'classdrill', level: 'basic', required: false },
  // 课堂闯关（backend/api/class_ladder_router.py）：AI 补题总闸 + 大屏默认皮肤
  { key: 'CLASS_LADDER_AI_ENABLED', labelKey: 'field_CLASS_LADDER_AI_ENABLED', descKey: 'field_CLASS_LADDER_AI_ENABLED_desc', type: 'boolean', group: 'classladder', level: 'basic', required: false },
  { key: 'CLASS_LADDER_SOUND_ENABLED', labelKey: 'field_CLASS_LADDER_SOUND_ENABLED', descKey: 'field_CLASS_LADDER_SOUND_ENABLED_desc', type: 'boolean', group: 'classladder', level: 'basic', required: false },
  { key: 'CLASS_LADDER_DEFAULT_SKIN', labelKey: 'field_CLASS_LADDER_DEFAULT_SKIN', descKey: 'field_CLASS_LADDER_DEFAULT_SKIN_desc', longDescKey: 'field_CLASS_LADDER_DEFAULT_SKIN_tip', type: 'select', group: 'classladder', required: false, options: LADDER_SKIN_OPTIONS },
  // 热点新闻源清单（后端 news_router 现读现用；留空 = 走内置默认；详见 /api/news/diagnose）
  { key: 'news_rss_feeds', labelKey: 'field_news_rss_feeds', descKey: 'field_news_rss_feeds_desc', longDescKey: 'field_news_rss_feeds_tip', type: 'kv', group: 'news', level: 'basic', required: false, placeholderKey: 'placeholder_news_rss' },
  { key: 'news_rss_reserves', labelKey: 'field_news_rss_reserves', descKey: 'field_news_rss_reserves_desc', longDescKey: 'field_news_rss_reserves_tip', type: 'kv', group: 'news', required: false, placeholderKey: 'placeholder_news_rss', action: 'news_discover' },
  // 教学简报（backend/briefing_scheduler.py）：全局策略，默认全部不自动生成
  { key: 'BRIEFING_AUTO_WEEKLY', labelKey: 'field_BRIEFING_AUTO_WEEKLY', descKey: 'field_BRIEFING_AUTO_WEEKLY_desc', type: 'boolean', group: 'briefing', level: 'basic', required: false },
  { key: 'BRIEFING_AUTO_MONTHLY', labelKey: 'field_BRIEFING_AUTO_MONTHLY', descKey: 'field_BRIEFING_AUTO_MONTHLY_desc', type: 'boolean', group: 'briefing', level: 'basic', required: false },
  { key: 'BRIEFING_AUTO_YEARLY', labelKey: 'field_BRIEFING_AUTO_YEARLY', descKey: 'field_BRIEFING_AUTO_YEARLY_desc', type: 'boolean', group: 'briefing', level: 'basic', required: false },
  { key: 'BRIEFING_NOTIFY', labelKey: 'field_BRIEFING_NOTIFY', descKey: 'field_BRIEFING_NOTIFY_desc', type: 'boolean', group: 'briefing', level: 'basic', required: false },
  { key: 'BRIEFING_YEAR_MODE', labelKey: 'field_BRIEFING_YEAR_MODE', descKey: 'field_BRIEFING_YEAR_MODE_desc', type: 'radio', group: 'briefing', level: 'basic', required: false, options: BRIEFING_YEAR_MODE_OPTIONS },

  // ══ ③ AI 能力 ══
  // 服务接入
  { key: 'dashscope_api_key', labelKey: 'field_dashscope_api_key', descKey: 'field_dashscope_api_key_desc', type: 'password', group: 'credentials', level: 'basic' },
  { key: 'AI_REQUEST_TIMEOUT', labelKey: 'field_AI_REQUEST_TIMEOUT', descKey: 'field_AI_REQUEST_TIMEOUT_desc', type: 'number', group: 'credentials', unitKey: 'unitSecond' },
  // 并发数是进程内线程池的规格，建池时读取一次 -> 标 restart
  { key: 'AI_MAX_CONCURRENCY', labelKey: 'field_AI_MAX_CONCURRENCY', descKey: 'field_AI_MAX_CONCURRENCY_desc', type: 'number', group: 'credentials', unitKey: 'unitThread', scope: 'restart' },
  // 白板引擎（tldraw SDK）授权：留空 = 用安装包内置的构建期 key；填了则覆盖它，续期/换 key 不必重新出包。
  // 标题旁的状态标签读的是「当前真正生效」的那一枚（表单草稿 > 已保存值 > 构建期内置）。
  // 定为常用项（不是高级参数）：到期天数只有字段渲染出来才看得见，收进高级等于把续期提醒藏起来。
  { key: 'TL_LICENSE_KEY', labelKey: 'field_TL_LICENSE_KEY', descKey: 'field_TL_LICENSE_KEY_desc', longDescKey: 'field_TL_LICENSE_KEY_tip', type: 'text', group: 'credentials', level: 'basic', required: false, placeholderKey: 'placeholder_tldrawLicenseKey', action: 'tldraw_license' },
  // 模型与端点
  { key: 'MODEL_NAME', labelKey: 'field_MODEL_NAME', descKey: 'field_MODEL_NAME_desc', type: 'model_select', optionsKind: 'chat', group: 'models', level: 'basic' },
  { key: 'MODEL_VL_NAME', labelKey: 'field_MODEL_VL_NAME', descKey: 'field_MODEL_VL_NAME_desc', type: 'model_select', optionsKind: 'vl', group: 'models', level: 'basic' },
  // ── 图像理解：默认用对话模型看图（快、省），解题类交视觉模型 ──
  { key: 'MODEL_IMAGE_VIA_CHAT', labelKey: 'field_MODEL_IMAGE_VIA_CHAT', descKey: 'field_MODEL_IMAGE_VIA_CHAT_desc', longDescKey: 'field_MODEL_IMAGE_VIA_CHAT_tip', type: 'boolean', group: 'models', level: 'basic', required: false },
  { key: 'MODEL_IMAGE_SOLVE_VL', labelKey: 'field_MODEL_IMAGE_SOLVE_VL', descKey: 'field_MODEL_IMAGE_SOLVE_VL_desc', type: 'boolean', group: 'models', level: 'basic', required: false },
  // 接入地址：专属域名优先（非必填），普通域名备用（默认已填）；两者通用，连不上自动回落
  { key: 'KB_API_BASE', labelKey: 'field_KB_API_BASE', descKey: 'field_KB_API_BASE_desc', longDescKey: 'field_KB_API_BASE_tip', type: 'text', group: 'models', required: false, placeholderKey: 'placeholder_KB_API_BASE' },
  { key: 'QWEN_OPENAI_API_BASE', labelKey: 'field_QWEN_OPENAI_API_BASE', descKey: 'field_QWEN_OPENAI_API_BASE_desc', longDescKey: 'field_QWEN_OPENAI_API_BASE_tip', type: 'combobox', group: 'models', presets: QWEN_ENDPOINT_PRESETS },
  { key: 'MODEL_LONG_NAME', labelKey: 'field_MODEL_LONG_NAME', descKey: 'field_MODEL_LONG_NAME_desc', type: 'model_select', optionsKind: 'long', group: 'models' },
  { key: 'HOMEWORK_ENABLE_VL', labelKey: 'field_HOMEWORK_ENABLE_VL', descKey: 'field_HOMEWORK_ENABLE_VL_desc', type: 'boolean', group: 'models' },
  { key: 'HOMEWORK_AUTO_GRADE_ENABLED', labelKey: 'field_HOMEWORK_AUTO_GRADE_ENABLED', descKey: 'field_HOMEWORK_AUTO_GRADE_ENABLED_desc', type: 'boolean', group: 'models' },
  // ── 本地引擎（Ollama，OpenAI 兼容端点）：backend/llm_provider.py 消费这些键 ──
  { key: 'AI_MODE', labelKey: 'field_AI_MODE', descKey: 'field_AI_MODE_desc', longDescKey: 'field_AI_MODE_tip', type: 'select', options: AI_MODE_OPTIONS, group: 'ollama', level: 'basic', required: false },
  { key: 'OLLAMA_API_BASE', labelKey: 'field_OLLAMA_API_BASE', descKey: 'field_OLLAMA_API_BASE_desc', type: 'combobox', group: 'ollama', level: 'basic', required: false, presets: OLLAMA_ENDPOINT_PRESETS },
  { key: 'OLLAMA_CHAT_MODEL', labelKey: 'field_OLLAMA_CHAT_MODEL', descKey: 'field_OLLAMA_CHAT_MODEL_desc', type: 'model_select', optionsKind: 'ollama', group: 'ollama', level: 'basic', required: false },
  { key: 'OLLAMA_LONG_MODEL', labelKey: 'field_OLLAMA_LONG_MODEL', descKey: 'field_OLLAMA_LONG_MODEL_desc', type: 'model_select', optionsKind: 'ollama', group: 'ollama', required: false },
  { key: 'OLLAMA_VL_MODEL', labelKey: 'field_OLLAMA_VL_MODEL', descKey: 'field_OLLAMA_VL_MODEL_desc', type: 'model_select', optionsKind: 'ollama', group: 'ollama', required: false },
  { key: 'OLLAMA_THINKING', labelKey: 'field_OLLAMA_THINKING', descKey: 'field_OLLAMA_THINKING_desc', longDescKey: 'field_OLLAMA_THINKING_tip', type: 'select', options: OLLAMA_THINKING_OPTIONS, group: 'ollama', required: false },
  { key: 'OLLAMA_FALLBACK_TO_CLOUD', labelKey: 'field_OLLAMA_FALLBACK_TO_CLOUD', descKey: 'field_OLLAMA_FALLBACK_TO_CLOUD_desc', type: 'boolean', group: 'ollama', required: false },
  // 百炼知识库检索（backend/bailian_kb.py；第一优先级：云端知识库 → 本地文库 → 大模型）
  { key: 'KB_ENABLED', labelKey: 'field_KB_ENABLED', descKey: 'field_KB_ENABLED_desc', longDescKey: 'field_KB_ENABLED_tip', type: 'boolean', group: 'knowledgebase', level: 'basic', required: false },
  { key: 'KB_AGENT_ID', labelKey: 'field_KB_AGENT_ID', descKey: 'field_KB_AGENT_ID_desc', type: 'text', group: 'knowledgebase', level: 'basic', required: false, placeholderKey: 'placeholder_KB_AGENT_ID' },
  { key: 'KB_TOP_K', labelKey: 'field_KB_TOP_K', descKey: 'field_KB_TOP_K_desc', type: 'number', group: 'knowledgebase', required: false },
  { key: 'KB_MIN_SCORE', labelKey: 'field_KB_MIN_SCORE', descKey: 'field_KB_MIN_SCORE_desc', type: 'float', group: 'knowledgebase', required: false },
  { key: 'KB_TIMEOUT_MS', labelKey: 'field_KB_TIMEOUT_MS', descKey: 'field_KB_TIMEOUT_MS_desc', type: 'number', group: 'knowledgebase', required: false, unitKey: 'unitMilliSecond' },
  { key: 'KB_REL_GAP', labelKey: 'field_KB_REL_GAP', descKey: 'field_KB_REL_GAP_desc', type: 'float', group: 'knowledgebase', required: false },
  // ── 本地知识库（backend/local_kb.py；独立模块，与文件中心/资源中心零耦合）──
  { key: 'LOCAL_KB_ENABLED', labelKey: 'field_LOCAL_KB_ENABLED', descKey: 'field_LOCAL_KB_ENABLED_desc', longDescKey: 'field_LOCAL_KB_ENABLED_tip', type: 'boolean', group: 'knowledgebase', level: 'basic', required: false },
  { key: 'LOCAL_KB_EMBED_PROVIDER', labelKey: 'field_LOCAL_KB_EMBED_PROVIDER', descKey: 'field_LOCAL_KB_EMBED_PROVIDER_desc', longDescKey: 'field_LOCAL_KB_EMBED_PROVIDER_tip', type: 'select', options: LOCAL_KB_PROVIDER_OPTIONS, group: 'knowledgebase', level: 'basic', required: false },
  { key: 'LOCAL_KB_EMBED_MODEL_CLOUD', labelKey: 'field_LOCAL_KB_EMBED_MODEL_CLOUD', descKey: 'field_LOCAL_KB_EMBED_MODEL_CLOUD_desc', longDescKey: 'field_LOCAL_KB_EMBED_MODEL_CLOUD_tip', type: 'combobox', group: 'knowledgebase', required: false, placeholderKey: 'placeholder_LOCAL_KB_EMBED_MODEL_CLOUD', presets: LOCAL_KB_CLOUD_EMBED_PRESETS },
  { key: 'LOCAL_KB_EMBED_MODEL_LOCAL', labelKey: 'field_LOCAL_KB_EMBED_MODEL_LOCAL', descKey: 'field_LOCAL_KB_EMBED_MODEL_LOCAL_desc', type: 'model_select', optionsKind: 'ollama_embed', group: 'knowledgebase', required: false },
  { key: 'LOCAL_KB_EMBED_DIM', labelKey: 'field_LOCAL_KB_EMBED_DIM', descKey: 'field_LOCAL_KB_EMBED_DIM_desc', type: 'number', group: 'knowledgebase', required: false },
  { key: 'LOCAL_KB_DUAL_INDEX', labelKey: 'field_LOCAL_KB_DUAL_INDEX', descKey: 'field_LOCAL_KB_DUAL_INDEX_desc', longDescKey: 'field_LOCAL_KB_DUAL_INDEX_tip', type: 'boolean', group: 'knowledgebase', level: 'basic', required: false },
  { key: 'LOCAL_KB_TOP_K', labelKey: 'field_LOCAL_KB_TOP_K', descKey: 'field_LOCAL_KB_TOP_K_desc', type: 'number', group: 'knowledgebase', required: false },
  { key: 'LOCAL_KB_MAX_CHARS', labelKey: 'field_LOCAL_KB_MAX_CHARS', descKey: 'field_LOCAL_KB_MAX_CHARS_desc', type: 'number', group: 'knowledgebase', required: false },
  { key: 'LOCAL_KB_MAX_FILE_MB', labelKey: 'field_LOCAL_KB_MAX_FILE_MB', descKey: 'field_LOCAL_KB_MAX_FILE_MB_desc', type: 'number', group: 'knowledgebase', required: false },
  { key: 'LOCAL_KB_MAX_DOCS', labelKey: 'field_LOCAL_KB_MAX_DOCS', descKey: 'field_LOCAL_KB_MAX_DOCS_desc', type: 'number', group: 'knowledgebase', required: false },
  { key: 'LOCAL_KB_MAX_PAGES', labelKey: 'field_LOCAL_KB_MAX_PAGES', descKey: 'field_LOCAL_KB_MAX_PAGES_desc', type: 'number', group: 'knowledgebase', required: false },
  { key: 'LOCAL_KB_MAX_TOTAL_MB', labelKey: 'field_LOCAL_KB_MAX_TOTAL_MB', descKey: 'field_LOCAL_KB_MAX_TOTAL_MB_desc', type: 'number', group: 'knowledgebase', required: false },
  { key: 'LOCAL_KB_TRASH_DAYS', labelKey: 'field_LOCAL_KB_TRASH_DAYS', descKey: 'field_LOCAL_KB_TRASH_DAYS_desc', type: 'number', group: 'knowledgebase', required: false },
  { key: 'LOCAL_KB_AUDIT_KEEP_DAYS', labelKey: 'field_LOCAL_KB_AUDIT_KEEP_DAYS', descKey: 'field_LOCAL_KB_AUDIT_KEEP_DAYS_desc', type: 'number', group: 'knowledgebase', required: false },
  { key: 'LOCAL_KB_EXTENSIONS', labelKey: 'field_LOCAL_KB_EXTENSIONS', descKey: 'field_LOCAL_KB_EXTENSIONS_desc', type: 'tags_select', extMode: true, group: 'knowledgebase', required: false, presets: LOCAL_KB_EXT_PRESETS },
  { key: 'LOCAL_KB_VEC_TOP_K', labelKey: 'field_LOCAL_KB_VEC_TOP_K', descKey: 'field_LOCAL_KB_VEC_TOP_K_desc', type: 'number', group: 'knowledgebase', required: false },
  { key: 'LOCAL_KB_KW_TOP_K', labelKey: 'field_LOCAL_KB_KW_TOP_K', descKey: 'field_LOCAL_KB_KW_TOP_K_desc', type: 'number', group: 'knowledgebase', required: false },
  { key: 'LOCAL_KB_MIN_SCORE', labelKey: 'field_LOCAL_KB_MIN_SCORE', descKey: 'field_LOCAL_KB_MIN_SCORE_desc', type: 'float', group: 'knowledgebase', required: false },
  { key: 'LOCAL_KB_REL_GAP', labelKey: 'field_LOCAL_KB_REL_GAP', descKey: 'field_LOCAL_KB_REL_GAP_desc', type: 'float', group: 'knowledgebase', required: false },
  { key: 'LOCAL_KB_RRF_W', labelKey: 'field_LOCAL_KB_RRF_W', descKey: 'field_LOCAL_KB_RRF_W_desc', type: 'float', group: 'knowledgebase', required: false },
  { key: 'LOCAL_KB_QUERY_TIMEOUT_MS', labelKey: 'field_LOCAL_KB_QUERY_TIMEOUT_MS', descKey: 'field_LOCAL_KB_QUERY_TIMEOUT_MS_desc', type: 'number', group: 'knowledgebase', required: false, unitKey: 'unitMilliSecond' },
  // AI 对话权限与每日限额：前者管"谁能用"，后者管"能用多少次"，同一件事的两个维度，放在一节
  { key: 'ENABLE_AI_CHAT_FOR_ROLES', labelKey: 'field_ENABLE_AI_CHAT_FOR_ROLES', descKey: 'field_ENABLE_AI_CHAT_FOR_ROLES_desc', type: 'roles', group: 'chat', level: 'basic' },
  { key: 'ENABLE_REQUEST_LIMIT', labelKey: 'field_ENABLE_REQUEST_LIMIT', descKey: 'field_ENABLE_REQUEST_LIMIT_desc', longDescKey: 'field_ENABLE_REQUEST_LIMIT_tip', type: 'boolean', group: 'chat', level: 'basic' },
  { key: 'MAX_ALLOWED_REQUESTS', labelKey: 'field_MAX_ALLOWED_REQUESTS', descKey: 'field_MAX_ALLOWED_REQUESTS_desc', type: 'number', group: 'chat', level: 'basic', unitKey: 'unitTime' },
  { key: 'AI_WEB_SEARCH_ENABLED', labelKey: 'field_AI_WEB_SEARCH_ENABLED', descKey: 'field_AI_WEB_SEARCH_ENABLED_desc', longDescKey: 'field_AI_WEB_SEARCH_ENABLED_tip', type: 'boolean', group: 'chat', level: 'basic', required: false },
  // 对话附件：已入档的附件与历史记录同寿命，这里只管容量与回收节奏
  { key: 'CHAT_ASSET_QUOTA_MB', labelKey: 'field_CHAT_ASSET_QUOTA_MB', descKey: 'field_CHAT_ASSET_QUOTA_MB_desc', type: 'number', group: 'chat', level: 'basic', required: false, unitKey: 'unitMB' },
  { key: 'CHAT_MAX_ATTACHMENTS', labelKey: 'field_CHAT_MAX_ATTACHMENTS', descKey: 'field_CHAT_MAX_ATTACHMENTS_desc', type: 'number', group: 'chat', level: 'basic', required: false, unitKey: 'unitCount' },
  { key: 'CHAT_ASSET_GC_DAYS', labelKey: 'field_CHAT_ASSET_GC_DAYS', descKey: 'field_CHAT_ASSET_GC_DAYS_desc', type: 'number', group: 'chat', required: false, unitKey: 'unitDay' },
  // 回答质量（V8.6.1 知识问答输出质量闸门；backend/chat_intent.py / chat_prompts.py）
  // 这几项是提示词工程调参，与「谁能用、能用几次」不是一件事，单独成节并默认收在高级里
  { key: 'CHAT_META_GUARD_ENABLED', labelKey: 'field_CHAT_META_GUARD_ENABLED', descKey: 'field_CHAT_META_GUARD_ENABLED_desc', type: 'boolean', group: 'quality', level: 'basic', required: false },
  { key: 'CHAT_IDENTITY_GUARD_ENABLED', labelKey: 'field_CHAT_IDENTITY_GUARD_ENABLED', descKey: 'field_CHAT_IDENTITY_GUARD_ENABLED_desc', type: 'boolean', group: 'quality', required: false },
  { key: 'CHAT_SKILL_SEGMENT_MODE', labelKey: 'field_CHAT_SKILL_SEGMENT_MODE', descKey: 'field_CHAT_SKILL_SEGMENT_MODE_desc', type: 'select', group: 'quality', required: false, options: SKILL_SEGMENT_OPTIONS },
  { key: 'CHAT_META_MAX_TOKENS', labelKey: 'field_CHAT_META_MAX_TOKENS', descKey: 'field_CHAT_META_MAX_TOKENS_desc', type: 'number', group: 'quality', required: false },
  // AI 输出形态与解析（backend/api/curriculum_router.py / question_router.py）
  // 这三项以前只写在代码里读、配置页看不到：网关不支持 json_object 时无处可关，
  // 解析出脏题时也无处降级。默认值与代码里的 fallback 完全一致。
  { key: 'AI_JSON_OBJECT_MODE', labelKey: 'field_AI_JSON_OBJECT_MODE', descKey: 'field_AI_JSON_OBJECT_MODE_desc', longDescKey: 'field_AI_JSON_OBJECT_MODE_tip', type: 'boolean', group: 'aioutput', required: false },
  { key: 'AI_STRICT_PARSE', labelKey: 'field_AI_STRICT_PARSE', descKey: 'field_AI_STRICT_PARSE_desc', longDescKey: 'field_AI_STRICT_PARSE_tip', type: 'boolean', group: 'aioutput', required: false },
  // AI 输出预算（backend/ai_budget.py 一张表统管全站链路）
  // 这一节参数多，按用途分成 6 类、默认收起；收起时标题行直接显示当前取值，核对不用点开。
  // 症状对不上时最容易误判：解析里公式只剩半截 \rac、整批缺答案 —— 那是被 max_tokens 腰斩
  // ── aiBucketCommon ──
  { key: 'AI_MAX_OUTPUT_TOKENS', labelKey: 'field_AI_MAX_OUTPUT_TOKENS', descKey: 'field_AI_MAX_OUTPUT_TOKENS_desc', longDescKey: 'field_AI_MAX_OUTPUT_TOKENS_tip', bucket: 'aiBucketCommon', type: 'number', group: 'aioutput', required: false, unitKey: 'unitToken' },
  { key: 'AI_TOKENS_DEFAULT', labelKey: 'field_AI_TOKENS_DEFAULT', descKey: 'field_AI_TOKENS_DEFAULT_desc', bucket: 'aiBucketCommon', type: 'number', group: 'aioutput', required: false, unitKey: 'unitToken' },
  // ── aiBucketQuestion ──
  { key: 'QUESTION_GEN_TOKENS_PER_ITEM', labelKey: 'field_QUESTION_GEN_TOKENS_PER_ITEM', descKey: 'field_QUESTION_GEN_TOKENS_PER_ITEM_desc', bucket: 'aiBucketQuestion', type: 'number', group: 'aioutput', required: false, unitKey: 'unitToken' },
  { key: 'QUESTION_GEN_TOKENS_MIN', labelKey: 'field_QUESTION_GEN_TOKENS_MIN', descKey: 'field_QUESTION_GEN_TOKENS_MIN_desc', bucket: 'aiBucketQuestion', type: 'number', group: 'aioutput', required: false, unitKey: 'unitToken' },
  { key: 'QUESTION_GEN_TOKENS_MAX', labelKey: 'field_QUESTION_GEN_TOKENS_MAX', descKey: 'field_QUESTION_GEN_TOKENS_MAX_desc', longDescKey: 'field_QUESTION_GEN_TOKENS_MAX_tip', bucket: 'aiBucketQuestion', type: 'number', group: 'aioutput', required: false, unitKey: 'unitToken' },
  // ── aiBucketImgExtract：智能提取 → 从图片提取（backend/api/question_router.py 读这三个）──
  { key: 'MAX_EXTRACT_IMAGES', labelKey: 'field_MAX_EXTRACT_IMAGES', descKey: 'field_MAX_EXTRACT_IMAGES_desc', bucket: 'aiBucketImgExtract', type: 'number', group: 'aioutput', required: false, unitKey: 'unitCount' },
  { key: 'EXTRACT_IMAGE_CONCURRENCY', labelKey: 'field_EXTRACT_IMAGE_CONCURRENCY', descKey: 'field_EXTRACT_IMAGE_CONCURRENCY_desc', bucket: 'aiBucketImgExtract', type: 'number', group: 'aioutput', required: false, unitKey: 'unitThread' },
  { key: 'IMAGE_EXTRACT_MAX_TOKENS', labelKey: 'field_IMAGE_EXTRACT_MAX_TOKENS', descKey: 'field_IMAGE_EXTRACT_MAX_TOKENS_desc', bucket: 'aiBucketImgExtract', type: 'number', group: 'aioutput', required: false, unitKey: 'unitToken' },
  { key: 'AI_TOKENS_EXAM_PLAN', labelKey: 'field_AI_TOKENS_EXAM_PLAN', descKey: 'field_AI_TOKENS_EXAM_PLAN_desc', bucket: 'aiBucketQuestion', type: 'number', group: 'aioutput', required: false, unitKey: 'unitToken' },
  { key: 'AI_TOKENS_EXAM_REQUIREMENTS', labelKey: 'field_AI_TOKENS_EXAM_REQUIREMENTS', descKey: 'field_AI_TOKENS_EXAM_REQUIREMENTS_desc', bucket: 'aiBucketQuestion', type: 'number', group: 'aioutput', level: 'advanced', required: false, unitKey: 'unitToken' },
  // 文档试题导入：Word 公式 OCR 并发 / PDF 渲染参数
  // ── aiBucketDocExtract：智能提取 → 上传文档（Word OCR / PDF 渲染）──
  { key: 'DOCX_OCR_WORKERS', labelKey: 'field_DOCX_OCR_WORKERS', descKey: 'field_DOCX_OCR_WORKERS_desc', bucket: 'aiBucketDocExtract', type: 'number', group: 'aioutput', required: false, unitKey: 'unitThread' },
  { key: 'PDF_RENDER_DPI', labelKey: 'field_PDF_RENDER_DPI', descKey: 'field_PDF_RENDER_DPI_desc', bucket: 'aiBucketDocExtract', type: 'number', group: 'aioutput', required: false },
  { key: 'PDF_MAX_PAGES', labelKey: 'field_PDF_MAX_PAGES', descKey: 'field_PDF_MAX_PAGES_desc', bucket: 'aiBucketDocExtract', type: 'number', group: 'aioutput', required: false, unitKey: 'unitPage' },
  // ── aiBucketLongtext ──
  { key: 'AI_TOKENS_LESSON_PLAN', labelKey: 'field_AI_TOKENS_LESSON_PLAN', descKey: 'field_AI_TOKENS_LESSON_PLAN_desc', bucket: 'aiBucketLongtext', type: 'number', group: 'aioutput', required: false, unitKey: 'unitToken' },
  { key: 'AI_TOKENS_COURSEWARE_HTML', labelKey: 'field_AI_TOKENS_COURSEWARE_HTML', descKey: 'field_AI_TOKENS_COURSEWARE_HTML_desc', bucket: 'aiBucketLongtext', type: 'number', group: 'aioutput', required: false, unitKey: 'unitToken' },
  { key: 'AI_TOKENS_RESOURCE_HTML', labelKey: 'field_AI_TOKENS_RESOURCE_HTML', descKey: 'field_AI_TOKENS_RESOURCE_HTML_desc', bucket: 'aiBucketLongtext', type: 'number', group: 'aioutput', required: false, unitKey: 'unitToken' },
  { key: 'AI_TOKENS_THREE_HTML', labelKey: 'field_AI_TOKENS_THREE_HTML', descKey: 'field_AI_TOKENS_THREE_HTML_desc', longDescKey: 'field_AI_TOKENS_THREE_HTML_tip', bucket: 'aiBucketLongtext', type: 'number', group: 'aioutput', required: false, unitKey: 'unitToken' },
  { key: 'AI_TOKENS_OPENMAIC_IDEA', labelKey: 'field_AI_TOKENS_OPENMAIC_IDEA', descKey: 'field_AI_TOKENS_OPENMAIC_IDEA_desc', bucket: 'aiBucketLongtext', type: 'number', group: 'aioutput', level: 'advanced', required: false, unitKey: 'unitToken' },
  { key: 'AI_TOKENS_TASK_DRAFT', labelKey: 'field_AI_TOKENS_TASK_DRAFT', descKey: 'field_AI_TOKENS_TASK_DRAFT_desc', bucket: 'aiBucketLongtext', type: 'number', group: 'aioutput', required: false, unitKey: 'unitToken' },
      { key: 'AI_TOKENS_LESSON_NOTE', labelKey: 'field_AI_TOKENS_LESSON_NOTE', descKey: 'field_AI_TOKENS_LESSON_NOTE_desc', bucket: 'aiBucketLongtext', type: 'number', group: 'aioutput', required: false, unitKey: 'unitToken' },
  // ── aiBucketGrading ──
  { key: 'AI_TOKENS_GRADING_SHORT', labelKey: 'field_AI_TOKENS_GRADING_SHORT', descKey: 'field_AI_TOKENS_GRADING_SHORT_desc', bucket: 'aiBucketGrading', type: 'number', group: 'aioutput', required: false, unitKey: 'unitToken' },
  { key: 'AI_TOKENS_GRADING_ESSAY', labelKey: 'field_AI_TOKENS_GRADING_ESSAY', descKey: 'field_AI_TOKENS_GRADING_ESSAY_desc', bucket: 'aiBucketGrading', type: 'number', group: 'aioutput', required: false, unitKey: 'unitToken' },
  { key: 'AI_TOKENS_GRADING_BATCH', labelKey: 'field_AI_TOKENS_GRADING_BATCH', descKey: 'field_AI_TOKENS_GRADING_BATCH_desc', bucket: 'aiBucketGrading', type: 'number', group: 'aioutput', required: false, unitKey: 'unitToken' },
  { key: 'AI_TOKENS_GRADING_BATCH_PER_ITEM', labelKey: 'field_AI_TOKENS_GRADING_BATCH_PER_ITEM', descKey: 'field_AI_TOKENS_GRADING_BATCH_PER_ITEM_desc', bucket: 'aiBucketGrading', type: 'number', group: 'aioutput', level: 'advanced', required: false, unitKey: 'unitToken' },
  { key: 'AI_TOKENS_GRADING_BATCH_MARGIN', labelKey: 'field_AI_TOKENS_GRADING_BATCH_MARGIN', descKey: 'field_AI_TOKENS_GRADING_BATCH_MARGIN_desc', bucket: 'aiBucketGrading', type: 'number', group: 'aioutput', level: 'advanced', required: false, unitKey: 'unitToken' },
  { key: 'AI_TOKENS_GRADING_BATCH_MIN', labelKey: 'field_AI_TOKENS_GRADING_BATCH_MIN', descKey: 'field_AI_TOKENS_GRADING_BATCH_MIN_desc', bucket: 'aiBucketGrading', type: 'number', group: 'aioutput', level: 'advanced', required: false, unitKey: 'unitToken' },
  { key: 'AI_TOKENS_GRADING_BATCH_MAX', labelKey: 'field_AI_TOKENS_GRADING_BATCH_MAX', descKey: 'field_AI_TOKENS_GRADING_BATCH_MAX_desc', bucket: 'aiBucketGrading', type: 'number', group: 'aioutput', level: 'advanced', required: false, unitKey: 'unitToken' },
  { key: 'AI_TOKENS_GRADING_HOMEWORK', labelKey: 'field_AI_TOKENS_GRADING_HOMEWORK', descKey: 'field_AI_TOKENS_GRADING_HOMEWORK_desc', bucket: 'aiBucketGrading', type: 'number', group: 'aioutput', required: false, unitKey: 'unitToken' },
  { key: 'AI_TOKENS_GRADING_HOMEWORK_MIN', labelKey: 'field_AI_TOKENS_GRADING_HOMEWORK_MIN', descKey: 'field_AI_TOKENS_GRADING_HOMEWORK_MIN_desc', bucket: 'aiBucketGrading', type: 'number', group: 'aioutput', level: 'advanced', required: false, unitKey: 'unitToken' },
  { key: 'AI_TOKENS_GRADING_HOMEWORK_MAX', labelKey: 'field_AI_TOKENS_GRADING_HOMEWORK_MAX', descKey: 'field_AI_TOKENS_GRADING_HOMEWORK_MAX_desc', bucket: 'aiBucketGrading', type: 'number', group: 'aioutput', level: 'advanced', required: false, unitKey: 'unitToken' },
  // ── aiBucketAudio ──
  { key: 'AI_TOKENS_PODCAST_SCRIPT', labelKey: 'field_AI_TOKENS_PODCAST_SCRIPT', descKey: 'field_AI_TOKENS_PODCAST_SCRIPT_desc', bucket: 'aiBucketAudio', type: 'number', group: 'aioutput', required: false, unitKey: 'unitToken' },
  { key: 'AI_TOKENS_PODCAST_SCRIPT_MIN', labelKey: 'field_AI_TOKENS_PODCAST_SCRIPT_MIN', descKey: 'field_AI_TOKENS_PODCAST_SCRIPT_MIN_desc', bucket: 'aiBucketAudio', type: 'number', group: 'aioutput', level: 'advanced', required: false, unitKey: 'unitToken' },
  { key: 'AI_TOKENS_PODCAST_SCRIPT_MAX', labelKey: 'field_AI_TOKENS_PODCAST_SCRIPT_MAX', descKey: 'field_AI_TOKENS_PODCAST_SCRIPT_MAX_desc', bucket: 'aiBucketAudio', type: 'number', group: 'aioutput', level: 'advanced', required: false, unitKey: 'unitToken' },
  { key: 'AI_TOKENS_PODCAST_TOPICS', labelKey: 'field_AI_TOKENS_PODCAST_TOPICS', descKey: 'field_AI_TOKENS_PODCAST_TOPICS_desc', bucket: 'aiBucketAudio', type: 'number', group: 'aioutput', level: 'advanced', required: false, unitKey: 'unitToken' },
  { key: 'AI_TOKENS_CAST_SCRIPT', labelKey: 'field_AI_TOKENS_CAST_SCRIPT', descKey: 'field_AI_TOKENS_CAST_SCRIPT_desc', bucket: 'aiBucketAudio', type: 'number', group: 'aioutput', required: false, unitKey: 'unitToken' },
  { key: 'AI_TOKENS_CAST_SCRIPT_MIN', labelKey: 'field_AI_TOKENS_CAST_SCRIPT_MIN', descKey: 'field_AI_TOKENS_CAST_SCRIPT_MIN_desc', bucket: 'aiBucketAudio', type: 'number', group: 'aioutput', level: 'advanced', required: false, unitKey: 'unitToken' },
  { key: 'AI_TOKENS_CAST_SCRIPT_MAX', labelKey: 'field_AI_TOKENS_CAST_SCRIPT_MAX', descKey: 'field_AI_TOKENS_CAST_SCRIPT_MAX_desc', bucket: 'aiBucketAudio', type: 'number', group: 'aioutput', level: 'advanced', required: false, unitKey: 'unitToken' },
  { key: 'AI_TOKENS_CAST_DESCRIPTION', labelKey: 'field_AI_TOKENS_CAST_DESCRIPTION', descKey: 'field_AI_TOKENS_CAST_DESCRIPTION_desc', bucket: 'aiBucketAudio', type: 'number', group: 'aioutput', level: 'advanced', required: false, unitKey: 'unitToken' },
  // ── aiBucketMisc ──
  { key: 'AI_TOKENS_BRIEFING_DAY', labelKey: 'field_AI_TOKENS_BRIEFING_DAY', descKey: 'field_AI_TOKENS_BRIEFING_DAY_desc', bucket: 'aiBucketMisc', type: 'number', group: 'aioutput', level: 'advanced', required: false, unitKey: 'unitToken' },
  { key: 'AI_TOKENS_BRIEFING_WEEK', labelKey: 'field_AI_TOKENS_BRIEFING_WEEK', descKey: 'field_AI_TOKENS_BRIEFING_WEEK_desc', bucket: 'aiBucketMisc', type: 'number', group: 'aioutput', level: 'advanced', required: false, unitKey: 'unitToken' },
  { key: 'AI_TOKENS_BRIEFING_MONTH', labelKey: 'field_AI_TOKENS_BRIEFING_MONTH', descKey: 'field_AI_TOKENS_BRIEFING_MONTH_desc', bucket: 'aiBucketMisc', type: 'number', group: 'aioutput', level: 'advanced', required: false, unitKey: 'unitToken' },
  { key: 'AI_TOKENS_BRIEFING_YEAR', labelKey: 'field_AI_TOKENS_BRIEFING_YEAR', descKey: 'field_AI_TOKENS_BRIEFING_YEAR_desc', bucket: 'aiBucketMisc', type: 'number', group: 'aioutput', level: 'advanced', required: false, unitKey: 'unitToken' },
  { key: 'AI_TOKENS_COMPANION_MEMORY', labelKey: 'field_AI_TOKENS_COMPANION_MEMORY', descKey: 'field_AI_TOKENS_COMPANION_MEMORY_desc', bucket: 'aiBucketMisc', type: 'number', group: 'aioutput', level: 'advanced', required: false, unitKey: 'unitToken' },
  { key: 'AI_TOKENS_COMPANION_PUSH', labelKey: 'field_AI_TOKENS_COMPANION_PUSH', descKey: 'field_AI_TOKENS_COMPANION_PUSH_desc', bucket: 'aiBucketMisc', type: 'number', group: 'aioutput', level: 'advanced', required: false, unitKey: 'unitToken' },
  { key: 'AI_TOKENS_ASSISTANT_TEMPLATE', labelKey: 'field_AI_TOKENS_ASSISTANT_TEMPLATE', descKey: 'field_AI_TOKENS_ASSISTANT_TEMPLATE_desc', bucket: 'aiBucketMisc', type: 'number', group: 'aioutput', level: 'advanced', required: false, unitKey: 'unitToken' },
  { key: 'AI_TOKENS_SHOWCASE_CITATION', labelKey: 'field_AI_TOKENS_SHOWCASE_CITATION', descKey: 'field_AI_TOKENS_SHOWCASE_CITATION_desc', bucket: 'aiBucketMisc', type: 'number', group: 'aioutput', required: false, unitKey: 'unitToken' },
  // ── aiBucketReport ──
  { key: 'AI_TOKENS_PARTICIPATION_REPORT', labelKey: 'field_AI_TOKENS_PARTICIPATION_REPORT', descKey: 'field_AI_TOKENS_PARTICIPATION_REPORT_desc', bucket: 'aiBucketReport', type: 'number', group: 'aioutput', required: false, unitKey: 'unitToken' },
  { key: 'AI_TOKENS_SUPERVISION_REPORT', labelKey: 'field_AI_TOKENS_SUPERVISION_REPORT', descKey: 'field_AI_TOKENS_SUPERVISION_REPORT_desc', bucket: 'aiBucketReport', type: 'number', group: 'aioutput', required: false, unitKey: 'unitToken' },
  { key: 'AI_TOKENS_RESOURCE_USAGE_REPORT', labelKey: 'field_AI_TOKENS_RESOURCE_USAGE_REPORT', descKey: 'field_AI_TOKENS_RESOURCE_USAGE_REPORT_desc', bucket: 'aiBucketReport', type: 'number', group: 'aioutput', required: false, unitKey: 'unitToken' },
  { key: 'AI_TOKENS_NOTIFICATION_SUMMARY', labelKey: 'field_AI_TOKENS_NOTIFICATION_SUMMARY', descKey: 'field_AI_TOKENS_NOTIFICATION_SUMMARY_desc', bucket: 'aiBucketReport', type: 'number', group: 'aioutput', required: false, unitKey: 'unitToken' },
  { key: 'AI_TOKENS_KB_SUMMARY', labelKey: 'field_AI_TOKENS_KB_SUMMARY', descKey: 'field_AI_TOKENS_KB_SUMMARY_desc', bucket: 'aiBucketReport', type: 'number', group: 'aioutput', required: false, unitKey: 'unitToken' },
  // ── aiBucketExamReview：全班错因讲评（考试发布 → 错因讲评）──
  { key: 'EXAM_WA_MAX_QUESTIONS', labelKey: 'field_EXAM_WA_MAX_QUESTIONS', descKey: 'field_EXAM_WA_MAX_QUESTIONS_desc', bucket: 'aiBucketExamReview', type: 'number', group: 'aioutput', required: false, unitKey: 'unitItem' },
  { key: 'EXAM_WA_RATE_CEILING', labelKey: 'field_EXAM_WA_RATE_CEILING', descKey: 'field_EXAM_WA_RATE_CEILING_desc', bucket: 'aiBucketExamReview', type: 'number', group: 'aioutput', required: false },
  { key: 'AI_TOKENS_REVIEW_CARD', labelKey: 'field_AI_TOKENS_REVIEW_CARD', descKey: 'field_AI_TOKENS_REVIEW_CARD_desc', bucket: 'aiBucketExamReview', type: 'number', group: 'aioutput', level: 'advanced', required: false, unitKey: 'unitToken' },
  // 试卷评讲（三端入口 + 大屏 + AI 小抄）
  { key: 'PAPER_REVIEW_ENABLED', labelKey: 'field_PAPER_REVIEW_ENABLED', descKey: 'field_PAPER_REVIEW_ENABLED_desc', bucket: 'aiBucketExamReview', type: 'boolean', group: 'aioutput', level: 'basic' },
  { key: 'PAPER_REVIEW_QUICK_COUNT', labelKey: 'field_PAPER_REVIEW_QUICK_COUNT', descKey: 'field_PAPER_REVIEW_QUICK_COUNT_desc', bucket: 'aiBucketExamReview', type: 'number', group: 'aioutput', required: false, unitKey: 'unitItem' },
  { key: 'PAPER_REVIEW_FULL_COUNT', labelKey: 'field_PAPER_REVIEW_FULL_COUNT', descKey: 'field_PAPER_REVIEW_FULL_COUNT_desc', bucket: 'aiBucketExamReview', type: 'number', group: 'aioutput', required: false, unitKey: 'unitItem' },
  { key: 'PAPER_REVIEW_KP_CAP', labelKey: 'field_PAPER_REVIEW_KP_CAP', descKey: 'field_PAPER_REVIEW_KP_CAP_desc', bucket: 'aiBucketExamReview', type: 'number', group: 'aioutput', required: false, unitKey: 'unitItem' },
  { key: 'PAPER_REVIEW_AI_MAX', labelKey: 'field_PAPER_REVIEW_AI_MAX', descKey: 'field_PAPER_REVIEW_AI_MAX_desc', bucket: 'aiBucketExamReview', type: 'number', group: 'aioutput', required: false, unitKey: 'unitItem' },
  // 直连模式多轮记忆（backend/chat_memory.py；知识库接管的生成步骤同样生效）
  { key: 'CHAT_MEMORY_ENABLED', labelKey: 'field_CHAT_MEMORY_ENABLED', descKey: 'field_CHAT_MEMORY_ENABLED_desc', longDescKey: 'field_CHAT_MEMORY_ENABLED_tip', type: 'boolean', group: 'memory', level: 'basic' },
  { key: 'CHAT_MEMORY_MAX_TURNS', labelKey: 'field_CHAT_MEMORY_MAX_TURNS', descKey: 'field_CHAT_MEMORY_MAX_TURNS_desc', type: 'number', group: 'memory', required: false, unitKey: 'unitTurn' },
  { key: 'CHAT_MEMORY_TTL_MINUTES', labelKey: 'field_CHAT_MEMORY_TTL_MINUTES', descKey: 'field_CHAT_MEMORY_TTL_MINUTES_desc', type: 'number', group: 'memory', required: false, unitKey: 'unitMinute' },
  // 按场景的记忆闲置失效（P1 · S5）：学伴 24h / 助教 2h；不填则回落上面的 CHAT_MEMORY_TTL_MINUTES
  { key: 'CHAT_MEMORY_TTL_MINUTES_COMPANION', labelKey: 'field_CHAT_MEMORY_TTL_MINUTES_COMPANION', descKey: 'field_CHAT_MEMORY_TTL_MINUTES_COMPANION_desc', type: 'number', group: 'memory', level: 'advanced', required: false, unitKey: 'unitMinute' },
  { key: 'CHAT_MEMORY_TTL_MINUTES_ASSISTANT', labelKey: 'field_CHAT_MEMORY_TTL_MINUTES_ASSISTANT', descKey: 'field_CHAT_MEMORY_TTL_MINUTES_ASSISTANT_desc', type: 'number', group: 'memory', level: 'advanced', required: false, unitKey: 'unitMinute' },
  { key: 'CHAT_MEMORY_MAX_CHARS', labelKey: 'field_CHAT_MEMORY_MAX_CHARS', descKey: 'field_CHAT_MEMORY_MAX_CHARS_desc', type: 'number', group: 'memory', required: false, unitKey: 'unitChar' },
  { key: 'CHAT_MEMORY_CONTENT_MAX_CHARS', labelKey: 'field_CHAT_MEMORY_CONTENT_MAX_CHARS', descKey: 'field_CHAT_MEMORY_CONTENT_MAX_CHARS_desc', type: 'number', group: 'memory', required: false, unitKey: 'unitChar' },
  { key: 'CHAT_MEMORY_MAX_ROWS', labelKey: 'field_CHAT_MEMORY_MAX_ROWS', descKey: 'field_CHAT_MEMORY_MAX_ROWS_desc', type: 'number', group: 'memory', required: false, unitKey: 'unitRow' },
  { key: 'CHAT_MEMORY_PRUNE_INTERVAL_MINUTES', labelKey: 'field_CHAT_MEMORY_PRUNE_INTERVAL_MINUTES', descKey: 'field_CHAT_MEMORY_PRUNE_INTERVAL_MINUTES_desc', type: 'number', group: 'memory', required: false, unitKey: 'unitMinute', scope: 'nextRound' },
  // 主观题批改（练习/考试/测验共用；引擎参数见 backend/ai_grading.py）
  { key: 'GRADING_SPOT_CHECK_PERCENT', labelKey: 'field_GRADING_SPOT_CHECK_PERCENT', descKey: 'field_GRADING_SPOT_CHECK_PERCENT_desc', type: 'number', group: 'grading', required: false },
  { key: 'AI_GRADING_INTERVAL_SEC', labelKey: 'field_AI_GRADING_INTERVAL_SEC', descKey: 'field_AI_GRADING_INTERVAL_SEC_desc', type: 'number', group: 'grading', required: false, unitKey: 'unitSecond', scope: 'nextRound' },
  { key: 'HOMEWORK_AUTO_INTERVAL_SEC', labelKey: 'field_HOMEWORK_AUTO_INTERVAL_SEC', descKey: 'field_HOMEWORK_AUTO_INTERVAL_SEC_desc', type: 'number', group: 'grading', required: false, unitKey: 'unitSecond', scope: 'nextRound' },
  { key: 'HOMEWORK_AUTO_BATCH_SIZE', labelKey: 'field_HOMEWORK_AUTO_BATCH_SIZE', descKey: 'field_HOMEWORK_AUTO_BATCH_SIZE_desc', type: 'number', group: 'grading', required: false, unitKey: 'unitAnswer' },
  { key: 'HOMEWORK_AUTO_RETRY_MAX', labelKey: 'field_HOMEWORK_AUTO_RETRY_MAX', descKey: 'field_HOMEWORK_AUTO_RETRY_MAX_desc', type: 'number', group: 'grading', required: false, unitKey: 'unitTime' },
  { key: 'AI_GRADING_BATCH_SIZE', labelKey: 'field_AI_GRADING_BATCH_SIZE', descKey: 'field_AI_GRADING_BATCH_SIZE_desc', type: 'number', group: 'grading', required: false, unitKey: 'unitAnswer', scope: 'nextRound' },
  { key: 'AI_GRADING_CONCURRENCY', labelKey: 'field_AI_GRADING_CONCURRENCY', descKey: 'field_AI_GRADING_CONCURRENCY_desc', type: 'number', group: 'grading', required: false, unitKey: 'unitThread', scope: 'nextRound' },
  { key: 'AI_GRADING_MAX_ITEMS_PER_ROUND', labelKey: 'field_AI_GRADING_MAX_ITEMS_PER_ROUND', descKey: 'field_AI_GRADING_MAX_ITEMS_PER_ROUND_desc', type: 'number', group: 'grading', required: false, unitKey: 'unitItem', scope: 'nextRound' },
  { key: 'MULTIPLE_CHOICE_SCORING', labelKey: 'field_MULTIPLE_CHOICE_SCORING', descKey: 'field_MULTIPLE_CHOICE_SCORING_desc', type: 'select', group: 'grading', required: false, options: MC_SCORING_OPTIONS },
  // 文档导出
  { key: 'DOCX_FONT_BODY', labelKey: 'field_DOCX_FONT_BODY', descKey: 'field_DOCX_FONT_BODY_desc', type: 'select', group: 'docx', required: false, options: DOCX_FONT_OPTIONS },
  { key: 'DOCX_FONT_HEADING', labelKey: 'field_DOCX_FONT_HEADING', descKey: 'field_DOCX_FONT_HEADING_desc', type: 'select', group: 'docx', required: false, options: DOCX_FONT_OPTIONS },
  // 图片生成
  { key: 'IMAGE_GEN_ENABLED', labelKey: 'field_IMAGE_GEN_ENABLED', descKey: 'field_IMAGE_GEN_ENABLED_desc', type: 'boolean', group: 'imagegen', level: 'basic' },
  { key: 'IMAGE_GEN_MODEL', labelKey: 'field_IMAGE_GEN_MODEL', descKey: 'field_IMAGE_GEN_MODEL_desc', longDescKey: 'field_IMAGE_GEN_MODEL_tip', type: 'model_select', optionsKind: 'image', group: 'imagegen', level: 'basic' },
  // 尺寸可选 auto（不传，用模型默认值）；档位与允许范围随模型所在端点变化，切换模型时会自动校正
  { key: 'IMAGE_GEN_SIZE', labelKey: 'field_IMAGE_GEN_SIZE', descKey: 'field_IMAGE_GEN_SIZE_desc', type: 'image_size', group: 'imagegen' },
  { key: 'IMAGE_GEN_MAX_PLACEHOLDERS', labelKey: 'field_IMAGE_GEN_MAX_PLACEHOLDERS', descKey: 'field_IMAGE_GEN_MAX_PLACEHOLDERS_desc', type: 'number', group: 'imagegen', required: false, unitKey: 'unitCount' },
  // 语音合成（backend/tts_service.py；百炼 qwen-audio-3.0-tts-flash，WebSocket 实时合成）
  { key: 'TTS_ENABLED', labelKey: 'field_TTS_ENABLED', descKey: 'field_TTS_ENABLED_desc', type: 'boolean', group: 'tts', level: 'basic', required: false },
  { key: 'TTS_MODEL', labelKey: 'field_TTS_MODEL', descKey: 'field_TTS_MODEL_desc', type: 'tts_model', group: 'tts', level: 'basic' },
  { key: 'TTS_VOICE', labelKey: 'field_TTS_VOICE', descKey: 'field_TTS_VOICE_desc', longDescKey: 'field_TTS_VOICE_tip', type: 'tts_voice', group: 'tts', level: 'basic' },
  { key: 'TTS_SPEECH_RATE', labelKey: 'field_TTS_SPEECH_RATE', descKey: 'field_TTS_SPEECH_RATE_desc', type: 'float', group: 'tts', required: false, unitKey: 'unitRate' },
  { key: 'TTS_VOLUME', labelKey: 'field_TTS_VOLUME', descKey: 'field_TTS_VOLUME_desc', type: 'number', group: 'tts', required: false, unitKey: 'unitLevel' },
  // AI 播客双主播音色：留空 = 按当前合成模型自动各挑一条（A 主讲默认男声、B 互动默认女声）
  { key: 'PODCAST_VOICE_A', labelKey: 'field_PODCAST_VOICE_A', descKey: 'field_PODCAST_VOICE_A_desc', type: 'tts_voice', group: 'tts', required: false, autoOption: true },
  { key: 'PODCAST_VOICE_B', labelKey: 'field_PODCAST_VOICE_B', descKey: 'field_PODCAST_VOICE_B_desc', type: 'tts_voice', group: 'tts', required: false, autoOption: true },

  // 探索画布（backend/api/personal_canvas_router.py；方案 docs/explore-canvas/）
  // 总闸关掉 = 接口 404 + 导航隐藏，师生数据原样保留，随时可再开
  { key: 'EXPLORE_CANVAS_ENABLED', labelKey: 'field_EXPLORE_CANVAS_ENABLED', descKey: 'field_EXPLORE_CANVAS_ENABLED_desc', type: 'boolean', group: 'explore', level: 'basic', required: false },
  { key: 'EXPLORE_CANVAS_MAX', labelKey: 'field_EXPLORE_CANVAS_MAX', descKey: 'field_EXPLORE_CANVAS_MAX_desc', type: 'number', group: 'explore', level: 'basic', required: false, unitKey: 'unitCount' },
  { key: 'EXPLORE_CHAT_QUOTA', labelKey: 'field_EXPLORE_CHAT_QUOTA', descKey: 'field_EXPLORE_CHAT_QUOTA_desc', type: 'number', group: 'explore', required: false, unitKey: 'unitCount' },
  { key: 'EXPLORE_IMAGE_QUOTA', labelKey: 'field_EXPLORE_IMAGE_QUOTA', descKey: 'field_EXPLORE_IMAGE_QUOTA_desc', type: 'number', group: 'explore', required: false, unitKey: 'unitCount' },
  { key: 'EXPLORE_TTS_QUOTA', labelKey: 'field_EXPLORE_TTS_QUOTA', descKey: 'field_EXPLORE_TTS_QUOTA_desc', type: 'number', group: 'explore', required: false, unitKey: 'unitCount' },
  { key: 'EXPLORE_CONTINUOUS_REMIND_MIN', labelKey: 'field_EXPLORE_CONTINUOUS_REMIND_MIN', descKey: 'field_EXPLORE_CONTINUOUS_REMIND_MIN_desc', type: 'number', group: 'explore', required: false, unitKey: 'unitMinute' },
  // ── 语音识别（ASR）：独立小节，方便以后接第二家/更多模型 ──
  // 后端：backend/api/personal_canvas_router.py /ai/transcribe（学生口述）与 /ai/asr-check（本节自检）
  { key: 'EXPLORE_ASR_ENABLED', labelKey: 'field_EXPLORE_ASR_ENABLED', descKey: 'field_EXPLORE_ASR_ENABLED_desc', type: 'boolean', group: 'asr', level: 'basic', required: false },
  { key: 'EXPLORE_ASR_MODEL', labelKey: 'field_EXPLORE_ASR_MODEL', descKey: 'field_EXPLORE_ASR_MODEL_desc', longDescKey: 'field_EXPLORE_ASR_MODEL_tip', type: 'combobox', group: 'asr', required: false, presets: ['qwen3-asr-flash'], action: 'asr_check' },
  { key: 'EXPLORE_ASR_MINUTES', labelKey: 'field_EXPLORE_ASR_MINUTES', descKey: 'field_EXPLORE_ASR_MINUTES_desc', type: 'number', group: 'asr', required: false, unitKey: 'unitMinute' },
  { key: 'EXPLORE_SWEEP_DRY', labelKey: 'field_EXPLORE_SWEEP_DRY', descKey: 'field_EXPLORE_SWEEP_DRY_desc', longDescKey: 'field_EXPLORE_SWEEP_DRY_tip', type: 'boolean', group: 'explore', required: false },
  { key: 'EXPLORE_ASSET_ORPHAN_DAYS', labelKey: 'field_EXPLORE_ASSET_ORPHAN_DAYS', descKey: 'field_EXPLORE_ASSET_ORPHAN_DAYS_desc', type: 'number', group: 'explore', required: false, unitKey: 'unitDay' },
  { key: 'EXPLORE_ASSET_TRASH_DAYS', labelKey: 'field_EXPLORE_ASSET_TRASH_DAYS', descKey: 'field_EXPLORE_ASSET_TRASH_DAYS_desc', type: 'number', group: 'explore', required: false, unitKey: 'unitDay' },
  { key: 'EXPLORE_TMP_HOURS', labelKey: 'field_EXPLORE_TMP_HOURS', descKey: 'field_EXPLORE_TMP_HOURS_desc', type: 'number', group: 'explore', required: false, unitKey: 'unitHour' },
  { key: 'EXPLORE_TTS_CACHE_MB', labelKey: 'field_EXPLORE_TTS_CACHE_MB', descKey: 'field_EXPLORE_TTS_CACHE_MB_desc', type: 'number', group: 'explore', required: false },
  { key: 'EXPLORE_CANVAS_TRASH_DAYS', labelKey: 'field_EXPLORE_CANVAS_TRASH_DAYS', descKey: 'field_EXPLORE_CANVAS_TRASH_DAYS_desc', type: 'number', group: 'explore', required: false, unitKey: 'unitDay' },
  { key: 'EXPLORE_PAGE_TRASH_DAYS', labelKey: 'field_EXPLORE_PAGE_TRASH_DAYS', descKey: 'field_EXPLORE_PAGE_TRASH_DAYS_desc', type: 'number', group: 'explore', required: false, unitKey: 'unitDay' },
  { key: 'EXPLORE_SHARE_EXPIRE_DAYS', labelKey: 'field_EXPLORE_SHARE_EXPIRE_DAYS', descKey: 'field_EXPLORE_SHARE_EXPIRE_DAYS_desc', type: 'number', group: 'explore', required: false, unitKey: 'unitDay' },
  { key: 'EXPLORE_ASSET_MAX_MB', labelKey: 'field_EXPLORE_ASSET_MAX_MB', descKey: 'field_EXPLORE_ASSET_MAX_MB_desc', type: 'number', group: 'explore', required: false },
  { key: 'EXPLORE_SWEEP_HOUR', labelKey: 'field_EXPLORE_SWEEP_HOUR', descKey: 'field_EXPLORE_SWEEP_HOUR_desc', type: 'number', group: 'explore', required: false },
  // 台账口径开关：默认只存提问哈希；打开会把提问前 200 字写进 pc_ai_tasks（排查用，慎开）
  { key: 'EXPLORE_LOG_RAW_PROMPT', labelKey: 'field_EXPLORE_LOG_RAW_PROMPT', descKey: 'field_EXPLORE_LOG_RAW_PROMPT_desc', longDescKey: 'field_EXPLORE_LOG_RAW_PROMPT_tip', type: 'boolean', group: 'explore', required: false, danger: true },
  { key: 'PODCAST_DURATION_OPTIONS', labelKey: 'field_PODCAST_DURATION_OPTIONS', descKey: 'field_PODCAST_DURATION_OPTIONS_desc', type: 'duration', group: 'tts', required: false, placeholderKey: 'placeholder_PODCAST_DURATION_OPTIONS' },
  { key: 'PODCAST_MAX_SECONDS', labelKey: 'field_PODCAST_MAX_SECONDS', descKey: 'field_PODCAST_MAX_SECONDS_desc', type: 'number', group: 'tts', required: false, unitKey: 'unitSecond' },
  // AI 讲演：与播客共用语音总闸和音色，档位与上限独立可调（改完即生效，无需重启）
  { key: 'CAST_DURATION_OPTIONS', labelKey: 'field_CAST_DURATION_OPTIONS', descKey: 'field_CAST_DURATION_OPTIONS_desc', type: 'duration', group: 'tts', required: false, placeholderKey: 'placeholder_CAST_DURATION_OPTIONS' },
  { key: 'CAST_DEFAULT_MINUTES', labelKey: 'field_CAST_DEFAULT_MINUTES', descKey: 'field_CAST_DEFAULT_MINUTES_desc', type: 'number', group: 'tts', required: false, unitKey: 'unitMinute' },
  { key: 'CAST_MAX_SECONDS', labelKey: 'field_CAST_MAX_SECONDS', descKey: 'field_CAST_MAX_SECONDS_desc', type: 'number', group: 'tts', required: false, unitKey: 'unitSecond' },
  { key: 'CAST_MAX_PAGES', labelKey: 'field_CAST_MAX_PAGES', descKey: 'field_CAST_MAX_PAGES_desc', type: 'number', group: 'tts', required: false, unitKey: 'unitPage' },
  { key: 'CAST_TTS_CONCURRENCY', labelKey: 'field_CAST_TTS_CONCURRENCY', descKey: 'field_CAST_TTS_CONCURRENCY_desc', longDescKey: 'field_CAST_TTS_CONCURRENCY_tip', type: 'number', group: 'tts', required: false, unitKey: 'unitThread' },

  // ══ ④ 存储与安全 ══
  // 上传限制与类型白名单
  { key: 'MAX_DOC_SIZE_MB', labelKey: 'field_MAX_DOC_SIZE_MB', descKey: 'field_MAX_DOC_SIZE_MB_desc', type: 'number', group: 'upload', level: 'basic', unitKey: 'unitMB' },
  { key: 'MAX_IMAGE_SIZE_MB', labelKey: 'field_MAX_IMAGE_SIZE_MB', descKey: 'field_MAX_IMAGE_SIZE_MB_desc', type: 'number', group: 'upload', level: 'basic', unitKey: 'unitMB' },
  { key: 'MAX_MEDIA_UPLOAD_BATCH', labelKey: 'field_MAX_MEDIA_UPLOAD_BATCH', descKey: 'field_MAX_MEDIA_UPLOAD_BATCH_desc', type: 'number', group: 'upload', level: 'basic', required: false, unitKey: 'unitCount' },
  { key: 'MEDIA_UPLOAD_MAX_EDGE', labelKey: 'field_MEDIA_UPLOAD_MAX_EDGE', descKey: 'field_MEDIA_UPLOAD_MAX_EDGE_desc', type: 'number', group: 'upload', level: 'basic', required: false, unitKey: 'unitPixel' },
  { key: 'IMAGE_EXTENSIONS', labelKey: 'field_IMAGE_EXTENSIONS', descKey: 'field_IMAGE_EXTENSIONS_desc', type: 'tags_select', extMode: true, group: 'upload', presets: IMAGE_EXT_PRESETS },
  { key: 'DOCUMENT_EXTENSIONS', labelKey: 'field_DOCUMENT_EXTENSIONS', descKey: 'field_DOCUMENT_EXTENSIONS_desc', type: 'tags_select', extMode: true, group: 'upload', presets: DOC_EXT_PRESETS },
  // ── 文件提交类作业（上传限额是天花板：教师建作业时只能在这个框里往下调）──
  { key: 'HOMEWORK_MAX_FILE_MB', labelKey: 'field_HOMEWORK_MAX_FILE_MB', descKey: 'field_HOMEWORK_MAX_FILE_MB_desc', longDescKey: 'field_HOMEWORK_MAX_FILE_MB_tip', type: 'number', group: 'upload', unitKey: 'unitMB', required: false },
  { key: 'HOMEWORK_MAX_FILES', labelKey: 'field_HOMEWORK_MAX_FILES', descKey: 'field_HOMEWORK_MAX_FILES_desc', type: 'number', group: 'upload', unitKey: 'unitCount', required: false },
  { key: 'HOMEWORK_ALLOWED_EXTS', labelKey: 'field_HOMEWORK_ALLOWED_EXTS', descKey: 'field_HOMEWORK_ALLOWED_EXTS_desc', longDescKey: 'field_HOMEWORK_ALLOWED_EXTS_tip', type: 'tags_select', extMode: true, group: 'upload', presets: HOMEWORK_EXT_PRESETS },
  // 下载配额
  { key: 'TEACHER_DOWNLOAD_QUOTA_GB', labelKey: 'field_TEACHER_DOWNLOAD_QUOTA_GB', descKey: 'field_TEACHER_DOWNLOAD_QUOTA_GB_desc', type: 'number', group: 'quota', level: 'basic', unitKey: 'unitGB' },
  // 登录与会话
  { key: 'JWT_EXPIRATION_HOURS', labelKey: 'field_JWT_EXPIRATION_HOURS', descKey: 'field_JWT_EXPIRATION_HOURS_desc', type: 'number', group: 'session', level: 'basic', unitKey: 'unitHour', scope: 'nextLogin' },
  { key: 'JWT_RENEW_THRESHOLD_MINUTES', labelKey: 'field_JWT_RENEW_THRESHOLD_MINUTES', descKey: 'field_JWT_RENEW_THRESHOLD_MINUTES_desc', type: 'number', group: 'session', unitKey: 'unitMinute' },
  { key: 'ONLINE_USER_TIMEOUT_SECONDS', labelKey: 'field_ONLINE_USER_TIMEOUT_SECONDS', descKey: 'field_ONLINE_USER_TIMEOUT_SECONDS_desc', type: 'number', group: 'session', unitKey: 'unitSecond' },
  // 爆破与 IP 防护（backend/security_guard.py，计数为内存态，重启即清）
  { key: 'ENABLE_IP_GUARD', labelKey: 'field_ENABLE_IP_GUARD', descKey: 'field_ENABLE_IP_GUARD_desc', longDescKey: 'field_ENABLE_IP_GUARD_tip', type: 'boolean', group: 'guard', level: 'basic', required: false, danger: true },
  { key: 'TRUST_PROXY_HEADERS', labelKey: 'field_TRUST_PROXY_HEADERS', descKey: 'field_TRUST_PROXY_HEADERS_desc', longDescKey: 'field_TRUST_PROXY_HEADERS_tip', type: 'boolean', group: 'guard' },
  { key: 'LOGIN_FAIL_LIMIT', labelKey: 'field_LOGIN_FAIL_LIMIT', descKey: 'field_LOGIN_FAIL_LIMIT_desc', type: 'number', group: 'guard', unitKey: 'unitTime' },
  { key: 'LOGIN_FAIL_WINDOW_SECONDS', labelKey: 'field_LOGIN_FAIL_WINDOW_SECONDS', descKey: 'field_LOGIN_FAIL_WINDOW_SECONDS_desc', type: 'number', group: 'guard', unitKey: 'unitSecond' },
  { key: 'AUTH_FAIL_LIMIT', labelKey: 'field_AUTH_FAIL_LIMIT', descKey: 'field_AUTH_FAIL_LIMIT_desc', type: 'number', group: 'guard', unitKey: 'unitTime' },
  { key: 'AUTH_FAIL_WINDOW_SECONDS', labelKey: 'field_AUTH_FAIL_WINDOW_SECONDS', descKey: 'field_AUTH_FAIL_WINDOW_SECONDS_desc', type: 'number', group: 'guard', unitKey: 'unitSecond' },
  { key: 'AUTH_FAIL_BAN_SECONDS', labelKey: 'field_AUTH_FAIL_BAN_SECONDS', descKey: 'field_AUTH_FAIL_BAN_SECONDS_desc', type: 'number', group: 'guard', unitKey: 'unitSecond' },
  { key: 'IP_DENYLIST', labelKey: 'field_IP_DENYLIST', descKey: 'field_IP_DENYLIST_desc', type: 'tags_select', group: 'guard', required: false, placeholderKey: 'placeholder_ipDenylist', danger: true },
  // 登录闸门：升级维护时按角色或按来源关掉新登录入口，管理员不受影响。
  // 三项合成一张卡片渲染（渲染层按 type='login_gate' 归并），共用一条说明。
  { key: 'LOGIN_BLOCK_STUDENT', labelKey: 'field_LOGIN_BLOCK_STUDENT', descKey: 'field_LOGIN_BLOCK_desc', type: 'login_gate', group: 'guard', level: 'basic', danger: true },
  { key: 'LOGIN_BLOCK_TEACHER', labelKey: 'field_LOGIN_BLOCK_TEACHER', type: 'login_gate', group: 'guard', level: 'basic', danger: true },
  { key: 'LOGIN_BLOCK_EXTERNAL', labelKey: 'field_LOGIN_BLOCK_EXTERNAL', type: 'login_gate', group: 'guard', level: 'basic', danger: true },
  // 考场防护：默认关，管理员按考场场景开；关掉时前端不挂监听、不注入水印
  { key: 'EXAM_ANTI_COPY', labelKey: 'field_EXAM_ANTI_COPY', descKey: 'field_EXAM_ANTI_COPY_desc', longDescKey: 'field_EXAM_ANTI_COPY_tip', type: 'boolean', group: 'guard', required: false },
  { key: 'EXAM_WATERMARK', labelKey: 'field_EXAM_WATERMARK', descKey: 'field_EXAM_WATERMARK_desc', longDescKey: 'field_EXAM_WATERMARK_tip', type: 'boolean', group: 'guard', required: false },
  // 批量导入用户提速（api/users_router.py _pwd_dedup_enabled）：相同初始密码复用哈希的开关，
  // 改它需要懂 bcrypt 加盐与耗时口径，默认收在高级参数里
  { key: 'USER_IMPORT_PWD_DEDUP', labelKey: 'field_USER_IMPORT_PWD_DEDUP', descKey: 'field_USER_IMPORT_PWD_DEDUP_desc', longDescKey: 'field_USER_IMPORT_PWD_DEDUP_tip', type: 'boolean', group: 'guard', required: false },
  // 代码练习 · 代码运行沙箱总闸（2027-01-02 安全响应）：默认关；开 = 在服务器本机执行学生提交的代码，属高危
  { key: 'CODE_RUNNER_ENABLED', labelKey: 'field_CODE_RUNNER_ENABLED', descKey: 'field_CODE_RUNNER_ENABLED_desc', longDescKey: 'field_CODE_RUNNER_ENABLED_tip', type: 'boolean', group: 'guard', level: 'basic', required: false, danger: true },
  // ══ 日志与归档（backend/logger.py SizeRotatingHandler；保存即热生效，无需重启）══
  { key: 'LOG_ROTATION_MODE', labelKey: 'field_LOG_ROTATION_MODE', descKey: 'field_LOG_ROTATION_MODE_desc', longDescKey: 'field_LOG_ROTATION_MODE_tip', type: 'radio', group: 'logs', level: 'basic', options: LOG_ROTATION_OPTIONS },
  { key: 'LOG_KEEP_DAYS', labelKey: 'field_LOG_KEEP_DAYS', descKey: 'field_LOG_KEEP_DAYS_desc', type: 'number', group: 'logs', level: 'basic', unitKey: 'unitDay' },
  { key: 'LOG_KEEP_COUNT', labelKey: 'field_LOG_KEEP_COUNT', descKey: 'field_LOG_KEEP_COUNT_desc', longDescKey: 'field_LOG_KEEP_COUNT_tip', type: 'number', group: 'logs', level: 'basic', unitKey: 'unitArchive' },
  // 版本与自动同步（升级/回滚操作在「版本与升级」标签页）
  { key: 'auto_pull_enabled', labelKey: 'field_auto_pull_enabled', descKey: 'field_auto_pull_enabled_desc', type: 'boolean', group: 'upgrade', level: 'basic', danger: true },
  // 升级前自动留底（backend/api/upgrade_router.py Step 1d）：默认关，关掉只保留配置守护快照
  { key: 'UPGRADE_AUTO_BACKUP', labelKey: 'field_UPGRADE_AUTO_BACKUP', descKey: 'field_UPGRADE_AUTO_BACKUP_desc', longDescKey: 'field_UPGRADE_AUTO_BACKUP_tip', type: 'boolean', group: 'upgrade', level: 'basic', required: false },

// ══ ⑤ 插件 · 外部引擎 OpenMAIC（互动课堂；访问码双通道：本页优先，留空回落环境变量）══
{ key: 'OPENMAIC_API_KEY', labelKey: 'field_OPENMAIC_API_KEY', descKey: 'field_OPENMAIC_API_KEY_desc', longDescKey: 'field_OPENMAIC_API_KEY_tip', type: 'password', group: 'openmaic', level: 'basic', required: false, placeholderKey: 'ph_OPENMAIC_API_KEY' },
{ key: 'OPENMAIC_ENABLED', labelKey: 'field_OPENMAIC_ENABLED', descKey: 'field_OPENMAIC_ENABLED_desc', longDescKey: 'field_OPENMAIC_ENABLED_tip', type: 'boolean', group: 'openmaic', level: 'basic', required: false },
{ key: 'OPENMAIC_AUTO_ARCHIVE', labelKey: 'field_OPENMAIC_AUTO_ARCHIVE', descKey: 'field_OPENMAIC_AUTO_ARCHIVE_desc', type: 'boolean', group: 'openmaic', level: 'basic', required: false },
{ key: 'OPENMAIC_DAILY_LIMIT', labelKey: 'field_OPENMAIC_DAILY_LIMIT', descKey: 'field_OPENMAIC_DAILY_LIMIT_desc', type: 'number', group: 'openmaic', level: 'basic', required: false },
{ key: 'OPENMAIC_MAX_CONCURRENT', labelKey: 'field_OPENMAIC_MAX_CONCURRENT', descKey: 'field_OPENMAIC_MAX_CONCURRENT_desc', type: 'number', group: 'openmaic', level: 'advanced', required: false },
{ key: 'OPENMAIC_POLL_SECONDS', labelKey: 'field_OPENMAIC_POLL_SECONDS', descKey: 'field_OPENMAIC_POLL_SECONDS_desc', type: 'number', group: 'openmaic', level: 'advanced', unitKey: 'unitSecond', required: false },
{ key: 'OPENMAIC_BASE_URL', labelKey: 'field_OPENMAIC_BASE_URL', descKey: 'field_OPENMAIC_BASE_URL_desc', type: 'text', group: 'openmaic', level: 'advanced', required: false },
  // ── 知识库素材增强：检索教材原文 → 打包成素材随任务提交（backend/plugins/openmaic/kb_bridge.py）──
  { key: 'OPENMAIC_KB_ENHANCE', labelKey: 'field_OPENMAIC_KB_ENHANCE', descKey: 'field_OPENMAIC_KB_ENHANCE_desc', longDescKey: 'field_OPENMAIC_KB_ENHANCE_tip', type: 'boolean', group: 'openmaic', level: 'basic', required: false },
  { key: 'OPENMAIC_KB_MAX_CHARS', labelKey: 'field_OPENMAIC_KB_MAX_CHARS', descKey: 'field_OPENMAIC_KB_MAX_CHARS_desc', type: 'number', group: 'openmaic', level: 'basic', required: false, unitKey: 'unitChar' },
  { key: 'OPENMAIC_KB_MIN_SCORE', labelKey: 'field_OPENMAIC_KB_MIN_SCORE', descKey: 'field_OPENMAIC_KB_MIN_SCORE_desc', type: 'float', group: 'openmaic', level: 'advanced', required: false },
  { key: 'OPENMAIC_KB_MULTI_QUERY', labelKey: 'field_OPENMAIC_KB_MULTI_QUERY', descKey: 'field_OPENMAIC_KB_MULTI_QUERY_desc', type: 'number', group: 'openmaic', level: 'advanced', required: false },
  { key: 'OPENMAIC_KB_TIMEOUT_MS', labelKey: 'field_OPENMAIC_KB_TIMEOUT_MS', descKey: 'field_OPENMAIC_KB_TIMEOUT_MS_desc', type: 'number', group: 'openmaic', level: 'advanced', required: false, unitKey: 'unitMilliSecond' },
  { key: 'OPENMAIC_KB_SLOT_RESERVE', labelKey: 'field_OPENMAIC_KB_SLOT_RESERVE', descKey: 'field_OPENMAIC_KB_SLOT_RESERVE_desc', type: 'boolean', group: 'openmaic', level: 'advanced', required: false },
  { key: 'OPENMAIC_KB_MATERIAL_ORDER', labelKey: 'field_OPENMAIC_KB_MATERIAL_ORDER', descKey: 'field_OPENMAIC_KB_MATERIAL_ORDER_desc', type: 'select', options: OMAI_KB_ORDER_OPTIONS, group: 'openmaic', level: 'advanced', required: false },

]

// tags 类字段的键：保存时统一把逗号分隔字符串转回数组（留空 -> []，允许清空）
const TAG_FIELD_KEYS = GLOBAL_CONFIG_FIELDS.filter((f) => f.type === 'tags').map((f) => f.key)

// ── 存储形态适配 ──
// 字段的「存储形态」由字段声明决定，与渲染成什么控件无关：
//   list -> string[]（学科、扩展名、IP 名单）
//   csv  -> "3,4,5"（时长档位；后端按 _STR_LIMITS 文本校验）
// 控件只与表单态交换结构化值，进出库的换算集中在这两个函数里，
// 以后再把某个字段换一种控件，也不会顺手把提交类型改坏。
const storageOf = (f: ConfigField): 'list' | 'csv' | 'kv' | 'str' =>
  f.storage ?? (f.type === 'tags_select' ? 'list' : f.type === 'duration' ? 'csv' : f.type === 'kv' ? 'kv' : 'str')

// kv 字段：{名称: URL} 字典 ↔ 「名称=URL」每行一条的文本
const kvToText = (raw: unknown): string => {
  if (raw && typeof raw === 'object' && !Array.isArray(raw)) {
    return Object.entries(raw as Record<string, unknown>)
      .map(([k, u]) => k + '=' + String(u ?? '').trim())
      .join('\n')
  }
  return typeof raw === 'string' ? raw : ''
}
const kvToObject = (text: unknown): Record<string, string> => {
  const out: Record<string, string> = {}
  for (const line of String(text ?? '').split('\n')) {
    const t = line.trim()
    if (!t) continue
    const i = t.indexOf('=')
    if (i <= 0) continue
    out[t.slice(0, i).trim()] = t.slice(i + 1).trim()
  }
  return out
}

const SPLIT_RE = /[,，、;；\n]+/
const splitToList = (raw: unknown): string[] =>
  typeof raw === 'string' ? raw.split(SPLIT_RE).map((x) => x.trim()).filter(Boolean) : []
const splitToNumbers = (raw: unknown): number[] =>
  (typeof raw === 'string' ? raw.split(/[,，、;；\s]+/) : [])
    .map((x) => Number(String(x).trim()))
    // 档位合法区间与后端 duration_options() 一致（1~30 分钟）；区间外的值后端会忽略，这里先滤掉
    .filter((n) => Number.isInteger(n) && n >= 1 && n <= 30)

// 扩展名规范化：补前导点、转小写（后端比对时文件后缀已 lower()），格式不对返回空串由控件丢弃。
// 与后端 _validate_config_updates 里的 _bad_ext 同一口径（点号 + 1~10 位字母数字）。
const normalizeExt = (raw: string): string => {
  const one = raw.trim().toLowerCase()
  if (!one) return ''
  const withDot = one.startsWith('.') ? one : `.${one}`
  return /^\.[a-z0-9]{1,10}$/.test(withDot) ? withDot : ''
}

// 通知类型：后端只下发稳定的 type 值（meta.notification_types），文案留在 i18n 里。
// NOTIF_TYPE_FALLBACK 仅在 meta 拉取失败时兜底，与后端目录保持一致。
const NOTIF_LABEL_KEYS: Record<string, string> = {
  exam: 'notifExam',
  task: 'notifTask',
  lesson: 'notifLesson',
  info: 'notifInfo',
  success: 'notifSuccess',
  score: 'notifScore',
  rollcall: 'notifRollcall',
  share: 'notifShare',
  system: 'notifSystem',
  care: 'notifCare',
}

const NOTIF_TYPE_FALLBACK: { value: string; in_use?: boolean }[] = [
  { value: 'exam', in_use: true },
  { value: 'task', in_use: true },
  { value: 'lesson', in_use: true },
  { value: 'info', in_use: true },
  { value: 'success', in_use: true },
  { value: 'score' },
  { value: 'rollcall' },
  { value: 'share' },
  { value: 'system' },
  { value: 'care', in_use: true },
]

// ── 题型列表编辑器 ──
// 后端 DEFAULT_CONFIG["QUESTION_TYPES"] 的键，仅用于接口不可用时兜底锁定（不是第二份真相）
const BUILTIN_QTYPE_KEYS = ['single', 'multiple', 'true_false', 'short', 'fill', 'essay', 'subjective']
// 存储格式仍是「每行 key:标签」的多行文本（后端契约不变），但界面上不再让人手写格式：
// 点进弹窗按行增删，key 与显示名分开填，保存时再拼回文本。
const parseQTypes = (text: string): { key: string; label: string }[] =>
  text
    .split('\n')
    .map((line) => line.trim())
    .filter(Boolean)
    .map((line) => {
      const i = line.indexOf(':')
      if (i < 0) return { key: line, label: line }
      const k = line.slice(0, i).trim()
      return { key: k, label: line.slice(i + 1).trim() || k }
    })

const QuestionTypeEditor: React.FC<{
  value?: string
  onChange?: (v: string) => void
}> = ({ value, onChange }) => {
  const { t } = useTranslation('system')
  const rows = useMemo(() => parseQTypes(value || ''), [value])
  const [open, setOpen] = useState(false)
  const [draft, setDraft] = useState<{ key: string; label: string }[]>([])
  // 打开弹窗时现拉一次：默认题型清单 + 各题型在题库里的题目数（?counts=1 才带，别白扫）
  const [qmeta, setQmeta] = useState<{ defaults: string[]; counts: Record<string, number> }>(
    { defaults: [], counts: {} })
  // 锁定信息没到齐之前一律按"锁住"渲染：否则弹窗刚开的几百毫秒里默认题型可删，
  // 删完点保存会被后端连整页配置一起拒，报错和手上的动作对不上，很难看懂
  const [qmetaReady, setQmetaReady] = useState(false)

  const startEdit = async () => {
    setDraft(rows.length ? rows : [{ key: '', label: '' }])
    setQmetaReady(false)
    setOpen(true)
    try {
      const { data } = await apiClient.get('/api/config/question-types', { params: { counts: 1 } })
      setQmeta({ defaults: (data?.defaults || []) as string[], counts: (data?.counts || {}) as Record<string, number> })
    } catch (err) {
      // 次要数据：拿不到就按内置的 7 个默认题型兜底锁定，服务端仍会硬拦
      swallowLoadError('题型引用清单（默认题型 / 各题型题目数）', err)
      setQmeta({ defaults: BUILTIN_QTYPE_KEYS, counts: {} })
    } finally {
      setQmetaReady(true)
    }
  }
  const patch = (i: number, part: 'key' | 'label', v: string) => {
    setDraft((prev) => prev.map((r, idx) => (idx === i ? { ...r, [part]: v } : r)))
  }
  /** 锁 = 默认题型，或该 key 在题库里还有题目（含回收站）；判据用行自己的 key，删行不会错位 */
  const lockOf = (key: string) => {
    const k = key.trim()
    if (!k) return null
    if (qmeta.defaults.includes(k)) return 'default' as const
    const n = qmeta.counts[k] ?? 0
    if (n > 0) return 'used' as const
    // 还没拿到锁定信息：先按内置默认题型锁住，避免"可删的一闪"
    return (!qmetaReady && BUILTIN_QTYPE_KEYS.includes(k)) ? 'default' as const : null
  }
  const commit = () => {
    const cleaned = draft
      .map((r) => ({ key: r.key.trim(), label: r.label.trim() }))
      .filter((r) => r.key)
    // 兜一层：被锁的行（默认题型 / 已有题目）若不知怎么少了，按原位置补回来
    const blocked: string[] = []
    rows.forEach((r, i) => {
      if (lockOf(r.key) && !cleaned.some((c) => c.key === r.key)) {
        blocked.push(`${r.label}（${r.key}）`)
        cleaned.splice(Math.min(i, cleaned.length), 0, { ...r })
      }
    })
    if (blocked.length) message.warning(t('qtypeLockedRemoved', { names: blocked.join('、') }))
    const dup = cleaned.map((r) => r.key).filter((k, i, arr) => arr.indexOf(k) !== i)
    if (dup.length) {
      message.warning(t('qtypeDupKey', { keys: Array.from(new Set(dup)).join('、') }))
      return
    }
    onChange?.(cleaned.map((r) => `${r.key}:${r.label || r.key}`).join('\n'))
    setOpen(false)
  }

  return (
    <>
      <Button onClick={() => { void startEdit() }}>{rows.length ? t('qtypeEdit', { n: rows.length }) : t('qtypeAdd')}</Button>
      <div style={{ fontSize: 12, color: 'var(--text-tertiary)', marginTop: 4 }}>
        {rows.length ? rows.map((r) => `${r.label}（${r.key}）`).join('、') : t('qtypeEmpty')}
      </div>
      <Modal
        open={open}
        title={t('qtypeTitle')}
        onCancel={() => setOpen(false)}
        onOk={commit}
        okText={t('saveShort')}
        cancelText={t('cancel')}
        width={600}
      >
        <div style={{ marginTop: 8 }}>
          {draft.map((r, i) => {
            const lock = lockOf(r.key)
            const n = qmeta.counts[r.key] ?? 0
            return (
              <div key={i} style={{ display: 'flex', gap: 8, marginBottom: 8, alignItems: 'flex-start' }}>
                <Input
                  value={r.key}
                  placeholder={t('qtypeKeyPlaceholder')}
                  style={{ width: 180 }}
                  disabled={!!lock}
                  onChange={(e) => patch(i, 'key', e.target.value)}
                />
                <Input
                  value={r.label}
                  placeholder={t('qtypeLabelPlaceholder')}
                  style={{ flex: 1 }}
                  disabled={!!lock}
                  onChange={(e) => patch(i, 'label', e.target.value)}
                />
                {lock ? (
                  <Tag color={lock === 'default' ? 'default' : 'warning'} style={{ marginTop: 4, whiteSpace: 'nowrap' }}>
                    {lock === 'default' ? t('qtypeTagDefault') : t('qtypeTagUsed', { n })}
                  </Tag>
                ) : (
                  <Button
                    type="text"
                    danger
                    icon={<DeleteOutlined />}
                    onClick={() => setDraft((prev) => prev.filter((_, idx) => idx !== i))}
                  />
                )}
              </div>
            )
          })}
          <Button
            type="dashed"
            icon={<PlusOutlined />}
            block
            onClick={() => setDraft((prev) => [...prev, { key: '', label: '' }])}
          >
            {t('qtypeAddRow')}
          </Button>
          <div style={{ fontSize: 12, color: 'var(--text-tertiary)', marginTop: 8 }}>
            {t('qtypeLockHint')}
          </div>
        </div>
      </Modal>
    </>
  )
}

// 后端配置 -> 表单值：列表型保持数组、时长档位转 number[]、题型转多行 key:label，
// 并补齐两个"配置文件里可能没写"的默认值（否则老部署一保存就把它们顺手改掉了）。
// 对已经是表单值的对象再调一次是幂等的。
const toFormValues = (raw: Record<string, unknown>): Record<string, unknown> => {
  const v = { ...raw }
  for (const key of TAG_FIELD_KEYS) {
    if (Array.isArray(v[key])) v[key] = (v[key] as string[]).join(',')
  }
  for (const f of GLOBAL_CONFIG_FIELDS) {
    const storage = storageOf(f)
    if (storage === 'list') {
      v[f.key] = Array.isArray(v[f.key])
        ? (v[f.key] as unknown[]).map((x) => String(x)).filter((x) => x.trim())
        : splitToList(v[f.key])
    } else if (storage === 'csv') {
      v[f.key] = Array.isArray(v[f.key])
        ? (v[f.key] as unknown[]).map((x) => Number(x)).filter((n) => Number.isInteger(n) && n > 0)
        : splitToNumbers(v[f.key])
    } else if (storage === 'kv') {
      v[f.key] = kvToText(v[f.key])
    }
  }
  if (Array.isArray(v['QUESTION_TYPES'])) {
    v['QUESTION_TYPES'] = (v['QUESTION_TYPES'] as { key: string; label: string }[])
      .map((item) => `${item.key}:${item.label}`)
      .join('\n')
  }
  if (!v['enabled_notification_types']) v['enabled_notification_types'] = ['exam', 'system', 'task']
  if (typeof v['auto_pull_enabled'] !== 'boolean') v['auto_pull_enabled'] = true
  return v
}

// 数字/开关的宽容落型：只处理"同一个值、只是形态不对"——历史配置文件里数字常被
// 写成 "8000" 这种字符串，后端本身就按 int(float(v)) 收。只认十进制字面量：
// Number('0x10') 会给出 16（等于悄悄改了管理员写的数），'1,000' 会给出 NaN，
// 这两种都不算容错，原样交给保存前自检去判。
const DECIMAL_RE = /^[+-]?(?:\d+(?:\.\d+)?|\.\d+)(?:[eE][+-]?\d+)?$/
const toNumberValue = (val: unknown): unknown => {
  if (typeof val === 'number' || val === undefined || val === null || val === '') return val
  const s = String(val).trim()
  if (!DECIMAL_RE.test(s)) return val
  const n = Number(s)
  return Number.isFinite(n) ? n : val
}
const toBooleanValue = (val: unknown): unknown => {
  if (typeof val === 'boolean' || val === undefined || val === null || val === '') return val
  const s = String(val).trim().toLowerCase()
  if (s === '1' || s === 'true') return true
  if (s === '0' || s === 'false') return false
  return val
}

// 表单值 -> 后端提交值：按 storage 落型（list 提交数组、csv 提交逗号串），
// tags 逗号串与题型多行文本一并转换。**类型在这里兜底，控件不参与**。
const toApiValues = (raw: Record<string, unknown>): Record<string, unknown> => {
  const v = { ...raw }
  for (const key of TAG_FIELD_KEYS) {
    if (typeof v[key] === 'string') {
      // 分隔符与后端 _STRLIST_KEYS 的容错保持一致（中/英逗号、顿号、分号）；
      // 不按空格拆，避免把「AI 基础」这类含空格的学科名切断
      v[key] = (v[key] as string).split(/[,，、;；]+/).map((item) => item.trim()).filter(Boolean)
    }
  }
  for (const f of GLOBAL_CONFIG_FIELDS) {
    const storage = storageOf(f)
    if (storage === 'list') {
      const arr = Array.isArray(v[f.key]) ? (v[f.key] as unknown[]) : splitToList(v[f.key])
      const seen = new Set<string>()
      v[f.key] = arr
        .map((x) => String(x).trim())
        .filter((x) => {
          if (!x || seen.has(x)) return false
          seen.add(x)
          return true
        })
    } else if (storage === 'csv') {
      const arr = Array.isArray(v[f.key]) ? (v[f.key] as unknown[]) : splitToNumbers(v[f.key])
      const nums = Array.from(new Set(
        arr.map((x) => Number(x)).filter((n) => Number.isInteger(n) && n >= 1 && n <= 30),
      )).sort((a, b) => a - b)
      // 必须回写成字符串：这两个键在后端 _STR_LIMITS 里，提交数组会被 400 拒
      v[f.key] = nums.join(',')
    } else if (storage === 'kv') {
      // kv 提交回对象：后端按 {名称: URL} 字典校验；无名行丢弃
      v[f.key] = kvToObject(v[f.key])
    } else if (f.type === 'number' || f.type === 'float') {
      v[f.key] = toNumberValue(v[f.key])
    } else if (f.type === 'boolean') {
      v[f.key] = toBooleanValue(v[f.key])
    }
  }
  if (typeof v['QUESTION_TYPES'] === 'string') {
    v['QUESTION_TYPES'] = (v['QUESTION_TYPES'] as string)
      .split('\n')
      .map((line) => line.trim())
      .filter(Boolean)
      .map((line) => {
        const [k, ...rest] = line.split(':')
        return { key: k.trim(), label: rest.join(':').trim() || k.trim() }
      })
  }
  return v
}

// 脏值对比用的归一化：数组按逗号串、布尔转 0/1、空值统一成空串
const normVal = (v: unknown): string => {
  if (v === undefined || v === null || v === '') return ''
  if (typeof v === 'boolean') return v ? '1' : '0'
  if (Array.isArray(v)) return v.join(',')
  if (typeof v === 'object') return JSON.stringify(v)
  return String(v)
}

// ── 保存前自检 ──
// 按字段声明的 storage + 后端 meta 的键级约束，断言"提交类型/上限"。
// 全部通过才发请求：换控件最容易犯的错就是提交类型变了（数组→字符串），
// 后端要么 400、要么整键丢弃，界面上都看不出来。这里就地拦下并说明是哪一项。
interface ShapeProblem {
  labelKey: string
  reasonKey: string
  params?: Record<string, unknown>
}

interface ShapeCheckResult {
  problems: ShapeProblem[]
  // 表单收录了、但后端这次没返回的键：前端比后端新（升级后进程还是旧代码）的信号
  notServed: string[]
}

const checkValueShapes = (
  values: Record<string, unknown>,
  meta: ConfigMeta | null,
  servedKeys?: Set<string>,
): ShapeCheckResult => {
  const problems: ShapeProblem[] = []
  const notServed: string[] = []
  for (const f of GLOBAL_CONFIG_FIELDS) {
    const val = values[f.key]
    const storage = storageOf(f)
    // 后端没返回这个键 = 这个后端不认识它（页面比后端新的新键，或已下线的键）。
    // 把它算成"应为数字或开关值"会把整页保存永久拦死，提示语还把管理员指向
    // "我填错了"——必须和真·格式错误分开。
    // 判据用"后端有没有这个键"而不是"值是不是 undefined"：list/csv/kv 项在
    // toApiValues 里总会被造出 [] / '' / {}，只看值会漏判，页脚与这里口径就散了。
    if (servedKeys && servedKeys.size > 0 && !servedKeys.has(f.key)) {
      notServed.push(f.key)
      continue
    }
    if (storage === 'list') {
      if (!Array.isArray(val)) {
        problems.push({ labelKey: f.labelKey, reasonKey: 'shapeExpectList' })
        continue
      }
      if (f.key === 'SUBJECTS' && val.length === 0) {
        problems.push({ labelKey: f.labelKey, reasonKey: 'shapeSubjectEmpty' })
        continue
      }
      const limit = meta?.strlist_keys?.[f.key]
      if (limit && val.length > limit) {
        problems.push({ labelKey: f.labelKey, reasonKey: 'shapeListMax', params: { n: limit } })
      }
      continue
    }
    if (storage === 'csv') {
      if (typeof val !== 'string') {
        problems.push({ labelKey: f.labelKey, reasonKey: 'shapeExpectCsv' })
      } else if (val) {
        const nums = val.split(',').map((x) => Number(x))
        if (nums.some((n) => !Number.isInteger(n) || n < 1 || n > 30)) {
          problems.push({ labelKey: f.labelKey, reasonKey: 'shapeExpectCsv' })
        }
      }
      continue
    }
    if (storage === 'kv') {
      // 注意：checkValueShapes 收到的是 toApiValues 之后的 API 形态——kv 已是 {名称: URL} 对象
      if (!val || typeof val !== 'object' || Array.isArray(val)) {
        problems.push({ labelKey: f.labelKey, reasonKey: 'shapeExpectKv' })
      } else {
        for (const [name, url] of Object.entries(val as Record<string, unknown>)) {
          const u = String(url ?? '').trim()
          if (!String(name).trim() || (u && !/^https?:\/\//.test(u))) {
            problems.push({ labelKey: f.labelKey, reasonKey: 'shapeExpectKv' })
            break
          }
        }
      }
      continue
    }
    if ((f.type === 'number' || f.type === 'float') && typeof val !== 'number') {
      problems.push({ labelKey: f.labelKey, reasonKey: 'shapeExpectNumber' })
    } else if (f.type === 'boolean' && typeof val !== 'boolean') {
      problems.push({ labelKey: f.labelKey, reasonKey: 'shapeExpectNumber' })
    }
  }
  return { problems, notServed }
}

// ═══════════════════════════════════════════════
//  技能管理 Tab 组件（必须定义在组件外部，避免渲染时重复创建）
// ═══════════════════════════════════════════════

// ── 技能场景映射编辑器：场景×技能勾选矩阵 ──
// 面向普通管理员的心智模型：「这个场景要不要用这个技能」，勾选=注入，取消=跳过。
// 存储仍用后端 skill_scene_map 的 exclude 语义（取消勾选归一为排除项，include 高级规则被就地归一）。

// 当前有注入调用点的场景(与后端 apply_skills 调用一致)
const SCENE_SUGGESTIONS = [
  // 与后端 apply_skills/scene= 真实调用点一一对应（tests/test_skill_injection_governance 锁）
  // practice 是 2026-11-28 补的漏；analytics 因无调用点移出（map 里的旧键会以"未接入"行并入主表展示）
  'chat', 'companion', 'assistant', 'portfolio', 'curriculum', 'discussion',
  'exam', 'quiz', 'practice', 'whiteboard', 'wrong-book', 'portrait', 'html-generation',
]

interface SceneRule { include?: string[]; exclude?: string[] }
type SceneMapValue = Record<string, SceneRule>

const SceneMapEditor: React.FC<{
  value?: SceneMapValue
  onChange?: (v: SceneMapValue) => void
}> = ({ value, onChange }) => {
  const { t } = useTranslation('system')
  const [skills, setSkills] = useState<SkillInfo[]>([])

  useEffect(() => {
    fetchSkills().then(d => setSkills(d.skills)).catch(() => { /* 拉取失败不阻塞弹窗 */ })
  }, [])

  // 与统计表格 tScene 同口径（那个定义在 SkillManagePanel 作用域，此处不可达）
  const tScene = (scene: string): string => {
    const key = `scene_${scene}`
    const translated = t(key)
    return translated !== key ? translated : scene
  }

  const map = value ?? {}
  const enabledSkills = skills.filter(s => s.enabled)
  const enabledNames = enabledSkills.map(s => s.name)
  // 与引擎 compose 同口径: 域技能声明了 compatible_with 时, 只在匹配场景注入(矩阵里灰显不可勾)
  const compatibleIn = (s: SkillInfo, scene: string) =>
    !s.compatible_with || s.compatible_with.length === 0 || s.compatible_with.includes(scene)

  // 该场景当前实际注入集合：enabled ∩ (include 若有) − exclude
  const effectiveOf = (scene: string): string[] => {
    const rule = map[scene] ?? {}
    let base = enabledNames
    if (rule.include?.length) base = base.filter(n => rule.include!.includes(n))
    if (rule.exclude?.length) base = base.filter(n => !rule.exclude!.includes(n))
    return base
  }

  // 勾选变化 -> 归一写回为 exclude（include 一并转换掉，保持存储最简）
  const setEffective = (scene: string, next: string[]) => {
    const obj: SceneMapValue = {}
    for (const [k, r] of Object.entries(map)) {
      if (k === scene) continue
      const rr: SceneRule = {}
      if (r.include?.length) rr.include = r.include
      if (r.exclude?.length) rr.exclude = r.exclude
      obj[k] = rr
    }
    // 只把「该场景本可注入但被取消」的记入排除; 不兼容技能本就不注入, 无需记录
    const compat = enabledSkills.filter(s => compatibleIn(s, scene)).map(s => s.name)
    const removed = compat.filter(n => !next.includes(n))
    if (removed.length) obj[scene] = { exclude: removed }
    onChange?.(obj)
  }

  const removeScene = (scene: string) => {
    const obj: SceneMapValue = {}
    for (const [k, r] of Object.entries(map)) if (k !== scene) obj[k] = r
    onChange?.(obj)
  }

  // 未接入场景（映射里有键但无注入调用点）并入主表当普通行：注入列显示"—"、
  // 模式列标"未接入"、行尾可删；不再单独放底部警示区（2026-11-28 用户建议）
  const orphanScenes = Object.keys(map).filter(s => !SCENE_SUGGESTIONS.includes(s))
  const rows = [
    ...SCENE_SUGGESTIONS.map(scene => {
      const compat = enabledSkills.filter(s => compatibleIn(s, scene))
      const eff = effectiveOf(scene).filter(n => compat.some(s => s.name === n))
      return {
        scene,
        orphan: false,
        eff,
        compatCount: compat.length,
        custom: Boolean(map[scene]?.include?.length || map[scene]?.exclude?.length),
      }
    }),
    ...orphanScenes.map(scene => ({
      scene, orphan: true, eff: [] as string[], compatCount: 0, custom: false,
    })),
  ]

  return (
    <div>
      <Table
        size="small" rowKey="scene" pagination={false} dataSource={rows}
        columns={[
          {
            title: t('skillStatsScene'), dataIndex: 'scene', width: 260,
            render: (s: string, r) => (
              <span>
                <Text strong>{tScene(s)}</Text> <Text type="secondary" style={{ fontSize: 12 }}>{s}</Text>
                {r.orphan && (
                  <div>
                    {/* 未接入原因直接写在行内（悬浮"未接入"标签另有完整说明）；
                        有专属解释用专属键，否则用通用键，免得管理员疑惑 */}
                    <Text type="secondary" style={{ fontSize: 12 }}>
                      {t(`sceneNotWiredHint_${s}`, { defaultValue: t('sceneNotWiredHintDefault') })}
                    </Text>
                  </div>
                )}
              </span>
            ),
          },
          { title: t('sceneMapColInject'), key: 'count', width: 110, render: (_: unknown, r) => (r.orphan ? <Text type="secondary">—</Text> : `${r.eff.length} / ${r.compatCount}`) },
          { title: t('sceneMapColMode'), key: 'mode', width: 130, render: (_: unknown, r) => (
            r.orphan
              ? <Tooltip title={t('sceneMapNotWiredTip')}><Tag color="orange">{t('sceneMapNotWired')}</Tag></Tooltip>
              : r.custom ? <Tag color="blue">{t('sceneMapCustom')}</Tag> : <Tag>{t('sceneMapFollow')}</Tag>
          ) },
          { title: '', key: 'ops', width: 70, render: (_: unknown, r) => (
            r.orphan ? <Button type="link" size="small" danger onClick={() => removeScene(r.scene)}>{t('sceneMapDelete')}</Button> : null
          ) },
        ]}
        expandable={{
          rowExpandable: (r) => !r.orphan,
          expandedRowRender: (r) => (
            <div>
              {(['core', 'domain'] as const).map(tp => {
                const list = enabledSkills.filter(s => s.type === tp)
                if (!list.length) return null
                return (
                  <div key={tp} style={{ marginBottom: 8 }}>
                    <Text type="secondary" style={{ fontSize: 12 }}>{tp === 'core' ? t('skillCoreType') : t('skillDomainType')}</Text>
                    <Checkbox.Group
                      value={r.eff}
                      onChange={v => setEffective(r.scene, v as string[])}
                      style={{ display: 'grid', gridTemplateColumns: 'repeat(4, minmax(150px, 1fr))', rowGap: 4, marginTop: 4 }}
                    >
                      {list.map(s => (
                        <Tooltip key={s.name} title={compatibleIn(s, r.scene) ? s.description : t('sceneMapIncompatible')}>
                          <Checkbox value={s.name} disabled={!compatibleIn(s, r.scene)}>{s.display_name}</Checkbox>
                        </Tooltip>
                      ))}
                    </Checkbox.Group>
                  </div>
                )
              })}
              {!r.eff.includes('safety-guard') && (
                <Alert type="warning" showIcon title={t('sceneMapSafetyWarn')} style={{ marginTop: 4 }} />
              )}
              <Button size="small" disabled={!r.custom} onClick={() => removeScene(r.scene)} style={{ marginTop: 8 }}>
                {t('sceneMapReset')}
              </Button>
            </div>
          ),
        }}
      />
    </div>
  )
}

const TYPE_COLORS: Record<string, string> = {
  core: 'blue',
  domain: 'green',
  adapter: 'purple',
}

const SkillManagePanel: React.FC = () => {
  const { t } = useTranslation('system')

  // 通过 i18n 翻译技能标签，键名格式: tag_xxx
  // 未找到时返回原始 tag（不会显示 "tag_xxx"）
  const tTag = (tag: string): string => {
    const key = `tag_${tag}`
    const translated = t(key)
    return translated !== key ? translated : tag
  }

  // 场景名同上：优先取 scene_xxx 译文，无译文时回退原始 key。
  // 不用 SCENE_SUGGESTIONS 判断——那份清单只列「当前有注入调用点的场景」，
  // 而使用统计里还会出现已下线场景的历史流水（如 daily-discovery）。
  const tScene = (scene: string): string => {
    const key = `scene_${scene}`
    const translated = t(key)
    return translated !== key ? translated : scene
  }

  const [skills, setSkills] = useState<SkillInfo[]>([])
  const [loading, setLoading] = useState(true)
  const [saving, setSaving] = useState(false)
  const [selectedSkill, setSelectedSkill] = useState<SkillDetail | null>(null)
  const [detailVisible, setDetailVisible] = useState(false)
  const [searchText, setSearchText] = useState('')
  const [typeFilter, setTypeFilter] = useState<string>('all')
  const [errorMsg, setErrorMsg] = useState<string | null>(null)
  const [page, setPage] = useState(1)
  const [pageSize, setPageSize] = useState(10)
  const [editing, setEditing] = useState(false)
  const [editContent, setEditContent] = useState('')
  const [savingContent, setSavingContent] = useState(false)
  const [stats, setStats] = useState<SkillStatsResponse | null>(null)
  const [statsVisible, setStatsVisible] = useState(false)
  const [statsLoading, setStatsLoading] = useState(false)
  const [mapVisible, setMapVisible] = useState(false)
  const [mapValue, setMapValue] = useState<SceneMapValue>({})
  const [mapLoading, setMapLoading] = useState(false)
  const [mapSaving, setMapSaving] = useState(false)

  const loadSkills = useCallback(async () => {
    setLoading(true)
    setErrorMsg(null)
    try {
      const data = await fetchSkills()
      setSkills(data.skills)
      if (data.errors && data.errors.length > 0) {
        setErrorMsg(data.errors.join('; '))
      }
    } catch (e: any) {
      message.error(t('loadFailed') + ': ' + (e?.response?.data?.detail || e.message))
    }
    setLoading(false)
  }, [t])

  useEffect(() => {
    loadSkills()
  }, [loadSkills])

  // 打开使用统计弹窗（失败静默，不影响技能管理主功能）
  const openStats = async () => {
    setStatsVisible(true)
    setStatsLoading(true)
    try {
      setStats(await fetchSkillStats())
    } catch {
      /* ignore */
    }
    setStatsLoading(false)
  }

  // 场景映射编辑：打开时从系统配置拉取，保存走 PUT /api/config（后端有结构校验）
  const openSceneMap = async () => {
    setMapVisible(true)
    setMapLoading(true)
    try {
      const { data } = await apiClient.get('/api/config')
      setMapValue((data?.skill_scene_map as SceneMapValue) ?? {})
    } catch (e: any) {
      message.error(t('loadFailed') + ': ' + (e?.response?.data?.detail || e.message))
    }
    setMapLoading(false)
  }

  const saveSceneMap = async () => {
    setMapSaving(true)
    try {
      await apiClient.put('/api/config', { config: { skill_scene_map: mapValue } })
      message.success(t('configSavedMsg'))
      setMapVisible(false)
    } catch (e: any) {
      message.error(t('saveFailed') + ': ' + (e?.response?.data?.detail || e.message))
    }
    setMapSaving(false)
  }

  // 切换单个技能启用状态
  const toggleSkill = async (name: string, currentEnabled: boolean) => {
    setSaving(true)
    try {
      const newList = currentEnabled
        ? skills.filter(s => s.name !== name).map(s => s.name)
        : [...skills.filter(s => s.enabled).map(s => s.name), name]
      await updateEnabledSkills(newList)
      message.success(t('skillToggled'))
      loadSkills()
    } catch (e: any) {
      message.error(t('saveFailed') + ': ' + (e?.response?.data?.detail || e.message))
    }
    setSaving(false)
  }

  // 查看技能详情
  const showDetail = async (name: string) => {
    try {
      const detail = await fetchSkillDetail(name)
      setSelectedSkill(detail)
      setDetailVisible(true)
    } catch (e: any) {
      message.error(t('loadFailed') + ': ' + (e?.response?.data?.detail || e.message))
    }
  }

  // 重新加载
  const handleReload = async () => {
    setLoading(true)
    try {
      const result = await reloadSkills()
      message.success(result.message)
      loadSkills()
    } catch (e: any) {
      message.error(t('reloadFailed') + ': ' + (e?.response?.data?.detail || e.message))
    }
  }

  // 全选/取消全选
  // 归档技能永不参与启停：全选态与提交名单都以"非归档"为基数
  const activeSkills = skills.filter(s => s.status !== 'archived')
  const allEnabled = activeSkills.length > 0 && activeSkills.every(s => s.enabled)
  const handleToggleAll = async () => {
    setSaving(true)
    try {
      const newList = allEnabled ? [] : filtered.filter(x => x.status !== 'archived').map(s => s.name)
      await updateEnabledSkills(newList)
      message.success(allEnabled ? t('skillAllDisabled') : t('skillAllEnabled'))
      loadSkills()
    } catch (e: any) {
      message.error(t('saveFailed') + ': ' + (e?.response?.data?.detail || e.message))
    }
    setSaving(false)
  }

  // 分页重置（搜索/筛选时回到第一页）
  const handleSearchChange = (val: string) => {
    setSearchText(val)
    setPage(1)
  }
  const handleTypeChange = (val: string) => {
    setTypeFilter(val)
    setPage(1)
  }

  // 筛选
  const filtered = skills.filter(s => {
    if (typeFilter === 'archived') {
      if (s.status !== 'archived') return false
    } else if (typeFilter !== 'all') {
      if (s.type !== typeFilter || s.status === 'archived') return false
    }
    if (searchText) {
      const q = searchText.toLowerCase()
      return s.name.toLowerCase().includes(q) ||
        s.display_name.toLowerCase().includes(q) ||
        s.description.toLowerCase().includes(q) ||
        s.tags.some(t => t.toLowerCase().includes(q))
    }
    return true
  })

  // 计数口径与筛选一致：归档技能不计入 core/domain/adapter 总数
  const typeCount = skills.reduce((acc, s) => {
    if (s.status !== 'archived') acc[s.type] = (acc[s.type] || 0) + 1
    return acc
  }, {} as Record<string, number>)

  // 统计弹窗用: 技能内部名 → 显示名（与主列表同源数据，无需另建 i18n 键）
  const skillDisplayName: Record<string, string> = {}
  skills.forEach((s) => { skillDisplayName[s.name] = s.display_name })

  return (
    <div>
      {/* 工具栏 */}
      <div style={{ marginBottom: 16, display: 'flex', alignItems: 'center', gap: 12, flexWrap: 'wrap' }}>
        <Input.Search
          placeholder={t('skillSearch')}
          value={searchText}
          onChange={e => handleSearchChange(e.target.value)}
          style={{ width: 260 }}
          allowClear
        />
        <Select
          value={typeFilter}
          onChange={handleTypeChange}
          style={{ width: 150 }}
          options={[
            { value: 'all', label: t('skillAllTypes') + ` (${skills.length})` },
            { value: 'core', label: `${t('skillCoreType')} (${typeCount.core || 0})` },
            { value: 'domain', label: `${t('skillDomainType')} (${typeCount.domain || 0})` },
            { value: 'adapter', label: `${t('skillAdapterType')} (${typeCount.adapter || 0})` },
            ...(skills.some(s => s.status === 'archived')
              ? [{ value: 'archived', label: `${t('skillArchivedFilter')} (${skills.filter(s => s.status === 'archived').length})` }]
              : []),
          ]}
        />
        <Button icon={<ReloadOutlined />} onClick={handleReload} loading={loading}>
          {t('reload')}
        </Button>
        <Button icon={<BarChartOutlined />} onClick={openStats}>
          {t('skillStats')}
        </Button>
        <Button icon={<SettingOutlined />} onClick={openSceneMap}>
          {t('sceneMapBtn')}
        </Button>
        <Divider type="vertical" />
        <Space>
          <Text type="secondary">{t('skillToggleAll')}</Text>
          <Switch
            checked={allEnabled}
            onChange={handleToggleAll}
            loading={saving}
          />
        </Space>
        {errorMsg && (
          <Alert type="warning" showIcon title={errorMsg} style={{ margin: 0, flex: 1 }} />
        )}
      </div>

      {/* 一项都没启用时明确说清楚：不是坏了，是全部退回基座默认风格 */}
      {!loading && skills.length > 0 && skills.every(s => !s.enabled) && (
        <Alert
          type="warning"
          showIcon
          style={{ marginBottom: 12 }}
          message={t('skillNoneEnabledTitle')}
          description={t('skillNoneEnabledDesc')}
        />
      )}

      {/* 技能列表 */}
      <Spin spinning={loading}>
        <Table
          dataSource={filtered.slice((page - 1) * pageSize, page * pageSize)}
          rowKey="name"
          pagination={{
            current: page,
            pageSize: pageSize,
            total: filtered.length,
            onChange: (p, ps) => { setPage(p); setPageSize(ps) },
            showSizeChanger: true,
            pageSizeOptions: ['10', '20', '50'],
            showTotal: (total) => t('skillTotal', { count: total }),
          }}
          size="small"
          columns={[
            {
              title: t('skillName'),
              dataIndex: 'display_name',
              key: 'name',
              width: 180,
              render: (_: string, record: SkillInfo) => (
                <Space>
                  <Tag color={TYPE_COLORS[record.type] || 'default'} style={{ fontSize: 11 }}>
                    {record.type}
                  </Tag>
                  <Text strong>{record.display_name}</Text>
                  <Text type="secondary" style={{ fontSize: 12 }}>v{record.version}</Text>
                  {record.recommended && (
                    <Tooltip title={t('skillRecommendedTip')}>
                      <Tag color={record.enabled ? 'green' : 'orange'} style={{ fontSize: 11, marginInlineEnd: 0 }}>
                        {t('skillRecommendedTag')}
                      </Tag>
                    </Tooltip>
                  )}
                  {record.status === 'reserved' && (
                    <Tooltip title={t('skillReservedTip')}>
                      <Tag style={{ fontSize: 11, marginInlineEnd: 0 }}>{t('skillReservedTag')}</Tag>
                    </Tooltip>
                  )}
                  {record.status === 'archived' && (
                    <Tooltip title={t('skillArchivedTip')}>
                      <Tag color="default" style={{ fontSize: 11, marginInlineEnd: 0 }}>{t('skillArchivedTag')}</Tag>
                    </Tooltip>
                  )}
                </Space>
              ),
            },
            {
              title: t('skillDescription'),
              dataIndex: 'description',
              key: 'desc',
              ellipsis: true,
            },
            {
              title: t('skillTags'),
              dataIndex: 'tags',
              key: 'tags',
              width: 180,
              render: (tags: string[]) => (
                <Space size={4} wrap>
                  {tags.slice(0, 3).map(t => <Tag key={t} style={{ fontSize: 11 }}>{tTag(t)}</Tag>)}
                </Space>
              ),
            },
            {
              title: t('skillStatus'),
              dataIndex: 'enabled',
              key: 'enabled',
              width: 100,
              render: (enabled: boolean, record: SkillInfo) => (
                record.status === 'archived'
                  ? <Tooltip title={t('skillArchivedTip')}><Tag color="default">{t('skillArchivedTag')}</Tag></Tooltip>
                  : enabled
                    ? <Tag color="success" icon={<CheckCircleOutlined />}>{t('skillEnabled')}</Tag>
                    : <Tag color="default" icon={<CloseCircleOutlined />}>{t('skillDisabled')}</Tag>
              ),
            },
            {
              title: t('skillAction'),
              key: 'action',
              width: 160,
              render: (_: any, record: SkillInfo) => (
                <Space>
                  <Switch
                    checked={record.enabled && record.status !== 'archived'}
                    disabled={record.status === 'archived'}
                    onChange={() => toggleSkill(record.name, record.enabled)}
                    loading={saving}
                    size="small"
                  />
                  <Button type="link" size="small" onClick={() => showDetail(record.name)}>
                    <EditOutlined /> {t('skillViewEdit')}
                  </Button>
                </Space>
              ),
            },
          ]}
        />
      </Spin>

      {/* 技能详情弹窗 */}
      <Modal
        title={selectedSkill ? `${selectedSkill.display_name} v${selectedSkill.version}` : ''}
        open={detailVisible}
        onCancel={() => setDetailVisible(false)}
        footer={null}
        width={800}
      >
        {selectedSkill && (
          <div>
            <Descriptions column={2} size="small" bordered style={{ marginBottom: 16 }}>
              <Descriptions.Item label={t('skillName')} span={2}>
                <Tag color={TYPE_COLORS[selectedSkill.type]}>{selectedSkill.type}</Tag>
                {selectedSkill.display_name}
              </Descriptions.Item>
              <Descriptions.Item label={t('version')}>{selectedSkill.version}</Descriptions.Item>
              <Descriptions.Item label={t('skillStatus')}>
                {selectedSkill.enabled
                  ? <Tag color="success">{t('skillEnabled')}</Tag>
                  : <Tag color="default">{t('skillDisabled')}</Tag>}
              </Descriptions.Item>
              <Descriptions.Item label={t('skillDescription')} span={2}>
                {selectedSkill.description}
              </Descriptions.Item>
              <Descriptions.Item label={t('skillTags')} span={2}>
                {selectedSkill.tags.map(t => <Tag key={t}>{tTag(t)}</Tag>)}
              </Descriptions.Item>
              <Descriptions.Item label={t('compatibleWith')} span={2}>
                {selectedSkill.compatible_with.length > 0
                  ? selectedSkill.compatible_with.join(', ')
                  : t('all')}
              </Descriptions.Item>
              <Descriptions.Item label={t('priority')}>{selectedSkill.priority}</Descriptions.Item>
              <Descriptions.Item label={t('requires')}>
                {selectedSkill.requires.length > 0 ? selectedSkill.requires.join(', ') : '-'}
              </Descriptions.Item>
            </Descriptions>

            {/* 编辑/查看模式切换 */}
            <Space style={{ marginBottom: 12 }}>
              {editing ? (
                <>
                  <Button type="primary" icon={<SaveOutlined />} loading={savingContent}
                    onClick={async () => {
                      if (!selectedSkill) return
                      setSavingContent(true)
                      try {
                        const result = await updateSkillContent(selectedSkill.name, editContent)
                        if (result.parse_error) {
                          message.warning(t('skillSavedWithError') + ': ' + result.parse_error)
                        } else {
                          message.success(result.message)
                        }
                        setEditing(false)
                        showDetail(selectedSkill.name)
                      } catch (e: any) {
                        message.error(t('saveFailed') + ': ' + (e?.response?.data?.detail || e.message))
                      }
                      setSavingContent(false)
                    }}
                  >
                    {t('save')}
                  </Button>
                  <Button onClick={() => { setEditing(false); setEditContent('') }}>
                    {t('cancel')}
                  </Button>
                </>
              ) : (
                <Button icon={<EditOutlined />} onClick={() => {
                  setEditContent(selectedSkill?.raw_content || '')
                  setEditing(true)
                }}>
                  {t('edit')}
                </Button>
              )}
            </Space>

            {/* 原始文档内容 */}
            {selectedSkill.parse_error && (
              <Alert type="warning" showIcon title={t('skillParseError')} description={selectedSkill.parse_error} style={{ marginBottom: 16 }} />
            )}
            {selectedSkill.raw_content && (
              editing ? (
                <Input.TextArea
                  value={editContent}
                  onChange={e => setEditContent(e.target.value)}
                  rows={20}
                  style={{ fontFamily: 'monospace', fontSize: 13 }}
                />
              ) : (
                <>
                  <Text strong>{t('skillRawContent')}</Text>
                  <pre style={{
                    marginTop: 8,
                    padding: 12,
                    background: 'var(--bg-layout)',
                    borderRadius: 6,
                    fontSize: 13,
                    maxHeight: 400,
                    overflow: 'auto',
                    whiteSpace: 'pre-wrap',
                    wordBreak: 'break-all',
                    border: '1px solid var(--border-color-secondary)',
                  }}>
                    {selectedSkill.raw_content}
                  </pre>
                </>
              )
            )}
          </div>
        )}
      </Modal>
      {/* 使用统计弹窗 */}
      <Modal
        title={t('skillStatsTitle', { days: stats?.days ?? 30 })}
        open={statsVisible}
        onCancel={() => setStatsVisible(false)}
        footer={null}
        width={720}
      >
        {statsLoading ? (
          <Spin style={{ display: 'block', margin: '24px auto' }} />
        ) : !stats || stats.total_injections === 0 ? (
          <Alert type="info" showIcon title={t('skillStatsEmpty')} />
        ) : (
          <>
            <Descriptions size="small" column={2} style={{ marginBottom: 16 }}>
              <Descriptions.Item label={t('skillStatsInjections')}>{stats.total_injections}</Descriptions.Item>
              <Descriptions.Item label={t('skillStatsChars')}>{stats.total_chars}</Descriptions.Item>
            </Descriptions>
            <Table
              size="small" rowKey="scene" pagination={false} style={{ marginBottom: 16 }}
              dataSource={Object.entries(stats.by_scene).map(([scene, v]) => ({ scene, ...v }))}
              columns={[
                { title: t('skillStatsScene'), dataIndex: 'scene', render: (s: string) => tScene(s) },
                { title: t('skillStatsCount'), dataIndex: 'count' },
                { title: t('skillStatsCharsCol'), dataIndex: 'chars' },
                { title: t('skillStatsLastUsed'), dataIndex: 'last_used' },
              ]}
            />
            <Table
              size="small" rowKey="skill" pagination={{ pageSize: 10, size: 'small' }}
              dataSource={Object.entries(stats.by_skill).map(([skill, v]) => ({ skill, ...v }))}
              columns={[
                { title: t('skillStatsSkill'), dataIndex: 'skill', render: (name: string) => skillDisplayName[name] || name },
                { title: t('skillStatsCount'), dataIndex: 'count' },
                { title: t('skillStatsScenesCol'), dataIndex: 'scenes', render: (ss: string[]) => ss.map((s) => <Tag key={s}>{tScene(s)}</Tag>) },
              ]}
            />
          </>
        )}
      </Modal>

      {/* 场景映射编辑弹窗 */}
      <Modal
        title={t('sceneMapTitle')}
        open={mapVisible}
        onCancel={() => setMapVisible(false)}
        onOk={saveSceneMap}
        okText={t('save')}
        confirmLoading={mapSaving}
        width={860}
      >
        {mapLoading ? (
          <Spin style={{ display: 'block', margin: '24px auto' }} />
        ) : (
          <>
            <Alert type="info" showIcon title={t('sceneMapDesc')} style={{ marginBottom: 12 }} />
            <SceneMapEditor value={mapValue} onChange={setMapValue} />
          </>
        )}
      </Modal>
    </div>
  )
}

// ═══════════════════════════════════════════════
//  升级管理 Tab 组件（必须定义在组件外部，避免渲染时重复创建）
// ═══════════════════════════════════════════════

const UpgradePanel: React.FC = () => {
  const { t } = useTranslation('system')
  const [verInfo, setVerInfo] = useState<VersionInfo | null>(null)
  // 更新日志条数会随版本越攒越多，默认只露前几条，避免把升级页撑成长页
  const [changelogAll, setChangelogAll] = useState(false)
  const [verLoading, setVerLoading] = useState(true) // 初始为 true，首次挂载即加载
  const [upgrading, setUpgrading] = useState(false)
  const [backingUp, setBackingUp] = useState(false)
  const [upgradeProg, setUpgradeProg] = useState<UpgradeProgress | null>(null)
  const [histList, setHistList] = useState<any[]>([])
  const [histTotal, setHistTotal] = useState(0)
  const [histPage, setHistPage] = useState(1)
  const [histPageSize, setHistPageSize] = useState(10)
  const [histSel, setHistSel] = useState<string[]>([])   // 升级历史多选
  const [histBatchDeleting, setHistBatchDeleting] = useState(false)
  const pollRef = useRef<number | undefined>(undefined)
  const [restarting, setRestarting] = useState(false)  // 服务重启中标记
  const [acking, setAcking] = useState('')             // 正在确认迁移的记录 task_id

  const loadVersion = useCallback(async () => {
    setVerLoading(true)
    try {
      const info = await checkVersion()
      setVerInfo(info)
    } catch (e: any) {
      message.error(t('versionCheckFailed') + ': ' + (e?.response?.data?.detail || e.message))
    }
    setVerLoading(false)
  }, [t])

  const loadHistory = useCallback(async (page = 1, pageSize = 10) => {
    try {
      const res = await getHistory(page, pageSize)
      setHistList(res.history || [])
      setHistTotal(res.total)
      setHistPage(res.page)
      setHistSel([])   // 换页/换页大小后清掉选择，避免"看不见的行被删"
    } catch { /* ignore */ }
  }, [])

  const handleUpgrade = () => {
    const isPrefetched = verInfo?.prefetched
    modalApi.confirm({
      title: t('confirmUpgrade'),
      icon: <WarningOutlined />,
      content: (
        <div>
          {isPrefetched && (
            <Alert type="success" showIcon icon={<DownloadOutlined />}
              title={t('upgradeCodeCached')}
              description={t('upgradeCodeCachedDesc')}
              style={{ marginBottom: 12 }}
            />
          )}
          <p>{t('upgradeStepsTitle')}</p>
          <ol>
            <li>{isPrefetched ? t('upgradeStep1Cached') : t('upgradeStep1Download')}</li>
            <li>{t('upgradeStep2')}</li>
            <li>{t('upgradeStep3')}</li>
            <li>{t('upgradeStep4')}</li>
          </ol>
          <p>{t('upgradeAutoRecover')}</p>
        </div>
      ),
      okText: t('confirmUpgradeOk'),
      cancelText: t('cancel'),
      onOk: async () => {
        try {
          await startUpgrade()
          setUpgrading(true)
          setRestarting(false)
          pollRef.current = setInterval(async () => {
            try {
              const st = await getUpgradeStatus()
              // 服务恢复后重置重启标记（使用函数式更新避免闭包陷阱）
              setRestarting(false)
              setUpgradeProg(st)
              if (!st.running) {
                clearInterval(pollRef.current)
                setUpgrading(false)
                if (st.error) {
                  message.error(t('upgradeFailed') + ': ' + st.error)
                } else {
                  message.success(t('upgradeSuccess'))
                }
                loadHistory()
              }
            } catch {
              // 服务重启中，HTTP 请求会暂时失败
              // 首次进入断连状态时提示用户
              setRestarting(true)
            }
          }, 2000)
        } catch (e: any) {
          message.error(t('upgradeStartFailed') + ': ' + (e?.response?.data?.detail || e.message))
        }
      },
    })
  }

  const handleRollback = () => {
    modalApi.confirm({
      title: t('confirmRollback'),
      icon: <ExclamationCircleOutlined />,
      content: (
        <div>
          <div style={{ background: '#fff2f0', border: '1px solid #ffccc7', borderRadius: 6, padding: '12px 16px', marginBottom: 12 }}>
            <Text strong style={{ color: '#cf1322' }}>{t('rollbackStepsTitle')}</Text>
            <ol style={{ margin: '8px 0 0 0', paddingLeft: 20, color: '#555' }}>
              <li>{t('rollbackStep1')}</li>
              <li>{t('rollbackStep2')}</li>
            </ol>
          </div>
          <div style={{ background: '#fffbe6', border: '1px solid #ffe58f', borderRadius: 6, padding: '12px 16px' }}>
            <Text strong style={{ color: '#d48806' }}>{t('rollbackNoteTitle')}</Text>
            <ul style={{ margin: '8px 0 0 0', paddingLeft: 20, color: '#555' }}>
              <li><Trans ns="system" i18nKey="rollbackNote1">回滚仅恢复代码文件，<strong>数据库和用户数据不受影响</strong></Trans></li>
              <li>{t('rollbackNote2')}</li>
              <li>{t('rollbackNote3')}</li>
            </ul>
          </div>
        </div>
      ),
      okText: t('confirmRollbackOk'),
      okType: 'danger',
      cancelText: t('cancel'),
      onOk: async () => {
        try {
          await apiRollback()
          message.success(t('rollbackSuccess'))
          loadHistory()
          loadVersion()
        } catch (e: any) {
          message.error(t('rollbackFailed') + ': ' + (e?.response?.data?.detail || e.message))
        }
      },
    })
  }

  const handleBackup = () => {
    modalApi.confirm({
      title: t('confirmBackup'),
      icon: <ExclamationCircleOutlined />,
      content: t('backupContent'),
      okText: t('backupOk'),
      cancelText: t('cancel'),
      onOk: async () => {
        setBackingUp(true)
        try {
          const res = await createBackup()
          message.success(t('backupSuccess', { version: res.version }))
          loadHistory()
        } catch (e: any) {
          message.error(t('backupFailed') + ': ' + (e?.response?.data?.detail || e.message))
        }
        setBackingUp(false)
      },
    })
  }

  useEffect(() => {
    const init = async () => {
      try {
        const info = await checkVersion()
        setVerInfo(info)
      } catch (e: any) {
        message.error(t('versionCheckFailed') + ': ' + (e?.response?.data?.detail || e.message))
      }
      try {
        const res = await getHistory()
        setHistList(res.history || [])
        setHistTotal(res.total)
        setHistPage(res.page)
      } catch { /* ignore */ }
      setVerLoading(false)
    }
    init()
    return () => {
      if (pollRef.current) clearInterval(pollRef.current)
    }
  }, [t])

  const handleDeleteHistory = (task_id: string) => {
    modalApi.confirm({
      title: t('confirmDeleteHistory'),
      icon: <ExclamationCircleOutlined />,
      content: t('confirmDeleteHistoryContent'),
      okText: t('confirmUpgradeOk'),
      okType: 'danger',
      cancelText: t('cancel'),
      onOk: async () => {
        try {
          await deleteHistory(task_id)
          message.success(t('upgradeDeleteSuccess'))
          loadHistory(histPage, histPageSize)
        } catch (e: any) {
          message.error(t('upgradeDeleteFailed') + ': ' + (e?.response?.data?.detail || e.message))
        }
      },
    })
  }

  const handleDeleteHistoryBatch = () => {
    const ids = [...histSel]
    if (!ids.length) return
    modalApi.confirm({
      title: t('confirmDeleteHistoryBatch'),
      icon: <ExclamationCircleOutlined />,
      content: t('confirmDeleteHistoryBatchContent', { count: ids.length }),
      okText: t('confirmUpgradeOk'),
      okType: 'danger',
      cancelText: t('cancel'),
      onOk: async () => {
        setHistBatchDeleting(true)
        try {
          const r = await deleteHistoryBatch(ids)
          const parts = [t('histBatchRemoved', { count: r.removed })]
          if (r.skipped_in_progress) parts.push(t('histBatchSkipped', { count: r.skipped_in_progress }))
          if (r.missing) parts.push(t('histBatchMissing', { count: r.missing }))
          message.success(parts.join(' · '))
          setHistSel([])
          loadHistory(histPage, histPageSize)
        } catch (e: any) {
          message.error(t('upgradeDeleteFailed') + ': ' + (e?.response?.data?.detail || e.message))
        } finally {
          setHistBatchDeleting(false)
        }
      },
    })
  }

  const handleAckMigrations = async (task_id: string) => {
    setAcking(task_id)
    try {
      await ackMigrations(task_id)
      message.success(t('ackMigrationsSuccess'))
      loadHistory(histPage, histPageSize)
    } catch (e: any) {
      message.error(t('ackMigrationsFailed') + ': ' + (e?.response?.data?.detail || e.message))
    } finally {
      setAcking('')
    }
  }

  // 对账收口成成功、但数据库迁移没确认跑完的记录：确认之前一直挂在页面上
  const pendingMigrationChecks = histList.filter(
    (r: any) => r?.migrations_unverified && !r?.migrations_ack,
  )

  // ── 引导型部署（桌面版 / 源码包部署）：没有可用的 git 历史，只能「检测 + 引导下载」──
  // deploy_mode 缺省时回退到旧的 desktop_mode，保证与旧后端兼容
  const promptOnly = verInfo ? (verInfo.deploy_mode ? verInfo.deploy_mode !== 'git' : verInfo.desktop_mode) : false
  if (verInfo && promptOnly) {
    const isDesktop = verInfo.deploy_mode ? verInfo.deploy_mode === 'desktop' : true
    const dl = verInfo.download_url || 'https://github.com/youufis/SmartKBS/releases/latest'
    const w = window as any
    const openDownload = () => {
      if (w.smartkbs?.openExternal) w.smartkbs.openExternal(dl)
      else window.open(dl, '_blank', 'noopener,noreferrer')
    }
    return (
      <Spin spinning={verLoading}>
        <Alert
          type="info"
          showIcon
          icon={isDesktop ? <DesktopOutlined /> : <DownloadOutlined />}
          title={isDesktop ? t('desktopUpdateTitle') : t('sourceUpdateTitle')}
          description={isDesktop ? t('desktopUpdateDesc') : t('sourceUpdateDesc')}
          style={{ marginBottom: 16 }}
        />
        <Card style={{ marginBottom: 16 }}>
          <Descriptions column={1} bordered size="small">
            <Descriptions.Item label={t('currentVersion')}>
              <Tag color="blue">{verInfo.current_version}</Tag>
              {verInfo.desktop_build && <Text type="secondary" style={{ marginLeft: 8 }}>{t('buildLabel')} {verInfo.desktop_build}</Text>}
            </Descriptions.Item>
            <Descriptions.Item label={t('latestVersionLabel')}>
              <Tag color={verInfo.has_update ? 'green' : 'default'}>{verInfo.latest_version}</Tag>
              {verInfo.latest_desktop_build && <Text type="secondary" style={{ marginLeft: 8 }}>{t('buildLabel')} {verInfo.latest_desktop_build}</Text>}
            </Descriptions.Item>
            <Descriptions.Item label={t('status')}>
              {verInfo.has_update
                ? <Tag color="green">📥 {isDesktop ? t('desktopNewBuild') : t('sourceNewBuild')}</Tag>
                : verInfo.remote_fetched === false
                  ? <Tag color="orange">⚠️ {t('updateUnverifiedOffline')}</Tag>
                  : verInfo.mirror_source
                    ? <Tag color="orange">⚠️ {t('updateUnverifiedMirror')}</Tag>
                    : <Tag>{t('upToDate')}</Tag>}
            </Descriptions.Item>
            {verInfo.release_date && (
              <Descriptions.Item label={t('releaseDate')}>{verInfo.release_date}</Descriptions.Item>
            )}
          </Descriptions>
          {verInfo.changelog && verInfo.changelog.length > 0 && (
            <>
              <Divider />
              <Title level={5}>{t('changelogTitle')}</Title>
              <div style={{ maxHeight: changelogAll ? 360 : 'none', overflowY: changelogAll ? 'auto' : 'hidden', paddingRight: 6 }}>
                <Timeline
                  items={(changelogAll ? verInfo.changelog : verInfo.changelog.slice(0, 6)).map((c: string) => ({ content: c }))}
                />
              </div>
              {verInfo.changelog.length > 6 && (
                <Button type="link" size="small" style={{ padding: 0 }} onClick={() => setChangelogAll((v) => !v)}>
                  {changelogAll ? t('changelogCollapse') : t('changelogShowMore', { count: verInfo.changelog.length })}
                </Button>
              )}
            </>
          )}
          <Divider />
          <Space wrap>
            <Button icon={<SearchOutlined />} onClick={loadVersion}>{t('checkUpdate')}</Button>
            <Button type="primary" icon={<DownloadOutlined />} onClick={openDownload}>
              {isDesktop ? t('desktopDownloadBtn') : t('sourceDownloadBtn')}
            </Button>
            {!isDesktop && verInfo.git_init_available && (
              <Button icon={<SyncOutlined />} ghost loading={upgrading} disabled={upgrading} onClick={handleUpgrade}>
                {t('gitConvertBtn')}
              </Button>
            )}
          </Space>
          {!isDesktop && verInfo.git_init_available && (
            <Alert
              type="warning"
              showIcon
              style={{ marginTop: 16 }}
              title={t('gitConvertTitle')}
              description={t('gitConvertDesc')}
            />
          )}
          <Collapse
            ghost
            size="small"
            style={{ marginTop: 8 }}
            items={[{
              key: 'diag',
              label: t('diagTitle'),
              children: (
                <div style={{ fontSize: 12, lineHeight: 2, wordBreak: 'break-all' }}>
                  <div>{t('diagSource')}: {verInfo.version_source || '-'}</div>
                  <div>{t('diagLocalBuild')}: {verInfo.desktop_build || '-'}</div>
                  <div>{t('diagRemoteBuild')}: {verInfo.latest_desktop_build || '-'}</div>
                  {(verInfo.remote_errors || []).length > 0 && (
                    <div>
                      {t('diagErrors')}:
                      {(verInfo.remote_errors || []).map((er, i) => <div key={i} style={{ paddingLeft: 12 }}>{er}</div>)}
                    </div>
                  )}
                  {(verInfo.git_issues || []).map((g, i) => (
                    <div key={'g' + i} style={{ whiteSpace: 'pre-wrap' }}>{g}</div>
                  ))}
                </div>
              ),
            }]}
          />
        </Card>
        {(upgrading || (upgradeProg && upgradeProg.running)) && (
          <Card title={t('upgradeProgress')}>
            <Progress percent={upgradeProg ? upgradeProg.progress : 0} status={upgradeProg && upgradeProg.error ? 'exception' : 'active'} />
            <div style={{ marginTop: 8 }}>
              {restarting ? t('waitingServiceRecovery') : (upgradeProg ? upgradeProg.message : '')}
            </div>
          </Card>
        )}
      </Spin>
    )
  }
  return (
    <Spin spinning={verLoading}>
      {/* Git 环境问题警告 */}
      {verInfo && (!verInfo.git_available || verInfo.git_issues.length > 0) && (
        <Alert
          type="error"
          showIcon
          title={t('gitEnvError')}
          description={
            <div>
              {!verInfo.git_available ? (
                <span>
                  {t('gitNotFound')}<br />
                  <a href={verInfo.git_download_url} target="_blank" rel="noopener noreferrer" style={{ fontWeight: 'bold' }}>
                    {t('downloadGit')}
                  </a>
                  &nbsp;{t('gitInstallNote')}
                </span>
              ) : (
                <div>
                  {verInfo.git_issues.map((issue, i) => (
                    <div key={i} style={{ whiteSpace: 'pre-wrap', marginBottom: i < verInfo.git_issues.length - 1 ? 12 : 0 }}>
                      {issue.split('\n').map((line, j) => <div key={j}>{line || '\u00a0'}</div>)}
                    </div>
                  ))}
                </div>
              )}
            </div>
          }
          style={{ marginBottom: 16 }}
        />
      )}
      {/* 版本信息 */}
      {verInfo && (
        <Card style={{ marginBottom: 16 }}>
          <Descriptions column={1} bordered size="small">
            <Descriptions.Item label={t('currentVersion')}>
              <Tag color="blue">{verInfo.current_version}</Tag>
            </Descriptions.Item>
            <Descriptions.Item label={t('latestVersionLabel')}>
              <Tag color={verInfo.has_update ? 'green' : 'default'}>{verInfo.latest_version}</Tag>
            </Descriptions.Item>
            <Descriptions.Item label={t('status')}>
              {verInfo.has_update
                ? <Tag color="green">📥 {verInfo.latest_version !== verInfo.current_version
                    ? t('newVersionAvailable', { version: verInfo.latest_version })
                    : t('newCommitsAvailable', { count: verInfo.behind_commits })} {t('behindCommits', { count: verInfo.behind_commits })}</Tag>
                : <Tag>{t('upToDate')}</Tag>}
              {verInfo.prefetched && (
                <Tag color="cyan" style={{ marginLeft: 8 }}>{t('codePrecached')}</Tag>
              )}
            </Descriptions.Item>
            {verInfo.release_date && (
              <Descriptions.Item label={t('releaseDate')}>{verInfo.release_date}</Descriptions.Item>
            )}
          </Descriptions>

          {/* 更新日志 */}
          {verInfo.changelog && verInfo.changelog.length > 0 && (
            <>
              <Divider />
              <Title level={5}>{t('changelogTitle')}</Title>
              <div style={{ maxHeight: changelogAll ? 360 : 'none', overflowY: changelogAll ? 'auto' : 'hidden', paddingRight: 6 }}>
                <Timeline
                  items={(changelogAll ? verInfo.changelog : verInfo.changelog.slice(0, 6)).map((c: string) => ({ content: c }))}
                />
              </div>
              {verInfo.changelog.length > 6 && (
                <Button type="link" size="small" style={{ padding: 0 }} onClick={() => setChangelogAll((v) => !v)}>
                  {changelogAll ? t('changelogCollapse') : t('changelogShowMore', { count: verInfo.changelog.length })}
                </Button>
              )}
            </>
          )}

          <Divider />
          <Space>
            <Button icon={<SearchOutlined />} onClick={loadVersion}>
              {t('checkUpdate')}
            </Button>
            <Button
              type="primary"
              icon={<DownloadOutlined />}
              disabled={!verInfo?.has_update || upgrading || !verInfo?.git_available}
              loading={upgrading}
              title={
                !verInfo?.git_available ? t('installGitFirst')
                : verInfo?.prefetched ? t('codePrecachedTitle')
                : ''
              }
              onClick={handleUpgrade}
            >
              {upgrading ? t('upgrading') : verInfo?.prefetched ? t('quickUpgrade') : t('incrementalUpgrade')}
            </Button>
            <Button icon={<RollbackOutlined />} onClick={handleRollback} disabled={!verInfo?.git_available}>
              {t('rollback')}
            </Button>
            <Button icon={<SaveOutlined />} onClick={handleBackup} loading={backingUp} disabled={!verInfo?.git_available}>
              {t('createBackup')}
            </Button>
          </Space>
        </Card>
      )}

      {/* 升级进度 */}
      {(upgradeProg && upgradeProg.running) && (
        <Card title={t('upgradeProgress')} style={{ marginBottom: 16 }}
          extra={
            <Button size="small" danger
              onClick={async () => {
                try {
                  await cancelUpgrade()
                  message.warning(t('cancelSuccess'))
                  setUpgrading(false)
                  setUpgradeProg(null)
                  setRestarting(false)
                  if (pollRef.current) clearInterval(pollRef.current)
                  loadVersion()
                  loadHistory()
                } catch (e: any) {
                  message.error(t('cancelFailed') + ': ' + (e?.response?.data?.detail || e.message))
                }
              }}
            >
              {t('cancelUpgradeBtn')}
            </Button>
          }
        >
          <Progress percent={Math.max(0, upgradeProg.progress)} />
          <p style={{ marginTop: 8 }}>{upgradeProg.message}</p>
          {restarting && (
            <Alert
              type="warning"
              showIcon
              icon={<SyncOutlined spin />}
              title={t('waitingServiceRecovery')}
              description={t('serviceUnavailable')}
              style={{ marginTop: 8, marginBottom: 8 }}
            />
          )}
          <p style={{ fontSize: 12, color: 'var(--text-tertiary)' }}>
            {restarting ? t('waitingServiceHint') : t('noResponseHint')}
          </p>
          {upgradeProg.error && (
            <Alert type="error" title={upgradeProg.error} showIcon style={{ marginTop: 8 }} />
          )}
        </Card>
      )}

      {/* 升级被打断、按版本收口的记录：数据库迁移核实之前一直提醒 */}
      {pendingMigrationChecks.length > 0 && (
        <Alert
          type="warning"
          showIcon
          icon={<ExclamationCircleOutlined />}
          title={t('migrationsUnverifiedTitle')}
          description={
            <div>
              <p style={{ marginBottom: 8 }}>{t('migrationsUnverifiedDesc')}</p>
              {pendingMigrationChecks.map((r: any) => (
                <div key={r.task_id} style={{
                  display: 'flex', justifyContent: 'space-between', alignItems: 'center',
                  gap: 12, marginBottom: 6,
                }}>
                  <span style={{ fontSize: 13 }}>
                    {r.timestamp} ｜ {r.from_version} → {r.to_version}
                    {r.stage_reached ? ` ｜ ${t('stageReached')}: ${r.stage_reached}` : ''}
                  </span>
                  <Button size="small" loading={acking === r.task_id}
                    onClick={() => handleAckMigrations(r.task_id)}
                  >
                    {t('ackMigrations')}
                  </Button>
                </div>
              ))}
            </div>
          }
          style={{ marginBottom: 16 }}
        />
      )}

      {/* 升级历史 */}
      <Card
        title={t('upgradeHistory')}
        extra={
          <Space size={8}>
            {histSel.length > 0 && (
              <>
                <Text type="secondary" style={{ fontSize: 12 }}>{t('histSelectedCount', { count: histSel.length })}</Text>
                <Button size="small" type="text" onClick={() => setHistSel([])}>{t('histClearSelection')}</Button>
              </>
            )}
            <Button
              size="small" danger type="primary" icon={<DeleteOutlined />}
              disabled={histSel.length === 0} loading={histBatchDeleting}
              onClick={handleDeleteHistoryBatch}
            >
              {t('histDeleteSelected')}
            </Button>
          </Space>
        }
      >
        <Table
          dataSource={histList}
          columns={[
            { title: t('timestamp'), dataIndex: 'timestamp', key: 'ts', width: 170 },
            {
              title: t('versionChange'), key: 'ver',
              render: (_: any, r: any) => `${r.from_version || '-'} → ${r.to_version || '-'}`,
            },
            { title: t('executor'), dataIndex: 'admin', key: 'admin', width: 90 },
            { title: t('sourceIP'), dataIndex: 'client_ip', key: 'client_ip', width: 130,
              render: (ip: string) => ip ? <Tag>{ip}</Tag> : '-' },
            { title: t('status'), dataIndex: 'status', key: 'status', width: 120,
              render: (s: string, r: any) => {
                const map: Record<string, { color: string; icon: React.ReactNode; label: string }> = {
                  success: { color: 'green', icon: <CheckCircleOutlined />, label: t('statusSuccess') },
                  failed: { color: 'red', icon: <CloseCircleOutlined />, label: t('statusFailed') },
                  rolled_back: { color: 'orange', icon: <RollbackOutlined />, label: t('statusRolledBack') },
                  // 自动同步同样会真的改变运行版本，历史里必须看得见；
                  // in_progress/interrupted 用于识别「升级被进程重启打断」这种半截现场
                  auto_synced: { color: 'blue', icon: <SyncOutlined />, label: t('statusAutoSynced') },
                  in_progress: { color: 'processing', icon: <SyncOutlined spin />, label: t('statusInProgress') },
                  interrupted: { color: 'volcano', icon: <WarningOutlined />, label: t('statusInterrupted') },
                }
                const item = map[s] || { color: 'default', icon: null, label: s }
                // 代码到位但数据库迁移未确认的记录，不能算干净的绿色成功
                const unverified = s === 'success' && r?.migrations_unverified && !r?.migrations_ack
                const tag = unverified
                  ? <Tag color="gold" icon={<ExclamationCircleOutlined />}>{t('statusSuccessUnverified')}</Tag>
                  : <Tag color={item.color} icon={item.icon}>{item.label}</Tag>
                // 被对账收口的记录要能解释"凭什么判成成功/中断"（note 由后端给出）
                return r?.note ? <Tooltip title={r.note}>{tag}</Tooltip> : tag
              },
            },
            {
              title: t('actions'), key: 'action', width: 90,
              render: (_: any, r: any) => (
                <Space size={0}>
                  <Button type="link" size="small"
                    icon={<EyeOutlined />}
                    onClick={() => {
                      const fileList = r.changed_files
                      const isError = r.status === 'failed' && r.error
                      modalApi.info({
                        title: t('upgradeDetailTitle', { from: r.from_version || '', to: r.to_version || '' }),
                        width: 560,
                        content: (
                          <div style={{ marginTop: 8 }}>
                            <p style={{ color: 'var(--text-tertiary)', marginBottom: 8 }}>
                              {t('executor')}：{r.admin} ｜ {t('sourceIP')}：{r.client_ip || t('unknown')} ｜ {t('timestamp')}：{r.timestamp}
                            </p>
                            {r.commits !== undefined && (
                              <p style={{ color: 'var(--text-tertiary)', marginBottom: 12 }}>
                                {t('commitsCount', { count: r.commits })}
                              </p>
                            )}
                            {r.note && (
                              <div style={{
                                background: '#e6f4ff', border: '1px solid #91caff',
                                borderRadius: 6, padding: '10px 14px', marginBottom: 12,
                                fontSize: 13, color: '#0958d9', whiteSpace: 'pre-wrap',
                              }}>
                                {r.note}
                              </div>
                            )}
                            {r.reconciled_from && (!fileList || fileList.length === 0) && (
                              <p style={{ color: 'var(--text-tertiary)', fontSize: 12, marginBottom: 12 }}>
                                {t('reconciledDetailMissing')}
                              </p>
                            )}
                            {isError && (
                              <div style={{
                                background: '#fff2f0', border: '1px solid #ffccc7',
                                borderRadius: 6, padding: '12px 16px', marginBottom: 12,
                              }}>
                                <Text strong style={{ color: '#cf1322' }}>{t('errorInfo')}</Text>
                                <pre style={{
                                  marginTop: 8, marginBottom: 0, whiteSpace: 'pre-wrap',
                                  wordBreak: 'break-word', fontSize: 13,
                                  fontFamily: 'monospace', color: '#555',
                                }}>{r.error}</pre>
                              </div>
                            )}
                            {fileList && fileList.length > 0 ? (
                              <div>
                                <div style={{ fontWeight: 600, marginBottom: 8 }}>
                                  {t('changedFiles', { count: fileList.length })}
                                </div>
                                <div style={{
                                  maxHeight: 300, overflow: 'auto',
                                  background: '#f6f8fa', borderRadius: 6, padding: '8px 12px',
                                  fontSize: 13, fontFamily: 'monospace',
                                }}>
                                  {fileList.map((f: string, i: number) => (
                                    <div key={i} style={{ lineHeight: '24px' }}>{f}</div>
                                  ))}
                                </div>
                              </div>
                            ) : null}
                          </div>
                        ),
                        okText: t('close'),
                      })
                    }}
                  />
                  <Button type="link" size="small" danger
                    icon={<DeleteOutlined />}
                    onClick={() => handleDeleteHistory(r.task_id)}
                  />
                </Space>
              ),
            },
          ]}
          pagination={{
            current: histPage,
            pageSize: histPageSize,
            total: histTotal,
            showSizeChanger: true,
            pageSizeOptions: ['5', '10', '20', '50'],
            onChange: (p, ps) => {
              setHistPage(p)
              setHistPageSize(ps)
              loadHistory(p, ps)
            },
            showTotal: (total) => t('totalRecords', { count: total }),
          }}
          size="small"
          rowKey="task_id"
          rowSelection={{
            selectedRowKeys: histSel,
            onChange: (keys) => setHistSel(keys as string[]),
            // 进行中的记录代表有一次升级还在跑/待对账，删掉会让状态页失去依据，禁止勾选
            getCheckboxProps: (r: any) => ({ disabled: r?.status === 'in_progress' }),
          }}
          locale={{ emptyText: t('noUpgradeHistory') }}
        />
      </Card>
    </Spin>
  )
}

const SystemConfigPage: React.FC = () => {
  const { t } = useTranslation('system')
  const navigate = useNavigate()
  const user = useAuthStore((s) => s.user)
  const [activeTab, setActiveTab] = useState('global')
  const [config, setConfig] = useState<Record<string, unknown>>({})
  // NW20: 一键自动寻源的进行中状态（按钮 loading + 防重复触发）
  const [newsDiscovering, setNewsDiscovering] = useState(false)
  const [loading, setLoading] = useState(false)
  const [saving, setSaving] = useState(false)
  const [apikeyStatus, setApikeyStatus] = useState<{ status: string; source: string; hint: string; configured: boolean } | null>(null)
  // 知识库连通性自检（POST /api/config/kb-test）
  const [kbTesting, setKbTesting] = useState(false)
  const [kbTestResult, setKbTestResult] = useState<{
    ok: boolean; total?: number; cost_ms?: number; error?: string
    sample?: { doc_name: string; score: number }[]
  } | null>(null)
  // 直连大模型连通性自检（POST /api/config/model-test）
  // 自检按钮单独给 120 秒：知识库检索/深度思考叠加时可能较慢，
  // 默认 30 秒会被浏览器掐断，管理员只看到 "timeout of 30000ms exceeded"
  const SELF_TEST_TIMEOUT = 120000
  const selfTestErr = (err: any) => (err?.code === 'ECONNABORTED'
    ? t('selfTestTimeout', { sec: SELF_TEST_TIMEOUT / 1000 })
    : (err?.response?.data?.detail || err?.message || 'request failed'))
  const [modelTesting, setModelTesting] = useState(false)
  const [modelTestResult, setModelTestResult] = useState<{
    ok: boolean; cost_ms?: number; model?: string; reply?: string; error?: string
    host?: string; base?: string; fallback_used?: boolean
    results?: { base: string; host: string; primary: boolean; ok: boolean; cost_ms?: number; error?: string }[]
  } | null>(null)
  const [imageTesting, setImageTesting] = useState(false)
  const [imageTestResult, setImageTestResult] = useState<Record<string, any> | null>(null)
  const [ttsTesting, setTtsTesting] = useState(false)
  const [ttsTestResult, setTtsTestResult] = useState<Record<string, any> | null>(null)
  // 本地引擎探活（GET /api/config/ollama-status：/v1/models + /api/ps）
  const [ollamaChecking, setOllamaChecking] = useState(false)
  const [ollamaStatus, setOllamaStatus] = useState<Record<string, any> | null>(null)
  // 进页自动探活的轻量结果（蹭 loadModelOptions 的 kind=ollama 请求，零额外开销）：
  // 没装 Ollama 的管理员不该靠"点检测按钮"才知道没装
  const [ollamaReach, setOllamaReach] = useState<{ ok: boolean; error: string } | null>(null)
  const [form] = Form.useForm()
  const embedWarnTimer = useRef<number | null>(null)
  const lastEmbedWarn = useRef('')
  // AI_MODE 实时值：未装 Ollama 的分级提示按当前模式变色（form 声明之后才能引用）
  const aiModeWatch = Form.useWatch('AI_MODE', form) as string | undefined
  const [query, setQuery] = useState('')                // 顶部搜索关键词
  const [activeSec, setActiveSec] = useState('brand')   // 左栏当前小节（主从视图右侧只渲染它）

  // 支持从平台向导深链直达具体配置小节：/system-config?tab=global&zone=kb
  const [cfgSearchParams] = useSearchParams()
  const zoneParam = cfgSearchParams.get('zone') || ''
  useEffect(() => {
    const zoneToSection: Record<string, string> = {
      brand: 'brand', teaching: 'incentive', ai: 'credentials', kb: 'knowledgebase',
      logs: 'logs', plugins: 'openmaic', storage: 'upload',
    }
    const sec = zoneToSection[zoneParam]
    if (sec) setActiveSec(sec)
  }, [zoneParam])
  const [dirty, setDirty] = useState<string[]>([])      // 与已加载值不同的配置键
  const loadedRef = useRef<Record<string, unknown>>({}) // 上次加载/保存后的表单快照（脏值对比 + 放弃修改）
  const [meta, setMeta] = useState<ConfigMeta | null>(null)        // 后端校验元数据（取值范围/长度上限）
  // 学科 → 挂课数：>0 的学科在配置页不可移除（学科名是数据主键，删掉=课程成孤儿）
  const [subjectCourseCounts, setSubjectCourseCounts] = useState<Record<string, number>>({})
  // 音色按模型分组（换合成模型时清单与默认音色都要跟着换）
  const [ttsModels, setTtsModels] = useState<TtsModel[]>([])
  const [ttsVoicesByModel, setTtsVoicesByModel] = useState<Record<string, TtsVoice[]>>({})
  const [ttsDefaultVoice, setTtsDefaultVoice] = useState<Record<string, string>>({})
  const [modelOptions, setModelOptions] = useState<Record<string, ModelOption[]>>({})
  const ollamaChatWatch = Form.useWatch('OLLAMA_CHAT_MODEL', form) as string | undefined
  const ollamaLongWatch = Form.useWatch('OLLAMA_LONG_MODEL', form) as string | undefined
  const ollamaVlWatch = Form.useWatch('OLLAMA_VL_MODEL', form) as string | undefined
  const ollamaModelMismatch = useMemo(() => {
    const base = (x: unknown) => String(x || '').split(':')[0]
    const embedIds = new Set((modelOptions['ollama_embed'] || []).map((m) => base(m.id)))
    const pairs: [string, string | undefined][] = [
      [t('field_OLLAMA_CHAT_MODEL'), ollamaChatWatch],
      [t('field_OLLAMA_LONG_MODEL'), ollamaLongWatch],
      [t('field_OLLAMA_VL_MODEL'), ollamaVlWatch],
    ]
    return pairs.filter(([, v]) => v && embedIds.has(base(v))).map(([label, v]) => `${label}=${v}`)
  }, [modelOptions, ollamaChatWatch, ollamaLongWatch, ollamaVlWatch, t])
  const [imageSizes, setImageSizes] = useState<Record<string, ImageSizeConf>>({})
  const [advPanel, setAdvPanel] = useState<Record<string, boolean>>({}) // 手动展开「高级参数」的小节
  const [showAdvanced, setShowAdvanced] = useState(false)               // 全局显示高级参数（默认收起，降低首屏噪音）
  const [advOpen, setAdvOpen] = useState(false)                     // 「未收录配置键」兜底面板
  const [bucketPanel, setBucketPanel] = useState<Record<string, boolean>>({}) // 小节内二级分类的展开状态（默认收起）

  // ── 加载 API Key 状态 ──
  const loadApikeyStatus = useCallback(async () => {
    try {
      const { data } = await apiClient.get('/api/config/apikey-status')
      setApikeyStatus(data)
    } catch {
      // 忽略，非关键信息
    }
  }, [])

  // ── 加载后端校验元数据（只为加范围提示，失败不影响配置读写） ──
  const loadMeta = useCallback(async () => {
    try {
      const { data } = await apiClient.get('/api/config/meta')
      setMeta(data)
    } catch {
      // 忽略
    }
  }, [])

  // ── 加载音色清单（只为下拉可选值，失败不阻塞配置读写） ──
  const loadTtsVoices = useCallback(async () => {
    try {
      const { data } = await apiClient.get('/api/config/tts-voices')
      setTtsModels(Array.isArray(data?.models) ? data.models : [])
      setTtsVoicesByModel(data?.voices_by_model || {})
      setTtsDefaultVoice(data?.default_voice_by_model || {})
    } catch {
      // 忽略：管理员仍可保存既有音色
    }
  }, [])

  // ── 加载模型候选（含账号可见性与各模型可用尺寸；失败只退回手填，不挡配置页） ──
  const loadModelOptions = useCallback(async () => {
    const kinds = ['chat', 'long', 'vl', 'image', 'ollama'] as const
    const results = await Promise.all(
      kinds.map((k) => apiClient.get('/api/config/model-options', { params: { kind: k } })
        .then(({ data }) => [k, data] as const)
        .catch(() => [k, null] as const)),
    )
    const opts: Record<string, ModelOption[]> = {}
    const sizes: Record<string, ImageSizeConf> = {}
    for (const [k, data] of results) {
      if (Array.isArray(data?.options)) opts[k] = data.options
      if (data?.image_sizes) Object.assign(sizes, data.image_sizes)
      if (k === 'ollama' && data) {
        // 对话下拉只留 chat 模型；embedding 模型单独留给向量字段
        opts['ollama'] = Array.isArray(data.chat_options) ? data.chat_options : (Array.isArray(data.options) ? data.options : [])
        opts['ollama_embed'] = Array.isArray(data.embed_options) ? data.embed_options : []
        setOllamaReach({ ok: !!data.ok, error: String(data.error || '') })
      }
    }
    setModelOptions(opts)
    if (Object.keys(sizes).length) setImageSizes(sizes)
  }, [])

  // ── 把配置灌进表单并记下快照（快照用于脏值统计与「放弃修改」） ──
  const applyConfig = useCallback((raw: Record<string, unknown>) => {
    const formValues = toFormValues(raw)
    // setFieldsValue 是"合并"而不是"替换"：后端不再返回的键会在 store 里留下旧值。
    // 后果不是好看与否——脏值对比会把这些残留当成"改了没保存"，页面上永远挂着
    // N 项未保存，保存时又被当成管理员的改动整批发出去。所以先把 store 对齐到
    // 后端本次真实返回的键，再灌新值。
    const stale = Object.keys(form.getFieldsValue(true)).filter((k) => !(k in formValues))
    if (stale.length) {
      const cleared: Record<string, undefined> = {}
      for (const k of stale) cleared[k] = undefined
      form.setFieldsValue(cleared)
    }
    loadedRef.current = formValues
    setDirty([])
    form.setFieldsValue(formValues)
  }, [form])

  // ── 加载全局配置 ──
  const loadConfig = useCallback(async () => {
    setLoading(true)
    try {
      const { data } = await apiClient.get('/api/config')
      setConfig(data)
      applyConfig(data)
      loadApikeyStatus()
      // 学科挂课数走 /config/subjects（已带 course_counts）；拿不到就退回"不拦"，
      // 真正的拦截在服务端，这里只是把报错提前到人能听懂的地方
      apiClient.get('/api/config/subjects', { params: { counts: 1 } })
        .then(({ data: sd }) => setSubjectCourseCounts(sd?.course_counts || {}))
        .catch(() => setSubjectCourseCounts({}))
    } catch {
      message.error(t('loadConfigFailed'))
    } finally {
      setLoading(false)
    }
  }, [t, applyConfig, loadApikeyStatus])

  // NW20: 探测候选源 → 可用的写进备用池 → 重新拉配置回填表单（所见即所得）
  const runNewsDiscover = useCallback(async () => {
    setNewsDiscovering(true)
    try {
      const { data } = await apiClient.post('/api/news/feeds/discover', null, { timeout: 120000 })
      const added = (data?.added || []) as { name: string }[]
      const ok = (data?.ok || []) as unknown[]
      if (added.length) {
        message.success(t('newsDiscoverAdded', { n: added.length, names: added.map((a) => a.name).join('、') }))
      } else if (ok.length) {
        message.info(t('newsDiscoverNoAdd', { n: ok.length }))
      } else {
        message.warning(t('newsDiscoverNone', { probed: data?.probed ?? 0 }))
      }
      await loadConfig()
    } catch (e: any) {
      const d = e?.response?.data?.detail
      message.error((typeof d === 'string' && d) || t('newsDiscoverFail'))
    } finally {
      setNewsDiscovering(false)
    }
  }, [t, loadConfig])

  // ── 逐项比对快照，统计"几项未保存" ──
  // 用 getFieldsValue(true) 取全部 store 值：搜索或切换小节会让部分 Form.Item 卸载，
  // 默认取值只覆盖"已注册"的字段，会把未挂载小节算成空值、进而误判脏值。
  const handleValuesChange = useCallback((changed?: Record<string, unknown>) => {
    const cur = form.getFieldsValue(true) as Record<string, unknown>
    setDirty(
      GLOBAL_CONFIG_FIELDS
        .filter((f) => normVal(cur[f.key]) !== normVal(loadedRef.current[f.key]))
        .map((f) => f.key),
    )
    if (changed && Object.prototype.hasOwnProperty.call(changed, 'LOCAL_KB_EMBED_PROVIDER')) {
      const v = String(changed.LOCAL_KB_EMBED_PROVIDER || 'cloud')
      const labelKey = v === 'local' ? 'optLocalKbLocal' : v === 'auto' ? 'optLocalKbAuto' : 'optLocalKbCloud'
      modalApi.info({
        title: t('localKbProviderSwitchTitle', { mode: t(labelKey) }),
        width: 540,
        content: (
          <div style={{ marginTop: 8 }}>
            <p>{t('localKbProviderSwitchBody')}</p>
            <p style={{ color: 'var(--text-tertiary)', marginBottom: 0 }}>{t('localKbProviderSwitchTail')}</p>
          </div>
        ),
      })
    }
    const embedKeys = ['LOCAL_KB_EMBED_MODEL_CLOUD', 'LOCAL_KB_EMBED_MODEL_LOCAL', 'LOCAL_KB_EMBED_DIM']
    const providerChanged = !!changed && Object.prototype.hasOwnProperty.call(changed, 'LOCAL_KB_EMBED_PROVIDER')
    const touchedEmbed = !!changed && embedKeys.some((k) => Object.prototype.hasOwnProperty.call(changed, k))
    if (touchedEmbed && !providerChanged) {
      if (embedWarnTimer.current) window.clearTimeout(embedWarnTimer.current)
      embedWarnTimer.current = window.setTimeout(() => {
        const cur2 = form.getFieldsValue(true) as Record<string, unknown>
        const sig = embedKeys.map((k) => String(cur2[k] ?? '')).join('|')
        const loadedSig = embedKeys.map((k) => String(loadedRef.current[k] ?? '')).join('|')
        if (sig === loadedSig || lastEmbedWarn.current === sig) return
        lastEmbedWarn.current = sig
        modalApi.info({
          title: t('localKbEmbedChangeTitle'),
          width: 520,
          content: <div style={{ marginTop: 8 }}>{t('localKbEmbedChangeBody')}</div>,
        })
      }, 800)
    }
  }, [form, t])

  // ── 放弃未保存的修改（回到上次加载/保存的值） ──
  const handleDiscard = () => {
    applyConfig(loadedRef.current)
    message.success(t('discardDone'))
  }

  // ── 重新读取：有脏值时先确认，避免一点就丢掉改动 ──
  const handleReload = () => {
    if (!dirty.length) { loadConfig(); return }
    modalApi.confirm({
      title: t('reloadConfirmTitle'),
      content: t('reloadConfirmContent', { n: dirty.length }),
      okText: t('reload'),
      okType: 'danger',
      cancelText: t('cancel'),
      onOk: () => loadConfig(),
    })
  }

  // ── 清理临时缓存（本页右上角的图标按钮与运维页共用同一处逻辑） ──
  const handleCleanupCache = () => {
    modalApi.confirm({
      title: t('confirmCleanup'),
      icon: <ExclamationCircleOutlined />,
      content: t('confirmCleanupContent'),
      okText: t('confirmCleanupOk'),
      okType: 'danger',
      cancelText: t('cancel'),
      onOk: async () => {
        try {
          await apiClient.delete('/api/files/cleanup-temp', { params: { all: true } })
          message.success(t('cleanupSuccess'))
        } catch (e: unknown) {
          const err = e as { response?: { data?: { detail?: string } }; message?: string }
          message.error(t('cleanupFailed') + ': ' + (err?.response?.data?.detail || err?.message || t('unknownError')))
        }
      },
    })
  }

  // ── 改动清单：按「哪个小节改了什么」列出来，点条目直接跳过去 ──
  const showDirtyList = () => {
    const dirtyFields = GLOBAL_CONFIG_FIELDS.filter((f) => dirty.includes(f.key))
    modalApi.info({
      title: t('dirtyListTitle', { n: dirtyFields.length }),
      width: 520,
      okText: t('close'),
      content: (
        <div style={{ maxHeight: 360, overflow: 'auto', marginTop: 8 }}>
          {dirtyFields.map((f) => (
            <div key={f.key} style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 12, padding: '5px 0', borderBottom: '1px dashed var(--border-color-secondary)', fontSize: 12 }}>
              <span style={{ overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>{t(f.labelKey)}</span>
              <Text type="secondary" style={{ fontSize: 11, flex: '0 0 auto' }}>{t(SECTION_TITLES[f.group])}</Text>
            </div>
          ))}
        </div>
      ),
    })
  }

  // ── 有未保存修改时刷新/关标签要拦一下 ──
  useEffect(() => {
    if (!dirty.length) return
    const onBeforeUnload = (e: BeforeUnloadEvent) => {
      e.preventDefault()
      e.returnValue = ''
    }
    window.addEventListener('beforeunload', onBeforeUnload)
    return () => window.removeEventListener('beforeunload', onBeforeUnload)
  }, [dirty.length])

  // ── 左栏切换小节：主从视图直接换右侧内容，不再做长距离滚动 ──
  const selectSection = (sec: string) => {
    setActiveSec(sec)
    // 搜索状态下点左栏，先退出搜索，否则右侧还停在搜索结果上
    if (query) setQuery('')
    // 右侧换完内容后回到顶部，避免上一节的滚动位置残留
    window.setTimeout(() => {
      document.getElementById('cfg-content-top')?.scrollIntoView({ behavior: 'smooth', block: 'start' })
    }, 0)
  }

  // ── 提交 ──
  const submitConfig = async (values: Record<string, unknown>) => {
    setSaving(true)
    try {
      await apiClient.put('/api/config', { config: values })
      message.success(t('configSavedMsg'))
      // 管理员改完模型/知识库配置，教师端那颗 AI 状态胶囊要立刻重取，不要继续显示改之前的引擎名
      useAiRuntimeStore.getState().invalidate()
      await loadConfig()
    } catch (err: unknown) {
      const e = err as { response?: { data?: { detail?: string } }; message?: string }
      message.error(t('saveFailed') + ': ' + (e?.response?.data?.detail || e?.message || t('unknownError')))
    } finally {
      setSaving(false)
    }
  }

  // ── 保存全局配置 ──
  const handleSave = async () => {
    let values: Record<string, unknown>
    try {
      await form.validateFields()
      // 用 getFieldsValue(true) 而不是 validateFields 的返回值：确保搜索过滤掉、
      // 或收在「高级参数」里没挂载的字段也一并提交，否则一次搜索后保存会把它们清空。
      values = toApiValues(form.getFieldsValue(true) as Record<string, unknown>)
    } catch (err: unknown) {
      // 校验没过必须说清“卡在哪一项”：这页把 180+ 项摊在 32 个小节里，红字标在管理员根本没
      // 往下看的那一节，点保存就只剩“没反应”——v9.3 的批改模型空值就是这么把整页保存卡死的
      // （后端连请求都没收到）。所以：报出字段名，再把视口滚到第一个标红项上。
      const fields = (err as { errorFields?: { name?: (string | number)[] }[] }).errorFields || []
      const badKey = String(fields[0]?.name?.[0] ?? '')
      const badField = GLOBAL_CONFIG_FIELDS.find((f) => f.key === badKey)
      message.warning(badField
        ? t('saveBlockedByField', { label: t(badField.labelKey), n: fields.length })
        : t('formValidationFailed'))
      document.querySelector('.ant-form-item-has-error')
        ?.scrollIntoView({ behavior: 'smooth', block: 'center' })
      return
    }
    // 提交形态自检：类型/上限不符就地拦下，不发请求（后端对这些只会 400 或整键丢弃）
    const servedKeys = new Set(Object.keys(config))
    const { problems, notServed } = checkValueShapes(values, meta, servedKeys)
    if (problems.length) {
      message.error(t('shapeAssertFailed', {
        items: problems
          .map((p) => `${t(p.labelKey)}（${t(p.reasonKey, p.params || {})}）`)
          .join('、'),
      }))
      return
    }
    // 后端不认识的键不提交（旧后端只会记一行"无校验规则已忽略"），并且要说清为什么改不动。
    // 更糟的是"管理员改的正好是后端不认识的项"：提交上去被整键丢弃、页面照样提示已保存，
    // 下次打开又变回去——这种"改了不生效"必须点名，不能只报个成功。
    if (notServed.length) {
      // 没改过、后端又不认识的键不提交；明确改过的照旧发出去（旧后端会整键忽略）
      for (const key of notServed) { if (!dirty.includes(key)) delete values[key] }
    }
    const ignoredEdits = servedKeys.size > 0 ? dirty.filter((k) => !servedKeys.has(k)) : []
    if (notServed.length || ignoredEdits.length) {
      message.warning(ignoredEdits.length
        ? t('shapeBackendNotServedEdited', {
            n: notServed.length,
            m: ignoredEdits.length,
            items: ignoredEdits
              .map((k) => t(GLOBAL_CONFIG_FIELDS.find((f) => f.key === k)?.labelKey || k))
              .join('、'),
          })
        : t('shapeBackendNotServed', { n: notServed.length }), 10)
    }
    // 涉及安全面/难以回退的项（关防护、改 IP 黑名单、开自动同步）改动后要求二次确认
    const risky = GLOBAL_CONFIG_FIELDS.filter((f) => f.danger && dirty.includes(f.key))
    if (risky.length) {
      modalApi.confirm({
        title: t('dangerConfirmTitle'),
        icon: <ExclamationCircleOutlined />,
        content: (
          <div>
            <div style={{ marginBottom: 6 }}>{t('dangerConfirmHint')}</div>
            <ul style={{ paddingLeft: 18, margin: 0 }}>
              {risky.map((f) => (
                <li key={f.key}>{t(f.labelKey)}</li>
              ))}
            </ul>
          </div>
        ),
        okText: t('saveConfig'),
        okType: 'danger',
        cancelText: t('cancel'),
        onOk: () => submitConfig(values),
      })
      return
    }
    submitConfig(values)
  }

  useEffect(() => {
    if (user?.role !== 'admin') return
    loadConfig()
    loadMeta()
    loadTtsVoices()
    loadModelOptions()
  }, [user?.role, loadConfig, loadMeta, loadTtsVoices, loadModelOptions])

  // 主从视图不需要滚动监听：左栏高亮完全由点击驱动

  // 非管理员重定向到 AI 对话
  if (user?.role !== 'admin') {
    navigate('/chat', { replace: true })
    return null
  }

  // ── 搜索过滤：键名 / 名称 / 说明 任一命中即保留，小节与分区随之收缩 ──
  const q = query.trim().toLowerCase()
  const fieldHit = (f: ConfigField) =>
    !q ||
    f.key.toLowerCase().includes(q) ||
    t(f.labelKey).toLowerCase().includes(q) ||
    (f.descKey ? t(f.descKey).toLowerCase().includes(q) : false)
  const fieldsOf = (section: string) => GLOBAL_CONFIG_FIELDS.filter((f) => f.group === section && fieldHit(f))
  const visibleZones = CONFIG_ZONES
    .map((z) => ({ ...z, sections: z.sections.filter((sec) => fieldsOf(sec).length > 0) }))
    .filter((z) => z.sections.length > 0)
  const hitCount = visibleZones.reduce(
    (n, z) => n + z.sections.reduce((m, sec) => m + fieldsOf(sec).length, 0),
    0,
  )

  // 后端返回的配置键里，本表单没收录、也没有专属管理入口的那些（正常应为空）
  const knownKeys = new Set(GLOBAL_CONFIG_FIELDS.map((f) => f.key))
  const unknownKeys = Object.keys(config).filter((k) => !knownKeys.has(k) && !MANAGED_ELSEWHERE_KEYS.includes(k))
  // 反方向：本表单收录、后端却没返回的键，与 checkValueShapes 的 notServed 同一口径。
  // 配置加载完才有意义（空 config 会把 216 项全算成缺，反而把人误导）
  const servedKeys = new Set(Object.keys(config))
  const notServedKeys = servedKeys.size
    ? GLOBAL_CONFIG_FIELDS.map((f) => f.key).filter((k) => !servedKeys.has(k))
    : []

  // ── 合成模型 ↔ 音色 联动 ──
  // 音色与模型必须配对（实测跨模型报 411），所以换模型时清单和当前值都要跟着换
  const ttsModelValue = (Form.useWatch('TTS_MODEL', form) as string | undefined) || ttsModels[0]?.id
  const ttsVoiceValue = Form.useWatch('TTS_VOICE', form) as string | undefined
  const prevTtsModel = useRef<string | undefined>(undefined)

  const ttsVoiceOptions = useMemo(() => {
    const list = ttsVoicesByModel[ttsModelValue || ''] || []
    const labelOf = (v: TtsVoice) =>
      `${v.style} — ${v.name}（${v.gender}${v.age ? ` ${v.age}` : ''}${v.lang === '英文' ? ' · 英文' : ''}）${v.is_default ? ' · 默认' : ''}`
    const groups: { label: string; options: { value: string; label: string }[] }[] = [
      { label: t('ttsGroupMain'), options: list.filter((v) => v.group === 'main').map((v) => ({ value: v.voice, label: labelOf(v) })) },
      { label: t('ttsGroupAlt'), options: list.filter((v) => v.group === 'alt').map((v) => ({ value: v.voice, label: labelOf(v) })) },
    ].filter((g) => g.options.length)
    const cur = String(ttsVoiceValue ?? '').trim()
    if (cur && !groups.some((g) => g.options.some((o) => o.value === cur))) {
      groups.unshift({ label: t('ttsGroupCustom'), options: [{ value: cur, label: `${cur}（${t('ttsVoiceCustomTag')}）` }] })
    }
    return groups
  }, [ttsVoicesByModel, ttsModelValue, ttsVoiceValue, t])

  useEffect(() => {
    if (!ttsModelValue) return
    // 首次只记基线：否则页面刚加载就会把管理员已存的音色当成"不匹配"改掉
    if (prevTtsModel.current === undefined) { prevTtsModel.current = ttsModelValue; return }
    if (prevTtsModel.current === ttsModelValue) return
    prevTtsModel.current = ttsModelValue
    const list = ttsVoicesByModel[ttsModelValue] || []
    if (!list.length) return
    const cur = String(form.getFieldValue('TTS_VOICE') ?? '')
    if (!list.some((v) => v.voice === cur)) {
      const next = ttsDefaultVoice[ttsModelValue] || list[0].voice
      form.setFieldsValue({ TTS_VOICE: next })
      message.info(t('ttsVoiceAutoSwitch', { voice: list.find((v) => v.voice === next)?.name || next }))
    }
    // 播客 A/B 音色同样必须属于新模型 —— 留空 = 自动，所以换模型时直接清空，
    // 而不是留着一个跨模型的旧值让保存被 400 拦下（那个报错对管理员很莫名其妙）
    const patch: Record<string, string> = {}
    for (const key of ['PODCAST_VOICE_A', 'PODCAST_VOICE_B']) {
      const val = String(form.getFieldValue(key) ?? '')
      if (val && !list.some((v) => v.voice === val)) patch[key] = ''
    }
    if (Object.keys(patch).length) form.setFieldsValue(patch)
  }, [ttsModelValue, ttsVoicesByModel, ttsDefaultVoice, form, t])

  // ── 生图模型 ↔ 尺寸 联动（两代端点的可用档位不同） ──
  const imageModelValue = Form.useWatch('IMAGE_GEN_MODEL', form) as string | undefined
  const imageSizeValue = Form.useWatch('IMAGE_GEN_SIZE', form) as string | undefined
  const prevImageModel = useRef<string | undefined>(undefined)

  /** 按后端下发的实测规则判一个尺寸对该模型是否可用（面积制与边长制并存，别在前端写死） */
  const sizeValidForModel = useCallback((model: string, value: string) => {
    const conf = imageSizes[model]
    if (!conf) return true              // 没拿到目录就不动管理员填的值
    const cur = String(value || '').trim()
    if (!cur || cur.toLowerCase() === 'auto') return true
    if (conf.presets.some((x) => x.value.toLowerCase() === cur.toLowerCase())) return true
    const m = /^(\d{3,5})[*x×](\d{3,5})$/i.exec(cur.replace(/\s/g, ''))
    if (!m) return false
    const w = Number(m[1])
    const h = Number(m[2])
    const { kind, lo, hi } = conf.rule
    return kind === 'area' ? w * h >= lo && w * h <= hi : [w, h].every((s) => s >= lo && s <= hi)
  }, [imageSizes])

  const imageSizeOptions = useMemo(() => {
    const presets = imageSizes[imageModelValue || '']?.presets || []
    return [{ value: 'auto', label: t('imageSizeAutoLabel') }, ...presets]
  }, [imageSizes, imageModelValue, t])

  useEffect(() => {
    if (!imageModelValue) return
    if (prevImageModel.current === undefined) { prevImageModel.current = imageModelValue; return }
    if (prevImageModel.current === imageModelValue) return
    prevImageModel.current = imageModelValue
    const cur = String(form.getFieldValue('IMAGE_GEN_SIZE') ?? '').trim()
    if (!cur || cur === 'auto') return
    if (sizeValidForModel(imageModelValue, cur)) return
    // 回落到 auto 而不是猜一个档位：auto 在两代端点都实测可用
    form.setFieldsValue({ IMAGE_GEN_SIZE: 'auto' })
    message.info(t('imageSizeAutoSwitch', { size: cur }))
  }, [imageModelValue, imageSizes, form, t])

  // ── 模型下拉（对话 / 长文本 / 视觉 / 生图共用一套） ──
  // 用 AutoComplete 而不是 Select：清单外的模型名仍能手填（账号可能刚开通新模型）。
  // visible=false 只代表"没在账号模型清单里查到"（实测该清单不完整：两个 TTS 模型都不在
  // 其中却能用），所以只追加提示文字，绝不拦保存。
  // 注意 options 必须是扁平结构：AutoComplete 传分组会让 filterOption 收到的 option
  // 变成组对象、没有 value，所以档位改成标签前缀 + 排序来表达。
  const modelOptionsFor = useCallback((kind?: ConfigField['optionsKind']) => {
    const order: Record<string, number> = { recommended: 0, alternative: 1, premium: 2, legacy: 3 }
    const tierLabel: Record<string, string> = {
      recommended: t('modelTierRecommended'),
      alternative: t('modelTierAlternative'),
      premium: t('modelTierPremium'),
      legacy: t('modelTierLegacy'),
    }
    return [...(modelOptions[kind || 'chat'] || [])]
      .sort((a, b) => (order[a.tier] ?? 9) - (order[b.tier] ?? 9))
      .map((m) => ({
        value: m.id,
        // 云端清单恒有 tier/note；本地（Ollama）清单 tier 为空 —— 缺项时不留悬挂的 " · "/" — "
        label: (tierLabel[m.tier] ? `${tierLabel[m.tier]} · ${m.id}` : m.id)
          + (m.note ? ` — ${m.note}` : '')
          + (m.visible === false ? `（${t('modelNotVisibleTag')}）` : ''),
      }))
  }, [modelOptions, t])

  // 候选过滤与搜索词状态已收进 SuggestionInput（各实例独立），这里不再持有共享 state：
  // 早先模型与生图尺寸共用一个 freeSearch，在模型框输入关键词会把尺寸候选筛成空。

  // 当前小节所属分区：右侧顶部用它显示「这一组管什么」，替代原来的大标题+分隔线
  const activeZone = CONFIG_ZONES.find((z) => z.sections.includes(activeSec))
  // 单列行式：label 固定宽 + 控件 + 一行说明。长说明收进 label 旁的 ⓘ，
  // 高级项默认折叠（口径：改它需要懂实现原理），避免一百多项一次铺满。
  const renderGroup = (group: string) => {
    const fields = fieldsOf(group)
    if (!fields.length) return null
    const secDirty = fields.filter((f) => dirty.includes(f.key)).length
    const getLabel = (field: ConfigField) => t(field.labelKey)
    // 数字项把后端 _NUM_RANGES 的范围标进说明，避免"填了才被拒"
    const getDesc = (field: ConfigField) => {
      let base = field.descKey ? t(field.descKey) : undefined
      // 尺寸的可选项随模型变，直接把该模型的实测规则挂在说明里，省得管理员去猜
      if (field.type === 'image_size' && imageModelValue && imageSizes[imageModelValue]?.hint) {
        base = `${base || ''}${t('imageSizeRuleHint', { hint: imageSizes[imageModelValue].hint })}`
      }
      const range = field.type === 'number' ? meta?.num_ranges?.[field.key]
        : field.type === 'float' ? meta?.float_ranges?.[field.key]
        : undefined
      if (!range) return base
      const hint = t('rangeHint', { lo: range[0], hi: range[1], unit: field.unitKey ? t(field.unitKey) : '' })
      return base ? base + hint : hint
    }
    // 说明只露两行，全文进 Tooltip；长说明（原理/注意事项）另挂在 label 的 ⓘ 上
    const descNode = (field: ConfigField) => {
      const text = getDesc(field)
      const long = field.longDescKey ? t(field.longDescKey) : ''
      if (!text && !long) return undefined
      return (
        <Tooltip title={<div style={{ maxWidth: 380, whiteSpace: 'pre-line' }}>{long || text}</div>}>
          <span style={{ display: '-webkit-box', WebkitLineClamp: 2, WebkitBoxOrient: 'vertical', overflow: 'hidden' }}>
            {text || long}
          </span>
        </Tooltip>
      )
    }
    // 生效方式徽标 + 长说明入口
    const getLabelNode = (field: ConfigField) => (
      <span style={{ display: 'inline-flex', alignItems: 'center', gap: 4 }}>
        <span>{getLabel(field)}</span>
        {field.scope ? (
          <Tag color="orange" style={{ fontSize: 11, lineHeight: '18px', marginInlineEnd: 0 }}>
            {t(SCOPE_TAG_KEYS[field.scope])}
          </Tag>
        ) : null}
        {field.longDescKey ? (
          <Tooltip title={<div style={{ maxWidth: 380, whiteSpace: 'pre-line' }}>{t(field.longDescKey)}</div>}>
            <InfoCircleOutlined style={{ fontSize: 12, color: 'var(--text-tertiary)', cursor: 'help' }} />
          </Tooltip>
        ) : null}
        {field.action === 'asr_check' ? <AsrCheckButton /> : null}
        {field.action === 'tldraw_license' ? <TLDrawLicenseStatus /> : null}

      </span>
    )
    const getRule = (field: ConfigField) =>
      field.required !== false ? [{ required: true, message: t('pleaseInput', { label: getLabel(field) }) }] : undefined
    const inBucket = (f: ConfigField) => !!f.bucket && f.type !== 'login_gate'
    const basicFields = fields.filter((f) => f.level === 'basic' && f.type !== 'login_gate' && !inBucket(f))
    const advFields = fields.filter((f) => f.level !== 'basic' && f.type !== 'login_gate' && !inBucket(f))
    // 登录闸门三项合成一张卡片，共用一条说明（原先后两个开关没有任何解释）
    const gateFields = fields.filter((f) => f.type === 'login_gate')
    // 二级分类：按字段声明顺序出现，默认全部收起；搜索命中时自动展开
    const bucketOrder: string[] = []
    const bucketMap: Record<string, ConfigField[]> = {}
    fields.forEach((f) => {
      if (!inBucket(f)) return
      const b = f.bucket as string
      if (!bucketMap[b]) {
        bucketMap[b] = []
        bucketOrder.push(b)
      }
      bucketMap[b].push(f)
    })
    const bucketOpen = (b: string) => !!q || !!bucketPanel[group + ':' + b]
    // 收起状态也要能核对数值：标题行直接列出当前取值
    const bucketSummary = (list: ConfigField[]) =>
      list
        .map((f) => (typeof config[f.key] === 'number' ? (config[f.key] as number).toLocaleString() : null))
        .filter(Boolean)
        .join(' / ')
    // 搜索时一律展开；整节都是高级项时也展开，否则点进来是一片空白
    const advShown = !!q || showAdvanced || !!advPanel[group] || basicFields.length === 0
    const renderFieldBox = (field: ConfigField) => (
            <div key={field.key} style={{ marginBottom: 16 }}>
              {field.type === 'select' ? (
                <Form.Item
                  name={field.key}
                  label={getLabelNode(field)}
                  rules={getRule(field)}
                  extra={descNode(field)}
                >
                  <Select
                    options={(field.options || []).map((o) => ({ value: o.value, label: t(o.labelKey) }))}
                    placeholder={t('placeholder_select')}
                  />
                </Form.Item>
              ) : field.type === 'radio' ? (
                <Form.Item
                  name={field.key}
                  label={getLabelNode(field)}
                  extra={descNode(field)}
                >
                  <Radio.Group
                    options={(field.options || []).map((o) => ({ value: o.value, label: t(o.labelKey) }))}
                  />
                </Form.Item>
              ) : field.type === 'boolean' ? (
                <Form.Item
                  name={field.key}
                  label={getLabelNode(field)}
                  valuePropName="checked"
                  extra={descNode(field)}
                >
                  <Switch checkedChildren={t('switchOn')} unCheckedChildren={t('switchOff')} />
                </Form.Item>
              ) : field.type === 'number' ? (
                <Form.Item
                  name={field.key}
                  label={getLabelNode(field)}
                  // 以前这里硬编码 required:true，导致显式声明 required:false 的数字项也顶着红色星号
                  rules={field.required === false ? undefined
                    : [{ required: true, message: t('pleaseInput', { label: getLabel(field) }) }]}
                  extra={descNode(field)}
                >
                  <InputNumber
                    style={{ width: 200 }}
                    min={meta?.num_ranges?.[field.key]?.[0] ?? 0}
                    max={meta?.num_ranges?.[field.key]?.[1]}
                    step={1}
                    addonAfter={field.unitKey ? t(field.unitKey) : undefined}
                  />
                </Form.Item>
              ) : field.type === 'float' ? (
                <Form.Item
                  name={field.key}
                  label={getLabelNode(field)}
                  extra={descNode(field)}
                >
                  <InputNumber
                    style={{ width: 200 }}
                    min={meta?.float_ranges?.[field.key]?.[0] ?? 0.01}
                    max={meta?.float_ranges?.[field.key]?.[1] ?? 1}
                    step={0.05}
                    precision={2}
                    addonAfter={field.unitKey ? t(field.unitKey) : undefined}
                  />
                </Form.Item>
              ) : field.type === 'password' ? (
                <Form.Item
                  name={field.key}
                  label={
                    <Space size={4}>
                      <span>{getLabel(field)}</span>
                      {field.key === 'dashscope_api_key' && apikeyStatus && (
                        apikeyStatus.status === 'env' ? (
                          <Tag color="green" style={{ fontSize: 11, lineHeight: '18px', marginLeft: 4 }}>
                            {t('envVarTag')}
                          </Tag>
                        ) : apikeyStatus.status === 'config' ? (
                          <Tag color="blue" style={{ fontSize: 11, lineHeight: '18px', marginLeft: 4 }}>
                            {t('configTag')}
                          </Tag>
                        ) : (
                          <Tag color="red" style={{ fontSize: 11, lineHeight: '18px', marginLeft: 4 }}>
                            {t('notConfiguredTag')}
                          </Tag>
                        )
                      )}
                    </Space>
                  }
                  extra={descNode(field)}
                >
                  {/* autoComplete=new-password 是各家浏览器都认的“别替我填”信号，lp/1p 标记管密码管理器扩展。
                       缺这层时 Edge 会把登录页存过的账号密码填进 API Key 框，一进页面就挂「1 项未保存」，
                       管理员顺手点保存就把密钥写成登录密码（实测踩过）。 */}
                  <Input.Password
                    autoComplete="new-password"
                    data-lpignore="true"
                    data-1p-ignore="true"
                    data-form-type="other"
                    placeholder={field.placeholderKey ? t(field.placeholderKey) : (apikeyStatus?.configured ? t('placeholder_notCover') : t('placeholder_enterApiKey'))}
                  />
                </Form.Item>
              ) : field.type === 'tags' ? (
                <Form.Item
                  name={field.key}
                  label={getLabelNode(field)}
                  // 必填与否交给字段声明（IP 黑名单要能留空 = 不拦任何人），别再硬编码 required
                  rules={getRule(field)}
                  extra={descNode(field)}
                  getValueFromEvent={(e) => e.target.value}
                >
                  <Input placeholder={field.placeholderKey ? t(field.placeholderKey) : t('placeholder_extensions')} />
                </Form.Item>
              ) : field.type === 'kv' ? (
                <Form.Item
                  name={field.key}
                  label={getLabelNode(field)}
                  extra={
                    <div>
                      {descNode(field)}
                      {field.action === 'news_discover' ? (
                        <div style={{ marginTop: 6 }}>
                          <Button size="small" icon={<SearchOutlined />} loading={newsDiscovering}
                            onClick={(e) => { e.preventDefault(); void runNewsDiscover() }}>
                            {t('newsDiscoverBtn')}
                          </Button>
                        </div>
                      ) : null}
                    </div>
                  }
                >
                  <Input.TextArea
                    autoSize={{ minRows: 4, maxRows: 14 }}
                    wrap="off"
                    spellCheck={false}
                    style={{ fontFamily: 'monospace', fontSize: 12 }}
                    placeholder={field.placeholderKey ? t(field.placeholderKey) : '名称=https://…/rss.xml'}
                  />
                </Form.Item>
              ) : field.type === 'question_types' ? (
                <Form.Item
                  name={field.key}
                  label={getLabelNode(field)}
                  rules={[{ required: true, message: t('pleaseInput', { label: getLabel(field) }) }]}
                  extra={descNode(field)}
                >
                  <QuestionTypeEditor />
                </Form.Item>
              ) : field.type === 'roles' ? (
                <Form.Item
                  name={field.key}
                  label={getLabelNode(field)}
                  extra={descNode(field)}
                >
                  <Checkbox.Group>
                    <Checkbox value={1}>{t('teacher')}</Checkbox>
                    <Checkbox value={2}>{t('student')}</Checkbox>
                  </Checkbox.Group>
                </Form.Item>
              ) : field.type === 'notifications' ? (
                <Form.Item
                  name={field.key}
                  label={getLabelNode(field)}
                  extra={descNode(field)}
                >
                  <Checkbox.Group>
                    {/* 类型清单一律由后端目录下发（meta.notification_types）：
                        以前是前端手抄一份，结果 reward_router 发的 "success" 不在清单里，
                        该类型被白名单判为"未启用"，认可通知永远发不出去。 */}
                    {(meta?.notification_types?.length ? meta.notification_types : NOTIF_TYPE_FALLBACK).map((nt) => (
                      // Tooltip 放在 Checkbox 内部：Checkbox.Group 只读直接子级的 value，
                      // 外面再包一层会让所有勾选项的 value 变成 undefined。
                      <Checkbox key={nt.value} value={nt.value}>
                        <Tooltip title={nt.value === 'care' ? t('notifCareAlwaysOn')
                          : (nt.in_use === false ? t('notifNoCaller') : undefined)}>
                          <span>{NOTIF_LABEL_KEYS[nt.value] ? t(NOTIF_LABEL_KEYS[nt.value]) : nt.value}</span>
                        </Tooltip>
                      </Checkbox>
                    ))}
                  </Checkbox.Group>
                </Form.Item>
              ) : field.type === 'wrong_book_sources' ? (
                <Form.Item
                  name={field.key}
                  label={getLabelNode(field)}
                  extra={descNode(field)}
                >
                  <Checkbox.Group>
                    {/* 考试是错题本的基本盘，勾掉也不生效，直接禁用免得出现「关了却没关」的错觉 */}
                    <Checkbox value="exam" disabled>{t('wbsExam')}</Checkbox>
                    <Checkbox value="practice">{t('wbsPractice')}</Checkbox>
                    <Checkbox value="quick_quiz">{t('wbsQuickQuiz')}</Checkbox>
                    <Checkbox value="class_drill">{t('wbsClassDrill')}</Checkbox>
                    <Checkbox value="course_practice">{t('wbsCoursePractice')}</Checkbox>
                    <Checkbox value="class_ladder">{t('wbsClassLadder')}</Checkbox>
                  </Checkbox.Group>
                </Form.Item>
              ) : field.type === 'tts_voice' ? (
                <Form.Item
                  name={field.key}
                  label={getLabelNode(field)}
                  rules={getRule(field)}
                  extra={descNode(field)}
                >
                  <Select
                    showSearch
                    // 允许按「龙霓曦薇」这类中文名或风格关键词搜，值仍是完整 voice 参数
                    optionFilterProp="label"
                    options={field.autoOption
                      ? [{ label: t('ttsGroupAuto'), options: [{ value: '', label: t('ttsVoiceAuto') }] },
                         ...ttsVoiceOptions]
                      : ttsVoiceOptions}
                    placeholder={t('placeholder_ttsVoice')}
                    notFoundContent={ttsVoiceOptions.length ? t('ttsNoMatch') : t('ttsVoicesLoading')}
                  />
                </Form.Item>
              ) : field.type === 'model_select' ? (
                <Form.Item
                  name={field.key}
                  label={getLabelNode(field)}
                  rules={getRule(field)}
                  extra={descNode(field)}
                >
                  <SuggestionInput
                    options={modelOptionsFor(field.optionsKind)}
                    placeholder={t('placeholder_modelSelect')}
                  />
                </Form.Item>
              ) : field.type === 'image_size' ? (
                <Form.Item
                  name={field.key}
                  label={getLabelNode(field)}
                  rules={getRule(field)}
                  extra={descNode(field)}
                >
                  <SuggestionInput
                    options={imageSizeOptions}
                    placeholder={t('placeholder_imageSize')}
                  />
                </Form.Item>
              ) : field.type === 'tags_select' ? (
                <Form.Item
                  name={field.key}
                  label={getLabelNode(field)}
                  rules={getRule(field)}
                  extra={descNode(field)}
                >
                  <TagListInput
                    presets={field.presets ?? meta?.presets?.[field.key]}
                    placeholder={field.placeholderKey ? t(field.placeholderKey) : t('placeholder_tagsSelect')}
                    max={meta?.strlist_keys?.[field.key]}
                    normalize={field.extMode ? normalizeExt : undefined}
                    hintInvalid={field.extMode ? t('errExtFormat') : undefined}
                    hintMax={t('errListMax', { n: meta?.strlist_keys?.[field.key] ?? '' })}
                    lockedCounts={field.key === 'SUBJECTS' ? subjectCourseCounts : undefined}
                    lockedHint={t('errSubjectHasCourses')}
                    lockedSummary={t('subjectLockedSummary')}
                  />
                </Form.Item>
              ) : field.type === 'duration' ? (
                <Form.Item
                  name={field.key}
                  label={getLabelNode(field)}
                  rules={getRule(field)}
                  extra={descNode(field)}
                >
                  <DurationPicker
                    placeholder={field.placeholderKey ? t(field.placeholderKey) : t('placeholder_duration')}
                    hintInvalid={t('errDurationRange', { min: 1, max: 30 })}
                  />
                </Form.Item>
              ) : field.type === 'combobox' ? (
                <Form.Item
                  name={field.key}
                  label={getLabelNode(field)}
                  rules={getRule(field)}
                  extra={descNode(field)}
                >
                  <SuggestionInput
                    options={(field.presets || []).map((v) => ({ value: v, label: v }))}
                    placeholder={field.placeholderKey ? t(field.placeholderKey) : t('placeholder_endpoint')}
                  />
                </Form.Item>
              ) : field.type === 'tts_model' ? (
                <Form.Item
                  name={field.key}
                  label={getLabelNode(field)}
                  rules={getRule(field)}
                  extra={descNode(field)}
                >
                  <Select
                    options={ttsModels.map((m) => ({
                      value: m.id,
                      label: `${m.label}（${m.voice_count} 个音色${m.is_default ? ' · 默认' : ''}）— ${m.note}`,
                    }))}
                    placeholder={t('placeholder_ttsModel')}
                  />
                </Form.Item>
              ) : (
                <Form.Item
                  name={field.key}
                  label={getLabelNode(field)}
                  rules={getRule(field)}
                  extra={descNode(field)}
                >
                  <Input
                    placeholder={field.placeholderKey ? t(field.placeholderKey) : undefined}
                    maxLength={meta?.str_limits?.[field.key]}
                  />
                </Form.Item>
              )}
            </div>
    )
    return (
      <div key={group} id={SECTION_DOM_ID + group} style={{ marginBottom: 28, scrollMarginTop: 8 }}>
        <Title level={5} style={{ margin: '0 0 0', display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
          {t(SECTION_TITLES[group])}
          {secDirty ? (
            <Tag color="blue" style={{ fontSize: 11, lineHeight: '18px', marginInlineEnd: 0 }}>
              {t('secUnsaved', { n: secDirty })}
            </Tag>
          ) : null}
          <Text type="secondary" style={{ fontSize: 12, fontWeight: 400 }}>
            {t('sectionFieldCount', { n: fields.length })}
          </Text>
        </Title>
        <div style={{ borderTop: '1px solid var(--border-color)', paddingTop: 14, marginTop: 10 }}>
          {group === 'ollama' && ollamaModelMismatch.length > 0 && (
            <Alert
              type="error"
              showIcon
              style={{ marginBottom: 12 }}
              message={t('ollamaModelMismatch', { models: ollamaModelMismatch.join('，') })}
            />
          )}
          {group === 'openmaic' && <OpenmaicEngineStatus />}
          {basicFields.map(renderFieldBox)}
          {/* 登录闸门：三项合成一张卡片，共用一条说明 */}
          {gateFields.length > 0 && (
            <div style={{ marginBottom: 18, padding: '12px 14px', border: '1px solid var(--border-color)', borderRadius: 8 }}>
              <div style={{ fontSize: 13, fontWeight: 500, marginBottom: 2 }}>{t('loginGateTitle')}</div>
              <div style={{ fontSize: 12, color: 'var(--text-tertiary)', marginBottom: 10, lineHeight: 1.6 }}>{t('loginGateDesc')}</div>
              <div style={{ display: 'flex', gap: 32, flexWrap: 'wrap' }}>
                {gateFields.map((f) => (
                  <Form.Item
                    key={f.key}
                    name={f.key}
                    valuePropName="checked"
                    label={t(f.labelKey)}
                    labelCol={{ flex: '0 0 auto' }}
                    wrapperCol={{ flex: '0 0 auto' }}
                    colon={false}
                    style={{ marginBottom: 0, marginRight: 8 }}
                  >
                    <Switch checkedChildren={t('switchOn')} unCheckedChildren={t('switchOff')} />
                  </Form.Item>
                ))}
              </div>
            </div>
          )}
              {advFields.length > 0 && (
            <>
              <div
                onClick={() => setAdvPanel((prev) => ({ ...prev, [group]: !advShown }))}
                style={{ cursor: 'pointer', userSelect: 'none', display: 'flex', alignItems: 'center', gap: 6, margin: '2px 0 12px', fontSize: 12, color: 'var(--text-secondary)' }}
              >
                <DownOutlined style={{ fontSize: 10, transition: 'transform .2s', transform: advShown ? 'none' : 'rotate(-90deg)' }} />
                {t('advancedParams', { n: advFields.length })}
              </div>
              {/* 只藏视觉、不卸载：Form.Item 一旦卸载，提交时这些项的值就没了 */}
              <div style={{ display: advShown ? 'block' : 'none' }}>{advFields.map(renderFieldBox)}</div>
            </>
          )}
          {bucketOrder.map((b) => {
            const list = bucketMap[b]
            const open = bucketOpen(b)
            const summary = bucketSummary(list)
            return (
              <div key={b} style={{ marginBottom: 12 }}>
                <div
                  onClick={() => setBucketPanel((prev) => ({ ...prev, [group + ':' + b]: !open }))}
                  style={{ cursor: 'pointer', userSelect: 'none', display: 'flex', alignItems: 'center', gap: 8, marginBottom: 6, fontSize: 12, color: 'var(--text-secondary)' }}
                >
                  <DownOutlined style={{ fontSize: 10, transition: 'transform .2s', transform: open ? 'none' : 'rotate(-90deg)' }} />
                  <span style={{ fontWeight: 500 }}>{t(b)}</span>
                  <Text style={{ fontSize: 12 }}>{t('sectionFieldCount', { n: list.length })}</Text>
                  {!open && summary && (
                    <Text type="secondary" style={{ fontSize: 12 }}>
                      {summary}
                    </Text>
                  )}
                </div>
                {/* 同样只藏视觉、不卸载，否则收起的分类里的值会在保存时丢掉 */}
                <div
                  style={{
                    display: open ? 'block' : 'none',
                    padding: '12px 14px 0',
                    border: '1px solid var(--border-color)',
                    borderRadius: 8,
                  }}
                >
                  {list.map(renderFieldBox)}
                </div>
              </div>
            )
          })}
          {group === 'explore' && (
            <div style={{ marginTop: 16, borderTop: '1px solid var(--border-color)', paddingTop: 10 }}>
              <div style={{ fontSize: 12, color: 'var(--text-secondary)', marginBottom: 8 }}>{t('assetPanelTitle')}</div>
              <StoragePanel />
            </div>
          )}
          {group === 'models' && (
            <div style={{ gridColumn: '1 / -1', display: 'flex', alignItems: 'center', gap: 12, flexWrap: 'wrap', marginTop: 4 }}>
              <Tooltip title={t('modelTestHint')}>
                <Button size="small" loading={modelTesting} onClick={async () => {
                  setModelTesting(true); setModelTestResult(null)
                  try {
                    const { data } = await apiClient.post('/api/config/model-test', null, { timeout: SELF_TEST_TIMEOUT })
                    setModelTestResult(data)
                  } catch (e: any) {
                    setModelTestResult({ ok: false, error: selfTestErr(e) })
                  } finally { setModelTesting(false) }
                }}>{t('modelTestBtn')}</Button>
              </Tooltip>
              {modelTestResult && (
                <Alert
                  style={{ width: '100%', marginTop: 4 }}
                  type={modelTestResult.ok ? (modelTestResult.fallback_used ? 'warning' : 'success') : 'error'}
                  showIcon
                  title={modelTestResult.ok
                    ? t('modelTestOk', { host: modelTestResult.host, reply: modelTestResult.reply, ms: modelTestResult.cost_ms })
                    : t('modelTestFail', { err: modelTestResult.error })}
                  description={(
                    <div style={{ fontSize: 12 }}>
                      {modelTestResult.fallback_used && (
                        <div>{t('modelTestFallback', { host: modelTestResult.host })}</div>
                      )}
                      {(modelTestResult.results || []).map(r => (
                        <div key={r.base}>
                          {r.ok
                            ? t('modelTestBaseOk', { host: r.host, ms: r.cost_ms })
                            : t('modelTestBaseFail', { host: r.host, err: r.error })}
                          {r.primary ? '（' + t('modelTestPrimary') + '）' : '（' + t('modelTestBackup') + '）'}
                        </div>
                      ))}
                    </div>
                  )}
                />
              )}
            </div>
          )}
          {/* 本地引擎自检：ctx / keep_alive 是 Ollama 服务端配置，页面必须让人看见实际值，
              否则"改了模型名却还在跑旧模型/旧上下文"这类问题无从发现 */}
          {group === 'ollama' && (
            <div style={{ gridColumn: '1 / -1', display: 'flex', alignItems: 'center', gap: 12, flexWrap: 'wrap', marginTop: 4 }}>
              {/* 指引与能力矩阵：默认折叠省屏；仅"本地模式＋引擎不可达"这种会全挂的
                  危险组合才自动展开，管理员不会错过 */}
              <Collapse
                ghost
                size="small"
                style={{ width: '100%' }}
                defaultActiveKey={ollamaReach && !ollamaReach.ok && aiModeWatch === 'local' ? ['guide'] : []}
                items={[{
                  key: 'guide',
                  label: t('ollamaGuideTitle'),
                  children: (
                    <div style={{ display: 'grid', gap: 8 }}>
                      {ollamaReach && !ollamaReach.ok && (
                        <Alert
                          type={aiModeWatch === 'local' ? 'error' : aiModeWatch === 'hybrid' ? 'warning' : 'info'}
                          showIcon
                          message={t('ollamaMissingTitle')}
                          description={(
                            <div style={{ fontSize: 12, lineHeight: 1.8 }}>
                              <div>{aiModeWatch === 'local' ? t('ollamaMissingLocal') : aiModeWatch === 'hybrid' ? t('ollamaMissingHybrid') : t('ollamaMissingCloud')}</div>
                              <div style={{ color: 'var(--text-secondary)' }}>{t('ollamaInstallSteps')}（{ollamaReach.error || '-'}）</div>
                            </div>
                          )}
                        />
                      )}
                      <Alert
                        type="info"
                        showIcon
                        message={t('ollamaCapTitle')}
                        description={(
                          <div style={{ fontSize: 12, lineHeight: 1.9 }}>
                            <div>{t('ollamaCapLocal')}</div>
                            <div>{t('ollamaCapCloud')}</div>
                            <div>{t('ollamaCapBypass')}</div>
                            <div>{t('ollamaCapQuality')}</div>
                          </div>
                        )}
                      />
                    </div>
                  ),
                }]}
              />
              <Button size="small" loading={ollamaChecking} onClick={async () => {
                setOllamaChecking(true); setOllamaStatus(null)
                try {
                  const { data } = await apiClient.get('/api/config/ollama-status', { params: { refresh: true }, timeout: 15000 })
                  setOllamaStatus(data)
                  // 检测 = 刷新：ollama pull 完的新模型马上进三个本地模型下拉
                  if (data?.ok) loadModelOptions()
                } catch (e: any) {
                  setOllamaStatus({ ok: false, error: selfTestErr(e) })
                } finally { setOllamaChecking(false) }
              }}>{t('ollamaCheckBtn')}</Button>
              <Text type="secondary" style={{ fontSize: 12 }}>{t('ollamaCheckHint')}</Text>
              {ollamaStatus && (
                <Alert
                  style={{ width: '100%', marginTop: 4 }}
                  type={ollamaStatus.ok ? (ollamaStatus.active ? 'success' : 'warning') : 'error'}
                  showIcon
                  title={ollamaStatus.ok
                    ? (ollamaStatus.active
                        ? t('ollamaOk', { base: ollamaStatus.base, ms: ollamaStatus.latency_ms, n: (ollamaStatus.models || []).length })
                        : t('ollamaReachableButIdle'))
                    : t('ollamaFail', { err: ollamaStatus.error })}
                  description={ollamaStatus.ok && (
                    <div style={{ fontSize: 12 }}>
                      <div style={{ margin: '2px 0 4px' }}>
                        {(ollamaStatus.models || []).map((m: string) => <Tag key={m}>{m}</Tag>)}
                      </div>
                      {(ollamaStatus.live?.models || []).map((m: any) => (
                        <div key={m.name}>{t('ollamaLoaded', { name: m.name, ctx: m.context, mb: m.size_mb })}</div>
                      ))}
                      {ollamaStatus.config?.AI_MODE === 'local' && (
                        <div style={{ marginTop: 2, color: 'var(--text-secondary)' }}>{t('ollamaLocalNotice')}</div>
                      )}
                    </div>
                  )}
                />
              )}
            </div>
          )}
          {group === 'knowledgebase' && (
            <div style={{ gridColumn: '1 / -1', display: 'flex', alignItems: 'center', gap: 12, flexWrap: 'wrap', marginTop: 4 }}>
              {aiModeWatch === 'local' && (
                <Alert
                  style={{ width: '100%' }}
                  type="warning"
                  showIcon
                  message={t('kbLocalModeNotice')}
                />
              )}
              <Button size="small" loading={kbTesting} onClick={async () => {
                setKbTesting(true); setKbTestResult(null)
                try {
                  const { data } = await apiClient.post('/api/config/kb-test', null, { timeout: SELF_TEST_TIMEOUT })
                  setKbTestResult(data)
                } catch (e: any) {
                  setKbTestResult({ ok: false, error: selfTestErr(e) })
                } finally { setKbTesting(false) }
              }}>{t('kbTestBtn')}</Button>
              <Text type="secondary" style={{ fontSize: 12 }}>{t('kbTestHint')}</Text>
              {kbTestResult && (
                <Alert
                  style={{ width: '100%', marginTop: 4 }}
                  type={kbTestResult.ok ? 'success' : 'error'}
                  showIcon
                  title={kbTestResult.ok
                    ? t('kbTestOk', { n: kbTestResult.total, ms: kbTestResult.cost_ms })
                    : t('kbTestFail', { err: kbTestResult.error })}
                  description={kbTestResult.ok && kbTestResult.sample?.length ? (
                    <span style={{ fontSize: 12 }}>
                      {t('kbTestSample')}：{kbTestResult.sample.map((x) => `《${x.doc_name}》(${x.score})`).join('、')}
                    </span>
                  ) : undefined}
                />
              )}
            </div>
          )}
          {/* 生图自检：配置填完就该当场知道对不对，而不是等教师出题时才发现配图全空 */}
          {group === 'imagegen' && (
            <div style={{ gridColumn: '1 / -1', display: 'flex', alignItems: 'center', gap: 12, flexWrap: 'wrap', marginTop: 4 }}>
              <Tooltip title={t('imageTestHint')}>
                <Button size="small" loading={imageTesting} onClick={async () => {
                  setImageTesting(true); setImageTestResult(null)
                  try {
                    const { data } = await apiClient.post('/api/config/image-test', null, { timeout: SELF_TEST_TIMEOUT })
                    setImageTestResult(data)
                  } catch (e: any) {
                    setImageTestResult({ ok: false, error: selfTestErr(e) })
                  } finally { setImageTesting(false) }
                }}>{t('imageTestBtn')}</Button>
              </Tooltip>
              <Text type="secondary" style={{ fontSize: 12 }}>{t('selfTestCostHint')}</Text>
              {imageTestResult && (
                <Alert
                  style={{ width: '100%', marginTop: 4 }}
                  type={imageTestResult.ok ? 'success' : 'error'}
                  showIcon
                  title={imageTestResult.ok
                    ? t('imageTestOk', { model: imageTestResult.model, ms: imageTestResult.cost_ms })
                    : t('imageTestFail', { err: imageTestResult.error })}
                  description={(
                    <div style={{ fontSize: 12 }}>
                      {/* 配置值与实际发送值分开显示：auto 表示不传、跨端点会回落，这是过去最难自查的不一致 */}
                      <div>{t('imageTestDetail', {
                        endpoint: imageTestResult.endpoint || '-',
                        configured: imageTestResult.size_configured || '-',
                        sent: imageTestResult.size_sent || '-',
                      })}</div>
                      {imageTestResult.size_note && imageTestResult.size_note !== imageTestResult.size_sent && (
                        <div>{t('imageTestSizeNote', { note: imageTestResult.size_note })}</div>
                      )}
                      {imageTestResult.url && (
                        <a href={imageTestResult.url} target="_blank" rel="noreferrer">{t('imageTestView')}</a>
                      )}
                    </div>
                  )}
                />
              )}
            </div>
          )}
          {/* 语音合成自检：回传可播放音频，管理员当场听音色，比看参数有用 */}
          {group === 'tts' && (
            <div style={{ gridColumn: '1 / -1', display: 'flex', alignItems: 'center', gap: 12, flexWrap: 'wrap', marginTop: 4 }}>
              <Tooltip title={t('ttsTestHint')}>
                <Button size="small" loading={ttsTesting} onClick={async () => {
                  setTtsTesting(true); setTtsTestResult(null)
                  try {
                    const { data } = await apiClient.post('/api/config/tts-test', null, { timeout: SELF_TEST_TIMEOUT })
                    setTtsTestResult(data)
                  } catch (e: any) {
                    setTtsTestResult({ ok: false, error: selfTestErr(e) })
                  } finally { setTtsTesting(false) }
                }}>{ttsTestResult?.ok ? t('ttsTestBtnAgain') : t('ttsTestBtn')}</Button>
              </Tooltip>
              <Text type="secondary" style={{ fontSize: 12 }}>{t('selfTestCostHint')}</Text>
              {ttsTestResult && (
                <Alert
                  style={{ width: '100%', marginTop: 4 }}
                  type={ttsTestResult.ok ? 'success' : 'error'}
                  showIcon
                  title={ttsTestResult.ok
                    ? t('ttsTestOk', { voice: ttsTestResult.voice, ms: ttsTestResult.cost_ms })
                    : t('ttsTestFail', { err: ttsTestResult.error })}
                  description={(
                    <div style={{ fontSize: 12 }}>
                      <div>{t('ttsTestDetail', { model: ttsTestResult.model || '-' })}</div>
                      {/* 配置里写的音色和实际用的音色不一致 = 音色与模型错配，已自动回落 */}
                      {ttsTestResult.voice_configured && ttsTestResult.voice !== ttsTestResult.voice_configured && (
                        <div>{t('ttsTestMismatch', { configured: ttsTestResult.voice_configured })}</div>
                      )}
                      {ttsTestResult.ok && ttsTestResult.url && (
                        <audio controls src={authedFileUrl(ttsTestResult.url)} style={{ width: '100%', marginTop: 6 }} />
                      )}
                      {/* 失败时把技术原文留给管理员排查（点名页同样失败只显示上面那句人话） */}
                      {!ttsTestResult.ok && ttsTestResult.error_detail && (
                        <div style={{ marginTop: 2, opacity: 0.75 }}>{ttsTestResult.error_detail}</div>
                      )}
                    </div>
                  )}
                />
              )}
            </div>
          )}
        </div>
      </div>
    )
  }

  return (
    <div>
      <PageHeader
        icon={<SettingOutlined />}
        title={t('systemConfig')}
        subtitle={t('systemConfigSubtitle')}
        extra={(
          <Tooltip title={t('clearTempFiles')}>
            <Button icon={<DeleteOutlined />} onClick={handleCleanupCache} aria-label={t('clearTempFiles')} />
          </Tooltip>
        )}
      />

      <Card style={{ borderRadius: 8 }}>

        {apikeyStatus && !apikeyStatus.configured && (
          <Alert
            title={t('apiKeyNotConfigured')}
            description={
              <span>
                {apikeyStatus.hint}。{t('apiKeyHint')}
                {user?.role === 'admin' && t('apiKeyEnvHint')}
              </span>
            }
            type="warning"
            showIcon
            icon={<WarningOutlined />}
            style={{ marginBottom: 16 }}
            action={
              <Button size="small" onClick={() => setActiveTab('global')}>
                {t('goConfig')}
              </Button>
            }
          />
        )}

        <Tabs
          activeKey={activeTab}
          onChange={setActiveTab}
          items={[
          {
            key: 'global',
            label: <span><ControlOutlined /> {t('tabGlobal')}</span>,
            children: (
            <Spin spinning={loading}>
              {/* 搜索：按名称 / 键名 / 说明过滤，没有命中的小节与分区自动收起 */}
              <Space style={{ marginBottom: 12 }} wrap>
                <Input
                  allowClear
                  prefix={<SearchOutlined />}
                  placeholder={t('searchConfig')}
                  value={query}
                  onChange={(e) => setQuery(e.target.value)}
                  style={{ width: 320 }}
                />
                <Text type="secondary" style={{ fontSize: 12 }}>
                  {q
                    ? t('matchedN', { n: hitCount, total: GLOBAL_CONFIG_FIELDS.length })
                    : t('totalSections', { zones: CONFIG_ZONES.length, sections: TOTAL_SECTIONS, fields: GLOBAL_CONFIG_FIELDS.length })}
                </Text>
                <Checkbox checked={showAdvanced} onChange={(e) => setShowAdvanced(e.target.checked)}>
                  <Text style={{ fontSize: 12 }}>{t('showAdvanced')}</Text>
                </Checkbox>
              </Space>

              <Form
                form={form}
                layout="horizontal"
                labelCol={{ flex: '0 0 180px' }}
                wrapperCol={{ flex: '1 1 auto' }}
                labelAlign="left"
                colon={false}
                onValuesChange={handleValuesChange}
              >
                <div style={{ display: 'flex', alignItems: 'flex-start', gap: 24 }}>
                  {/* 左栏：分区 → 小节。点击即换右侧内容，未保存的小节挂一个计数点 */}
                  <div style={{ position: 'sticky', top: 0, flex: '0 0 220px', width: 220, maxHeight: 'calc(100vh - 220px)', overflowY: 'auto', paddingTop: 4 }}>
                    <Text type="secondary" style={{ fontSize: 11 }}>{t('navTitle')}</Text>
                    {visibleZones.map((zone) => (
                      <div key={zone.id} style={{ marginTop: 12 }}>
                        <div style={{ fontSize: 12, fontWeight: 600, color: 'var(--text-primary)', marginBottom: 4, paddingLeft: 8, whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis' }}>
                          {t(zone.titleKey)}
                        </div>
                        {zone.sections.map((sec) => {
                          const dirtyN = GLOBAL_CONFIG_FIELDS.filter((f) => f.group === sec && dirty.includes(f.key)).length
                          const on = activeSec === sec && !q
                          return (
                            <div
                              key={sec}
                              onClick={() => selectSection(sec)}
                              style={{
                                fontSize: 12,
                                lineHeight: '26px',
                                padding: '0 8px',
                                cursor: 'pointer',
                                borderRadius: 4,
                                display: 'flex',
                                alignItems: 'center',
                                gap: 6,
                                whiteSpace: 'nowrap',
                                color: on ? 'var(--primary-color)' : 'var(--text-secondary)',
                                background: on ? 'color-mix(in srgb, var(--primary-color) 10%, transparent)' : 'transparent',
                                fontWeight: on ? 600 : 400,
                              }}
                            >
                              <span style={{ overflow: 'hidden', textOverflow: 'ellipsis' }}>{t(SECTION_TITLES[sec])}</span>
                              {dirtyN > 0 && (
                                <span style={{ marginLeft: 'auto', minWidth: 16, height: 16, lineHeight: '16px', borderRadius: 8, background: '#faad14', color: '#fff', fontSize: 10, textAlign: 'center', padding: '0 4px' }}>
                                  {dirtyN}
                                </span>
                              )}
                            </div>
                          )
                        })}
                      </div>
                    ))}
                    {!visibleZones.length && (
                      <div style={{ fontSize: 12, color: 'var(--text-tertiary)', marginTop: 8 }}>{t('noMatch')}</div>
                    )}
                  </div>

                  <div id="cfg-content-top" style={{ flex: 1, minWidth: 0, maxWidth: 720 }}>
                    {!q && activeZone && (
                      <div style={{ margin: '0 0 12px', fontSize: 12, color: 'var(--text-tertiary)', lineHeight: 1.7 }}>
                        <span style={{ color: 'var(--text-secondary)', fontWeight: 500 }}>{t(activeZone.titleKey)}</span>
                        <span style={{ margin: '0 6px' }}>·</span>
                        {t(activeZone.descKey)}
                      </div>
                    )}
                    {/* 所有小节常驻挂载，只切 display：卸载 Form.Item 会丢值。
                        搜索时跨小节平铺命中项，平时只显示左栏选中的那一节。 */}
                    {visibleZones.map((zone) => (
                      <div key={zone.id}>
                        {zone.sections.map((sec) => (
                          <div key={sec} style={{ display: q || sec === activeSec ? 'block' : 'none' }}>
                            {renderGroup(sec)}
                          </div>
                        ))}
                      </div>
                    ))}
                    {/* 兜底：后端有、但本表单没给表单项的配置键 —— 防止再出现"改了页面上看不到的参数" */}
                    {!q && (
                      <div style={{ marginTop: 8, borderTop: '1px dashed var(--border-color-secondary)', paddingTop: 10 }}>
                        <div
                          onClick={() => setAdvOpen((v) => !v)}
                          style={{ cursor: 'pointer', userSelect: 'none', fontSize: 12 }}
                        >
                          <DownOutlined
                            style={{ fontSize: 10, marginRight: 8, color: 'var(--text-tertiary)', transition: 'transform .2s', transform: advOpen ? 'none' : 'rotate(-90deg)' }}
                          />
                          {unknownKeys.length
                            ? <Text type="warning">{t('unknownKeys', { n: unknownKeys.length })}</Text>
                            : <Text type="secondary">{t('unknownKeysOk', { n: GLOBAL_CONFIG_FIELDS.length })}</Text>}
                          {notServedKeys.length > 0 && (
                            <Text type="warning" style={{ marginLeft: 8 }}>
                              {t('notServedKeys', { n: notServedKeys.length })}
                            </Text>
                          )}
                        </div>
                        {advOpen && notServedKeys.length > 0 && (
                          <div style={{ marginTop: 6 }}>
                            <Text type="warning" style={{ fontSize: 12 }}>{t('notServedKeysHint')}</Text>
                            <pre style={{ fontSize: 12, margin: '6px 0 0', padding: 8, borderRadius: 4, background: 'var(--bg-layout)', maxHeight: 160, overflow: 'auto' }}>
                              {notServedKeys.join('\n')}
                            </pre>
                          </div>
                        )}
                        {advOpen && (
                          <div style={{ marginTop: 6 }}>
                            <Text type="secondary" style={{ fontSize: 12 }}>{t('unknownKeysHint')}</Text>
                            {unknownKeys.length > 0 && (
                              <pre style={{ fontSize: 12, margin: '6px 0 0', padding: 8, borderRadius: 4, background: 'var(--bg-layout)', maxHeight: 200, overflow: 'auto' }}>
                                {unknownKeys.map((k) => `${k} = ${JSON.stringify(config[k])}`).join('\n')}
                              </pre>
                            )}
                          </div>
                        )}
                      </div>
                    )}
                  </div>
                </div>

                {/* 底部常驻操作栏：改了几项、保存、放弃修改、重新加载 */}
                <div
                  style={{
                    position: 'sticky', bottom: 0, zIndex: 20, marginTop: 8, padding: '10px 0',
                    background: 'var(--bg-container)', borderTop: '1px solid var(--border-color-secondary)',
                    display: 'flex', alignItems: 'center', gap: 12, flexWrap: 'wrap',
                  }}
                >
                  <Tag
                    color={dirty.length ? 'orange' : 'default'}
                    style={{ marginInlineEnd: 0, cursor: dirty.length ? 'pointer' : 'default' }}
                    onClick={() => { if (dirty.length) showDirtyList() }}
                  >
                    {dirty.length ? t('unsavedCount', { n: dirty.length }) : t('noChanges')}
                  </Tag>
                  <Button type="primary" icon={<SaveOutlined />} loading={saving} disabled={!dirty.length} onClick={handleSave}>
                    {t('saveConfig')}
                  </Button>
                  <Button icon={<RollbackOutlined />} disabled={!dirty.length} onClick={handleDiscard}>
                    {t('discard')}
                  </Button>
                  <Button icon={<ReloadOutlined />} onClick={handleReload}>
                    {t('reload')}
                  </Button>
                  <Text type="secondary" style={{ fontSize: 12, marginLeft: 'auto' }}>{t('effectNote')}</Text>
                </div>
              </Form>
            </Spin>
            ),
          },
          {
            key: 'skills',
            label: <span><AppstoreOutlined /> {t('tabSkills')}</span>,
            children: (
            <SkillManagePanel />
            ),
          },
          {
            key: 'upgrade',
            label: <span><CloudUploadOutlined /> {t('tabVersion')}</span>,
            children: (
            <UpgradePanel />
            ),
          },
          {
            // 单独一个 tab：整站数据备份 + 配置恢复放在一起，升级前后都从这里进
            key: 'backup',
            label: <span><HistoryOutlined /> {t('backupTab')}</span>,
            children: (
            <BackupPanel />
            ),
          },
          ]}
        />
      </Card>
    </div>
  )
}

export default SystemConfigPage
