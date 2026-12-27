import {trackTask} from '../quality/navigation'
import DiagnosisDepthField, {defaultDiagnosisLevel, diagnosisDepthLabel, diagnosisLevelFor} from '../diagnosis/DiagnosisDepthField'
import DiagnosisModelField, {useDiagnosisModels} from './DiagnosisModelField'
import type {DiagnosisLevel,DiagnosisMode} from '../../types'
import {improvementPath,openDiscovery} from '../improvements/improvements'
import {useCallback,useEffect,useLayoutEffect,useRef,useState} from 'react'
import {Play,RotateCcw} from 'lucide-react'
import {uiText} from '../../branding'
import {dateLabel,post} from '../../api'
import {displayTaskName,taskKindNames} from './taskNames'
import {TaskActions} from './TaskControls'
import TraceReanalysis, {taskAnalysisSource} from '../traces/TraceReanalysis'
import {Dialog} from '../../components/Dialog'
import Pagination from '../../components/Pagination'
import TableSelection, {PageSelection, useSelectionRequest} from '../../components/TableSelection'
import TaskReviewDialog from './TaskReviewDialog'
import Tabs from '../../components/Tabs'
import {Badge,diagnosisStatus,filterQuery,useTrajectoryFormats,listKey,listScroll,reviewStatus,taskPath,tracePath,useResource,useWorkspace} from '../../workspace'
import type {ActionResult,AnalysisRun,AnalysisTask,Counts,RunPage,TaskRow} from '../../workspace'

const selections=new Map<string,{filter:string;ids:string[]}>()

type TaskScope={task:AnalysisTask;run:AnalysisRun|undefined;successOnly:boolean}

function TaskStats({counts,id,successOnly}: {counts:Counts;id:string;successOnly:boolean}) {
  const c=(key:string)=>counts[key]??0
  const remaining=c('pending')+c('queued')+c('running')
  const reviewed=[c('reviewed')&&`已复核 ${c('reviewed')} 条`,c('review_waived')&&`免复核 ${c('review_waived')} 条`]
    .filter(Boolean).join(' · ')
  return <div className="ws-stats" data-quality-only={successOnly}>
    <div><span>任务轨迹</span><strong>{c('total')}<small>条</small></strong>
      <p>业务失败 {c('business_failed')} · 业务成功 {c('business_succeeded')}</p></div>
    <div><span>分析完成</span><strong>{c('completed')}<small>/ {c('total')}</small></strong>
      {remaining>0?<p>待分析 {c('pending')} · 排队 / 运行 {c('queued')+c('running')}</p>:null}</div>
    <div><span>分析失败</span><strong className={c('failed')?'ws-error':''}>{c('failed')}<small>条</small></strong>
      {c('failed')>0?<p><a href={'#/tasks/'+id+'?diagnosis=failed'}>查看失败轨迹</a></p>:null}</div>
    {!successOnly?<div><span>待人工复核</span><strong>{c('review_pending')}<small>条</small></strong>
      {c('review_pending')>0?<p><a href={'#/tasks/'+id+'?review=pending'}>查看待复核轨迹</a></p>:
        reviewed?<p>{reviewed}</p>:null}</div>:null}
  </div>
}

export default function TaskDetail({id,params}:{id:string;params:URLSearchParams}) {
  const {version,busy,config,action,go}=useWorkspace(),{data:task,error}=useResource<AnalysisTask>(`/tasks/${id}`,version,2000)
  const [modal,setModal]=useState(false),[startError,setStartError]=useState('')
  const [diagnosisMode,setDiagnosisMode]=useState<DiagnosisLevel>(defaultDiagnosisLevel)
  const [modelId,setModelId]=useState('')
  const models=useDiagnosisModels(modelId,modal)
  const runtime=models.selected?.runtime
  const [showStats,setShowStats]=useState(false)
  const close=useCallback(()=>setModal(false),[])
  const run=task?.runs[0]
  const requestedTab=params.get('tab')||''
  const tab=requestedTab==='config'?'config':'data'
  const {data:legacy} = useResource<{report:{id:string}|null}>(requestedTab==='improvements'&&run
    ? '/tasks/'+id+'/runs/'+run.id+'/improvements' : null)
  useEffect(()=>{
    if(legacy?.report)go(improvementPath(legacy.report.id),true)
  },[legacy,go])
  function openStart(){
    const runModel=run?.config.model_connection_id
    setModelId(task?.model_connection_id??(typeof runModel==='string'?runModel:''))
    setDiagnosisMode(diagnosisLevelFor((run?.config.diagnosis_mode as DiagnosisMode|undefined)??task?.diagnosis_mode))
    setStartError('')
    setModal(true)
  }
  const query=new URLSearchParams(params)
  query.delete('run')
  query.delete('improvement')
  query.delete('category')
  if(requestedTab==='history')query.delete('tab')
  const canonicalQuery=query.toString()
  useEffect(()=>{
    if(params.toString()!==canonicalQuery)go(taskPath(id,new URLSearchParams(canonicalQuery)),true)
  },[canonicalQuery,go,id,params])
  function switchTab(next:string){const q=new URLSearchParams(query);q.set('tab',next);go(taskPath(id,q))}
  async function start(){
    if(!models.selected||models.error)return
    const result=await action(()=>post<{run_id:string}>(`/tasks/${id}/runs`,{
      diagnosis_mode:diagnosisMode,model_connection_id:models.selected?.id,
    }),run?'轨迹已加入重新分析队列':'轨迹已加入分析队列',setStartError)
    if(result){
      close()
      query.delete('tab')
      go(taskPath(id,query),true)
    }
  }
  if(error&&!task)return <div className="empty"><h1>无法读取任务</h1><p role="alert">{error}</p><a href="#/tasks">返回任务列表</a></div>
  if(!task)return <div className="empty">正在读取任务…</div>
  const active=task.counts.running>0||task.counts.queued>0||!!run?.improvement_active
  const single=task.input_count===1
  const rerunLabel=single?'重新分析任务（1 条）':`重新分析全部（${task.input_count} 条）`
  const successOnly=task.input_count>0&&task.counts.business_succeeded===task.input_count
  const mode=(run?.config.diagnosis_mode as DiagnosisMode|undefined)??'trajdebug'
  return <><div className="ws-breadcrumb"><a href="#/tasks">分析任务</a><span>/</span><span>{taskKindNames.diagnosis}</span>
    <a href={trackTask(id)} title="查看所属 Agent 版本的业务结果与最新诊断">质量跟踪</a></div>
    <div className="ws-heading">
      <div className="ws-heading-title ws-task-title"><h1 title={task.name}>{displayTaskName(task.name)}</h1><Badge value={run?.status??task.status}/></div>
      <div className="ws-actions">
      {task.discovery?<a className="primary" title={task.discovery.name} href={'#/issues/'+task.discovery.id}>查看本轮挖掘结果</a>:null}
      {run&&!successOnly&&run.counts.completed>0?<button className={task.discovery?'secondary':'primary'} disabled={busy||active}
        title="以本轮诊断为范围，先核对归因证据" onClick={()=>openDiscovery({source_task_id:id,source_run_id:run.id})}>{taskKindNames.discovery}</button>:null}
      <TaskActions kind="diagnosis" id={id} name={task.name}
        exportUrl={run?`/api/tasks/${id}/runs/${run.id}/export`:undefined}
        blocked={active?'仍有任务在排队或运行，请等待完成后再删除。':undefined}
        primary={run&&!run.read_only?<button type="button" className={successOnly||!run.counts.completed?'primary':'secondary'} disabled={busy||active} onClick={openStart}
          title={active?'请等待当前分析和建议生成结束':undefined}>
          <RotateCcw size={16} aria-hidden="true"/>{rerunLabel}
        </button>:null}/>
      </div>
    </div>
  {run?<div className="ws-run-row">
    <span className="muted">{successOnly?'过程质量评估':diagnosisDepthLabel(mode,true)} · {String(run.config.model||'历史配置')} · {dateLabel(run.created_at)}</span>
  </div>:null}
  {run?<div className="ws-task-overview" data-expanded={showStats} onKeyDown={event=>{if(event.key==='Escape')setShowStats(false)}}>
    <button type="button" className="text-button" aria-controls="task-stats" aria-expanded={showStats}
      onClick={()=>setShowStats(!showStats)}>{showStats?'收起任务概览':'查看任务概览'}</button>
    <div id="task-stats"><TaskStats id={id} counts={run.counts} successOnly={successOnly}/></div>
  </div>:null}
  <Tabs id="task" label="任务内容" className="ws-tabs" items={[{id:'data',label:'轨迹列表'},{id:'config',label:'数据与配置'}]} active={tab} onChange={switchTab}/>
  <div className={tab==='config'?'ws-content-scroll':'ws-fit-route'} role="tabpanel" key={tab}
    id={`task-panel-${tab}`} aria-labelledby={`task-tab-${tab}`}>
  {tab==='data'?<>
    {!run?<div className="ws-surface ws-draft-banner"><div><h2>共 {task.input_count} 条轨迹待分析</h2></div>
      <button className="primary" disabled={busy} onClick={openStart}><Play size={15}/>启动分析</button>
    </div>:null}
    <TraceTable key={`${id}/${run?.id??'draft'}`} task={task} run={run} successOnly={successOnly} params={query}/>
  </>:<TaskConfig task={task} run={run} successOnly={successOnly}/>}</div>
  {modal?<Dialog title={run?(single?'重新分析任务中的 1 条轨迹？':`重新分析全部 ${task.input_count} 条轨迹？`):'启动首次分析'} onClose={close} busy={busy}>
    <div className="modal-body">
      {run?<>
        {filterQuery(query)?<p className="ws-warning">包含筛选范围外的轨迹，勾选不会改变分析范围。</p>:null}
        <p>沿用任务的业务结果和偏差说明，更新当前任务的分析结果。如需单独保留结果，可复制任务。</p>
      </>:<p>使用当前任务的 {task.input_count} 条轨迹。</p>}
      <DiagnosisModelField options={models} onChange={setModelId} disabled={busy}/>
      <details className="model-runtime-summary"><summary>运行参数</summary>
      <dl className="settings-list">
        <dt>提示词语言</dt><dd>{task.prompt_language==='zh'?'中文':'English'}</dd>
        {runtime?<><dt>轨迹并发上限</dt><dd>{config?.concurrency??'—'}</dd>
          <dt>模型请求并发上限</dt><dd>{config?.llm_concurrency??'—'}</dd>
          <dt>请求重试次数</dt><dd>{runtime.max_retries}</dd>
          <dt>请求超时</dt><dd>{runtime.timeout} 秒</dd>
          <dt>输出上限</dt><dd>{runtime.max_tokens} tokens</dd>
          {!successOnly&&diagnosisMode==='deep'?<><dt>聚类 JSON 模式</dt><dd>{runtime.cluster_json_mode?'已开启':'已关闭'}</dd></>:null}
        </>:null}
      </dl></details>
      {successOnly?<p>全部轨迹将评估执行效率和异常恢复。</p>:<DiagnosisDepthField value={diagnosisMode} onChange={setDiagnosisMode} disabled={busy}/>}
      {startError?<p role="alert" className="error-inline">{startError}</p>:null}
    </div>
    <footer><button className="secondary" disabled={busy} onClick={close}>取消</button>
      <button className="primary" disabled={busy||!models.selected||!!models.error||active} onClick={()=>void start()}>{busy?'正在提交…':run?`确认重新分析（${task.input_count} 条）`:'开始分析'}</button>
    </footer>
  </Dialog>:null}</>
}

function DiagnosisCells({row}:{row:TaskRow}) {
  const completed=row.diagnosis==='completed'
  const current=completed&&row.outcome==='failed'&&row.review_status!=='rejected'
  const review=row.review_status??'pending'
  return <>
    <td>{!current?'—':row.critical_step!=null?<strong>#{row.critical_step}</strong>:<span className="muted">未定位</span>}</td>
    <td className="ws-row-summary">{current&&row.summary?<span title={row.summary}>{row.summary}</span>:'—'}</td>
    <td>{completed?<><Badge value={review}>{reviewStatus[review]??'待复核'}</Badge>
      {review==='pending'&&row.review_reason?<small className="ws-review-reason">{row.review_reason}</small>:null}</>:'—'}</td>
  </>
}

function TraceTable({task,run,params,successOnly}:TaskScope & {params:URLSearchParams}) {
  const showDiagnosis=!!run&&!successOnly
  const source=taskAnalysisSource(task)
  const {formatLabel} = useTrajectoryFormats()
  const {version,busy,action,go,notify,openSettings,config,refresh}=useWorkspace()
  const runId=run?.id??'draft',scope=`${task.id}/${runId}`,filters=filterQuery(params)
  const [batch,setBatch]=useState<{kind:string;label:string;count:number;ids?:string[]}|null>(null)
  const [batchError,setBatchError]=useState('')
  const [reviewTargets,setReviewTargets]=useState<string[]|null>(null)
  const closeReview=useCallback(()=>setReviewTargets(null),[])
  const [showTools,setShowTools]=useState(false)
  const closeBatch=useCallback(()=>setBatch(null),[])
  const requestedPage=Number(params.get('page'))
  const page=Number.isSafeInteger(requestedPage)&&requestedPage>0?requestedPage:1,size=[10,20,50].includes(Number(params.get('page_size')))?Number(params.get('page_size')):10
  const traceListPath=`/tasks/${task.id}/runs/${runId}/traces`
  const path=`${traceListPath}?page=${page}&page_size=${size}${filters?'&'+filters:''}`
  const {data,error}=useResource<RunPage>(path,version,run?1800:0)
  const allSelection=useSelectionRequest(`${traceListPath}?selection=true&${filters}`)
  const tableViewport=useRef<HTMLDivElement>(null)
  const [selected,setSelected]=useState<string[]>(()=>{const saved=selections.get(scope);return saved?.filter===filters?saved.ids:[]})
  const urlSearch=params.get('search')||'',[searchValue,setSearchValue]=useState(urlSearch)
  const composing=useRef(false)
  useEffect(()=>setSearchValue(urlSearch),[urlSearch])
  const previousFilter=useRef(filters),restored=useRef('')
  const readonly=!run||data?.read_only||run.read_only,counts=data?.counts??run?.counts??task.counts
  const pageIds=data?.items.map(r=>r.id)??[],selectedIds=new Set(selected)
  const selectionBusy=busy||allSelection.loading
  function select(ids:string[]){selections.set(scope,{filter:filters,ids});setSelected(ids)}
  function selectPage(checked:boolean){
    const currentPage=new Set(pageIds)
    select(checked?[...new Set([...selected,...pageIds])]:selected.filter(id=>!currentPage.has(id)))
  }
  useEffect(()=>{if(previousFilter.current!==filters){previousFilter.current=filters;selections.set(scope,{filter:filters,ids:[]});setSelected([])}},[scope,filters])
  useEffect(()=>{if(data&&data.page!==page){const q=new URLSearchParams(params);q.set('page',String(data.page));go(taskPath(task.id,q),true)}},[data?.page,page,task.id])
  const restoreKey=listKey(task.id,params)
  const focusId=params.get('focus')
  useLayoutEffect(()=>{
    const viewport=tableViewport.current
    if(!viewport||!data||data.page!==page||data.page_size!==size||restored.current===restoreKey)return
    restored.current=restoreKey
    viewport.scrollTop=listScroll.get(restoreKey)??0
    const row=focusId?document.getElementById(`row-${focusId}`):null
    if(!row||!viewport.contains(row))return
    const bounds=viewport.getBoundingClientRect()
    const rowBounds=row.getBoundingClientRect()
    const rowsTop=bounds.top+(viewport.querySelector('thead')?.offsetHeight??0)
    if(rowBounds.top<rowsTop)viewport.scrollTop+=rowBounds.top-rowsTop
    else if(rowBounds.bottom>bounds.bottom)viewport.scrollTop+=rowBounds.bottom-bounds.bottom
  },[data,focusId,restoreKey,page,size])
  function query(patch:Record<string,string>,reset=false){const q=new URLSearchParams(params);q.delete('focus');Object.entries(patch).forEach(([k,v])=>v==='all'||v===''?q.delete(k):q.set(k,v));if(reset){q.set('page','1');select([])}go(taskPath(task.id,q),reset)}
  function ask(kind:string,label:string,count:number,ids?:string[]){
    setBatchError('')
    setShowTools(false)
    setBatch({kind,label,count,ids})
  }
  async function perform(){
    if(!batch||!run)return
    const {kind,ids}=batch
    const result=await action(()=>post<ActionResult>(`/tasks/${task.id}/runs/${run.id}/actions`,{action:kind,...(ids?{trace_ids:ids}:{})}),undefined,setBatchError)
    if(!result)return
    closeBatch()
    if(result.enqueued&&ids)select([])
    notify(result.enqueued
      ? `已提交 ${result.enqueued} 条诊断请求${result.skipped.length?`，跳过 ${result.skipped.length} 条不适用的轨迹`:''}`
      : result.skipped[0]?.reason||'所选范围内没有需要处理的轨迹')
  }
  function open(row:TaskRow){listScroll.set(restoreKey,tableViewport.current?.scrollTop??0);go(tracePath(task.id,row.id,params))}
  const exportSelected='/api/tasks/'+task.id+'/runs/'+runId+'/export?'+new URLSearchParams(selected.map(id=>['trace_id',id]))
  return <><div className="ws-task-table-tools" data-expanded={showTools} onKeyDown={event=>{if(event.key==='Escape')setShowTools(false)}}>
  <button type="button" className="secondary small ws-table-tools-toggle" aria-expanded={showTools} aria-controls="task-table-controls"
    onClick={()=>setShowTools(!showTools)}>{run?'筛选与批量操作':'筛选轨迹'}{filters?' · 已筛选':''}{selected.length?` · 已选 ${selected.length} 条`:''}</button>
  <div id="task-table-controls">
  {run&&(counts.pending>0||counts.failed>0)?<div className="ws-toolbar">
    <div className="ws-actions">
      {counts.pending>0?<button className="primary" disabled={busy||readonly}
        onClick={()=>ask('pending','诊断待处理轨迹',counts.pending)}>诊断待处理轨迹（{counts.pending}）</button>:null}
      {counts.failed>0?<button className="secondary" disabled={busy||readonly}
        onClick={()=>ask('retry_failed','重试失败诊断',counts.failed)}>重试失败诊断（{counts.failed}）</button>:null}
    </div>
    <span className="muted ws-batch-scope">{readonly?'历史记录只读':'对整个任务生效，包含筛选范围外的轨迹'}</span>
  </div>:null}
  <div className="ws-filters"><input type="search" aria-label="搜索轨迹" placeholder="搜索标题、Agent、ID 或来源" value={searchValue}
    onCompositionStart={()=>{composing.current=true}}
    onCompositionEnd={event=>{composing.current=false;query({search:event.currentTarget.value},true)}}
    onChange={event=>{setSearchValue(event.target.value);if(!composing.current)query({search:event.target.value},true)}}/><select aria-label="诊断状态" value={params.get('diagnosis')||'all'} onChange={e=>query({diagnosis:e.target.value},true)}><option value="all">全部诊断状态</option>{Object.entries(diagnosisStatus).map(([k,v])=><option key={k} value={k}>{v}</option>)}</select><select aria-label="业务结果" value={params.get('business')||'all'} onChange={e=>query({business:e.target.value},true)}><option value="all">全部业务结果</option><option value="failed">业务失败</option><option value="succeeded">业务成功</option><option value="unknown">结果未知</option></select>{showDiagnosis?<select aria-label="复核状态" value={params.get('review')||'all'} onChange={e=>query({review:e.target.value},true)}><option value="all">全部复核状态</option><option value="pending">待复核</option>{Object.entries(reviewStatus).map(([k,v])=><option key={k} value={k}>{v}</option>)}</select>:null}{filters?<button className="text-button" onClick={()=>{select([]);go(taskPath(task.id,new URLSearchParams({...(run?{run:runId}:{}),page_size:String(size)})),true)}}>清除筛选</button>:null}</div>
  </div></div>
  {allSelection.error?<p className="error-inline" role="alert">{allSelection.error}</p>:null}
  {error?<p className="error-inline" role="alert">{error}</p>:null}
  <p className="ws-table-scroll-hint muted">横向滑动可查看其余列</p>
  <section className="ws-surface ws-table-frame" aria-busy={!data&&!error}>
    {run?<TableSelection selectedIds={selectedIds} total={data?.total??0} pageSize={size} loading={allSelection.loading}
      disabled={selectionBusy||!data} onAll={checked=>checked?void allSelection.load<string>(select):select([])}>
      <div className="ws-actions">
        {showDiagnosis&&!readonly?<button className="primary small" disabled={selectionBusy} onClick={()=>setReviewTargets(selected)}>批量复核</button>:null}
        {showDiagnosis?<button className="secondary small" disabled={selectionBusy}
          onClick={()=>openDiscovery({source_task_id:task.id,source_run_id:run.id,trace_ids:selected})}>共性挖掘（所选诊断）</button>:null}
        {!readonly?<button className="secondary small" disabled={selectionBusy} onClick={()=>ask('diagnose','诊断所选轨迹',selected.length,selected)}>诊断所选</button>:null}
        <a className="text-button" href={exportSelected} download>导出所选</a>
      </div>
    </TableSelection>:null}
    <div ref={tableViewport} className="ws-table-scroll" role="region" aria-label="任务轨迹表格" tabIndex={0}>
      <table className="ws-trace-table">
        <thead><tr>
          <th className="ws-select-cell">{run?<PageSelection pageIds={pageIds} selectedIds={selectedIds}
            disabled={selectionBusy||!data} onPage={selectPage}/>:null}</th><th>轨迹 / 来源</th><th>Agent / 版本</th><th>业务结果</th><th>诊断状态</th>
          {showDiagnosis?<><th>关键步骤</th><th>诊断结论</th><th>人工复核</th></>:null}
        </tr></thead>
        <tbody>{data?.items.map(r=><tr key={r.id} aria-selected={selectedIds.has(r.id)} id={`row-${r.id}`} className={params.get('focus')===r.id?'ws-focused-row':''}>
          <td>{run?<input type="checkbox" aria-label={`选择轨迹 ${r.id}`} checked={selectedIds.has(r.id)} disabled={selectionBusy}
            onChange={e=>select(e.target.checked?[...selected,r.id]:selected.filter(id=>id!==r.id))}/>:null}</td>
          <td>
            <a href={'#'+tracePath(task.id,r.id,params)} className="ws-trace-title" title={r.title} onClick={event=>{
              if(event.metaKey||event.ctrlKey||event.shiftKey||event.altKey)return
              event.preventDefault()
              open(r)
            }}>{r.title}</a>
            <small>{formatLabel(r.input_format)} · {r.steps} 条消息</small>
          </td>
          <td className="ws-agent-cell">{r.agent_name||<span className="muted">未识别</span>}<small>{r.agent_version||'未标注'}</small></td>
          <td><Badge value={r.outcome}>{r.outcome==='failed'?'业务失败':r.outcome==='succeeded'?'业务成功':'结果未知'}</Badge></td>
          <td>
            <div className="ws-diagnosis-state">
              <Badge value={r.diagnosis}>{r.analysis_kind==='process_quality'&&r.diagnosis==='completed'?'已评估':diagnosisStatus[r.diagnosis]}</Badge>
              {!readonly&&task.input_count>1&&r.job_id&&r.mode==='live'&&r.diagnosis==='completed'&&r.outcome!=='unknown'
                ? <TraceReanalysis key={r.job_id} inline jobId={r.job_id} title={r.title} source={source}
                    quality={r.analysis_kind==='process_quality'}/>
                : null}
            </div>
            {r.diagnosis==='running'||r.diagnosis==='queued'?<small>{uiText(r.stage)} · {r.progress??0}%</small>:
              r.error?<small className="ws-error" title={uiText(r.error)}>请求失败 · {r.attempts} 次尝试</small>:null}
          </td>
          {showDiagnosis?<DiagnosisCells row={r}/>:null}
        </tr>)}</tbody>
      </table>
    </div>
    {!data||!data.items.length?<div className="empty">{data?'没有符合条件的轨迹，可清除筛选后再试。':error?<button className="secondary" onClick={refresh}>重新加载轨迹</button>:'正在读取轨迹列表…'}</div>:null}
    <Pagination page={data?.page??1} pages={data?.pages??1} pageSize={size} total={data?.total??0} onPage={n=>{if(!data||n===data.page)return;query({page:String(n)})}} onSize={n=>query({page_size:String(n),page:'1'})} loading={!data}/></section>
  {batch?<Dialog title={batch.label} onClose={closeBatch} busy={busy}>
    <div className="modal-body">
      <p>{batch.ids?`处理已勾选的 ${batch.count} 条轨迹，包含跨页选择。`:`预计处理 ${batch.count} 条符合条件的轨迹，包含筛选范围以外的轨迹。`}</p>
      <p className="muted">仅提交符合条件的轨迹，已完成和正在分析的轨迹会跳过。</p>
      {batchError?<p className="error-inline" role="alert">{batchError}</p>:null}
      {!config?.ready?<button className="text-button" onClick={()=>{closeBatch();openSettings()}}>查看模型设置</button>:null}
    </div>
    <footer><button className="secondary" disabled={busy} onClick={closeBatch}>取消</button><button className="primary" disabled={busy} onClick={()=>void perform()}>{busy?'正在提交…':'确认提交'}</button></footer>
  </Dialog>:null}
  {run&&reviewTargets?<TaskReviewDialog path={`/tasks/${task.id}/runs/${run.id}/reviews`} ids={reviewTargets}
    onClose={closeReview} onUpdated={select}/>:null}</>
}

function TaskConfig({task,run,successOnly}:TaskScope) {
  const {formatLabel} = useTrajectoryFormats()
  const c=run?.config
  return <section className="ws-surface ws-config">
    <h3>数据范围</h3><dl>{task.name!==displayTaskName(task.name)?<><dt>原始名称</dt><dd>{task.name}</dd></>:null}<dt>轨迹数量</dt><dd>{task.input_count} 条</dd>{task.agent_names||task.agent?<><dt>Agent</dt><dd>{task.agent_names||task.agent}</dd></>:null}
    {task.version?<><dt>版本</dt><dd>{task.version}</dd></>:null}<dt>数据格式</dt><dd>{task.formats.map(formatLabel).join('、')}</dd><dt>业务结果</dt><dd>失败 {task.counts.business_failed??0} / 成功 {task.counts.business_succeeded??0}</dd><dt>创建时间</dt><dd>{dateLabel(task.created_at)}</dd>{task.goal?<><dt>排查目标</dt><dd>{task.goal}</dd></>:null}</dl><h3>分析配置</h3>{c?<><dl><dt>分析开始时间</dt><dd>{dateLabel(run!.created_at)}</dd>
      {successOnly?<><dt>分析方式</dt><dd>过程质量评估</dd></>:
        <><dt>诊断等级</dt><dd>{diagnosisDepthLabel((c.diagnosis_mode as DiagnosisMode|undefined)??'trajdebug')}</dd></>}
      <dt>提示词语言</dt><dd>{c.prompt_language==='zh'?'中文':'English'}</dd><dt>诊断模型</dt><dd>{String(c.model||'未保留')}</dd><dt>接口地址</dt><dd>{String(c.base_url||'未保留')}</dd><dt>轨迹并发上限</dt><dd>{String(c.concurrency??'未保留')}</dd><dt>启动时模型请求并发上限</dt><dd>{String(c.llm_concurrency??'未保留')}</dd><dt>请求重试次数</dt><dd>{String(c.max_retries??'未保留')}</dd><dt>请求超时</dt><dd>{c.timeout==null?'未保留':`${String(c.timeout)} 秒`}</dd><dt>输出上限</dt><dd>{c.max_tokens==null?'未保留':`${String(c.max_tokens)} tokens`}</dd>
      {!successOnly?<><dt>聚类 JSON 模式</dt><dd>{c.cluster_json_mode==null?'未保留':c.cluster_json_mode?'已开启':'已关闭'}</dd></>:null}
    </dl>{c.note?<p className="ws-info">{String(c.note)}</p>:null}</>:<p className="muted">尚未启动分析。启动时保存当前执行配置。</p>}</section>
}
