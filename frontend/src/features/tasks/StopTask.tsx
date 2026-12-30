import {useState} from 'react'
import {createPortal} from 'react-dom'
import {CircleStop} from 'lucide-react'
import {post} from '../../api'
import {Dialog} from '../../components/Dialog'
import {useWorkspace} from '../../workspace'

export type TaskTarget = {
  id:string; name:string; status:string; kind?:string; latest_run_id?:string|null; full_parent_id?:string
}

export default function StopTask({task,compact=false,full=false}:{task:TaskTarget;compact?:boolean;full?:boolean}) {
  const whole=full||!!task.full_parent_id||task.kind==='full'
  if(task.status!=='queued'&&task.status!=='running'&&!(whole&&task.status==='waiting'))return null
  return <StopControl key={task.id} task={task} compact={compact} whole={whole}/>
}

function StopControl({task,compact,whole}:{task:TaskTarget;compact:boolean;whole:boolean}){
  const {action,busy}=useWorkspace()
  const [target,setTarget]=useState<TaskTarget|null>(null)
  const [error,setError]=useState('')
  const current=target??task
  const parent=current.full_parent_id
  const title=whole?'终止完整分析':'终止任务'
  const id=parent??current.id
  const query=!parent&&current.latest_run_id?'?run_id='+encodeURIComponent(current.latest_run_id):''
  async function stop(){
    setError('')
    const result=await action(()=>post('/tasks/'+encodeURIComponent(id)+'/cancel'+query),
      whole?'完整分析已终止':'任务已终止',setError)
    if(result)setTarget(null)
  }

  return <>
    <button type="button" disabled={busy} className={compact?'text-button ws-stop-task':'secondary ws-stop-task'}
      aria-label={compact?title+' '+task.name:undefined} onClick={()=>{setError('');setTarget(task)}}>
      <CircleStop size={compact?15:16} aria-hidden="true"/>{compact?'终止':title}
    </button>
    {target&&createPortal(<Dialog title={title} onClose={()=>setTarget(null)} busy={busy}>
      <div className="modal-body ws-delete-body">
        <p>{parent?'「'+target.name+'」属于完整分析，确定终止整个流程吗？':'确定终止「'+target.name+'」吗？'}</p>
        <p className="muted">{whole?'当前阶段将停止，后续阶段不再启动。已完成的结果和已采纳的业务记录会保留。':
          '停止排队中和执行中的工作，保留已完成的结果。终止后无法继续本次执行。'}</p>
        {error&&<p role="alert" className="error-inline">{error}</p>}
      </div>
      <footer>
        <button type="button" className="secondary" disabled={busy} onClick={()=>setTarget(null)}>取消</button>
        <button type="button" className="primary ws-delete-confirm" disabled={busy} onClick={()=>void stop()}>
          {busy?'正在终止…':'确认终止'}
        </button>
      </footer>
    </Dialog>,document.body)}
  </>
}
