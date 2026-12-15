import { useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react'
import {ArrowRight,ChevronDown,Search} from 'lucide-react'
import type { Evidence, Message, OTelProvenance, OTelSpan } from '../../types'
import GDEClawPreview from './GDEClawPreview'
import GDEClawPacket from './GDEClawPacket'
import GDEClawPerformance from './GDEClawPerformance'
import { revealTraceItem } from './revealTraceItem'
import {callIssue,eventLabel,TraceRecordCategories,type CallSummary,type StepSource,type TraceCategory} from './TraceRecordCategories'

import TracePagination,{PAGE_SIZE} from './TracePagination'
const roles:Record<string,string> = {user:'用户消息',system:'系统消息',assistant:'助手消息',tool:'工具记录'}

function excerpt(content:string) {
  const text = content.trimStart().slice(0,160).replace(/\s+/g,' ')
  return text.startsWith('{') || text.startsWith('[{') ? '' : text
}

function MessageSources({message, spans}: {message:Message; spans:Map<string,OTelSpan>}) {
  const [open, setOpen] = useState(false)
  return <details className="otel-message-source" onToggle={event => setOpen(event.currentTarget.open)}><summary>OTel 来源 · {message.source_refs?.length} 处</summary>{open ? message.source_refs?.map((ref, i) => {
    const record = spans.get(ref.span_id.toLowerCase())
    return <div key={i}><dl><dt>Trace ID</dt><dd>{ref.trace_id}</dd><dt>Span ID</dt><dd>{ref.span_id}</dd><dt>消息位置</dt><dd>{ref.attribute}{ref.message_index != null ? `[${ref.message_index}]` : ''}</dd></dl>{record ? <><small>{record.location}</small><pre aria-label={`原始 span ${ref.span_id}`}>{JSON.stringify(record, null, 2)}</pre></> : <p className="muted">原始 span 未保存</p>}</div>
  }) : null}</details>
}

interface Props {
  messages: Message[]
  criticalStep: number | null
  selection: Evidence | null
  otel?: OTelProvenance | null
  gdeclaw?: boolean
  gdeclawArchiveId?:string
  performanceTraceId?: string
  performanceSteps?: ReadonlySet<number>
  deepCalls?:ReadonlyMap<string,CallSummary & {number:number}>
  sourceCalls?: ReadonlyMap<number, string>
  sources?:ReadonlyMap<number,StepSource>
  callCategories?: ReadonlyMap<string, Exclude<TraceCategory,'all'>>
  deliveryStep?:number|null
  onOpenCall?: (spanId: string, step:number) => void
  onFocusSpan?: (spanId?:string)=>void
}
export default function TraceViewer({messages, criticalStep, selection, otel, gdeclaw, gdeclawArchiveId,
  performanceTraceId, performanceSteps, deepCalls, sourceCalls, sources, callCategories, deliveryStep, onOpenCall, onFocusSpan}: Props) {
  const [query, setQuery] = useState('')
  const [category, setCategory] = useState<TraceCategory>('all')
  const [keyOnly,setKeyOnly] = useState(false)
  const [selectedStep,setStep] = useState<number|null>(null)
  const [page,setPage] = useState(0)
  const [expanded, setExpanded] = useState(false)
  const viewport = useRef<HTMLDivElement>(null)
  const details = useRef<HTMLElement>(null)
  const revealed = useRef<Evidence|null>(null)
  const spans = useMemo(() => new Map(otel?.spans.map(record => [record.span.spanId.toLowerCase(), record])), [otel])
  const records = useMemo(()=>messages.map(message=>{
    const span = sourceCalls?.get(message.step)
    const kind = message.role==='user' || message.role==='system' ? 'message'
      : (span ? callCategories?.get(span) : undefined) ?? (message.role==='tool' ? 'tool' : 'other')
    const call = span ? deepCalls?.get(span) : undefined
    const label = call ? call.title : eventLabel(sources?.get(message.step))
    const detail = call ? ['调用 #'+call.number,callIssue(call),...(call.facts?.tools??[]).map(t=>t.name)].filter(Boolean).join(' · ') : ''
    return {message,kind,label,detail,call}
  }),[messages,sourceCalls,callCategories,sources,deepCalls])
  const term = query.trim().toLowerCase()
  const visible = records.filter(({message,kind,label,detail,call})=>(category==='all' || category===kind
    || category==='tool' && call?.facts?.tools?.length || category==='issue' && call?.recorded_issue || category==='delivery' && message.step===deliveryStep)
    && (!keyOnly || message.step===criticalStep) && (/^#\d+$/.test(term) ? term==='#'+message.step : !term ||
      label.toLowerCase().includes(term) || detail.toLowerCase().includes(term) || message.content.toLowerCase().includes(term) || message.name.toLowerCase().includes(term)))
  const current = visible.slice(page*PAGE_SIZE,(page+1)*PAGE_SIZE)
  const focused = current.find(({message})=>message.step===selectedStep)
    ?? current.find(({message})=>message.step===criticalStep) ?? current[0]
  const record = focused?.message
  const spanId = record && sourceCalls?.get(record.step)
  useLayoutEffect(()=>onFocusSpan?.(spanId),[onFocusSpan,spanId])
  const showPreview = record && gdeclawArchiveId && spanId && /^(message|model|tool|trace|approval)\./.test(sources?.get(record.step)?.event_type ?? '')
  const evidence = selection?.step!=null && selection.step===record?.step ? selection : null

  useEffect(() => {
    if (selection?.step==null || selection===revealed.current) return
    const index = messages.findIndex(message=>message.step===selection.step)
    if (index<0) return
    setQuery('')
    setCategory('all')
    setKeyOnly(false)
    setStep(selection.step)
    setPage(Math.floor(index / PAGE_SIZE))
    setExpanded(!!selection.quote)
  }, [selection,messages])
  useEffect(() => {
    if (!evidence || revealed.current===evidence || selectedStep!==evidence.step || query || category!=='all' || keyOnly) return
    const list = viewport.current
    const row = list?.querySelector<HTMLElement>(`[data-step="${evidence.step}"]`)
    const panel = details.current
    if (!list || !row || !panel) return
    revealed.current = evidence
    const stop = revealTraceItem(list,row,row)
    const frame = requestAnimationFrame(()=>{
      const quote = panel.querySelector('mark')
      if (quote) panel.scrollTo?.({top:panel.scrollTop + quote.getBoundingClientRect().top - panel.getBoundingClientRect().top - 20})
    })
    return ()=>{stop();cancelAnimationFrame(frame)}
  },[evidence,selectedStep,query,category,keyOnly])
  useEffect(()=>{details.current?.scrollTo?.({top:0});setExpanded(!!evidence?.quote)},[record?.step,evidence])

  function clearFilters() {
    setQuery('');setCategory('all');setKeyOnly(false);setPage(0)
  }

  function renderContent(message: Message) {
    let content = message.content
    const quote = evidence?.quote || query.trim()
    if (content.length>900 && !expanded) {
      const match = quote ? content.toLowerCase().indexOf(quote.toLowerCase()) : -1
      content = match>=0 ? (match>160 ? '…' : '') + content.slice(Math.max(0,match-160),match+quote.length+240) + '\n…'
        : content.slice(0,700) + '\n…'
    }
    const sourceStart = evidence?.start!=null && content===message.content ? Array.from(content).slice(0,evidence.start).join('').length : -1
    const index = sourceStart>=0 && content.startsWith(quote,sourceStart) ? sourceStart : content.toLowerCase().indexOf(quote.toLowerCase())
    return quote && index >= 0 ? <>{content.slice(0,index)}<mark>{content.slice(index,index + quote.length)}</mark>{content.slice(index + quote.length)}</> : content
  }
  return <section className="trace-record-split">
    <div className="trace-record-list">
      <div className="trace-record-toolbar">
        <div className="trace-record-search"><h3>诊断步骤</h3><label className="search-box">
          <Search size={16} aria-hidden="true"/><input type="search" aria-label="搜索轨迹内容" placeholder="搜索步骤或内容"
            value={query} onChange={e=>{setQuery(e.target.value);setPage(0)}}/>
        </label></div>
        <TraceRecordCategories deepagent={!!deepCalls} hasIssues={!!deepCalls && records.some(r=>r.call?.recorded_issue)} active={category} hasDelivery={deliveryStep!=null} onChange={next=>{setCategory(next);setPage(0)}}/>
        <div className="trace-record-list-meta">
          <span aria-live="polite">{visible.length} 条记录</span>
          {criticalStep!=null ? <label><input type="checkbox" checked={keyOnly}
            onChange={event=>{setKeyOnly(event.target.checked);setPage(0)}}/>只看关键步骤</label> : null}
        </div>
      </div>
      <div className="trace-record-rows" ref={viewport}>{current.length ? current.map(({message:m,label,detail})=>{
        const preview = detail || (label ? m.name : excerpt(m.content))
        return <button
        type="button" key={m.step} id={'step-'+m.step} data-step={m.step} aria-pressed={m.step===record?.step}
        className="trace-record-row" onClick={()=>setStep(m.step)}>
        <span className="step-number">#{m.step}</span>
        <span className="trace-record-row-text"><strong>{label || (m.name && m.name!==m.role ? m.name : roles[m.role] ?? m.role)}</strong>
          {preview ? <small>{preview}</small> : null}</span>
        {m.step===criticalStep ? <span className="critical-label">关键步骤</span> : null}
      </button>}) : <div className="empty">没有匹配的记录<button type="button" className="secondary small" onClick={clearFilters}>清除搜索和筛选</button></div>}</div>
      <TracePagination page={page} count={visible.length} onChange={next=>{setPage(next);viewport.current?.scrollTo?.({top:0})}}/>
    </div>
    <article ref={details} className="trace-record-detail" aria-label="步骤详情">
      {record ? <>
        <div className="trace-record-detail-title"><h3>步骤 #{record.step} · {focused.label || (record.name && record.name!==record.role ? record.name : roles[record.role] ?? record.role)}</h3>
          {record.step===criticalStep ? <span className="critical-label">关键步骤</span> : null}</div>
        <p className="trace-record-origin">{gdeclaw ? `原始记录 #${record.source_step.replace('gdeclaw:', '')}`
          : focused.detail ? focused.detail : record.source_refs?.length ? 'OTel GenAI' : record.source_step ? `原始记录 #${record.source_step}` : null}</p>
        {evidence?.quote && !record.content.includes(evidence.quote) ? <blockquote className="trace-record-evidence">{evidence.quote}</blockquote> : null}
        {showPreview && !evidence?.quote ? <GDEClawPreview key={spanId} traceId={gdeclawArchiveId!} spanId={spanId!} onlyStep={record.step} hasRequest={sources?.get(record.step)?.event_type==='model.call.started'}/> : null}
        <h4>{gdeclawArchiveId ? record.content.trimStart().startsWith('{') ? '事件索引' : '诊断输入' : '步骤内容'}</h4><pre>{renderContent(record)}</pre>
        {record.content.length>900 ? <button type="button" className="text-button expand-button"
          aria-expanded={expanded} onClick={()=>setExpanded(!expanded)}><ChevronDown size={13} aria-hidden="true"/>
          {expanded ? '收起内容' : '展开完整内容'}</button> : null}
        {evidence?.field_path ? <p className="muted">来源字段 <code>{evidence.field_path}</code></p> : null}
        {sourceCalls?.has(record.step) && onOpenCall ? <button type="button" className="text-button trace-record-source"
          onClick={()=>onOpenCall(sourceCalls.get(record.step)!,record.step)}>查看来源调用 <ArrowRight size={15} aria-hidden="true"/></button> : null}
        {performanceTraceId && performanceSteps?.has(record.step) ? <GDEClawPerformance key={`performance-${record.step}`} traceId={performanceTraceId} step={record.step}/> : null}
        {gdeclawArchiveId ? <GDEClawPacket key={`packet-${record.step}`} traceId={gdeclawArchiveId} steps={[record.step]}/> : null}
        {record.source_refs?.length ? <MessageSources key={`sources-${record.step}`} message={record} spans={spans}/> : null}
      </> : <p className="muted">选择一条记录查看详情。</p>}
    </article>
  </section>
}
