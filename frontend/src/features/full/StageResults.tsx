import {ConclusionStatus} from '../diagnosis/ConclusionStatus'
import {useState,type ReactNode} from 'react'
import {post} from '../../api'
import {uiText} from '../../branding'
import Brief from '../../components/Brief'
import {Dialog} from '../../components/Dialog'
import Pagination from '../../components/Pagination'
import {Badge,diagnosisStatus,useResource,useWorkspace} from '../../workspace'
import {priority} from '../discovery/issueList'
import {discoveryLink} from '../discovery/navigation'
import {libraryResultPath} from '../traces/libraryState'
import {fullLink} from '../traces/versions'
import {openChild,paths,useReportView} from './stageLinks'
import type {Assessment,Diagnosis,FullTask,Step} from './types'

type Props={data:FullTask;step:Step}
const treatment:Record<string,string>={
  eligible:'可写回',adopted:'已采纳',modified:'已修正',deferred:'已暂缓',changed:'记录或标准已变更',
  conflict:'与原标签冲突',uncertain:'证据不足',queued:'排队中',running:'质检中',failed:'质检失败',cancelled:'已终止',
}

function PagedRows<T>({data,step,items,children}:Props&{items?:T[];children:(rows:T[])=>ReactNode}){
  const {version,refresh}=useWorkspace()
  const [{page,size},paginate]=useReportView(step.key+'Page',{page:1,size:10})
  const path='/full-analyses/'+encodeURIComponent(data.id)+'/stages/'+step.key+'?page='+page+'&page_size='+size
  const remote=useResource<{items:T[];total:number}>(items?null:path,version,step.status==='running'?2000:step.status==='waiting'?5000:0)
  const rows=items?items.slice((page-1)*size,page*size):remote.data?.items
  const total=items?.length??remote.data?.total??0
  const missing=step.key==='diagnosis'&&rows?step.total+step.reused-total:0
  return <>
    {remote.error&&<p role="alert" className="ws-warning">无法读取阶段明细。{remote.error} <button className="text-button" onClick={refresh}>重试</button></p>}
    {missing>0&&<p className="ws-warning">{missing} 条历史诊断缺少可核对的记录，未在此处展示。</p>}
    {remote.loading&&<p className="full-empty" role="status">正在读取阶段明细…</p>}
    {rows&&rows.length>0?<div className="full-scroll" key={page+'-'+size}>{children(rows)}</div>:
      rows&&!missing?<p className="full-empty">暂无可展示的记录。</p>:null}
    {(total>10||page>1)&&<Pagination page={page} pages={Math.max(1,Math.ceil(total/size))} total={total} pageSize={size}
      onPage={n=>paginate({page:n,size})} onSize={n=>paginate({page:1,size:n})} loading={remote.loading}
      entity={step.key==='discovery'?'问题':'轨迹'} unit={step.key==='discovery'?'个':'条'}/>}
  </>
}

function Outcome({value}:{value:string}){
  return <Badge value={value}>{value==='failed'?'失败':value==='succeeded'?'成功':'未知'}</Badge>
}

export function InspectionResults({data,step}:Props){
  const {busy,action}=useWorkspace()
  const [target,setTarget]=useState('')
  const adopted=new Map(data.adoptions.map(item=>[item.trace_id,item]))
  const canUndo=['completed','failed','cancelled'].includes(data.status)
  return <>
    {data.adoptions.some(item=>!item.current)&&<p className="ws-warning">部分采纳记录已修改或撤销，报告保留分析时的业务结果。
      <a href={fullLink(data.agent,data.agent_version)}>按最新记录重新分析</a></p>}
    {!!step.blocked&&<p className="ws-warning">{step.blocked} 条质检判定未能写回，已保留库中记录。</p>}
    {step.children.length>0&&<PagedRows<Assessment> data={data} step={step} items={data.assessments}>{rows=>
      <table aria-label="质检判定">
        <thead><tr><th className="full-title">轨迹</th><th className="full-short">质检判定</th><th>业务分析</th><th className="full-treatment">处理情况</th></tr></thead>
        <tbody>{rows.map(row=>{
          const saved=adopted.get(row.trace_id)
          const status=saved?(saved.undone?'已撤销':!saved.current?'已修改':data.pauses.includes('inspection')?'批量采纳':'自动采纳'):
            row.status==='eligible'&&['completed','cancelled'].includes(step.status)?'未写回':treatment[row.status]??'已处理'
          return <tr key={row.trace_id}>
            <td><a onClick={openChild} href={paths.inspection+row.task_id+'?trace='+encodeURIComponent(row.trace_id)}>{row.title}</a></td>
            <td>{['running','queued','failed','cancelled'].includes(row.status)?'—':<Outcome value={saved?.accepted??row.outcome}/>}</td>
            <td><Brief text={saved?.analysis||row.analysis||'—'} limit={105}/></td>
            <td><span className={['conflict','uncertain','failed'].includes(row.status)?'full-attention':''}>{status}</span>
              {canUndo&&saved?.current&&<button type="button" className="text-button" onClick={()=>setTarget(row.trace_id)}>撤销采纳</button>}</td>
          </tr>
        })}</tbody>
      </table>}
    </PagedRows>}
    {target&&<Dialog title="撤销采纳" busy={busy} onClose={()=>setTarget('')}>
      <div className="modal-body"><p>恢复「{adopted.get(target)?.title}」采纳前的业务记录。本次完整分析保留历史结果，如需更新诊断和建议，请重新分析。</p>
      <div className="ws-actions"><button className="secondary" disabled={busy} onClick={()=>setTarget('')}>取消</button>
        <button className="primary" disabled={busy} onClick={async()=>{
          if(await action(()=>post('/full-analyses/'+data.id+'/undo/'+target),'已恢复原业务记录'))setTarget('')
        }}>确认撤销</button></div></div>
    </Dialog>}
  </>
}

function conclusion(row:Diagnosis){
  if(row.diagnosis!=='completed')return uiText(row.error)||diagnosisStatus[row.diagnosis]||'—'
  if(row.review_status==='rejected')return '根因已驳回，不参与归组。'
  if(row.analysis_kind==='process_quality'){
    const scores=[]
    if(row.efficiency!=null)scores.push('调用效率 '+Math.round(row.efficiency*100)+'%')
    if(row.recovery!=null)scores.push('恢复合理率 '+Math.round(row.recovery*100)+'%')
    return scores.join(' · ')||'过程质量已评估，暂无可用评分。'
  }
  return uiText(row.summary)||'暂无诊断结论'
}

export function DiagnosisResults({data,step}:Props){
  if(!step.total&&!step.reused)return null
  return <PagedRows<Diagnosis> data={data} step={step}>{rows=>
    <table aria-label="轨迹诊断结论">
      <thead><tr><th className="full-title">轨迹</th><th className="full-short">业务结果</th>
        <th className="full-short">关键步骤</th><th>诊断结论</th><th className="full-treatment">结论状态</th></tr></thead>
      <tbody>{rows.map(row=>{
        const review=row.review_status??'pending'
        const failure=row.outcome==='failed'&&row.diagnosis==='completed'
        return <tr key={row.id}>
          <td><a onClick={openChild} href={'#'+libraryResultPath(row.id,new URLSearchParams(),row.job_id)}>{row.title}</a></td>
          <td><Outcome value={row.outcome}/></td>
          <td>{failure&&review!=='rejected'?row.critical_step!=null?<strong>#{row.critical_step}</strong>:'未定位':'—'}</td>
          <td><Brief text={conclusion(row)} limit={105}/></td>
          <td>{failure?<ConclusionStatus status={review} step={row.critical_step} reason={row.review_reason}/>:'—'}</td>
        </tr>
      })}</tbody>
    </table>}
  </PagedRows>
}

export function IssueResults({data,step,keys,setKeys}:Props&{keys:string[];setKeys:(keys:string[])=>void}){
  const {busy}=useWorkspace()
  const choose=step.status==='waiting'
  const task=step.children[0]
  if(!data.issues.length)return step.status==='failed'?null:<p className="full-empty">
    {step.status==='running'?'正在从原始轨迹和诊断中归纳问题…':step.status==='cancelled'?'本次共性挖掘已终止。':'本次没有足够证据形成问题。'}</p>
  const suggested=new Set(data.suggestions.map(s=>s.issue_key))
  return <PagedRows data={data} step={step} items={data.issues}>{rows=>
    <table aria-label="挖掘问题清单">
      <thead><tr>{choose&&<th className="full-short">选择</th>}<th className="full-kind">问题类型</th>
        <th>问题</th><th className="full-kind">涉及轨迹</th><th className="full-kind">优先级</th>
        <th className="full-kind">{choose?'证据':'改进建议'}</th></tr></thead>
      <tbody>{rows.map(issue=>{
        const id=issue.issue_key
        const common=issue.member_count>1
        const checked=keys.includes(id)
        return <tr key={id}>
          {choose&&<td><input type="checkbox" id={'full-issue-'+id} aria-label={'选择问题 '+issue.label} checked={checked}
            disabled={busy||keys.length>=data.advice_limit&&!checked}
            onChange={e=>setKeys(e.target.checked?[...keys,id]:keys.filter(k=>k!==id))}/></td>}
          <td><Badge value={common?'completed':'skipped'}>{common?'共性问题':'单例'}</Badge></td>
          <td>{choose?<label htmlFor={'full-issue-'+id}>{issue.label}</label>:
            task?<a onClick={openChild} href={discoveryLink(task.id,id)}>{issue.label}</a>:issue.label}</td>
          <td>{issue.member_count} 条</td><td className={issue.priority==='high'?'full-attention':''}>{priority[issue.priority]}</td>
          <td>{choose&&task?<a onClick={openChild} href={discoveryLink(task.id,id)}>查看证据</a>:
            suggested.has(id)?'已生成':data.selected.includes(id)?data.status==='running'?'正在生成':'未生成':'未选择'}</td>
        </tr>
      })}</tbody>
    </table>}
  </PagedRows>
}

export function Suggestions({data,step}:Props){
  const suggestions=new Map(data.suggestions.map(s=>[s.issue_key,s]))
  const selected=data.issues.filter(i=>data.selected.includes(i.issue_key))
  return <div className="full-scroll">
    {selected.map(issue=>{
      const suggestion=suggestions.get(issue.issue_key)
      return <article key={issue.issue_key}>
        <header><Badge value={issue.member_count>1?'completed':'skipped'}>{issue.member_count>1?'共性问题':'单例'}</Badge>
          <h3>{issue.label}</h3><span>{issue.member_count} 条轨迹 · {priority[issue.priority]}</span>
          {suggestion&&<a onClick={openChild} href={paths.improvement+suggestion.task_id+'?issue='+encodeURIComponent(issue.issue_key)}>查看建议依据</a>}
        </header>
        {suggestion?<dl><dt>改进措施</dt><dd>{suggestion.change}</dd><dt>验证方法</dt><dd>{suggestion.verification}</dd></dl>:
          <p>{step.status==='running'?'正在生成建议…':step.status==='cancelled'?'已终止':step.status==='failed'?'生成未完成':'建议证据不足'}</p>}
      </article>
    })}
  </div>
}
