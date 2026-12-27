// @vitest-environment jsdom
import {afterEach,beforeEach,expect,it,vi} from 'vitest'
import {cleanup,fireEvent,render,screen,waitFor,within} from '@testing-library/react'
import App from '../../App'
import {api,post} from '../../api'

vi.mock('../../api',async original=>({...await original<typeof import('../../api')>(),api:vi.fn(),post:vi.fn()}))
const config={diagnosis_mode:'standard',model:'原模型',model_connection_id:'saved'}
const counts={total:3,completed:3,business_failed:3}
const run={id:'r',config,counts,status:'completed',created_at:'2026-12-21',read_only:false}
const task={id:'t',name:'退款复查',input_count:3,latest_run_id:'r',runs:[run],counts}
const trace={id:'a',data:{title:'退款核查',outcome:'failed',kind:'imported',task_description:'查询订单',messages:[{step:0,role:'user',name:'用户',content:'查询订单'}]}}
const job={id:'j',mode:'live',status:'completed',trace_id:trace.id,progress:100,stage:'分析完成',result:{triggers:[],instances:[]}}
const record={job_id:'j',run_id:'r',task_id:'t',task_name:task.name,...config,status:'completed',created_at:'2026-12-21'}
const row={id:'a',title:trace.data.title,outcome:'failed',mode:'live',job_id:'j',diagnosis:'completed',steps:1}
const details={trace,job,read_only:false,attempts:[],navigation:{index:0,total:3}}
const library={trace,job,selected:record,latest:record,current_job_id:'j',task_count:1}
const single='重新分析本条'
const confirmSingle='确认重新分析本条'
const all='重新分析全部（3 条）'
function openPage(hash:string,overrides:Record<string,unknown>={}) {
  const routes:Record<string,unknown>={
    '/config':{ready:true},
    '/model-configurations':{items:[{id:'saved',name:'原模型',model:'原模型'},{id:'new',name:'新模型',model:'新模型'}]},
    '/tasks/t':task,
    '/tasks/t/runs/r/traces':{items:[row],total:1,page:1,page_size:10,pages:1,counts,read_only:false},
    '/tasks/t/runs/r/traces/a':details,
    '/trace-library/a/diagnosis':library,
  }
  vi.mocked(api).mockImplementation(async path=>{
    const key=path.split('?')[0]
    return overrides[key] ?? routes[key]
  })
  window.history.replaceState(null,'','#'+hash)
  render(<App/>)
}

beforeEach(()=>{window.scrollTo=vi.fn();Element.prototype.scrollIntoView=vi.fn()})
afterEach(()=>{cleanup();vi.resetAllMocks();window.history.replaceState(null,'','/')})

it('confirms a new run for the whole task even when one visible trace is selected',async()=>{
  openPage('/tasks/t?search=核查')
  fireEvent.click(await screen.findByLabelText('选择轨迹 a'))
  const primary=screen.getByRole('button',{name:all})
  expect(primary.closest('.ws-heading')).toBeTruthy()
  fireEvent.click(primary)
  const dialog=within(screen.getByRole('dialog',{name:'重新分析全部 3 条轨迹？'}))
  expect(dialog.getByText(/包含筛选范围外的轨迹/)).toBeTruthy()
  const model=dialog.getByRole('combobox') as HTMLSelectElement
  await waitFor(()=>expect(model.value).toBe('saved'))
  fireEvent.change(model,{target:{value:'new'}})
  fireEvent.click(dialog.getByRole('radio',{name:/深度诊断/}))
  expect(post).not.toHaveBeenCalled()
  vi.mocked(post).mockResolvedValueOnce({run_id:'next'})
  fireEvent.click(dialog.getByRole('button',{name:'确认重新分析（3 条）'}))
  await waitFor(()=>expect(screen.queryByRole('dialog')).toBeNull())
  expect(post).toHaveBeenCalledExactlyOnceWith('/tasks/t/runs',{model_connection_id:'new',diagnosis_mode:'deep'})
  expect(decodeURIComponent(location.hash)).toBe('#/tasks/t?search=核查')
})

it('limits the row action to its job, supports cancellation and keeps failures in the dialog',async()=>{
  openPage('/tasks/t?search=核查&page=1')
  const trigger=await screen.findByRole('button',{name:single})
  const row=within(trigger.closest('tr')!)
  expect(row.queryByRole('button',{name:'查看详情'})).toBeNull()
  expect(screen.queryByRole('columnheader',{name:'操作'})).toBeNull()
  expect(trigger.title).toBe(single)
  expect(row.getByRole('link',{name:'退款核查'}).getAttribute('href')).toContain('#/tasks/t/traces/a')
  fireEvent.click(trigger)
  const dialog=within(screen.getByRole('dialog'))
  for (const text of ['退款核查','退款复查','标准诊断 · 原模型',/其他 2 条轨迹不变/])expect(dialog.getByText(text)).toBeTruthy()
  fireEvent.click(dialog.getByRole('button',{name:'取消'}))
  expect(post).not.toHaveBeenCalled()
  fireEvent.click(trigger)
  vi.mocked(post).mockRejectedValueOnce(new Error('原模型不可用')).mockResolvedValueOnce({id:'new'})
  fireEvent.click(screen.getByRole('button',{name:confirmSingle}))
  expect((await screen.findByRole('alert')).textContent).toBe('原模型不可用')
  fireEvent.click(screen.getByRole('button',{name:confirmSingle}))
  await waitFor(()=>expect(screen.queryByRole('dialog')).toBeNull())
  expect(vi.mocked(post).mock.calls).toEqual([['/jobs/j/regenerate'],['/jobs/j/regenerate']])
  expect(decodeURIComponent(location.hash)).toBe('#/tasks/t?search=核查&page=1')
})

it('keeps a single action in the heading across every detail tab',async()=>{
  openPage('/tasks/t/traces/a')
  const trigger=await screen.findByRole('button',{name:single})
  expect(trigger.closest('.ws-detail-heading')).toBeTruthy()
  for (const name of ['执行记录','分析详情','概览']) {
    fireEvent.click(screen.getByRole('tab',{name}))
    expect(screen.getByRole('button',{name:single})).toBe(trigger)
  }
  fireEvent.click(trigger)
  vi.mocked(post).mockResolvedValueOnce({id:'next'})
  fireEvent.click(screen.getByRole('button',{name:confirmSingle}))
  await waitFor(()=>expect(screen.queryByRole('dialog')).toBeNull())
  expect(post).toHaveBeenCalledExactlyOnceWith('/jobs/j/regenerate')
})

it('identifies the source task for quality assessments and follows the new result from a current library link',async()=>{
  const quality={...job,result:{...job.result,analysis_kind:'process_quality'}}
  openPage('/library/a?page=2&analysis=j',{'/trace-library/a/diagnosis':{
    ...library,job:quality,trace:{...trace,data:{...trace.data,outcome:'succeeded'}},
  }})
  fireEvent.click(await screen.findByRole('button',{name:single}))
  const dialog=within(screen.getByRole('dialog'))
  expect(dialog.getByText('退款复查')).toBeTruthy()
  expect(dialog.getByText('过程质量评估 · 原模型')).toBeTruthy()
  vi.mocked(post).mockResolvedValueOnce({id:'next'})
  fireEvent.click(dialog.getByRole('button',{name:confirmSingle}))
  await waitFor(()=>expect(location.hash).toBe('#/library/a?page=2'))
  expect(post).toHaveBeenCalledExactlyOnceWith('/jobs/j/regenerate')
})

it('blocks a second submission and shows the running job instead of a new action',async()=>{
  const routes:Record<string,unknown>={}
  const tracePath='/tasks/t/runs/r/traces/a'
  openPage('/tasks/t/traces/a',routes)
  fireEvent.click(await screen.findByRole('button',{name:single}))
  let complete!:(result:{id:string})=>void
  vi.mocked(post).mockReturnValueOnce(new Promise(resolve=>{complete=resolve}))
  const confirm=screen.getByRole('button',{name:confirmSingle}) as HTMLButtonElement
  fireEvent.click(confirm)
  expect(confirm.disabled).toBe(true)
  fireEvent.click(confirm)
  expect(post).toHaveBeenCalledTimes(1)
  routes[tracePath]={...details,job:{...job,id:'next',status:'running',progress:35,stage:'读取轨迹',result:null}}
  complete({id:'next'})
  const progress=await screen.findByText('分析中 · 35%')
  expect(progress.closest('.ws-detail-heading')).toBeTruthy()
  expect(screen.queryByRole('button',{name:single})).toBeNull()
})

it('only offers a row action for a completed live job, and disables the task action during analysis',async()=>{
  const active={...counts,running:1,completed:1}
  const items=[row,{...row,id:'b',job_id:'b',diagnosis:'running'},{...row,id:'c',job_id:'c',mode:'demo'}]
  openPage('/tasks/t',{
    '/tasks/t':{...task,counts:active},
    '/tasks/t/runs/r/traces':{items,total:3,page:1,page_size:10,pages:1,counts:active,read_only:false},
  })
  const trigger=await screen.findByRole('button',{name:single})
  expect(trigger.closest('tr')?.id).toBe('row-a')
  expect((screen.getByRole('button',{name:all}) as HTMLButtonElement).disabled).toBe(true)
})

it.each([
  ['historical',{current_job_id:'newer'}],
  ['outdated',{job:{...job,business_outdated:true}}],
  ['read only',{job:{...job,read_only:true}}],
  ['running',{latest:{...record,job_id:'next',status:'running'}}],
  ['standalone',{selected:{...record,run_id:null}}],
  ['demo',{job:{...job,mode:'demo'}}],
] as const)('does not regenerate a %s library result',async(kind,data)=>{
  openPage(kind==='historical'?'/library/a?analysis=j':'/library/a',{'/trace-library/a/diagnosis':{...library,...data}})
  await screen.findByRole('heading',{name:'退款核查'})
  expect(screen.queryByRole('button',{name:single})).toBeNull()
  if(kind==='historical')expect(screen.getByRole('link',{name:'查看当前分析'})).toBeTruthy()
  if(kind==='outdated')expect(screen.getByRole('button',{name:'按最新结果新建任务'})).toBeTruthy()
})
