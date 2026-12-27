import {useState} from 'react'
import {Dialog} from '../../components/Dialog'
import {api} from '../../api'
import {useWorkspace,type AgentOption} from '../../workspace'
import type {LibrarySelection} from './libraryState'
import {agentName,releaseLink,unversioned} from './versions'
import {EditVersion} from './VersionEditor'

export default function VersionManager({agents,agent,onClose,onSaved}:{
  agents:AgentOption[];agent:string;onClose:()=>void;onSaved:(key:string,version:string)=>void
}){
  const {go}=useWorkspace()
  const [key,setKey]=useState(agent)
  const [loading,setLoading]=useState(false)
  const [error,setError]=useState('')
  const [editing,setEditing]=useState<LibrarySelection[]>()
  const selected=agents.find(a=>a.key===key)??agents[0]
  if(!selected)return null
  const name=agentName(agents,selected.key)
  function open(version:string){
    onClose()
    go(releaseLink('library',selected.key,version).slice(1))
  }
  async function change(version:string){
    setError('')
    setLoading(true)
    try{
      const query=new URLSearchParams({selection:'true',agent:selected.key,agent_version:version})
      const {items}=await api<{items:LibrarySelection[]}>('/trace-library?'+query)
      if(!items.length)throw new Error('当前版本已没有轨迹，请刷新后再试。')
      setEditing(items)
    }catch(e){setError((e as Error).message)}
    finally{setLoading(false)}
  }
  if(editing)return <EditVersion rows={editing} agents={agents} onClose={()=>setEditing(undefined)}
    scope={name+' · '+(editing[0].agent_version||unversioned)} onSaved={value=>onSaved(selected.key,value)}/>
  return <Dialog title="版本管理" busy={loading} onClose={onClose} className="version-manager">
    <div className="modal-body">
      <div className="ws-filters">
        <label htmlFor="managed-agent">Agent</label>
        <select id="managed-agent" disabled={loading} value={selected.key}
          onChange={e=>{setError('');setKey(e.target.value)}}>
          {agents.map(a=><option key={a.key} value={a.key}>{agentName(agents,a.key)} · {a.count} 条</option>)}
        </select>
      </div>
      <p>按该 Agent 的全部轨迹统计。导入或修改轨迹时填写新版本名，即可添加版本。</p>
      <div className="version-catalog"><table>
        <thead><tr><th>Agent 版本</th><th>轨迹数</th><th>操作</th></tr></thead>
        <tbody>{selected.versions.map(v=><tr key={v.name}>
          <td title={v.name||unversioned}>{v.name||unversioned}</td><td>{v.count}</td>
          <td><div className="ws-actions">
            <button className="text-button" disabled={loading} onClick={()=>open(v.name)}>查看轨迹</button>
            <button className="text-button" disabled={loading} onClick={()=>void change(v.name)}>{v.name?'统一修改':'统一标注'}</button>
            <a href={releaseLink('issues',selected.key,v.name)}>共性问题</a>
            <a href={releaseLink('quality',selected.key,v.name)}>质量跟踪</a>
          </div></td>
        </tr>)}</tbody>
      </table></div>
      <p className="muted">只改部分轨迹时，先点「查看轨迹」，再勾选需要修改的记录。</p>
      {error?<p className="error-inline" role="alert">{error}</p>:null}
    </div>
  </Dialog>
}
