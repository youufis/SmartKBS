/** 评讲文本的公式清洗：AI 常见三种坏形态在这里一次修好。
 *  - 多一层反斜杠（\\times）
 *  - 只写开头 $、没有收尾
 *  - CJK 多字下标（R_{其他}）
 */
export function tidyMathText(value: any): string {
  const text = String(value || '')
    .replace(/\\{2,}([A-Za-z]+)/g, '\\$1')
    .replace(/\\times\b/g, '×')
    .replace(/_\{([\u4e00-\u9fa5]+)\}/g, '_{\\text{$1}}')
  return ((text.match(/\$/g) || []).length % 2 === 1) ? `${text}$` : text
}
