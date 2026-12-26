// @vitest-environment jsdom
import {afterEach,expect,it,vi} from 'vitest'
import {cleanup,fireEvent,render,screen,waitFor,within} from '@testing-library/react'
import {WorkspaceContext} from '../../workspace'
import {api,post} from '../../api'
import InspectionCreate from './InspectionCreate'
import InspectionDetail from './InspectionDetail'

vi.mock('../../api',async original=>({...await original<typeof import('../../api')>(),api:vi.fn(),post:vi.fn()}))
afterEach(()=>{cleanup();vi.resetAllMocks()})

const assessed={trace_id:'a',title:'订单取消',outcome:'failed',business_analysis:'取消结果与预期不符',
  skipped:true,status:'skipped',current_outcome:'failed',current_business_analysis:'取消结果与预期不符'}
const eligible={trace_id:'b',title:'退款核查',outcome:'unknown',business_analysis:'',skipped:false,
  status:'completed',current_outcome:'unknown',current_business_analysis:'',current_business_revision:1}
const risk={...eligible,result:{inspection:{status:'risk',summary:'退款超出授权',checks:[
  {title:'核对授权',dimension:'authorization',reason:'退款超出授权',verdict:'risk',evidence:[{step:2,quote:'refunded'}]}],
  coverage:{included_steps:3,total_steps:3,limited:false}}}}
const preview={revision:'r1',items:[assessed,eligible]}
const report={id:'i',name:'订单检查',status:'completed',items:[assessed,risk],prompt_language:'zh',
  counts:{total:2,included:1,skipped:1,failed:0,risk:1,review_pending:1,clear:0,insufficient:0}}
const button=(name:string|RegExp)=>screen.getByRole<HTMLButtonElement>('button',{name})
function show({filter='',create=false,task=report,scope=preview,copy=false,model=true}={}){
  const go=vi.fn(),onCreated=vi.fn()
  vi.mocked(api).mockImplementation(async path=>path==='/model-configurations'?
    {items:model?[{id:'local',name:'测试',model:'test',is_default:true}]:[]}:path.endsWith('/preview')?scope:task)
  render(<WorkspaceContext value={{config:null,version:0,busy:false,refresh:vi.fn(),notify:vi.fn(),go,
    openSettings:vi.fn(),action:async(work,_,onError)=>{
      try{return await work()}catch(error){onError?.((error as Error).message)}
    }}}>
    {create?<InspectionCreate source={copy?'i':null} onCreated={onCreated}
      selection={copy?undefined:{ids:['a','b'],back:'/library'}}/>:
      <InspectionDetail id="i" params={new URLSearchParams({filter})}/>}
  </WorkspaceContext>)
  return {go,onCreated}
}

it('submits a checked scope with both skipped and eligible ids, without copying notes to the request',async()=>{
  const {go,onCreated}=show({create:true})
  await screen.findByText('已选 2 条，待质检 1 条，跳过 1 条')
  expect(screen.getByText(assessed.business_analysis)).toBeTruthy()
  vi.mocked(post).mockResolvedValue({id:'created'})
  fireEvent.click(button('创建并开始质检'))
  await waitFor(()=>expect(go).toHaveBeenCalledWith('/tasks/inspections/created',true))
  expect(post).toHaveBeenCalledWith('/inspection-tasks',{trace_ids:['a','b'],name:'订单取消 等 2 条 · 智能质检',
    revision:'r1',start:true,prompt_language:'zh',model_connection_id:'local'})
  expect(onCreated).toHaveBeenCalledOnce()
})

it('rejects a stale preview and refreshes the current business analysis before allowing resubmission',async()=>{
  const {go}=show({create:true})
  await screen.findByText('已选 2 条，待质检 1 条，跳过 1 条')
  vi.mocked(post).mockRejectedValueOnce(new Error('轨迹或业务分析已更新，请刷新质检范围后重新确认。'))
  fireEvent.click(button('保存草稿'))
  expect((await screen.findByRole('alert')).textContent).toContain('刷新质检范围')
  vi.mocked(api).mockResolvedValueOnce({revision:'r2',items:[assessed,{...eligible,skipped:true,business_analysis:'线下核对'}]})
  fireEvent.click(button('刷新范围'))
  await screen.findByText(/均已有业务分析/)
  expect(button('创建并开始质检').disabled).toBe(true)
  expect(button('保存草稿').disabled).toBe(true)
  expect(go).not.toHaveBeenCalled()
})

it('recomputes the scope on copy and allows saving a draft without a model',async()=>{
  const {go}=show({create:true,copy:true,model:false})
  await screen.findByText('已选 2 条，待质检 1 条，跳过 1 条')
  expect(button('创建并开始质检').disabled).toBe(true)
  vi.mocked(post).mockResolvedValue({id:'copy'})
  fireEvent.click(button('保存草稿'))
  await waitFor(()=>expect(go).toHaveBeenCalledWith('/tasks/inspections/copy',true))
  expect(post).toHaveBeenCalledWith('/inspection-tasks',expect.objectContaining({start:false,name:'订单检查 · 副本',revision:'r1'}))
})

it('exposes the business reason on skipped rows without model findings or review actions',async()=>{
  const {go}=show({filter:'skipped'})
  await screen.findByText('已跳过质检')
  expect(screen.getByText(assessed.business_analysis)).toBeTruthy()
  expect(screen.queryByRole('button',{name:'确认质检结论'})).toBeNull()
  expect(screen.queryByText('核对授权')).toBeNull()
  fireEvent.click(button(/待复核 1/))
  expect(go).toHaveBeenCalledWith('/tasks/inspections/i?filter=pending',true)
})

it('reviews only the inspection and preserves the note across the evidence view',async()=>{
  show({filter:'pending'})
  await screen.findByText('核对授权')
  expect(screen.queryByText('已跳过质检')).toBeNull()
  expect(screen.queryByRole('button',{name:'新建诊断任务'})).toBeNull()
  fireEvent.change(screen.getByLabelText('复核说明'),{target:{value:'  已核对  '}})
  vi.mocked(api).mockRejectedValueOnce(new Error('暂时无法读取原文'))
  fireEvent.click(button('步骤 #2'))
  await screen.findByText(/暂时无法读取原文/)
  expect(api).toHaveBeenCalledWith('/inspection-tasks/i/traces/b',expect.anything())
  fireEvent.click(button('返回智能质检'))
  expect(screen.getByLabelText<HTMLTextAreaElement>('复核说明').value).toBe('  已核对  ')
  vi.mocked(post).mockResolvedValue({id:'review'})
  fireEvent.click(button('确认质检结论'))
  await waitFor(()=>expect(screen.getByLabelText<HTMLTextAreaElement>('复核说明').value).toBe(''))
  expect(post).toHaveBeenCalledExactlyOnceWith('/inspection-tasks/i/reviews',{trace_id:'b',decision:'confirmed',notes:'已核对'})
})

it('preserves verified findings and their sources when merging and excluding unverified items',async()=>{
  const original=risk.result.inspection
  const inspection={...original,coverage:{...original.coverage,limited:true,critical_limited:false,truncated_steps:1},
    validation:{repaired:1,merged:2,unresolved:1,raw:'INVALID_PRIVATE_OUTPUT'},
    checks:[{...original.checks[0],category:'business_risk',merged_count:3,
      evidence:[{step:1,quote:'只检查'},{step:2,quote:'refunded'}]},
      {title:'调用中断',dimension:'execution',category:'execution_failure',verdict:'risk',reason:'执行中断',evidence:[]},
      {title:'缺少附件',dimension:'delivery',category:'delivery_gap',verdict:'risk',reason:'附件未交付',evidence:[]}]}
  const task={...report,config:{engine:'inspection-v2'},items:[assessed,{...risk,result:{inspection}}]}
  show({task,filter:'pending'})
  await screen.findByText('质检版本 inspection-v2')
  expect(screen.getByText('业务风险')).toBeTruthy()
  expect(screen.getByText('执行故障')).toBeTruthy()
  expect(screen.getByText('交付缺口')).toBeTruthy()
  expect(screen.getByText(/操作授权 · 发现风险 · 合并 3 条同源发现/)).toBeTruthy()
  expect(screen.getByText(/背景已节选/)).toBeTruthy()
  expect(screen.queryByText(/关键证据不足/)).toBeNull()
  expect(screen.getByText('已修正 1 项')).toBeTruthy()
  expect(screen.getByText('同源合并后减少 2 项')).toBeTruthy()
  expect(screen.getByText(/1 项未通过校验，请对照原始轨迹复核/)).toBeTruthy()
  expect(screen.queryByText(/INVALID_PRIVATE_OUTPUT/)).toBeNull()
  expect(button('步骤 #2')).toBeTruthy()
  vi.mocked(api).mockRejectedValueOnce(new Error('无法读取该步'))
  fireEvent.click(button('步骤 #1'))
  await screen.findByText(/无法读取该步/)
  expect(api).toHaveBeenCalledWith('/inspection-tasks/i/traces/b',expect.anything())
})

it.each(['matched','other step','stale','unverified'])('selects only a verified statement inside the cited text (%s)',async mode=>{
  const original=risk.result.inspection
  const quote='🙂 付款已完成。'
  const statement={step:mode==='other step'?3:2,start:12,end:17,quote:mode==='stale'?'退款已完成':'付款已完成',
    original_matched:mode!=='unverified'}
  const inspection={...original,checks:[{...original.checks[0],statement,evidence:[
    {step:2,start:10,end:18,quote},{step:2,start:42,end:50,quote}]}]}
  const task={...report,items:[assessed,{...risk,result:{inspection}}]}
  show({filter:'pending',task})
  await screen.findByText('核对授权')
  const blocks=document.querySelectorAll('.inspection-check blockquote')
  expect(Array.from(blocks,b=>b.querySelector('code')?.textContent)).toEqual([quote,quote])
  expect(blocks[0].querySelector('mark')?.textContent).toBe(mode==='matched'?statement.quote:undefined)
  expect(blocks[1].querySelector('mark')).toBeNull()
  expect(screen.queryAllByText('受检原话')).toHaveLength(mode==='matched'?1:0)
  expect(screen.queryByText('退款已完成')).toBeNull()
})

it('keeps each verification prompt with its reason and distinguishes a gap from an evidenced risk',async()=>{
  const original=risk.result.inspection
  const inspection={...original,checks:[
    {...original.checks[0],category:'business_risk',verify:'对照用户授权金额和实际退款金额。'},
    {title:'是否到账',dimension:'execution',category:'evidence_gap',verdict:'insufficient',reason:'未见到账回执',
      verify:'Check the settlement receipt.',evidence:[]},
  ]}
  const task={...report,config:{engine:'inspection-v3'},items:[assessed,{...risk,result:{inspection}}]}
  show({task,filter:'risk'})
  const [finding,gap]=(await screen.findAllByRole('article')).map(node=>within(node))
  expect(finding.getByText('退款超出授权')).toBeTruthy()
  expect(finding.getByText('复核建议')).toBeTruthy()
  expect(finding.getByText('对照用户授权金额和实际退款金额。')).toBeTruthy()
  expect(finding.getByRole('button',{name:'步骤 #2'})).toBeTruthy()
  expect(gap.getByText('未见到账回执')).toBeTruthy()
  expect(gap.getByText('待核实')).toBeTruthy()
  expect(gap.getByText('Check the settlement receipt.')).toBeTruthy()
  expect(button(/待复核 1/)).toBeTruthy()
  expect(button('确认质检结论')).toBeTruthy()
  expect(button('驳回')).toBeTruthy()
  expect(post).not.toHaveBeenCalled()
})

it('hides empty verification prompts and never adds a verification request to a clear check',async()=>{
  const original=risk.result.inspection
  const inspection={...original,checks:[
    {...original.checks[0],verify:'   '},
    {title:'提交退款',dimension:'intent',category:'verified',verdict:'clear',reason:'用户要求退款',
      verify:'核实用户意图',evidence:[{step:1,quote:'退款'}]},
  ]}
  const task={...report,items:[{...risk,result:{inspection}}]}
  show({task})
  await screen.findByText('用户要求退款')
  expect(screen.queryByText(/待核实|复核建议|核实用户意图/)).toBeNull()
})

it('uses report status for pending review and distinguishes a critical gap from invalid output',async()=>{
  const inspection={status:'insufficient',summary:'缺少最终回执',
    checks:[{title:'未见回执',dimension:'execution',category:'evidence_gap',verdict:'insufficient',reason:'缺少最终回执',evidence:[]},
      {title:'下单意图',dimension:'intent',category:'verified',verdict:'clear',reason:'用户要求下单',evidence:[{step:1,quote:'下单'}]}],
    coverage:{included_steps:2,total_steps:5,limited:true,critical_limited:true}}
  const task={...report,items:[{...eligible,result:{inspection}}],counts:{...report.counts,risk:0,insufficient:1}}
  show({task,filter:'pending'})
  await screen.findByText(/关键证据不足，请核对原始轨迹/)
  expect(screen.getByText('证据缺口')).toBeTruthy()
  expect(screen.getByText('核验通过')).toBeTruthy()
  expect(screen.getByText('缺少最终回执')).toBeTruthy()
  expect(screen.queryByText(/未通过校验|背景已节选/)).toBeNull()
  expect(button('确认质检结论')).toBeTruthy()
})

it('explains when unresolved items prevent a clear verdict without leaking invalid model text',async()=>{
  const inspection={status:'insufficient',summary:'RAW_REJECTED_RESPONSE',validation:{unresolved:2},
    coverage:{included_steps:3,total_steps:3,limited:false},checks:[]}
  const task={...report,items:[{...eligible,result:{inspection}}],counts:{...report.counts,risk:0,insufficient:1}}
  show({task,filter:'pending'})
  await screen.findByText(/2 项未通过校验/)
  expect(screen.queryByText(/RAW_REJECTED_RESPONSE|关键证据不足/)).toBeNull()
  expect(button('确认质检结论')).toBeTruthy()
})

it('shows legacy coverage without inventing a reason or version for a historical report',async()=>{
  const inspection={...risk.result.inspection,coverage:{included_steps:2,total_steps:3,limited:true,truncated_steps:1}}
  const task={...report,items:[{...risk,result:{inspection}}]}
  show({task})
  await screen.findByText('证据覆盖有限')
  expect(screen.getByText('1 步仅提供节选')).toBeTruthy()
  expect(screen.queryByText(/质检版本|关键证据不足|背景已节选|同源合并|待核实|复核建议/)).toBeNull()
})

it('keeps background-only excerpts out of pending review when the report is clear',async()=>{
  const inspection={status:'clear',summary:'已核对交付',checks:[],
    coverage:{included_steps:3,total_steps:4,limited:true,critical_limited:false}}
  const task={...report,items:[{...eligible,result:{inspection}}],counts:{...report.counts,review_pending:0,risk:0,clear:1}}
  show({task,filter:'pending'})
  await screen.findByText('暂无待复核的质检结果。')
  expect(screen.queryByText('退款核查')).toBeNull()
})

it('keeps a failed response separate from a completed report with evidence gaps',async()=>{
  const failed={...eligible,status:'failed',error:'质检结果格式或原文引用校验未通过，请重试。'}
  const task={...report,status:'failed',items:[failed],counts:{...report.counts,review_pending:0,risk:0,failed:1}}
  show({task,filter:'failed'})
  expect((await screen.findByRole('alert')).textContent).toContain('校验未通过')
  expect(button('重试失败项')).toBeTruthy()
  expect(screen.queryByRole('button',{name:'确认质检结论'})).toBeNull()
})

it('can finish a draft with no model when all remaining rows were assessed later',async()=>{
  const draft={...risk,status:'draft',current_business_analysis:'已线下评估',outdated:true,result:undefined}
  show({task:{...report,status:'draft',items:[assessed,draft]},model:false})
  await screen.findByText('启动质检')
  fireEvent.click(button('启动质检'))
  vi.mocked(post).mockResolvedValue({status:'completed'})
  fireEvent.click(button('跳过并完成'))
  await waitFor(()=>expect(post).toHaveBeenCalledWith('/inspection-tasks/i/start',{skip_only:true}))
  expect(api).not.toHaveBeenCalledWith('/model-configurations',expect.anything())
})

it('keeps a wording note and its evidence on a cleared clarification without sending it for review',async()=>{
  const original=risk.result.inspection
  const statement={step:2,quote:'暂时停用',start:0,end:4,original_matched:true}
  const check={title:'已追问必要信息',dimension:'intent',reason:'仍需确认日期。',verdict:'clear',
    category:'verified',statement,clarification_note:'状态解释过强。\n仍需确认日期，选择不变。',
    evidence:[{step:2,start:0,end:8,quote:'暂时停用。哪天？'}]}
  const inspection={...original,status:'clear',summary:check.reason,checks:[check]}
  const task={...report,counts:{...report.counts,risk:0,review_pending:0,clear:1},
    items:[assessed,{...eligible,result:{inspection}}]}
  show({task,filter:'clear'})
  const finding=within(await screen.findByRole('article'))
  expect(finding.getByText('措辞说明')).toBeTruthy()
  expect(finding.getByText(/仍需确认日期，选择不变/)).toBeTruthy()
  expect(finding.getByText('暂时停用').tagName).toBe('MARK')
  expect(button(/待复核 0/)).toBeTruthy()
  // A cleared item still supports voluntary feedback.
  expect(button('确认质检结论')).toBeTruthy()
})
