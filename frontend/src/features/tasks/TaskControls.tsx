import {useEffect, useRef, type ReactNode} from 'react'
import {ArrowLeft, ChevronDown, Copy, Download} from 'lucide-react'
import DeleteRecord from '../../components/DeleteRecord'
import {useWorkspace} from '../../workspace'

type TaskKind='diagnosis'|'improvement'|'inspection'|'discovery'
const creationPaths={discovery:'#/issues/new',diagnosis:'#/tasks/new',improvement:'#/tasks/improvements/new',inspection:'#/tasks/inspections/new'}
const taskTitles={discovery:'共性问题发现任务',diagnosis:'诊断任务',improvement:'改进建议任务',inspection:'智能质检任务'}

export function TaskNameField({custom,suggested,onChange}:{
  custom:string|null; suggested:string; onChange:(name:string|null)=>void
}) {
  const {busy}=useWorkspace()
  return <label className="ws-task-name-field">任务名称
    <input value={custom??suggested} maxLength={100} placeholder={suggested} title={custom||suggested}
      disabled={busy} onChange={event=>onChange(event.target.value)}
      onBlur={()=>{if(!custom?.trim())onChange(null)}}/>
  </label>
}

export function CopyTask({kind,id,name}:{kind:TaskKind; id:string; name?:string}) {
  const base=creationPaths[kind]
  return <a className={name?'ws-copy':'secondary'} aria-label={name?'复制 '+name:undefined}
    href={base+'?source='+encodeURIComponent(id)}><Copy size={name?13:15}/>复制任务</a>
}

function MoreTaskActions({children}:{children:ReactNode}) {
  const menu=useRef<HTMLDetailsElement>(null)
  useEffect(()=>{
    const element=menu.current!
    function dismiss(event:Event) {
      if(element.open&&!element.contains(event.target as Node))element.open=false
    }
    document.addEventListener('pointerdown',dismiss)
    document.addEventListener('focusin',dismiss)
    return ()=>{
      document.removeEventListener('pointerdown',dismiss)
      document.removeEventListener('focusin',dismiss)
    }
  },[])
  return <details className="ws-task-more" ref={menu} onKeyDown={event=>{
    if(event.key==='Escape'&&!(event.target as HTMLElement).closest('dialog')){
      event.currentTarget.open=false
      event.currentTarget.querySelector('summary')?.focus()
    }
  }}>
    <summary className="secondary">更多<ChevronDown size={15} aria-hidden="true"/></summary>
    <div>{children}</div>
  </details>
}

export function TaskActions({kind,id,name,blocked,exportUrl,primary}:{
  kind:TaskKind;id:string;name:string;blocked?:string;exportUrl?:string;primary?:ReactNode
}) {
  const {go}=useWorkspace()
  const copy=<CopyTask kind={kind} id={id}/>
  const remove=<DeleteRecord id={id} name={name} kind={kind} blocked={blocked} onDeleted={()=>go('/tasks',true)}/>
  return <div className="ws-actions">
    {!primary&&copy}
    {exportUrl?<a className="secondary" href={exportUrl} download={kind==='improvement'||kind==='discovery'?kind+'-'+id+'.json':true}>
      <Download size={15}/>导出当前分析</a>:null}
    {primary?<MoreTaskActions>{copy}{remove}</MoreTaskActions>:remove}
    {primary}
  </div>
}

type Language='zh'|'en'
export function PromptLanguage({value,onChange}:{value:Language;onChange:(language:Language)=>void}) {
  return <fieldset className="ws-choice-group">
    <legend>提示词语言</legend>
    {(['zh','en'] as const).map(language=><label className="ws-radio" key={language}>
      <input type="radio" name="prompt-language" value={language} checked={value===language} onChange={()=>onChange(language)}/>
      <span>{language==='zh'?'中文':'English'}</span>
    </label>)}
  </fieldset>
}

export function TaskCreateHeader({kind,copy,back}:{
  kind:TaskKind; copy:boolean; back?:string
}) {
  return <div className="ws-heading">
      <h1>{copy?'复制':'新建'}{taskTitles[kind]}</h1>
      <a className="secondary" href={back??'#/tasks'} onClick={event=>{
        if(back?.startsWith('#/quality')){event.preventDefault();history.back()}
      }}><ArrowLeft size={15}/>{back?.startsWith('#/quality')?'返回质量跟踪':back?.startsWith('#/tasks/inspections/')?'返回智能质检':back?.startsWith('#/issues')?'返回共性问题':back?.startsWith('#/tasks/')?'返回诊断任务':back?'返回调整选择':'返回分析任务'}</a>
  </div>
}

export function TaskSubmit({ready,canStart,onCreate,label}:{
  ready:boolean;canStart:boolean;onCreate:(start:boolean)=>Promise<void>;label:string
}) {
  const {busy}=useWorkspace()
  return <div className="ws-start-actions">
    <button className="primary" disabled={!ready||busy||!canStart} onClick={()=>void onCreate(true)}>{busy?'正在提交…':label}</button>
    <button className="secondary" disabled={!ready||busy} onClick={()=>void onCreate(false)}>保存草稿</button>
  </div>
}
