import {useEffect,useState} from 'react'
import {api} from '../../api'
import {useWorkspace} from '../../workspace'
import type {Preview} from '../improvements/improvements'

export type Mode='update'|'regroup'|'rebuild'
export type Release={agent:string;agent_version:string}
export type Request=Release & {mode?:Mode;regroup_keys?:string[]}
export type Plan={
  raw_count?:number;raw_pending?:number;diagnosis_count?:number;supplement_count?:number;supplement_pending?:number
  long_traces?:number;planned_windows?:number
  control_count?:number;base_id:string|null;mode:Mode;regroup_keys:string[];affected:number;model_count:number
  added:number;changed:number;removed:number;rebound:number;retained:number;rechecked:number
}
export function coverageLabel(plan:Plan){
  const roots=plan.diagnosis_count??0, raw=plan.raw_count??0, both=plan.supplement_count??0
  if(!both)return '复用诊断 '+roots+' 条 · 原始轨迹 '+raw+' 条'
  return '诊断与原文 '+both+' 条 · 仅原文 '+(raw-both)+' 条'+(roots>both?' · 仅诊断 '+(roots-both)+' 条':'')
}

type IssueChange={
  key:string;label:string;kind:'new'|'gone'|'promoted'|'demoted'|'updated'
  before:number;after:number;old_priority?:'high'|'medium'|'low';priority?:'high'|'medium'|'low'
  added:string[];removed:string[];changed:string[]
}
export type Publication={
  state:'current'|'history'|'pending'|'candidate'|'stale';current_id?:string|null;compare_id?:string|null
  applicable?:boolean;missing_base?:boolean
  diff?:{issues:IssueChange[];unassigned_before:number;unassigned_after:number}
}
export type ReleasePreview=Preview & {plan:Plan;activity:{active_id?:string;retry_id?:string;candidate_id?:string}}

export function useDiscoveryPreview(request?:Request):{preview?:ReleasePreview;error?:string}{
  const {version}=useWorkspace()
  const body=request?JSON.stringify({...request,include_raw:true}):undefined
  const [loaded,setLoaded]=useState<{body:string;version:number;preview?:ReleasePreview;error?:string}>()
  useEffect(()=>{
    if(!body)return
    const controller=new AbortController()
    api<ReleasePreview>('/discovery-tasks/preview',{method:'POST',headers:{'Content-Type':'application/json'},body,
      signal:controller.signal})
      .then(preview=>{if(!controller.signal.aborted)setLoaded({body,version,preview})})
      .catch(error=>{if(!controller.signal.aborted)setLoaded({body,version,error:error.message})})
    return ()=>controller.abort()
  },[body,version])
  return loaded?.body===body&&loaded?.version===version?loaded:{}
}

export function planLabel(plan:Plan){
  if(plan.mode==='rebuild')return '全量重建'
  if(plan.mode==='regroup')return '局部重新归组'
  if(!plan.base_id)return '开始共性挖掘'
  return plan.affected?'更新共性问题':'已是最新'
}

export function changes(plan:Plan){
  return [plan.added&&'新增 '+plan.added,plan.changed&&'证据变化 '+plan.changed,plan.removed&&'移除 '+plan.removed,
    plan.rebound&&'更新引用 '+plan.rebound,plan.rechecked&&'重新判断 '+plan.rechecked,plan.control_count&&'交叉核验 '+plan.control_count].filter(Boolean).join(' · ')
}

export function createLink(release:Release,mode:Mode='update',keys:string[]=[]){
  const params=new URLSearchParams({...release,mode})
  keys.forEach(key=>params.append('issue',key))
  return '#/issues/new?'+params
}
