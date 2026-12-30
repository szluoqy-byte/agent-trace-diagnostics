// @vitest-environment jsdom
import {afterEach,expect,it,vi} from 'vitest'
import {cleanup,fireEvent,render,screen,waitFor} from '@testing-library/react'
import {post} from '../../api'
import {WorkspaceContext} from '../../workspace'
import StopTask,{type TaskTarget} from './StopTask'

vi.mock('../../api',()=>({post:vi.fn()}))
afterEach(()=>{cleanup();vi.resetAllMocks()})

function controls(task:TaskTarget,compact=false){
  return <WorkspaceContext value={{config:null,version:0,busy:false,refresh:vi.fn(),notify:vi.fn(),go:vi.fn(),openSettings:vi.fn(),
    action:async(work,_,onError)=>{
      try{return await work()}catch(error){onError?.((error as Error).message)}
    }}}>
    <StopTask task={task} compact={compact}/>
  </WorkspaceContext>
}

const button=(name:string)=>screen.getByRole('button',{name})
const running={id:'a',name:'订单诊断',status:'running',latest_run_id:'r1'}

it('only stops after confirmation and pins the run seen when the dialog opened',async()=>{
  vi.mocked(post).mockRejectedValueOnce(new Error('分析轮次已变化，请刷新后重试。'))
  const view=render(controls(running,true))
  fireEvent.click(button('终止任务 订单诊断'))
  fireEvent.click(button('取消'))
  expect(post).not.toHaveBeenCalled()
  fireEvent.click(button('终止任务 订单诊断'))
  view.rerender(controls({...running,latest_run_id:'r2'},true))
  fireEvent.click(button('确认终止'))
  expect((await screen.findByRole('alert')).textContent).toContain('轮次已变化')
  expect(post).toHaveBeenCalledWith('/tasks/a/cancel?run_id=r1')
})

it('makes it explicit that stopping a queued child will end its full analysis',async()=>{
  vi.mocked(post).mockResolvedValue({status:'cancelled'})
  render(controls({...running,status:'queued',full_parent_id:'full'}))
  fireEvent.click(button('终止完整分析'))
  expect(screen.getByText(/确定终止整个流程/)).toBeTruthy()
  fireEvent.click(button('确认终止'))
  await waitFor(()=>expect(screen.queryByRole('dialog')).toBeNull())
  expect(post).toHaveBeenCalledWith('/tasks/full/cancel')
})

it.each(['completed','draft','pending','partial','failed','cancelled'])('offers no stop action for %s',status=>{
  render(controls({...running,status}))
  expect(screen.queryByRole('button')).toBeNull()
})
