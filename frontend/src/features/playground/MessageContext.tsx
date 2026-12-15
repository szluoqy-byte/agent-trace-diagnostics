import {useLayoutEffect, useMemo, useRef, useState} from 'react'
import {ChevronRight, Pencil, Plus, Search, Trash2} from 'lucide-react'
import {Dialog} from '../../components/Dialog'
import {display, type Message, type Parameters} from './replayRequest'

const roles=['system','developer','user','assistant']
function roleName(role:string){
  return role.charAt(0).toUpperCase()+role.slice(1)
}

// Only group indices for display. The original message array remains the wire order.
export function messageGroups(messages:Message[]){
  const instructions:number[]=[], conversation:number[]=[]
  let lastUser=-1
  messages.forEach(({role},index)=>{
    if(role==='system'||role==='developer')instructions.push(index)
    else{
      if(role==='user')lastUser=conversation.length
      conversation.push(index)
    }
  })
  let start=lastUser<0?Math.max(0,conversation.length-1):lastUser
  if(lastUser<0&&conversation.length){
    while(start>0&&['tool','function'].includes(messages[conversation[start]].role))start--
  }
  return {instructions,history:conversation.slice(0,start),turn:conversation.slice(start)}
}

function summary(message:Message){
  const {tool_calls:calls,content,tool_call_id:id}=message
  const tools=Array.isArray(calls)?calls.map(call=>[call?.function?.name,call?.id].filter(Boolean).join(' · ')).join('、'):''
  const text=Array.isArray(content)?content.map(part=>part?.text||part?.type).join(' '):content
  return [tools,id,text,message.name].filter(Boolean).map(value=>String(value).slice(0,220)).join(' · ')||'查看消息详情'
}

function MessageContent({message,label,disabled,change}:{message:Message;label:string;disabled:boolean;change:(value:Message)=>void}){
  const {content}=message
  const placeholder=message.role==='user'?'输入要调试的消息…':'输入消息内容…'
  if(typeof content==='string')return <textarea aria-label={label} value={content} readOnly={disabled}
    spellCheck={false} placeholder={placeholder} onChange={e=>change({...message,content:e.target.value})}/>
  if(!Array.isArray(content))return null
  return content.map((part,index)=>{
    if(!['text','input_text'].includes(part?.type)||typeof part.text!=='string'){
      return <details key={index} className="pg-tool"><summary>{String(part?.type||'内容块')} · #{index+1}</summary>
        <pre tabIndex={0}>{display(part)}</pre></details>
    }
    return <textarea key={index} aria-label={label+' · 内容块 '+(index+1)} readOnly={disabled}
      value={part.text} placeholder={placeholder} spellCheck={false} onChange={e=>{
        const copy=content.slice()
        copy[index]={...part,text:e.target.value}
        change({...message,content:copy})
      }}/>
  })
}

type Rows={messages:Message[];indices:number[];select:(index:number)=>void}
const rowHeight=46
function MessageRows({messages,indices,select}:Rows){
  const [scroll,setScroll]=useState(0)
  const first=Math.max(0,Math.min(indices.length-1,Math.floor(scroll/rowHeight))-4)
  const visible=indices.slice(first,first+16)
  return <div className="pg-rows" onScroll={e=>setScroll(e.currentTarget.scrollTop)}>
    <div style={{height:indices.length*rowHeight,paddingTop:first*rowHeight,boxSizing:'border-box'}}>
      {visible.map(i=><button className="pg-row" key={i} style={{height:rowHeight}} onClick={()=>select(i)}>
        <span>#{i+1}</span><strong>{roleName(messages[i].role)}</strong>
        <span>{summary(messages[i])}</span><ChevronRight size={14}/>
      </button>)}
    </div>
  </div>
}

function MessageGroup({label,...rows}:Rows&{label:string}){
  const [open,setOpen]=useState(false)
  return <div className="pg-context-group">
    <button className="pg-disclosure" aria-expanded={open} onClick={()=>setOpen(!open)}>
      <ChevronRight size={15}/>{label}<span>{rows.indices.length} 条</span>
    </button>
    {open?<MessageRows {...rows}/>:null}
  </div>
}

function MessageDialog({message,index,save,remove,close,disabled}:{
  message:Message;index:number;save:(message:Message)=>void;remove?:()=>void;close:()=>void;disabled:boolean
}){
  const [draft,setDraft]=useState(message)
  const {role,content,...rest}=draft
  const locked=!!(draft.tool_call_id||draft.tool_calls||draft.function_call||draft.refusal)||!roles.includes(role)
  return <Dialog title={'消息 #'+(index+1)} className="wide pg-detail" onClose={close}>
    <div className="modal-body">
      {locked?<strong>{roleName(role)}</strong>:<select aria-label="消息角色" disabled={disabled} value={role}
        onChange={e=>setDraft({...draft,role:e.target.value})}>{roles.map(r=><option key={r} value={r}>{roleName(r)}</option>)}</select>}
      <MessageContent message={draft} label="消息正文" disabled={disabled} change={setDraft}/>
      {Object.keys(rest).length||content==null?<pre tabIndex={0}>{display(content==null?draft:rest)}</pre>:null}
    </div>
    <footer>
      {remove&&!locked?<button className="text-button" disabled={disabled} onClick={remove}><Trash2 size={14}/>删除消息</button>:null}
      <button className="secondary" onClick={close}>{draft===message?'关闭':'取消'}</button>
      {draft!==message?<button className="primary" disabled={disabled} onClick={()=>save(draft)}>应用</button>:null}
    </footer>
  </Dialog>
}

function ToolDefinitions({body}:{body:Parameters}){
  const [open,setOpen]=useState(false)
  const tools=[body.tools,body.functions].flatMap(list=>Array.isArray(list)?list:[])
  if(!tools.length)return null
  return <div className="pg-context-group">
    <button className="pg-disclosure" aria-expanded={open} onClick={()=>setOpen(!open)}>
      <ChevronRight size={15}/>工具定义<span>{tools.length} 个</span>
    </button>
    {open?tools.map((tool,i)=><details key={i} className="pg-tool">
      <summary>{String(tool?.function?.name||tool?.name||tool?.type||'工具 '+(i+1))}</summary>
      <pre tabIndex={0}>{display(tool)}</pre>
    </details>):null}
  </div>
}

export default function MessageContext({body,disabled,update,focusLast,search}:{
  body:Parameters;disabled:boolean;update:(value:Parameters)=>void;focusLast:boolean;search:boolean
}){
  const {messages}=body
  const {instructions,history,turn}=useMemo(()=>messageGroups(messages),[messages])
  const [selected,setSelected]=useState<number>()
  const [query,setQuery]=useState('')
  const term=search?query.trim().toLowerCase():''
  const matches=useMemo(()=>term?messages.flatMap((m,i)=>JSON.stringify(m).toLowerCase().includes(term)?[i]:[]):[],[term,messages])
  const viewport=useRef<HTMLDivElement>(null)
  const target=useRef<number|null>(focusLast?messages.length-1:null)
  useLayoutEffect(()=>{
    if(target.current!=null){
      viewport.current?.querySelector<HTMLTextAreaElement>('[data-index="'+target.current+'"] textarea')?.focus()
      target.current=null
    }
  },[messages.length])
  const close=()=>setSelected(undefined)
  function patch(i:number,value:Message){
    const next=messages.slice()
    next[i]=value
    update({...body,messages:next})
  }
  function add(role:'user'|'system'){
    setQuery('')
    target.current=role==='system'?0:messages.length
    const next=messages.slice()
    next.splice(target.current,0,{role,content:''})
    update({...body,messages:next})
  }
  function entry(i:number){
    const message=messages[i]
    const title=roleName(message.role)
    if(!['system','developer','user'].includes(message.role)||!(typeof message.content==='string'||Array.isArray(message.content))){
      return <MessageRows key={i} indices={[i]} messages={messages} select={setSelected}/>
    }
    return <section className="pg-input" key={i} data-index={i}>
      <header><strong>{title}</strong><span>#{i+1}</span>
        <button className="icon-button" aria-label={'编辑消息 '+(i+1)} title="编辑消息" onClick={()=>setSelected(i)}><Pencil size={14}/></button>
      </header>
      <MessageContent message={message} label={'消息 '+(i+1)+' 正文'} disabled={disabled} change={value=>patch(i,value)}/>
    </section>
  }
  const list={messages,select:setSelected}
  const canAdd=!disabled&&messages.length<20000
  return <>
    {search?<div className="pg-message-bar">
      <div className="pg-search"><Search size={14}/><input type="search" autoFocus aria-label="搜索全部消息" value={query}
        onChange={e=>setQuery(e.target.value)} placeholder="搜索角色、正文或工具 ID"/></div>
      {term?<small>{matches.length} 条</small>:null}
    </div>:null}
    <div className="pg-messages" ref={viewport}>
      {term?matches.length?<MessageRows key={term} {...list} indices={matches}/>:<p className="empty">没有匹配的消息。</p>:<>
        {instructions.length?instructions.map(entry):<button className="text-button" disabled={!canAdd}
          onClick={()=>add('system')}><Plus size={14}/>系统提示</button>}
        {history.length?<MessageGroup label="历史上下文" indices={history} {...list}/>:null}
        {turn.length?entry(turn[0]):null}
        {turn.length>3?<MessageGroup label="本轮中间消息" indices={turn.slice(1,-1)} {...list}/>:turn.slice(1,-1).map(entry)}
        {turn.length>1?entry(turn[turn.length-1]):null}
        <ToolDefinitions body={body}/>
        <button className="text-button" disabled={!canAdd} onClick={()=>add('user')}><Plus size={14}/>添加消息</button>
      </>}
    </div>
    {selected!=null&&messages[selected]?<MessageDialog index={selected} message={messages[selected]} disabled={disabled} close={close}
      save={draft=>{patch(selected,draft);close()}}
      remove={messages.length>1?()=>{update({...body,messages:messages.filter((_,i)=>i!==selected)});close()}:undefined}/>:null}
  </>
}
