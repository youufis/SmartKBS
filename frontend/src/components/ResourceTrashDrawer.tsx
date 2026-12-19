/**
 * 回收站抽屉：网页（html 目录）与文件中心（downloads 目录）共用一套。
 *
 * 后端 resource_trash 表按 scope 区分来源，抽屉里混排展示、各自标一个来源标签；
 * 还原/彻底删除由后端按 scope 决定落回哪个目录。父级只需在 onChanged 里刷新自己的列表。
 */
import React, { useCallback, useEffect, useState } from 'react'
import { Button, Drawer, Empty, Space, Spin, Tag, Typography } from 'antd'
import { FileTextOutlined, FolderOutlined, HistoryOutlined } from '@ant-design/icons'
import { useTranslation } from 'react-i18next'
import { message, modalApi } from '../utils/feedback'
import * as resourcesApi from '../api/resources'

interface Props {
  open: boolean
  onClose: () => void
  /** 还原或彻底删除后通知父级：刷新列表、占用与回收站计数 */
  onChanged?: () => void
}

const ResourceTrashDrawer: React.FC<Props> = ({ open, onClose, onChanged }) => {
  const { t } = useTranslation('common')
  const [loading, setLoading] = useState(false)
  const [items, setItems] = useState<resourcesApi.TrashItem[]>([])

  const load = useCallback(async () => {
    setLoading(true)
    try {
      const r = await resourcesApi.listTrash()
      setItems(r.items)
    } catch (err: any) {
      message.error(err?.response?.data?.detail || t('loadFailed'))
    } finally {
      setLoading(false)
    }
  }, [t])

  useEffect(() => { if (open) load() }, [open, load])

  const handleRestore = async (id: number) => {
    try {
      const r = await resourcesApi.restoreTrashItem(id)
      message.success(r.message)
      await load()
      onChanged?.()
    } catch (err: any) {
      message.error(err?.response?.data?.detail || t('retryLater'))
    }
  }

  const handlePurge = (item: resourcesApi.TrashItem) => {
    modalApi.confirm({
      title: t('resource.purgeConfirmTitle'),
      content: t('resource.purgeConfirmContent', { name: item.name }),
      okButtonProps: { danger: true },
      okText: t('resource.purge'),
      onOk: async () => {
        try {
          const msg = await resourcesApi.purgeTrashItem(item.id)
          message.success(msg)
          await load()
          onChanged?.()
        } catch (err: any) {
          message.error(err?.response?.data?.detail || t('deleteFailed'))
        }
      },
    })
  }

  const handleEmpty = () => {
    modalApi.confirm({
      title: t('resource.emptyTrashConfirmTitle'),
      content: t('resource.emptyTrashConfirmContent', { count: items.length }),
      okButtonProps: { danger: true },
      okText: t('resource.emptyTrash'),
      onOk: async () => {
        try {
          const r = await resourcesApi.emptyTrash()
          message.success(r.message)
          await load()
          onChanged?.()
        } catch (err: any) {
          message.error(err?.response?.data?.detail || t('deleteFailed'))
        }
      },
    })
  }

  return (
    <Drawer
      title={<Space><HistoryOutlined />{t('resource.trash')}</Space>}
      open={open}
      onClose={onClose}
      styles={{ wrapper: { width: 560 } }}
      extra={(
        <Button danger size="small" disabled={!items.length} onClick={handleEmpty}>
          {t('resource.emptyTrash')}
        </Button>
      )}
    >
      <Typography.Paragraph type="secondary" style={{ fontSize: 12 }}>
        {t('resource.trashHint', { days: 30 })}
      </Typography.Paragraph>

      {loading ? (
        <div style={{ textAlign: 'center', padding: 24 }}><Spin /></div>
      ) : items.length === 0 ? (
        <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description={t('resource.trashEmpty')} />
      ) : (
        <div style={{ display: 'flex', flexDirection: 'column' }}>
          {items.map((item) => (
            <div key={item.id} style={{
              display: 'flex', alignItems: 'center', gap: 10,
              padding: '10px 0', borderBottom: '1px solid var(--border-color)',
            }}>
              <span style={{ fontSize: 18, color: 'var(--text-secondary)', flex: '0 0 auto' }}>
                {item.is_dir ? <FolderOutlined /> : <FileTextOutlined />}
              </span>
              <div style={{ flex: 1, minWidth: 0 }}>
                <div style={{ display: 'flex', alignItems: 'center', gap: 6, minWidth: 0 }}>
                  <span style={{ fontSize: 13, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
                    {item.name}
                  </span>
                  <Tag style={{ marginInlineEnd: 0 }} color={item.scope === 'downloads' ? 'blue' : 'geekblue'}>
                    {item.scope === 'downloads' ? t('resource.trashScopeFiles') : t('resource.trashScopeHtml')}
                  </Tag>
                </div>
                <div style={{ fontSize: 12, color: 'var(--text-secondary)' }}>
                  {item.size_str} · {item.deleted_at}
                  {item.rel_path.includes('/') && ` · /${item.rel_path.slice(0, item.rel_path.lastIndexOf('/'))}`}
                </div>
              </div>
              <Button type="link" size="small" onClick={() => handleRestore(item.id)}>
                {t('resource.restore')}
              </Button>
              <Button type="link" size="small" danger onClick={() => handlePurge(item)}>
                {t('resource.purge')}
              </Button>
            </div>
          ))}
        </div>
      )}
    </Drawer>
  )
}

export default ResourceTrashDrawer
