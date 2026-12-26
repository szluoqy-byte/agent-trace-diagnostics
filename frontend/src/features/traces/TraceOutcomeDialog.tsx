import {useState} from 'react'
import {api} from '../../api'
import {businessOutcomes} from './libraryState'
import type {KnownOutcome,LibrarySelection} from './libraryState'
import {useWorkspace} from '../../workspace'
import {Dialog} from '../../components/Dialog'
import OptionalText from '../../components/OptionalText'
import OutcomeDeviationField from './OutcomeDeviationField'

export type OutcomeTarget = LibrarySelection & {outcome_deviation?:string; business_analysis?:string; business_revision?:number; has_result?:boolean}
interface OutcomeResult {updated_ids:string[]; skipped:{id:string; reason:string}[]}

export default function TraceOutcomeDialog({targets,batch=false,onClose,onSaved}: {
  targets:OutcomeTarget[]; batch?:boolean; onClose:()=>void; onSaved?:(ids:string[],outcome:KnownOutcome)=>void
}) {
  const {busy,action,notify} = useWorkspace()
  // Inspection reports poll while this dialog is open. Compare against the initial edit.
  const [target] = useState(batch ? undefined : targets[0])
  const original = target?.outcome
  const editing = original === 'failed' || original === 'succeeded'
  const [outcome,setOutcome] = useState<KnownOutcome|''>(editing ? original : '')
  const originalAnalysis = target?.business_analysis ?? ''
  const [analysis,setAnalysis] = useState(originalAnalysis)
  const [editedDeviation,setDeviation] = useState(original==='failed' ? target?.outcome_deviation ?? '' : undefined)
  const deviation = editedDeviation ?? analysis
  const [error,setError] = useState('')
  const [result,setResult] = useState<OutcomeResult|null>(null)
  const pending = targets.filter(trace => trace.outcome === 'unknown')
  const ids = batch ? pending.map(trace => trace.id) : target ? [target.id] : []
  const skippedTitles = result ? new Map(targets.map(trace=>[trace.id,trace.title])) : null
  const title = batch ? '批量补充业务结果' : editing ? '编辑业务结果' : '补充业务结果'
  const value = outcome || 'unknown'
  const unchanged = batch ? !outcome : value === original && (value === 'failed'
    ? deviation.trim() === (target?.outcome_deviation ?? '') : analysis.trim() === originalAnalysis)
  const previousReport = editing && (target?.has_result || target?.diagnosis === 'outdated')

  async function save() {
    if (busy || !ids.length || result || unchanged) return
    setError('')
    const note = deviation.trim()
    const body = {outcome:value,...(value === 'failed' ? {outcome_deviation:note} : {})}
    const saved = await action(async () => {
      if (batch) return api<OutcomeResult>('/trace-library/outcomes', {
        method:'PATCH', headers:{'Content-Type':'application/json'}, body:JSON.stringify({ids,...body}),
      })
      await api('/trace-library/' + encodeURIComponent(ids[0]) + '/outcome', {
        method:'PATCH', headers:{'Content-Type':'application/json'},
        body:JSON.stringify({...body, expected_revision:target?.business_revision,
          expected_business_analysis:originalAnalysis,...(value !== 'failed' ? {business_analysis:analysis.trim()} : {})}),
      })
      return {updated_ids:ids,skipped:[]}
    }, undefined, setError)
    if (!saved) return
    if (value !== 'unknown') onSaved?.(saved.updated_ids,value)
    if (saved.skipped.length) {
      setResult(saved)
    } else {
      notify(batch ? '已设置 ' + saved.updated_ids.length + ' 条轨迹的业务结果'
        : value === original && value !== 'failed' ? '业务结果分析已更新' : editing ? '业务结果已更新' : '已补充业务结果')
      onClose()
    }
  }

  return <Dialog title={title} onClose={onClose} busy={busy}>
    <form onSubmit={event=>{event.preventDefault();void save()}}>
      <div className="modal-body review-form">
        {result ? <>
          <p role="status">已设置 {result.updated_ids.length} 条轨迹，跳过 {result.skipped.length} 条。</p>
          <ul className="task-review-skipped" aria-label="跳过的轨迹">
            {result.skipped.map(item=><li key={item.id}>
              <strong>{skippedTitles?.get(item.id) ?? item.id}</strong><span>{item.reason}</span>
            </li>)}
          </ul>
        </> : <>
          <p className="muted">{batch ? `将为所选轨迹中 ${pending.length} 条结果未知的记录设置业务结果。` : target?.title}</p>
          {batch && pending.length < targets.length ? <p className="muted">已填写结果的 {targets.length-pending.length} 条轨迹将保留原结果。</p> : null}
          {previousReport ? <p className="muted">已有任务保留当时的业务结果。可按更新后的结果新建分析任务。</p> : null}
          <label>业务结果<select autoFocus value={outcome} disabled={busy} onChange={event=>setOutcome(event.target.value as KnownOutcome)}>
            <option value="" disabled={batch || editing}>{batch || editing ? '请选择业务结果' : '暂不判定，保留未知'}</option>
            <option value="failed">{businessOutcomes.failed}</option><option value="succeeded">{businessOutcomes.succeeded}</option>
          </select></label>
          {outcome === 'succeeded' && original === 'failed' && target?.outcome_deviation
            ? <p className="muted">保存为业务成功后，当前偏差说明将清空。</p> : null}
          {outcome === 'failed' && originalAnalysis
            ? <p className="muted">请核对偏差说明。保存后它将替代原业务结果分析，并在失败诊断时发送给模型。</p> : null}
          {outcome === 'failed' ? <OutcomeDeviationField value={deviation} onChange={setDeviation} disabled={busy} shared={batch}/>
            : !batch ? <OptionalText label="业务结果分析" value={analysis} onChange={setAnalysis} disabled={busy}
              maxLength={5000} placeholder="例如，业务方核对了退款回执，金额正确，到账时间仍待确认。"
              hint="可记录业务方的验收标准、评估结论和依据，最多 5000 字。填写后，智能质检将跳过该轨迹。过程质量评估不使用此分析。"/> : null}
          {error ? <p className="error-inline" role="alert">{error}</p> : null}
        </>}
      </div>
      <footer>{result ? <button type="button" className="primary" onClick={onClose}>完成</button> : <>
        <button type="button" className="secondary" disabled={busy} onClick={onClose}>取消</button>
        <button type="submit" className="primary" disabled={busy || !ids.length || unchanged}>{busy ? '保存中…' : '保存'}</button>
      </>}</footer>
    </form>
  </Dialog>
}
