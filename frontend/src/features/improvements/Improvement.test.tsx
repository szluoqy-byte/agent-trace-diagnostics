// @vitest-environment jsdom
import {afterEach, expect, it, vi} from 'vitest'
import {cleanup, fireEvent, render, screen, waitFor} from '@testing-library/react'
import ImprovementCreate from './ImprovementCreate'
import DiscoveryCreate from '../discovery/DiscoveryCreate'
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

function show(create=false, available=true, discoveryPreview?:unknown) {
  vi.mocked(api).mockImplementation(async path=>path==='/discovery-tasks/options'?[{key:'a',name:'客服',versions:[{name:''}]}]:path==='/model-configurations'
    ? {items:[{id:'a',name:'A',model:'unit',is_default:true}]}:path.endsWith('/preview')?discoveryPreview??preview:
      {...report,available_jobs:available?['j']:[]})
  const go=vi.fn()
  render(<WorkspaceContext value={{config:null,busy:false,version:0,refresh:vi.fn(),notify:vi.fn(),go,
    action:async work=>work(),openSettings:vi.fn()}}>
    {discoveryPreview?<DiscoveryCreate params={new URLSearchParams()}/>:create?<ImprovementCreate selection={{scope:{trace_ids:['t']},back:'/library'}} onCreated={vi.fn()}/>:
      <ImprovementDetail id="r" params={new URLSearchParams()}/>}
  </WorkspaceContext>)
  return go
}

it('shows pending reviews inside the included discovery scope, separately from exclusions',async()=>{
  const reason='各引擎均指向步骤 #2，但 TrajDebug-S 的引用只匹配到压缩文本。'
  show(true,true,{version:'diagnosis-issues-v1',plan:{affected:2,model_count:2,retained:0,added:2,mode:'update'},activity:{},revision:'v',included:2,total:3,failed:3,exclusions:{missing_evidence:1},
    agents:[{key:'a',name:'客服',count:2,human:1}],records:[
      {trace_id:'pending',job_id:'job-2',title:'调用异常',source:'ai_unsettled',
        review_reasons:[{code:'incomplete_evidence',message:reason,steps:[2]}]},
      {trace_id:'confirmed',title:'已核实异常',source:'confirmed'},
      {trace_id:'missing',title:'无证据',reason:'missing_evidence'},
    ]})
  fireEvent.click(await screen.findByRole('button',{name:'查看复核原因'}))
  expect(screen.getByText('已纳入')).toBeTruthy()
  expect(screen.getByText(reason)).toBeTruthy()
  expect(screen.getByRole('link',{name:'调用异常'}).getAttribute('href')).toContain('analysis=job-2')
  expect(screen.queryByText('已核实异常')).toBeNull()
  fireEvent.click(screen.getByRole('button',{name:'未纳入 1'}))
  expect(screen.getByText('缺少关键步骤原文证据')).toBeTruthy()
  expect(screen.queryByText('调用异常')).toBeNull()
  expect(post).not.toHaveBeenCalled()
})

it('previews eligible, human and sampled counts then submits the selected scope and revision', async () => {
  vi.mocked(post).mockResolvedValue({id:'created'})
  const go=show(true)
  const rows = await screen.findAllByRole('row')
  expect([...rows[1].querySelectorAll('td')].map(cell=>cell.textContent)).toEqual(['审批','未标注','15','1','14','12'])
  expect(screen.getByText('归因已驳回 · 1')).toBeTruthy()
  expect(screen.queryByRole('textbox',{name:'优化目标'})).toBeNull()
  fireEvent.click(screen.getByRole('button',{name:'优化目标（选填）'}))
  fireEvent.change(screen.getByRole('textbox',{name:'优化目标'}),{target:{value:'  操作确认 '}})
  fireEvent.click(screen.getByRole('button',{name:'优化目标（已填写）'}))
  expect(screen.getByText(/预计调用模型 2 次/)).toBeTruthy()
  expect(post).not.toHaveBeenCalled()
  fireEvent.click(screen.getByRole('button',{name:'未纳入 2'}))
  expect(screen.getByText('审批失败')).toBeTruthy()
  fireEvent.click(screen.getByRole('button',{name:'创建并生成建议'}))
  await waitFor(()=>expect(post).toHaveBeenCalledWith('/improvement-tasks',expect.objectContaining({
    trace_ids:['t'], goal:'操作确认',revision:'v', model_connection_id:'a',prompt_language:'zh',
  })))
  expect(go).toHaveBeenCalledWith('/tasks/improvements/created',true)
})

it('counts distinct citations and returns to the selected Agent from pinned evidence', async () => {
  const go = show()
  expect(await screen.findByText(/抽样 12 条 · 建议引用 1 条/)).toBeTruthy()
  expect(screen.getByText(/另有 1 条未通过/)).toBeTruthy()
  expect(screen.getByText('高优先级 2 条')).toBeTruthy()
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
  expect(screen.getByRole<HTMLTextAreaElement>('textbox',{name:'优化目标'}).value).toBe('审批校验')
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

const v5='agent-improvements-v5'
const cases=Array.from({length:6},(_,i)=>({...sample,id:'E'+(i+1),trace_id:'a'+i,title:'审批失败 '+i,agent_name:'审批'}))
const refund={...cases[0],trace_id:'b0',title:'退款失败',agent_name:'退款'}
const groupedReport={...report,
  snapshot:{version:v5,total:7,included:7,records:[...cases,refund],agents:[
    {key:'a',agent:{name:'审批'},count:6,samples:cases},
    {key:'b',agent:{name:'退款'},count:1,samples:[refund]},
  ]},
  results:{
    a:{status:'partial',error:'部分分组失败，请重试。',unassigned_ids:['E5'],failed_ids:['E6'],insufficient_group_ids:['G2'],groups:[
      {id:'G1',priority:'high',label:'未执行审批检查',member_ids:['E1','E2','E3'],representative_ids:['E1','E2']},
      {id:'G2',priority:'medium',label:'未提交审批请求',member_ids:['E4'],representative_ids:['E4']},
    ],suggestions:[{...suggestion,group_id:'G1'}]},
    b:{status:'completed',suggestions:[{...suggestion,problem:'退款缺少金额'}]},
  },
}
function showGrouped(params=''){
  vi.mocked(api).mockResolvedValue(groupedReport)
  render(<WorkspaceContext value={{config:null,busy:false,version:0,refresh:vi.fn(),notify:vi.fn(),go:vi.fn(),
    action:async work=>work(),openSettings:vi.fn()}}>
    <ImprovementDetail id="r" params={new URLSearchParams(params)}/>
  </WorkspaceContext>)
}

it('previews every eligible case without promising one call per Agent or pre-sampling',async()=>{
  vi.mocked(api).mockImplementation(async path=>path==='/model-configurations'
    ? {items:[{id:'a',name:'A',model:'unit',is_default:true}]}:{...preview,version:v5})
  render(<WorkspaceContext value={{config:null,busy:false,version:0,refresh:vi.fn(),notify:vi.fn(),go:vi.fn(),
    action:async work=>work(),openSettings:vi.fn()}}>
    <ImprovementCreate selection={{scope:{trace_ids:['t']},back:'/library'}} onCreated={vi.fn()}/>
  </WorkspaceContext>)
  expect(await screen.findByText(/全部纳入的轨迹都参与分析/)).toBeTruthy()
  expect(screen.queryByText(/批次|业务场景/)).toBeNull()
  expect(screen.queryByText(/抽样|预计调用模型/)).toBeNull()
})

it('separates affected cases from cited examples, failed cases and groups with no verified suggestion',async()=>{
  showGrouped()
  expect(await screen.findByText(/2 个问题 · 代表证据 3 条 · 建议引用 1 条/)).toBeTruthy()
  expect(screen.getByText('代表证据不足以支持具体改动，未生成建议。')).toBeTruthy()
  expect(screen.getByText('部分分组失败，请重试。')).toBeTruthy()
  expect(screen.getByText('查看证据 · 引用 1 条轨迹')).toBeTruthy()
  const prefix='#/tasks/improvements/r?tab=traces&agent=a&problem='
  expect(screen.getByRole('link',{name:/关联 3 条（50%）/}).getAttribute('href')).toBe(prefix+'G1')
  expect(screen.getByRole('link',{name:/关联 1 条（16.7%）/}).getAttribute('href')).toBe(prefix+'G2')
  expect(screen.getByRole('link',{name:'证据不足未归组 1 条'}).getAttribute('href')).toBe(prefix+'unassigned')
  expect(screen.getByRole('link',{name:'分组失败 1 条'}).getAttribute('href')).toBe(prefix+'failed')
  expect(screen.queryByText(/抽样/)).toBeNull()
})

it('links uncited members by local Agent evidence IDs and preserves group selection on return',async()=>{
  showGrouped('tab=traces&agent=a&problem=G1')
  const href=(await screen.findByRole('link',{name:'审批失败 2'})).getAttribute('href')
  expect(href).toContain('/traces/a2?tab=traces')
  expect(href).toContain('agent=a&problem=G1')
  expect(screen.queryByText('退款失败')).toBeNull()
  expect(screen.getByText('代表证据（2）')).toBeTruthy()
  expect(screen.getByText('已引用（1）')).toBeTruthy()
  const filter=screen.getByLabelText('按分析范围筛选')
  fireEvent.change(filter,{target:{value:'sampled'}})
  expect(screen.getAllByRole('link',{name:/审批失败/})).toHaveLength(2)
  fireEvent.change(filter,{target:{value:'cited'}})
  expect(screen.getAllByRole('link',{name:/审批失败/})).toHaveLength(1)
  const problem=screen.getByLabelText('按主要问题筛选')
  fireEvent.change(problem,{target:{value:'a/unassigned'}})
  expect(screen.getByRole('link',{name:'审批失败 4'})).toBeTruthy()
  fireEvent.change(problem,{target:{value:'a/failed'}})
  expect(screen.getByRole('link',{name:'审批失败 5'})).toBeTruthy()
  fireEvent.change(problem,{target:{value:''}})
  expect(screen.getByRole('link',{name:'退款失败'})).toBeTruthy()
  expect(screen.getByText('已引用（2）')).toBeTruthy()
  expect(screen.getByText('代表证据（4）')).toBeTruthy()
})

it('keeps a direct single-case suggestion readable without inventing groups', async()=>{
  showGrouped('agent=b')
  expect(await screen.findByText('退款缺少金额')).toBeTruthy()
  expect(screen.getByText(/代表证据 1 条 · 建议引用 1 条/)).toBeTruthy()
  expect(screen.queryByText(/抽样|未归组|分组失败/)).toBeNull()
})
