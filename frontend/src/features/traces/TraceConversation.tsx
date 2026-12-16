import {useState} from 'react'
import {ArrowRight,ChevronLeft,ChevronRight} from 'lucide-react'
import type {Evidence} from '../../types'
import {useResource} from '../../workspace'

interface Excerpt {
  text:string
  truncated:boolean
  origin:'agent'|'model'|'input'
  status:'recorded'|'incomplete'|'missing'|'unavailable'|'unconfirmed'
  source:{span_id:string|null;step:number|null}|null
}
interface Turn {number:number; input:Excerpt|null; output:Excerpt|null}
interface Conversation {total:number;turns:Turn[];next_offset:number|null}

// Render only simple emphasis and well-formed pipe tables. Archive text never becomes active HTML.
function emphasis(text:string) {
  return text.split(/(\*\*[^*\n]+\*\*)/g).map((part,i)=>i%2 ? <strong key={i}>{part.slice(2,-2)}</strong> : part)
}

function ReplyText({text}:{text:string}) {
  return <>{text.split(/\n\s*\n/).map((chunk,index)=>{
    const rows = chunk.trim().split('\n')
    const cells = rows.map(line=>line.trim().slice(1,-1).split('|').map(value=>value.trim()))
    if (rows.length>2 && rows.every(line=>/^\s*\|.*\|\s*$/.test(line))
        && cells[1].every(value=>/^:?-{3,}:?$/.test(value)) && cells.every(row=>row.length===cells[0].length)) {
      return <div key={index} className="trace-reply-table"><table>
        <thead><tr>{cells[0].map((value,i)=><th key={i}>{emphasis(value)}</th>)}</tr></thead>
        <tbody>{cells.slice(2).map((row,i)=><tr key={i}>{row.map((cell,j)=><td key={j}>{emphasis(cell)}</td>)}</tr>)}</tbody>
      </table></div>
    }
    return <p key={index}>{emphasis(chunk)}</p>
  })}</>
}

function Body({label,item,onJump}:{
  label:string; item:Excerpt|null; onJump:(source:Evidence)=>void
}) {
  const [expanded,setExpanded] = useState(false)
  const text = item?.text || ''
  const collapsible = text.length>260
  const visible = collapsible && !expanded ? text.slice(0,260)+'…' : text
  const source = item?.source
  const modelOutput = item?.origin==='model' && !!text
  const status = item?.status==='unavailable' ? '正文未能还原'
    : item?.status==='unconfirmed' ? '无法确认唯一的最终输出，请查看各次调用。'
    : item?.status==='incomplete' ? '执行未正常结束'
    : !text ? (label==='任务输入' ? '未采集到任务输入' : '未采集到最终输出') : ''
  return <div className="trace-conversation-side">
    <div className="trace-preview-heading">
      <h4>{label}</h4>
      {source ? <button type="button" className="text-button"
        onClick={()=>onJump(source.span_id ? {span_id:source.span_id,quote:''} : {step:source.step!,quote:''})}>
        查看来源 <ArrowRight size={14} aria-hidden="true"/>
      </button> : null}
    </div>
    {modelOutput || status || item?.truncated && expanded ? <small>
      {[modelOutput ? '模型末次输出' : '',status,item?.truncated && expanded ? '正文节选' : ''].filter(Boolean).join(' · ')}
    </small> : null}
    {text ? <ReplyText text={visible}/> : null}
    {collapsible ? <button type="button" className="text-button trace-conversation-expand" aria-expanded={expanded}
      onClick={()=>setExpanded(value=>!value)}>{expanded ? '收起正文' : '展开正文'}</button> : null}
  </div>
}

export default function TraceConversation({traceId,supported,task,onJump}:{
  traceId:string; supported:boolean; task:string; onJump:(source:Evidence)=>void
}) {
  const [pages,setPages] = useState([0])
  const offset = pages[pages.length-1]
  const [version,setVersion] = useState(0)
  const {data,error,loading} = useResource<Conversation>(supported
    ? '/traces/'+traceId+'/conversation?offset='+offset : null,version)
  const multi = (data?.total ?? 0)>1
  const fallback:Turn = {number:1, input:task.trim() ? {text:task,origin:'input',status:'recorded',source:null,truncated:false} : null,output:null}
  const rows = data?.turns ?? [fallback]
  const content = (turn:Turn)=><>
    <Body label="任务输入" item={turn.input} onJump={onJump}/>
    {data || !supported ? <Body label={multi ? '本轮输出' : '最终输出'} item={turn.output} onJump={onJump}/> : null}
  </>
  return <section className="trace-conversation" aria-label={multi ? '用户对话' : '任务输入与输出'}>
    {multi ? <div className="trace-preview-heading"><h3>用户对话</h3><small>{data?.total} 轮</small></div> : null}
    {multi ? rows.map((turn,index)=><details key={turn.number} open={index===0}>
      <summary>第 {turn.number} 轮{turn.number===data?.total ? ' · 最新' : ''}</summary>
      {content(turn)}
    </details>) : <div key={rows[0]?.number}>{rows[0] ? content(rows[0]) : null}</div>}
    {loading ? <small role="status">正在读取任务输入与输出…</small> : null}
    {error ? <p role="alert">读取对话记录失败。 <button type="button" className="text-button"
      onClick={()=>setVersion(v=>v+1)}>重试</button></p> : null}
    {offset>0 || data?.next_offset!=null ? <div className="trace-conversation-pages">
      <button type="button" className="text-button" disabled={offset===0 || loading}
        onClick={()=>setPages(pages.slice(0,-1))}>
        <ChevronLeft size={15} aria-hidden="true"/>较新轮次
      </button>
      <button type="button" className="text-button" disabled={data?.next_offset==null || loading}
        onClick={()=>{if (data?.next_offset!=null) setPages([...pages,data.next_offset])}}>
        较早轮次<ChevronRight size={15} aria-hidden="true"/>
      </button>
    </div> : null}
  </section>
}
