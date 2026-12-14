import {useLayoutEffect,useRef} from 'react'
import {ArrowUpRight} from 'lucide-react'
import {active, evidencePath, sources, statusLabels, type Improvement} from './improvements'

const priorities = {high:'高优先级', medium:'中优先级', low:'低优先级'}

export default function AgentReport({report, selected, expanded, onSelect}: {
  report:Improvement; selected:string|null; expanded:string|null; onSelect:(key:string)=>void
}) {
  const groups = report.snapshot.agents
  const group = groups.find(item => item.key === selected) ?? groups[0]
  const returning=useRef<HTMLDetailsElement>(null)
  useLayoutEffect(()=>{
    if(returning.current){
      returning.current.open=true
      returning.current.scrollIntoView?.({block:'nearest'})
    }
  },[expanded,selected])
  if (!group) return null
  const result = report.results[group.key]
  const byId = new Map(group.samples.map(sample => [sample.id,sample]))
  const cited = new Set(result?.suggestions?.flatMap(item => item.evidence_ids))
  return <div className="improvement-results">
    {groups.length > 1 ? <nav className="ws-surface ws-content-scroll improvement-groups" aria-label="按 Agent 查看建议">
      {groups.map(entry => {
        const item = report.results[entry.key]
        const status = item?.status === 'completed' ? (item.suggestions?.length ?? 0) + ' 条建议'
          : item?.retrying && active(report.status) ? '重试中' : item ? statusLabels[item.status] : active(report.status) ? '等待生成' : '未生成'
        return <button key={entry.key} type="button" aria-pressed={entry.key === group.key} onClick={() => onSelect(entry.key)}>
          <strong>{entry.agent.name}</strong><span>纳入 {entry.count} 条 · {status}</span>
        </button>
      })}
    </nav> : null}
    <section className="ws-surface ws-content-scroll improvement-agent" key={report.id + group.key}>
      <header><h3 title={group.agent.agent_id}>{group.agent.name}</h3>
        <p>纳入 {group.count} 条{group.human != null ? `（人工 ${group.human} · AI ${group.count-group.human}）` : ''}
          {' · '}抽样 {group.samples.length} 条{result?.suggestions ? ` · 建议引用 ${cited.size} 条` : ''}</p></header>
      {!result ? <p className="muted">{active(report.status) ? '等待生成建议…' : '该 Agent 的建议尚未生成。'}</p> : null}
      {result?.error ? <p className="error-inline" role="alert">{result.error}</p> : null}
      {result?.status === 'partial' ? <p className="improvement-warning">已保留有效建议，另有 {result.discarded} 条未通过格式或引用校验，可重试生成。</p> : null}
      {result?.status === 'completed' && !result.suggestions?.length ? <p className="muted">当前证据不足以提出具体改进。</p> : null}
      {result?.suggestions?.map((item,index) => <article className="improvement-item" key={index}>
        <div className="improvement-item-heading"><span className={`improvement-priority ${item.priority}`}>{priorities[item.priority]}</span>
          <h4>{item.problem}</h4></div>
        <dl><dt>建议改动</dt><dd>{item.change}</dd><dt>回归验证</dt><dd>{item.verification}</dd></dl>
        <details ref={expanded===String(index)?returning:undefined}><summary>查看证据 · 引用 {item.trace_count} 条轨迹</summary><ul>{item.evidence_ids.map(id => {
          const sample = byId.get(id)
          const href = sample && evidencePath(report, sample, new URLSearchParams({agent:group.key,suggestion:String(index)}))
          return sample ? <li key={id}>
            {href ? <a href={href}>{sample.title} · 步骤 #{sample.step}<ArrowUpRight size={13}/></a>
              : <span>{sample.title} · 步骤 #{sample.step}（原诊断已清理）</span>}
            {sample.source ? <span className="improvement-source">{sources[sample.source]}</span> : null}
            {sample.task_description ? <p>任务说明 · {sample.task_description}</p> : null}
            {sample.outcome_deviation ? <p>事后验收偏差 · {sample.outcome_deviation}</p> : null}
            <p>诊断结论 · {sample.summary}</p>
            <blockquote>步骤 #{sample.step} {sample.quote_kind === 'step_excerpt' ? '原文节选' : '原文'} · {sample.quote}</blockquote>
          </li> : null
        })}</ul></details>
      </article>)}
    </section>
  </div>
}
