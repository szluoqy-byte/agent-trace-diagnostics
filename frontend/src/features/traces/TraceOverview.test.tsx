// @vitest-environment jsdom
import {afterEach,expect,it,vi} from 'vitest'
import {cleanup,fireEvent,render,screen,within} from '@testing-library/react'
import type {Job,Trace} from '../../types'
import TraceOverview from './TraceOverview'

afterEach(cleanup)

const trace:Trace = {id:'refund',data:{title:'退款查询',task_description:'仅查询退货条件。',messages:[],
  annotation:{},source:'test',kind:'imported',outcome:'failed'}}
const request = {step:1,quote:'先不要提交退款',source_kind:'original' as const,original_matched:true}
const call = {step:4,quote:'create_refund',source_kind:'original' as const,original_matched:true}
const job:Job = {id:'job',trace_id:trace.id,mode:'live',status:'completed',stage:'',progress:100,attempts:1,
  error:null,created_at:'',updated_at:'',result:{schema_version:2,engine_version:'test',mode:'live',model:'test',
    triggers:[],instances:[],evidence:[call,request,{step:5,quote:'仅在压缩视图中可见',source_kind:'compressed',matched:true}],
    attribution:{critical_instance_id:null,critical_step:4,category:'fixture',summary:'未经确认即提交退款。',reasoning:'',
      fix_suggestions:[],confidence:'high'}}}

it('prefers a short verified quote for the same step and keeps the exact citation on jump',()=>{
  const onJump=vi.fn()
  const packet = {...call,quote:'tool.error\n/data/state\nerror'}
  const diagnosis = {...job,result:{...job.result!,evidence:[request,packet,call]}}
  render(<TraceOverview trace={trace} job={diagnosis} critical={4} onJump={onJump} onAnalysis={vi.fn()}/>)
  expect(screen.getAllByRole('listitem')).toHaveLength(2)
  fireEvent.click(screen.getByRole('button',{name:/^#4.*create_refund/}))
  expect(onJump).toHaveBeenCalledWith(call)
})

it('shows the diagnosis before the review details and only links traceable original evidence',()=>{
  const onJump=vi.fn(), onReview=vi.fn(), onAnalysis=vi.fn()
  render(<TraceOverview trace={trace} job={job} critical={4} onJump={onJump} onAnalysis={onAnalysis} onReview={onReview}/>)
  expect(screen.getByText('未经确认即提交退款。')).toBeTruthy()
  expect(screen.queryByText('仅在压缩视图中可见')).toBeNull()
  fireEvent.click(screen.getByRole('button',{name:/#1.*先不要提交退款/}))
  expect(onJump).toHaveBeenCalledWith(request)
  fireEvent.click(screen.getByRole('button',{name:'人工复核'}))
  expect(onReview).toHaveBeenCalledOnce()
  fireEvent.click(screen.getByRole('button',{name:'查看分析详情'}))
  expect(onAnalysis).toHaveBeenCalledOnce()
})

it('links the failure chain to source quotes and respects a changed or rejected review',()=>{
  const onJump = vi.fn()
  const diagnosis = {symptom:'用户只要求查询，实际已提交退款。',root_cause:'未获确认就提交退款。',
    causal_chain:[{event:'用户禁止直接提交',evidence:request},{event:'提交退款',evidence:call}]}
  const combined:Job = {...job,result:{...job.result!,synthesis:{status:'completed',summary:diagnosis.root_cause,
    attribution_basis:{step:4,reason:'调用方已经收到失败结果。',factors:[{step:6,explanation:'重试未成功。'}]},
    critical_step:4,preferred_engine:'agentdebugx',diagnosis,evidence:[],model:'test',calls:1}}}
  const props = {trace,onJump,onAnalysis:vi.fn()}
  const {rerender} = render(<TraceOverview {...props} job={combined} critical={4}/>)
  expect(screen.getByText(diagnosis.root_cause)).toBeTruthy()
  expect(screen.getByText(diagnosis.symptom)).toBeTruthy()
  expect(screen.getByText('调用方已经收到失败结果。')).toBeTruthy()
  fireEvent.click(screen.getByRole('button',{name:'#6'}))
  expect(onJump).toHaveBeenLastCalledWith({step:6,quote:''})
  expect(screen.queryByText('涉及模块')).toBeNull()
  fireEvent.click(screen.getByRole('button',{name:'#1 用户禁止直接提交'}))
  expect(onJump).toHaveBeenLastCalledWith(request)
  fireEvent.click(screen.getByText('关键证据'))
  fireEvent.click(screen.getByRole('button',{name:'#4 create_refund'}))
  expect(onJump).toHaveBeenLastCalledWith(call)
  for (const decision of ['modified','rejected']) {
    const review = {id:'r',created_at:'',data:{decision,summary:'新结论',category:'',critical_step:null,notes:''}}
    rerender(<TraceOverview {...props} job={{...combined,reviews:[review]}} critical={null}/>)
    expect(screen.queryByText(diagnosis.root_cause)).toBeNull()
    expect(screen.queryByText('因果链路')).toBeNull()
    expect(screen.queryByText('重试未成功。')).toBeNull()
    expect(screen.getByText('新结论')).toBeTruthy()
  }
})

it('reports a symptom without attributing an unverified root cause',()=>{
  const unresolved:Job = {...job,result:{...job.result!,synthesis:{status:'completed',summary:'根因待确认。退款未到账。',
    critical_step:null,preferred_engine:null,diagnosis:{symptom:'退款未到账。'},evidence:[],model:'test',calls:1}}}
  render(<TraceOverview trace={trace} job={unresolved} critical={null} onJump={vi.fn()} onAnalysis={vi.fn()}/>)
  expect(screen.getByText('待确认')).toBeTruthy()
  expect(screen.getByText('退款未到账。')).toBeTruthy()
  expect(screen.queryByText('因果链路')).toBeNull()
  expect(screen.queryByText(job.result!.attribution!.summary)).toBeNull()
})

it('shows execution efficiency and recovery separately when final delivery cannot be verified',()=>{
  const success = {...trace,data:{...trace.data,outcome:'succeeded'}}
  const assessment:Job = {...job,result:{...job.result!,analysis_kind:'process_quality',process_quality:{
    efficiency:{status:'insufficient',tool_calls:8,assessed_calls:0,score:null,findings:[],
      coverage:{delivery:'missing',complete_calls:6,missing_arguments:1,missing_result:1,partial_payload:0,outside_budget:0}},
    recovery:{status:'completed',error_calls:2,assessed_errors:2,score:1,assessments:[]}}}}
  render(<TraceOverview trace={success} job={assessment} critical={null} onJump={vi.fn()} onAnalysis={vi.fn()}/>)
  const overview = within(screen.getByRole('region',{name:'过程评估概览'}))
  expect(overview.getByText('未能从记录核验最终交付，暂无法评估执行效率。')).toBeTruthy()
  expect(overview.getByText('已评估 2 / 2 次工具异常。')).toBeTruthy()
  expect(overview.queryByText('未经确认即提交退款。')).toBeNull()
})

it('explains the limits of failure diagnosis without suggesting the user can launch it',()=>{
  const blocked = {...trace,data:{...trace.data,linear_error:'存在并发分支，无法确认单一消息顺序。'}}
  render(<TraceOverview trace={blocked} job={null} critical={null}
    onJump={vi.fn()} onAnalysis={vi.fn()} onFilter={vi.fn()}/>)
  expect(screen.getByRole('heading',{name:'诊断范围'})).toBeTruthy()
  expect(screen.getByText(blocked.data.linear_error)).toBeTruthy()
  expect(screen.queryByText(/可从轨迹库发起分析/)).toBeNull()
})
