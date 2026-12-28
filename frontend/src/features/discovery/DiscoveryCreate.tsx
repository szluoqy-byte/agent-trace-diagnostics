import {useState} from 'react'
import {RefreshCw} from 'lucide-react'
import {post} from '../../api'
import {useResource,useWorkspace,type AgentOption} from '../../workspace'
import {PromptLanguage,TaskCreateHeader,TaskNameField,TaskSubmit} from '../tasks/TaskControls'
import DiagnosisModelField,{useDiagnosisModels} from '../tasks/DiagnosisModelField'
import {copyName} from '../tasks/taskNames'
import {agentName,releaseLink,unversioned} from '../traces/versions'
import type {Improvement} from '../improvements/improvements'
import Range from '../improvements/ScopeRange'
import {discoveryLink} from './navigation'
import {changes,planLabel,useDiscoveryPreview,type Request} from './release'
import './discovery.css'

export default function DiscoveryCreate({params}:{params:URLSearchParams}){
  const source=params.get('source'),task=params.get('task')
  const {version,refresh}=useWorkspace()
  const original=useResource<Improvement>(source?'/discovery-tasks/'+encodeURIComponent(source):null)
  const options=useResource<AgentOption[]>('/discovery-tasks/options'+(task?'?task='+encodeURIComponent(task):''),version)
  if(options.error||original.error)return <div className="empty"><p role="alert">{options.error||original.error}</p>
    <button className="secondary" onClick={refresh}>重试</button></div>
  if(!options.data||source&&!original.data)return <p role="status">正在读取 Agent 版本…</p>
  return <Form params={params} agents={options.data.filter(a=>a.key!=='unknown')} original={original.data}/>
}

function Form({params,agents,original}:{params:URLSearchParams;agents:AgentOption[];original:Improvement|null}){
  const {action,go,busy,refresh}=useWorkspace()
  const source=original?.snapshot.agents.length===1?original.snapshot.agents[0]:null
  const task=params.get('task')
  const [key,setKey]=useState(params.get('agent')??source?.tracking_agent??(agents.length===1?agents[0].key:''))
  const [choice,setChoice]=useState<string|null>(params.get('agent_version')??source?.agent_version??null)
  const selected=agents.find(a=>a.key===key)
  const versions=selected?.versions??[]
  const release=versions.find(v=>v.name===choice)??(choice===null&&versions.length===1?versions[0]:null)
  const mode=params.get('mode')==='rebuild'?'rebuild':params.get('mode')==='regroup'?'regroup':'update'
  const request:Request|undefined=release?{agent:key,agent_version:release.name,mode,
    ...(mode==='regroup'?{regroup_keys:params.getAll('issue')}:{})}:undefined
  const {preview,error:loadError}=useDiscoveryPreview(request)
  const [error,setError]=useState('')
  const [customName,setName]=useState<string|null>(null)
  const [language,setLanguage]=useState<'zh'|'en'>(original?.config.prompt_language==='en'?'en':'zh')
  const [model,setModel]=useState(original?.config.model_connection_id??'')
  const plan=preview?.plan,activity=preview?.activity
  const local=plan?.model_count===0
  const models=useDiagnosisModels(model,!local)
  const link=release?releaseLink('issues',key,release.name):'#/issues'
  const title=mode==='regroup'?'局部重新归组':mode==='rebuild'?'全量重建':'共性挖掘'
  const suggested=original?copyName(original.name,true):selected&&release?
    [selected.name.slice(0,36),release.name.slice(0,38)||unversioned,title].join(' · '):title
  const ready=!!plan?.affected&&!activity?.active_id&&!busy&&(local||!models.loading&&!models.error&&!models.missing)
  async function create(start:boolean){
    if(!request||!preview||!ready||start&&!local&&!models.selected)return
    const response=await action(()=>post<{id:string}>('/discovery-tasks',{...request,include_raw:true,revision:preview.revision,
      name:customName?.trim()||suggested,start,prompt_language:language,model_connection_id:models.selected?.id}),
      local?'已同步版本清单':start?'共性挖掘已提交':'已保存草稿',setError)
    if(response)go('/issues/'+response.id,true)
  }
  return <>
    <TaskCreateHeader kind="discovery" copy={!!original} back={task?'#/tasks/'+encodeURIComponent(task):params.has('agent')?link:undefined}/>
    <div className="ws-create-layout">
      <div>
        <section className="ws-surface ws-form-section imp-range">
          <header><h2><span>1</span>选择 Agent 和版本</h2>
            <button className="text-button" disabled={busy} onClick={()=>{setError('');refresh()}}><RefreshCw size={14}/>刷新范围</button>
          </header>
          <div className="ws-field-grid">
            <label>Agent<select value={selected?.key??''} disabled={busy||mode!=='update'} onChange={e=>{
              setKey(e.target.value);setChoice(null);setError('')
            }}>
              <option value="" disabled>请选择 Agent</option>
              {agents.map(a=><option value={a.key} key={a.key}>{agentName(agents,a.key)}</option>)}
            </select></label>
            <label>Agent 版本<select value={release?'v'+release.name:''} disabled={!selected||busy||mode!=='update'}
              onChange={e=>{setChoice(e.target.value.slice(1));setError('')}}>
              <option value="" disabled>请选择版本</option>
              {versions.map(v=><option key={v.name} value={'v'+v.name}>{v.name||unversioned}</option>)}
            </select></label>
          </div>
          {!agents.length?<p>暂无已识别的 Agent。<a href="#/library">前往轨迹库</a></p>:
          <p className="muted">{task?'此任务仅用于定位版本。':''}启动后分析原始轨迹。已有诊断的轨迹也会检查其他独立问题，重复证据合并，保留人工结论和业务判定。</p>}
          {release&&!release.name?<p className="improvement-warning">未标注版本的轨迹将一起分析。若来源版本不同，请先<a href={releaseLink('library',key,'')}>标注版本</a>。</p>:null}
          {loadError?<p role="alert" className="error-inline">{loadError} <a href={link}>查看版本清单</a></p>:
            preview&&plan?<>{mode!=='update'?<p className="ws-info">{mode==='rebuild'?'重新提取原始轨迹中的行为并与有效诊断一起归组，分组可能发生变化。':
              '重新判断所选问题的全部成员，可拆分或合并问题。'}先预览差异，确认发布后清单才会更新。</p>:null}
            {plan.affected?<p className="discovery-plan"><strong>{planLabel(plan)}</strong>{changes(plan)}</p>:null}
            <Range key={preview.revision} preview={preview}/>
            {!preview.included?<a href={releaseLink('quality',key,release!.name)}>查看业务结果与诊断进度</a>:null}
            </>:request?<p role="status">正在核对版本证据…</p>:null}
        </section>
        {plan?.model_count?<section className="ws-surface ws-form-section">
          <h2><span>2</span>分析配置</h2>
          <div className="ws-model-options">
            <div><DiagnosisModelField label="分析模型" options={models} onChange={setModel} disabled={busy}/></div>
            <PromptLanguage value={language} onChange={setLanguage}/>
          </div>
        </section>:null}
      </div>
      <aside className="ws-surface ws-start-summary">
        {plan?.affected?<TaskNameField custom={customName} suggested={suggested} onChange={setName}/>:<h2>{title}</h2>}
        {preview&&plan?<dl>
          <dt>业务失败</dt><dd>{preview.failed} / {preview.total} 条</dd>
          <dt>复用诊断</dt><dd>{plan.diagnosis_count??preview.included} 条</dd>
          <dt>本次读取原文</dt><dd>{plan.raw_pending??0} 条</dd>
          {plan.long_traces?<><dt>长轨迹分段</dt><dd>{plan.long_traces} 条，预计 {plan.planned_windows} 段</dd></>:null}
          <dt>沿用归组结果</dt><dd>{plan.retained} 条</dd>
          <dt>交给模型判断</dt><dd>{plan.model_count} 条</dd>
        </dl>:<p className="muted">请选择需要挖掘的 Agent 版本。</p>}
        {error?<p className="error-inline" role="alert">{error}</p>:null}
        {activity?.active_id?<a className="primary" href={discoveryLink(activity.active_id)}>正在挖掘，查看进度</a>:
          plan?.affected?local?<button className="primary" disabled={!ready} onClick={()=>void create(true)}>同步清单 · 不调用模型</button>:
          <TaskSubmit ready={ready} canStart={!!models.selected} onCreate={create}
            label={mode==='update'?planLabel(plan):'生成候选清单'}/>:
          plan?.base_id&&mode==='update'?<><p>已是最新，无需调用模型。</p><a className="primary" href={link}>查看共性问题</a></>:null}
        {plan?.model_count?<p className="ws-help">{plan.raw_pending?'本次从 '+plan.raw_pending+' 条轨迹提取行为'+(plan.supplement_pending?'，其中 '+plan.supplement_pending+' 条已有诊断':'')+'。向所选模型发送任务目标、业务分析、诊断摘要与步骤原文节选。':''}归组会使用诊断或行为摘要、原文证据和历史问题名称。跨轨迹合并前核对干预位置与恢复反例。</p>:null}
      </aside>
    </div>
  </>
}
