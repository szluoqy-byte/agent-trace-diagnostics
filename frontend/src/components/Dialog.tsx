import {useEffect, useRef} from 'react'
import type {ReactNode} from 'react'
import {X} from 'lucide-react'

export function Dialog({title, onClose, children, busy=false, className=''}: {
  title:string; onClose:()=>void; children:ReactNode; busy?:boolean; className?:string
}) {
  const ref = useRef<HTMLDialogElement>(null)
  useEffect(() => {
    const dialog = ref.current!
    const previous = document.activeElement as HTMLElement | null
    const overflow = document.body.style.overflow
    if(typeof dialog.showModal==='function')dialog.showModal()
    else dialog.setAttribute('open','')
    document.body.style.overflow = 'hidden'
    return () => {
      if(typeof dialog.close==='function')dialog.close()
      else dialog.removeAttribute('open')
      document.body.style.overflow = overflow
      previous?.focus({preventScroll:true})
    }
  }, [])
  return <dialog ref={ref} aria-label={title} className={`modal ws-dialog ${className}`}
    onCancel={event=>{event.preventDefault();if(!busy)onClose()}}>
    <header><h2>{title}</h2><button className="icon-button" aria-label="关闭" disabled={busy} onClick={onClose}><X size={19}/></button></header>
    {children}
  </dialog>
}
