export type MixMode = 'single' | 'mixed' | 'custom'

export interface QuestionTypeOption {
  value: string
  label: string
}

/** 3:1 预设的整数拆法：判断约占 1/4（4 题=3+1，8 题=6+2，5 题=4+1） */
export function splitRatio31(total: number): Record<string, number> {
  const n = Math.max(0, Math.min(20, Math.round(Number(total) || 0)))
  if (n <= 0) return { single: 0, true_false: 0 }
  if (n === 1) return { single: 1, true_false: 0 }
  const trueFalse = Math.max(1, Math.round(n / 4))
  return { single: n - trueFalse, true_false: trueFalse }
}
