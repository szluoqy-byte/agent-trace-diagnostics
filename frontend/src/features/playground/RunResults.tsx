import {useDeferredValue, useState} from 'react'
import {FileCode, GitCompareArrows, MessageSquarePlus, Play, RotateCcw} from 'lucide-react'
import ReplyText from '../../components/ReplyText'
import MoreActions from './MoreActions'
import PlaygroundDiff from './PlaygroundDiff'
import {display, historyLimit, responseLabels, type Packet, type PlaygroundModel, type Run, type TraceInput} from './replayRequest'

const integers=new Intl.NumberFormat('zh-CN')
const seconds=new Intl.NumberFormat('zh-CN',{maximumFractionDigits:2})

function record(value:unknown):Record<string,unknown> {
  return value && typeof value==='object' && !Array.isArray(value) ? value as Record<string,unknown> : {}
}

function responseText(key:string, value:unknown):string {
  if(typeof value==='string')return value
  if(key==='error' || key==='refusal'){
    const detail=record(value).message
    return typeof detail==='string'?detail:''
  }
  if(key==='tool_calls' || key==='function_call'){
    const calls=Array.isArray(value)?value:[value]
    return calls.map(call=>{
      const entry=record(call)
      const name=record(entry.function).name??entry.name
      return typeof name==='string'?name:''
    }).filter(Boolean).join('\n')
  }
  if(key==='content' && Array.isArray(value)){
    return value.map(part=>{
      const block=record(part)
      const text=block.text??block.content
      return (block.type==='text'||block.type==='output_text')&&typeof text==='string'?text:''
    }).filter(Boolean).join('\n')
  }
  return ''
}

function ModelOutput({message}:{message:Record<string,unknown>}) {
  const fields=Object.entries(responseLabels).map(([key,label])=>({
    key,label,text:responseText(key,key==='content'?message.content??message.parts:message[key]),
  }))
    .filter(({text})=>text.trim())
  if(!fields.length)return <p className="muted">没有可展示的正文，可查看响应报文。</p>
  return fields.map(({key,label,text})=><div className="playground-output" key={key}>
    {key!=='content'||fields.length>1?<span className="playground-output-label">{label}</span>:null}
    <ReplyText text={text}/>
  </div>)
}

function Metrics({run}:{run:Run}) {
  const {usage}=run
  const tokens=(count?:number)=>count==null?'—':integers.format(count)
  return <div className="pg-metrics">
    <span>{seconds.format(run.duration_seconds)} 秒</span>
    <span title={'输入 '+tokens(usage.prompt_tokens)+' · 输出 '+tokens(usage.completion_tokens)}>
      {tokens(usage.total_tokens)} Tokens
    </span>
    {run.finish_reason&&run.finish_reason!=='stop'?<span>结束原因 {run.finish_reason}</span>:null}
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

export default function RunResults({runs,source,input,dirty,model,running,waiting,error,restore,openPacket,openOriginal,continueChat}:{
  runs:Run[];source:TraceInput|null;input:string;dirty:boolean;model?:PlaygroundModel;running:boolean;waiting:string;error:string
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
    ||!!run.effective_parameters.stream!==!!model?.stream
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
    const stream=!request&&item.effective_parameters.stream===true
    openPacket({title:request?'实际发送参数':'本次响应报文',filename:'playground-'+item.id+(request?'-request':'-response'),
      is_json:!stream,body:request?display(item.effective_parameters):item.raw_response,
      description:runName(item)+(request?' · 已合并模型配置，隐藏敏感字段。':stream?' · 模型服务返回的流式报文（SSE）。':' · 模型服务返回的完整响应正文。')})
  }
  function output(item?:Run) {
    if(!item&&!original)return null
    const finish=original?.finish_reason??source?.capture?.finish_reason
    const content=original?.message.content
    const candidates=!item && original?.format==='otel_genai' && Array.isArray(content)
      && content.length>1 && content.every(candidate=>record(candidate).role==='assistant') ? content : null
    return <section className="pg-answer">
      {comparing?<header>
        <h3 title={item?.connectionName}>{item?runName(item):'原始输出'}</h3>
        <button className="text-button" onClick={()=>item?showRunPacket(item,false):openOriginal()}>
          <FileCode size={14}/>{item?item===run?'本次响应报文':'基准响应报文':'原始输出报文'}
        </button>
      </header>:null}
      {item?<Metrics run={item}/>:<div className="pg-metrics">
        {source?.capture?.original_model?<span>{source.capture.original_model}</span>:null}
        {typeof finish==='string'&&finish&&finish!=='stop'?<span>结束原因 {finish}</span>:null}
        {original?.reconstructed?<span>由流式分片重建</span>:null}
        {original?.partial?<span>仅显示节选，可下载完整报文。</span>:null}
      </div>}
      {candidates?candidates.map((candidate,index)=><div className="playground-output" key={index}>
        <span className="playground-output-label">候选输出 {index+1}</span>
        <ModelOutput message={record(candidate)}/>
      </div>):<ModelOutput message={item?.message??original!.message}/>}
    </section>
  }
  const comparing=view!=='result'
  const canCompareOutputs=!!run&&(!!original||!!other.length)
  const canCompare=canCompareOutputs||dirty&&(!!run||hasSeed)
  const chooseBase=choices.length+Number(allowOriginal)>1
  const chooseRequest=view==='request'&&!onlyDraft
  const actual=mode==='effective'
  return <section className="ws-surface playground-panel" aria-label="模型响应" aria-busy={running}>
    <div className="pg-panel-bar">
      {comparing?<strong>{view==='request'?'请求对比':'输出对比'}</strong>:<>
        <strong>{run?'运行结果':original?'原始输出':'输出'}</strong>
        {runs.length>1?<select className="pg-history" value={run.id} aria-label="调试记录"
          title={'本页保留最近 '+historyLimit+' 次成功记录，刷新后清空'} onChange={e=>choose(Number(e.target.value))}>
          {runs.map(item=><option key={item.id} value={item.id}>{runName(item)} · {item.time}</option>)}
        </select>:run?<span className="pg-run-name" title={runName(run)}>{run.model}</span>:null}
      </>}
      <div className="pg-links">
        {comparing||canCompare?
          <button className="text-button" onClick={()=>setView(comparing?'result':canCompareOutputs?'output':'request')}>
            <GitCompareArrows size={15}/>{comparing?'返回结果':canCompareOutputs?'对比':'请求对比'}</button>:null}
        {!comparing&&run?<MoreActions label="结果操作">
          {continueChat&&canContinue?<button disabled={running} onClick={()=>continueChat(reply)}><MessageSquarePlus size={15}/>继续对话</button>:null}
          <button onClick={()=>setView('request')}><GitCompareArrows size={15}/>请求对比</button>
          <button disabled={running} onClick={()=>restore(run)}><RotateCcw size={15}/>复用请求</button>
          <button onClick={()=>showRunPacket(run,true)}><FileCode size={15}/>发送报文</button>
          <button onClick={()=>showRunPacket(run,false)}><FileCode size={15}/>本次响应报文</button>
          {original?<button onClick={openOriginal}><FileCode size={15}/>原始输出报文</button>:null}
          <small>本页保留最近 {historyLimit} 次成功记录，刷新后清空</small>
        </MoreActions>:!comparing&&original?<button className="icon-button" aria-label="原始输出报文" title="原始输出报文" onClick={openOriginal}><FileCode size={16}/></button>:null}
      </div>
    </div>
    {error?<p className="playground-panel-note error-inline" role="alert">{error}</p>:null}
    {running||waiting?<p role="status" className="playground-panel-note">{waiting||'正在等待模型响应…'}</p>:null}
    {changed&&!running&&!waiting?<p className="pg-notice">当前请求或模型与记录 #{run.id} 不同，运行后可查看新结果。</p>:null}
    {comparing&&(chooseBase||chooseRequest)?<div className="pg-compare">
      {chooseBase?<label>基准
        <select aria-label="对比基准" value={baseline?.id??0} onChange={e=>setRefId(Number(e.target.value))}>
          {allowOriginal?<option value="0">{view==='request'?'带入请求':'原始输出'}</option>:null}
          {choices.map(r=><option value={r.id} key={r.id}>{runName(r)}</option>)}
        </select>
      </label>:null}
      {chooseRequest?<label>对比
        <select aria-label="对比请求" value={mode} onChange={e=>setDiffMode(e.target.value)}>
          <option value="draft">当前编辑</option>
          <option value="submitted">#{run.id} 提交内容</option><option value="effective">#{run.id} 发送参数</option>
        </select>
      </label>:null}
    </div>:null}
    <div className="playground-response" tabIndex={0} key={view+'-'+run?.id+'-'+baseline?.id}>
      {view==='request'?<PlaygroundDiff
        before={baseline?(actual?display(baseline.effective_parameters):formatted(baseline.input)):display(source!.parameters)}
        after={!run||mode==='draft'?formatted(draft):actual?display(run.effective_parameters):formatted(run.input)}
        originalLabel={baseline?runName(baseline):'带入请求'}
        updatedLabel={mode==='draft'?'当前编辑':actual?'实际发送':'提交内容'}/>
        :view==='output'?<div className="pg-outputs">
          {output(baseline)}
          {output(run)}
        </div>:run||original?output(run):<div className="pg-placeholder">
          <Play size={20}/>
          <p>运行后在这里查看模型回复</p>
        </div>}
    </div>
  </section>
}
