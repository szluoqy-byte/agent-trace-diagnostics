import {trackTask} from '../quality/navigation'
import {useEffect,useRef,useState} from 'react'
import {ArrowLeft, Play, RotateCcw, Search} from 'lucide-react'
import {post} from '../../api'
import {Dialog} from '../../components/Dialog'
import {Badge,useResource,useWorkspace} from '../../workspace'
import type {Evidence,Trace} from '../../types'
import {TaskActions} from '../tasks/TaskControls'
import {displayTaskName,taskKindNames} from '../tasks/taskNames'
import DiagnosisModelField,{useDiagnosisModels} from '../tasks/DiagnosisModelField'
import {businessOutcomes,isAnalyzing,openLibraryTask} from '../traces/libraryState'
import ExecutionTrace from '../traces/ExecutionTrace'
import InspectionReport,{InspectionBadge} from './InspectionReport'
import {adoptedCurrent,apiPath,inspectionPath,inspectionResultFilters,inspectionReviews,outcomeTarget,taskLabels,
  type InspectionFilter,type InspectionItem,type InspectionTask} from './inspections'
import './inspection.css'

const poll=(task:InspectionTask)=>isAnalyzing(task.status)?2200:0

function Start({task,onClose}:{task:InspectionTask;onClose:()=>void}) {
  const {busy,action}=useWorkspace()
  const [id,setId]=useState(task.model_connection_id??'')
  const remaining=task.items.filter(item=>!item.skipped&&!item.current_business_analysis).length
  const models=useDiagnosisModels(id,remaining>0)
  const [error,setError]=useState('')
  async function start(){
    if(remaining&&!models.selected)return
    const body=remaining?{model_connection_id:models.selected?.id}:{skip_only:true}
    const result=await action(()=>post(apiPath(task.id)+'/start',body),undefined,setError)
    if(result)onClose()
  }
  return <Dialog title="启动结果质检" onClose={onClose} busy={busy}>
    <div className="modal-body review-form">
      {remaining?<><DiagnosisModelField options={models} label="质检模型" disabled={busy} onChange={setId}/>
        <p>当前待质检 {remaining} 条。将向所选模型发送待检轨迹的任务要求、业务结果和执行记录节选。已跳过的轨迹和后来补充了业务分析的轨迹均不会发送。</p></>:
        <p>待检轨迹均已补充业务分析。可以将其全部标为已跳过并完成任务，无需调用模型。</p>}
      {error?<p className="error-inline" role="alert">{error}</p>:null}
    </div>
    <footer><button className="secondary" onClick={onClose} disabled={busy}>取消</button>
      <button className="primary" disabled={busy||remaining>0&&!models.selected} onClick={()=>void start()}>{remaining?'开始质检':'跳过并完成'}</button></footer>
  </Dialog>
}

function Source({taskId,item,selection,onBack}:{
  taskId:string;item:InspectionItem;selection:Evidence|null;onBack:()=>void
}) {
  const {version,refresh}=useWorkspace()
  const {data,error}=useResource<{trace:Trace}>(apiPath(taskId)+'/traces/'+encodeURIComponent(item.trace_id),version)
  return <div className="trace-detail-screen">
    <header className="trace-detail-header">
      <div className="ws-heading">
        <div><h1>{item.title}</h1><p>质检证据{selection?.step!=null?' · 步骤 #'+selection.step:''}</p></div>
        <button className="secondary" onClick={onBack}><ArrowLeft size={15}/>返回结果质检</button>
      </div>
    </header>
    <div className="trace-detail-panes"><div className="trace-detail-pane">
      {data?<ExecutionTrace trace={data.trace} selection={selection} criticalStep={null}/>:
        error?<p role="alert">{error} <button className="text-button" onClick={refresh}>重新加载</button></p>:'正在读取轨迹…'}
    </div></div>
  </div>
}

const recordLabels={unresolved:'待核对',adopted:'已采纳',deferred:'已暂缓',skipped:'已跳过'}
function recordOf(item:InspectionItem) {
  if(item.skipped)return 'skipped'
  if(item.review?.adoption)return 'adopted'
  if(item.review?.decision==='deferred')return 'deferred'
  if(item.review?.decision||!item.result)return
  const {assessment,status}=item.result.inspection
  // Match the task summary's pending count after excluding ready-to-adopt suggestions.
  if(assessment){
    if(!item.outdated&&(assessment.conflict||assessment.outcome==='unknown'))return 'unresolved'
  }else if(status==='risk'||status==='insufficient')return 'unresolved'
}

function rowContext(item:InspectionItem) {
  const agent=(item.agent_name||'未识别 Agent')+(item.agent_version?' · '+item.agent_version:'')
  const draft=item.result?.inspection.assessment
  const decision=item.review&&inspectionReviews[item.review.decision]
  if(!draft)return [agent,businessOutcomes[item.outcome],decision||(item.outdated?'已更新':'')].filter(Boolean).join(' · ')
  if(item.outdated&&!adoptedCurrent(item))return agent+' · 业务记录已更新'
  if(item.review?.adoption&&item.current_outcome!==draft.outcome)return agent+' · 已判为'+businessOutcomes[item.current_outcome]
  if(decision)return agent+' · '+decision
  return item.outcome==='unknown'?agent:agent+' · 原判'+businessOutcomes[item.outcome]
}

function matches(item:InspectionItem, filter:string) {
  const draft=item.result?.inspection.assessment
  if(filter==='conflicts')return draft?.conflict
  if(filter.startsWith('suggested_'))return draft&&!draft.conflict&&filter==='suggested_'+draft.outcome
  if(filter==='failed'||filter==='cancelled')return item.status===filter
  return filter==='all'||item.result?.inspection.status===filter
}

function InspectionQueue({task,params}:{task:InspectionTask;params:URLSearchParams}) {
  const {busy,go,action}=useWorkspace()
  const [starting,setStarting]=useState(false)
  const [source,setSource]=useState<{item:InspectionItem;selection:Evidence|null}|null>(null)
  const [search,setSearch]=useState('')
  const [business,setBusiness]=useState('')
  const [notes,setNotes]=useState<Record<string,string>>({})
  const selected=useRef<HTMLButtonElement>(null)
  const {id,name,counts,status}=task
  const active=isAnalyzing(status)
  const draft=status==='draft'
  const businessMode=counts.assessed>0
  const filters:InspectionFilter[]=[['all','全部',counts.total]]
  if(!draft)filters.push(...inspectionResultFilters(counts))
  const requested=params.get('filter')
  const filter=filters.find(([key])=>key===requested)?.[0]??'all'
  const results=task.items.filter(row=>matches(row,filter))
  const records=Object.entries(recordLabels).filter(([key])=>results.some(row=>recordOf(row)===key))
  // Older links stored the processing record in the main filter.
  const record=records.find(([key])=>key===(params.get('record')??requested))?.[0]??''
  const query=search.trim().toLowerCase()
  const items=results.filter(row=>(!record||recordOf(row)===record)&&(!business||row.outcome===business)
    &&(!query||[row.title,row.trace_id,row.agent_name,row.agent_version].some(text=>text?.toLowerCase().includes(query))))
  const adopted=task.items.filter(row=>adoptedCurrent(row)&&!(row.current_outcome==='failed'&&row.linear_error))
  const accepted=adopted.filter(row=>!row.diagnosis_task_id&&!isAnalyzing(row.diagnosis))
  const diagnosis=adopted[0]?.diagnosis_task_id
  const sharedDiagnosis=diagnosis&&adopted.every(row=>row.diagnosis_task_id===diagnosis)
  const item=items.find(row=>row.trace_id===params.get('trace'))??items.find(row=>row.result)??items[0]
  useEffect(()=>{selected.current?.scrollIntoView?.({block:'nearest'})},[item?.trace_id,source])
  function update(key:string,trace?:string,recordFilter='') {
    const q=new URLSearchParams()
    if(key!=='all')q.set('filter',key)
    if(recordFilter)q.set('record',recordFilter)
    if(trace)q.set('trace',trace)
    go(inspectionPath(id,q),true)
  }
  return <>
    {source?<Source taskId={id} item={source.item} selection={source.selection} onBack={()=>setSource(null)}/>:null}
    <div className="inspection-workspace" hidden={!!source}>
      <div className="ws-breadcrumb"><a href="#/tasks">分析任务</a><span>/</span>{taskKindNames.inspection}</div>
      <div className="ws-heading">
        <div>
          <div className="ws-heading-title ws-task-title"><h1 title={name}>{displayTaskName(name)}</h1>
            <Badge value={status}>{taskLabels[status]}</Badge></div>
          <p>纳入 {counts.included} 条{counts.skipped>0?' · 跳过 '+counts.skipped+' 条':''}
            {active?' · 已处理 '+(counts.completed+counts.failed)+' / '+counts.included+' 条':''}
            {task.model?' · '+task.model:''}{' · '+(task.prompt_language==='zh'?'中文':'English')}
            {task.config?.engine?<> · <span>质检版本 {task.config.engine}</span></>:null}</p>
        </div>
        <div className="ws-actions">
          <a className="secondary" href={trackTask(id)}>质量看板</a>
          {sharedDiagnosis?<a className="primary" href={'#/tasks/'+diagnosis}>查看轨迹诊断</a>:null}
          {accepted.length>0&&adopted.length>1?<button className="secondary" disabled={busy}
            title="仅带入本任务已采纳、业务记录未变更且没有关联诊断的可分析轨迹，不受筛选影响"
            onClick={()=>openLibraryTask(new URLSearchParams(),accepted.map(outcomeTarget),location.hash.slice(1),id)}>
            {accepted.length===adopted.length?'诊断已采纳的':'诊断剩余'} {accepted.length} 条</button>:null}
          {draft?<button className="primary" disabled={busy} onClick={()=>setStarting(true)}><Play size={15}/>启动结果质检</button>:null}
          {counts.failed>0&&!active&&status!=='cancelled'?<button className="secondary" disabled={busy}
            onClick={()=>void action(()=>post(apiPath(id)+'/retry'),'已重新检查失败项的质检范围')}>
            <RotateCcw size={15}/>重试失败项</button>:null}
          <TaskActions kind="inspection" task={task} blocked={active?'质检正在处理，结束后可删除。':undefined}
            exportUrl={draft?undefined:'/api'+apiPath(id)+'/export'}/>
        </div>
      </div>
      {filters.length>1?<div className="ws-tabs inspection-filters" role="group" aria-label="按质检结果筛选">
        {filters.map(([key,label,n])=>
          <button key={key} aria-pressed={filter===key} onClick={()=>{setSearch('');setBusiness('');update(key)}}>
            {label} <span>{n}</span></button>)}
      </div>:null}
      <div className="inspection-layout">
        <aside className="ws-surface inspection-queue">
          <div className="ws-filters">
            <label><Search size={16}/><input type="search" value={search} onChange={e=>setSearch(e.target.value)}
              placeholder="搜索轨迹或 Agent" aria-label="搜索轨迹或 Agent"/></label>
            <select value={business} onChange={e=>setBusiness(e.target.value)} aria-label="按创建时的业务结果筛选">
              <option value="">{businessMode?'全部原始业务结果':'全部业务结果'}</option>
              {Object.entries(businessOutcomes).map(([key,label])=><option key={key} value={key}>{label}</option>)}
            </select>
            {records.length>0?<select value={record} aria-label="按处理记录筛选"
              onChange={e=>update(filter,undefined,e.target.value)}>
              <option value="">全部处理记录</option>
              {records.map(([key,label])=><option key={key} value={key}>{label}</option>)}
            </select>:null}
          </div>
          <div className="inspection-rows" role="group" aria-label="质检轨迹">
            {items.map(row=><button key={row.trace_id} aria-pressed={item===row} ref={item===row?selected:null}
              onClick={()=>update(filter,row.trace_id,record)}>
              <span><strong title={row.title}>{row.title}</strong>
                <small>{rowContext(row)}</small>
              </span>
              <InspectionBadge item={row}/>
            </button>)}
          </div>
        </aside>
        {item?<InspectionReport key={item.trace_id} item={item} taskId={id} onView={selection=>setSource({item,selection:selection??null})}
          onResume={()=>update(filter,item.trace_id)}
          notes={notes[item.trace_id]??''} setNotes={value=>setNotes(previous=>({...previous,[item.trace_id]:value}))}/>:
          <div className="ws-surface empty" role="status">
            <p>没有符合条件的轨迹。</p>
            <button className="text-button" onClick={()=>{setSearch('');setBusiness('');update('all')}}>查看全部轨迹</button>
          </div>}
      </div>
    </div>
    {starting?<Start task={task} onClose={()=>setStarting(false)}/>:null}
  </>
}

export default function InspectionDetail({id,params}:{id:string;params:URLSearchParams}) {
  const {refresh,version}=useWorkspace()
  const {data,error}=useResource<InspectionTask>(apiPath(id),version,poll)
  return <>
    {error?<div className="ws-actions" role="alert"><p className="error-inline">{error}</p>
      <button className="text-button" onClick={refresh}>重新加载</button><a href="#/tasks">返回分析任务</a></div>:null}
    {data?<InspectionQueue task={data} params={params}/>:!error?<p role="status">正在读取质检结果…</p>:null}
  </>
}
