import type {EngineFinding} from '../../types'
import Brief from '../../components/Brief'
import {Headline, KeyEvidence, ReportCitations, ReportColumns, SectionLink, StepLink, validStep, type DetailProps} from './ReportParts'

interface Candidate {step_index?:number | null; agent_name?:string | null}
interface ProbeDecision {upper_range?:number[]; lower_range?:number[]; selected_half?:string}
interface AuditEntry {
  stage:string
  payload?:Candidate & {
    strategy?:string; candidate?:Candidate; verdict?:string
    decisions?:ProbeDecision[]; final_window?:number[]
  }
}
interface Proposal {
  target_event_id?:string; summary?:string; suggestion_text?:string
  side_effects?:string[]; requires_human_approval?:boolean
}
interface NativeOutput {
  audit?:AuditEntry[]
  findings?:EngineFinding[]
  recovery?:{proposals?:Proposal[]; primary?:Proposal}
}

const verdicts: Record<string,string> = {
  agreement:'两路一致', 'aao_empty->moe':'全局未定位，采用结构排查', 'moe_empty->aao':'结构排查未定位，采用全局判断',
  'arbitrate->aao':'采纳全局判断', 'arbitrate->moe':'采纳结构排查',
}

function AttributionPath({audit, props}: {audit:AuditEntry[]; props:DetailProps}) {
  const global = audit.find(a=>a.stage==='global_read')?.payload
  const probe = audit.find(a=>a.stage==='structure_probe')?.payload
  const final = audit.find(a=>a.stage==='cross_examine')?.payload
  if (!global && !probe && !final) return null
  const strategy = probe?.strategy==='bisect' ? '二分排查' : probe?.strategy==='cascade' ? '级联排查' : '结构排查'
  const verdict = final?.verdict
  const step = final?.candidate?.step_index
  const agreed = verdict==='agreement' && validStep(step,props.stepCount) && step===global?.step_index
    && step===probe?.candidate?.step_index && step===props.report.attribution?.critical_step
  const choices = [
    global && {label:'全局判断', candidate:global, detail:global.agent_name},
    probe && {label:strategy, candidate:probe.candidate, detail:probe.candidate?.agent_name},
    final && {label:'交叉裁决', candidate:final.candidate, detail:verdict && (verdicts[verdict] ?? verdict)},
  ]
  const rounds = probe?.decisions ?? []
  const window = probe?.final_window ?? []
  return <>
    <h3>归因过程</h3>
    {agreed ? <div className="report-row">全局判断与{strategy}一致，均定位到
      <StepLink step={step} label="步骤 " nav={props}/>
    </div> : <ol className="attribution-path">{choices.map(choice=>choice && <li key={choice.label}>
      <span>{choice.label}</span>
      <StepLink step={choice.candidate?.step_index} label="步骤 " nav={props}/>
      {choice.detail && <small>{choice.detail}</small>}
    </li>)}</ol>}
    {rounds.length || window.length ? <details className="report-probe">
      <summary>查看{strategy}范围{rounds.length ? ' · ' + rounds.length + ' 轮' : ''}</summary>
      {rounds.map((round,i)=>{
        const range = round.selected_half==='upper' ? round.upper_range : round.selected_half==='lower' ? round.lower_range : null
        if (!range?.length || !range.every(step=>validStep(step,props.stepCount))) return null
        return <p key={i}>第 {i+1} 轮保留　{[...new Set(range)].map(step=>'#'+step).join(' – ')}</p>
      })}
      {window.length > 0 && <div className="report-row">最终范围
        {window.map((step,i)=><StepLink key={i} step={step} nav={props}/>)}
      </div>}
    </details> : null}
  </>
}

function Findings({items, props, detection=false}: {items:EngineFinding[]; props:DetailProps; detection?:boolean}) {
  if (!items.length) return null
  return <section className="finding-list">
    <h3>{detection ? '规则检测线索' : '诊断发现'}</h3>
    {detection && <p className="report-meta">规则命中仅作排查线索，最终归因见诊断结论。</p>}
    {items.map((item,i)=>{
      const mode = item.failure_mode
      const root = !detection && mode?.mode_id==='attribution.root_cause'
      return <article key={i} className="report-item">
        <div className="report-row">
          <h4>{root ? '根因定位' : mode?.name || mode?.mode_id || '诊断线索'}</h4>
          {item.step_index != null && <StepLink step={item.step_index} label="步骤 " nav={props}/>}
          {item.agent_name && <span className="report-meta">{item.agent_name}</span>}
          {mode?.name && mode.mode_id && <code className="report-code">{mode.mode_id}</code>}
        </div>
        {!root && mode?.description && <p><Brief text={mode.description}/></p>}
        {item.evidence?.map((text,j)=><p key={j} className="finding-evidence"><Brief text={text}/></p>)}
        {item.suggestion && <p><b>建议</b>　<Brief text={item.suggestion}/></p>}
      </article>
    })}
  </section>
}

function Recovery({props, proposals, fixes}: {props:DetailProps; proposals:Proposal[]; fixes:string[]}) {
  if (!fixes.length && !proposals.length) return <p className="muted">本次诊断没有恢复建议。</p>
  return <>
    <div className="report-row"><h3>恢复推演</h3><span className="report-meta">仅为建议，未执行重试</span></div>
    {fixes.map((fix,i)=><p key={i} className="report-advice">{fix}</p>)}
    {proposals.map((item,i)=>{
      const target = item.target_event_id?.match(/^step-(\d+)$/)
      return <article className="report-item" key={i}>
        <div className="report-row"><h4>重试指令{proposals.length > 1 && ' ' + (i+1)}</h4>
          {target ? <StepLink step={Number(target[1])} label="目标步骤 " nav={props}/> : item.target_event_id}
          {item.requires_human_approval && <span className="report-tag">需人工批准</span>}
          {item.side_effects?.length ? <span className="report-meta">潜在副作用 · {item.side_effects.join('、')}</span> : null}
        </div>
        <pre className="retry-text">{item.suggestion_text || item.summary || '未提供指令文本。'}</pre>
      </article>
    })}
  </>
}

export default function AgentDebugXDetails(props:DetailProps) {
  const {report, summary, section, onJump, onSection} = props
  const native = report.official_output as NativeOutput | undefined
  const findings = native?.findings ?? []
  const signals = report.engine_detection?.findings ?? []
  const fixes = report.attribution?.fix_suggestions ?? []
  const recovery = native?.recovery
  const proposals = recovery?.proposals?.length ? recovery.proposals : recovery?.primary ? [recovery.primary] : []
  if (section==='ad-evidence') return <>
    <h3>原文证据</h3><ReportCitations report={report} onJump={onJump}/>
  </>
  if (section==='ad-findings') return findings.length || signals.length ? <div className="finding-columns">
    <Findings items={findings} props={props}/><Findings items={signals} props={props} detection/>
  </div> : <p className="muted">本次诊断没有检测发现。</p>
  if (section==='ad-recovery') return <Recovery props={props} proposals={proposals} fixes={fixes}/>
  return <ReportColumns aside={<KeyEvidence props={props} to="ad-evidence">
    {(!!findings.length || !!signals.length) && <SectionLink to="ad-findings" onSection={onSection}>
      诊断发现 {findings.length} · 规则线索 {signals.length}
    </SectionLink>}
  </KeyEvidence>}>
    <Headline summary={summary}/>
    <AttributionPath audit={native?.audit ?? []} props={props}/>
    {fixes.length || proposals.length ? <div className="report-advice">
      <div className="report-row"><b>修复建议</b>
        <SectionLink to="ad-recovery" onSection={onSection}>查看恢复推演</SectionLink></div>
      {fixes[0] && <p><Brief text={fixes[0]}/></p>}
    </div> : null}
  </ReportColumns>
}
