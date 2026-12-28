import {useState,type MouseEvent} from 'react'
import {ArrowLeft,Check,ChevronRight,Clock3,Pause,Play,RefreshCw} from 'lucide-react'
import {post} from '../../api'
import {Dialog} from '../../components/Dialog'
import {Badge,useResource,useWorkspace} from '../../workspace'
import {fullLink,releaseLink,unversioned} from '../traces/versions'
import {diagnosisDepthLabel} from '../diagnosis/DiagnosisDepthField'
import {taskKindNames} from '../tasks/taskNames'
import type {FullTask,Stage,Step} from './types'

const labels:Record<string,string>={pending:'未开始',running:'进行中',completed:'已完成',skipped:'已跳过',waiting:'等待确认',failed:'执行失败'}
const paths:Record<Stage,string>={inspection:'#/tasks/inspections/',diagnosis:'#/tasks/',discovery:'#/issues/',improvement:'#/tasks/improvements/'}
const poll=(data:FullTask)=>data.status==='running'?2000:data.status==='waiting'?5000:0

function openChild(event:MouseEvent<HTMLAnchorElement>){
  if(event.ctrlKey||event.metaKey||event.shiftKey||event.altKey)return
  event.preventDefault()
  history.pushState({fullBack:location.hash},'',event.currentTarget.href)
  window.dispatchEvent(new Event('hashchange'))
}

function summary(s:Step,data:FullTask){
  if(s.note)return s.note
  if(s.status==='pending')return s.key!=='improvement'&&data.pauses.includes(s.key)?'结束后暂停确认':'自动执行'
  const running=s.status==='running'
  const parts:string[]=[]
  if(s.key==='inspection'||s.key==='diagnosis'){
    if(s.total)parts.push(running?(s.completed+s.failed)+' / '+s.total+' 条':'完成 '+s.completed+' 条')
    if(s.skipped)parts.push((s.key==='inspection'?'沿用业务分析 ':'跳过 ')+s.skipped+' 条')
    if(s.reused)parts.push('复用 '+s.reused+' 条')
    if(s.adopted)parts.push('写回 '+s.adopted+' 条')
    if(s.assessments?.uncertain)parts.push('证据不足 '+s.assessments.uncertain+' 条')
    if(s.assessments?.conflict)parts.push('冲突 '+s.assessments.conflict+' 条')
    if(s.assessments?.changed)parts.push('记录已变更 '+s.assessments.changed+' 条')
  }else if(s.key==='discovery'){
    if(s.raw!=null)parts.push(s.raw+' 条原始轨迹',s.roots+' 条诊断证据')
    if(!running)parts.push(data.issues.length+' 个问题')
    if(s.reused)parts.push('沿用清单')
  }else{
    parts.push('选中 '+data.selected.length+' 个问题')
    if(!running)parts.push(data.suggestions.length+' 条建议')
    if(s.reused)parts.push('复用 '+s.reused+' 条')
  }
  if(s.failed)parts.push('失败 '+s.failed)
  return parts.join(' · ')||labels[s.status]
}

export default function FullReport({id}:{id:string}){
  const {version,refresh}=useWorkspace()
  const {data,error}=useResource<FullTask>('/full-analyses/'+encodeURIComponent(id),version,poll)
  if(!data)return error?<p role="alert">{error} <button className="secondary" onClick={refresh}>重试</button></p>:<p role="status">正在读取分析进度…</p>
  return <>
    <div className="ws-heading">
      <div><h1>{data.name}</h1><p>{data.agent_name} · {data.agent_version||unversioned}　/　{data.count} 条轨迹　/　{data.model}　/　{diagnosisDepthLabel(data.diagnosis_mode,true)}</p></div>
      <div className="ws-actions">
        <a className="secondary" href="#/tasks"><ArrowLeft size={15}/>分析任务</a>
        <a className="secondary" href={releaseLink('library',data.agent,data.agent_version)}>版本轨迹</a>
        {data.status==='completed'&&<a className="primary" href={releaseLink('quality',data.agent,data.agent_version)}>查看质量看板</a>}
      </div>
    </div>
    <div className="full-report">
      {error&&<p className="error-inline" role="alert">{error} <button className="text-button" onClick={refresh}>重试</button></p>}
      <section className="ws-surface full-timeline">
        <header><h2>阶段进度</h2><Badge value={data.status}>{labels[data.status]}</Badge>
          <span className="muted" role="status">{data.status==='running'?'可离开页面，稍后从分析任务查看结果。':
            data.status==='waiting'?'确认后继续，关闭页面会保留进度。':data.status==='completed'?'本次分析已结束。':''}</span></header>
        <ol>{data.steps.map((s,i)=><li className={s.status} key={s.key} aria-current={i===data.stage?'step':undefined}>
          <div className="full-stage"><span>{s.status==='completed'?<Check size={16}/>:s.status==='waiting'?<Pause size={14}/>:i+1}</span>
            <strong>{taskKindNames[s.key]}</strong><small>{labels[s.status]}</small></div>
          <p>{summary(s,data)}</p>
          {s.status==='running'&&<progress aria-label={taskKindNames[s.key]+'进度'} max={s.total||1}
            value={i<2&&s.total?s.completed+s.failed:undefined}/>}
          {s.children.length>0&&<div className="full-links">{s.children.map((child,index)=>
            <a key={child.id} href={paths[s.key]+child.id} onClick={openChild}>
              {child.reused?'查看复用结果':s.status==='waiting'&&i<2?'核对'+taskKindNames[s.key]:'查看详情'}
              {s.children.length>1?' '+(index+1):''}<ChevronRight size={13}/></a>)}</div>}
        </li>)}</ol>
      </section>
      {data.steps.map(s=>s.failed>0&&s.status!=='failed'?<p className="ws-warning" key={s.key}>{taskKindNames[s.key]}有 {s.failed} 条失败，其他结果已继续处理。{s.last_error}</p>:null)}
      {data.status==='failed'&&<Retry data={data}/>}
      {data.status==='waiting'&&<Confirm key={data.stage} data={data}/>}
      {data.stage>0&&<section className="ws-surface full-outcomes">
        <header><h2>业务结果</h2><span>共 {data.count} 条</span>
          <b>失败 {data.outcomes.failed??0}</b><b>成功 {data.outcomes.succeeded??0}</b><b>未知 {data.outcomes.unknown??0}</b>
          {!!data.outcomes.unknown&&<span className="muted">未知结果跳过诊断，仍参与原始轨迹分析。</span>}</header>
        {data.adoptions.some(item=>!item.current)&&<p>部分采纳记录已修改或撤销，报告保留分析时的业务结果。<a href={fullLink(data.agent,data.agent_version)}>按最新记录重新分析</a></p>}
        {!!data.steps[0].blocked&&<p className="ws-warning">{data.steps[0].blocked} 条质检判定未能写回，已保留库中记录。</p>}
        {!!data.adoptions.length&&<Adoptions data={data}/>}
      </section>}
      {data.stage>2&&<Findings data={data}/>}
    </div>
  </>
}

function Retry({data}:{data:FullTask}){
  const {action,busy}=useWorkspace()
  return <div className="ws-warning ws-actions" role="alert"><strong>{taskKindNames[data.steps[data.stage].key]}未完成</strong>{data.error}
    {!data.restart_required&&<button disabled={busy} className="secondary" onClick={()=>void action(()=>post('/full-analyses/'+data.id+'/retry'))}><RefreshCw size={14}/>重试当前阶段</button>}
    <a href={fullLink(data.agent,data.agent_version)}>按最新范围重新分析</a></div>
}

const treatment:Record<string,string>={eligible:'可写回',adopted:'已采纳',modified:'已修正',deferred:'已暂缓',changed:'记录或标准已变更',conflict:'与原标签冲突',uncertain:'证据不足'}

function Confirm({data}:{data:FullTask}){
  const {action,busy}=useWorkspace()
  const step=data.steps[data.stage]
  const [keys,setKeys]=useState(()=>data.issues.slice(0,data.advice_limit).map(i=>i.issue_key))
  const eligible=step.eligible??0
  function resume(adopt=false){
    void action(()=>post('/full-analyses/'+data.id+'/continue',{
      stage:step.key,adopt,issue_keys:step.key==='discovery'?keys:undefined,
    }))
  }
  return <section className="ws-surface full-confirm">
    <header><Clock3 size={18}/><h2>{taskKindNames[step.key]}已完成，等待你确认</h2></header>
    {step.key==='inspection'?<>
      <p>可写回 {eligible} 条。可先打开质检详情逐条采纳、修改或暂不采纳。按现有记录继续会保留已做的修改，其余建议不写入轨迹库。</p>
      {!!data.assessments?.length&&<div className="full-proposals">{data.assessments.map(r=>
        <a key={r.trace_id} onClick={openChild} href={paths.inspection+r.task_id+'?trace='+encodeURIComponent(r.trace_id)}>
          <span>{r.outcome==='failed'?'建议失败':r.outcome==='succeeded'?'建议成功':'无法判定'}</span>
          <b>{r.title}</b><span>{treatment[r.status]??'已处理'}</span><ChevronRight size={14}/>
        </a>)}</div>}
      <div className="ws-actions">
        {eligible>0&&<button className="primary" disabled={busy} onClick={()=>resume(true)}>采纳 {eligible} 条并继续</button>}
        <button className={eligible?'secondary':'primary'} disabled={busy} onClick={()=>resume()}>按现有记录继续</button>
      </div>
    </>:step.key==='diagnosis'?<>
      <p>可先打开诊断详情复核根因。继续时使用最新有效诊断和原始轨迹，已否决的根因不参与归组。未复核的诊断仍须符合证据要求。</p>
      <button className="primary" disabled={busy} onClick={()=>resume()}><Play size={14}/>继续共性挖掘</button>
    </>:<>
      <p>选择要生成建议的问题，最多 {data.advice_limit} 个。共性问题优先，单例单独标识。取消全部选择可跳过建议。</p>
      <div className="full-options">{data.issues.map(i=><label key={i.issue_key}>
        <input type="checkbox" checked={keys.includes(i.issue_key)} disabled={busy||keys.length>=data.advice_limit&&!keys.includes(i.issue_key)}
          onChange={e=>setKeys(e.target.checked?[...keys,i.issue_key]:keys.filter(k=>k!==i.issue_key))}/>
        <span>{i.member_count>1?i.member_count+' 条轨迹':'单例'}</span>{i.label}
      </label>)}</div>
      <button className="primary" disabled={busy} onClick={()=>resume()}>{keys.length?'为 '+keys.length+' 个问题生成建议':'跳过建议并完成'}</button>
    </>}
  </section>
}

function Adoptions({data}:{data:FullTask}){
  const {busy,action}=useWorkspace()
  const [target,setTarget]=useState('')
  const canUndo=['completed','failed'].includes(data.status)
  return <details>
    <summary>{data.pauses.includes('inspection')?'批量':'自动'}采纳 {data.adoptions.length} 条 · 查看判定和分析</summary>
    {data.adoptions.map(r=><article key={r.trace_id}>
      <header><strong>{r.accepted==='failed'?'失败':'成功'}</strong><b>{r.title}</b>
        {r.undone?'已撤销':!r.current?'已修改':canUndo?<button className="text-button" onClick={()=>setTarget(r.trace_id)}>撤销采纳</button>:null}</header>
      <p>{r.analysis}</p>
    </article>)}
    {target&&<Dialog title="撤销采纳" busy={busy} onClose={()=>setTarget('')}>
      <div className="modal-body"><p>恢复采纳前的业务记录。本次完整分析保留历史结果，如需更新诊断和建议，请重新分析。</p>
      <div className="ws-actions"><button className="secondary" disabled={busy} onClick={()=>setTarget('')}>取消</button>
        <button className="primary" disabled={busy} onClick={async()=>{
          if(await action(()=>post('/full-analyses/'+data.id+'/undo/'+target),'已恢复原业务记录'))setTarget('')
        }}>确认撤销</button></div></div>
    </Dialog>}
  </details>
}

function Findings({data}:{data:FullTask}){
  const common=data.issues.filter(i=>i.member_count>1).length
  const suggestions=new Map(data.suggestions.map(s=>[s.issue_key,s]))
  return <section className="ws-surface full-findings">
    <header><h2>问题与改进建议</h2><span>{common} 个共性问题 · {data.issues.length-common} 个单例 · {suggestions.size} 条建议</span>
      <a href={releaseLink('issues',data.agent,data.agent_version)}>查看版本共性问题<ChevronRight size={14}/></a></header>
    {!data.issues.length&&<p>本次没有足够证据形成问题，已跳过改进建议。</p>}
    {data.issues.map(issue=>{
      const suggestion=suggestions.get(issue.issue_key)
      return <article key={issue.issue_key}>
        <header><span className={issue.member_count>1?'full-common':'muted'}>{issue.member_count>1?issue.member_count+' 条轨迹':'单例'}</span>
          <strong>{issue.label}</strong>
          <span>{issue.priority==='high'?'高':issue.priority==='medium'?'中':'低'}优先级</span>
          {suggestion?<a onClick={openChild} href={paths.improvement+suggestion.task_id+'?issue='+encodeURIComponent(issue.issue_key)}>查看建议依据</a>:
            <span className="muted">{!data.selected.includes(issue.issue_key)?'未选择':data.status==='running'?'正在生成建议':data.status==='failed'?'生成未完成':'建议证据不足'}</span>}
        </header>
        {suggestion&&<dl><dt>改进措施</dt><dd>{suggestion.change}</dd><dt>验证方法</dt><dd>{suggestion.verification}</dd></dl>}
      </article>
    })}
  </section>
}
