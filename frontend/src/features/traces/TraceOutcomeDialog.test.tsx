// @vitest-environment jsdom
import {afterEach,expect,it,vi} from 'vitest'
import {cleanup,fireEvent,render,screen,waitFor} from '@testing-library/react'
import {api} from '../../api'
import {WorkspaceContext} from '../../workspace'
import TraceOutcomeDialog from './TraceOutcomeDialog'
import TraceLibrary from './TraceLibrary'

vi.mock('../../api',async importOriginal=>({...await importOriginal<typeof import('../../api')>(),api:vi.fn()}))
afterEach(()=>{cleanup();vi.clearAllMocks()})

function openDialog(outcome:string,analysis='',batch=false) {
  const onClose = vi.fn()
  const onSaved = vi.fn()
  const row = {id:'first',title:'退款核验',outcome,business_analysis:analysis,business_revision:3}
  render(<WorkspaceContext value={{config:null,version:0,busy:false,action:async work=>work(),
    openSettings:vi.fn(),notify:vi.fn(),refresh:vi.fn(),go:vi.fn()}}>
    <TraceOutcomeDialog targets={[row]} batch={batch} onClose={onClose} onSaved={onSaved}/>
  </WorkspaceContext>)
  const submit = screen.getByRole<HTMLButtonElement>('button',{name:'保存'})
  async function save(){
    fireEvent.click(submit)
    await waitFor(()=>expect(onClose).toHaveBeenCalled())
    const [path,request] = vi.mocked(api).mock.calls[0]
    expect(path).toBe(batch ? '/trace-library/outcomes' : '/trace-library/first/outcome')
    return JSON.parse(request?.body as string)
  }
  return {submit,save,onSaved}
}

it('saves a business note while leaving the outcome undecided',async()=>{
  const {submit,save,onSaved} = openDialog('unknown')
  expect(submit.disabled).toBe(true)
  fireEvent.click(screen.getByRole('button',{name:/业务结果分析/}))
  expect(screen.getByText(/结果质检将跳过该轨迹/)).toBeTruthy()
  const note = screen.getByRole<HTMLTextAreaElement>('textbox',{name:'业务结果分析'})
  expect(note.maxLength).toBe(5000)
  fireEvent.change(note,{target:{value:'  已提供回执，待查账  '}})
  expect(await save()).toEqual({outcome:'unknown',business_analysis:'已提供回执，待查账',
    expected_business_analysis:'',expected_revision:3})
  expect(onSaved).not.toHaveBeenCalled()
})

it('lets the library reopen an unknown note without exposing its text in the list',async()=>{
  const note = '业务方的私有核对明细'
  vi.mocked(api).mockResolvedValueOnce({items:[{id:'first',title:'核对结果',created_at:'2026-11-19T00:00:00Z',
    steps:2,outcome:'unknown',business_analysis:note,business_revision:0,diagnosis:'pending'}],total:1,page:1,pages:1})
  render(<WorkspaceContext value={{config:null,version:0,busy:false,action:async work=>work(),
    openSettings:vi.fn(),notify:vi.fn(),refresh:vi.fn(),go:vi.fn()}}>
    <TraceLibrary params={new URLSearchParams()} selected={[]} onSelect={vi.fn()}/>
  </WorkspaceContext>)
  expect(await screen.findByText('已有业务分析')).toBeTruthy()
  expect(screen.queryByText(note)).toBeNull()
  fireEvent.click(screen.getByRole('button',{name:'补充业务结果'}))
  const field = screen.getByRole<HTMLTextAreaElement>('textbox',{name:'业务结果分析'})
  expect(field.value).toBe(note)
  fireEvent.change(field,{target:{value:'待补回执'}})
  fireEvent.click(screen.getByRole('button',{name:'保存'}))
  await waitFor(()=>expect(screen.queryByRole('dialog')).toBeNull())
  const [path,request] = vi.mocked(api).mock.calls[1]
  expect(path).toBe('/trace-library/first/outcome')
  expect(JSON.parse(request?.body as string)).toEqual({outcome:'unknown',business_analysis:'待补回执',
    expected_business_analysis:note,expected_revision:0})
})

it('can clear a successful analysis without changing the verdict',async()=>{
  const {submit,save} = openDialog('succeeded','业务部门已确认')
  expect(submit.disabled).toBe(true)
  const note = screen.getByRole<HTMLTextAreaElement>('textbox',{name:'业务结果分析'})
  expect(note.value).toBe('业务部门已确认')
  fireEvent.change(note,{target:{value:' '}})
  expect(await save()).toEqual({outcome:'succeeded',business_analysis:'',
    expected_business_analysis:'业务部门已确认',expected_revision:3})
})

it('shows the previous note for confirmation before using it in a failure diagnosis',async()=>{
  const {save} = openDialog('unknown','未到账')
  fireEvent.change(screen.getByRole('combobox'),{target:{value:'failed'}})
  expect(screen.getByText(/替代原业务结果分析/)).toBeTruthy()
  expect(screen.getByRole<HTMLTextAreaElement>('textbox',{name:'业务结果偏差分析'}).value).toBe('未到账')
  expect(await save()).toEqual({outcome:'failed',outcome_deviation:'未到账',
    expected_business_analysis:'未到账',expected_revision:3})
})

it('keeps batch updates limited to verdicts and optional failure details',async()=>{
  vi.mocked(api).mockResolvedValueOnce({updated_ids:['first'],skipped:[]})
  const {save} = openDialog('unknown','个人验收说明',true)
  fireEvent.change(screen.getByRole('combobox'),{target:{value:'succeeded'}})
  expect(screen.queryByRole('button',{name:/业务结果分析/})).toBeNull()
  expect(await save()).toEqual({ids:['first'],outcome:'succeeded'})
})
