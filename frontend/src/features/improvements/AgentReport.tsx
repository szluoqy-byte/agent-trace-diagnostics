import {useLayoutEffect,useRef} from 'react'
import {ArrowUpRight} from 'lucide-react'
import {discoveryLink,trackIssue} from '../discovery/navigation'
import {active, openRawEvidence, evidencePath, evidenceSets, fullScope, problemPath, sources, statusLabels, type Improvement, type ProblemGroup} from './improvements'

const priorities = {high:'高优先级', medium:'中优先级', low:'低优先级'}

export default function AgentReport({report, selected, expanded, onSelect}: {
  report:Improvement; selected:string|null; expanded:string|null; onSelect:(key:string)=>void
}) {
  const agents = report.snapshot.agents
  const group = agents.find(item => item.key === selected) ?? agents[0]
  const returning=useRef<HTMLDetailsElement>(null)
  const target=useRef<HTMLElement>(null)
  useLayoutEffect(()=>{
    if(returning.current)returning.current.open=true
    target.current?.scrollIntoView?.({block:'start'})
  },[expanded,selected,report.status])
  if (!group) return null
  const denominator=group.discovery_count??group.count
  const result = report.results[group.key]
  const byId = new Map(group.samples.map(sample => [sample.id,sample]))
  const raw=new Set(group.samples.filter(s=>s.source==='raw').map(s=>s.trace_id)).size
  const allCases = fullScope(report.snapshot.version)
  const issues = result?.groups ?? []
  const unassigned = result?.unassigned_ids?.length ?? 0
  const failed = result?.failed_ids?.length ?? 0
  const suggestions = result?.suggestions ?? []
  const {representatives, cited} = evidenceSets(result)
  const items = issues.length
    ? issues.map(issue=>({issue,priority:issue.priority,item:suggestions.find(item=>item.group_id===issue.id)}))
    : suggestions.map(item=>({issue:undefined,priority:item.priority,item}))
  function missingAdvice(issue:ProblemGroup) {
    if(result.failed_group_ids?.includes(issue.id))return '本组建议生成或校验失败，可重试未完成分组。'
    if(result.insufficient_group_ids?.includes(issue.id))return '代表证据不足以支持具体改动，未生成建议。'
    if(!issue.representative_ids.length)return '未纳入本轮建议生成范围。'
    return '本组暂无通过验证的建议。'
  }

  return <div className="improvement-results">
    {agents.length > 1 ? <nav className="ws-surface ws-content-scroll improvement-groups" aria-label="按 Agent 查看建议">
      {agents.map(entry => {
        const item = report.results[entry.key]
        const status = item?.status === 'completed' ? (item.suggestions?.length ?? 0) + ' 条建议'
          : item?.retrying && active(report.status) ? '重试中' : item ? statusLabels[item.status] : active(report.status) ? '等待生成' : '未生成'
        return <button key={entry.key} type="button" aria-pressed={entry.key === group.key} onClick={() => onSelect(entry.key)}>
          <strong>{entry.agent.name} · {entry.agent_version||'未标注'}</strong><span>纳入 {entry.count} 条 · {status}</span>
        </button>
      })}
    </nav> : null}
    <section className="ws-surface ws-content-scroll improvement-agent" key={report.id + group.key}>
      <header><h3 title={group.agent.agent_id}>{group.agent.name} · {group.agent_version||'未标注'}</h3>
        <p>{raw?'原始轨迹 '+raw+' 条 · ':null}{group.human!=null?`人工结论 ${group.human} 条 · AI 结论 ${(raw?group.samples.filter(s=>s.source!=='raw').length:group.count)-group.human} 条`:`纳入 ${group.count} 条`}
          {issues.length?` · ${issues.length} 个问题`:null}
          {!allCases?` · 抽样 ${group.samples.length} 条`:representatives.size?` · 代表证据 ${representatives.size} 条`:null}
          {result?.suggestions ? ` · 建议引用 ${cited.size} 条` : ''}
          {unassigned ? <> · <a href={problemPath(report.id,group.key,'unassigned')}>证据不足未归组 {unassigned} 条</a></> : null}
          {failed ? <> · <a href={problemPath(report.id,group.key,'failed')}>分组失败 {failed} 条</a></> : null}</p></header>
      {!result ? <p className="muted">{active(report.status) ? '等待生成建议…' : '该 Agent 的建议尚未生成。'}</p> : null}
      {result?.error ? <p className="error-inline" role="alert">{result.error}</p> : null}
      {result?.status === 'partial' && !result.error ? <p className="improvement-warning">{result.discarded
        ?`已保留有效建议，另有 ${result.discarded} 条未通过格式或引用校验，可重试生成。`
        :'部分分析未完成，已保留有效结果，可重试未完成分组。'}</p> : null}
      {result?.status === 'completed' && !items.length ? <p className="muted">当前证据不足以提出具体改进。</p> : null}
      {items.map(({issue,item,priority},index) => {
        const key=issue?.id ?? String(index)
        const count=issue?.member_ids.length ?? 0
        const origin=report.has_discovery&&report.snapshot.discovery_id
        return <article className="improvement-item" key={key} ref={expanded===key?target:undefined}>
          <div className="improvement-item-heading"><span className={`improvement-priority ${priority}`}>{priorities[priority]}</span>
            <h4>{issue?.label ?? item?.problem}</h4>
            {origin&&issue?.issue_key?<><a href={discoveryLink(origin,issue.issue_key)}>{count===1?'查看单例':'查看共性问题'}</a>
              <a href={trackIssue(origin,issue.issue_key,group.tracking_agent,group.agent_version)}>跟踪这组问题</a></>:null}
            {issue?<a className="imp-associated" href={problemPath(report.id,group.key,issue.id)}
              title={`占该 Agent ${group.discovery_count?'原共性挖掘任务':'本次'}纳入的 ${denominator} 条轨迹的比例，点击查看关联轨迹`}>
              关联 {count} 条（{Math.round(count*1000/denominator)/10}%）<ArrowUpRight size={15}/>
            </a>:null}
          </div>
          {item?<><dl>
            {issue && item.problem !== issue.label?<><dt>问题表现</dt><dd>{item.problem}</dd></>:null}
            <dt>建议改动</dt><dd>{item.change}</dd><dt>回归验证</dt><dd>{item.verification}</dd>
          </dl>
          <details ref={expanded===key?returning:undefined}><summary>查看证据 · 引用 {item.trace_count} 条轨迹</summary><ul>{item.evidence_ids.map(id => {
            const sample = byId.get(id)
            const href = sample && evidencePath(report, sample, new URLSearchParams({agent:group.key,suggestion:key}))
            return sample ? <li key={id}>
              {href ? <a href={href} onClick={event=>openRawEvidence(event,sample)}>{sample.title} · 步骤 #{sample.step}<ArrowUpRight size={13}/></a>
                : <span>{sample.title} · 步骤 #{sample.step}（原诊断已清理）</span>}
              {sample.source ? <span className="improvement-source">{sample.supplement_check?'原文补充':sources[sample.source]}</span> : null}
              {sample.turn_context?.map(turn=><p key={turn.step}>用户角色消息 #{turn.step} · {turn.text}</p>)}
              {sample.task_description ? <p>任务说明 · {sample.task_description}</p> : null}
              {sample.outcome_deviation ? <p>{sample.source==='raw'?'业务分析':'事后验收偏差'} · {sample.outcome_deviation}</p> : null}
              <p>{sample.source==='raw'?'执行行为':'诊断结论'} · {sample.summary}</p>
              {sample.diagnosis_path?<p>诊断事件链 · {sample.diagnosis_path}</p>:null}
              {sample.support_quote?<blockquote>佐证步骤 #{sample.support_step} · {sample.support_quote}</blockquote>:null}
              <blockquote>步骤 #{sample.step} {sample.quote_kind === 'step_excerpt' ? '原文节选' : '原文'} · {sample.quote}</blockquote>
            </li> : null
          })}</ul></details></>:issue?<p className="muted imp-no-suggestion">{missingAdvice(issue)}</p>:null}
        </article>
      })}
    </section>
  </div>
}
