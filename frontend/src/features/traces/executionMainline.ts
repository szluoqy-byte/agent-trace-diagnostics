import {callCategory, type CallSummary, type StepSource} from './TraceRecordCategories'

type Phase = 'start'|'end'|'output'
export type MainlineRow<T extends CallSummary> = T & {phase?:Phase; rowId:string; eventStep?:number}

const labels = {user:'用户输入', compaction:'上下文压缩', context:'上下文变更'}
const agents = new Set(['AGENT','invoke_agent','invoke_workflow','create_agent'])

function include(call:CallSummary) {
  if (call.recorded_issue || call.milestone || agents.has(String(call.kind)) ||
    ['APPROVAL','RISK_CHECK','POLICY_CHECK'].includes(String(call.kind))) return true
  if (call.facts) return ['STEP','FLOW','CONTROL'].includes(String(call.kind)) ||
    call.facts.model_request || callCategory(call.kind)==='tool' || !!call.facts.decision || !!call.facts.tools?.length
  return ['model','tool'].includes(callCategory(call.kind))
}

// Keep the span identity and original call number. Only the list has separate start/end rows.
export function executionMainline<T extends CallSummary>(calls:T[],sources:StepSource[],timeline=false):MainlineRow<T>[] {
  const events = new Map<string,StepSource[]>()
  for (const source of sources) {
    if (!source.primary || !source.event_type) continue
    const items = events.get(source.span_id) ?? []
    items.push(source)
    events.set(source.span_id,items)
  }
  const rows:MainlineRow<T>[] = []
  const outputs:MainlineRow<T>[] = []
  for (const call of calls) {
    if (!include(call)) continue
    const row = {...call,rowId:call.span_id}
    const records = events.get(call.span_id) ?? []
    const start = records.find(item=>item.event_type==='trace.started')
    const end = records.find(item=>item.event_type==='trace.completed')
    if (!timeline && start && end) {
      rows.push({...row,phase:'start',eventStep:start.step,title:(call.parent_id ? '子 Agent 输入' : '任务输入')+' · '+call.title})
      rows.push({...row,rowId:call.span_id+':end',phase:'end',eventStep:end.step,title:(call.parent_id ? '子 Agent 输出' : '执行结果')+' · '+call.title})
    } else {
      rows.push({...row,eventStep:records[0]?.step,title:call.milestone ? labels[call.milestone] : call.title})
      if (!timeline && (call.facts?.entry && call.facts.reply || call.has_agent_output)) {
        outputs.push({...row,rowId:'output:'+call.span_id,phase:'output',title:'Agent 输出 · '+call.title})
      }
    }
  }
  if (events.size && !timeline) {
    rows.sort((a,b)=>(a.eventStep ?? Infinity)-(b.eventStep ?? Infinity))
  }
  return rows.concat(outputs)
}
