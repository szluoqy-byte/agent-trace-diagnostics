import {useEffect, useState} from 'react'
import {RefreshCw, Plus} from 'lucide-react'
import {api,post} from '../../api'
import {useResource, useWorkspace} from '../../workspace'
import DiagnosisModelField, {useDiagnosisModels} from '../tasks/DiagnosisModelField'
import {fullScope, improvementPath, type Preview, type Improvement, type ScopeRequest} from './improvements'
import OptionalText from '../../components/OptionalText'
import {copyName,displayTaskName,improvementName,taskKindNames} from '../tasks/taskNames'
import {PromptLanguage,TaskCreateHeader,TaskNameField,TaskSubmit} from '../tasks/TaskControls'
import TracePicker from '../traces/TracePicker'
import Range from './ScopeRange'
import {discoveryLink,adviceLink} from '../discovery/navigation'
import type {AnalysisTask} from '../../workspace'

function SelectDiscovery(){
  const {data,error}=useResource<AnalysisTask[]>('/tasks?kind=discovery')
  const tasks=data?.filter(t=>(!t.publication||t.publication==='current')&&['completed','partial'].includes(t.status)&&((t.repeated??0)+(t.singletons??0))>0)
  return <>
    <TaskCreateHeader kind="improvement" copy={false}/>
    <section className="ws-content-scroll ws-surface ws-form-section">
      <h2>选择已发现的问题</h2>
      <p className="muted">沿用共性挖掘的问题分组、影响范围和优先级。可以从问题详情为单个问题生成建议。</p>
      {error?<p role="alert">{error}</p>:!tasks?<p role="status">正在读取问题…</p>:
        !tasks.length?<div className="empty"><p>还没有可用的问题，请先选择 Agent 版本开始共性挖掘。</p>
          <a className="primary" href="#/issues">前往共性问题</a></div>:
          <table><thead><tr><th>共性挖掘任务</th><th>Agent / 版本</th><th>共性问题</th><th>单例</th><th>操作</th></tr></thead>
          <tbody>{tasks.map(t=><tr key={t.id}><td><a href={discoveryLink(t.id)}>{t.name}</a></td>
            <td>{t.agent_versions?.map(v=>v.name+' · '+(v.agent_version||'未标注')).join('、')||'未标注'}</td><td>{t.repeated}</td>
            <td>{t.singletons}</td><td><div className="ws-actions"><a href={discoveryLink(t.id)}>挑选单个问题</a>
            {t.status==='completed'?<a href={adviceLink(t.id)}>选择全部问题</a>:<span>部分归组未完成</span>}</div></td></tr>)}</tbody></table>}
    </section>
  </>
}

type Props={discovery?:string|null;issue?:string|null;source?:string|null;selection?:{scope:ScopeRequest;back:string};onCreated:()=>void}

export default function ImprovementCreate(props:Props) {
  const {source,discovery,issue}=props
  const {data,error}=useResource<Improvement>(source?'/improvement-tasks/'+encodeURIComponent(source):null)
  if(source&&!data)return <div className="empty">{error?<><p role="alert">{error}</p><a href="#/tasks">返回分析任务</a></>:'正在读取来源任务…'}</div>
  if(!source&&!discovery&&!props.selection)return <SelectDiscovery/>
  const selection=discovery?{scope:{discovery_id:discovery,...(issue?{issue_keys:[issue]}:{})},
    back:discoveryLink(discovery,issue??undefined).slice(1)}:props.selection
  if(data?.kind==='improvement'&&!data.snapshot.discovery_id)return <SelectDiscovery/>
  return <CreateForm {...props} selection={selection} original={data}/>
}

function copyScope(original:Improvement):ScopeRequest|undefined {
  const {records,source_task_id,source_run_id,discovery_id,issue_keys}=original.snapshot
  if(discovery_id)return {discovery_id,issue_keys}
  if(!records?.length)return
  return {trace_ids:records.map(row=>row.trace_id),source_task_id,source_run_id}
}

function CreateForm({original,selection,onCreated}:Props & {original:Improvement|null}) {
  const {busy,action,go}=useWorkspace()
  const [picker,setPicker]=useState(false)
  const [scope,setScope]=useState(()=>original?copyScope(original):selection?.scope)
  const [customName,setName]=useState<string|null>(null)
  const [goal,setGoal]=useState(original?.snapshot.goal??'')
  const path='/improvement-tasks'
  const [language,setLanguage]=useState<'zh'|'en'>(original?.config.prompt_language==='en'?'en':'zh')
  const [model,setModel]=useState(original?.config.model_connection_id??'')
  const models=useDiagnosisModels(model)
  const [preview,setPreview]=useState<Preview|null>(null)
  const [error,setError]=useState(''), [loadError,setLoadError]=useState('')
  const [reload,setReload]=useState(0)
  const body=JSON.stringify(scope)
  useEffect(()=>{
    if(!body)return
    const controller=new AbortController()
    setLoadError('');setPreview(null);setError('')
    api<Preview>(path+'/preview',{method:'POST',headers:{'Content-Type':'application/json'},body,signal:controller.signal})
      .then(data=>{if(!controller.signal.aborted)setPreview(data)})
      .catch(err=>{if(!controller.signal.aborted)setLoadError(err.message)})
    return ()=>controller.abort()
  },[body,reload,path])
  function choose(next:ScopeRequest){
    setPicker(false);setPreview(null);setScope(next);setReload(n=>n+1)
  }
  const fromTask=!!scope?.source_run_id
  const origin=fromTask?preview?.records[0]?.task_name:preview?.agents.length===1?preview.agents[0].name:null
  const subject=origin || preview?.records.find(row=>!row.reason)?.title
  const suggested=original?copyName(original.name,true):
    improvementName(preview?.issues?.length===1?preview.issues[0].label:preview?.discovery_name||subject)
  const name=customName?.trim()||suggested
  const human=preview?.agents.reduce((sum,a)=>sum+a.human,0)??0
  const ready=!!preview?.included&&!busy&&!models.loading&&!models.missing&&!models.error
  async function create(start:boolean) {
    if(!ready||!preview||!scope||(start&&!models.selected))return
    const response=await action(()=>post<{id:string}>(path,{
      ...scope, revision:preview.revision, name, goal:goal.trim(),
      model_connection_id:models.selected?.id, prompt_language:language, start,
    }),start?taskKindNames.improvement+'任务已创建':'草稿已保存，尚未启动分析',setError)
    if(response){if(selection?.scope.trace_ids&&!selection.scope.source_run_id)onCreated();go(improvementPath(response.id),true)}
  }
  return <>
    <TaskCreateHeader kind="improvement" copy={!!original} back={selection?'#'+selection.back:undefined}/>
    <div className="ws-create-layout">
      <div>
        <section className="ws-surface ws-form-section imp-range">
          <header><h2><span>1</span>分析范围</h2>
            {scope?<button type="button" className="text-button" disabled={busy||(!preview&&!loadError)} onClick={()=>setReload(v=>v+1)}><RefreshCw size={14}/>刷新范围</button>:null}
          </header>
          {original?<p className="ws-info" title={original.name}>复制自「{displayTaskName(original.name,true)}」，将重新核对证据，保留原报告。</p>:null}
          {!scope&&original?<p className="improvement-warning">历史报告未保存完整轨迹范围，请重新选择轨迹。</p>:null}
          {scope?.discovery_id?<><p className="muted">问题来自 <a href={discoveryLink(scope.discovery_id,scope.issue_keys?.[0])}>{preview?.discovery_name??taskKindNames.discovery}</a>。建议复用原分组和优先级，仅引用组内证据。</p>
          {preview?.issues?<div className="ws-table-frame ws-surface"><div className="ws-table-scroll"><table>
            <thead><tr><th>已发现的问题</th><th>Agent</th><th>关联轨迹</th></tr></thead>
            <tbody>{preview.issues.map(i=><tr key={i.key}>
              <td><a href={discoveryLink(scope.discovery_id!,i.key)}>{i.label}</a></td><td>{i.agent} · {i.agent_version||'未标注'}</td><td>{i.count} 条{i.count===1?' · 单例':''}</td></tr>)}</tbody>
          </table></div></div>:null}
          <p className="muted">每个 Agent 按优先级为前 10 个问题生成建议。可从问题详情单独选择其他问题。</p>
          </>:<><p className="muted">{fromTask?'使用来源轮次的诊断，排除业务判定或分析已经变化的轨迹。':scope?'使用当前可用的诊断，优先采用人工结论。':'选择已诊断的失败轨迹。优先采用人工结论，已驳回的诊断会排除。'}</p>
          <div className="ws-actions">
            <button type="button" className="secondary" disabled={busy} onClick={()=>setPicker(true)}><Plus size={15}/>{scope?'从轨迹库重新选择':'选择轨迹'}</button>
            {fromTask&&scope?.trace_ids?.length?<button className="text-button" disabled={busy}
              onClick={()=>choose({trace_ids:scope.trace_ids})}>相同轨迹改用最新诊断</button>:null}
          </div></>}
          {loadError?<p role="alert" className="error-inline">{loadError}</p>:preview?scope?.discovery_id?null:<Range preview={preview}/>:scope?<p role="status">正在核对诊断和证据…</p>:null}
        </section>
        <section className="ws-surface ws-form-section">
          <h2><span>2</span>分析配置</h2>
          <div className="ws-model-options">
            <div><DiagnosisModelField label="分析模型" options={models} onChange={setModel} disabled={busy}/></div>
            <PromptLanguage value={language} onChange={setLanguage}/>
          </div>
          <OptionalText label="优化目标" value={goal} onChange={setGoal} maxLength={1000} disabled={busy}
            placeholder="例如，重点检查工具调用前的参数校验和异常恢复"/>
        </section>
      </div>
      <aside className="ws-surface ws-start-summary">
        <TaskNameField custom={customName} suggested={suggested} onChange={setName}/>
        <dl>
          {preview?<>{preview.issues?<><dt>问题</dt><dd>{preview.issues.length} 个</dd></>:null}<dt>纳入 / 已选</dt><dd>{preview.included} / {preview.total} 条</dd>
            <dt>Agent</dt><dd>{preview.agents.length} 个</dd>
            <dt>人工 / AI 结论</dt><dd>{human} / {preview.included-human} 条</dd>
            {!fullScope(preview.version)?<><dt>预计抽样</dt><dd>{preview.agents.reduce((sum,a)=>sum+(a.sampled??0),0)} 条</dd></>:null}
          </>:null}
          <dt>分析模型</dt><dd>{models.loading?'加载中…':models.selected?.model??'未选择'}</dd>
          <dt>提示词语言</dt><dd>{language==='zh'?'中文':'English'}</dd>
        </dl>
        {!scope?<p className="muted">请先选择轨迹。</p>:preview?.included&&!fullScope(preview.version)?
          <p className="muted">预计调用模型 {preview.agents.length} 次，重试可能增加调用。</p>:null}
        {error?<p className="error-inline" role="alert">{error}</p>:null}
        <TaskSubmit ready={ready} canStart={!!models.selected} onCreate={create} label="创建并生成建议"/>
        <p className="ws-help">保存时固定证据。启动后发送所选问题、任务说明、业务分析、诊断或行为摘要、原文节选及优化目标。</p>
      </aside>
    </div>
    {picker?<TracePicker kind="improvement" onClose={()=>setPicker(false)} onConfirm={ids=>choose({trace_ids:ids})}/>:null}
  </>
}
