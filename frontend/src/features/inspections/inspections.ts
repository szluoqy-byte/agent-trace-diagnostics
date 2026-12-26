import type {Evidence} from '../../types'
import type {Counts} from '../../workspace'
import type {OutcomeTarget} from '../traces/TraceOutcomeDialog'
import type {businessOutcomes} from '../traces/libraryState'

export type Outcome = keyof typeof businessOutcomes
export type Verdict = 'risk' | 'insufficient' | 'clear'
type Status = 'draft' | 'queued' | 'running' | 'partial' | 'completed' | 'failed'
export type InspectionSource = {
  trace_id:string; title:string; agent_name?:string|null; outcome:Outcome; business_analysis:string
  input_format:string; linear_error?:string|null; business_revision:number; diagnosis?:string
  skipped:boolean; skip_reason?:string|null
}
export type InspectionPreview = {revision:string; items:InspectionSource[]}
export type Check = {
  title:string; dimension:string; reason:string; verdict:Verdict; evidence:(Evidence & {step:number})[]
  statement?:Evidence & {step:number}
  clarification_note?:string
  category?:'execution_failure'|'business_risk'|'delivery_gap'|'evidence_gap'|'verified'
  verify?:string
  merged_count?:number
}
export type Inspection = {
  status:Verdict; summary:string; checks:Check[]
  coverage:{total_steps:number; included_steps:number; truncated_steps:number; limited:boolean; critical_limited?:boolean}
  validation?:{repaired?:number; unresolved?:number; merged?:number}
}
export type InspectionItem = InspectionSource & {
  status:Status|'skipped'|'pending'; error?:string|null; attempts:number
  result?:{inspection:Inspection; usage?:{requests:number; prompt_tokens:number; completion_tokens:number}}|null
  review?:{decision:'confirmed'|'rejected'; notes:string; created_at:string}|null
  skipped_business_analysis?:string; current_outcome:Outcome; current_business_analysis:string; current_business_revision:number; outdated:boolean
}
export type InspectionTask = {
  id:string; name:string; status:Status; counts:Counts; input_count:number; items:InspectionItem[]
  config?:{engine?:string}
  model:string; model_connection_id?:string|null; prompt_language:'zh'|'en'; created_at:string
}
export type Selection = {ids:string[]; back:string}
export const verdicts = {risk:'发现风险',insufficient:'证据不足',clear:'未见异常'}
export const taskLabels = {draft:'草稿',queued:'排队中',running:'质检中',completed:'已完成',partial:'部分完成',failed:'质检失败'}
export const apiPath = (id:string) => '/inspection-tasks/'+encodeURIComponent(id)
export const inspectionPath = (id:string,params?:URLSearchParams) =>
  '/tasks/inspections/'+encodeURIComponent(id)+(params?.size?'?'+params:'')
export function openInspection(ids:string[]) {
  history.pushState({inspection:{ids,back:location.hash.slice(1)}},'', '#'+inspectionPath('new')+'?from=library')
  window.dispatchEvent(new Event('hashchange'))
}
export function outcomeTarget(item:InspectionSource|InspectionItem):OutcomeTarget {
  const current='current_outcome' in item
  const outcome=current?item.current_outcome:item.outcome
  const analysis=current?item.current_business_analysis:item.business_analysis
  return {id:item.trace_id,title:item.title,input_format:item.input_format,outcome,diagnosis:item.diagnosis,
    business_revision:current?item.current_business_revision:item.business_revision,
    ...(outcome==='failed'?{outcome_deviation:analysis}:{business_analysis:analysis}),
    has_result:item.diagnosis==='completed'}
}
