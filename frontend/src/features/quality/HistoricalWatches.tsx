import {Dialog} from '../../components/Dialog'
import {put} from '../../api'
import {useWorkspace} from '../../workspace'
import {libraryResultPath} from '../traces/libraryState'
import {showSource} from './navigation'
import type {EventStats,ExecutionSignal,TrackingReport,VersionView} from './quality'

function History({stats,version}:{stats:EventStats;version:VersionView}){
  const rows=new Map(version.rows.map(r=>[r.id,r]))
  return <section>
    <h3>{version.name}</h3>
    <p>{stats.exposed?'同类调用涉及 '+stats.exposed+' 条轨迹，命中 '+stats.count+' 条，累计 '+stats.calls+' 次。':'没有同类调用，无法判断是否复现。'}</p>
    {stats.members.map(m=><details key={m.id}>
      <summary>{rows.get(m.id)?.title} · {m.count} 次</summary>
      {m.events.map((event,i)=>{
        const query=new URLSearchParams({original:'1'})
        if(event.step!=null)query.set('step',String(event.step))
        if(event.span_id)query.set('span',event.span_id)
        return <p key={i}><button className="text-button" onClick={()=>showSource(libraryResultPath(m.id,query))}>
          {event.step!=null?'原始步骤 #'+event.step:'查看调用'}</button>
          {event.concurrent?' · 有并发调用':''}{event.recovered?' · 同参再调有返回':''}</p>
      })}
    </details>)}
  </section>
}

export default function HistoricalWatches({report,selected,items,select}:{
  report:TrackingReport;selected:ExecutionSignal;items:ExecutionSignal[];select:(key:string)=>void
}){
  const {action,busy}=useWorkspace()
  const close=()=>select('')
  async function remove(){
    const result=await action(()=>put('/quality/follow',{agent:report.agent,signal:selected.key,label:selected.label,follow:false}),'已取消历史关注')
    if(result)close()
  }
  return <Dialog title="历史关注" onClose={close} busy={busy} className="quality-history">
    <div className="modal-body">
      <p>这里保留以前关注的调用记录。后续请在问题详情中跟踪已归组的问题。</p>
      <select aria-label="选择历史关注" value={selected.key} onChange={e=>select(e.target.value)}>
        {items.map(s=><option key={s.key} value={s.key}>{s.op} · {s.label}</option>)}
      </select>
      <History stats={selected.current} version={report.current}/>
      {report.baseline&&selected.baseline?<History stats={selected.baseline} version={report.baseline}/>:null}
    </div>
    <footer><button className="secondary" disabled={busy} onClick={()=>void remove()}>取消历史关注</button>
      <button className="primary" onClick={close}>关闭</button></footer>
  </Dialog>
}
