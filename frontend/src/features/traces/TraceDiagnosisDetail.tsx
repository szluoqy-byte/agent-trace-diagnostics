import {lazy,Suspense,useEffect,useState} from 'react'
import type {ReactNode} from 'react'
import {ChevronDown,Download,Terminal} from 'lucide-react'
import TraceReanalysis, {type AnalysisSource} from './TraceReanalysis'
import ActionMenu from '../../components/ActionMenu'
import {uiText} from '../../branding'
import {playgroundLink} from '../playground/replayRequest'
import {businessOutcomes,isAnalyzing,libraryDiagnosis} from './libraryState'
import type {LibraryDiagnosis} from './libraryState'
import type {Evidence,Job,Trace} from '../../types'
import {Badge,useTrajectoryFormats,useWorkspace} from '../../workspace'
import {modelCriticalStep} from '../diagnosis/DiagnosisComparison'
import DiagnosisUsage from '../diagnosis/DiagnosisUsage'
import {ExportDialog,ReviewDialog} from '../diagnosis/Dialogs'
import {traceSource} from './traceSource'
import ExecutionTrace from './ExecutionTrace'
import ProcessQualityPanel from '../diagnosis/ProcessQualityPanel'
import TraceAnalysisHistory from './TraceAnalysisHistory'
import TraceDetailLayout, {type DetailView} from './TraceDetailLayout'
import {TraceAcceptancePanel,TraceContextPanel} from './TraceInfoPanel'
import TraceOverview from './TraceOverview'
import type {CallFilter} from './TraceRecordCategories'

const Inspector = lazy(()=>import('../diagnosis/Inspector'))

export function TraceDiagnosisHeading({trace, status, context, actions}: {
  trace:Trace; status:string; context?:ReactNode; actions:ReactNode
}) {
  const {formatLabel} = useTrajectoryFormats()
  const {title,outcome,deepagent,messages,gdeclaw,agent_identity,linear_error,otel} = trace.data
  return <div className="ws-heading ws-detail-heading">
    <div>
      <div className="ws-heading-title">
        <h1 title={title}>{title}</h1>
        <Badge value={outcome}>{businessOutcomes[outcome as keyof typeof businessOutcomes]}</Badge>
        {linear_error && outcome==='failed' && status==='pending'
          ? <Badge value="unknown">无法归因</Badge>
          : <Badge value={status}>{libraryDiagnosis[status] ?? status}</Badge>}
      </div>
      <div className="trace-meta">
        {agent_identity&&agent_identity.name!==title?<strong title={agent_identity.name}>Agent {agent_identity.name}</strong>:null}
        <span>Agent 版本 {trace.data.agent_version||'未标注'}</span>
        <span>{gdeclaw?.archive?'GDEClaw ZIP':formatLabel(traceSource(trace).format)}</span>
        <span>{deepagent ? deepagent.span_count + ' 个调用' : gdeclaw ? gdeclaw.record_count + ' 条事件' : linear_error && otel ? otel.spans.length + ' 个调用' : messages.length + ' 条消息'}</span>
        {context}
      </div>
    </div>
    {actions}
  </div>
}

export default function TraceDiagnosisDetail({trace,job,header,actions,moreActions,disclosures,activity,source,onReanalyzed,initialSelection,historyParams,readOnly=false,draft=false,evidenceOnly=false}: {
  trace:Trace; job:Job|null; header:(reportActions:ReactNode,jump:(evidence:Evidence)=>void)=>ReactNode
  source?:AnalysisSource; onReanalyzed?:()=>void
  actions?:ReactNode; moreActions?:ReactNode; disclosures?:ReactNode; activity?:LibraryDiagnosis|null; initialSelection?:Evidence|null
  historyParams?:URLSearchParams; readOnly?:boolean; draft?:boolean; evidenceOnly?:boolean
}) {
  const {refresh,notify} = useWorkspace()
  const [view,setView] = useState<DetailView>(initialSelection ? 'execution' : 'overview')
  const [replaySpan,setReplaySpan] = useState<string>()
  const [selected,setSelected] = useState<Evidence|null>(null)
  const [callFilter,setCallFilter] = useState<{category:CallFilter}|null>(null)
  const [dialog,setDialog] = useState<{kind:'review'|'export'; jobId:string}|null>(null)
  const selection = selected ?? initialSelection ?? null
  const initialStep = initialSelection?.step
  const initialSpan = initialSelection?.span_id
  const initialQuote = initialSelection?.quote
  useEffect(()=>{
    if (initialStep!=null || initialSpan || initialQuote) setView('execution')
  },[initialStep,initialSpan,initialQuote])
  function jump(evidence:Evidence) {
    setCallFilter(null)
    setSelected({...evidence})
    setView('execution')
  }
  function showCalls(category:CallFilter) {
    setSelected(null)
    setCallFilter({category})
    setView('execution')
  }
  const close = () => setDialog(null)
  const report = job?.result ?? null
  const efficiency = report?.process_quality?.efficiency
  const delivery = efficiency?.coverage?.delivery === 'available' || efficiency?.coverage?.delivery === 'partial'
    ? efficiency.delivery?.evidence : undefined
  const analyzedOutcome = job?.business_input?.outcome
  const outdated = !!job?.business_outdated && job.status === 'completed'
  const qualityJob = report?.analysis_kind === 'process_quality' ||
    (!report && job?.mode === 'live' && (analyzedOutcome ?? trace.data.outcome) === 'succeeded') ? job : null
  const review = job?.reviews?.[0]?.data
  const critical = job?.status === 'cancelled' || report?.schema_version !== 2 ? null : review
    ? review.decision === 'rejected' ? null : review.critical_step : modelCriticalStep(report)
  const historical = readOnly || !!job?.read_only
  const state = activity ?? job
  const running = isAnalyzing(state?.status)
  const blocked = trace.data.outcome === 'unknown'
  const inspectorJob = job && (historical || outdated) ? {...job, read_only:true} : job
  const canReview = !!job?.result?.attribution && job.status==='completed' && !historical && !outdated
  const openReview = () => {if (job && canReview) setDialog({kind:'review', jobId:job.id})}

  const canReanalyze = !historical && !outdated && !draft && !evidenceOnly && !blocked &&
    !(trace.data.outcome === 'failed' && trace.data.linear_error) && job?.mode === 'live' && job.status === 'completed'
  const debug=trace.data.linear_error && (view!=='execution' || !replaySpan)
    ? <button type="button" className="secondary small" onClick={()=>showCalls('model')}
        title="从执行记录中选择已采集请求的模型调用"><Terminal size={14} aria-hidden="true"/>选择调用调试</button>
    : <a className="secondary small" href={playgroundLink(trace.id,view==='execution'?replaySpan:undefined)}
        title={view==='execution'&&replaySpan?'带入当前模型调用':'优先带入最后一次模型调用'}><Terminal size={14} aria-hidden="true"/>在 Playground 调试</a>
  const hasMenu=!evidenceOnly && (job?.status==='completed'||!!moreActions)
  const reportActions = !evidenceOnly && <>
    {running ? <span className="trace-analysis-status" role="status">
      {state?.status === 'queued' ? '已排队' : `分析中 · ${state?.progress ?? 0}%`}
    </span> : canReanalyze && source ? <TraceReanalysis key={job.id} jobId={job.id} title={trace.data.title}
      source={source} quality={!!qualityJob} onSubmitted={onReanalyzed}/> : null}
    {hasMenu?<ActionMenu label="更多轨迹操作" caption="更多">
      {job?.status==='completed'?<button type="button" onClick={()=>setDialog({kind:'export',jobId:job.id})}>
        <Download size={15} aria-hidden="true"/>{qualityJob?'导出评估报告':'导出诊断报告'}
      </button>:null}
      {debug}
      {moreActions}
    </ActionMenu>:null}
  </>

  return <><TraceDetailLayout active={view} onChange={setView} header={<>
    {header(reportActions,jump)}
    {historical && !draft && !activity && !evidenceOnly ? <div className="ws-warning">正在查看历史分析结果。</div> : null}
    {outdated ? <div className="ws-warning">
      {analyzedOutcome && analyzedOutcome !== trace.data.outcome
        ? <>本报告依据旧业务结果（{businessOutcomes[analyzedOutcome]}）生成。</>
        : '本报告依据之前的验收说明生成。'}
      可按当前业务结果新建分析任务。
    </div> : null}
    {blocked ? <p className="ws-warning">业务结果尚未判定，确认成功或失败后可启动轨迹诊断。</p> : null}
    {running ? <progress className="diagnosis-progress" max={100} value={state?.progress ?? 0} aria-label="诊断进度"/> : null}
    <div className="trace-detail-tools">
      <details className="trace-detail-more">
        <summary className="secondary small">任务与记录 <ChevronDown size={14} aria-hidden="true"/></summary>
        <div className="trace-detail-disclosures">
        {trace.data.task_description?.trim()?<TraceContextPanel description={trace.data.task_description}/>:null}
        <TraceAcceptancePanel current={trace.data.outcome_deviation}
          analyzed={job?.status === 'completed' && report ? job.business_input?.outcome_deviation ?? report.outcome_deviation ?? '' : undefined}
          historical={historical}/>
        {report ? <DiagnosisUsage report={report}/> : null}
        <TraceAnalysisHistory traceId={trace.id} params={historyParams} selectedId={job?.id}/>
        {disclosures}
        </div>
      </details>
      <div className="ws-detail-status">
        {state && state.status !== 'completed' && state.status !== 'queued'
          ? <span>{uiText(state.stage) || libraryDiagnosis[state.status]}</span> : null}
        <div className="ws-actions">
          {actions}
          {!hasMenu?debug:null}
        </div>
      </div>
    </div>
  </>} overview={<TraceOverview trace={trace} job={job} critical={critical} onJump={jump} onFilter={showCalls}
    onReview={canReview ? openReview : undefined} onAnalysis={()=>setView('analysis')}/>}
    execution={<ExecutionTrace key={trace.id} trace={trace} criticalStep={critical} selection={callFilter ? null : selection} onReplaySpan={setReplaySpan}
      callFilter={callFilter} delivery={delivery}/>}
    analysis={qualityJob ? <ProcessQualityPanel job={qualityJob} onJump={jump}/> : <Suspense fallback={<p role="status">正在加载分析详情…</p>}>
      <Inspector key={job?.id ?? 'pending'} draft={draft} job={inspectorJob} report={report} onJump={jump}
        onReview={openReview} stepCount={trace.data.messages.length}/>
    </Suspense>}/>
  {dialog?.kind === 'review' && job?.id === dialog.jobId && job.result?.attribution && !historical && !outdated
    ? <ReviewDialog job={job} messages={trace.data.messages} onClose={close} onDone={() => {close();refresh();notify('复核已保存')}}/> : null}
  {dialog?.kind === 'export' && job?.id === dialog.jobId ? <ExportDialog job={job} onClose={close}/> : null}</>
}
