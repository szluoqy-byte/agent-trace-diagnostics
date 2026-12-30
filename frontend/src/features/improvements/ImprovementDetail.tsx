import {useState} from 'react'
import {ArrowLeft, Play, RotateCcw} from 'lucide-react'
import {dateLabel,post} from '../../api'
import {Dialog} from '../../components/Dialog'
import {displayTaskName,taskKindNames} from '../tasks/taskNames'
import {TaskActions} from '../tasks/TaskControls'
import DiagnosisModelField, {useDiagnosisModels} from '../tasks/DiagnosisModelField'
import Tabs from '../../components/Tabs'
import type {Job,Trace} from '../../types'
import {Badge,useResource,useWorkspace} from '../../workspace'
import TraceDiagnosisDetail, {TraceDiagnosisHeading} from '../traces/TraceDiagnosisDetail'
import AgentReport from './AgentReport'
import ScopeTable from './ScopeTable'
import {active, exclusions, fullScope, improvementPath, statusLabels, type Improvement} from './improvements'

const poll = (report:Improvement)=>active(report.status)?1800:0
const tabs=[{id:'results',label:'改进建议'},{id:'traces',label:'轨迹列表'},{id:'config',label:'数据与配置'}]

export function Config({report}:{report:Improvement}) {
  const {config,snapshot}=report
  const usage=Object.values(report.results).reduce((sum,r)=>({
    requests:sum.requests+(r.usage?.requests??0),input:sum.input+(r.usage?.prompt_tokens??0),
    output:sum.output+(r.usage?.completion_tokens??0)
  }),{requests:0,input:0,output:0})
  const taskNames=new Map(snapshot.records?.flatMap(r=>r.task_id?[[r.task_id,r.task_name] as const]:[]))
  return <div className="ws-content-scroll"><section className="ws-surface ws-config">
    <h3>分析范围</h3><dl>
      {report.name!==displayTaskName(report.name,true)?<><dt>原始名称</dt><dd>{report.name}</dd></>:null}
      {snapshot.goal?<><dt>优化目标</dt><dd>{snapshot.goal}</dd></>:null}
      <dt>来源</dt><dd>{snapshot.plan?'Agent 版本全部轨迹':snapshot.discovery_id?snapshot.discovery_name:!snapshot.records?'历史轨迹诊断任务':snapshot.source_task_id?'指定轨迹诊断任务':'轨迹库选择'}</dd>
      {taskNames.size?<><dt>来源任务</dt><dd>{[...taskNames.values()].join('、')}</dd></>:null}
      <dt>轨迹数量</dt><dd>已选 {snapshot.total} 条 · 业务失败 {snapshot.failed} 条 · 纳入 {snapshot.included} 条</dd>
      {snapshot.total>snapshot.included?<><dt>未纳入</dt><dd>{Object.entries(snapshot.exclusions).map(([k,v])=>(exclusions[k]??k)+' '+v+' 条').join(' · ')||'未保留明细'}</dd></>:null}
      <dt>证据范围</dt><dd>按任务创建时的证据分析，后续更改不影响已完成的报告。</dd>
      {fullScope(snapshot.version)?<><dt>问题归组</dt><dd>一条轨迹可关联多个问题，每个问题内按轨迹去重。占比以该 Agent {snapshot.discovery_id?'原共性挖掘任务':'本次'}纳入的轨迹数为分母，仅反映所选样本。{report.kind==='discovery'?'同一 Agent 内按执行行为和干预位置归组，单例与未归组证据单独列出。':'系统从各组中选取代表证据生成建议，引用数只统计建议实际引用的轨迹。'}</dd></>:null}
    </dl>
    <h3>模型与用量</h3><dl>
      <dt>分析模型</dt><dd>{report.model||'未调用模型'}</dd>
      <dt>提示词语言</dt><dd>{config.prompt_language==='zh'?'中文':config.prompt_language==='en'?'English':'未记录'}</dd>
      <dt>调用次数</dt><dd>{usage.requests} 次</dd>
      <dt>Token 用量</dt><dd>总计 {usage.input+usage.output} · 输入 {usage.input} · 输出 {usage.output}</dd>
      <dt>创建时间</dt><dd>{dateLabel(report.created_at)}</dd>
    </dl>
  </section></div>
}

export function StartImprovement({report,onClose}:{report:Improvement;onClose:()=>void}) {
  const {busy,action}=useWorkspace()
  const [model,setModel]=useState(report.config.model_connection_id??'')
  const [error,setError]=useState('')
  const models=useDiagnosisModels(model)
  const discovery=report.kind==='discovery'
  const restart=report.status!=='draft'
  const label=discovery?taskKindNames.discovery:taskKindNames.improvement
  const title=restart?'重新生成建议':'启动'+label
  async function submit(){
    if(!models.selected)return
    const result=await action(()=>post((discovery?'/discovery-tasks/':'/improvement-tasks/')+report.id+'/start',{
      model_connection_id:models.selected?.id,restart,
    }),label+'任务已加入队列',setError)
    if(result)onClose()
  }
  return <Dialog title={title} onClose={onClose} busy={busy}>
    <div className="modal-body">
      <p>使用任务保存的 {report.snapshot.included} 条轨迹的执行证据，{discovery?'在同一 Agent 内按执行行为和干预位置归组。':report.snapshot.discovery_id?'沿用已发现的问题及其成员。':'按 Agent 分组生成。'}</p>
      {restart?<p className="improvement-warning">{report.snapshot.discovery_id?'将沿用原问题分组，仅替换建议。':'将重新生成所有分组并替换当前结果。'}如需保留原报告或使用新的诊断结果，请复制任务。</p>:null}
      <DiagnosisModelField label="分析模型" options={models} onChange={setModel} disabled={busy}/>
      {error?<p className="error-inline" role="alert">{error}</p>:null}
    </div>
    <footer><button className="secondary" disabled={busy} onClick={onClose}>取消</button>
      <button className="primary" disabled={busy||!models.selected||models.loading||!!models.error} onClick={()=>void submit()}>{restart?'确认重新生成':'确认启动'}</button></footer>
  </Dialog>
}

export default function ImprovementDetail({id,params}:{id:string;params:URLSearchParams}) {
  const {version,go,action,busy}=useWorkspace()
  const [starting,setStarting]=useState(false)
  const path='/improvement-tasks/'+id
  const {data:report,error}=useResource<Improvement>(path,version,poll)
  if(!report)return <div className="empty">{error?<><p role="alert">{error}</p><a href="#/tasks">返回分析任务</a></>:'正在读取改进建议…'}</div>
  const draft=report.status==='draft'
  const visibleTabs=draft?tabs.slice(1):tabs
  const tab=visibleTabs.find(t=>t.id===params.get('tab'))?.id??visibleTabs[0].id
  const scope=report.snapshot
  const groups=scope.agents
  const records=scope.records??groups.flatMap(g=>g.samples.map(s=>({...s,agent_name:g.agent.name})))
  const running=active(report.status)
  const results=Object.values(report.results)
  const suggestions=results.flatMap(result=>result.suggestions??[])
  const issue=params.get('issue')
  const agent=issue?groups.find(g=>report.results[g.key]?.groups?.some(p=>p.issue_key===issue)):undefined
  const target=agent?report.results[agent.key]?.groups?.find(p=>p.issue_key===issue):undefined
  const high=suggestions.filter(item=>item.priority==='high').length
  const retry=report.status==='partial'||report.status==='failed'
  const change=(key:string,value:string)=>{
    const q=new URLSearchParams(params)
    q.delete('suggestion')
    q.delete('problem')
    q.delete('issue')
    q.set(key,value)
    go(improvementPath(id,q),true)
  }
  return <>
    <div className="ws-breadcrumb"><a href="#/tasks">分析任务</a><span>/</span>{taskKindNames.improvement}
      {scope.discovery_id?report.has_discovery?<a href={'#/issues/'+scope.discovery_id}>来源 · {scope.discovery_name}</a>:<span>来源问题已删除 · 保留原证据</span>:null}
    </div>
    <div className="ws-heading">
      <div><div className="ws-heading-title ws-task-title"><h1 title={report.name}>{displayTaskName(report.name,true)}</h1><Badge value={report.status}>{statusLabels[report.status]}</Badge></div>
      </div>
      <TaskActions kind="improvement" task={report} exportUrl={draft?undefined:'/api'+path}
        blocked={running?'生成中，完成后可删除。':undefined}/>
    </div>
    <div className="ws-run-row">
      <div className="imp-result-summary">
        {running?<strong>已处理 {results.filter(r=>!r.retrying).length} / {groups.length} 组</strong>:
          draft?null:<strong>{suggestions.length} 条建议</strong>}
        {!running&&high>0?<span className="imp-result-high">高优先级 {high} 条</span>:null}
        <span>纳入 {scope.included} / {scope.total} 条轨迹</span>
        {groups.length>1?<span>{groups.length} 个 Agent</span>:null}
        {draft?<span>{report.model||'未选择模型'}</span>:null}
      </div>
      <div>
        {retry?<button className="secondary" disabled={busy} onClick={()=>void action(()=>post(path+'/retry'),'已提交重试，保留已完成的 Agent 结果')}>
          <RotateCcw size={15}/>重试未完成分组</button>:null}
        {draft?<button className="primary" disabled={busy} onClick={()=>setStarting(true)}><Play size={15}/>启动改进建议</button>:
          report.status!=='cancelled'&&!report.run_id&&groups.length?<button className="secondary" disabled={busy||running} onClick={()=>setStarting(true)}>
            <RotateCcw size={15}/>重新生成建议</button>:null}
      </div>
    </div>
    {starting?<StartImprovement report={report} onClose={()=>setStarting(false)}/>:null}
    {error||report.error?<p className="error-inline" role="alert">{error||report.error}</p>:null}
    <Tabs id="improvements" label="改进建议任务内容" className="ws-tabs" items={visibleTabs} active={tab} onChange={value=>change('tab',value)}/>
    <div className="ws-fit-route imp-detail" role="tabpanel" id={'improvements-panel-'+tab} aria-labelledby={'improvements-tab-'+tab}>
      {tab==='traces'?<>
        {!scope.records?<p className="muted">{fullScope(scope.version)?'仅显示本次纳入分析的轨迹。':'历史报告仅保留了抽样轨迹，以下为当时的样本。'}</p>:null}
        <ScopeTable rows={records} report={report} params={params}/>
      </>:tab==='config'?<Config report={report}/>:groups.length?
        <AgentReport report={report} selected={agent?.key??params.get('agent')} expanded={target?.id??params.get('suggestion')} onSelect={value=>change('agent',value)}/>
        :<div className="empty">本次没有可用证据，请在数据与配置中查看范围。</div>}
    </div>
  </>
}

export function ImprovementEvidence({id,traceId,params,discover}:{id:string;traceId:string;params:URLSearchParams;discover?:boolean}) {
  const label=discover?'返回共性挖掘':'返回改进建议'
  const {data,error}=useResource<{trace:Trace;job:Job;name:string;step:number}>((discover?'/discovery-tasks/':'/improvement-tasks/')+id+'/traces/'+traceId)
  const back=discover?'#/issues/'+id+'?'+params:'#'+improvementPath(id,params)
  if(!data)return <div className="empty">{error?<><p role="alert">{error}</p><a href={back}>{label}</a></>:'正在读取分析证据…'}</div>
  return <TraceDiagnosisDetail trace={data.trace} job={data.job} readOnly evidenceOnly initialSelection={{step:data.step,quote:''}}
    header={()=><><div className="ws-breadcrumb"><a href="#/tasks">分析任务</a> / <a title={data.name} href={back}>{displayTaskName(data.name,true)}</a> / 诊断证据</div>
      <TraceDiagnosisHeading trace={data.trace} status="completed" context={<span>证据快照 · 步骤 #{data.step} · 只读</span>}
        actions={<a className="secondary" href={back}><ArrowLeft size={14}/>{label}</a>}/></>}/>
}
