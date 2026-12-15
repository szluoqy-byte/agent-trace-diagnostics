import {useLayoutEffect, useRef, useState} from 'react'
import {CopyTask} from './TaskControls'
import {Plus} from 'lucide-react'
import DeleteRecord, {DeleteRecords} from '../../components/DeleteRecord'
import Pagination from '../../components/Pagination'
import TableSelection from '../../components/TableSelection'
import {improvementPath, statusLabels, type ImprovementStatus} from '../improvements/improvements'
import {patternTaskPath} from '../patterns/patterns'
import {dateLabel} from '../../api'
import {Badge,useResource,useWorkspace} from '../../workspace'
import type {AnalysisTask} from '../../workspace'

let lastFilters={search:'',status:'all',kind:'all'}

export default function TaskList(){
  const {version,refresh,busy}=useWorkspace(),{data:tasks,error}=useResource<AnalysisTask[]>('/tasks?kind=all',version,2500)
  const [search,setSearch]=useState(lastFilters.search),[status,setStatus]=useState(lastFilters.status),[kind,setKind]=useState(lastFilters.kind)
  const [requestedPage,setPage]=useState(1),[pageSize,setPageSize]=useState(10)
  const [selected,setSelected]=useState<ReadonlySet<string>>(new Set())
  function updateFilters(next:Partial<typeof lastFilters>){lastFilters={...lastFilters,...next};setSearch(lastFilters.search);setStatus(lastFilters.status);setKind(lastFilters.kind);setPage(1);setSelected(new Set())}
  const filtered=(tasks??[]) .filter(t=>(kind==='all'||(t.kind??'diagnosis')===kind)&&(`${t.name} ${t.agent} ${t.agent_names??''} ${t.version}`.toLowerCase().includes(search.trim().toLowerCase()))&&(status==='all'||status==='attention'&&(t.status==='partial'||t.status==='failed'||t.status==='insufficient'||t.status==='pending'||t.counts.failed>0||t.counts.review_pending>0)||status===t.status))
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
  return <><div className="ws-heading"><div><h1>分析任务</h1><p>查看轨迹诊断和基于诊断证据生成的改进建议。</p></div><div className="ws-actions">
    <a className="primary" href="#/tasks/new"><Plus size={16}/>新建诊断任务</a>
    <a className="primary" href="#/tasks/improvements/new"><Plus size={16}/>新建改进建议任务</a></div></div>
  <div className="ws-toolbar">
    <div className="ws-segments">{[['all','全部任务'],['attention','需处理'],['completed','已完成'],['draft','草稿']].map(([id,label])=><button key={id} className={status===id?'active':''} aria-pressed={status===id} onClick={()=>updateFilters({search,status:id})}>{label}</button>)}</div>
    <div className="ws-actions">
      <select aria-label="任务类型" value={kind} onChange={event=>updateFilters({kind:event.target.value})}>
        <option value="all">全部任务类型</option>
        <option value="diagnosis">轨迹诊断</option>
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
        <thead><tr><th>任务 / Agent</th><th>轨迹数</th><th>最新状态</th><th>处理进度或结果</th><th>创建时间</th><th>操作</th></tr></thead>
        <tbody>{currentPage.map(t=>{
          const pattern=t.kind==='failure_patterns'
          const improvement=t.kind==='improvement'
          const href=pattern?patternTaskPath(t.id):improvement?'#'+improvementPath(t.id):`#/tasks/${t.id}`
          const label=pattern?'历史失败模式':improvement?'改进建议 · '+t.agent_count+' 个 Agent':['轨迹诊断',t.agent,t.version].filter(Boolean).join(' · ')
          return <tr key={t.id}><td><div className="ws-task-start">
            <input type="checkbox" aria-label={`选择任务 ${t.name}`} checked={selectedIds.has(t.id)} disabled={busy} onChange={event=>selectTasks([t.id],event.target.checked)}/>
            <div><a className="ws-task-name" href={href} title={t.name}>{t.name}</a><small title={label}>{label}</small></div>
          </div></td>
          <td data-label="轨迹数">{t.input_count} 条{improvement?<small>纳入 {t.included} 条</small>:null}</td>
          <td data-label="状态"><Badge value={t.status}>{improvement?statusLabels[t.status as ImprovementStatus]:undefined}</Badge>
            {t.counts.failed?<small className="ws-error">{t.counts.failed} 条分析失败</small>:null}</td>
          <td data-label="处理进度或结果">{t.status==='draft'?<span>尚未启动</span>:pattern?<span>{t.counts.repeated} 个重复模式</span>:
            <><span>{improvement?(['running','queued'].includes(t.status)?`已处理 ${t.processed} / ${t.agent_count} 组`:`${t.suggestions} 条建议`):`${t.counts.completed??0} / ${t.input_count}`}</span>
              <progress aria-label={t.name+(improvement?'生成进度':'诊断进度')} max={(improvement?t.agent_count:t.input_count)||1}
                value={(improvement?t.processed:t.counts.completed)??0}/></>}</td>
          <td className="muted" data-label="创建时间">{dateLabel(t.created_at)}</td>
          <td><div className="ws-actions"><a href={href}>查看</a>
            {!pattern?<CopyTask id={t.id} kind={improvement?'improvement':'diagnosis'} name={t.name}/>:null}
            <DeleteRecord id={t.id} name={t.name} kind={t.kind??'diagnosis'} compact onDeleted={()=>selectTasks([t.id],false)}/>
          </div></td></tr>
        })}</tbody>
      </table>
      {!filtered.length && !error ? <div className="empty" role="status">
        {tasks?.length ? <><h3>没有符合筛选条件的任务</h3><p>调整搜索关键词或清除筛选条件后重试。</p></> :
          tasks ? <><h3>暂无分析任务</h3><p>可新建诊断任务，或基于已诊断的轨迹生成改进建议。</p></> : <p>正在加载分析任务…</p>}
      </div> : null}
    </div>
    {tasks?.length ? <Pagination entity="任务" unit="个" page={page} pages={pages} pageSize={pageSize} total={filtered.length} onPage={setPage} onSize={size=>{setPageSize(size);setPage(1)}}/> : null}
  </section>
  </>
}
