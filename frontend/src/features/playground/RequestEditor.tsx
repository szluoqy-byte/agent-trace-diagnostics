import {useLayoutEffect, useMemo, useRef, useState} from 'react'
import {Braces, ChevronLeft, ChevronRight, Plus, RotateCcw, Search, Trash2} from 'lucide-react'
import Tabs from '../../components/Tabs'
import {display, type Message, type Parameters, type PlaygroundModel, type TraceInput} from './replayRequest'

const roles=['system','developer','user','assistant']
const pageSize=8

function toolNames(calls:unknown) {
  if(!Array.isArray(calls))return ''
  return calls.map(call=>call?.function?.name).filter(name=>typeof name==='string').join('、')
}

function JsonEditor({text,disabled,change}:{text:string;disabled:boolean;change:(text:string)=>void}) {
  const gutter=useRef<HTMLPreElement>(null)
  const editor=useRef<HTMLTextAreaElement>(null)
  const numbers=useMemo(()=>Array.from({length:text.split(/\r\n?|\n/).length},(_,i)=>i+1).join('\n'),[text])
  function sync(){
    if(gutter.current&&editor.current)gutter.current.style.transform='translateY('+(-editor.current.scrollTop)+'px)'
  }
  useLayoutEffect(sync,[numbers])
  return <div className="playground-editor">
    <div className="playground-editor-gutter" aria-hidden="true"><pre ref={gutter}>{numbers}</pre></div>
    <textarea aria-label="请求参数" ref={editor} value={text} spellCheck={false} readOnly={disabled} wrap="off"
      onChange={event=>change(event.currentTarget.value)} onScroll={sync}/>
  </div>
}

function Messages({body,disabled,update,openJson,focusLast}:{
  body:Parameters;disabled:boolean;update:(value:Parameters)=>void;openJson:()=>void;focusLast:boolean
}){
  const {messages}=body
  const [query,setQuery]=useState('')
  const [page,setPage]=useState(0)
  const viewport=useRef<HTMLDivElement>(null)
  const adding=useRef<'system'|'user'|null>(focusLast?'user':null)
  const [editing,setEditing]=useState<number>()
  const term=query.trim().toLowerCase()
  // Keep a search hit mounted while the user replaces the matching text.
  const matches=useMemo(()=>messages.map((_,i)=>i).filter(i=>!term||i===editing||JSON.stringify(messages[i]).toLowerCase().includes(term)),[messages,term,editing])
  const current=Math.min(page,Math.max(0,Math.ceil(matches.length/pageSize)-1))
  const end=matches.length-current*pageSize
  const visible=matches.slice(Math.max(0,end-pageSize),end)
  useLayoutEffect(()=>{
    if(!viewport.current)return
    if(adding.current){
      const first=adding.current==='system'
      adding.current=null
      const inputs=viewport.current.querySelectorAll('textarea')
      inputs[first?0:inputs.length-1]?.focus()
      viewport.current.scrollTop=first?0:viewport.current.scrollHeight
    }else viewport.current.scrollTop=0
  },[current,query,messages.length])
  function patch(index:number,fields:Partial<Message>){
    if(term)setEditing(index)
    const next=messages.slice()
    next[index]={...next[index],...fields}
    update({...body,messages:next})
  }
  function add(role:'user'|'system'){
    adding.current=role
    setQuery('');setEditing(undefined)
    setPage(role==='system'?Math.floor(messages.length/pageSize):0)
    const empty={role,content:''}
    update({...body,messages:role==='system'?[empty,...messages]:[...messages,empty]})
  }
  return <>
    <div className="pg-message-bar">
      <div className="pg-search"><Search size={14}/><input type="search" aria-label="搜索消息" value={query}
        onChange={e=>{setQuery(e.target.value);setEditing(undefined);setPage(0)}} placeholder="搜索角色、内容或工具"/></div>
      {messages.length>pageSize||term?<div className="pg-pager">
        <button className="icon-button" aria-label="更早消息" disabled={end<=pageSize} onClick={()=>setPage(current+1)}><ChevronLeft size={15}/></button>
        <span>{matches.length?end-visible.length+1+'–'+end:'0'} / {matches.length}</span>
        <button className="icon-button" aria-label="较新消息" disabled={!current} onClick={()=>setPage(current-1)}><ChevronRight size={15}/></button>
      </div>:null}
      {!term&&!messages.some(m=>m.role==='system'||m.role==='developer')?
        <button className="text-button" disabled={disabled||messages.length>=20000} onClick={()=>add('system')}><Plus size={14}/>系统提示</button>:null}
      <button className="text-button" disabled={disabled||messages.length>=20000} onClick={()=>add('user')}><Plus size={14}/>添加消息</button>
    </div>
    <div className="pg-messages" ref={viewport}>
      {!visible.length?<p className="empty">没有匹配的消息。</p>:null}
      {visible.map(index=>{
        const m=messages[index]
        const {content,role,...extra}=m
        const locked=!!(m.tool_call_id||m.tool_calls||m.function_call||m.refusal)||!roles.includes(role)
        const text=typeof content==='string'?content:null
        const structured=text===null||Object.keys(extra).length>0
        const toolLabel=toolNames(m.tool_calls)
        const meta=m.tool_calls?'工具调用':m.tool_call_id?'工具返回 · '+String(m.tool_call_id):m.name?String(m.name):''
        const showFields=text===null||Object.keys(extra).some(k=>k!=='tool_call_id'&&k!=='name')
        return <section key={index} className="pg-message" aria-label={'消息 '+(index+1)}>
          <header><span className="pg-index">#{index+1}</span>
            {locked?<strong className="pg-role">{role}</strong>:<select className="pg-role" disabled={disabled} aria-label={'消息 '+(index+1)+' 角色'}
              value={role} onChange={e=>patch(index,{role:e.target.value})}>{roles.map(r=><option key={r}>{r}</option>)}</select>}
            <span className="pg-message-meta" title={meta}>{meta}</span>
            {structured?<button className="text-button" onClick={openJson}>编辑 JSON</button>:null}
            <button className="icon-button" title="删除消息" aria-label={'删除消息 '+(index+1)} disabled={disabled||messages.length===1}
              onClick={()=>{setEditing(undefined);update({...body,messages:messages.filter((_,i)=>i!==index)})}}><Trash2 size={14}/></button>
          </header>
          {text!==null?<textarea value={text} aria-label={'消息 '+(index+1)+' 正文'} readOnly={disabled}
            rows={messages.length===1?6:2} placeholder="输入消息内容…" spellCheck={false}
            onChange={e=>patch(index,{content:e.target.value})}/>:null}
          {showFields?<details className="pg-fields">
            <summary>{toolLabel||'查看结构化内容'}</summary>
            <pre tabIndex={0}>{display(text===null?{content,...extra}:extra)}</pre>
          </details>:null}
        </section>
      })}
    </div>
  </>
}

function ParametersForm({body,model,disabled,update,openJson}:{
  body:Parameters;model?:PlaygroundModel;disabled:boolean;update:(value:Parameters)=>void;openJson:()=>void
}){
  const limit=body.max_completion_tokens!=null?'max_completion_tokens':'max_tokens'
  const defaults=model?.request_parameters??{}
  const fields=[
    {key:'temperature',title:'温度',step:0.1,min:0,max:2},
    {key:'top_p',title:'核采样',step:0.05,min:0,max:1},
    {key:limit,title:'输出 Token 上限',step:1,min:1,max:131072},
  ]
  const others=Object.keys(body).filter(key=>key!=='messages'&&!fields.some(f=>key===f.key))
  return <div className="pg-params">
    <p className="muted">留空沿用所选模型的配置。修改仅对当前请求生效。</p>
    {fields.map(({key,title,step,min,max})=>{
      const fallback=defaults[key]??(key===limit?2048:null)
      return <label key={key}><span>{title}<small>{key} · {min}–{max}</small></span>
        <input type="number" disabled={disabled} aria-label={key} min={min} max={max} step={step}
          placeholder={fallback==null?'模型默认':'默认 '+String(fallback)}
          value={body[key]==null?'':String(body[key])} onChange={e=>{
            const next={...body}
            if(!e.target.value)delete next[key]
            else next[key]=Number(e.target.value)
            update(next)
          }}/>
      </label>
    })}
    {others.length?<p>其余字段 · {others.join('、')}</p>:null}
    <button className="text-button" onClick={openJson}><Braces size={15}/>在 JSON 中编辑全部字段</button>
  </div>
}

export default function RequestEditor({text,body,parseError,disabled,seed,model,source,change,openPacket,focusLast}:{
  text:string;body:Parameters|null;parseError:string;disabled:boolean;seed:string;model?:PlaygroundModel;source:TraceInput|null
  change:(value:string)=>void;openPacket:()=>void;focusLast:boolean
}){
  const [mode,setMode]=useState(body?'messages':'json')
  const active=body?mode:'json'
  const capture=source?.capture
  const tabs=[{id:'messages',label:'消息',count:body?.messages.length},{id:'params',label:'模型参数'},{id:'json',label:'JSON'}]
  const edit={disabled,update:(value:Parameters)=>change(display(value)),openJson:()=>setMode('json')}
  return <section className="ws-surface playground-panel" aria-label="调试请求">
    <div className="pg-panel-bar">
      <Tabs id="pg-editor" label="请求编辑方式" className="ws-tabs playground-tabs" items={tabs} active={active} onChange={next=>{if(body)setMode(next)}}/>
      <div className="pg-links">
        {active==='json'?<button className="text-button" onClick={()=>body&&change(display(body))} disabled={!body||disabled}>格式化</button>:null}
        <button className="text-button" disabled={disabled||text===seed} onClick={()=>change(seed)}
          title={source?'恢复带入内容':'恢复初始请求'}><RotateCcw size={14}/>还原</button>
      </div>
    </div>
    {parseError?<p role="alert" className="playground-panel-note error-inline">{parseError}</p>:null}
    <div className="pg-request-body" role="tabpanel" id={'pg-editor-panel-'+active} aria-labelledby={'pg-editor-tab-'+active}>
      {active==='messages'&&body?<Messages body={body} focusLast={focusLast} {...edit}/>:active==='params'&&body?
        <ParametersForm body={body} model={model} {...edit}/>:<JsonEditor text={text} disabled={disabled} change={change}/>}
    </div>
    <footer className="pg-panel-footer">
      <div>{capture?.mode==='partial'?<strong>采集不完整，请核对并补齐请求</strong>:
        capture?.mode==='reconstructed'?'按本次调用快照重建':capture?'已带入采集请求':source?
          source.parameters.messages.length?'仅带入可用输入，请核对':'未采集模型请求，请手动填写':'仅发送当前请求，不执行工具'}
        {capture?.unsupported.length?<details><summary>未带入 {capture.unsupported.length} 个字段</summary>{capture.unsupported.join('、')}</details>:null}
      </div>
      {capture?.request_packet?<button className="text-button" disabled={disabled} onClick={openPacket}>采集请求报文</button>:null}
    </footer>
  </section>
}
