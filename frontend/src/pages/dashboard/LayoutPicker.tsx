/**
 * 首页版式选择器：当前版式名 + 线框缩略图。
 *
 * 手动选择立即生效并固定；「恢复自动」回到按周/按天轮换。
 * 移动端显示「版式」短标签，弹层宽度自适应。
 */
import React, { useMemo, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { Button, Popover, Segmented, Switch } from 'antd'
import { AppstoreOutlined, CheckOutlined } from '@ant-design/icons'
import { useIsMobile } from '../../hooks/useIsMobile'
import { message } from '../../utils/feedback'
import type { LayoutOption, LayoutPeriod } from './layoutConfig'

interface Props<Id extends string> {
  options: readonly LayoutOption<Id>[]
  value: Id
  mode: 'auto' | 'manual'
  period: LayoutPeriod
  onChoose: (id: Id) => void
  onResetAuto: () => void
  onPeriodChange: (p: LayoutPeriod) => void
}

/** 纯 CSS 线框：只表达区块比例，不加载图片 */
const LayoutThumb: React.FC<{ id: string }> = ({ id }) => (
  <span className={`dash-thumb dash-thumb--${id}`} aria-hidden>
    <i className="th-hero" />
    <i className="th-a" />
    <i className="th-b" />
    <i className="th-c" />
    <i className="th-d" />
  </span>
)

function LayoutPicker<Id extends string>({
  options, value, mode, period, onChoose, onResetAuto, onPeriodChange,
}: Props<Id>) {
  const { t } = useTranslation('dashboard')
  const isMobile = useIsMobile()
  const [open, setOpen] = useState(false)
  const current = useMemo(
    () => options.find((o) => o.id === value) ?? options[0],
    [options, value],
  )
  const currentName = current ? t(current.nameKey) : ''

  const choose = (id: Id) => {
    onChoose(id)
    setOpen(false)
    message.success(t('layout.switched', { name: t(options.find((o) => o.id === id)?.nameKey ?? '') }))
  }

  const resetAuto = () => {
    onResetAuto()
    message.success(t('layout.backToAuto'))
  }

  const content = (
    <div className="dash-layout-pop">
      <div className="dash-layout-head">
        <b>{t('layout.title')}</b>
        <span className={`dash-layout-mode dash-layout-mode--${mode}`}>
          {mode === 'auto' ? t('layout.auto') : t('layout.manual')}
        </span>
      </div>

      <div className="dash-layout-options" role="radiogroup" aria-label={t('layout.title')}>
        {options.map((o) => {
          const active = o.id === value
          return (
            <button
              key={o.id}
              type="button"
              role="radio"
              aria-checked={active}
              className={`dash-layout-option${active ? ' is-active' : ''}`}
              onClick={() => choose(o.id)}
            >
              <LayoutThumb id={o.id} />
              <span className="dash-layout-name">
                {t(o.nameKey)}
                {active && <CheckOutlined className="dash-layout-check" />}
              </span>
              <span className="dash-layout-desc">{t(o.descKey)}</span>
            </button>
          )
        })}
      </div>

      <div className="dash-layout-foot">
        <span className="dash-layout-foot-label">{t('layout.followAuto')}</span>
        <Switch
          size="small"
          checked={mode === 'auto'}
          onChange={(checked) => { if (checked) resetAuto(); else choose(value) }}
        />
        {mode === 'auto' ? (
          <Segmented
            size="small"
            value={period}
            onChange={(v) => onPeriodChange(v as LayoutPeriod)}
            options={[
              { label: t('layout.week'), value: 'week' },
              { label: t('layout.day'), value: 'day' },
            ]}
          />
        ) : (
          <a className="dash-layout-reset" onClick={resetAuto}>{t('layout.resetAuto')}</a>
        )}
      </div>

      <div className="dash-layout-hint">
        {mode === 'auto' ? t('layout.autoHint') : t('layout.manualHint')}
      </div>
    </div>
  )

  return (
    <Popover
      content={content}
      trigger="click"
      placement="bottomRight"
      open={open}
      onOpenChange={setOpen}
      arrow={false}
    >
      <Button
        size="small"
        type="text"
        className="dash-layout-btn"
        icon={<AppstoreOutlined />}
        aria-label={`${t('layout.button')}：${currentName}`}
        title={`${t('layout.button')}：${currentName}`}
      >
        <span className="dash-layout-btn-label">{isMobile ? t('layout.button') : currentName}</span>
      </Button>
    </Popover>
  )
}

export default LayoutPicker
