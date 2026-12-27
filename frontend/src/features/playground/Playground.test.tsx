// @vitest-environment jsdom
import {afterEach, beforeEach, expect, it, vi} from 'vitest'
import {cleanup, fireEvent, render, screen, waitFor, within} from '@testing-library/react'
import {api} from '../../api'
import {WorkspaceContext} from '../../workspace'
import Playground from './Playground'
import {historyLimit, type Parameters, type TraceInput} from './replayRequest'

vi.mock('../../api',()=>({api:vi.fn(),dateLabel:vi.fn()}))

const connections=[
  {id:'one',name:'默认连接',model:'model-A',is_default:true,request_parameters:{temperature:0.7}},
  {id:'two',name:'手动连接',model:'model-B',is_default:false},
]
const parameters:Parameters={
  messages:[
    {role:'user',content:'原始问题'},
    {role:'assistant',tool_calls:[{id:'ref1',type:'function',function:{name:'lookup',arguments:'{}'}}]},
    {role:'tool',content:'原始结果',tool_call_id:'ref1'},
  ],
  tools:[{type:'function',function:{name:'lookup'}}],stop:['END'],
}
const source:TraceInput={
  title:'OTel',calls:[{id:'a',label:'#1 chat'},{id:'b',label:'#3 chat'}],selected_span:'b',parameters,
  original_output:{format:'otel_genai',body:'[]',is_json:true,message:{content:'原始输出文本'}},
}
const go=vi.fn()
const run=vi.fn()
const preview=vi.fn()
const result=(model='model-A',content='调试输出')=>({
  model,usage:{total_tokens:12},duration_seconds:1,finish_reason:'stop',message:{content},
  raw_response:'{}',effective_parameters:{model,stream:false,...parameters},
})

beforeEach(()=>{
  vi.mocked(api).mockImplementation(async (url,init)=>{
    if(url==='/model-configurations?purpose=playground')return {items:connections}
    if(url.startsWith('/playground/traces/t'))return url.endsWith('span_id=a')?
      {...source,selected_span:'a',parameters:{messages:[{role:'user',content:'第一次调用'}]}}:source
    if(url==='/playground/preview')return preview(JSON.parse(String(init?.body)))
    if(url==='/playground/run')return run(JSON.parse(String(init?.body)),init?.signal)
    throw new Error('Unexpected route '+url)
  })
})
afterEach(()=>{cleanup();vi.resetAllMocks()})

function page(span:string|null='b',version=0){
  return <WorkspaceContext value={{config:null,busy:false,version,go,openSettings:vi.fn(),refresh:vi.fn(),
    notify:vi.fn(),action:async work=>work()}}>
    <Playground traceId={span?'t':null} initialSpan={span}/>
  </WorkspaceContext>
}
const field=(name:string)=>screen.getByLabelText(name) as HTMLInputElement
const edit=(name:string,value:string)=>fireEvent.change(field(name),{target:{value}})
const click=(name:string)=>fireEvent.click(screen.getByRole('button',{name}))

it('renders captured response blocks and live replies as readable content',async()=>{
  const text='**订单已确认**\n\n请核对交付地址。'
  const content=[{type:'text',text}]
  const packet=JSON.stringify({choices:[{message:{content}}]})
  vi.mocked(api).mockResolvedValueOnce({items:connections}).mockResolvedValueOnce({
    ...source,original_output:{format:'deepagent',body:packet,is_json:true,message:{content}},
  })
  run.mockResolvedValue(result('model-A',text))
  const {container}=render(page())
  await screen.findByDisplayValue('原始问题')
  expect(container.querySelector('.playground-output strong')?.textContent).toBe('订单已确认')
  expect(screen.getByText('请核对交付地址。')).toBeTruthy()
  expect(container.querySelector('.playground-output pre')).toBeNull()
  click('原始输出报文')
  expect(screen.getByLabelText('报文内容').textContent).toBe(packet)
  click('关闭')
  click('运行调试')
  await screen.findByText('运行结果')
  expect(container.querySelector('.playground-output strong')?.textContent).toBe('订单已确认')
  click('对比')
  expect(screen.getAllByText('请核对交付地址。')).toHaveLength(2)
  expect(container.querySelector('.playground-output pre')).toBeNull()
})

it('loads the selected output packet on demand for an installed archive format',async()=>{
  vi.mocked(api).mockResolvedValueOnce({items:connections}).mockResolvedValueOnce({
    ...source,original_output:{format:'order_bundle',body:'',is_json:true,message:{content:'回复节选'}},
  }).mockResolvedValueOnce({body:'完整的订单回复',is_json:true,next_offset:null})
  render(page())
  await screen.findByText('回复节选')
  const packet='/playground/traces/t/packet?span_id=b&direction=output&offset=0'
  expect(vi.mocked(api).mock.calls.some(([path])=>path===packet)).toBe(false)
  click('原始输出报文')
  await screen.findByText('完整的订单回复')
  expect(vi.mocked(api).mock.calls.some(([path])=>path===packet)).toBe(true)
})

it('renders separate captured OTel candidates from their text parts',async()=>{
  vi.mocked(api).mockResolvedValueOnce({items:connections}).mockResolvedValueOnce({
    ...source,original_output:{...source.original_output,message:{content:[
      {role:'assistant',parts:[{type:'text',content:'第一个回答'}]},
      {role:'assistant',content:'第二个回答'},
    ]}},
  })
  render(page())
  expect(await screen.findByText('第一个回答')).toBeTruthy()
  expect(screen.getByText('第二个回答')).toBeTruthy()
  expect(screen.getByText('候选输出 2')).toBeTruthy()
})

it('keeps tool pairing and metadata across form, JSON and dry preview without running a model',async()=>{
  preview.mockResolvedValue(result('model-B'))
  render(page())
  await screen.findByDisplayValue('原始问题')
  click('系统提示')
  edit('消息 1 正文','请先核实订单。')
  click('模型参数')
  expect(field('temperature').placeholder).toBe('默认 0.7')
  edit('temperature','0.2')
  click('取消')
  click('模型参数')
  expect(field('temperature').value).toBe('')
  edit('temperature','0.2')
  click('应用')
  click('高级编辑 JSON')
  const json=screen.getByRole('textbox',{name:'请求参数'}) as HTMLTextAreaElement
  const expected={...parameters,temperature:0.2,messages:[{role:'system',content:'请先核实订单。'},...parameters.messages]}
  expect(JSON.parse(json.value)).toEqual(expected)
  fireEvent.change(json,{target:{value:'{\n  "messages": ]'}})
  expect(screen.getByRole('alert').textContent).toContain('第 2 行')
  expect((screen.getByRole('button',{name:'运行调试'}) as HTMLButtonElement).disabled).toBe(true)
  fireEvent.change(json,{target:{value:JSON.stringify(expected)}})
  edit('Playground 模型','two')
  click('发送预览')
  const previewDialog=within(await screen.findByRole('dialog'))
  expect(previewDialog.getByLabelText('报文内容').textContent).toContain('model-B')
  expect(preview).toHaveBeenCalledWith({parameters:expected,model_connection_id:'two'})
  expect(run).not.toHaveBeenCalled()
  click('关闭')
  click('还原')
  expect(JSON.parse(json.value)).toEqual(parameters)
})

it('scopes drafts and results to their invocation and retains edited search hits',async()=>{
  run.mockResolvedValue(result())
  const ui=render(page())
  await screen.findByDisplayValue('原始问题')
  click('搜索消息')
  fireEvent.change(screen.getByRole('searchbox'),{target:{value:'原始问题'}})
  fireEvent.click(screen.getByRole('button',{name:/#1.*User/}))
  edit('消息正文','查询订单')
  click('应用')
  click('搜索消息')
  expect(field('消息 1 正文').value).toBe('查询订单')
  click('运行调试')
  await screen.findByText('调试输出')
  edit('模型调用','a')
  expect(go).toHaveBeenCalledWith('/playground?trace=t&span=a',true)
  ui.rerender(page('a'))
  await screen.findByDisplayValue('第一次调用')
  expect(screen.queryByText('调试输出')).toBeNull()
  edit('消息 1 正文','另一个草稿')
  ui.rerender(page())
  await screen.findByDisplayValue('查询订单')
  expect(screen.getByText('调试输出')).toBeTruthy()
  click('更多操作')
  click('空白调试')
  expect(screen.getByRole('dialog',{name:'切换调试内容'})).toBeTruthy()
  click('取消')
  expect(field('消息 1 正文').value).toBe('查询订单')
})

it('keeps the last success through errors and cancellation, compares and restores the chosen run',async()=>{
  run.mockResolvedValueOnce(result()).mockRejectedValueOnce(new Error('HTTP 429'))
    .mockImplementationOnce(()=>new Promise(()=>{})).mockResolvedValueOnce(result('model-B','第二次结果'))
  render(page())
  await screen.findByDisplayValue('原始问题')
  fireEvent.keyDown(field('消息 1 正文'),{key:'Enter',ctrlKey:true})
  await screen.findByText('调试输出')
  edit('消息 1 正文','新问题')
  edit('Playground 模型','two')
  expect(screen.getByText(/与记录 #1 不同/)).toBeTruthy()
  click('运行调试')
  expect((await screen.findByRole('alert')).textContent).toContain('HTTP 429')
  expect(screen.getByText('调试输出')).toBeTruthy()
  click('运行调试')
  click('停止等待')
  expect(run.mock.calls[2][1].aborted).toBe(true)
  click('运行调试')
  await screen.findByText('第二次结果')
  expect(run.mock.calls[3][0].model_connection_id).toBe('two')
  click('对比')
  expect(screen.getByText('原始输出文本')).toBeTruthy()
  edit('对比基准','1')
  expect(screen.queryByText('原始输出文本')).toBeNull()
  expect(screen.getByText('调试输出')).toBeTruthy()
  expect(screen.getByText('第二次结果')).toBeTruthy()
  click('返回结果')
  click('结果操作')
  click('请求对比')
  edit('对比请求','effective')
  expect(screen.getByText('+ 实际发送')).toBeTruthy()
  click('返回结果')
  edit('调试记录','1')
  click('结果操作')
  click('复用请求')
  expect(field('Playground 模型').value).toBe('one')
  expect(field('消息 1 正文').value).toBe('原始问题')
  expect(run).toHaveBeenCalledTimes(4)
})

it('can compare a blank-session edit with its first run and bounds session history',async()=>{
  run.mockResolvedValue(result())
  render(page(null))
  await screen.findByText(/默认连接/)
  click('运行调试')
  expect(run).not.toHaveBeenCalled()
  edit('消息 1 正文','第一版')
  click('运行调试')
  await screen.findByText('调试输出')
  edit('消息 1 正文','第二版')
  click('请求对比')
  expect(screen.getByText('+ 当前编辑')).toBeTruthy()
  for(let i=2;i<=historyLimit+1;i++){
    click('运行调试')
    await waitFor(()=>expect(field('调试记录').value).toBe(String(i)))
  }
  const options=(field('调试记录') as unknown as HTMLSelectElement).options
  expect(options).toHaveLength(historyLimit)
  expect(options[historyLimit-1].value).toBe('2')
})

it('appends a complete text reply only on demand and never sends the empty follow-up',async()=>{
  run.mockResolvedValueOnce(result()).mockResolvedValueOnce({...result(),finish_reason:'tool_calls',
    message:{tool_calls:[{id:'another'}]}})
  render(page())
  await screen.findByDisplayValue('原始问题')
  click('运行调试')
  await screen.findByText('调试输出')
  click('高级编辑 JSON')
  click('结果操作')
  click('继续对话')
  expect(screen.queryByText('历史上下文')).toBeTruthy()
  expect(field('消息 5 正文')).toBe(document.activeElement)
  click('运行调试')
  expect(screen.getByRole('alert').textContent).toContain('最后一条用户消息')
  expect(run).toHaveBeenCalledTimes(1)
  edit('消息 5 正文','继续查看')
  click('运行调试')
  await waitFor(()=>expect(field('调试记录').value).toBe('2'))
  expect(run.mock.calls[1][0].parameters).toEqual({...parameters,messages:[
    ...parameters.messages,{role:'assistant',content:'调试输出'},{role:'user',content:'继续查看'},
  ]})
  click('结果操作')
  expect(screen.queryByRole('button',{name:'继续对话'})).toBeNull()
})

it('does not fall back to the default connection after the selected model is removed',async()=>{
  const ui=render(page(null))
  await screen.findByText(/默认连接/)
  edit('Playground 模型','two')
  edit('消息 1 正文','保留此草稿')
  vi.mocked(api).mockResolvedValueOnce({items:connections.slice(0,1)})
  ui.rerender(page(null,1))
  expect((await screen.findByRole('alert')).textContent).toContain('原调试模型不可用')
  expect(field('消息 1 正文').value).toBe('保留此草稿')
  expect(field('Playground 模型').value).toBe('')
  expect((screen.getByRole('button',{name:'运行调试'}) as HTMLButtonElement).disabled).toBe(true)
  expect(run).not.toHaveBeenCalled()
})

it('edits a long history in place and keeps interleaved instructions and content blocks in their recorded positions',async()=>{
  const messages:Parameters['messages']=Array.from({length:142},(_,i)=>({
    role:i%2?'user':'assistant',content:'内容 '+(i+1),
  }))
  messages[0]={role:'system',content:'系统规则'}
  messages[66]={role:'developer',content:'交错指令'}
  messages[141]={role:'user',content:[{type:'text',text:'问库存',extra:1},{type:'image_url',image_url:{url:'example'}}]}
  vi.mocked(api).mockResolvedValueOnce({items:connections}).mockResolvedValueOnce({...source,parameters:{messages}})
  run.mockResolvedValue(result())
  render(page())
  await screen.findByDisplayValue('系统规则')
  expect(field('消息 67 正文').value).toBe('交错指令')
  expect(field('消息 142 正文 · 内容块 1').value).toBe('问库存')
  const history=screen.getByRole('button',{name:/历史上下文.*139/})
  expect(history.getAttribute('aria-expanded')).toBe('false')
  fireEvent.click(history)
  expect(screen.queryByText('#141')).toBeNull()
  const rows=screen.getByText('#2').closest('.pg-rows')!
  fireEvent.scroll(rows,{target:{scrollTop:46*134}})
  expect(screen.getByText('#141')).toBeTruthy()
  fireEvent.click(history)
  click('搜索消息')
  fireEvent.change(screen.getByRole('searchbox'),{target:{value:'内容 56'}})
  fireEvent.click(screen.getByRole('button',{name:/#56 /}))
  edit('消息正文','已更正')
  fireEvent.keyDown(field('消息正文'),{ctrlKey:true,key:'Enter'})
  expect(run).not.toHaveBeenCalled()
  click('应用')
  click('搜索消息')
  edit('消息 67 正文','新指令')
  edit('消息 142 正文 · 内容块 1','问价格')
  click('运行调试')
  await screen.findByText('调试输出')
  const expected=structuredClone(messages)
  expected[55].content='已更正'
  expected[66].content='新指令'
  expected[141].content=[{type:'text',text:'问价格',extra:1},{type:'image_url',image_url:{url:'example'}}]
  expect(run.mock.calls[0][0].parameters.messages).toEqual(expected)
})

it('keeps trailing tool results, call IDs and tool definitions through collapsed sections',async()=>{
  const messages=[...parameters.messages,
    {role:'assistant',tool_calls:[{id:'other',type:'function',function:{name:'lookup',arguments:'{}'}}]},
    {role:'tool',tool_call_id:'other',content:'第二次工具返回'},
  ]
  vi.mocked(api).mockResolvedValueOnce({items:connections}).mockResolvedValueOnce({...source,parameters:{...parameters,messages}})
  preview.mockResolvedValue(result())
  render(page())
  await screen.findByDisplayValue('原始问题')
  expect(screen.getByRole('button',{name:/本轮中间消息/}).getAttribute('aria-expanded')).toBe('false')
  fireEvent.click(screen.getByRole('button',{name:/工具定义/}))
  expect(screen.getByText('lookup')).toBeTruthy()
  fireEvent.click(screen.getByRole('button',{name:/#5 .*Tool.*other/}))
  expect(screen.queryByLabelText('消息角色')).toBeNull()
  edit('消息正文','核对后的数据')
  click('应用')
  click('发送预览')
  await screen.findByLabelText('报文内容')
  expect(preview.mock.calls[0][0].parameters).toEqual({...parameters,messages:[
    ...messages.slice(0,-1),{role:'tool',tool_call_id:'other',content:'核对后的数据'},
  ]})
})
