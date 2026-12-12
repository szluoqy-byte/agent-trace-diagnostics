import {useCallback, useState} from 'react'
import {ArrowUpRight, Sparkles} from 'lucide-react'
import {dateLabel, post} from '../../api'
import {taskPath, tracePath, useResource, useWorkspace} from '../../workspace'

type Status = 'queued' | 'running' | 'completed' | 'partial' | 'failed' | 'insufficient'
const sources = {confirmed:'人工确认', modified:'人工修正', ai:'AI 诊断', ai_agreed:'AI 多路一致', ai_unsettled:'AI 分歧或结果不完整'}
type Sample = {
  id:string; trace_id:string; title:string; step:number; quote:string; summary:string
  source?:keyof typeof sources; quote_kind?:string; task_description?:string; outcome_deviation?:string
}
type AgentGroup = {key:string; agent:{name:string; agent_id?:string}; count:number; human?:number; samples:Sample[]}
type Suggestion = {priority:'high'|'medium'|'low'; problem:string; change:string; verification:string; evidence_ids:string[]; trace_count:number}
type GroupResult = {status:'completed'|'partial'|'failed'; suggestions?:Suggestion[]; error?:string; discarded?:number}
type Scope = {total:number; failed:number; included:number; exclusions:Record<string,number>}
type Preview = Scope & {agents:{key:string; name:string; count:number; human:number; sampled:number}[]}
type Report = {
  id:string; status:Status; model:string; created_at:string; error?:string
  snapshot:Scope & {version:string; agents:AgentGroup[]}
  results:Record<string,GroupResult>
}
type ImprovementPage = {report:Report|null; stale:boolean; preview:Preview|null}

const statusLabels: Record<Status,string> = {
  queued:'排队中', running:'生成中', completed:'已生成', partial:'部分生成', failed:'生成失败', insufficient:'可用证据不足',
}
const priorities = {high:'高优先级', medium:'中优先级', low:'低优先级'}
const exclusions: Record<string,string> = {
  missing_diagnosis:'缺少可用诊断', rejected:'归因已驳回', pending_review:'待人工复核',
  missing_step:'缺少关键步骤', missing_evidence:'缺少关键步骤原文证据', unknown_agent:'轨迹的 Agent 未识别',
  business_outdated:'业务结果或偏差说明已更新，待重新分析',
}
const active = (status?:Status) => status === 'queued' || status === 'running'

function Coverage({scope}: {scope:Scope}) {
  return <>
    <span>业务失败 {scope.failed} / {scope.total} 条</span>
    <span>纳入 {scope.included} 条</span>
    {Object.entries(scope.exclusions).map(([reason,count]) =>
      <span className="improvement-exclusion" key={reason}>{exclusions[reason] ?? reason} {count} 条</span>)}
  </>
}

function ScopePreview({preview}: {preview:Preview}) {
  if (!preview.included) return <section className="ws-surface empty">
    <h3>{preview.failed ? '尚无符合条件的失败轨迹' : '当前任务没有业务失败的轨迹'}</h3>
    <p>生成建议需要已完成诊断的失败轨迹、明确的 Agent 和可核对的关键步骤原文。</p>
  </section>
  return <section className="ws-surface ws-table-scroll improvement-preview">
    <table><caption>预计分析范围 · 每个 Agent 最多选取 12 条代表轨迹，优先覆盖不同问题。</caption>
      <thead><tr><th>Agent</th><th>纳入轨迹</th><th>人工结论</th><th>AI 结论</th><th>预计抽样</th></tr></thead>
      <tbody>{preview.agents.map(group => <tr key={group.key}><td>{group.name}</td><td>{group.count}</td>
        <td>{group.human}</td><td>{group.count-group.human}</td><td>{group.sampled}</td></tr>)}</tbody>
    </table>
  </section>
}

function AgentReport({report, taskId, selected, stale, onSelect}: {
  report:Report; taskId:string; selected:string|null; stale:boolean; onSelect:(key:string)=>void
}) {
  const groups = report.snapshot.agents
  const group = groups.find(item => item.key === selected) ?? groups[0]
  if (!group) return null
  const result = report.results[group.key]
  const byId = new Map(group.samples.map(sample => [sample.id,sample]))
  const cited = new Set(result?.suggestions?.flatMap(item => item.evidence_ids))
  function evidenceLink(sample:Sample) {
    const params = new URLSearchParams({tab:'improvements', agent:group.key})
    if (!stale) params.set('evidence_step', String(sample.step))
    return '#' + tracePath(taskId, sample.trace_id, params)
  }
  return <div className="improvement-results">
    {groups.length > 1 ? <nav className="ws-surface ws-content-scroll improvement-groups" aria-label="按 Agent 查看建议">
      {groups.map(entry => {
        const item = report.results[entry.key]
        const status = item?.status === 'completed' ? (item.suggestions?.length ?? 0) + ' 条建议'
          : item ? statusLabels[item.status] : active(report.status) ? '等待生成' : '未生成'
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
        <details><summary>查看证据 · 引用 {item.trace_count} 条轨迹</summary><ul>{item.evidence_ids.map(id => {
          const sample = byId.get(id)
          return sample ? <li key={id}>
            <a href={evidenceLink(sample)}>{sample.title} · {stale ? '查看当前轨迹' : '步骤 #' + sample.step}<ArrowUpRight size={13}/></a>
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

export default function TaskImprovements({taskId, runId, params, diagnosing}: {
  taskId:string; runId:string; params:URLSearchParams; diagnosing:boolean
}) {
  const {version, busy, action, refresh, go} = useWorkspace()
  const path = `/tasks/${taskId}/runs/${runId}/improvements`
  const poll = useCallback((page:ImprovementPage) => active(page.report?.status) ? 1800 : diagnosing ? 10000 : 0, [diagnosing])
  const {data, error, loading} = useResource<ImprovementPage>(path, version, poll)
  const [submissionError, setSubmissionError] = useState('')
  const report = data?.report
  const generating = active(report?.status)
  const scope = data?.preview ?? report?.snapshot
  const retry = !data?.stale && (report?.status === 'partial' || report?.status === 'failed')
  const label = generating && report ? statusLabels[report.status] : retry ? '重试生成' : report ? '重新生成' : '生成改进建议'

  async function generate() {
    setSubmissionError('')
    await action(() => post<{id:string}>(path), undefined, setSubmissionError)
  }

  function selectAgent(key:string) {
    const query = new URLSearchParams(params)
    query.set('agent', key)
    go(taskPath(taskId, query), true)
  }

  return <div className="task-improvements">
    <section className="ws-surface improvement-intro">
      <div><h2>{data?.preview ? '当前分析范围' : '任务改进建议'}</h2>
        <div className="improvement-stats">{scope ? <><Coverage scope={scope}/><span>{scope.agents.length} 个 Agent</span></> : null}</div>
        {report ? <p role="status">{data?.stale ? '原报告 · ' : ''}{statusLabels[report.status]}
          {generating ? ` ${Object.keys(report.results).length} / ${report.snapshot.agents.length} 个 Agent` : ''}
          {' · '}{dateLabel(report.created_at)}{report.model ? ' · ' + report.model : ''}</p>
          : <p>按 Agent 汇总失败证据，优先采用人工结论，其余采用可核验的 AI 诊断。</p>}
      </div>
      <button type="button" className="primary" disabled={busy || generating || loading || !!error || !scope?.included} onClick={() => void generate()}>
        <Sparkles size={15}/>{label}
      </button>
    </section>
    {error || submissionError ? <div role="alert" className="ws-actions"><p className="error-inline">{error || submissionError}</p>
      {error ? <button className="secondary small" onClick={refresh}>重新加载</button> : null}</div> : null}
    {loading ? <p role="status" className="muted">正在读取改进建议…</p> : null}
    {data?.stale ? <p role="status" className="improvement-warning">诊断、复核或生成规则已变更。下方保留原报告和当时的证据。{scope?.included ? '请重新生成以应用当前结果。' : '当前没有符合条件的失败轨迹。'}</p> : null}
    {report?.error ? <p className="error-inline" role="alert">{report.error}</p> : null}
    {report?.snapshot.agents.length ? <AgentReport report={report} taskId={taskId} selected={params.get('agent')}
      stale={!!data?.stale} onSelect={selectAgent}/> : data?.preview ? <ScopePreview preview={data.preview}/>
      : report ? <p>生成建议需要关键步骤、原文证据和可识别的 Agent。</p> : null}
  </div>
}
