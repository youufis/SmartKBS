/**
 * 可拖动排序的卡片列表 —— 考试发布 / 同步练习 / 随堂测验三个列表共用。
 *
 * 只在「手动排序」模式下使用：左侧多出一列拖拽把手，拖动到目标行上下半区松手即完成插入，
 * 顺序变化通过 onReorder(ids) 交给页面去落库；行内容仍由各页面的 renderItem 渲染，
 * 视觉与原来的 RowList 一致（不改变卡片本身）。
 *
 * 为什么不用 dnd-kit：这里只需要"同一列表内换位"，原生 HTML5 拖放足够，
 * 还能少一个依赖（项目当前的依赖表里没有拖拽库）。
 */
import React, { useState } from 'react'
import { HolderOutlined } from '@ant-design/icons'
import { theme, Tooltip } from 'antd'

export interface DragSortListProps<T> {
  items: T[]
  getId: (item: T) => number | string
  renderItem: (item: T, index: number) => React.ReactNode
  /** 松手后回调：按新顺序排列的 id 数组 */
  onReorder: (nextIds: Array<number | string>) => void | Promise<void>
  /** 禁用拖动（例如列表正在筛选时顺序含义不明确） */
  disabled?: boolean
  /** 把手悬浮提示，默认「拖动调整顺序」 */
  handleHint?: string
  style?: React.CSSProperties
}

export function DragSortList<T>({
  items, getId, renderItem, onReorder, disabled, handleHint, style,
}: DragSortListProps<T>) {
  const { token } = theme.useToken()
  const [dragId, setDragId] = useState<number | string | null>(null)
  const [over, setOver] = useState<{ id: number | string; after: boolean } | null>(null)

  const clear = () => { setDragId(null); setOver(null) }

  const isAfter = (e: React.DragEvent<HTMLDivElement>) => {
    const rect = e.currentTarget.getBoundingClientRect()
    return e.clientY > rect.top + rect.height / 2
  }

  const handleDrop = (targetId: number | string, after: boolean) => {
    if (dragId == null || dragId === targetId) { clear(); return }
    const ids = items.map(getId)
    const next = ids.filter((id) => id !== dragId)
    const targetIndex = next.indexOf(targetId)
    if (targetIndex < 0) { clear(); return }
    next.splice(targetIndex + (after ? 1 : 0), 0, dragId)
    clear()
    if (next.every((id, i) => id === ids[i])) return
    void onReorder(next)
  }

  return (
    <div style={style}>
      {items.map((item, i) => {
        const id = getId(item)
        const showIndicator = over?.id === id && dragId != null && dragId !== id
        return (
          <div
            key={id}
            className="drag-sort-row"
            style={{ position: 'relative', display: 'flex', alignItems: 'stretch', gap: 8 }}
            onDragOver={(e) => {
              if (dragId == null) return
              e.preventDefault()
              e.dataTransfer.dropEffect = 'move'
              setOver({ id, after: isAfter(e) })
            }}
            onDrop={(e) => {
              e.preventDefault()
              handleDrop(id, isAfter(e))
            }}
            onDragEnd={clear}
          >
            {showIndicator && (
              <div
                style={{
                  position: 'absolute', left: 0, right: 0, height: 2, borderRadius: 1,
                  background: token.colorPrimary, zIndex: 2, pointerEvents: 'none',
                  top: over?.after ? 'auto' : -1, bottom: over?.after ? -1 : 'auto',
                }}
              />
            )}
            {!disabled && (
              <Tooltip title={handleHint} placement="right">
                <span
                  role="button"
                  tabIndex={-1}
                  aria-label={handleHint}
                  draggable
                  onDragStart={(e) => {
                    setDragId(id)
                    e.dataTransfer.effectAllowed = 'move'
                    e.dataTransfer.setData('text/plain', String(id))
                    // 拖动时把整行当预览，只拖一个图标会看不清在搬哪一条
                    const row = e.currentTarget.parentElement
                    if (row) {
                      try { e.dataTransfer.setDragImage(row, 24, 24) } catch { /* 忽略 */ }
                    }
                  }}
                  onDragEnd={clear}
                  onClick={(e) => e.stopPropagation()}
                  style={{
                    display: 'flex', alignItems: 'center', justifyContent: 'center',
                    width: 22, flex: '0 0 22px', borderRadius: 4, cursor: 'grab',
                    color: token.colorTextTertiary, opacity: dragId === id ? 1 : 0.55,
                    userSelect: 'none',
                  }}
                >
                  <HolderOutlined />
                </span>
              </Tooltip>
            )}
            <div style={{ flex: 1, minWidth: 0 }}>{renderItem(item, i)}</div>
          </div>
        )
      })}
    </div>
  )
}

export default DragSortList
