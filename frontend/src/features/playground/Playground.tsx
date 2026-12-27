import {useEffect, useMemo, useRef, useState} from 'react'
import {Database, ExternalLink, Play, Plus, Settings2, SlidersHorizontal, Square, X} from 'lucide-react'
import {api} from '../../api'
import {Dialog} from '../../components/Dialog'
import {useResource, useTrajectoryFormats, useWorkspace} from '../../workspace'
import {CapturedPacket, PacketPreview} from './Packets'
import ActionMenu from '../../components/ActionMenu'
import RequestEditor, {ParametersForm} from './RequestEditor'
import RunResults from './RunResults'
import TracePicker from './TracePicker'
import {display, emptyRequest, historyLimit, parseRequest, playgroundLink, requestError,
  type ModelResult, type Packet, type PlaygroundModel, type Run, type TraceInput} from './replayRequest'

type Action='preview'|'run'
type Props={traceId:string|null;initialSpan:string|null}

export default function Playground({traceId,initialSpan}:Props) {
  const {version,go,openSettings,refresh}=useWorkspace()
  const {formatLabel}=useTrajectoryFormats()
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
  const [params,setParams]=useState<TraceInput['parameters']|null>(null)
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
    // An indexed capture keeps the full packet on the server until the user opens it.
    if(!original.body){setCaptured('output');return}
    setPacket({...original,title:'原始输出报文',filename:'playground-original-output',
      description:`本次调用采集的 ${formatLabel(original.format)} 原始输出。`})
  }

  return <div className="playground" onKeyDown={e=>{
    if(e.target instanceof Element&&e.target.closest('dialog'))return
    if((e.ctrlKey||e.metaKey)&&e.key==='Enter'&&!e.nativeEvent.isComposing&&!e.repeat&&!packet&&!captured&&!picker&&!destination&&!params){
      e.preventDefault();void send('run')
    }
  }}>
    <div className="playground-content">
      <section className="playground-controls" aria-label="调试配置">
        <div className="pg-toolbar">
          <h1>Playground</h1>
          <button className="pg-source" disabled={busy} onClick={()=>setPicker(true)} aria-label="从轨迹库选择"
            title={source?source.title+' · 切换轨迹':'从轨迹库选择'}>
            <Database size={15}/><span>{source?.title??'从轨迹库选择'}</span>
          </button>
          {calls.length?<select id="pg-call" aria-label="模型调用" value={span} disabled={busy}
            title={calls.find(c=>c.id===span)?.label} onChange={e=>switchSpan(e.target.value)}>
            {calls.map(c=><option value={c.id} key={c.id}>{c.label}{drafts.has(c.id)?' · 已编辑':''}</option>)}
          </select>:null}
          <div className="pg-model">
            <select id="pg-model" aria-label="Playground 模型" value={model?.id??''} disabled={busy||loadingModels||!items.length}
              title={model?.model} onChange={e=>{setModelId(e.target.value);setError('');setNotice('')}}>
              <option value="" disabled>{loadingModels?'正在加载…':'请选择模型'}</option>
              {items.map(m=><option key={m.id} value={m.id}>
                {m.name===m.model?m.model:m.name+' · '+m.model}{m.is_default?'（默认）':''}
              </option>)}
            </select>
            <button className="icon-button" disabled={!parsed.value||busy||loading||!!sourceError} onClick={()=>setParams(parsed.value)}
              title="模型参数" aria-label="模型参数"><SlidersHorizontal size={16}/></button>
          </div>
          {pending==='run'?<button className="secondary" onClick={stop}><Square size={14}/>停止等待</button>:
            <button className="primary" disabled={!active||!parsed.value} aria-label="运行调试" title="运行调试 (Ctrl / ⌘ + Enter)" onClick={()=>void send('run')}>
              <Play size={14} fill="currentColor"/>运行
            </button>}
          <ActionMenu label="更多操作">
            <button disabled={busy} onClick={()=>navigate('/playground')}><Plus size={15}/>空白调试</button>
            {traceId?<a href={'#/library/'+encodeURIComponent(traceId)}><ExternalLink size={15}/>查看原轨迹</a>:null}
            <button disabled={busy} onClick={openSettings}><Settings2 size={15}/>配置 Playground 模型</button>
          </ActionMenu>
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
            parseError={parsed.error} source={source} change={edit} preview={active&&parsed.value?()=>void send('preview'):undefined} openPacket={()=>setCaptured('request')}/>}
        <RunResults key={'results:'+span+':'+(results[0]?.id??0)} runs={results} source={source} input={input} dirty={input!==seed} model={model}
          running={busy} waiting={pending==='preview'?'正在核对请求参数…':notice} error={pending?'' : error}
          openPacket={setPacket} openOriginal={showOriginal}
          continueChat={parsed.value&&parsed.value.messages.length<=19998?continueChat:undefined}
          restore={run=>{edit(run.input);setModelId(run.connectionId);setNotice('已复用记录 #'+run.id+' 的请求和模型，尚未运行。')}}/>
      </div>
    </div>
    {params?<Dialog title="模型参数" onClose={()=>setParams(null)}>
      <form onSubmit={e=>{
        e.preventDefault()
        if(params!==parsed.value)edit(display(params))
        setParams(null)
      }}>
        <ParametersForm body={params} model={model} update={setParams}/>
        <footer><button type="button" className="secondary" onClick={()=>setParams(null)}>取消</button>
          <button type="submit" className="primary">应用</button></footer>
      </form>
    </Dialog>:null}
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
