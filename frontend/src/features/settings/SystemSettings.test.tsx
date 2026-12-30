// @vitest-environment jsdom
import {afterEach, expect, it, vi} from 'vitest'
import {cleanup, fireEvent, render, screen, waitFor, within} from '@testing-library/react'
import {api, post, put} from '../../api'
import {WorkspaceContext} from '../../workspace'
import SystemSettings from './SystemSettings'

vi.mock('../../api',()=>({api:vi.fn(),post:vi.fn(),put:vi.fn()}))
afterEach(()=>{cleanup();vi.resetAllMocks()})

const runtime={concurrency:2,llm_concurrency:4,timeout:60,max_tokens:4096,max_retries:2,cluster_json_mode:false}
const saved={id:'saved',name:'测试接口',base_url:'https://example.org/v1',model:'test',stream:true}

function page(purpose:'diagnosis'|'playground',items:unknown[],verifySSL=false){
  vi.mocked(api).mockResolvedValue({items,runtime_defaults:runtime})
  vi.mocked(post).mockResolvedValue({ok:true})
  vi.mocked(put).mockResolvedValue({ok:true})
  const config={...runtime,ready:true,engine:'test',model:saved.model,base_url:saved.base_url,has_key:true,model_verify_ssl:verifySSL}
  render(<WorkspaceContext value={{config,busy:false,version:0,go:vi.fn(),openSettings:vi.fn(),
    refresh:vi.fn(),notify:vi.fn(),action:async work=>work()}}>
    <SystemSettings initialPurpose={purpose}/>
  </WorkspaceContext>)
}
const button=(name:string)=>screen.getByRole('button',{name})
const radio=(name:string)=>screen.getByRole('radio',{name}) as HTMLInputElement
const detail={...saved,has_headers:true,headers:{'X-Tenant':'tenant-a',Authorization:null},request_parameters:{temperature:0.4}}

async function editSaved(item:unknown) {
  const edit=await screen.findByRole('button',{name:'编辑'})
  vi.mocked(api).mockResolvedValueOnce(item)
  fireEvent.click(edit)
  return screen.findByLabelText<HTMLTextAreaElement>('自定义 Header')
}

it('keeps connection testing and editing visible while grouping infrequent configuration actions',async()=>{
  page('diagnosis',[{...saved,is_default:false,request_parameters:{},runtime}])
  const menu=await screen.findByRole('button',{name:'测试接口 的更多操作'})
  expect(button('测试连接')).toBeTruthy()
  expect(button('编辑')).toBeTruthy()
  expect(screen.queryByRole('button',{name:'删除模型配置'})).toBeNull()
  fireEvent.click(menu)
  expect(button('设为默认')).toBeTruthy()
  fireEvent.keyDown(button('删除模型配置'),{key:'Escape'})
  expect(document.activeElement).toBe(menu)
  expect(post).not.toHaveBeenCalled()
  expect(put).not.toHaveBeenCalled()
})

it.each([false,true])('warns only when using HTTPS without verification (verify=%s)',async verify=>{
  page('diagnosis',[saved],verify)
  await editSaved(saved)
  expect(!!screen.queryByText(/未校验 HTTPS 证书/)).toBe(!verify)
  fireEvent.change(screen.getByLabelText('接口地址'),{target:{value:'http://localhost/v1'}})
  expect(screen.queryByText(/未校验 HTTPS 证书/)).toBeNull()
})

it.each(['diagnosis','playground'] as const)('defaults to non-streaming and uses the selected mode for %s tests and saves',async purpose=>{
  page(purpose,[])
  await screen.findByText('暂无模型配置。')
  fireEvent.click(button('添加模型配置'))
  expect(within(screen.getByRole('group',{name:'响应方式'})).getAllByRole('radio')).toHaveLength(2)
  expect(radio('非流式').checked).toBe(true)
  for(const [name,value] of [['配置名称',saved.name],['接口地址',saved.base_url],['模型标识',saved.model]]){
    fireEvent.change(screen.getByLabelText(name),{target:{value}})
  }
  fireEvent.click(radio('流式'))
  expect(radio('非流式').checked).toBe(false)
  fireEvent.click(button('测试连接'))
  await screen.findByText(/连接正常/)
  const query=purpose==='playground'?'?purpose=playground':''
  expect(post).toHaveBeenCalledWith('/model-configurations/test'+query,expect.objectContaining({stream:true}))
  fireEvent.click(button('保存配置'))
  await waitFor(()=>expect(screen.queryByRole('dialog')).toBeNull())
  expect(post).toHaveBeenCalledWith('/model-configurations'+query,expect.objectContaining({stream:true,request_parameters:{}}))
})

it('uses the same default name for testing and saving an unnamed model',async()=>{
  page('diagnosis',[])
  await screen.findByText('暂无模型配置。')
  fireEvent.click(button('添加模型配置'))
  fireEvent.change(screen.getByLabelText('接口地址'),{target:{value:saved.base_url}})
  fireEvent.change(screen.getByLabelText('模型标识'),{target:{value:'model-v4'}})
  expect(screen.getByLabelText('配置名称').getAttribute('placeholder')).toBe('model-v4')
  expect(screen.getByText('自定义 Header 与请求参数').closest('details')?.open).toBe(false)
  fireEvent.click(button('测试连接'))
  await screen.findByText(/连接正常/)
  fireEvent.click(button('保存配置'))
  await waitFor(()=>expect(screen.queryByRole('dialog')).toBeNull())
  for(const path of ['/model-configurations/test','/model-configurations']){
    expect(post).toHaveBeenCalledWith(path,expect.objectContaining({name:'model-v4',model:'model-v4'}))
  }
})

it('reveals existing overrides and preserves unedited headers and parameters',async()=>{
  page('playground',[{...saved,has_headers:true,request_parameters:{temperature:0.4}}])
  const input=await editSaved(detail)
  expect(JSON.parse(input.value)).toEqual({'X-Tenant':'tenant-a',Authorization:'••••••••'})
  expect(screen.getByLabelText<HTMLInputElement>('API 密钥').value).toBe('')
  expect(screen.getByLabelText('自定义 JSON 请求参数').closest('details')?.open).toBe(true)
  fireEvent.click(button('保存配置'))
  await waitFor(()=>expect(put).toHaveBeenCalledWith('/model-configurations/saved?purpose=playground',
    expect.objectContaining({request_parameters:{temperature:0.4}})))
  expect(vi.mocked(put).mock.calls[0][1]).not.toHaveProperty('headers')
})

it.each(['diagnosis','playground'] as const)('reads %s headers on edit and keeps the masked values by name',async purpose=>{
  page(purpose,[{...saved,has_headers:true}])
  const input=await editSaved(detail)
  const path='/model-configurations/saved'+(purpose==='playground'?'?purpose=playground':'')
  expect(api).toHaveBeenCalledWith(path,expect.anything())
  expect(input.closest('details')?.open).toBe(true)
  expect(input.value).toContain('tenant-a')
  fireEvent.change(input,{target:{value:input.value.replace('tenant-a','tenant-b')}})
  fireEvent.click(button('保存配置'))
  await waitFor(()=>expect(put).toHaveBeenCalledWith(path,expect.objectContaining({
    headers:{Authorization:null,'X-Tenant':'tenant-b'},
  })))
})

it.each([
  ['{"Authorization":"Bearer replacement"}',{Authorization:'Bearer replacement'}],
  ['{}',{}],
  ['   ',undefined],
] as const)('supports replacing, clearing and leaving custom headers untouched with %s',async (text,expected)=>{
  page('diagnosis',[{...saved,has_headers:true}])
  const input=await editSaved(detail)
  fireEvent.change(input,{target:{value:text}})
  fireEvent.click(button('保存配置'))
  await waitFor(()=>expect(put).toHaveBeenCalledTimes(1))
  const payload=vi.mocked(put).mock.calls[0][1]
  if (expected===undefined) expect(payload).not.toHaveProperty('headers')
  else expect(payload).toHaveProperty('headers',expected)
})

it.each([['Authorization','X-Key'],['••••••••','••••']])('rejects invalid masked header edits to %s',async (from,to)=>{
  page('diagnosis',[{...saved,has_headers:true}])
  const input=await editSaved(detail)
  fireEvent.change(input,{target:{value:input.value.replace(from,to)}})
  fireEvent.click(button('保存配置'))
  expect(await screen.findByRole('alert')).toBeTruthy()
  expect(put).not.toHaveBeenCalled()
})

it('does not offer an empty form when reading fails and loads fresh values after retry or reopening',async()=>{
  page('diagnosis',[{...saved,has_headers:true}])
  const edit=await screen.findByRole('button',{name:'编辑'})
  vi.mocked(api).mockRejectedValueOnce(new Error('读取失败')).mockResolvedValueOnce(detail)
  fireEvent.click(edit)
  expect((await screen.findByRole('alert')).textContent).toContain('读取失败')
  expect(screen.queryByRole('button',{name:'保存配置'})).toBeNull()
  fireEvent.click(button('重新加载'))
  expect((await screen.findByLabelText<HTMLTextAreaElement>('自定义 Header')).value).toContain('tenant-a')
  fireEvent.click(button('取消'))
  const next=await editSaved({...detail,headers:{'X-Tenant':'tenant-b'}})
  expect(JSON.parse(next.value)).toEqual({'X-Tenant':'tenant-b'})
})

it('reopens a streaming connection and can try and save non-streaming without reading its key',async()=>{
  page('playground',[saved])
  await editSaved(saved)
  expect(radio('流式').checked).toBe(true)
  fireEvent.click(radio('非流式'))
  fireEvent.click(button('用所选响应方式测试已保存连接'))
  await screen.findByText(/连接正常/)
  expect(post).toHaveBeenCalledWith('/model-configurations/saved/test?purpose=playground',{stream:false})
  fireEvent.click(button('保存配置'))
  await waitFor(()=>expect(put).toHaveBeenCalledWith('/model-configurations/saved?purpose=playground',
    expect.objectContaining({stream:false,api_key:''})))
})

it('allows the environment model to change mode independently',async()=>{
  page('diagnosis',[{...saved,id:'environment',runtime}])
  fireEvent.click(await screen.findByRole('button',{name:'编辑运行参数'}))
  expect(radio('流式').checked).toBe(true)
  fireEvent.click(radio('非流式'))
  fireEvent.click(button('保存配置'))
  await waitFor(()=>expect(put).toHaveBeenCalledWith('/runtime-settings?scope=environment',{...runtime,stream:false}))
})

it('only exposes model configuration for diagnosis and Playground',async()=>{
  page('diagnosis',[])
  await screen.findByRole('button',{name:'添加模型配置'})
  expect(screen.getAllByRole('tab').map(item=>item.textContent)).toEqual(['诊断分析模型配置','Playground 模型配置'])
  expect(vi.mocked(api).mock.calls.some(([path])=>path.includes('/cache'))).toBe(false)
})
