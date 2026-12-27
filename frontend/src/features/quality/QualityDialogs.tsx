import {useState} from 'react'
import {put} from '../../api'
import {Dialog} from '../../components/Dialog'
import {useResource,useWorkspace} from '../../workspace'
import './quality.css'
import {agentName} from '../traces/versions'
import {change,measure,measureNames,rate,scopeTitle,
  type VersionView,type MetricKey,type Standard,type TrackingReport} from './quality'

type Close={onClose:()=>void}

type Identity={key:string;name:string}

export function StandardDialog({agent,agents,onClose,onSaved}:Close & {agent:string;agents:Identity[];onSaved?:()=>void}){
  const {action,busy,version,refresh}=useWorkspace()
  const available=agents.filter(a=>a.key!=='unknown')
  const [selected,setSelected]=useState(available.some(a=>a.key===agent)?agent:available.length===1?available[0].key:'')
  const [drafts,setDrafts]=useState<Record<string,Standard>>({})
  const [failure,setFailure]=useState('')
  const {data,loading,error}=useResource<Standard>(selected?'/quality/standard?agent='+selected:null,version)
  const draft=drafts[selected]??data
  async function save(){
    if(!draft)return
    const updated=await action(()=>put<Standard>('/quality/standard',{agent:selected,...draft}),
      '验收标准已更新，将用于新建的智能质检任务',setFailure)
    if(updated){onClose();onSaved?.()}
  }
  return <Dialog title="验收标准" onClose={onClose} busy={busy} className="quality-dialog">
    <div className="modal-body quality-fields">
      <label>适用 Agent<select value={selected} disabled={busy} onChange={e=>{setSelected(e.target.value);setFailure('')}}>
        <option value="" disabled>请选择一个 Agent</option>
        {available.map(a=><option value={a.key} key={a.key}>{agentName(available,a.key)}</option>)}
      </select></label>
      {available.length===0?<p>当前范围没有已识别的 Agent。请选择带有 Agent 身份的轨迹。</p>:
        <p>标准随待检轨迹一起发送给质检模型。已有详细业务分析的轨迹会跳过质检。修改仅影响新建的任务。</p>}
      {loading?<p role="status">正在读取验收标准…</p>:null}
      {draft?<label>业务验收要求
        <textarea rows={7} maxLength={2000} value={draft.standard} disabled={busy}
          placeholder="写清必须交付的结果、可接受的证据和例外情况。例如，退款需有到账回执，仅提交申请不能判为到账。"
          onChange={e=>setDrafts({...drafts,[selected]:{...draft,standard:e.target.value}})}/>
        <small>留空并保存可恢复默认判定。{draft.standard.length} / 2000</small></label>:null}
      {failure||error?<p role="alert" className="error-inline">{failure||error} <button className="text-button"
        onClick={()=>{setDrafts({});setFailure('');refresh()}}>重新读取</button></p>:null}
    </div>
    <footer><button className="secondary" disabled={busy} onClick={onClose}>取消</button>
      <button className="primary" disabled={busy||!data||!draft||draft.standard.trim()===data.standard} onClick={()=>void save()}>保存标准</button></footer>
  </Dialog>
}

export function MetricsDialog({report,onClose}:Close & {report:TrackingReport}){
  const {current,baseline,comparison}=report
  const scopes=baseline?[current,baseline]:[current]
  const counts:[string,(s:VersionView['stats'])=>string][]=[
    ['已判定样本的业务成功率',s=>rate(s.success_rate)+'（'+s.succeeded+' / '+(s.total-s.unknown)+'）'],
    ['已判定 / 全部轨迹',s=>(s.total-s.unknown)+' / '+s.total],
    ['已有质检或诊断 / 全部轨迹',s=>s.covered+' / '+s.total],
  ]
  return <Dialog title="质量与执行指标" className="quality-dialog quality-measures" onClose={onClose}>
    <div className="modal-body quality-fields">
      <table className="quality-grid"><thead><tr><th>指标</th>{scopes.map((b,i)=><th key={i}>{i?'基准':'当前'} · {scopeTitle(b)}</th>)}</tr></thead>
        <tbody>{counts.map(([label,get])=><tr key={label}><td>{label}</td>
          {scopes.map((b,i)=><td key={i}>{get(b.stats)}</td>)}</tr>)}
        {(Object.keys(measureNames) as MetricKey[]).map(key=><tr key={key}><td>{measureNames[key]}均值</td>
          {scopes.map((b,i)=>{
            const m=b.stats.metrics[key]
            return <td key={i}>{measure(key,m.value)} <small>覆盖 {m.count} / {b.stats.total} 条</small></td>
          })}</tr>)}</tbody></table>
      {comparison?.comparable&&baseline?<p>已判定样本的成功率变化为 {change(current.stats,baseline.stats)}。按原始计数计算差值。样本组成或已判定比例不同也会影响均值。</p>:null}
      {comparison?.reasons.length?<div className="quality-warning">{comparison.reasons.map(reason=><p key={reason}>{reason}。</p>)}</div>:null}
      <p className="muted">各指标按有记录的轨迹单独取均值。耗时、Token 和工具调用来自原始执行记录，工具效率与异常恢复来自已完成的过程质量评估。缺失值用「—」表示。</p>
      <p className="muted">问题占比按同一 Agent 下已归组且比对过该问题的失败诊断计算。每条轨迹最多归到一个主要问题。未分析表示缺少可比的归组证据，无法判断是否复发。</p>
    </div>
    <footer><button className="secondary" onClick={onClose}>关闭指标</button></footer>
  </Dialog>
}
