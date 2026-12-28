import {useState} from 'react'
import {ArrowUpRight} from 'lucide-react'
import {evidencePath,improvementPath,sources,type AgentGroup,type Improvement,type ProblemGroup,type Sample} from '../improvements/improvements'
import {adviceLink,adviceTitle,trackIssue} from './navigation'
import IssueExplorer,{priority} from './IssueExplorer'

type Issue=ProblemGroup & {issue_key:string;agent:AgentGroup;cases:Sample[]}

export function published(report:Improvement):Issue[]{
  const reasons=new Map(report.snapshot.records?.map(r=>[r.trace_id,r.review_reasons]))
  return report.snapshot.agents.flatMap(agent=>{
    const samples=new Map(agent.samples.map(s=>[s.id,{...s,review_reasons:reasons.get(s.trace_id)}]))
    return (report.results[agent.key]?.groups??[]).flatMap(group=>group.issue_key?
      [{...group,issue_key:group.issue_key,agent,cases:group.member_ids.flatMap(ref=>samples.get(ref)??[])}]:[])
  })
}

function Evidence({sample,report,issue,index}:{sample:Sample;report:Improvement;issue:Issue;index:number}){
  const href=evidencePath(report,sample,new URLSearchParams({issue:issue.issue_key}))
  return <article className="discovery-case">
    <header><span>{String(index+1).padStart(2,'0')}</span><h4 title={sample.title}>{sample.title}</h4>
      <span className="discovery-source">{sample.source?sources[sample.source]:'诊断'}</span>
      {href?<a href={href}>查看步骤 #{sample.step}<ArrowUpRight size={14}/></a>:<small>原诊断已删除</small>}
    </header>
    {sample.task_description&&sample.task_description!==sample.title?<p className="discovery-goal">{sample.task_description}</p>:null}
    <p className="discovery-diagnosis">{sample.summary}</p>
    {sample.review_reasons?.map(note=><p key={note.code} className="discovery-goal">待复核原因 · {note.message}</p>)}
    {sample.diagnosis_path?<p className="discovery-goal">诊断事件链 · {sample.diagnosis_path}</p>:null}
    <details>
      <summary>核对业务偏差与步骤原文</summary>
      {sample.outcome_deviation?<p>{sample.outcome_deviation}</p>:<p>未填写业务偏差</p>}
      <blockquote>步骤 #{sample.step} · {sample.quote_kind==='step_excerpt'?'原文节选':'匹配原文'}<br/>{sample.quote}</blockquote>
    </details>
  </article>
}

export function IssueDetail({issue,report,versionTotal}:{issue:Issue;report:Improvement;versionTotal?:number}){
  const advice=report.advice?.[issue.issue_key]
  const group=issue.agent
  const live=!report.publication||report.publication.state==='current'
  const ready=live&&report.results[group.key]?.status==='completed'&&['completed','partial'].includes(report.status)
  const count=issue.cases.length
  const total=versionTotal||group.count
  const human=issue.cases.filter(s=>s.source==='confirmed'||s.source==='modified').length
  const unsettled=issue.cases.filter(s=>s.source==='ai_unsettled').length
  const [limit,setLimit]=useState(12)
  const actionStyle=count>1?'primary':'secondary'
  return <section className="ws-surface discovery-detail" aria-label="问题详情">
    <header>
      <div className="discovery-meta">
        <span className={count>1?'discovery-common-tag':'discovery-single-tag'}>{count>1?'共性问题':'单例'}</span>
        <span className={'improvement-priority '+issue.priority}>{priority[issue.priority]}</span><span>{group.agent.name} · {group.agent_version||'未标注'}</span>
      </div>
      <h2>{issue.label}</h2>
      {issue.basis?<p><strong>{count>1?'归组依据':'历史匹配依据'}</strong> · {issue.basis}</p>:null}
      {count>1?<p>涉及 <strong>{count}</strong> 条失败轨迹，占{versionTotal?'当前版本已归组的':'该 Agent 本次纳入的'} {total} 条诊断的 {Number((100*count/total).toFixed(1))}%。</p>:
        <p>只有一条证据，尚未发现相同原因的其他失败轨迹。</p>}
      {advice?.status==='completed'&&advice.suggested===false?
        <p className="improvement-warning">本组尚无具体建议。可查看改进建议任务中的原因，或先跟踪后续表现。</p>:null}
      {ready?<div className="ws-actions">
        {advice?.stale?<><a className={actionStyle} href={adviceLink(report.id,issue.issue_key)}>更新改进建议</a>
          <a href={'#'+improvementPath(advice.id,new URLSearchParams({issue:issue.issue_key}))}>查看原建议</a>
          <span>成员或证据已变化</span></>:advice?<a className={actionStyle} href={'#'+improvementPath(advice.id,new URLSearchParams({issue:issue.issue_key}))}>
          {adviceTitle(advice)}</a>:
          <a className={actionStyle} href={adviceLink(report.id,issue.issue_key)}>生成改进建议</a>}
        <a className="secondary" href={trackIssue(report.id,issue.issue_key,group.tracking_agent,group.agent_version)}>跟踪问题</a>
        {advice&&!advice.stale?<a href={adviceLink(report.id,issue.issue_key)}>新建建议</a>:null}
        {versionTotal?<a href={'#/issues/'+report.id+'?'+new URLSearchParams({issue:issue.issue_key})}>查看挖掘记录</a>:null}
      </div>:!live?<p className="muted">此记录未生效。请从当前版本清单生成建议或跟踪问题。</p>:
        <p className="improvement-warning">此 Agent 的归组尚未完成，重试完成后可生成建议并跟踪问题。</p>}
    </header>
    <div className="discovery-evidence-title"><h3>诊断证据</h3>
      <span>人工结论 {human} 条 · AI 诊断 {count-human} 条</span></div>
    <div className="discovery-evidence" tabIndex={0} role="region" aria-label="关联诊断证据">
      {unsettled?<p className="improvement-warning">{unsettled} 条诊断存在分歧或归因疑点，交接前请核对原始步骤。</p>:null}
      {issue.cases.slice(0,limit).map((s,index)=><Evidence key={s.id} sample={s} index={index} report={report} issue={issue}/>)}
      {count>limit?<button className="text-button" onClick={()=>setLimit(limit+12)}>继续查看其余 {count-limit} 条</button>:null}
    </div>
  </section>
}

export default function IssueBoard({report,issues,params,update}:{
  report:Improvement;issues:Issue[];params:URLSearchParams;update:(changes:Record<string,string>)=>void
}){
  const agents=report.snapshot.agents
  const agent=agents.find(a=>a.key===params.get('agent'))
  const filtered=agent?issues.filter(i=>i.agent===agent):issues
  if(!filtered.length)return <section className="ws-surface empty">
    <h3>{agent?'此 Agent 没有已归组的诊断':'本轮没有可展示的问题'}</h3>
    <p>查看未纳入、证据不足或归组失败的轨迹，补齐诊断证据后再分析。</p>
    <button className="secondary" onClick={()=>update({tab:'traces'})}>查看轨迹明细</button></section>
  const rows=filtered.map(i=>({...i,key:i.issue_key,count:i.cases.length,
    meta:agents.length>1&&!agent?i.agent.agent.name+' · '+(i.agent.agent_version||'未标注'):''}))
  return <IssueExplorer key={agent?.key} issues={rows} params={params} update={update}
    detail={issue=><IssueDetail key={issue.key} issue={issue} report={report}/>}/>
}
