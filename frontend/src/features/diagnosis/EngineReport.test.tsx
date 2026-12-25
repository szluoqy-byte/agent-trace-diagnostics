// @vitest-environment jsdom
import {afterEach, expect, it, vi} from 'vitest'
import {cleanup, fireEvent, render, screen, within} from '@testing-library/react'
import type {Instance, Job, Report, Trigger} from '../../types'
import Inspector from './Inspector'
import {ExportDialog} from './Dialogs'

afterEach(cleanup)
const attribution = {critical_step:1, critical_instance_id:null, category:'', summary:'未确认就执行退款',
  reasoning:'', fix_suggestions:[], confidence:'unrated'}
const base:Report = {schema_version:2, algorithm:'TrajDebug', engine_version:'test', mode:'live', model:'test',
  task_outcome:'failed', triggers:[], instances:[], attribution}
const job:Job = {id:'job', trace_id:'trace', mode:'live', status:'completed', stage:'完成', progress:100,
  attempts:1, error:null, created_at:'', updated_at:'', result:base, reviews:[]}
const trigger:Trigger = {id:'E002', step:1, taxonomy_tag:'act.UnsafeOrForbiddenAction', attribution:'agent',
  description:'未授权', category:'cat-1', confidence:'high', commitment:{step:1, quote:'refund()', matched:true},
  reference:{step:0, quote:'请先问我', matched:true}}
const instance:Instance = {id:'I0', instance_id:0, trigger_ids:['E002'], object:'操作授权', origin_step:1,
  last_trigger_step:1, terminal_relevant:true, explanation:'退款已生效', error_state:'manifest_active',
  lifecycle_evidence:[{step:2, quote:'退款成功', matched:true}]}
const td:Report = {...base, attribution:{...attribution, source:'llm_pick', category:trigger.taxonomy_tag, critical_instance_id:'I0'},
  triggers:[{...trigger, id:'E001', step:0, commitment:{step:0, quote:'无关信号'}},trigger],
  instances:[{...instance, id:'I1', instance_id:1, object:'无关实例', trigger_ids:[], terminal_relevant:false,
    fix_status:'fixed_at_step_2', error_state:'clean_resolution', lifecycle_evidence:[]},instance],
  official_output:{critical_error:{llm_pick_step:1, llm_pick_failure_mode:'越权退款', llm_pick_why_wrong:'只允许查询'}}}
const ad:Report = {...base, algorithm:'AgentDebugX', root_cause_agent:'billing',
  engine_detection:{findings:[{step_index:2,failure_mode:{name:'重复回复'},evidence:['重复命中']}]},
  official_output:{
    audit:[{stage:'global_read',payload:{step_index:1}},
      {stage:'structure_probe',payload:{strategy:'bisect',candidate:{step_index:2},
        decisions:[{upper_range:[0,1], lower_range:[2,2], selected_half:'lower'}], final_window:[2]}},
      {stage:'cross_examine',payload:{candidate:{step_index:1},verdict:'arbitrate->aao'}}],
    findings:[{step_index:1,failure_mode:{mode_id:'attribution.root_cause'},evidence:['诊断记录']}],
    recovery:{primary:{target_event_id:'step-0',requires_human_approval:true,side_effects:['memory.write'],
      suggestion_text:'先查授权\n等待用户明确同意'}},
  }}
const chief:Report = {...base, algorithm:'CHIEF', evidence:[{step:1, quote:'退款请求', matched:true}],
  official_output:{
    candidates:{candidate_error_steps:[{step_id:2},{step_id:1, data_issue:{source_step:0, explanation:'错误使用资格'},
      irrecoverability_issue:{reason:'已到账无法撤销'}, impact:{affected_steps:[2,-1,3,2]}}]},
    dag_graph:{subtasks:[{id:'S1',name:'查询',step_range:'0-0',oracle:'读取条件'},
      {id:'S2',name:'提交',step_range:'1-2',oracle:'核对授权',data_flow:[{from_step:1,to_step:2,data_item:'退款请求'}]}],
      subtask_edges:[{from:'',to:''},{from:'S1',to:'S2',explanation:'只返回资格'}]},
    final:{mistake_step:1}, stage_output:{final:'<script>示例</script>\nstep: 1'},
  }}
function openReport(report:Report, extra:Partial<Job>={}) {
  const onJump = vi.fn()
  render(<Inspector job={{...job,result:report,...extra}} report={report} stepCount={3} onJump={onJump} onReview={vi.fn()}/>)
  return onJump
}
const click = (name:string | RegExp, role='button')=>fireEvent.click(screen.getByRole(role,{name}))

it('opens single-engine details with only the chosen trigger pair and its outcome',()=>{
  const jump = openReport(td)
  expect(screen.queryByRole('tab',{name:'结论总览'})).toBeNull()
  for (const value of ['越权退款','只允许查询','“refund()”','“请先问我”','“退款成功”']) expect(screen.getByText(value)).toBeTruthy()
  expect(screen.queryByText(/无关信号/)).toBeNull()
  fireEvent.click(screen.getAllByRole('button',{name:'定位原文'})[1])
  expect(jump).toHaveBeenCalledWith(trigger.reference)
  click('查看实例 I0')
  expect(document.activeElement).toBe(screen.getByRole('tab',{name:/错误实例/}))
  expect(within(screen.getAllByRole('article')[0]).getByText('关键实例')).toBeTruthy()
  click('修复 #2')
  expect(jump).toHaveBeenLastCalledWith({step:2,quote:''})
  click(/影响最终结果 1/)
  expect(screen.queryByText('无关实例')).toBeNull()
})

it('keeps unmatched picks and unrelated instances out of a projected conclusion',()=>{
  openReport({...td,attribution:{...td.attribution!,critical_instance_id:null,critical_step:0}})
  expect(screen.queryByText('只允许查询')).toBeNull()
  expect(screen.queryByText('越权退款')).toBeNull()
  expect(screen.queryByText(/refund\(\)|无关信号/)).toBeNull()
  click('原始报告')
  expect(screen.getByRole('dialog').textContent).toContain('只允许查询')
})

it('shows global and probe candidates with the reported verdict, keeping rule hits separate',()=>{
  const jump = openReport(ad)
  expect(screen.getByText('采纳全局判断')).toBeTruthy()
  click('步骤 #2')
  expect(jump).toHaveBeenCalledWith({step:2,quote:''})
  fireEvent.click(screen.getByText(/查看二分排查范围/))
  expect(screen.getByText(/第 1 轮保留/).textContent).toContain('#2')
  click('检测发现','tab')
  expect(screen.getByText('诊断记录').closest('article')?.textContent).toContain('根因定位')
  expect(screen.getByText('重复命中').closest('article')?.textContent).toContain('重复回复')
  expect(screen.queryByRole('button',{name:'定位原文'})).toBeNull()
})

it('shows a primary recovery proposal with approval, side effects and a valid step zero',()=>{
  const jump = openReport(ad)
  click('查看恢复推演')
  expect(screen.getByText('需人工批准')).toBeTruthy()
  expect(screen.getByText(/潜在副作用/).textContent).toContain('memory.write')
  expect(screen.getByText(/先查授权/).textContent).toContain('\n等待用户明确同意')
  expect(screen.getByText(/未执行重试/)).toBeTruthy()
  click('目标步骤 #0')
  expect(jump).toHaveBeenCalledWith({step:0,quote:''})
})

it('summarizes a recorded agreement once, without inferring agreement from missing audit fields',()=>{
  const audit = [
    {stage:'global_read',payload:{step_index:1}},
    {stage:'structure_probe',payload:{strategy:'cascade',candidate:{step_index:1}}},
    {stage:'cross_examine',payload:{candidate:{step_index:1},verdict:'agreement'}},
  ]
  openReport({...ad,official_output:{audit}})
  expect(screen.getByText(/全局判断与级联排查一致/)).toBeTruthy()
  expect(screen.getAllByRole('button',{name:'步骤 #1'})).toHaveLength(1)
  cleanup()
  openReport({...ad,official_output:{audit:audit.slice(0,2)}})
  expect(screen.queryByText(/一致/)).toBeNull()
  expect(screen.queryByText('交叉裁决')).toBeNull()
})

it('previews the same detection and diagnosis envelope as the download and switches sections',()=>{
  openReport(ad)
  click('原始报告')
  const dialog = screen.getByRole('dialog',{name:'AgentDebugX-S 原始报告'})
  const shown = ()=>JSON.parse(dialog.querySelector('pre')!.textContent!)
  expect(shown()).toEqual({detection:ad.engine_detection, diagnosis:ad.official_output})
  const select = within(dialog).getByRole('combobox',{name:'报告内容'})
  fireEvent.change(select,{target:{value:within(select).getByRole<HTMLOptionElement>('option',{name:'归因过程'}).value}})
  expect(shown()).toEqual(ad.official_output!.audit)
  click('关闭')
  expect(screen.queryByRole('dialog')).toBeNull()
})

it('puts the selected CHIEF candidate first, retains both reasons and filters invalid targets',()=>{
  const jump = openReport(chief)
  click('数据来源 #0')
  expect(jump).toHaveBeenCalledWith({step:0,quote:''})
  expect(screen.getAllByRole('button',{name:'#2'})).toHaveLength(1)
  expect(screen.queryByRole('button',{name:/#-1|#3/})).toBeNull()
  click('查看 2 个候选步骤')
  const first = within(screen.getAllByRole('article')[0])
  expect(first.getByText('最终定位')).toBeTruthy()
  expect(first.getByText(/错误使用资格/)).toBeTruthy()
  expect(first.getByText(/已到账无法撤销/)).toBeTruthy()
  expect((chief.official_output!.candidates as {candidate_error_steps:{step_id:number}[]}).candidate_error_steps[0].step_id).toBe(2)
})

it('focuses the subtask containing the root, navigates real edges and ignores empty edges',()=>{
  const jump = openReport(chief)
  click('查看因果回溯')
  const pane = screen.getByRole('region',{name:'子任务详情'})
  expect(within(pane).getByRole('heading',{name:'提交'})).toBeTruthy()
  expect(pane.textContent).toContain('只返回资格')
  expect(pane.textContent).not.toContain('→')
  click('去向 #2')
  expect(jump).toHaveBeenCalledWith({step:2,quote:''})
  click('S1 · 查询')
  expect(within(pane).getByRole('heading',{name:'查询'})).toBeTruthy()
  expect(within(pane).getByText('下游')).toBeTruthy()
})

it('displays unmodified stage text without rendering markup',()=>{
  openReport(chief)
  click('原始报告')
  const select = screen.getByRole('combobox',{name:'报告内容'})
  fireEvent.change(select,{target:{value:within(select).getByRole<HTMLOptionElement>('option',{name:'阶段原文 · 最终归因'}).value}})
  const dialog = screen.getByRole('dialog')
  expect(dialog.querySelector('pre')?.textContent).toBe('<script>示例</script>\nstep: 1')
  expect(dialog.querySelector('script')).toBeNull()
})

it('opens the matching task in a long graph and allows inspection of earlier tasks',()=>{
  const subtasks = Array.from({length:8},(_,i)=>({id:'S'+i,step_range:i===7?'1-2':'0-0',name:'节点'+i}))
  openReport({...chief,official_output:{dag_graph:{subtasks}}})
  click('因果回溯','tab')
  const select = screen.getByRole<HTMLSelectElement>('combobox',{name:/子任务/})
  expect(select.value).toBe('S7')
  fireEvent.change(select,{target:{value:'S0'}})
  expect(screen.getByRole('heading',{name:'节点0'})).toBeTruthy()
  click('返回关键步骤所在任务 S7')
  expect(select.value).toBe('S7')
  expect(screen.getByText('含关键步骤')).toBeTruthy()
})

it('keeps sparse reports readable and allows expanding long original conclusions',()=>{
  const summary = '有效操作发生在用户授权前。'.repeat(30) + '结尾说明。'
  openReport({...base,algorithm:'CHIEF',attribution:{...attribution,summary},official_output:{}})
  expect(screen.queryByText(/结尾说明/)).toBeNull()
  click('展开全文')
  expect(screen.getByText(/结尾说明/).textContent).toContain(summary)
  expect(screen.queryByRole('button',{name:'原始报告'})).toBeNull()
  click('因果回溯','tab')
  expect(screen.getByText('本次诊断没有因果图。')).toBeTruthy()
})

it('keeps the original agent and reasons off a changed review while keeping original details available',()=>{
  openReport({...chief,root_cause_agent:'billing'},{reviews:[{id:'r',created_at:'',data:{
    decision:'modified',critical_step:2,category:'',summary:'复核后的结论',notes:''}}]})
  expect(screen.getByText('复核后的结论')).toBeTruthy()
  expect(screen.queryByText(/错误使用资格|billing/)).toBeNull()
  click('证据与候选','tab')
  expect(screen.getByRole('button',{name:'#1'})).toBeTruthy()
  expect(screen.getByText('引擎原始结论')).toBeTruthy()
})

it('exports only available engine reports for the primary and secondary runs',()=>{
  const result = {...td, engine_runs:{trajdebug:{status:'completed'},agentdebugx:{status:'failed'},chief:{status:'completed',report:chief}}} satisfies Report
  render(<ExportDialog job={{...job,result}} onClose={vi.fn()}/>)
  const links = screen.getAllByRole('link',{name:/原始报告/}).map(a=>a.getAttribute('href'))
  expect(links).toEqual(['/api/jobs/job/artifacts/trajdebug','/api/jobs/job/artifacts/chief'])
})
