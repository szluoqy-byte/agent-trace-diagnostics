import './conclusion-status.css'

// Keep the stored human decision (including edits) separate from the three display labels.
export const conclusionLabels = {waived:'推荐采用', pending:'建议复核', human:'人工确认'}

export function ConclusionStatus({status, step, reason}:{
  status?:string|null; step?:number|null; reason?:string
}) {
  if (step == null || status === 'rejected' || status === 'not_applicable') return <>—</>
  const kind = status === 'confirmed' || status === 'modified' ? 'human'
    : status === 'waived' ? 'waived' : 'pending'
  const detail = kind === 'pending' ? reason : undefined
  const hint = kind === 'waived' ? '未发现需要复核的归因风险，可继续后续分析。步骤仍可能有误。'
    : kind === 'human' ? (status === 'modified' ? '已人工修正诊断结论' : '已人工确认原诊断结论')
    : detail || '请查看诊断依据，核对可能影响归因的疑点'
  return <>
    <span className={'status-tag ws-badge conclusion-status '+(kind === 'pending' ? 'yellow' : 'green')}
      title={hint}>{conclusionLabels[kind]}</span>
    {detail && <small className="ws-review-reason">{detail}</small>}
  </>
}
