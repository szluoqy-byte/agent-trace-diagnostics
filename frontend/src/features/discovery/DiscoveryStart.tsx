import {ArrowRight,Lightbulb,Layers3,ChartNoAxesCombined} from 'lucide-react'
import {inspectionPath,openInspection} from '../inspections/inspections'
import {releaseLink} from '../traces/versions'
import type {TrackingReport} from '../quality/quality'
import {isAnalyzing,libraryLimit,openLibraryTask} from '../traces/libraryState'
import {DiscoveryAction} from './ReleaseActions'
import IssueEmpty from './IssueEmpty'
import {discoveryLink} from './navigation'
import type {ReleasePreview} from './release'

export default function DiscoveryStart({report,preview}:{report:TrackingReport;preview?:ReleasePreview}){
  const {rows,stats,agent_version}=report.current
  const choice=<a href={releaseLink('library',report.agent,agent_version)}>在轨迹库选择（最多 {libraryLimit} 条）</a>
  const tracking=releaseLink('quality',report.agent,agent_version)
  const failed=rows.filter(r=>r.outcome==='failed')
  const plan=preview?.plan
  const missing=failed.filter(r=>!r.job_id&&!r.linear_error&&!isAnalyzing(r.diagnosis))
  const check=rows.find(r=>r.inspection_id&&!r.adopted&&r.inspection_decision!=='deferred'&&
    (r.outcome==='unknown'||!r.analysis))
  const inspectable=rows.filter(r=>!r.analysis&&!r.inspection_id&&!r.job_id&&!r.linear_error&&!isAnalyzing(r.diagnosis))
  const supplement=check||inspectable.length||missing.length?<div className="ws-actions discovery-supplement">
    <span>按需补充证据</span>
    {check?<a href={'#'+inspectionPath(check.inspection_id!,new URLSearchParams({trace:check.id}))}>核对质检建议</a>:
      inspectable.length>libraryLimit?choice:inspectable.length?<button className="text-button"
        onClick={()=>openInspection(inspectable.map(r=>r.id))}>发起结果质检（{inspectable.length}）</button>:null}
    {missing.length>libraryLimit?(inspectable.length>libraryLimit?null:choice):missing.length?<button className="text-button"
      onClick={()=>openLibraryTask(new URLSearchParams(),missing,location.hash.slice(1))}>新建轨迹诊断（{missing.length}）</button>:null}
  </div>:null
  if(stats.total&&plan?.base_id&&!plan.affected&&!preview?.activity?.active_id&&!preview?.activity?.retry_id){
    return <section className="ws-surface">
      <IssueEmpty title="已完成挖掘，暂未发现可归组的问题"
        description="当前版本暂无共性问题或单例问题。可在挖掘记录中核对每条轨迹的分析结果。">
        <a className="secondary" href={discoveryLink(plan.base_id)}>查看挖掘记录</a>
        {supplement}
      </IssueEmpty>
    </section>
  }
  return <section className="ws-surface discovery-start">
      <h2>{!stats.total?'先导入业务轨迹':'直接从轨迹发现共性问题'}</h2>
      <p>{!stats.total?'导入时选择 Agent 版本，之后可以按版本比较。':
        '同一版本的不同轨迹中，如果触发条件、问题行为和干预位置一致，就可以一起改进。单次出现的问题会单独列出。'}</p>
      <div className="discovery-steps">
        <div>
          <Layers3 size={22}/><h3>共性挖掘</h3>
          <strong>{preview?.included??stats.total} 条轨迹</strong>
          <p>启动后检查原始轨迹，复用 {plan?.diagnosis_count??rows.filter(r=>r.eligible).length} 条有效诊断，结合异常调用与恢复情况查找独立问题。业务结果保持不变。</p>
          {stats.total?<DiscoveryAction report={report} preview={preview} inline/>:<a href="#/library">导入轨迹</a>}
        </div>
        <ArrowRight size={19}/>
        <div>
          <Lightbulb size={22}/><h3>改进建议</h3>
          <strong>从问题回到具体步骤</strong>
          <p>在问题详情核对行为与原文，为选中的问题生成改进建议、验收条件和对照用例。</p>
        </div>
        <ArrowRight size={19}/>
        <div>
          <ChartNoAxesCombined size={22}/><h3>质量看板</h3>
          <strong>对比版本中的复现情况</strong>
          <p>关注要改善的问题。外部完成优化后，导入新版本轨迹，再次挖掘并对照同一用例。</p>
          {stats.total?<a href={tracking}>查看质量看板</a>:null}
        </div>
      </div>
      {supplement}
      <p className="muted">{!stats.total?'可在导入时为全部轨迹一次设置版本。':agent_version?
        '仅分析所选 Agent 版本。外部完成优化后，导入新版本轨迹，在质量看板中验证变化。':
        '仅展示尚未标注版本的轨迹。若来自不同版本，请先在轨迹库分开标注，避免混合归组。'}</p>
    </section>

}
