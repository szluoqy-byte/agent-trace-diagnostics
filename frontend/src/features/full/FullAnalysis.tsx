import {useEffect,useState} from 'react'
import {Play,RefreshCw} from 'lucide-react'
import {api,post} from '../../api'
import {useResource,useWorkspace,type AgentOption} from '../../workspace'
import {PromptLanguage,TaskCreateHeader,TaskNameField} from '../tasks/TaskControls'
import {copyName,taskKindNames} from '../tasks/taskNames'
import DiagnosisModelField,{useDiagnosisModels} from '../tasks/DiagnosisModelField'
import DiagnosisDepthField,{defaultDiagnosisLevel,diagnosisLevelFor} from '../diagnosis/DiagnosisDepthField'
import {agentName,releaseLink,unversioned} from '../traces/versions'
import FullReport from './FullReport'
import type {FullTask,Pause,Preview} from './types'
import './full.css'

const checks:Record<Pause,string>={
  inspection:'写回前核对业务结果和偏差说明',
  diagnosis:'挖掘前复核诊断，修正或排除错误根因',
  discovery:'生成建议前选择要改进的问题',
}

export default function FullAnalysis({id,params,onCreated}:{id:string;params:URLSearchParams;onCreated:()=>void}){
  return id==='new'?<Create params={params} onCreated={onCreated}/>:<FullReport id={id}/>
}

function Create({params,onCreated}:{params:URLSearchParams;onCreated:()=>void}){
  const {version,refresh}=useWorkspace()
  const source=params.get('source')
  const options=useResource<AgentOption[]>('/discovery-tasks/options',version)
  const copy=useResource<FullTask>(source?'/full-analyses/'+encodeURIComponent(source):null)
  if(options.error||copy.error)return <p role="alert">{options.error||copy.error} <button className="secondary" onClick={refresh}>重试</button></p>
  if(!options.data||source&&!copy.data)return <p role="status">正在读取 Agent 和版本…</p>
  return <Form agents={options.data.filter(a=>a.key!=='unknown')} params={params} original={copy.data} onCreated={onCreated}/>
}

function usePreview(agent:string,agent_version?:string){
  const {version}=useWorkspace()
  const request=agent&&agent_version!=null?JSON.stringify({agent,agent_version}):''
  const [loaded,setLoaded]=useState<{request:string;version:number;data?:Preview;error?:string}>()
  useEffect(()=>{
    if(!request)return
    const controller=new AbortController()
    api<Preview>('/full-analyses/preview',{method:'POST',headers:{'Content-Type':'application/json'},body:request,signal:controller.signal})
      .then(data=>{if(!controller.signal.aborted)setLoaded({request,version,data})})
      .catch(e=>{if(!controller.signal.aborted)setLoaded({request,version,error:e.message})})
    return ()=>controller.abort()
  },[request,version])
  return loaded?.request===request&&loaded.version===version?loaded:undefined
}

function Form({agents,params,original,onCreated}:{agents:AgentOption[];params:URLSearchParams;original:FullTask|null;onCreated:()=>void}){
  const {action,go,busy,refresh}=useWorkspace()
  const [key,setKey]=useState(params.get('agent')??original?.agent??(agents.length===1?agents[0].key:''))
  const [choice,setChoice]=useState<string|null>(params.get('agent_version')??original?.agent_version??null)
  const agent=agents.find(a=>a.key===key)
  const versions=agent?.versions??[]
  const release=versions.find(v=>v.name===choice)??(choice===null&&versions.length===1?versions[0]:null)
  const loaded=usePreview(key,release?.name)
  const data=loaded?.data
  const [name,setName]=useState<string|null>(original?copyName(original.name):null)
  const [pauses,setPauses]=useState<Pause[]>(original?.pauses??[])
  const [model,setModel]=useState(original?.model_connection_id??'')
  const models=useDiagnosisModels(model)
  const [language,setLanguage]=useState<'zh'|'en'>(original?.prompt_language??'zh')
  const [depth,setDepth]=useState(original?diagnosisLevelFor(original.diagnosis_mode):defaultDiagnosisLevel)
  const suggested=agent&&release?(agent.name+' · '+(release.name||unversioned)+' · 完整分析').slice(0,100):'完整分析'
  async function start(){
    if(!data||!models.selected||data.active_id||busy)return
    const task=await action(()=>post<{id:string}>('/full-analyses',{
      agent:data.agent,agent_version:data.agent_version,revision:data.revision,name:name?.trim()||suggested,
      model_connection_id:models.selected?.id,diagnosis_mode:depth,prompt_language:language,pauses,
    }))
    if(task){onCreated();go('/tasks/full/'+task.id,true)}
  }
  return <>
    <TaskCreateHeader kind="full" copy={!!original} back={params.has('agent')&&release?releaseLink('library',key,release.name):undefined}/>
    <div className="ws-create-layout full-create">
      <div>
        <section className="ws-surface ws-form-section">
          <header><h2><span>1</span>选择 Agent 和版本</h2>
            <button className="text-button" onClick={refresh} disabled={busy}><RefreshCw size={14}/>刷新范围</button></header>
          {!agents.length?<p>请先在<a href="#/library">轨迹库</a>导入包含 Agent 标识的轨迹。</p>:
          <div className="ws-field-grid">
            <label>Agent<select value={agent?.key??''} disabled={busy} onChange={e=>{setKey(e.target.value);setChoice(null)}}>
              <option value="">请选择 Agent</option>
              {agents.map(a=><option key={a.key} value={a.key}>{agentName(agents,a.key)} · {a.count} 条</option>)}
            </select></label>
            <label>Agent 版本<select value={release?'v'+release.name:''} disabled={!agent||busy} onChange={e=>setChoice(e.target.value.slice(1))}>
              <option value="" disabled>请选择版本</option>
              {versions.map(v=><option key={v.name} value={'v'+v.name}>{v.name||unversioned} · {v.count} 条</option>)}
            </select></label>
          </div>}
          <p className="full-note">{release?.name===''?'仅分析未标注版本的轨迹。如果包含多个版本，请先在轨迹库补充版本。':'分析该版本全部轨迹，包含此前入库的记录。启动后固定范围。'}
            {release&&<a href={releaseLink('library',key,release.name)}>查看版本轨迹</a>}</p>
          {loaded?.error&&<p role="alert" className="error-inline">{loaded.error}</p>}
        </section>
        <section className="ws-surface ws-form-section">
          <h2><span>2</span>在哪些阶段结束后暂停确认</h2>
          <div className="full-checks">{(Object.keys(checks) as Pause[]).map(k=>
            <label key={k}><input type="checkbox" checked={pauses.includes(k)} disabled={busy}
              onChange={e=>setPauses(e.target.checked?[...pauses,k]:pauses.filter(p=>p!==k))}/>
              <span><strong>{taskKindNames[k]}后</strong><small>{checks[k]}</small></span></label>)}</div>
          <p className="full-note">{pauses.length?'暂停后等待你继续，跳过的阶段不会暂停。':'默认自动执行到底。'}未暂停时自动写回证据充分且无冲突的质检判定，保留已有业务分析。共性问题优先，最多为 10 个问题生成建议。</p>
        </section>
        <section className="ws-surface ws-form-section">
          <h2><span>3</span>分析配置</h2>
          <DiagnosisDepthField value={depth} onChange={setDepth} disabled={busy}/>
          <div className="ws-model-options">
            <div><DiagnosisModelField label="分析模型" options={models} onChange={setModel} disabled={busy}/></div>
            <PromptLanguage value={language} onChange={setLanguage}/>
          </div>
        </section>
      </div>
      <aside className="ws-surface ws-start-summary">
        <TaskNameField custom={name} suggested={suggested} onChange={setName}/>
        <dl>
          <dt>版本轨迹</dt><dd>{data?data.count+' 条':release?'读取中…':'待选择'}</dd>
          {data&&<><dt>沿用业务分析</dt><dd>{data.assessed} 条</dd>
            <dt>需要质检</dt><dd>{data.count-data.assessed} 条</dd></>}
          <dt>执行方式</dt><dd>{pauses.length?pauses.length+' 处暂停':'全程自动'}</dd>
        </dl>
        <ol className="full-path">
          <li>结果质检<small>判断成败，补充偏差分析</small></li>
          <li>轨迹诊断<small>重新诊断，保留有效人工复核，跳过未知结果</small></li>
          <li>共性挖掘<small>结合原始轨迹和诊断证据</small></li>
          <li>改进建议<small>给出改进措施和验证方法</small></li>
        </ol>
        {data?.active_id?<><p>此版本已有完整分析。</p><a className="primary" href={'#/tasks/full/'+data.active_id}>打开已有任务</a></>:
          <button className="primary" disabled={busy||!data||!models.selected||!!models.error} onClick={()=>void start()}>
            <Play size={15}/>{busy?'正在启动…':'启动完整分析'}</button>}
      </aside>
    </div>
  </>
}
