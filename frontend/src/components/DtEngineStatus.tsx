/** 研学伙伴 · DeepTutor 引擎状态卡（系统配置「插件」小节顶部，管理员） */
import { useEffect, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { Button, Space, Tag, Tooltip, Typography } from 'antd'
import { LinkOutlined } from '@ant-design/icons'
import { dtApi } from '../api/deeptutor'
import type { DtStatus } from '../api/deeptutor'

const { Text } = Typography

export default function DtEngineStatus() {
  const { t } = useTranslation('deeptutor')
  const [st, setSt] = useState<DtStatus | null>(null)
  const [busy, setBusy] = useState(false)
  const [result, setResult] = useState<{ ok: boolean; msg: string } | null>(null)

  const load = async () => { try { setSt(await dtApi.getStatus(true)) } catch { setSt(null) } }
  useEffect(() => { load() }, [])

  const test = async () => {
    setBusy(true); setResult(null)
    try { const r = await dtApi.testEngine(); setResult({ ok: r.ok, msg: r.message }); load() }
    catch (e: any) { setResult({ ok: false, msg: e?.response?.data?.detail || t('testFail', '自检失败') }) }
    finally { setBusy(false) }
  }

  return (
    <div style={{ marginBottom: 14, padding: '10px 14px', border: '1px solid var(--border-color)', borderRadius: 8, display: 'flex', alignItems: 'center', gap: 14, flexWrap: 'wrap' }}>
      <Text strong style={{ fontSize: 13 }}>{t('engineStatus', '引擎状态')}</Text>
      {st ? (
        <Space size={6} wrap>
          <Tag color={st.ready ? 'green' : 'red'} style={{ marginInlineEnd: 0 }}>
            {st.ready ? t('binOk', '引擎已找到') : t('binMissing', '未找到 deeptutor')}
          </Tag>
          {st.ready && st.binary && (
            <Tooltip title={`${st.binary}\n${st.home || ''}`}>
              <Tag style={{ marginInlineEnd: 0, maxWidth: 260 }}>{t('binPath', '路径已配置')}</Tag>
            </Tooltip>
          )}
          {st.version && <Tag style={{ marginInlineEnd: 0 }}>v{st.version}</Tag>}
          {st.reachable === true && <Tag color="green" style={{ marginInlineEnd: 0 }}>{t('doctorOk', '自检通过')}</Tag>}
          {st.reachable === false && <Tag color="red" style={{ marginInlineEnd: 0 }}>{st.probe_error?.message || t('doctorBad', '自检未通过')}</Tag>}
          <Tag style={{ marginInlineEnd: 0 }}>{t('queueTag', '排队 {{q}} · 执行 {{r}}/{{c}}', { q: st.queued, r: st.running, c: st.concurrent })}</Tag>
          <Tag color={st.worker ? 'blue' : 'default'} style={{ marginInlineEnd: 0 }}>
            {st.worker ? t('workerOn', '队列运行中') : t('workerOff', '队列空闲')}
          </Tag>
        </Space>
      ) : <Tag style={{ marginInlineEnd: 0 }}>{t('notProbed', '未探测')}</Tag>}
      <Space size={6} style={{ marginLeft: 'auto' }}>
        {result && <Tag color={result.ok ? 'green' : 'red'} style={{ marginInlineEnd: 0, maxWidth: 380 }}>{result.msg}</Tag>}
        <Button size="small" type="primary" ghost icon={<LinkOutlined />} loading={busy} onClick={test}>
          {t('runDoctor', '引擎自检')}
        </Button>
      </Space>
    </div>
  )
}
