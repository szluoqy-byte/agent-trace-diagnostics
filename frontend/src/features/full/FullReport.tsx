import {ArrowLeft,ArrowUpRight,Check,ChevronDown,Pause,Play,RefreshCw} from 'lucide-react'
import {post} from '../../api'
import Tabs from '../../components/Tabs'
import {Badge,useResource,useWorkspace} from '../../workspace'
import {fullLink,releaseLink,unversioned} from '../traces/versions'
import {diagnosisDepthLabel} from '../diagnosis/DiagnosisDepthField'
import StopTask from '../tasks/StopTask'
import {taskKindNames} from '../tasks/taskNames'
import {openChild,paths,useReportView} from './stageLinks'
import {DiagnosisResults,InspectionResults,IssueResults,Suggestions} from './StageResults'
import type {FullTask,Step} from './types'

const labels:Record<string,string>={pending:'未开始',running:'进行中',completed:'已完成',skipped:'已跳过',waiting:'等待确认',failed:'执行失败',cancelled:'已终止'}
const poll=(data:FullTask)=>data.status==='running'?2000:data.status==='waiting'?5000:0

function summary(s:Step,data:FullTask){
  if(s.status==='pending')return s.key!=='improvement'&&data.pauses.includes(s.key)?'结束后暂停确认':'自动执行'
  if(s.status==='skipped')return s.note
  const ready=s.status==='completed'||s.status==='waiting'
  const parts:string[]=[]
  if(s.key==='inspection'||s.key==='diagnosis'){
    const verb=s.key==='inspection'?'质检':'诊断'
    if(s.total)parts.push(s.status==='running'?(s.completed+s.failed)+' / '+s.total+' 条':verb+' '+s.completed+' 条')
    if(s.cancelled)parts.push('已终止 '+s.cancelled+' 条')
    if(s.adopted)parts.push('写回 '+s.adopted+' 条')
    if(s.eligible)parts.push('可写回 '+s.eligible+' 条')
    if(s.reused)parts.push('复用 '+s.reused+' 条')
    if(s.skipped)parts.push((s.key==='inspection'?'沿用 ':'跳过 ')+s.skipped+' 条')
  }else if(s.key==='discovery'){
    if(ready){
      const common=data.issues.filter(i=>i.member_count>1).length
      parts.push('共性问题 '+common+' 个','单例 '+(data.issues.length-common)+' 个')
    }else if(s.raw!=null)parts.push(s.raw+' 条原始轨迹',s.roots+' 条诊断证据')
  }else{
    parts.push('选中 '+data.selected.length+' 个问题')
    if(ready)parts.push(data.suggestions.length+' 条建议')
  }
  if(s.failed)parts.push('执行失败 '+s.failed+' 条')
  return parts.join(' · ')||labels[s.status]
}

function defaultStep(data:FullTask){
  if(data.steps[data.stage])return data.steps[data.stage]
  if(data.suggestions.length)return data.steps[3]
  if(data.issues.length)return data.steps[2]
  if(data.steps[1]?.status==='completed')return data.steps[1]
  return [...data.steps].reverse().find(step=>step.status==='completed')??data.steps[0]
}

function DetailLink({step}:{step:Step}){
  const [chosen,setChosen]=useReportView(step.key+'Child','')
  const child=step.children.find(c=>c.id===chosen)??step.children.find(c=>!c.reused)??step.children[0]
  if(!child)return null
  return <div className="full-destination">
    {step.children.length>1?<select aria-label="选择要跳转的子任务" value={child.id} onChange={e=>setChosen(e.target.value)}>
      {step.children.map((item,i)=><option value={item.id} key={item.id}>{i+1} · {item.reused?('复用 '+(item.name||'已有任务')):'本次任务'}</option>)}
    </select>:child.reused?<span>复用已有任务</span>:null}
    <a onClick={openChild} href={paths[step.key]+child.id}>跳转至详情<ArrowUpRight size={16} aria-hidden="true"/></a>
  </div>
}

function highlights(data:FullTask,step:Step){
  if(step.status==='pending')return ''
  switch(step.key){
    case 'inspection':{
      const details=step.assessments
      const flags=[details?.uncertain&&'证据不足 '+details.uncertain,details?.conflict&&'冲突 '+details.conflict,
        details?.changed&&'记录已变更 '+details.changed].filter(Boolean)
      const results=(data.stage===0?'原业务结果':'业务结果')+'　失败 '+(data.outcomes?.failed??0)+' · 成功 '+(data.outcomes?.succeeded??0)+' · 未知 '+(data.outcomes?.unknown??0)
      return [results,...flags].join(' · ')
    }
    case 'diagnosis':{
      const {failed=0,succeeded=0,unknown=0}=data.outcomes
      return ['业务失败 '+failed+' 条','业务成功 '+succeeded+' 条',unknown&&'结果未知 '+unknown+' 条，跳过诊断'].filter(Boolean).join(' · ')
    }
    case 'discovery':
      return step.raw!=null?step.raw+' 条原始轨迹 · '+step.roots+' 条诊断证据':''
    case 'improvement':
      return step.reused?'复用 '+step.reused+' 条建议':''
  }
}

export default function FullReport({id}:{id:string}){
  const {version,refresh}=useWorkspace()
  const {data,error}=useResource<FullTask>('/full-analyses/'+encodeURIComponent(id),version,poll)
  const [stage,select]=useReportView<string|null>('stage',null)
  const [selection,setSelection]=useReportView<string[]|null>('selection',null)
  if(!data)return error?<p role="alert">{error} <button className="secondary" onClick={refresh}>重试</button></p>:<p role="status">正在读取分析进度…</p>
  const current=defaultStep(data)
  const step=data.steps.find(s=>s.key===stage)??current
  const key=step.key
  const keys=selection??data.issues.slice(0,data.advice_limit).map(i=>i.issue_key)
  const follow=()=>select(null)
  const waiting=step.status==='waiting'
  const here=step===current
  return <>
    <div className="ws-heading">
      <div><h1>{data.name}</h1><p>{data.agent_name} · {data.agent_version||unversioned}　/　{data.count} 条轨迹　/　{data.model}　/　{diagnosisDepthLabel(data.diagnosis_mode,true)}</p></div>
      <div className="ws-actions">
        <a className="secondary" href="#/tasks"><ArrowLeft size={15}/>分析任务</a>
        <a className="secondary" href={releaseLink('library',data.agent,data.agent_version)}>版本轨迹</a>
        <StopTask task={data} full/>
        {data.status==='cancelled'&&<a className="primary" href={fullLink(data.agent,data.agent_version)}>重新发起分析</a>}
        {data.status==='completed'&&<a className="primary" href={releaseLink('quality',data.agent,data.agent_version)}>查看质量看板</a>}
      </div>
    </div>
    <div className="full-report">
      {error&&<p className="error-inline" role="alert">{error} <button className="text-button" onClick={refresh}>重试</button></p>}
      <section className="ws-surface full-timeline">
        <header><h2>阶段进度</h2><Badge value={data.status}>{labels[data.status]}</Badge>
          <span className="muted" role="status">{data.status==='running'?'任务在后台运行，可稍后回来查看。':
            data.status==='cancelled'?'已保留完成的结果，后续阶段不再执行。':
            data.status==='waiting'?taskKindNames[current.key]+'等待确认，关闭页面会保留进度。':''}</span>
          {!here&&data.status!=='completed'&&<button className="text-button" onClick={follow}>
            返回{taskKindNames[current.key]}{data.status==='waiting'?'确认':''}</button>}
        </header>
        <Tabs id="full" label="分析阶段" className="full-stages" active={key}
          onChange={next=>select(next===current.key&&data.status!=='completed'?null:next)}
          items={data.steps.map((s,i)=>({id:s.key,label:<>
            <span className={'full-stage '+s.status}>
              <span className="full-number" aria-hidden="true">{s.status==='completed'?<Check size={16}/>:s.status==='waiting'?<Pause size={14}/>:i+1}</span>
              <strong>{taskKindNames[s.key]}</strong><small>{s===current&&s.status==='pending'?'准备中':labels[s.status]}</small>
            </span>
            <span className="full-summary">{summary(s,data)}</span>
            <span className="full-switch">{s===step?'正在查看':s.status==='pending'||s.status==='skipped'?'查看说明':'查看详情'}<ChevronDown size={14}/></span>
            {s.status==='running'&&<progress aria-label={taskKindNames[s.key]+'进度'} max={s.total||1}
              value={i<2&&s.total?s.completed+s.failed:undefined}/>}
          </>}))}/>
      </section>
      <section key={key} className="ws-surface full-panel" role="tabpanel" id={'full-panel-'+key} aria-labelledby={'full-tab-'+key}>
        <header className="full-panel-heading">
          <h2>{taskKindNames[key]}</h2><span>{highlights(data,step)}</span>
          {key==='discovery'&&<a href={releaseLink('issues',data.agent,data.agent_version)}>查看版本共性问题</a>}
          <DetailLink step={step}/>
        </header>
        {step.failed>0&&step.status!=='failed'&&<p className="ws-warning">{step.failed} 条执行失败，已保留其他结果。{step.last_error}</p>}
        {step.status==='failed'&&<Retry data={data} follow={follow}/>}
        {waiting&&<Confirm data={data} keys={keys} follow={follow}/>}
        {step.status==='cancelled'&&!step.children.length?<p className="full-empty">任务已终止，此阶段未执行。</p>:
          step.status==='pending'?<p className="full-empty">{here?'正在准备'+taskKindNames[key]+'…':'等待前序阶段完成后启动'+taskKindNames[key]+'。'}</p>:
          step.status==='skipped'?<p className="full-empty">{step.note||'此阶段已跳过。'}</p>:
          key==='inspection'?<InspectionResults data={data} step={step}/>:
          key==='diagnosis'?<DiagnosisResults data={data} step={step}/>:
          key==='discovery'?<IssueResults data={data} step={step} keys={keys} setKeys={setSelection}/>:
          <Suggestions data={data} step={step}/>}
      </section>
    </div>
  </>
}

function Retry({data,follow}:{data:FullTask;follow:()=>void}){
  const {action,busy}=useWorkspace()
  return <div className="ws-warning ws-actions" role="alert"><strong>{taskKindNames[data.steps[data.stage].key]}未完成</strong>{data.error}
    {!data.restart_required&&<button disabled={busy} className="secondary" onClick={async()=>{
      if(await action(()=>post('/full-analyses/'+data.id+'/retry')))follow()
    }}><RefreshCw size={14}/>重试当前阶段</button>}
    <a href={fullLink(data.agent,data.agent_version)}>按最新范围重新分析</a></div>
}

function Confirm({data,keys,follow}:{data:FullTask;keys:string[];follow:()=>void}){
  const {action,busy}=useWorkspace()
  const step=data.steps[data.stage]
  const eligible=step.eligible??0
  async function resume(adopt=false){
    if(await action(()=>post('/full-analyses/'+data.id+'/continue',{
      stage:step.key,adopt,issue_keys:step.key==='discovery'?keys:undefined,
    })))follow()
  }
  return <div className="full-confirm">
    {step.key==='inspection'?<>
      <span>点轨迹可逐条核对。按现有记录继续时，未采纳的判定不会写回。</span>
      {eligible>0&&<button className="primary" disabled={busy} onClick={()=>void resume(true)}>采纳 {eligible} 条并继续</button>}
      <button className={eligible?'secondary':'primary'} disabled={busy} onClick={()=>void resume()}>按现有记录继续</button>
    </>:step.key==='diagnosis'?<>
      <span>可先复核根因。继续后按最新有效诊断和原始轨迹挖掘，已驳回的根因不参与归组。</span>
      <button className="primary" disabled={busy} onClick={()=>void resume()}><Play size={14}/>继续共性挖掘</button>
    </>:<>
      <span>选择需要改进的问题，最多 {data.advice_limit} 个。取消全部选择可跳过建议。</span>
      <button className="primary" disabled={busy} onClick={()=>void resume()}>{keys.length?'为 '+keys.length+' 个问题生成建议':'跳过建议并完成'}</button>
    </>}
  </div>
}
