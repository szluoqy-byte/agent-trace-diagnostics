import { useState } from 'react'
import OptionalText from '../../components/OptionalText'
import { Download } from 'lucide-react'
import {Dialog} from '../../components/Dialog'
import {engineForAlgorithm, engineLabel, engines} from '../../branding'
import { post } from '../../api'
import type { Job, Message, ReviewData } from '../../types'
import {modelCriticalStep} from './DiagnosisComparison'
import AttributionCheck from './AttributionCheck'

export function ReviewDialog({job, messages, onClose, onDone}: {job:Job; messages?:Message[]; onClose:()=>void; onDone:()=>void}) {
  const report = job.result!
  const synthesis = report.synthesis
  const needsExplanation = synthesis
    ? synthesis.strategy === 'lightweight_v1' && (synthesis.status !== 'completed' || !synthesis.diagnosis?.root_cause)
    : report.root_selection?.explanation_status === 'step_only'
  const preferred = synthesis?.preferred_engine
  const source = preferred && preferred !== report.comparison?.primary ? report.engine_runs?.[preferred]?.report : report
  const original = synthesis?.summary ? {
    critical_step:modelCriticalStep(report), summary:synthesis.summary, category:preferred ? source?.attribution?.category ?? '' : '',
  } : report.attribution!
  const saved = job.reviews?.[0]?.data
  const initial = saved ?? (needsExplanation ? {...original, summary:''} : original)
  const [value, setValue] = useState<ReviewData>({
    decision:saved?.decision ?? (needsExplanation ? 'modified' : 'confirmed'), critical_step:initial.critical_step,
    category:initial.category, summary:initial.summary, notes:saved?.notes ?? '',
  })
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const editable = value.decision !== 'confirmed'
  const canChooseStep = value.decision === 'modified'
  const freeStepChoice = source?.algorithm === 'AgentDebugX' || source?.algorithm === 'CHIEF'
  const steps = messages?.filter(message => freeStepChoice || message.role !== 'user' && message.judgable !== false)
  function chooseDecision(decision:string) {
    setError('')
    setValue(old=>{
      if(decision === 'confirmed') {
        return {...old, decision, critical_step:original.critical_step, category:original.category, summary:original.summary}
      }
      return {...old, decision, critical_step:decision==='rejected'?null:old.critical_step}
    })
  }
  async function save() {
    if(busy||!value.summary.trim())return
    setBusy(true)
    setError('')
    try {
      await post(`/jobs/${job.id}/reviews`,value)
      onDone()
    } catch(e) {
      setError((e as Error).message)
    } finally {
      setBusy(false)
    }
  }
  return <Dialog title="人工复核" onClose={onClose} busy={busy}>
    <form onSubmit={event=>{event.preventDefault();void save()}}>
      <div className="modal-body review-form">
        {!saved&&job.review_status!=='waived'?<AttributionCheck check={report.attribution_check} reasons={job.review_reasons}/>:null}
        <label>复核决定<select value={value.decision} disabled={busy} onChange={event=>chooseDecision(event.target.value)}>
          {!needsExplanation && <option value="confirmed">确认模型结论</option>}<option value="modified">修改结论</option><option value="rejected">驳回结论</option>
        </select></label>
        {needsExplanation && canChooseStep && <p className="muted">请核对关键步骤，补充该步的操作与失败原因。</p>}
        {!editable?<div className="review-conclusion">
          <strong>{value.critical_step!=null?'关键步骤 #'+value.critical_step:'未定位关键步骤'}</strong>
          {value.category?<span>{value.category}</span>:null}
          <p>{value.summary}</p>
        </div>:<>
          {value.decision==='rejected'?<p className="muted">驳回将清空关键步骤，原始诊断仍可查看。</p>:null}
          <div className="form-row">
            {canChooseStep?<label>关键步骤（可留空）
              {steps?<select value={value.critical_step??''} disabled={busy}
                onChange={event=>setValue({...value,critical_step:event.target.value===''?null:Number(event.target.value)})}>
                <option value="">未确定</option>{steps.map(step=><option key={step.step} value={step.step}>#{step.step} · {step.role}{step.name?' · '+step.name:''}</option>)}
              </select>:<input type="number" min="0" step="1" disabled={busy} value={value.critical_step??''}
                onChange={event=>setValue({...value,critical_step:event.target.value===''?null:Number(event.target.value)})}/>}
            </label>:null}
            <label>根因类别<input maxLength={200} disabled={busy} value={value.category} onChange={event=>setValue({...value,category:event.target.value})}/></label>
          </div>
          <label>诊断结论<textarea required maxLength={5000} rows={4} disabled={busy} value={value.summary} onChange={event=>setValue({...value,summary:event.target.value})}/></label>
        </>}
        <OptionalText label="复核说明" value={value.notes} maxLength={5000} disabled={busy}
          placeholder="判断依据、待补充证据或验证计划" onChange={notes=>setValue({...value,notes})}/>
        {error?<p className="error-inline" role="alert">{error}</p>:null}
      </div>
      <footer><button type="button" className="secondary" disabled={busy} onClick={onClose}>取消</button><button className="primary" disabled={busy||!value.summary.trim()}>{busy?'保存中…':'保存复核'}</button></footer>
    </form>
  </Dialog>
}

export function ExportDialog({job, onClose}: {job: Job; onClose:()=>void}) {
  const result = job.result
  const quality = result?.analysis_kind === 'process_quality'
  const primary = engineForAlgorithm(result?.algorithm)
  const base = '/api/jobs/' + job.id
  return <Dialog title={quality ? '导出评估报告' : '导出诊断报告'} onClose={onClose}>
    <div className="modal-body">
      <p className="muted">选择导出格式。{quality ? '完整 JSON 包含轨迹与过程评估结果。'
        : '完整 JSON 包含轨迹内容和已有的诊断、建议及复核记录。'}</p>
      <div className="export-options">
        <a className="secondary" href={base+'/export?format=md'} download><Download size={18}/>Markdown 报告</a>
        <a className="secondary" href={base+'/export?format=json'} download><Download size={18}/>完整 JSON 记录</a>
        {!quality && engines.map(engine=>{
          const current = engine === primary ? result : result?.engine_runs?.[engine]?.report
          const saved = current?.official_output && Object.keys(current.official_output).length
          const stage = saved ? engine : engine==='trajdebug' && result?.provenance?.run_id ? 'final' : null
          return stage && <a key={engine} className="secondary" href={base+'/artifacts/'+stage} download>
            <Download size={18}/>{engineLabel(engine)} 原始报告
          </a>
        })}
        {job.feedback?.status === 'completed' &&
          <a className="secondary" href={base+'/feedback/export'} download><Download size={18}/>历史改进建议 JSON</a>}
      </div>
    </div>
  </Dialog>
}
