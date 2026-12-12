export const categories = [
  ['primary','主要调用'], ['all','全部'], ['message','消息'], ['model','模型调用'], ['tool','工具调用'], ['issue','异常调用'],
  ['delivery','最终交付'], ['other','其他事件'],
] as const
export type TraceCategory = (typeof categories)[number][0]
export type CallFilter = 'primary'|'all'|'model'|'tool'|'issue'
export interface CallSummary {
  span_id: string
  title: string
  kind: string | number
  duration_us: number | null
  recorded_issue?: 'timeout'|'content_filter'|'error'|null
}
export interface StepSource {
  step:number
  span_id:string
  primary:boolean
  event_type?:string
  exit_code?:number
  decision?:string
}
export interface ExecutionSummary {
  calls:CallSummary[]
  message_sources:StepSource[]
}

export function primaryCall(call:CallSummary) {
  return ['model','tool'].includes(callCategory(call.kind)) || call.kind==='APPROVAL' || !!call.recorded_issue
}

export function callCategory(kind:string|number):Exclude<TraceCategory,'primary'|'all'|'issue'|'delivery'> {
  const type = String(kind).toLowerCase().replace(/[- ]/g,'_')
  if (['llm','model','chat','text_completion','generate_content'].includes(type)) return 'model'
  if (type === 'execute_tool' || type.startsWith('tool')) return 'tool'
  if (type.startsWith('message') || ['user','system','developer'].includes(type)) return 'message'
  return 'other'
}

const issueLabels = {timeout:'超时',content_filter:'内容拦截',error:'报错'}
export function callIssue(call:CallSummary) {
  return call.recorded_issue ? issueLabels[call.recorded_issue] : ''
}

const eventNames:Record<string,string> = {
  'session.header':'会话信息','trace.started':'开始执行','trace.completed':'结束执行',
  'message.observed':'记录消息','context.input_changed':'上下文变化','file_changes.summary':'文件变更',
  'context.compaction.started':'开始压缩上下文','context.compaction.skipped':'跳过压缩',
  'context.compaction.completed':'压缩完成','model.call.started':'模型请求','model.call.completed':'模型返回',
  'model.call.error':'模型报错','tool.queued':'等待调度','tool.started':'开始调用工具',
  'tool.completed':'工具返回','tool.error':'工具报错','tool.failed':'工具失败',
  'approval.requested':'申请审批','approval.resolved':'审批结束',
}
const decisions:Record<string,string> = {pending:'待审批',timeout:'超时',approved:'已通过',denied:'已拒绝',rejected:'已拒绝'}
export function eventLabel(source?:StepSource) {
  if (!source?.event_type) return ''
  const name = Object.hasOwn(eventNames,source.event_type) ? eventNames[source.event_type] : source.event_type
  const decision = source.decision && Object.hasOwn(decisions,source.decision) ? decisions[source.decision] : source.decision
  const extra = source.exit_code!=null ? '退出码 '+source.exit_code : decision
  return extra ? name+' · '+extra : name
}

export function TraceRecordCategories({active,onChange,hasDelivery=false,hasIssues=false,hasPrimary=false}: {
  active:TraceCategory; onChange:(category:TraceCategory)=>void; hasDelivery?:boolean; hasIssues?:boolean; hasPrimary?:boolean
}) {
  return <div className="trace-record-filters" role="group" aria-label="按记录类别筛选">
    {categories.filter(([key])=>(key!=='primary' || hasPrimary) && (key!=='delivery' || hasDelivery) && (key!=='issue' || hasIssues)).map(([key,label])=>
      <button key={key} type="button" aria-pressed={active===key} onClick={()=>onChange(key)}>{label}</button>)}
  </div>
}
