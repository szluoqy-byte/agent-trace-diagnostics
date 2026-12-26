import {expect,it} from 'vitest'
import {copyName,diagnosisName,displayTaskName,improvementName} from './taskNames'

it('builds names from included traces and file stems without appending dates',()=>{
  const one={title:'订单退款核查'}, two={title:'申请退款'}
  expect(diagnosisName([one])).toBe(one.title)
  expect(diagnosisName([one,two])).toBe('订单退款核查 等 2 条')
  expect(diagnosisName([one,two],[{name:'售后.v3.jsonl'}])).toBe('售后.v3')
  expect(diagnosisName([{title:'   '}])).toBe('轨迹诊断')
  expect(improvementName('售后助手')).toBe('售后助手 · 改进建议')
  expect(improvementName('退款改进建议')).toBe('退款改进建议')
  expect(Array.from(diagnosisName([{title:'😀'.repeat(100)}]))).toHaveLength(28)
})

it('compacts legacy generated suffixes but leaves unrelated names and dates alone',()=>{
  const old='售后助手 改进建议 · 2026-12-25 · 副本 · 副本'
  expect(displayTaskName(old,true)).toBe('售后助手 · 改进建议 · 副本 2')
  expect(displayTaskName('售后助手 · 改进建议 · 2026-12-25',true)).toBe('售后助手 · 改进建议')
  expect(copyName(old,true)).toBe('售后助手 · 改进建议 · 副本 3')
  expect(copyName('售后 · 副本 9')).toBe('售后 · 副本 10')
  expect(displayTaskName('项目副本 · 2026-12-25',true)).toBe('项目副本 · 2026-12-25')
  expect(displayTaskName('部署方案 改进建议 · 2026-12-25')).toBe('部署方案 改进建议 · 2026-12-25')
  const long=copyName('字'.repeat(92)+'😀'.repeat(3)+' · 副本')
  expect(long.length).toBeLessThanOrEqual(100)
  expect(long).toBe('字'.repeat(92)+' · 副本 2')
})
