// 本场战报弹窗（投屏页结束本场时弹）：红榜 + 每局逐关的展示在 LadderSessionReport，
// 这里只做壳 + 「查看全部记录」入口（跳活动记录页并深链到这一场）。
import { Button, Modal } from 'antd'
import { useNavigate } from 'react-router-dom'
import { useTranslation } from 'react-i18next'
import { getSessionReport } from '../../../api/classLadder'
import LadderSessionReport from './LadderSessionReport'

interface Props {
  report: Awaited<ReturnType<typeof getSessionReport>> | null
  onClose: () => void
}

export default function LadderReportModal({ report, onClose }: Props) {
  const { t } = useTranslation('classLadder')
  const navigate = useNavigate()
  const sid = report?.session?.session_id
  return (
    <Modal
      open={Boolean(report)} onCancel={onClose} footer={null} width={900}
      title={[t('reportTitle'), report && report.session ? report.session.class : null].filter(Boolean).join(' · ')}
    >
      {report && (
        <>
          <LadderSessionReport board={report.board} runs={report.runs} />
          {sid ? (
            <div style={{ marginTop: 12, textAlign: 'right' }}>
              <Button type="link" onClick={() => { onClose(); navigate(`/class-ladder?session_id=${sid}`) }}>
                {t('recordsViewAll')} →
              </Button>
            </div>
          ) : null}
        </>
      )}
    </Modal>
  )
}
