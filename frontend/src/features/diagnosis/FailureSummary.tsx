import {ArrowUpRight} from 'lucide-react'
import type {DiagnosisSynthesis, Evidence, Report, ReviewData, SynthesisDiagnosis} from '../../types'

// Older summaries compare engines. Use only a diagnosis of the actual selected step.
export function legacyStepSummary(report?:Report) {
  if (!report) return
  const synthesis = report.synthesis
  if (synthesis?.status !== 'completed' || synthesis.strategy || synthesis.diagnosis || synthesis.critical_step == null) return
  const engine = synthesis.preferred_engine
  if (!engine) return
  const source = engine === report.comparison?.primary ? report : report.engine_runs?.[engine]?.report
  const attribution = source?.attribution
  if (attribution?.critical_step === synthesis.critical_step) return attribution.summary?.trim()
}

export function currentDiagnosis(synthesis?:DiagnosisSynthesis, review?:ReviewData) {
  if (synthesis?.status !== 'completed') return
  if (review && (review.decision !== 'confirmed' || review.critical_step !== synthesis.critical_step
    || review.summary !== synthesis.summary)) return
  return synthesis.diagnosis
}

export default function FailureSummary({diagnosis, step, basis, onJump}: {
  diagnosis:SynthesisDiagnosis; step:number|null; basis?:DiagnosisSynthesis['attribution_basis']; onJump:(evidence:Evidence)=>void
}) {
  const {root_cause, symptom, issue_type, module, causal_chain} = diagnosis
  const attribution = basis?.step === step ? basis : undefined
  return <div className="failure-summary">
    <dl className="failure-facts">
      <div className="failure-root"><dt>{attribution ? '主要根因' : '根因'}</dt><dd>{root_cause || '待确认'}</dd></div>
      {attribution && <>
        <div><dt>判断依据</dt><dd>{attribution.reason}</dd></div>
        <div><dt>其他因素</dt><dd>{attribution.factors.map(item=>
          <div className="failure-factor" key={item.step}>
            <button type="button" className="text-button" title="查看轨迹原文"
              onClick={()=>onJump({step:item.step,quote:''})}>#{item.step}</button>
            <span>{item.explanation}</span>
          </div>)}</dd></div>
      </>}
      {symptom ? <div><dt>问题现象</dt><dd>{symptom}</dd></div> : null}
      {issue_type ? <div><dt>问题类型</dt><dd>{issue_type}</dd></div> : null}
      {module ? <div><dt>涉及模块</dt><dd>{module}</dd></div> : null}
    </dl>
    {causal_chain?.length ? <section className="failure-chain">
      <h3>因果链路</h3>
      <ol>{causal_chain.map(({event, evidence})=>
        <li key={evidence.step}>
          <button type="button" className={evidence.step === step ? 'is-critical' : ''}
            title="查看轨迹原文" onClick={()=>onJump(evidence)}>
            <span>#{evidence.step}</span>
            <span>{event}</span>
            <ArrowUpRight size={15} aria-hidden="true"/>
          </button>
        </li>
      )}</ol>
    </section> : null}
  </div>
}
