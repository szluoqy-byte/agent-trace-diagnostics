// @vitest-environment jsdom
import {afterEach, expect, it, vi} from 'vitest'
import {cleanup, fireEvent, render, screen, waitFor} from '@testing-library/react'
import ImprovementCreate from './ImprovementCreate'
import ImprovementDetail from './ImprovementDetail'
import {api, post} from '../../api'
import {WorkspaceContext} from '../../workspace'

vi.mock('../../api', async importOriginal => ({...await importOriginal<typeof import('../../api')>(), api:vi.fn(), post:vi.fn()}))
afterEach(() => {cleanup(); vi.clearAllMocks()})

const scope = {total:18, failed:17, included:16, exclusions:{rejected:1}}
const preview = {...scope,revision:'v', records:[{trace_id:'t',title:'审批失败',reason:'rejected'}], agents:[{key:'a', name:'审批', count:15, human:1, sampled:12},
  {key:'b', name:'退款', count:1, human:0, sampled:1}]}
const suggestion = {priority:'high', problem:'跳过审批', change:'增加校验', verification:'重放请求',
  evidence_ids:['E1'], trace_count:1}
const sample = {id:'E1', trace_id:'trace-1', job_id:'j', title:'没有审批', step:0, quote:'skipped', source:'modified',
  summary:'审批缺失', outcome_deviation:'未收到审批结果'}
const report = {id:'r', name:'专项', config:{}, available_jobs:['j'], status:'partial', model:'test', created_at:'2026-10-01T00:00:00Z',
  snapshot:{...scope, agents:preview.agents.map(group => ({...group, agent:{name:group.name},
    samples:Array.from({length:group.sampled}, (_,i) => ({...sample, id:'E'+(i+1)}))}))},
  results:{a:{status:'partial', discarded:1, suggestions:[suggestion, {...suggestion,problem:'重复提交'}]},
    b:{status:'completed', suggestions:[]}}}

function show(create=false, available=true) {
  vi.mocked(api).mockImplementation(async path=>path==='/model-configurations'
    ? {items:[{id:'a',name:'A',model:'unit',is_default:true}]}:path.endsWith('/preview')?preview:
      {...report,available_jobs:available?['j']:[]})
  const go=vi.fn()
  render(<WorkspaceContext value={{config:null,busy:false,version:0,refresh:vi.fn(),notify:vi.fn(),go,
    action:async work=>work(),openSettings:vi.fn()}}>
    {create?<ImprovementCreate selection={{scope:{trace_ids:['t']},back:'/library'}} onCreated={vi.fn()}/>:
      <ImprovementDetail id="r" params={new URLSearchParams()}/>}
  </WorkspaceContext>)
  return go
}

it('previews eligible, human and sampled counts then submits the selected scope and revision', async () => {
  vi.mocked(post).mockResolvedValue({id:'created'})
  const go=show(true)
  const rows = await screen.findAllByRole('row')
  expect([...rows[1].querySelectorAll('td')].map(cell=>cell.textContent)).toEqual(['审批','15','1','14','12'])
  expect(screen.getByText('归因已驳回 · 1')).toBeTruthy()
  expect(screen.getByText(/预计调用模型 2 次/)).toBeTruthy()
  expect(post).not.toHaveBeenCalled()
  fireEvent.click(screen.getByRole('button',{name:'未纳入 2'}))
  expect(screen.getByText('审批失败')).toBeTruthy()
  fireEvent.click(screen.getByRole('button',{name:'创建并生成建议'}))
  await waitFor(()=>expect(post).toHaveBeenCalledWith('/improvement-tasks',expect.objectContaining({
    trace_ids:['t'], revision:'v', model_connection_id:'a',prompt_language:'zh',
  })))
  expect(go).toHaveBeenCalledWith('/tasks/improvements/created',true)
})

it('counts distinct citations and returns to the selected Agent from pinned evidence', async () => {
  const go = show()
  expect(await screen.findByText(/抽样 12 条 · 建议引用 1 条/)).toBeTruthy()
  expect(screen.getByText(/另有 1 条未通过/)).toBeTruthy()
  fireEvent.click(screen.getAllByText(/查看证据/)[0])
  expect(screen.getAllByText('人工修正').length).toBeGreaterThan(0)
  expect(screen.getAllByText(/事后验收偏差 · 未收到审批结果/).length).toBeGreaterThan(0)
  expect(screen.getAllByRole('link',{name:/没有审批/})[0].getAttribute('href')).toBe('#/tasks/improvements/r/traces/trace-1?agent=a&suggestion=0')
  fireEvent.click(screen.getByRole('button',{name:/退款/}))
  expect(go).toHaveBeenCalledWith('/tasks/improvements/r?agent=b',true)
})

it('retains quoted evidence but does not silently open another job after deletion', async () => {
  show(false,false)
  fireEvent.click((await screen.findAllByText(/查看证据/))[0])
  expect(screen.getAllByText(/原诊断已清理/).length).toBeGreaterThan(0)
  expect(screen.queryByRole('link',{name:/没有审批/})).toBeNull()
  expect(screen.getAllByText(/skipped/).length).toBeGreaterThan(0)
})

it('shows an empty scope without enabling an ungrounded generation', async () => {
  vi.mocked(api).mockImplementation(async path=>path==='/model-configurations'
    ? {items:[{id:'a',name:'A',model:'unit',is_default:true}]}:{...preview,agents:[],total:1,included:0})
  render(<WorkspaceContext value={{config:null,busy:false,version:0,refresh:vi.fn(),notify:vi.fn(),go:vi.fn(),
    action:async work=>work(),openSettings:vi.fn()}}>
    <ImprovementCreate selection={{scope:{source_task_id:'t',source_run_id:'run'},back:'/tasks/t'}} onCreated={vi.fn()}/>
  </WorkspaceContext>)
  await screen.findByText(/暂无可用证据/)
  expect(screen.getByText('归因已驳回')).toBeTruthy()
  expect(screen.getByRole<HTMLButtonElement>('button',{name:'创建并生成建议'}).disabled).toBe(true)
  expect(post).not.toHaveBeenCalled()
})

it('copies the full original scope, goal, model and language into a new draft', async()=>{
  const source={...report,config:{model_connection_id:'b',prompt_language:'en'},
    snapshot:{...report.snapshot,goal:'审批校验',source_task_id:'task',source_run_id:'run',
      records:[{trace_id:'included'},{trace_id:'excluded',reason:'rejected'}]}}
  vi.mocked(api).mockImplementation(async path=>path==='/model-configurations'?
    {items:[{id:'a',name:'A',model:'default',is_default:true},{id:'b',name:'B',model:'other'}]}:
    path.endsWith('/preview')?preview:source)
  vi.mocked(post).mockResolvedValue({id:'copy'})
  const go=vi.fn()
  render(<WorkspaceContext value={{config:null,busy:false,version:0,refresh:vi.fn(),notify:vi.fn(),go,
    action:async work=>work(),openSettings:vi.fn()}}>
    <ImprovementCreate source="r" onCreated={vi.fn()}/>
  </WorkspaceContext>)
  await screen.findByText(/预计调用模型/)
  const [,request]=vi.mocked(api).mock.calls.find(([path])=>path.endsWith('/preview'))!
  const scope={trace_ids:['included','excluded'],source_task_id:'task',source_run_id:'run'}
  expect(JSON.parse(String(request?.body))).toEqual(scope)
  expect(screen.getByRole<HTMLInputElement>('radio',{name:/English/}).checked).toBe(true)
  expect(post).not.toHaveBeenCalled()
  fireEvent.click(screen.getByRole('button',{name:'保存草稿'}))
  await waitFor(()=>expect(go).toHaveBeenCalledWith('/tasks/improvements/copy',true))
  expect(post).toHaveBeenCalledWith('/improvement-tasks',{...scope,name:'专项 · 副本',goal:'审批校验',
    start:false,revision:preview.revision,model_connection_id:'b',prompt_language:'en'})
})

it('requires an explicit new selection for legacy reports and a replacement for an unavailable model',async()=>{
  vi.mocked(api).mockImplementation(async path=>path==='/model-configurations'?
    {items:[{id:'a',name:'A',model:'default',is_default:true}]}:
    {...report,config:{model_connection_id:'deleted'}})
  render(<WorkspaceContext value={{config:null,busy:false,version:0,refresh:vi.fn(),notify:vi.fn(),go:vi.fn(),
    action:async work=>work(),openSettings:vi.fn()}}>
    <ImprovementCreate source="old" onCreated={vi.fn()}/>
  </WorkspaceContext>)
  await screen.findByText(/原选模型不可用/)
  expect(screen.getByText(/历史报告未保存完整轨迹范围/)).toBeTruthy()
  expect(screen.getByRole<HTMLButtonElement>('button',{name:'保存草稿'}).disabled).toBe(true)
  expect(vi.mocked(api).mock.calls.some(([path])=>path.endsWith('/preview'))).toBe(false)
  expect(post).not.toHaveBeenCalled()
})
