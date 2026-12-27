import {useEffect, useRef, useState, type ReactNode} from 'react'
import {api} from '../api'

export function PageSelection({pageIds,selectedIds,disabled,onPage}:{
  pageIds:string[];selectedIds:ReadonlySet<string>;disabled?:boolean;onPage:(checked:boolean)=>void
}){
  const count=pageIds.filter(id=>selectedIds.has(id)).length
  return <input type="checkbox" aria-label="全选本页" title="全选本页"
    checked={pageIds.length>0&&count===pageIds.length} disabled={disabled||!pageIds.length}
    ref={element=>{if(element)element.indeterminate=count>0&&count<pageIds.length}}
    onChange={event=>onPage(event.target.checked)}/>
}

export default function TableSelection({selectedIds,total,onAll,disabled,loading,children,unit='条',pageSize}:{
  selectedIds:ReadonlySet<string>;total:number;onAll:(checked:boolean)=>void;disabled?:boolean
  loading?:boolean;children?:ReactNode;unit?:string;pageSize:number
}){
  const count=selectedIds.size
  if(!count)return null
  return <div className="ws-selection" role="group" aria-label="已选操作" aria-busy={loading||undefined}>
    <strong aria-live="polite">已选 {count} {unit}</strong>
    {total>pageSize?<label title="选择当前筛选结果的所有记录">
      <input type="checkbox" aria-label="跨页全选" checked={count===total} disabled={disabled}
        ref={element=>{if(element)element.indeterminate=count<total}}
        onChange={event=>onAll(event.target.checked)}/>
      {loading?'正在选择…':'跨页全选（'+total+'）'}
    </label>:null}
    <button type="button" className="text-button" disabled={disabled} onClick={()=>onAll(false)}>取消选择</button>
    {children}
  </div>
}

export function useSelectionRequest(path: string) {
  const pending = useRef<AbortController | null>(null)
  const [loading, setLoading] = useState(false)
  const [failure, setFailure] = useState<{path:string; message:string} | null>(null)
  useEffect(() => () => pending.current?.abort(), [path])

  async function load<T>(onLoaded: (items: T[]) => void) {
    if (pending.current && !pending.current.signal.aborted) return
    const controller = new AbortController()
    pending.current = controller
    setLoading(true)
    setFailure(null)
    try {
      const {items} = await api<{items:T[]}>(path, {signal:controller.signal})
      if (!controller.signal.aborted) onLoaded(items)
    } catch (error) {
      if (!controller.signal.aborted) setFailure({path,message:(error as Error).message})
    } finally {
      if (pending.current === controller) {
        pending.current = null
        setLoading(false)
      }
    }
  }

  return {load, loading, error:failure?.path === path ? failure.message : ''}
}
