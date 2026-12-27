import {useState} from 'react'
import {ArrowRight,CheckCircle2} from 'lucide-react'
import {dateLabel,post} from '../../api'
import {Dialog} from '../../components/Dialog'
import type {Evidence} from '../../types'
import {tracePath,useWorkspace} from '../../workspace'
import {businessOutcomes,isAnalyzing} from '../traces/libraryState'
import {adoptedCurrent,apiPath,inspectionReviews,type Adoption,type Assessment,type Decided,type InspectionItem} from './inspections'

export function BusinessAssessment({item,draft,onView}:{
  item:InspectionItem;draft:Assessment;onView:(ref:Evidence)=>void
}) {
  const unknown=draft.outcome==='unknown'
  const original=item.review?.adoption
  return <section className="business-assessment" aria-label="业务判定建议">
    <div className="assessment-title">
      <h3>{original?'原始质检建议':'业务判定建议'}</h3>
      <strong className={draft.outcome}>{unknown?'证据不足，暂不判定':businessOutcomes[draft.outcome]}</strong>
      {item.outcome!=='unknown'&&draft.adoptable?<span>与原结果一致，补充分析</span>:null}
    </div>
    {draft.conflict?<p className="inspection-notice">
      与原业务结果冲突，保留「{businessOutcomes[item.outcome]}」。请核对原文，修正原标签需单独编辑业务结果。
    </p>:null}
    <dl>
      {draft.goal?<><dt>业务目标</dt><dd>{draft.goal}</dd></>:null}
      {draft.actual?<><dt>实际交付</dt><dd>{draft.actual}</dd></>:null}
      <dt>{unknown?'判定边界':draft.outcome==='failed'?'偏差与影响':'成功依据'}</dt><dd>{draft.finding}</dd>
      {draft.missing?<><dt>待补证据</dt><dd>{draft.missing}</dd></>:null}
      {draft.evidence.length?<><dt>原文依据</dt><dd className="assessment-refs">
        {draft.evidence.map((ref,index)=><button type="button" key={index} title={ref.quote}
          aria-label={'查看判定依据 '+(index+1)+'，步骤 #'+ref.step}
          onClick={()=>onView(ref)}><b>#{ref.step}</b><span>{ref.quote}</span></button>)}
      </dd></>:null}
    </dl>
  </section>
}

type Props={
  taskId:string;item:InspectionItem;draft:Assessment;diagnose:(adoption?:Adoption)=>void
  notes:string;setNotes:(text:string)=>void;onResume:()=>void
}

export function AdoptionActions({taskId,item,draft,diagnose,notes,setNotes,onResume}:Props) {
  const {busy,action,refresh}=useWorkspace()
  const [modal,setModal]=useState<'edit'|'defer'|null>(null)
  const initial=item.outcome!=='unknown'?item.outcome:draft.outcome==='unknown'?'':draft.outcome
  const [outcome,setOutcome]=useState<Decided|''>(initial)
  const [texts,setTexts]=useState<Record<string,string>>(
    draft.adoptable?{[draft.outcome]:draft.analysis}:{})
  const [error,setError]=useState('')
  const blocked=busy||isAnalyzing(item.diagnosis)
  const value=texts[outcome]??''
  const cannotSave=blocked||!outcome||!value.trim()
  const noDiagnosis=(result:string)=>result==='failed'&&!!item.linear_error
  const body={trace_id:item.trace_id}
  function open(mode:typeof modal) {
    setError('')
    setModal(mode)
  }
  async function adopt(start:boolean,edited=false) {
    if(blocked||(edited&&cannotSave))return
    setError('')
    const saved=await action(()=>post<Adoption>(apiPath(taskId)+'/adopt',
      edited?{...body,outcome,analysis:value.trim()}:body),'已将业务结果和分析写入轨迹库',setError)
    if(!saved)return
    open(null)
    if(start)diagnose(saved)
  }
  async function defer(reset=false) {
    setError('')
    const saved=await action(()=>post(apiPath(taskId)+'/reviews',
      {...body,decision:reset?'reset':'deferred',notes:reset?'':notes.trim()}),
      reset?'已取消暂缓':'已暂缓，业务记录保持不变',setError)
    if(saved){
      open(null)
      setNotes('')
      if(reset)onResume()
    }
  }
  const failure=error?<p className="error-inline" role="alert">{error} <button type="button" className="text-button"
    onClick={()=>{open(null);refresh()}}>刷新记录</button></p>:null
  if(item.review?.adoption)return <footer className="inspection-review">
    <div><CheckCircle2 size={17}/><strong>{inspectionReviews[item.review.decision]}</strong>
      <time>{dateLabel(item.review.created_at)}</time>
      {item.diagnosis_task_id?<a className="secondary" href={'#'+tracePath(item.diagnosis_task_id,item.trace_id,new URLSearchParams())}>
        {item.diagnosis==='completed'?'查看本条诊断':'查看诊断进度'}</a>:adoptedCurrent(item)&&!noDiagnosis(item.current_outcome)?
        <button className="primary" disabled={blocked} onClick={()=>diagnose(item.review?.adoption)}>新建轨迹诊断任务</button>:null}
    </div>
  </footer>
  if(item.outdated)return null
  if(item.review?.decision==='deferred')return <footer className="inspection-review">
    <div><strong>已暂缓</strong><time>{dateLabel(item.review.created_at)}</time>
      <button className="secondary" disabled={busy} onClick={()=>void defer(true)}>取消暂缓</button></div>
    {item.review.notes?<p className="inspection-notes">{item.review.notes}</p>:null}{failure}
  </footer>
  return <footer className="inspection-review assessment-actions">
    <p>{isAnalyzing(item.diagnosis)?'请等该轨迹分析结束后再采纳。':draft.adoptable?
      (draft.outcome==='failed'?'采纳后，失败偏差分析将用于根因诊断。':'采纳后，成功依据存入轨迹库，可继续评估过程质量。')+
      '新建诊断时可先核对配置。':'核实后填写业务结果和分析。暂缓会保留当前业务记录。'}</p>
    {draft.outcome==='failed'&&item.linear_error?<p>{item.linear_error}</p>:null}
    <div>
      {draft.adoptable?<>
        {!noDiagnosis(draft.outcome)?<button className="primary" disabled={blocked}
          onClick={()=>void adopt(true)}>采纳并新建诊断<ArrowRight size={16}/></button>:null}
        <button className="secondary" disabled={blocked} onClick={()=>void adopt(false)}>仅采纳</button>
      </>:null}
      <button className={draft.adoptable?'secondary':'primary'} disabled={blocked}
        onClick={()=>open('edit')}>{draft.adoptable?'编辑后采纳':'补充判定与分析'}</button>
      <button className="text-button" disabled={busy} onClick={()=>open('defer')}>暂不判定</button>
    </div>
    {!modal?failure:<Dialog title={modal==='defer'?'暂不判定':draft.adoptable?'编辑后采纳':'补充判定与分析'}
      busy={busy} onClose={()=>open(null)}>
      <div className="modal-body review-form">
        <p className="muted">{item.title}</p>
        {modal==='defer'?<>
          <p>可在「处理记录」中筛选「已暂缓」，随时取消暂缓。</p>
          <label>暂缓原因（可选）<textarea value={notes} disabled={busy} maxLength={5000}
            onChange={event=>setNotes(event.target.value)} rows={3}/></label>
        </>:<>
          <label>业务结果<select value={outcome} disabled={busy||item.outcome!=='unknown'}
            onChange={event=>setOutcome(event.target.value as Decided)}>
            <option value="" disabled>请选择业务结果</option>
            <option value="failed">业务失败</option><option value="succeeded">业务成功</option>
          </select></label>
          {item.outcome!=='unknown'?<p className="muted">沿用已有成败标签，如需更正请单独编辑业务结果。</p>:null}
          {draft.missing?<p>{draft.missing}</p>:null}
          <label>{outcome==='failed'?'业务结果偏差分析':'业务结果分析'}
            <textarea rows={7} value={value} maxLength={5000} disabled={busy||!outcome}
              onChange={e=>setTexts({...texts,[outcome]:e.target.value})}
              placeholder={outcome==='failed'?'填写业务预期、实际交付及偏差影响':'填写验收标准和交付依据'}/></label>
          {outcome?<p className="muted">{outcome==='failed'?'偏差分析将随失败诊断发送给模型。':'成功依据保留在轨迹库，过程质量评估不使用此分析。'}</p>:null}
          {noDiagnosis(outcome)?<p>{item.linear_error}</p>:null}
        </>}
        {failure}
      </div>
      <footer><button className="secondary" disabled={busy} onClick={()=>open(null)}>取消</button>
        {modal==='defer'?<button className="primary" disabled={busy} onClick={()=>void defer()}>确认暂缓</button>:<>
          <button className="secondary" disabled={cannotSave} onClick={()=>void adopt(false,true)}>仅保存</button>
          {!noDiagnosis(outcome)?<button className="primary" disabled={cannotSave} onClick={()=>void adopt(true,true)}>保存并新建诊断</button>:null}
        </>}
      </footer>
    </Dialog>}
  </footer>
}
