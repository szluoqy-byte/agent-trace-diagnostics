import {SignalDetail,SignalList} from './ExecutionSignals'
import {useState} from 'react'
import ActionMenu from '../../components/ActionMenu'
import {BookOpen,ChartNoAxesCombined,Download,FolderOpen,Info,RefreshCw} from 'lucide-react'
import {useWorkspace} from '../../workspace'
import {TraceImportDialog,type Imported} from '../traces/VersionEditor'
import {agentName,releaseLink} from '../traces/versions'
import {openQuality} from './navigation'
import {MetricsDialog,StandardDialog} from './QualityDialogs'
import {VersionScope,useVersionReport} from './VersionScope'
import EvidenceDialog from './EvidenceDialog'
import {NextAction,Records,IssueList,type Update} from './TrackingTables'
import {exportReport,pairSummary,rate,summaryText,type Detail,type Panel,type TrackingReport} from './quality'

function Metrics({report,update,active}:{report:TrackingReport;update:Update;active?:string}){
  const s=report.current.stats,base=report.baseline?.stats
  function metric(value:number|string,previous?:number|string){
    return <strong>{value}{previous!==undefined?<small>基准 {previous}</small>:null}</strong>
  }
  function filter(business:string){
    update({...clearFilters,business})
  }
  return <section className="ws-surface quality-stats" aria-label="当前版本业务结果">
    <button aria-pressed={active===''} onClick={()=>filter('')}><span>轨迹总数</span>{metric(s.total,base?.total)}
      <small>{s.covered} 条已质检或诊断</small></button>
    <button aria-pressed={active==='succeeded'} onClick={()=>filter('succeeded')}><span>业务成功率</span>{metric(rate(s.success_rate),base?rate(base.success_rate):undefined)}
      <small>{s.succeeded} 条成功 / {s.total-s.unknown} 条已判定</small></button>
    <button aria-pressed={active==='failed'} onClick={()=>filter('failed')}><span>业务失败</span>{metric(s.failed,base?.failed)}
      <small>{report.current.rows.filter(r=>r.eligible).length} 条有有效诊断</small></button>
    <button aria-pressed={active==='unknown'} onClick={()=>filter('unknown')}><span>未判定</span>{metric(s.unknown,base?.unknown)}
      <small>{s.unknown?'暂不计入业务成功率':'当前版本已全部判定'}</small></button>
  </section>
}

const clearFilters={signal:'',business:'',issue:'',focus:'',side:'',tab:'',transition:''}

export default function QualityWorkspace({params,ids}:{params:URLSearchParams;ids:string[]}){
  const {refresh,busy,go}=useWorkspace()
  const {report,error}=useVersionReport(params,ids)
  const [panel,setPanel]=useState<Panel>()
  const [detail,setDetail]=useState<Detail>()
  const close=()=>{setPanel(undefined);setDetail(undefined)}
  function update(changes:Record<string,string>){
    const next=new URLSearchParams(params)
    for(const [key,value] of Object.entries(changes)){
      if(value)next.set(key,value)
      else next.delete(key)
    }
    history.replaceState(history.state,'','#/quality'+(next.size?'?'+next:''))
    window.dispatchEvent(new Event('hashchange'))
  }
  if(error)return <div className="empty"><h1>质量看板</h1><p role="alert">{error}</p>
    <div className="ws-actions"><button className="secondary" onClick={refresh}>重试</button>
    <a href="#/quality">重新选择版本</a><a href="#/library">重新选择轨迹</a></div></div>
  if(!report)return <p role="status">正在加载质量看板…</p>
  const {current,agents,agent,origin}=report
  const name=agentName(agents,agent)
  const signals=report.signals??[]
  const signal=signals.find(s=>s.key===params.get('signal'))
  const focused=params.get('issue')||params.get('focus')||''
  const empty=!current.stats.total
  const pairs=pairSummary(report)
  function imported(items:Imported[]){
    const added=items.filter(r=>r.added!==false)
    if(!added.length)return
    const release=added[0].agent_version
    if(release&&release!==current.agent_version&&current.agent_version&&agent!=='unknown'&&
        added.every(r=>r.agent===agent&&r.agent_version===release)){
      const query=new URLSearchParams({agent,agent_version:release,baseline:current.agent_version})
      if(focused)query.set('focus',focused)
      if(signal)query.set('signal',signal.key)
      go('/quality?'+query)
    }else openQuality(added.map(row=>row.id))
  }
  return <div className="quality-workspace">
    <div className="ws-heading">
      <div className="quality-title"><h1>质量看板</h1><button className="icon-button" title="刷新质量看板" aria-label="刷新质量看板"
        onClick={refresh} disabled={busy}><RefreshCw size={16}/></button></div>
      <div className="ws-actions">
        <button className="primary" disabled={busy} onClick={()=>setPanel('import')}>{empty?'导入轨迹':'导入新版本轨迹'}</button>
        <ActionMenu label="更多质量看板操作" caption="更多">
          {!empty?<a href={releaseLink('library',agent,current.agent_version)}>
            <FolderOpen size={16}/>{current.agent_version?'管理版本轨迹':'去标注版本'}</a>:null}
          <button type="button" onClick={()=>setPanel('standard')}><BookOpen size={16}/>验收标准</button>
          <button type="button" onClick={()=>setPanel('metrics')}><ChartNoAxesCombined size={16}/>查看指标</button>
          <button type="button" disabled={empty} title="导出当前 Agent 范围的完整报告，含对比基准和证据摘要"
            onClick={()=>exportReport(report)}><Download size={16}/>导出报告</button>
        </ActionMenu>
      </div>
    </div>
    <VersionScope report={report} compare/>
    {origin?<div className="release-origin">已根据{params.get('source')==='selection'?'所选轨迹':'来源任务'}定位到 {name} · {current.name}。
      统计包含该版本全部 {current.stats.total} 条轨迹。{origin.flatMap(a=>a.versions).length>1?'来源涉及多个 Agent 或版本，可在上方切换。':''}</div>:null}
    <Metrics report={report} update={update} active={signal||params.has('issue')||params.has('side')||params.has('tab')?
      undefined:params.get('business')||''}/>
    <div className="quality-notice" role="status">
      <Info size={18}/>
      {pairs?.matched?<span className="quality-comparison">
        <span>同例成功率 <strong>{pairs.before} → {pairs.after}</strong></span>
        <span>双方已判定 {pairs.matched} / {pairs.total} 组</span>
        <span className="quality-status succeeded">改善 {pairs.resolved} 组</span>
        <span className="quality-status failed">回退 {pairs.regressed} 组</span>
        <span>持续失败 {pairs.failed} 组</span>
        {pairs.unknown?<span>结果未齐 {pairs.unknown} 组</span>:null}
      </span>:<span>{summaryText(report)}</span>}
      {signals.length?<button className="text-button" onClick={()=>update({...clearFilters,signal:signal?'':signals[0].key})}>
        {signal?'返回挖掘问题':'重复现象（'+signals.length+'）'}</button>:null}
      {!empty&&!signal?<NextAction report={report}/>:null}
      {!empty?<a href={releaseLink('issues',agent,current.agent_version)}>查看共性问题</a>:null}
      {pairs?.regressed?<button className="text-button"
        onClick={()=>update({...clearFilters,tab:'pairs',transition:'regressed'})}>查看回退</button>:null}
      {empty?<a href="#/library">前往轨迹库</a>:null}
    </div>
    {signal?<div className="discovery-panels signal-panels">
      <section className="ws-surface discovery-list" aria-label="重复现象列表">
        <div className="quality-panel-header"><h2>重复现象</h2>
          <button className="text-button" onClick={()=>update({signal:''})}>查看挖掘问题</button></div>
        <SignalList items={signals} active={signal} select={key=>update({signal:key})}/>
      </section>
      <SignalDetail key={signal.key} item={signal} report={report} tracking/>
    </div>:<div className="quality-panels">
      <IssueList report={report} params={params} update={update}/>
      <Records report={report} params={params} update={update} open={setDetail}/>
    </div>}
    {panel==='metrics'?<MetricsDialog report={report} onClose={close}/>:null}
    {panel==='standard'?<StandardDialog agent={agent} agents={agents} onClose={close}/>:null}
    {panel==='import'?<TraceImportDialog onClose={close} onImported={imported}
      from={empty?undefined:{name,version:current.agent_version}}/>:null}
    {detail?<EvidenceDialog detail={detail} version={detail.fromBaseline&&report.baseline?report.baseline:current} onClose={close}/>:null}
  </div>
}
