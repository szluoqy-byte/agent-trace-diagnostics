import {ArrowRight,CheckCircle2,Layers3,SearchCheck} from 'lucide-react'
import {openDiscovery} from '../improvements/improvements'
import {inspectionPath,openInspection} from '../inspections/inspections'
import {releaseLink} from '../traces/versions'
import type {TrackingReport} from '../quality/quality'
import {isAnalyzing,libraryLimit,openLibraryTask} from '../traces/libraryState'

export default function DiscoveryStart({report}:{report:TrackingReport}){
  const {rows,stats,agent_version}=report.current
  const choice=<a href={releaseLink('library',report.agent,agent_version)}>在轨迹库选择（最多 {libraryLimit} 条）</a>
  const tracking=releaseLink('quality',report.agent,agent_version)
  const failed=rows.filter(r=>r.outcome==='failed')
  const ready=failed.filter(r=>r.eligible&&!isAnalyzing(r.diagnosis))
  const assessed=ready.length>0&&ready.every(r=>r.discovery_id)
  const missing=failed.filter(r=>!r.job_id&&!r.linear_error&&!isAnalyzing(r.diagnosis))
  const check=rows.find(r=>r.inspection_id&&!r.adopted&&r.inspection_decision!=='deferred'&&
    (r.outcome==='unknown'||!r.analysis))
  const inspectable=rows.filter(r=>!r.analysis&&!r.inspection_id&&!r.job_id&&!r.linear_error&&!isAnalyzing(r.diagnosis))
  return <section className="ws-surface discovery-start">
      <h2>{assessed?'已有诊断尚未确定失败机制':ready.length?'有 '+ready.length+' 条失败诊断可以归组':
        !stats.total?'先导入业务轨迹':stats.succeeded===stats.total?'当前版本全部业务成功，无需归组':'还没有可归组的失败诊断'}</h2>
      <p>同一 Agent 版本的多次失败，可能发生在同一环节。根据诊断结论和步骤原文找出共同原因，再生成改进建议、验证后续表现。</p>
      <div className="discovery-steps">
        <div>
          <CheckCircle2 size={22}/><h3>核对业务结果</h3>
          <strong>{stats.total-stats.unknown} / {stats.total} 条已判定</strong>
          <p>已确认失败 {stats.failed} 条，成功 {stats.succeeded} 条，另有 {stats.unknown} 条未知。已有业务分析优先。</p>
          {!stats.total?<a href="#/library">导入轨迹</a>:check?<a href={'#'+inspectionPath(check.inspection_id!,new URLSearchParams({trace:check.id}))}>核对质检建议</a>:
            inspectable.length>libraryLimit?choice:inspectable.length?<button className="text-button" onClick={()=>openInspection(inspectable.map(r=>r.id))}>发起质检（{inspectable.length}）</button>:
            <a href={tracking}>查看业务结果</a>}
        </div>
        <ArrowRight size={19}/>
        <div>
          <SearchCheck size={22}/><h3>诊断失败原因</h3>
          <strong>{failed.filter(r=>r.job_id).length} / {failed.length} 条已有诊断</strong>
          <p>定位失败的关键步骤，核对偏差与执行证据。成功轨迹的过程评估单独查看。</p>
          {missing.length>libraryLimit?choice:missing.length?<button className={ready.length?'text-button':'primary'}
            onClick={()=>openLibraryTask(new URLSearchParams(),missing,location.hash.slice(1))}>新建诊断（{missing.length}）</button>:
            <a href="#/tasks">查看分析任务</a>}
        </div>
        <ArrowRight size={19}/>
        <div>
          <Layers3 size={22}/><h3>发现共性问题</h3>
          <strong>{ready.length} 条可用于归组</strong>
          <p>按触发条件、出错行为和改动位置归组。至少两条诊断支持的问题列为共性问题，单例单独展示。</p>
          {ready.length>libraryLimit?choice:ready.length?<button className="primary" onClick={()=>openDiscovery({trace_ids:ready.map(r=>r.id)})}>{assessed?'重新归组':'发现共性问题'}</button>:
            <a href={tracking}>查看诊断进度</a>}
        </div>
      </div>
      <p className="muted">{!stats.total?'可在导入时为全部轨迹一次设置版本。':agent_version?
        '仅分析所选 Agent 版本。外部完成优化后，导入新版本轨迹，在质量跟踪中验证变化。':
        '仅展示尚未标注版本的轨迹。若来自不同版本，请先在轨迹库分开标注，避免混合归组。'}</p>
    </section>

}
