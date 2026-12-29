import {useMemo} from 'react'
import {RefreshCw} from 'lucide-react'
import {useResource,useWorkspace,type AnalysisTask} from '../../workspace'
import type {Improvement} from '../improvements/improvements'
import {useVersionReport,VersionScope} from '../quality/VersionScope'
import type {TrackedIssue,TrackingReport} from '../quality/quality'
import {releaseLink} from '../traces/versions'
import ReleaseActions from './ReleaseActions'
import {IssueDetail,published} from './IssueBoard'
import IssueExplorer from './IssueExplorer'
import DiscoveryStart from './DiscoveryStart'
import {coverageLabel,useDiscoveryPreview} from './release'
import {adviceTitle,discoveryLink} from './navigation'

function Evidence({issue,report,total}:{issue:TrackedIssue;report:TrackingReport;total:number}){
  const {version,refresh}=useWorkspace()
  const id=issue.discovery_id
  const {data,error}=useResource<Improvement>(id&&!issue.needs_refresh?'/discovery-tasks/'+encodeURIComponent(id):null,version)
  const groups=useMemo(()=>data?published(data):[],[data])
  const rows=report.current.rows.filter(r=>r.issues.some(i=>i.key===issue.key))
  if(issue.needs_refresh){
    return <section key={issue.key} className="ws-surface discovery-detail" aria-label="问题详情">
      <header><div className="discovery-meta"><span className={issue.count>1?'discovery-common-tag':'discovery-single-tag'}>
        {issue.count>1?'共性问题':'单例'}</span>需更新归组</div><h2>{issue.label}</h2>
        <p>当前版本有 {rows.length} 条相关轨迹，已排除失效证据。更新共性问题后可为当前成员生成建议。</p>
        <a href={releaseLink('quality',report.agent,report.current.agent_version,issue.key)}>跟踪问题</a></header>
      <div className="discovery-evidence-title"><h3>当前有效证据</h3></div>
      <div className="discovery-evidence">{rows.map(row=><article className="discovery-case" key={row.id}>
        <header><h4>{row.title}</h4>{row.discovery_id?<a href={discoveryLink(row.discovery_id,issue.key)}>原挖掘记录</a>:null}</header>
        <p>{row.issues.find(i=>i.key===issue.key)?.detail||row.summary}</p></article>)}</div>
    </section>
  }
  if(error)return <div className="ws-surface empty"><p role="alert">{error}</p><button onClick={refresh} className="secondary">刷新</button></div>
  if(!data)return <p role="status">正在读取问题证据…</p>
  const matching=groups.find(group=>group.issue_key===issue.key)
  if(!matching||(matching.agent.agent_version??'')!==report.current.agent_version||
      matching.cases.length!==rows.length||!matching.cases.every(c=>rows.some(r=>c.trace_id===r.id&&(c.source==='raw'?r.discovery_id===id:c.job_id===r.job_id)))){
    return <div className="ws-surface empty">证据已变化，请刷新当前版本。<button onClick={refresh} className="secondary">刷新</button></div>
  }
  return <IssueDetail key={issue.key} report={data} issue={matching} versionTotal={total}/>
}

export default function VersionIssues({params,tasks}:{params:URLSearchParams;tasks:AnalysisTask[]}){
  const {refresh,busy,go}=useWorkspace()
  const {report,error}=useVersionReport(params)
  const scope=report&&report.agent!=='unknown'&&report.current.stats.total?
    {agent:report.agent,agent_version:report.current.agent_version}:undefined
  const {preview,error:previewError}=useDiscoveryPreview(scope)
  if(error)return <div className="empty"><p role="alert">{error}</p><button className="secondary" onClick={refresh}>重试</button>
    <a href="#/issues">重新选择版本</a></div>
  if(!report)return <p role="status">正在核对版本轨迹…</p>
  const {current,agent}=report
  const issues=report.issues.filter(i=>i.count>0).map(i=>({...i,
    meta:[i.needs_refresh?'需更新归组':i.advice?adviceTitle(i.advice):'',i.followed?'已关注':''].filter(Boolean).join(' · ')}))
  const analyzed=current.rows.filter(r=>r.discovery_id).length
  function update(changes:Record<string,string>){
    const query=new URLSearchParams(params)
    query.delete('signal')
    if(query.get('view')==='events')query.delete('view')
    query.set('agent',agent)
    query.set('agent_version',current.agent_version)
    for(const [key,val] of Object.entries(changes))if(val)query.set(key,val);else query.delete(key)
    go('/issues?'+query,true)
  }
  return <div className="discovery-page">
    <div className="ws-heading">
      <div className="quality-title"><h1>共性问题</h1><button className="icon-button" aria-label="刷新共性问题"
        disabled={busy} onClick={refresh}><RefreshCw size={16}/></button></div>
      <ReleaseActions key={agent+current.agent_version} report={report} tasks={tasks} preview={preview} error={previewError}/>
    </div>
    <VersionScope report={report}/>
    {preview?.plan?.raw_count!==undefined&&current.stats.total>0&&
      issues.length>0?
      <div className="release-origin discovery-coverage">
        <strong>{preview.plan.base_id?'已挖掘 '+analyzed+' / '+current.stats.total+' 条':'可直接挖掘 '+preview.included+' 条轨迹'}</strong>
        <span>{coverageLabel(preview.plan)}</span>
        <span>{preview.plan.affected?'启动后会结合调用记录和恢复情况核对问题。':'按不同轨迹计数，同一轨迹可以关联多个问题。'}</span>
      </div>:null}
    {params.has('issue')&&!issues.some(i=>i.key===params.get('issue'))?
      <div className="release-origin" role="status">所选问题在当前版本没有有效证据。</div>:null}
    {issues.length?<IssueExplorer key={agent+current.agent_version} issues={issues} params={params} update={update}
      detail={issue=><Evidence issue={issue} report={report} total={analyzed}/>}/>:
      scope&&!preview&&!previewError?<p role="status">正在核对挖掘记录…</p>:
      <DiscoveryStart report={report} preview={preview}/>}
  </div>
}
