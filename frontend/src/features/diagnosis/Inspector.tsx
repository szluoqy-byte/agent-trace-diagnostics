import {useState} from 'react'
import {CircleCheck, UserRoundCheck, ScanSearch, GitBranch, Flag, RotateCcw} from 'lucide-react'
import {engineForAlgorithm,engineLabel,engines,uiText} from '../../branding'
import Tabs from '../../components/Tabs'
import type {EngineName, Evidence, Job, Report} from '../../types'
import FeedbackPanel from './FeedbackPanel'
import DiagnosisComparison from './DiagnosisComparison'
import AgentDebugXDetails from './AgentDebugXDetails'
import ChiefDetails from './ChiefDetails'
import TrajDebugDetails, {AttributionFacts} from './TrajDebugDetails'
import {Headline, StepLink, type DetailProps} from './ReportParts'
import RawReport from './RawReport'
import '../../styles/engine-report.css'

function ReportBody(props:DetailProps) {
  switch (props.report.algorithm) {
    case 'AgentDebugX': return <AgentDebugXDetails {...props}/>
    case 'CHIEF': return <ChiefDetails {...props}/>
    default: return <TrajDebugDetails {...props}/>
  }
}

function showSection(id:string, select:(id:string)=>void) {
  select(id)
  document.getElementById('inspection-tab-' + id)?.focus()
}

export default function Inspector({job, report: combined, onJump, stepCount, onReview, onRegenerate, busy=false, draft=false}: {
  job:Job | null; report:Report | null; stepCount?:number; onJump:(e:Evidence)=>void; onReview:()=>void;
  onRegenerate?:()=>Promise<void>; busy?:boolean; draft?:boolean
}) {
  const [view, setView] = useState('analysis')
  const [tab, setTab] = useState('conclusion')
  const [selectedEngine, setEngine] = useState<EngineName | 'overview'>('overview')
  const dual = !!combined?.engine_runs
  const reportedEngine = engineForAlgorithm(combined?.algorithm)
  const activeEngines = dual ? engines.filter(id => !!combined?.engine_runs?.[id]) : reportedEngine ? [reportedEngine] : []
  const engine = !dual && reportedEngine ? reportedEngine
    : selectedEngine !== 'overview' && activeEngines.includes(selectedEngine) ? selectedEngine : 'overview'
  const overview = dual && engine === 'overview'
  const primary = combined?.comparison?.primary
  const run = engine === 'overview' ? undefined : combined?.engine_runs?.[engine]
  const report = !dual || engine === primary ? combined : run?.report ?? null
  function selectEngine(id: string) {
    setEngine(id as EngineName | 'overview')
    setTab('conclusion')
  }
  const ai = report?.attribution
  const hasSynthesis = combined?.synthesis?.status === 'completed'
  const review = !dual || (engine === primary && !hasSynthesis) ? job?.reviews?.[0] : undefined
  const conclusion = review?.data ?? ai
  const completed = job?.status === 'completed'
  const reviewWaived = job?.review_status === 'waived'
  const showWaiver = reviewWaived && (!dual || engine === primary)
  const legacy = completed && report?.schema_version !== 2
  const instances = report?.instances ?? []
  const modelInstance = ai?.critical_instance_id ? instances.find(item => item.id === ai.critical_instance_id) : undefined
  const reviewMatchesAttribution = !review || (review.data.decision !== 'rejected' &&
    review.data.critical_step === ai?.critical_step && review.data.category === ai?.category)
  const reportEngine = engineForAlgorithm(report?.algorithm)
  const agentDebugX = reportEngine === 'agentdebugx'
  const chief = reportEngine === 'chief'
  const standardDiagnosis = !agentDebugX && !chief
  const showAttribution = report?.task_outcome !== 'succeeded' && report?.official_output?.task_success !== true
  const canInspect = !!ai && completed && !legacy && run?.status !== 'failed'
  const tabs = [{id:'conclusion',label:'诊断结论'}]
  const showDetailsTabs = canInspect && engine !== 'overview'
  if (showDetailsTabs && showAttribution) {
    if (agentDebugX) tabs.push({id:'ad-evidence',label:'原文证据'}, {id:'ad-findings',label:'检测发现'}, {id:'ad-recovery',label:'恢复推演'})
    else if (chief) tabs.push({id:'chief-evidence',label:'证据与候选'}, {id:'chief-graph',label:'因果回溯'})
    else if (standardDiagnosis) tabs.push({id:'instances',label:'错误实例'}, {id:'evidence',label:'触发证据'})
  }
  const activeTab = tabs.some(item => item.id === tab) ? tab : 'conclusion'

  const main = activeTab === 'conclusion'
  const showOriginal = !main && !reviewMatchesAttribution
  const criticalStep = main ? conclusion?.critical_step : ai?.critical_step
  const items = tabs.map(item => ({...item, count:item.id === 'instances' ? instances.length
    : item.id === 'evidence' ? report?.triggers?.length : undefined}))
  const savedFeedback = job?.feedback?.result
  const activeView = view === 'feedback' && savedFeedback ? 'feedback' : 'analysis'
  const showRegenerate = activeView === 'analysis' && !!onRegenerate && completed && !job?.read_only
  const regenerateTips = activeEngines.length > 2 ? '重新运行本条轨迹的多路诊断与综合分析'
    : dual ? '重新运行本条轨迹的两路诊断与综合分析'
    : chief || agentDebugX ? `重新运行本条轨迹的 ${engineLabel(reportEngine)} 诊断`
    : '重新分析本条轨迹并生成诊断结论、错误实例和触发证据'
  const regenerateButton = showRegenerate ? <span className="inspector-regenerate" title={regenerateTips}>
        <button type="button" className="secondary small" aria-label="重新生成本条轨迹诊断"
          disabled={busy} onClick={() => void onRegenerate?.()}><RotateCcw size={15} aria-hidden="true"/></button>
      </span> : null
  const detailsTabs = <Tabs id="inspection" label="引擎诊断内容" className="inspector-tabs"
    items={items} active={activeTab} onChange={setTab}/>
  const reviewButton = completed && !job?.read_only && (overview ? combined?.attribution : ai && !legacy && (!dual || engine === primary && !hasSynthesis))
    ? <div className="inspector-review"><button className={reviewWaived ? 'secondary small' : 'primary small'} onClick={onReview}><UserRoundCheck size={17}/>
      {reviewWaived ? '仍要人工复核' : job?.reviews?.length ? '再次复核' : '人工复核'}</button></div> : null

  const status = showOriginal ? '引擎原始结论'
    : review ? review.data.decision === 'rejected' ? '已驳回' : '已复核'
    : showWaiver ? '免复核' : job?.business_outdated ? '历史结论'
    : dual && (engine !== primary || hasSynthesis) ? '引擎原始结论' : '待人工复核'
  const detailHeader = canInspect && <div className="inspector-section-header report-header">
    {showAttribution ? <>
      <h2><Flag size={16} aria-hidden="true"/>关键失败步骤</h2>
      <StepLink step={criticalStep} nav={{onJump,stepCount}}/>
      {(reviewMatchesAttribution || !main) && report?.root_cause_agent &&
        <span className="report-agent">根因 Agent · {report.root_cause_agent}</span>}
    </> : <h2>诊断结果</h2>}
    <span className={'status-tag ' + (!showOriginal && (review || showWaiver) ? 'green' : '')}>{status}</span>
  </div>
  const counts = report?.evidence_summary
  const details = <>
    {showDetailsTabs && <div className="inspector-toolbar inspector-subtabs">
      {detailsTabs}
      {report && <RawReport key={engine} engine={engine} report={report} jobId={job?.id}/>}
    </div>}
    <div className="inspector-view-panel" role={showDetailsTabs ? 'tabpanel' : undefined}
      id={showDetailsTabs ? 'inspection-panel-' + activeTab : undefined}
      aria-labelledby={showDetailsTabs ? 'inspection-tab-' + activeTab : undefined}>
      {detailHeader}
      <div className="inspector-scroll engine-report" tabIndex={0} key={engine + ':' + activeTab}>
        {run?.status === 'failed' ? <div className="empty inspector-empty">
          <ScanSearch size={36}/><h3>该引擎诊断失败</h3><p>{uiText(run.error)}</p>
        </div> : legacy ? <div className="empty inspector-empty">
          <GitBranch size={36}/><h3>历史版本诊断</h3><p>该结果保留在历史记录中。重新诊断后，可在这里查看错误实例与生命周期。</p>
          <p className="muted">原始报告仍可导出。</p>
        </div> : !ai || !completed || !report ? <div className="empty inspector-empty">
          <ScanSearch size={36}/>
          <h3>{job?.status === 'failed' ? '诊断失败' : job?.status === 'queued' ? '等待诊断'
            : job?.status === 'running' ? '正在诊断' : '尚未诊断'}</h3>
          <p>{uiText(job?.error) || (job?.status === 'failed' ? '可通过「重试诊断」重新提交。'
            : job ? '诊断完成后将在此显示结果。' : draft ? '请返回任务详情启动分析。' : '启动诊断后，可在此查看结论和引用证据。')}</p>
        </div> : <>
          {main && report.mode === 'demo' && <div className="diagnosis-note">此历史记录使用合成数据，未运行模型</div>}
          {main && (!showAttribution || !reviewMatchesAttribution) ? <>
            <Headline summary={conclusion?.summary ?? ''}/>
            {showAttribution && standardDiagnosis && <AttributionFacts category={conclusion?.category}/>}
          </> : <ReportBody report={report} section={activeTab} summary={conclusion?.summary ?? ''}
            onJump={onJump} stepCount={stepCount} onSection={id=>showSection(id,setTab)}/>}
          {main && review && <div className="review-note"><CircleCheck size={15}/><div>
            人工复核已保存{review.data.notes && <p>{review.data.notes}</p>}
            <details><summary>查看模型原始结论</summary>
              <p>{ai.summary} · #{ai.critical_step ?? '—'}</p>
              {showAttribution && standardDiagnosis && !reviewMatchesAttribution &&
                <AttributionFacts category={ai.category} instance={modelInstance}/>}
            </details>
          </div></div>}
          {main && showAttribution && reviewMatchesAttribution && counts && <div className="report-sources">
            报告引用　原文 {counts.original} · 压缩视图 {counts.compressed} · 未定位 {counts.unlocated}
          </div>}
          {(main || activeTab==='ad-evidence') && report.warnings?.map((w,i)=>
            <div className="diagnosis-note" key={i}>{uiText(w)}</div>)}
        </>}
      </div>
    </div>
  </>
  const engineTabs = activeEngines.length ? <Tabs id="inspection-engine" label="诊断结果" className="inspector-tabs"
    items={[...(dual ? [{id:'overview',label:'结论总览'}] : []), ...activeEngines.map(id => ({id,label:engineLabel(id)}))]}
    active={engine} onChange={selectEngine}/> : null
  return <section className="panel inspector">
    <div className="inspector-toolbar inspector-primary-tabs">
      {savedFeedback ? <Tabs id="inspection-view" label="轨迹分析视图" className="inspector-tabs"
        items={[{id:'analysis',label:'综合分析'}, {id:'feedback',label:'历史改进建议'}]} active={activeView} onChange={setView}/>
        : <><h2 className="inspector-heading">综合分析</h2>{engineTabs}</>}
      {regenerateButton}
      {activeView === 'analysis' && reviewButton}
    </div>
    <div className="inspector-view-panel" role={savedFeedback ? 'tabpanel' : undefined}
      id={savedFeedback ? `inspection-view-panel-${activeView}` : undefined}
      aria-labelledby={savedFeedback ? `inspection-view-tab-${activeView}` : undefined}>
      {activeView === 'feedback' && savedFeedback && job
        ? <FeedbackPanel key={job.feedback?.id} jobId={job.id} data={savedFeedback} review={job.reviews?.[0]} onJump={onJump}/>
        : <>
        {savedFeedback && engineTabs ? <div className="inspector-toolbar inspector-engine-tabs">{engineTabs}</div> : null}
        <div className="inspector-view-panel" role={activeEngines.length ? 'tabpanel' : undefined}
          id={activeEngines.length ? `inspection-engine-panel-${engine}` : undefined}
          aria-labelledby={activeEngines.length ? `inspection-engine-tab-${engine}` : undefined}>
          {overview && combined ? (
            <DiagnosisComparison report={combined} onJump={onJump} onEngine={selectEngine}
              reviewWaived={reviewWaived} outdated={job?.business_outdated} review={job?.reviews?.[0]?.data}/>
          ) : details}
        </div>
      </>}
    </div>
  </section>
}
