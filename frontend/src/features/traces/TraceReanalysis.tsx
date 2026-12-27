import {useState} from 'react'
import {createPortal} from 'react-dom'
import {RotateCcw} from 'lucide-react'
import {post} from '../../api'
import {Dialog} from '../../components/Dialog'
import type {DiagnosisMode,Job} from '../../types'
import {useWorkspace,type AnalysisTask} from '../../workspace'
import {diagnosisDepthLabel} from '../diagnosis/DiagnosisDepthField'
import {displayTaskName} from '../tasks/taskNames'

export type AnalysisSource = {
  taskName:string
  total?:number
  model?:string|null
  mode?:DiagnosisMode|null
}

export function taskAnalysisSource(task:AnalysisTask):AnalysisSource {
  const config = task.runs[0]?.config
  return {
    taskName:task.name, total:task.input_count,
    model:typeof config?.model === 'string' ? config.model : null,
    mode:(config?.diagnosis_mode as DiagnosisMode|undefined) ?? task.diagnosis_mode,
  }
}

export default function TraceReanalysis({jobId,title,source,quality,inline=false,onSubmitted}:{
  jobId:string; title:string; source:AnalysisSource; quality:boolean; inline?:boolean; onSubmitted?:()=>void
}) {
  const {action,busy} = useWorkspace()
  const [open,setOpen] = useState(false)
  const [error,setError] = useState('')
  const close = () => setOpen(false)

  async function submit() {
    setError('')
    const result = await action(() => post<Job>('/jobs/' + jobId + '/regenerate'),
      quality ? '本条轨迹已加入重新评估队列' : '本条轨迹已加入重新分析队列', setError)
    if (result) {
      close()
      onSubmitted?.()
    }
  }

  const analysis = quality ? '过程质量评估' : source.mode ? diagnosisDepthLabel(source.mode,true) : '轨迹诊断'
  return <>
    <button type="button" className={inline ? 'icon-button' : 'primary'} disabled={busy}
      aria-label="重新分析本条" title={inline?'重新分析本条':undefined} aria-haspopup="dialog"
      onClick={() => {setError('');setOpen(true)}}>
      <RotateCcw size={16} aria-hidden="true"/>{!inline && '重新分析本条'}
    </button>
    {open && createPortal(<Dialog title="重新分析本条轨迹？" onClose={close} busy={busy} className="trace-reanalysis">
      <div className="modal-body">
        <dl className="settings-list">
          <dt>轨迹</dt><dd>{title}</dd>
          <dt>来源任务</dt><dd title={source.taskName}>{displayTaskName(source.taskName)}</dd>
          <dt>沿用配置</dt><dd>{analysis}{source.model && ' · ' + source.model}</dd>
        </dl>
        <p>仅更新这条轨迹的分析结果{source.total != null && source.total > 1 ? '，其他 ' + (source.total - 1) + ' 条轨迹不变' : ''}。</p>
        {error && <p role="alert" className="error-inline">{error}</p>}
      </div>
      <footer>
        <button className="secondary" disabled={busy} onClick={close}>取消</button>
        <button className="primary" disabled={busy} onClick={() => void submit()}>{busy ? '正在提交…' : '确认重新分析本条'}</button>
      </footer>
    </Dialog>,document.body)}
  </>
}
