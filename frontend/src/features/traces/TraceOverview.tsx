import {useState} from 'react'
import {ArrowRight,Flag,ScanSearch,UserRoundCheck} from 'lucide-react'
import type {Evidence,Job,ProcessQuality,QualityFinding,Report,Trace} from '../../types'
import {uiText} from '../../branding'
import {useResource} from '../../workspace'
import GDEClawPreview from './GDEClawPreview'
import ExecutionSummaryPanel from './ExecutionSummaryPanel'
import {eventLabel,type CallFilter,type ExecutionSummary} from './TraceRecordCategories'

function isPacket(quote:string) {
  return /^(?:\s*[\[{]|\/data\/)/m.test(quote)
}

function keyEvidence(report:Report,step:number|null,reviewed:boolean) {
  if (step==null) return []
  const synthesis = report.synthesis?.status === 'completed' ? report.synthesis : null
  const triggers = (report.triggers ?? []).filter(trigger=>trigger.step===step)
  const candidates = synthesis ? synthesis.evidence ?? [] : [
    ...triggers.flatMap(trigger=>[trigger.commitment,trigger.reference]),
    ...(report.evidence ?? []),
  ]
  const byStep = new Map<number,Evidence>()
  for (const item of candidates) {
    if (item?.step==null || reviewed && item.step!==step || !item.quote?.trim()) continue
    if (!(item.original_matched ?? (item.source_kind==='original' && item.matched))) continue
    const previous = byStep.get(item.step)
    if (!previous || isPacket(previous.quote) && !isPacket(item.quote)) byStep.set(item.step,item)
  }
  const steps = [...byStep.keys()].sort((a,b)=>Number(b===step)-Number(a===step)).slice(0,3)
  return steps.sort((a,b)=>a-b).map(number=>({number,item:byStep.get(number)!}))
}

function BriefText({text,limit=200}: {text:string; limit?:number}) {
  const [expanded,setExpanded] = useState(false)
  if (text.length<=limit) return <p>{text}</p>
  const prefix = text.slice(0,limit)
  const boundary = Math.max(prefix.lastIndexOf('。'),prefix.lastIndexOf('. '),prefix.lastIndexOf('\n'))
  const preview = boundary>limit/3 ? prefix.slice(0,boundary+1) : prefix+'…'
  return <p>{expanded ? text : preview}{' '}
    <button type="button" className="text-button" aria-expanded={expanded} onClick={()=>setExpanded(!expanded)}>
      {expanded ? '收起' : '展开全文'}
    </button>
  </p>
}

function FindingPreview({item,onJump}: {item?:QualityFinding; onJump:(e:Evidence)=>void}) {
  if (!item) return null
  const source = item.evidence[0]
  return <div className="trace-finding-preview">
    <BriefText text={item.reason} limit={130}/>
    {source ? <button type="button" className="text-button" onClick={()=>onJump({span_id:source.span_id,step:source.step,quote:''})}>
      调用 #{source.call_number} · {source.title} <ArrowRight size={15} aria-hidden="true"/>
    </button> : null}
  </div>
}

function QualityOverview({quality,onJump}: {quality:ProcessQuality; onJump:(e:Evidence)=>void}) {
  const {efficiency,recovery} = quality
  const delivery = efficiency.coverage?.delivery
  const source = efficiency.delivery?.evidence
  const efficiencyNote = delivery==='missing' ? '未能从记录核验最终交付，暂无法评估执行效率。'
    : !efficiency.tool_calls ? '未采集到工具调用。'
    : !efficiency.assessed_calls ? '暂未获得可核验的调用评估。'
    : efficiency.findings.length ? `发现 ${efficiency.findings.length} 项可避免的调用。`
    : '已评估的调用中未发现明确可避免的调用。'
  const recoveryNote = recovery.status==='not_applicable' ? '未记录工具异常。'
    : !recovery.assessed_errors ? '暂无可核验的异常恢复结论。'
    : `已评估 ${recovery.assessed_errors} / ${recovery.error_calls} 次工具异常。`
  const appropriate = recovery.assessments.filter(item=>item.verdict==='appropriate').length
  const needsImprovement = recovery.assessments.filter(item=>item.verdict==='needs_improvement').length
  return <div className="trace-quality-overview">
    <section>
      <h3>最终交付</h3>
      <p>{delivery==='available' ? '已识别交付记录' : delivery==='partial' ? '仅能核验部分内容' : delivery==='missing' ? '未能核验' : '未记录核验状态'}</p>
      {source ? <button type="button" className="text-button" onClick={()=>onJump({span_id:source.span_id,step:source.step,quote:''})}>
        {delivery==='missing' ? '查看相关调用' : '查看交付来源'} <ArrowRight size={15} aria-hidden="true"/>
      </button> : null}
    </section>
    <section>
      <h3>执行效率</h3>
      <p>{efficiencyNote}</p>
      {efficiency.tool_calls > 0 ? <small>已评估 {efficiency.assessed_calls} / {efficiency.tool_calls} 次调用</small> : null}
      <FindingPreview item={efficiency.findings[0]} onJump={onJump}/>
    </section>
    <section><h3>异常恢复</h3><p>{recoveryNote}</p>
      {appropriate || needsImprovement ? <small>恢复合理 {appropriate} 次 · 可改进 {needsImprovement} 次</small> : null}
      <FindingPreview item={recovery.assessments.find(item=>item.verdict==='needs_improvement')} onJump={onJump}/>
    </section>
  </div>
}

export default function TraceOverview({trace,job,critical,onJump,onAnalysis,onReview,onFilter}: {
  trace:Trace; job:Job|null; critical:number|null; onJump:(e:Evidence)=>void
  onAnalysis:()=>void; onReview?:()=>void; onFilter?:(category:CallFilter)=>void
}) {
  const {gdeclaw,deepagent,otel} = trace.data
  const {data,error,loading} = useResource<ExecutionSummary>(onFilter && (gdeclaw || deepagent || otel)
    ? '/traces/'+trace.id+'/execution?summary=true' : null)
  const sources = new Map(data?.message_sources.filter(item=>item.primary).map(item=>[item.step,item]))
  const calls = new Map(data?.calls.map(call=>[call.span_id,call]))
  const keySource = critical!=null ? sources.get(critical) : undefined
  const keyName = keySource ? calls.get(keySource.span_id)?.title : trace.data.messages.find(m=>m.step===critical)?.name
  const report = job?.result
  const complete = job?.status==='completed'
  const review = job?.reviews?.[0]?.data
  const rejected = review?.decision==='rejected'
  const quality = complete ? report?.process_quality : undefined
  const synthesis = report?.synthesis?.status==='completed' ? report.synthesis : undefined
  const summary = complete
    ? review ? review.summary || (rejected ? '人工复核已驳回本次诊断结论。' : '') : uiText(synthesis?.summary || report?.attribution?.summary)
    : ''
  const indexed = !!gdeclaw?.archive?.indexed
  const roots = data?.calls.filter(call=>call.kind==='AGENT') ?? []
  const showExecution = (indexed || !!deepagent) && !job
  const title = showExecution ? '执行概况' : quality ? '过程评估概览' : complete ? '关键结论' : '分析状态'
  const evidence = report && complete && !rejected ? keyEvidence(report,critical,!!review) : []
  const analyzedAcceptance = complete ? job?.business_input?.outcome_deviation ?? report?.outcome_deviation : undefined
  const acceptance = complete ? analyzedAcceptance : trace.data.outcome_deviation
  const reviewLabel = rejected ? '已驳回' : review ? '已复核' : job?.review_status==='waived' ? '免复核' : '待人工复核'
  const legacy = complete && !quality && report?.schema_version!==2
  return <div className="trace-overview-grid">
    <section className="panel trace-overview-primary" aria-label={title}>
      <div className="trace-overview-body">
        {!showExecution ? <div className="trace-overview-title"><h2>{title}</h2>
          {job ? <button type="button" className="text-button trace-view-analysis" onClick={onAnalysis}>
            {quality ? '查看评估详情' : '查看分析详情'} <ArrowRight size={16} aria-hidden="true"/>
          </button> : null}
        </div> : null}
        {critical!=null && complete && !quality && !rejected ? <button type="button" className="trace-key-step"
          onClick={()=>onJump({step:critical,quote:''})}>
          <Flag size={18} aria-hidden="true"/><span>关键失败步骤 <strong>#{critical}</strong></span>
          <strong>{keyName}</strong><ArrowRight size={18} aria-hidden="true"/>
        </button> : null}
        {showExecution ? null : quality ? <QualityOverview quality={quality} onJump={onJump}/>
          : summary ? <div className="trace-overview-verdict"><BriefText text={summary} limit={145}/></div>
          : <div className="trace-overview-empty">
            <ScanSearch size={24} aria-hidden="true"/>
            <p>{job?.status==='failed' ? uiText(job.error) || '本次分析未完成。' : legacy ? '历史报告可在分析详情中查看。'
              : complete ? '本次分析没有可展示的结论。' : job ? '分析完成后将在这里展示结果。' : '该轨迹尚未分析。'}</p>
          </div>}
        {evidence.length ? <section className="trace-overview-evidence">
            <h3>关键证据</h3>
            <ol>{evidence.map(({number,item})=>{
              const source = sources.get(number)
              const call = source && calls.get(source.span_id)
              const label = eventLabel(source)
              const text = call && isPacket(item.quote) ? call.title : item.quote
              return <li key={number}>
                <button type="button" onClick={()=>onJump(item)}>
                  <span className="trace-evidence-step">#{number}</span>
                  <span>{label ? <strong>{label}</strong> : null}
                    <span className="trace-evidence-quote">{text}</span>
                  </span>
                  <ArrowRight size={16} aria-hidden="true"/>
                </button>
              </li>
            })}</ol>
        </section> : null}
        {loading ? <p role="status" className="muted">正在读取执行概况…</p> : null}
        {error && onFilter ? <button type="button" className="text-button" onClick={()=>onFilter('all')}>概况读取失败，查看执行记录</button> : null}
        {data?.calls.length && onFilter ? <ExecutionSummaryPanel standalone={showExecution} indexed={indexed} data={data} onJump={onJump} onFilter={onFilter}/> : null}
        {roots.filter(root=>root.facts?.entry).map(root=><section className="trace-reply-preview" key={root.span_id}>
          <div className="trace-preview-heading">
            <h3>Agent 输出{root.facts?.truncated ? '（节选）' : ''}</h3>
            <button type="button" className="text-button" onClick={()=>onJump({span_id:root.span_id,quote:''})}>
              查看调用 <ArrowRight size={15}/></button>
          </div>
          {root.facts?.reply ? <BriefText text={root.facts.reply} limit={380}/> :
            <p className="muted">该 Agent 没有记录可展示的回复正文。</p>}
        </section>)}
        {indexed && roots.length===1 ? <GDEClawPreview traceId={trace.id} spanId={roots[0].span_id} replyOnly
          onStep={step=>onJump({step,quote:''})}/> : null}
      </div>
    </section>
    <aside className="panel trace-overview-context" aria-label="任务与复核">
      {complete && !quality && !legacy && report?.attribution ? <section className="trace-review-state">
        <h3>复核状态</h3>
        <span className={`status-tag${!rejected && (review || job?.review_status==='waived') ? ' green' : ''}`}>{reviewLabel}</span>
        {onReview ? <button type="button" className={review || job?.review_status==='waived' ? 'secondary small' : 'primary small'} onClick={onReview}>
          <UserRoundCheck size={17} aria-hidden="true"/>{review ? '再次复核' : '人工复核'}
        </button> : null}
      </section> : null}
      <section><h3>任务要求</h3><BriefText text={trace.data.task_description.trim() || '未记录任务要求。'} limit={240}/></section>
      {data?.calls.filter(root=>(root.facts?.entry || root.kind==='API') && root.facts?.files?.length).map(root=><section key={root.span_id}>
        <h3>输入附件</h3>{root.facts?.files?.map((name,i)=><p key={i}>{name}</p>)}
      </section>)}
      {showExecution ? <section><h3>业务验收</h3><p>{trace.data.outcome==='unknown'
        ? '对照任务要求和执行输出，补充业务结果后即可分析。执行中的报错不一定代表任务失败。'
        : '已记录业务结果，可从轨迹库发起分析。'}</p></section> : null}
      {acceptance?.trim() ? <section><h3>{analyzedAcceptance!=null ? '分析时的验收说明' : '业务验收说明'}</h3><BriefText text={acceptance}/></section> : null}
    </aside>
  </div>
}
