import RequestContext from './RequestContext'
import {useState} from 'react'
import {ArrowRight} from 'lucide-react'
import {useResource} from '../../workspace'

interface Preview {
  partial:boolean
  sections:{label:string; text:string; step:number; truncated:boolean}[]
}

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

export default function GDEClawPreview({traceId,spanId,replyOnly=false,onlyStep,onStep,hasRequest,completion}:{
  traceId:string; spanId:string; replyOnly?:boolean; onlyStep?:number; hasRequest?:boolean; completion?:boolean; onStep?:(step:number)=>void
}) {
  const [version,setVersion] = useState(0)
  const [expanded,setExpanded] = useState(false)
  const {data,error,loading} = useResource<Preview>(
    '/traces/'+traceId+'/gdeclaw/calls/'+encodeURIComponent(spanId)+'/preview',version)
  if (loading) return <p className="muted" role="status">正在读取记录…</p>
  if (error) return <p role="alert">读取摘要失败。 <button type="button" className="text-button"
    onClick={()=>setVersion(v=>v+1)}>重试</button></p>
  if (!data) return null
  const sections = data.sections.filter(item=>(!completion || item.label!=='任务输入') && (onlyStep==null || item.step===onlyStep) && (!replyOnly || ['末次回复','执行输出'].includes(item.label)))
  const context = sections.find(item=>item.label==='请求上下文')
  const showContext = !replyOnly && (context || hasRequest)
  if (!sections.length && !showContext && (replyOnly || onlyStep!=null)) return null
  return <div className={replyOnly ? 'trace-reply-preview' : 'trace-call-preview'}>
    {showContext ? <RequestContext key={spanId} traceId={traceId} spanId={spanId} count={context?.text} available={hasRequest}
      action={context && onStep ? <button type="button" className="text-button" onClick={()=>onStep(context.step)}>
        查看步骤 #{context.step}<ArrowRight size={14}/></button> : null}/> : null}
    {sections.filter(item=>item!==context).map(({label,text,step,truncated},index)=>{
      const folded = replyOnly && text.length>420 && !expanded
      const boundary = text.lastIndexOf('\n',420)
      const excerpt = folded ? text.slice(0,boundary>220 ? boundary : 420)+'\n\n…' : text
      return <section key={index}>
        <div className="trace-preview-heading">
          <h3>{label}{truncated ? '（节选）' : ''}</h3>
          {onStep ? <button type="button" className="text-button" onClick={()=>onStep(step)}>查看步骤 #{step}<ArrowRight size={14}/></button> : null}
        </div>
        {replyOnly ? <ReplyText text={excerpt}/> : <pre>{text}</pre>}
        {replyOnly && text.length>420 ? <button type="button" className="text-button" aria-expanded={expanded}
          onClick={()=>setExpanded(!expanded)}>{expanded ? '收起' : '展开回复'}</button> : null}
      </section>
    })}
    {!replyOnly && (data.partial || (!sections.length && !showContext)) ? <p className="muted">{data.partial ? '部分正文无法展开。' : completion ? '结束事件未提供可核对的交付正文。' : '此记录没有可预览的正文。'}可在下方查看完整报文。</p> : null}
  </div>
}
