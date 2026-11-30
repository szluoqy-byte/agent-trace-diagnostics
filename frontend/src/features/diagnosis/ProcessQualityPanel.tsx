import {ArrowUpRight,RotateCcw} from 'lucide-react'
import type {Evidence,Job,QualityFinding} from '../../types'

const statuses = {completed:'已评估',partial:'仅评估部分调用',insufficient:'证据不足',not_applicable:'未记录工具异常'}
const verdicts = {appropriate:'恢复合理',needs_improvement:'可改进',insufficient:'证据不足'}

function Finding({item, verdict, onJump}: {item:QualityFinding; verdict?:string; onJump:(e:Evidence)=>void}) {
  return <article className="instance-card quality-finding">
    {verdict ? <h4>{verdict}</h4> : null}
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

export default function ProcessQualityPanel({job,onJump,onRegenerate,busy}: {
  job:Job; onJump:(e:Evidence)=>void; onRegenerate?:()=>Promise<void>; busy:boolean
}) {
  const quality = job.result?.process_quality
  const efficiency = quality?.efficiency
  const recovery = quality?.recovery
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
            <span className={'status-tag' + (efficiency.status === 'completed' ? ' green' : '')}>{statuses[efficiency.status]}</span></div>
          <p className="muted">已评估 {efficiency.assessed_calls} / {efficiency.tool_calls} 次已采集工具调用
            {efficiency.score != null ? ` · 调用效率 ${Math.round(efficiency.score * 100)}%` : ''}</p>
          {efficiency.findings.map(item => <Finding key={item.evidence[0].span_id} item={item} onJump={onJump}/>)}
          {efficiency.status === 'insufficient' ? <p>需要可核对的工具入参、返回值和最终交付，才能评估冗余调用。</p> : null}
          {!efficiency.findings.length && (efficiency.status === 'completed' || efficiency.status === 'partial')
            ? <p>本次评估范围内未发现明确可避免的调用。</p> : null}
        </section>
        <section aria-label="异常恢复">
          <div className="section-title"><h3>异常恢复</h3>
            <span className={'status-tag' + (recovery.status === 'completed' ? ' green' : '')}>{statuses[recovery.status]}</span></div>
          <p className="muted">已评估 {recovery.assessed_errors} / {recovery.error_calls} 次已记录工具异常
            {recovery.score != null ? ` · 恢复合理率 ${Math.round(recovery.score * 100)}%` : ''}</p>
          {recovery.assessments.map(item => <Finding key={item.evidence[0].span_id}
            item={item} verdict={verdicts[item.verdict]} onJump={onJump}/>)}
          {recovery.status === 'insufficient' && !recovery.assessments.length ? <p>当前采集内容不足以判断工具异常及后续动作。</p> : null}
        </section>
      </> : <div className="empty inspector-empty">
        <h3>{job.status === 'failed' ? '过程评估失败' : job.status === 'queued' ? '等待过程评估' : '正在进行过程评估'}</h3>
        <p>{job.error || (job.status === 'queued' ? '评估开始后将核对已采集的工具调用。' : '正在核对已采集的工具调用。')}</p>
      </div>}
    </div>
  </section>
}
