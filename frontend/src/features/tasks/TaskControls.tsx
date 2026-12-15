import {ArrowLeft, Copy, Download} from 'lucide-react'
import DeleteRecord from '../../components/DeleteRecord'
import {useWorkspace} from '../../workspace'

type TaskKind='diagnosis'|'improvement'

export function copyName(name:string) {
  return name.slice(0,95)+' · 副本'
}

export function CopyTask({kind,id,name}:{kind:TaskKind; id:string; name?:string}) {
  const base=kind==='improvement'?'#/tasks/improvements/new':'#/tasks/new'
  return <a className={name?'ws-copy':'secondary'} aria-label={name?'复制 '+name:undefined}
    href={base+'?source='+encodeURIComponent(id)}><Copy size={name?13:15}/>复制任务</a>
}

export function TaskActions({kind,id,name,blocked,exportUrl}:{kind:TaskKind;id:string;name:string;blocked?:string;exportUrl?:string}) {
  const {go}=useWorkspace()
  return <div className="ws-actions">
    <CopyTask kind={kind} id={id}/>
    {exportUrl?<a className="secondary" href={exportUrl} download={kind==='improvement'?'improvement-'+id+'.json':true}>
      <Download size={15}/>导出当前分析</a>:null}
    <DeleteRecord id={id} name={name} kind={kind} blocked={blocked} onDeleted={()=>go('/tasks',true)}/>
  </div>
}

type Language='zh'|'en'
export function PromptLanguage({value,onChange}:{value:Language;onChange:(language:Language)=>void}) {
  return <fieldset className="ws-choice-group">
    <legend>提示词语言</legend>
    {(['zh','en'] as const).map(language=><label className="ws-radio" key={language}>
      <input type="radio" name="prompt-language" value={language} checked={value===language} onChange={()=>onChange(language)}/>
      <span>{language==='zh'?'中文':'English'}<small>{language==='zh'?'使用中文提示词，保留 Agent、API 等通用术语。':'使用英文提示词。'}</small></span>
    </label>)}
  </fieldset>
}

export function TaskCreateHeader({kind,copy,back,description}:{
  kind:TaskKind; copy:boolean; back?:string; description:string
}) {
  const diagnosis=kind==='diagnosis'
  return <>
    <div className="ws-breadcrumb"><a href="#/tasks">分析任务</a><span>/</span><span>{diagnosis?'轨迹诊断':'改进建议'}</span></div>
    <div className="ws-heading">
      <div><h1>{copy?'复制':'新建'}{diagnosis?'诊断任务':'改进建议任务'}</h1><p>{description}</p></div>
      <a className="secondary" href={back??'#/tasks'}><ArrowLeft size={15}/>{back?'返回调整选择':'返回分析任务'}</a>
    </div>
  </>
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
