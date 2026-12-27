import type {AgentOption} from '../../workspace'
import {agentName,uniqueVersions,unversioned} from './versions'

export default function VersionFilters({agents,agent,version,onChange}:{
  agents:AgentOption[];agent:string;version:string|null;onChange:(agent:string,version:string|null)=>void
}){
  const releases=uniqueVersions(agents,agent)
  // The empty name is a real filter (unmarked). Only null means all versions.
  return <>
    <select aria-label="Agent" value={agent} onChange={e=>onChange(e.target.value,null)}>
      <option value="">全部 Agent</option>
      {agents.map(a=><option key={a.key} value={a.key}>{agentName(agents,a.key)}</option>)}
      {agent&&!agents.some(a=>a.key===agent)?<option value={agent}>无此 Agent</option>:null}
    </select>
    <select aria-label="Agent 版本" value={version===null?'':'v'+version}
      onChange={e=>onChange(agent,e.target.value?e.target.value.slice(1):null)}>
      <option value="">全部版本</option>
      {releases.map(v=><option key={v} value={'v'+v}>{v||unversioned}</option>)}
      {version!==null&&!releases.includes(version)?<option value={'v'+version}>{version||unversioned}</option>:null}
    </select>
  </>
}
