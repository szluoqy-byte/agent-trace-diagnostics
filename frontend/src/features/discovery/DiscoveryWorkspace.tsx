import {useState} from 'react'
import {Play,Plus,RotateCcw} from 'lucide-react'
import {dateLabel,post} from '../../api'
import {Badge,useResource,useWorkspace,type AnalysisTask} from '../../workspace'
import Tabs from '../../components/Tabs'
import {taskKindNames} from '../tasks/taskNames'
import {TaskActions} from '../tasks/TaskControls'
import {active,type Improvement} from '../improvements/improvements'
import {Config,StartImprovement} from '../improvements/ImprovementDetail'
import ScopeTable from '../improvements/ScopeTable'
import {adviceLink} from './navigation'
import VersionIssues from './VersionIssues'
import {releaseLink} from '../traces/versions'
import IssueBoard,{published} from './IssueBoard'
import './discovery.css'

const tabs=[{id:'results',label:'问题与证据'},{id:'traces',label:'轨迹明细'},{id:'config',label:'数据与配置'}]
const poll=(r:Improvement)=>active(r.status)?1800:0

function Report({report,params,tasks}:{report:Improvement;params:URLSearchParams;tasks:AnalysisTask[]}){
  const {go,busy,action}=useWorkspace()
  const [starting,setStarting]=useState(false)
  const {id,snapshot:scope,status}=report
  const running=active(status),draft=status==='draft'
  const issues=published(report)
  const firstAdvice=issues.length?report.advice?.[issues[0].issue_key]:undefined
  const sharedAdvice=firstAdvice?.status==='completed'&&issues.every(i=>report.advice?.[i.issue_key]?.id===firstAdvice.id)
  const common=issues.filter(i=>i.cases.length>1)
  const results=Object.values(report.results)
  const assigned=issues.reduce((sum,issue)=>sum+issue.cases.length,0)
  const unassigned=results.reduce((n,item)=>n+(item.unassigned_ids?.length??0),0)
  const incomplete=scope.included-assigned-unassigned
  const excluded=scope.total-scope.included
  const visible=draft?tabs.slice(1):tabs
  const tab=visible.find(t=>t.id===params.get('tab'))?.id??visible[0].id
  const retry=status==='partial'||status==='failed'
  function update(changes:Record<string,string>){
    const query=new URLSearchParams(params)
    for(const [key,val] of Object.entries(changes))if(val)query.set(key,val);else query.delete(key)
    go('/issues/'+id+(query.size?'?'+query:''),true)
  }
  function traces(filter:string){
    update({tab:'traces',filter,page:'',problem:'',search:''})
  }
  return <div className="discovery-page">
    <div className="ws-heading">
      <div className="ws-heading-title"><h1>{taskKindNames.discovery}</h1>
        <a href={scope.agents.length===1&&scope.agents[0].tracking_agent?
          releaseLink('issues',scope.agents[0].tracking_agent,scope.agents[0].agent_version??''):'#/issues'}>查看版本总览</a></div>
      <TaskActions kind="discovery" id={id} name={report.name} blocked={running?'归组完成后可删除。':undefined}
        primary={<a href="#/issues/new" className="primary"><Plus size={16}/>新建共性挖掘任务</a>}
        exportUrl={draft?undefined:'/api/discovery-tasks/'+id}/>
    </div>
    <div className="ws-surface discovery-context">
      <label>任务名称<select aria-label="共性挖掘任务" value={id} title={report.name} onChange={e=>go('/issues/'+e.target.value)}>
        {!tasks.some(t=>t.id===id)?<option value={id}>{report.name}</option>:null}
        {tasks.map(t=><option key={t.id} value={t.id}>{t.name} · {dateLabel(t.created_at)}</option>)}
      </select></label>
      <Badge value={status}/>
      <span>{scope.agents.length===1?scope.agents[0].agent.name+' · '+(scope.agents[0].agent_version||'未标注'):scope.agents.length+' 个 Agent'} · 纳入 {scope.included} / {scope.total} 条轨迹</span>
      {scope.source_task_id&&report.available_jobs.length?<a href={'#/tasks/'+scope.source_task_id}>查看来源任务</a>:null}
      <span className="discovery-grow"/>
      {draft?<button className="primary" disabled={busy} onClick={()=>setStarting(true)}><Play size={15}/>启动共性挖掘</button>:null}
      {retry?<button className="secondary" disabled={busy} onClick={()=>void action(()=>post('/discovery-tasks/'+id+'/retry'),'已提交重试，保留已归组的证据')}>
        <RotateCcw size={15}/>重试未完成归组</button>:null}
      {status==='completed'&&issues.length>1?(sharedAdvice?
        <a href={'#/tasks/improvements/'+firstAdvice.id} className="secondary">查看全部建议</a>:
        <a href={adviceLink(id)} className="secondary">为全部问题生成建议</a>):null}
    </div>
    {!draft&&!running?<section className="ws-surface discovery-totals" aria-label="挖掘结果">
      <button disabled={!common.length} onClick={()=>update({tab:'',view:'',issue:'',agent:''})}><strong>{common.length}</strong>个共性问题
        <small>{common.length?'覆盖 '+common.reduce((n,i)=>n+i.cases.length,0)+' 条失败轨迹':'暂未发现重复机制'}</small></button>
      <button onClick={()=>update({tab:'',view:'single',issue:'',agent:''})} disabled={!issues.length||issues.length===common.length}>
        <strong>{issues.length-common.length}</strong>个单例<small>尚无重复证据</small></button>
      <button disabled={!assigned} onClick={()=>traces('assigned')}><strong>{assigned}</strong>条已归组
        <small>查看问题与轨迹的对应关系</small></button>
      {unassigned||incomplete?<button onClick={()=>traces('ungrouped')}><strong>{unassigned+incomplete}</strong>条未归组
        <small>证据不足 {unassigned} 条{incomplete>0?' · 归组失败 '+incomplete+' 条':'，查看诊断原文'}</small></button>:null}
      <button onClick={()=>traces('excluded')} disabled={!excluded}><strong>{excluded}</strong>条未纳入<small>{excluded?'查看排除原因':'所选轨迹均有有效归因'}</small></button>
    </section>:null}
    {starting?<StartImprovement report={report} onClose={()=>setStarting(false)}/>:null}
    {report.error?<p className="error-inline" role="alert">{report.error}</p>:null}
    {results.some(r=>r.error)&&!running?<p role="alert" className="error-inline">{results.find(r=>r.error)?.error}</p>:null}
    <Tabs id="discovery" label="共性挖掘任务内容" className="ws-tabs" items={visible} active={tab}
      onChange={value=>update({tab:value,filter:'',page:'',search:'',problem:''})}/>
    <div className="ws-fit-route discovery-panel" role="tabpanel" id={'discovery-panel-'+tab} aria-labelledby={'discovery-tab-'+tab}>
      {tab==='traces'?<ScopeTable key={params.get('filter')??''} rows={scope.records??[]} report={report} params={params}/>:
        tab==='config'?<Config report={report}/>:running?<div className="ws-surface empty" role="status">
          <h3>正在按失败机制归组</h3><p>已处理 {results.filter(r=>!r.retrying).length} / {scope.agents.length} 个 Agent。离开页面后任务会继续运行。</p>
        </div>:<IssueBoard report={report} issues={issues} params={params} update={update}/>}
    </div>
  </div>
}

export default function DiscoveryWorkspace({id,params}:{id?:string;params:URLSearchParams}){
  const {version,refresh}=useWorkspace()
  const tasks=useResource<AnalysisTask[]>('/tasks?kind=discovery',version)
  const current=id
  const {data,error}=useResource<Improvement>(current?'/discovery-tasks/'+encodeURIComponent(current):null,version,poll)
  if(error||tasks.error)return <div className="empty"><p role="alert">{error||tasks.error}</p>
    <button className="secondary" onClick={refresh}>重试</button> <a href="#/issues">返回共性问题</a></div>
  if(!current)return <VersionIssues params={params} tasks={tasks.data??[]}/>
  if(!data)return <p role="status">正在读取诊断分组…</p>
  return <Report key={data.id} report={data} params={params} tasks={tasks.data??[]}/>
}
