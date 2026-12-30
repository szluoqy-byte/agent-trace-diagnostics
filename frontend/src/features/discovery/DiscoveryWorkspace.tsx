import {coverageLabel} from './release'
import {useMemo,useState} from 'react'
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
import PublicationBar from './PublicationBar'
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
  const issues=useMemo(()=>published(report),[report])
  const firstAdvice=issues.length?report.advice?.[issues[0].issue_key]:undefined
  const sharedAdvice=firstAdvice?.status==='completed'&&issues.every(i=>report.advice?.[i.issue_key]?.id===firstAdvice.id&&!report.advice[i.issue_key].stale)
  const live=!report.publication||report.publication.state==='current'
  const singles=issues.filter(i=>i.cases.length===1).length
  const results=Object.values(report.results)
  const assigned=new Set(issues.flatMap(issue=>issue.cases.map(s=>s.trace_id))).size
  const empty=scope.records?.filter(r=>r.source==='raw'&&r.observations===0).length??0
  const ungrouped=scope.included-assigned-empty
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
      <TaskActions kind="discovery" task={report} blocked={running?'归组完成后可删除。':undefined}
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
      {scope.plan?.raw_count?<span>{coverageLabel(scope.plan)}</span>:null}
      <span className="discovery-grow"/>
      {draft?<button className="primary" disabled={busy} onClick={()=>setStarting(true)}><Play size={15}/>启动共性挖掘</button>:null}
      {retry?<button className="secondary" disabled={busy} onClick={()=>void action(()=>post('/discovery-tasks/'+id+'/retry'),'已提交重试，复用已完成的分析')}>
        <RotateCcw size={15}/>重试未完成分析</button>:null}
      {live&&status==='completed'&&issues.length>1?(sharedAdvice?
        <a href={'#/tasks/improvements/'+firstAdvice.id} className="secondary">查看全部建议</a>:
        <a href={adviceLink(id)} className="secondary">{singles===issues.length?'为全部单例生成建议':
          singles?'为全部问题生成建议（含单例）':'为全部问题生成建议'}</a>):null}
    </div>
    <PublicationBar report={report}/>
    {starting?<StartImprovement report={report} onClose={()=>setStarting(false)}/>:null}
    {report.error?<p className="error-inline" role="alert">{report.error}</p>:null}
    {results.some(r=>r.error)&&!running?<p role="alert" className="error-inline">{results.find(r=>r.error)?.error}</p>:null}
    <div className="discovery-tabs">
      <Tabs id="discovery" label="共性挖掘任务内容" className="ws-tabs" items={visible} active={tab}
        onChange={value=>update({tab:value,filter:'',page:'',search:'',problem:''})}/>
      {!draft&&!running?<div className="discovery-stats" role="group" aria-label="挖掘结果">
        {tab==='results'&&scope.agents.length>1?<select aria-label="按 Agent 筛选问题" value={params.get('agent')??''}
          onChange={e=>update({agent:e.target.value,view:'',issue:'',common:'',q:'',priority:''})}>
          <option value="">全部 Agent</option>
          {scope.agents.map(a=><option key={a.key} value={a.key}>{a.agent.name} · {a.agent_version||'未标注'}</option>)}
        </select>:null}
        {scope.agents.length>1?<span>任务总计</span>:null}
        <button disabled={!assigned} onClick={()=>traces('assigned')}>{assigned} 条已归组</button>
        {empty>0?<button onClick={()=>traces('empty')}>{empty} 条未发现问题</button>:null}
        {ungrouped>0?<button onClick={()=>traces('ungrouped')}>{ungrouped} 条未归组</button>:null}
        <button disabled={!excluded} onClick={()=>traces('excluded')}>{excluded} 条未纳入</button>
      </div>:null}
    </div>
    <div className="ws-fit-route discovery-panel" role="tabpanel" id={'discovery-panel-'+tab} aria-labelledby={'discovery-tab-'+tab}>
      {tab==='traces'?<ScopeTable key={params.get('filter')??''} rows={scope.records??[]} report={report} params={params}/>:
        tab==='config'?<Config report={report}/>:running?<div className="ws-surface empty" role="status">
          <h3>正在提取证据并核对共性问题</h3><p>{scope.plan?'本次判断 '+scope.plan.model_count+' 条轨迹，沿用 '+scope.plan.retained+' 条结果。':'正在分析执行证据。'}离开页面后任务会继续运行。</p>
        </div>:status==='cancelled'&&!issues.length?<div className="ws-surface empty">
          <h3>共性挖掘已终止</h3><p>本次结果未发布，版本已有的共性问题保持不变。</p>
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
  if(!data)return <p role="status">正在读取问题分组…</p>
  return <Report key={data.id} report={data} params={params} tasks={tasks.data??[]}/>
}
