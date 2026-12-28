import {useEffect,useState} from 'react'
import {api} from '../../api'
import type {TrackingReport} from './quality'

export function useReport(query:string,version:number):{report?:TrackingReport;error?:string}{
  const [resource,setResource]=useState<{body:string;resolved?:string;version?:number;report?:TrackingReport;error?:string}>()
  // Pinning the default Agent and version in the URL must not remount an active search field.
  const body=resource?.resolved===query&&resource.version===version?resource.body:query
  useEffect(()=>{
    const controller=new AbortController()
    api<TrackingReport>('/quality/report',{method:'POST',headers:{'Content-Type':'application/json'},body,
      signal:controller.signal})
      .then(report=>{
        if(controller.signal.aborted)return
        const resolved=JSON.stringify({...JSON.parse(body),agent:report.agent,agent_version:report.current.agent_version})
        setResource({body,resolved,version,report})
      })
      .catch(error=>{if(!controller.signal.aborted)setResource({body,error:error.message})})
    return ()=>controller.abort()
  },[body,version])
  return resource?.body===body||resource?.resolved===query?resource:{}
}
