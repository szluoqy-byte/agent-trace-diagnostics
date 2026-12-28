import type {AgentOption} from '../../workspace'
import type {ReviewReason} from '../../types'
import type {LibrarySelection} from '../traces/libraryState'
import type {AdviceRef} from '../discovery/navigation'
import {businessOutcomes} from '../traces/libraryState'
import {suggestionLabels,type Outcome} from '../inspections/inspections'

export type TrackedIssue = {
  discovery_id:string|null;agent_name:string;agent:string;priority:'high'|'medium'|'low';member_count:number
  advice?:AdviceRef|null;needs_refresh?:boolean;source_version?:string
  key:string;label:string;count:number;previous:number;observed:number;previous_observed:number;followed:boolean}
export type Occurrence = {key:string;label:string;detail:string;source:string;step?:number|null;raw?:boolean}
export type RecordRow = LibrarySelection & {
  outcome:Outcome;agent:string;agent_name:string;analysis:string;goal:string;actual:string;finding:string;missing:string
  inspection_id:string|null;inspection_decision?:string|null;suggestion:Outcome|null;conflict:boolean;adopted:boolean
  job_id:string|null;discovery_id?:string;summary:string;category:string;layer:string|null;notes:ReviewReason[];issues:Occurrence[]
  raw_observations?:number;decision:string|null;step:number|null;eligible:boolean;conclusion_source:string;covered:boolean
  metrics:Partial<Record<MetricKey,number>>
}
export const measureNames={duration_ms:'执行耗时',tokens:'Token 用量',tools:'工具调用',efficiency:'工具效率',recovery:'异常恢复'}
export type MetricKey=keyof typeof measureNames
type Measurement={value:number|null;count:number}
export type VersionView={
  name:string;agent_version:string;rows:RecordRow[]
  stats:{total:number;failed:number;succeeded:number;unknown:number;success_rate:number|null;covered:number
    suggestions:Partial<Record<Outcome,number>>;metrics:Record<MetricKey,Measurement>}
}
export type Pair={current:string;baseline:string;basis:'case_key'|'task_key'|'goal_key'}
export type Standard={standard:string;revision:number}
export type CallEvidence = {
  step:number|null;marker?:string;span_id:string|null;parent_step:number|null;parent_exit:string;concurrent:boolean
  recovered:boolean;return_step:number|null
}
export type EventStats = {
  members:{id:string;count:number;recovered:boolean;events:CallEvidence[]}[]
  count:number;calls:number;exposed:number;exposed_failed:number;exposed_succeeded:number
  failed:number;succeeded:number;unknown:number;failure_rate:number|null;recovered:number
}
export type ExecutionSignal = {
  key:string;label:string;op:string;check:string;current:EventStats;baseline:EventStats|null
  followed:boolean;review?:{reason:string;issue_key?:string;roles?:Record<string,string>}
}
export type TrackingReport = {
  signals?:ExecutionSignal[]
  current:VersionView;baseline:VersionView|null;agents:AgentOption[];origin?:AgentOption[]|null;agent:string;issues:TrackedIssue[];standard:Standard|null
  comparison:{overlap:number;comparable:boolean;reasons:string[];pairs:Pair[]}|null
}
export type Panel='standard'|'metrics'|'import'
export type Detail={row:RecordRow;previous?:RecordRow;fromBaseline?:boolean;basis?:Pair['basis']}
export const pairLabels={case_key:'用例编号一致',task_key:'任务编号一致',goal_key:'任务要求一致'}
export const rate=(value:number|null)=>value==null?'—':value+'%'
export function measure(key:MetricKey,value?:number|null){
  if(value==null)return '—'
  if(key==='duration_ms')return value<1000?Math.round(value)+' ms':(value/1000).toFixed(1)+' 秒'
  if(key==='tokens')return Math.round(value).toLocaleString('zh-CN')
  return key==='tools'?value+' 次':value+'%'
}

export function scopeTitle(version:VersionView){
  return version.name
}
export function taskLabel(row:RecordRow){
  return row.goal||row.title
}
export function topic(row:RecordRow,signal?:string){
  const issue=signal?row.issues.find(i=>i.key===signal):undefined
  if(issue)return issue
  if(row.issues.some(i=>i.raw)||(!row.eligible&&row.raw_observations&&row.issues.length))return {
    source:row.eligible?'诊断与原文':'原始轨迹',detail:row.issues.map(i=>i.label).join('、')}
  if(row.notes.length&&!(row.eligible&&row.summary))return {source:'归因核验',detail:row.notes[0].message}
  if(row.inspection_decision==='deferred'&&row.finding)return {source:'已暂缓',detail:row.finding}
  if(row.summary)return {source:row.conclusion_source,detail:row.summary}
  if(row.analysis)return {source:row.adopted?'已采纳':'业务分析',detail:row.analysis}
  if(row.suggestion==='succeeded'&&row.actual&&!row.conflict)return {source:'建议成功',detail:row.actual}
  if(row.finding)return {source:row.conflict?'结果冲突':row.suggestion?suggestionLabels[row.suggestion]:'质检发现',
    detail:row.missing||row.finding}
  if(row.decision==='rejected')return {source:'已驳回',detail:'原诊断已驳回，请核对轨迹或重新分析。'}
  if(row.linear_error)return {source:'记录受限',detail:row.linear_error}
  return row.outcome==='unknown'?{source:'未判定',detail:'可补充业务结果或发起结果质检。'}:
    {source:'业务记录',detail:'已有结果标签，尚无分析说明。'}
}

// Rank candidates only inside the same Agent. This never affects release pairing or counts.
function tokens(value:string){
  return new Set(value.toLowerCase().match(/[a-z0-9]{2,}|[\u3400-\u9fff]/g)??[])
}
export function contrastCases(row:RecordRow,version:VersionView){
  if(row.outcome==='unknown'||row.agent==='unknown')return []
  const origin=tokens(row.goal)
  return version.rows.filter(r=>r.agent===row.agent&&r.outcome!=='unknown'&&r.outcome!==row.outcome).map(candidate=>{
    const other=tokens(candidate.goal)
    let shared=0
    for(const word of other)if(origin.has(word))shared++
    return {candidate,score:shared/Math.max(1,origin.size+other.size-shared)}
  }).sort((a,b)=>b.score-a.score).map(x=>x.candidate)
}

export function change(current:VersionView['stats'],previous:VersionView['stats']){
  const currentKnown=current.succeeded+current.failed,previousKnown=previous.succeeded+previous.failed
  if(!currentKnown||!previousKnown)return '—'
  const diff=Number(((current.succeeded/currentKnown-previous.succeeded/previousKnown)*100).toFixed(1))
  return diff===0?'持平':(diff>0?'+':'')+diff+' 个百分点'
}

export const transitions={resolved:'失败转成功',regressed:'成功转失败',failed:'持续失败',succeeded:'持续成功',unknown:'结果未齐'}

function transition(before:RecordRow,after:RecordRow):keyof typeof transitions{
  if(before.outcome==='unknown'||after.outcome==='unknown')return 'unknown'
  if(before.outcome===after.outcome)return before.outcome
  return after.outcome==='failed'?'regressed':'resolved'
}

export function pairedRows({current,baseline,comparison}:TrackingReport,issue?:string|null){
  if(!baseline||!comparison?.comparable)return []
  const before=new Map(baseline.rows.map(r=>[r.id,r])),after=new Map(current.rows.map(r=>[r.id,r]))
  return comparison.pairs.flatMap(p=>{
    const row=after.get(p.current),previous=before.get(p.baseline)
    if(!row||!previous||issue&&![...row.issues,...previous.issues].some(i=>i.key===issue))return []
    return [{row,previous,basis:p.basis,key:transition(previous,row)}]
  })
}

// Only compare paired executions. Business improvement alone cannot certify a root-cause fix.
export function verification(report:TrackingReport,issue:TrackedIssue){
  if(!report.comparison?.comparable)return ''
  const hit=(r:RecordRow)=>r.issues.some(item=>item.key===issue.key)
  let repeated=0, improved=0, other=0, uncertain=0, incoming=0
  for(const {row,previous} of pairedRows(report,issue.key)){
    if(!hit(previous))incoming++
    else if(hit(row))repeated++
    else if(previous.outcome==='failed'&&row.outcome==='succeeded')improved++
    else if(row.outcome==='failed'&&row.issues.length)other++
    else uncertain++
  }
  const unmatched=Math.max(0,issue.previous-repeated-improved-other-uncertain)
  const facts=[repeated&&repeated+' 组复现',improved&&improved+' 组转成功',other&&other+' 组失败并命中其他问题',
    uncertain&&uncertain+' 组尚未确认是否复现',unmatched&&unmatched+' 条基准轨迹未配对',
    incoming&&incoming+' 组仅当前版本命中'].filter(Boolean)
  return facts.length?facts.join('，')+'。':'没有命中该问题的配对用例，无法验证是否复现。'
}

export function pairSummary(report:TrackingReport){
  if(!report.baseline||!report.comparison?.comparable)return null
  const pairs=pairedRows(report)
  const counts={resolved:0,regressed:0,succeeded:0,failed:0,unknown:0}
  for(const pair of pairs)counts[pair.key]++
  const matched=pairs.length-counts.unknown
  const success=(extra:number)=>rate(matched?Number(((counts.succeeded+extra)*100/matched).toFixed(1)):null)
  return {...counts,total:pairs.length,matched,before:success(counts.regressed),after:success(counts.resolved)}
}

export function summaryText(report:TrackingReport){
  const {current,baseline,comparison}=report
  const s=current.stats
  if(baseline&&comparison){
    if(!comparison.comparable)return comparison.reasons[0]+'。仅并列展示样本。'
    const p=pairSummary(report)!
    const summary=p.matched?'同例成功率 '+p.before+' → '+p.after+'。'+
      p.resolved+' 组失败转成功，'+p.regressed+' 组成功转失败，'+p.failed+' 组持续失败，'+p.succeeded+' 组持续成功。':''
    return '唯一配对 '+p.total+' 组，双方已判定 '+p.matched+' 组。'+summary+(p.unknown?p.unknown+' 组结果未齐。':'')
  }
  if(!s.total)return '还没有轨迹。导入轨迹后即可查看该 Agent 版本的业务表现。'
  const proposed=Object.entries(s.suggestions).map(([k,n])=>suggestionLabels[k as Outcome]+' '+n+' 条')
  if(s.unknown&&proposed.length)return '未判定的 '+s.unknown+' 条中，'+proposed.join('、')+'。采纳前不计入成功率。'
  if(s.unknown)return '还有 '+s.unknown+' 条轨迹没有业务判定。先核对业务结果，再评估变化。'
  if(current.rows.some(r=>r.outcome==='failed'&&!r.job_id&&!r.linear_error)){
    return '可直接从原始轨迹挖掘共性问题，需定位失败原因时再发起轨迹诊断。'
  }
  const remaining=current.rows.filter(r=>r.eligible&&!r.discovery_id).length
  const checks=current.rows.filter(r=>r.notes.length).length
  if(remaining)return '有 '+remaining+' 条失败诊断可参与归组。'+(checks?'待复核的诊断只要有关键步骤原文支持，也可纳入。':'完成共性挖掘后，可生成改进建议或与历史问题对照。')
  if(checks)return '有 '+checks+' 条归因待复核，可查看具体原因并核对步骤原文。'
  if(!current.agent_version)return '在轨迹库标注版本后，即可对比不同版本的表现。'
  const versions=report.agents.find(a=>a.key===report.agent)?.versions??[]
  return report.agent!=='unknown'&&versions.some(v=>v.name&&v.name!==current.agent_version)?
    '选择对比版本，逐例核对改善与回退。':'导入同一 Agent 的其他版本轨迹后，可逐例对比改善与回退。'
}

export function reportMarkdown(report:TrackingReport){
  const {current,baseline,comparison}=report
  const clean=(s:string)=>s.replace(/[\r\n]+/g,' ').replace(/[\\|*_<>#\u005B\u005D]/g,'\\$&')
  const title=report.agents.find(a=>a.key===report.agent)?.name??'当前 Agent'
  const pairs=pairedRows(report)
  const regressed=pairs.filter(item=>item.key==='regressed')
  const lines=['# 质量看板 · '+clean(title),'',clean(scopeTitle(current))+
    (baseline?'，对比基准为 '+clean(scopeTitle(baseline)):'')+'。', '',clean(summaryText(report)),
    ...(comparison?.reasons.slice(1).map(r=>'- '+r)??[]), '',
    '成功率按已判定业务结果计算。共性挖掘复用有效诊断并分析原始轨迹，每个问题按轨迹去重。未分析不代表已解决。']
  if(regressed.length){
    lines.push('','## 优先核对的回退用例','','| 任务要求 | 基准交付或分析 | 当前版本交付或分析 | 当前版本证据 |','| --- | --- | --- | --- |',
      ...regressed.map(({row,previous})=>'| '+[
        taskLabel(row),previous.analysis||previous.actual||topic(previous).detail,
        row.analysis||row.actual||topic(row).detail,
        row.title+(row.step!=null?' · #'+row.step:'')+(row.summary?' · '+row.summary:''),
      ].map(clean).join(' | ')+' |'))
  }
  if(report.signals?.length){
    const observed=(s:EventStats|null)=>s?s.exposed?s.count+' / '+s.exposed:'无同类调用':'—'
    lines.push('','## 重复现象','','按执行去重，一条执行可以命中多种现象。相同事件不能证明共同原因。','',
      '| 执行现象 | 当前命中 / 同类调用执行 | 基准命中 / 同类调用执行 | 异常调用 | 同参再调有返回 | 业务失败 / 成功 / 未判定 |',
      '| --- | ---: | ---: | ---: | ---: | --- |',
      ...report.signals.map(({op,label,current:s,baseline:b})=>'| '+[clean(op+' · '+label),observed(s),observed(b),
        s.calls,s.recovered,[s.failed,s.succeeded,s.unknown].join(' / ')].join(' | ')+' |'))
  }
  const checks=current.rows.filter(r=>r.notes.length)
  if(checks.length){
    lines.push('','## 需要核对的归因','',...checks.map(row=>'- '+clean(row.title)+' · '+
      row.notes.map(note=>clean(note.message)).join(' ')))
  }
  lines.push('',
    '## 挖掘问题','','| Agent | 问题 | 问题类型 | 当前版本命中 / 已比对 | 基准命中 / 已比对 | 问题编号 |','| --- | --- | --- | ---: | ---: | --- |',
    ...report.issues.map(i=>'| '+clean(i.agent_name)+' | '+clean(i.label)+' | '+(!i.count&&!i.previous?'历史关注':(i.count||i.previous)>1?'共性问题':'单例')+' | '+(i.observed?i.count+' / '+i.observed:'未分析')+' | '+
      (baseline?i.previous_observed?i.previous+' / '+i.previous_observed:'未分析':'—')+' | '+clean(i.key)+' |'))
  if(!report.issues.length)lines.push('','没有已归组的挖掘问题。')
  if(report.issues.length&&comparison?.comparable){
    lines.push('','## 问题复测','',...report.issues.map(i=>'- '+clean(i.label)+' · '+verification(report,i)))
  }
  for(const scope of [current,baseline]){
    if(!scope)continue
    const s=scope.stats
    lines.push('','## '+(scope===current?'当前版本':'对比基准')+' · '+clean(scopeTitle(scope)),'',
      '共 '+s.total+' 条，成功 '+s.succeeded+' 条，失败 '+s.failed+' 条，未判定 '+s.unknown+' 条。已判定成功率 '+rate(s.success_rate)+'。','',
      ...Object.entries(s.metrics).map(([k,m])=>'- '+measureNames[k as MetricKey]+'均值 '+measure(k as MetricKey,m.value)+'（'+m.count+' 条有记录）'),
      '', '| 轨迹 | Agent | 任务要求 | 业务结果 | 挖掘问题 | 证据摘要 |','| --- | --- | --- | --- | --- | --- |',
      ...scope.rows.map(row=>'| '+[row.title,row.agent_name,row.goal,businessOutcomes[row.outcome],row.issues.map(i=>i.label).join('、'),
        topic(row).source+' · '+topic(row).detail].map(clean).join(' | ')+' |'))
  }
  if(pairs.length){
    lines.push('','## 逐例对比','','| 任务要求 | 变化 | 基准 | 当前版本 | 配对依据 |','| --- | --- | --- | --- | --- |',
      ...pairs.map(({previous,row,key,basis})=>'| '+clean(taskLabel(row))+' | '+transitions[key]+' | '+
        clean(previous.title)+' · '+businessOutcomes[previous.outcome]+' | '+clean(row.title)+' · '+businessOutcomes[row.outcome]+' | '+pairLabels[basis]+' |'))
  }
  return lines.join('\n')+'\n'
}

export function exportReport(report:TrackingReport){
  const {current}=report
  const url=URL.createObjectURL(new Blob([reportMarkdown(report)],{type:'text/markdown;charset=utf-8'}))
  const link=document.createElement('a')
  link.href=url
  link.download='质量看板-'+current.name.replace(/[\\/:*?"<>|]/g,'-')+'.md'
  link.click()
  window.setTimeout(()=>URL.revokeObjectURL(url),1000)
}
