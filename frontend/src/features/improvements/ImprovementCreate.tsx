import {useEffect, useState} from 'react'
import {RefreshCw, Plus} from 'lucide-react'
import {api,post} from '../../api'
import {useResource, useWorkspace} from '../../workspace'
import DiagnosisModelField, {useDiagnosisModels} from '../tasks/DiagnosisModelField'
import {exclusions, fullScope, improvementPath, type Preview, type Improvement, type ScopeRequest} from './improvements'
import {copyName,PromptLanguage,TaskCreateHeader,TaskSubmit} from '../tasks/TaskControls'
import ImprovementPicker from './ImprovementPicker'
import ScopeTable from './ScopeTable'

function Range({preview}:{preview:Preview}) {
  const [view,setView]=useState<'agents'|'all'|'excluded'>(preview.included?'agents':'excluded')
  const human=preview.agents.reduce((sum,a)=>sum+a.human,0)
  const allCases=fullScope(preview.version)
  const previous=preview.records.filter(r=>!r.reason && r.using_previous).length
  const earlier=preview.records.filter(r=>!r.reason && r.earlier_review).length
  const tasks=new Set(preview.records.filter(r=>!r.reason && r.task_id).map(r=>r.task_id))
  return <>
    <div className="imp-metrics">
      <div><span>已选轨迹</span><strong>{preview.total}</strong></div>
      <div><span>可纳入</span><strong>{preview.included}</strong></div>
      <div><span>Agent</span><strong>{preview.agents.length}</strong></div>
      {allCases?<div><span>人工结论</span><strong>{human}</strong></div>:
        <div><span>预计抽样</span><strong>{preview.agents.reduce((sum,a)=>sum+(a.sampled??0),0)}</strong></div>}
    </div>
    <div className="ws-segments imp-switch" role="group" aria-label="查看分析范围">
      <button type="button" className={view==='agents'?'active':''} aria-pressed={view==='agents'} onClick={()=>setView('agents')}>按 Agent</button>
      <button type="button" className={view==='all'?'active':''} aria-pressed={view==='all'} onClick={()=>setView('all')}>轨迹明细</button>
      <button type="button" className={view==='excluded'?'active':''} aria-pressed={view==='excluded'} onClick={()=>setView('excluded')}>未纳入 {preview.total-preview.included}</button>
    </div>
    {!preview.included?<p role="status" className="improvement-warning">暂无可用证据。请选择业务失败、已完成诊断且有可核对证据和 Agent 的轨迹。</p>:null}
    {view==='agents'?<>
      <div className="ws-table-frame ws-surface imp-agent-table">
        <div className="ws-table-scroll"><table><thead><tr><th>Agent</th><th>纳入</th><th>人工结论</th><th>AI 结论</th>{!allCases&&<th>抽样</th>}</tr></thead>
          <tbody>{preview.agents.map(g=><tr key={g.key}><td>{g.name}</td><td>{g.count}</td><td>{g.human}</td><td>{g.count-g.human}</td>{!allCases&&<td>{g.sampled}</td>}</tr>)}</tbody>
        </table></div>
      </div>
      {preview.included?<p className="muted">{tasks.size?'来源诊断任务 '+tasks.size+' 个 · ':''}人工结论 {human} 条 · AI 结论 {preview.included-human} 条。
        {allCases?'全部纳入的轨迹都参与分析。同一 Agent 的多条轨迹按主要问题归组，最多为优先级靠前的 10 组生成建议。':'每个 Agent 最多抽样 12 条，优先覆盖不同问题。'}</p>:null}
      {previous||earlier?<p className="improvement-warning">{previous?`${previous} 条采用上次完成的诊断。`:''}{earlier?`${earlier} 条更早的诊断有人工结论，本次采用当前诊断。`:''}可在轨迹明细核对。</p>:null}
      {preview.total>preview.included?<div className="imp-exclusions">
        {Object.entries(preview.exclusions).map(([k,count])=><button type="button" key={k} onClick={()=>setView('excluded')}>{exclusions[k]??k} · {count}</button>)}
      </div>:null}
    </>:<ScopeTable key={view} initialFilter={view} rows={preview.records}/>}
  </>
}

type Props={source?:string|null;selection?:{scope:ScopeRequest;back:string};onCreated:()=>void}

export default function ImprovementCreate(props:Props) {
  const {source}=props
  const {data,error}=useResource<Improvement>(source?'/improvement-tasks/'+encodeURIComponent(source):null)
  if(source&&!data)return <div className="empty">{error?<><p role="alert">{error}</p><a href="#/tasks">返回分析任务</a></>:'正在读取来源任务…'}</div>
  return <CreateForm {...props} original={data}/>
}

function copyScope(original:Improvement):ScopeRequest|undefined {
  const {records,source_task_id,source_run_id}=original.snapshot
  if(!records?.length)return
  return {trace_ids:records.map(row=>row.trace_id),source_task_id,source_run_id}
}

function CreateForm({original,selection,onCreated}:Props & {original:Improvement|null}) {
  const {busy,action,go}=useWorkspace()
  const [picker,setPicker]=useState(false)
  const [scope,setScope]=useState(()=>original?copyScope(original):selection?.scope)
  const [customName,setName]=useState<string|null>(()=>original?copyName(original.name):null)
  const [today]=useState(()=>new Date().toLocaleDateString('sv-SE'))
  const [goal,setGoal]=useState(original?.snapshot.goal??'')
  const [language,setLanguage]=useState<'zh'|'en'>(original?.config.prompt_language==='en'?'en':'zh')
  const [model,setModel]=useState(original?.config.model_connection_id??'')
  const models=useDiagnosisModels(model)
  const [preview,setPreview]=useState<Preview|null>(null)
  const [error,setError]=useState(''), [loadError,setLoadError]=useState('')
  const [reload,setReload]=useState(0)
  const body=JSON.stringify(scope)
  useEffect(()=>{
    if(!body)return
    const controller=new AbortController()
    setLoadError('');setPreview(null);setError('')
    api<Preview>('/improvement-tasks/preview',{method:'POST',headers:{'Content-Type':'application/json'},body,signal:controller.signal})
      .then(data=>{if(!controller.signal.aborted)setPreview(data)})
      .catch(err=>{if(!controller.signal.aborted)setLoadError(err.message)})
    return ()=>controller.abort()
  },[body,reload])
  function choose(next:ScopeRequest){
    setPicker(false);setPreview(null);setScope(next);setReload(n=>n+1)
  }
  const fromTask=!!scope?.source_run_id
  const origin=fromTask?preview?.records[0]?.task_name:preview?.agents.length===1?preview.agents[0].name:null
  const name=customName??((origin||'Agent').slice(0,74)+' 改进建议 · '+today)
  const ready=!!preview?.included&&!!name.trim()&&!busy&&!models.loading&&!models.missing&&!models.error
  async function create(start:boolean) {
    if(!ready||!preview||!scope||(start&&!models.selected))return
    const response=await action(()=>post<{id:string}>('/improvement-tasks',{
      ...scope, revision:preview.revision, name:name.trim(), goal:goal.trim(),
      model_connection_id:models.selected?.id, prompt_language:language, start,
    }),start?'改进建议任务已创建':'草稿已保存，尚未启动分析',setError)
    if(response){if(selection?.scope.trace_ids&&!selection.scope.source_run_id)onCreated();go(improvementPath(response.id),true)}
  }
  return <>
    <TaskCreateHeader kind="improvement" copy={!!original} back={selection?'#'+selection.back:undefined}
      description="按 Agent 汇总失败轨迹的诊断证据。优先采用人工结论，已驳回的结果不纳入。"/>
    <div className="ws-create-layout">
      <div>
        <section className="ws-surface ws-form-section">
          <h2><span>1</span>任务信息</h2>
          <label>任务名称<input required value={name} maxLength={100} onChange={e=>setName(e.target.value)}/></label>
          <label>优化目标（可选）<textarea maxLength={1000} value={goal} rows={2} placeholder="例如，重点分析工具调用前的参数校验和异常恢复" onChange={e=>setGoal(e.target.value)}/></label>
        </section>
        <section className="ws-surface ws-form-section imp-range">
          <header><h2><span>2</span>分析范围</h2>
            {scope?<button type="button" className="text-button" disabled={busy||(!preview&&!loadError)} onClick={()=>setReload(v=>v+1)}><RefreshCw size={14}/>刷新范围</button>:null}
          </header>
          {original?<p className="ws-info">来源任务 · {original.name}。副本会重新核对诊断和复核结论，原报告保持不变。</p>:null}
          {!scope&&original?<p className="improvement-warning">历史报告未保存完整轨迹范围，请重新选择轨迹。</p>:null}
          <p className="muted">{fromTask?'使用指定诊断任务当时的业务结果和诊断。':'从轨迹库选取已诊断的失败轨迹，使用当前可用的诊断结果。'}</p>
          <div className="ws-actions">
            <button type="button" className="secondary" disabled={busy} onClick={()=>setPicker(true)}><Plus size={15}/>{scope?'从轨迹库重新选择':'选择轨迹'}</button>
            {fromTask&&scope?.trace_ids?.length?<button className="text-button" disabled={busy}
              onClick={()=>choose({trace_ids:scope.trace_ids})}>相同轨迹改用最新诊断</button>:null}
          </div>
          {loadError?<p role="alert" className="error-inline">{loadError}</p>:preview?<Range preview={preview}/>:scope?<p role="status">正在核对诊断和证据…</p>:null}
        </section>
        <section className="ws-surface ws-form-section">
          <h2><span>3</span>分析配置</h2>
          <DiagnosisModelField label="分析模型" options={models} onChange={setModel} disabled={busy}/>
          <PromptLanguage value={language} onChange={setLanguage}/>
        </section>
      </div>
      <aside className="ws-surface ws-start-summary">
        <span className="ws-eyebrow">本次任务</span><h2>{name||'未命名任务'}</h2>
        <dl><dt>轨迹数量</dt><dd>{preview?.total??0} 条</dd><dt>可纳入</dt><dd>{preview?.included??0} 条</dd>
          <dt>Agent</dt><dd>{preview?.agents.length??0} 个</dd><dt>分析模型</dt><dd>{models.missing?'原模型不可用，请重新选择':models.selected?.model??'未选择'}</dd>
          <dt>提示词语言</dt><dd>{language==='zh'?'中文':'English'}</dd></dl>
        {preview?.included?<p className="muted">{fullScope(preview.version)?'模型按批次分析，调用次数取决于轨迹数量、问题分组和重试情况。':
          `预计调用模型 ${preview.agents.length} 次，重试可能增加调用。`}</p>:<p className="muted">请选择至少一条可纳入的轨迹。</p>}
        {error?<p className="error-inline" role="alert">{error}</p>:null}
        <TaskSubmit ready={ready} canStart={!!models.selected} onCreate={create} label="创建并生成建议"/>
        <p className="ws-help">保存时固定诊断证据。启动后按组向模型发送任务说明、验收偏差、诊断摘要、原文节选和优化目标。</p>
      </aside>
    </div>
    {picker?<ImprovementPicker onClose={()=>setPicker(false)} onConfirm={ids=>choose({trace_ids:ids})}/>:null}
  </>
}
