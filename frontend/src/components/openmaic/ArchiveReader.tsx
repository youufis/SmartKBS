/** 互动课堂 · 存档正文的可读视图。
 *  把云端回收回来的四份 JSON（index/stage/manifest/scenes）渲染成老师能直接读、能抄进教案的样子；
 *  原始 JSON 仍在同一抽屉里，备份与离线迁移靠它，人读靠这里。 */
import { useMemo } from 'react'
import { useTranslation } from 'react-i18next'
import { Collapse, Space, Tag, Typography } from 'antd'
import { ExportOutlined } from '@ant-design/icons'
import {
  Q_TYPE_CN, TYPE_CN, fmtDate, htmlToLines, looseLines, slideImageCount, slideLines, sortedScenes,
} from './archiveText'

const { Text } = Typography

export interface ArchiveData {
  index?: any
  stage?: any
  manifest?: any
  scenes?: any
}

/** 幻灯片：按版面上的位置自上而下还原成段落 */
function SlideBody({ scene }: { scene: any }) {
  const { t } = useTranslation('openmaic')
  const lines = useMemo(() => slideLines(scene), [scene])
  const images = useMemo(() => slideImageCount(scene), [scene])

  if (!lines.length) {
    return <Text type="secondary" style={{ fontSize: 12 }}>{t('arNoText', '这一页没有可提取的文字（纯图或纯形状），需要细节请切到「原始 JSON」')}</Text>
  }
  return (
    <Space direction="vertical" size={3} style={{ width: '100%' }}>
      {lines.map(b => (b.size >= 22
        ? <div key={b.key} style={{ fontSize: 14, fontWeight: 600, marginTop: 4 }}>{b.line}</div>
        : <div key={b.key} style={{ fontSize: 13, lineHeight: 1.75, color: 'rgba(0,0,0,.75)' }}>{b.line}</div>))}
      {images > 0 && (
        <Text type="secondary" style={{ fontSize: 12 }}>
          {t('arImages', '另有 {{n}} 张配图（图片正文在云端课件里）', { n: images })}
        </Text>
      )}
    </Space>
  )
}

/** 测验：题目 + 选项（标出正确答案）+ 解析 */
function QuizBody({ scene }: { scene: any }) {
  const { t } = useTranslation('openmaic')
  const qs = (scene?.content?.questions || []) as any[]
  if (!qs.length) return <Text type="secondary" style={{ fontSize: 12 }}>{t('arNoQuiz', '这个测验没有可渲染的题目，请看「原始 JSON」')}</Text>
  return (
    <Space direction="vertical" size={12} style={{ width: '100%' }}>
      {qs.map((q, qi) => {
        const answers = new Set((q.answer || []).map((a: any) => String(a)))
        return (
          <div key={q.id || qi}>
            <div style={{ fontSize: 13, fontWeight: 600, lineHeight: 1.7 }}>{qi + 1}. {String(q.question || '')}</div>
            <div style={{ fontSize: 12, color: 'rgba(0,0,0,.45)', margin: '2px 0 6px' }}>
              {Q_TYPE_CN[String(q.type || '').toLowerCase()] || q.type || ''}
              {q.points ? ` · ${q.points} 分` : ''}
            </div>
            {((q.options || []) as any[]).map(o => {
              const hit = answers.has(String(o.value))
              return (
                <div key={String(o.value)} style={{ fontSize: 13, lineHeight: 1.7, paddingLeft: 6 }}>
                  <span style={{ color: hit ? '#16a34a' : 'rgba(0,0,0,.45)', fontWeight: hit ? 600 : 400 }}>
                    {hit ? '✔' : '○'} {String(o.value)}.
                  </span>{' '}{String(o.label ?? '')}
                </div>
              )
            })}
            {q.analysis && (
              <div style={{
                marginTop: 6, fontSize: 12, lineHeight: 1.7, color: 'rgba(0,0,0,.65)',
                background: 'rgba(0,0,0,.035)', padding: '6px 8px', borderRadius: 4,
              }}>
                {t('arAnalysis', '解析：')}{String(q.analysis)}
              </div>
            )}
          </div>
        )
      })}
    </Space>
  )
}

/** 互动组件：正文是一整页 HTML，读不了；但 widgetConfig 里有可讲清楚的结构 */
function InteractiveBody({ scene }: { scene: any }) {
  const { t } = useTranslation('openmaic')
  const c = scene?.content || {}
  const wc = c.widgetConfig || {}
  const kind = String(wc.type || c.widgetType || '')
  const desc = wc.description || c.description

  return (
    <Space direction="vertical" size={8} style={{ width: '100%' }}>
      <Space size={6} wrap>
        <Tag style={{ marginInlineEnd: 0 }}>{t('arWidget', '互动组件')} · {kind || 'widget'}</Tag>
        {wc.concept && <Tag color="blue" style={{ marginInlineEnd: 0 }}>{String(wc.concept)}</Tag>}
        {wc.gameType && <Tag style={{ marginInlineEnd: 0 }}>{String(wc.gameType)}</Tag>}
      </Space>
      {desc && <div style={{ fontSize: 13, lineHeight: 1.7 }}>{String(desc)}</div>}

      {Array.isArray(wc.variables) && wc.variables.length > 0 && (
        <div>
          <Text type="secondary" style={{ fontSize: 12 }}>{t('arVars', '可调参数')}</Text>
          {(wc.variables as any[]).map(v => (
            <div key={String(v.name)} style={{ fontSize: 12.5, lineHeight: 1.7 }}>
              · {String(v.label || v.name)}：
              {Array.isArray(v.options) ? v.options.join(' / ')
                : (v.min !== undefined || v.max !== undefined) ? `${v.min}~${v.max}${v.step ? `，步长 ${v.step}` : ''}${v.unit || ''}`
                  : String(v.default ?? '')}
              {v.default !== undefined && !Array.isArray(v.options) && `（默认 ${v.default}）`}
            </div>
          ))}
        </div>
      )}

      {Array.isArray(wc.presets) && wc.presets.length > 0 && (
        <div>
          <Text type="secondary" style={{ fontSize: 12 }}>{t('arPresets', '预设方案')}</Text>
          <div style={{ fontSize: 12.5, lineHeight: 1.7 }}>
            {(wc.presets as any[]).map(p => String(p.name)).filter(Boolean).join(' ｜ ')}
          </div>
        </div>
      )}

      {Array.isArray(wc.nodes) && wc.nodes.length > 0 && (
        <div>
          {(wc.nodes as any[]).map(n => (
            <div key={String(n.id)} style={{ marginBottom: 6 }}>
              <div style={{ fontSize: 13, fontWeight: 600 }}>{n.icon ? `${n.icon} ` : ''}{String(n.label || n.id)}</div>
              {n.details && htmlToLines(n.details).map((line, i) => (
                <div key={i} style={{ fontSize: 12.5, lineHeight: 1.7, color: 'rgba(0,0,0,.68)' }}>{line}</div>
              ))}
            </div>
          ))}
        </div>
      )}

      {Array.isArray(wc.edges) && wc.edges.length > 0 && (
        <div style={{ fontSize: 12.5, color: 'rgba(0,0,0,.6)' }}>
          {(wc.edges as any[]).map((e, i) => (
            <span key={i} style={{ marginRight: 10 }}>
              {String(e.from)} → {String(e.to)}{e.label ? `：${e.label}` : ''}
            </span>
          ))}
        </div>
      )}

      {wc.scoring && (
        <Text type="secondary" style={{ fontSize: 12 }}>
          {t('arScoring', '计分：答对 {{c}} 分，速度奖励 {{s}} 分', {
            c: String((wc.scoring as any).correctPoints ?? '-'),
            s: String((wc.scoring as any).speedBonus ?? '-'),
          })}
        </Text>
      )}

      <Text type="secondary" style={{ fontSize: 12 }}>
        {t('arWidgetNote', '互动组件的动画与作答在云端课堂里进行，存档只保留结构与文案。')}
      </Text>
    </Space>
  )
}

/** 兜底：未知场景类型，把 content 里的文案类字段捞出来 */
function FallbackBody({ scene }: { scene: any }) {
  const { t } = useTranslation('openmaic')
  const lines = useMemo(() => looseLines(scene), [scene])
  if (!lines.length) return <Text type="secondary" style={{ fontSize: 12 }}>{t('arNoText', '这一页没有可提取的文字（纯图或纯形状），需要细节请切到「原始 JSON」')}</Text>
  return (
    <Space direction="vertical" size={3} style={{ width: '100%' }}>
      {lines.map((l, i) => <div key={i} style={{ fontSize: 13, lineHeight: 1.7 }}>{l}</div>)}
    </Space>
  )
}

function SceneBody({ scene }: { scene: any }) {
  const ty = String(scene?.type || '')
  if (ty === 'slide') return <SlideBody scene={scene} />
  if (ty === 'quiz') return <QuizBody scene={scene} />
  if (ty === 'interactive' || ty === 'simulation') return <InteractiveBody scene={scene} />
  return <FallbackBody scene={scene} />
}

export default function ArchiveReader({ data }: { data: ArchiveData }) {
  const { t } = useTranslation('openmaic')
  const idx = data?.index || {}
  const stage = data?.stage?.stage || {}
  const agents = (stage.generatedAgentConfigs || []) as any[]
  const scenes = useMemo(() => sortedScenes(data), [data])
  const source = String(idx.source || '')

  if (!scenes.length) return <Text type="secondary">{t('noScenes', '暂无场景数据')}</Text>

  return (
    <Space direction="vertical" size={10} style={{ width: '100%' }}>
      <div>
        <div style={{ fontSize: 15, fontWeight: 600, lineHeight: 1.6 }}>
          {idx.title || stage.name || t('arUntitled', '未命名课堂')}
        </div>
        <Space size={6} wrap style={{ marginTop: 2 }}>
          <Text type="secondary" style={{ fontSize: 12 }}>
            {t('arMeta', '{{n}} 个场景 · 归档于 {{at}}', { n: scenes.length, at: fmtDate(idx.archived_at) })}
          </Text>
          {source && (
            <a onClick={() => window.open(source, '_blank')} style={{ fontSize: 12 }}>
              <ExportOutlined /> {t('arOpenCloud', '云端课堂')}
            </a>
          )}
        </Space>
        {stage.languageDirective && (
          <div style={{ fontSize: 12, color: 'rgba(0,0,0,.5)', marginTop: 4, lineHeight: 1.6 }}>
            {String(stage.languageDirective).slice(0, 160)}
          </div>
        )}
      </div>

      {agents.length > 0 && (
        <Collapse size="small" items={[{
          key: 'agents',
          label: t('arAgents', '授课角色 {{n}} 人', { n: agents.length }),
          children: (
            <Space direction="vertical" size={6} style={{ width: '100%' }}>
              {agents.map(a => (
                <div key={String(a.id)}>
                  <Space size={6}>
                    <Text strong style={{ fontSize: 13 }}>{String(a.name || a.id)}</Text>
                    <Tag style={{ marginInlineEnd: 0 }}>{String(a.role || '')}</Tag>
                  </Space>
                  {a.persona && (
                    <div style={{ fontSize: 12, color: 'rgba(0,0,0,.6)', lineHeight: 1.7 }}>{String(a.persona)}</div>
                  )}
                </div>
              ))}
            </Space>
          ),
        }]} />
      )}

      <Collapse
        size="small"
        defaultActiveKey={scenes.map((_, i) => String(i))}
        items={scenes.map((sc, i) => ({
          key: String(i),
          label: (
            <Space size={6} style={{ width: '100%' }}>
              <Tag color="blue" style={{ marginInlineEnd: 0 }}>{i + 1}</Tag>
              <Tag style={{ marginInlineEnd: 0 }}>{TYPE_CN[String(sc.type || '')] || sc.type || t('arScene', '场景')}</Tag>
              <Text strong style={{ fontSize: 13 }}>{String(sc.title || '')}</Text>
              {sc.type === 'quiz' && Array.isArray(sc.content?.questions) && (
                <Text type="secondary" style={{ fontSize: 12 }}>
                  {t('arQCount', '{{n}} 题', { n: sc.content.questions.length })}
                </Text>
              )}
            </Space>
          ),
          children: <SceneBody scene={sc} />,
        }))}
      />
    </Space>
  )
}