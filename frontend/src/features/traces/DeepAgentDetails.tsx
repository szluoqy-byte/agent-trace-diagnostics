import type {CallSummary} from './TraceRecordCategories'

export default function DeepAgentDetails({call,onCall}:{call:CallSummary;onCall:(spanId:string)=>void}) {
  const f = call.facts
  if (!f) return null
  return <div className="deepagent-details">
    {f.error ? <section className="deepagent-error">
      <h4>{f.error_type || '错误信息'}</h4><p>{f.error}</p>
    </section> : null}
    {f.http_status || f.message_count!=null || f.decision ? <div className="deepagent-facts">
      {f.http_status ? <span>HTTP {f.http_status}</span> : null}
      {f.message_count!=null ? <span>请求上下文 {f.message_count} 条消息</span> : null}
      {f.decision ? <span>检查结果 <strong>{f.decision}</strong></span> : null}
    </div> : null}
    {f.requested_tools?.length ? <section><h4>请求调用工具</h4><p>{f.requested_tools.join('、')}</p></section> : null}
    {f.reply ? <section><h4>{call.kind==='AGENT' ? 'Agent 输出' : '模型回复'}{f.truncated ? '（节选）' : ''}</h4>
      <p>{f.reply}</p></section> : null}
    {f.files?.length ? <section><h4>输入附件</h4><p>{f.files.join('、')}</p></section> : null}
    {f.tools?.map((item,index)=><section key={index} className="deepagent-tool">
      <div className="trace-preview-heading"><h4>关联工具结果 · {item.name}</h4>
        {item.request_span ? <button type="button" className="text-button" onClick={()=>onCall(item.request_span!)}>查看发起调用</button> : null}
      </div>
      <small>来自本次模型请求中的工具消息，按调用 ID 关联</small>
      <h4>入参摘要</h4><pre>{item.arguments}</pre>
      <h4>返回摘要</h4><pre>{item.result}</pre>
    </section>)}
  </div>
}
