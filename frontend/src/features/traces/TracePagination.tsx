import {ChevronsLeft, ChevronsRight} from 'lucide-react'

export const PAGE_SIZE = 50
export default function TracePagination({page,count,onChange}:{
  page:number; count:number; onChange:(page:number)=>void
}) {
  const pages = Math.ceil(count/PAGE_SIZE)
  if (pages<2) return null
  return <nav className="trace-record-pagination" aria-label="记录分页">
    <button type="button" className="text-button" aria-label="首页" title="首页" disabled={!page} onClick={()=>onChange(0)}><ChevronsLeft size={17}/></button>
    <button type="button" className="secondary small" disabled={!page} onClick={()=>onChange(page-1)}>上一页</button>
    <span aria-live="polite">{page+1} / {pages}</span>
    <button type="button" className="secondary small" disabled={page>=pages-1} onClick={()=>onChange(page+1)}>下一页</button>
    <button type="button" className="text-button" aria-label="末页" title="末页" disabled={page>=pages-1} onClick={()=>onChange(pages-1)}><ChevronsRight size={17}/></button>
  </nav>
}
