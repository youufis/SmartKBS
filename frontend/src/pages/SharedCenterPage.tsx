import React from 'react'
import { Tabs, Card } from 'antd'
import { GlobalOutlined, FolderOutlined, FolderOpenOutlined } from '@ant-design/icons'
import { useSearchParams } from 'react-router-dom'
import { useTranslation } from 'react-i18next'
import { useAuthStore } from '../stores/authStore'
import HtmlFilesPage from './HtmlFilesPage'
import DownloadsPage from './DownloadsPage'
import ResourceMgmtPage from './ResourceMgmtPage'

/**
 * 教师/管理员：网页资源 · 网页管理 · 文件中心；学生：共享网页 · 共享文件
 *
 * 命名口径（以前三个 tab 里"资源""文件"各出现两次，用户分不清）：
 *   · 网页资源 = 平台内可直接打开/互动/分享的 HTML 页面 —— 使用视角
 *   · 网页管理 = 同一批页面 —— 维护视角（上传、AI 生成、归类、删除）
 *   · 文件中心 = 文档、视频、图片等文件
 * 每个 tab 下面挂一行小字说明范围，标签本身不再靠"浏览/管理"两字之差区分。
 */
const TabLabel: React.FC<{ icon: React.ReactNode; title: string; hint: string }> = ({ icon, title, hint }) => (
  <span style={{ display: 'inline-flex', alignItems: 'center', gap: 6, padding: '2px 0' }}>
    {icon}
    <span style={{ display: 'inline-flex', flexDirection: 'column', alignItems: 'flex-start', lineHeight: 1.25 }}>
      <span style={{ fontSize: 14 }}>{title}</span>
      <span style={{ fontSize: 11, fontWeight: 400, color: 'var(--text-secondary)' }}>{hint}</span>
    </span>
  </span>
)

const TEACHER_TABS = ['browse', 'manage', 'downloads']
const STUDENT_TABS = ['html', 'downloads']

/** ?tab= 的历史写法与两种角色的键位统一映射（任务清单/通知里的深链靠它落到正确标签页） */
const TAB_ALIAS: Record<string, string> = {
  browse: 'browse', manage: 'manage', downloads: 'downloads', html: 'html',
  files: 'downloads', resources: 'html', shared: 'html',
}

const SharedCenterPage: React.FC = () => {
  const { t } = useTranslation('common')
  const user = useAuthStore((s) => s.user)
  const isTeacherOrAdmin = user?.role === 'admin' || user?.role === 'teacher'
  const allowed = isTeacherOrAdmin ? TEACHER_TABS : STUDENT_TABS

  // 标签页写进地址栏：刷新/分享链接/从待办点进来都停在原来那一页
  const [sp, setSp] = useSearchParams()
  const requested = TAB_ALIAS[sp.get('tab') || ''] || ''
  const activeKey = allowed.includes(requested) ? requested : allowed[0]
  const setActiveKey = (key: string) => {
    const next = new URLSearchParams(sp)
    next.set('tab', key)
    setSp(next, { replace: true })
  }

  if (isTeacherOrAdmin) {
    return (
      <Card style={{ borderRadius: 8 }}>
        <Tabs
          activeKey={activeKey}
          onChange={setActiveKey}
          items={[
            {
              key: 'browse',
              label: <TabLabel icon={<GlobalOutlined />} title={t('resourceBrowse')} hint={t('resourceBrowseHint')} />,
              children: <HtmlFilesPage embedded />,
            },
            {
              key: 'manage',
              label: <TabLabel icon={<FolderOutlined />} title={t('resourceManage')} hint={t('resourceManageHint')} />,
              children: <ResourceMgmtPage embedded />,
            },
            {
              key: 'downloads',
              label: <TabLabel icon={<FolderOpenOutlined />} title={t('fileCenter')} hint={t('fileCenterHint')} />,
              children: <DownloadsPage embedded />,
            },
          ]}
        />
      </Card>
    )
  }

  return (
    <Card style={{ borderRadius: 8 }}>
      <Tabs
        activeKey={activeKey}
        onChange={setActiveKey}
        items={[
          {
            key: 'html',
            label: <TabLabel icon={<GlobalOutlined />} title={t('sharedResources')} hint={t('resourceBrowseHint')} />,
            children: <HtmlFilesPage embedded />,
          },
          {
            key: 'downloads',
            label: <TabLabel icon={<FolderOpenOutlined />} title={t('sharedFiles')} hint={t('fileCenterHint')} />,
            children: <DownloadsPage embedded />,
          },
        ]}
      />
    </Card>
  )
}

export default SharedCenterPage
