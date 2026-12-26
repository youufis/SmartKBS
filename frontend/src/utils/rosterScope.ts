/**
 * 结果名册的年级/班级归一化与筛选。
 *
 * 各结果接口的班级字段口径并不一致：考试已交名单常是「高一1班」，缺考名单
 * 与练习/测验名册里的班级却可能是裸数字「1」；历史数据还可能出现「1班」「01」。
 * 这里统一成同一组筛选键，界面展示仍保留可读班名，避免同一班被拆成多个选项。
 */

export const ROSTER_NO_GRADE = '__none__'
const ROSTER_NO_CLASS = '__none__'

export type RosterScopeValue = {
  /** 年级筛选值；空串 = 全部年级，ROSTER_NO_GRADE = 未设置年级 */
  grade: string
  /** 班级筛选值（已包含年级，避免高一1班与高二1班同名）；空串 = 全部班级 */
  classKey: string
}

export type RosterScopeOption = {
  value: string
  label: string
}

export type RosterScopeInfo = {
  grade: string
  gradeKey: string
  classLabel: string
  classKey: string
}

const asText = (v: unknown) => String(v ?? '').trim()

const pick = (row: any, keys: string[]): string => {
  for (const key of keys) {
    const value = asText(row?.[key])
    if (value) return value
  }
  return ''
}

const stripGradePrefix = (rawClass: string, grade: string): string => {
  if (!grade || !rawClass.startsWith(grade)) return rawClass
  return rawClass.slice(grade.length).replace(/^[\s·•\-_/]+/, '')
}

/** "1" / "01" / "1班" / "01 班" 统一为 "1班"；自定义班名原样保留 */
const normalizeClassCore = (rawClass: string, grade: string): string => {
  let core = stripGradePrefix(rawClass, grade)
  const numeric = core.match(/^0*(\d+)\s*班?$/)
  if (numeric) core = `${Number(numeric[1])}班`
  return core
}

const displayClass = (core: string, grade: string): string => {
  if (!core) return ''
  // 数字班补年级前缀；「实验班」这类自定义班名不再硬拼，避免出现「高一实验班班」。
  return /^\d/.test(core) && grade ? `${grade}${core}` : core
}

export function getRosterScopeInfo(row: any): RosterScopeInfo {
  const grade = pick(row, ['grade', 'student_grade'])
  const rawClass = pick(row, ['class_name', 'student_class_name', 'class', 'student_class'])
  const gradeKey = grade || ROSTER_NO_GRADE
  const core = normalizeClassCore(rawClass, grade)
  const classLabel = displayClass(core, grade)
  const classKey = `${gradeKey}|${core || ROSTER_NO_CLASS}`
  return { grade, gradeKey, classLabel, classKey }
}

/** 年级/班级选项来自当前可见名册；选了年级后，班级只保留该年级下的班 */
export function matchesRosterScope(row: any, value: RosterScopeValue): boolean {
  const info = getRosterScopeInfo(row)
  if (value.grade && info.gradeKey !== value.grade) return false
  if (value.classKey && info.classKey !== value.classKey) return false
  return true
}

const GRADE_ORDER = ['一年级', '二年级', '三年级', '四年级', '五年级', '六年级', '初一', '初二', '初三', '高一', '高二', '高三']

const naturalCompare = (a: string, b: string): number => {
  const na = +(a.match(/\d+/) || [0])[0]
  const nb = +(b.match(/\d+/) || [0])[0]
  return a.replace(/\d+/g, '').localeCompare(b.replace(/\d+/g, ''), 'zh-CN')
    || na - nb
    || a.localeCompare(b, 'zh-CN')
}

const sortByGradeThenNatural = (a: RosterScopeOption, b: RosterScopeOption): number => {
  const ia = GRADE_ORDER.indexOf(a.label)
  const ib = GRADE_ORDER.indexOf(b.label)
  if (ia >= 0 || ib >= 0) return (ia < 0 ? 999 : ia) - (ib < 0 ? 999 : ib)
  return naturalCompare(a.label, b.label)
}

export function buildRosterScopeOptions(rows: any[], selectedGrade = ''): {
  grades: RosterScopeOption[]
  classes: RosterScopeOption[]
} {
  const gradeMap = new Map<string, string>()
  const classMap = new Map<string, string>()
  for (const row of rows || []) {
    const info = getRosterScopeInfo(row)
    if (!gradeMap.has(info.gradeKey)) {
      gradeMap.set(info.gradeKey, info.gradeKey === ROSTER_NO_GRADE ? '' : info.grade)
    }
    if (!selectedGrade || info.gradeKey === selectedGrade) {
      if (!classMap.has(info.classKey)) classMap.set(info.classKey, info.classLabel)
    }
  }
  const grades = Array.from(gradeMap, ([value, label]) => ({ value, label }))
  const classes = Array.from(classMap, ([value, label]) => ({ value, label }))
  grades.sort(sortByGradeThenNatural)
  classes.sort((a, b) => {
    if (!a.label || !b.label) return a.label ? -1 : b.label ? 1 : 0
    // 班级标签带年级前缀时先按年级顺序排（高一全部班 → 高二全部班），
    // 否则中文 localeCompare 会把「高二1班」排到「高一1班」前面。
    const ga = GRADE_ORDER.findIndex((g) => a.label.startsWith(g))
    const gb = GRADE_ORDER.findIndex((g) => b.label.startsWith(g))
    if (ga !== gb) return (ga < 0 ? 999 : ga) - (gb < 0 ? 999 : gb)
    return naturalCompare(a.label, b.label)
  })
  return { grades, classes }
}

/** 当前范围的可读名称：「高一 高一1班」；调用方传入空范围翻译。 */
export function rosterScopeSelectionLabel(
  rows: any[],
  value: RosterScopeValue,
  noGradeLabel = '',
  noClassLabel = '',
): string {
  if (!value.grade && !value.classKey) return ''
  const { grades, classes } = buildRosterScopeOptions(rows)
  const parts: string[] = []
  if (value.grade) {
    const g = grades.find((x) => x.value === value.grade)
    parts.push(g ? (g.label || noGradeLabel) : (value.grade === ROSTER_NO_GRADE ? noGradeLabel : value.grade))
  }
  if (value.classKey) {
    const c = classes.find((x) => x.value === value.classKey)
    parts.push(c ? (c.label || noClassLabel) : noClassLabel)
  }
  return parts.filter(Boolean).join(' ')
}
