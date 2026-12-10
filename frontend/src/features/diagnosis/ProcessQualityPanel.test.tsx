// @vitest-environment jsdom
import {afterEach, expect, it, vi} from 'vitest'
import {cleanup, fireEvent, render, screen, within} from '@testing-library/react'
import type {Job, ProcessQuality, RecoveryVerdict} from '../../types'
import ProcessQualityPanel from './ProcessQualityPanel'

afterEach(cleanup)

function recoveryItem(call_number:number, verdict:RecoveryVerdict, reason:string) {
  return {verdict, reason, suggestion:'', evidence:[{span_id:'call-'+call_number, step:call_number-1, call_number, title:'查询库存'}]}
}

function job(quality:ProcessQuality):Job {
  return {id:'quality', trace_id:'trace', mode:'live', status:'completed', stage:'', progress:100, attempts:1,
    error:null, created_at:'', updated_at:'', result:{engine_version:'trace-s-v2', mode:'live', model:'fixture',
      triggers:[],instances:[],process_quality:quality}}
}

const efficiency:ProcessQuality['efficiency'] = {
  status:'insufficient', tool_calls:52, assessed_calls:0, score:null, findings:[],
  coverage:{delivery:'missing', complete_calls:20, missing_arguments:21, missing_result:8, partial_payload:3, outside_budget:0}
}

it('explains zero efficiency coverage and shows other recovery judgments separately', () => {
  const onJump = vi.fn()
  const quality:ProcessQuality = {efficiency, recovery:{status:'partial', error_calls:6, assessed_errors:5, score:null,
    assessments:[1,2,3,4].map(n=>recoveryItem(n,'appropriate','可核对的重试')).concat([
      recoveryItem(5,'needs_improvement','参数未修正'),
      recoveryItem(6,'insufficient','没有可关联的后续动作'),
    ])}}
  render(<ProcessQualityPanel job={job(quality)} onJump={onJump} busy={false}/>)
  const efficiencyRegion = screen.getByRole('region',{name:'执行效率'})
  expect(within(efficiencyRegion).getByText('全轨迹覆盖 0 / 52 次调用')).toBeTruthy()
  expect(within(efficiencyRegion).getByText(/未识别到可核对的最终交付/)).toBeTruthy()
  expect(within(efficiencyRegion).getByText('20 次调用具备完整的入参与返回值。')).toBeTruthy()
  expect(within(efficiencyRegion).getByText('8 次缺少返回值。')).toBeTruthy()
  const recoveryRegion = screen.getByRole('region',{name:'异常恢复'})
  expect(within(recoveryRegion).getByText('恢复合理 · 4 次')).toBeTruthy()
  expect(within(recoveryRegion).getByText('参数未修正')).toBeTruthy()
  expect(within(recoveryRegion).getByText('没有可关联的后续动作')).toBeTruthy()
  expect(within(recoveryRegion).queryByText('可核对的重试')).toBeNull()
  fireEvent.click(within(recoveryRegion).getByRole('button',{name:'查看调用 #6 查询库存'}))
  expect(onJump).toHaveBeenCalledWith({span_id:'call-6',step:5,quote:''})
})

it('identifies missing assessments in an older result', () => {
  const quality:ProcessQuality = {efficiency:{...efficiency, coverage:undefined},
    recovery:{status:'partial', error_calls:6, assessed_errors:4, score:null,
      assessments:[1,2,3,4].map(n=>recoveryItem(n,'appropriate','可核对的重试'))}}
  render(<ProcessQualityPanel job={job(quality)} onJump={vi.fn()} busy={false}/>)
  expect(screen.getByText('2 次异常的明细未保存在历史报告中。重新评估后可查看原因。')).toBeTruthy()
  expect(screen.getByText('历史报告未保存证据缺口明细。重新评估后可查看缺失项目。')).toBeTruthy()
})

it('distinguishes a model assessment gap from missing trace evidence', () => {
  const quality:ProcessQuality = {efficiency:{...efficiency, coverage:undefined, model_unassessed:5},
    recovery:{status:'partial', error_calls:2, assessed_errors:1, score:null, model_unassessed:1,
      assessments:[recoveryItem(1,'appropriate','可核对的重试'),
        recoveryItem(2,'not_assessed','模型未返回可核验的评估结论。')]}}
  render(<ProcessQualityPanel job={job(quality)} onJump={vi.fn()} busy={false}/>)
  const efficiencyRegion = within(screen.getByRole('region',{name:'执行效率'}))
  expect(efficiencyRegion.getByText('模型评估未完成')).toBeTruthy()
  expect(efficiencyRegion.getByText('5 次调用未获得可核验的模型评估。')).toBeTruthy()
  const recoveryRegion = within(screen.getByRole('region',{name:'异常恢复'}))
  expect(recoveryRegion.getByText('模型未返回可核验的评估结论。')).toBeTruthy()
  expect(recoveryRegion.getByText('恢复合理 · 1 次')).toBeTruthy()
})

it('shows candidate completion and archive coverage as separate counts', () => {
  const quality:ProcessQuality = {efficiency:{...efficiency, status:'partial', tool_calls:114, candidate_calls:18,
    assessed_calls:12, model_unassessed:6, model_invalid_json:6,
    coverage:{delivery:'available', complete_calls:18, missing_arguments:0, missing_result:0, partial_payload:14,
      outside_budget:0, inspected_calls:32, unexpanded_payload:82, truncated_payload:8, unavailable_payload:6}},
    recovery:{status:'not_applicable', error_calls:0, assessed_errors:0, score:null, assessments:[]}}
  render(<ProcessQualityPanel job={job(quality)} onJump={vi.fn()} busy={false}/>)
  const region = within(screen.getByRole('region',{name:'执行效率'}))
  const coverage = region.getByText('全轨迹覆盖 12 / 114 次调用')
  const candidates = region.getByText('本轮候选完成 12 / 18 次')
  expect(coverage.nextElementSibling).toBe(candidates)
  expect(candidates.nextElementSibling).toBe(region.getByText(/其中 6 次因模型响应无法解析为 JSON/))
  expect(region.getByText('本轮尝试读取 32 次调用的正文。')).toBeTruthy()
  expect(region.getByText('82 次调用因评估条数上限未读取正文。')).toBeTruthy()
  expect(region.getByText('8 次调用的正文超出评估长度预算。')).toBeTruthy()
  expect(region.getByText('6 次调用的归档正文或引用未能完整读取。')).toBeTruthy()
})

it.each([
  ['completion_reference', 'available', '已识别', '查看交付来源'],
  ['external_reference', 'missing', '待补充', '查看相关调用'],
] as const)('links the raw source for %s', (reason, delivery, label, button) => {
  const onJump = vi.fn()
  const quality:ProcessQuality = {efficiency:{...efficiency, coverage:{...efficiency.coverage!,delivery},
    delivery:{reason,evidence:{span_id:'answer',step:17,call_number:12,title:'可核对的消息'}}},
    recovery:{status:'not_applicable', error_calls:0, assessed_errors:0, score:null, assessments:[]}}
  render(<ProcessQualityPanel job={job(quality)} onJump={onJump} busy={false}/>)
  expect(screen.getByText('最终交付 · '+label)).toBeTruthy()
  fireEvent.click(screen.getByRole('button',{name:`${button} #12 可核对的消息`}))
  expect(onJump).toHaveBeenCalledWith({span_id:'answer',step:17,quote:''})
})
