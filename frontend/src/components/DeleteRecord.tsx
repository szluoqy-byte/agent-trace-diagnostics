import {useState} from 'react'
import {createPortal} from 'react-dom'
import {Trash2} from 'lucide-react'
import {api, post} from '../api'
import {useWorkspace} from '../workspace'
import {Dialog} from './Dialog'

type RecordKind = 'full' | 'diagnosis' | 'discovery' | 'improvement' | 'inspection' | 'failure_patterns' | 'trace'

const descriptions: Record<RecordKind, string> = {
  full: '删除完整分析记录，已生成的阶段任务将单独保留，业务结果保持不变。',
  diagnosis: '删除该任务的诊断和复核记录。原始轨迹、共性问题和改进建议保留，历史报告将无法跳转到这些诊断。',
  discovery: '删除本次问题归组和实时跟踪中的关联记录。保留原诊断与已生成的建议。',
  inspection: '删除本次质检结果和质检复核记录。原始轨迹、业务评估和诊断记录均保留。',
  improvement: '删除本次建议和保存的证据副本。原始轨迹、诊断和复核结果均保留。',
  failure_patterns: '该任务的分析结果和复核记录会一并删除。轨迹和来源诊断仍保留。',
  trace: '原始轨迹、独立诊断、改进建议和复核结果会一并删除。',
}

export default function DeleteRecord({id, name, kind, blocked, onDeleted}: {
  id: string
  name: string
  kind: RecordKind
  blocked?: string
  onDeleted?: () => void
}) {
  const {action, busy} = useWorkspace()
  const [open, setOpen] = useState(false)
  const [error, setError] = useState('')
  const title = kind === 'trace' ? '删除轨迹' : '删除任务'

  async function remove() {
    if (busy || blocked) return
    setError('')
    const path = kind === 'trace' ? '/traces/' : '/tasks/'
    const result = await action(
      () => api<{deleted: boolean}>(path + encodeURIComponent(id), {method:'DELETE'}),
      kind === 'trace' ? '轨迹已删除' : '任务已删除',
      setError,
    )
    if (result?.deleted) {
      setOpen(false)
      onDeleted?.()
    }
  }

  return <>
    <button type="button" className="secondary ws-delete-link"
      aria-label={`${title} ${name}`} onClick={() => {setError(''); setOpen(true)}}>
      <Trash2 size={15}/>{title}
    </button>
    {open ? createPortal(<Dialog title={title} onClose={() => setOpen(false)} busy={busy}>
      <div className="modal-body ws-delete-body">
        {blocked ? <><strong>{name}</strong><p>{blocked}</p></> : <>
          <p>确定删除「{name}」吗？</p>
          <p className="muted">{descriptions[kind]} 删除后无法恢复。</p>
        </>}
        {error ? <p className="error-inline" role="alert">{error}</p> : null}
      </div>
      <footer>
        <button type="button" className="secondary" disabled={busy} onClick={() => setOpen(false)}>{blocked ? '关闭' : '取消'}</button>
        {blocked ? null : <button type="button" className="primary ws-delete-confirm" disabled={busy} onClick={() => void remove()}>
          {busy ? '正在删除…' : '确认删除'}
        </button>}
      </footer>
    </Dialog>, document.body) : null}
  </>
}

export function traceDeletionBlock(taskCount: number, active: boolean) {
  if (taskCount) return '此轨迹仍被分析任务引用，请先删除关联任务。'
  return active ? '仍有诊断在排队或运行，请处理完成后再删除。' : undefined
}

type DeleteTarget = {id:string; name:string}
type DeletionResult = {deleted_ids:string[]; skipped:{id:string; reason:string}[]}

export function DeleteRecords({records, kind, onDeleted, disabled}: {
  records: DeleteTarget[]
  kind: 'task' | 'trace'
  onDeleted: (ids: string[]) => void
  disabled?: boolean
}) {
  const {action, busy, notify} = useWorkspace()
  const [targets, setTargets] = useState<DeleteTarget[] | null>(null)
  const [result, setResult] = useState<DeletionResult | null>(null)
  const [error, setError] = useState('')
  const isTrace = kind === 'trace'
  const entity = isTrace ? '轨迹' : '任务'
  const unit = isTrace ? '条' : '个'
  const title = `批量删除${entity}`

  async function remove() {
    if (!targets || busy) return
    setError('')
    const response = await action(() => post<DeletionResult>(`/${isTrace ? 'traces' : 'tasks'}/batch-delete`, {
      ids: targets.map(record => record.id),
    }), undefined, setError)
    if (!response) return
    if (response.deleted_ids.length) {
      onDeleted(response.deleted_ids)
      notify(`已删除 ${response.deleted_ids.length} ${unit}${entity}`)
    }
    if (response.skipped.length) setResult(response)
    else setTargets(null)
  }

  return <>
    <button type="button" className="secondary small ws-delete-link" disabled={busy || disabled || !records.length}
      onClick={() => {setTargets(records);setResult(null);setError('')}}><Trash2 size={14}/>{title}</button>
    {targets ? createPortal(<Dialog title={title} onClose={() => setTargets(null)} busy={busy}>
      <div className="modal-body ws-delete-body">
        {result ? <>
          <p>已删除 {result.deleted_ids.length} {unit}{entity}，{result.skipped.length} {unit}未删除。</p>
          <ul className="ws-delete-skipped">{result.skipped.map(({id,reason}) => <li key={id}>
            <strong>{targets.find(record => record.id === id)?.name ?? id}</strong><span>{reason}</span>
          </li>)}</ul>
        </> : <>
          <p>确定删除已选的 {targets.length} {unit}{entity}吗？</p>
          <p className="muted">{isTrace ? descriptions.trace : '仅删除所选任务及其结果，原始轨迹保留。未选中的建议报告仍可查看，但无法再跳转到已删除的诊断。'} 删除后无法恢复。</p>
          <p className="muted">有引用关系或仍在运行的记录会保留，并显示未删除原因。</p>
        </>}
        {error ? <p className="error-inline" role="alert">{error}</p> : null}
      </div>
      <footer>
        <button type="button" className="secondary" disabled={busy} onClick={() => setTargets(null)}>{result ? '关闭' : '取消'}</button>
        {result ? null : <button type="button" className="primary ws-delete-confirm" disabled={busy} onClick={() => void remove()}>
          {busy ? '正在删除…' : '确认删除'}
        </button>}
      </footer>
    </Dialog>, document.body) : null}
  </>
}
