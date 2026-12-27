// @vitest-environment jsdom
import {useState} from 'react'
import {afterEach,expect,it,vi} from 'vitest'
import {cleanup,fireEvent,render,screen} from '@testing-library/react'
import {ImportVersions} from './VersionEditor'
import VersionFilters from './VersionFilters'
import {releaseLink,releaseValues,type Versions} from './versions'
import {libraryFilterQuery} from './libraryState'

const agents=[
  {key:'alpha1',name:'客服',count:4,versions:[{name:'v1',count:2},{name:'v2',count:1},{name:'',count:1}]},
  {key:'alpha2',name:'客服',count:1,versions:[{name:'v3',count:1}]},
]
const rows=[
  {id:'a',agent:'alpha1',agent_name:'客服',title:'退款',agent_version:'v1'},
  {id:'b',agent:'alpha1',agent_name:'客服',title:'查询'},
  {id:'c',agent:'alpha2',agent_name:'客服',title:'付款'},
]
afterEach(cleanup)
function Editor(){
  const [values,setValues]=useState<Versions>({})
  return <><ImportVersions agents={agents} rows={rows} values={values} onChange={setValues} disabled={false}/>
    <output>{JSON.stringify(releaseValues(rows,values))}</output></>
}
const result=()=>JSON.parse(document.querySelector('output')!.textContent!)
const input=(value:string)=>fireEvent.change(screen.getByLabelText('Agent 版本'),{target:{value}})
const click=(name:string)=>fireEvent.click(screen.getByRole('button',{name}))

it('applies one edit to all missing labels, keeps reported values, and supports per-Agent corrections',()=>{
  render(<Editor/>)
  expect(screen.getByText('应用到已选 2 条')).toBeTruthy()
  input(' v2 ')
  expect(result()).toEqual({a:'v1',b:'v2',c:'v2'})
  click('仅选 客服 · alpha1（2）')
  input('hotfix')
  expect(result()).toEqual({a:'hotfix',b:'hotfix',c:'v2'})
  click('全选')
  input('v3')
  expect(result()).toEqual({a:'v3',b:'v3',c:'v3'})
  fireEvent.click(screen.getByLabelText(/设置版本 1/))
  input('')
  expect(result()).toEqual({a:'v3',b:'',c:''})
  input('未标注')
  expect(screen.getByRole('alert').textContent).toContain('不确定时留空')
  click('取消全选')
  expect((screen.getByLabelText('Agent 版本') as HTMLInputElement).disabled).toBe(true)
})

it('separates unmarked from all and preserves special characters in scoped URLs',()=>{
  const onChange=vi.fn()
  render(<VersionFilters agents={agents} agent="alpha1" version={null} onChange={onChange}/>)
  expect(screen.queryByRole('option',{name:'v3'})).toBeNull()
  fireEvent.change(screen.getByLabelText('Agent 版本'),{target:{value:'v'}})
  expect(onChange).toHaveBeenCalledWith('alpha1','')
  const params=new URLSearchParams(releaseLink('library','alpha1','').split('?')[1])
  expect(new URLSearchParams(libraryFilterQuery(params)).get('agent_version')).toBe('')
  expect(params.get('period')).toBe('all')
  const target=new URLSearchParams(releaseLink('quality','alpha1','v2 修订 + / #','item').split('?')[1])
  expect(target.get('agent_version')).toBe('v2 修订 + / #')
  expect(target.get('issue')).toBe('item')
})
