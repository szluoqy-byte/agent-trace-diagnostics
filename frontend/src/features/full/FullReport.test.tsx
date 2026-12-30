// @vitest-environment jsdom
import {afterEach,beforeEach,expect,it,vi} from 'vitest'
import {cleanup,fireEvent,render,screen,waitFor,within} from '@testing-library/react'
import App from '../../App'
import {api,post} from '../../api'
import type {FullTask,Stage,Step} from './types'

vi.mock('../../api',async original=>({...await original<typeof import('../../api')>(),api:vi.fn(),post:vi.fn()}))

const path='/full-analyses/full-id'
const tab=(name:string)=>screen.getByRole('tab',{name:new RegExp(name)})
const panel=()=>within(screen.getByRole('tabpanel'))
const child=()=>panel().getByRole('link',{name:'跳转至详情'}).getAttribute('href')
function step(key:Stage):Step{
  return {key,status:'completed',completed:1,total:1,failed:0,reused:0,skipped:0,children:[{id:key+'-task',reused:false}]}
}

let report:FullTask
beforeEach(()=>{
  window.history.replaceState(null,'','#/tasks/full/full-id')
  report={
    id:'full-id',name:'回归验证',agent:'shop',agent_name:'售后',agent_version:'v1',count:2,assessed:0,
    outcomes:{failed:1,succeeded:1},model:'fixture',diagnosis_mode:'standard',prompt_language:'zh',
    stage:4,status:'completed',pauses:[],advice_limit:10,adoptions:[],
    steps:[step('inspection'),step('diagnosis'),step('discovery'),step('improvement')],
    issues:[{issue_key:'common',member_count:2,label:'重复提交',priority:'high'},
      {issue_key:'single',member_count:1,label:'漏填字段',priority:'low'}],
    selected:['common'],suggestions:[{issue_key:'common',task_id:'improvement-task',change:'校验请求编号',verification:'重放重复请求'}],
  }
  vi.mocked(api).mockImplementation(async url=>{
    if(url==='/config')return {}
    if(url===path)return report
    if(url.startsWith(path+'/stages/diagnosis?'))return {total:1,items:[
      {id:'t',title:'退款',job_id:'pinned',diagnosis:'completed',outcome:'failed',critical_step:0,summary:'遗漏审批校验',review_status:'modified'},
    ]}
    if(url.startsWith(path+'/stages/inspection?'))return {total:1,items:[
      {task_id:'inspection-task',trace_id:'t',title:'退款',outcome:'failed',status:'adopted',analysis:'未审批即退款'},
    ]}
    throw new Error('Unexpected URL '+url)
  })
})
afterEach(()=>{cleanup();vi.clearAllMocks();window.history.replaceState(null,'','#/tasks')})

it('switches the single panel in place and separates batch navigation from the preview',async()=>{
  report.steps[1].children.unshift({id:'previous',name:'历史批次',reused:true})
  render(<App/>)
  await screen.findByText('重放重复请求')
  expect(screen.queryByText('漏填字段')).toBeNull()
  expect(child()).toBe('#/tasks/improvements/improvement-task')
  expect(vi.mocked(api).mock.calls.some(([url])=>url.includes('/stages/'))).toBe(false)
  fireEvent.click(tab('结果质检'))
  await panel().findByText('未审批即退款')
  expect(child()).toBe('#/tasks/inspections/inspection-task')
  fireEvent.keyDown(tab('结果质检'),{key:'ArrowRight'})
  await panel().findByText('遗漏审批校验')
  expect(panel().getByText('#0')).toBeTruthy()
  expect(panel().getByText('人工确认')).toBeTruthy()
  expect(panel().getByRole('link',{name:'退款'}).getAttribute('href')).toBe('#/library/t?analysis=pinned')
  expect(child()).toBe('#/tasks/diagnosis-task')
  fireEvent.change(panel().getByRole('combobox'),{target:{value:'previous'}})
  expect(child()).toBe('#/tasks/previous')
  fireEvent.click(tab('共性挖掘'))
  expect(panel().getByText('单例')).toBeTruthy()
  expect(panel().getByText('共性问题')).toBeTruthy()
  expect(child()).toBe('#/issues/discovery-task')
  expect(screen.queryByText('遗漏审批校验')).toBeNull()
  expect(location.hash).toBe('#/tasks/full/full-id')
  expect(vi.mocked(api).mock.calls.filter(([url])=>url===path)).toHaveLength(1)
})

it('retains paused issue choices across tabs, pagination and return to the history entry',async()=>{
  report.status=report.steps[2].status='waiting'
  report.stage=2
  report.selected=[]
  report.suggestions=[]
  report.steps[3].status='pending'
  report.steps[3].children=[]
  report.issues.push(...Array.from({length:9},(_,i)=>({...report.issues[1],issue_key:'other'+i,label:'问题'+i})))
  const view=render(<App/>)
  await screen.findByText('重复提交')
  fireEvent.click(panel().getByRole('checkbox',{name:'选择问题 重复提交'}))
  fireEvent.click(panel().getByRole('button',{name:'下一页'}))
  fireEvent.click(panel().getByRole('checkbox',{name:'选择问题 问题8'}))
  fireEvent.click(tab('改进建议'))
  expect(panel().queryByRole('link',{name:'跳转至详情'})).toBeNull()
  expect(panel().queryByRole('button',{name:/生成建议/})).toBeNull()
  fireEvent.click(screen.getByRole('button',{name:'返回共性挖掘确认'}))
  expect(panel().getByText('问题8')).toBeTruthy()
  view.unmount()
  render(<App/>)
  await screen.findByText('问题8')
  expect(panel().getByRole<HTMLInputElement>('checkbox').checked).toBe(true)
  vi.mocked(post).mockResolvedValueOnce({})
  fireEvent.click(screen.getByRole('button',{name:'为 10 个问题生成建议'}))
  await waitFor(()=>expect(post).toHaveBeenCalledWith(path+'/continue',{
    stage:'discovery',adopt:false,issue_keys:report.issues.slice(1).map(issue=>issue.issue_key),
  }))
})

it('explains missing historical evidence and preserves access to retry a failed stage',async()=>{
  report.status=report.steps[2].status='failed'
  report.stage=2
  report.error='归组服务超时'
  report.issues=[]
  report.steps[1].reused=3
  render(<App/>)
  await screen.findByRole('button',{name:'重试当前阶段'})
  fireEvent.click(tab('轨迹诊断'))
  await screen.findByText(/3 条历史诊断/)
  expect(child()).toBe('#/tasks/diagnosis-task')
  fireEvent.click(screen.getByRole('button',{name:'返回共性挖掘'}))
  expect(panel().getByRole('alert').textContent).toContain('归组服务超时')
  expect(panel().getByRole('button',{name:'重试当前阶段'})).toBeTruthy()
})

it('ends a waiting full analysis without selecting issues or resuming the workflow',async()=>{
  report.status=report.steps[2].status='waiting'
  report.stage=2
  report.selected=[]
  report.suggestions=[]
  report.steps[3].status='pending'
  report.steps[3].children=[]
  vi.mocked(post).mockImplementationOnce(async()=>{
    report={...report,status:'cancelled',steps:report.steps.map((value,i)=>i<2?value:
      {...value,status:i===2?'cancelled':'skipped'})}
    return {status:'cancelled'}
  })
  render(<App/>)
  fireEvent.click(await screen.findByRole('button',{name:'终止完整分析'}))
  fireEvent.click(screen.getByRole('button',{name:'确认终止'}))
  await screen.findByRole('link',{name:'重新发起分析'})
  expect(post).toHaveBeenCalledTimes(1)
  expect(post).toHaveBeenCalledWith('/tasks/full-id/cancel')
  expect(screen.queryByRole('button',{name:/终止|继续|重试|恢复/})).toBeNull()
  expect(screen.queryByRole('checkbox')).toBeNull()
  expect(panel().getByText('重复提交')).toBeTruthy()
})
