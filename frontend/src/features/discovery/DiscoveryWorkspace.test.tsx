// @vitest-environment jsdom
import {afterEach,expect,it,vi} from 'vitest'
import {cleanup,fireEvent,render,screen,waitFor,within} from '@testing-library/react'
import {api,post} from '../../api'
import App from '../../App'
import {adviceLink,adviceTitle,discoveryLink,trackIssue} from './navigation'

vi.mock('../../api',async original=>({...await original<typeof import('../../api')>(),api:vi.fn(),post:vi.fn()}))
afterEach(()=>{cleanup();history.replaceState(null,'','#/library');vi.resetAllMocks()})

const example={id:'d',kind:'discovery',status:'completed',name:'交付归因',model:'m',config:{},created_at:'2026-10-01T00:00:00Z'}
const first={id:'G1',label:'读取明细只看首项',priority:'high',member_ids:['E1','E2'],representative_ids:[],issue_key:'issue-x'}
const single={...first,id:'G2',label:'回复未查证金额',member_ids:['E3'],issue_key:'issue-y'}
const samples=[1,2,3].map(n=>({id:'E'+n,trace_id:'t'+n,title:'样本 '+n,job_id:'j'+n,source:n===1?'confirmed':'ai',
  step:n,summary:'诊断结论 '+n,outcome_deviation:'验收偏差 '+n,quote:'引用原文 '+n}))
const agent={key:'entry',agent:{name:'客服'},count:3,human:1,tracking_agent:'agenthash',samples}
const report={...example,available_jobs:['j1','j2','j3'],snapshot:{included:3,failed:3,total:3,goal:'',source_task_id:'A',source_run_id:'R',
  exclusions:{},version:'diagnosis-issues-v1',agents:[agent],records:samples},
  results:{entry:{groups:[{...first,basis:'两次回复均遗漏列表中第二笔款项'},single],status:'completed'}}}
const advice={...report,id:'a',kind:'improvement',name:'交付建议',has_discovery:true,snapshot:{...report.snapshot,
  version:'issue-advice-v1',discovery_id:'d',discovery_name:example.name,issue_keys:['issue-x','issue-y']},
  results:{entry:{...report.results.entry,suggestions:[{group_id:'G2',problem:'金额错误',change:'校验回执',
    verification:'核对不同币种',priority:'high',trace_count:1,evidence_ids:['E3']}]}}}

const singleGroups=[
  {...first,member_ids:['E1'],priority:'medium'},
  {...single,priority:'high'},
]
const onlySingles={...report,results:{entry:{...report.results.entry,groups:singleGroups,unassigned_ids:['E2']}}}

function go(hash='#/issues',hasTasks=true,discovery=report){
  history.replaceState(null,'',hash)
  const groups=discovery.results.entry.groups
  vi.mocked(api).mockImplementation(async (path)=>{
    if(path==='/tasks?kind=discovery')return hasTasks?[example]:[]
    if(path==='/discovery-tasks/d')return discovery
    if(path==='/discovery-tasks/preview')return {revision:'v',plan:{mode:'update',base_id:hasTasks?'d':null,affected:hasTasks?0:2,model_count:hasTasks?0:2,
      raw_count:hasTasks?0:2,diagnosis_count:hasTasks?3:0},activity:{},included:hasTasks?3:2}
    if(path==='/improvement-tasks/a')return advice
    if(path==='/quality/report')return {
      agents:[{key:'agenthash',name:'客服',count:3,versions:[{name:'',count:3}]}],agent:'agenthash',
      issues:hasTasks?groups.map(g=>({key:g.issue_key,label:g.label,count:g.member_ids.length,priority:g.priority,discovery_id:'d'})):[],
      current:{name:'未标注',agent_version:'',stats:hasTasks?{total:3,unknown:0,failed:3,succeeded:0}:{total:2,unknown:1,failed:1,succeeded:0},rows:hasTasks?samples.map(s=>({
        id:s.trace_id,job_id:s.job_id,eligible:true,outcome:'failed',notes:[],discovery_id:'d',
        issues:groups.filter(g=>g.member_ids.includes(s.id)).map(g=>({key:g.issue_key})),
      })):[
      {id:'pending',title:'待分析的订单',outcome:'failed',diagnosis:'pending',notes:[],issues:[]},
      {id:'check',outcome:'unknown',inspection_id:'inspection',notes:[],issues:[]}]}}
    if(path==='/model-configurations')return {items:[{id:'live',name:'m',model:'unit',is_default:true}]}
    if(path==='/improvement-tasks/preview')return {revision:'revision',discovery_id:'d',discovery_name:example.name,
      version:'issue-advice-v1',issues:[{key:first.issue_key,label:first.label,agent:'客服',count:2,priority:'high'}],
      total:2,failed:2,included:2,exclusions:{},agents:[{name:'客服',count:2,human:1}],records:samples.slice(0,2)}
    if(path==='/config')return {}
    throw Error('Unexpected request '+path)
  })
  render(<App/>)
}

it('starts directly from raw evidence and keeps inspection and diagnosis optional',async()=>{
  go('#/issues',false)
  expect(await screen.findByText('直接从轨迹发现共性问题')).toBeTruthy()
  expect(screen.getByRole('link',{name:'核对质检建议'}).getAttribute('href')).toContain('/inspections/inspection?trace=check')
  expect(screen.getByRole('button',{name:'新建轨迹诊断（1）'})).toBeTruthy()
  expect(screen.getByRole('link',{name:'查看质量看板'}).getAttribute('href')).toBe('#/quality?agent=agenthash&agent_version=')
  expect((await screen.findByRole('link',{name:'开始共性挖掘（2）'})).getAttribute('href')).toContain('agent=agenthash')
  const preview=vi.mocked(api).mock.calls.find(([path])=>path.endsWith('/preview'))
  expect(JSON.parse(String(preview?.[1]?.body))).toMatchObject({include_raw:true})
  expect(screen.queryByText('去标注版本')).toBeNull()
  expect(screen.queryByText('生成改进建议')).toBeNull()
  expect(post).not.toHaveBeenCalled()
})

const createPath='#/issues/new?agent=agenthash&agent_version=v1.0&mode=update'
it.each([
  {label:'开始共性挖掘',href:createPath,base_id:null,affected:1,activity:{}},
  {label:'更新共性问题',href:createPath,base_id:'d',affected:1,activity:{}},
  {label:'正在挖掘，查看进度',href:'#/issues/running',base_id:null,affected:1,activity:{active_id:'running'}},
  {label:'查看失败并重试',href:'#/issues/retry',base_id:null,affected:1,activity:{retry_id:'retry'}},
])('offers $label inside the discovery step using the same release preview as the header',async({label,href,base_id,affected,activity})=>{
  history.replaceState(null,'','#/issues')
  const version={name:'v1.0',count:1}
  vi.mocked(api).mockImplementation(async path=>{
    if(path==='/tasks?kind=discovery')return []
    if(path==='/quality/report')return {
      agents:[{key:'agenthash',name:'客服',count:1,versions:[version]}],agent:'agenthash',issues:[],
      current:{name:version.name,agent_version:version.name,stats:{total:1,unknown:0,failed:1,succeeded:0},
        rows:[{id:'t1',job_id:'j1',eligible:true,analysis:'未查证金额',outcome:'failed',issues:[],discovery_id:affected?null:base_id}]}}
    if(path==='/discovery-tasks/preview')return {plan:{base_id,mode:'update',affected,added:affected},activity,included:1}
    return {}
  })
  render(<App/>)
  const step=within((await screen.findByRole('heading',{name:'共性挖掘'})).parentElement!)
  expect((await step.findByRole('link',{name:label})).getAttribute('href')).toBe(href)
  const scope=within(screen.getByRole('region',{name:'问题范围'}))
  expect(scope.getAllByRole('combobox')).toHaveLength(2)
  expect(scope.queryByRole('link')).toBeNull()
  expect(scope.queryByText(/条业务失败|条有效诊断|条已挖掘|条失败未归组/)).toBeNull()
  if(label==='开始共性挖掘')expect(screen.getByRole('link',{name:'开始共性挖掘（1）'}).getAttribute('href')).toBe(href)
  expect(vi.mocked(api).mock.calls.filter(([path])=>path==='/discovery-tasks/preview')).toHaveLength(1)
  expect(post).not.toHaveBeenCalled()
})

const noIssues={...report,results:{entry:{...report.results.entry,groups:[]}}}

it('shows a completed empty release with a link to the discovery instead of the start guide',async()=>{
  go('#/issues',true,noIssues)
  expect(await screen.findByRole('heading',{name:'已完成挖掘，暂未发现可归组的问题'})).toBeTruthy()
  expect(screen.getByRole('link',{name:'查看挖掘记录'}).getAttribute('href')).toBe('#/issues/d')
  expect(screen.queryByRole('heading',{name:'共性挖掘'})).toBeNull()
  expect(screen.queryByText('按需补充证据')).toBeNull()
  expect(screen.queryByRole('tablist',{name:'问题分类'})).toBeNull()
  expect(vi.mocked(api).mock.calls.filter(([path])=>path==='/discovery-tasks/preview')).toHaveLength(1)
})

it('opens all traces from an empty saved discovery even with stale trace filters',async()=>{
  go('#/issues/d?filter=assigned&search=missing&page=2',true,noIssues)
  expect(await screen.findByRole('heading',{name:'本轮没有可展示的问题'})).toBeTruthy()
  expect(screen.queryByRole('tablist',{name:'问题分类'})).toBeNull()
  fireEvent.click(screen.getByRole('button',{name:'查看轨迹明细'}))
  expect(await screen.findByRole('tab',{name:'轨迹明细',selected:true})).toBeTruthy()
  expect(screen.getByText('样本 1')).toBeTruthy()
  expect(location.hash).toBe('#/issues/d?tab=traces')
})

it('keeps singleton evidence separate and uses the same durable key for both handoffs',async()=>{
  go()
  const detail=within(await screen.findByRole('region',{name:'问题详情'}))
  expect(detail.getByRole('heading',{name:first.label})).toBeTruthy()
  expect(detail.getByText(/两次回复均遗漏/)).toBeTruthy()
  expect(detail.getByText('诊断结论 2')).toBeTruthy()
  expect(detail.getByRole('link',{name:'查看步骤 #1'}).getAttribute('href')).toBe('#/issues/d/traces/t1?issue=issue-x')
  expect(detail.getByRole('link',{name:'跟踪问题'}).getAttribute('href')).toBe(trackIssue('d','issue-x','agenthash'))
  expect(detail.getByRole('link',{name:'生成改进建议'}).getAttribute('href')).toBe(adviceLink('d','issue-x'))
  expect(screen.getByText('共 1 个问题 · 每个问题按轨迹去重')).toBeTruthy()
  expect(screen.queryByText(single.label)).toBeNull()
  fireEvent.click(screen.getByRole('tab',{name:'单例问题（1个）'}))
  expect(await screen.findByRole('heading',{name:single.label})).toBeTruthy()
  expect(screen.queryByText('诊断结论 2')).toBeNull()
  expect(screen.getByText(/仅 1 条轨迹支持/)).toBeTruthy()
  fireEvent.click(screen.getByRole('tab',{name:/^共性问题/}))
  expect(await screen.findByRole('heading',{name:first.label})).toBeTruthy()
  expect(post).not.toHaveBeenCalled()
})

it.each(['#/issues','#/issues/d'])('does not open any singleton by default in %s',async hash=>{
  go(hash,true,onlySingles)
  expect(await screen.findByRole('heading',{name:'暂未发现共性问题'})).toBeTruthy()
  expect(screen.queryByRole('region',{name:'问题详情'})).toBeNull()
  expect(screen.queryByText(single.label)).toBeNull()
  if(hash==='#/issues'){
    expect(screen.queryByRole('button',{name:/未归组/})).toBeNull()
    expect(vi.mocked(api).mock.calls.some(([path])=>path==='/discovery-tasks/d')).toBe(false)
  }else expect(screen.getByRole('button',{name:'1 条未归组'})).toBeTruthy()
  expect(screen.getByRole('tab',{name:'共性问题（0个）',selected:true})).toBeTruthy()
  fireEvent.click(screen.getByRole('button',{name:'查看 2 个单例问题'}))
  expect(await screen.findByRole('heading',{name:single.label})).toBeTruthy()
  expect(screen.getByRole('tab',{name:'单例问题（2个）',selected:true})).toBe(document.activeElement)
  expect(screen.getByText('核对业务偏差与步骤原文').closest('details')?.open).toBe(false)
  fireEvent.change(screen.getByRole('combobox',{name:'问题优先级'}),{target:{value:'medium'}})
  expect(await screen.findByRole('heading',{name:first.label})).toBeTruthy()
  fireEvent.change(screen.getByRole('searchbox',{name:'搜索问题标题'}),{target:{value:'金额'}})
  expect(screen.getByText('没有符合筛选条件的单例问题')).toBeTruthy()
  expect(screen.queryByRole('region',{name:'问题详情'})).toBeNull()
  expect(screen.queryByRole('button',{name:/查看 .*个共性问题/})).toBeNull()
  fireEvent.click(screen.getByRole('button',{name:'清除筛选'}))
  expect(await screen.findByRole('heading',{name:single.label})).toBeTruthy()
  expect(document.activeElement).toBe(screen.getByRole('searchbox',{name:'搜索问题标题'}))
  fireEvent.click(screen.getByRole('tab',{name:/^共性问题/}))
  expect(screen.getByText('暂未发现共性问题')).toBeTruthy()
  expect(location.hash).not.toMatch(/view=|issue=|priority=|q=/)
  expect(post).not.toHaveBeenCalled()
})

it.each(['#/issues?issue=issue-y',discoveryLink('d','issue-y')])('honors a direct singleton link in %s',async hash=>{
  go(hash)
  expect(await screen.findByRole('heading',{name:single.label})).toBeTruthy()
  expect(screen.getByRole('tab',{name:'单例问题（1个）',selected:true})).toBeTruthy()
  expect(screen.getByRole('link',{name:'查看步骤 #3'}).getAttribute('href')).toContain('?issue=issue-y')
  fireEvent.click(screen.getByRole('tab',{name:/^共性问题/}))
  expect(await screen.findByRole('heading',{name:first.label})).toBeTruthy()
})

it('keeps search focused when the default release is pinned and still reloads on refresh',async()=>{
  go()
  const search=await screen.findByRole('searchbox',{name:'搜索问题标题'})
  const requests=()=>vi.mocked(api).mock.calls.filter(([path])=>path==='/quality/report')
  search.focus()
  fireEvent.change(search,{target:{value:'明'}})
  expect(location.hash).toContain('agent=agenthash&agent_version=')
  expect(document.activeElement).toBe(search)
  fireEvent.change(search,{target:{value:'明细'}})
  expect(await screen.findByRole('heading',{name:first.label})).toBeTruthy()
  expect(requests()).toHaveLength(1)
  fireEvent.click(screen.getByRole('button',{name:'刷新共性问题'}))
  await waitFor(()=>expect(requests()).toHaveLength(2))
  expect(JSON.parse(String(requests()[1][1]!.body))).toEqual({agent:'agenthash',agent_version:''})
})

it('pages both lists by selected issue, searches across pages and restores each tab independently',async()=>{
  const records:typeof samples=[]
  const groups=Array.from({length:23},(_,i)=>{
    const ids=Array.from({length:i===11?3:i<12?2:1},()=>{
      const n=records.length+1
      records.push({...samples[0],id:'E'+n,trace_id:'t'+n,job_id:'j'+n})
      return 'E'+n
    })
    return {...first,id:'G'+i,issue_key:'key-'+i,label:'订单 API 校验 '+i,member_ids:ids}
  })
  const count=records.length
  const snapshot={...report.snapshot,records,agents:[{...agent,samples:records,count}],total:count,failed:count,included:count}
  go(discoveryLink('d','key-10'),true,{...report,snapshot,results:{entry:{status:'completed',groups}}})
  const list=within(await screen.findByRole('region',{name:'问题列表'}))
  const click=(name:string)=>fireEvent.click(list.getByRole('button',{name}))
  const title=(n:number)=>screen.getByRole('heading',{name:groups[n].label})
  expect(title(10)).toBeTruthy()
  expect(list.getByText('2 / 2')).toBeTruthy()
  expect(list.getAllByRole('button',{name:/订单 API/})).toHaveLength(2)
  click('上一页')
  expect(list.getAllByRole('button',{name:/订单 API/})).toHaveLength(10)
  expect(title(11)).toBeTruthy()
  click('下一页')
  expect(title(9)).toBeTruthy()
  fireEvent.change(list.getByRole('searchbox'),{target:{value:' api 校验 11 '}})
  expect(title(11)).toBeTruthy()
  expect(list.queryByRole('navigation')).toBeNull()
  fireEvent.click(list.getByRole('tab',{name:'单例问题（11个）'}))
  expect(title(12)).toBeTruthy()
  click('下一页')
  expect(title(22)).toBeTruthy()
  fireEvent.click(list.getByRole('tab',{name:'共性问题（12个）'}))
  expect(list.getByRole<HTMLInputElement>('searchbox').value).toBe(' api 校验 11 ')
  expect(title(11)).toBeTruthy()
  fireEvent.change(list.getByRole('combobox',{name:'问题优先级'}),{target:{value:'low'}})
  expect(list.getByText('没有符合筛选条件的共性问题')).toBeTruthy()
  click('清除筛选')
  expect(list.getByText('1 / 2')).toBeTruthy()
  fireEvent.keyDown(list.getByRole('tab',{name:'共性问题（12个）'}),{key:'ArrowRight'})
  expect(title(22)).toBeTruthy()
  expect(list.getByText('2 / 2')).toBeTruthy()
  expect(post).not.toHaveBeenCalled()
})

it('ranks common issues by priority before reach, restores selection and isolates each Agent',async()=>{
  const more=[4,5,6].map(n=>({...samples[0],id:'E'+n,trace_id:'t'+n,job_id:'j'+n,title:'样本 '+n}))
  const widespread={...first,id:'G3',label:'多次漏查退货凭证',issue_key:'issue-z',
    member_ids:more.map(s=>s.id),priority:'medium'}
  const service={...agent,samples:[...samples.slice(0,2),...more],count:5}
  const billing={...agent,key:'billing',agent:{name:'财务'},samples:[samples[2]],count:1}
  const discovery={...report,snapshot:{...report.snapshot,agents:[service,billing],total:6,included:6,failed:6,
    records:[...samples,...more]},results:{
    entry:{status:'completed',groups:[first,widespread]},billing:{status:'completed',groups:[single]},
  }}
  go('#/issues/d',true,discovery)
  expect(await screen.findByRole('heading',{name:first.label})).toBeTruthy()
  expect(screen.getByText('共 2 个问题 · 每个问题按轨迹去重')).toBeTruthy()
  expect(screen.queryByText(single.label)).toBeNull()
  fireEvent.click(screen.getByRole('button',{name:/多次漏查退货凭证/}))
  fireEvent.click(screen.getByRole('tab',{name:'单例问题（1个）'}))
  expect(screen.getByRole('heading',{name:single.label})).toBeTruthy()
  fireEvent.click(screen.getByRole('tab',{name:/^共性问题/}))
  expect(screen.getByRole('heading',{name:widespread.label})).toBeTruthy()
  const select=screen.getByRole('combobox',{name:'按 Agent 筛选问题'})
  fireEvent.change(select,{target:{value:'billing'}})
  expect(screen.getByText('暂未发现共性问题')).toBeTruthy()
  fireEvent.click(screen.getByRole('tab',{name:'单例问题（1个）'}))
  fireEvent.change(screen.getByRole('searchbox'),{target:{value:'金额'}})
  fireEvent.change(select,{target:{value:'entry'}})
  expect(screen.getByRole('tab',{name:'单例问题（0个）'})).toBeTruthy()
  expect(screen.getByRole('heading',{name:first.label})).toBeTruthy()
  fireEvent.click(screen.getByRole('tab',{name:'单例问题（0个）'}))
  expect(screen.getByRole('heading',{name:'暂无单例问题'})).toBeTruthy()
  fireEvent.click(screen.getByRole('button',{name:'查看 2 个共性问题'}))
  expect(screen.getByRole('tab',{name:'共性问题（2个）',selected:true})).toBeTruthy()
  expect(location.hash).not.toMatch(/view=|issue=|priority=|q=|common=/)
})

it('creates advice using only the server-owned groups, never taking trace IDs from a link',async()=>{
  go(adviceLink('d','issue-x'))
  await screen.findByRole('link',{name:first.label})
  const request=vi.mocked(api).mock.calls.find(([path])=>path.endsWith('/preview'))!
  expect(JSON.parse(String(request[1]!.body))).toEqual({discovery_id:'d',issue_keys:['issue-x']})
  expect(screen.queryByText('从轨迹库重新选择')).toBeNull()
  expect(post).not.toHaveBeenCalled()
  vi.mocked(post).mockResolvedValue({id:'a'})
  fireEvent.click(screen.getByRole('button',{name:'创建并生成建议'}))
  await waitFor(()=>expect(post).toHaveBeenCalledWith('/improvement-tasks',expect.objectContaining({
    discovery_id:'d',issue_keys:['issue-x'],revision:'revision',start:true,
  })))
  expect(vi.mocked(post).mock.calls[0][1]).not.toHaveProperty('trace_ids')
})

it('advice retains its original issue and tracking entry even for a singleton',async()=>{
  go('#/tasks/improvements/a?issue=issue-y')
  await screen.findByText('校验回执')
  expect(screen.getByRole('link',{name:'查看单例'}).getAttribute('href')).toBe(discoveryLink('d','issue-y'))
  expect(screen.getAllByRole('link',{name:'跟踪这组问题'})[1].getAttribute('href')).toBe(trackIssue('d','issue-y','agenthash'))
  expect(screen.getByText(/引用原文 3/)).toBeTruthy()
})

it('distinguishes a saved task without a recommendation from a usable recommendation',()=>{
  const task={id:'a',name:'结果',status:'completed'}
  expect(adviceTitle({...task,suggested:false})).toBe('查看改进建议任务')
  expect(adviceTitle({...task,suggested:true})).toBe('查看改进建议')
  expect(adviceTitle({...task,status:'draft',suggested:false})).toBe('查看建议草稿')
})

it('offers a bounded regroup from the current release without submitting any traces',async()=>{
  go()
  await screen.findByText('已是最新')
  fireEvent.click(screen.getByRole('button',{name:'更多挖掘操作'}))
  expect(screen.getByRole('link',{name:'全量重建'}).getAttribute('href')).toContain('mode=rebuild')
  fireEvent.click(screen.getByRole('button',{name:'局部重新归组'}))
  const modal=within(screen.getByRole('dialog',{name:'局部重新归组'}))
  fireEvent.click(modal.getByRole('checkbox',{name:/回复未查证金额/}))
  fireEvent.click(modal.getByRole('checkbox',{name:/读取明细只看首项/}))
  expect(modal.getByText('已选 2 组，共 3 条轨迹')).toBeTruthy()
  expect(modal.getByRole('link',{name:'核对分析范围'}).getAttribute('href')).toBe(
    '#/issues/new?agent=agenthash&agent_version=&mode=regroup&issue=issue-y&issue=issue-x')
  expect(post).not.toHaveBeenCalled()
})

it('resolves a diagnosis task to one explicit release and submits the entire version',async()=>{
  history.replaceState(null,'','#/issues/new?task=origin')
  vi.mocked(api).mockImplementation(async path=>{
    if(path==='/discovery-tasks/options?task=origin')return [{key:'a',name:'客服',versions:[{name:'v1'},{name:'v2'}]}]
    if(path==='/model-configurations')return {items:[{id:'model',is_default:true,name:'A',model:'m'}]}
    if(path==='/discovery-tasks/preview')return {...report.snapshot,revision:'token',
      records:samples.map((r,i)=>({...r,handling:i===2?'added':'retained'})),agents:[{name:'客服',key:'a',count:3,human:1}],
      plan:{base_id:'prev',mode:'update',affected:1,model_count:1,added:1,retained:2},activity:{}}
    if(path==='/discovery-tasks/d')return report
    if(path==='/tasks?kind=discovery')return []
    return {}
  })
  vi.mocked(post).mockResolvedValue({id:'d'})
  render(<App/>)
  const version=await screen.findByRole<HTMLSelectElement>('combobox',{name:'Agent 版本'})
  expect(screen.queryByText('选择轨迹')).toBeNull()
  expect(vi.mocked(api).mock.calls.some(([path])=>path.endsWith('/preview'))).toBe(false)
  fireEvent.change(version,{target:{value:'vv2'}})
  const submit=await screen.findByRole<HTMLButtonElement>('button',{name:'更新共性问题'})
  await waitFor(()=>expect(submit.disabled).toBe(false))
  expect(screen.getByText('交给模型判断').nextElementSibling?.textContent).toBe('1 条')
  fireEvent.click(screen.getByRole('button',{name:'轨迹明细'}))
  fireEvent.change(screen.getByRole('combobox',{name:'按分析范围筛选'}),{target:{value:'added'}})
  expect(screen.getByText('样本 3')).toBeTruthy()
  expect(screen.queryByText('样本 1')).toBeNull()
  fireEvent.click(submit)
  await waitFor(()=>expect(post).toHaveBeenCalledWith('/discovery-tasks',expect.objectContaining({
    agent:'a',agent_version:'v2',mode:'update',revision:'token',start:true,include_raw:true,
  })))
  const body=vi.mocked(post).mock.calls[0][1]
  expect(body).not.toHaveProperty('trace_ids')
  expect(body).not.toHaveProperty('source_task_id')
})

it('requires reviewing the diff and sending the expected publication before switching',async()=>{
  const publication={state:'candidate',current_id:'previous',compare_id:'previous',applicable:true,
    diff:{unassigned_before:1,unassigned_after:0,issues:[
      {key:'issue-x',label:first.label,kind:'promoted',before:1,after:2,added:['样本 2'],removed:[],changed:[]},
    ]}}
  const pending={...report,publication}
  go('#/issues/d',true,pending)
  const review=await screen.findByRole('button',{name:'核对差异并发布（1）'})
  expect(screen.queryByRole('link',{name:'生成改进建议'})).toBeNull()
  fireEvent.click(review)
  expect(screen.getByText('单例升为共性')).toBeTruthy()
  expect(post).not.toHaveBeenCalled()
  fireEvent.click(screen.getByRole('button',{name:'确认发布'}))
  expect(post).toHaveBeenCalledWith('/discovery-tasks/d/publish',{current_id:'previous'})
})


it('keeps the start journey when only unverified call matches exist',async()=>{
  history.replaceState(null,'','#/issues')
  const rows=['a','b'].map(id=>({id,title:id,summary:'',goal:'',outcome:'failed',issues:[],job_id:null}))
  const members=rows.map(r=>({id:r.id,count:1,events:[{step:0,span_id:'call'}]}))
  vi.mocked(api).mockImplementation(async path=>{
    if(path==='/tasks?kind=discovery')return []
    if(path==='/quality/report')return {agent:'agenthash',agents:[{key:'agenthash',name:'客服',count:2,versions:[{name:'A',count:2}]}],
      current:{name:'A',agent_version:'A',stats:{total:2,unknown:0,failed:2,succeeded:0},rows},issues:[],
      signals:[{key:'event-1',op:'工具',label:'空返回',current:{count:2,exposed:2,calls:2,recovered:0,
        failed:2,succeeded:0,unknown:0,exposed_failed:2,exposed_succeeded:0,failure_rate:100,members}}]}
    return {}
  })
  render(<App/>)
  expect(await screen.findByRole('heading',{name:'直接从轨迹发现共性问题'})).toBeTruthy()
  expect(screen.queryByRole('tab',{name:/重复现象/})).toBeNull()
  expect(screen.queryByText('跟踪复现')).toBeNull()
  expect(screen.queryByText('调用对照')).toBeNull()
})

it('shows call comparisons only on the matching issue and links the original step',async()=>{
  const evidence={op:'工具 · 搜索',label:'超时',members:[{ref:'E1',step:4,calls:1,concurrent:0,recovered:0}],
    version:{count:3,exposed:5,calls:9,failed:1,succeeded:1,unknown:1,recovered:1}}
  const data={...report,results:{entry:{...report.results.entry,groups:[{...first,call_evidence:[evidence]},single]}}}
  go('#/issues/d?issue=issue-x',true,data as unknown as typeof report)
  const detail=within(await screen.findByRole('region',{name:'调用对照'}))
  expect(within(screen.getByRole('tablist',{name:'问题分类'})).getAllByRole('tab')).toHaveLength(2)
  fireEvent.click(detail.getByText('工具 · 搜索 · 超时'))
  expect(detail.getByText('本问题内 1 条轨迹有对应调用')).toBeTruthy()
  expect(detail.getByText(/同版本有 5 条轨迹/)).toBeTruthy()
  expect(detail.getByText(/其余 2 条命中轨迹只作对照/)).toBeTruthy()
  expect(detail.getByRole('link',{name:/原始步骤 #4/}).getAttribute('href')).toBe('#/library/t1?step=4&original=1')
  fireEvent.click(screen.getByRole('tab',{name:/单例/}))
  await waitFor(()=>expect(screen.queryByRole('region',{name:'调用对照'})).toBeNull())
})

it('counts raw observations once per execution and links each problem back to its own step',async()=>{
  const rows=[{...samples[0],job_id:null,source:'raw',outcome:'succeeded',observations:2,window_count:6},
    {...samples[1],job_id:null,source:'raw',outcome:'unknown',observations:0}]
  const raw=[rows[0],{...rows[0],id:'E3',step:9,summary:'第二个问题'}]
  const data={...report,available_jobs:[],snapshot:{...report.snapshot,total:2,included:2,failed:0,
    records:rows,agents:[{...agent,count:2,samples:raw}]},
    results:{entry:{status:'completed',groups:[{...first,member_ids:['E1']},{...single,
      individual_check:{reason:'同一动作的输入和返回不一致'}}]}}}
  go('#/issues/d?issue=issue-y',true,data as unknown as typeof report)
  const detail=within(await screen.findByRole('region',{name:'问题详情'}))
  expect(detail.getByText('原始轨迹')).toBeTruthy()
  expect(detail.getByText(/第二个问题/)).toBeTruthy()
  expect(detail.getByText(/同一动作的输入和返回不一致/)).toBeTruthy()
  expect(detail.getByRole('link',{name:'查看步骤 #9'}).getAttribute('href')).toBe('#/library/t1?step=9&original=1')
  expect(screen.getByRole('button',{name:'1 条已归组'})).toBeTruthy()
  expect(screen.getByRole('button',{name:'1 条未发现问题'})).toBeTruthy()
  fireEvent.click(screen.getByRole('button',{name:'1 条已归组'}))
  expect(screen.getByText('读取明细只看首项、回复未查证金额')).toBeTruthy()
  expect(screen.getByText('原文分 6 段分析 · 按一条轨迹计数')).toBeTruthy()
  expect(screen.queryByText('样本 2')).toBeNull()
})

it('keeps the primary diagnosis and supplementary citations on the same execution',async()=>{
  const proof={reason:'操作输入与回执不符'}
  const extra={...samples[0],source:'raw',job_id:null,id:'E3',step:7,summary:'后续写入偏差',supplement_check:proof}
  const rows=[{...samples[0],supplement:true,observations:1,review_reasons:[{code:'different',message:'主诊断存在分歧'}]},
    {...samples[1],supplement:true,observations:0,fusion:[{relation:'same',step:8,reason:'诊断已覆盖',quote:'相同操作'}]}]
  const data={...report,snapshot:{...report.snapshot,total:2,included:2,failed:2,
    records:rows,agents:[{...agent,count:2,samples:[...samples.slice(0,2),extra]}]},
    results:{entry:{status:'completed',groups:[first,{...single,individual_check:proof}]}}}
  go('#/issues/d?issue=issue-y',true,data as unknown as typeof report)
  const detail=within(await screen.findByRole('region',{name:'问题详情'}))
  expect(detail.getByText('原文补充')).toBeTruthy()
  expect(detail.queryByText(/主诊断存在分歧/)).toBeNull()
  expect(detail.getByRole('link',{name:'查看诊断步骤 #1'}).getAttribute('href')).toBe('#/issues/d/traces/t1?issue=issue-y')
  expect(detail.getByRole('link',{name:'查看步骤 #7'}).getAttribute('href')).toBe('#/library/t1?step=7&original=1')
  expect(screen.queryByRole('button',{name:'1 条未发现问题'})).toBeNull()
  fireEvent.click(screen.getByRole('button',{name:'2 条已归组'}))
  expect(screen.getByText('原文补充 1 个独立行为')).toBeTruthy()
  expect(screen.getByText('原文未发现其他独立问题')).toBeTruthy()
  expect(screen.getByText('步骤 #8 · 与诊断相同')).toBeTruthy()
  expect(screen.getByText('定位原始步骤 #8').getAttribute('href')).toBe('#/library/t2?step=8&original=1')
})
