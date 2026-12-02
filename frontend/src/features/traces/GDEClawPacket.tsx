import {useState} from 'react'
import {useResource} from '../../workspace'

interface EventPacket {
  event:Record<string,unknown>
}

function PacketBody({traceId,step}: {traceId:string;step:number}) {
  const [version,setVersion] = useState(0)
  const path = `/traces/${traceId}/gdeclaw/events/${step}`
  const {data,error,loading} = useResource<EventPacket>(path,version)
  if (loading) return <p role="status">正在读取完整报文…</p>
  if (error) return <p role="alert">{error} <button type="button" className="text-button"
    onClick={()=>setVersion(value=>value+1)}>重试</button></p>
  if (!data) return null
  return <pre aria-label={`完整报文 #${step}`}>{JSON.stringify(data.event,null,2)}</pre>
}

export default function GDEClawPacket({traceId,steps}: {traceId:string;steps:number[]}) {
  const [open,setOpen] = useState(false)
  const [selected,setSelected] = useState<number|null>(null)
  if (!steps.length) return null
  const step = selected != null && steps.includes(selected) ? selected : steps[0]
  return <details className="execution-archive-packet" onToggle={event=>setOpen(event.currentTarget.open)}>
    <summary>查看完整报文</summary>
    {open ? <>
      {steps.length > 1 ? <label>事件步骤 <select aria-label="事件步骤" value={step} onChange={event=>setSelected(Number(event.target.value))}>
        {steps.map(number=><option key={number} value={number}>#{number}</option>)}
      </select></label> : null}
      <PacketBody traceId={traceId} step={step}/>
    </> : null}
  </details>
}
