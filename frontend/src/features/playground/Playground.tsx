import {useEffect, useMemo, useRef, useState} from 'react'
import {ChevronLeft, ChevronRight, Database, Eye, Play, Plus, Settings2, Square, X} from 'lucide-react'
import {api} from '../../api'
import {Dialog} from '../../components/Dialog'
import {useResource, useWorkspace} from '../../workspace'
import {CapturedPacket, PacketPreview} from './Packets'
import RequestEditor from './RequestEditor'
import RunResults from './RunResults'
import TracePicker from './TracePicker'
import {display, emptyRequest, historyLimit, parseRequest, playgroundLink, requestError,
  type ModelResult, type Packet, type PlaygroundModel, type Run, type TraceInput} from './replayRequest'

type Action='preview'|'run'
type Props={traceId:string|null;initialSpan:string|null}

export default function Playground({traceId,initialSpan}:Props) {
  const {version,go,openSettings,refresh}=useWorkspace()
  const {data:models,loading:loadingModels,error:modelError}=useResource<{items:PlaygroundModel[]}>(
    '/model-configurations?purpose=playground',version)
  const [modelId,setModelId]=useState('')
  const items=models?.items??[]
  const model=items.find(item=>modelId?item.id===modelId:item.is_default)
  const [reload,setReload]=useState(0)
  const path=traceId?'/playground/traces/'+encodeURIComponent(traceId):null
  const {data:source,loading,error:sourceError}=useResource<TraceInput>(
    path&&initialSpan?path+'?'+new URLSearchParams({span_id:initialSpan}):path,reload)
  const calls=source?.calls??[]
  const span=source?.selected_span??initialSpan??''
  const index=calls.findIndex(call=>call.id===span)
  const seed=useMemo(()=>source?.parameters.messages.length?display(source.parameters):emptyRequest,[source])
  const [drafts,setDrafts]=useState(new Map<string,string>())
  const input=drafts.get(span)??seed
  const parsed=useMemo(()=>parseRequest(input),[input])
  const [error,setError]=useState('')
  const [notice,setNotice]=useState('')
  const [runs,setRuns]=useState<Run[]>([])
  const [followUp,setFollowUp]=useState(0)
  const results=runs.filter(run=>run.span===span)
  const [packet,setPacket]=useState<Packet|null>(null)
  const [captured,setCaptured]=useState<'request'|'output'|null>(null)
  const [picker,setPicker]=useState(false)
  const [destination,setDestination]=useState<string|null>(null)
  const [pending,setPending]=useState<Action|null>(null)
  const request=useRef<AbortController|null>(null)
  const serial=useRef(0)
  useEffect(()=>()=>request.current?.abort(),[])
  const busy=!!pending
  const active=!busy&&!loading&&!sourceError&&!!model&&!modelError&&!loadingModels
  const original=source?.original_output

  function edit(text:string) {
    setDrafts(previous=>{
      const updated=new Map(previous)
      if(text===seed)updated.delete(span)
      else updated.set(span,text)
      return updated
    })
    setError('');setNotice('')
  }

  function navigate(target:string){
    setPicker(false)
    if(drafts.size||runs.length)setDestination(target)
    else go(target)
  }

  function switchSpan(id?:string){
    if(!traceId||busy)return
    setError('');setNotice('');setFollowUp(0)
    go(playgroundLink(traceId,id).slice(1),true)
  }

  function continueChat(reply:string){
    const body=parsed.value
    if(!body||busy)return
    edit(display({...body,messages:[...body.messages,{role:'assistant',content:reply},{role:'user',content:''}]}))
    setFollowUp(value=>value+1)
    setNotice('已追加回复，请在左侧填写下一条用户消息。')
  }

  function stop(){
    request.current?.abort()
    request.current=null
    setPending(null)
    setNotice('已停止等待，模型服务可能仍会处理并计费。')
  }

  async function send(operation:Action){
    if(!active||!model||request.current)return
    setError('');setNotice('')
    if(!parsed.value)return
    const problem=requestError(parsed.value)
    if(problem){setError(problem);return}
    const controller=new AbortController()
    request.current=controller
    setPending(operation)
    const options={method:'POST',headers:{'Content-Type':'application/json'},signal:controller.signal,
      body:JSON.stringify({model_connection_id:model.id,parameters:parsed.value})}
    try{
      if(operation==='preview'){
        const preview=await api<Pick<ModelResult,'effective_parameters'>>('/playground/preview',options)
        if(!controller.signal.aborted)setPacket({
          title:'发送预览',description:'已合并所选模型的配置，不含连接认证头。预览不会调用模型。',
          filename:'playground-preview',is_json:true,body:display(preview.effective_parameters),
        })
      }else{
        const answer=await api<ModelResult>('/playground/run',options)
        if(controller.signal.aborted)return
        const run={...answer,id:++serial.current,span,input,connectionId:model.id,connectionName:model.name,
          defaults:JSON.stringify(model.request_parameters??{}),time:new Date().toLocaleTimeString('zh-CN',{hour12:false})}
        setRuns(previous=>[run,...previous].slice(0,historyLimit))
      }
    }catch(e){
      if(!controller.signal.aborted)setError((e as Error).message+(operation==='run'&&results.length?' 已保留此前的运行结果。':''))
    }finally{
      if(request.current===controller){request.current=null;setPending(null)}
    }
  }

  function showOriginal(){
    if(!original)return
    if(original.format==='gdeclaw'){setCaptured('output');return}
    setPacket({...original,title:'原始输出报文',filename:'playground-original-output',
      description:original.format==='otel_genai'?'本次调用采集的 gen_ai.output.messages 属性。':'本次调用采集的 span_output。'})
  }

  return <div className="playground" onKeyDown={e=>{
    if((e.ctrlKey||e.metaKey)&&e.key==='Enter'&&!e.nativeEvent.isComposing&&!e.repeat&&!packet&&!captured&&!picker&&!destination){
      e.preventDefault();void send('run')
    }
  }}>
    <div className="ws-heading playground-heading">
      <div>
        <h1>Playground</h1>
        {traceId?<p>来源轨迹 · <a href={'#/library/'+encodeURIComponent(traceId)} title={source?.title}>
          {loading?'正在读取…':source?.title??'查看原轨迹'}</a></p>:<p>编辑消息或带入已采集的请求，核对模型返回。</p>}
      </div>
      <div className="ws-actions">
        {traceId||drafts.size||runs.length?<button className="secondary" disabled={busy} onClick={()=>navigate('/playground')}><Plus size={15}/>空白调试</button>:null}
        <button className="secondary" disabled={busy} onClick={()=>setPicker(true)}><Database size={15}/>从轨迹库选择</button>
        <button className="secondary pg-config" aria-label="配置 Playground 模型" title="配置 Playground 模型" disabled={busy} onClick={openSettings}><Settings2 size={16}/></button>
      </div>
    </div>
    <div className="playground-content">
      <section className="ws-surface playground-controls" aria-label="调试配置">
        <div className="pg-toolbar">
          {traceId&&(calls.length>0||loading)?<div className="pg-field">
            <label htmlFor="pg-call">模型调用</label>
            <select id="pg-call" value={span} disabled={busy||loading} onChange={e=>switchSpan(e.target.value)}>
              {loading?<option value={span}>正在读取…</option>:calls.map(c=><option value={c.id} key={c.id}>{c.label}{drafts.has(c.id)?' · 已编辑':''}</option>)}
            </select>
            {calls.length>1?<div className="pg-arrows">
              <button className="icon-button" aria-label="上一次调用" disabled={busy||index<1} onClick={()=>switchSpan(calls[index-1].id)}><ChevronLeft size={16}/></button>
              <button className="icon-button" aria-label="下一次调用" disabled={busy||index===calls.length-1} onClick={()=>switchSpan(calls[index+1].id)}><ChevronRight size={16}/></button>
            </div>:null}
          </div>:null}
          <div className="pg-field">
            <label htmlFor="pg-model">调试模型</label>
            <select id="pg-model" aria-label="Playground 模型" value={model?.id??''} disabled={busy||loadingModels||!items.length}
              onChange={e=>{setModelId(e.target.value);setError('');setNotice('')}}>
              <option value="" disabled>{loadingModels?'正在加载…':'请选择模型'}</option>
              {items.map(m=><option key={m.id} value={m.id}>
                {m.name===m.model?m.model:m.name+' · '+m.model}{m.is_default?'（默认）':''}
              </option>)}
            </select>
          </div>
          <div className="ws-actions">
            <button className="secondary" disabled={!active||!parsed.value} onClick={()=>void send('preview')} title="预览合并模型配置后的请求，不调用模型">
              <Eye size={15}/>{pending==='preview'?'预览中…':'发送预览'}
            </button>
            {pending==='run'?<button className="secondary" onClick={stop}><Square size={14}/>停止等待</button>:
              <button className="primary" disabled={!active||!parsed.value} title="运行调试 (Ctrl / ⌘ + Enter)" onClick={()=>void send('run')}>
                <Play size={15}/>运行调试
              </button>}
          </div>
        </div>
        {modelError?<p className="error-inline" role="alert">{modelError} <button className="text-button" onClick={refresh}>重试加载</button></p>:
          models&&!items.length?<p className="ws-help">尚未配置 Playground 模型。 <button className="text-button" onClick={openSettings}>前往系统设置</button></p>:
            modelId&&models&&!model?<p role="alert" className="error-inline">原调试模型不可用，请重新选择。</p>:null}
        {sourceError?<p className="error-inline" role="alert">{sourceError} <button className="text-button" onClick={()=>setReload(n=>n+1)}>重试读取</button>
          {initialSpan?<button className="text-button" onClick={()=>switchSpan()}>改用默认调用</button>:null}</p>:null}
      </section>
      <div className="playground-panels">
        {loading||sourceError?<section className="ws-surface empty" role="status">{loading?'正在还原请求…':'未能读取此调用，请重新选择或新建空白调试。'}</section>:
          <RequestEditor key={'editor:'+span+':'+followUp} focusLast={followUp>0} text={input} body={parsed.value} seed={seed} disabled={busy}
            parseError={parsed.error} source={source} model={model} change={edit} openPacket={()=>setCaptured('request')}/>}
        <RunResults key={'results:'+span+':'+(results[0]?.id??0)} runs={results} source={source} input={input} model={model}
          running={busy} waiting={pending==='preview'?'正在核对请求参数…':notice} error={pending?'' : error}
          openPacket={setPacket} openOriginal={showOriginal}
          continueChat={parsed.value&&parsed.value.messages.length<=19998?continueChat:undefined}
          restore={run=>{edit(run.input);setModelId(run.connectionId);setNotice('已复用记录 #'+run.id+' 的请求和模型，尚未运行。')}}/>
      </div>
    </div>
    {packet?<PacketPreview packet={packet} onClose={()=>setPacket(null)}/>:null}
    {captured&&path&&span?<CapturedPacket path={path+'/packet?'+new URLSearchParams({span_id:span,direction:captured})}
      title={captured==='request'?'采集请求报文':'原始输出报文'} onClose={()=>setCaptured(null)}/>:null}
    {picker?<TracePicker current={traceId} onClose={()=>setPicker(false)} onSelect={id=>navigate(playgroundLink(id).slice(1))}/>:null}
    {destination?<Dialog title="切换调试内容" onClose={()=>setDestination(null)}>
      <div className="modal-body">当前草稿与运行记录仅保存在本页，切换后会清空。是否继续？</div>
      <footer><button className="secondary" onClick={()=>setDestination(null)}><X size={14}/>取消</button>
        <button className="primary" onClick={()=>{
          setDrafts(new Map());setRuns([]);setDestination(null);setNotice('');setError('');setFollowUp(0);serial.current=0
          go(destination)
        }}>确认切换</button></footer>
    </Dialog>:null}
  </div>
}
