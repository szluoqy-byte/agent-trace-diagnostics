import {useState} from 'react'
import {ArrowUpRight} from 'lucide-react'
import {businessOutcomes} from '../traces/libraryState'
import {evidencePath,openRawEvidence,improvementPath,sources,type AgentGroup,type Improvement,type ProblemGroup,type Sample} from '../improvements/improvements'
import {adviceLink,adviceTitle,trackIssue} from './navigation'
import IssueExplorer,{priority} from './IssueExplorer'
import IssueEmpty from './IssueEmpty'

type Issue=ProblemGroup & {issue_key:string;agent:AgentGroup;cases:Sample[]}

export function published(report:Improvement):Issue[]{
  const reasons=new Map(report.snapshot.records?.map(r=>[r.trace_id,r.review_reasons]))
  return report.snapshot.agents.flatMap(agent=>{
    const samples=new Map(agent.samples.map(s=>[s.id,{...s,review_reasons:s.source==='raw'?undefined:reasons.get(s.trace_id)}]))
    return (report.results[agent.key]?.groups??[]).flatMap(group=>group.issue_key?
      [{...group,issue_key:group.issue_key,agent,cases:group.member_ids.flatMap(ref=>samples.get(ref)??[])}]:[])
  })
}

function CallComparison({issue,report}:{issue:Issue;report:Improvement}){
  if(!issue.call_evidence?.length)return null
  const samples=new Map(issue.cases.map(s=>[s.id,s]))
  return <section className="discovery-call-evidence" aria-label="调用对照">
    <h4>调用对照</h4>
    {issue.call_evidence.map(({op,label,members,version},i)=><details key={i}>
      <summary>{op} · {label}<span>本问题内 {members.length} 条轨迹有对应调用</span></summary>
      <p>挖掘时同版本有 {version.exposed} 条轨迹包含这类调用，其中 {version.count} 条出现该记录，共 {version.calls} 次。
        业务失败 {version.failed} 条，成功 {version.succeeded} 条，未判定 {version.unknown} 条。</p>
      <p>{version.recovered?version.recovered+' 条轨迹在每次命中后都能查到同参调用的正常返回。':
        '没有轨迹能确认每次命中后都有同参调用正常返回。'}
        {version.count>members.length?'其余 '+(version.count-members.length)+' 条命中轨迹只作对照，未作为本问题的调用证据。':
          '调用次数仅供对照，问题覆盖按轨迹去重。'}</p>
      <ul>{members.map(m=>{
        const sample=samples.get(m.ref)
        if(!sample)return null
        const raw={...sample,step:m.step,source:'raw' as const}
        return <li key={m.ref}><a href={evidencePath(report,raw,new URLSearchParams())??undefined}
          onClick={e=>openRawEvidence(e,raw)}>{sample.title} · 原始步骤 #{m.step}</a>
          <span>{m.calls} 次调用{m.recovered?' · '+m.recovered+' 次同参再调有返回':''}{m.concurrent?' · 存在并发':''}</span></li>
      })}</ul>
    </details>)}
  </section>
}

function Evidence({sample,report,issue,index}:{sample:Sample;report:Improvement;issue:Issue;index:number}){
  const position=new URLSearchParams({issue:issue.issue_key})
  const href=evidencePath(report,sample,position)
  const primary=sample.supplement_check?issue.agent.samples.find(s=>s.trace_id===sample.trace_id&&s.source!=='raw'):null
  const diagnosis=primary&&evidencePath(report,primary,position)
  return <article className="discovery-case">
    <header><span>{String(index+1).padStart(2,'0')}</span><h4 title={sample.title}>{sample.title}</h4>
      <span className="discovery-source">{sample.supplement_check?'原文补充':sample.source?sources[sample.source]:'诊断'}</span>
      {href?<a href={href} onClick={event=>openRawEvidence(event,sample)}>查看步骤 #{sample.step}<ArrowUpRight size={14}/></a>:<small>原诊断已删除</small>}
    </header>
    {sample.task_description&&sample.task_description!==sample.title?<p className="discovery-goal">{sample.task_description}</p>:null}
    <p className="discovery-diagnosis">{sample.outcome?<strong>{businessOutcomes[sample.outcome]} · </strong>:null}{sample.summary}</p>
    {primary?<p className="discovery-goal">同一轨迹的主诊断 · {primary.summary}{' '}
      {diagnosis?<a href={diagnosis}>查看诊断步骤 #{primary.step}</a>:null}</p>:null}
    {sample.review_reasons?.map(note=><p key={note.code} className="discovery-goal">建议复核原因 · {note.message}</p>)}
    {sample.supplement_check&&issue.cases.length>1?<p className="discovery-goal">补充依据 · {sample.supplement_check.reason}</p>:null}
    {sample.diagnosis_path?<p className="discovery-goal">诊断事件链 · {sample.diagnosis_path}</p>:null}
    <details>
      <summary>{sample.source==='raw'?'核对业务分析与步骤原文':'核对业务偏差与步骤原文'}</summary>
      {sample.outcome_deviation?<p>{sample.outcome_deviation}</p>:<p>未填写业务分析</p>}
      <blockquote>步骤 #{sample.step} · {sample.quote_kind==='step_excerpt'?'原文节选':'匹配原文'}<br/>{sample.quote}</blockquote>
      {sample.support_quote?<blockquote>佐证步骤 #{sample.support_step}<br/>{sample.support_quote}</blockquote>:null}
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
  const raw=issue.cases.filter(s=>s.source==='raw').length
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
      {issue.verification?<p><strong>已核验 {issue.verification.checked} 条{raw?'轨迹':'诊断'}</strong> · {issue.verification.trigger} → {issue.verification.behavior}
        <br/>共同干预点 · {issue.verification.intervention}</p>:issue.basis?<p><strong>{count>1?'归组依据':'历史匹配依据'}</strong> · {issue.basis}</p>:null}
      {count>1?<p>涉及 <strong>{count}</strong> 条轨迹，占{versionTotal?'当前版本已挖掘的':'该 Agent 本次纳入的'} {total} 条轨迹的 {Number((100*count/total).toFixed(1))}%。</p>:
        <p>仅 1 条轨迹支持，尚未发现相同问题的其他执行。</p>}
      {count===1&&issue.individual_check?<p><strong>单例核验依据</strong> · {issue.individual_check.reason}</p>:null}
      {raw?<p className="discovery-goal">行为由模型从原文中提取，请结合上下文核对。业务结果保持原判定。{issue.verification?.control_count?'已核对 '+issue.verification.control_count+' 条正常或恢复对照。':''}</p>:null}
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
    <div className="discovery-evidence-title"><h3>{raw?'执行证据':'诊断证据'}</h3>
      <span>{raw?'原始轨迹 '+raw+' 条 · ':''}人工结论 {human} 条 · AI 诊断 {count-human-raw} 条</span></div>
    <div className="discovery-evidence" tabIndex={0} role="region" aria-label={raw?'关联执行证据':'关联诊断证据'}>
      <CallComparison issue={issue} report={report}/>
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
  if(!filtered.length)return <section className="ws-surface">
    <IssueEmpty title={agent?'此 Agent 暂无已归组的问题':'本轮没有可展示的问题'}
      description="可在轨迹明细核对执行证据。导入新轨迹或补充诊断后，可以继续更新。">
      <button type="button" className="secondary" onClick={()=>update({tab:'traces',filter:'',page:'',problem:'',search:''})}>
        查看轨迹明细
      </button>
    </IssueEmpty>
  </section>
  const rows=filtered.map(i=>({...i,key:i.issue_key,count:i.cases.length,
    meta:agents.length>1&&!agent?i.agent.agent.name+' · '+(i.agent.agent_version||'未标注'):''}))
  return <IssueExplorer key={agent?.key} issues={rows} params={params} update={update}
    detail={issue=><IssueDetail key={issue.key} issue={issue} report={report}/>}/>
}
