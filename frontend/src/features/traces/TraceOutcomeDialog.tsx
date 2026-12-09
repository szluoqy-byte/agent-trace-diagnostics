import {useState} from 'react'
import {api} from '../../api'
import {businessOutcomes} from './libraryState'
import type {KnownOutcome,LibrarySelection} from './libraryState'
import {useWorkspace} from '../../workspace'
import {Dialog} from '../../components/Dialog'
import OutcomeDeviationField from './OutcomeDeviationField'

type Target = Pick<LibrarySelection,'id'|'title'|'outcome'> & {outcome_deviation?:string}
interface OutcomeResult {updated_ids:string[]; skipped:{id:string; reason:string}[]}

export default function TraceOutcomeDialog({targets,batch=false,onClose,onSaved}: {
  targets:Target[]; batch?:boolean; onClose:()=>void; onSaved?:(ids:string[],outcome:KnownOutcome)=>void
}) {
  const {busy,action,notify} = useWorkspace()
  const editing = !batch && targets[0]?.outcome === 'failed'
  const [outcome,setOutcome] = useState<KnownOutcome|''>(editing ? 'failed' : '')
  const [deviation,setDeviation] = useState(editing ? targets[0].outcome_deviation ?? '' : '')
  const [error,setError] = useState('')
  const [result,setResult] = useState<OutcomeResult|null>(null)
  const pending = targets.filter(trace => trace.outcome === 'unknown')
  const ids = editing ? [targets[0].id] : pending.map(trace => trace.id)
  const skippedTitles = result ? new Map(targets.map(trace=>[trace.id,trace.title])) : null
  const title = batch ? '批量设置业务结果' : editing ? '编辑业务结果偏差分析' : '补充业务结果'

  async function save() {
    if (!outcome || busy || !ids.length || result) return
    const value = outcome
    setError('')
    const note = deviation.trim()
    const body = {outcome:value,...(value === 'failed' && (note || editing) ? {outcome_deviation:note} : {})}
    const saved = await action(async () => {
      if (batch) return api<OutcomeResult>('/trace-library/outcomes', {
        method:'PATCH', headers:{'Content-Type':'application/json'}, body:JSON.stringify({ids,...body}),
      })
      await api('/trace-library/' + encodeURIComponent(ids[0]) + '/outcome', {
        method:'PATCH', headers:{'Content-Type':'application/json'}, body:JSON.stringify(body),
      })
      return {updated_ids:ids,skipped:[]}
    }, undefined, setError)
    if (!saved) return
    onSaved?.(saved.updated_ids,value)
    if (saved.skipped.length) {
      setResult(saved)
    } else {
      notify(batch ? '已设置 ' + saved.updated_ids.length + ' 条轨迹的业务结果' : editing ? '已保存偏差分析' : '已补充业务结果')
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
          {editing ? <p className="muted">修改从下一次分析起生效，已有报告保留当时使用的说明。</p> :
          <label>业务结果<select value={outcome} disabled={busy} onChange={event=>setOutcome(event.target.value as KnownOutcome)}>
            <option value="" disabled>请选择业务结果</option>
            <option value="failed">{businessOutcomes.failed}</option><option value="succeeded">{businessOutcomes.succeeded}</option>
          </select></label>}
          {outcome === 'failed' ? <OutcomeDeviationField value={deviation} onChange={setDeviation} disabled={busy} shared={batch}/> : null}
          {error ? <p className="error-inline" role="alert">{error}</p> : null}
        </>}
      </div>
      <footer>{result ? <button type="button" className="primary" onClick={onClose}>完成</button> : <>
        <button type="button" className="secondary" disabled={busy} onClick={onClose}>取消</button>
        <button type="submit" className="primary" disabled={!outcome || busy || !ids.length}>{busy ? '保存中…' : '保存'}</button>
      </>}</footer>
    </form>
  </Dialog>
}
