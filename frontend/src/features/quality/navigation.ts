// Selections never leave the local history entry as a URL or a list of business notes.
export function openQuality(ids:string[],baseline?:string,agent?:string,focus?:string) {
  const params=new URLSearchParams({source:'selection'})
  if(focus)params.set('focus',focus)
  if(baseline)params.set('baseline',baseline)
  if(agent&&agent!=='all')params.set('agent',agent)
  history.pushState({qualitySelection:[...new Set(ids)]},'', '#/quality?'+params)
  window.dispatchEvent(new Event('hashchange'))
}

export function trackTask(taskId:string){
  return '#/quality?'+new URLSearchParams({source:'task:'+taskId})
}

export function showSource(path:string){
  const back=location.hash.startsWith('#/issues')?{discoveryBack:location.hash}:
    location.hash.startsWith('#/tasks/improvements/')?{adviceBack:location.hash}:
    {qualityBack:location.hash,qualitySelection:history.state?.qualitySelection}
  history.pushState(back,'','#'+path)
  window.dispatchEvent(new Event('hashchange'))
}
