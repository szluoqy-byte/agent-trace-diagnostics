// @vitest-environment jsdom
import {afterEach,expect,it} from 'vitest'
import {cleanup,render,screen} from '@testing-library/react'
import {ConclusionStatus} from './ConclusionStatus'

afterEach(cleanup)

it.each([
  ['waived','推荐采用','green'],
  ['confirmed','人工确认','green'],
  ['modified','人工确认','green'],
  [null,'建议复核','yellow'],
] as const)('shows %s with its conclusion label and color', (status,label,color)=>{
  render(<ConclusionStatus status={status} step={0} reason="请核对工具是否已恢复"/>)
  expect(screen.getByText(label).classList.contains(color)).toBe(true)
  if(status==='waived') expect(screen.getByText(label).title).toContain('未发现需要复核的归因风险')
  expect(!!screen.queryByText('请核对工具是否已恢复')).toBe(status===null)
})

it('does not turn a rejected or unlocated diagnosis into a review request', ()=>{
  const {rerender} = render(<ConclusionStatus status={null} step={null}/>)
  expect(screen.getByText('—')).toBeTruthy()
  rerender(<ConclusionStatus status="rejected" step={1}/>)
  expect(screen.getByText('—')).toBeTruthy()
  rerender(<ConclusionStatus status="not_applicable" step={1}/>)
  expect(screen.getByText('—')).toBeTruthy()
})
