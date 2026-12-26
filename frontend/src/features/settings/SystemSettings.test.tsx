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

function page(purpose:'diagnosis'|'playground',items:unknown[]){
  vi.mocked(api).mockResolvedValue({items,runtime_defaults:runtime})
  vi.mocked(post).mockResolvedValue({ok:true})
  vi.mocked(put).mockResolvedValue({ok:true})
  render(<WorkspaceContext value={{config:null,busy:false,version:0,go:vi.fn(),openSettings:vi.fn(),
    refresh:vi.fn(),notify:vi.fn(),action:async work=>work()}}>
    <SystemSettings initialPurpose={purpose}/>
  </WorkspaceContext>)
}
const button=(name:string)=>screen.getByRole('button',{name})
const radio=(name:string)=>screen.getByRole('radio',{name}) as HTMLInputElement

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
  fireEvent.click(await screen.findByRole('button',{name:'编辑'}))
  expect(screen.getByLabelText('自定义 JSON 请求参数').closest('details')?.open).toBe(true)
  fireEvent.click(button('保存配置'))
  await waitFor(()=>expect(put).toHaveBeenCalledWith('/model-configurations/saved?purpose=playground',
    expect.objectContaining({request_parameters:{temperature:0.4}})))
  expect(vi.mocked(put).mock.calls[0][1]).not.toHaveProperty('headers')
})

it('reopens a streaming connection and can try and save non-streaming without reading its key',async()=>{
  page('playground',[saved])
  fireEvent.click(await screen.findByRole('button',{name:'编辑'}))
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
