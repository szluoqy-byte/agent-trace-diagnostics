import {executionMainline} from './executionMainline'
import {ArrowRight, Bot, CircleAlert, ListTree, Wrench} from 'lucide-react'
import type {Evidence} from '../../types'
import {durationLabel} from './CallTimeline'
import {recordCategory,callIssue,callTitle,type CallFilter,type ExecutionSummary} from './TraceRecordCategories'

export default function ExecutionSummaryPanel({data,onJump,onFilter,standalone=false}: {
  data:ExecutionSummary; standalone?:boolean; onJump:(e:Evidence)=>void; onFilter:(filter:CallFilter)=>void
}) {
  const calls = data.calls.map((call,index)=>({...call,number:index+1,issue:callIssue(call)}))
  const issues = calls.filter(call=>call.issue)
  const deep = calls.some(call=>call.facts)
  const statusErrors = calls.filter(call=>call.facts?.status_error).length
  const highlights = []
  const seen = new Set<string>()
  const ranked = deep ? [...issues].sort((a,b)=>Number(!!b.facts?.http_status)-Number(!!a.facts?.http_status)) : issues
  for (const call of ranked) {
    const key = [call.issue,call.kind,callTitle(call)].join('|')
    if (deep && seen.has(key)) continue
    highlights.push(call)
    seen.add(key)
    if (highlights.length===3) break
  }
  const mainline = executionMainline(calls,data.message_sources)
  const items = [
    mainline.length ? {id:'primary' as const,label:'执行主线',icon:ListTree,count:mainline.length} : {id:'all' as const,label:'全部调用',icon:ListTree,count:calls.length},
    {id:'model',label:'模型调用',icon:Bot,count:calls.filter(call=>recordCategory(call)==='model').length},
    {id:'tool',label:deep ? '工具证据' : '工具调用',icon:Wrench,count:calls.reduce((n,c)=>
      n+(recordCategory(c)==='tool' ? 1 : c.facts?.tools?.length ?? 0),0)},
    {id:'issue',label:'异常调用',icon:CircleAlert,count:issues.length},
  ] as const
  return <section className="trace-execution-summary" aria-label="执行概况">
    <div className="trace-preview-heading">{standalone ? <h2>执行概况</h2> : <h3>执行概况</h3>}
      {mainline.length ? <button type="button" className="text-button" onClick={()=>onFilter('all')}>全部 {calls.length} 条记录<ArrowRight size={15}/></button> : null}
    </div>
    <div className="trace-call-counts">
      {items.map(({id,label,icon:Icon,count})=><button key={id} type="button" disabled={!count}
        onClick={()=>onFilter(id)} className={id==='issue' && count ? 'has-issues' : ''}>
        <span><Icon size={16} aria-hidden="true"/>{label}</span><strong>{count}</strong>
      </button>)}
    </div>
    {deep && issues.length>0 ? <p className="trace-signal-note">采集状态报错 {statusErrors} 条
      {issues.length>statusErrors ? '，另有 '+(issues.length-statusErrors)+' 条异常信号' : ''}。同一问题可能影响多个调用。</p> : null}
    {highlights.map(call=><button key={call.span_id} className="trace-issue-link" type="button"
      onClick={()=>onJump({span_id:call.span_id,quote:''})}>
      <span className="trace-issue-label">{call.issue}</span>
      <span>调用 #{call.number}</span>
      <strong>{callTitle(call)}{call.facts?.error ? ' · '+call.facts.error : ''}</strong>
      <small>{call.duration_us!=null ? durationLabel(call.duration_us) : ''}</small>
      <ArrowRight size={16} aria-hidden="true"/>
    </button>)}
    {issues.length>highlights.length ? <button type="button" className="text-button" onClick={()=>onFilter('issue')}>
      查看全部 {issues.length} 个异常调用
    </button> : null}
  </section>
}
