/**
 * RenderTag — 网页资源的「呈现方式」标记。目前只有 3D 一种非默认值。
 *
 * 为什么单独一个组件而不是塞进 KindTag：内容类型是可以点改的（有下拉、有优先级、
 * 有撤销），呈现方式是生成时定死的事实，改了也没有对应能力去重生成。
 * 两者混在一个标签里，会让人以为「3D」也能像「课件」那样切换。
 */
import React from 'react'
import { Tag, Tooltip } from 'antd'
import { useTranslation } from 'react-i18next'

const RenderTag: React.FC<{ render?: string; fontSize?: number }> = ({ render, fontSize = 11 }) => {
  const { t } = useTranslation('common')
  if (render !== 'three') return null
  return (
    <Tooltip title={t('resource.renderThreeTip')}>
      <Tag color="geekblue" style={{ fontSize, marginInlineEnd: 0 }}>{t('resource.renderThreeTag')}</Tag>
    </Tooltip>
  )
}

export default RenderTag
