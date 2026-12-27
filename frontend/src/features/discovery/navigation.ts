export type AdviceRef={id:string;name:string;status:string;suggested?:boolean;stale?:boolean}

export function adviceTitle(task:AdviceRef){
  if(task.stale)return '建议需更新'
  if(task.status==='draft')return '查看建议草稿'
  return task.suggested===false?'查看改进建议任务':'查看改进建议'
}

export const discoveryLink=(task:string,issue?:string)=>'#/issues/'+encodeURIComponent(task)+
  (issue?'?'+new URLSearchParams({issue}):'')

export function adviceLink(discovery:string, issue?:string){
  const params=new URLSearchParams({discovery})
  if(issue)params.set('issue',issue)
  return '#/tasks/improvements/new?'+params
}

export function trackIssue(discovery:string, issue:string, agent?:string, version?:string){
  if(agent&&version!==undefined)return '#/quality?'+new URLSearchParams({agent,agent_version:version,issue})
  const query=new URLSearchParams({source:'task:'+discovery,issue})
  if(agent)query.set('agent',agent)
  return '#/quality?'+query
}
