import type {AdviceRef} from '../discovery/navigation'
import type {ReviewReason} from '../../types'

export type ImprovementStatus = 'draft'|'queued' | 'running' | 'completed' | 'partial' | 'failed' | 'insufficient'
export const sources = {confirmed:'人工确认', modified:'人工修正', ai:'AI 诊断', ai_agreed:'AI 多路一致', ai_unsettled:'AI 诊断 · 待核对'}
export const pendingInScope = (row:ScopeRecord) => !row.reason && !!row.review_reasons?.length
export const exclusions: Record<string,string> = {
  succeeded:'业务成功', unknown:'未设置业务结果', missing_diagnosis:'缺少已完成的诊断',
  rejected:'归因已驳回', pending_review:'待人工复核', missing_step:'缺少关键步骤',
  missing_evidence:'缺少关键步骤原文证据', unknown_agent:'未识别 Agent',
  business_outdated:'业务结果或偏差说明已更新，待重新分析',
}
export const statusLabels:Record<ImprovementStatus,string> = {
  draft:'草稿', queued:'排队中', running:'生成中', completed:'已完成', partial:'部分完成', failed:'生成失败', insufficient:'可用证据不足',
}
export const active = (status:ImprovementStatus) => status==='queued' || status==='running'

export type ScopeRequest = {discovery_id?:string; issue_keys?:string[]; trace_ids?:string[]; source_task_id?:string; source_run_id?:string}
export type ScopeRecord = {
  trace_id:string; title:string; job_id?:string|null; task_id?:string|null; task_name?:string|null
  agent_version?:string; agent_name?:string|null; agent_key?:string; reason?:string; step?:number; summary?:string
  source?:keyof typeof sources; using_previous?:number; earlier_review?:number
  review_reasons?:ReviewReason[]
}
export type Sample = ScopeRecord & {
  id:string; step:number; quote:string; summary:string; quote_kind?:string; task_description?:string; outcome_deviation?:string; diagnosis_path?:string
}
export type AgentGroup = {tracking_agent?:string; agent_version?:string; key:string; agent:{name:string; agent_id?:string}; count:number; discovery_count?:number; human?:number; samples:Sample[]}
type Priority = 'high'|'medium'|'low'
export type ProblemGroup = {issue_key?:string; id:string; label:string; basis?:string; priority:Priority; member_ids:string[]; representative_ids:string[]}
type Suggestion = {group_id?:string; priority:Priority; problem:string; change:string; verification:string; evidence_ids:string[]; trace_count:number}
type GroupResult = {
  status:'completed'|'partial'|'failed'; suggestions?:Suggestion[]; error?:string; discarded?:number; retrying?:boolean
  groups?:ProblemGroup[]; unassigned_ids?:string[]; failed_ids?:string[]
  failed_group_ids?:string[]; insufficient_group_ids?:string[]
  usage?:{requests:number; prompt_tokens:number; completion_tokens:number}
}
type Counts = {total:number; failed:number; included:number; exclusions:Record<string,number>}
export type Preview = Counts & {
  existing?:{id:string;name:string;status:ImprovementStatus}
  discovery_id?:string; discovery_name?:string
  issues?:{key:string;agent:string;agent_version?:string;label:string;count:number;priority:Priority}[]
  version?:string; revision:string; records:ScopeRecord[]
  agents:{key:string; name:string; agent_version?:string; versions?:string[]; count:number; human:number; sampled?:number}[]
}
export type Improvement = {
  id:string; name:string; status:ImprovementStatus; model:string; created_at:string; error?:string
  run_id?:string|null; kind?:'discovery'|'improvement'; has_discovery?:boolean
  advice?:Record<string,AdviceRef>
  config:{model_connection_id?:string;prompt_language?:string; timeout?:number; max_tokens?:number; max_retries?:number}
  available_jobs:string[]; reviewable_jobs?:string[]
  snapshot:Counts & {version:string; discovery_id?:string; discovery_name?:string; issue_keys?:string[]; agents:AgentGroup[]; goal:string; source_task_id?:string; source_run_id?:string; records?:ScopeRecord[]}
  results:Record<string,GroupResult>
}

export const improvementPath = (id:string, params?:URLSearchParams) =>
  '/tasks/improvements/'+encodeURIComponent(id)+(params?.size?'?'+params:'')
export const fullScope = (version?:string) => version === 'agent-improvements-v5' || version === 'issue-advice-v1' || version === 'diagnosis-issues-v1'
export const problemPath = (id:string, agent:string, problem:string) =>
  '#'+improvementPath(id,new URLSearchParams({tab:'traces',agent,problem}))
export function evidenceSets(result?:GroupResult) {
  const cited=new Set(result?.suggestions?.flatMap(item=>item.evidence_ids))
  const representatives=result?.groups?new Set(result.groups.flatMap(issue=>issue.representative_ids)):cited
  return {cited, representatives}
}
export function openDiscovery(scope:ScopeRequest) {
  const back = location.hash.slice(1)
  const query = new URLSearchParams({from:scope.source_run_id?'task':'library'})
  history.pushState({discovery:{scope,back}},'', '#/issues/new?'+query)
  window.dispatchEvent(new Event('hashchange'))
}
export function evidencePath(report:Improvement, row:ScopeRecord, params:URLSearchParams) {
  if (!row.job_id || row.reason || !report.available_jobs.includes(row.job_id)) return null
  return '#'+(report.kind==='discovery'?'/issues/'+report.id:improvementPath(report.id))+'/traces/'+encodeURIComponent(row.trace_id)+'?'+params
}
