import {useEffect, useState} from 'react'
import {ArrowLeft, RefreshCw, Sparkles} from 'lucide-react'
import {api,post} from '../../api'
import {useWorkspace} from '../../workspace'
import DiagnosisModelField, {useDiagnosisModels} from '../tasks/DiagnosisModelField'
import {exclusions, improvementPath, type Preview, type ScopeRequest} from './improvements'
import ScopeTable from './ScopeTable'

function Range({preview}:{preview:Preview}) {
  const [view,setView]=useState<'agents'|'all'|'excluded'>(preview.included?'agents':'excluded')
  const human=preview.agents.reduce((sum,a)=>sum+a.human,0)
  const samples=preview.agents.reduce((sum,a)=>sum+a.sampled,0)
  const previous=preview.records.filter(r=>!r.reason && r.using_previous).length
  const earlier=preview.records.filter(r=>!r.reason && r.earlier_review).length
  const tasks=new Set(preview.records.filter(r=>!r.reason && r.task_id).map(r=>r.task_id))
  return <>
    <div className="imp-metrics">
      <div><span>已选轨迹</span><strong>{preview.total}</strong></div>
      <div><span>可纳入</span><strong>{preview.included}</strong></div>
      <div><span>Agent</span><strong>{preview.agents.length}</strong></div>
      <div><span>预计抽样</span><strong>{samples}</strong></div>
    </div>
    <div className="ws-segments imp-switch" role="group" aria-label="查看分析范围">
      <button type="button" className={view==='agents'?'active':''} aria-pressed={view==='agents'} onClick={()=>setView('agents')}>按 Agent</button>
      <button type="button" className={view==='all'?'active':''} aria-pressed={view==='all'} onClick={()=>setView('all')}>轨迹明细</button>
      <button type="button" className={view==='excluded'?'active':''} aria-pressed={view==='excluded'} onClick={()=>setView('excluded')}>未纳入 {preview.total-preview.included}</button>
    </div>
    {!preview.included?<p role="status" className="improvement-warning">暂无可用证据。请选择业务失败、已完成诊断且有可核对证据和 Agent 的轨迹。</p>:null}
    {view==='agents'?<>
      <div className="ws-table-frame ws-surface imp-agent-table">
        <div className="ws-table-scroll"><table><thead><tr><th>Agent</th><th>纳入</th><th>人工结论</th><th>AI 结论</th><th>抽样</th></tr></thead>
          <tbody>{preview.agents.map(g=><tr key={g.key}><td>{g.name}</td><td>{g.count}</td><td>{g.human}</td><td>{g.count-g.human}</td><td>{g.sampled}</td></tr>)}</tbody>
        </table></div>
      </div>
      {preview.included?<p className="muted">{tasks.size?'来源诊断任务 '+tasks.size+' 个 · ':''}人工结论 {human} 条 · AI 结论 {preview.included-human} 条。每个 Agent 最多抽样 12 条，优先覆盖不同问题。</p>:null}
      {previous||earlier?<p className="improvement-warning">{previous?`${previous} 条采用上次完成的诊断。`:''}{earlier?`${earlier} 条更早的诊断有人工结论，本次采用当前诊断。`:''}可在轨迹明细核对。</p>:null}
      {preview.total>preview.included?<div className="imp-exclusions">
        {Object.entries(preview.exclusions).map(([k,count])=><button type="button" key={k} onClick={()=>setView('excluded')}>{exclusions[k]??k} · {count}</button>)}
      </div>:null}
    </>:<ScopeTable key={view} initialFilter={view} rows={preview.records}/>}
  </>
}

export default function ImprovementCreate({selection,onCreated}:{
  selection?:{scope:ScopeRequest;back:string}; onCreated:()=>void
}) {
  const {busy,action,go}=useWorkspace()
  const [customName,setName]=useState<string|null>(null)
  const [today]=useState(()=>new Date().toLocaleDateString('sv-SE'))
  const [goal,setGoal]=useState(''), [language,setLanguage]=useState<'zh'|'en'>('zh')
  const [model,setModel]=useState('')
  const models=useDiagnosisModels(model,!!selection)
  const [preview,setPreview]=useState<Preview|null>(null)
  const [error,setError]=useState(''), [loadError,setLoadError]=useState('')
  const [reload,setReload]=useState(0)
  const body=JSON.stringify(selection?.scope)
  useEffect(()=>{
    if(!body)return
    const controller=new AbortController()
    setLoadError('');setPreview(null);setError('')
    api<Preview>('/improvement-tasks/preview',{method:'POST',headers:{'Content-Type':'application/json'},body,signal:controller.signal})
      .then(data=>{if(!controller.signal.aborted)setPreview(data)})
      .catch(err=>{if(!controller.signal.aborted)setLoadError(err.message)})
    return ()=>controller.abort()
  },[body,reload])
  if(!selection)return <div className="empty"><h1>请先选择轨迹</h1><a href="#/library?business=failed">前往轨迹库</a></div>
  const fromTask=!!selection.scope.source_run_id
  const origin=fromTask?preview?.records[0]?.task_name:preview?.agents.length===1?preview.agents[0].name:null
  const name=customName??((origin||'Agent').slice(0,74)+' 改进建议 · '+today)
  async function create() {
    if(!preview?.included || !models.selected || !name.trim())return
    const response=await action(()=>post<{id:string}>('/improvement-tasks',{
      ...selection?.scope, revision:preview.revision, name:name.trim(), goal:goal.trim(),
      model_connection_id:models.selected?.id, prompt_language:language,
    }),'改进建议任务已创建',setError)
    if(response){if(!fromTask)onCreated();go(improvementPath(response.id),true)}
  }
  return <>
    <div className="ws-heading"><div><h1>新建改进建议任务</h1>
      <p>{fromTask?'使用来源任务当时的业务结果和诊断。':'使用轨迹库当前可用的诊断结果。'}优先采用本次诊断的人工结论，已驳回的结果不纳入。</p></div>
      <a className="secondary" href={'#'+selection.back}><ArrowLeft size={15}/>返回调整选择</a>
    </div>
    <div className="imp-create">
      <section className="ws-surface imp-range">
        <header><h2>分析范围</h2><button type="button" className="text-button" disabled={busy||(!preview&&!loadError)} onClick={()=>setReload(v=>v+1)}><RefreshCw size={14}/>刷新范围</button></header>
        {loadError?<p role="alert" className="error-inline">{loadError}</p>:preview?<Range preview={preview}/>:<p role="status">正在核对诊断和证据…</p>}
      </section>
      <form className="ws-surface imp-settings" onSubmit={e=>{e.preventDefault();void create()}}>
        <div className="ws-content-scroll">
          <h2>任务配置</h2>
          <label>任务名称<input required value={name} maxLength={100} onChange={e=>setName(e.target.value)}/></label>
          <label>优化目标（可选）<textarea maxLength={1000} value={goal} rows={3} placeholder="例如，重点分析工具调用前的参数校验和异常恢复" onChange={e=>setGoal(e.target.value)}/></label>
          <DiagnosisModelField label="分析模型" options={models} onChange={setModel} disabled={busy}/>
          <fieldset><legend>提示词语言</legend>
            <label><input type="radio" name="language" checked={language==='zh'} onChange={()=>setLanguage('zh')}/>中文</label>
            <label><input type="radio" name="language" checked={language==='en'} onChange={()=>setLanguage('en')}/>English</label>
          </fieldset>
        </div>
        <footer>
          {error?<p className="error-inline" role="alert">{error}</p>:null}
          {preview?.included?<p className="muted">预计调用模型 {preview.agents.length} 次，重试可能增加调用。按组发送抽样轨迹的任务说明、验收偏差、诊断摘要、原文节选和优化目标。</p>:null}
          <button className="primary" disabled={busy||!preview?.included||!models.selected||models.loading||!!models.error||!name.trim()}>
            <Sparkles size={16}/>{busy?'正在提交…':'创建并生成建议'}</button>
        </footer>
      </form>
    </div>
  </>
}
