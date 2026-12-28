import {ChevronRight,Star} from 'lucide-react'
import {put} from '../../api'
import {useWorkspace} from '../../workspace'
import {businessOutcomes,isAnalyzing,libraryLimit,libraryResultPath,openLibraryTask} from '../traces/libraryState'
import {releaseLink} from '../traces/versions'
import {showSource} from './navigation'
import {rate,type CallEvidence,type EventStats,type ExecutionSignal,type RecordRow,type TrackingReport,type VersionView} from './quality'
import '../discovery/discovery.css'
import './signals.css'

type Select=(key:string)=>void
const hits=(stats:EventStats)=>stats.exposed?stats.count+' / '+stats.exposed:'无同类调用'
const share=(count:number,total:number)=>total?count+' / '+total:'无样本'
const title=(item:ExecutionSignal)=>item.op+' · '+item.label

export function SignalList({items,active,select}:{items:ExecutionSignal[];active:ExecutionSignal;select:Select}){
  const traces=new Set(items.flatMap(i=>i.current.members.map(m=>m.id)))
  return <>
    <div className="discovery-scroll">
      {items.map(item=><button type="button" className="discovery-choice signal-choice" key={item.key}
        aria-pressed={item===active} onClick={()=>select(item.key)}>
        <span><strong>{title(item)}</strong>
          <small>{item.followed?'已关注 · ':''}{item.current.calls} 次调用
            {item.baseline?' · 基准 '+hits(item.baseline):' · 业务失败 '+item.current.failed+' 条'}</small>
        </span>
        <b>{item.current.count} 条</b><ChevronRight size={16} aria-hidden="true"/>
      </button>)}
    </div>
    <footer className="discovery-list-footer">当前命中 {traces.size} 条执行 · 同一执行可命中多种现象</footer>
  </>
}

function Source({row,event}:{row:RecordRow;event:CallEvidence}){
  const query=new URLSearchParams()
  if(event.step!=null)query.set('step',String(event.step))
  if(event.span_id)query.set('span',event.span_id)
  return <button type="button" className="signal-step" onClick={()=>showSource(libraryResultPath(row.id,query))}>
    {event.step!=null?'#'+event.step:'查看调用'}</button>
}

const roles:Record<string,string>={related:'伴随现象',unknown:'影响未明',recovered:'有恢复证据',cause:'与主诊断相符'}

function Member({row,member,role,number}:{number:number;row:RecordRow;member:EventStats['members'][number];role?:string}){
  const segments=new Map<string,CallEvidence[]>()
  for(const e of member.events){
    const caption=[e.marker,e.parent_step!=null?'上级 #'+e.parent_step:'',e.parent_exit&&!/^\d+$/.test(e.parent_exit)?e.parent_exit:'',
      e.concurrent?'有并发调用':'',e.recovered?'同参再调有返回'+(e.return_step!=null?' #'+e.return_step:''):''].filter(Boolean).join(' · ')
    const list=segments.get(caption)??[]
    list.push(e)
    segments.set(caption,list)
  }
  return <article className="discovery-case">
    <header><span className="discovery-source">执行 {number}</span><span className={'quality-status '+row.outcome}>{businessOutcomes[row.outcome]}</span>
      <h4 title={row.title}>{row.title}</h4>
      <span className="discovery-source">{member.count} 次调用{role&&roles[role]?' · '+roles[role]:''}</span>
    </header>
    {[...segments].map(([caption,events])=><div className="signal-row" key={caption}>
      {events.map((e,index)=><Source key={index} row={row} event={e}/>)}<small>{caption}</small>
    </div>)}
    {row.eligible&&row.summary?<p className="discovery-diagnosis">{row.conclusion_source}
      {row.step!=null?' #'+row.step:''} · {row.summary}</p>:
      <p className="discovery-goal">{row.analysis||row.goal||'暂无业务分析'}</p>}
    {row.outcome==='unknown'?<button className="text-button" onClick={()=>showSource(libraryResultPath(row.id,new URLSearchParams()))}>核对业务结果</button>:null}
  </article>
}

function Evidence({stats,version,roles}:{stats:EventStats;version:VersionView;roles?:Record<string,string>}){
  const rows=new Map(version.rows.map(r=>[r.id,r]))
  return <>{stats.members.map((m,index)=>{
    const row=rows.get(m.id)
    return row?<Member number={index+1} key={row.id} row={row} member={m} role={roles?.[row.id]}/>:null
  })}</>
}

function Figures({stats:s}:{stats:EventStats}){
  return <>
    <td>{hits(s)}</td><td>{s.calls}</td>
    <td>{s.count?share(s.recovered,s.count)+'（'+rate(Math.round(1000*s.recovered/s.count)/10)+'）':'—'}</td>
    <td>{share(s.failed,s.exposed_failed)}</td><td>{share(s.succeeded,s.exposed_succeeded)}</td><td>{s.unknown}</td>
  </>
}

export function SignalDetail({item,report,tracking=false}:{item:ExecutionSignal;report:TrackingReport;tracking?:boolean}){
  const {action,busy}=useWorkspace()
  const {current:s,baseline:b,review}=item
  const {current,baseline,agent}=report
  const affected=new Set(s.members.map(m=>m.id))
  const missing=current.rows.filter(r=>affected.has(r.id)&&r.outcome==='failed'&&!r.job_id&&!r.linear_error&&!isAnalyzing(r.diagnosis))
  const watch=()=>action(()=>put('/quality/follow',{agent,signal:item.key,label:item.label,follow:!item.followed}),
    item.followed?'已取消关注':'已关注，可在质量看板中查看其他版本的复现情况')
  const link=releaseLink('quality',agent,current.agent_version)+'&signal='+encodeURIComponent(item.key)
  const issue=review?.issue_key&&report.issues.find(i=>i.key===review.issue_key&&!i.needs_refresh&&i.count>1)
  const prior=new Set(b?.members.map(m=>m.id))
  const matched=report.comparison?.pairs.filter(p=>prior.has(p.baseline))??[]
  const rows=new Map(current.rows.map(r=>[r.id,r]))
  const old=new Map(baseline?.rows.map(r=>[r.id,r]))
  const resolved=matched.filter(p=>old.get(p.baseline)?.outcome==='failed'&&rows.get(p.current)?.outcome==='succeeded')
  return <section className="ws-surface discovery-detail signal-detail" aria-label="重复现象详情">
    <header>
      <div className="signal-heading">
        <h2>{title(item)}</h2>
        <button className="secondary small" disabled={busy} aria-pressed={item.followed} onClick={()=>void watch()}>
          <Star size={15} fill={item.followed?'currentColor':'none'}/>{item.followed?'取消关注':'关注现象'}</button>
        {!tracking?<a className="secondary small" href={link}>跟踪复现</a>:null}
      </div>
      <p>{s.count?'命中 '+s.count+' 条执行。'+(s.failure_rate==null?'业务结果均未判定。':
        '已判定的 '+(s.failed+s.succeeded)+' 条中业务失败占 '+rate(s.failure_rate)+'。'):
        s.exposed?'本版同类调用中未观察到该现象。':'本版没有同类调用，无法判断是否复现。'}
        {issue?<a href={releaseLink('issues',agent,current.agent_version,issue.key)}>查看共同原因与改进建议</a>:
          '事件与业务结果可能同时出现，仍需核对原因。'}</p>
      <table className="signal-stats"><thead><tr><th>版本</th><th>命中 / 有同类调用</th><th>命中调用</th>
        <th>同参再调有返回</th><th>失败中命中</th><th>成功中命中</th><th>未判定命中</th></tr></thead>
        <tbody><tr><th title={current.name}>{current.name}</th><Figures stats={s}/></tr>
          {baseline&&b?<tr><th title={baseline.name}>{baseline.name}</th><Figures stats={b}/></tr>:null}</tbody></table>
      {baseline?<p>{matched.length?'基准命中的执行中，'+matched.length+' 条能与本版同例配对，'+matched.filter(p=>affected.has(p.current)).length+
        ' 条再次命中，'+resolved.length+' 条业务由失败转成功。':'没有可比的命中用例，仅展示各版本记录。'}</p>:null}
      {review?<p><strong>交叉核验</strong>　{review.reason}</p>:null}
      <p><strong>核对方法</strong>　{item.check}{s.succeeded?' 可先看命中后仍成功的执行。':''}</p>
    </header>
    <div className="discovery-evidence-title"><h3>执行证据</h3><span>点击步骤查看原始调用</span>
      {missing.length>0&&missing.length<=libraryLimit?<button className="text-button" onClick={()=>openLibraryTask(new URLSearchParams(),missing,location.hash.slice(1))}>
        补充失败诊断（{missing.length}）</button>:null}
    </div>
    <div className="discovery-evidence">
      <Evidence stats={s} version={current} roles={review?.roles}/>
      {baseline&&b?.count?<details className="signal-base" open={!s.count}><summary>查看基准版本的 {b.count} 条执行</summary>
        <Evidence stats={b} version={baseline}/></details>:null}
    </div>
  </section>
}
