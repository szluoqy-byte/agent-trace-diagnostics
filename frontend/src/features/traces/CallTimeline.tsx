interface TimelineCall {
  span_id: string
  title: string
  number: number
  start_offset_us?: number | null
  end_offset_us?: number | null
  duration_us?: number | null
  depth?: number
}

export function durationLabel(microseconds: number | null) {
  if (microseconds == null) return '耗时未知'
  if (microseconds > 0 && microseconds < 1) return `${Number((microseconds * 1000).toFixed(2))} ns`
  if (microseconds < 1000) return `${Number(microseconds.toFixed(2))} µs`
  const seconds = microseconds >= 1_000_000
  const value = microseconds / (seconds ? 1_000_000 : 1000)
  return `${value.toLocaleString('zh-CN', {maximumFractionDigits: 2})} ${seconds ? 's' : 'ms'}`
}

const clockFormat = new Intl.DateTimeFormat('zh-CN', {
  hour:'2-digit', minute:'2-digit', second:'2-digit', fractionalSecondDigits:3, hourCycle:'h23',
})
const dayFormat = new Intl.DateTimeFormat('zh-CN', {year:'numeric',month:'2-digit',day:'2-digit'})

function timestamp(originUs: number | null | undefined, offsetUs: number | null) {
  if (originUs == null || offsetUs == null) return null
  const date = new Date((originUs + offsetUs) / 1000)
  return Number.isNaN(date.getTime()) ? null : date
}

function offsetLabel(offset: number | null) {
  return offset == null ? '—' : `+${durationLabel(offset)}`
}

function TimeCell({offset, clock}: {offset:number|null; clock:Date|null}) {
  return <span className="execution-waterfall-time">
    {offsetLabel(offset)}
    {clock ? <time dateTime={clock.toISOString()} title={dayFormat.format(clock)}>
      {clockFormat.format(clock)}
    </time> : null}
  </span>
}

export default function CallTimeline({calls, totalUs, originUs, criticalSpan, onOpen}: {
  calls: TimelineCall[]; totalUs: number; originUs?: number | null; criticalSpan?: string; onOpen: (spanId: string) => void
}) {
  const axisUs = Math.max(totalUs, Number.EPSILON)
  const ticks = totalUs > 0 ? [0,1,2,3,4] : [0]
  const origin = timestamp(originUs,0)
  return <div className="execution-waterfall">
    <p className="execution-waterfall-note">
      时间轴以轨迹开始为 0{origin ? ` · ${dayFormat.format(origin)} ${clockFormat.format(origin)}（本地时间）` : ''}
    </p>
    <div className="execution-waterfall-row execution-waterfall-heading">
      <span>调用</span>
      <div className="execution-waterfall-axis" aria-label="距轨迹开始的时间">
        {ticks.map(tick => <span key={tick} style={{left: `${tick * 25}%`}}>
          {durationLabel(totalUs * tick / 4)}
        </span>)}
      </div>
      <span>开始时间</span>
      <span>结束时间</span>
      <span>耗时</span>
    </div>
    {calls.map(call => {
      const start = call.start_offset_us ?? null
      const end = call.end_offset_us ?? null
      const interval = start != null && end != null ? end - start : null
      const duration = interval ?? call.duration_us ?? null
      const point = start ?? end
      const startClock = timestamp(originUs,start), endClock = timestamp(originUs,end)
      const timing = `开始于 ${start == null ? '未采集' : offsetLabel(start)}，结束于 ${end == null ? '未采集' : offsetLabel(end)}，${duration == null ? '耗时未知' : '耗时 '+durationLabel(duration)}`
      const title = `#${call.number} ${call.title}`
      const critical = call.span_id === criticalSpan
      return <button type="button" key={call.span_id} onClick={() => onOpen(call.span_id)}
        className={`execution-waterfall-row execution-waterfall-call${critical ? ' execution-waterfall-critical' : ''}`}
        aria-label={`${title}，${timing}${critical ? '，关键调用' : ''}`} title={`${title} · ${timing}`}>
        <span className="execution-waterfall-name" style={{paddingInlineStart: Math.min(call.depth ?? 0, 5) * 12}}>
          {title}{critical ? <small>关键调用</small> : null}
        </span>
        <span className="execution-waterfall-track" aria-hidden="true">
          {point != null ? <span className={interval == null ? 'execution-waterfall-point' : 'execution-waterfall-bar'}
            style={{left: `min(${point / axisUs * 100}%, calc(100% - ${interval == null ? 6 : 3}px))`,
              width: interval == null ? undefined : `${interval / axisUs * 100}%`}}/> : null}
        </span>
        <TimeCell offset={start} clock={startClock}/>
        <TimeCell offset={end} clock={endClock}/>
        <span className="execution-waterfall-duration">{durationLabel(duration)}</span>
      </button>
    })}
  </div>
}
