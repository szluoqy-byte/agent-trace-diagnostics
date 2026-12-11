import {useState} from 'react'
import {useResource} from '../../workspace'

const fields = [
  ['duration_ms', '耗时', ' ms'],
  ['queue_ms', '排队耗时', ' ms'],
  ['ttft_ms', '首 Token 耗时', ' ms'],
  ['generation_ms', '生成耗时', ' ms'],
  ['attempt_duration_ms', '请求尝试耗时', ' ms'],
  ['tps', '生成速率', ' token/s'],
  ['attempt_count', '请求次数', ''],
  ['retry_count', '重试次数', ''],
  ['input_tokens', '输入 Token', ''],
  ['output_tokens', '输出 Token', ''],
  ['cached_input_tokens', '缓存命中 Token', ''],
  ['cache_creation_input_tokens', '缓存写入 Token', ''],
  ['total_tokens', '总 Token', ''],
] as const

const number = new Intl.NumberFormat('zh-CN', {maximumFractionDigits: 2})
type Metrics = Partial<Record<(typeof fields)[number][0], number>>

function MetricsBody({traceId, step}: {traceId: string; step: number}) {
  const [version, setVersion] = useState(0)
  const {data, error, loading} = useResource<Metrics>(`/traces/${traceId}/gdeclaw/events/${step}/performance`, version)
  if (loading) return <p role="status">正在读取性能指标…</p>
  if (error) return <p role="alert">{error} <button type="button" className="text-button"
    onClick={() => setVersion(value => value + 1)}>重试</button></p>
  if (!data) return null
  const available = fields.filter(([key]) => data[key] != null)
  if (!available.length) return <p className="muted">此步骤未采集性能指标。</p>
  return <dl className="execution-performance-metrics">
    {available.map(([key, label, unit]) => <div key={key}>
      <dt>{label}</dt><dd>{number.format(data[key]!)}{unit}</dd>
    </div>)}
  </dl>
}

export default function GDEClawPerformance({traceId, step}: {traceId: string; step: number}) {
  const [open, setOpen] = useState(false)
  return <details className="execution-performance" onToggle={event => setOpen(event.currentTarget.open)}>
    <summary>性能指标</summary>
    {open ? <MetricsBody traceId={traceId} step={step}/> : null}
  </details>
}
