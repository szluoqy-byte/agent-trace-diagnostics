import {ArrowLeft, Copy, RotateCcw} from 'lucide-react'
import {dateLabel,post} from '../../api'
import DeleteRecord from '../../components/DeleteRecord'
import Tabs from '../../components/Tabs'
import type {Job,Trace} from '../../types'
import {Badge,useResource,useWorkspace} from '../../workspace'
import TraceDiagnosisDetail, {TraceDiagnosisHeading} from '../traces/TraceDiagnosisDetail'
import AgentReport from './AgentReport'
import ScopeTable from './ScopeTable'
import {active, exclusions, improvementPath, openImprovement, statusLabels, type Improvement} from './improvements'

const poll = (report:Improvement)=>active(report.status)?1800:0
const tabs=[{id:'results',label:'改进建议'},{id:'traces',label:'分析轨迹'},{id:'config',label:'数据与配置'}]

function Config({report}:{report:Improvement}) {
  const {config,snapshot}=report
  const usage=Object.values(report.results).reduce((sum,r)=>({
    requests:sum.requests+(r.usage?.requests??0),input:sum.input+(r.usage?.prompt_tokens??0),
    output:sum.output+(r.usage?.completion_tokens??0)
  }),{requests:0,input:0,output:0})
  const taskNames=new Map(snapshot.records?.flatMap(r=>r.task_id?[[r.task_id,r.task_name] as const]:[]))
  return <div className="ws-content-scroll"><section className="ws-surface ws-config">
    <h3>分析范围</h3><dl>
      <dt>优化目标</dt><dd>{snapshot.goal||'未指定'}</dd>
      <dt>来源</dt><dd>{!snapshot.records?'历史诊断任务':snapshot.source_task_id?'指定诊断任务':'轨迹库选择'}</dd>
      {taskNames.size?<><dt>来源任务</dt><dd>{[...taskNames.values()].join('、')}</dd></>:null}
      <dt>轨迹数量</dt><dd>已选 {snapshot.total} 条 · 业务失败 {snapshot.failed} 条 · 纳入 {snapshot.included} 条</dd>
      {snapshot.total>snapshot.included?<><dt>未纳入</dt><dd>{Object.entries(snapshot.exclusions).map(([k,v])=>(exclusions[k]??k)+' '+v+' 条').join(' · ')||'未保留明细'}</dd></>:null}
      <dt>证据范围</dt><dd>采用任务创建时的诊断与复核，后续更改不影响本次建议。</dd>
    </dl>
    <h3>模型与用量</h3><dl>
      <dt>分析模型</dt><dd>{report.model}</dd>
      <dt>提示词语言</dt><dd>{config.prompt_language==='zh'?'中文':config.prompt_language==='en'?'English':'未记录'}</dd>
      <dt>调用次数</dt><dd>{usage.requests} 次</dd>
      <dt>Token 用量</dt><dd>总计 {usage.input+usage.output} · 输入 {usage.input} · 输出 {usage.output}</dd>
      <dt>创建时间</dt><dd>{dateLabel(report.created_at)}</dd>
    </dl>
  </section></div>
}

export default function ImprovementDetail({id,params}:{id:string;params:URLSearchParams}) {
  const {version,go,action,busy}=useWorkspace()
  const path='/improvement-tasks/'+id
  const {data:report,error}=useResource<Improvement>(path,version,poll)
  if(!report)return <div className="empty">{error?<><p role="alert">{error}</p><a href="#/tasks">返回分析任务</a></>:'正在读取改进建议…'}</div>
  const tab=tabs.find(t=>t.id===params.get('tab'))?.id??'results'
  const scope=report.snapshot
  const groups=scope.agents
  const records=scope.records??groups.flatMap(g=>g.samples.map(s=>({...s,agent_name:g.agent.name})))
  const running=active(report.status)
  const retry=report.status==='partial'||report.status==='failed'
  const change=(key:string,value:string)=>{
    const q=new URLSearchParams(params)
    q.delete('suggestion')
    q.set(key,value)
    go(improvementPath(id,q),true)
  }
  return <>
    <div className="ws-breadcrumb"><a href="#/tasks">分析任务</a><span>/</span>改进建议</div>
    <div className="ws-heading">
      <div><div className="ws-heading-title"><h1>{report.name}</h1><Badge value={report.status}>{statusLabels[report.status]}</Badge></div>
        <p>纳入 {scope.included} / {scope.total} 条轨迹 · {groups.length} 个 Agent · {report.model}
          {running?' · 已处理 '+Object.values(report.results).filter(r=>!r.retrying).length+' / '+groups.length+' 组':''}</p>
      </div>
      <div className="ws-actions">
        {retry?<button className="primary" disabled={busy} onClick={()=>void action(()=>post(path+'/retry'),'已提交重试，保留已完成的 Agent 结果')}>
          <RotateCcw size={15}/>重试未完成分组</button>:null}
        {scope.records?<button type="button" className="secondary" onClick={()=>openImprovement({trace_ids:records.map(r=>r.trace_id)})}
          title="沿用所选轨迹，重新核对轨迹库当前诊断"><Copy size={15}/>用最新诊断新建</button>:null}
        <DeleteRecord id={id} name={report.name} kind="improvement" blocked={running?'生成中，完成后可删除。':undefined} onDeleted={()=>go('/tasks',true)}/>
      </div>
    </div>
    {error||report.error?<p className="error-inline" role="alert">{error||report.error}</p>:null}
    <Tabs id="improvements" label="改进建议任务内容" className="ws-tabs" items={tabs} active={tab} onChange={value=>change('tab',value)}/>
    <div className="ws-fit-route imp-detail" role="tabpanel" id={'improvements-panel-'+tab} aria-labelledby={'improvements-tab-'+tab}>
      {tab==='traces'?<>
        {!scope.records?<p className="muted">历史报告仅保留了抽样轨迹，以下为当时的样本。</p>:null}
        <ScopeTable rows={records} report={report} params={params}/>
      </>:tab==='config'?<Config report={report}/>:groups.length?
        <AgentReport report={report} selected={params.get('agent')} expanded={params.get('suggestion')} onSelect={value=>change('agent',value)}/>
        :<div className="empty">本次没有可用证据，请在数据与配置中查看范围。</div>}
    </div>
  </>
}

export function ImprovementEvidence({id,traceId,params}:{id:string;traceId:string;params:URLSearchParams}) {
  const {data,error}=useResource<{trace:Trace;job:Job;name:string;step:number}>('/improvement-tasks/'+id+'/traces/'+traceId)
  const back='#'+improvementPath(id,params)
  if(!data)return <div className="empty">{error?<><p role="alert">{error}</p><a href={back}>返回改进建议</a></>:'正在读取分析证据…'}</div>
  return <TraceDiagnosisDetail trace={data.trace} job={data.job} readOnly evidenceOnly initialSelection={{step:data.step,quote:''}}
    header={()=><><div className="ws-breadcrumb"><a href="#/tasks">分析任务</a> / <a href={back}>{data.name}</a> / 诊断证据</div>
      <TraceDiagnosisHeading trace={data.trace} status="completed" context="生成建议时的诊断与复核"
        actions={<a className="secondary" href={back}><ArrowLeft size={14}/>返回改进建议</a>}/></>}/>
}
