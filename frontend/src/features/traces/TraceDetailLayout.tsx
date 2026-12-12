import {useId,useState} from 'react'
import type {ReactNode} from 'react'
import Tabs from '../../components/Tabs'

const views = [
  {id:'overview',label:'概览'},
  {id:'execution',label:'执行记录'},
  {id:'analysis',label:'分析详情'},
] as const
export type DetailView = (typeof views)[number]['id']

export default function TraceDetailLayout({header,overview,execution,analysis,active,onChange}: {
  header:ReactNode; overview:ReactNode; execution:ReactNode; analysis:ReactNode
  active:DetailView; onChange:(view:DetailView)=>void
}) {
  const id=useId()
  const [visited,setVisited]=useState<DetailView[]>([active])
  if (!visited.includes(active)) setVisited([...visited,active])
  const content = {overview,execution,analysis}

  return <div className="trace-detail-screen">
    <header className="trace-detail-header">{header}</header>
    <Tabs id={id} label="轨迹详情视图" className="ws-tabs trace-detail-switcher"
      items={[...views]} active={active} onChange={next=>onChange(next as DetailView)}/>
    <div className="trace-detail-panes">
      {views.map(({id:view})=><div key={view} className="trace-detail-pane" id={`${id}-panel-${view}`} role="tabpanel"
        aria-labelledby={`${id}-tab-${view}`} hidden={active!==view}>
        {visited.includes(view) ? content[view] : null}
      </div>)}
    </div>
  </div>
}
