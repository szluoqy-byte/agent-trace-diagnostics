import type {DiagnosisMode} from '../../types'

export type Pause='inspection'|'diagnosis'|'discovery'
export type Stage=Pause|'improvement'
type Outcomes=Partial<Record<'failed'|'succeeded'|'unknown',number>>
export type Preview={agent:string;agent_name:string;agent_version:string;count:number;assessed:number;outcomes:Outcomes;revision:string;active_id?:string}
export type Step={key:Stage;status:string;children:{id:string;run_id?:string;reused:boolean}[];
  total:number;completed:number;skipped:number;failed:number;reused:number;note?:string;eligible?:number;adopted?:number;blocked?:number;
  assessments?:Record<string,number>;roots?:number;raw?:number;last_error?:string}
export type Issue={issue_key:string;label:string;priority:string;member_count:number}
export type FullTask=Omit<Preview,'revision'|'active_id'>&{
  id:string;name:string;model:string;model_connection_id?:string;prompt_language:'zh'|'en';diagnosis_mode:DiagnosisMode
  steps:Step[];pauses:Pause[];stage:number;status:string;error?:string;restart_required?:boolean;issues:Issue[];selected:string[];advice_limit:number
  suggestions:{issue_key:string;change:string;verification:string;task_id:string}[]
  assessments?:{task_id:string;trace_id:string;title:string;status:string;outcome:string}[]
  adoptions:{trace_id:string;title:string;accepted:string;analysis:string;undone:number;current:boolean}[]
}
