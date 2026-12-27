import {copyName,diagnosisName,displayTaskName} from './taskNames'
import {PromptLanguage,TaskCreateHeader,TaskNameField,TaskSubmit} from './TaskControls'
import DiagnosisDepthField, {defaultDiagnosisLevel, diagnosisDepthLabel, diagnosisLevelFor} from '../diagnosis/DiagnosisDepthField'
import DiagnosisModelField, {useDiagnosisModels} from './DiagnosisModelField'
import type {DiagnosisLevel} from '../../types'
import {useEffect,useRef,useState} from 'react'
import {FileCheck} from 'lucide-react'
import {ImportVersions} from '../traces/VersionEditor'
import {releaseValues,unversioned,type Versions} from '../traces/versions'
import TraceFilePicker from '../traces/TraceFilePicker'
import {uiText} from '../../branding'
import {api,post} from '../../api'
import {isAnalyzing} from '../traces/libraryState'
import OutcomeDeviationField from '../traces/OutcomeDeviationField'
import type {LibrarySelection} from '../traces/libraryState'
import {useTrajectoryFormats,useResource,useWorkspace} from '../../workspace'
import type {AnalysisTask,ImportPreview} from '../../workspace'

type Props={source:string|null;library?:{items:LibrarySelection[];back:string;inspectionId?:string;onCreated?:()=>void}}

export default function TaskCreate(props:Props){
  const {data:original,error}=useResource<AnalysisTask>(props.source?`/tasks/${props.source}`:null)
  if(props.source&&!original)return <div className="empty">
    {error?<><p className="error-inline" role="alert">{error}</p><a href="#/tasks">返回分析任务</a></>:'正在读取来源任务…'}
  </div>
  return <CreateForm {...props} original={original}/>
}

function CreateForm({source,library,original}:Props & {original:AnalysisTask|null}){
  const {formatLabel,uploadDescription} = useTrajectoryFormats()
  const {busy,action,go}=useWorkspace()
  const savedModel=original?.runs?.[0]?.config.model_connection_id
  const [customName,setName]=useState<string|null>(null)
  const [promptLanguage,setPromptLanguage]=useState<'en'|'zh'>(original?original.prompt_language??'en':'zh')
  const [diagnosisMode,setDiagnosisMode]=useState<DiagnosisLevel>(original?diagnosisLevelFor(original.diagnosis_mode):defaultDiagnosisLevel)
  const [modelId,setModelId]=useState(original?.model_connection_id??(typeof savedModel==='string'?savedModel:''))
  const models=useDiagnosisModels(modelId)
  const canStart=!!models.selected&&!models.error
  const [versions,setVersions]=useState<Versions>({})
  const [files,setFiles]=useState<File[]>([]),[preview,setPreview]=useState<ImportPreview|null>(null),[excluded,setExcluded]=useState<string[]>([])
  const [fallback,setFallback]=useState(''),[parsing,setParsing]=useState(false),[error,setError]=useState('')
  const [deviation,setDeviation]=useState('')
  const [submitError,setSubmitError]=useState('')
  const generation=useRef(0)
  useEffect(()=>()=>{generation.current++},[])
  async function parse(next:File[], nextExcluded:string[]) {
    setSubmitError('')
    if(!next.length){
      setFiles([]);setPreview(null);setVersions({});setExcluded([]);setFallback('');setDeviation('');setError('')
      return
    }
    const id=++generation.current
    setParsing(true)
    setError('')
    try {
      const form=new FormData()
      next.forEach(file=>form.append('files',file))
      const data=await api<ImportPreview>('/import/preview',{method:'POST',body:form})
      if(id!==generation.current)return
      setFiles(next)
      setPreview(data)
      setExcluded(nextExcluded)
      if(!files.length)setFallback('')
    } catch(e) {
      if(id===generation.current)setError((e as Error).message)
    } finally {
      if(id===generation.current)setParsing(false)
    }
  }
  function removeFile(id:string) {
    const index=Number(id)
    const remaining=files.filter((_,i)=>i!==index)
    const remapped=excluded.filter(key=>Number(key)!==index).map(key=>String(Number(key)-(Number(key)>index?1:0)))
    void parse(remaining,remapped)
  }
  const seen=new Set<string>()
  const included=preview?.files.filter(f=>!excluded.includes(f.id))??[]
  const includedRows=(preview?.rows??[]).filter(r=>!excluded.includes(r.file_id))
  const rows=includedRows.filter(r=>{const key=r.outcome==='unknown'&&fallback?r.fingerprints[fallback]||r.id:r.id;if(seen.has(key))return false;seen.add(key);return true})
  const unknown=rows.filter(r=>r.outcome==='unknown'&&!fallback).length
  const hasUnknown=includedRows.some(row=>row.outcome==='unknown')
  const invalid=included.filter(f=>f.errors.length).length
  const total=library?library.items.length:source?original?.input_count??0:rows.length
  const libraryUnknown = library?.items.some(row => row.outcome === 'unknown')
  const libraryRunning = library?.items.some(row => isAnalyzing(row.diagnosis))
  const suggested=original?copyName(original.name):diagnosisName(library?.items??rows,included)
  const name=customName?.trim()||suggested
  const valid=total>0&&!rows.some(r=>versions[r.id]?.trim()===unversioned)&&!unknown&&!libraryUnknown&&!invalid&&!parsing&&!models.loading&&!models.missing&&!models.error
  const failed=library?library.items.filter(r=>r.outcome==='failed').length:source?original?.counts.business_failed??0:rows.filter(r=>r.outcome==='failed'||r.outcome==='unknown'&&fallback==='failed').length
  const succeeded=library?library.items.filter(r=>r.outcome==='succeeded').length:source?original?.counts.business_succeeded??0:rows.filter(r=>r.outcome==='succeeded'||r.outcome==='unknown'&&fallback==='succeeded').length
  async function create(start:boolean){
    if(!valid||busy||(start&&(!canStart||libraryRunning)))return
    setSubmitError('')
    const note = hasUnknown && fallback === 'failed' ? deviation.trim() : ''
    const inputs=library?{trace_ids:library.items.map(row=>row.id),reject_active:true}:source?{source_task_id:source}:{preview_id:preview!.id,...(Object.keys(versions).length?{agent_versions:releaseValues(rows,versions)}:{}),excluded_files:excluded,unknown_outcome:fallback,...(note ? {unknown_outcome_deviation:note} : {})}
    const result=await action(()=>post<{task_id:string;run_id:string|null}>('/tasks',{name,prompt_language:promptLanguage,diagnosis_mode:diagnosisMode,model_connection_id:models.selected?.id,
      ...inputs,...(library?.inspectionId?{inspection_task_id:library.inspectionId}:{}),start}),
      start?'任务已创建，轨迹已加入分析队列':'草稿已保存，尚未启动诊断',setSubmitError)
    if(result){library?.onCreated?.();go(`/tasks/${result.task_id}${result.run_id?'?run='+result.run_id:''}`)}
  }
  const successOnly=total>0&&total===succeeded
  const missing=total-failed-succeeded
  const outcomes=[failed&&`失败 ${failed} 条`,succeeded&&`成功 ${succeeded} 条`,missing>0&&`待补充 ${missing} 条`]
    .filter(Boolean).join(' · ')
  const issue=parsing?'正在校验文件…':invalid?'请修正或排除有错误的文件。':
    !total?'请先选择轨迹。':unknown||libraryUnknown?'请补齐未知业务结果。':
    libraryRunning?'部分轨迹正在分析，请调整选择。':!models.loading&&!canStart?'选择可用模型后才能启动分析。':''
  return <>
    <TaskCreateHeader kind="diagnosis" copy={!!source} back={library?.back}/>
    <div className="ws-create-layout">
      <div>
        <section className="ws-surface ws-form-section">
          <header className="ws-range-heading">
            <h2><span>1</span>分析范围</h2>
            {!library?<a href={source?'#/tasks/new':'#/library'}>{source?'上传新文件':'从轨迹库选择'}</a>:null}
          </header>
          {library?.inspectionId?<p className="ws-info"><FileCheck size={17}/>已带入质检采纳的业务结果。
            {failed>0?'失败偏差分析将作为根因诊断的验收依据。':''}{succeeded>0?'成功轨迹进入过程质量评估。':''}</p>:null}
          {library ? total?<details className="library-inputs" open={total<=5}>
            <summary>已选 {total} 条轨迹</summary>
            <ul>{library.items.map(row=><li key={row.id}><span>{row.title}</span>
              <span className="muted">{[row.agent_name,row.agent_version,formatLabel(row.input_format??'')].filter(Boolean).join(' · ')}</span>
              <span>{row.outcome==='failed'?'业务失败':row.outcome==='succeeded'?'业务成功':'结果未知'}</span>
            </li>)}</ul>
          </details>:<p className="muted">返回轨迹库重新选择轨迹。</p>
          :original?
            <div className="ws-info"><FileCheck size={18}/><span title={original.name}>沿用「{displayTaskName(original.name)}」的轨迹，分析结果独立保存。</span></div>:<>
            <TraceFilePicker target="task" pending={parsing} disabled={busy} hasFiles={!!files.length}
              onFiles={next=>void parse([...files,...next],excluded)}/>
            <details className="ws-format-help">
              <summary>查看支持的格式</summary><p>支持 {uploadDescription}。可混合上传。</p>
            </details>
            {error?<p role="alert" className="error-inline">{error}</p>:null}
            {preview?<><div className="ws-preview-summary" role="status">
              <span><b>{total}</b> 条有效轨迹</span>
              {includedRows.length>rows.length?<span>已跳过 {includedRows.length-rows.length} 条重复轨迹</span>:null}
              {unknown?<span className="ws-error">{unknown} 条结果未知</span>:null}
              {invalid?<span className="ws-error">{invalid} 个文件有错误</span>:null}
            </div>
            <div className="ws-table-scroll">
              <table className="ws-file-table">
                <thead><tr><th>文件及格式</th><th>识别条数</th><th>校验结果</th><th>操作</th></tr></thead>
                <tbody>{preview.files.map(f=>{
                  const skipped=excluded.includes(f.id)
                  const label=skipped?'重新加入':'排除文件'
                  return <tr key={f.id} className={skipped?'ws-excluded':''}>
                    <td>{f.name}<small>{f.formats.map(formatLabel).join('、')}</small></td>
                    <td>{f.count} 条</td>
                    <td>{skipped?'已排除':f.errors.length?<div className="ws-error">{uiText(f.errors[0])}</div>:<BadgeOk/>}</td>
                    <td>
                      <button type="button" className="text-button" aria-label={label+' '+f.name} disabled={parsing||busy}
                        onClick={()=>setExcluded(old=>skipped?old.filter(x=>x!==f.id):[...old,f.id])}>{label}</button>
                      <button type="button" className="text-button ws-remove-file" aria-label={'移除 '+f.name}
                        disabled={parsing||busy} onClick={()=>removeFile(f.id)}>移除</button>
                    </td>
                  </tr>
                })}</tbody>
              </table>
            </div>
            {rows.length?<ImportVersions key={preview.id+':'+excluded.join(',')} rows={rows} values={versions}
              agents={preview.agents??[]} onChange={setVersions} disabled={busy||parsing}/>:null}
            {hasUnknown?<>
              <label className="ws-outcome-label">补充缺失的业务结果
                <select value={fallback} onChange={e=>setFallback(e.target.value)}>
                  <option value="">请选择业务结果</option>
                  <option value="failed">将未知项标记为业务失败</option>
                  <option value="succeeded">将未知项标记为业务成功</option>
                </select>
              </label>
              {fallback==='failed'?<OutcomeDeviationField value={deviation} onChange={setDeviation}
                disabled={busy||parsing} shared={includedRows.filter(row=>row.outcome==='unknown').length>1}/>:null}
            </>:null}</>:null}
          </>}
        </section>
        <section className="ws-surface ws-form-section">
          <h2><span>2</span>分析配置</h2>
          {successOnly?<p className="ws-info">业务成功的轨迹将评估执行效率和异常恢复。</p>:
            <DiagnosisDepthField value={diagnosisMode} onChange={setDiagnosisMode} disabled={busy}/>}
          <div className="ws-model-options">
            <div><DiagnosisModelField options={models} onChange={setModelId} disabled={busy}/></div>
            <PromptLanguage value={promptLanguage} onChange={setPromptLanguage}/>
          </div>
        </section>
      </div>
      <aside className="ws-surface ws-start-summary">
        <TaskNameField custom={customName} suggested={suggested} onChange={setName}/>
        <dl>
          <dt>轨迹数量</dt><dd>{total} 条</dd>
          {total?<><dt>业务结果</dt><dd>{outcomes}</dd></>:null}
          {successOnly?<><dt>分析方式</dt><dd>过程质量评估</dd></>:<><dt>诊断等级</dt><dd>{diagnosisDepthLabel(diagnosisMode)}</dd></>}
          <dt>诊断模型</dt><dd>{models.loading?'加载中…':models.selected?.model??'未选择'}</dd>
          <dt>提示词语言</dt><dd>{promptLanguage==='zh'?'中文':'English'}</dd>
        </dl>
        {issue?<p className={invalid||unknown||libraryUnknown||libraryRunning?'ws-error':'muted'}>{issue}</p>:null}
        {submitError?<p className="error-inline" role="alert">{submitError}</p>:null}
        <TaskSubmit ready={valid} canStart={canStart&&!libraryRunning} onCreate={create} label="创建并开始分析"/>
        <p className="ws-help">启动后将向所选模型发送轨迹。保存草稿不会调用模型。</p>
      </aside>
    </div>
  </>
}
function BadgeOk(){return <span className="ws-badge completed">校验通过</span>}
