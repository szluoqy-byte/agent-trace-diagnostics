import {useState} from 'react'
import {GitBranch} from 'lucide-react'
import type {Instance, Trigger} from '../../types'
import {responsibilityLabels} from '../patterns/patterns'
import Citation from '../traces/Citation'
import Brief from '../../components/Brief'
import {Headline, ReportCitations, ReportColumns, SectionLink, StepLink, validStep, type DetailProps} from './ReportParts'

const states: Record<string, string> = {
  manifest_active:'持续影响最终结果', latent_active:'未修复 · 未影响最终结果',
  clean_resolution:'已修复 · 未影响最终结果', costly_resolution:'已修复 · 仍有资源代价',
  exploration:'探索行为 · 已排除', unknown:'状态待核验',
}
const references: Record<string, string> = {
  'cat-1':'与任务要求冲突', 'cat-2':'与可见上下文冲突', 'cat-3':'内部不一致', env:'环境异常',
}
const connections: Record<string,string> = {
  irreversible:'不可逆状态改变', semantic:'错误结论仍被沿用', semantic_uncertain:'与最终结果的关联待确认',
  budget_debt:'资源消耗影响最终结果', none:'未发现与最终结果相关',
}
const categories: Record<string,string> = {
  'plan.BadDecomposition':'任务拆解不当', 'plan.WrongOrder':'计划顺序错误', 'plan.UnrealisticPlan':'计划不可行',
  'plan.GoalDrift':'偏离目标', 'plan.OverExplore':'过度探索', 'reason.WrongChoice':'选择错误',
  'reason.InvalidInference':'推理错误', 'reason.MissingAssumptionCheck':'未核实前提',
  'act.WrongTool':'选错工具', 'act.ToolSchemaMismatch':'工具参数不匹配', 'act.WrongActionSequence':'操作顺序错误',
  'act.UnsafeOrForbiddenAction':'不安全或被禁止的操作', 'obs.MisreadOutput':'误读输出', 'obs.IgnoreOutput':'忽略输出',
  'obs.TimingIssue':'观察时机不当', 'obs.GroundingFail':'未正确对应实际状态', 'verify.NoVerification':'缺少验证',
  'verify.WrongVerification':'验证方式错误', 'verify.PrematureTermination':'过早结束', 'verify.InfiniteRetry':'无限重试',
  'env.AdOverlayHijack':'广告遮挡或劫持', 'env.ContentFilterBlock':'内容过滤拦截',
  'env.ToolExtractorDegenerate':'工具提取异常', 'env.RateLimitOrTransient':'限流或暂时性故障',
  'env.EmptyOrRepeatedPayload':'返回为空或重复',
}

function Category({name}: {name?:string}) {
  return name && Object.hasOwn(categories, name)
    ? <>{categories[name]} <code className="report-code">{name}</code></>
    : <>{name || '未提供分类'}</>
}

export function AttributionFacts({category, instance}: {category?: string; instance?: Instance}) {
  return <dl className="attribution-facts report-facts">
    <dt>根因类别</dt><dd><Category name={category}/></dd>
    <dt>责任归属</dt><dd>{responsibilityLabels[instance?.attribution ?? ''] ?? responsibilityLabels.unknown}</dd>
    <dt>错误对象</dt><dd>{instance?.object || '未关联错误实例'}</dd>
  </dl>
}

function Lifecycle({item, props}: {item:Instance; props:DetailProps}) {
  const origin = item.qualified_origin_step ?? item.origin_step
  const fixed = item.fix_status?.match(/^fixed_at_step_(\d+)$/)
  const state = item.parse_failed ? 'unknown' : item.error_state
  const connection = item.terminal_connection
  return <>
    <div className="report-path">
      <StepLink step={origin} label="起点 " nav={props}/>
      {item.last_trigger_step > origin && <StepLink step={item.last_trigger_step} label="末次触发 " nav={props}/>}
      {fixed && !item.parse_failed && <StepLink step={Number(fixed[1])} label="修复 " nav={props}/>}
      <span>{states[state] ?? state}</span>
      {connection && connection !== 'none' && !item.parse_failed && <span>{connections[connection] ?? connection}</span>}
    </div>
    {item.origin_relocated && <p className="relocation">初始信号 #{item.origin_step} → 有效错误承诺 #{origin}</p>}
  </>
}

function Instances({props, chosen}: {props:DetailProps; chosen?:Instance}) {
  const [responsible, setResponsible] = useState(false)
  const {report, onJump} = props
  const instances = report.instances ?? []
  const relevant = instances.filter(item=>item.terminal_relevant)
  const items = (responsible ? relevant : instances).slice().sort((a,b)=>Number(b===chosen)-Number(a===chosen))
  return <>
    <div className="report-row"><h3>错误生命周期</h3>
      <div className="instance-filters">
        <button className={!responsible ? 'active' : ''} aria-pressed={!responsible}
          onClick={()=>setResponsible(false)}>全部 {instances.length}</button>
        <button className={responsible ? 'active' : ''} aria-pressed={responsible}
          onClick={()=>setResponsible(true)}>影响最终结果 {relevant.length}</button>
      </div>
    </div>
    {items.map(item=>{
      const triggers = (report.triggers ?? []).filter(t=>item.trigger_ids?.includes(t.id))
      const lifecycle = item.lifecycle_evidence ?? []
      return <article className={'report-item' + (item===chosen ? ' selected' : '')} key={item.id}>
        <div className="report-row">
          {item===chosen && <span className="report-tag">关键实例</span>}
          <code>{item.id}</code><h4>{item.object}</h4>
          <span className="report-meta">{responsibilityLabels[item.attribution ?? ''] ?? responsibilityLabels.unknown}</span>
        </div>
        {item.error_content && item.error_content !== item.object && <p><Brief text={item.error_content}/></p>}
        <Lifecycle item={item} props={props}/>
        {item.explanation && <p><Brief text={item.explanation}/></p>}
        {!!lifecycle.length && <div><h4>状态与修复证据</h4>
          <ReportCitations report={report} items={lifecycle} onJump={onJump}/>
        </div>}
        {!!triggers.length && <details>
          <summary>展开关联的 {triggers.length} 个触发点</summary>
          {triggers.map(t=><div key={t.id}>
            <StepLink label={t.id + ' · '} step={t.step} nav={props}/>
            <EvidencePair trigger={t} props={props}/>
          </div>)}
        </details>}
      </article>
    })}
    {!items.length && <p className="muted">没有符合当前筛选条件的错误实例。</p>}
  </>
}

function EvidencePair({trigger, props}: {trigger:Trigger; props:DetailProps}) {
  return <div className="trigger-pair">
    <div><h4>{trigger.attribution==='env' ? '环境异常' : '错误行为'}</h4>
      <Citation evidence={trigger.commitment} views={props.report.compression_views} onJump={props.onJump}/></div>
    <div><h4>约束或参考依据</h4>
      <Citation evidence={trigger.reference} views={props.report.compression_views} onJump={props.onJump}/></div>
  </div>
}

export default function TrajDebugDetails(props:DetailProps) {
  const {report, summary, section, onSection} = props
  const ai = report.attribution
  const chosen = report.instances?.find(item=>item.id===ai?.critical_instance_id)
  if (section==='instances') return <Instances props={props} chosen={chosen}/>
  const step = ai?.critical_step
  const triggers = report.triggers ?? []
  const linked = chosen ? triggers.filter(t=>chosen.trigger_ids?.includes(t.id)) : []
  const primary = linked.find(t=>t.step===step) ?? linked[0]
  if (section==='evidence') return triggers.length ? <>
    {triggers.slice().sort((a,b)=>Number(b===primary)-Number(a===primary)).map(t=>
      <article key={t.id} className={'report-item' + (t===primary ? ' selected' : '')}>
        <div className="report-row">
          {linked.includes(t) && <span className="report-tag">关联关键实例 {chosen?.id}</span>}
          <code>{t.id}</code><StepLink step={t.step} label="步骤 " nav={props}/>
          <h4>{references[t.category] ?? t.category}</h4><Category name={t.taxonomy_tag}/>
        </div>
        {t.description && <p><Brief text={t.description}/></p>}
        <EvidencePair trigger={t} props={props}/>
      </article>)}
  </> : <p className="muted">本次诊断未检出错误触发点。</p>

  const pick = report.official_output?.critical_error as {
    llm_pick_step?:number; llm_unified_critical_step?:number; llm_pick_failure_mode?:string; llm_pick_why_wrong?:string
  } | undefined
  const aligned = pick && ai?.source==='llm_pick' && validStep(step,props.stepCount)
    && (pick.llm_pick_step ?? pick.llm_unified_critical_step)===step
  const mode = aligned && pick.llm_pick_failure_mode
  const why = aligned && pick.llm_pick_why_wrong
  const fixes = pick?.llm_pick_step != null && !aligned ? [] : ai?.fix_suggestions ?? []
  const lifecycle = chosen?.lifecycle_evidence?.find(e=>![primary?.commitment, primary?.reference]
    .some(source=>source?.step===e.step && source?.quote===e.quote))
  return <ReportColumns aside={<>
    <div className="report-row"><h3>{primary ? '触发证据 · ' + primary.id : '实例证据'}</h3>
      {triggers.length > 0 && <SectionLink to="evidence" onSection={onSection}>查看触发证据</SectionLink>}
    </div>
    {primary ? <>
      <EvidencePair trigger={primary} props={props}/>
      {lifecycle && <div className="trigger-pair"><div><h4>状态与修复证据</h4>
        <Citation evidence={lifecycle} views={report.compression_views} onJump={props.onJump}/>
      </div></div>}
    </>
      : <ReportCitations report={report} items={chosen?.lifecycle_evidence ?? []} onJump={props.onJump}/>}
  </>}>
    <Headline summary={summary}/>
    <AttributionFacts category={ai?.category} instance={chosen}/>
    {mode && mode !== summary && <p><b>失败模式</b>　<Brief text={mode}/></p>}
    {why && why !== summary && why !== mode && <p><b>判断依据</b>　<Brief text={why}/></p>}
    {chosen && <>
      <div className="report-row"><h3><GitBranch size={15} aria-hidden="true"/>错误生命周期</h3>
        <SectionLink to="instances" onSection={onSection}>查看实例 {chosen.id}</SectionLink>
      </div>
      <Lifecycle item={chosen} props={props}/>
      {chosen.explanation && ![summary,why,mode].includes(chosen.explanation) && <p><Brief text={chosen.explanation}/></p>}
    </>}
    {fixes.length > 0 && <div className="report-advice"><b>修复建议</b>
      {fixes.map((fix,i)=><p key={i}><Brief text={fix}/></p>)}</div>}
  </ReportColumns>
}
