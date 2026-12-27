import {useLayoutEffect, useRef, useState} from 'react'
import {displayTaskName} from './taskNames'
import {CopyTask} from './TaskControls'
import {Plus} from 'lucide-react'
import DeleteRecord, {DeleteRecords} from '../../components/DeleteRecord'
import Pagination from '../../components/Pagination'
import TableSelection from '../../components/TableSelection'
import {improvementPath, statusLabels, type ImprovementStatus} from '../improvements/improvements'
import {inspectionResultFilters,taskLabels} from '../inspections/inspections'
import {patternTaskPath} from '../patterns/patterns'
import {dateLabel} from '../../api'
import {Badge,useResource,useWorkspace} from '../../workspace'
import type {AnalysisTask} from '../../workspace'

let lastFilters={search:'',status:'all',kind:'all'}

function needsAttention(task:AnalysisTask) {
  if(['partial','failed','insufficient','pending'].includes(task.status))return true
  const {counts}=task
  // Only unresolved evidence gaps and conflicts require investigation in a business assessment.
  if(task.kind==='inspection')return counts.failed>0||counts.review_pending>(counts.ready_to_adopt??0)
  return (task.kind==null||task.kind==='diagnosis')&&(counts.failed>0||counts.review_pending>0)
}

function taskContext(task:AnalysisTask) {
  if(task.kind==='failure_patterns')return '历史失败模式'
  const kind=task.kind==='discovery'?'共性问题':task.kind==='inspection'?'智能质检':task.kind==='improvement'?'改进建议':'轨迹诊断'
  const agent=(task.agent_count??0)>1?`${task.agent_count} 个 Agent`:task.agent_names||task.agent
  const versions=[...new Set(task.agent_versions?.map(r=>r.agent_version||'未标注'))]
  const release=versions.length===1?versions[0]:versions.length?versions.length+' 个版本':task.version
  return [task.name.includes(kind)?null:kind,agent && !task.name.includes(agent)?agent:null,release&&!task.name.includes(release)?release:null].filter(Boolean).join(' · ')
}

function TaskResult({task,href}:{task:AnalysisTask;href:string}) {
  const {status,counts}=task
  if(status==='draft')return <span className="muted">尚未启动</span>
  if(task.kind==='failure_patterns')return <span>{counts.repeated} 个重复模式</span>
  const improvement=task.kind==='improvement'||task.kind==='discovery'
  const active=status==='running'||status==='queued'
  const done=(improvement?task.processed:counts.completed)??0
  const total=(improvement?task.agent_count:task.kind==='inspection'?counts.included:task.input_count)??0
  const progress=active?<><span>已完成 {done} / {total} {improvement?'组':'条'}</span>
    <progress aria-label={task.name+(improvement?'生成进度':task.kind==='inspection'?'质检进度':'诊断进度')} max={total||1} value={done}/></>:null
  if(task.kind==='inspection'){
    const results=inspectionResultFilters(counts).filter(([,,count])=>count>0)
    return <>{progress}<div className="task-next">
      {results.map(([key,label,count])=><a key={key} href={href+'?filter='+key}>{label} {count}</a>)}
      {!active&&!results.length&&counts.skipped>0?<a href={href+'?record=skipped'}>已全部跳过</a>:null}
    </div></>
  }
  if(active&&(!counts.failed&&!counts.review_pending||improvement))return progress
  if(task.kind==='discovery')return <span>{task.repeated??0} 个共性问题 · {task.singletons??0} 个单例</span>
  if(improvement)return <span>{task.suggestions??0} 条建议</span>
  if(!counts.failed&&!counts.pending&&!counts.review_pending){
    const reviewed=counts.reviewed??0,waived=counts.review_waived??0
    return <span>{[reviewed?`已复核 ${reviewed} 条`:'',waived?`免复核 ${waived} 条`:''].filter(Boolean).join(' · ')||`已分析 ${done} 条`}</span>
  }
  return <>{progress}<div className="task-next">
    {counts.failed>0?<a href={href+'?diagnosis=failed'}>{counts.failed} 条分析失败</a>:null}
    {counts.pending>0?<a href={href+'?diagnosis=pending'}>{counts.pending} 条待分析</a>:null}
    {counts.review_pending>0?<a href={href+'?review=pending'}>{counts.review_pending} 条待复核</a>:null}
  </div></>
}

export default function TaskList(){
  const {version,refresh,busy}=useWorkspace(),{data:tasks,error}=useResource<AnalysisTask[]>('/tasks?kind=all',version,2500)
  const [search,setSearch]=useState(lastFilters.search),[status,setStatus]=useState(lastFilters.status),[kind,setKind]=useState(lastFilters.kind)
  const [requestedPage,setPage]=useState(1),[pageSize,setPageSize]=useState(10)
  const [selected,setSelected]=useState<ReadonlySet<string>>(new Set())
  function updateFilters(next:Partial<typeof lastFilters>){lastFilters={...lastFilters,...next};setSearch(lastFilters.search);setStatus(lastFilters.status);setKind(lastFilters.kind);setPage(1);setSelected(new Set())}
  const keyword=search.trim().toLowerCase()
  const matches=(tasks??[]).filter(t=>(kind==='all'||(t.kind??'diagnosis')===kind) &&
    (!keyword||[t.name,displayTaskName(t.name,t.kind==='improvement'),t.agent,t.agent_names,t.version,taskContext(t),...(t.agent_versions??[]).map(v=>v.agent_version)]
      .some(value=>value?.toLowerCase().includes(keyword))))
  const filters=[
    {id:'all',label:'全部任务',items:matches},
    {id:'attention',label:'需处理',items:matches.filter(needsAttention)},
    {id:'completed',label:'已完成',items:matches.filter(t=>t.status==='completed')},
    {id:'draft',label:'草稿',items:matches.filter(t=>t.status==='draft')},
  ]
  const filtered=filters.find(item=>item.id===status)?.items??matches
  const selectedTasks=filtered.filter(task=>selected.has(task.id))
  const selectedIds=new Set(selectedTasks.map(task=>task.id))
  const pages=Math.max(1,Math.ceil(filtered.length/pageSize)),page=Math.min(requestedPage,pages)
  const currentPage=filtered.slice((page-1)*pageSize,page*pageSize)
  const hasFilters=!!search||status!=='all'||kind!=='all'
  const tableViewport=useRef<HTMLDivElement>(null)
  useLayoutEffect(()=>{if(tableViewport.current)tableViewport.current.scrollTop=0},[page,pageSize,search,status,kind])

  function selectTasks(ids:string[], checked:boolean){
    setSelected(previous=>{
      const next=new Set(previous)
      ids.forEach(id=>checked?next.add(id):next.delete(id))
      return next
    })
  }
  return <><div className="ws-heading"><h1>分析任务</h1><div className="ws-actions">
    <a className="primary" href="#/tasks/inspections/new"><Plus size={16}/>新建智能质检任务</a>
    <a className="primary" href="#/tasks/new"><Plus size={16}/>新建诊断任务</a>
    <a className="primary" href="#/issues/new"><Plus size={16}/>发现共性问题</a>
    <a className="secondary" href="#/tasks/improvements/new"><Plus size={16}/>新建改进建议任务</a></div></div>
  <div className="ws-toolbar">
    <div className="ws-segments" role="group" aria-label="任务状态">
      {filters.map(({id,label,items})=><button key={id} className={status===id?'active':''} aria-pressed={status===id}
        aria-label={label} aria-description={tasks?items.length+' 个任务':undefined}
        onClick={()=>updateFilters({status:id})}>{label}{tasks?<span className="ws-segment-count">{items.length}</span>:null}</button>)}
    </div>
    <div className="ws-actions">
      <select aria-label="任务类型" value={kind} onChange={event=>updateFilters({kind:event.target.value})}>
        <option value="all">全部任务类型</option>
        <option value="inspection">智能质检</option>
        <option value="diagnosis">轨迹诊断</option>
        <option value="discovery">共性问题</option>
        <option value="improvement">改进建议</option>
      </select>
      <input type="search" aria-label="搜索任务" placeholder="搜索任务或 Agent" value={search} onChange={e=>updateFilters({search:e.target.value,status})}/>
      <button className="text-button" disabled={!hasFilters} onClick={()=>updateFilters({search:'',status:'all',kind:'all'})}>清除筛选</button>
    </div>
  </div>
  {error?<div className="ws-actions" role="alert"><p className="error-inline">{error}</p><button className="secondary small" onClick={refresh}>重试加载</button></div>:null}
  <div className="ws-selection">
    <TableSelection pageIds={currentPage.map(task=>task.id)} selectedIds={selectedIds} total={filtered.length} disabled={busy||!tasks}
      onPage={checked=>selectTasks(currentPage.map(task=>task.id),checked)}
      onAll={checked=>setSelected(new Set(checked?filtered.map(task=>task.id):[]))}/>
    <strong aria-live="polite">已选 {selectedIds.size} 个任务</strong>
    <div className="ws-actions"><DeleteRecords records={selectedTasks} kind="task" onDeleted={ids=>selectTasks(ids,false)}/></div>
  </div>
  <section className="ws-surface ws-table-frame ws-task-frame" aria-busy={!tasks && !error}>
    <div ref={tableViewport} className="ws-table-scroll" role="region" aria-label="分析任务表格" tabIndex={0}>
      <table className="ws-task-table">
        <thead><tr><th>任务 / Agent</th><th>轨迹数</th><th>最新状态</th><th>进度与结果</th><th>创建时间</th><th>操作</th></tr></thead>
        <tbody>{currentPage.map(t=>{
          const pattern=t.kind==='failure_patterns'
          const improvement=t.kind==='improvement'||t.kind==='discovery'
          const href=t.kind==='discovery'?'#/issues/'+t.id:pattern?patternTaskPath(t.id):t.kind==='inspection'?'#/tasks/inspections/'+t.id:improvement?'#'+improvementPath(t.id):`#/tasks/${t.id}`
          const label=taskContext(t)
          return <tr key={t.id}><td><div className="ws-task-start">
            <input type="checkbox" aria-label={`选择任务 ${t.name}`} checked={selectedIds.has(t.id)} disabled={busy} onChange={event=>selectTasks([t.id],event.target.checked)}/>
            <div><a className="ws-task-name" href={href} title={t.name}>{displayTaskName(t.name,improvement)}</a>{label?<small title={t.agent_names||label}>{label}</small>:null}</div>
          </div></td>
          <td data-label="轨迹数">{t.input_count} 条{t.kind==='inspection'&&t.counts.skipped>0?<small>跳过 {t.counts.skipped} 条</small>:null}{improvement&&t.included!=null&&t.included!==t.input_count?<small>纳入 {t.included} 条</small>:null}</td>
          <td data-label="状态"><Badge value={t.status}>{improvement?statusLabels[t.status as ImprovementStatus]:t.kind==='inspection'?taskLabels[t.status as keyof typeof taskLabels]:undefined}</Badge>
          </td>
          <td data-label="进度与结果"><TaskResult task={t} href={href}/></td>
          <td className="muted" data-label="创建时间">{dateLabel(t.created_at)}</td>
          <td><div className="ws-actions"><a href={href}>查看</a>
            {t.kind!=='failure_patterns'?<CopyTask id={t.id} kind={t.kind??'diagnosis'} name={t.name}/>:null}
            <DeleteRecord id={t.id} name={t.name} kind={t.kind??'diagnosis'} compact onDeleted={()=>selectTasks([t.id],false)}/>
          </div></td></tr>
        })}</tbody>
      </table>
      {!filtered.length && !error ? <div className="empty" role="status">
        {tasks?.length ? <><h3>没有符合筛选条件的任务</h3><p>调整搜索关键词或清除筛选条件后重试。</p></> :
          tasks ? <><h3>暂无分析任务</h3><p>可先对轨迹进行智能质检，或在明确业务结果后新建诊断任务。</p></> : <p>正在加载分析任务…</p>}
      </div> : null}
    </div>
    {tasks?.length ? <Pagination entity="任务" unit="个" page={page} pages={pages} pageSize={pageSize} total={filtered.length} onPage={setPage} onSize={size=>{setPageSize(size);setPage(1)}}/> : null}
  </section>
  </>
}
