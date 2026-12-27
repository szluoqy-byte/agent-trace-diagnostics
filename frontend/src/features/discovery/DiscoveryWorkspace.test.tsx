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

function go(hash='#/issues',hasTasks=true){
  history.replaceState(null,'',hash)
  vi.mocked(api).mockImplementation(async (path)=>{
    if(path==='/tasks?kind=discovery')return hasTasks?[{...example,repeated:1,singletons:1}]:[]
    if(path==='/discovery-tasks/d')return report
    if(path==='/improvement-tasks/a')return advice
    if(path==='/quality/report')return {
      agents:[{key:'agenthash',name:'客服',count:3,versions:[{name:'',count:3}]}],agent:'agenthash',
      issues:hasTasks?[{key:first.issue_key,label:first.label,count:2,priority:'high',discovery_id:'d'},
        {key:single.issue_key,label:single.label,count:1,priority:'high',discovery_id:'d'}]:[],
      current:{name:'未标注',agent_version:'',stats:hasTasks?{total:3,unknown:0,failed:3,succeeded:0}:{total:2,unknown:1,failed:1,succeeded:0},rows:hasTasks?samples.map((s,i)=>({
        id:s.trace_id,job_id:s.job_id,eligible:true,outcome:'failed',notes:[],issues:[{key:i===2?single.issue_key:first.issue_key}],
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

it('starts with the business and diagnosis handoff and never makes up problems from inspection signals',async()=>{
  go('#/issues',false)
  expect(await screen.findByText('还没有可归组的失败诊断')).toBeTruthy()
  expect(screen.getByRole('link',{name:'核对质检建议'}).getAttribute('href')).toContain('/inspections/inspection?trace=check')
  expect(screen.getByRole('button',{name:'新建轨迹诊断（1）'})).toBeTruthy()
  fireEvent.click(screen.getByRole('button',{name:'1 条失败未归组'}))
  expect(screen.getByText('还没有可用的失败诊断。')).toBeTruthy()
  expect(screen.getByText('待分析的订单')).toBeTruthy()
  fireEvent.click(screen.getByRole('button',{name:'返回问题列表'}))
  expect(screen.queryByText('生成改进建议')).toBeNull()
  expect(post).not.toHaveBeenCalled()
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
  fireEvent.click(screen.getByRole('button',{name:'单例 1'}))
  expect(await screen.findByRole('heading',{name:single.label})).toBeTruthy()
  expect(screen.queryByText('诊断结论 2')).toBeNull()
  expect(screen.getByText(/只有一条证据/)).toBeTruthy()
  expect(post).not.toHaveBeenCalled()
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
