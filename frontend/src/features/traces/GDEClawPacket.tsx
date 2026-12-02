import {useState} from 'react'
import {useResource} from '../../workspace'

interface EventPacket {
  body:string
  next_offset:number|null
}

function PacketBody({traceId,step}: {traceId:string;step:number}) {
  const [version,setVersion] = useState(0)
  const [offset,setOffset] = useState(0)
  const path = `/traces/${traceId}/gdeclaw/events/${step}`
  const {data,error,loading} = useResource<EventPacket>(path + '?offset=' + offset,version)
  if (loading) return <p role="status">正在读取完整报文…</p>
  if (error) return <p role="alert">{error} <button type="button" className="text-button"
    onClick={()=>setVersion(value=>value+1)}>重试</button></p>
  if (!data) return null
  return <>
    <pre aria-label={`完整报文 #${step}`}>{data.body}</pre>
    {offset > 0 ? <button type="button" className="text-button" onClick={()=>setOffset(Math.max(0,offset-64000))}>上一段</button> : null}
    {data.next_offset != null ? <button type="button" className="text-button"
      onClick={()=>setOffset(data.next_offset ?? offset)}>下一段</button> : null}
    <a className="text-button" href={'/api' + path + '?download=true'} download>下载报文</a>
  </>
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
      <PacketBody key={step} traceId={traceId} step={step}/>
    </> : null}
  </details>
}
