// @vitest-environment jsdom
import { afterEach, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen, within } from '@testing-library/react'
import type { Job, Report } from '../../types'
import Inspector from './Inspector'
import { ReviewDialog } from './Dialogs'

afterEach(cleanup)
const report: Report = {schema_version:2,algorithm:'TrajDebug',engine_version:'trajdebug-official-test',mode:'live',model:'fixture',
  triggers:[{id:'E001',step:4,category:'cat-1',taxonomy_tag:'act.UnsafeOrForbiddenAction',attribution:'agent',description:'无授权退款',confidence:'high',commitment:{step:null,quote:'unmatched approval',matched:false},reference:{step:1,quote:'不要退款',matched:true}}],
  instances:[{id:'I1',instance_id:1,object:'退款授权',attribution:'agent',trigger_ids:['E001'],origin_step:4,qualified_origin_step:7,last_trigger_step:7,origin_relocated:true,error_state:'manifest_active',terminal_relevant:true,terminal_connection:'irreversible',explanation:'错误持续影响最终结果',lifecycle_evidence:[]}],
  attribution:{critical_instance_id:'I1',critical_step:7,category:'act.UnsafeOrForbiddenAction',summary:'未经授权提交退款',reasoning:'原始模型解释',fix_suggestions:[],confidence:'unrated'}}
const job: Job = {id:'job',trace_id:'trace',mode:'live',status:'completed',stage:'诊断完成',progress:100,attempts:1,error:null,created_at:'2026-11-16',updated_at:'2026-11-16',result:report,reviews:[]}

it('shows relocated origins and only jumps from verified quotes', () => {
  const jump=vi.fn()
  render(<Inspector job={job} report={report} onJump={jump} onReview={vi.fn()}/>)
  fireEvent.click(screen.getByRole('tab',{name:'TrajDebug-S'}))
  fireEvent.click(screen.getByRole('tab',{name:/错误实例/}))
  expect(screen.getByText('初始信号 #4 → 有效错误承诺 #7')).toBeTruthy()
  fireEvent.click(screen.getByRole('button',{name:'起点 #7'}))
  expect(jump).toHaveBeenLastCalledWith({step:7,quote:''})
  fireEvent.click(screen.getByRole('tab',{name:/触发证据/}))
  expect(screen.getByText('来源未定位 · 请核对诊断结果')).toBeTruthy()
  expect(screen.getAllByRole('button',{name:/定位原文/})).toHaveLength(1)
  fireEvent.click(screen.getByRole('button',{name:/定位原文/}))
  expect(jump).toHaveBeenLastCalledWith(report.triggers[0].reference)
  expect(screen.queryByRole('tab',{name:/约束/})).toBeNull()
})

it('keeps legacy reports separate from current native diagnosis', () => {
  render(<Inspector job={job} report={{...report,schema_version:undefined,engine_version:'fusion-0.5.1'}} onJump={vi.fn()} onReview={vi.fn()}/>)
  expect(screen.getByText('历史版本诊断')).toBeTruthy()
  expect(screen.queryByText('未经授权提交退款')).toBeNull()
  expect(screen.queryByRole('button',{name:'人工复核并记录验证计划'})).toBeNull()
})

it('keeps engine tabs free of duplicate reanalysis actions and omits unsaved suggestions', () => {
  render(<Inspector job={job} report={report} onJump={vi.fn()} onReview={vi.fn()}/>)
  expect(screen.queryByRole('tab',{name:'历史改进建议'})).toBeNull()
  fireEvent.click(screen.getByRole('tab',{name:'TrajDebug-S'}))
  for (const tab of [/诊断结论/, /错误实例/, /触发证据/]) {
    fireEvent.click(screen.getByRole('tab',{name:tab}))
    expect(screen.queryByRole('button',{name:/重新生成本条|重新分析本条/})).toBeNull()
  }
})

it('shows the three attribution fields on the conclusion and preserves unknown values', () => {
  const {rerender} = render(<Inspector job={job} report={report} onJump={vi.fn()} onReview={vi.fn()}/>)
  expect(screen.getByText('责任归属')).toBeTruthy()
  expect(screen.getByText('Agent')).toBeTruthy()
  expect(screen.getByText('根因类别')).toBeTruthy()
  expect(screen.getByText('act.UnsafeOrForbiddenAction')).toBeTruthy()
  expect(screen.getByText('错误对象')).toBeTruthy()
  expect(screen.getByText('退款授权')).toBeTruthy()

  const unlinked = {...report,attribution:{...report.attribution!,critical_instance_id:null,category:'未提供分类'}}
  rerender(<Inspector job={job} report={unlinked} onJump={vi.fn()} onReview={vi.fn()}/>)
  expect(screen.getByText('归属未确定')).toBeTruthy()
  expect(screen.getByText('未提供分类')).toBeTruthy()
  expect(screen.getByText('未关联错误实例')).toBeTruthy()
  expect(screen.queryByText('退款授权')).toBeNull()
})

it('keeps the original instance facts with the model conclusion when review changes the attribution', () => {
  const reviewed: Job = {...job,reviews:[{id:'review',created_at:job.created_at,data:{decision:'modified',
    critical_step:8,category:'reason.WrongChoice',summary:'人工结论',notes:''}}]}
  const {container} = render(<Inspector job={reviewed} report={report} onJump={vi.fn()} onReview={vi.fn()}/>)
  const [current,original] = container.querySelectorAll('dl.attribution-facts')
  expect(within(current as HTMLElement).getByText('reason.WrongChoice')).toBeTruthy()
  expect(within(current as HTMLElement).queryByText('退款授权')).toBeNull()
  expect(within(original as HTMLElement).getByText('退款授权')).toBeTruthy()
})

it('confirming after editing restores original fields and rejecting clears the step', () => {
  render(<ReviewDialog job={job} onClose={vi.fn()} onDone={vi.fn()}/>)
  const decision=screen.getByRole('combobox',{name:'复核决定'})
  expect(screen.queryByRole('textbox',{name:'诊断结论'})).toBeNull()
  expect(screen.getByText('关键步骤 #7')).toBeTruthy()
  expect(screen.getByText(report.attribution!.summary)).toBeTruthy()
  fireEvent.change(decision,{target:{value:'modified'}})
  fireEvent.change(screen.getByRole('textbox',{name:'诊断结论'}),{target:{value:'edited conclusion'}})
  fireEvent.change(decision,{target:{value:'confirmed'}})
  expect(screen.getByText(report.attribution!.summary)).toBeTruthy()
  fireEvent.change(decision,{target:{value:'rejected'}})
  expect(screen.queryByRole('spinbutton')).toBeNull()
  fireEvent.change(decision,{target:{value:'modified'}})
  expect(screen.getByRole<HTMLInputElement>('spinbutton',{name:'关键步骤（可留空）'}).value).toBe('')
})

it('opens dual synthesis first and keeps engine-specific inspection tabs', () => {
  const ad: Report = {...report, algorithm:'AgentDebugX', triggers:[], instances:[], evidence:[{step:4,quote:'原文'}],
    attribution:{...report.attribution!, critical_step:4, summary:'AgentDebugX 归因',fix_suggestions:['验证授权']}}
  const dual: Report = {...report, comparison:{state:'different',primary:'trajdebug'},
    engine_runs:{trajdebug:{status:'completed'}, agentdebugx:{status:'completed',report:ad}},
    synthesis:{status:'completed', summary:'两路对授权步骤存在分歧',preferred_engine:'agentdebugx',critical_step:4,
      assessments:{trajdebug:{support:'medium',reason:'支持部分结论'},agentdebugx:{support:'high',reason:'有原文'}},
      evidence:[{engine:'agentdebugx',step:4,quote:'综合分析引文'}],model:'fixture',calls:1,prompt_tokens:1,completion_tokens:1}}
  const jump = vi.fn()
  render(<Inspector job={{...job,result:dual}} report={dual} onJump={jump} onReview={vi.fn()}/>)
  expect(screen.getByRole('heading',{name:'综合分析'})).toBeTruthy()
  expect(screen.queryByRole('tab',{name:'历史改进建议'})).toBeNull()
  const verdict = within(screen.getByRole('region',{name:'综合结论正文'}))
  expect(verdict.getByText('AgentDebugX 归因')).toBeTruthy()
  expect(verdict.getByText('两路对授权步骤存在分歧').closest('details')?.open).toBe(false)
  expect(screen.getByRole('heading',{name:'TrajDebug-S'})).toBeTruthy()
  expect(screen.getByRole('heading',{name:'AgentDebugX-S'})).toBeTruthy()
  const agentCard = screen.getByRole('heading',{name:'AgentDebugX-S'}).closest('section')!
  expect(within(agentCard).getByText('候选置信度')).toBeTruthy()
  expect(within(agentCard).getByText('高')).toBeTruthy()
  expect(screen.queryByText(/综合分析引文/)).toBeNull()
  fireEvent.click(screen.getByRole('button',{name:'关键步骤 #7'}))
  expect(jump).toHaveBeenLastCalledWith({step:7,quote:''})
  fireEvent.click(screen.getByRole('button',{name:/综合关键步骤 #4.*定位轨迹/}))
  expect(jump).toHaveBeenLastCalledWith({step:4,quote:''})
  fireEvent.click(screen.getByRole('tab',{name:'TrajDebug-S'}))
  expect(within(screen.getByRole('tablist',{name:'引擎诊断内容'})).queryByRole('tab',{name:'改进建议'})).toBeNull()
  fireEvent.click(screen.getByRole('tab',{name:/错误实例/}))
  expect(screen.getByText('退款授权')).toBeTruthy()
  fireEvent.click(screen.getByRole('tab',{name:'结论总览'}))
  fireEvent.click(screen.getByRole('button',{name:'查看AgentDebugX-S详情'}))
  expect(screen.queryByRole('tab',{name:/错误实例/})).toBeNull()
  fireEvent.click(screen.getByRole('tab',{name:'原文证据'}))
  expect(screen.getByText('“原文”')).toBeTruthy()
  fireEvent.click(screen.getByRole('tab',{name:'恢复推演'}))
  expect(screen.getByText('验证授权')).toBeTruthy()
  expect(screen.getByRole('tab',{name:'AgentDebugX-S'}).getAttribute('aria-selected')).toBe('true')
})

it('shows only the AgentDebugX and CHIEF views for a Standard run', () => {
  const ad: Report = {...report, algorithm:'AgentDebugX', triggers:[], instances:[]}
  const chief: Report = {...report, algorithm:'CHIEF', triggers:[], instances:[],
    attribution:{...report.attribution!, summary:'CHIEF 归因'}}
  const standard: Report = {...ad, comparison:{state:'aligned',primary:'agentdebugx'},
    engine_runs:{agentdebugx:{status:'completed'},chief:{status:'completed',report:chief}}}
  render(<Inspector job={{...job,result:standard}} report={standard} onJump={vi.fn()} onReview={vi.fn()}/>)
  expect(screen.getByRole('heading',{name:'综合分析'})).toBeTruthy()
  expect(screen.getByRole('tab',{name:'AgentDebugX-S'})).toBeTruthy()
  expect(screen.queryByRole('tab',{name:'TrajDebug-S'})).toBeNull()
  fireEvent.click(screen.getByRole('tab',{name:'CHIEF-S'}))
  expect(screen.getByText('CHIEF 归因')).toBeTruthy()
})

it('shows the grounded cause and clickable chain apart from the engine comparison', () => {
  const evidence = {step:7,quote:'issue_refund()',original_matched:true,start:15,end:29}
  const diagnosis = {root_cause:'助手未等用户确认就调用了退款接口。', symptom:'仅要求查询，实际已退款。',
    issue_type:'缺少用户确认',module:'issue_refund',
    causal_chain:[{evidence:{step:0,quote:'先查一下',original_matched:true},event:'用户只要求查询'},
      {evidence,event:'提交退款'}]}
  const combined:Report = {...report,comparison:{state:'different',primary:'trajdebug'},
    engine_runs:{trajdebug:{status:'completed'},chief:{status:'completed'}},
    synthesis:{status:'completed',summary:diagnosis.root_cause,diagnosis,preferred_engine:'trajdebug',critical_step:7,
      evidence:[],model:'fixture',calls:1,tie_break:'model',model_recommendation:{step:7,reason:'直接执行。'},
      assessments:{trajdebug:{support:'high',reason:'调用原文'}}}}
  const props = {report:combined,onJump:vi.fn(),onReview:vi.fn()}
  const {rerender} = render(<Inspector job={{...job,result:combined}} {...props}/>)
  const summary = within(screen.getByRole('region',{name:'综合结论正文'}))
  expect(summary.getAllByRole('definition').map(el=>el.textContent)).toEqual([
    diagnosis.root_cause,diagnosis.symptom,diagnosis.issue_type,diagnosis.module,
  ])
  expect(summary.queryByText(/候选同分|置信度/)).toBeNull()
  const engines = within(screen.getByRole('region',{name:'引擎结论'}))
  expect(engines.getByText(/候选同分/)).toBeTruthy()
  expect(engines.getByText('候选置信度')).toBeTruthy()
  fireEvent.click(summary.getByRole('button',{name:'#7 提交退款'}))
  expect(props.onJump).toHaveBeenLastCalledWith(evidence)
  const confirmed = {id:'c',created_at:'',data:{decision:'confirmed',summary:diagnosis.root_cause,critical_step:7,category:'',notes:''}}
  rerender(<Inspector job={{...job,result:combined,reviews:[confirmed]}} {...props}/>)
  expect(summary.getByRole('button',{name:'#7 提交退款'})).toBeTruthy()
  expect(summary.queryByText('查看原综合结论')).toBeNull()
  const review = {id:'r',created_at:'',data:{decision:'modified',summary:'人工确认是其他原因',critical_step:5,category:'',notes:''}}
  rerender(<Inspector job={{...job,result:combined,reviews:[review]}} {...props}/>)
  expect(summary.getByText(review.data.summary)).toBeTruthy()
  const original = summary.getByText('查看原综合结论')
  expect(original.closest('details')?.open).toBe(false)
  fireEvent.click(original)
  expect(original.closest('details')?.open).toBe(true)
  expect(summary.getByRole('button',{name:'#7 提交退款'})).toBeTruthy()
})

it('links related steps without treating them as review warnings or parts of a manual correction', () => {
  const combined:Report = {...report,comparison:{state:'different',primary:'trajdebug'},
    engine_runs:{trajdebug:{status:'completed'},chief:{status:'completed'}},
    synthesis:{strategy:'lightweight_v1',status:'completed',preferred_engine:'trajdebug',critical_step:7,
      summary:'调用中断',diagnosis:{root_cause:'调用中断'},evidence:[],model:'fixture',calls:0,
      attribution_basis:{step:7,reason:'调用编号匹配。',factors:[{step:9,explanation:'调用方收到失败回执。'}]}}}
  const props = {report:combined,onJump:vi.fn(),onReview:vi.fn()}
  const {rerender} = render(<Inspector job={{...job,review_status:'waived',result:combined}} {...props}/>)
  const verdict = within(screen.getByRole('region',{name:'综合结论正文'}))
  expect(verdict.getAllByRole('term').map(el=>el.textContent)).toEqual(['主要根因','判断依据','其他因素'])
  expect(verdict.getByText('调用编号匹配。')).toBeTruthy()
  expect(verdict.queryByText('建议复核原因')).toBeNull()
  fireEvent.click(verdict.getByRole('button',{name:'#9'}))
  expect(props.onJump).toHaveBeenCalledWith({step:9,quote:''})
  const review = {id:'r',created_at:'',data:{decision:'modified',summary:'人工修正',critical_step:5,category:'',notes:''}}
  rerender(<Inspector job={{...job,result:combined,reviews:[review]}} {...props}/>)
  expect(verdict.getByText('人工修正')).toBeTruthy()
  expect(verdict.getByText('调用方收到失败回执。').closest('details')?.open).toBe(false)
})

it('explains earlier candidates in the engine comparison and links to the recorded repair', () => {
  const jump = vi.fn()
  const combined:Report = {...report,comparison:{state:'different',primary:'trajdebug'},
    engine_runs:{trajdebug:{status:'completed'},chief:{status:'completed'}},
    synthesis:{status:'completed',summary:'退款前未核对授权',preferred_engine:'trajdebug',critical_step:7,
      evidence:[],model:'fixture',calls:1,chronology:{first_step:2,exceptions:[
        {step:2,kind:'repaired',reason:'收款账号已更正。',repair_step:4},
      ]}}}
  const props = {onJump:jump,onReview:vi.fn()}
  const {rerender} = render(<Inspector job={{...job,result:combined}} report={combined} {...props}/>)
  const engines = within(screen.getByRole('region',{name:'引擎结论'}))
  expect(engines.getByText(/排除 #2。收款账号已更正/)).toBeTruthy()
  fireEvent.click(engines.getByRole('button',{name:'查看修复步骤 #4'}))
  expect(jump).toHaveBeenCalledWith({step:4,quote:''})
  const earliest:Report = {...combined,synthesis:{...combined.synthesis!,chronology:{first_step:7,exceptions:[]}}}
  rerender(<Inspector job={{...job,result:earliest}} report={earliest} {...props}/>)
  expect(engines.getByText(/保留最早候选 #7/)).toBeTruthy()
  expect(engines.queryByText(/收款账号已更正/)).toBeNull()
  const source: Report = {...combined, synthesis:{...combined.synthesis!,critical_step:1,preferred_engine:null,
    chronology:{first_step:2,exceptions:[],origin:{step:1,engines:['trajdebug','chief'],evidence_id:'E1'}}}}
  rerender(<Inspector job={{...job,result:source}} report={source} {...props}/>)
  expect(engines.getByText(/TrajDebug-S、CHIEF-S 的中间记录都提到更早的步骤 #1/)).toBeTruthy()
  fireEvent.click(engines.getByRole('button',{name:'查看原最早候选 #2'}))
  expect(jump).toHaveBeenLastCalledWith({step:2,quote:''})
  const later:Report = {...combined, synthesis:{...combined.synthesis!,chronology:{first_step:2,exceptions:[
    {step:2,kind:'unrelated',reason:'工具确认收款账号无误。',proof_step:5},
  ]}}}
  rerender(<Inspector job={{...job,result:later}} report={later} {...props}/>)
  fireEvent.click(engines.getByRole('button',{name:'查看核验步骤 #5'}))
  expect(jump).toHaveBeenLastCalledWith({step:5,quote:''})
})

it('shows the waiver and keeps manual review available for aligned results', () => {
  const dual: Report = {...report, comparison:{state:'aligned',primary:'trajdebug'},
    engine_runs:{trajdebug:{status:'completed'},agentdebugx:{status:'completed'}}}
  const review = vi.fn()
  render(<Inspector job={{...job,result:dual,review_status:'waived'}} report={dual} onJump={vi.fn()} onReview={review}/>)
  expect(screen.getByText('推荐采用')).toBeTruthy()
  expect(screen.getByRole('button',{name:/一致关键步骤 #7.*定位轨迹/})).toBeTruthy()
  expect(screen.queryByText(/候选置信度/)).toBeNull()
  fireEvent.click(screen.getByRole('button',{name:'人工复核'}))
  expect(review).toHaveBeenCalledTimes(1)
})

it('keeps the waiver on the synthesis when the primary engine chose another step', () => {
  const combined:Report = {...report,comparison:{state:'different',primary:'trajdebug'},
    engine_runs:{trajdebug:{status:'completed'},agentdebugx:{status:'completed'},chief:{status:'completed'}},
    synthesis:{status:'completed',summary:'综合诊断',critical_step:2,preferred_engine:'agentdebugx',
      evidence:[],model:'fixture',calls:1,assessments:{trajdebug:{support:'high',reason:'步骤 7'},
        agentdebugx:{support:'high',reason:'步骤 2'},chief:{support:'low',reason:'未见相关证据'}}}}
  const review = vi.fn()
  render(<Inspector job={{...job,result:combined,review_status:'waived'}} report={combined} onJump={vi.fn()} onReview={review}/>)
  expect(screen.getByText('推荐采用')).toBeTruthy()
  expect(screen.getByRole('button',{name:/综合关键步骤 #2.*定位轨迹/})).toBeTruthy()
  expect(screen.queryByText('建议复核原因')).toBeNull()
  fireEvent.click(screen.getByRole('button',{name:'人工复核'}))
  expect(review).toHaveBeenCalledTimes(1)
  fireEvent.click(screen.getByRole('tab',{name:'TrajDebug-S'}))
  expect(screen.getByText('引擎原始结论')).toBeTruthy()
  expect(screen.queryByText('推荐采用')).toBeNull()
})

it.each(['completed', 'failed'] as const)('shows the clickable agreed step with missing quotes and %s synthesis', status => {
  const dual: Report = {...report, comparison:{state:'same_step',primary:'trajdebug'},
    engine_runs:{trajdebug:{status:'completed'},agentdebugx:{status:'completed'},chief:{status:'completed'}},
    synthesis:status === 'completed' ? {status, summary:'引擎选中同一步骤', critical_step:7, preferred_engine:'trajdebug',
      evidence:[], model:'fixture', calls:1} : {status, failure:'format',critical_step:7}}
  const jump = vi.fn()
  render(<Inspector job={{...job,result:dual,review_status:'waived'}} report={dual} onJump={jump} onReview={vi.fn()}/>)
  expect(screen.getByText('推荐采用')).toBeTruthy()
  expect(screen.getByText(/部分引擎缺少可核验的原文引用/)).toBeTruthy()
  expect(screen.getByText('历史复核参考')).toBeTruthy()
  expect(screen.queryByText('建议复核')).toBeNull()
  fireEvent.click(screen.getByRole('button',{name:/一致关键步骤 #7.*定位轨迹/}))
  expect(jump).toHaveBeenCalledWith({step:7,quote:''})
  fireEvent.click(screen.getByRole('tab',{name:'TrajDebug-S'}))
  expect(screen.getByText('推荐采用')).toBeTruthy()
})

it('keeps the fallback step visible with a separate review status when synthesis fails', () => {
  const combined: Report = {...report,
    comparison:{state:'different',primary:'trajdebug',engines:['trajdebug','agentdebugx']},
    engine_runs:{trajdebug:{status:'completed'}, agentdebugx:{status:'completed'}},
    synthesis:{status:'failed', failure:'format', critical_step:2, preferred_engine:'agentdebugx', summary:'依据引擎结论'},
  }
  const jump = vi.fn()
  const {rerender} = render(<Inspector job={{...job,result:combined}} report={combined} onJump={jump} onReview={vi.fn()}/>)
  expect(screen.getByText('建议复核')).toBeTruthy()
  fireEvent.click(screen.getByRole('button',{name:/综合关键步骤 #2.*定位轨迹/}))
  expect(jump).toHaveBeenCalledWith({step:2,quote:''})
  const rejected = {id:'review', created_at:'', data:{decision:'rejected', critical_step:null, category:'', summary:'驳回结论', notes:''}}
  rerender(<Inspector job={{...job,result:combined,reviews:[rejected]}} report={combined} onJump={jump} onReview={vi.fn()}/>)
  expect(screen.getByRole('button',{name:/原综合关键步骤 #2.*定位轨迹/})).toBeTruthy()
  expect(screen.getByText('已驳回')).toBeTruthy()
})

it('shows an explicit key-step placeholder when every candidate is invalid', () => {
  const combined: Report = {...report, comparison:{state:'unresolved',primary:'trajdebug'},
    engine_runs:{trajdebug:{status:'completed'},agentdebugx:{status:'completed'}},
    synthesis:{status:'incomplete',critical_step:null,preferred_engine:null}}
  render(<Inspector job={{...job,result:combined}} report={combined} onJump={vi.fn()} onReview={vi.fn()}/>)
  expect(screen.getByText('暂无有效候选步骤', {exact:false})).toBeTruthy()
  expect(screen.queryByRole('button',{name:/综合关键步骤/})).toBeNull()
})

it('shows all three participants and can adopt and inspect the CHIEF candidate', () => {
  const source = {step:3, quote:'refund completed', matched:true, original_matched:true}
  const chief: Report = {...report, algorithm:'CHIEF', triggers:[], instances:[], evidence:[source],
    root_cause_agent:'billing', attribution:{...report.attribution!, critical_step:3, summary:'退款流程缺少审批'},
    official_output:{dag_graph:{subtasks:[{id:'S1', name:'提交退款', step_range:'1-3', oracle:'审批已完成',
      agents:[{agent:'billing'}], data_flow:[]}], subtask_edges:[], agent_edges:[]},
      candidates:{candidate_error_steps:[{step_id:3, agent_in_step:['billing'], irrecoverability_issue:{reason:'不可撤销'},
        data_issue:{explanation:''}}]}}}
  const combined: Report = {...report, comparison:{state:'different',primary:'trajdebug',engines:['trajdebug','agentdebugx','chief']},
    engine_runs:{trajdebug:{status:'completed'}, agentdebugx:{status:'completed',report:{...report,
      algorithm:'AgentDebugX', attribution:{...report.attribution!,critical_step:3}}}, chief:{status:'completed',report:chief}},
    synthesis:{status:'completed',summary:'三路对退款根因给出不同步骤。',preferred_engine:'chief',critical_step:3,
      assessments:{trajdebug:{support:'medium',reason:'部分支持'},agentdebugx:{support:'low',reason:'证据较弱'},
        chief:{support:'high',reason:'有原文'}},evidence:[{...source,engine:'chief'}],model:'fixture',calls:1}}
  const jump = vi.fn()
  render(<Inspector job={{...job,result:combined}} report={combined} onJump={jump} onReview={vi.fn()}/>)
  expect(screen.getByText('纳入综合评估 3 路')).toBeTruthy()
  expect(screen.queryByText('历史复核参考')).toBeNull()
  const chiefCard = screen.getByRole('heading',{name:'CHIEF-S'}).closest('section')!
  expect(within(chiefCard).getByText('高')).toBeTruthy()
  const adCard = screen.getByRole('heading',{name:'AgentDebugX-S'}).closest('section')!
  expect(within(adCard).getByText('低')).toBeTruthy()
  fireEvent.click(screen.getByRole('button',{name:/综合关键步骤 #3.*定位轨迹/}))
  expect(jump).toHaveBeenLastCalledWith({step:3,quote:''})
  fireEvent.click(screen.getByRole('button',{name:'查看CHIEF-S详情'}))
  expect(screen.getByText('根因 Agent · billing')).toBeTruthy()
  expect(within(screen.getByRole('tablist',{name:'引擎诊断内容'})).queryByRole('tab',{name:'改进建议'})).toBeNull()
  for (const tab of ['诊断结论', '证据与候选', '因果回溯']) {
    fireEvent.click(screen.getByRole('tab',{name:tab}))
    expect(screen.getByText('关键失败步骤')).toBeTruthy()
    jump.mockClear()
    fireEvent.click(screen.getByRole('button',{name:'#3'}))
    expect(jump).toHaveBeenCalledExactlyOnceWith({step:3,quote:''})
  }
  fireEvent.click(screen.getByRole('tab',{name:'证据与候选'}))
  fireEvent.click(screen.getByRole('button',{name:'步骤 #3'}))
  expect(jump).toHaveBeenLastCalledWith({step:3,quote:''})
  fireEvent.click(screen.getByRole('button',{name:/定位原文/}))
  expect(jump).toHaveBeenLastCalledWith(source)
  expect(screen.getByRole('link',{name:'下载 CHIEF-S 原始报告'}).getAttribute('href')).toBe('/api/jobs/job/artifacts/chief')
  fireEvent.click(screen.getByRole('tab',{name:'因果回溯'}))
  expect(screen.getByText('S1 · 提交退款 · 步骤 1-3')).toBeTruthy()
})

it('distinguishes a missing CHIEF key step from a successful trace', () => {
  const chief: Report = {...report,algorithm:'CHIEF',task_outcome:'failed',triggers:[],instances:[],
    attribution:{...report.attribution!,critical_step:null,critical_instance_id:null}}
  const jump = vi.fn()
  const {rerender} = render(<Inspector job={{...job,result:chief}} report={chief} onJump={jump} onReview={vi.fn()}/>)
  fireEvent.click(screen.getByRole('tab',{name:'CHIEF-S'}))
  fireEvent.click(screen.getByRole('tab',{name:'证据与候选'}))
  const control = screen.getByRole<HTMLButtonElement>('button',{name:'未确定'})
  expect(control.disabled).toBe(true)
  fireEvent.click(control)
  expect(jump).not.toHaveBeenCalled()

  const succeeded: Report = {...chief,task_outcome:'succeeded'}
  rerender(<Inspector job={{...job,result:succeeded}} report={succeeded} onJump={jump} onReview={vi.fn()}/>)
  expect(screen.queryByText('关键失败步骤')).toBeNull()
  expect(screen.queryByRole('tab',{name:'证据与候选'})).toBeNull()
})

it('shows the combined assessment and CHIEF candidates even without a CHIEF final step', () => {
  const chief: Report = {...report, algorithm:'CHIEF', task_outcome:'failed', triggers:[], instances:[],
    attribution:{...report.attribution!, critical_step:null, critical_instance_id:null},
    official_output:{candidates:{candidate_error_steps:[{step_id:3, agent_in_step:['billing'],
      confidence:0.75, irrecoverability_issue:{reason:''}, data_issue:{explanation:'审批信息缺失'}}]}}}
  const combined: Report = {...report, comparison:{state:'unresolved',primary:'trajdebug',engines:['trajdebug','chief']},
    engine_runs:{trajdebug:{status:'completed'},chief:{status:'completed',report:chief}},
    synthesis:{status:'completed',summary:'待复核审批步骤',critical_step:7,preferred_engine:'trajdebug',
      assessments:{chief:{support:'low',reason:'CHIEF 未选出最终步骤'}},evidence:[],model:'fixture',calls:1}}
  const jump = vi.fn()
  render(<Inspector job={{...job,result:combined}} report={combined} onJump={jump} onReview={vi.fn()}/>)
  const card = screen.getByRole('heading',{name:'CHIEF-S'}).closest('section')!
  expect(within(card).getByText('低')).toBeTruthy()
  expect(within(card).getByText('关键步骤未确定')).toBeTruthy()
  fireEvent.click(within(card).getByRole('button',{name:'查看CHIEF-S详情'}))
  fireEvent.click(screen.getByRole('tab',{name:'证据与候选'}))
  expect(screen.getByText(/CHIEF-S 候选置信度 中/)).toBeTruthy()
  fireEvent.click(screen.getByRole('button',{name:'步骤 #3'}))
  expect(jump).toHaveBeenCalledWith({step:3,quote:''})
})

it('links to the reviewed step and retains the original step for reference after rejection', () => {
  const combined: Report = {...report, comparison:{state:'different',primary:'trajdebug'},
    engine_runs:{trajdebug:{status:'completed'},chief:{status:'completed',report:{...report,algorithm:'CHIEF'}}},
    synthesis:{status:'completed',summary:'模型综合结论',critical_step:7,preferred_engine:'trajdebug',
      evidence:[],model:'fixture',calls:1}}
  const jump = vi.fn()
  const review = {id:'review',created_at:job.created_at,
    data:{decision:'modified',critical_step:4,category:'',summary:'人工选择步骤四',notes:''}}
  const props = {report:combined,onJump:jump,onReview:vi.fn()}
  const reviewedJob = {...job,result:combined,reviews:[review]}
  const {rerender} = render(<Inspector job={reviewedJob} {...props}/>)
  fireEvent.click(screen.getByRole('button',{name:/人工复核关键步骤 #4/}))
  expect(jump).toHaveBeenCalledWith({step:4,quote:''})
  expect(screen.getByText('人工选择步骤四')).toBeTruthy()
  expect(screen.getAllByRole('button',{name:'关键步骤 #7'})).toHaveLength(2)
  rerender(<Inspector job={{...reviewedJob,reviews:[{...review,data:{...review.data,decision:'rejected',critical_step:null}}]}} {...props}/>)
  expect(screen.queryByRole('button',{name:/人工复核关键步骤/})).toBeNull()
  expect(screen.getByRole('button',{name:/原综合关键步骤 #7.*定位轨迹/})).toBeTruthy()
  expect(screen.getByText('已驳回')).toBeTruthy()
})

it('shows partial multi-engine synthesis and requires review', () => {
  const combined: Report = {...report, comparison:{state:'incomplete',primary:'trajdebug',engines:['trajdebug','agentdebugx']},
    engine_runs:{trajdebug:{status:'completed'},agentdebugx:{status:'completed'},chief:{status:'failed',error:'模型超时'}},
    synthesis:{status:'completed',summary:'已评估完成的两路。',preferred_engine:'trajdebug',critical_step:7,
      assessments:{trajdebug:{support:'high',reason:'原文支持'}},evidence:[],model:'fixture',calls:1}}
  render(<Inspector job={{...job,result:combined}} report={combined} onJump={vi.fn()} onReview={vi.fn()}/>)
  expect(screen.getByText('纳入综合评估 2 路，部分引擎未完成。')).toBeTruthy()
  expect(screen.getByText('建议复核')).toBeTruthy()
  expect(screen.queryByText('推荐采用')).toBeNull()
  expect(screen.getByText('模型超时')).toBeTruthy()
})

it('keeps the primary independent of upstream hints and links to the exact reused citation', () => {
  const ref = {step:7,quote:'submit_refund',start:1,end:14,engine:'chief' as const}
  const result:Report = {...report,algorithm:'AgentDebugX',comparison:{state:'different',primary:'agentdebugx',engines:['agentdebugx','chief']},
    engine_runs:{agentdebugx:{status:'completed'},chief:{status:'completed',report:{...report,algorithm:'CHIEF'}}},
    synthesis:{strategy:'lightweight_v1',status:'completed',preferred_engine:'chief',critical_step:7,
      summary:'未检查授权',diagnosis:{root_cause:'未检查授权'},evidence:[ref],model:'fixture',calls:0,
      explanation_source:'chief',explanation_status:'reused',auxiliary_candidates:[{step:0,direct_input:true,reaches_both:true}]}}
  const jump = vi.fn()
  render(<Inspector job={{...job,result}} report={result} onJump={jump} onReview={vi.fn()}/>)
  expect(screen.getByText('复用 CHIEF-S 的同一步分析')).toBeTruthy()
  expect(screen.queryByText('问题现象')).toBeNull()
  expect(screen.queryByText('候选置信度')).toBeNull()
  fireEvent.click(within(screen.getByRole('region',{name:'上游辅助候选'})).getByRole('button'))
  expect(jump).toHaveBeenLastCalledWith({step:0,quote:''})
  fireEvent.click(screen.getByRole('button',{name:'关键原文 #7'}))
  expect(jump).toHaveBeenLastCalledWith(ref)
  expect(screen.getByRole('button',{name:/综合关键步骤 #7/})).toBeTruthy()
})

it('requires a new explanation for a single-engine step without an aligned cause', () => {
  const result:Report = {...report, synthesis:undefined, root_selection:{version:'r107', explanation_status:'step_only'}}
  render(<ReviewDialog job={{...job,result}} onClose={vi.fn()} onDone={vi.fn()}/>)
  expect(screen.queryByRole('option',{name:'确认模型结论'})).toBeNull()
  expect(screen.getByRole<HTMLTextAreaElement>('textbox',{name:'诊断结论'}).value).toBe('')
})

it('does not fill an unexplained step with an engine summary or confirm a placeholder', () => {
  const result:Report = {...report,comparison:{state:'incomplete',primary:'trajdebug'},
    engine_runs:{trajdebug:{status:'completed'},chief:{status:'failed'}},
    synthesis:{strategy:'lightweight_v1',status:'completed',preferred_engine:'trajdebug',critical_step:7,
      single_engine:'trajdebug',explanation_status:'step_only',summary:'请补充依据',evidence:[],model:'fixture',calls:0}}
  const pending = {...job,result}
  render(<Inspector job={pending} report={result} onJump={vi.fn()} onReview={vi.fn()}/>)
  const verdict = within(screen.getByRole('region',{name:'综合结论正文'}))
  expect(verdict.getByText('请补充依据')).toBeTruthy()
  expect(verdict.queryByText(report.attribution!.summary)).toBeNull()
  expect(screen.getByText(/仅 TrajDebug-S 提供了有效候选/)).toBeTruthy()
  render(<ReviewDialog job={pending} onClose={vi.fn()} onDone={vi.fn()}/>)
  expect(screen.queryByRole('option',{name:'确认模型结论'})).toBeNull()
  expect(screen.getByRole<HTMLTextAreaElement>('textbox',{name:'诊断结论'}).value).toBe('')
  expect(screen.getByRole<HTMLInputElement>('spinbutton',{name:'关键步骤（可留空）'}).value).toBe('7')
})

it('hides unfinished multi-engine snapshots after the task is stopped',()=>{
  const partial:Report={...report,engine_runs:{chief:{status:'running'},agentdebugx:{status:'completed',report}}}
  render(<Inspector job={{...job,status:'cancelled',result:partial}} report={partial} onJump={vi.fn()} onReview={vi.fn()}/>)
  expect(screen.getByText('本次诊断已终止')).toBeTruthy()
  expect(screen.queryByText('运行中')).toBeNull()
  expect(screen.queryByRole('tab',{name:'结论总览'})).toBeNull()
})
