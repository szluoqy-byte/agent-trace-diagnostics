import {useState} from 'react'
import {Download, FileJson} from 'lucide-react'
import {engineLabel} from '../../branding'
import {Dialog} from '../../components/Dialog'
import type {EngineName, Report} from '../../types'

const sections = {
  trajdebug: {
    critical_error:'关键错误', full_instance_states:'错误实例', step_triggers:'触发证据',
    chain_summary:'错误链摘要', top_k_candidates:'候选步骤',
  },
  agentdebugx: {
    audit:'归因过程', findings:'诊断发现', attribution:'归因结果', recovery:'恢复推演',
  },
  chief: {dag_graph:'因果图', candidates:'候选步骤', final:'最终归因'},
}
const stageLabels: Record<string, string> = {
  subtasks:'子任务划分', subtask_edges:'子任务依赖', agents:'Agent 行为',
  agent_edges:'Agent 依赖', candidates:'候选步骤', final:'最终归因',
}

function reportSections(engine:EngineName, output:Record<string, unknown>, detection:Report['engine_detection']) {
  const full = engine === 'agentdebugx' ? {detection:detection ?? null, diagnosis:output} : output
  const options = [{label:'完整 JSON', value:full as unknown, plain:false}]
  if (engine === 'agentdebugx' && detection) options.push({label:'规则检测', value:detection, plain:false})
  for (const [key, label] of Object.entries(sections[engine])) {
    if (output[key] != null) options.push({label, value:output[key], plain:false})
  }
  const stages = output.stage_output
  if (engine === 'chief' && stages && typeof stages === 'object') {
    for (const [key, value] of Object.entries(stages)) {
      options.push({label:'阶段原文 · ' + (stageLabels[key] ?? key), value, plain:typeof value === 'string'})
    }
  }
  return options
}

export default function RawReport({engine, report, jobId}: {engine:EngineName; report:Report; jobId?:string}) {
  const [section, setSection] = useState<number | null>(null)
  const output = report.official_output
  if (!output || !Object.keys(output).length) return null
  const title = engineLabel(engine) + ' 原始报告'
  const url = jobId ? '/api/jobs/' + jobId + '/artifacts/' + engine : null
  const options = section == null ? [] : reportSections(engine, output, report.engine_detection)
  const selected = options[section ?? 0] ?? options[0]
  return <div className="raw-report-actions">
    <button type="button" className="text-button" onClick={()=>setSection(0)}>
      <FileJson size={16} aria-hidden="true"/>原始报告
    </button>
    {url && <a href={url} download aria-label={'下载 ' + title} title="下载原始报告 JSON"><Download size={16}/></a>}
    {selected && <Dialog title={title} className="wide raw-report-dialog" onClose={()=>setSection(null)}>
      <div className="raw-report-tools">
        <label>报告内容<select value={section ?? 0} onChange={event=>setSection(Number(event.target.value))}>
          {options.map(({label}, i)=><option key={label} value={i}>{label}</option>)}
        </select></label>
        {url && <a href={url} download className="secondary small"><Download size={15}/>下载完整 JSON</a>}
      </div>
      <pre key={section} tabIndex={0} aria-label={selected.label}>{selected.plain
        ? String(selected.value) : JSON.stringify(selected.value, null, 2)}</pre>
    </Dialog>}
  </div>
}
