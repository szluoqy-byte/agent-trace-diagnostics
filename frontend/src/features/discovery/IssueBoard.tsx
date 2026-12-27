import {useLayoutEffect,useRef,useState} from 'react'
import {ArrowUpRight,ChevronRight} from 'lucide-react'
import {evidencePath,improvementPath,sources,type AgentGroup,type Improvement,type ProblemGroup,type Sample} from '../improvements/improvements'
import {adviceLink,adviceTitle,trackIssue} from './navigation'

const priority={high:'高优先级',medium:'中优先级',low:'低优先级'}
const rank={high:0,medium:1,low:2}

type Issue=ProblemGroup & {issue_key:string;agent:AgentGroup;cases:Sample[]}

export function published(report:Improvement):Issue[]{
  const reasons=new Map(report.snapshot.records?.map(r=>[r.trace_id,r.review_reasons]))
  return report.snapshot.agents.flatMap(agent=>{
    const samples=new Map(agent.samples.map(s=>[s.id,{...s,review_reasons:reasons.get(s.trace_id)}]))
    return (report.results[agent.key]?.groups??[]).flatMap(group=>group.issue_key?
      [{...group,issue_key:group.issue_key,agent,cases:group.member_ids.flatMap(ref=>samples.get(ref)??[])}]:[])
  }).sort((a,b)=>rank[a.priority]-rank[b.priority]||b.cases.length-a.cases.length)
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
    <details open={issue.cases.length===1}>
      <summary>核对业务偏差与步骤原文</summary>
      {sample.outcome_deviation?<p>{sample.outcome_deviation}</p>:<p>未填写业务偏差</p>}
      <blockquote>步骤 #{sample.step} · {sample.quote_kind==='step_excerpt'?'原文节选':'匹配原文'}<br/>{sample.quote}</blockquote>
    </details>
  </article>
}

export function IssueDetail({issue,report,versionTotal}:{issue:Issue;report:Improvement;versionTotal?:number}){
  const advice=report.advice?.[issue.issue_key]
  const group=issue.agent
  const ready=report.results[group.key]?.status==='completed'&&['completed','partial'].includes(report.status)
  const count=issue.cases.length
  const total=versionTotal||group.count
  const human=issue.cases.filter(s=>s.source==='confirmed'||s.source==='modified').length
  const unsettled=issue.cases.filter(s=>s.source==='ai_unsettled').length
  const [limit,setLimit]=useState(12)
  return <section className="ws-surface discovery-detail" aria-label="问题详情">
    <header>
      <div className="discovery-meta">
        <span className={'improvement-priority '+issue.priority}>{priority[issue.priority]}</span>
        <span>{count>1?'共性问题':'单例'}</span><span>{group.agent.name} · {group.agent_version||'未标注'}</span>
      </div>
      <h2>{issue.label}</h2>
      {issue.basis?<p><strong>{count>1?'归组依据':'历史匹配依据'}</strong> · {issue.basis}</p>:null}
      <p>涉及 <strong>{count}</strong> 条业务失败，占{versionTotal?'当前版本已归组的':'该 Agent 本次纳入的'} {total} 条诊断的 {Number((100*count/total).toFixed(1))}%。
        {count===1?'只有一条证据，尚不能判断是否普遍。':null}</p>
      {advice?.status==='completed'&&advice.suggested===false?
        <p className="improvement-warning">本组尚无具体建议。可查看改进建议任务中的原因，或先跟踪后续表现。</p>:null}
      {ready?<div className="ws-actions">
        {advice?<a className="primary" href={'#'+improvementPath(advice.id,new URLSearchParams({agent:group.key,suggestion:issue.id}))}>
          {adviceTitle(advice)}</a>:
          <a className="primary" href={adviceLink(report.id,issue.issue_key)}>生成改进建议</a>}
        <a className="secondary" href={trackIssue(report.id,issue.issue_key,group.tracking_agent,group.agent_version)}>跟踪问题</a>
        {advice?<a href={adviceLink(report.id,issue.issue_key)}>新建建议</a>:null}
        {versionTotal?<a href={'#/issues/'+report.id+'?'+new URLSearchParams({issue:issue.issue_key})}>查看挖掘记录</a>:null}
      </div>:<p className="improvement-warning">此 Agent 的归组尚未完成，重试完成后可生成建议并跟踪问题。</p>}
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

export function IssueTypeFilter({common,single,singles,onChange}:{
  common:number;single:number;singles:boolean;onChange:(singles:boolean)=>void
}){
  if(!common||!single)return <strong>{common?'共性问题 '+common:single?'单例 '+single:'暂无问题'}</strong>
  return <div className="ws-segments" role="group" aria-label="问题类型">
    <button className={!singles?'active':''} aria-pressed={!singles} onClick={()=>onChange(false)}>共性问题 {common}</button>
    <button className={singles?'active':''} aria-pressed={singles} onClick={()=>onChange(true)}>单例 {single}</button>
  </div>
}

export default function IssueBoard({report,issues,params,update}:{
  report:Improvement;issues:Issue[];params:URLSearchParams;update:(changes:Record<string,string>)=>void
}){
  const target=issues.find(i=>i.issue_key===params.get('issue'))
  const agents=report.snapshot.agents
  const agent=agents.find(a=>a.key===params.get('agent'))
  const filtered=agent?issues.filter(i=>i.agent===agent):issues
  const common=filtered.filter(i=>i.cases.length>1),single=filtered.filter(i=>i.cases.length===1)
  const singles=!common.length||single.length>0&&(target?target.cases.length===1:params.get('view')==='single')
  const shown=singles?single:common
  const active=shown.find(i=>i===target)??shown[0]
  const selected=useRef<HTMLButtonElement>(null)
  useLayoutEffect(()=>{selected.current?.scrollIntoView?.({block:'nearest'})},[active?.issue_key])
  if(!issues.length)return <section className="ws-surface empty">
    <h3>本轮没有可展示的问题</h3><p>查看未纳入、证据不足或归组失败的轨迹，补齐诊断证据后再分析。</p>
    <button className="secondary" onClick={()=>update({tab:'traces'})}>查看轨迹明细</button></section>
  return <div className="discovery-panels">
    <section className="ws-surface discovery-list" aria-label="问题列表">
      <div className="discovery-filter">
        <IssueTypeFilter common={common.length} single={single.length} singles={singles}
          onChange={showSingle=>update({view:showSingle?'single':'',issue:''})}/>
        {agents.length>1?<select aria-label="按 Agent 筛选问题" value={agent?.key??''}
          onChange={e=>update({agent:e.target.value,view:'',issue:''})}>
          <option value="">全部 Agent</option>
          {agents.map(a=><option key={a.key} value={a.key}>{a.agent.name} · {a.agent_version||'未标注'}</option>)}
        </select>:null}
      </div>
      <div className="discovery-scroll">
        {shown.map(issue=><button type="button" key={issue.issue_key} ref={issue===active?selected:undefined}
          className="discovery-choice" aria-pressed={active===issue} onClick={()=>update({issue:issue.issue_key})}>
          <span><strong>{issue.label}</strong>
            <small><i className={issue.priority}/>{priority[issue.priority]} · {issue.agent.agent.name} · {issue.agent.agent_version||'未标注'}</small>
          </span>
          <b>{issue.cases.length} 条</b><ChevronRight size={16}/>
        </button>)}
        {!shown.length?<div className="empty">此 Agent 没有已归组的诊断。</div>:null}
      </div>
      <footer>{!common.length&&single.length?'暂无重复机制。可补充同一 Agent 的失败诊断再归组。':
        singles?'每个单例只关联一条诊断。':'至少两条诊断指向同一失败机制。'}</footer>
    </section>
    {active?<IssueDetail key={active.issue_key} issue={active} report={report}/>:<div className="ws-surface empty">
      <button className="text-button" onClick={()=>update({tab:'traces'})}>查看未归组轨迹</button></div>}
  </div>
}
