import {useLayoutEffect, useRef, useState} from 'react'
import Pagination from '../../components/Pagination'
import {evidencePath, exclusions, sources, type ScopeRecord, type Improvement} from './improvements'

export default function ScopeTable({rows,report,params,initialFilter='all'}:{
  rows:ScopeRecord[]; report?:Improvement; params?:URLSearchParams; initialFilter?:string
}) {
  const requested=params?.get('filter')??''
  const [filter,setFilter]=useState(['all','included','excluded','sampled','cited'].includes(requested)?requested:initialFilter)
  const [search,setSearch]=useState(params?.get('search')??'')
  const [page,setPage]=useState(Math.max(1,parseInt(params?.get('page')??'1',10)||1))
  const [size,setSize]=useState([20,50].includes(Number(params?.get('size')))?Number(params?.get('size')):10)
  const viewport=useRef<HTMLDivElement>(null)
  useLayoutEffect(()=>{if(viewport.current) viewport.current.scrollTop=0},[page,size,search,filter])
  const sampled=new Set<string>(), cited=new Set<string>()
  for(const group of report?.snapshot.agents??[]) {
    const ids=new Set(report?.results[group.key]?.suggestions?.flatMap(s=>s.evidence_ids))
    for(const sample of group.samples) {
      sampled.add(sample.trace_id)
      if(ids.has(sample.id)) cited.add(sample.trace_id)
    }
  }
  const included=rows.filter(r=>!r.reason).length
  const query=search.trim().toLowerCase()
  const filtered=rows.filter(r=>(filter==='all'||(filter==='excluded'?r.reason:filter==='included'?!r.reason:
    filter==='sampled'?sampled.has(r.trace_id):cited.has(r.trace_id))) &&
    [r.title,r.agent_name,r.task_name,r.trace_id].some(v=>v?.toLowerCase().includes(query)))
  const pages=Math.max(1,Math.ceil(filtered.length/size)),current=Math.min(page,pages)
  const back=new URLSearchParams({tab:'traces',filter,page:String(current),size:String(size)})
  if(search)back.set('search',search)
  if(params?.get('agent'))back.set('agent',params.get('agent')!)
  return <div className="ws-fit-route improvement-inventory">
    <div className="ws-filters">
      {report?<select aria-label="按分析范围筛选" value={filter} onChange={e=>{setFilter(e.target.value);setPage(1)}}>
        <option value="all">全部轨迹（{rows.length}）</option>
        <option value="included">已纳入（{included}）</option>
        <option value="sampled">已抽样（{sampled.size}）</option>
        <option value="cited">已引用（{cited.size}）</option>
        <option value="excluded">未纳入（{rows.length-included}）</option>
      </select>:null}
      <input type="search" aria-label="搜索分析轨迹" value={search} placeholder="轨迹、Agent 或来源任务"
        onChange={e=>{setSearch(e.target.value);setPage(1)}}/>
    </div>
    <div className="ws-table-frame ws-surface">
      <div className="ws-table-scroll" ref={viewport}>
        <table><thead><tr><th>轨迹 / 来源诊断</th><th>Agent</th><th>纳入情况</th><th>结论来源 / 未纳入原因</th></tr></thead>
          <tbody>{filtered.slice((current-1)*size,current*size).map(row=>{
            const href=report && evidencePath(report,row,back)
            return <tr key={row.trace_id}>
              <td>{href?<a href={href}>{row.title}</a>:row.title}
                <small>{row.task_name || (row.job_id?'独立诊断':'无诊断记录')}</small>
                {report && !row.reason && !href?<small>原诊断已清理</small>:null}
              </td>
              <td>{row.agent_name || '—'}</td>
              <td>{row.reason?<span className="muted">未纳入</span>:<>
                <span className="ws-badge completed">已纳入</span>
                {sampled.has(row.trace_id)?<small>{cited.has(row.trace_id)?'已抽样 · 已引用':'已抽样'}</small>:null}</>}</td>
              <td>{row.reason?exclusions[row.reason]??row.reason:row.source?sources[row.source]:'—'}
                {report && row.summary ? <details><summary>步骤 #{row.step} · 查看结论</summary><p>{row.summary}</p></details>:null}
                {row.using_previous ? <small>采用上次完成的诊断</small>:null}
                {row.earlier_review && !row.reason ? <small>更早的诊断有人工结论，未采用</small>:null}
              </td></tr>
          })}</tbody>
        </table>
        {!filtered.length?<p className="muted">没有符合条件的轨迹。</p>:null}
      </div>
      <Pagination entity="轨迹" unit="条" page={current} pages={pages} pageSize={size} total={filtered.length}
        onPage={setPage} onSize={s=>{setSize(s);setPage(1)}}/>
    </div>
  </div>
}
