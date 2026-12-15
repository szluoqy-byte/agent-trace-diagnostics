import {useEffect, useId, useRef, useState, type ReactNode} from 'react'
import {Ellipsis} from 'lucide-react'

export default function MoreActions({label,children}:{label:string;children:ReactNode}){
  const [open,setOpen]=useState(false)
  const region=useRef<HTMLDivElement>(null)
  const trigger=useRef<HTMLButtonElement>(null)
  const id=useId()
  useEffect(()=>{
    if(!open)return
    function outside(event:Event){
      if(!region.current?.contains(event.target as Node))setOpen(false)
    }
    document.addEventListener('pointerdown',outside)
    document.addEventListener('focusin',outside)
    return ()=>{
      document.removeEventListener('pointerdown',outside)
      document.removeEventListener('focusin',outside)
    }
  },[open])
  return <div ref={region} className="pg-more" onKeyDown={e=>{
    if(e.key==='Escape'){setOpen(false);trigger.current?.focus()}
  }}>
    <button className="icon-button" title={label} aria-label={label} aria-expanded={open}
      aria-controls={open?id:undefined} ref={trigger} onClick={()=>setOpen(!open)}><Ellipsis size={19}/></button>
    {open?<div id={id} className="pg-options" onClick={()=>{trigger.current?.focus();setOpen(false)}}>{children}</div>:null}
  </div>
}
