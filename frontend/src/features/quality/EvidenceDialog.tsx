import {useMemo,useState,type ReactNode} from 'react'
import {ArrowUpRight} from 'lucide-react'
import {Dialog} from '../../components/Dialog'
import {useResource} from '../../workspace'
import {businessOutcomes,isAnalyzing,libraryResultPath,type LibraryTraceDetail} from '../traces/libraryState'
import TraceOutcomeDialog from '../traces/TraceOutcomeDialog'
import {inspectionPath,suggestionLabels} from '../inspections/inspections'
import {contrastCases,measure,measureNames,pairLabels,taskLabel,type VersionView,type Detail,type MetricKey,type RecordRow} from './quality'
import {showSource} from './navigation'

export function inspect(row:RecordRow){
  if(row.inspection_id)showSource(inspectionPath(row.inspection_id,new URLSearchParams({trace:row.id})))
}

export function viewTrace(row:RecordRow){
  showSource(libraryResultPath(row.id,new URLSearchParams(),row.job_id??undefined))
}

function Comparison({items}:{items:{row:RecordRow;label:string}[]}){
  const rows=items.map(i=>i.row)
  const fields:[string,(r:RecordRow)=>ReactNode][]=[
    ['业务结果',r=><strong className={'quality-status '+r.outcome}>{businessOutcomes[r.outcome]}</strong>],
    ['任务要求',r=>r.goal],
    ['实际交付',r=>r.actual],
    ['业务分析',r=>r.analysis?<>{r.adopted?<b>已采纳 · </b>:null}{r.analysis}</>:null],
    ['结果质检',r=>r.finding?<><b>{r.suggestion?suggestionLabels[r.suggestion]:'质检发现'}
      {r.conflict?' · 与业务记录冲突':''}{r.inspection_decision==='modified'?' · 已由人工修正':''}</b>
      {r.finding!==r.actual&&r.finding!==r.analysis?<p>{r.finding}</p>:null}</>:null],
    ['缺少的证据',r=>r.missing],
    ['诊断依据',r=>r.decision==='rejected'?'原诊断已驳回。':r.summary?<><b>{r.conclusion_source}
      {r.category?' · '+r.category:''}{r.step!=null?' · #'+r.step:''}</b>
      {r.summary!==r.actual&&r.summary!==r.finding?<p>{r.summary}</p>:null}</>:null],
    ['归因核验',r=>r.notes.length?<>{r.layer?'观察位置为'+r.layer:null}
      {r.notes.map(n=><p className="quality-warning" key={n.code}>{n.message}</p>)}</>:null],
    ['关联问题',r=>r.issues.length?r.issues.map(i=><p key={i.key}><b>{i.label}</b>
      {i.step!=null&&(i.raw||(!r.eligible&&r.raw_observations!=null))?<button className="text-button" onClick={()=>
        showSource(libraryResultPath(r.id,new URLSearchParams({step:String(i.step),original:'1'})))}>步骤 #{i.step}</button>:
        i.step!=null?' · #'+i.step:''} · {i.source}
      {i.detail&&![r.finding,r.summary,r.actual,r.missing,...r.notes.map(n=>n.message)].includes(i.detail)?' · '+i.detail:null}
    </p>):null],
    ['执行记录',r=>(Object.keys(measureNames) as MetricKey[]).filter(key=>r.metrics[key]!=null)
      .map(key=>measureNames[key]+' '+measure(key,r.metrics[key])).join(' · ')],
  ]
  return <table className="quality-grid quality-evidence-grid">
    <thead><tr><th>对照项</th>{items.map(({row,label})=><th key={row.id} scope="col">
      {label} · {row.agent_name}<small title={row.title}>{row.title}</small>
    </th>)}</tr></thead>
    <tbody>{fields.map(([label,get])=>{
      const values=rows.map(get)
      return values.some(Boolean)?<tr key={label}><th scope="row">{label}</th>
        {values.map((value,index)=><td key={rows[index].id}>{value||'—'}</td>)}</tr>:null
    })}
    <tr><th scope="row">查阅原文</th>{rows.map(row=><td key={row.id}>
      <div className="ws-actions">
        {row.inspection_id?<button className="secondary small" onClick={()=>inspect(row)}>
          {row.adopted?'查看质检依据':'核对质检建议'}<ArrowUpRight size={14}/></button>:null}
        <button className="secondary small" onClick={()=>viewTrace(row)}>
          {row.job_id?'查看诊断依据':'查看原始轨迹'}<ArrowUpRight size={14}/></button>
      </div>
    </td>)}</tr></tbody>
  </table>
}


function BusinessEditor({id,onClose}:{id:string;onClose:()=>void}){
  // A snapshot contains excerpts. Always fetch the full business fields before editing.
  const {data,error}=useResource<LibraryTraceDetail>('/trace-library/'+encodeURIComponent(id)+'/diagnosis')
  if(!data||isAnalyzing(data.latest?.status))return <Dialog title="业务结果" onClose={onClose}>
    <div className="modal-body"><p>{error||(data?'分析完成后可以修改业务记录。':'正在读取当前业务记录…')}</p></div>
  </Dialog>
  const trace=data.trace.data
  return <TraceOutcomeDialog targets={[{id,title:trace.title,outcome:trace.outcome,input_format:trace.input_format??undefined,
    outcome_deviation:trace.outcome_deviation,business_analysis:trace.business_analysis,
    business_revision:trace.business_revision??0,has_result:data.job?.status==='completed'}]} onClose={onClose}/>
}

export default function EvidenceDialog({detail,version,onClose}:{detail:Detail;version:VersionView;onClose:()=>void}){
  const {row,previous,basis,fromBaseline}=detail
  const options=useMemo(()=>previous?[]:contrastCases(row,version),[row,previous,version])
  const [counter,setCounter]=useState('')
  const [editing,setEditing]=useState(false)
  const contrast=options.find(candidate=>candidate.id===counter)
  const dual=!!(previous||contrast)
  const type=row.outcome==='failed'?'成功':'失败'
  if(editing)return <BusinessEditor id={row.id} onClose={onClose}/>
  return <Dialog title={previous?'逐例对比':contrast?'成败对照':'轨迹证据'} onClose={onClose}
    className={'quality-dialog tracking-evidence'+(dual?' dual':'')}>
    <div className="modal-body quality-fields">
      {basis?<p className="muted">配对依据为{pairLabels[basis]}。请核对两次执行的任务要求与实际交付。</p>:null}
      {options.length?<label className="quality-contrast">同一 Agent 的{type}样本
        <select value={counter} onChange={e=>setCounter(e.target.value)}>
          <option value="">选择一条{type}轨迹进行对照</option>
          {options.map(c=><option key={c.id} value={c.id}>{taskLabel(c)}{c.goal?' · '+c.title:''}</option>)}
        </select></label>:null}
      {contrast?<p className="muted">可对照交付差异。两次执行的任务可能不同，此处不计作版本回归。</p>:null}
      <Comparison items={[
        ...(previous?[{row:previous,label:'对比基准 · '+(previous.agent_version||'未标注')}]:[]),
        {row,label:(fromBaseline?'对比基准':'当前版本')+' · '+(row.agent_version||'未标注')},
        ...(contrast?[{row:contrast,label:type+'参照'}]:[]),
      ]}/>
    </div>
    <footer><button className="secondary" onClick={onClose}>返回列表</button>
      {!fromBaseline&&!dual&&!isAnalyzing(row.diagnosis)?
        <button className="primary" onClick={()=>setEditing(true)}>{row.outcome==='unknown'?'补充业务结果':'编辑业务结果'}</button>:null}
    </footer>
  </Dialog>
}
