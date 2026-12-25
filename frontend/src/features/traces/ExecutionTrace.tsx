import {executionMainline,type MainlineRow} from './executionMainline'
import RequestContext from './RequestContext'
import {useEffect, useId, useLayoutEffect, useMemo, useRef, useState} from 'react'
import {Download} from 'lucide-react'
import type {Evidence, QualityEvidence, Trace} from '../../types'
import {playgroundLink} from '../playground/replayRequest'
import {useResource} from '../../workspace'
import CallTimeline, {durationLabel} from './CallTimeline'
import Tabs from '../../components/Tabs'
import {traceSource} from './traceSource'
import TraceViewer from './TraceViewer'
import DeepAgentDetails from './DeepAgentDetails'
import GDEClawPreview from './GDEClawPreview'
import TracePagination,{PAGE_SIZE} from './TracePagination'
import GDEClawPacket from './GDEClawPacket'
import {revealTraceItem} from './revealTraceItem'
import {callCategory,callIssue,callTitle,recordCategory,eventLabel,TraceRecordCategories,type CallFilter,type CallSummary,type StepSource,type TraceCategory} from './TraceRecordCategories'

interface Call extends CallSummary {
  status_code: string | number | null
  finish_reason: string | null
  parent_id: string | null
  start_offset_us: number | null
  end_offset_us: number | null
  depth: number
  input: unknown
  output: unknown
  raw: unknown
  has_request?:boolean
}

function canReplay(call:Call,gdeclaw:boolean) {
  if (gdeclaw || call.has_request!=null) return !!call.has_request
  return call.facts ? !!call.facts.model_request : !!call.input && callCategory(call.kind)==='model'
}

interface ExecutionView {
  calls: Call[]
  message_sources: StepSource[]
  performance_steps?: number[]
  time_origin_unix_us?: number | null
}

const timelineTab = {id:'timeline', label:'调用时序'}
const callsTab = {id:'calls', label:'调用列表'}

function capturedText(raw: unknown): string | null {
  let value = raw
  if (typeof raw === 'string') {
    try {
      value = JSON.parse(raw)
    } catch {
      return raw
    }
  }
  if (value == null) return null
  return typeof value === 'string' ? value : JSON.stringify(value, null, 2)
}

function CapturedField({label, value}: {label: string; value: unknown}) {
  const text = capturedText(value)
  return <section>
    <h3>{label}</h3>
    {text ? <pre aria-label={label}>{text}</pre> : <p className="muted">{text === null ? '未采集' : '空内容'}</p>}
  </section>
}

function CallRecord({call, stepLabel, traceId, parentTitle, steps, sources, critical, sourceType, hasArchive, indexed, onStep, onCall}: {
  traceId: string; stepLabel: string
  call: MainlineRow<Call & {number: number}>; parentTitle?: string; steps: number[]; sources:Map<number,StepSource>; critical: boolean;
  sourceType: 'gdeclaw'|'adapter'|'span'; hasArchive:boolean; indexed:boolean; onStep: (step: number) => void; onCall:(spanId:string)=>void
}) {
  const gdeclaw = sourceType==='gdeclaw'
  const opening = call.phase==='start'
  const closing = call.phase==='end'
  const outputOnly = call.phase==='output'
  const hasModelInput = canReplay(call,gdeclaw)
  const facts = call.facts
  const hasSummary = facts && (facts.error || facts.reply || facts.tools?.length || facts.requested_tools?.length ||
    facts.message_count || facts.decision || facts.files?.length)
  const hasBody = facts && [call.input,call.output].some(value=>value!=null && !['','null','""'].includes(String(value)))
  const io = <div className="execution-call-io">
    {!closing && <CapturedField label="输入" value={call.input}/>}
    {!opening && <CapturedField label="输出" value={call.output}/>}
  </div>
  const rawLabel = gdeclaw ? '原始事件' : sourceType==='adapter' ? '原始记录' : '原始 span'
  const callIdLabel = sourceType==='span' ? 'Span ID' : '调用 ID'
  const statusLabel = gdeclaw ? '事件状态' : sourceType==='adapter' ? '调用状态' : 'Span 状态码'

  return <article className="trace-record-detail execution-call-body" aria-label="调用详情">
    <div className="trace-record-detail-title">
      <h3>调用 #{call.number} · {call.title}</h3>
      {call.facts && callIssue(call) ? <span className="trace-issue-label">{callIssue(call)}</span> : null}
      {critical ? <span className="critical-label">关键调用</span> : null}
    </div>
      <div className="execution-call-meta">
        <span>{call.kind} · {durationLabel(call.duration_us)}</span>
        <span>{callIdLabel} <code>{call.span_id}</code></span>
        {call.facts?.missing_parent ? <span>父调用未采集</span> : call.parent_id && call.facts && parentTitle ? <button type="button" className="text-button"
          onClick={()=>onCall(call.parent_id!)}>父调用 {parentTitle}</button>
          : call.parent_id ? <span>父调用 {parentTitle || call.parent_id}</span> : null}
        {!opening && call.status_code != null && call.status_code !== '' ? <span>{statusLabel} <code>{call.status_code}</code></span> : null}
        {call.finish_reason ? <span>结束原因 <code>{call.finish_reason}</code></span> : null}
      </div>
      {indexed && ['LLM','TOOL','AGENT','APPROVAL','message.observed'].includes(String(call.kind))
        ? <GDEClawPreview traceId={traceId} spanId={call.span_id} onStep={onStep} hasRequest={hasModelInput} onlyStep={opening ? steps[0] : undefined} completion={closing}/> : null}
      {!indexed && (hasModelInput || facts?.message_count!=null) ? <RequestContext traceId={traceId} spanId={call.span_id}
        available={!!hasModelInput} count={facts?.message_count!=null ? facts.message_count+' 条消息' : undefined}/> : null}
      {outputOnly ? <CapturedField label="Agent 输出" value={call.output}/> :
        call.facts ? <DeepAgentDetails call={call} onCall={onCall}/> : !indexed ? io : null}
      {call.milestone==='context' || call.milestone==='compaction' ? <p className="muted">可通过下方诊断步骤或完整报文核对上下文变化。</p> : null}
      {steps.length && gdeclaw ? <h4>调用过程</h4> : null}
      {steps.length || hasModelInput ? <div className={gdeclaw ? 'trace-event-links' : 'execution-step-links'}>
        {steps.map(step => <button type="button" key={step} className="text-button" onClick={() => onStep(step)}>
          {gdeclaw ? <strong>{eventLabel(sources.get(step))}</strong> : null}
          <span>{stepLabel} #{step}</span>
        </button>)}
        {hasModelInput ? <a className="text-button" href={playgroundLink(traceId, call.span_id)}>在 Playground 调试此调用</a> : null}
      </div> : null}
      {hasBody && !outputOnly ? <details className="deepagent-io" open={!hasSummary}>
        <summary>查看输入与输出</summary>{io}
      </details> : facts && !hasSummary ? <p className="muted">未采集输入或输出正文。</p> : null}
      {hasArchive ? <GDEClawPacket traceId={traceId} steps={steps}/> : null}
      {hasArchive ? null : <details>
        <summary>{rawLabel}</summary>
        <pre aria-label={`${rawLabel} ${call.span_id}`}>{JSON.stringify(call.raw, null, 2)}</pre>
      </details>}
  </article>
}

export default function ExecutionTrace({trace, criticalStep, selection, delivery, callFilter, onReplaySpan}: {
  trace: Trace; criticalStep: number | null; selection: Evidence | null; delivery?:QualityEvidence|null
  callFilter?:{category:CallFilter}|null
  onReplaySpan?:(span?:string)=>void
}) {
  const {deepagent, otel, gdeclaw, messages} = trace.data
  const path = `/traces/${trace.id}`
  const {format,download,mapping,hasCalls} = traceSource(trace)
  const tabsId = useId()
  const [tab, setTab] = useState<string>()
  const [focusedSpan, setFocusedSpan] = useState<string | null>(null)
  const [focusedStep, setFocusedStep] = useState<Evidence | null>(null)
  const [stepSpan,setStepSpan] = useState<string>()
  const [query, setQuery] = useState('')
  const indexed = !!gdeclaw?.archive?.indexed
  const [category,setCategory] = useState<TraceCategory>('primary')
  const callViewport = useRef<HTMLDivElement>(null)
  const timelineViewport = useRef<HTMLDivElement>(null)
  const [page,setPage] = useState(0)
  const [version, setVersion] = useState(0)
  const {data, error, loading} = useResource<ExecutionView>(hasCalls ? `${path}/execution` : null, version)
  const {calls, byId, byStep, sources, stepsBySpan, callCategories, totalUs} = useMemo(() => {
    const calls = (data?.calls ?? []).map((call, index) => ({...call, rowId:call.span_id, title:callTitle(call), number: index + 1,issue:callIssue(call)}))
    const byId = new Map(calls.map(call => [call.span_id, call]))
    const stepsBySpan = new Map<string, number[]>()
    const byStep = new Map<number, string>()
    const sources = new Map<number,StepSource>()
    for (const source of data?.message_sources ?? []) {
      if (!source.primary || !byId.has(source.span_id)) continue
      const steps = stepsBySpan.get(source.span_id) ?? []
      steps.push(source.step)
      stepsBySpan.set(source.span_id, steps)
      byStep.set(source.step, source.span_id)
      sources.set(source.step,source)
    }
    const totalUs = calls.reduce<number | null>((total, call) => {
      if (call.start_offset_us == null && call.end_offset_us == null) return total
      return Math.max(total ?? 0, call.start_offset_us ?? 0, call.end_offset_us ?? 0)
    }, null)
    return {calls, byId, byStep, sources, stepsBySpan, callCategories:new Map(calls.map(call=>[call.span_id,recordCategory(call)])), totalUs}
  }, [data])
  const performanceSteps = useMemo(() => new Set(data?.performance_steps), [data?.performance_steps])
  const toolNames = useMemo(()=>{
    const names = new Map<string,string[]>()
    if (indexed) for (const call of calls) {
      if (call.kind!=='TOOL' || !call.parent_id) continue
      const group = names.get(call.parent_id) ?? []
      group.push(call.title)
      names.set(call.parent_id,group)
    }
    return names
  },[calls,indexed])
  const criticalSpan = criticalStep == null ? undefined : byStep.get(criticalStep)
  const selectedCall = selection?.span_id && !(selection.quote && selection.step!=null) ? byId.get(selection.span_id) : undefined

  useEffect(()=>{
    if (!callFilter) return
    setQuery('')
    setFocusedSpan(null)
    setCategory(callFilter.category)
    setPage(0)
    setTab('calls')
    callViewport.current?.scrollTo?.({top:0})
  },[callFilter])

  useEffect(() => {
    if (selectedCall) {
      setFocusedSpan(selectedCall.span_id)
      setQuery('')
      setCategory('all')
      setPage(Math.floor((selectedCall.number-1)/PAGE_SIZE))
      setTab('calls')
      return
    }
    setFocusedStep(selection?.step == null ? null : selection)
    if (selection?.step == null) return
    setTab('steps')
  }, [selection, selectedCall])

  function openCall(spanId: string, step?:number) {
    const target = active==='timeline' && showMainline ? mainline : visible
    if (active==='timeline' && showMainline) setQuery('')
    const ending = step!=null && sources.get(step)?.event_type==='trace.completed'
    const position = target.findIndex(call=>call.span_id===spanId && (ending ? call.phase!=='start' : call.phase!=='end'))
    setFocusedSpan(target[position]?.rowId ?? spanId)
    if (position>=0) setPage(Math.floor(position/PAGE_SIZE))
    else {
      setQuery('')
      setCategory('all')
      setPage(Math.floor(((byId.get(spanId)?.number ?? 1)-1)/PAGE_SIZE))
    }
    setTab('calls')
  }

  function openStep(step: number) {
    setFocusedStep(selection?.step === step ? {...selection} : {step, quote:''})
    setTab('steps')
  }

  const stepsTab = {id:'steps', label:trace.data.linear_error ? '调用索引' : '诊断步骤'}
  const tabs = totalUs != null ? [callsTab, timelineTab, stepsTab] : calls.length ? [callsTab, stepsTab] : [stepsTab]
  const active = tabs.find(item => item.id === tab)?.id ?? tabs[0].id
  const term = query.trim().toLowerCase()
  const deep = calls.some(call=>call.facts)
  const mainline = useMemo(()=>executionMainline(calls,data?.message_sources ?? []),[calls,data])
  const timeline = useMemo(()=>executionMainline(calls,data?.message_sources ?? [],true),[calls,data])
  const hasPrimary = mainline.length>0
  const filter = category==='primary' && !hasPrimary ? 'all' : category
  const exact = /^#\d+$/.test(term)
  const showMainline = filter==='primary' && !exact
  const pool:MainlineRow<typeof calls[number]>[] = showMainline ? active==='timeline' ? timeline : mainline : calls
  const visible = pool.filter(call => exact ? term==='#'+call.number : (
    (filter==='all' || callCategories.get(call.span_id)===filter
      || showMainline
      || filter==='tool' && !!call.facts?.tools?.length
      || filter==='issue' && call.issue
      || filter==='delivery' && call.span_id===delivery?.span_id)
    && (!term || [call.title, call.kind, call.span_id, call.issue, call.facts?.error ?? '', ...(call.facts?.tools ?? []).map(t=>t.name),
      ...(call.facts?.requested_tools ?? []), ...(toolNames.get(call.span_id) ?? [])].some(value => String(value).toLowerCase().includes(term)))))
  const current = visible.slice(page*PAGE_SIZE,(page+1)*PAGE_SIZE)
  const criticalEnd = criticalStep!=null && sources.get(criticalStep)?.event_type==='trace.completed'
  function isCritical(call:MainlineRow<Call>) {
    return call.span_id===criticalSpan && call.phase!=='output' && (criticalEnd ? call.phase!=='start' : call.phase!=='end')
  }
  const focus = current.find(call=>call.rowId===focusedSpan) ?? current.find(isCritical)
    ?? (deep && filter==='primary' ? current.find(call=>call.issue) : undefined) ?? current[0]
  const replayCall = active==='steps' ? stepSpan && byId.get(stepSpan) : active==='calls' ? focus : undefined
  const replaySpan = replayCall && canReplay(replayCall,!!gdeclaw) ? replayCall.span_id : undefined
  useLayoutEffect(()=>onReplaySpan?.(replaySpan),[onReplaySpan,replaySpan])
  useEffect(()=>{
    if (active!=='calls' || !focus) return
    const list = callViewport.current
    const row = Array.from(list?.querySelectorAll<HTMLElement>('[data-call-id]') ?? [])
      .find(item=>item.dataset.callId===focus.rowId)
    if (!focusedSpan) {
      if ((deep || showMainline) && row && list) {
        const offset = row.getBoundingClientRect().top - list.getBoundingClientRect().top
        if (offset < 0 || offset + row.offsetHeight > list.clientHeight) list.scrollTop += offset
      }
      return
    }
    if (list && row && (selectedCall?.span_id===focusedSpan || document.activeElement!==row)) return revealTraceItem(list,row,row)
  },[active,focusedSpan,selectedCall,selection,page,deep,showMainline,focus])
  const focusSteps = focus ? (stepsBySpan.get(focus.span_id) ?? []).filter(step=>{
    const kind = sources.get(step)?.event_type
    if (focus.phase==='start') return kind==='trace.started'
    if (focus.phase==='end') return kind!=='trace.started'
    return true
  }) : []
  const warnings = gdeclaw?.warnings ?? otel?.warnings ?? []
  function changePage(next:number) {
    setPage(next)
    setFocusedSpan(null)
    callViewport.current?.scrollTo?.({top:0})
    timelineViewport.current?.scrollTo?.({top:0})
  }
  const pagination = <TracePagination page={page} count={visible.length} onChange={changePage}/>
  const reset = <div className="empty" role="status">没有匹配的记录
    <button type="button" className="text-button" onClick={()=>{setQuery('');setCategory('all');changePage(0)}}>清除搜索和筛选</button>
  </div>
  const filters = <div className="trace-record-toolbar">
    <label className="execution-span-search">筛选调用
      <input aria-label="筛选调用" type="search" value={query} placeholder={deep ? "名称、异常、ID 或 #编号" : "名称、类型、ID 或 #编号"}
        onChange={event=>{setQuery(event.target.value);changePage(0)}}/>
    </label>
    <TraceRecordCategories active={exact ? 'all' : filter} hasPrimary={hasPrimary} deepagent={deep} hasIssues={calls.some(call=>!!call.issue)} hasDelivery={!!delivery?.span_id && byId.has(delivery.span_id)}
      onChange={next=>{setCategory(next);if(exact)setQuery('');changePage(0)}}/>
    <div className="trace-record-list-meta" aria-live="polite"><span>{visible.length} 条记录</span>
      {filter==='primary' && !exact && active!=='timeline' ? <span>输入、Agent、模型、工具与执行结果</span> : null}</div>
  </div>

  return <section className="panel trace-panel execution-panel" aria-label="执行轨迹">
    <div className="panel-heading">
      <h2>执行轨迹 <span className="count">{calls.length ? `${calls.length} ${gdeclaw ? '条记录' : '个调用'} · ` : ''}{messages.length} {trace.data.linear_error ? '条索引' : '步'}</span></h2>
      <div className="trace-source-actions">
        {mapping ? <a className="text-button" href={`/api${mapping}`} download>下载 span 和步骤映射</a> : null}
        <a className="text-button" href={`/api${download}`} download
          title={gdeclaw?.archive ? '下载完整 ZIP，包含归档中的所有会话和附件' : '下载当前轨迹的原始记录'}>
          <Download size={14} aria-hidden="true"/>下载原始轨迹{gdeclaw ? (gdeclaw.archive ? '（ZIP）' : '（JSONL）') : ''}
        </a>
      </div>
    </div>
    {format === 'deepagent' && !deepagent ? <p className="execution-notice">当前只能下载已保存的消息和上下文。重新上传原文件后可查看调用时序。</p>
      : format === 'messages' ? <p className="execution-notice">历史轨迹未保留原文件时，下载内容为已保存的消息和上下文。</p> : null}
    {warnings.length ? <details className="execution-notice"><summary>导入提示（{warnings.length}）</summary>
      <ul>{warnings.map((warning, index) => <li key={index}>{warning}</li>)}</ul>
    </details> : null}
    {error ? <p className="execution-notice" role="alert">{error} <button className="text-button" onClick={() => setVersion(value => value + 1)}>重试</button></p> : null}
    {loading ? <p className="execution-notice" role="status">正在读取调用…</p> : null}
    {tabs.length > 1 ? <Tabs id={tabsId} label="执行轨迹视图" className="ws-tabs execution-tabs"
      items={tabs} active={active} onChange={next=>{
        if (showMainline && term && (next==='timeline' || active==='timeline')) {
          changePage(0)
        } else if (showMainline && next==='timeline' && focus) {
          const pos=timeline.findIndex(row=>row.span_id===focus.span_id)
          if (pos>=0) {setPage(Math.floor(pos/PAGE_SIZE));setFocusedSpan(focus.span_id)}
        } else if (showMainline && next==='calls' && active==='timeline' && focus) {
          const pos=mainline.findIndex(row=>row.rowId===focus.rowId)
          if (pos>=0) setPage(Math.floor(pos/PAGE_SIZE))
        }
        setTab(next)
      }}/> : null}
    {active === 'steps' && (!loading || selection) ? <div className="execution-messages"
      role={tabs.length > 1 ? 'tabpanel' : undefined} id={`${tabsId}-panel-steps`} aria-labelledby={tabs.length > 1 ? `${tabsId}-tab-steps` : undefined}>
      <TraceViewer messages={messages} criticalStep={criticalStep} selection={focusedStep} otel={otel} gdeclaw={!!gdeclaw} onFocusSpan={setStepSpan}
        gdeclawArchiveId={gdeclaw?.archive && (gdeclaw.archive.indexed || !gdeclaw.archive.events_inlined) ? trace.id : undefined}
        performanceTraceId={gdeclaw ? trace.id : undefined} performanceSteps={performanceSteps}
        deepCalls={deep ? byId : undefined} sourceCalls={byStep} sources={sources} callCategories={callCategories} deliveryStep={delivery?.step} onOpenCall={openCall}/>
    </div> : null}
    {active==='calls' ? <div className="trace-record-split" role="tabpanel" id={`${tabsId}-panel-calls`} aria-labelledby={`${tabsId}-tab-calls`}>
      <div className="trace-record-list">{filters}
        <div className="trace-record-rows" ref={callViewport}>
          {current.map(call=><button type="button" key={call.rowId} className="trace-record-row" data-call-id={call.rowId}
            aria-pressed={focus?.rowId===call.rowId} onClick={()=>setFocusedSpan(call.rowId)}>
            <span className="step-number">#{call.number}</span><span className="trace-record-row-text">
              <strong>{toolNames.has(call.span_id) ? '请求工具 · '+toolNames.get(call.span_id)?.join('、') : call.title}</strong>
              {call.phase==='start' || call.phase==='end' ? <small>{call.phase==='start' ? '开始执行' : '结束执行'} · 诊断步骤 #{call.eventStep}</small> :
                call.milestone==='user' ? <small>用户消息 · 诊断步骤 #{call.eventStep}</small> : <small>{call.kind} {call.facts?.tools?.length ? '· 返回 '+call.facts.tools.map(t=>t.name).join('、') : ''} {toolNames.has(call.span_id) ? '· '+call.title : ''} · {durationLabel(call.duration_us)}</small>}
            </span>{call.issue && call.phase!=='start' ? <span className="trace-issue-label">{call.issue}</span> : null}
            {isCritical(call) ? <span className="critical-label">关键调用</span> : null}
          </button>)}
          {!visible.length ? reset : null}
        </div>
        {pagination}
      </div>
      {focus ? <CallRecord key={focus.rowId} stepLabel={stepsTab.label} call={focus} traceId={trace.id}
        parentTitle={focus.parent_id ? byId.get(focus.parent_id)?.title : undefined}
        steps={focusSteps} sources={sources} critical={isCritical(focus)}
        sourceType={gdeclaw?'gdeclaw':trace.data.adapter_source?'adapter':'span'}
        hasArchive={!!gdeclaw?.archive} indexed={indexed} onStep={openStep} onCall={openCall}/>
        : <div className="trace-record-detail"><p className="muted">选择一次调用查看详情。</p></div>}
    </div> : null}
    {active==='timeline' && totalUs!=null ? <div className="trace-timeline-panel" role="tabpanel"
      id={`${tabsId}-panel-timeline`} aria-labelledby={`${tabsId}-tab-timeline`}>
      {filters}
      <div className="messages execution-calls" ref={timelineViewport}>
        {current.length ? <CallTimeline calls={current} totalUs={totalUs} originUs={data?.time_origin_unix_us}
          criticalSpan={criticalSpan} onOpen={openCall}/> : null}
        {!visible.length ? reset : null}
      </div>
      {pagination}
    </div> : null}
  </section>
}
