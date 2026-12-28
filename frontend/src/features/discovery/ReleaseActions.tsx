import {useEffect,useState} from 'react'
import {CheckCircle2} from 'lucide-react'
import {dateLabel} from '../../api'
import ActionMenu from '../../components/ActionMenu'
import {Dialog} from '../../components/Dialog'
import {useWorkspace,type AnalysisTask} from '../../workspace'
import {releaseLink} from '../traces/versions'
import type {TrackingReport} from '../quality/quality'
import {discoveryLink} from './navigation'
import {changes,createLink,planLabel,type ReleasePreview} from './release'

function Regroup({report,close}:{report:TrackingReport;close:()=>void}){
  const {agent,current}=report
  const [keys,setKeys]=useState<string[]>([])
  const [search,setSearch]=useState('')
  const choices=report.issues.filter(i=>i.count).map(({key,label,count})=>({key,label,count}))
  const unresolved=current.rows.filter(r=>r.discovery_id&&(r.raw_observations??0)+Number(r.eligible)>r.issues.length)
  if(unresolved.length)choices.push({key:'unassigned',label:'未确定归属的证据',count:unresolved.length})
  const count=current.rows.filter(r=>r.issues.some(i=>keys.includes(i.key))||keys.includes('unassigned')&&unresolved.includes(r)).length
  return <Dialog title="局部重新归组" onClose={close} className="discovery-regroup">
    <div className="modal-body">
      <p>选择要重新判断的问题。系统会检查其全部成员能否拆分或合并，并保留其他成员的归属。</p>
      <input type="search" placeholder="搜索问题和单例" aria-label="搜索问题和单例" value={search} onChange={e=>setSearch(e.target.value)}/>
      <div className="discovery-options">
        {choices.filter(i=>i.label.toLowerCase().includes(search.trim().toLowerCase())).map(i=>
          <label key={i.key}><input type="checkbox" checked={keys.includes(i.key)}
            onChange={e=>setKeys(e.target.checked?[...keys,i.key]:keys.filter(k=>k!==i.key))}/>
            {i.label}<small>{i.key==='unassigned'?'未归组':i.count===1?'单例':'共性问题'} · {i.count} 条</small></label>)}
      </div>
    </div>
    <footer><span>已选 {keys.length} 组，共 {count} 条轨迹</span>
      <button className="secondary" onClick={close}>取消</button>
      {keys.length?<a className="primary" href={createLink({agent,agent_version:current.agent_version},'regroup',keys)}>核对分析范围</a>:
        <button className="primary" disabled>核对分析范围</button>}</footer>
  </Dialog>
}

type DiscoveryProps={report:TrackingReport;preview?:ReleasePreview}

export function DiscoveryAction({report,preview,inline=false}:DiscoveryProps&{inline?:boolean}){
  const {plan,activity}=preview??{}
  const className=inline?undefined:'primary'
  if(activity?.active_id)return <a className={className} href={discoveryLink(activity.active_id)}>正在挖掘，查看进度</a>
  if(activity?.retry_id)return <a className={className} href={discoveryLink(activity.retry_id)}>查看失败并重试</a>
  if(plan?.affected){
    const href=createLink({agent:report.agent,agent_version:report.current.agent_version})
    return <>
      {!inline&&plan.base_id?<span className="release-origin">{changes(plan)}</span>:null}
      <a className={className} href={href}>{planLabel(plan)}{inline?'':'（'+plan.affected+'）'}</a>
    </>
  }
  if(plan?.base_id)return inline?<a href={discoveryLink(plan.base_id)}>查看挖掘记录</a>:
    <span className="discovery-current"><CheckCircle2 size={16}/>已是最新</span>
  return null
}

export default function ReleaseActions({report,tasks,preview,error}:DiscoveryProps&{tasks:AnalysisTask[];error?:string}){
  const {go,refresh}=useWorkspace()
  const [choosing,setChoosing]=useState(false)
  const {agent,current}=report
  const release={agent,agent_version:current.agent_version}
  const plan=preview?.plan,activity=preview?.activity
  const history=tasks.filter(t=>t.agent_versions?.some(a=>a.key===agent&&a.agent_version===current.agent_version))
  useEffect(()=>{
    if(!activity?.active_id)return
    const timer=setTimeout(refresh,3500)
    return ()=>clearTimeout(timer)
  },[activity,refresh])
  return <div className="ws-actions">
    {history.length?<select aria-label="挖掘记录" value="" className="version-history" onChange={e=>go('/issues/'+e.target.value)}>
      <option disabled value="">挖掘记录（{history.length}）</option>
      {history.map(t=><option key={t.id} value={t.id}>{t.publication==='current'?'生效中 · ':t.publication==='candidate'?'候选 · ':''}
        {dateLabel(t.created_at)} · {t.name}</option>)}
    </select>:null}
    {current.stats.total?<a href={releaseLink('quality',agent,current.agent_version)} className="secondary">质量看板</a>:null}
    {error?<span role="alert" className="error-inline">{error}</span>:null}
    {activity?.candidate_id?<a className="secondary" href={discoveryLink(activity.candidate_id)}>查看候选清单</a>:null}
    <DiscoveryAction report={report} preview={preview}/>
    {plan?.base_id&&!activity?.active_id&&preview?.included?<ActionMenu label="更多挖掘操作" caption="更多">
      {!plan.affected&&current.rows.some(r=>r.discovery_id&&(r.eligible||r.raw_observations!==0))?<button onClick={()=>setChoosing(true)}>局部重新归组</button>:null}
      <a href={createLink(release,'rebuild')}>全量重建</a>
      <a href={discoveryLink(plan.base_id)}>查看生效记录</a>
    </ActionMenu>:null}
    {choosing?<Regroup report={report} close={()=>setChoosing(false)}/>:null}
  </div>
}
