import type {ReactNode} from 'react'
import StopTask,{type TaskTarget} from './StopTask'
import ActionMenu from '../../components/ActionMenu'
import {Workflow, ArrowLeft, Copy, Download, ListChecks, Plus, ScanSearch, Sparkles, Lightbulb} from 'lucide-react'
import DeleteRecord from '../../components/DeleteRecord'
import {useWorkspace} from '../../workspace'
import {taskKindNames,taskKinds,type TaskKind} from './taskNames'

const creationPaths={full:'#/tasks/full/new',discovery:'#/issues/new',diagnosis:'#/tasks/new',improvement:'#/tasks/improvements/new',inspection:'#/tasks/inspections/new'}
const taskIcons={full:Workflow,inspection:ListChecks,diagnosis:ScanSearch,discovery:Sparkles,improvement:Lightbulb}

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
  return <a aria-label={name?'复制 '+name:undefined}
    href={base+'?source='+encodeURIComponent(id)}><Copy size={15}/>复制任务</a>
}

type SelectionActions=Record<Exclude<TaskKind,'full'|'improvement'|'discovery'>,()=>void>

export function NewTask({fromSelection,diagnosisBlock,disabled}:{
  fromSelection?:SelectionActions;diagnosisBlock?:string;disabled?:boolean
}){
  return <ActionMenu label="新建任务" primary disabled={disabled} caption={<><Plus size={16}/>新建任务</>}>
    {taskKinds.map(kind=>{
      const label=taskKindNames[kind],Icon=taskIcons[kind]
      if(!fromSelection)return <a key={kind} href={creationPaths[kind]}><Icon size={16}/>{label}</a>
      if(kind==='full'||kind==='improvement'||kind==='discovery')return null
      const reason=kind==='diagnosis'?diagnosisBlock:undefined
      return <button key={kind} type="button" onClick={fromSelection[kind]} disabled={disabled||!!reason}
        aria-label={label} aria-description={reason}>
        <Icon size={16}/><span>{label}{reason?<small>{reason}</small>:null}</span>
      </button>
    })}
  </ActionMenu>
}

export function TaskActions({kind,task,blocked,exportUrl,primary}:{
  kind:TaskKind;task:TaskTarget;blocked?:string;exportUrl?:string;primary?:ReactNode
}) {
  const {go}=useWorkspace()
  const {id,name}=task
  return <div className="ws-actions">
    {primary}
    <StopTask task={task}/>
    <ActionMenu label="更多任务操作" caption="更多">
      <CopyTask kind={kind} id={id}/>
      {exportUrl?<a href={exportUrl} download={kind==='improvement'||kind==='discovery'?kind+'-'+id+'.json':true}>
        <Download size={15}/>导出当前分析</a>:null}
      <DeleteRecord id={id} name={name} kind={kind} blocked={blocked} onDeleted={()=>go('/tasks',true)}/>
    </ActionMenu>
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

function backLabel(back?:string) {
  if(!back)return '返回分析任务'
  if(back.startsWith('#/quality'))return '返回质量看板'
  if(back.startsWith('#/tasks/inspections/'))return '返回'+taskKindNames.inspection
  if(back.startsWith('#/tasks/'))return '返回'+taskKindNames.diagnosis
  if(back.startsWith('#/issues/'))return '返回'+taskKindNames.discovery
  if(back.startsWith('#/issues'))return '返回共性问题'
  return '返回调整选择'
}

export function TaskCreateHeader({kind,copy,back}:{
  kind:TaskKind; copy:boolean; back?:string
}) {
  return <div className="ws-heading">
      <h1>{copy?'复制':'新建'}{taskKindNames[kind]}任务</h1>
      <a className="secondary" href={back??'#/tasks'} onClick={event=>{
        if(back?.startsWith('#/quality')){event.preventDefault();history.back()}
      }}><ArrowLeft size={15}/>{backLabel(back)}</a>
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
