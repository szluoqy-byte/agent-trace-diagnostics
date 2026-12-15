import {useDeferredValue, useState} from 'react'
import {FileCode, History, Play, RotateCcw} from 'lucide-react'
import Tabs from '../../components/Tabs'
import PlaygroundDiff from './PlaygroundDiff'
import {display, historyLimit, responseLabels, type Packet, type PlaygroundModel, type Run, type TraceInput} from './replayRequest'

const tabs=[{id:'result',label:'调试结果'},{id:'request',label:'请求对比'},{id:'output',label:'输出对比'}]
const integers=new Intl.NumberFormat('zh-CN')
const seconds=new Intl.NumberFormat('zh-CN',{maximumFractionDigits:2})

function ModelOutput({message}:{message:Record<string,unknown>}) {
  const fields=Object.entries(responseLabels).filter(([key])=>message[key]!=null && message[key]!=='')
  if(!fields.length)return <p className="muted">没有可展示的正文，可查看响应报文。</p>
  return fields.map(([key,label])=><div className="playground-output" key={key}>
    {key!=='content'||fields.length>1?<span className="playground-output-label">{label}</span>:null}
    {typeof message[key]==='string'?<p>{message[key]}</p>:<pre>{display(message[key])}</pre>}
  </div>)
}

function Metrics({run}:{run:Run}) {
  const {usage}=run
  const tokens=(count?:number)=>count==null?'—':integers.format(count)
  return <div className="pg-metrics">
    <span>{seconds.format(run.duration_seconds)} 秒</span>
    <span>{tokens(usage.total_tokens)} Tokens</span>
    <span>输入 {tokens(usage.prompt_tokens)} · 输出 {tokens(usage.completion_tokens)}</span>
    {run.finish_reason?<span>结束原因 {run.finish_reason}</span>:null}
    {run.finish_reason==='length'?<strong>输出达到长度上限，内容可能不完整。</strong>:null}
    {run.finish_reason==='content_filter'?<strong>提供方标记内容过滤。</strong>:null}
  </div>
}

function runName(run:Run){
  return '#'+run.id+' · '+(run.connectionName===run.model?'':run.connectionName+' · ')+run.model
}

function formatted(text:string){
  try{return display(JSON.parse(text))}catch{return text}
}

export default function RunResults({runs,source,input,model,running,waiting,error,restore,openPacket,openOriginal,continueChat}:{
  runs:Run[];source:TraceInput|null;input:string;model?:PlaygroundModel;running:boolean;waiting:string;error:string
  restore:(run:Run)=>void;openPacket:(packet:Packet)=>void;openOriginal:()=>void
  continueChat?:(reply:string)=>void
}) {
  const [view,setView]=useState('result')
  const [chosen,setChosen]=useState(0)
  const [refId,setRefId]=useState<number|null>(null)
  const [diffMode,setDiffMode]=useState('')
  const draft=useDeferredValue(input)
  const run=runs.find(r=>r.id===chosen)??runs[0]
  const other=runs.filter(r=>r.id!==run?.id)
  const original=source?.original_output
  const hasSeed=!!source?.parameters.messages.length
  const allowOriginal=view==='request'?hasSeed:!!original
  const changed=!!run&&(run.input!==input||run.connectionId!==model?.id||run.model!==model?.model
    ||run.defaults!==JSON.stringify(model?.request_parameters??{}))
  const reply=run?.message.content
  const canContinue=run&&!changed&&!run.message.tool_calls&&!run.message.function_call&&!run.message.refusal
    &&(!run.finish_reason||run.finish_reason==='stop')&&typeof reply==='string'&&!!reply.trim()
  const onlyDraft=!run||(!hasSeed&&!other.length)
  const mode=onlyDraft?'draft':diffMode||(changed?'draft':'submitted')
  const choices=view==='request'&&mode==='draft'?runs:other
  const baseline=choices.find(r=>r.id===refId)??(allowOriginal?undefined:choices[0])
  function choose(id:number){
    setChosen(id)
    setRefId(null)
    setDiffMode('')
  }
  function showRunPacket(item:Run,request:boolean){
    openPacket({title:request?'实际发送参数':'本次响应报文',filename:'playground-'+item.id+(request?'-request':'-response'),
      is_json:true,body:request?display(item.effective_parameters):item.raw_response,
      description:runName(item)+(request?' · 已合并模型配置，隐藏敏感字段。':' · 模型服务返回的完整响应正文。')})
  }
  function output(item?:Run) {
    if(!item&&!original)return <p className="muted">没有采集到本次调用的原始输出。</p>
    const finish=original?.finish_reason??source?.capture?.finish_reason
    return <section className="pg-answer">
      <header>
        <h3 title={item?.connectionName}>{item?runName(item):'原始输出'}</h3>
        <button className="text-button" onClick={()=>item?showRunPacket(item,false):openOriginal()}>
          <FileCode size={14}/>{item?item===run?'本次响应报文':'基准响应报文':'原始输出报文'}
        </button>
      </header>
      {item?<Metrics run={item}/>:<div className="pg-metrics">
        {source?.capture?.original_model?<span>{source.capture.original_model}</span>:null}
        {typeof finish==='string'&&finish?<span>结束原因 {finish}</span>:null}
        {original?.reconstructed?<span>由流式分片重建</span>:null}
        {original?.partial?<span>仅显示节选，可下载完整报文。</span>:null}
      </div>}
      <ModelOutput message={item?.message??original!.message}/>
    </section>
  }
  const hasBase=!!baseline||allowOriginal
  const actual=mode==='effective'
  return <section className="ws-surface playground-panel" aria-label="模型响应" aria-busy={running}>
    <div className="pg-panel-bar">
      <Tabs id="playground-view" label="调试结果视图" className="ws-tabs playground-tabs" items={tabs} active={view} onChange={setView}/>
      {run?<button className="text-button" onClick={()=>showRunPacket(run,true)}>发送报文</button>:null}
    </div>
    {run?<div className="pg-run-switch">
      <History size={15}/>
      <select value={run.id} aria-label="调试记录" onChange={e=>choose(Number(e.target.value))}>
        {runs.map(item=><option key={item.id} value={item.id}>{runName(item)} · {item.time}</option>)}
      </select>
      <button className="text-button" disabled={running} onClick={()=>restore(run)} title="将该次编辑内容和模型带回左侧，不会自动运行"><RotateCcw size={14}/>复用请求</button>
    </div>:null}
    {error?<p className="playground-panel-note error-inline" role="alert">{error}</p>:null}
    {running||waiting?<p role="status" className="playground-panel-note">{waiting||'正在等待模型响应…'}</p>:null}
    {changed&&!running&&!waiting?<p className="pg-notice">当前请求或模型与记录 #{run.id} 不同，运行后可查看新结果。</p>:null}
    {view!=='result'&&hasBase?<div className="pg-compare">
      <label>基准
        <select aria-label="对比基准" value={baseline?.id??0} onChange={e=>setRefId(Number(e.target.value))}>
          {allowOriginal?<option value="0">{view==='request'?'带入请求':'原始输出'}</option>:null}
          {choices.map(r=><option value={r.id} key={r.id}>{runName(r)}</option>)}
        </select>
      </label>
      {view==='request'?<label>对比
        <select aria-label="对比请求" value={mode} onChange={e=>setDiffMode(e.target.value)}>
          <option value="draft">当前编辑</option>
          {!onlyDraft?<><option value="submitted">#{run.id} 提交内容</option><option value="effective">#{run.id} 发送参数</option></>:null}
        </select>
      </label>:null}
    </div>:null}
    <div role="tabpanel" className="playground-response" tabIndex={0} key={view+'-'+run?.id+'-'+baseline?.id}
      id={'playground-view-panel-'+view} aria-labelledby={'playground-view-tab-'+view}>
      {view==='request'&&hasBase?<PlaygroundDiff
        before={baseline?(actual?display(baseline.effective_parameters):formatted(baseline.input)):display(source!.parameters)}
        after={!run||mode==='draft'?formatted(draft):actual?display(run.effective_parameters):formatted(run.input)}
        originalLabel={baseline?runName(baseline):'带入请求'}
        updatedLabel={mode==='draft'?'当前编辑':actual?'实际发送':'提交内容'}/>
        :view==='output'&&hasBase?<div className="pg-outputs">
          {output(baseline)}
          {run?output(run):<p className="muted">运行后在下方显示本次返回内容。</p>}
        </div>:view==='result'&&(run||original)?<>
          {output(run)}
          {continueChat&&canContinue?<button className="secondary small pg-continue" disabled={running}
            title="追加本次回复和一条空白用户消息，不会自动发送" onClick={()=>continueChat(reply)}>继续对话</button>:null}
          {!run?<p className="pg-hint">当前显示轨迹中的原始输出。运行调试后可对比两次结果。</p>:null}
        </>:<div className="pg-placeholder">
          <Play size={22}/>
          <strong>{view==='result'?'等待调试':'暂无可对比的记录'}</strong>
          <p>{view==='result'?'填写消息并选择模型后运行调试。':view==='request'?'完成一次调试后可与当前编辑对比。':'在同一次调用中至少成功运行两次，即可对比输出。'}</p>
        </div>}
    </div>
    <footer className="pg-panel-footer">
      <span title="切换调用会分别保留草稿，离开本页或刷新后清空。">本页保留最近 {historyLimit} 次成功记录 · 刷新后清空</span>
      {original&&run&&view!=='output'?<button className="text-button" onClick={openOriginal}>原始输出报文</button>:null}
    </footer>
  </section>
}
