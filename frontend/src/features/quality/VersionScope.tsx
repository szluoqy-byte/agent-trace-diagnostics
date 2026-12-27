import type {ReactNode} from 'react'
import {useWorkspace} from '../../workspace'
import {agentName,releaseLink,unversioned} from '../traces/versions'
import type {TrackingReport} from './quality'
import {useReport} from './useReport'
import './quality.css'

export function useVersionReport(params:URLSearchParams,ids?:string[]){
  const {version}=useWorkspace()
  const source=ids?params.get('source')||undefined:undefined
  const body=JSON.stringify({
    source,agent:params.get('agent')||undefined,
    agent_version:params.get('agent_version')??undefined,
    baseline:ids?params.get('baseline')||undefined:undefined,
    trace_ids:source==='selection'?ids:undefined,
  })
  return useReport(body,version)
}

export function VersionScope({report,compare=false,children}:{
  report:TrackingReport;compare?:boolean;children?:ReactNode
}){
  const {go}=useWorkspace()
  const {agents,current,baseline,agent}=report
  const selected=agents.find(a=>a.key===agent)
  const options=selected?.versions??[]
  const choices=options.filter(v=>v.name&&v.name!==current.agent_version)
  const ready=!!current.agent_version&&agent!=='unknown'&&!!choices.length
  const page=compare?'quality':'issues'
  const label=(v:{name:string;count:number})=>(v.name||unversioned)+' · '+v.count+' 条'
  function navigate(key:string,name:string,base?:string){
    const next=new URLSearchParams({agent:key,agent_version:name})
    if(base&&name&&base!==name&&key!=='unknown'){
      next.set('baseline',base)
      const search=new URLSearchParams(location.hash.split('?')[1])
      const focused=search.get('issue')||search.get('focus')
      if(focused&&agent===key)next.set('focus',focused)
    }
    go('/'+page+'?'+next)
  }
  if(!selected)return null
  return <section className="ws-surface release-scope" aria-label={compare?'跟踪范围':'问题范围'}>
    <label>Agent<select aria-label="Agent" value={agent} title={selected.name}
      onChange={e=>{const item=agents.find(a=>a.key===e.target.value)!;navigate(item.key,item.versions[0].name)}}>
      {agents.map(a=><option value={a.key} key={a.key}>{agentName(agents,a.key)} · {a.count} 条</option>)}
    </select></label>
    <label>Agent 版本<select aria-label="Agent 版本" value={current.agent_version} title={current.name}
      onChange={e=>navigate(agent,e.target.value,baseline?.agent_version===e.target.value?current.agent_version:baseline?.agent_version)}>
      {options.map(v=><option key={v.name} value={v.name}>{label(v)}</option>)}
    </select></label>
    {compare?<label>对比版本<select aria-label="对比版本" value={baseline?.agent_version||''} disabled={!ready}
      onChange={e=>navigate(agent,current.agent_version,e.target.value)}>
      <option value="">{ready?'不对比':agent==='unknown'?'需要可识别的 Agent':!current.agent_version?'请先标注版本':'暂无其他版本'}</option>
      {choices.map(v=><option key={v.name} value={v.name}>{label(v)}</option>)}
    </select></label>:null}
    {children}
    <a href={releaseLink('library',agent,current.agent_version)}>{current.agent_version?'管理版本轨迹':'去标注版本'}</a>
  </section>
}
