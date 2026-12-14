import {useMemo, useState} from 'react'
import {ChevronDown, ChevronRight, Copy} from 'lucide-react'
import {useResource} from '../../workspace'

type Message = {role:string; name?:string; content?:unknown; tool_call_id?:string; tool_calls?:unknown[]; function_call?:unknown}
type Replay = {selected_span:string; parameters:{messages:Message[]}; capture?:{mode:string}}
const pageSize = 20
const roles:Record<string,string> = {system:'System',developer:'Developer',user:'User',assistant:'Assistant',tool:'Tool',function:'Function'}

function messageText({content,tool_calls,function_call,tool_call_id}:Message) {
  const text = typeof content === 'string' ? content : content == null ? '' : JSON.stringify(content,null,2)
  const tools = tool_calls || function_call ? JSON.stringify({tool_calls,function_call},null,2) : ''
  return [tool_call_id && 'tool_call_id: '+tool_call_id,text,tools].filter(Boolean).join('\n\n')
}

function MessageList({replay}:{replay:Replay}) {
  const [search,setSearch] = useState('')
  const [page,setPage] = useState(0)
  const [expanded,setExpanded] = useState<Set<number>>(new Set())
  const [copy,setCopy] = useState<{index:number; ok:boolean}|null>(null)
  const messages = replay.parameters.messages
  const rows = useMemo(()=>messages.map((message,index)=>({
    index,role:roles[message.role] ?? message.role,name:message.name,text:messageText(message),
  })),[messages])
  const query = search.trim().toLowerCase()
  const matches = useMemo(()=>query ? rows.filter(row=>
    [row.role,row.name,row.text].some(value=>value?.toLowerCase().includes(query))) : rows,[query,rows])
  const end = matches.length-page*pageSize
  const visible = matches.slice(Math.max(0,end-pageSize),end)
  const allOpen = visible.every(row=>expanded.has(row.index))
  function toggle(indices:number[], open:boolean) {
    const next = new Set(expanded)
    indices.forEach(index=>open ? next.add(index) : next.delete(index))
    setExpanded(next)
  }
  async function copyText(index:number,text:string) {
    try {await navigator.clipboard.writeText(text);setCopy({index,ok:true})}
    catch {setCopy({index,ok:false})}
  }
  return <>
    <div className="request-context-tools">
      <input type="search" placeholder="搜索角色、正文或工具 ID" aria-label="搜索请求消息" value={search}
        onChange={event=>{setSearch(event.target.value);setPage(0)}}/>
      <span>{query ? '匹配 ' : '共 '}{matches.length} 条</span>
      {visible.length ? <button type="button" className="text-button" onClick={()=>toggle(visible.map(row=>row.index),!allOpen)}>
        {allOpen ? '收起' : '展开'}{matches.length>pageSize ? '本页' : '全部'}</button> : null}
    </div>
    {replay.capture?.mode==='reconstructed' ? <p className="muted">根据本次调用采集的消息快照还原。</p> : null}
    {replay.capture?.mode==='partial' ? <p className="muted">采集不完整，仅显示可还原的内容。</p> : null}
    {matches.length>pageSize ? <div className="request-context-tools">
      <button type="button" className="text-button" disabled={end<=pageSize} onClick={()=>setPage(page+1)}>更早消息</button>
      <span>{end-visible.length+1}–{end} / {matches.length}</span>
      <button type="button" className="text-button" disabled={!page} onClick={()=>setPage(page-1)}>较新消息</button>
    </div> : null}
    {visible.map(({index,role,name,text})=>{
      const open = expanded.has(index)
      return <div className="request-message" key={index}>
        <div className="request-message-heading">
        <button type="button" className="request-message-toggle" aria-expanded={open} onClick={()=>toggle([index],!open)}>
          {open ? <ChevronDown size={15}/> : <ChevronRight size={15}/>}
          <small>{index+1}</small><strong>{role}</strong>
          <span>{name ? name+' · ' : ''}{open && text ? '' : text.slice(0,180) || '无正文'}</span>
        </button>
        {open && text ? <>
          <button type="button" className="text-button" onClick={()=>void copyText(index,text)}><Copy size={13}/> 复制正文</button>
          {copy?.index===index ? <span role="status">{copy.ok ? '已复制' : '复制失败，请手动选择正文'}</span> : null}
        </> : null}
        </div>
        {open && text ? <pre>{text}</pre> : null}
      </div>
    })}
  </>
}

function ContextBody({traceId,spanId}:{traceId:string;spanId:string}) {
  const [version,setVersion] = useState(0)
  const path = '/playground/traces/'+encodeURIComponent(traceId)+'?'+new URLSearchParams({span_id:spanId})
  const {data,error,loading} = useResource<Replay>(path,version)
  if (loading) return <p role="status">正在读取本次请求…</p>
  if (error) return <p role="alert">{error} 可查看下方原始记录。 <button className="text-button" type="button" onClick={()=>setVersion(version+1)}>重试</button></p>
  if (!data || data.selected_span!==spanId || !data.parameters.messages.length)
    return <p className="muted">未能还原本次调用的消息，请在下方查看原始报文。</p>
  return <MessageList replay={data}/>
}

export default function RequestContext({traceId,spanId,count,action,available=true}:{
  traceId:string;spanId:string;count?:string;action?:React.ReactNode;available?:boolean
}) {
  const [open,setOpen] = useState(false)
  return <section className="request-context">
    <div className="trace-preview-heading">
      <button type="button" className="request-context-toggle" aria-expanded={open} onClick={()=>setOpen(!open)}>
        {open ? <ChevronDown size={16}/> : <ChevronRight size={16}/>}
        <strong>请求上下文</strong>{count ? <span>{count}</span> : null}
        <span>{open ? '收起消息' : '查看消息'}</span>
      </button>
      {action}
    </div>
    {open && !available ? <p className="muted">未采集可还原的请求消息，请查看下方原始记录。</p> : null}
    {open && available ? <ContextBody key={spanId} traceId={traceId} spanId={spanId}/> : null}
  </section>
}
