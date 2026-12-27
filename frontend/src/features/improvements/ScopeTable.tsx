import {useLayoutEffect, useMemo, useRef, useState} from 'react'
import Pagination from '../../components/Pagination'
import {libraryResultPath} from '../traces/libraryState'
import {evidencePath, evidenceSets, exclusions, fullScope, handlingLabels, pendingInScope, sources, type ScopeRecord, type Improvement} from './improvements'

type IssueFilter = {agent:string; id:string; label:string; count:number; value:string}

// Evidence and problem IDs are local to one Agent. Resolve them before filtering across Agents.
function traceIndex(report?:Improvement) {
  const issues:IssueFilter[]=[]
  const issueByTrace=new Map<string,IssueFilter>()
  const representatives=new Set<string>(), cited=new Set<string>()
  const allCases=fullScope(report?.snapshot.version)
  for(const group of report?.snapshot.agents??[]) {
    const result=report?.results[group.key]
    const samples=new Map(group.samples.map(sample=>[sample.id,sample.trace_id]))
    const track=(id:string,label:string,ids?:string[])=>{
      if(!ids?.length)return
      const filter={agent:group.key,id,label,count:ids.length,value:group.key+'/'+id}
      issues.push(filter)
      for(const member of ids){
        const trace=samples.get(member)
        if(trace)issueByTrace.set(trace,filter)
      }
    }
    for(const issue of result?.groups??[])track(issue.id,issue.label,issue.member_ids)
    track('unassigned','证据不足未归组',result?.unassigned_ids)
    track('failed','分组失败',result?.failed_ids)
    const evidence=evidenceSets(result)
    for(const sample of group.samples) {
      if(!allCases||evidence.representatives.has(sample.id))representatives.add(sample.trace_id)
      if(evidence.cited.has(sample.id))cited.add(sample.trace_id)
    }
  }
  return {allCases,issues,issueByTrace,representatives,cited}
}

export default function ScopeTable({rows,report,params,initialFilter='all'}:{
  rows:ScopeRecord[]; report?:Improvement; params?:URLSearchParams; initialFilter?:string
}) {
  const {allCases,issues,issueByTrace,representatives,cited}=useMemo(()=>traceIndex(report),[report])
  const [problem,setProblem]=useState(()=>issues.find(issue=>issue.agent===params?.get('agent')&&issue.id===params.get('problem'))?.value??'')
  const selected=issues.find(issue=>issue.value===problem)
  const requested=params?.get('filter')??''
  const discovery=report?.kind==='discovery'
  const actions=Object.entries(handlingLabels).map(([value,label])=>({
    value,label,count:rows.filter(r=>r.handling===value).length,
  })).filter(item=>item.count)
  const filters=[...actions.map(a=>a.value),'all','included','excluded','pending',...(discovery?['assigned','ungrouped']:['sampled','cited'])]
  const [filter,setFilter]=useState(filters.includes(requested)?requested:initialFilter)
  const [search,setSearch]=useState(params?.get('search')??'')
  const [page,setPage]=useState(Math.max(1,parseInt(params?.get('page')??'1',10)||1))
  const [size,setSize]=useState([20,50].includes(Number(params?.get('size')))?Number(params?.get('size')):10)
  const viewport=useRef<HTMLDivElement>(null)
  useLayoutEffect(()=>{if(viewport.current) viewport.current.scrollTop=0},[page,size,search,filter,problem])
  const scope=selected?rows.filter(r=>issueByTrace.get(r.trace_id)===selected):rows
  const included=scope.filter(r=>!r.reason).length
  const pending=scope.filter(pendingInScope).length
  function isAssigned(row:ScopeRecord){
    const assignment=issueByTrace.get(row.trace_id)
    return !!assignment&&!['unassigned','failed'].includes(assignment.id)
  }
  const assigned=scope.filter(isAssigned).length
  function matches(row:ScopeRecord){
    if(Object.hasOwn(handlingLabels,filter))return row.handling===filter
    if(filter==='excluded')return !!row.reason
    if(filter==='included')return !row.reason
    if(filter==='pending')return pendingInScope(row)
    if(filter==='assigned')return isAssigned(row)
    if(filter==='ungrouped')return !row.reason&&!isAssigned(row)
    if(filter==='sampled')return representatives.has(row.trace_id)
    if(filter==='cited')return cited.has(row.trace_id)
    return true
  }
  const query=search.trim().toLowerCase()
  const filtered=scope.filter(r=>matches(r) &&
    [r.title,r.agent_name,r.task_name,r.trace_id].some(v=>v?.toLowerCase().includes(query)))
  const pages=Math.max(1,Math.ceil(filtered.length/size)),current=Math.min(page,pages)
  const back=new URLSearchParams({tab:'traces',filter,page:String(current),size:String(size)})
  if(search)back.set('search',search)
  if(selected){
    back.set('agent',selected.agent)
    back.set('problem',selected.id)
  } else if(params?.get('agent'))back.set('agent',params.get('agent')!)
  return <div className="ws-fit-route improvement-inventory">
    <div className="ws-filters">
      {issues.length?<select className="imp-problem-filter" aria-label="按主要问题筛选" value={selected?.value??''}
        title={selected?.label} onChange={e=>{setProblem(e.target.value);setFilter('all');setPage(1)}}>
        <option value="">全部问题</option>
        {report?.snapshot.agents.map(agent=>{
          const options=issues.filter(issue=>issue.agent===agent.key)
          return options.length?<optgroup key={agent.key} label={agent.agent.name}>{options.map(issue=>
            <option key={issue.id} value={issue.value}>{issue.label}（{issue.count}）</option>)}</optgroup>:null
        })}
      </select>:null}
      {report||actions.length&&initialFilter==='all'?<select aria-label="按分析范围筛选" value={filter} onChange={e=>{setFilter(e.target.value);setPage(1)}}>
        <option value="all">全部轨迹（{scope.length}）</option>
        {actions.map(item=><option key={item.value} value={item.value}>{item.label}（{item.count}）</option>)}
        <option value="included">已纳入（{included}）</option>
        {pending||filter==='pending'?<option value="pending">已纳入且待复核（{pending}）</option>:null}
        {report&&discovery&&['completed','partial','failed'].includes(report.status)?<>
          <option value="assigned">已归组（{assigned}）</option>
          <option value="ungrouped">未归组（{included-assigned}）</option>
        </>:null}
        {report&&report.kind!=='discovery'?<><option value="sampled">{allCases?'代表证据':'已抽样'}（{scope.filter(r=>representatives.has(r.trace_id)).length}）</option>
        <option value="cited">已引用（{scope.filter(r=>cited.has(r.trace_id)).length}）</option></>:null}
        <option value="excluded">未纳入（{scope.length-included}）</option>
      </select>:null}
      <input type="search" aria-label="搜索分析轨迹" value={search} placeholder="轨迹、Agent 或来源任务"
        onChange={e=>{setSearch(e.target.value);setPage(1)}}/>
    </div>
    <div className="ws-table-frame ws-surface">
      <div className="ws-table-scroll" ref={viewport}>
        <table className={issues.length?'imp-with-issues':filter==='pending'?'imp-pending':undefined}><thead><tr><th>轨迹 / 来源诊断</th><th>Agent</th>
          {issues.length?<th>主要问题</th>:null}<th>纳入情况</th><th>{filter==='pending'?'待复核原因':'结论来源 / 未纳入原因'}</th></tr></thead>
          <tbody>{filtered.slice((current-1)*size,current*size).map(row=>{
            const href=report?evidencePath(report,row,back):row.job_id&&(row.handling||row.review_reasons?.length)
              ?'#'+libraryResultPath(row.trace_id,new URLSearchParams(),row.job_id):null
            const review=report?.kind==='discovery'&&row.reason==='pending_review'&&row.job_id&&
              report.reviewable_jobs?.includes(row.job_id)?libraryResultPath(row.trace_id,new URLSearchParams(),row.job_id):null
            const representative=representatives.has(row.trace_id)
            const referenced=cited.has(row.trace_id)
            return <tr key={row.trace_id}>
              <td>{href?<a href={href} target={report?undefined:'_blank'} rel="noopener"
                title={report?undefined:'在新标签页核对本次诊断'}>{row.title}</a>:row.title}
                <small>{row.task_name || (row.job_id?'独立诊断':'无诊断记录')}</small>
                {report && !row.reason && !href?<small>原诊断已清理</small>:null}
              </td>
              <td>{row.agent_name || '—'}<small>{row.agent_version||'未标注'}</small></td>
              {issues.length?<td>{issueByTrace.get(row.trace_id)?.label??'—'}</td>:null}
              <td>{row.reason?<span className="muted">未纳入</span>:<>
                <span className="ws-badge completed">已纳入</span>
                {row.handling?<small>{handlingLabels[row.handling]}</small>:null}
                {representative||referenced?<small>{[representative&&(allCases?'代表证据':'已抽样'),referenced&&'已引用'].filter(Boolean).join(' · ')}</small>:null}</>}</td>
              <td>{row.reason?exclusions[row.reason]??row.reason:filter==='pending'?null:row.source?sources[row.source]:'—'}
                {row.review_reasons?.map(note=><small className="imp-review-reason" key={note.code}>{note.message}</small>)}
                {row.reason==='pending_review'?<small>创建时按旧规则排除。复制任务可按当前步骤证据重新核对范围。</small>:null}
                {review?<small><a href={'#'+review} onClick={event=>{
                  if(event.ctrlKey||event.metaKey||event.shiftKey||event.altKey)return
                  event.preventDefault()
                  history.pushState({discoveryBack:location.hash},'','#'+review)
                  window.dispatchEvent(new Event('hashchange'))
                }}>核对归因依据</a></small>:null}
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
