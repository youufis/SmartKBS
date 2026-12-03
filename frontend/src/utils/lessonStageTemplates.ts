/** 本节课环节模板：覆盖全部学科（按学科关键字匹配，未识别学科走通用六环节） */
export type StageType = 'intro' | 'teach' | 'practice' | 'interact' | 'discuss' | 'summary' | 'homework' | 'custom'

export interface StageSeed {
  type: StageType
  name: string
  minutes: number
}

export const STAGE_TYPE_META: Record<StageType, { emoji: string; label: string }> = {
  intro: { emoji: '▶️', label: '导入' },
  teach: { emoji: '📖', label: '新授' },
  practice: { emoji: '✏️', label: '练习' },
  interact: { emoji: '🎯', label: '互动' },
  discuss: { emoji: '💬', label: '讨论' },
  summary: { emoji: '📌', label: '小结' },
  homework: { emoji: '📝', label: '作业' },
  custom: { emoji: '🧩', label: '自定义' },
}

const T = (type: StageType, name: string, minutes: number): StageSeed => ({ type, name, minutes })

/** 通用六环节（任何学科最终都能落到这里） */
const GENERIC: StageSeed[] = [
  T('intro', '导入', 3), T('teach', '新授', 12), T('practice', '练习', 10),
  T('interact', '互动', 5), T('summary', '小结', 3), T('homework', '作业', 12),
]

const CHINESE: StageSeed[] = [
  T('intro', '导入', 3), T('teach', '初读感知', 8), T('teach', '精读研读', 15),
  T('discuss', '表达交流', 8), T('summary', '小结', 3), T('homework', '作业', 12),
]

const FOREIGN: StageSeed[] = [
  T('intro', '导入 Warm-up', 3), T('teach', 'Reading 读', 12), T('practice', 'Practice 练', 10),
  T('discuss', 'Speaking 说', 8), T('summary', '小结 Summary', 3), T('homework', '作业 Homework', 12),
]

const MATH: StageSeed[] = [
  T('intro', '导入', 3), T('teach', '探究新知', 12), T('teach', '例题精讲', 10),
  T('practice', '练习检测', 10), T('summary', '小结', 3), T('homework', '作业', 12),
]

const SCIENCE: StageSeed[] = [
  T('intro', '导入', 3), T('teach', '实验探究', 12), T('discuss', '现象解释', 8),
  T('practice', '练习检测', 10), T('summary', '小结', 4), T('homework', '作业', 12),
]

const PRIMARY_SCIENCE: StageSeed[] = [
  T('intro', '情境导入', 3), T('teach', '观察与实验', 12), T('discuss', '研讨交流', 8),
  T('practice', '练习巩固', 8), T('summary', '小结', 3), T('homework', '拓展任务', 8),
]

const HUMANITIES: StageSeed[] = [
  T('intro', '导入', 3), T('teach', '情境研读', 12), T('discuss', '议题探究', 10),
  T('discuss', '交流展示', 8), T('summary', '小结', 3), T('homework', '作业', 10),
]

const IT: StageSeed[] = [
  T('intro', '导入', 3), T('teach', '新授演示', 12), T('practice', '上机练习', 12),
  T('interact', '互动检测', 5), T('summary', '小结', 3), T('homework', '作业', 10),
]

const PE: StageSeed[] = [
  T('intro', '热身', 6), T('teach', '技能讲解', 8), T('practice', '分组练习', 12),
  T('interact', '对抗练习', 10), T('summary', '放松拉伸', 4), T('custom', '课堂小结', 3),
]

const MUSIC: StageSeed[] = [
  T('intro', '导入', 3), T('teach', '欣赏感知', 10), T('teach', '技法讲解', 8),
  T('practice', '实践创编', 12), T('discuss', '展示点评', 6), T('summary', '小结', 3),
]

const ART: StageSeed[] = [
  T('intro', '导入', 3), T('teach', '欣赏感知', 8), T('teach', '技法示范', 8),
  T('practice', '实践创作', 15), T('discuss', '展示点评', 6), T('summary', '小结', 3),
]

const CALLIGRAPHY: StageSeed[] = [
  T('intro', '导入', 3), T('teach', '欣赏名帖', 8), T('teach', '技法示范', 8),
  T('practice', '临写练习', 15), T('discuss', '展示点评', 6), T('summary', '小结', 3),
]

const LABOR: StageSeed[] = [
  T('intro', '情境导入', 3), T('teach', '示范讲解', 8), T('practice', '动手实践', 20),
  T('discuss', '展示交流', 6), T('summary', '总结反思', 3), T('homework', '课后实践', 5),
]

const PSYCH: StageSeed[] = [
  T('intro', '暖身活动', 3), T('teach', '活动体验', 12), T('discuss', '分享讨论', 10),
  T('teach', '方法学习', 8), T('summary', '小结', 3), T('homework', '延伸练习', 5),
]

const PRACTICE: StageSeed[] = [
  T('intro', '情境导入', 3), T('teach', '任务发布', 6), T('practice', '小组实践', 20),
  T('discuss', '成果展示', 8), T('summary', '总结反思', 3), T('homework', '拓展任务', 5),
]

/** 学科关键字 → 模板。包含匹配（"高中信息技术" 命中 "信息技术"），先长后短。 */
const BY_SUBJECT: { match: string[]; seeds: StageSeed[] }[] = [
  { match: ['语文', '汉语', '汉语言'], seeds: CHINESE },
  { match: ['英语', '日语', '俄语', '德语', '法语', '西班牙语', '外语'], seeds: FOREIGN },
  { match: ['数学'], seeds: MATH },
  { match: ['物理', '化学', '生物', '科学'], seeds: SCIENCE },
  { match: ['小学科学'], seeds: PRIMARY_SCIENCE },
  { match: ['道德与法治', '政治', '思想品德', '思想政治', '历史', '地理', '社会'], seeds: HUMANITIES },
  { match: ['信息技术', '信息科技', '通用技术', '计算机', '人工智能'], seeds: IT },
  { match: ['体育', '健康'], seeds: PE },
  { match: ['音乐'], seeds: MUSIC },
  { match: ['美术', '艺术'], seeds: ART },
  { match: ['书法'], seeds: CALLIGRAPHY },
  { match: ['劳动'], seeds: LABOR },
  { match: ['心理'], seeds: PSYCH },
  { match: ['综合实践', '研学', '地方课程', '校本'], seeds: PRACTICE },
]

export function stageSeedsFor(subject: string): StageSeed[] {
  const s = String(subject || '').trim()
  if (s) {
    // 先按「最长关键字」匹配：'小学科学' 先于 '科学'，避免被宽泛词抢走
    const hit = BY_SUBJECT
      .flatMap((row) => row.match.map((m) => ({ m, seeds: row.seeds })))
      .sort((a, b) => b.m.length - a.m.length)
      .find((x) => s.includes(x.m))
    if (hit) return hit.seeds.map((x) => ({ ...x }))
  }
  return GENERIC.map((x) => ({ ...x }))
}

/** 条目类型图标（平台对象走 RESOURCE_ICON_MAP，本地类型给 emoji） */
export const LOCAL_TYPE_EMOJI: Record<string, string> = {
  link: '🔗', note: '📝', activity: '🎯', manual: '☑️',
}
