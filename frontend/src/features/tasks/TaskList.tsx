import {useLayoutEffect, useRef, useState} from 'react'
import {displayTaskName,taskKindLabel,taskKindNames,taskKinds} from './taskNames'
import {CopyTask,NewTask} from './TaskControls'
import StopTask from './StopTask'
import ActionMenu from '../../components/ActionMenu'
import DeleteRecord, {DeleteRecords} from '../../components/DeleteRecord'
import Pagination from '../../components/Pagination'
import TableSelection, {PageSelection} from '../../components/TableSelection'
import {improvementPath, statusLabels, type ImprovementStatus} from '../improvements/improvements'
import {inspectionResultFilters,taskLabels} from '../inspections/inspections'
import {patternTaskPath} from '../patterns/patterns'
import {dateLabel} from '../../api'
import {Badge,useResource,useWorkspace} from '../../workspace'
import type {AnalysisTask} from '../../workspace'

let lastFilters={search:'',status:'all',kind:'all'}

function unresolvedInspections({counts}:AnalysisTask) {
  return (counts.review_pending??0)-(counts.ready_to_adopt??0)
}

function needsAttention(task:AnalysisTask) {
  if(task.status==='cancelled')return false
  if(['waiting','partial','failed','insufficient','pending'].includes(task.status))return true
  const {counts}=task
  if(task.kind==='inspection')return counts.failed>0||unresolvedInspections(task)>0
  return (task.kind==null||task.kind==='diagnosis')&&(counts.failed>0||counts.review_pending>0)
}

function taskAgent(task:AnalysisTask){
  const agent=(task.agent_count??0)>1?`${task.agent_count} 个 Agent`:task.agent_names||task.agent
  const versions=[...new Set(task.agent_versions?.map(r=>r.agent_version||'未标注'))]
  const release=versions.length===1?versions[0]:versions.length?versions.length+' 个版本':task.version
  return [agent,release].filter(Boolean).join(' · ')
}

function taskLinks(task:AnalysisTask,href:string){
  const {counts,kind}=task
  if(task.status==='draft'||task.status==='cancelled')return []
  if(kind==='full'&&task.status==='waiting')return [{href,label:'继续分析',attention:true}]
  if(kind==='inspection'){
    const links=inspectionResultFilters(counts).map(([key,label,count])=>({
      href:href+'?filter='+key,label:count+' 条'+label,attention:key==='failed'
    }))
    // Original suggestions include deferred and resolved items. Only link to work that remains.
    const unresolved=unresolvedInspections(task)
    if(unresolved>0)links.push({href:href+'?record=unresolved',label:unresolved+' 条待核对',attention:true})
    if(!links.length&&counts.skipped>0)links.push({href:href+'?record=skipped',label:'已全部跳过',attention:false})
    return links
  }
  if(kind==='discovery'&&task.publication==='candidate')return [{href,label:'核对差异',attention:true}]
  if(kind==='discovery'&&task.publication==='stale')return [{href,label:'未发布',attention:true}]
  if(kind&&kind!=='diagnosis')return []
  return [
    {href:href+'?diagnosis=failed',label:counts.failed+' 条分析失败',attention:counts.failed>0},
    {href:href+'?diagnosis=pending',label:counts.pending+' 条待分析',attention:counts.pending>0},
    {href:href+'?review=pending',label:counts.review_pending+' 条建议复核',attention:counts.review_pending>0}
  ].filter(link=>link.attention)
}

function TaskProgress({task}:{task:AnalysisTask}){
  if(task.kind==='full')return <span className="ws-live-progress">{(task.stage??0)+1}/4 · {['结果质检','轨迹诊断','共性挖掘','改进建议'][task.stage??0]}</span>
  const grouped=task.kind==='improvement'||task.kind==='discovery'
  const done=grouped?(task.processed??0):(task.counts.completed??0)+(task.counts.failed??0)
  const total=(grouped?task.agent_count:task.kind==='inspection'?task.counts.included:task.input_count)??0
  if(!total)return null
  const progress=done+' / '+total+(grouped?' 组':' 条')
  return <span className="ws-live-progress">
    <progress aria-label={task.name+'进度'} aria-valuetext={'已处理 '+progress} max={total} value={done}/>
    {progress}
  </span>
}

export default function TaskList(){
  const {version,refresh,busy}=useWorkspace(),{data:tasks,error}=useResource<AnalysisTask[]>('/tasks?kind=all',version,2500)
  const [search,setSearch]=useState(lastFilters.search),[status,setStatus]=useState(lastFilters.status),[kind,setKind]=useState(lastFilters.kind)
  const [requestedPage,setPage]=useState(1),[pageSize,setPageSize]=useState(10)
  const [selected,setSelected]=useState<ReadonlySet<string>>(new Set())
  function updateFilters(next:Partial<typeof lastFilters>){lastFilters={...lastFilters,...next};setSearch(lastFilters.search);setStatus(lastFilters.status);setKind(lastFilters.kind);setPage(1);setSelected(new Set())}
  const keyword=search.trim().toLowerCase()
  const matches=(tasks??[]).filter(t=>(kind==='all'||(t.kind??'diagnosis')===kind) &&
    (!keyword||[t.name,displayTaskName(t.name,t.kind==='improvement'),t.agent,t.agent_names,t.version,taskKindLabel(t.kind),taskAgent(t),...(t.agent_versions??[]).map(v=>v.agent_version)]
      .some(value=>value?.toLowerCase().includes(keyword))))
  const filters=[
    {id:'all',label:'全部任务',items:matches},
    {id:'attention',label:'需处理',items:matches.filter(needsAttention)},
    {id:'completed',label:'已完成',items:matches.filter(t=>t.status==='completed')},
    {id:'cancelled',label:'已终止',items:matches.filter(t=>t.status==='cancelled')},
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
  return <><div className="ws-heading"><h1>分析任务</h1><NewTask/></div>
  <div className="ws-toolbar">
    <div className="ws-segments" role="group" aria-label="任务状态">
      {filters.map(({id,label,items})=><button key={id} className={status===id?'active':''} aria-pressed={status===id}
        aria-label={label} aria-description={tasks?items.length+' 个任务':undefined}
        onClick={()=>updateFilters({status:id})}>{label}{tasks?<span className="ws-segment-count">{items.length}</span>:null}</button>)}
    </div>
    <div className="ws-actions">
      <select aria-label="任务类型" value={kind} onChange={event=>updateFilters({kind:event.target.value})}>
        <option value="all">全部任务类型</option>
        {taskKinds.map(value=><option key={value} value={value}>{taskKindNames[value]}</option>)}
      </select>
      <input type="search" aria-label="搜索任务" placeholder="搜索任务或 Agent" value={search} onChange={e=>updateFilters({search:e.target.value,status})}/>
      {hasFilters?<button className="text-button" onClick={()=>updateFilters({search:'',status:'all',kind:'all'})}>清除筛选</button>:null}
    </div>
  </div>
  {error?<div className="ws-actions" role="alert"><p className="error-inline">{error}</p><button className="secondary small" onClick={refresh}>重试加载</button></div>:null}
  <section className="ws-surface ws-table-frame ws-task-frame" aria-busy={!tasks && !error}>
    <TableSelection selectedIds={selectedIds} total={filtered.length} pageSize={pageSize} disabled={busy||!tasks} unit="个任务"
      onAll={checked=>setSelected(new Set(checked?filtered.map(task=>task.id):[]))}>
      <div className="ws-actions"><DeleteRecords records={selectedTasks} kind="task" onDeleted={ids=>selectTasks(ids,false)}/></div>
    </TableSelection>
    <div ref={tableViewport} className="ws-table-scroll" role="region" aria-label="分析任务表格" tabIndex={0}>
      <table className="ws-task-table">
        <thead><tr>
          <th className="ws-select-cell"><PageSelection pageIds={currentPage.map(task=>task.id)} selectedIds={selectedIds}
            disabled={busy||!tasks} onPage={checked=>selectTasks(currentPage.map(task=>task.id),checked)}/></th>
          <th>任务名称</th><th>任务类型</th><th>Agent / 版本</th><th>轨迹数</th><th>状态</th><th>创建时间</th><th>操作</th>
        </tr></thead>
        <tbody>{currentPage.map(t=>{
          const pattern=t.kind==='failure_patterns'
          const improvement=t.kind==='improvement'||t.kind==='discovery'
          const href=t.kind==='full'?'#/tasks/full/'+t.id:t.kind==='discovery'?'#/issues/'+t.id:pattern?patternTaskPath(t.id):t.kind==='inspection'?'#/tasks/inspections/'+t.id:improvement?'#'+improvementPath(t.id):`#/tasks/${t.id}`
          const agent=taskAgent(t)
          const links=taskLinks(t,href)
          const active=t.status==='running'||t.status==='queued'
          const next=active?undefined:links.find(link=>link.attention)
          return <tr key={t.id} aria-selected={selectedIds.has(t.id)}>
            <td className="ws-select-cell"><input type="checkbox" aria-label={`选择任务 ${t.name}`} checked={selectedIds.has(t.id)} disabled={busy} onChange={event=>selectTasks([t.id],event.target.checked)}/></td>
            <td><a className="ws-task-name" href={href} title={t.name}>{displayTaskName(t.name,improvement)}</a></td>
            <td>{taskKindLabel(t.kind)}</td>
            <td><span className="ws-task-agent" title={t.agent_names||agent}>{agent||'—'}</span></td>
            <td>{t.input_count} 条</td>
            <td><div className="ws-status-cell">
              <Badge value={t.status}>{t.status==='waiting'?'等待确认':improvement?statusLabels[t.status as ImprovementStatus]:t.kind==='inspection'?taskLabels[t.status as keyof typeof taskLabels]:undefined}</Badge>
              {t.kind==='full'&&t.status==='completed'?<a href={href}>{t.issues} 个问题 · {t.suggestions} 条建议</a>:active?<TaskProgress task={t}/>:next?<a href={next.href}>{next.label}</a>:null}
            </div></td>
            <td className="muted" title={new Date(t.created_at).toLocaleString('zh-CN')}>{dateLabel(t.created_at)}</td>
            <td><div className="ws-task-actions"><StopTask task={t} compact/><ActionMenu label={t.name+' 的更多操作'}>
              {links.filter(link=>link!==next).map(link=><a key={link.href} href={link.href}>{link.label}</a>)}
              {t.kind!=='failure_patterns'?<CopyTask id={t.id} kind={t.kind??'diagnosis'} name={t.name}/>:null}
              <DeleteRecord id={t.id} name={t.name} blocked={active?'请先终止任务，再删除记录。':undefined} kind={t.kind??'diagnosis'} onDeleted={()=>selectTasks([t.id],false)}/>
            </ActionMenu></div></td>
          </tr>
        })}</tbody>
      </table>
      {!filtered.length && !error ? <div className="empty" role="status">
        {tasks?.length ? <><h3>没有符合筛选条件的任务</h3><p>调整搜索关键词或清除筛选条件后重试。</p></> :
          tasks ? <><h3>暂无分析任务</h3><p>导入轨迹后，选择 Agent 和版本即可启动完整分析。</p></> : <p>正在加载分析任务…</p>}
      </div> : null}
    </div>
    {tasks?.length ? <Pagination entity="任务" unit="个" page={page} pages={pages} pageSize={pageSize} total={filtered.length} onPage={setPage} onSize={size=>{setPageSize(size);setPage(1)}}/> : null}
  </section>
  </>
}
