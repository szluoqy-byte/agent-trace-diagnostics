// @vitest-environment jsdom
import {afterEach, expect, it, vi} from 'vitest'
import {cleanup, fireEvent, render, screen, waitFor} from '@testing-library/react'
import TaskImprovements from './TaskImprovements'
import {api, post} from '../../api'
import {WorkspaceContext} from '../../workspace'

vi.mock('../../api', async importOriginal => ({...await importOriginal<typeof import('../../api')>(), api:vi.fn(), post:vi.fn()}))
afterEach(() => {cleanup(); vi.clearAllMocks()})

const scope = {total:18, failed:17, included:16, exclusions:{rejected:1}}
const preview = {...scope, agents:[{key:'a', name:'审批', count:15, human:1, sampled:12},
  {key:'b', name:'退款', count:1, human:0, sampled:1}]}
const suggestion = {priority:'high', problem:'跳过审批', change:'增加校验', verification:'重放请求',
  evidence_ids:['E1'], trace_count:1}
const sample = {id:'E1', trace_id:'trace-1', title:'没有审批', step:0, quote:'skipped', source:'modified',
  summary:'审批缺失', outcome_deviation:'未收到审批结果'}
const report = {id:'r', status:'partial', model:'test', created_at:'2026-10-01T00:00:00Z',
  snapshot:{...scope, agents:preview.agents.map(group => ({...group, agent:{name:group.name},
    samples:Array.from({length:group.sampled}, (_,i) => ({...sample, id:'E'+(i+1)}))}))},
  results:{a:{status:'partial', discarded:1, suggestions:[suggestion, {...suggestion,problem:'重复提交'}]},
    b:{status:'completed', suggestions:[]}}}

function show(data:object) {
  vi.mocked(api).mockResolvedValue(data)
  const go = vi.fn()
  render(<WorkspaceContext value={{config:null, busy:false, version:0, refresh:vi.fn(), notify:vi.fn(), go,
    action:async work=>work(), openSettings:vi.fn()}}>
    <TaskImprovements taskId="task" runId="run" params={new URLSearchParams('tab=improvements')} diagnosing={false}/>
  </WorkspaceContext>)
  return go
}

it('previews eligible, human and sampled counts without generating until requested', async () => {
  show({report:null, preview, stale:false})
  const rows = await screen.findAllByRole('row')
  expect([...rows[1].querySelectorAll('td')].map(cell=>cell.textContent)).toEqual(['审批','15','1','14','12'])
  expect(screen.getByText('归因已驳回 1 条')).toBeTruthy()
  expect(post).not.toHaveBeenCalled()
  fireEvent.click(screen.getByRole('button',{name:'生成改进建议'}))
  await waitFor(()=>expect(post).toHaveBeenCalledWith('/tasks/task/runs/run/improvements'))
})

it('counts distinct cited samples, exposes partial validation and links to the selected Agent and step', async () => {
  const go = show({report, preview:null, stale:false})
  expect(await screen.findByText(/抽样 12 条 · 建议引用 1 条/)).toBeTruthy()
  expect(screen.getByText(/另有 1 条未通过/)).toBeTruthy()
  fireEvent.click(screen.getAllByText(/查看证据/)[0])
  expect(screen.getAllByText('人工修正').length).toBeGreaterThan(0)
  expect(screen.getAllByText(/事后验收偏差 · 未收到审批结果/).length).toBeGreaterThan(0)
  expect(screen.getAllByRole('link')[0].getAttribute('href')).toBe('#/tasks/task/traces/trace-1?tab=improvements&agent=a&evidence_step=0')
  fireEvent.click(screen.getByRole('button',{name:/退款/}))
  expect(go).toHaveBeenCalledWith('/tasks/task?tab=improvements&agent=b',true)
})

it('keeps old evidence separate from the current scope and avoids jumping to an obsolete step', async () => {
  show({report, preview:{...preview, included:0, agents:[]}, stale:true})
  expect(await screen.findByText(/下方保留原报告/)).toBeTruthy()
  expect(screen.getByRole<HTMLButtonElement>('button',{name:'重新生成'}).disabled).toBe(true)
  fireEvent.click(screen.getAllByText(/查看证据/)[0])
  expect(screen.getAllByRole('link')[0].getAttribute('href')).not.toContain('evidence_step')
})
