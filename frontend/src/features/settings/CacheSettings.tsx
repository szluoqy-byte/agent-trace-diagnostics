import {useState} from 'react'
import {Trash2} from 'lucide-react'
import {api} from '../../api'
import {Dialog} from '../../components/Dialog'
import {useResource, useWorkspace} from '../../workspace'

const cachePath = '/cache/trajdebug'
const numberFormat = new Intl.NumberFormat('zh-CN', {maximumFractionDigits:1})

interface CacheUsage {
  files:number
  size_bytes:number
}

function sizeLabel(bytes:number) {
  if (bytes >= 1024 ** 3) return `${numberFormat.format(bytes / 1024 ** 3)} GiB`
  if (bytes >= 1024 ** 2) return `${numberFormat.format(bytes / 1024 ** 2)} MiB`
  if (bytes >= 1024) return `${numberFormat.format(bytes / 1024)} KiB`
  return `${numberFormat.format(bytes)} B`
}

export default function CacheSettings() {
  const {action, busy, notify, refresh, version} = useWorkspace()
  const {data, error, loading} = useResource<CacheUsage>(cachePath, version)
  const [open, setOpen] = useState(false)
  const [clearError, setClearError] = useState('')

  async function clear() {
    if (busy) return
    setClearError('')
    const removed = await action(() => api<CacheUsage>(cachePath, {method:'DELETE'}), undefined, setClearError)
    if (!removed) return
    setOpen(false)
    notify(removed.files ? `已清理 ${numberFormat.format(removed.files)} 个缓存文件，释放 ${sizeLabel(removed.size_bytes)}` : '当前没有需要清理的缓存')
  }

  return <section className="ws-surface cache-settings" aria-labelledby="cache-heading">
    <div className="model-settings-heading">
      <div>
        <h2 id="cache-heading">TrajDebug-S 缓存</h2>
        <p>保存诊断和历史改进建议使用的模型返回。清理后，后续分析会按需重新调用模型。</p>
      </div>
      <button type="button" className="secondary ws-delete-link" disabled={busy || !!error || !data?.files}
        onClick={() => {setClearError('');setOpen(true)}}><Trash2 size={15} aria-hidden="true"/>清理缓存</button>
    </div>
    {loading ? <p className="model-settings-empty" role="status">正在读取缓存占用…</p> : null}
    {error ? <div className="model-settings-empty" role="alert">
      {error} <button type="button" className="text-button" onClick={refresh}>重新加载</button>
    </div> : null}
    {data && !error ? <dl className="cache-usage">
      <div><dt>缓存占用</dt><dd>{sizeLabel(data.size_bytes)}</dd></div>
      <div><dt>缓存文件</dt><dd>{numberFormat.format(data.files)} 个</dd></div>
    </dl> : null}
    {open ? <Dialog title="清理 TrajDebug-S 缓存" onClose={() => setOpen(false)} busy={busy}>
      <div className="modal-body ws-delete-body">
        <p>确定清理当前工作区的 TrajDebug-S 缓存吗？</p>
        <p className="muted">已有轨迹、分析报告、改进建议和复核记录会保留。</p>
        {clearError ? <p className="error-inline" role="alert">{clearError}</p> : null}
      </div>
      <footer>
        <button type="button" className="secondary" disabled={busy} onClick={() => setOpen(false)}>取消</button>
        <button type="button" className="primary ws-delete-confirm" disabled={busy} onClick={() => void clear()}>
          {busy ? '正在清理…' : '确认清理'}
        </button>
      </footer>
    </Dialog> : null}
  </section>
}
