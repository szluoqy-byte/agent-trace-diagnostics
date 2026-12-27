import {useEffect,useState} from 'react'
import {api} from '../../api'
import type {TrackingReport} from './quality'

export function useReport(body:string,version:number):{report?:TrackingReport;error?:string}{
  const [resource,setResource]=useState<{body:string;report?:TrackingReport;error?:string}>()
  useEffect(()=>{
    const controller=new AbortController()
    api<TrackingReport>('/quality/report',{method:'POST',headers:{'Content-Type':'application/json'},body,
      signal:controller.signal})
      .then(report=>{if(!controller.signal.aborted)setResource({body,report})})
      .catch(error=>{if(!controller.signal.aborted)setResource({body,error:error.message})})
    return ()=>controller.abort()
  },[body,version])
  return resource?.body===body?resource:{}
}
