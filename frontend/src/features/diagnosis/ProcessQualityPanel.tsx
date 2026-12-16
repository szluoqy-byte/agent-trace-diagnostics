import {ArrowUpRight,RotateCcw} from 'lucide-react'
import {useState} from 'react'
import type {Evidence,Job,ProcessQuality,QualityFinding,RecoveryVerdict} from '../../types'

const statuses = {completed:'已评估',partial:'仅评估部分调用',insufficient:'证据不足',not_applicable:'未记录工具异常'}
const verdicts = {appropriate:'恢复合理',needs_improvement:'可改进',insufficient:'证据不足',not_assessed:'未纳入评估'}
const recoveryOrder:RecoveryVerdict[] = ['needs_improvement','insufficient','not_assessed','appropriate']
const CASES_PER_GROUP = 8

const deliveryReasons:Record<string,string> = {
  completion_reference:'完成事件引用了已采集的 assistant 消息。',
  assistant_event:'从本轮已采集的 assistant 消息提取。',
  agent_output:'从根 Agent 的输出提取。',
  model_output:'从本轮可核验的模型输出提取。',
  no_candidate:'未找到本轮的交付候选。',
  empty:'候选事件没有可读取的交付内容。',
  external_reference:'候选引用的外部正文未随轨迹采集。',
  missing_reference:'完成事件引用的消息未在本轮找到。',
  ambiguous_output:'同一次调用返回多个候选，无法确认实际采用的输出。',
  ambiguous_reference:'完成事件引用了多条同 ID 的消息，无法唯一定位。',
  ambiguous_scope:'轨迹中有多个执行范围，无法确认交付归属。',
  prior_turn:'候选输出来自之前的交互轮次。',
  failed_output:'候选输出记录了错误、拒绝或内容拦截。',
  intermediate:'候选仍处于工具调用或其他未完成阶段。',
  later_tool:'候选之后还有工具活动，缺少可核验的后续交付。',
}

function DeliveryEvidence({efficiency,onJump}: {efficiency:ProcessQuality['efficiency']; onJump:(e:Evidence)=>void}) {
  const delivery = efficiency.delivery
  if (!delivery) return null
  const source = delivery.evidence
  const found = efficiency.coverage?.delivery !== 'missing'
  return <div className="quality-delivery">
    <strong>最终交付 · {found ? '已识别' : '待补充'}</strong>
    <p>{Object.hasOwn(deliveryReasons,delivery.reason) ? deliveryReasons[delivery.reason] : '可在执行轨迹中核对原文。'}</p>
    {source ? <button type="button" className="text-button"
      onClick={()=>onJump({span_id:source.span_id,step:source.step,quote:''})}>
      {found ? '查看交付来源' : '查看相关调用'} #{source.call_number} {source.title}
      <ArrowUpRight size={14} aria-hidden="true"/>
    </button> : null}
  </div>
}

function EfficiencyEvidence({efficiency}: {efficiency:ProcessQuality['efficiency']}) {
  if (efficiency.status === 'completed') return null
  if (!efficiency.tool_calls) return <p>未采集到工具调用。</p>
  const coverage = efficiency.coverage
  if (!coverage) return efficiency.status === 'insufficient'
    ? <p>历史报告未保存证据缺口明细。重新评估后可查看缺失项目。</p> : null
  const inspected = coverage.inspected_calls ?? (coverage.unexpanded_payload != null
    ? efficiency.tool_calls - coverage.unexpanded_payload : undefined)
  const hasPayloadBreakdown = coverage.truncated_payload != null && coverage.unavailable_payload != null
  return <ul className="quality-coverage">
    {coverage.delivery === 'missing' ? <li>未识别到可核对的最终交付，未评估冗余调用。</li> : null}
    {coverage.delivery === 'partial' ? <li>最终交付仅部分纳入证据，评估结果仅覆盖已核对的调用。</li> : null}
    {inspected != null ? <li>本轮尝试读取 {inspected} 次调用的正文。</li> : null}
    <li>{coverage.complete_calls} 次调用具备完整的入参与返回值。</li>
    {coverage.missing_arguments ? <li>{coverage.missing_arguments} 次缺少入参。</li> : null}
    {coverage.missing_result ? <li>{coverage.missing_result} 次缺少返回值。</li> : null}
    {coverage.truncated_payload ? <li>{coverage.truncated_payload} 次调用的正文超出评估长度预算。</li> : null}
    {coverage.unavailable_payload ? <li>{coverage.unavailable_payload} 次调用的归档正文或引用未能完整读取。</li> : null}
    {!hasPayloadBreakdown && coverage.partial_payload ? <li>{coverage.partial_payload} 次报文超出评估长度或含未展开的外部引用。</li> : null}
    {coverage.outside_budget ? <li>{coverage.outside_budget} 次证据完整的调用因评估条数上限未纳入。</li> : null}
    {coverage.unexpanded_payload ? <li>{coverage.unexpanded_payload} 次调用因评估条数上限未读取正文。</li> : null}
  </ul>
}

function Finding({item, onJump}: {item:QualityFinding; onJump:(e:Evidence)=>void}) {
  return <article className="instance-card quality-finding">
    <p>{item.reason}</p>
    {item.suggestion ? <p><strong>建议</strong> {item.suggestion}</p> : null}
    <ul className="quality-evidence">
      {item.evidence.map(source => <li key={source.span_id}>
        <button type="button" className="text-button" onClick={() => onJump({span_id:source.span_id,step:source.step,quote:''})}>
          查看调用 #{source.call_number} {source.title}<ArrowUpRight size={14} aria-hidden="true"/>
        </button>
      </li>)}
    </ul>
  </article>
}

function RecoveryGroup({verdict, items, onJump}: {
  verdict:RecoveryVerdict; items:QualityFinding[]; onJump:(e:Evidence)=>void
}) {
  const [open,setOpen] = useState(verdict !== 'appropriate')
  const [limit,setLimit] = useState(CASES_PER_GROUP)
  return <details className="quality-recovery-group" open={open} onToggle={event=>setOpen(event.currentTarget.open)}>
    <summary>{verdicts[verdict]} · {items.length} 次</summary>
    {open ? <>
      {items.slice(0,limit).map(item=><Finding key={item.evidence[0].span_id} item={item} onJump={onJump}/>)}
      {items.length > limit ? <button type="button" className="text-button" onClick={()=>setLimit(value=>value+CASES_PER_GROUP)}>
        显示更多（剩余 {items.length-limit} 次）
      </button> : null}
    </> : null}
  </details>
}

function RecoveryResults({recovery,onJump}: {recovery:ProcessQuality['recovery']; onJump:(e:Evidence)=>void}) {
  const groups = recoveryOrder.map(verdict=>({verdict,items:recovery.assessments.filter(item=>item.verdict===verdict)}))
  const missing = Math.max(0,recovery.error_calls-recovery.assessments.length)
  return <>
    {recovery.error_calls ? <dl className="quality-breakdown">
      {groups.map(({verdict,items})=><div key={verdict}>
        <dt>{verdicts[verdict]}</dt><dd>{items.length + (verdict === 'not_assessed' ? missing : 0)} 次</dd>
      </div>)}
    </dl> : null}
    {groups.filter(({items})=>items.length).map(({verdict,items})=>
      <RecoveryGroup key={verdict} verdict={verdict} items={items} onJump={onJump}/>)}
    {missing ? <p>{missing} 次异常的明细未保存在历史报告中。重新评估后可查看原因。</p> : null}
    {recovery.status === 'insufficient' && !recovery.error_calls ? <p>当前采集内容不足以判断工具异常及后续动作。</p> : null}
  </>
}

export default function ProcessQualityPanel({job,onJump,onRegenerate,busy}: {
  job:Job; onJump:(e:Evidence)=>void; onRegenerate?:()=>Promise<void>; busy:boolean
}) {
  const quality = job.result?.process_quality
  const efficiency = quality?.efficiency
  const recovery = quality?.recovery
  const candidates = efficiency?.candidate_calls ?? (efficiency?.model_unassessed != null
    ? efficiency.assessed_calls + efficiency.model_unassessed : undefined)
  return <section className="panel inspector process-quality-panel" aria-label="过程质量评估">
    <div className="panel-heading">
      <h2>过程质量评估 <span className="engine-badge">TRACE-S</span></h2>
      {onRegenerate ? <button type="button" className="secondary small" disabled={busy}
        aria-label="重新运行过程评估" title="重新运行 TRACE-S 过程评估" onClick={() => void onRegenerate()}>
        <RotateCcw size={15} aria-hidden="true"/>
      </button> : null}
    </div>
    <div className="inspector-scroll process-quality">
      {efficiency && recovery ? <>
        <section aria-label="执行效率">
          <div className="section-title"><h3>执行效率</h3>
            <span className={'status-tag' + (efficiency.status === 'completed' ? ' green' : '')}>
              {efficiency.model_unassessed && !efficiency.assessed_calls ? '模型评估未完成' : statuses[efficiency.status]}</span></div>
          <p className="muted">全轨迹覆盖 {efficiency.assessed_calls} / {efficiency.tool_calls} 次调用
            {efficiency.score != null ? ` · 调用效率 ${Math.round(efficiency.score * 100)}%` : ''}</p>
          {candidates != null && candidates > 0 ? <p className="muted">本轮候选完成 {efficiency.assessed_calls} / {candidates} 次</p> : null}
          {efficiency.model_unassessed ? <p className="muted">{efficiency.model_unassessed} 次调用未获得可核验的模型评估。
            {efficiency.model_invalid_json ? `其中 ${efficiency.model_invalid_json} 次因模型响应无法解析为 JSON。` : ''}</p> : null}
          <DeliveryEvidence efficiency={efficiency} onJump={onJump}/>
          <EfficiencyEvidence efficiency={efficiency}/>
          {efficiency.findings.map(item => <Finding key={item.evidence[0].span_id} item={item} onJump={onJump}/>)}
          {!efficiency.findings.length && (efficiency.status === 'completed' || efficiency.status === 'partial')
            ? <p>本次评估范围内未发现明确可避免的调用。</p> : null}
        </section>
        <section aria-label="异常恢复">
          <div className="section-title"><h3>异常恢复</h3>
            <span className={'status-tag' + (recovery.status === 'completed' ? ' green' : '')}>
              {recovery.model_unassessed && !recovery.assessed_errors ? '模型评估未完成' :
                recovery.status === 'partial' ? '仅评估部分异常' : statuses[recovery.status]}</span></div>
          <p className="muted">已评估 {recovery.assessed_errors} / {recovery.error_calls} 次已记录工具异常
            {recovery.score != null ? ` · 恢复合理率 ${Math.round(recovery.score * 100)}%` : ''}</p>
          {recovery.model_invalid_json ? <p className="muted">{recovery.model_invalid_json} 次异常因模型响应无法解析为 JSON 未完成评估。</p> : null}
          <RecoveryResults key={job.id} recovery={recovery} onJump={onJump}/>
        </section>
      </> : <div className="empty inspector-empty">
        <h3>{job.status === 'failed' ? '过程评估失败' : job.status === 'queued' ? '等待过程评估' : '正在进行过程评估'}</h3>
        <p>{job.error || (job.status === 'queued' ? '评估开始后将核对已采集的工具调用。' : '正在核对已采集的工具调用。')}</p>
      </div>}
    </div>
  </section>
}
