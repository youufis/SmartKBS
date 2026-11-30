/** 外部引擎 · OpenMAIC 状态与验连（系统配置页专用，管理员）
 *  访问码唯一来源=系统环境变量 OPENMAIC_API_KEY：这里只读展示来源与连通性，不提供输入框。 */
import { useEffect, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { Button, Space, Tag, Tooltip } from 'antd'
import { LinkOutlined } from '@ant-design/icons'
import { openmaicApi } from '../api/openmaic'
import type { OpenmaicStatus } from '../api/openmaic'

const SRC_KEYS: Record<string, string> = {
  process: 'srcProcess', machine: 'srcMachine', user: 'srcUser', none: 'srcNone',
}

export default function OpenmaicEngineStatus() {
  const { t } = useTranslation('openmaic')
  const [st, setSt] = useState<(OpenmaicStatus & { key_source?: string }) | null>(null)
  const [busy, setBusy] = useState(false)
  const [result, setResult] = useState<{ ok: boolean; msg: string } | null>(null)

  const load = async () => {
    try { setSt(await openmaicApi.getStatus(true)) } catch { setSt(null) }
  }
  useEffect(() => { load() }, [])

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
    <Space size={6} wrap style={{ marginLeft: 8 }}>
      {st ? (
        <>
          <Tooltip title={t('keySrcTip', '访问码来自系统环境变量 OPENMAIC_API_KEY，不写入配置文件；改码后重启后端即生效')}>
            <Tag color={st.configured ? 'green' : 'red'} style={{ marginInlineEnd: 0 }}>
              {st.configured ? t('keyReady', '密钥就绪') : t('keyMissing', '未检测到环境变量')}
              {st.configured && st.key_source ? ` · ${t(SRC_KEYS[st.key_source] || st.key_source)}` : ''}
            </Tag>
          </Tooltip>
          {st.reachable === true && <Tag color="green" style={{ marginInlineEnd: 0 }}>{t('reachable', '云端可达')}</Tag>}
          {st.reachable === false && <Tag color="red" style={{ marginInlineEnd: 0 }}>{st.probe_error?.message || t('unreachable', '云端不可达')}</Tag>}
          <Tag style={{ marginInlineEnd: 0 }}>{t('quota', '今日 {{used}}/{{limit}}', { used: st.today_used, limit: st.today_limit })}</Tag>
          {typeof st.cloud_stages === 'number' && (
            <Tag style={{ marginInlineEnd: 0 }}>{t('cloudLib', '云库 {{n}} 节', { n: st.cloud_stages })}</Tag>
          )}
        </>
      ) : (
        <Tag style={{ marginInlineEnd: 0 }}>{t('probing', '状态未探测')}</Tag>
      )}
      <Button size="small" type="link" icon={<LinkOutlined />} loading={busy} onClick={test}>
        {t('testBtn', '测试连接')}
      </Button>
      {result && <Tag color={result.ok ? 'green' : 'red'} style={{ marginInlineEnd: 0, maxWidth: 360 }}>{result.msg}</Tag>}
    </Space>
  )
}
