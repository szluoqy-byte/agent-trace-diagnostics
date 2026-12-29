import type {ReactNode} from 'react'
import {Layers3,type LucideIcon} from 'lucide-react'

export default function IssueEmpty({icon:Icon=Layers3,title,description,children}:{
  icon?:LucideIcon;title:string;description?:string;children:ReactNode
}){
  return <div className="discovery-finding">
    <div className="discovery-symbol"><Icon size={32} strokeWidth={1.6} aria-hidden="true"/></div>
    <h2>{title}</h2>
    {description?<p>{description}</p>:null}
    {children}
  </div>
}
