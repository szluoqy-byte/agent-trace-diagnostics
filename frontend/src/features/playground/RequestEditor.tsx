import {useLayoutEffect, useMemo, useRef, useState} from 'react'
import {ArrowLeft, CodeXml, Eye, FileCode, RotateCcw, Search} from 'lucide-react'
import MessageContext from './MessageContext'
import {display, type Parameters, type PlaygroundModel, type TraceInput} from './replayRequest'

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

export function ParametersForm({body,model,update}:{
  body:Parameters;model?:PlaygroundModel;update:(value:Parameters)=>void
}){
  const limit=body.max_completion_tokens!=null?'max_completion_tokens':'max_tokens'
  const defaults=model?.request_parameters??{}
  const fields=[
    {key:'temperature',title:'温度',step:'any',min:0,max:2},
    {key:'top_p',title:'核采样',step:'any',min:0,max:1},
    {key:limit,title:'输出 Token 上限',step:1,min:1,max:131072},
  ]
  const others=Object.keys(body).filter(key=>key!=='messages'&&!fields.some(f=>key===f.key))
  return <div className="modal-body pg-params">
    <p className="muted">留空沿用所选模型的配置。修改仅对当前请求生效。</p>
    {fields.map(({key,title,step,min,max})=>{
      const fallback=defaults[key]??(key===limit?2048:null)
      return <label key={key}><span>{title}<small>{key} · {min}–{max}</small></span>
        <input type="number" aria-label={key} min={min} max={max} step={step}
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

  </div>
}

export default function RequestEditor({text,body,parseError,disabled,seed,preview,source,change,openPacket,focusLast}:{
  text:string;body:Parameters|null;parseError:string;disabled:boolean;seed:string;preview?:()=>void;source:TraceInput|null
  change:(value:string)=>void;openPacket:()=>void;focusLast:boolean
}){
  const [advanced,setAdvanced]=useState(!body)
  const [search,setSearch]=useState(false)
  const json=advanced||!body
  const capture=source?.capture
  return <section className="ws-surface playground-panel" aria-label="调试请求">
    <div className="pg-panel-bar">
      {json?<button className="text-button" disabled={!body} onClick={()=>setAdvanced(false)}>
        <ArrowLeft size={15}/>返回消息</button>:<strong>提示词与上下文{body?<span className="pg-request-count"> {body.messages.length} 条消息</span>:null}</strong>}
      <div className="pg-links">
        {text!==seed?<button className="text-button" disabled={disabled} onClick={()=>change(seed)} title="还原请求"><RotateCcw size={14}/>还原</button>:null}
        {json?<button className="text-button" onClick={()=>body&&change(display(body))} disabled={!body||disabled}>格式化</button>:<>
          <button className="icon-button" title="搜索全部消息" aria-label="搜索消息" aria-pressed={search}
            onClick={()=>setSearch(!search)}><Search size={16}/></button>
          <button className="icon-button" title="高级编辑 JSON" aria-label="高级编辑 JSON" onClick={()=>setAdvanced(true)}><CodeXml size={17}/></button>
        </>}
        {capture?.request_packet?<button className="icon-button" title={capture.mode==='reconstructed'?'按本次调用快照重建 · 查看采集请求报文':'采集请求报文'} aria-label="采集请求报文" onClick={openPacket}><FileCode size={16}/></button>:null}
        <button className="icon-button" title="发送预览，不调用模型" aria-label="发送预览" disabled={!preview} onClick={preview}><Eye size={17}/></button>
      </div>
    </div>
    {parseError?<p role="alert" className="playground-panel-note error-inline">{parseError}</p>:null}
    <div className="pg-request-body">
      {!json&&body?<MessageContext body={body} disabled={disabled} focusLast={focusLast} search={search}
        update={value=>change(display(value))}/>:<JsonEditor text={text} disabled={disabled} change={change}/>}
    </div>
    {source&&(!capture||capture.mode!=='captured'||capture.unsupported.length>0)?<footer className="pg-panel-footer">
      {capture?.mode==='reconstructed'?<span>根据调用快照重建</span>:null}
      {capture?.mode==='partial'?<strong>采集不完整，请核对并补齐请求</strong>:!capture?
        source.parameters.messages.length?'仅带入可用输入，请核对':'未采集模型请求，请手动填写':null}
      {capture?.unsupported.length?<details><summary>未带入 {capture.unsupported.length} 个字段</summary>{capture.unsupported.join('、')}</details>:null}
    </footer>:null}
  </section>
}
