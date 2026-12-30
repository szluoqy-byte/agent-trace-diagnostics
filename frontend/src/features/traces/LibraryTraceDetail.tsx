import {useState,type ReactNode} from 'react'
import {ArrowLeft,Play,SquarePen} from 'lucide-react'
import {displayTaskName} from '../tasks/taskNames'
import {dateLabel} from '../../api'
import DeleteRecord, {traceDeletionBlock} from '../../components/DeleteRecord'
import TraceDiagnosisDetail, {TraceDiagnosisHeading} from './TraceDiagnosisDetail'
import {traceSource} from './traceSource'
import TraceOutcomeDialog from './TraceOutcomeDialog'
import {isAnalyzing, libraryPath, libraryResultPath, openLibraryTask} from './libraryState'
import type {LibraryTraceDetail as Detail} from './libraryState'
import {useResource,useWorkspace} from '../../workspace'

const poll = (detail:Detail) => isAnalyzing(detail.latest?.status) ? 1800 : 0

export default function LibraryTraceDetail({id,params,onDeleted}: {
  id:string; params:URLSearchParams; onDeleted:(id:string)=>void
}) {
  const {busy,go,refresh,version} = useWorkspace()
  const [editingOutcome,setEditingOutcome] = useState(false)
  const jobId = params.get('analysis')
  const original=!jobId&&params.get('original')==='1'
  const path = '/trace-library/' + encodeURIComponent(id) + '/diagnosis'
  const {data,error} = useResource<Detail>(jobId ? path + '?' + new URLSearchParams({job_id:jobId}) : original?path+'?original=true':path, version, poll)
  const listParams = new URLSearchParams(params)
  listParams.delete('analysis')
  listParams.delete('step')
  listParams.delete('span')
  listParams.delete('original')
  const step=params.get('step'),span=params.get('span')
  const selectedStep=step&&/^\d+$/.test(step)?Number(step):null
  const initial=span||selectedStep!==null?{step:selectedStep,span_id:span||undefined,quote:''}:null
  const back = '#' + libraryPath(listParams)
  const current = '#' + libraryResultPath(id, listParams)
  if (!data) return <div className="empty">
    {error ? <><h1>无法读取轨迹分析</h1><p role="alert">{error}</p><button className="secondary" onClick={refresh}>重新加载</button>
      <a href={jobId ? current : back}>{jobId ? '查看当前分析' : '返回轨迹库'}</a></> : '正在读取轨迹与分析结果…'}
  </div>

  const {job,latest,selected,task_count} = data
  const trace = jobId ? {...data.trace, data:{...data.trace.data,business_analysis:job?.business_input?.business_analysis}} : data.trace
  const pinned = !!jobId && jobId !== data.current_job_id
  const running = isAnalyzing(latest?.status)
  const showingPrevious = !jobId && !!job && !!latest && latest.job_id !== job.id
  const failureBlock = trace.data.outcome === 'failed' ? trace.data.linear_error : undefined
  const needsOutcome = trace.data.outcome === 'unknown'

  const context = selected ? <>
    {selected.task_id ? <a title={selected.task_name??undefined} href={'#/tasks/' + encodeURIComponent(selected.task_id)}>
      {selected.task_name&&selected.task_name!==trace.data.title?displayTaskName(selected.task_name):'来源任务'}
    </a> : '独立分析'}
    <time dateTime={selected.created_at}>{dateLabel(selected.created_at)}</time>
  </> : undefined
  const header = (reportActions:ReactNode) => <>
    <div className="ws-breadcrumb"><a href={back}>轨迹库</a><span>/</span><span>轨迹详情</span>
      {original?<span>原始执行步骤</span>:null}
      {jobId||original ? <a href={current}>查看当前分析</a> : null}
    </div>
    <TraceDiagnosisHeading trace={trace}
      status={!jobId && job?.business_outdated && latest?.status === 'completed' ? 'outdated' : (jobId ? selected?.status : latest?.status) ?? 'pending'}
      context={context} actions={<div className="ws-detail-nav">
        <a className="secondary" href={back}><ArrowLeft size={15}/>返回轨迹库</a>
        {reportActions}
      </div>}/>
    {showingPrevious ? <div className="ws-warning trace-result-source">
      <span>{running ? '新分析正在处理，当前显示上次完成的结果。' : '最近一次分析未产出结果，当前显示上次完成的结果。'}</span>
      <a href={'#' + libraryResultPath(id, params, latest.job_id)}>查看本次分析</a>
    </div> : null}
  </>

  return <><TraceDiagnosisDetail key={id + ':' + (jobId ?? (original?'original':'current'))} trace={trace} job={job} header={header} historyParams={listParams} initialSelection={initial}
    activity={jobId ? null : latest} readOnly={pinned || showingPrevious && running}
    source={selected?.run_id && !selected.run_cancelled && selected.task_id && !running && !showingPrevious
      ? {taskName:selected.task_name ?? selected.task_id,model:selected.model,mode:selected.diagnosis_mode} : undefined}
    onReanalyzed={jobId ? () => go(libraryResultPath(id,listParams),true) : undefined}
    moreActions={<DeleteRecord id={id} name={trace.data.title} kind="trace" blocked={traceDeletionBlock(task_count,running)}
      onDeleted={()=>{onDeleted(id);go(libraryPath(listParams),true)}}/>}
    actions={jobId ? null : needsOutcome ? <button type="button" className="primary small" disabled={busy || running}
      onClick={() => setEditingOutcome(true)}>
      <SquarePen size={14} aria-hidden="true"/>补充业务结果
    </button> : <>
    <button type="button" className="secondary small" disabled={busy || running}
      title={running ? '分析结束后可修改业务结果' : undefined}
      onClick={() => setEditingOutcome(true)}>
      <SquarePen size={14} aria-hidden="true"/>编辑业务结果
    </button>
    <button type="button" className={job?.status==='completed' ? 'secondary small' : 'primary small'} disabled={busy || running || !!failureBlock} title={failureBlock}
      onClick={() => openLibraryTask(listParams, [{id, title:trace.data.title, outcome:trace.data.outcome,
        input_format:traceSource(trace).format, diagnosis:latest?.status}])}>
      <Play size={14} aria-hidden="true"/>{job?.business_outdated ? '按最新结果新建任务' : job?.status === 'completed' ? '新建分析任务' : '启动分析'}
    </button></>}/>
    {editingOutcome ? <TraceOutcomeDialog targets={[{id,title:trace.data.title,outcome:trace.data.outcome,
      outcome_deviation:trace.data.outcome_deviation,business_analysis:trace.data.business_analysis,
      business_revision:trace.data.business_revision ?? 0,
      has_result:job?.status === 'completed'}]}
      onClose={() => setEditingOutcome(false)}/> : null}
  </>
}
