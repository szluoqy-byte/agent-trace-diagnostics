import {useId, useLayoutEffect, useRef, useState, type ReactNode} from 'react'
import {ChevronDown, Ellipsis} from 'lucide-react'

const actionable='a[href],button:not(:disabled)'

// Use ordinary links and buttons so opening a link in another tab and tabbing through actions still work.
export default function ActionMenu({label,caption,primary,disabled,children}:{
  label:string;caption?:ReactNode;primary?:boolean;disabled?:boolean;children:ReactNode
}){
  const [open,setOpen]=useState(false)
  const trigger=useRef<HTMLButtonElement>(null)
  const panel=useRef<HTMLDivElement>(null)
  const id=useId()

  function close(){
    setOpen(false)
    trigger.current?.focus({preventScroll:true})
  }

  useLayoutEffect(()=>{
    if(!open)return
    const button=trigger.current!,list=panel.current!
    const anchor=button.getBoundingClientRect()
    const {width,height}=list.getBoundingClientRect()
    const above=anchor.bottom+height+12>window.innerHeight && anchor.top>window.innerHeight-anchor.bottom
    list.style.left=Math.max(8,Math.min(anchor.right-width,window.innerWidth-width-8))+'px'
    list.style.top=Math.max(8,above?anchor.top-height-6:anchor.bottom+6)+'px'
    list.querySelector<HTMLElement>(actionable)?.focus({preventScroll:true})

    function dismiss(event:Event){
      const target=event.target as Node
      if(!panel.current?.contains(target)&&!trigger.current?.contains(target))setOpen(false)
    }
    function closeOnScroll(){
      // A pending scroll event can arrive after the user has already opened the menu.
      const current=button.getBoundingClientRect()
      if(current.top!==anchor.top||current.left!==anchor.left)setOpen(false)
    }
    function closeOnResize(){setOpen(false)}
    document.addEventListener('pointerdown',dismiss)
    document.addEventListener('focusin',dismiss)
    document.addEventListener('scroll',closeOnScroll,true)
    window.addEventListener('resize',closeOnResize)
    return ()=>{
      document.removeEventListener('pointerdown',dismiss)
      document.removeEventListener('focusin',dismiss)
      document.removeEventListener('scroll',closeOnScroll,true)
      window.removeEventListener('resize',closeOnResize)
    }
  },[open])

  return <div className="ws-action-menu" onKeyDown={event=>{
    if(disabled||!event.currentTarget.contains(event.target as Node))return
    if(!open){
      if(event.key==='ArrowDown'){event.preventDefault();setOpen(true)}
      return
    }
    if(event.key==='Escape'){event.preventDefault();event.stopPropagation();close();return}
    if(event.key!=='ArrowUp'&&event.key!=='ArrowDown')return
    event.preventDefault()
    const items=Array.from(panel.current!.querySelectorAll<HTMLElement>(actionable))
    if(!items.length)return
    const index=items.indexOf(document.activeElement as HTMLElement)
    items[(index+(event.key==='ArrowDown'?1:-1)+items.length)%items.length].focus()
  }}>
    <button ref={trigger} type="button" disabled={disabled} className={caption?(primary?'primary':'secondary'):'icon-button'}
      aria-label={label} title={caption?undefined:label} aria-expanded={open} aria-controls={id}
      onClick={()=>setOpen(!open)}>
      {caption?<>{caption}<ChevronDown size={15} aria-hidden="true"/></>:<Ellipsis size={19} aria-hidden="true"/>}
    </button>
    {/* Keep owners of confirmation dialogs mounted when their trigger is hidden. */}
    <div id={id} hidden={!open} role="group" aria-label={label} ref={panel} className="ws-action-options"
      onClick={event=>{
        if(event.currentTarget.contains(event.target as Node)&&(event.target as Element).closest(actionable))close()
      }}>{children}</div>
  </div>
}
