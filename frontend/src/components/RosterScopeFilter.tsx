import React, { useMemo } from 'react'
import { Select, Space, Typography } from 'antd'
import { useTranslation } from 'react-i18next'
import {
  buildRosterScopeOptions,
  rosterScopeSelectionLabel,
  type RosterScopeValue,
} from '../utils/rosterScope'

const { Text } = Typography

export type { RosterScopeValue }

export const RosterScopeFilter: React.FC<{
  rows: any[]
  value: RosterScopeValue
  onChange: (next: RosterScopeValue) => void
}> = ({ rows, value, onChange }) => {
  const { t } = useTranslation('common')
  const { grades, classes } = useMemo(
    () => buildRosterScopeOptions(rows, value.grade),
    [rows, value.grade],
  )

  // 与作业批改台同口径：只有一个年级/班级时不放无意义的下拉。
  if (grades.length <= 1 && classes.length <= 1) return null

  return (
    <Space size={6} wrap>
      {grades.length > 1 && (
        <Select
          size="small"
          style={{ width: 112 }}
          allowClear
          showSearch
          optionFilterProp="label"
          value={value.grade || undefined}
          placeholder={t('rosterAllGrades')}
          options={grades.map((g) => ({ value: g.value, label: g.label || t('rosterNoGrade') }))}
          onChange={(g) => onChange({ grade: g || '', classKey: '' })}
        />
      )}
      {classes.length > 1 && (
        <Select
          size="small"
          style={{ width: 132 }}
          allowClear
          showSearch
          optionFilterProp="label"
          value={value.classKey || undefined}
          placeholder={t('rosterAllClasses')}
          options={classes.map((c) => ({ value: c.value, label: c.label || t('rosterNoClass') }))}
          onChange={(c) => onChange({ grade: value.grade, classKey: c || '' })}
        />
      )}
    </Space>
  )
}

/** 选中年级/班级后显示口径提示：下面筛选只作用于名册，不动概览。 */
export const RosterScopeNotice: React.FC<{
  rows: any[]
  value: RosterScopeValue
}> = ({ rows, value }) => {
  const { t } = useTranslation('common')
  const { grade, classKey } = value
  const name = useMemo(
    () => rosterScopeSelectionLabel(rows, { grade, classKey }, t('rosterNoGrade'), t('rosterNoClass')),
    [rows, grade, classKey, t],
  )
  if (!name) return null
  return (
    <Text type="secondary" style={{ display: 'block', fontSize: 12, marginBottom: 8 }}>
      {t('rosterScopeNote', { name })}
    </Text>
  )
}
