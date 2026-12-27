import {useState} from 'react'
import {History} from 'lucide-react'
import {dateLabel} from '../../api'
import {patternTaskPath} from '../patterns/patterns'
import {displayTaskName} from '../tasks/taskNames'
import {libraryDiagnosis,libraryResultPath} from './libraryState'
import type {LibraryHistory} from './libraryState'
import {Badge,useResource,useWorkspace} from '../../workspace'
import {diagnosisDepthLabel} from '../diagnosis/DiagnosisDepthField'
import {Dialog} from '../../components/Dialog'

type Props={traceId:string; params?:URLSearchParams; selectedId?:string}

export default function TraceAnalysisHistory(props:Props) {
  const [open,setOpen]=useState(false)
  return <>
    <button type="button" className="secondary trace-info-trigger" aria-haspopup="dialog" onClick={()=>setOpen(true)}>
      <History size={16} aria-hidden="true"/>分析记录
    </button>
    {open?<HistoryDialog {...props} onClose={()=>setOpen(false)}/>:null}
  </>
}

export function HistoryDialog({traceId,params,selectedId,title,onClose}:Props & {title?:string;onClose:()=>void}) {
  const {version}=useWorkspace()
  const {data,error,loading}=useResource<LibraryHistory>('/trace-library/'+encodeURIComponent(traceId)+'/history',version)
  const tasks=data?.tasks.length?<section>
    <h3>关联任务</h3>
    <ul>{data.tasks.map(task=>{
      const pattern=task.kind==='failure_patterns', improvement=task.kind==='improvement'
      const inspection=task.kind==='inspection'
      const href=task.kind==='discovery'?'#/issues/'+task.id:inspection?'#/tasks/inspections/'+encodeURIComponent(task.id)+'?trace='+encodeURIComponent(traceId):pattern?patternTaskPath(task.id):improvement?'#/tasks/improvements/'+task.id:'#/tasks/'+encodeURIComponent(task.id)
      return <li key={task.id}><div className="trace-history-title">
        <small>{task.kind==='discovery'?'共性问题':inspection?'智能质检':pattern?'历史失败模式':improvement?'改进建议':'轨迹诊断'}</small>
        <a href={href} title={task.name} onClick={onClose}>{displayTaskName(task.name,improvement)}</a>
      </div></li>
    })}</ul>
  </section>:null

  return <Dialog title={title?'关联任务与分析记录':'分析记录'} className="trace-info-panel" onClose={onClose}>
    <div className="trace-info-body trace-analysis-history" tabIndex={0} role="region" aria-label="分析记录列表">
      {title?<strong>{title}</strong>:null}
      {title?tasks:null}
      {loading?<p className="muted">正在读取分析记录…</p>:error?<p className="error-inline" role="alert">{error}</p>:
        !data?.diagnoses.length?<p className="muted">这条轨迹暂无诊断记录。</p>:<>
          {title?<h3>分析记录</h3>:null}
          <ul>{data.diagnoses.map(record=>
            <li key={record.job_id}>
              <div className="trace-history-title">
                <strong title={record.task_name??undefined}>{record.task_name?displayTaskName(record.task_name):'独立分析'}</strong>
                <Badge value={record.status}>{libraryDiagnosis[record.status]??record.status}</Badge>
              </div>
              <small>{[dateLabel(record.created_at),record.model,
                record.diagnosis_mode&&diagnosisDepthLabel(record.diagnosis_mode,true)].filter(Boolean).join(' · ')}</small>
              {record.job_id===selectedId?<span className="muted">当前查看</span>
                :<a href={'#'+libraryResultPath(traceId,params??new URLSearchParams(),record.job_id)} onClick={onClose}>查看本次分析</a>}
            </li>)}</ul>
        </>}
      {!title?tasks:null}
    </div>
  </Dialog>
}
