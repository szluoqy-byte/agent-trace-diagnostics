export type EngineName = 'trajdebug' | 'agentdebugx' | 'chief'
export type DiagnosisLevel = 'fast' | 'standard' | 'deep'
export type DiagnosisMode = DiagnosisLevel | EngineName | 'dual' | 'dual_chief'
export type EvidenceSupport = 'high' | 'medium' | 'low'
export interface ModelUsage {
  requests: number
  prompt_tokens?: number
  completion_tokens?: number
  cache_hits?: number
  cache_scope?: 'engine_result'
  request_unit?: 'completion_calls'
}
export interface SynthesisDiagnosis {
  symptom?: string
  root_cause?: string
  issue_type?: string
  module?: string
  causal_chain?: {event:string; evidence:Evidence & {step:number}}[]
}
export type DiagnosisSynthesis = {
  strategy?: 'lightweight_v1'
  attribution_basis?: {step:number; reason:string; factors:{step:number; explanation:string}[]}
  single_engine?: EngineName
  explanation_source?: EngineName
  explanation_status?: 'reused' | 'explained' | 'abstained' | 'unbound' | 'step_only' | 'format' | 'empty' | 'filtered' | 'length' | 'connection' | 'http'
  auxiliary_candidates?: {step:number; direct_input:boolean; reaches_both:boolean}[]
  duration_seconds?: number; requests?: number; prompt_tokens?: number; completion_tokens?: number
  critical_step?: number | null; preferred_engine?: EngineName | null; summary?: string; tie_break?: 'model' | 'primary' | 'earliest' | null
  model_recommendation?: {step:number; reason:string; consequence_steps?:number[]}
  focus_step?: number
  verification?: {step:number; status:'accepted'|'unconfirmed'|'budget_exhausted'|'failed'; failure?:string}
  chronology?: {first_step:number; origin?:{step:number; engines:EngineName[]; evidence_id:string}; exceptions:{
    step:number; kind:'repaired'|'unrelated'|'independent'; reason:string; repair_step?:number; proof_step?:number
  }[]}
} & (
  | {status: 'running' | 'incomplete' | 'not_needed' | 'insufficient'}
  | {status: 'failed'; failure?: 'http' | 'connection' | 'format' | 'empty' | 'length' | 'filtered'; http_status?: number; model?: string}
  | {status: 'completed'; summary: string; preferred_engine: EngineName | null; critical_step: number | null;
      diagnosis?: SynthesisDiagnosis;
      assessments?: Partial<Record<EngineName, {support: EvidenceSupport; reason: string}>>;
      evidence: (Evidence & {engine: EngineName | 'trajectory'})[]; model: string; calls: number}
)
export interface EngineRun {
  status: 'running' | 'completed' | 'failed'
  error?: string
  report?: Report
  seconds?: number
  usage?: ModelUsage
}
export interface EngineComparison {
  state: 'aligned' | 'same_step' | 'different' | 'unresolved' | 'incomplete' | 'succeeded'
  primary: EngineName
  engines?: EngineName[]
}
export interface EngineFinding {
  step_index?: number | null
  agent_name?: string
  failure_mode?: {mode_id?: string; name?: string; description?: string}
  evidence?: string[]
  suggestion?: string
}
export interface TrajectoryFormat {
  id:string
  label:string
  extensions:string[]
  template?:{file:string; label:string}
}
export interface Config { trajectory_formats?:TrajectoryFormat[]; ready: boolean; model: string; base_url: string; has_key: boolean; model_verify_ssl?: boolean; concurrency: number; max_retries: number; timeout: number; llm_concurrency: number; max_tokens: number; cluster_json_mode: boolean; engine: string; algorithm?: string; upstream_commit?: string; upstream_url?: string }
export interface TraceSummary { id: string; title: string; created_at: string; dataset: string; task_id: string; outcome: string; kind: 'demo' | 'imported'; source: string; steps: number; input_format?: string }
export interface OTelSource { trace_id: string; span_id: string; attribute: string; message_index: number | null }
export interface OTelSpan { span: {spanId:string; [key:string]:unknown}; resource: Record<string,unknown>; scope: Record<string,unknown>; location: string }
export interface OTelProvenance { trace_id: string; adapter_version: string; spans: OTelSpan[]; warnings: string[] }
export interface GDEClawProvenance {
  session_id:string; record_count:number; warnings:string[]
  archive?:{event_path:string;file_count:number;blob_count:number;referenced_files:number;
    resolved_refs:number;unresolved_refs:number;template_refs:number;events_inlined?:boolean;indexed?:boolean}
}
export interface Message { step: number; role: string; content: string; name: string; source_step: string; judgable?: boolean | null; compress_role?: string; source_refs?: OTelSource[] }
export interface Trace { id: string; data: { title: string; task_description: string; messages: Message[]; linear_error?: string; annotation: Record<string, unknown>; source: string; kind: string; outcome: string; outcome_deviation?: string; business_analysis?: string; business_revision?: number; otel?: OTelProvenance | null; gdeclaw?: GDEClawProvenance | null; input_format?: string | null; adapter_source?: {version:string; has_calls:boolean} | null; deepagent?: {trace_id: string; span_count: number} | null; agent_version?: string; agent_identity?: {name:string; span_id:string; field:string} | null } }
export interface ViewMatch { step: number; tier: string; start: number; end: number }
export type CompressionViews = Record<string, Record<string, string>>
export interface Evidence { span_id?: string; step?: number | null; source_id?: string | null; quote: string; start?: number; end?: number; field_path?:string; matched?: boolean; original_matched?: boolean; source_kind?: 'original' | 'compressed' | 'task' | 'runtime' | 'framework' | 'unlocated'; view_matches?: ViewMatch[]; view_scope?: string }
export interface Trigger { id: string; step: number; category: string; taxonomy_tag: string; attribution: string; description: string; confidence: string; commitment: Evidence; reference: Evidence }
export interface Instance { id: string; instance_id: number; trigger_ids: string[]; object: string; error_content?:string; origin_step: number; qualified_origin_step?: number | null; last_trigger_step: number; origin_relocated?: boolean; fix_status?: string; terminal_connection?: string; error_state: string; terminal_relevant: boolean; explanation: string; lifecycle_evidence: Evidence[]; attribution?: string; parse_failed?: boolean }
export interface Attribution { critical_instance_id: string | null; critical_step: number | null; category: string; summary: string; reasoning: string; fix_suggestions: string[]; confidence: string; source?: string }
export interface StageMetric { id: string; name: string; seconds: number; requests: number; prompt_tokens: number; completion_tokens: number; cache_hits: number }
export interface QualityEvidence {span_id:string; step:number|null; call_number:number; title:string}
export interface QualityFinding {reason:string; suggestion:string; evidence:QualityEvidence[]}
type QualityStatus = 'completed' | 'partial' | 'insufficient' | 'not_applicable'
export type RecoveryVerdict = 'appropriate' | 'needs_improvement' | 'insufficient' | 'not_assessed'
export interface EfficiencyCoverage {
  delivery:'available' | 'missing' | 'partial'
  complete_calls:number; missing_arguments:number; missing_result:number; partial_payload:number; outside_budget:number; unexpanded_payload?:number
  inspected_calls?:number; truncated_payload?:number; unavailable_payload?:number
}
export interface QualityDelivery {reason:string; evidence:QualityEvidence|null}
export interface ProcessQuality {
  efficiency:{status:QualityStatus; tool_calls:number; assessed_calls:number; score:number|null; findings:QualityFinding[];
    coverage?:EfficiencyCoverage; delivery?:QualityDelivery; candidate_calls?:number; model_unassessed?:number; model_invalid_json?:number}
  recovery:{status:QualityStatus; error_calls:number; assessed_errors:number; score:number|null;
    assessments:(QualityFinding & {verdict:RecoveryVerdict})[]; model_unassessed?:number; model_invalid_json?:number}
}
export type ReviewReason = {code:string; message:string; steps:number[]}
export interface Report { root_selection?:{version:string;explanation_status?:'step_only'}; attribution_check?:{version:number;layer:string|null;notes:ReviewReason[];needs_review:boolean}; outcome_deviation?: string; analysis_kind?:'process_quality'; process_quality?:ProcessQuality; duration_seconds?: number; synthesis?: DiagnosisSynthesis; task_outcome?: string; engine_runs?: Partial<Record<EngineName, EngineRun>>; comparison?: EngineComparison; engine_detection?: {findings?: EngineFinding[]}; root_cause_agent?: string | null; evidence?: Evidence[]; schema_version?: number; algorithm?: string; engine_version: string; mode: string; model: string; triggers: Trigger[]; instances: Instance[]; attribution?: Attribution; warnings?: string[]; evidence_protocol?: string; evidence_summary?: {total:number; original:number; compressed:number; unlocated:number}; compression_views?: CompressionViews; provenance?: {commit?: string; repository?: string; run_id?: string | null; implementation?: string}; official_output?: Record<string, unknown>; stage_metrics?: StageMetric[]; usage?: ModelUsage }
export interface ReviewData { decision: string; critical_step: number | null; category: string; summary: string; notes: string }
export interface Review { id: string; data: ReviewData; created_at: string }
interface FeedbackMetrics { model: string; seconds?: number; usage?: {requests:number; prompt_tokens:number; completion_tokens:number; cache_hits?:number}; provenance: {commit?:string; diagnosis_job_id:string; feedback_run_id:string} }
export type FeedbackResult = FeedbackMetrics & (
  { scope?:never; hint_sentence:string; narrative_summary:string; critical_step:number | null;
    alternatives:{step:number | null; taxonomy_tag:string; reason:string; hint_sentence:string}[]; official_report:Record<string,unknown> }
  | { scope:'trace'; critical_step:number; basis:'review' | 'synthesis' | 'provisional' | 'diagnosis'; review_id:string | null;
      evidence:{id:string; step:number; quote:string; summary:string};
      suggestions:{priority:'high' | 'medium' | 'low'; problem:string; change:string; verification:string; evidence_ids:string[]}[] }
)
export interface FeedbackRun { id:string; job_id:string; status:'completed'; result:FeedbackResult; created_at:string; updated_at:string }
export interface Job { id: string; trace_id: string; mode: string; status: string; stage: string; progress: number; attempts: number; error: string | null; created_at: string; updated_at: string; engine_version?: string; result?: Report; reviews?: Review[]; review_status?: string | null; review_reasons?:ReviewReason[]; feedback?:FeedbackRun | null; read_only?:boolean; business_outdated?:boolean; business_input?:{outcome:'unknown'|'failed'|'succeeded'; outcome_deviation:string; business_analysis?:string; business_revision:number} }
