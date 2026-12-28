import {useLayoutEffect,useRef,useState} from 'react'
import {Files,Layers3,Search,Star,X} from 'lucide-react'
import {put} from '../../api'
import Tabs from '../../components/Tabs'
import {filterIssues,pageSize,priority} from '../discovery/issueList'
import {Pager,paginate,SearchField} from './ListControls'
import {useWorkspace} from '../../workspace'
import {businessOutcomes,isAnalyzing,libraryLimit,openLibraryTask} from '../traces/libraryState'
import {createLink} from '../discovery/release'
import {adviceLink,adviceTitle,discoveryLink} from '../discovery/navigation'
import {openInspection} from '../inspections/inspections'
import {inspect,viewTrace} from './EvidenceDialog'
import {releaseLink} from '../traces/versions'
import {pairLabels,pairedRows,taskLabel,topic,transitions,verification,type Detail,type TrackedIssue,type RecordRow,type TrackingReport} from './quality'

export type Update=(changes:Record<string,string>)=>void
type Props={report:TrackingReport;params:URLSearchParams;update:Update}

function Bar({count,total,baseline=false}:{count:number;total:number;baseline?:boolean}){
  const width=total?count*100/total:0
  return <div className={'quality-bar'+(baseline?' baseline':'')} title={(baseline?'基准':'当前版本')+' · '+total+' 条有对应分析'}>
    <span>{total?<i style={{width:width+'%'}}/>:null}</span><span>{total?Number(width.toFixed(1))+'%':'—'}</span>
    <small>{total?count+' / '+total:'未分析'}</small>
  </div>
}

const issueTypes={common:'共性问题',single:'单例问题',history:'历史问题'}
type IssueType=keyof typeof issueTypes
function issueType(issue:TrackedIssue):IssueType{
  return issue.count>1?'common':issue.count===1?'single':'history'
}

export function IssueList({report,params,update}:Props){
  const {busy,action}=useWorkspace()
  const {agent,issues,current,baseline}=report
  const followed=params.has('followed')
  const selected=params.get('issue')??params.get('focus')
  const activeIssue=issues.find(i=>i.key===selected)
  const groups:Record<IssueType,TrackedIssue[]>={common:[],single:[],history:[]}
  for(const issue of issues)groups[issueType(issue)].push(issue)
  const requested=params.get('view')
  const currentView=requested==='single'||(requested==='history'&&groups.history.length)?requested:'common'
  const view=activeIssue?issueType(activeIssue):currentView
  const tabs=(Object.keys(groups) as IssueType[]).filter(id=>id!=='history'||groups.history.length)
    .map(id=>({id,label:issueTypes[id]+'（'+groups[id].length+'个）'}))
  const q=params.get('q')??'',level=params.get('priority')??''
  const matching=filterIssues(groups[view].filter(i=>!followed||i.followed),q,level)
  // Opening a problem from another page should reveal it even if it is on a later page.
  const index=activeIssue?matching.indexOf(activeIssue):-1
  const {items,page,pages}=paginate(matching,index<0?Number(params.get('issuePage')):1+Math.floor(index/pageSize))
  const selectedRow=useRef<HTMLDivElement>(null)
  useLayoutEffect(()=>{
    selectedRow.current?.scrollIntoView?.({block:'nearest'})
  },[current.agent_version,activeIssue?.key,activeIssue?.followed,followed,baseline?.agent_version,page])
  const saved=useRef<Record<string,{q:string;priority:string;issuePage:string}>>({})
  function filter(changes:Record<string,string>){
    update({view,issue:'',focus:'',issuePage:'',...(activeIssue?{side:'',transition:''}:{}),...changes})
  }
  function switchTab(next:string){
    if(next===view)return
    saved.current[view]={q,priority:level,issuePage:String(page)}
    filter({view:next,...(saved.current[next]??{q:'',priority:''})})
  }
  const toggle=async(i:TrackedIssue)=>{
    const savedFollow=await action(()=>put('/quality/follow',{agent,signal:i.key,label:i.label,follow:!i.followed}),
      i.followed?'已取消关注':'已关注，将在同一 Agent 范围内跨版本跟踪')
    if(savedFollow&&followed&&selected===i.key&&i.followed)filter({})
  }
  const pending=current.rows.filter(r=>!r.discovery_id)
  const canStart=agent!=='unknown'&&(!!pending.length||issues.some(i=>i.count&&i.needs_refresh))
  const hasCurrent=groups.common.length+groups.single.length>0
  const filtered=!!(q.trim()||level||followed)
  const emptyFilter=!!groups[view].length&&!items.length
  const EmptyIcon=emptyFilter?Search:view==='single'?Files:Layers3
  return <section className="ws-surface quality-issues" aria-label="挖掘问题">
    <Tabs id="quality-issue" label="问题分类" className="ws-tabs quality-type-tabs" items={tabs}
      active={view} onChange={switchTab}/>
    <div className="quality-results" role="tabpanel" id={'quality-issue-panel-'+view} aria-labelledby={'quality-issue-tab-'+view}>
      {groups[view].length?<div className="quality-filters quality-issue-filters">
        <SearchField label="搜索问题标题" value={q} onChange={q=>filter({q})}/>
        <select aria-label="问题优先级" value={level} onChange={e=>filter({priority:e.target.value})}>
          <option value="">全部优先级</option>
          {Object.entries(priority).map(([value,label])=><option key={value} value={value}>{label}</option>)}
        </select>
        <label><input type="checkbox" checked={followed} onChange={e=>filter({followed:e.target.checked?'1':''})}/>仅看已关注</label>
      </div>:null}
      <div className="quality-issue-scroll" key={JSON.stringify([view,page,q,level,followed])}>
        {items.map(i=><div key={i.key} ref={selected===i.key?selectedRow:undefined}
          className={'quality-issue'+(selected===i.key?' active':'')}>
          <button type="button" aria-label={(i.followed?'取消关注':'关注')+i.label}
            className="quality-follow" aria-pressed={i.followed} disabled={busy||!i.discovery_id} onClick={()=>void toggle(i)}>
            <Star size={18} fill={i.followed?'currentColor':'none'}/></button>
          <button className="quality-select" aria-pressed={selected===i.key} onClick={()=>{
            const select=params.get('issue')!==i.key
            update({view,issue:select?i.key:'',focus:'',business:'',side:select&&!i.count&&i.previous?'base':'',transition:'',
              issuePage:page>1?String(page):''})
          }}>
            <span title={i.label}>{i.label}
              <small><i className={i.priority}/>{priority[i.priority]}{!i.count?(i.previous?' · 仅基准命中':' · 历史关注'):''}</small>
            </span>
            <span className="quality-bars">
              {baseline?<Bar count={i.previous} total={i.previous_observed} baseline/>:null}
              <Bar count={i.count} total={i.observed}/>
            </span>
          </button>
        </div>)}
        {!items.length?<div className="quality-empty">
          <EmptyIcon size={32} strokeWidth={1.6} aria-hidden="true"/>
          {emptyFilter?<><strong>没有符合筛选条件的{issueTypes[view]}</strong>
            <button className="text-button" onClick={()=>filter({q:'',priority:'',followed:''})}>清除问题筛选</button></>:
            !hasCurrent?<GroupingPrompt report={report} ready={canStart?pending.length:0}/>:
            view==='common'?<><strong>暂未发现共性问题</strong>
              <p>同一版本至少有 2 条不同轨迹支持相同问题行为，才会归为共性问题。</p>
              <button className="text-button" onClick={()=>switchTab('single')}>查看单例问题</button></>:
            <><strong>暂无单例问题</strong>
              <button className="text-button" onClick={()=>switchTab('common')}>查看共性问题列表</button></>}
        </div>:null}
      </div>
      {pages>1||(filtered&&!!items.length)?<div className="quality-list-foot">
        <span aria-live="polite">{filtered?'匹配 ':'共 '}{matching.length} 个问题</span>
        <Pager label="问题分页" page={page} pages={pages} onChange={n=>filter({issuePage:String(n)})}/>
      </div>:null}
    </div>
    {activeIssue&&report.comparison?.comparable?<div className="quality-verify" role="status">
      <strong>同一用例复测</strong>{verification(report,activeIssue)}
      <button className="text-button" onClick={()=>update({tab:'pairs',issue:activeIssue.key,focus:'',transition:''})}>逐例查看</button>
    </div>:null}
    {activeIssue?.discovery_id?<div className="quality-issue-actions">
      <a href={activeIssue.count?releaseLink('issues',agent,current.agent_version,activeIssue.key):
        discoveryLink(activeIssue.discovery_id,activeIssue.key)}>{activeIssue.count?'查看问题与证据':'查看历史证据'}</a>
      {!activeIssue.count?<span>当前版本暂无命中证据</span>:activeIssue.needs_refresh?<span>请在共性问题页更新归组</span>:activeIssue.advice?.stale?
        <a href={adviceLink(activeIssue.discovery_id,activeIssue.key)}>更新改进建议</a>:activeIssue.advice?<a href={'#/tasks/improvements/'+activeIssue.advice.id+'?issue='+encodeURIComponent(activeIssue.key)}>{adviceTitle(activeIssue.advice)}</a>:
        <a href={adviceLink(activeIssue.discovery_id,activeIssue.key)}>生成改进建议</a>}
    </div>:null}
    {items.length||hasCurrent&&canStart?<div className="quality-legend">
      {items.length?<>{baseline?<span><i/>基准</span>:null}
        <span><i className="current"/>当前版本</span>
        <span title="同一 Agent 内，已完成归组且比对过该问题的轨迹">命中 / 已比对轨迹</span></>:null}
      {hasCurrent&&canStart?<Discover report={report}/>:null}
    </div>:null}
  </section>
}

function GroupingPrompt({report,ready}:{report:TrackingReport;ready:number}){
  const analyzed=report.current.rows.find(r=>r.discovery_id)?.discovery_id
  if(ready)return <><strong>当前版本有 {ready} 条轨迹可挖掘</strong><Discover report={report} initial/></>
  if(analyzed)return <><strong>本次未发现可归组的问题</strong>
    <a href={discoveryLink(analyzed)}>查看共性挖掘任务</a></>
  return <><strong>当前版本暂无归组结果</strong><p>选择已识别的 Agent 版本即可直接挖掘。</p></>
}

export function nextWork(rows:RecordRow[]){
  const diagnose=rows.filter(r=>r.outcome!=='unknown'&&!r.linear_error&&!r.job_id&&!isAnalyzing(r.diagnosis))
  const inspectable=rows.filter(r=>!r.inspection_id&&!r.job_id&&!r.linear_error&&!r.analysis&&!isAnalyzing(r.diagnosis))
  const suggested=rows.find(r=>r.inspection_id&&r.suggestion&&!r.adopted&&r.inspection_decision!=='deferred'&&
    (r.conflict||r.outcome==='unknown'&&r.suggestion!=='unknown'))
  const check=rows.find(r=>r.notes.length>0)
  const unanswered=rows.find(r=>r.outcome==='unknown'&&r.inspection_decision!=='deferred')
  const eligible=rows.filter(r=>r.eligible&&!isAnalyzing(r.diagnosis))
  return {diagnose,inspectable,suggested,check,unanswered,eligible}
}

function ChooseTraces({report}:{report:TrackingReport}){
  return <a href={releaseLink('library',report.agent,report.current.agent_version)}>在轨迹库选择（最多 {libraryLimit} 条）</a>
}

function Discover({report,initial=false}:{report:TrackingReport;initial?:boolean}){
  return <a className={initial?'primary small':'secondary small'} title="复用有效诊断，同时检查原始轨迹中的独立问题"
    href={createLink({agent:report.agent,agent_version:report.current.agent_version})}>{initial?'开始共性挖掘':'更新共性问题'}</a>
}

export function NextAction({report}:{report:TrackingReport}){
  const rows=report.current.rows
  const {suggested,check,unanswered,inspectable}=nextWork(rows)
  if(suggested)return <button className="text-button" onClick={()=>inspect(suggested)}>核对建议</button>
  if(check)return <button className="text-button" onClick={()=>viewTrace(check)}>核对归因</button>
  if(report.comparison?.comparable&&!report.current.stats.unknown)return null
  if(inspectable.length>libraryLimit)return <ChooseTraces report={report}/>
  if(inspectable.length)return <button className="text-button" onClick={()=>openInspection(inspectable.map(r=>r.id))}>
    新建结果质检（{inspectable.length}）</button>
  if(unanswered)return <button className="text-button" onClick={()=>unanswered.inspection_id?inspect(unanswered):viewTrace(unanswered)}>核对业务结果</button>
  return null
}

function Actions({rows,report}:{rows:RecordRow[];report:TrackingReport}){
  const {diagnose}=nextWork(rows)
  if(diagnose.length>libraryLimit)return <ChooseTraces report={report}/>
  function startDiagnosis(){
    const origin=diagnose[0]?.inspection_id
    const id=origin&&diagnose.every(r=>r.adopted&&r.inspection_id===origin)?origin:undefined
    openLibraryTask(new URLSearchParams(),diagnose,location.hash.slice(1),id)
  }
  return diagnose.length?<button className="secondary small" title="仅纳入筛选范围内已判定且尚无有效诊断的空闲轨迹"
    onClick={startDiagnosis}>新建轨迹诊断（{diagnose.length}）</button>:null
}

type WithOpen={open:(detail:Detail)=>void}
function EvidenceButton({row,label,onClick}:{row:RecordRow;label:string;onClick:()=>void}){
  return <button className="quality-open" type="button" title={label+' · '+row.title}
    aria-label={label+' '+taskLabel(row)} aria-haspopup="dialog" onClick={onClick}>
    <span className="quality-clamp">{taskLabel(row)}</span>
  </button>
}

function matchesTask(row:RecordRow,query:string){
  return taskLabel(row).toLowerCase().includes(query)||row.title.toLowerCase().includes(query)
}

function Pairs({report,params,update,open,query,requested,setPage}:Props & WithOpen & {
  query:string;requested:number;setPage:(page:number)=>void
}){
  const {current,baseline,comparison}=report
  if(!baseline||!comparison)return <div className="quality-empty">选择对比基准后，可查看两个版本中相同用例的业务变化。</div>
  if(!comparison.comparable)return <div className="quality-empty">
    {comparison.reasons.map(reason=><p key={reason}>{reason}。</p>)}
    <button className="text-button" onClick={()=>update({tab:''})}>查看关联轨迹</button>
  </div>
  const issue=report.issues.find(i=>i.key===params.get('issue'))
  const pairs=pairedRows(report,issue?.key).filter(p=>!query||matchesTask(p.row,query)||matchesTask(p.previous,query))
  const selected=params.get('transition')??''
  const shown=pairs.filter(p=>!selected||p.key===selected)
  const {items,page,pages}=paginate(shown,requested)
  return <>
    <div className="quality-transitions">
      <button aria-pressed={!selected} onClick={()=>update({transition:''})}>全部 {pairs.length} 组</button>
      {Object.entries(transitions).map(([key,label])=>{
        const count=pairs.filter(p=>p.key===key).length
        return count||key===selected?<button key={key} aria-pressed={selected===key} onClick={()=>update({transition:key})}>{label} {count}</button>:null
      })}
    </div>
    <div className="quality-table-scroll" key={page+':'+selected+':'+query}>
      {items.length?<table className="quality-grid quality-pair-table">
        <thead><tr><th>任务要求</th><th>配对依据</th><th>基准结果</th><th>当前结果</th></tr></thead>
        <tbody>{items.map(p=><tr key={p.row.id}>
          <td><EvidenceButton row={p.row} label="并排查看" onClick={()=>open(p)}/></td>
          <td>{pairLabels[p.basis]}</td>
          <td className={'quality-status '+p.previous.outcome}>{businessOutcomes[p.previous.outcome]}</td>
          <td className={'quality-status '+p.row.outcome}>{businessOutcomes[p.row.outcome]}</td>
        </tr>)}</tbody>
      </table>:<div className="quality-empty">{query?'没有符合条件的用例，请调整搜索词或结果类型。':'没有符合条件的唯一配对。请核对用例编号或任务要求。'}</div>}
    </div>
    <div className="quality-table-foot">
      <span>匹配 {shown.length} 组 · 当前 {current.stats.total} 条 · 基准 {baseline.stats.total} 条</span>
      {issue?<button className="text-button" onClick={()=>update({issue:''})} title="任一侧命中所选问题">{issue.label}<X size={13}/></button>:null}
      <Pager label="用例分页" page={page} pages={pages} onChange={setPage}/>
    </div>
  </>
}

export function Records(props:Props & WithOpen){
  // Keep task/evidence keywords out of links and reset them when changing the displayed scope.
  const scope=['tab','issue','business','side'].map(key=>props.params.get(key))
  return <RecordList key={JSON.stringify(scope)} {...props}/>
}

function RecordList(props:Props & WithOpen){
  const {report,params,update,open}=props
  const [search,setSearch]=useState('')
  const [requested,setPage]=useState(1)
  const query=search.trim().toLowerCase()
  const {current,baseline}=report
  const paired=params.get('tab')==='pairs'
  const fromBaseline=!!baseline&&params.get('side')==='base'
  const scope=fromBaseline?baseline:current
  const issue=report.issues.find(i=>i.key===params.get('issue'))
  const outcome=params.get('business')||''
  const rows=paired?[]:scope.rows.filter(row=>(!issue||row.issues.some(i=>i.key===issue.key))&&(!outcome||row.outcome===outcome)&&
    (!query||matchesTask(row,query)||topic(row,issue?.key).detail.toLowerCase().includes(query)))
  const {items,page,pages,offset}=paginate(rows,requested)
  function changeSearch(value:string){
    setSearch(value)
    setPage(1)
  }
  return <section className="ws-surface quality-records" aria-label="看板详情">
    <div className="quality-panel-header">
      <div className="quality-tabs">
        <button aria-pressed={!paired} onClick={()=>update({tab:''})}>关联轨迹</button>
        <button aria-pressed={paired} onClick={()=>update({tab:'pairs',transition:''})}>逐例对比</button>
      </div>
      <div className="quality-filters">
        {!paired||report.comparison?.comparable?<SearchField label={paired?'搜索两版任务要求':'搜索任务要求或证据摘要'}
          value={search} onChange={changeSearch}/>:null}
        {baseline&&!paired?<select aria-label="查看版本" value={fromBaseline?'base':''}
          onChange={e=>update({side:e.target.value})}><option value="">当前版本</option><option value="base">基准</option></select>:null}
        {!paired?<label>业务结果<select aria-label="业务结果" value={outcome} onChange={e=>update({business:e.target.value})}>
          <option value="">全部</option>
          {Object.entries(businessOutcomes).map(([id,title])=><option value={id} key={id}>{title}</option>)}
        </select></label>:null}
        {!paired&&!fromBaseline?<Actions rows={rows} report={report}/>:null}
      </div>
    </div>
    {paired?<Pairs {...props} query={query} requested={requested} setPage={setPage}
      update={changes=>{setPage(1);update(changes)}}/>:<>
      {params.get('issue')&&!issue?<div role="status" className="quality-unavailable">所选问题在该范围内没有有效关联。下方展示当前版本轨迹，请核对执行证据是否已更新。
        <button className="text-button" onClick={()=>update({issue:''})}>清除选择</button></div>:null}
      <div className="quality-table-scroll" key={page+':'+query}>
        {items.length?<table className="quality-grid quality-row-table"><thead><tr>
          <th>序号</th><th>任务要求</th><th>证据摘要</th><th>业务结果</th></tr></thead>
          <tbody>{items.map((row,index)=>{
            const summary=topic(row,issue?.key)
            return <tr key={row.id}>
              <td>{offset+index+1}</td>
              <td><EvidenceButton row={row} label="查看证据" onClick={()=>open({row,fromBaseline})}/></td>
              <td><span className="quality-clamp" title={summary.detail}><b>{summary.source}</b> · {summary.detail}</span></td>
              <td className={'quality-status '+row.outcome}>{businessOutcomes[row.outcome]}</td>
            </tr>
          })}</tbody></table>:<div className="quality-empty">
            {scope.stats.total?'没有符合筛选条件的轨迹。':'当前范围没有轨迹。'}
            {query?<button className="text-button" onClick={()=>changeSearch('')}>清除搜索</button>:
              issue||outcome?<button className="text-button" onClick={()=>update({issue:'',business:'',side:''})}>清除筛选</button>:
              <a href="#/library">前往轨迹库</a>}
          </div>}
      </div>
      <div className="quality-table-foot">
        <span>{fromBaseline?'基准':'当前版本'} {rows.length} / {scope.stats.total} 条</span>
        {issue?<button className="text-button" onClick={()=>update({issue:'',side:''})}>{issue.label}<X size={13}/></button>:null}
        <Pager label="轨迹分页" page={page} pages={pages} onChange={setPage}/>
      </div>
    </>}
  </section>
}
