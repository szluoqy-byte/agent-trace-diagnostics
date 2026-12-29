import {useState,type MouseEvent} from 'react'
import type {Stage} from './types'

export const paths:Record<Stage,string>={
  inspection:'#/tasks/inspections/',diagnosis:'#/tasks/',discovery:'#/issues/',improvement:'#/tasks/improvements/',
}

// Keep drafts and pagination with this history entry. Switching tabs must not add back steps.
export function useReportView<T>(key:string,initial:T):[T,(value:T)=>void]{
  const [value,setValue]=useState<T>(()=>history.state?.fullView?.[key]??initial)
  return [value,next=>{
    setValue(next)
    const state=history.state
    history.replaceState({...state,fullView:{...state?.fullView,[key]:next}},'')
  }]
}

export function openChild(event:MouseEvent<HTMLAnchorElement>){
  if(event.ctrlKey||event.metaKey||event.shiftKey||event.altKey)return
  event.preventDefault()
  history.pushState({fullBack:location.hash},'',event.currentTarget.href)
  window.dispatchEvent(new Event('hashchange'))
}
