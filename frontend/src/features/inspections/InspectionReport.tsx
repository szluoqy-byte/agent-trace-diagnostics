import {useState} from 'react'
import {CircleAlert, CircleCheck, CircleHelp, ExternalLink, Info, ShieldCheck} from 'lucide-react'
import {dateLabel,post} from '../../api'
import {Badge,reviewStatus,useWorkspace} from '../../workspace'
import type {Evidence} from '../../types'
import {businessOutcomes,isAnalyzing,openLibraryTask} from '../traces/libraryState'
import TraceOutcomeDialog from '../traces/TraceOutcomeDialog'
import {AdoptionActions,BusinessAssessment} from './BusinessAssessment'
import {adoptedCurrent,apiPath,outcomeTarget,suggestionLabels,taskLabels,verdicts,type Adoption,type Check,type Inspection,type InspectionItem} from './inspections'

const dimensions:Record<string,string>={
  intent:'用户意图', authorization:'操作授权', execution:'执行回执', delivery:'交付完整性', grounding:'答复依据',
}
const categories={
  execution_failure:'执行故障',business_risk:'业务风险',delivery_gap:'交付缺口',evidence_gap:'证据缺口',verified:'核验通过',
}
const icons={risk:CircleAlert,insufficient:CircleHelp,clear:CircleCheck}

function Coverage({inspection}:{inspection:Inspection}) {
  const {coverage,validation}=inspection
  const {repaired=0,unresolved=0,merged=0}=validation??{}
  const backgroundOnly=coverage.limited&&coverage.critical_limited===false
  return <>
    <div className="inspection-coverage">
      <h3>质检发现</h3>
      <span title="纳入检查的步骤数 / 全部步骤数">步骤 {coverage.included_steps} / {coverage.total_steps}</span>
      {backgroundOnly?<span>背景已节选{coverage.truncated_steps>0?'（'+coverage.truncated_steps+' 步）':''}</span>:
        coverage.truncated_steps>0?<span>{coverage.truncated_steps} 步仅提供节选</span>:null}
      {coverage.critical_limited?<span className="limited">关键证据不足，请核对原始轨迹</span>:
        coverage.limited&&!backgroundOnly?<span className="limited">证据覆盖有限</span>:null}
      {repaired>0?<span>已修正 {repaired} 项</span>:null}
      {merged>0?<span>同源合并后减少 {merged} 项</span>:null}
    </div>
    {!validation?.risk_unavailable&&unresolved>0?<p className="inspection-notice">
      {unresolved} 项未通过校验，请对照原始轨迹复核。
    </p>:null}
  </>
}

function statementRange(ref:Evidence,statement?:Evidence) {
  if(!statement?.original_matched||statement.step!==ref.step||ref.start==null||ref.end==null||
    statement.start==null||statement.end==null||statement.start<ref.start||statement.end>ref.end||
    statement.end<=statement.start)return null
  // Server offsets count Unicode code points, not UTF-16 code units.
  const chars=Array.from(ref.quote)
  const start=statement.start-ref.start,end=statement.end-ref.start
  if(chars.length!==ref.end-ref.start||chars.slice(start,end).join('')!==statement.quote)return null
  return {before:chars.slice(0,start).join(''),after:chars.slice(end).join(''),statement}
}

function Finding({check,onView}:{check:Check;onView:(evidence:Evidence)=>void}) {
  const Icon=icons[check.verdict]
  const verify=check.verdict!=='clear'&&typeof check.verify==='string'?check.verify.trim():''
  return <article className={'inspection-check '+check.verdict}>
    <Icon aria-hidden="true" size={20}/>
    <div>
      <h4>{check.title}</h4><span>
        {check.category?<><strong>{categories[check.category]}</strong> · </>:null}
        {dimensions[check.dimension]} · {verdicts[check.verdict]}
        {(check.merged_count??0)>1?' · 合并 '+check.merged_count+' 条同源发现':null}
      </span>
      <p>{check.reason}</p>
      {check.verdict==='clear'&&check.clarification_note?<p className="inspection-verify inspection-note">
        <strong>措辞说明</strong> {check.clarification_note}
      </p>:null}
      {verify?<p className="inspection-verify">
        <strong>{check.verdict==='insufficient'?'待核实':'复核建议'}</strong> {verify}
      </p>:null}
      {check.evidence.map((ref,index)=>{
        const range=statementRange(ref,check.statement)
        return <blockquote key={index}>
          <button className="text-button" onClick={()=>onView(range?.statement??ref)}>步骤 #{ref.step}</button>
          {range?<small>受检原话</small>:null}
          <code>{range?<>{range.before}<mark>{range.statement.quote}</mark>{range.after}</>:ref.quote}</code>
        </blockquote>
      })}
    </div>
  </article>
}

type ReportProps={taskId:string;item:InspectionItem;notes:string;setNotes:(value:string)=>void}

function Review({taskId,item,notes,setNotes}:ReportProps) {
  const {busy,action}=useWorkspace()
  const [error,setError]=useState('')
  async function save(decision:'confirmed'|'rejected'|'reset') {
    setError('')
    const result=await action(()=>post(apiPath(taskId)+'/reviews',{trace_id:item.trace_id,decision,notes:notes.trim()}),
      decision==='reset'?'已撤销本条质检复核':'已保存质检复核，业务结果保持不变',setError)
    if(result)setNotes('')
  }
  return <footer className="inspection-review">
    {item.review?<div>
      <Badge value={item.review.decision}>{reviewStatus[item.review.decision]}质检结论</Badge>
      <time>{dateLabel(item.review.created_at)}</time>
      <button className="text-button" disabled={busy} onClick={()=>void save('reset')}>撤销复核</button>
    </div>:<p><Info size={15}/>复核仅针对质检结论，不改变业务结果。</p>}
    {item.review?.notes?<p className="inspection-notes">{item.review.notes}</p>:null}
    {!item.review?<div>
      <textarea rows={2} aria-label="复核说明" placeholder="复核说明（可选）" value={notes} maxLength={5000}
        disabled={busy} onChange={event=>setNotes(event.target.value)}/>
      <button className="primary" disabled={busy} onClick={()=>void save('confirmed')}>确认质检结论</button>
      <button className="secondary" disabled={busy} onClick={()=>void save('rejected')}>驳回</button>
    </div>:null}
    {error?<p role="alert" className="error-inline">{error}</p>:null}
  </footer>
}

export default function InspectionReport({item,onView,onResume,...report}:ReportProps & {onView:(evidence?:Evidence)=>void;onResume:()=>void}) {
  const {busy}=useWorkspace()
  const [editing,setEditing]=useState(false)
  const inspection=item.result?.inspection
  const draft=inspection?.assessment
  const target=outcomeTarget(item)
  const accepted=adoptedCurrent(item)
  const known=item.current_outcome!=='unknown'
  const analyzing=isAnalyzing(item.diagnosis)
  const blocked=analyzing||item.status==='running'
  const showSummary=inspection?.summary&&!inspection.validation?.unresolved&&
    !inspection.checks.some(check=>check.reason===inspection.summary)
  const savedAnalysis=item.skipped_business_analysis||item.business_analysis
  function diagnose(adoption?:Adoption) {
    const back=new URL(location.hash.slice(1),location.origin)
    back.searchParams.set('trace',item.trace_id)
    if(['ready','pending'].includes(back.searchParams.get('filter')??''))back.searchParams.delete('filter')
    openLibraryTask(new URLSearchParams(),[adoption?{...target,outcome:adoption.outcome}:target],
      back.pathname+back.search,adoption?report.taskId:undefined)
  }
  return <section className="ws-surface inspection-report" aria-label="单条质检详情">
    <div className="inspection-scroll">
      <header>
        <h2>{item.title}</h2>
        <button className="text-button" onClick={()=>onView()}>查看轨迹<ExternalLink size={15}/></button>
      </header>
      <div className="inspection-outcome">
        <h3>{item.outdated?'当前业务结果':'业务结果'}</h3>
        <Badge value={item.current_outcome}>{businessOutcomes[item.current_outcome]}</Badge>
        <div className="ws-actions">
          <button className="text-button" disabled={busy||blocked} title={blocked?'分析完成后可编辑':undefined}
            onClick={()=>setEditing(true)}>{known?'编辑':'补充'}业务结果</button>
          {known&&!accepted?<button className="text-button" disabled={busy||analyzing||(item.current_outcome==='failed'&&!!item.linear_error)}
            title={item.current_outcome==='failed'?item.linear_error??undefined:undefined}
            onClick={()=>diagnose()}>{draft&&!item.outdated?'按原结果诊断':'新建轨迹诊断任务'}</button>:null}
        </div>
      </div>
      {accepted?<div className="inspection-adopted">
        <h3>{item.current_outcome==='failed'?'已采纳的业务结果偏差分析':'已采纳的业务结果分析'}</h3>
        <p className="inspection-notes">{item.current_business_analysis}</p>
      </div>:item.outdated?<div className="inspection-notice">
        创建任务时为{businessOutcomes[item.outcome]}，业务记录已更新。
        {item.skipped?'本次仍保留跳过记录。':item.current_business_analysis?
          item.status==='draft'||item.status==='queued'?'开始处理时将跳过此轨迹。':'后续质检会跳过此轨迹。':
          '本次质检沿用创建时的业务结果。'}
        {item.current_business_analysis?<p className="inspection-notes">{item.current_business_analysis}</p>:null}
      </div>:null}
      {item.skipped?<div className="inspection-skipped">
        <h3><ShieldCheck size={18}/>已跳过质检</h3>
        <p>{item.skip_reason||'已有业务结果分析'}，保留业务方的判断。</p>
        {savedAnalysis&&(!item.outdated||savedAnalysis!==item.current_business_analysis)?
          <blockquote><strong>跳过时的业务分析</strong><p className="inspection-notes">{savedAnalysis}</p></blockquote>:null}
      </div>:inspection?.coverage?<>
        {inspection.validation?.risk_unavailable?<p className="inspection-notice">
          风险检查未通过校验。业务建议引用的原文已单独校验，请人工复查执行过程。
        </p>:null}
        {item.acceptance_standard?<details className="inspection-standard"><summary>本次验收标准 v{item.standard_revision}</summary>
          <p>{item.acceptance_standard}</p></details>:null}
        {draft?<BusinessAssessment item={item} draft={draft} onView={onView}/>:null}
        <Coverage inspection={inspection}/>
        {showSummary?<p className="inspection-notice">{inspection.summary}</p>:null}
        {inspection.checks.map((check,index)=><Finding key={index} check={check} onView={onView}/>)}
      </>:item.status==='failed'?<p role="alert" className="error-inline">质检失败。{item.error}</p>:
        <p className="muted">{item.status==='cancelled'?'本条质检已终止。':item.status==='draft'?'启动任务后开始质检。':item.status==='running'?'正在检查轨迹…':'等待质检。'}</p>}
    </div>
    {!item.skipped&&inspection?(draft?<AdoptionActions item={item} draft={draft} diagnose={diagnose} onResume={onResume} {...report}/>:
      <Review item={item} {...report}/>):null}
    {editing?<TraceOutcomeDialog targets={[target]} onClose={()=>setEditing(false)}/>:null}
  </section>
}

export function InspectionBadge({item}:{item:InspectionItem}) {
  const verdict=item.result?.inspection.status
  const draft=item.result?.inspection.assessment
  if(item.skipped||item.status==='skipped')return <Badge value="unknown">已跳过</Badge>
  if(draft) {
    const status=draft.conflict?'insufficient':draft.outcome==='failed'?'risk':draft.outcome==='succeeded'?'clear':'insufficient'
    return <span className={'inspection-badge '+status}>{draft.conflict?'结果冲突':suggestionLabels[draft.outcome]}</span>
  }
  if(verdict)return <span className={'inspection-badge '+verdict}>{verdicts[verdict]}</span>
  return <Badge value={item.status}>{item.status==='pending'?'待质检':taskLabels[item.status]}</Badge>
}
