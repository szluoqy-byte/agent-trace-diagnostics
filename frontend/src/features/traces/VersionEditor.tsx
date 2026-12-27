import {useId,useState} from 'react'
import {Dialog} from '../../components/Dialog'
import {api,post} from '../../api'
import {useWorkspace,type AgentOption,type ImportPreview} from '../../workspace'
import type {LibrarySelection} from './libraryState'
import {agentName,releaseValues,uniqueVersions,unversioned,type VersionTarget,type Versions} from './versions'
import TraceFilePicker from './TraceFilePicker'
import './versions.css'

type Editing={agents:AgentOption[];rows:VersionTarget[];values:Versions;onChange:(v:Versions)=>void;disabled:boolean}

function VersionInput({agents,rows,value,onChange,disabled,mixed=false}:{
  agents:AgentOption[];rows:VersionTarget[];value:string;onChange:(text:string)=>void;disabled:boolean;mixed?:boolean
}){
  const id=useId()
  const keys=new Set(rows.map(row=>row.agent))
  const options=uniqueVersions(agents.filter(a=>keys.has(a.key))).filter(Boolean)
  return <label className="version-entry">Agent 版本
    <input list={id} value={value} onChange={e=>onChange(e.target.value)} disabled={disabled} maxLength={80}
      placeholder={mixed?'多个版本，输入后统一修改':options.length?'选择已有版本或输入新版本':'例如 v1.2，留空为未标注'} autoComplete="off"/>
    <datalist id={id}>{options.map(v=><option key={v} value={v}/>)}</datalist>
  </label>
}

// The selection controls editing only. Confirming imports all valid rows, even unchecked ones.
export function ImportVersions({agents,rows,values,onChange,disabled}:Editing){
  const [selected,setSelected]=useState(()=>new Set(rows.filter(r=>!r.agent_version).map(r=>r.id)))
  const [expanded,setExpanded]=useState(rows.some(r=>!!r.agent_version))
  const targets=rows.filter(r=>selected.has(r.id))
  const current=(row:VersionTarget)=>values[row.id]??row.agent_version??''
  const versions=new Set(targets.map(current))
  const groups=new Map<string,{key:string;name:string;ids:string[]}>()
  for(const row of rows){
    const key=row.agent||'unknown'
    if(!groups.has(key))groups.set(key,{key,name:row.agent_name||'未识别 Agent',ids:[]})
    groups.get(key)!.ids.push(row.id)
  }
  const choices=[...groups.values()]
  const unidentified=groups.get('unknown')?.ids.length??0
  const all=targets.length===rows.length
  const unmarked=rows.filter(row=>!current(row).trim()).length
  return <div className="version-edit">
    <div className="version-toolbar">
      <VersionInput agents={agents} rows={targets} disabled={disabled||!targets.length} mixed={versions.size>1}
        value={versions.size===1?current(targets[0]):''} onChange={next=>onChange({...values,...Object.fromEntries(targets.map(r=>[r.id,next]))})}/>
      <span aria-live="polite">应用到{all?'全部 ': '已选 '}{targets.length} 条</span>
      <button type="button" className="text-button" aria-expanded={expanded} onClick={()=>setExpanded(!expanded)}>
        {expanded?'收起明细':'分别设置'}</button>
    </div>
    <p className="muted">共 {rows.length} 条轨迹，已识别 {choices.length-(unidentified?1:0)} 个 Agent。{unidentified?unidentified+' 条未识别 Agent。':''}{unmarked?unmarked+' 条未标注。':'全部已标注。'}
      {rows.some(r=>r.agent_version)?'已预填文件中明确上报的版本。':''}
      {expanded?'勾选只决定修改范围，全部轨迹都会导入。':'不同版本可分别勾选后填写。'}</p>
    {rows.some(r=>current(r).trim()===unversioned)?<p className="error-inline" role="alert">请用实际版本名替换「未标注」，不确定时留空。</p>:null}
    {expanded?<fieldset className="version-pick" disabled={disabled}>
      <div className="version-shortcuts">
        <button type="button" className="text-button" onClick={()=>setSelected(new Set(rows.map(r=>r.id)))}>全选</button>
        <button type="button" className="text-button" onClick={()=>setSelected(new Set())}>取消全选</button>
        {unmarked&&unmarked<rows.length?<button type="button" className="text-button"
          onClick={()=>setSelected(new Set(rows.filter(r=>!current(r).trim()).map(r=>r.id)))}>仅选未标注</button>:null}
        {choices.length>1?choices.map(g=><button type="button" className="text-button" key={g.key} title={g.name}
          onClick={()=>setSelected(new Set(g.ids))}>仅选 {agentName(choices,g.key)}（{g.ids.length}）</button>):null}
      </div>
      <div className="version-table">
        {rows.map((row,index)=><label key={row.id}>
          <input type="checkbox" aria-label={'设置版本 '+(index+1)+' '+row.title} checked={selected.has(row.id)}
            onChange={e=>{const next=new Set(selected);if(e.target.checked)next.add(row.id);else next.delete(row.id);setSelected(next)}}/>
          <span title={row.title}>{row.title}</span><span>{agentName(choices,row.agent||'unknown')}</span>
          <strong title={current(row)}>{current(row).trim()||unversioned}</strong>
        </label>)}
      </div>
    </fieldset>:null}
  </div>
}

export type Imported=LibrarySelection & {agent:string;agent_version:string;added?:boolean}
type ImportResult={trace_ids:string[];added:number;items:Imported[];outcome_conflicts?:string[];version_conflicts?:string[]}
export function TraceImportDialog({onClose,onImported,from}:{
  onClose:()=>void;onImported?:(items:Imported[],retained:number)=>void;from?:{name:string;version:string}
}){
  const {action,busy,notify}=useWorkspace()
  const [preview,setPreview]=useState<ImportPreview>()
  const [pending,setPending]=useState(false)
  const [error,setError]=useState('')
  const [values,setValues]=useState<Versions>({})
  const rows=[...new Map(preview?.rows.map(r=>[r.id,r])).values()]
  async function parse(files:File[]){
    setError('')
    setPending(true)
    const form=new FormData()
    files.forEach(file=>form.append('files',file))
    try{
      const data=await api<ImportPreview>('/import/preview',{method:'POST',body:form})
      const invalid=data.files.filter(f=>f.errors.length)
      if(invalid.length){setError(invalid.map(f=>f.name+' · '+f.errors.join(' ')).join('；'));return}
      if(data.rows.length>50||!data.rows.length){setError('每次可导入 1 至 50 条轨迹。');return}
      setPreview(data)
    }catch(e){setError((e as Error).message)}
    finally{setPending(false)}
  }
  async function confirm(){
    if(!preview||busy)return
    setError('')
    const result=await action(()=>post<ImportResult>('/import/confirm',{
      preview_id:preview.id,agent_versions:releaseValues(rows,values),
    }),undefined,setError)
    if(!result)return
    const retained=result.items.length-result.added
    const issues=[result.version_conflicts?.length&&result.version_conflicts.length+' 条版本不同',
      result.outcome_conflicts?.length&&result.outcome_conflicts.length+' 条业务结果或验收说明不同'].filter(Boolean)
    notify(['已导入 '+result.added+' 条轨迹',retained&&'复用 '+retained+' 条已有轨迹',
      issues.length&&issues.join('、')+'，已保留库中记录'].filter(Boolean).join('，'))
    onClose()
    onImported?.(result.items,retained)
  }

  return <Dialog title="导入轨迹" className={'trace-import-dialog'+(preview?' version-preview':'')}
    busy={busy||pending} onClose={onClose}>
    <div className="modal-body">
      {from?<p className="version-origin">正在查看 {from.name} · {from.version||unversioned}。请填写新轨迹实际运行的版本，重复轨迹沿用原记录。</p>:null}
      {preview?<><ImportVersions agents={preview.agents??[]} rows={rows} values={values} onChange={setValues} disabled={busy}/>
        {preview.duplicates?<p className="muted">文件内另有 {preview.duplicates} 条重复记录，使用同一版本。</p>:null}
        <p className="muted">已有轨迹保留原版本。可在轨迹库勾选后统一修改。</p></>:
        <TraceFilePicker target="library" pending={pending} onFiles={parse}/>}
      {error?<p className="error-inline" role="alert">{error}</p>:null}
    </div>
    {preview?<footer>
      <button type="button" className="text-button" disabled={busy} onClick={()=>{setValues({});setError('');setPreview(undefined)}}>重选文件</button>
      <button className="secondary" disabled={busy} onClick={onClose}>取消</button>
      <button className="primary" disabled={busy||Object.values(values).some(v=>v.trim()===unversioned)} onClick={()=>void confirm()}>确认导入 {rows.length} 条</button>
    </footer>:null}
  </Dialog>
}

export function EditVersion({rows,agents,onClose,onSaved,scope}:{
  scope?:string;
  rows:LibrarySelection[];agents:AgentOption[];onClose:()=>void;onSaved:(value:string)=>void
}){
  const {action,busy}=useWorkspace()
  const [error,setError]=useState('')
  const originals=new Set(rows.map(r=>r.agent_version||''))
  const [draft,setDraft]=useState(originals.size===1?rows[0].agent_version||'':'')
  const [clear,setClear]=useState(false)
  const value=clear?'':draft.trim()
  const valid=(clear||!!value)&&value!==unversioned&&rows.some(r=>(r.agent_version||'')!==value)
  async function save(){
    if(!valid)return
    const saved=await action(()=>api<{updated:number}>('/trace-library/agent-version',{
      method:'PATCH',headers:{'Content-Type':'application/json'},body:JSON.stringify({
        expected:releaseValues(rows,{}),agent_version:value,
      })}),'Agent 版本已更新',setError)
    if(saved)onSaved(value)
  }
  return <Dialog title="设置 Agent 版本" busy={busy} onClose={onClose} className="version-dialog">
    <form onSubmit={e=>{e.preventDefault();void save()}}>
      <div className="modal-body">
        {scope?<p>将统一修改「{scope}」下的全部 {rows.length} 条轨迹。</p>:
          <p>已选 {rows.length} 条轨迹，涉及 {new Set(rows.map(r=>r.agent)).size} 个 Agent。相同版本名在不同 Agent 下独立统计。</p>}
        <VersionInput agents={agents} rows={rows} value={draft} disabled={busy||clear} mixed={originals.size>1} onChange={setDraft}/>
        {value===unversioned?<p role="alert" className="error-inline">请填写实际版本名，或选择移除版本标注。</p>:null}
        {value&&agents.some(a=>rows.some(r=>r.agent===a.key&&r.agent_version!==value)&&a.versions.some(v=>v.name===value))?
          <p className="version-merge">所选 Agent 已有该版本。确认后，所选轨迹将与已有轨迹合并统计。</p>:null}
        {[...originals].some(Boolean)?<label className="version-clear"><input type="checkbox" disabled={busy}
          checked={clear} onChange={e=>setClear(e.target.checked)}/>移除版本标注</label>:null}
        <p className="muted">修改后保留质检和诊断记录。版本已变更的轨迹需要重新发现共性问题，原任务报告仍可查阅。</p>
        {error?<p role="alert" className="error-inline">{error}</p>:null}
      </div>
      <footer><button type="button" className="secondary" onClick={onClose} disabled={busy}>取消</button>
        <button className="primary" disabled={!valid||busy}>确认修改 {rows.length} 条</button></footer>
    </form>
  </Dialog>
}
