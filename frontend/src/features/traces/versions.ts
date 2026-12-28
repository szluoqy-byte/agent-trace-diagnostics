import type {AgentOption} from '../../workspace'

export const unversioned='未标注'
export function agentName(options:Pick<AgentOption,'key'|'name'>[],key:string){
  const name=options.find(a=>a.key===key)?.name
  if(!name)return '未识别 Agent'
  return options.some(a=>a.name===name&&a.key!==key)?name+' · '+key.slice(0,6):name
}

export function fullLink(agent?:string,version?:string|null){
  const params=new URLSearchParams()
  if(agent&&agent!=='unknown'){
    params.set('agent',agent)
    if(version!=null)params.set('agent_version',version)
  }
  return '#/tasks/full/new'+(params.size?'?'+params:'')
}

export function releaseLink(page:'library'|'issues'|'quality',agent:string,version:string,issue?:string){
  const params=new URLSearchParams({agent,agent_version:version})
  if(page==='library')params.set('period','all')
  if(issue)params.set('issue',issue)
  return '#/'+page+'?'+params
}

export function uniqueVersions(agents:AgentOption[],key?:string){
  return [...new Set(agents.filter(a=>!key||a.key===key).flatMap(a=>a.versions.map(v=>v.name)))]
}

export type VersionTarget={id:string;agent?:string;agent_name?:string|null;agent_version?:string;title:string}
export type Versions=Record<string,string>
export function releaseValues(rows:VersionTarget[],values:Versions){
  return Object.fromEntries(rows.map(row=>[row.id,(values[row.id]??row.agent_version??'').trim()]))
}
