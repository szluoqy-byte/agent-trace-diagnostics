import type {Evidence} from '../../types'
import type {Counts} from '../../workspace'
import type {OutcomeTarget} from '../traces/TraceOutcomeDialog'
import type {businessOutcomes} from '../traces/libraryState'

export type Outcome = keyof typeof businessOutcomes
export type Decided = Exclude<Outcome,'unknown'>
export type Assessment = {
  outcome:Outcome; goal:string; actual:string; finding:string; missing:string
  evidence:(Evidence & {step:number})[]; analysis:string; conflict:boolean; adoptable:boolean
}
export type Adoption = {outcome:Decided; analysis:string; business_revision:number}
export const inspectionReviews = {
  confirmed:'已确认',rejected:'已驳回',modified:'编辑后采纳',adopted:'已采纳',deferred:'已暂缓',
}
export type Verdict = 'risk' | 'insufficient' | 'clear'
type Status = 'draft' | 'queued' | 'running' | 'partial' | 'completed' | 'failed' | 'cancelled'
export type InspectionSource = {
  trace_id:string; title:string; agent_name?:string|null; agent_version?:string; outcome:Outcome; business_analysis:string
  input_format:string; linear_error?:string|null; business_revision:number; diagnosis?:string
  skipped:boolean; skip_reason?:string|null; standard_agent?:string; acceptance_standard?:string; standard_revision?:number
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
  status:Verdict; summary:string; checks:Check[]; assessment?:Assessment
  coverage:{total_steps:number; included_steps:number; truncated_steps:number; limited:boolean; critical_limited?:boolean}
  validation?:{repaired?:number; unresolved?:number; merged?:number; risk_unavailable?:boolean}
}
export type InspectionItem = InspectionSource & {
  diagnosis_task_id?:string
  status:Status|'skipped'|'pending'; error?:string|null; attempts:number
  result?:{inspection:Inspection; usage?:{requests:number; prompt_tokens:number; completion_tokens:number}}|null
  review?:{decision:keyof typeof inspectionReviews; notes:string; created_at:string; adoption?:Adoption}|null
  skipped_business_analysis?:string; current_outcome:Outcome; current_business_analysis:string; current_business_revision:number; outdated:boolean
}
export type InspectionTask = {
  id:string; name:string; full_parent_id?:string; status:Status; counts:Counts; input_count:number; items:InspectionItem[]
  config?:{engine?:string}
  model:string; model_connection_id?:string|null; prompt_language:'zh'|'en'; created_at:string
}
export type Selection = {ids:string[]; back:string}
export const verdicts = {risk:'发现风险',insufficient:'证据不足',clear:'未见异常'}
export const suggestionLabels = {failed:'建议失败',succeeded:'建议成功',unknown:'待补证'}
export type InspectionFilter = [key:string,label:string,count:number]
export function inspectionResultFilters(counts:Counts) {
  const results:InspectionFilter[]=[]
  if(counts.assessed>0) {
    results.push(['suggested_failed',suggestionLabels.failed,counts.suggested_failed],
      ['suggested_succeeded',suggestionLabels.succeeded,counts.suggested_succeeded],
      ['suggested_unknown',suggestionLabels.unknown,counts.suggested_unknown])
    if(counts.conflicts>0)results.push(['conflicts','结果冲突',counts.conflicts])
  } else if(counts.risk||counts.insufficient||counts.clear) {
    for(const [key,label] of Object.entries(verdicts))results.push([key,label,counts[key]])
  }
  if(counts.failed>0)results.push(['failed','质检失败',counts.failed])
  if(counts.cancelled>0)results.push(['cancelled','已终止',counts.cancelled])
  return results.filter(([,,count])=>count>0)
}
export function adoptedCurrent(item:InspectionItem) {
  const saved=item.review?.adoption
  return !!saved&&saved.outcome===item.current_outcome&&saved.analysis===item.current_business_analysis&&
    saved.business_revision===item.current_business_revision
}
export const taskLabels = {draft:'草稿',queued:'排队中',running:'质检中',completed:'已完成',partial:'部分完成',failed:'质检失败',cancelled:'已终止'}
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
