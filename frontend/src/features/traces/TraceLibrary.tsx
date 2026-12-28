import {lazy, Suspense, useEffect, useLayoutEffect, useRef, useState} from 'react'
import {openInspection} from '../inspections/inspections'
import {NewTask} from '../tasks/TaskControls'
import {openQuality} from '../quality/navigation'
import {ChartNoAxesCombined, Layers, Play, RefreshCw, Search, SlidersHorizontal, SquarePen, Upload} from 'lucide-react'
import {playgroundLink} from '../playground/replayRequest'
import {dateLabel} from '../../api'
import {EditVersion,TraceImportDialog,type Imported} from './VersionEditor'
import VersionFilters from './VersionFilters'
import {fullLink,releaseLink,unversioned} from './versions'
import {sourceLabel} from '../../branding'
import DeleteRecord, {DeleteRecords, traceDeletionBlock} from '../../components/DeleteRecord'
import LibraryTimeFilter from './LibraryTimeFilter'
import Pagination from '../../components/Pagination'
import ActionMenu from '../../components/ActionMenu'
import TableSelection, {PageSelection, useSelectionRequest} from '../../components/TableSelection'
import {HistoryDialog} from './TraceAnalysisHistory'
import TraceOutcomeDialog from './TraceOutcomeDialog'
import type {OutcomeTarget} from './TraceOutcomeDialog'
import {businessOutcomes, isAnalyzing, libraryDiagnosis, libraryFilterQuery, libraryLimit, libraryPath, libraryTimeRange, openLibraryTask} from './libraryState'
import type {KnownOutcome, LibraryPage, LibrarySelection} from './libraryState'
import {Badge, useTrajectoryFormats, reviewStatus, useResource, useWorkspace} from '../../workspace'

const VersionManager=lazy(()=>import('./VersionManager'))
const poll = (data: LibraryPage) => data.items.some(row => isAnalyzing(row.diagnosis)) ? 2500 : 0
const statusFilters = [['','全部分析状态'], ['pending','待分析'], ['outdated','待重新分析'], ['active','分析中'], ['completed','已分析'], ['failed','分析失败']]

export default function TraceLibrary({params, selected, onSelect}: {
  params: URLSearchParams; selected: LibrarySelection[]; onSelect: (items: LibrarySelection[],filters?:string) => void
}) {
  const {formats,formatLabel} = useTrajectoryFormats()
  const {go, version, refresh, busy} = useWorkspace()
  const search = params.get('search') ?? ''
  const [searchInput, setSearchInput] = useState(search)
  const [historyTrace,setHistoryTrace]=useState<LibrarySelection|null>(null)
  const [imported,setImported] = useState<{query:string;count:number}|null>(null)
  const [importOpen, setImportOpen] = useState(false)
  const [manage,setManage]=useState(false)
  const [editing,setEditing]=useState<LibrarySelection[]>()
  const [outcomeEdit,setOutcomeEdit] = useState<{targets:OutcomeTarget[]; batch?:boolean}|null>(null)
  useEffect(() => setSearchInput(search), [search])

  const requestedPage = Number(params.get('page'))
  const page = Number.isSafeInteger(requestedPage) && requestedPage > 0 ? requestedPage : 1
  const requestedSize = Number(params.get('page_size'))
  const size = [10, 20, 50].includes(requestedSize) ? requestedSize : 10
  const filters = {
    diagnosis: params.get('diagnosis') ?? '',
    review: params.get('review') ?? '',
    business: params.get('business') ?? '',
    input_format: params.get('input_format') ?? '',
  }
  const filterQuery = libraryFilterQuery(params)
  const time = libraryTimeRange(params)
  const requestFilters = new URLSearchParams(filterQuery)
  for (const key of ['period','date_from','date_to']) requestFilters.delete(key)
  if (time.range) {
    requestFilters.set('created_from',time.range.start.toISOString())
    requestFilters.set('created_before',time.range.end.toISOString())
  }
  const query = new URLSearchParams(requestFilters)
  query.set('page', String(page))
  query.set('page_size', String(size))
  const {data, loading, error} = useResource<LibraryPage>(`/trace-library?${query}`, version, poll)
  const tableViewport = useRef<HTMLDivElement>(null)
  useLayoutEffect(() => {
    if (tableViewport.current) tableViewport.current.scrollTop = 0
  }, [filterQuery, page, size])
  const allSelection = useSelectionRequest(`/trace-library?selection=true&${requestFilters}`)

  const ids = new Set(selected.map(row => row.id))
  const rows = data?.items ?? []
  const agents=data?.agents??[]
  const agent=params.get('agent')||''
  const release=params.get('agent_version')
  const extraCount=Number(!!filters.review)+Number(!!filters.input_format)
  const [moreFilters,setMoreFilters]=useState(extraCount>0)
  function showImported(items:Imported[],retained:number){
    if(!items.length)return
    const next=new URLSearchParams()
    if(retained)next.set('period','all')
    if(items.every(r=>r.agent===items[0].agent)){
      next.set('agent',items[0].agent)
      if(items.every(r=>r.agent_version===items[0].agent_version))next.set('agent_version',items[0].agent_version)
    }
    setImported({query:libraryFilterQuery(next),count:items.length})
    onSelect(items,libraryFilterQuery(next))
    go(libraryPath(next),true)
  }
  function saved(value:string){
    const edited=new Set(editing?.map(r=>r.id))
    setEditing(undefined)
    const chosen=currentSelection.map(r=>edited.has(r.id)?{...r,agent_version:value}:r)
    if(release!==null&&value!==release){
      const next=new URLSearchParams(params)
      next.set('agent_version',value);next.delete('page')
      onSelect(chosen.filter(r=>edited.has(r.id)),libraryFilterQuery(next))
      go(libraryPath(next))
    }else onSelect(chosen)
  }
  const selectionBusy = busy || allSelection.loading
  const currentRows = new Map(rows.map(row => [row.id,row]))
  const currentSelection = selected.map(row => currentRows.get(row.id) ?? row)
  const hasUnknownSelection = currentSelection.some(row => row.outcome === 'unknown')
  const overLimit=currentSelection.length>libraryLimit
  const diagnosisBlock=hasUnknownSelection?'请先在「更多」中补充业务结果':
    currentSelection.some(row=>row.outcome==='failed'&&row.linear_error)?'请取消选择无法还原对话顺序的失败轨迹':
    currentSelection.some(row=>isAnalyzing(row.diagnosis))?'请取消选择仍在排队或分析中的轨迹':undefined
  const hasFilters = !!filterQuery

  function update(patch: Record<string, string|undefined>) {
    const next = new URLSearchParams(params)
    for (const [key, value] of Object.entries(patch)) {
      if (value || key==='agent_version'&&value!==undefined) next.set(key, value)
      else next.delete(key)
    }
    if (libraryFilterQuery(next) !== filterQuery) onSelect([])
    go(libraryPath(next))
  }

  function togglePage(checked: boolean) {
    const pageIds = new Set(rows.map(row => row.id))
    onSelect(checked ? [...selected, ...rows.filter(row => !ids.has(row.id))] : selected.filter(row => !pageIds.has(row.id)))
  }

  function removeSelection(deletedIds: string[]) {
    const deleted = new Set(deletedIds)
    onSelect(selected.filter(row => !deleted.has(row.id)))
  }

  function updateSelectionOutcome(changedIds:string[],outcome:KnownOutcome) {
    const changed = new Set(changedIds)
    onSelect(selected.flatMap(row => {
      if (!changed.has(row.id)) return [row]
      return !filters.business || filters.business === outcome ? [{...row,outcome}] : []
    }))
  }

  return <>
    <div className="ws-heading">
      <div><div className="ws-heading-title"><h1>轨迹库</h1>
        <button className="icon-button" title="刷新轨迹库" aria-label="刷新轨迹库" onClick={refresh}><RefreshCw size={16}/></button>
      </div></div>
      <div className="ws-actions">
        {agent&&agent!=='unknown'&&release!==null?<a className="secondary" href={releaseLink('issues',agent,release)}>查看版本共性问题</a>:null}
        {agents.length&&imported?.query!==filterQuery?<a className="secondary" href={fullLink(agent,release)}><Play size={15}/>一键分析</a>:null}
        <button className="secondary" aria-haspopup="dialog" disabled={busy||!agents.length} onClick={()=>setManage(true)}>版本管理</button>
        <button className="primary" aria-haspopup="dialog" disabled={busy} onClick={() => setImportOpen(true)}><Upload size={15}/>导入轨迹</button>
      </div>
    </div>
    {imported?.query===filterQuery?<div className="ws-info ws-actions" role="status">
      <strong>已入库或复用 {imported.count} 条轨迹</strong>
      <span>{agent&&agent!=='unknown'&&release!==null?'已带入当前 Agent 和版本。':'请选择一个 Agent 和版本。'}完整分析覆盖该版本全部轨迹，不受勾选和时间筛选影响。</span>
      <a className="primary" href={fullLink(agent,release)}><Play size={15}/>一键分析</a>
      <button className="text-button" onClick={()=>setImported(null)}>收起</button>
    </div>:null}
    {historyTrace?<HistoryDialog traceId={historyTrace.id} params={params} title={historyTrace.title} onClose={()=>setHistoryTrace(null)}/>:null}
    {importOpen ? <TraceImportDialog onClose={() => setImportOpen(false)} onImported={showImported}/> : null}
    {manage?<Suspense fallback={<p role="status">正在读取版本…</p>}><VersionManager agent={agent} agents={agents} onClose={()=>setManage(false)}
      onSaved={(key,value)=>{setManage(false);onSelect([]);go(releaseLink('library',key,value).slice(1))}}/></Suspense>:null}
    {editing?<EditVersion rows={editing} agents={agents} onClose={()=>setEditing(undefined)} onSaved={saved}/>:null}
    <div className="ws-filters library-filters">
      <form className="library-search" onSubmit={event => {
        event.preventDefault()
        update({search: searchInput.trim(), page: ''})
      }}>
        <input type="search" aria-label="搜索轨迹" placeholder="标题、Agent、轨迹 ID 或来源" maxLength={200}
          value={searchInput} onChange={event => setSearchInput(event.target.value)}/>
        <button className="icon-button" type="submit" title="搜索" aria-label="搜索"><Search size={16}/></button>
      </form>
      <VersionFilters agents={agents} agent={agent} version={release}
        onChange={(key,value)=>update({agent:key,agent_version:value??undefined,page:''})}/>
      <LibraryTimeFilter time={time} onChange={update}/>
      <select aria-label="分析状态" value={isAnalyzing(filters.diagnosis)?'active':filters.diagnosis}
        onChange={event=>update({diagnosis:event.target.value,page:''})}>
        {statusFilters.map(([value,label])=><option key={value} value={value}>{label}</option>)}
      </select>
      <select aria-label="业务结果" value={filters.business} onChange={event => update({business: event.target.value, page: ''})}>
        <option value="">全部业务结果</option>
        {Object.entries(businessOutcomes).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
      </select>
      <button type="button" className="secondary library-filter-toggle" aria-expanded={moreFilters}
        aria-controls="extra-filters" onClick={()=>setMoreFilters(!moreFilters)}>
        <SlidersHorizontal size={15}/>更多筛选{extraCount?<span className="ws-segment-count">{extraCount}</span>:null}
      </button>
      {hasFilters ? <button type="button" className="text-button" onClick={() => {
        setSearchInput('')
        setMoreFilters(false)
        update({agent:'',agent_version:undefined,search:'',diagnosis:'',business:'',review:'',input_format:'',period:'',date_from:'',date_to:'',page:''})
      }}>清除筛选</button> : null}
    </div>
    <div id="extra-filters" hidden={!moreFilters} className="ws-filters library-extra">
      <label>人工复核结果<select value={filters.review} onChange={event=>update({review:event.target.value,page:''})}>
        <option value="">全部复核结果</option><option value="human">已确认或已修改</option>
        <option value="confirmed">已确认</option><option value="modified">已修改</option><option value="rejected">已驳回</option>
      </select></label>
      <label>输入格式<select value={filters.input_format} onChange={event => update({input_format:event.target.value,page:''})}>
        <option value="">全部输入格式</option>
        {['messages', ...formats.map(format=>format.id)].map(value => <option key={value} value={value}>{formatLabel(value)}</option>)}
      </select></label>
    </div>
    {allSelection.error ? <p className="error-inline" role="alert">{allSelection.error}</p> : null}
    {error ? <p className="error-inline" role="alert">{error}</p> : null}
    <p className="ws-table-scroll-hint muted">横向滑动可查看其余列</p>
    <section className="ws-surface ws-table-frame" aria-label="库内轨迹" aria-busy={loading}>
      <TableSelection selectedIds={ids} total={data?.total??0} pageSize={size} disabled={selectionBusy||!data} loading={allSelection.loading}
        onAll={checked=>checked?void allSelection.load<LibrarySelection>(onSelect):onSelect([])}>
        {overLimit?<span>每次最多分析 {libraryLimit} 条轨迹</span>:null}
        <div className="ws-actions">
          <ActionMenu label="更多批量操作" caption="更多" disabled={selectionBusy}>
            {hasUnknownSelection?<button type="button" disabled={selectionBusy}
              onClick={()=>setOutcomeEdit({targets:currentSelection,batch:true})}><SquarePen size={15}/>批量补充业务结果</button>:null}
            <button type="button" disabled={selectionBusy} onClick={()=>setEditing(currentSelection)}><Layers size={15}/>批量设置版本</button>
            <button type="button" disabled={selectionBusy||overLimit} onClick={()=>openQuality(currentSelection.map(row=>row.id))}>
              <ChartNoAxesCombined size={15}/>质量看板</button>
            <DeleteRecords records={currentSelection.map(row=>({id:row.id,name:row.title}))} kind="trace" disabled={selectionBusy} onDeleted={removeSelection}/>
          </ActionMenu>
          <NewTask disabled={selectionBusy||overLimit} diagnosisBlock={diagnosisBlock} fromSelection={{
            inspection:()=>openInspection([...ids]),
            diagnosis:()=>openLibraryTask(params,currentSelection),
          }}/>
        </div>
      </TableSelection>
      <div ref={tableViewport} className="ws-table-scroll" role="region" aria-label="库内轨迹表格" tabIndex={0}><table className="ws-trace-table library-table">
        <thead><tr><th scope="col" className="ws-select-cell">
          <PageSelection pageIds={rows.map(row=>row.id)} selectedIds={ids} disabled={selectionBusy||!data} onPage={togglePage}/>
        </th>
          <th scope="col">轨迹 / 来源</th><th scope="col">Agent / 版本</th><th scope="col">业务结果</th><th scope="col">分析状态</th>
          <th scope="col">关键步骤</th><th scope="col">人工复核</th><th scope="col">关联任务</th><th scope="col">入库时间</th><th scope="col">操作</th></tr></thead>
        <tbody>{rows.map(row => {
          const known = row.outcome !== 'unknown'
          const source=row.source?sourceLabel(row.source):''
          const repeated=source===row.title || source.replace(/\.[^.]+$/,'')===row.title
          return <tr key={row.id} aria-selected={ids.has(row.id)}>
            <td><input type="checkbox" aria-label={`选择 ${row.title}`} checked={ids.has(row.id)}
              disabled={selectionBusy}
              onChange={event => onSelect(event.target.checked ? [...selected, row] : selected.filter(item => item.id !== row.id))}/></td>
            <td><a className="ws-trace-title" href={'#'+libraryPath(params,row.id)} title={row.title}>{row.title}</a>
              <small className="library-source" title={source||undefined}>
                {formatLabel(row.input_format??'')} · {row.steps} {row.linear_error?'条调用索引':'条消息'}
                {source&&!repeated?' · '+source:null}
              </small>
            </td>
            <td className="ws-agent-cell">{row.agent_name || <span className="muted">未识别</span>}
              <small><button className="text-button library-version" type="button" disabled={busy}
                aria-label={'修改 '+row.title+' 的 Agent 版本'} title={row.agent_version||'设置 Agent 版本'}
                onClick={()=>setEditing([row])}>{row.agent_version||unversioned}</button></small></td>
            <td>{known?<Badge value={row.outcome}>{businessOutcomes[row.outcome as KnownOutcome]}</Badge>:
              <button type="button" className="text-button library-outcome" disabled={busy||isAnalyzing(row.diagnosis)}
                aria-label="补充业务结果" title={isAnalyzing(row.diagnosis)?'分析结束后可修改业务结果':'补充业务结果'}
                onClick={()=>setOutcomeEdit({targets:[row]})}>结果未知<SquarePen size={13}/></button>}
              {row.outcome_deviation || row.business_analysis ? <small title="结果质检会跳过这条轨迹">已有业务分析</small> : null}
            </td>
            <td>{row.outcome === 'failed' && row.linear_error
              ? <span title={row.linear_error}>无法归因</span>
              : <Badge value={row.diagnosis}>{libraryDiagnosis[row.diagnosis as keyof typeof libraryDiagnosis]}</Badge>}</td>
            <td>{row.critical_step != null ? '#' + row.critical_step : row.has_result && row.outcome === 'failed' ? '未定位' : '—'}</td>
            <td>{row.review_decision ? <Badge value={row.review_decision}>{reviewStatus[row.review_decision]}</Badge> : '—'}</td>
            <td>{row.task_count?<button type="button" className="text-button" aria-haspopup="dialog"
              aria-label={`查看 ${row.title} 的 ${row.task_count} 个关联任务`} onClick={()=>setHistoryTrace(row)}>
              {row.task_count} 个</button>:'—'}</td><td title={new Date(row.created_at).toLocaleString('zh-CN')}>{dateLabel(row.created_at)}</td>
            <td><ActionMenu label={row.title+' 的更多操作'}>
              <a href={playgroundLink(row.id)}><Play size={15}/>在 Playground 调试</a>
              <DeleteRecord id={row.id} name={row.title} kind="trace"
                blocked={traceDeletionBlock(row.task_count, isAnalyzing(row.diagnosis))}
                onDeleted={() => removeSelection([row.id])}/>
            </ActionMenu></td>
          </tr>
        })}</tbody>
      </table></div>
      {!data?.items.length ? <div className="empty">{loading ? '正在读取轨迹…' : error ?
        <button className="secondary" onClick={refresh}>重新加载</button> : hasFilters ? '没有符合当前筛选条件的轨迹。' : <p>最近 7 天暂无入库轨迹，可调整入库时间查看以往记录。</p>}</div> : null}
      <Pagination page={data?.page ?? 1} pages={data?.pages ?? 1} pageSize={size} total={data?.total ?? 0}
        loading={!data} onPage={next => {if (next !== data?.page) update({page: String(next)})}}
        onSize={next => update({page_size: String(next), page: ''})}/>
    </section>
    {outcomeEdit ? <TraceOutcomeDialog {...outcomeEdit} onClose={() => setOutcomeEdit(null)} onSaved={updateSelectionOutcome}/> : null}
  </>
}
