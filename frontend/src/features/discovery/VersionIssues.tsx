import {useLayoutEffect,useRef} from 'react'
import {ChevronRight,RefreshCw} from 'lucide-react'
import {useResource,useWorkspace,type AnalysisTask} from '../../workspace'
import {openDiscovery,type Improvement} from '../improvements/improvements'
import {useVersionReport,VersionScope} from '../quality/VersionScope'
import type {TrackedIssue,TrackingReport} from '../quality/quality'
import {releaseLink} from '../traces/versions'
import {isAnalyzing,libraryLimit} from '../traces/libraryState'
import {IssueDetail,published} from './IssueBoard'
import DiscoveryStart from './DiscoveryStart'
import Ungrouped from './Ungrouped'
import {adviceTitle,discoveryLink} from './navigation'

const rank={high:0,medium:1,low:2}
const priority={high:'高优先级',medium:'中优先级',low:'低优先级'}

function Evidence({issue,report,total}:{issue:TrackedIssue;report:TrackingReport;total:number}){
  const {version,refresh}=useWorkspace()
  const id=issue.discovery_id
  const {data,error}=useResource<Improvement>(id&&!issue.needs_refresh?'/discovery-tasks/'+encodeURIComponent(id):null,version)
  const rows=report.current.rows.filter(r=>r.issues.some(i=>i.key===issue.key))
  if(issue.needs_refresh){
    return <section className="ws-surface discovery-detail" aria-label="问题详情">
      <header><h2>{issue.label}</h2>
        <p>当前版本有 {rows.length} 条相关诊断，成员与单次发现记录不一致。请更新归组后再为这些证据生成建议。</p>
        <a href={releaseLink('quality',report.agent,report.current.agent_version,issue.key)}>跟踪问题</a></header>
      <div className="discovery-evidence-title"><h3>当前有效证据</h3></div>
      <div className="discovery-evidence">{rows.map(row=><article className="discovery-case" key={row.id}>
        <header><h4>{row.title}</h4>{row.discovery_id?<a href={discoveryLink(row.discovery_id,issue.key)}>原发现记录</a>:null}</header>
        <p>{row.summary}</p></article>)}</div>
    </section>
  }
  if(error)return <div className="ws-surface empty"><p role="alert">{error}</p><button onClick={refresh} className="secondary">刷新</button></div>
  if(!data)return <p role="status">正在读取诊断证据…</p>
  const matching=published(data).find(group=>group.issue_key===issue.key)
  if(!matching||(matching.agent.agent_version??'')!==report.current.agent_version||
      matching.cases.length!==rows.length||!matching.cases.every(c=>rows.some(r=>c.trace_id===r.id&&c.job_id===r.job_id))){
    return <div className="ws-surface empty">证据已变化，请刷新当前版本。<button onClick={refresh} className="secondary">刷新</button></div>
  }
  return <IssueDetail report={data} issue={matching} versionTotal={total}/>
}

function Results({report,params,issues}:{report:TrackingReport;params:URLSearchParams;issues:TrackedIssue[]}){
  const {go}=useWorkspace()
  const {current,agent}=report
  const {stats,rows,agent_version}=current
  const assigned=rows.filter(r=>r.issues.length).length
  const common=issues.filter(i=>i.count>1),single=issues.filter(i=>i.count===1)
  const target=issues.find(i=>i.key===params.get('issue'))
  const singles=target?target.count===1:params.get('view')==='single'||!common.length
  const shown=singles?single:common
  const active=target||shown[0]
  const ref=useRef<HTMLButtonElement>(null)
  useLayoutEffect(()=>{ref.current?.scrollIntoView?.({block:'nearest'})},[active?.key])
  function show(single:boolean,issue?:string){
    const query=new URLSearchParams({agent,agent_version})
    if(single)query.set('view','single')
    if(issue)query.set('issue',issue)
    go('/issues?'+query,true)
  }
  const tracking=releaseLink('quality',agent,agent_version).slice(1)
  const ungrouped=stats.failed-assigned
  return <>
    <section className="ws-surface discovery-totals" aria-label="当前版本问题概览">
      <button onClick={()=>go(tracking)}><strong>{stats.total}</strong>条轨迹
        <small>{stats.succeeded+stats.failed} 条已判定 · {stats.unknown} 条未知</small></button>
      <button onClick={()=>go(tracking+'&business=failed')}><strong>{stats.failed}</strong>条业务失败
        <small>{assigned} 条已归组{ungrouped?' · '+ungrouped+' 条未归组':' · 查看诊断证据'}</small></button>
      <button onClick={()=>show(false)} disabled={!common.length}><strong>{common.length}</strong>个共性问题
        <small>{common.length?'涉及 '+common.reduce((n,i)=>n+i.count,0)+' 条失败轨迹':'尚无重复证据'}</small></button>
      <button onClick={()=>show(true)} disabled={!single.length}><strong>{single.length}</strong>个单例
        <small>各有一条有效诊断</small></button>
    </section>
    {params.has('issue')&&!target?<div className="release-origin" role="status">所选问题在当前版本没有有效证据，已显示其他问题。</div>:null}
    <div className="discovery-panels">
      <section className="ws-surface discovery-list" aria-label="当前版本问题">
        <div className="discovery-filter"><div className="ws-segments" role="group" aria-label="问题类型">
          <button className={!singles?'active':''} aria-pressed={!singles} onClick={()=>show(false)} disabled={!common.length}>共性问题 {common.length}</button>
          <button className={singles?'active':''} aria-pressed={singles} onClick={()=>show(true)} disabled={!single.length}>单例 {single.length}</button>
        </div></div>
        <div className="discovery-scroll">
          {shown.map(i=><button key={i.key} className="discovery-choice" type="button" ref={active===i?ref:undefined}
            aria-pressed={active===i} onClick={()=>show(singles,i.key)}>
            <span><strong>{i.label}</strong><small><i className={i.priority}/>{priority[i.priority]}
              {' · '}{i.needs_refresh?'需更新归组':i.advice?adviceTitle(i.advice):'尚无建议'}{i.followed?' · 已关注':''}</small></span>
            <b>{i.count} 条</b><ChevronRight size={16}/>
          </button>)}
        </div>
        <footer>{common.length?'按优先级和涉及轨迹数排序。':'尚无重复机制，可补充同一版本的失败诊断。'}</footer>
      </section>
      {active?<Evidence key={active.key} issue={active} report={report} total={assigned}/>:null}
    </div>
  </>
}

export default function VersionIssues({params,tasks}:{params:URLSearchParams;tasks:AnalysisTask[]}){
  const {refresh,busy,go}=useWorkspace()
  const {report,error}=useVersionReport(params)
  if(error)return <div className="empty"><p role="alert">{error}</p><button className="secondary" onClick={refresh}>重试</button>
    <a href="#/issues">重新选择版本</a></div>
  if(!report)return <p role="status">正在核对可用诊断…</p>
  const {current,agent}=report
  const ready=current.rows.filter(r=>r.eligible&&!isAnalyzing(r.diagnosis))
  const issues=report.issues.filter(i=>i.count>0).sort((a,b)=>rank[a.priority]-rank[b.priority]||b.count-a.count)
  const changed=ready.some(r=>!r.discovery_id)||issues.some(i=>i.needs_refresh)
  const history=tasks.filter(t=>t.agent_versions?.some(a=>a.key===agent&&a.agent_version===current.agent_version))
  return <div className="discovery-page">
    <div className="ws-heading">
      <div className="quality-title"><h1>共性问题</h1><button className="icon-button" aria-label="刷新共性问题"
        disabled={busy} onClick={refresh}><RefreshCw size={16}/></button></div>
      <div className="ws-actions">
        {history.length?<select aria-label="发现记录" value="" className="version-history" onChange={e=>go('/issues/'+e.target.value)}>
          <option disabled value="">发现记录（{history.length}）</option>
          {history.map(t=><option key={t.id} value={t.id}>{t.name}</option>)}
        </select>:null}
        {current.stats.total?<a href={releaseLink('quality',agent,current.agent_version)} className="secondary">质量跟踪</a>:null}
        {ready.length&&issues.length?(ready.length>libraryLimit?
          <a className="primary" href={releaseLink('library',agent,current.agent_version)}>选择诊断范围</a>:
          <button className={changed?'primary':'secondary'} disabled={busy} onClick={()=>openDiscovery({trace_ids:ready.map(r=>r.id)})}>
            {changed?'更新归组':'重新归组'}（{ready.length}）</button>):null}
      </div>
    </div>
    <VersionScope report={report}><Ungrouped report={report}/></VersionScope>
    {issues.length?<Results report={report} params={params} issues={issues}/>:<DiscoveryStart report={report}/>}
  </div>
}
