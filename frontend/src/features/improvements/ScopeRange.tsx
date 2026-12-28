import {useState} from 'react'
import {exclusions,fullScope,pendingInScope,type Preview} from './improvements'
import ScopeTable from './ScopeTable'

export default function Range({preview}:{preview:Preview}) {
  const [view,setView]=useState<'agents'|'all'|'pending'|'excluded'>(preview.included?'agents':'excluded')
  const raw=preview.records.filter(r=>r.source==='raw').length
  const both=preview.records.filter(r=>r.supplement).length
  const pending=preview.records.filter(pendingInScope).length
  const allCases=fullScope(preview.version)
  const release=preview.version==='diagnosis-issues-v1'
  const previous=preview.records.filter(r=>!r.reason && r.using_previous).length
  const earlier=preview.records.filter(r=>!r.reason && r.earlier_review).length
  const tasks=new Set(preview.records.filter(r=>!r.reason && r.task_id).map(r=>r.task_id))
  return <>
    <div className="ws-segments imp-switch" role="group" aria-label="查看分析范围">
      <button type="button" className={view==='agents'?'active':''} aria-pressed={view==='agents'} onClick={()=>setView('agents')}>{release?'范围概览':'按 Agent'}</button>
      <button type="button" className={view==='all'?'active':''} aria-pressed={view==='all'} onClick={()=>setView('all')}>轨迹明细</button>
      {pending?<button type="button" className={view==='pending'?'active':''} aria-pressed={view==='pending'}
        onClick={()=>setView('pending')}>待复核 {pending}</button>:null}
      <button type="button" className={view==='excluded'?'active':''} aria-pressed={view==='excluded'} onClick={()=>setView('excluded')}>未纳入 {preview.total-preview.included}</button>
    </div>
    {!preview.included?<p role="status" className="improvement-warning">暂无可用证据。请核对轨迹是否包含执行步骤。</p>:null}
    {pending&&view!=='excluded'?<p className="ws-info">已纳入的轨迹中有 {pending} 条待人工复核。关键步骤有原文支持，可参与归组。
      {view!=='pending'?<button type="button" className="text-button" onClick={()=>setView('pending')}>查看复核原因</button>:null}</p>:null}
    {view==='agents'?<>
      {release?<p className="muted">本版本纳入 {preview.included} 条轨迹。{both?'其中 '+both+' 条同时使用诊断和原文，':''}{raw} 条仅使用原文。复用的诊断中有 {preview.agents[0]?.human??0} 条人工结论。每个问题按不同轨迹计数。</p>:
      <div className="ws-table-frame ws-surface imp-agent-table">
        <div className="ws-table-scroll"><table><thead><tr><th>Agent</th><th>版本</th><th>纳入</th><th>人工结论</th><th>AI 结论</th>{!allCases&&<th>抽样</th>}</tr></thead>
          <tbody>{preview.agents.map(g=><tr key={g.key}><td>{g.name}</td><td>{g.versions?.length?'请选择版本':g.agent_version||'未标注'}</td><td>{g.count}</td><td>{g.human}</td><td>{g.count-g.human}</td>{!allCases&&<td>{g.sampled}</td>}</tr>)}</tbody>
        </table></div>
      </div>}
      {!release&&preview.included?<p className="muted">
        {tasks.size>1?'来自 '+tasks.size+' 个轨迹诊断任务。':''}
        {allCases?'全部纳入的轨迹都参与分析，每个 Agent 最多为 10 个优先问题生成建议。':'每个 Agent 最多抽样 12 条，优先覆盖不同问题。'}
      </p>:null}
      {previous||earlier?<p className="improvement-warning">{previous?`${previous} 条采用上次完成的诊断。`:''}{earlier?`${earlier} 条更早的诊断有人工结论，本次采用当前诊断。`:''}可在轨迹明细核对。</p>:null}
      {preview.total>preview.included?<div className="imp-exclusions">
        {Object.entries(preview.exclusions).map(([k,count])=><button type="button" key={k} onClick={()=>setView('excluded')}>{exclusions[k]??k} · {count}</button>)}
      </div>:null}
    </>:<ScopeTable key={view} initialFilter={view} rows={preview.records}/>}
  </>
}
