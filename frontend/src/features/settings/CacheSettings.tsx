import {useState} from 'react'
import {Trash2} from 'lucide-react'
import {api} from '../../api'
import {Dialog} from '../../components/Dialog'
import {engineLabel, engines} from '../../branding'
import {useResource, useWorkspace} from '../../workspace'

const cachePath = '/cache'
const cacheEngines = [...engines, 'trace'] as const
type CacheEngine = typeof cacheEngines[number]
const numberFormat = new Intl.NumberFormat('zh-CN', {maximumFractionDigits:1})

interface CacheUsage {
  files:number
  size_bytes:number
}

function cacheLabel(engine:CacheEngine) {
  return engine === 'trace' ? 'TRACE-S' : engineLabel(engine)
}

function sizeLabel(bytes:number) {
  if (bytes >= 1024 ** 3) return `${numberFormat.format(bytes / 1024 ** 3)} GiB`
  if (bytes >= 1024 ** 2) return `${numberFormat.format(bytes / 1024 ** 2)} MiB`
  if (bytes >= 1024) return `${numberFormat.format(bytes / 1024)} KiB`
  return `${numberFormat.format(bytes)} B`
}

export default function CacheSettings() {
  const {action, busy, notify, refresh, version} = useWorkspace()
  const {data, error, loading} = useResource<Record<CacheEngine, CacheUsage>>(cachePath, version)
  const [selected, setSelected] = useState<CacheEngine | null>(null)
  const [clearError, setClearError] = useState('')

  async function clear() {
    if (busy || !selected) return
    setClearError('')
    const removed = await action(() => api<CacheUsage>(`${cachePath}/${selected}`, {method:'DELETE'}), undefined, setClearError)
    if (!removed) return
    setSelected(null)
    notify(removed.files
      ? `已清理 ${cacheLabel(selected)} 的 ${numberFormat.format(removed.files)} 个缓存文件，释放 ${sizeLabel(removed.size_bytes)}`
      : `${cacheLabel(selected)} 当前没有需要清理的缓存`)
  }

  return <>
    <p className="muted cache-settings-intro">缓存用于复用模型结果。清理后，对应算法会在后续分析时按需重新请求模型。</p>
    {loading ? <p className="model-settings-empty" role="status">正在读取缓存占用…</p> : null}
    {error ? <div className="model-settings-empty" role="alert">
      {error} <button type="button" className="text-button" onClick={refresh}>重新加载</button>
    </div> : null}
    {data && !error ? <div className="cache-settings-grid">
      {cacheEngines.map(engine => <section key={engine} className="ws-surface cache-settings" aria-labelledby={`cache-heading-${engine}`}>
        <div className="model-settings-heading">
          <h2 id={`cache-heading-${engine}`}>{cacheLabel(engine)} 缓存</h2>
          <button type="button" className="secondary ws-delete-link" disabled={busy || !data[engine].files}
            onClick={() => {setClearError('');setSelected(engine)}}><Trash2 size={15} aria-hidden="true"/>清理缓存</button>
        </div>
        <dl className="cache-usage">
          <div><dt>缓存占用</dt><dd>{sizeLabel(data[engine].size_bytes)}</dd></div>
          <div><dt>缓存文件</dt><dd>{numberFormat.format(data[engine].files)} 个</dd></div>
        </dl>
      </section>)}
    </div> : null}
    {selected ? <Dialog title={`清理 ${cacheLabel(selected)} 缓存`} onClose={() => setSelected(null)} busy={busy}>
      <div className="modal-body ws-delete-body">
        <p>确定清理当前工作区的 {cacheLabel(selected)} 缓存吗？</p>
        <p className="muted">已有轨迹、分析报告、改进建议和复核记录会保留。</p>
        {clearError ? <p className="error-inline" role="alert">{clearError}</p> : null}
      </div>
      <footer>
        <button type="button" className="secondary" disabled={busy} onClick={() => setSelected(null)}>取消</button>
        <button type="button" className="primary ws-delete-confirm" disabled={busy} onClick={() => void clear()}>
          {busy ? '正在清理…' : '确认清理'}
        </button>
      </footer>
    </Dialog> : null}
  </>
}
