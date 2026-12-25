// @vitest-environment jsdom
import {afterEach, expect, it, vi} from 'vitest'
import {cleanup, fireEvent, render, screen, waitFor, within} from '@testing-library/react'
import {api} from '../../api'
import type {Trace} from '../../types'
import ExecutionTrace from './ExecutionTrace'

vi.mock('../../api', () => ({api: vi.fn()}))
afterEach(() => {cleanup(); vi.resetAllMocks()})

const trace: Trace = {id:'trace', data:{title:'DeepAgent', task_description:'Read status',
  annotation:{}, source:'agent.json', kind:'imported', outcome:'failed', input_format:'deepagent',
  deepagent:{trace_id:'source-trace', span_count:2},
  messages:[{step:0, role:'assistant', name:'', content:'Blocked request', source_step:'llm:span'}],
}}

const source = {
  calls:[
    {span_id:'llm', title:'Model call', kind:'LLM', parent_id:null, duration_us:4800000,
      status_code:'0', finish_reason:'content-filter', start_offset_us:0, end_offset_us:4800000, depth:0,
      input:{request:'Read status'}, output:{answer:'Blocked request'}, raw:{span_id:'llm'}},
    {span_id:'risk', title:'Safety check', kind:'RISK_CHECK', parent_id:'llm', duration_us:29740,
      status_code:'1', finish_reason:null, start_offset_us:1200000, end_offset_us:1229740, depth:1,
      input:null, output:null, raw:{span_id:'risk'}},
  ],
  message_sources:[{step:0, span_id:'llm', field:'span', primary:true}],
}

function expectOriginalDownload(){
  const link=screen.getByRole('link',{name:/下载原始轨迹/})
  expect(link.getAttribute('href')).toBe('/api/traces/trace/original')
  expect(link.hasAttribute('download')).toBe(true)
  return link
}

it('opens the grouped calls first, then follows a diagnosis quote back to its source', async () => {
  vi.mocked(api).mockResolvedValue(source)
  const {rerender} = render(<ExecutionTrace trace={trace} criticalStep={0} selection={null}/>)
  expect((await screen.findByRole('tab', {name:'调用列表'})).getAttribute('aria-selected')).toBe('true')
  expectOriginalDownload()
  expect(screen.getByRole('link',{name:/下载 span/}).getAttribute('href')).toBe('/api/traces/trace/deepagent?download=true')

  rerender(<ExecutionTrace trace={trace} criticalStep={0} selection={{step:0, quote:'Blocked request'}}/>)
  const steps = screen.getByRole('tabpanel', {name:'诊断步骤'})
  expect(steps.querySelector('mark')?.textContent).toBe('Blocked request')
  fireEvent.click(within(steps).getByRole('button', {name:'查看来源调用'}))
  const record = await screen.findByRole('article', {name:'调用详情'})
  expect(within(record).getByRole('heading',{name:'调用 #1 · Model call'})).toBeTruthy()
  expect(within(record).getByLabelText('输入').textContent).toContain('Read status')
  expect(within(record).getByLabelText('输出').textContent).toContain('Blocked request')
  expect(within(record).getByText('Span 状态码')).toBeTruthy()
  expect(within(record).getByText('content-filter')).toBeTruthy()
  fireEvent.click(within(record).getByRole('button', {name:'诊断步骤 #0'}))
  expect(screen.getByRole('tabpanel', {name:'诊断步骤'}).querySelector('mark')?.textContent).toBe('Blocked request')
})

it('clears filters and aligns the expanded quote in the step viewport on the first selection', async () => {
  vi.mocked(api).mockResolvedValue(source)
  const messages = Array.from({length:150}, (_, step) => ({...trace.data.messages[0], step,
    content:step === 120 ? '报文前文\n'.repeat(240) + '实际证据' : '普通消息'}))
  const longTrace = {...trace, data:{...trace.data, messages}}
  const {rerender} = render(<ExecutionTrace trace={longTrace} criticalStep={120} selection={null}/>)
  fireEvent.click(await screen.findByRole('tab', {name:'诊断步骤'}))
  const steps = screen.getByRole('tabpanel', {name:'诊断步骤'})
  fireEvent.change(within(steps).getByRole('searchbox'), {target:{value:'找不到的字词'}})
  fireEvent.click(within(steps).getByRole('button', {name:'工具调用'}))
  const viewport = steps.querySelector<HTMLDivElement>('.trace-record-rows')!
  Object.defineProperty(viewport, 'clientHeight', {value:240})
  viewport.scrollTo = vi.fn()

  rerender(<ExecutionTrace trace={longTrace} criticalStep={120} selection={{step:120, quote:'实际证据'}}/>)
  const message = viewport.querySelector<HTMLElement>('[data-step="120"]')!
  message.getBoundingClientRect = () => new DOMRect(0, 128, 20, 12)
  const detail = within(steps).getByRole('article',{name:'步骤详情'})
  expect(detail.querySelector('mark')?.textContent).toBe('实际证据')
  expect(within(detail).getByRole('button', {name:'收起内容'}).getAttribute('aria-expanded')).toBe('true')
  expect(within(steps).getByRole('button', {name:'全部'}).getAttribute('aria-pressed')).toBe('true')
  expect((within(steps).getByRole('searchbox') as HTMLInputElement).value).toBe('')
  await waitFor(() => {
    expect(document.activeElement).toBe(message)
    expect(viewport.scrollTo).toHaveBeenCalledWith({top:116, behavior:'instant'})
  })
})

it.each(['deepagent', 'otel_genai','extension'])('uses the same timeline and call list for %s', async format => {
  vi.mocked(api).mockResolvedValue(source)
  const data: Trace['data'] = format === 'deepagent' ? trace.data
    : format === 'extension' ? {...trace.data, deepagent:undefined, input_format:format, adapter_source:{version:'v1',has_calls:true}}
    : {...trace.data, input_format:undefined, deepagent:undefined, otel:{trace_id:'otel', adapter_version:'v1', spans:[], warnings:['采集提示']}}
  render(<ExecutionTrace trace={{...trace, data}} criticalStep={0} selection={null}/>)
  fireEvent.click(await screen.findByRole('tab',{name:'调用时序'}))
  const timeline = await screen.findByRole('tabpanel', {name:'调用时序'})
  expect(vi.mocked(api).mock.calls[0][0]).toBe('/traces/trace/execution')
  expectOriginalDownload()
  const mapping = screen.queryByRole('link',{name:/下载 span/})
  if (format==='extension') expect(mapping).toBeNull()
  if (format==='otel_genai') expect(mapping?.getAttribute('href')).toBe('/api/traces/trace/otel')
  expect(screen.getAllByRole('tab').map(tab => tab.textContent)).toEqual(['调用列表', '调用时序', '诊断步骤'])
  expect(within(timeline).getByRole('button', {name:/#1 Model call.*关键调用/})).toBeTruthy()
  for (const label of ['开始时间','结束时间','耗时']) expect(within(timeline).getByText(label)).toBeTruthy()
  const child = within(timeline).getByRole('button', {name:/#2 Safety check.*开始于 \+1.2 s.*结束于 \+1.23 s.*29.74 ms/})
  expect(within(child).getByText('+1.2 s')).toBeTruthy()
  expect(within(child).getByText('+1.23 s')).toBeTruthy()
  expect(child.querySelector('.execution-waterfall-bar')).not.toBeNull()
  fireEvent.click(child)
  const list = screen.getByRole('tabpanel', {name:'调用列表'})
  expect(within(list).getByRole('button',{name:/#2 Safety check/}).getAttribute('aria-pressed')).toBe('true')
  expect(within(list).getByText('父调用 Model call')).toBeTruthy()
  fireEvent.click(within(list).getByRole('button',{name:'模型调用'}))
  expect(within(list).getByRole('heading',{name:'调用 #1 · Model call'})).toBeTruthy()
  expect(within(list).queryByRole('button',{name:/#2 Safety check/})).toBeNull()
  fireEvent.click(within(list).getByRole('button',{name:'全部'}))
  fireEvent.change(screen.getByRole('searchbox', {name:'筛选调用'}), {target:{value:'Safety check'}})
  expect(within(list).queryByRole('button',{name:/#1 Model call/})).toBeNull()
  expect(within(list).getByRole('heading',{name:'调用 #2 · Safety check'})).toBeTruthy()
})

it('shows the call list when timestamps are unavailable, and only steps for legacy message logs', async () => {
  vi.mocked(api).mockResolvedValue({...source, calls:source.calls.map(call => ({...call, start_offset_us:null, end_offset_us:null}))})
  const first = render(<ExecutionTrace trace={trace} criticalStep={null} selection={null}/>)
  expect((await screen.findByRole('tab', {name:'调用列表'})).getAttribute('aria-selected')).toBe('true')
  expect(screen.getByRole('tab', {name:'诊断步骤'})).toBeTruthy()
  expect(screen.queryByRole('tab', {name:'调用时序'})).toBeNull()
  first.unmount()
  vi.mocked(api).mockClear()
  render(<ExecutionTrace trace={{...trace, data:{...trace.data, deepagent:undefined, input_format:undefined}}} criticalStep={null} selection={null}/>)
  expect(screen.getByRole('heading', {name:'诊断步骤'})).toBeTruthy()
  expect(within(screen.getByRole('article',{name:'步骤详情'})).getByText('Blocked request')).toBeTruthy()
  expect(screen.queryByRole('tablist')).toBeNull()
  expectOriginalDownload()
  expect(screen.getByText(/下载内容为已保存的消息和上下文/)).toBeTruthy()
  expect(api).not.toHaveBeenCalled()
})

it.each(['ams_noc_cowork','ams_troubleshooting'])('keeps the %s task in its recorded message without a second mainline preview',async format=>{
  const data={...trace.data,deepagent:undefined,input_format:format,adapter_source:{version:'v1',has_calls:true}}
  const user={...source.calls[0],span_id:'question',kind:'USER',title:'用户输入',input:data.task_description,output:null,finish_reason:null}
  const reply={...source.calls[0],parent_id:user.span_id,input:null,has_request:false}
  vi.mocked(api).mockResolvedValue({calls:[user,reply],message_sources:[
    {step:0,span_id:user.span_id,primary:true},{step:1,span_id:reply.span_id,primary:true},
  ]})
  render(<ExecutionTrace trace={{...trace,data}} criticalStep={null} selection={null}/>)
  const list=within(await screen.findByRole('tabpanel',{name:'调用列表'}))
  expect(list.getByRole('button',{name:'执行主线'}).getAttribute('aria-pressed')).toBe('true')
  expect(list.getByRole('button',{name:/#2 Model call/})).toBeTruthy()
  expect(list.queryByText(data.task_description,{exact:false})).toBeNull()
  fireEvent.click(list.getByRole('button',{name:'消息'}))
  expect(list.getByRole('button',{name:/#1 用户输入/})).toBeTruthy()
  expect(list.getByLabelText('输入').textContent).toBe(data.task_description)
})

it.each(['extension','ams_noc_cowork','ams_troubleshooting'])('respects %s request availability when a model call contains an input without messages',async format=>{
  vi.mocked(api).mockResolvedValue({...source,calls:[{...source.calls[0],has_request:false}]})
  const data={...trace.data,deepagent:undefined,input_format:format,adapter_source:{version:'v1',has_calls:true}}
  render(<ExecutionTrace trace={{...trace,data}} criticalStep={0} selection={null}/>)
  const record = await screen.findByRole('article',{name:'调用详情'})
  expect(within(record).getByLabelText('输入').textContent).toContain('Read status')
  expect(within(record).getByLabelText('原始记录 llm')).toBeTruthy()
  expect(within(record).getByText('调用 ID')).toBeTruthy()
  expect(within(record).queryByRole('link',{name:/Playground/})).toBeNull()
  expectOriginalDownload()
  expect(screen.queryByRole('link',{name:/下载 span/})).toBeNull()
})

it('allows a message-only adapter download without fetching calls',()=>{
  const data={...trace.data, deepagent:undefined, input_format:'extension', adapter_source:{version:'v1',has_calls:false}}
  render(<ExecutionTrace trace={{...trace,data}} criticalStep={0} selection={null}/>)
  expect(within(screen.getByRole('article',{name:'步骤详情'})).getByText('Blocked request')).toBeTruthy()
  expectOriginalDownload()
  expect(api).not.toHaveBeenCalled()
})

it('keeps the original download available when the call view fails',async()=>{
  vi.mocked(api).mockRejectedValue(new Error('读取失败'))
  render(<ExecutionTrace trace={trace} criticalStep={null} selection={null}/>)
  expect((await screen.findByRole('alert')).textContent).toContain('读取失败')
  expectOriginalDownload()
})

it('keeps the recorded start and duration when the end timestamp is missing', async () => {
  vi.mocked(api).mockResolvedValue({...source,time_origin_unix_us:1_700_000_000_000_000,
    calls:[{...source.calls[0],start_offset_us:1200,end_offset_us:null,duration_us:4300}]})
  render(<ExecutionTrace trace={trace} criticalStep={null} selection={null}/>)
  fireEvent.click(await screen.findByRole('tab',{name:'调用时序'}))
  const timeline = screen.getByRole('tabpanel',{name:'调用时序'})
  const call = within(timeline).getByRole('button',{name:/开始于 \+1.2 ms.*结束于 未采集.*耗时 4.3 ms/})
  expect(within(call).getByText('—')).toBeTruthy()
  expect(call.querySelector('time')?.dateTime).toBe('2023-11-14T22:13:20.001Z')
  expect(call.querySelector('.execution-waterfall-point')).toBeTruthy()
  expect(call.querySelector('.execution-waterfall-bar')).toBeNull()
})

it('shows inlined GDEClaw content in diagnosis steps and complete call packets', async () => {
  const packet = {event:{data:{toolset:[{name:'lookup_order'}],model_config:{temperature:0.1}}}}
  vi.mocked(api).mockImplementation(path=>Promise.resolve(path.includes('/gdeclaw/events/')
    ? {body:JSON.stringify(packet.event),next_offset:null} : source))
  const content = JSON.stringify(packet.event)
  const data:Trace['data'] = {...trace.data,deepagent:undefined,input_format:'gdeclaw',
    messages:[{...trace.data.messages[0],content}],gdeclaw:{session_id:'session',
    record_count:2,warnings:[],archive:{event_path:'events.jsonl',file_count:2,blob_count:1,referenced_files:1,
      resolved_refs:1,unresolved_refs:0,template_refs:0,events_inlined:true}}}
  render(<ExecutionTrace trace={{...trace,data}} criticalStep={null} selection={null}/>)
  expect(expectOriginalDownload().textContent).toContain('ZIP')
  await screen.findByRole('tab',{name:'调用时序'})
  fireEvent.click(screen.getByRole('tab',{name:'诊断步骤'}))
  expect(within(screen.getByRole('article',{name:'步骤详情'})).getByText(content)).toBeTruthy()
  expect(vi.mocked(api)).toHaveBeenCalledTimes(1)
  fireEvent.click(screen.getByRole('tab',{name:'调用列表'}))
  fireEvent.click(screen.getByRole('button',{name:/#1 Model call/}))
  fireEvent.click(await screen.findByText('查看完整报文'))
  const rendered = await screen.findByLabelText('完整报文 #0')
  expect(rendered.textContent).toContain('lookup_order')
  expect(rendered.textContent).toContain('model_config')
  expect(screen.queryByText('原始事件')).toBeNull()
  expect(vi.mocked(api).mock.calls.at(-1)?.[0]).toBe('/traces/trace/gdeclaw/events/0?offset=0')
})

it('filters by observed exceptions and maps the selected call to its original event', async () => {
  vi.mocked(api).mockResolvedValue({...source,calls:[source.calls[0],{...source.calls[1],recorded_issue:'error'}],
    message_sources:[{step:0,span_id:'risk',primary:true,event_type:'tool.error',exit_code:1}]})
  const adapted:Trace = {...trace,data:{...trace.data,deepagent:undefined,input_format:'gdeclaw',
    gdeclaw:{session_id:'session',record_count:1,warnings:[]}}}
  render(<ExecutionTrace trace={adapted} criticalStep={null} selection={null} callFilter={{category:'issue'}}/>)
  expect(expectOriginalDownload().textContent).toContain('JSONL')
  expect(await screen.findByRole('heading',{name:'调用 #2 · Safety check'})).toBeTruthy()
  expect(screen.queryByRole('button',{name:/#1 Model call/})).toBeNull()
  fireEvent.click(screen.getByRole('button',{name:/工具报错 · 退出码 1.*诊断步骤 #0/}))
  expect(screen.getByRole('heading',{name:'步骤 #0 · 工具报错 · 退出码 1'})).toBeTruthy()
})

it('loads performance for the selected GDEClaw step independently of the raw packet', async () => {
  vi.mocked(api).mockImplementation(path => Promise.resolve(path.endsWith('/performance')
    ? {duration_ms:250, queue_ms:0, ttft_ms:40, input_tokens:1234}
    : {...source, performance_steps:[0]}))
  const data:Trace['data'] = {...trace.data, deepagent:undefined, input_format:'gdeclaw',
    gdeclaw:{session_id:'session', record_count:2, warnings:[]},
    messages:[{...trace.data.messages[0], source_step:'gdeclaw:1'},
      {...trace.data.messages[0], step:1, content:'Another event', source_step:'gdeclaw:2'}]}
  render(<ExecutionTrace trace={{...trace, data}} criticalStep={null} selection={null}/>)
  fireEvent.click(await screen.findByRole('tab', {name:'诊断步骤'}))
  expect(screen.getAllByText('性能指标')).toHaveLength(1)
  expect(api).toHaveBeenCalledTimes(1)
  fireEvent.click(screen.getByText('性能指标'))
  expect(await screen.findByText('250 ms')).toBeTruthy()
  expect(screen.getByText('0 ms')).toBeTruthy()
  expect(screen.getByText('40 ms')).toBeTruthy()
  expect(screen.getByText('1,234')).toBeTruthy()
  expect(screen.queryByText('总 Token')).toBeNull()
  expect(vi.mocked(api).mock.calls.at(-1)?.[0]).toBe('/traces/trace/gdeclaw/events/0/performance')
})

it('paginates indexed archive actions without changing call numbers and opens the original source step', async ()=>{
  const calls = Array.from({length:121},(_,index)=>({...source.calls[0],span_id:'call-'+index,
    kind:index===0?'COMPACTION':'TOOL',title:index===0?'maintenance':'lookup'}))
  const page = {calls,message_sources:[{step:0,span_id:'call-120',primary:true,event_type:'tool.completed'}]}
  vi.mocked(api).mockImplementation(path=>Promise.resolve(path.endsWith('/execution') ? page :
    {sections:[{step:0,label:'工具返回',text:'preview value',truncated:false}],partial:false}))
  const data:Trace['data'] = {...trace.data, deepagent:undefined, input_format:'gdeclaw',
    gdeclaw:{session_id:'session',record_count:121,warnings:[],archive:{
      event_path:'events.jsonl',file_count:1,blob_count:0,referenced_files:0,resolved_refs:0,unresolved_refs:0,template_refs:0,indexed:true}}}
  render(<ExecutionTrace trace={{...trace,data}} criticalStep={null} selection={null}/>)
  expect((await screen.findByRole('button',{name:'执行主线'})).getAttribute('aria-pressed')).toBe('true')
  expect(screen.queryByText('maintenance')).toBeNull()
  fireEvent.click(screen.getByRole('button',{name:'末页'}))
  expect(screen.getByText('3 / 3')).toBeTruthy()
  fireEvent.change(screen.getByRole('searchbox',{name:'筛选调用'}),{target:{value:'#12'}})
  expect(screen.getByText('1 条记录')).toBeTruthy()
  expect(screen.getByRole('heading',{name:'调用 #12 · lookup'})).toBeTruthy()
  fireEvent.change(screen.getByRole('searchbox',{name:'筛选调用'}),{target:{value:'#121'}})
  fireEvent.click(await screen.findByRole('button',{name:'查看步骤 #0'}))
  expect(await screen.findByRole('heading',{name:'步骤 #0 · 工具返回'})).toBeTruthy()
  fireEvent.click(screen.getByRole('button',{name:'查看来源调用'}))
  expect(screen.getByRole('heading',{name:'调用 #121 · lookup'})).toBeTruthy()
})

it('navigates DeepAgent tool observations to their origin and distinguishes policy checks from model calls', async () => {
  const model = {...source.calls[0],finish_reason:null,facts:{model:'test-model',model_request:true,status_error:false}}
  const deepTrace = {...trace,data:{...trace.data,messages:['llm','observation','guard','gateway'].map((id,step)=>
    ({...trace.data.messages[0],step,source_step:id+':span'}))}}
  vi.mocked(api).mockResolvedValue({...source,
    message_sources:deepTrace.data.messages.map(m=>({step:m.step,span_id:m.source_step.split(':')[0],field:'span',primary:true})),
    calls:[
    model,
    {...model,span_id:'observation',facts:{...model.facts,tools:[{name:'read',request_span:'llm',result:'ready'}]}},
    {...source.calls[1],kind:'POLICY_CHECK',facts:{decision:'allow',status_error:false}},
    {...source.calls[1],span_id:'gateway',recorded_issue:'error',facts:{status_error:true,http_status:429}},
  ]})
  const onReplaySpan=vi.fn()
  render(<ExecutionTrace trace={deepTrace} criticalStep={null} selection={null} onReplaySpan={onReplaySpan}/>)
  fireEvent.click(await screen.findByRole('button',{name:'工具证据'}))
  expect(screen.getByText('关联工具结果 · read')).toBeTruthy()
  fireEvent.click(screen.getByRole('button',{name:'查看发起调用'}))
  expect(screen.getByRole('heading',{name:'调用 #1 · test-model'})).toBeTruthy()
  expect(screen.getByRole('link',{name:/Playground/})).toBeTruthy()
  expect(onReplaySpan).toHaveBeenLastCalledWith('llm')
  fireEvent.click(screen.getByRole('tab',{name:'诊断步骤'}))
  fireEvent.click(screen.getByRole('button',{name:'异常调用'}))
  expect(screen.getByRole('heading',{name:/步骤 #3/})).toBeTruthy()
  expect(onReplaySpan).toHaveBeenLastCalledWith(undefined)
  fireEvent.click(screen.getByRole('button',{name:'工具证据'}))
  expect(screen.getByRole('heading',{name:/步骤 #1/})).toBeTruthy()
  expect(onReplaySpan).toHaveBeenLastCalledWith('observation')
  fireEvent.click(screen.getByRole('tab',{name:'调用列表'}))
  fireEvent.click(screen.getByRole('button',{name:'检查与审批'}))
  expect(screen.getByText('allow')).toBeTruthy()
  expect(screen.queryByRole('link',{name:/Playground/})).toBeNull()
  fireEvent.click(screen.getByRole('button',{name:'全部'}))
  fireEvent.change(screen.getByRole('searchbox'),{target:{value:'429'}})
  expect(screen.getByText('1 条记录')).toBeTruthy()
  expect(screen.getByRole('heading',{name:/调用 #4/})).toBeTruthy()
})

it('keeps the task start, follow-up and linked final reply separate on one Agent lifecycle',async()=>{
  const calls = ['AGENT','message.observed','LLM','message.observed'].map((kind,i)=>({
    ...source.calls[0], kind, span_id:'s'+i, title:i===0?'root':kind, milestone:i===1?'user':null,
  }))
  const events=['trace.started','message.observed','model.call.started','message.observed','trace.completed']
  const message_sources=events.map((event_type,step)=>({event_type,step,span_id:'s'+(step===4?0:step),primary:true}))
  vi.mocked(api).mockImplementation(path=>Promise.resolve(path.endsWith('/execution') ? {calls,message_sources} : {
    sections:[{step:0,label:'任务输入',text:'First request'},{step:3,label:'末次回复',text:'Last reply'}],partial:false}))
  const data:Trace['data']={...trace.data,deepagent:undefined,input_format:'gdeclaw',
    messages:events.map((name,step)=>({...trace.data.messages[0],step,name,source_step:'gdeclaw:'+(step+1)})),
    gdeclaw:{session_id:'session',record_count:5,warnings:[],archive:{
      event_path:'events.jsonl',file_count:1,blob_count:0,referenced_files:0,resolved_refs:0,unresolved_refs:0,template_refs:0,indexed:true}}}
  render(<ExecutionTrace trace={{...trace,data}} criticalStep={null} selection={null}/>)
  expect(await screen.findByText('First request')).toBeTruthy()
  expect(screen.getByRole('button',{name:/#1 任务输入 · root/})).toBeTruthy()
  expect(screen.queryByText('Last reply')).toBeNull()
  expect(screen.getByText('用户输入')).toBeTruthy()
  fireEvent.click(screen.getByText('执行结果 · root'))
  expect(await screen.findByText('Last reply')).toBeTruthy()
  expect(screen.queryByText('First request')).toBeNull()
  expect(screen.getByRole('button',{name:'查看步骤 #3'})).toBeTruthy()
  fireEvent.click(screen.getByRole('button',{name:/^结束执行 诊断步骤 #4/}))
  fireEvent.click(await screen.findByRole('button',{name:'查看来源调用'}))
  expect(await screen.findByRole('heading',{name:'调用 #1 · 执行结果 · root'})).toBeTruthy()
  fireEvent.click(screen.getByRole('tab',{name:'调用时序'}))
  expect(screen.getAllByRole('button',{name:/^#1 root/})).toHaveLength(1)
})
