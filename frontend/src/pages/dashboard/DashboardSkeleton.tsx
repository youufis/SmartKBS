/**
 * 看板骨架屏：按当前版式铺块，结构先到位、数字后填。
 * 版式切换时骨架跟着变，加载完成不出现“先单列后双列”的跳动。
 */
import React from 'react'
import { Card, Col, Row, Skeleton } from 'antd'

interface Props {
  isStudent?: boolean
  layout?: string
}

const Block: React.FC<{ rows?: number; title?: boolean; height?: number }> = ({ rows = 3, title = true, height }) => (
  <Card size="small" style={height ? { height } : undefined}>
    <Skeleton active title={title ? { width: '42%' } : false} paragraph={{ rows }} />
  </Card>
)

const DashboardSkeleton: React.FC<Props> = ({ isStudent = false, layout }) => {
  const studentInsight = isStudent && layout === 'insight'
  const teacherCockpit = !isStudent && layout === 'cockpit'

  const kpi = (
    <Row gutter={[16, 16]} style={{ marginBottom: 16 }}>
      {[0, 1, 2, 3].map((i) => (
        <Col xs={12} md={6} key={i}><Block rows={1} height={82} /></Col>
      ))}
    </Row>
  )

  const charts = (
    <Row gutter={[16, 16]} style={{ marginBottom: 16 }}>
      <Col xs={24} lg={8} xl={10}><Block rows={5} height={260} /></Col>
      <Col xs={24} md={12} lg={8} xl={6}><Block rows={5} height={260} /></Col>
      <Col xs={24} md={12} lg={8} xl={8}><Block rows={5} height={260} /></Col>
    </Row>
  )

  const feed = (
    <Row gutter={[16, 16]}>
      <Col xs={24} lg={16}><Block rows={6} /></Col>
      <Col xs={24} lg={8}><Block rows={6} /></Col>
    </Row>
  )

  /** 学生主列 + 侧栏 + 独占一行的动态时间线 */
  const studentFeed = (
    <>
      {feed}
      <div style={{ marginTop: 16 }}><Block rows={4} /></div>
    </>
  )

  const actions = (
    <>
      <Card size="small" style={{ marginBottom: 16 }}><Skeleton active title={false} paragraph={{ rows: 2, width: ['46%', '70%'] }} /></Card>
      <Card size="small" style={{ marginBottom: 16 }}><Skeleton active title={false} paragraph={{ rows: 2, width: ['52%', '66%'] }} /></Card>
    </>
  )

  return (
    <div aria-busy="true" aria-live="polite">
      <Card size="small" style={{ marginBottom: 16, borderRadius: 10 }}>
        <Skeleton active title={{ width: '38%' }} paragraph={{ rows: 1, width: ['60%'] }} />
      </Card>

      {studentInsight && (
        <>
          <Row gutter={[16, 16]} style={{ marginBottom: 16 }}>
            <Col xs={24} lg={14}><Block rows={1} /></Col>
            <Col xs={24} lg={10}><Block rows={1} /></Col>
          </Row>
          {kpi}
          {charts}
          {studentFeed}
        </>
      )}

      {!studentInsight && isStudent && (
        <>
          <Card size="small" style={{ marginBottom: 16 }}><Skeleton active title={false} paragraph={{ rows: 2, width: ['52%', '66%'] }} /></Card>
          <Row gutter={[16, 16]} style={{ marginBottom: 16 }}>
            {[0, 1, 2, 3].map((i) => <Col xs={12} md={12} lg={6} key={i}><Block rows={1} height={88} /></Col>)}
          </Row>
          {charts}
          {studentFeed}
        </>
      )}

      {!isStudent && (
        <>
          {teacherCockpit ? (
            <>
              {kpi}
              {charts}
              {actions}
              {feed}
            </>
          ) : (
            <>
              {actions}
              {kpi}
              {charts}
              {feed}
            </>
          )}
        </>
      )}
    </div>
  )
}

export default DashboardSkeleton
