import {Search} from 'lucide-react'
import {pageSize} from '../discovery/issueList'

export function SearchField({label,value,onChange}:{label:string;value:string;onChange:(next:string)=>void}){
  return <label className="quality-search">
    <Search size={16} aria-hidden="true"/>
    <input type="search" aria-label={label} placeholder={label} value={value} onChange={e=>onChange(e.target.value)}/>
  </label>
}

export function paginate<T>(items:T[],requested:number){
  const pages=Math.ceil(items.length/pageSize)
  const page=Math.max(1,Math.min(pages,Math.floor(requested)||1))
  const offset=(page-1)*pageSize
  return {items:items.slice(offset,offset+pageSize),offset,page,pages}
}

export function Pager({label,page,pages,onChange}:{
  label:string;page:number;pages:number;onChange:(next:number)=>void
}){
  if(pages<2)return null
  return <nav className="quality-pager" aria-label={label}>
    <button type="button" className="secondary small" disabled={page===1} onClick={()=>onChange(page-1)}>上一页</button>
    <span aria-live="polite">{page} / {pages}</span>
    <button type="button" className="secondary small" disabled={page===pages} onClick={()=>onChange(page+1)}>下一页</button>
  </nav>
}
