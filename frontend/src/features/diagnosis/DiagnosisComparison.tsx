import {ConclusionStatus} from './ConclusionStatus'
import {ArrowUpRight, CircleCheck} from 'lucide-react'
import {engineLabel,engines,uiText} from '../../branding'
import type {DiagnosisSynthesis, EngineName, Evidence, EvidenceSupport, Report, ReviewData, ReviewReason} from '../../types'
import FailureSummary, {currentDiagnosis, legacyStepSummary} from './FailureSummary'
import AttributionCheck from './AttributionCheck'

const synthesisStatusLabels = {
  running: '正在综合已完成的诊断结果…',
  incomplete: '综合评估未完成。',
  not_needed: '业务运行成功，无需评估失败归因。',
  insufficient: '缺少可核验的根因原文，证据不足。',
  failed: '综合评估请求失败。',
}
const supportLabels: Record<EvidenceSupport, string> = {high:'高', medium:'中', low:'低'}
const synthesisFailureLabels = {
  connection: '模型连接失败或超时',
  format: '模型输出未通过 JSON 格式校验',
  empty: '模型未返回评估内容',
  length: '评估输出达到 token 上限并被截断',
  filtered: '模型拒绝返回评估内容或服务触发了内容过滤',
}

export function modelCriticalStep(report?: Report | null) {
  if (report?.task_outcome === 'succeeded' || report?.comparison?.state === 'succeeded'
    || report?.synthesis?.status === 'not_needed') return null
  return report?.synthesis?.critical_step !== undefined ? report.synthesis.critical_step : report?.attribution?.critical_step ?? null
}

function ExplanationSources({synthesis, onJump}: {
  synthesis?:DiagnosisSynthesis; onJump:(evidence:Evidence)=>void
}) {
  if (synthesis?.strategy !== 'lightweight_v1' || synthesis.status !== 'completed' || !synthesis.diagnosis) return null
  const source = synthesis.explanation_source
  return <div className="synthesis-sources">
    <span className="muted">{source ? `复用 ${engineLabel(source)} 的同一步分析` : '模型依据原文补充解释'}</span>
    {synthesis.evidence.map(item=>item.step != null
      ? <button type="button" key={item.step} className="text-button" onClick={()=>onJump(item)}>
        {item.step === synthesis.critical_step ? '关键原文' : '相关原文'} #{item.step}
      </button>
      : <details key="task"><summary>任务要求</summary><p>{item.quote}</p></details>)}
  </div>
}

export default function DiagnosisComparison({report, onJump, onEngine, reviewWaived, outdated, review, reviewReasons}: {
  report: Report; onJump: (evidence: Evidence) => void; onEngine: (engine: EngineName) => void;
  reviewWaived: boolean; outdated?:boolean; review?: ReviewData; reviewReasons?:ReviewReason[]
}) {
  const comparison = report.comparison
  const synthesis = report.synthesis
  const sameStep = comparison?.state === 'same_step'
  const agreed = comparison?.state === 'aligned' || sameStep
  const included = comparison?.engines
  const modelStep = modelCriticalStep(report)
  const chronology = synthesis?.status === 'completed' ? synthesis.chronology : undefined
  const verification = synthesis?.verification?.status
  const diagnosis = currentDiagnosis(synthesis, review)
  const summary = review ? review.summary : legacyStepSummary(report) || synthesis?.summary
  const originalDiagnosis = synthesis?.status === 'completed' ? synthesis.diagnosis : undefined
  const showOriginal = !diagnosis && (originalDiagnosis || synthesis?.summary !== summary)
  const reviewedStep = review?.decision === 'rejected' ? null : review?.critical_step
  const finalStep = reviewedStep ?? modelStep
  const showStep = report.task_outcome !== 'succeeded' && comparison?.state !== 'succeeded' && synthesis?.status !== 'not_needed'
  const stepLabel = reviewedStep != null ? '人工复核关键步骤' : review && modelStep != null ? '原综合关键步骤'
    : agreed && finalStep != null ? '一致关键步骤' : '综合关键步骤'
  const synthesisError = synthesis?.status === 'failed' && synthesis.failure
    ? synthesis.failure === 'http' ? `模型服务返回 HTTP ${synthesis.http_status}` : synthesisFailureLabels[synthesis.failure]
    : null
  return <div className="diagnosis-comparison">
    <section className="diagnosis-summary">
    <div className="section-title"><h2>综合结论</h2>
      {outdated ? <span className="muted">历史结论</span> : showStep && comparison ?
        <ConclusionStatus status={review?.decision??(reviewWaived?'waived':null)} step={review?reviewedStep:modelStep}/> : null}
    </div>
    {showStep && (finalStep != null ? <button type="button" className="synthesis-step" onClick={() => onJump({step:finalStep, quote:''})}>
      <span className="synthesis-step-label">{stepLabel} <strong>#{finalStep}</strong></span>
      <span className="synthesis-step-action">定位轨迹 <ArrowUpRight size={18} aria-hidden="true"/></span>
    </button> : <div className="synthesis-step-empty"><strong>{stepLabel}</strong> · 暂无有效候选步骤</div>)}
    <div className="diagnosis-summary-text" role="region" aria-label="综合结论正文" tabIndex={0}>
    {!review&&!reviewWaived&&!outdated?<AttributionCheck check={report.attribution_check} reasons={reviewReasons} onJump={onJump}/>:null}
    {diagnosis ? <FailureSummary diagnosis={diagnosis} step={modelStep} basis={synthesis?.attribution_basis} onJump={onJump}/>
      : review ? <div className="review-note"><CircleCheck size={15}/><div>{review.decision==='rejected'?'已驳回':'人工复核结论'}<p>{review.summary}</p></div></div>
      : summary ? <p className="synthesis-text">{summary}</p> : null}
    {diagnosis && <ExplanationSources synthesis={synthesis} onJump={onJump}/>}
    {showOriginal && synthesis?.summary ? <details className="original-synthesis">
      <summary>查看原综合结论</summary>
      {originalDiagnosis
        ? <FailureSummary diagnosis={originalDiagnosis} step={modelStep} basis={synthesis.attribution_basis} onJump={onJump}/>
        : <p className="synthesis-text">{synthesis.summary}</p>}
      <ExplanationSources synthesis={synthesis} onJump={onJump}/>
    </details> : null}
    {synthesis?.status !== 'completed' ? <p className="muted">{synthesis ? synthesisStatusLabels[synthesis.status]
      : comparison ? '可查看各引擎原始结论。' : '等待引擎诊断结果…'}
      {synthesisError ? ` ${synthesisError}。` : null}
      {modelStep != null ? '关键步骤依据已完成的引擎诊断。' : null}</p> : null}
    {sameStep ? <p className="muted">部分引擎缺少可核验的原文引用，可点击关键步骤查看轨迹。</p> : null}
    </div>
    </section>
    <div className="inspector-scroll diagnosis-candidates" role="region" aria-label="引擎结论" tabIndex={0}>
    {synthesis?.single_engine ? <p className="muted">仅 {engineLabel(synthesis.single_engine)} 提供了有效候选，请核对该步原文。</p>
    : included && included.length >= 2 && synthesis?.status !== 'not_needed' ? <p className="muted">
      纳入综合评估 {included.length} 路{comparison?.state === 'incomplete' ? '，部分引擎未完成。' : ''}
    </p> : null}
    {synthesis?.auxiliary_candidates?.length ? <section className="synthesis-auxiliary" aria-label="上游辅助候选">
      <div><strong>上游辅助候选</strong><span className="muted">仅供回查，不参与选步</span></div>
      <div>{synthesis.auxiliary_candidates.map(item=>
        <button type="button" className="engine-candidate-step" key={item.step}
          onClick={()=>onJump({step:item.step,quote:''})}>
          <strong>#{item.step}</strong>
          {item.direct_input ? '可能的输入来源' : item.reaches_both ? '关联两路候选' : '可能影响所选步骤'}
          <ArrowUpRight size={14} aria-hidden="true"/>
        </button>)}</div>
    </section> : null}
    {synthesis?.tie_break === 'primary' ? <p className="muted">候选同分，优先展示主引擎定位的步骤。</p> : null}
    {synthesis?.tie_break === 'earliest' ? <p className="muted">候选同分，优先展示轨迹中较早的候选步骤。</p> : null}
    {synthesis?.tie_break === 'model' ? <p className="muted">候选同分，采用有原文依据的模型推荐。{synthesis.model_recommendation?.reason}</p> : null}
    {chronology?.origin && modelStep != null && <p className="muted">
      {chronology.origin.engines.map(engineLabel).join('、')} 的中间记录都提到更早的步骤 #{modelStep}。综合分析根据原文补充定位到这一步。
      <button className="text-button" type="button" onClick={() => onJump({step:chronology.first_step,quote:''})}>
        查看原最早候选 #{chronology.first_step}
      </button>
    </p>}
    {chronology && !chronology.origin && modelStep != null && (modelStep === chronology.first_step
      ? <p className="muted">综合分析保留最早候选 #{modelStep}。
        {verification === 'failed' || verification === 'budget_exhausted' ? '补充核验未完成。' : '现有证据不足以排除这一步。'}</p>
      : chronology.exceptions.map(item => <p className="muted" key={item.step}>
        综合分析选择 #{modelStep}，排除 #{item.step}。{item.reason}
        {item.repair_step != null && <button className="text-button" type="button"
          onClick={() => onJump({step:item.repair_step, quote:''})}>查看修复步骤 #{item.repair_step}</button>}
        {item.proof_step != null && <button className="text-button" type="button"
          onClick={() => onJump({step:item.proof_step, quote:''})}>查看核验步骤 #{item.proof_step}</button>}
      </p>))}
    {engines.map(engine => {
      const run = report.engine_runs?.[engine]
      if (!run) return null
      const current = comparison?.primary === engine ? report : run.report
      const conclusion = current?.attribution
      const step = conclusion?.critical_step
      const assessment = synthesis?.status === 'completed' ? synthesis.assessments?.[engine] : undefined
      const showMissingStep = showStep && run.status === 'completed' && step == null
      const legacyReference = engine === 'chief' && !included && comparison && run.status === 'completed'
      return <section key={engine} className="instance-card">
        <div className="instance-top"><h3>{engineLabel(engine)}</h3>
          {legacyReference ? <span className="mini-meta">历史复核参考</span> : null}
          {!assessment ? <span className="mini-meta">{run.status === 'completed' ? '已完成' : run.status === 'failed' ? '失败' : '运行中'}</span> : null}
        </div>
        {step != null || showMissingStep || assessment ? <div className="engine-candidate">
          {step != null ? <button type="button" className="engine-candidate-step"
            onClick={() => onJump({step, quote:''})}>关键步骤 <strong>#{step}</strong>
            <ArrowUpRight size={14} aria-hidden="true"/>
          </button> : showMissingStep ? <span className="engine-candidate-confidence">关键步骤未确定</span> : null}
          {assessment ? <span className="engine-candidate-confidence" title={assessment.reason}>候选置信度 <strong>{supportLabels[assessment.support] ?? '低'}</strong></span> : null}
        </div> : null}
        {run.error || conclusion?.summary ? <p>{run.error ? uiText(run.error) : conclusion?.summary}</p> : null}
        <button type="button" className="text-button" onClick={() => onEngine(engine)}>查看{engineLabel(engine)}详情</button>
      </section>
    })}
    </div>
  </div>
}
