// @vitest-environment jsdom
import {afterEach,expect,it,vi} from 'vitest'
import {cleanup,fireEvent,render,screen,waitFor,within} from '@testing-library/react'
import {api,post,put} from '../../api'
import App from '../../App'
import AttributionCheck from '../diagnosis/AttributionCheck'
import {change,contrastCases,pairedRows,reportMarkdown,summaryText,verification,type VersionView,type RecordRow,type TrackingReport} from './quality'
import {nextWork} from './TrackingTables'

vi.mock('../../api',async original=>({...await original<typeof import('../../api')>(),api:vi.fn(),post:vi.fn(),put:vi.fn()}))
afterEach(()=>{cleanup();history.replaceState(null,'','#/library');vi.resetAllMocks()})

function row(id:string,outcome:RecordRow['outcome'],options:Partial<RecordRow>={}):RecordRow{
  return {id,title:'文件 '+id,goal:'核对退款金额 '+id,outcome,agent:'agent-a',agent_name:'客服',analysis:'',actual:'',
    finding:'金额待确认',missing:'',suggestion:'failed',conflict:false,adopted:false,inspection_id:'inspection',
    job_id:null,summary:'',category:'',layer:null,notes:[],issues:[],decision:null,step:null,eligible:false,
    conclusion_source:'诊断建议',covered:true,metrics:{},...options}
}
function version(id:string,rows:RecordRow[]):VersionView{
  const failed=rows.filter(r=>r.outcome==='failed').length
  const succeeded=rows.filter(r=>r.outcome==='succeeded').length
  const absent={value:null,count:0}
  return {agent_version:id,name:id,rows:rows.map(r=>({...r,agent_version:id})),stats:{total:rows.length,unknown:rows.length-succeeded-failed,
      failed,succeeded,success_rate:succeeded+failed?100*succeeded/(succeeded+failed):null,covered:rows.length,
      suggestions:{failed:1},metrics:{duration_ms:absent,tools:absent,tokens:absent,efficiency:absent,recovery:absent}}}
}
function sample():TrackingReport{
  const issue={key:'issue-a',label:'未核对回执',source:'诊断建议',detail:'仅返回申请回执'}
  const current=version('v2',[row('a','failed',{issues:[issue]}),row('b','succeeded',{job_id:'result'}),
    row('c','unknown')])
  return {agent:'agent-a',current,baseline:null,standard:null,
    agents:[{key:'agent-a',name:'客服',count:4,versions:[{name:'v2',count:3},{name:'v1',count:1}]}],
    issues:[{key:issue.key,label:issue.label,agent:'agent-a',agent_name:'客服',discovery_id:'d',priority:'high',member_count:2,count:1,previous:0,observed:3,previous_observed:0,followed:false}],comparison:null}
}
const button=(name:string|RegExp)=>screen.getByRole('button',{name})
async function show(report=sample()){
  history.replaceState({qualitySelection:['a','b','c']},'','#/quality?source=selection')
  vi.mocked(api).mockImplementation(async path=>path==='/quality/report'?report:path.startsWith('/quality/standard')?
    {standard:'原要求',revision:2}:{})
  render(<App/>)
  await screen.findByRole('heading',{name:'质量跟踪'})
}

it('keeps recommendations separate and resumes the correct inspection without exposing selected ids in the URL',async()=>{
  await show()
  expect(screen.getByText('1 条成功 / 2 条已判定')).toBeTruthy()
  expect(screen.getByText(/未判定的 1 条中，建议失败 1 条/)).toBeTruthy()
  expect(button('新建轨迹诊断（1）')).toBeTruthy()
  fireEvent.click(button(/未判定 1/))
  expect(screen.getByText('核对退款金额 c')).toBeTruthy()
  expect(screen.queryByText('核对退款金额 a')).toBeNull()
  expect(screen.queryByRole('button',{name:/新建轨迹诊断/})).toBeNull()
  fireEvent.click(button('核对建议'))
  expect(location.hash).toBe('#/tasks/inspections/inspection?trace=c')
  expect(history.state.qualityBack).toBe('#/quality?source=selection&business=unknown')
  expect(history.state.qualitySelection).toEqual(['a','b','c'])
  expect(post).not.toHaveBeenCalled()
})

it('follows the Agent issue and switches between releases without extra inputs',async()=>{
  await show()
  expect(screen.getByRole('link',{name:'管理版本轨迹'}).getAttribute('href')).toBe('#/library?agent=agent-a&agent_version=v2&period=all')
  vi.mocked(put).mockResolvedValue({followed:true})
  fireEvent.click(button('关注未核对回执'))
  expect(put).toHaveBeenCalledWith('/quality/follow',{agent:'agent-a',signal:'issue-a',label:'未核对回执',follow:true})
  await waitFor(()=>expect(button('关注未核对回执').hasAttribute('disabled')).toBe(false))
  fireEvent.click(button(/未核对回执.*33.3%/))
  expect(screen.queryByText('核对退款金额 c')).toBeNull()
  expect(screen.queryByText(/批次|业务场景/)).toBeNull()
  fireEvent.change(screen.getByLabelText('对比版本'),{target:{value:'v1'}})
  await waitFor(()=>expect(location.hash).toContain('agent=agent-a&agent_version=v2&baseline=v1&focus=issue-a'))
  expect(post).not.toHaveBeenCalled()
  fireEvent.change(await screen.findByLabelText('Agent 版本'),{target:{value:'v1'}})
  await waitFor(()=>expect(location.hash).toBe('#/quality?agent=agent-a&agent_version=v1'))
})

it('shows a regression directly and distinguishes missing coverage from zero occurrence',async()=>{
  const r=sample()
  r.current=version('v2',r.current.rows)
  r.baseline=version('v1',[row('prev','succeeded')])
  r.comparison={comparable:true,overlap:0,reasons:[],pairs:[{current:'a',baseline:'prev',basis:'goal_key'}]}
  await show(r)
  expect(screen.getByText('未分析')).toBeTruthy()
  fireEvent.click(button('查看回退'))
  expect(button('成功转失败 1')).toBeTruthy()
  fireEvent.click(button(/^并排查看 /))
  const dialog=within(screen.getByRole('dialog'))
  expect(dialog.getByText('业务成功')).toBeTruthy()
  expect(dialog.getByText('业务失败')).toBeTruthy()
  expect(dialog.queryByText('编辑业务结果')).toBeNull()
  expect(dialog.getByText(/配对依据为任务要求一致/)).toBeTruthy()
  expect(reportMarkdown(r)).toContain('## 优先核对的回退用例')
  expect(reportMarkdown(r)).toContain('成功转失败')
  r.comparison.comparable=false
  r.comparison.reasons=['重复轨迹']
  expect(pairedRows(r)).toEqual([])
  expect(reportMarkdown(r)).not.toContain('## 逐例对比')
  expect(summaryText(r)).not.toContain('成功转失败')
})

it('opens the selected trace evidence from the task requirement',async()=>{
  await show()
  expect(screen.queryByRole('columnheader',{name:'操作'})).toBeNull()
  fireEvent.click(button('查看证据 核对退款金额 a'))
  expect(screen.getByRole('dialog',{name:'轨迹证据'})).toBeTruthy()
  expect(post).not.toHaveBeenCalled()
})

it('edits an agent standard with revision checks without creating an inspection',async()=>{
  await show()
  fireEvent.click(button('更多质量跟踪操作'))
  fireEvent.click(button('验收标准'))
  const field=await screen.findByDisplayValue('原要求')
  fireEvent.change(field,{target:{value:'以最终到账回执为准。'}})
  vi.mocked(put).mockResolvedValue({revision:3})
  fireEvent.click(button('保存标准'))
  await waitFor(()=>expect(screen.queryByRole('dialog')).toBeNull())
  expect(put).toHaveBeenCalledWith('/quality/standard',{agent:'agent-a',standard:'以最终到账回执为准。',revision:2})
  expect(post).not.toHaveBeenCalled()
})

it('distinguishes a manual reference from a pair, respects human notes, and computes rates before rounding',()=>{
  const live=sample().current
  const [failed,success,unknown]=live.rows
  live.rows.push(row('other','succeeded',{agent:'different'}))
  expect(contrastCases(failed,live)).toEqual([success])
  expect(contrastCases(unknown,live)).toEqual([])
  const work=nextWork([{...unknown,inspection_decision:'deferred'},{...unknown,inspection_id:null,analysis:'由业务方验收'},
    {...failed,diagnosis:'running'},{...failed,job_id:'result',eligible:true},success])
  expect(work.suggested).toBeUndefined()
  expect(work.inspectable).toEqual([])
  expect(work.diagnose).toEqual([])
  expect(work.eligible.map(r=>r.id)).toEqual(['a'])
  expect(change({...live.stats,succeeded:8,failed:3},{...live.stats,succeeded:5,failed:6})).toBe('+27.3 个百分点')
})

it('compares issue membership only on matched executions and separates missing evidence',()=>{
  const r=sample(), issue=r.issues[0]
  const findings=r.current.rows[0].issues
  const previous=Array.from({length:6},(_,n)=>row('old'+n,'failed',{issues:findings}))
  const after=[row('a','failed',{issues:findings}),row('b','succeeded'),row('c','failed'),
    row('d','failed',{issues:[{...findings[0],key:'other'}]}),row('e','unknown')]
  issue.previous=6
  r.baseline=version('v1',previous)
  r.current=version('v2',after)
  r.comparison={comparable:true,overlap:0,reasons:[],pairs:after.map((a,n)=>({current:a.id,baseline:previous[n].id,basis:'case_key'}))}
  expect(verification(r,issue)).toBe('1 组复现，1 组转成功，1 组仍失败但归因不同，2 组缺少判定或归组，1 条基准轨迹未配对。')
  expect(reportMarkdown(r)).toContain('1 组复现')
  r.comparison.comparable=false
  expect(verification(r,issue)).toBe('')
})

it('lets the user visit the proposed step and the later execution error',()=>{
  const onJump=vi.fn()
  render(<AttributionCheck check={{version:1,layer:'外部依赖',needs_review:true,notes:[
    {code:'later_failure',message:'请核对后续调用',steps:[2,7]}]}} onJump={onJump}/>)
  fireEvent.click(button('#7'))
  expect(onJump).toHaveBeenCalledWith({step:7,quote:''})
})


it('offers grouping while the review reasons still link to each engine step',()=>{
  const note={code:'different',message:'关键步骤有分歧。TrajDebug-S #8、CHIEF-S #11。',steps:[8,11]}
  const record=row('case','failed',{job_id:'j',eligible:true,notes:[note]})
  const r=sample()
  r.current=version('v1',[record])
  expect(nextWork(r.current.rows).eligible.map(item=>item.id)).toEqual([record.id])
  expect(summaryText(r)).toContain('可参与归组')
  const onJump=vi.fn()
  render(<AttributionCheck check={undefined} reasons={[note]} onJump={onJump}/>)
  expect(screen.getByText('待复核原因')).toBeTruthy()
  fireEvent.click(button('#11'))
  expect(onJump).toHaveBeenCalledWith({step:11,quote:''})
})

it('only measures changes on paired cases with two known outcomes',()=>{
  const r=sample()
  r.current=version('v2',[row('same','succeeded'),row('missing','unknown'),row('unpaired','failed')])
  r.baseline=version('v1',[row('before','failed'),row('unevaluated','succeeded')])
  r.comparison={comparable:true,overlap:0,reasons:[],pairs:[
    {current:'same',baseline:'before',basis:'case_key'},{current:'missing',baseline:'unevaluated',basis:'case_key'}]}
  expect(summaryText(r)).toContain('双方已判定 1 组。同例成功率 0% → 100%')
  expect(summaryText(r)).toContain('1 组结果未齐')
  expect(reportMarkdown(r)).toContain('1 组失败转成功')
  r.comparison.pairs.shift()
  expect(summaryText(r)).not.toContain('同例成功率')
  expect(summaryText(r)).not.toContain('NaN')
})

it('offers inspection for labels without analysis and preserves human business notes',()=>{
  const work=nextWork([
    row('label','failed',{inspection_id:null}),row('human','failed',{inspection_id:null,analysis:'业务方已有详细判定'}),
    row('complete','succeeded',{inspection_id:null,job_id:'job'}),
  ])
  expect(work.inspectable.map(r=>r.id)).toEqual(['label'])
})
