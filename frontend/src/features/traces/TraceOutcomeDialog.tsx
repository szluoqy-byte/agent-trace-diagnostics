import {useState} from 'react'
import {api} from '../../api'
import {businessOutcomes} from './libraryState'
import type {KnownOutcome,LibrarySelection} from './libraryState'
import {useWorkspace} from '../../workspace'
import {Dialog} from '../../components/Dialog'
import OutcomeDeviationField from './OutcomeDeviationField'

export type OutcomeTarget = LibrarySelection & {outcome_deviation?:string; business_revision?:number; has_result?:boolean}
interface OutcomeResult {updated_ids:string[]; skipped:{id:string; reason:string}[]}

export default function TraceOutcomeDialog({targets,batch=false,onClose,onSaved}: {
  targets:OutcomeTarget[]; batch?:boolean; onClose:()=>void; onSaved?:(ids:string[],outcome:KnownOutcome)=>void
}) {
  const {busy,action,notify} = useWorkspace()
  const original = !batch ? targets[0]?.outcome : undefined
  const editing = original === 'failed' || original === 'succeeded'
  const [outcome,setOutcome] = useState<KnownOutcome|''>(editing ? original : '')
  const [deviation,setDeviation] = useState(editing ? targets[0].outcome_deviation ?? '' : '')
  const [error,setError] = useState('')
  const [result,setResult] = useState<OutcomeResult|null>(null)
  const pending = targets.filter(trace => trace.outcome === 'unknown')
  const ids = batch ? pending.map(trace => trace.id) : targets.slice(0,1).map(trace=>trace.id)
  const skippedTitles = result ? new Map(targets.map(trace=>[trace.id,trace.title])) : null
  const title = batch ? '批量补充业务结果' : editing ? '编辑业务结果' : '补充业务结果'
  const unchanged = editing && outcome === original &&
    (outcome !== 'failed' || deviation.trim() === (targets[0].outcome_deviation ?? ''))
  const previousReport = editing && (targets[0].has_result || targets[0].diagnosis === 'outdated')

  async function save() {
    if (!outcome || busy || !ids.length || result || unchanged) return
    const value = outcome
    setError('')
    const note = deviation.trim()
    const body = {outcome:value,...(value === 'failed' && (note || editing) ? {outcome_deviation:note} : {})}
    const saved = await action(async () => {
      if (batch) return api<OutcomeResult>('/trace-library/outcomes', {
        method:'PATCH', headers:{'Content-Type':'application/json'}, body:JSON.stringify({ids,...body}),
      })
      await api('/trace-library/' + encodeURIComponent(ids[0]) + '/outcome', {
        method:'PATCH', headers:{'Content-Type':'application/json'},
        body:JSON.stringify({...body, expected_revision:targets[0].business_revision}),
      })
      return {updated_ids:ids,skipped:[]}
    }, undefined, setError)
    if (!saved) return
    onSaved?.(saved.updated_ids,value)
    if (saved.skipped.length) {
      setResult(saved)
    } else {
      notify(batch ? '已设置 ' + saved.updated_ids.length + ' 条轨迹的业务结果'
        : previousReport ? '业务结果已保存，重新分析后更新报告' : editing ? '业务结果已更新' : '已补充业务结果')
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
          <p className="muted">{batch ? `将为所选轨迹中 ${pending.length} 条结果未知的记录设置业务结果。` : targets[0]?.title}</p>
          {batch && pending.length < targets.length ? <p className="muted">已填写结果的 {targets.length-pending.length} 条轨迹将保留原结果。</p> : null}
          {previousReport ? <p className="muted">已有报告和复核保留当时的判定。保存后可按当前业务结果重新分析。</p> : null}
          <label>业务结果<select autoFocus value={outcome} disabled={busy} onChange={event=>setOutcome(event.target.value as KnownOutcome)}>
            <option value="" disabled>请选择业务结果</option>
            <option value="failed">{businessOutcomes.failed}</option><option value="succeeded">{businessOutcomes.succeeded}</option>
          </select></label>
          {outcome === 'succeeded' && original === 'failed' && targets[0].outcome_deviation
            ? <p className="muted">保存为业务成功后，当前偏差说明将清空。</p> : null}
          {outcome === 'failed' ? <OutcomeDeviationField value={deviation} onChange={setDeviation} disabled={busy} shared={batch}/> : null}
          {error ? <p className="error-inline" role="alert">{error}</p> : null}
        </>}
      </div>
      <footer>{result ? <button type="button" className="primary" onClick={onClose}>完成</button> : <>
        <button type="button" className="secondary" disabled={busy} onClick={onClose}>取消</button>
        <button type="submit" className="primary" disabled={!outcome || busy || !ids.length || unchanged}>{busy ? '保存中…' : '保存'}</button>
      </>}</footer>
    </form>
  </Dialog>
}
