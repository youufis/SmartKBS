/** 外部引擎 · OpenMAIC 状态卡（系统配置「插件」小节顶部，管理员）
 *  访问码双通道：本页填写优先，留空回落系统环境变量 OPENMAIC_API_KEY。 */
import { useEffect, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { Button, Space, Tag, Tooltip, Typography } from 'antd'
import { LinkOutlined, ReloadOutlined } from '@ant-design/icons'
import { openmaicApi } from '../api/openmaic'
import type { OpenmaicStatus } from '../api/openmaic'

const { Text } = Typography

const SRC_KEYS: Record<string, string> = {
  config: 'srcConfig', process: 'srcProcess', machine: 'srcMachine', user: 'srcUser', none: 'srcNone',
}

export default function OpenmaicEngineStatus() {
  const { t } = useTranslation('openmaic')
  const [st, setSt] = useState<(OpenmaicStatus & { key_source?: string }) | null>(null)
  const [busy, setBusy] = useState(false)
  const [result, setResult] = useState<{ ok: boolean; msg: string } | null>(null)

  // P1: 挂载时读缓存（getStatus(false)）；只有「刷新状态」按钮才带 refresh=true 强制云探测
  const load = async (refresh = false) => {
    try { setSt(await openmaicApi.getStatus(refresh)) } catch { setSt(null) }
  }
  useEffect(() => { void load(false) }, [])

  const test = async () => {
    setBusy(true); setResult(null)
    try {
      const r = await openmaicApi.testConnection()
      setResult({ ok: r.ok, msg: r.message })
      load()
    } catch (e: any) {
      setResult({ ok: false, msg: e?.response?.data?.detail || t('testFail', '测试失败') })
    } finally { setBusy(false) }
  }

  return (
    <div
      style={{
        marginBottom: 14, padding: '10px 14px', border: '1px solid var(--border-color)',
        borderRadius: 8, display: 'flex', alignItems: 'center', gap: 14, flexWrap: 'wrap',
      }}
    >
      <Text strong style={{ fontSize: 13 }}>{t('engineStatusTitle', '引擎状态')}</Text>
      {st ? (
        <Space size={6} wrap>
          <Tooltip title={t('keySrcTip', '访问码：本页填写优先；留空则读系统环境变量 OPENMAIC_API_KEY（改后重启后端生效）')}>
            <Tag color={st.configured ? 'green' : 'red'} style={{ marginInlineEnd: 0 }}>
              {st.configured ? t('keyReady', '密钥就绪') : t('keyMissing', '未配置访问码')}
              {st.configured ? ` · ${t(SRC_KEYS[st.key_source || 'none'] || 'srcNone')}` : ''}
            </Tag>
          </Tooltip>
          {st.reachable === true && <Tag color="green" style={{ marginInlineEnd: 0 }}>{t('reachable', '云端可达')}</Tag>}
          {st.reachable === false && <Tag color="red" style={{ marginInlineEnd: 0 }}>{st.probe_error?.message || t('unreachable', '云端不可达')}</Tag>}
          <Tag style={{ marginInlineEnd: 0 }}>{t('quota', '今日 {{used}}/{{limit}}', { used: st.today_used, limit: st.today_limit })}</Tag>
          {typeof st.cloud_stages === 'number' && (
            <Tag style={{ marginInlineEnd: 0 }}>{t('cloudLib', '云库 {{n}} 节', { n: st.cloud_stages })}</Tag>
          )}
        </Space>
      ) : (
        <Tag style={{ marginInlineEnd: 0 }}>{t('probing', '状态未探测')}</Tag>
      )}
      <Space size={6} style={{ marginLeft: 'auto' }}>
        {result && (
          <Tag color={result.ok ? 'green' : 'red'} style={{ marginInlineEnd: 0, maxWidth: 380 }}>{result.msg}</Tag>
        )}
        <Button size="small" icon={<ReloadOutlined />} onClick={() => { void load(true) }}>{t('recheck', '刷新状态')}</Button>
        <Button size="small" type="primary" ghost icon={<LinkOutlined />} loading={busy} onClick={test}>
          {t('testBtn', '测试连接')}
        </Button>
      </Space>
    </div>
  )
}
