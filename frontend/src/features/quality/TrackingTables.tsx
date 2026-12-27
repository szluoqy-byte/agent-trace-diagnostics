import {useLayoutEffect,useRef} from 'react'
import {Star,X} from 'lucide-react'
import {put} from '../../api'
import {useWorkspace} from '../../workspace'
import {businessOutcomes,isAnalyzing,libraryLimit,openLibraryTask} from '../traces/libraryState'
import {openDiscovery} from '../improvements/improvements'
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

export function IssueList({report,params,update}:Props){
  const {busy,action}=useWorkspace()
  const {agent,issues,current,baseline}=report
  const followed=params.has('followed')
  const selected=params.get('issue')??params.get('focus')
  const {eligible}=nextWork(current.rows)
  const ready=eligible.filter(r=>!r.discovery_id)
  const analyzed=current.rows.filter(r=>!!r.discovery_id)
  const activeIssue=issues.find(i=>i.key===selected)
  const selectedRow=useRef<HTMLDivElement>(null)
  useLayoutEffect(()=>{
    selectedRow.current?.scrollIntoView?.({block:'nearest'})
  },[current.agent_version,activeIssue?.key,activeIssue?.followed,followed,report.baseline?.agent_version])
  const canStart=ready.length>0
  const visible=issues.filter(i=>!followed||i.followed)
  const toggle=async(i:TrackedIssue)=>{
    const saved=await action(()=>put('/quality/follow',{agent,signal:i.key,label:i.label,follow:!i.followed}),
      i.followed?'已取消关注':'已关注，将在同一 Agent 范围内跨版本跟踪')
    if(saved&&followed&&selected===i.key&&i.followed)update({issue:'',focus:''})
  }
  return <section className="ws-surface quality-issues" aria-label="诊断问题">
    <div className="quality-panel-header">
      <h2>诊断问题</h2>
      <label><input type="checkbox" checked={followed} onChange={e=>update({followed:e.target.checked?'1':'',issue:'',focus:''})}/>仅看已关注</label>
    </div>
    <div className="quality-issue-scroll">
      {visible.map(i=><div key={i.key} ref={selected===i.key?selectedRow:undefined}
        className={'quality-issue'+(selected===i.key?' active':'')}>
        <button type="button" aria-label={(i.followed?'取消关注':'关注')+i.label}
          className="quality-follow" aria-pressed={i.followed} disabled={busy||!i.discovery_id} onClick={()=>void toggle(i)}>
          <Star size={19} fill={i.followed?'currentColor':'none'}/></button>
        <button className="quality-select" aria-pressed={selected===i.key} onClick={()=>update({
          issue:params.get('issue')===i.key?'':i.key,focus:'',business:'',side:!i.count&&i.previous?'base':'',transition:'',
        })}>
          <span title={i.label}>{i.label}
            <small>{!i.count&&!i.previous?'历史关注':(i.count||i.previous)>1?'共性问题':'单例'} · {i.agent_name}</small>
          </span>
          <span className="quality-bars">
            {baseline?<Bar count={i.previous} total={i.previous_observed} baseline/>:null}
            <Bar count={i.count} total={i.observed}/>
          </span>
        </button>
      </div>)}
      {!visible.length?<div className="quality-empty">{followed?'点击问题旁的星标，即可跨版本关注。':
        canStart?'已有 '+ready.length+' 条失败诊断可用于归组。':
        analyzed.length?'本次诊断证据不足以归组。请补充或核对诊断。':
        current.rows.some(r=>r.notes.length)?'暂无可归组的证据，请核对关键步骤及对应原文。':
        '还没有归组结果。核对业务结果后，先诊断失败轨迹，再进行共性挖掘。'}
        {!followed&&canStart?<Discover rows={eligible} report={report} primary/>:null}
        {!followed&&analyzed.length&&!canStart?<a href={discoveryLink(analyzed[0].discovery_id!)}>查看共性挖掘任务</a>:null}</div>:null}
    </div>
    {activeIssue&&report.comparison?.comparable?<div className="quality-verify" role="status">
      <strong>同一用例复测</strong>{verification(report,activeIssue)}
      <button className="text-button" onClick={()=>update({tab:'pairs',issue:activeIssue.key,focus:'',transition:''})}>逐例查看</button>
    </div>:null}
    {activeIssue?.discovery_id?<div className="quality-issue-actions">
      <a href={activeIssue.count?releaseLink('issues',agent,current.agent_version,activeIssue.key):
        discoveryLink(activeIssue.discovery_id,activeIssue.key)}>{activeIssue.count?'查看问题与证据':'查看历史证据'}</a>
      {!activeIssue.count?<span>当前版本暂无命中证据</span>:activeIssue.needs_refresh?<span>请在共性问题页更新归组</span>:activeIssue.advice?<a href={'#/tasks/improvements/'+activeIssue.advice.id+'?issue='+encodeURIComponent(activeIssue.key)}>{adviceTitle(activeIssue.advice)}</a>:
        <a href={adviceLink(activeIssue.discovery_id,activeIssue.key)}>生成改进建议</a>}
    </div>:null}
    <div className="quality-legend">
      {baseline?<span><i/>基准</span>:null}
      <span><i className="current"/>当前版本</span>
      <span title="同一 Agent 内，已完成归组且比对过该问题的失败诊断">命中 / 已比对的失败诊断</span>
    </div>
  </section>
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

function Discover({rows,report,primary=false}:{rows:RecordRow[];report:TrackingReport;primary?:boolean}){
  if(rows.length>libraryLimit)return <ChooseTraces report={report}/>
  return <button className={primary?'primary small':'secondary small'} title="一起归组当前版本中有有效诊断证据的失败轨迹"
    onClick={()=>openDiscovery({trace_ids:rows.map(r=>r.id)})}>共性挖掘{primary?'':'（'+rows.length+'）'}</button>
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
  const {eligible}=nextWork(report.current.rows)
  const needsGrouping=report.issues.length>0&&eligible.some(r=>!r.discovery_id)
  if(diagnose.length>libraryLimit||needsGrouping&&eligible.length>libraryLimit)return <ChooseTraces report={report}/>
  function startDiagnosis(){
    const origin=diagnose[0]?.inspection_id
    const id=origin&&diagnose.every(r=>r.adopted&&r.inspection_id===origin)?origin:undefined
    openLibraryTask(new URLSearchParams(),diagnose,location.hash.slice(1),id)
  }
  return <>
    {diagnose.length?<button className="secondary small" title="仅纳入筛选范围内已判定且尚无有效诊断的空闲轨迹"
      onClick={startDiagnosis}>新建轨迹诊断（{diagnose.length}）</button>:null}
    {needsGrouping?<Discover rows={eligible} report={report}/>:null}
  </>
}

type WithOpen={open:(detail:Detail)=>void}
function EvidenceButton({row,label,onClick}:{row:RecordRow;label:string;onClick:()=>void}){
  return <button className="quality-open" type="button" title={label+' · '+row.title}
    aria-label={label+' '+taskLabel(row)} aria-haspopup="dialog" onClick={onClick}>
    <span className="quality-clamp">{taskLabel(row)}</span>
  </button>
}

function Pairs({report,params,update,open}:Props & WithOpen){
  const {current,baseline,comparison}=report
  if(!baseline||!comparison)return <div className="quality-empty">选择对比基准后，可查看两个版本中相同用例的业务变化。</div>
  if(!comparison.comparable)return <div className="quality-empty">
    {comparison.reasons.map(reason=><p key={reason}>{reason}。</p>)}
    <button className="text-button" onClick={()=>update({tab:''})}>查看关联轨迹</button>
  </div>
  const issue=params.get('issue')
  const pairs=pairedRows(report,issue)
  const selected=params.get('transition')??''
  const shown=pairs.filter(p=>!selected||p.key===selected)
  return <>
    <div className="quality-transitions">
      <button aria-pressed={!selected} onClick={()=>update({transition:''})}>全部 {pairs.length} 组</button>
      {Object.entries(transitions).map(([key,label])=>{
        const count=pairs.filter(p=>p.key===key).length
        return count||key===selected?<button key={key} aria-pressed={selected===key} onClick={()=>update({transition:key})}>{label} {count}</button>:null
      })}
    </div>
    <div className="quality-table-scroll" key={issue+':'+selected}>
      {shown.length?<table className="quality-grid quality-pair-table">
        <thead><tr><th>任务要求</th><th>配对依据</th><th>基准结果</th><th>当前结果</th></tr></thead>
        <tbody>{shown.map(p=><tr key={p.row.id}>
          <td><EvidenceButton row={p.row} label="并排查看" onClick={()=>open(p)}/></td>
          <td>{pairLabels[p.basis]}</td>
          <td className={'quality-status '+p.previous.outcome}>{businessOutcomes[p.previous.outcome]}</td>
          <td className={'quality-status '+p.row.outcome}>{businessOutcomes[p.row.outcome]}</td>
        </tr>)}</tbody>
      </table>:<div className="quality-empty">没有符合条件的唯一配对。请核对用例编号或任务要求，重复、缺失或冲突的用例不会强行匹配。</div>}
    </div>
    <div className="quality-table-foot">匹配 {pairs.length} 组 · 当前 {current.stats.total} 条 · 基准 {baseline.stats.total} 条{issue?' · 任一侧命中所选问题':''}</div>
  </>
}

export function Records(props:Props & WithOpen){
  const {report,params,update,open}=props
  const {current,baseline}=report
  const paired=params.get('tab')==='pairs'
  const fromBaseline=!!baseline&&params.get('side')==='base'
  const scope=fromBaseline?baseline:current
  const issue=report.issues.find(i=>i.key===params.get('issue'))
  const outcome=params.get('business')||''
  const rows=scope.rows.filter(row=>(!issue||row.issues.some(i=>i.key===issue.key))&&(!outcome||row.outcome===outcome))
  return <section className="ws-surface quality-records" aria-label="跟踪详情">
    <div className="quality-panel-header">
      <div className="quality-tabs">
        <button aria-pressed={!paired} onClick={()=>update({tab:''})}>关联轨迹</button>
        <button aria-pressed={paired} onClick={()=>update({tab:'pairs',transition:''})}>逐例对比</button>
      </div>
      <div className="quality-filters">
        {baseline&&!paired?<select aria-label="查看版本" value={fromBaseline?'base':''}
          onChange={e=>update({side:e.target.value})}><option value="">当前版本</option><option value="base">基准</option></select>:null}
        {!paired?<label>业务结果<select aria-label="业务结果" value={outcome} onChange={e=>update({business:e.target.value})}>
          <option value="">全部</option>
          {Object.entries(businessOutcomes).map(([id,title])=><option value={id} key={id}>{title}</option>)}
        </select></label>:null}
        {!paired&&!fromBaseline?<Actions rows={rows} report={report}/>:null}
      </div>
    </div>
    {paired?<Pairs {...props}/>:<>
      {params.get('issue')&&!issue?<div role="status" className="quality-unavailable">所选问题在该范围内没有有效关联。下方展示当前版本轨迹，请核对诊断是否已更新。
        <button className="text-button" onClick={()=>update({issue:''})}>清除选择</button></div>:null}
      <div className="quality-table-scroll" key={[scope.agent_version,report.agent,issue?.key,outcome].join(':')}>
        {rows.length?<table className="quality-grid quality-row-table"><thead><tr>
          <th>序号</th><th>任务要求</th><th>证据摘要</th><th>业务结果</th></tr></thead>
          <tbody>{rows.map((row,index)=>{
            const summary=topic(row,issue?.key)
            return <tr key={row.id}>
              <td>{index+1}</td>
              <td><EvidenceButton row={row} label="查看证据" onClick={()=>open({row,fromBaseline})}/></td>
              <td><span className="quality-clamp" title={summary.detail}><b>{summary.source}</b> · {summary.detail}</span></td>
              <td className={'quality-status '+row.outcome}>{businessOutcomes[row.outcome]}</td>
            </tr>
          })}</tbody></table>:<div className="quality-empty">
            {scope.stats.total?'没有符合筛选条件的轨迹。':'当前范围没有轨迹。'}
            {issue||outcome?<button className="text-button" onClick={()=>update({issue:'',business:''})}>清除筛选</button>:
              <a href="#/library">前往轨迹库</a>}
          </div>}
      </div>
      <div className="quality-table-foot">
        <span>{fromBaseline?'基准':'当前版本'} {rows.length} / {scope.stats.total} 条</span>
        {issue?<button className="text-button" onClick={()=>update({issue:''})}>{issue.label}<X size={13}/></button>:null}
        <span>当前业务结果 · 最新有效分析</span>
      </div>
    </>}
  </section>
}
