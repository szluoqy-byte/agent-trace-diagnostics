import RequestContext from './RequestContext'
import {useState} from 'react'
import {ArrowRight} from 'lucide-react'
import {useResource} from '../../workspace'

interface Preview {
  partial:boolean
  sections:{label:string; text:string; step:number; truncated:boolean}[]
}

export default function GDEClawPreview({traceId,spanId,onlyStep,onStep,hasRequest,completion}:{
  traceId:string; spanId:string; onlyStep?:number; hasRequest?:boolean; completion?:boolean; onStep?:(step:number)=>void
}) {
  const [version,setVersion] = useState(0)
  const {data,error,loading} = useResource<Preview>(
    '/traces/'+traceId+'/gdeclaw/calls/'+encodeURIComponent(spanId)+'/preview',version)
  if (loading) return <p className="muted" role="status">正在读取记录…</p>
  if (error) return <p role="alert">读取摘要失败。 <button type="button" className="text-button"
    onClick={()=>setVersion(v=>v+1)}>重试</button></p>
  if (!data) return null
  const sections = data.sections.filter(item=>(!completion || item.label!=='任务输入') && (onlyStep==null || item.step===onlyStep))
  const context = sections.find(item=>item.label==='请求上下文')
  const showContext = context || hasRequest
  if (!sections.length && !showContext && onlyStep!=null) return null
  return <div className="trace-call-preview">
    {showContext ? <RequestContext key={spanId} traceId={traceId} spanId={spanId} count={context?.text} available={hasRequest}
      action={context && onStep ? <button type="button" className="text-button" onClick={()=>onStep(context.step)}>
        查看步骤 #{context.step}<ArrowRight size={14}/></button> : null}/> : null}
    {sections.filter(item=>item!==context).map(({label,text,step,truncated},index)=>(
      <section key={index}>
        <div className="trace-preview-heading">
          <h3>{label}{truncated ? '（节选）' : ''}</h3>
          {onStep ? <button type="button" className="text-button" onClick={()=>onStep(step)}>查看步骤 #{step}<ArrowRight size={14}/></button> : null}
        </div>
        <pre>{text}</pre>
      </section>
    ))}
    {data.partial || (!sections.length && !showContext) ? <p className="muted">{data.partial ? '部分正文无法展开。' : completion ? '结束事件未提供可核对的交付正文。' : '此记录没有可预览的正文。'}可在下方查看完整报文。</p> : null}
  </div>
}
