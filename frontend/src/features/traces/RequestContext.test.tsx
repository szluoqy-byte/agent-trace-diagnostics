// @vitest-environment jsdom
import {afterEach, expect, it, vi} from 'vitest'
import {cleanup, fireEvent, render, screen} from '@testing-library/react'
import {api} from '../../api'
import RequestContext from './RequestContext'
import GDEClawPreview from './GDEClawPreview'

vi.mock('../../api', () => ({api:vi.fn()}))
afterEach(()=>{cleanup(); vi.resetAllMocks()})

it('opens the exact model call lazily from a GDEClaw request step and keeps tool payloads',async()=>{
  vi.mocked(api).mockResolvedValueOnce({sections:[{label:'请求上下文',step:4,text:'3 条消息'}]})
    .mockResolvedValueOnce({selected_span:'a/b',capture:{mode:'reconstructed'},parameters:{messages:[
      {role:'system',content:'审核权限'}, {role:'assistant',tool_calls:[{id:'id42',function:{name:'lookup'}}]},
      {role:'tool',tool_call_id:'id42',content:'ok'},
    ]}})
  render(<GDEClawPreview traceId="t" spanId="a/b" onlyStep={4} hasRequest/>)
  const toggle=await screen.findByRole('button',{name:/请求上下文.*3 条消息/})
  expect(api).toHaveBeenCalledTimes(1)
  fireEvent.click(toggle)
  fireEvent.click(await screen.findByText('展开全部'))
  expect(vi.mocked(api).mock.calls[1][0]).toBe('/playground/traces/t?span_id=a%2Fb')
  expect(screen.getByText('审核权限')).toBeTruthy()
  expect(screen.getByText(/lookup/)).toBeTruthy()
  expect(screen.getByText(/tool_call_id: id42/)).toBeTruthy()
  fireEvent.click(toggle)
  expect(screen.queryByText('审核权限')).toBeNull()
})

it('opens the latest page and searches earlier messages without another request',async()=>{
  vi.mocked(api).mockResolvedValue({selected_span:'m',parameters:{messages:Array.from({length:42},
    (_,i)=>({role:'user',content:'content-'+i}))}})
  render(<RequestContext traceId="t" spanId="m"/>)
  fireEvent.click(screen.getByText('查看消息'))
  expect(await screen.findByText('content-41')).toBeTruthy()
  expect(screen.queryByText('content-0')).toBeNull()
  fireEvent.click(screen.getByText('更早消息'))
  expect(screen.getByText('content-2')).toBeTruthy()
  fireEvent.change(screen.getByRole('searchbox'),{target:{value:'content-0'}})
  expect(screen.getByText('content-0')).toBeTruthy()
  expect(api).toHaveBeenCalledTimes(1)
})

it('never shows another call as a fallback, and reports unavailable messages',async()=>{
  vi.mocked(api).mockResolvedValueOnce({selected_span:'other',parameters:{messages:[{role:'user',content:'wrong'}]}})
    .mockResolvedValueOnce({selected_span:'b',parameters:{messages:[]}})
  const {rerender}=render(<RequestContext traceId="t" spanId="a"/>)
  fireEvent.click(screen.getByText('查看消息'))
  expect(await screen.findByText(/未能还原/)).toBeTruthy()
  expect(screen.queryByText('wrong')).toBeNull()
  rerender(<RequestContext traceId="t" spanId="b"/>)
  expect(await screen.findByText(/未能还原/)).toBeTruthy()
  expect(api).toHaveBeenCalledTimes(2)
})
