import {ArrowRight, Bot, CircleAlert, ListTree, Wrench} from 'lucide-react'
import type {Evidence} from '../../types'
import {durationLabel} from './CallTimeline'
import {callCategory,callIssue,primaryCall,type CallFilter,type ExecutionSummary} from './TraceRecordCategories'

export default function ExecutionSummaryPanel({data,onJump,onFilter,indexed=false,standalone=false}: {
  data:ExecutionSummary; indexed?:boolean; standalone?:boolean; onJump:(e:Evidence)=>void; onFilter:(filter:CallFilter)=>void
}) {
  const calls = data.calls.map((call,index)=>({...call,number:index+1,issue:callIssue(call)}))
  const issues = calls.filter(call=>call.issue)
  const items = [
    indexed ? {id:'primary' as const,label:'主要调用',icon:ListTree,count:calls.filter(primaryCall).length} : {id:'all' as const,label:'全部调用',icon:ListTree,count:calls.length},
    {id:'model',label:'模型调用',icon:Bot,count:calls.filter(call=>callCategory(call.kind)==='model').length},
    {id:'tool',label:'工具调用',icon:Wrench,count:calls.filter(call=>callCategory(call.kind)==='tool').length},
    {id:'issue',label:'异常调用',icon:CircleAlert,count:issues.length},
  ] as const
  return <section className="trace-execution-summary" aria-label="执行概况">
    <div className="trace-preview-heading">{standalone ? <h2>执行概况</h2> : <h3>执行概况</h3>}
      {indexed ? <button type="button" className="text-button" onClick={()=>onFilter('all')}>全部 {calls.length} 条记录<ArrowRight size={15}/></button> : null}
    </div>
    <div className="trace-call-counts">
      {items.map(({id,label,icon:Icon,count})=><button key={id} type="button" disabled={!count}
        onClick={()=>onFilter(id)} className={id==='issue' && count ? 'has-issues' : ''}>
        <span><Icon size={16} aria-hidden="true"/>{label}</span><strong>{count}</strong>
      </button>)}
    </div>
    {issues.slice(0,3).map(call=><button key={call.span_id} className="trace-issue-link" type="button"
      onClick={()=>onJump({span_id:call.span_id,quote:''})}>
      <span className="trace-issue-label">{call.issue}</span>
      <span>调用 #{call.number}</span>
      <strong>{call.title}</strong>
      <small>{call.duration_us!=null ? durationLabel(call.duration_us) : ''}</small>
      <ArrowRight size={16} aria-hidden="true"/>
    </button>)}
    {issues.length>3 ? <button type="button" className="text-button" onClick={()=>onFilter('issue')}>
      查看全部 {issues.length} 个异常调用
    </button> : null}
  </section>
}
