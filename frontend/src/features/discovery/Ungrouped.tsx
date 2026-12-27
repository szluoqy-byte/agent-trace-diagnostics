import {useState} from 'react'
import {Dialog} from '../../components/Dialog'
import {isAnalyzing,libraryResultPath} from '../traces/libraryState'
import {releaseLink} from '../traces/versions'
import {taskLabel,type RecordRow,type TrackingReport} from '../quality/quality'

function explanation(row:RecordRow){
  if(row.decision==='rejected')return '原诊断已驳回，请核对原文或重新诊断。'
  if(row.linear_error)return row.linear_error
  if(isAnalyzing(row.diagnosis))return '正在诊断，完成后请刷新。'
  if(!row.job_id)return row.diagnosis==='outdated'?'业务结果已变更，需要重新诊断。':'还没有可用的失败诊断。'
  if(row.discovery_id)return '已分析，现有证据不足以确定失败机制。'
  if(row.eligible)return '关键步骤有原文支持，可参与归组。'
  return '缺少入口 Agent、有效归因或可核对的步骤原文。'
}

export default function Ungrouped({report}:{report:TrackingReport}){
  const [open,setOpen]=useState(false)
  const {agent,current}=report
  const rows=current.rows.filter(row=>row.outcome==='failed'&&!row.issues.length)
  if(!rows.length)return <small>仅统计此版本当前有效的失败诊断</small>
  function inspect(row:RecordRow){
    const params=new URLSearchParams({agent,agent_version:current.agent_version,period:'all'})
    const path=libraryResultPath(row.id,params,row.job_id??undefined)
    history.pushState({discoveryBack:location.hash},'','#'+path)
    window.dispatchEvent(new Event('hashchange'))
  }
  const count=rows.filter(row=>row.notes.length).length
  return <>
    <small><button type="button" className="text-button" aria-haspopup="dialog" onClick={()=>setOpen(true)}>
      {rows.length} 条失败未归组{count?' · '+count+' 条需核对归因':''}</button></small>
    {open?<Dialog title="未归组的失败轨迹" onClose={()=>setOpen(false)} className="discovery-unassigned">
      <div className="modal-body">
        <p>{current.name} 共 {current.stats.failed} 条业务失败，{current.stats.failed-rows.length} 条已归组。以下记录仍计入业务失败。</p>
        <div className="ws-table-scroll"><table className="quality-grid">
          <thead><tr><th>任务要求</th><th>诊断摘要</th><th>未归组原因</th><th>操作</th></tr></thead>
          <tbody>{rows.map(row=><tr key={row.id}>
            <td title={row.title}>{taskLabel(row)}</td>
            <td>{row.summary||'—'}</td>
            <td>{explanation(row)}{row.notes.map(n=><p key={n.code} className="quality-warning">待复核原因 · {n.message}</p>)}</td>
            <td><button className="text-button" onClick={()=>inspect(row)}>
              {row.notes.length?'核对归因':row.job_id?'查看诊断':'查看原文'}</button></td>
          </tr>)}</tbody>
        </table></div>
        <p>已有有效步骤和原文证据的诊断可直接参与归组。人工确认或修改结论后，可重新进行共性挖掘。</p>
      </div>
      <footer><a className="secondary" href={releaseLink('quality',agent,current.agent_version)+'&business=failed'}>查看全部失败</a>
        <button className="primary" onClick={()=>setOpen(false)}>返回问题列表</button></footer>
    </Dialog>:null}
  </>
}
