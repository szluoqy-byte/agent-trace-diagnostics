import {useState} from 'react'
import {ArrowRight} from 'lucide-react'
import Brief from '../../components/Brief'
import {Headline, KeyEvidence, ReportCitations, ReportColumns, SectionLink, StepLink, validStep, type DetailProps} from './ReportParts'

interface Subtask {
  id:string; name:string; step_range:string; oracle?:string; evidence?:string
  agents?:{agent:string; action?:string; observation?:string; result?:string}[]
  data_flow?:{
    from_step:number; to_step:number; data_item?:string; transformation?:string
    correctness?:string; source_agent?:string; target_agent?:string
  }[]
}
interface Graph {
  subtasks?:Subtask[]
  subtask_edges?:{
    from:string; to:string; explanation?:string
    failure_modes?:{description?:string; likely_effect_on_to?:string}[]
    data_transfer?:{upstream_output?:string[]; downstream_usage?:string[]}
  }[]
  agent_edges?:{
    'The Subtask Name':string
    Agents_edges?:{From_agent:string; To_agent:string; agent_explanation?:string}[]
  }[]
}
interface Candidate {
  step_id:number; agent_in_step?:string[]; confidence?:number | null
  data_issue?:{data_item?:string; source_step?:number | null; explanation?:string}
  irrecoverability_issue?:{is_irrecoverable?:boolean; reason?:string}
  impact?:{affected_steps?:number[]}
  loop_issue?:{is_in_loop?:boolean; loop_group_id?:string}
  information?:{input?:string; output?:string}
}
interface ChiefOutput {
  dag_graph?:Graph
  candidates?:{candidate_error_steps?:Candidate[]}
}

function CandidateDetails({item, props, expanded=false}: {item:Candidate; props:DetailProps; expanded?:boolean}) {
  const data = item.data_issue
  const recovery = item.irrecoverability_issue
  const source = data?.source_step
  const affected = [...new Set(item.impact?.affected_steps)].filter(step=>validStep(step,props.stepCount))
  const hasSource = validStep(source,props.stepCount) && source !== item.step_id
  return <>
    {(hasSource || affected.length > 0) && <div className="report-path">
      {hasSource && <StepLink label="数据来源 " step={source} nav={props}/>}
      <span>{item.step_id === props.report.attribution?.critical_step ? '关键步骤' : '候选步骤'} #{item.step_id}</span>
      {affected.length > 0 && <span className="report-affected">影响步骤
        {affected.map(step=><StepLink key={step} step={step} nav={props}/>)}
      </span>}
    </div>}
    {data?.explanation && <p><b>数据使用</b>　<Brief text={data.explanation}/></p>}
    {recovery?.reason && <p><b>可恢复性</b>　<Brief text={recovery.reason}/></p>}
    {!recovery?.reason && recovery?.is_irrecoverable && <p><b>可恢复性</b>　该步骤被判定为不可恢复</p>}
    {item.loop_issue?.is_in_loop && <p><b>循环行为</b>　处于循环 {item.loop_issue.loop_group_id}</p>}
    {expanded && (item.information?.input || item.information?.output) && <details>
      <summary>查看输入与输出{data?.data_item ? ' · ' + data.data_item : ''}</summary>
      {item.information.input && <p>输入　{item.information.input}</p>}
      {item.information.output && <p>输出　{item.information.output}</p>}
    </details>}
  </>
}

function Candidates({items, selected, props}: {items:Candidate[]; selected?:Candidate; props:DetailProps}) {
  const {report, onJump} = props
  const ordered = selected ? [selected,...items.filter(item=>item!==selected)] : items
  return <ReportColumns aside={<>
    <h3>关键步骤原文</h3>
    <ReportCitations report={report} onJump={onJump}/>
  </>}>
    <h3>候选失败步骤</h3>
    {!items.length && <p className="muted">暂无候选步骤。</p>}
    {ordered.map((item,i)=>{
      const score = item.confidence
      return <article key={i} className={'report-item' + (item===selected ? ' selected' : '')}>
        <div className="report-row">
          {item===selected && <span className="report-tag">最终定位</span>}
          <StepLink step={item.step_id} label="步骤 " nav={props}/>
          <b>{item.agent_in_step?.join('、')}</b>
          {typeof score==='number' && score >= 0 && score <= 1 &&
            <span className="report-meta" title={'原始评分 ' + score}>CHIEF-S 候选置信度 {score >= 0.8 ? '高' : score >= 0.5 ? '中' : '低'}</span>}
        </div>
        <CandidateDetails item={item} props={props} expanded/>
      </article>
    })}
  </ReportColumns>
}

const correctness: Record<string,string> = {correct:'正确使用', misinterpreted:'理解错误', misused:'使用不当'}

function rangeLabel(task:Subtask) {
  return task.step_range && '步骤 ' + task.step_range.replace(/^(\d+)-\1$/, '$1')
}

function TaskGraph({graph, root, props}: {graph:Graph; root?:Subtask; props:DetailProps}) {
  const [focus, setFocus] = useState<string>()
  const tasks = graph.subtasks ?? []
  const current = tasks.find(task=>task.id===focus) ?? root ?? tasks[0]
  const longList = tasks.length > 6
  if (!current) return <p className="muted">本次诊断没有因果图。</p>
  const edges = graph.subtask_edges?.filter(edge=>edge.from && edge.to && (edge.from===current.id || edge.to===current.id)) ?? []
  const agents = graph.agent_edges?.filter(group=>group['The Subtask Name']===current.name)
    .flatMap(group=>group.Agents_edges ?? []).filter(edge=>edge.From_agent && edge.To_agent) ?? []
  return <>
    <p className="report-meta">子任务依赖和数据流由 CHIEF-S 推断，可点击步骤核对轨迹。</p>
    <div className="chief-map">
      {longList ? <div className="chief-picker">
        <label htmlFor="chief-subtask">子任务（{tasks.length}）</label>
        <select id="chief-subtask" value={current.id} onChange={e=>setFocus(e.target.value)}>
          {tasks.map(task=><option key={task.id} value={task.id}>
            {task.id} · {task.name}
          </option>)}
        </select>
        {root && root!==current && <button type="button" className="text-button" onClick={()=>setFocus(root.id)}>
          返回关键步骤所在任务 {root.id}
        </button>}
      </div> : <div className="chief-tasks" role="group" aria-label="子任务">
        {tasks.map(task=><button type="button" key={task.id} aria-pressed={task===current}
          onClick={()=>setFocus(task.id)}>
          <span>{[task.id,task.name,rangeLabel(task)].filter(Boolean).join(' · ')}</span>
          {root===task && <span className="report-tag">含关键步骤</span>}
        </button>)}
      </div>}
      <section aria-live="polite" aria-label="子任务详情">
        <div className="chief-task" key={current.id}>
          <div className="report-row">
            <h3>{current.name}</h3>
            {longList && <span className="report-meta">{rangeLabel(current)}</span>}
            {longList && current===root && <span className="report-tag">含关键步骤</span>}
          </div>
          {current.oracle && <p><b>成功条件</b>　<Brief text={current.oracle}/></p>}
          {current.evidence && <p><b>判断依据</b>　<Brief text={current.evidence}/></p>}
          {edges.map((edge,i)=>{
            const incoming = edge.to===current.id
            const id = incoming ? edge.from : edge.to
            const other = tasks.find(item=>item.id===id)
            const transfer = edge.data_transfer
            return <div className="chief-edge" key={i}>
              <div className="report-row"><b>{incoming ? '上游' : '下游'}</b>
                {other ? <button type="button" className="text-button" onClick={()=>setFocus(id)}>
                  {id} · {other.name}
                </button> : id}
              </div>
              {edge.explanation && <p><Brief text={edge.explanation}/></p>}
              {transfer?.upstream_output?.length && transfer.downstream_usage?.length
                ? <p className="report-meta">{transfer.upstream_output.join('、')} → {transfer.downstream_usage.join('、')}</p> : null}
              {edge.failure_modes?.map((mode,j)=>(mode.description || mode.likely_effect_on_to) &&
                <p key={j}>可能影响　{mode.description || mode.likely_effect_on_to}</p>)}
            </div>
          })}
          {!!current.data_flow?.length && <h4>数据流</h4>}
          {current.data_flow?.map((flow,i)=><div key={i} className="chief-flow">
            <div className="report-row">
              <StepLink label={(flow.source_agent || '来源') + ' '} step={flow.from_step} nav={props}/>
              <ArrowRight size={14} aria-hidden="true"/>
              <StepLink label={(flow.target_agent || '去向') + ' '} step={flow.to_step} nav={props}/>
              <b>{flow.data_item}</b>
              {flow.correctness && <span className="report-meta">{correctness[flow.correctness] ?? flow.correctness}</span>}
            </div>
            {flow.transformation && <p>{flow.transformation}</p>}
          </div>)}
          {agents.map((edge,i)=><p key={i}><b>{edge.From_agent} → {edge.To_agent}</b>　{edge.agent_explanation}</p>)}
          {!!current.agents?.length && <details>
            <summary>Agent 行为 · {current.agents.map(a=>a.agent).join('、')}</summary>
            {current.agents.map((agent,i)=><div className="chief-edge" key={i}>
              <b>{agent.agent}</b>
              {agent.action && <p>操作　{agent.action}</p>}
              {agent.observation && <p>观察　{agent.observation}</p>}
              {agent.result && <p>结果　{agent.result}</p>}
            </div>)}
          </details>}
        </div>
      </section>
    </div>
  </>
}

export default function ChiefDetails(props:DetailProps) {
  const {report, section, summary, onSection} = props
  const output = report.official_output as ChiefOutput | undefined
  const graph = output?.dag_graph ?? {}
  const items = output?.candidates?.candidate_error_steps ?? []
  const step = report.attribution?.critical_step
  const selected = validStep(step,props.stepCount) ? items.find(item=>item.step_id===step) : undefined
  const root = graph.subtasks?.find(task=>{
    const range = task.step_range?.match(/^(\d+)\s*-\s*(\d+)$/)
    return range && validStep(step,props.stepCount) && Number(range[1]) <= step && step <= Number(range[2])
  })
  if (section==='chief-graph') return <TaskGraph graph={graph} root={root} props={props}/>
  if (section==='chief-evidence') return <Candidates items={items} selected={selected} props={props}/>
  return <ReportColumns aside={<KeyEvidence props={props} to="chief-evidence">
    {root && <div className="chief-root">
      <div className="report-row"><h3>所在子任务</h3>
        <SectionLink to="chief-graph" onSection={onSection}>查看因果回溯</SectionLink>
      </div>
      <p><b>{root.name}</b> · {rangeLabel(root)}</p>
      {root.oracle && <p>成功条件　<Brief text={root.oracle}/></p>}
    </div>}
  </KeyEvidence>}>
    <Headline summary={summary}/>
    {selected && <CandidateDetails item={selected} props={props}/>}
    {!!items.length && <SectionLink to="chief-evidence" onSection={onSection}>查看 {items.length} 个候选步骤</SectionLink>}
  </ReportColumns>
}
