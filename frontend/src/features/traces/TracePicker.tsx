import {useState} from 'react'
import {Dialog} from '../../components/Dialog'
import Pagination from '../../components/Pagination'
import TableSelection, {PageSelection, useSelectionRequest} from '../../components/TableSelection'
import {dateLabel} from '../../api'
import {ConclusionStatus} from '../diagnosis/ConclusionStatus'
import {useResource,useWorkspace} from '../../workspace'
import VersionFilters from './VersionFilters'
import {unversioned} from './versions'
import {businessOutcomes,libraryLimit,type LibraryPage} from './libraryState'

export default function TracePicker({kind,initialIds,onClose,onConfirm}:{
  kind:'improvement'|'inspection';initialIds?:string[]
  onClose:()=>void;onConfirm:(ids:string[])=>void
}) {
  const {version,refresh}=useWorkspace()
  const [text,setText]=useState(''),[query,setQuery]=useState('')
  const [agent,setAgent]=useState(''),[release,setRelease]=useState<string|null>(null)
  const [page,setPage]=useState(1),[size,setSize]=useState(10)
  const [selected,setSelected]=useState(()=>new Set(initialIds))
  const inspection=kind==='inspection'
  const filters=new URLSearchParams()
  if(agent)filters.set('agent',agent)
  if(release!==null)filters.set('agent_version',release)
  const path='/trace-library?'+(inspection?'':'business=failed&diagnosis=completed&')+'search='+encodeURIComponent(query)+(filters.size?'&'+filters:'')
  const {data,error,loading}=useResource<LibraryPage>(path+'&page='+page+'&page_size='+size,version)
  const all=useSelectionRequest(path+'&selection=true')
  const ids=data?.items.map(row=>row.id)??[]
  function toggle(changes:string[],checked:boolean){
    const next=new Set(selected)
    changes.forEach(id=>checked?next.add(id):next.delete(id))
    setSelected(next)
  }
  return <Dialog title={inspection?'选择质检轨迹':'选择已诊断的失败轨迹'} className="wide imp-picker" onClose={onClose}>
    <div className="modal-body">
      <form className="ws-filters" onSubmit={e=>{
        e.preventDefault()
        if(text.trim()!==query){setQuery(text.trim());setPage(1);setSelected(new Set())}
      }}>
        <VersionFilters agents={data?.agents??[]} agent={agent} version={release}
          onChange={(a,v)=>{setAgent(a);setRelease(v);setPage(1);setSelected(new Set())}}/>
        <input type="search" maxLength={200} aria-label="搜索轨迹" placeholder="标题、Agent 或轨迹 ID" value={text} onChange={e=>setText(e.target.value)}/>
        <button className="secondary" disabled={all.loading}>搜索</button>
        <span className="muted">最多 {libraryLimit} 条，更改筛选后需重新勾选</span>
      </form>
      {error||all.error?<p role="alert" className="error-inline">{error||all.error} <button className="text-button" onClick={refresh}>刷新</button></p>:null}
      <div className="ws-surface ws-table-frame">
        <TableSelection selectedIds={selected} total={data?.total??0} pageSize={size} disabled={!data||all.loading} loading={all.loading}
          onAll={checked=>checked?void all.load<{id:string}>(items=>setSelected(new Set(items.map(i=>i.id)))):setSelected(new Set())}/>
        <div className="ws-table-scroll" key={page+'-'+size+'-'+query}>
          <table><thead><tr><th><PageSelection pageIds={ids} selectedIds={selected} disabled={!data||all.loading}
            onPage={checked=>toggle(ids,checked)}/> 轨迹</th><th>Agent / 版本</th><th>{inspection?'业务结果':'结论状态'}</th><th>入库时间</th></tr></thead>
            <tbody>{data?.items.map(row=><tr key={row.id} aria-selected={selected.has(row.id)}>
              <td><label><input type="checkbox" checked={selected.has(row.id)} disabled={all.loading}
                onChange={event=>toggle([row.id],event.target.checked)}/>{row.title}</label></td>
              <td>{row.agent_name||'—'} · {row.agent_version||unversioned}</td><td>{inspection?businessOutcomes[row.outcome as keyof typeof businessOutcomes]:row.review_decision==='rejected'?'已驳回':<ConclusionStatus status={row.review_status??row.review_decision} step={row.critical_step}/>}</td>
              <td>{dateLabel(row.created_at)}</td>
            </tr>)}</tbody>
          </table>
          {!error&&!ids.length?<div className="empty" role="status">{loading?'正在读取轨迹…':inspection?'未找到符合条件的轨迹，请调整搜索条件或先导入轨迹。':'未找到符合条件的轨迹，请调整搜索条件或先完成轨迹诊断。'}</div>:null}
        </div>
        <Pagination page={page} pages={Math.max(1,data?.pages??1)} total={data?.total??0} pageSize={size}
          loading={loading||all.loading} onPage={setPage} onSize={n=>{setSize(n);setPage(1)}}/>
      </div>
    </div>
    <footer><button className="secondary" onClick={onClose}>取消</button>
      <button className="primary" disabled={!selected.size||selected.size>libraryLimit||all.loading}
        onClick={()=>onConfirm([...selected])}>确认选择</button></footer>
  </Dialog>
}
