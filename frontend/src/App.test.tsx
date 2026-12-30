// @vitest-environment jsdom
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import App from './App'
import {api,post} from './api'
import TraceViewer from './features/traces/TraceViewer'

const fixtures = vi.hoisted(() => {
  const ids=['first','second','third',...Array.from({length:9},(_,i)=>`trace${i+4}`)]
  const traces=ids.map((id,i)=>({id,title:`轨迹 ${id}`,created_at:'2026-11-18T06:00:00Z',dataset:'test',task_id:id,outcome:'failed',kind:'imported',source:'test',steps:i+1,position:i,job_id:null,diagnosis:i<2?'completed':'pending',attempts:0,critical_step:i===0?0:null,summary:i===0?'缺少操作授权':i===1?'未核准的旧结论':null,category:i===0?'fixture-taxonomy':null,review_status:i===1?'rejected':null,input_format:'messages'}))
  const data=Object.fromEntries(traces.map((t,i)=>[t.id,{id:t.id,data:{title:t.title,task_description:'task',messages:Array.from({length:i+1},(_,step)=>({step,role:'assistant',name:'',source_step:String(step),content:`${t.id} 的原始消息 ${step}`})),annotation:{},source:'test',kind:t.kind,outcome:'failed'}}]))
  const counts={total:12,pending:10,completed:2,business_failed:12}
  const run={id:'r1',number:1,task_id:'one',created_at:'2026-11-18T06:00:00Z',config:{model:'fixture',concurrency:2},counts,status:'pending',read_only:false,categories:[]}
  const task={id:'one',name:'任务 one',agent:'Agent',version:'v1',goal:'排查',created_at:run.created_at,runs:[run],latest_run_id:'r1',input_count:12,formats:['messages'],counts,status:'pending',categories:[]}
  return {traces,data,task}
})
vi.mock('./api', async importOriginal=>({...await importOriginal<typeof import('./api')>(),post:vi.fn(),api:vi.fn(async(path:string)=>{
  const url=new URL(path,'http://localhost'),parts=url.pathname.split('/').filter(Boolean)
  if(path==='/config')return {ready:true,model:'fixture',base_url:'http://localhost/v1',has_key:false,concurrency:2,max_retries:0,engine:'test',
    trajectory_formats:[{id:'deepagent',label:'DeepAgent',extensions:['.json','.jsonl']},
      {id:'ams_noc_cowork',label:'AMS_NOCCowork',extensions:['.json','.jsonl'],
        template:{file:'ams-noc-cowork-template.json',label:'AMS_NOCCowork JSON'}},
      {id:'ams_troubleshooting',label:'AMS_TroubleshootingAgent',extensions:['.json','.jsonl'],
        template:{file:'ams-troubleshooting-template.json',label:'AMS_TroubleshootingAgent JSON'}},
      {id:'extension',label:'Adapter Test',extensions:['.json','.test'],
        template:{file:'custom-example.test',label:'自定义样例'}}]}
  if(path==='/model-configurations')return {items:[{id:'configured',name:'Fixture',model:'fixture',is_default:true}]}
  if(path==='/tasks')return [fixtures.task]
  if(path==='/tasks?kind=all')return [
    {...fixtures.task,agent_names:'审核助手',agent_count:1,status:'completed',counts:{total:12,completed:12,review_pending:3}},
    {...fixtures.task,id:'two',name:'改进报告',kind:'improvement',status:'completed',agent_count:2,included:10,suggestions:3},
    {...fixtures.task,id:'old',name:'历史报告',kind:'failure_patterns',status:'completed',counts:{repeated:1}},
  ]
  if(path==='/tasks/one')return fixtures.task
  if(path==='/tasks/success'){
    const counts={total:1,completed:1,business_succeeded:1}
    const run={...fixtures.task.runs[0],task_id:'success',status:'completed',counts}
    return {...fixtures.task,id:'success',name:'质量评估任务',input_count:1,status:'completed',counts,runs:[run]}
  }
  if(url.pathname==='/trace-library/first/history')return {
    tasks:[{id:'one',name:'问题定位'},{id:'two',name:'优化权限',kind:'improvement'}],
    diagnoses:[{task_name:'问题定位',job_id:'record',created_at:'2026-11-18T06:00:00Z',status:'completed'}],
  }
  if (url.pathname === '/trace-library') {
    const status = url.searchParams.get('diagnosis')
    const rows = fixtures.traces.filter(row => !status || row.diagnosis === status).map(row =>
      row.id==='first'?{...row,task_count:2}:row.id === 'second' ? {...row, outcome:'succeeded'} : row.id === 'trace4' ? {...row, outcome:'unknown'} : row)
    return {items:rows.slice(0,10), total:rows.length, page:1, pages:Math.max(1, Math.ceil(rows.length / 10)), page_size:10}
  }
  if(parts[4]==='traces'&&parts[5]){const id=parts[5],index=fixtures.traces.findIndex(t=>t.id===id);return {trace:fixtures.data[id],job:null,read_only:false,attempts:[],navigation:{index,total:12,previous_id:fixtures.traces[index-1]?.id??null,next_id:fixtures.traces[index+1]?.id??null}}}
  if(parts[4]==='traces'){
    const inputs=parts[1]==='success'?[{...fixtures.traces[0],outcome:'succeeded',analysis_kind:'process_quality',review_status:'not_applicable'}]:
      fixtures.traces.map(t=>t.id==='trace5'?{...t,diagnosis:'completed',critical_step:null}:t)
    const rows=inputs.filter(t=>!url.searchParams.get('search')||t.title.includes(url.searchParams.get('search')!)),page=Number(url.searchParams.get('page')||1),size=Number(url.searchParams.get('page_size')||10)
    if(url.searchParams.get('selection')==='true')return {items:rows.map(row=>row.id)}
    return {items:rows.slice((page-1)*size,page*size),total:rows.length,page,pages:Math.max(1,Math.ceil(rows.length/size)),page_size:size,counts:fixtures.task.counts,categories:[],read_only:false,status:'pending'}
  }
  throw new Error('Unexpected API: '+path)
})}))
beforeEach(()=>{Element.prototype.scrollIntoView=vi.fn();window.scrollTo=vi.fn()})
afterEach(()=>{cleanup();window.history.replaceState(null,'','#/tasks')})

function selectionToolbar(){
  const bar=screen.getByRole('group',{name:'已选操作'})
  expect(bar.compareDocumentPosition(screen.getByRole('table')) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
  return within(bar)
}

it('filters active task types while keeping historical reports accessible and the table mounted', async () => {
  window.history.replaceState(null,'','#/tasks')
  render(<App/>)
  const legacy=await screen.findByRole('link',{name:'历史报告'})
  expect(screen.queryByRole('columnheader',{name:'进度与结果'})).toBeNull()
  expect(screen.getByRole('columnheader',{name:'任务类型'})).toBeTruthy()
  expect(screen.queryByRole('link',{name:'共性挖掘'})).toBeNull()
  fireEvent.click(screen.getByRole('button',{name:'新建任务'}))
  expect(screen.getByRole('link',{name:'共性挖掘'}).getAttribute('href')).toBe('#/issues/new')
  const create=within(screen.getByRole('group',{name:'新建任务'}))
  expect(create.getByRole('link',{name:'结果质检'}).getAttribute('href')).toBe('#/tasks/inspections/new')
  expect(create.getByRole('link',{name:'轨迹诊断'}).getAttribute('href')).toBe('#/tasks/new')
  expect(create.getByRole('link',{name:'改进建议'}).getAttribute('href')).toBe('#/tasks/improvements/new')
  fireEvent.click(screen.getByRole('button',{name:'改进报告 的更多操作'}))
  expect(screen.getByRole('link',{name:'复制 改进报告'}).getAttribute('href')).toBe('#/tasks/improvements/new?source=two')
  fireEvent.click(screen.getByRole('button',{name:'任务 one 的更多操作'}))
  expect(screen.getByRole('link',{name:'复制 任务 one'}).getAttribute('href')).toBe('#/tasks/new?source=one')
  expect(legacy.getAttribute('href')).toBe('#/tasks/patterns/old')
  expect(screen.getByRole('link',{name:'3 条建议复核'}).getAttribute('href')).toBe('#/tasks/one?review=pending')
  const attention=screen.getByRole('button',{name:'需处理'})
  expect(attention.textContent).toBe('需处理1')
  fireEvent.click(attention)
  expect(screen.getAllByRole('row')).toHaveLength(2)
  expect(screen.getByText('审核助手 · v1')).toBeTruthy()
  expect(screen.getByRole('cell',{name:'轨迹诊断'})).toBeTruthy()
  fireEvent.click(screen.getByRole('button',{name:'全部任务'}))
  const types=screen.getByRole('combobox',{name:'任务类型'})
  expect(within(types).getAllByRole('option').map(option=>option.textContent)).toEqual(['全部任务类型','完整分析','结果质检','轨迹诊断','共性挖掘','改进建议'])
  const header=screen.getByRole('columnheader',{name:'任务名称'})
  const footer=screen.getByRole('navigation',{name:'任务分页'})
  expect(screen.queryByRole('button',{name:'清除筛选'})).toBeNull()

  fireEvent.change(types,{target:{value:'diagnosis'}})
  expect(screen.getAllByRole('row')).toHaveLength(2)
  fireEvent.click(screen.getByRole('checkbox',{name:'选择任务 任务 one'}))
  expect(selectionToolbar().getByRole('button',{name:'批量删除任务'})).toBeTruthy()
  fireEvent.change(types,{target:{value:'improvement'}})
  expect(screen.getAllByRole('row')).toHaveLength(2)
  expect(screen.getByRole('link',{name:'改进报告'}).getAttribute('href')).toBe('#/tasks/improvements/two')
  expect(screen.queryByRole('group',{name:'已选操作'})).toBeNull()
  fireEvent.click(screen.getByRole('button',{name:'草稿'}))
  expect(screen.getByText('没有符合筛选条件的任务')).toBeTruthy()
  expect(screen.getByRole('columnheader',{name:'任务名称'})).toBe(header)
  expect(screen.getByRole('navigation',{name:'任务分页'})).toBe(footer)
  fireEvent.click(screen.getByRole('button',{name:'清除筛选'}))
  expect(screen.getAllByRole('row')).toHaveLength(4)
  expect(screen.getByRole('link',{name:'历史报告'})).toBeTruthy()
})

it('uses the same task names for creation, filters, search and results',async()=>{
  window.history.replaceState(null,'','#/tasks')
  const original=vi.mocked(api).getMockImplementation()!
  const kinds=['full','inspection','diagnosis','discovery','improvement']
  const labels=['完整分析','结果质检','轨迹诊断','共性挖掘','改进建议']
  const tasks=kinds.map((kind,i)=>({...fixtures.task,id:kind,kind,name:'订单 '+i,status:'completed'}))
  await vi.mocked(api).withImplementation(async(path,options)=>path==='/tasks?kind=all'?tasks:original(path,options),async()=>{
    render(<App/>)
    await screen.findByRole('link',{name:'订单 0'})
    const filters=within(screen.getByRole('combobox',{name:'任务类型'})).getAllByRole<HTMLOptionElement>('option').slice(1)
    expect(filters.map(option=>option.value)).toEqual(kinds)
    expect(filters.map(option=>option.textContent)).toEqual(labels)
    fireEvent.click(screen.getByRole('button',{name:'新建任务'}))
    const menu=within(screen.getByRole('group',{name:'新建任务'}))
    expect(menu.getAllByRole('link').map(link=>link.textContent)).toEqual(labels)
    fireEvent.click(screen.getByRole('button',{name:'新建任务'}))
    const search=screen.getByRole('searchbox',{name:'搜索任务'})
    for(const [index,label] of labels.entries()){
      fireEvent.change(search,{target:{value:label}})
      expect(screen.getAllByRole('row')).toHaveLength(2)
      const row=within(screen.getAllByRole('row')[1])
      expect(row.getByRole('link',{name:'订单 '+index})).toBeTruthy()
      expect(row.getByRole('cell',{name:label})).toBeTruthy()
    }
    fireEvent.change(search,{target:{value:''}})
  })
})

it('shows live progress with the right unit and hides it once a task completes',async()=>{
  window.history.replaceState(null,'','#/tasks')
  const original=vi.mocked(api).getMockImplementation()!
  const tasks=[
    {...fixtures.task,status:'running'},
    {...fixtures.task,id:'inspection',name:'质检中',kind:'inspection',status:'running',counts:{completed:2,failed:1,included:8}},
    {...fixtures.task,id:'grouping',name:'跨版本发现',kind:'discovery',status:'running',agent_count:3,processed:1},
    {...fixtures.task,id:'done',name:'已结束诊断',status:'completed',counts:{completed:12,review_pending:2}},
  ]
  await vi.mocked(api).withImplementation(async(path,options)=>path==='/tasks?kind=all'?tasks:original(path,options),async()=>{
    render(<App/>)
    const bars=await screen.findAllByRole('progressbar')
    expect(bars.map(bar=>[bar.getAttribute('value'),bar.getAttribute('max')])).toEqual([['2','12'],['3','8'],['1','3']])
    expect(screen.getByText('1 / 3 组')).toBeTruthy()
    expect(bars[1].getAttribute('aria-valuetext')).toBe('已处理 3 / 8 条')
    expect(screen.getByRole('link',{name:'2 条建议复核'}).getAttribute('href')).toBe('#/tasks/done?review=pending')
  })
})

it('links to inspection results and flags only unresolved issues for attention',async()=>{
  window.history.replaceState(null,'','#/tasks')
  const original=vi.mocked(api).getMockImplementation()!
  const base={...fixtures.task,status:'completed',kind:'inspection'}
  const counts={assessed:3,suggested_failed:2,suggested_succeeded:1,suggested_unknown:0,
    failed:0,review_pending:3,ready_to_adopt:3}
  const tasks=[
    {...base,id:'results',name:'交付检查',counts},
    {...base,id:'missing',name:'回执检查',counts:{...counts,suggested_failed:1,suggested_unknown:1,ready_to_adopt:2}},
    {...base,id:'held',name:'暂缓检查',counts:{...counts,suggested_failed:1,suggested_unknown:1,ready_to_adopt:2,review_pending:2,deferred:1}},
    {...base,id:'conflict',name:'标签检查',counts:{...counts,suggested_failed:1,conflicts:1,ready_to_adopt:2}},
  ]
  await vi.mocked(api).withImplementation(async(path,options)=>path==='/tasks?kind=all'?tasks:original(path,options),async()=>{
    render(<App/>)
    const results=within(await screen.findByRole('row',{name:/交付检查/}))
    expect(results.queryByRole('link',{name:'2 条建议失败'})).toBeNull()
    fireEvent.click(results.getByRole('button',{name:'交付检查 的更多操作'}))
    expect(results.getByRole('link',{name:'2 条建议失败'}).getAttribute('href')).toBe('#/tasks/inspections/results?filter=suggested_failed')
    expect(results.getByRole('link',{name:'1 条建议成功'}).getAttribute('href')).toBe('#/tasks/inspections/results?filter=suggested_succeeded')
    expect(results.queryByText(/待补证/)).toBeNull()
    expect(screen.queryByText(/待复核|可采纳/)).toBeNull()
    fireEvent.click(screen.getByRole('button',{name:'需处理'}))
    expect(screen.getAllByRole('row')).toHaveLength(3)
    expect(screen.getAllByRole('link',{name:'1 条待核对'}).map(link=>link.getAttribute('href'))).toEqual([
      '#/tasks/inspections/missing?record=unresolved','#/tasks/inspections/conflict?record=unresolved',
    ])
    fireEvent.click(screen.getByRole('button',{name:'回执检查 的更多操作'}))
    expect(screen.getByRole('link',{name:'1 条待补证'}).getAttribute('href')).toBe('#/tasks/inspections/missing?filter=suggested_unknown')
    fireEvent.click(screen.getByRole('button',{name:'标签检查 的更多操作'}))
    expect(screen.getByRole('link',{name:'1 条结果冲突'}).getAttribute('href')).toBe('#/tasks/inspections/conflict?filter=conflicts')
    fireEvent.click(screen.getByRole('button',{name:'清除筛选'}))
  })
})

it('keeps row actions behind the menu and restores focus after dismissal or cancellation',async()=>{
  window.history.replaceState(null,'','#/library')
  render(<App/>)
  const trigger=await screen.findByRole('button',{name:'轨迹 second 的更多操作'})
  expect(screen.queryByRole('link',{name:'在 Playground 调试'})).toBeNull()
  fireEvent.keyDown(trigger,{key:'ArrowDown'})
  const play=screen.getByRole('link',{name:'在 Playground 调试'})
  expect(document.activeElement).toBe(play)
  fireEvent.keyDown(play,{key:'ArrowDown'})
  const remove=screen.getByRole('button',{name:'删除轨迹 轨迹 second'})
  expect(document.activeElement).toBe(remove)
  fireEvent.keyDown(remove,{key:'Escape'})
  expect(document.activeElement).toBe(trigger)
  fireEvent.click(trigger)
  fireEvent.click(remove)
  const dialog=within(await screen.findByRole('dialog',{name:'删除轨迹'}))
  const cancel=dialog.getByRole('button',{name:'取消'})
  fireEvent.keyDown(cancel,{key:'ArrowDown'})
  expect(trigger.getAttribute('aria-expanded')).toBe('false')
  fireEvent.click(cancel)
  expect(document.activeElement).toBe(trigger)
})

it('shows only relevant batch actions for unknown outcomes and supports clearing the selection',async()=>{
  window.history.replaceState(null,'','#/library')
  render(<App/>)
  const unknown=await screen.findByRole('checkbox',{name:'选择 轨迹 trace4'})
  expect(screen.queryByRole('group',{name:'已选操作'})).toBeNull()
  fireEvent.click(unknown)
  const selected=selectionToolbar()
  expect(selected.queryByRole('button',{name:'结果质检'})).toBeNull()
  expect(selected.queryByRole('button',{name:'批量补充业务结果'})).toBeNull()
  fireEvent.click(selected.getByRole('button',{name:'新建任务'}))
  const menu=within(selected.getByRole('group',{name:'新建任务'}))
  expect(menu.getAllByRole('button')).toHaveLength(2)
  expect(menu.getByRole<HTMLButtonElement>('button',{name:'结果质检'}).disabled).toBe(false)
  expect(menu.queryByRole('button',{name:'共性挖掘'})).toBeNull()
  const diagnosis=menu.getByRole<HTMLButtonElement>('button',{name:'轨迹诊断'})
  expect(diagnosis.disabled).toBe(true)
  expect(diagnosis.textContent).toContain('请先在「更多」中补充业务结果')
  expect(selected.queryByRole('button',{name:'批量删除轨迹'})).toBeNull()
  fireEvent.click(selected.getByRole('button',{name:'更多批量操作'}))
  expect(selected.getByRole('button',{name:'批量补充业务结果'})).toBeTruthy()
  expect(selected.getByRole('button',{name:'批量设置版本'})).toBeTruthy()
  expect(selected.getByRole('button',{name:'批量删除轨迹'})).toBeTruthy()
  fireEvent.click(selected.getByRole('button',{name:'取消选择'}))
  expect(screen.queryByRole('group',{name:'已选操作'})).toBeNull()
})

it.each([
  ['结果质检','/inspection-tasks/preview'],
])('passes the selected traces and return link to %s without starting a task',async(label,previewPath)=>{
  window.history.replaceState(null,'','#/library?diagnosis=completed')
  const original=vi.mocked(api).getMockImplementation()!
  const preview=vi.fn().mockResolvedValue({revision:'test',items:[],agents:[],records:[],total:2,included:0,exclusions:{}})
  await vi.mocked(api).withImplementation(async(path,options)=>path===previewPath?preview(options):original(path,options),async()=>{
    render(<App/>)
    fireEvent.click(await screen.findByRole('checkbox',{name:'全选本页'}))
    fireEvent.click(selectionToolbar().getByRole('button',{name:'新建任务'}))
    fireEvent.click(screen.getByRole('button',{name:label}))
    await waitFor(()=>expect(preview).toHaveBeenCalledWith(expect.objectContaining({
      method:'POST',body:JSON.stringify({trace_ids:['first','second']}),
    })))
    expect(screen.getByRole('link',{name:'返回调整选择'}).getAttribute('href')).toBe('#/library?diagnosis=completed')
  })
})

it('keeps version management available when cross-page selection exceeds the analysis limit',async()=>{
  window.history.replaceState(null,'','#/library')
  const original=vi.mocked(api).getMockImplementation()!
  const items=Array.from({length:501},(_,index)=>({...fixtures.traces[0],id:'row'+index}))
  await vi.mocked(api).withImplementation(async(path,options)=>path.startsWith('/trace-library?selection=true')
    ?{items}:original(path,options),async()=>{
    render(<App/>)
    fireEvent.click(await screen.findByRole('checkbox',{name:'选择 轨迹 first'}))
    fireEvent.click(screen.getByRole('checkbox',{name:'跨页全选'}))
    await screen.findByText('每次最多分析 500 条轨迹')
    const selected=selectionToolbar()
    expect(selected.getByRole<HTMLButtonElement>('button',{name:'新建任务'}).disabled).toBe(true)
    fireEvent.click(selected.getByRole('button',{name:'更多批量操作'}))
    expect(selected.getByRole<HTMLButtonElement>('button',{name:'批量设置版本'}).disabled).toBe(false)
  })
})

it('keeps single and batch version editing available without a separate library manager',async()=>{
  window.history.replaceState(null,'','#/library')
  render(<App/>)
  const edit=await screen.findByRole('button',{name:'修改 轨迹 first 的 Agent 版本'})
  expect(screen.queryByRole('button',{name:'版本管理'})).toBeNull()
  fireEvent.click(edit)
  const dialog=()=>within(screen.getByRole('dialog',{name:'设置 Agent 版本'}))
  expect(dialog().getByRole('button',{name:'确认修改 1 条'})).toBeTruthy()
  fireEvent.click(dialog().getByRole('button',{name:'取消'}))
  fireEvent.click(screen.getByRole('checkbox',{name:'选择 轨迹 first'}))
  fireEvent.click(screen.getByRole('checkbox',{name:'选择 轨迹 second'}))
  fireEvent.click(selectionToolbar().getByRole('button',{name:'更多批量操作'}))
  fireEvent.click(screen.getByRole('button',{name:'批量设置版本'}))
  expect(dialog().getByRole('button',{name:'确认修改 2 条'})).toBeTruthy()
})

it('opens the library by default and launches analysis for selected pending traces', async () => {
  window.history.replaceState(null, '', '/')
  render(<App/>)
  await screen.findByRole('heading', {name:'轨迹库'})
  expect(screen.getByRole('link', {name:'轨迹库'}).getAttribute('aria-current')).toBe('page')
  expect(within(await screen.findByRole('row',{name:/轨迹 first/})).getByText('业务失败')).toBeTruthy()
  expect(within(screen.getByRole('row',{name:/轨迹 second/})).getByText('业务成功')).toBeTruthy()
  expect(screen.queryByRole('button',{name:'编辑业务结果'})).toBeNull()
  const unknownRow = within(screen.getByRole('row',{name:/轨迹 trace4.*结果未知/}))
  expect(unknownRow.getByRole('button',{name:'补充业务结果'})).toBeTruthy()
  const period = screen.getByRole('combobox',{name:'入库时间'}) as HTMLSelectElement
  expect(period.value).toBe('last7')
  expect(vi.mocked(api).mock.calls.some(([path])=>path.startsWith('/trace-library?created_from=') && path.includes('created_before='))).toBe(true)
  fireEvent.change(period,{target:{value:'week'}})
  await screen.findByRole('button',{name:'清除筛选'})
  expect(location.hash).toBe('#/library?period=week')
  fireEvent.click(screen.getByRole('button',{name:'清除筛选'}))
  await waitFor(()=>expect(period.value).toBe('last7'))
  fireEvent.change(screen.getByRole('combobox',{name:'分析状态'}),{target:{value:'pending'}})
  await waitFor(() => expect(screen.queryByRole('link', {name:'轨迹 first'})).toBeNull())
  fireEvent.click(await screen.findByRole('checkbox', {name:'选择 轨迹 third'}))
  fireEvent.click(selectionToolbar().getByRole('button',{name:'新建任务'}))
  fireEvent.click(screen.getByRole('button',{name:'轨迹诊断'}))
  await screen.findByRole('heading', {name:'新建轨迹诊断任务'})
  await waitFor(() => expect((screen.getByRole('button', {name:'创建并开始分析'}) as HTMLButtonElement).disabled).toBe(false))
  vi.mocked(post).mockResolvedValueOnce({task_id:'one',run_id:'r1'})
  fireEvent.click(screen.getByRole('button', {name:'创建并开始分析'}))
  await waitFor(() => expect(location.hash).toBe('#/tasks/one?run=r1'))
  expect(post).toHaveBeenLastCalledWith('/tasks', expect.objectContaining({
    name:'轨迹 third',trace_ids:['third'], start:true, model_connection_id:'configured', reject_active:true,
  }))
  expect(vi.mocked(post).mock.calls.at(-1)?.[1]).not.toHaveProperty('inspection_task_id')
})

it('binds a mixed diagnosis to the source inspection and keeps stale adoptions on the form',async()=>{
  const inspectionBack='/tasks/inspections/check?filter=adopted'
  const librarySelection=[
    {id:'a',title:'Reservation',input_format:'deepagent',outcome:'failed'},
    {id:'b',title:'Notice',input_format:'deepagent',outcome:'succeeded'},
  ]
  window.history.replaceState({librarySelection,inspectionBack,inspectionId:'check'},'','#/tasks/new?from=library')
  render(<App/>)
  const info=await screen.findByText(/已带入质检采纳的业务结果/)
  expect(info.textContent).toContain('失败偏差分析')
  expect(info.textContent).toContain('过程质量评估')
  expect(screen.getByRole('link',{name:'返回结果质检'}).getAttribute('href')).toBe('#'+inspectionBack)
  const submit=screen.getByRole<HTMLButtonElement>('button',{name:'创建并开始分析'})
  await waitFor(()=>expect(submit.disabled).toBe(false))
  vi.mocked(post).mockRejectedValueOnce(new Error('质检采纳记录与当前业务结果不一致'))
  fireEvent.click(submit)
  expect((await screen.findByRole('alert')).textContent).toContain('质检采纳记录与当前业务结果不一致')
  expect(post).toHaveBeenLastCalledWith('/tasks',expect.objectContaining({
    inspection_task_id:'check',trace_ids:['a','b'],reject_active:true,start:true,
  }))
  expect(location.hash).toBe('#/tasks/new?from=library')
})

it('opens associated tasks from the library and keeps the active filter on a historical record',async()=>{
  window.history.replaceState(null,'','#/library?diagnosis=completed')
  render(<App/>)
  fireEvent.click(await screen.findByRole('button',{name:'查看 轨迹 first 的 2 个关联任务'}))
  const links=within(screen.getByRole('dialog',{name:'关联任务与分析记录'}))
  expect((await links.findByRole('link',{name:'问题定位'})).getAttribute('href')).toBe('#/tasks/one')
  expect(links.getByRole('link',{name:'优化权限'}).getAttribute('href')).toBe('#/tasks/improvements/two')
  expect(links.getByRole('link',{name:'查看本次分析'}).getAttribute('href')).toBe('#/library/first?diagnosis=completed&analysis=record')
})

it('omits the failure level when every selected trace succeeded and allows a custom name',async()=>{
  window.history.replaceState(null,'','#/library')
  render(<App/>)
  fireEvent.click(await screen.findByRole('checkbox',{name:'选择 轨迹 second'}))
  fireEvent.click(selectionToolbar().getByRole('button',{name:'新建任务'}))
  fireEvent.click(screen.getByRole('button',{name:'轨迹诊断'}))
  await screen.findByText('过程质量评估')
  expect(screen.queryByRole('group',{name:'诊断等级'})).toBeNull()
  const name=screen.getByRole<HTMLInputElement>('textbox',{name:'任务名称'})
  expect(name.value).toBe('轨迹 second')
  fireEvent.change(name,{target:{value:'  退款回归  '}})
  fireEvent.click(screen.getByRole('radio',{name:'English'}))
  const draft=screen.getByRole<HTMLButtonElement>('button',{name:'保存草稿'})
  await waitFor(()=>expect(draft.disabled).toBe(false))
  fireEvent.click(draft)
  expect(post).toHaveBeenCalledWith('/tasks',expect.objectContaining({
    name:'退款回归',trace_ids:['second'],start:false,prompt_language:'en'
  }))
})

it('uses registered formats in both uploaders and filters by id without offering legacy uploads', async () => {
  window.history.replaceState(null,'','#/library')
  const library=render(<App/>)
  expect(screen.queryByRole('combobox',{name:'输入格式'})).toBeNull()
  fireEvent.click(screen.getByRole('button',{name:'更多筛选'}))
  const option=await screen.findByRole('option',{name:'Adapter Test'})
  expect(option.getAttribute('value')).toBe('extension')
  expect(screen.getByRole('option',{name:'标准轨迹 JSON'})).toBeTruthy()
  expect(screen.queryByText(/支持导入/)).toBeNull()
  expect(screen.queryByLabelText('选择要导入的轨迹文件')).toBeNull()
  expect(screen.getByRole('option',{name:'AMS_NOCCowork'}).getAttribute('value')).toBe('ams_noc_cowork')
  expect(screen.getByRole('option',{name:'AMS_TroubleshootingAgent'}).getAttribute('value')).toBe('ams_troubleshooting')
  fireEvent.click(screen.getByRole('button',{name:'导入轨迹'}))
  const dialog=within(screen.getByRole('dialog',{name:'导入轨迹'}))
  expect(dialog.getByText('将轨迹文件拖到此处')).toBeTruthy()
  expect(dialog.getByText(/每次最多 50 条轨迹/)).toBeTruthy()
  expect(dialog.getByRole('link',{name:'AMS_NOCCowork JSON'}).getAttribute('href')).toBe('/templates/ams-noc-cowork-template.json')
  expect(dialog.getByRole('link',{name:'自定义样例'}).getAttribute('href')).toBe('/templates/custom-example.test')
  expect(dialog.queryByRole('link',{name:'DeepAgent JSON'})).toBeNull()
  expect(dialog.queryByRole('link',{name:'GDEClaw ZIP'})).toBeNull()
  const accept=dialog.getByLabelText('选择要导入的轨迹文件').getAttribute('accept')!
  expect(accept.split(',').filter(ext=>ext==='.json')).toHaveLength(1)
  expect(accept.split(',')).toContain('.test')
  fireEvent.click(dialog.getByRole('button',{name:'关闭'}))
  expect(screen.queryByRole('dialog')).toBeNull()
  fireEvent.change(screen.getByRole('combobox',{name:'输入格式'}),{target:{value:'extension'}})
  await waitFor(()=>expect(vi.mocked(api).mock.calls.some(([path])=>path.startsWith('/trace-library?input_format=extension&'))).toBe(true))
  library.unmount()
  window.history.replaceState(null,'','#/tasks/new')
  render(<App/>)
  expect(await screen.findByText(/支持.*Adapter Test.*可混合上传/)).toBeTruthy()
  expect(screen.getByText(/每个任务最多 500 条轨迹/)).toBeTruthy()
  expect(screen.getByLabelText('选择轨迹文件').getAttribute('accept')).toBe(accept)
  expect(screen.getByRole('link',{name:'AMS_NOCCowork JSON'}).getAttribute('href')).toBe('/templates/ams-noc-cowork-template.json')
  expect(screen.getByRole('link',{name:'AMS_TroubleshootingAgent JSON'}).getAttribute('href')).toBe('/templates/ams-troubleshooting-template.json')
  expect(screen.getByRole('link',{name:'自定义样例'}).getAttribute('href')).toBe('/templates/custom-example.test')
  expect(screen.queryByRole('link',{name:'DeepAgent JSON'})).toBeNull()
  expect(screen.queryByRole('link',{name:'GDEClaw ZIP'})).toBeNull()
})

it('keeps failed library imports open for retry and refreshes once after a multi-file drop', async () => {
  window.history.replaceState(null,'','#/library')
  render(<App/>)
  await screen.findByRole('link',{name:'轨迹 first'})
  const calls = vi.mocked(api)
  calls.mockClear()
  fireEvent.click(screen.getByRole('button',{name:'导入轨迹'}))
  const dialog = within(screen.getByRole('dialog',{name:'导入轨迹'}))
  const area = dialog.getByRole<HTMLButtonElement>('button',{name:'选择文件'})
  const input = dialog.getByLabelText('选择要导入的轨迹文件')
  const choose = vi.spyOn(input, 'click')
  fireEvent.click(area)
  expect(choose).toHaveBeenCalledTimes(1)
  expect(calls).not.toHaveBeenCalled()
  calls.mockRejectedValueOnce(new Error('文件中没有轨迹'))
  fireEvent.change(input, {target:{files:[new File(['[]'],'empty.json')]}})
  expect((await dialog.findByRole('alert')).textContent).toBe('文件中没有轨迹')

  const dataTransfer = {types:['Files'], files:[new File(['{}'],'a.json'),new File(['{}'],'b.jsonl')]}
  let finish!: () => void
  const imported=[{...fixtures.traces[0],agent:'alpha',agent_version:'v1'},{...fixtures.traces[1],agent:'beta',agent_version:'v2'}]
  calls.mockReturnValueOnce(new Promise(resolve=>{finish=()=>resolve({id:'preview',duplicates:0,files:[],
    rows:imported.map(r=>({...r,agent_name:r.agent,agent_version:''}))})}))
  fireEvent.dragOver(area, {dataTransfer})
  expect(dialog.getByText('松开以添加文件')).toBeTruthy()
  fireEvent.drop(area, {dataTransfer})
  expect(dialog.queryByRole('alert')).toBeNull()
  expect(area.disabled).toBe(true)
  fireEvent.drop(area, {dataTransfer})
  const uploads=calls.mock.calls.filter(([path])=>path==='/import/preview')
  expect(uploads).toHaveLength(2)
  const request=uploads[1][1]
  expect(request?.method).toBe('POST')
  expect((request?.body as FormData).getAll('files').map(file=>(file as File).name)).toEqual(['a.json','b.jsonl'])
  await act(async()=>finish())
  expect(dialog.getByText(/已识别 2 个 Agent/)).toBeTruthy()
  fireEvent.change(dialog.getByLabelText('Agent 版本'),{target:{value:'v1'}})
  fireEvent.click(dialog.getByText('分别设置'))
  fireEvent.click(dialog.getByText(/仅选 beta/))
  fireEvent.change(dialog.getByLabelText('Agent 版本'),{target:{value:'v2'}})
  vi.mocked(post).mockResolvedValueOnce({items:imported,added:2})
  fireEvent.click(dialog.getByText('确认导入 2 条'))
  await waitFor(()=>expect(screen.queryByRole('dialog')).toBeNull())
  expect(vi.mocked(post)).toHaveBeenCalledWith('/import/confirm',{preview_id:'preview',agent_versions:{first:'v1',second:'v2'}})
  await waitFor(()=>expect(screen.getByText('已选 2 条')).toBeTruthy())
  expect(screen.getByText('已导入 2 条轨迹')).toBeTruthy()
  expect(screen.getByRole('link',{name:'一键分析'}).getAttribute('href')).toBe('#/tasks/full/new')
  expect(calls.mock.calls.filter(([path])=>path.startsWith('/trace-library?'))).toHaveLength(1)
})

it('uses the same custom import dates for the list and cross-page selection', async () => {
  window.history.replaceState(null,'','#/library')
  render(<App/>)
  await screen.findByRole('link',{name:'轨迹 first'})
  fireEvent.change(screen.getByRole('combobox',{name:'入库时间'}),{target:{value:'custom'}})
  const dialog = within(screen.getByRole('dialog',{name:'自定义入库时间'}))
  fireEvent.change(dialog.getByLabelText('开始日期'),{target:{value:'2026-11-01'}})
  fireEvent.change(dialog.getByLabelText('结束日期'),{target:{value:'2026-11-02'}})
  fireEvent.click(dialog.getByRole('button',{name:'应用'}))
  await screen.findByRole('button',{name:'2026-11-01 至 2026-11-02'})
  await screen.findByRole('link',{name:'轨迹 first'})
  fireEvent.click(screen.getByRole('checkbox',{name:'全选本页'}))
  fireEvent.click(screen.getByRole('checkbox',{name:'跨页全选'}))
  await waitFor(()=>{
    const requests = vi.mocked(api).mock.calls.map(([path])=>new URL(path,location.origin))
      .filter(url=>url.pathname==='/trace-library' && url.searchParams.get('created_from')===new Date(2026,10,1).toISOString())
    expect(requests.some(url=>url.searchParams.get('selection')==='true')).toBe(true)
    expect(requests.some(url=>url.searchParams.has('page'))).toBe(true)
    expect(requests.every(url=>url.searchParams.get('created_before')===new Date(2026,10,3).toISOString())).toBe(true)
  })
})

it('returns from system settings with the unsaved task form intact', async () => {
  window.history.replaceState(null,'','#/tasks/new')
  render(<App/>)
  const name = screen.getByRole('textbox', {name:'任务名称'}) as HTMLInputElement
  fireEvent.change(name, {target:{value:'排查线上审批轨迹'}})
  fireEvent.click(screen.getByRole('link', {name:'系统设置'}))
  expect(location.hash).toBe('#/settings')
  await screen.findByRole('heading', {name:'系统设置'})
  expect(screen.queryByRole('textbox', {name:'任务名称'})).toBeNull()
  fireEvent.click(screen.getByRole('button', {name:'返回上一页'}))
  expect((await screen.findByRole('textbox', {name:'任务名称'}) as HTMLInputElement).value).toBe('排查线上审批轨迹')
})

it('opens the overview first and keeps the current trajectory in each detail view',async()=>{
  window.history.replaceState(null,'','#/tasks/one/traces/first?run=r1')
  const {container}=render(<App/>)
  await screen.findByRole('heading',{name:'轨迹 first'})
  expect(screen.queryByRole('button',{name:/编辑业务结果|补充业务结果/})).toBeNull()
  for(const id of ['second','third','first','third','second','first']){
    act(()=>{window.location.hash=`/tasks/one/traces/${id}?run=r1`;window.dispatchEvent(new Event('hashchange'))})
    await screen.findByRole('heading',{name:`轨迹 ${id}`})
    expect(screen.getByRole('tab',{name:'概览'}).getAttribute('aria-selected')).toBe('true')
    fireEvent.click(screen.getByRole('tab',{name:'执行记录'}))
    const execution = within(screen.getByRole('tabpanel',{name:'执行记录'}))
    expect(execution.getAllByText(`${id} 的原始消息 0`).length).toBeGreaterThan(0)
    expect(container.querySelectorAll('.trace-record-row')).toHaveLength(fixtures.data[id].data.messages.length)
    for(const other of ['first','second','third'].filter(t=>t!==id))expect(execution.queryByText(new RegExp(`${other} 的原始消息`))).toBeNull()
    fireEvent.click(screen.getByRole('tab',{name:'分析详情'}))
    await within(screen.getByRole('tabpanel',{name:'分析详情'})).findByRole('heading',{name:'综合分析'})
    expect(container.querySelectorAll('.inspector')).toHaveLength(1)
  }
})

it('opens the current result when an old task history URL is used', async () => {
  window.history.replaceState(null,'','#/tasks/one?tab=history&run=old&category=fixture-taxonomy')
  render(<App/>)
  expect(await screen.findByRole('link', {name:'轨迹 first'})).toBeTruthy()
  expect(location.hash).toBe('#/tasks/one')
  expect(screen.queryByRole('tab', {name:/分析记录/})).toBeNull()
  expect(screen.queryByRole('combobox', {name:/分析记录/})).toBeNull()
  fireEvent.click(screen.getByRole('button',{name:'更多任务操作'}))
  expect(screen.getByRole('link', {name:'导出当前分析'}).getAttribute('href')).toBe('/api/tasks/one/runs/r1/export')
  expect(screen.queryByRole('button', {name:'为全部轨迹生成建议'})).toBeNull()
  expect(screen.getByRole('button', {name:'重新分析全部（12 条）'})).toBeTruthy()
  expect(screen.getByRole('columnheader', {name:'关键步骤'})).toBeTruthy()
  expect(within(screen.getByRole('row', {name:/轨迹 first/})).getByText('#0')).toBeTruthy()
  expect(within(screen.getByRole('row', {name:/轨迹 first/})).getByText('缺少操作授权')).toBeTruthy()
  expect(within(screen.getByRole('row', {name:/轨迹 second/})).getByText('已驳回')).toBeTruthy()
  expect(within(screen.getByRole('row', {name:/轨迹 trace5/})).getByText('未定位')).toBeTruthy()
  expect(screen.queryByText('未核准的旧结论')).toBeNull()
  expect(screen.queryByText(/根因类别|fixture-taxonomy/)).toBeNull()
})

it('keeps successful-only tasks focused on process quality, including when restarting',async()=>{
  window.history.replaceState(null,'','#/tasks/success')
  render(<App/>)
  await screen.findByText('已评估')
  expect(screen.queryByText('建议复核')).toBeNull()
  expect(screen.queryByRole('columnheader',{name:'关键步骤'})).toBeNull()
  expect(screen.queryByRole('columnheader',{name:'诊断结论'})).toBeNull()
  expect(screen.queryByRole('combobox',{name:'复核状态'})).toBeNull()
  fireEvent.click(screen.getByLabelText('选择轨迹 first'))
  expect(screen.getByRole('link',{name:'导出所选'})).toBeTruthy()
  expect(screen.queryByRole('button',{name:'批量复核'})).toBeNull()
  fireEvent.click(screen.getByRole('tab',{name:'数据与配置'}))
  await screen.findByText('过程质量评估')
  expect(screen.queryByText('诊断等级')).toBeNull()
  fireEvent.click(screen.getByRole('button',{name:'重新分析任务（1 条）'}))
  const dialog=within(screen.getByRole('dialog'))
  expect(dialog.getByText(/评估执行效率和异常恢复/)).toBeTruthy()
  expect(dialog.queryByRole('group',{name:'诊断等级'})).toBeNull()
})

it('pagination preserves selected IDs across pages and clears them on filtering',async()=>{
  window.history.replaceState(null,'','#/tasks/one?run=r1')
  const {container}=render(<App/>);await screen.findByRole('link',{name:'轨迹 first'})
  expect(container.querySelectorAll('.ws-trace-table tbody tr')).toHaveLength(10)
  fireEvent.click(screen.getByLabelText('选择轨迹 first'))
  expect(screen.queryByRole('button',{name:/生成建议/})).toBeNull()
  expect(selectionToolbar().getByRole('button',{name:'批量复核'})).toBeTruthy()
  fireEvent.click(screen.getByRole('button',{name:/^下一页$/}))
  await screen.findByRole('link',{name:'轨迹 trace11'})
  expect(container.querySelectorAll('.ws-trace-table tbody tr')).toHaveLength(2)
  expect(screen.getByText('已选 1 条')).toBeTruthy()
  fireEvent.click(screen.getByLabelText('选择轨迹 trace11'))
  expect(screen.getByRole('link',{name:'导出所选'}).getAttribute('href')).toContain('trace_id=first&trace_id=trace11')
  const pageSelection=screen.getByRole<HTMLInputElement>('checkbox',{name:'全选本页'})
  fireEvent.click(pageSelection)
  expect(await screen.findByText('已选 3 条')).toBeTruthy()
  fireEvent.click(pageSelection)
  expect(await screen.findByText('已选 1 条')).toBeTruthy()
  const allSelection=screen.getByRole<HTMLInputElement>('checkbox',{name:'跨页全选'})
  fireEvent.click(allSelection)
  expect(await screen.findByText('已选 12 条')).toBeTruthy()
  expect(allSelection.checked && pageSelection.checked).toBe(true)
  expect(screen.queryByRole('button',{name:'清空选择'})).toBeNull()
  fireEvent.click(allSelection)
  expect(screen.queryByRole('group',{name:'已选操作'})).toBeNull()
  fireEvent.click(screen.getByLabelText('选择轨迹 trace11'))
  fireEvent.change(screen.getByLabelText('搜索轨迹'),{target:{value:'second'}})
  await screen.findByRole('link',{name:'轨迹 second'})
  expect(screen.queryByRole('group',{name:'已选操作'})).toBeNull()
  expect(screen.getByLabelText('分页状态').textContent).toBe('第 1 / 1 页')
})

it('posts cross-page reviews once and reloads the current task list', async () => {
  window.history.replaceState(null,'','#/tasks/one')
  vi.mocked(post).mockResolvedValueOnce({updated:11,skipped:[{trace_id:'third',title:'轨迹 third',reason:'尚未完成诊断'}]})
  render(<App/>)
  await screen.findByRole('link',{name:'轨迹 first'})
  fireEvent.click(screen.getByRole('checkbox',{name:'全选本页'}))
  fireEvent.click(screen.getByRole('checkbox',{name:'跨页全选'}))
  await screen.findByText('已选 12 条')
  fireEvent.click(screen.getByRole('button',{name:'批量复核'}))
  const dialog = within(screen.getByRole('dialog',{name:'批量复核'}))
  fireEvent.change(dialog.getByRole('combobox',{name:'复核决定'}),{target:{value:'reset'}})
  expect(dialog.queryByRole('textbox',{name:'复核说明'})).toBeNull()
  fireEvent.click(dialog.getByRole('button',{name:'复核说明（选填）'}))
  fireEvent.change(dialog.getByRole('textbox',{name:'复核说明'}),{target:{value:'需要重新核对'}})
  const before = vi.mocked(api).mock.calls.filter(([path])=>path.startsWith('/tasks/one/runs/r1/traces?page=')).length
  fireEvent.click(dialog.getByRole('button',{name:'更新复核状态'}))
  expect(await dialog.findByText('已更新 11 条轨迹，跳过 1 条。')).toBeTruthy()
  expect(dialog.getByText('尚未完成诊断')).toBeTruthy()
  expect(post).toHaveBeenCalledWith('/tasks/one/runs/r1/reviews',{
    trace_ids:fixtures.traces.map(trace=>trace.id),decision:'reset',notes:'需要重新核对',
  })
  await waitFor(()=>expect(vi.mocked(api).mock.calls.filter(([path])=>path.startsWith('/tasks/one/runs/r1/traces?page=')).length).toBeGreaterThan(before))
  fireEvent.click(dialog.getByRole('button',{name:'完成'}))
})

it('search reveals and highlights a match beyond the collapsed preview of a long message', () => {
  render(<TraceViewer messages={[{step:0,role:'tool',content:'A'.repeat(2000)+'needle-at-the-end',name:'search',source_step:'0'}]} criticalStep={null} selection={null}/>)
  expect(screen.queryByText('needle-at-the-end',{selector:'mark'})).toBeNull()
  fireEvent.change(screen.getByRole('searchbox',{name:'搜索轨迹内容'}),{target:{value:'needle-at-the-end'}})
  expect(screen.getByText('needle-at-the-end',{selector:'mark'})).toBeTruthy()
})

it('original quote jumps use Unicode offsets without shifting emoji-prefixed text',()=>{
  const {container}=render(<TraceViewer messages={[{step:0,role:'assistant',content:'😀original quote',name:'',source_step:'0'}]} criticalStep={null} selection={{step:0,quote:'original quote',start:1}}/>)
  expect(container.querySelector('mark')?.textContent).toBe('original quote')
})

it('starts a full analysis for a release with no trace selection or mandatory pauses',async()=>{
  window.history.replaceState(null,'','#/tasks/full/new?agent=owner&agent_version=v2')
  const original=vi.mocked(api).getMockImplementation()!
  const scope={agent:'owner',agent_version:'v2',agent_name:'服务台',count:24,assessed:8,revision:'frozen'}
  const body={...scope,name:'服务台 · v2 · 完整分析',id:'all',stage:0,steps:[
    {key:'inspection',status:'waiting',children:[{id:'child'}],completed:16,eligible:12,skipped:8,total:16}],
    pauses:['inspection'],issues:[],adoptions:[],status:'waiting',model:'fixture',diagnosis_mode:'standard'}
  await vi.mocked(api).withImplementation(async(path,options)=>{
    if(path==='/discovery-tasks/options')return [{key:'owner',name:'服务台',count:32,versions:[{name:'v1',count:8},{name:'v2',count:24}]}]
    if(path==='/full-analyses/preview'){
      expect(JSON.parse(String(options?.body))).toEqual({agent:'owner',agent_version:'v2'})
      return scope
    }
    if(path==='/full-analyses/all')return body
    return original(path,options)
  },async()=>{
    render(<App/>)
    await screen.findByText('16 条')
    expect(screen.getAllByRole<HTMLInputElement>('checkbox').every(item=>!item.checked)).toBe(true)
    fireEvent.click(screen.getByRole('checkbox',{name:/结果质检后/}))
    vi.mocked(post).mockResolvedValueOnce({id:'all'})
    fireEvent.click(screen.getByRole('button',{name:'启动完整分析'}))
    await screen.findByRole('button',{name:'采纳 12 条并继续'})
    const request=vi.mocked(post).mock.calls.at(-1)!
    expect(request[0]).toBe('/full-analyses')
    expect(request[1]).toMatchObject({agent:'owner',agent_version:'v2',revision:'frozen',pauses:['inspection'],diagnosis_mode:'standard'})
    expect(request[1]).not.toHaveProperty('trace_ids')
    vi.mocked(post).mockResolvedValueOnce({})
    fireEvent.click(screen.getByRole('button',{name:'按现有记录继续'}))
    await waitFor(()=>expect(post).toHaveBeenCalledWith('/full-analyses/all/continue',{stage:'inspection',adopt:false,issue_keys:undefined}))
  })
})
