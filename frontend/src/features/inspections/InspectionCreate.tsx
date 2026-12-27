import {useEffect,useState} from 'react'
import {ListChecks, Plus, RefreshCw} from 'lucide-react'
import {api,post} from '../../api'
import {StandardDialog} from '../quality/QualityDialogs'
import {Badge,useResource,useWorkspace} from '../../workspace'
import {PromptLanguage,TaskCreateHeader,TaskNameField,TaskSubmit} from '../tasks/TaskControls'
import DiagnosisModelField,{useDiagnosisModels} from '../tasks/DiagnosisModelField'
import {copyName,diagnosisName,taskKindNames} from '../tasks/taskNames'
import TracePicker from '../traces/TracePicker'
import TraceOutcomeDialog from '../traces/TraceOutcomeDialog'
import {businessOutcomes,isAnalyzing} from '../traces/libraryState'
import {apiPath,inspectionPath,outcomeTarget,type InspectionPreview,type InspectionSource,type InspectionTask,type Selection} from './inspections'
import './inspection.css'

type Props={source:string|null;selection?:Selection;onCreated:()=>void}

export default function InspectionCreate(props:Props) {
  const {data,error}=useResource<InspectionTask>(props.source?apiPath(props.source):null)
  if(props.source&&!data)return <div className="empty">{error?<><p role="alert">{error}</p><a href="#/tasks">返回分析任务</a></>:'正在读取来源任务…'}</div>
  return <CreateForm {...props} original={data}/>
}

function CreateForm({selection,onCreated,original}:Props & {original:InspectionTask|null}) {
  const {action,busy,go}=useWorkspace()
  const [ids,setIds]=useState(()=>original?.items.map(row=>row.trace_id)??selection?.ids??[])
  const [picker,setPicker]=useState(false)
  const [editing,setEditing]=useState<InspectionSource>()
  const [standards,setStandards]=useState(false)
  const [custom,setName]=useState<string|null>(null)
  const [model,setModel]=useState(original?.model_connection_id??'')
  const [language,setLanguage]=useState<'zh'|'en'>(original?.prompt_language??'zh')
  const models=useDiagnosisModels(model)
  const [preview,setPreview]=useState<InspectionPreview>()
  const [reload,setReload]=useState(0)
  const [loadError,setLoadError]=useState('')
  const [error,setError]=useState('')
  useEffect(()=>{
    if(!ids.length)return
    const controller=new AbortController()
    api<InspectionPreview>('/inspection-tasks/preview',{method:'POST',headers:{'Content-Type':'application/json'},
      body:JSON.stringify({trace_ids:ids}),signal:controller.signal})
      .then(data=>{if(!controller.signal.aborted)setPreview(data)})
      .catch(e=>{if(!controller.signal.aborted)setLoadError(e.message)})
    return ()=>controller.abort()
  },[ids,reload])
  function refresh(next?:string[]) {
    setPreview(undefined);setError('');setLoadError('')
    if(next)setIds(next)
    setReload(n=>n+1)
  }
  const items=preview?.items??[]
  const included=items.filter(item=>!item.skipped)
  const agents=[...new Map(included.flatMap(item=>item.standard_agent&&!item.linear_error?
    [[item.standard_agent,{key:item.standard_agent,name:item.agent_name||'未命名 Agent'}] as const]:[])).values()]
  const skipped=items.length-included.length
  const suggested=original?copyName(original.name):(items.length?diagnosisName(items)+' · ':'')+taskKindNames.inspection
  const ready=!!included.length&&!busy&&!editing&&!models.loading
  async function create(start:boolean) {
    if(!ready||!preview||(start&&!models.selected))return
    setError('')
    const result=await action(()=>post<{id:string}>('/inspection-tasks',{
      name:custom?.trim()||suggested,trace_ids:ids,revision:preview.revision,start,
      model_connection_id:models.selected?.id,prompt_language:language,
    }),start?'结果质检任务已创建':'已保存结果质检草稿',setError)
    if(result){if(selection)onCreated();go(inspectionPath(result.id),true)}
  }
  return <>
    <TaskCreateHeader kind="inspection" copy={!!original} back={selection?'#'+selection.back:undefined}/>
    <div className="ws-create-layout">
      <div>
        <section className="ws-surface ws-form-section imp-range inspection-range">
          <header><h2><span>1</span>质检范围</h2>
            {ids.length>0?<button className="text-button" disabled={busy||(!preview&&!loadError)} onClick={()=>refresh()}>
              <RefreshCw size={14}/>刷新范围</button>:null}
          </header>
          <p>已填写业务结果分析或失败偏差说明的轨迹会自动跳过。只有成败标签或结果未知的轨迹也可以质检。</p>
          {original?<p className="ws-info">复制自「{original.name}」。将按轨迹库当前的业务分析重新确定质检范围。</p>:null}
          <div className="ws-actions">
            <button className="secondary" disabled={busy} onClick={()=>setPicker(true)}><Plus size={15}/>{ids.length?'重新选择轨迹':'选择轨迹'}</button>
            {agents.length?<button className="secondary" disabled={busy} onClick={()=>setStandards(true)}>验收标准</button>:null}
            {preview?<span className="muted">已选 {items.length} 条，待质检 {included.length} 条，跳过 {skipped} 条</span>:null}
          </div>
          {loadError?<p role="alert" className="error-inline">{loadError}</p>:ids.length&&!preview?<p role="status">正在检查业务分析…</p>:null}
          {preview?<>
            {!included.length?<p className="ws-info" role="status">所选轨迹均已有业务分析，无需结果质检。已确定成败的轨迹可从轨迹库发起轨迹诊断。</p>:null}
            <div className="ws-table-frame ws-surface">
              <div className="ws-table-scroll" tabIndex={0} role="region" aria-label="质检范围明细">
                <table><thead><tr><th>轨迹 / Agent</th><th>业务结果</th><th>质检安排</th><th>操作</th></tr></thead>
                  <tbody>{items.map(item=><tr key={item.trace_id}>
                    <td>{item.title}<small>{item.agent_name||'未识别 Agent'} · {item.agent_version||'未标注'}</small></td>
                    <td><Badge value={item.outcome}>{businessOutcomes[item.outcome]}</Badge></td>
                    <td>{item.skipped?<details><summary>跳过 · 已有业务分析</summary><p>{item.business_analysis}</p></details>:
                      item.linear_error?<span title={item.linear_error}>证据不足 · 不调用模型</span>:
                      item.acceptance_standard?<details><summary>待质检 · 验收标准 v{item.standard_revision}</summary>
                        <p>{item.acceptance_standard}</p></details>:<>待质检</>}</td>
                    <td><button className="text-button" disabled={busy||isAnalyzing(item.diagnosis)} onClick={()=>setEditing(item)}>
                      {item.outcome==='unknown'?'补充':'编辑'}业务结果</button></td>
                  </tr>)}</tbody>
                </table>
              </div>
            </div>
            <p className="muted">编辑会更新轨迹库中的业务记录。保存后重新核对本次范围。</p>
          </>:null}
        </section>
        <section className="ws-surface ws-form-section inspection-settings">
          <h2><span>2</span>质检配置</h2>
          <p className="ws-info"><ListChecks size={17}/>对照业务目标和实际交付，生成成败建议、分析与原文依据。采纳后写入轨迹库，可直接新建轨迹诊断。证据不足时列出待核实项。</p>
          <div className="ws-model-options">
            <div><DiagnosisModelField label="质检模型" options={models} onChange={setModel} disabled={busy}/></div>
            <PromptLanguage value={language} onChange={setLanguage}/>
          </div>
        </section>
      </div>
      <aside className="ws-surface ws-start-summary">
        <TaskNameField custom={custom} suggested={suggested} onChange={setName}/>
        <dl>
          <dt>待质检 / 已选</dt><dd>{included.length} / {items.length} 条</dd>
          <dt>已有分析，跳过</dt><dd>{skipped} 条</dd>
          <dt>质检模型</dt><dd>{models.loading?'加载中…':models.selected?.model??'未选择'}</dd>
          <dt>提示词语言</dt><dd>{language==='zh'?'中文':'English'}</dd>
        </dl>
        {error?<p role="alert" className="error-inline">{error}</p>:null}
        <TaskSubmit ready={ready} canStart={!!models.selected} onCreate={create} label="创建并开始质检"/>
        <p className="ws-help">预览和保存草稿不调用模型。启动后，质检模型会收到待检轨迹的任务要求、业务结果、执行记录节选及已配置的验收标准。已跳过的轨迹不会发送。</p>
      </aside>
    </div>
    {picker?<TracePicker kind="inspection" initialIds={ids} onClose={()=>setPicker(false)} onConfirm={next=>{setPicker(false);refresh(next)}}/>:null}
    {standards?<StandardDialog agents={agents} agent="all" onClose={()=>setStandards(false)} onSaved={()=>refresh()}/>:null}
    {editing?<TraceOutcomeDialog targets={[outcomeTarget(editing)]} onClose={()=>{setEditing(undefined);refresh()}}/>:null}
  </>
}
