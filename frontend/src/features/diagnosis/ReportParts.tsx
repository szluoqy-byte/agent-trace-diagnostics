import type {ReactNode} from 'react'
import Brief from '../../components/Brief'
import {ArrowUpRight, ChevronRight} from 'lucide-react'
import type {Evidence, Report} from '../../types'
import Citation from '../traces/Citation'

export interface Navigation {
  onJump:(e:Evidence)=>void
  stepCount?:number
}
export interface DetailProps extends Navigation {
  report:Report
  section:string
  summary:string
  onSection:(section:string)=>void
}

export function Headline({summary}: {summary:string}) {
  return <h3 className="report-headline"><Brief text={summary || '本次诊断未提供结论。'}/></h3>
}

export function validStep(step:unknown, count?:number): step is number {
  return typeof step === 'number' && Number.isInteger(step) && step >= 0 && (count == null || step < count)
}

export function StepLink({step, label='', nav}: {step?:number | null; label?:string; nav:Navigation}) {
  const valid = validStep(step, nav.stepCount)
  return <button type="button" className="text-button report-step" disabled={!valid}
    onClick={()=>{if (valid) nav.onJump({step,quote:''})}}>
    {label}{valid ? '#' + step : '未确定'}{valid && <ArrowUpRight size={14} aria-hidden="true"/>}
  </button>
}

export function SectionLink({children, to, onSection}: {
  children:ReactNode; to:string; onSection:DetailProps['onSection']
}) {
  return <button type="button" className="text-button report-more" onClick={()=>onSection(to)}>
    {children}<ChevronRight size={15} aria-hidden="true"/>
  </button>
}

export function ReportColumns({children, aside}: {children:ReactNode; aside:ReactNode}) {
  return <div className="report-columns">
    <div className="report-main">{children}</div>
    <div className="report-aside">{aside}</div>
  </div>
}

export function ReportCitations({report, onJump, items=report.evidence ?? []}: {
  report:Report; onJump:Navigation['onJump']; items?:Evidence[]
}) {
  return items.length ? <>{items.map((e, index)=>
    <Citation key={index} evidence={e} views={report.compression_views} onJump={onJump}/>)}</>
    : <p className="muted">暂无可展示的原文引用。</p>
}

export function KeyEvidence({props, to, children}: {props:DetailProps; to:string; children?:ReactNode}) {
  const {report, onJump, onSection} = props
  const step = report.attribution?.critical_step
  const all = report.evidence ?? []
  const primary = all.find(e=>e.step === step && e.matched) ?? all.find(e=>e.step === step)
  const items = primary ? [primary, ...all.filter(e=>e !== primary)] : all
  return <>
    <div className="report-row"><h3>引用证据</h3>
      {items.length > 2 && <SectionLink to={to} onSection={onSection}>全部 {items.length} 条</SectionLink>}
    </div>
    <ReportCitations report={report} items={items.slice(0,2)} onJump={onJump}/>
    {children}
  </>
}
