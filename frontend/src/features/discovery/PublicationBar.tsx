import {useState} from 'react'
import {post} from '../../api'
import {Dialog} from '../../components/Dialog'
import {useWorkspace} from '../../workspace'
import type {Improvement} from '../improvements/improvements'
import {changes,planLabel} from './release'
import {priority} from './IssueExplorer'
import {discoveryLink} from './navigation'

const types={new:'新增',gone:'移除',promoted:'单例升为共性',demoted:'降为单例',updated:'更新'}
const labels={current:'当前生效',history:'历史记录',candidate:'候选清单',stale:'证据已变化，未发布',pending:'未发布'}

export default function PublicationBar({report}:{report:Improvement}){
  const {busy,action}=useWorkspace()
  const [open,setOpen]=useState(false)
  const [error,setError]=useState('')
  const {publication:info,snapshot:{plan}}=report
  if(!info||info.state==='pending'&&!plan)return null
  const {state,diff}=info
  const apply=state==='history'?'恢复此记录':'确认发布'
  const canApply=info.applicable&&!!diff
  const title=state==='history'?'恢复前核对差异':state==='candidate'?'发布前核对差异':'本次清单变化'
  async function publish(){
    const saved=await action(()=>post('/discovery-tasks/'+report.id+'/publish',{current_id:info?.current_id}),
      state==='history'?'已恢复版本清单':'候选清单已发布',setError)
    if(saved)setOpen(false)
  }
  return <div className={'discovery-publication '+state}>
    <strong>{labels[state]}</strong>
    {plan?<span>{plan.mode==='update'?(plan.base_id?'增量更新':'首次挖掘'):planLabel(plan)}
      {changes(plan)?' · '+changes(plan):''} · 复用 {plan.retained} 条</span>:null}
    {info.applicable===false?<span>清单或证据已变化，仅供查阅</span>:null}
    {info.missing_base?<span>对比记录已删除</span>:null}
    <span className="discovery-grow"/>
    {info.compare_id&&!info.missing_base?<a href={discoveryLink(info.compare_id)}>{state==='current'?'上次记录':'当前生效记录'}</a>:null}
    {diff?<button className={canApply?'primary small':'text-button'} onClick={()=>{setOpen(true);setError('')}}>
      {canApply?(state==='history'?'对比并恢复':'核对差异并发布'):'查看变化'}（{diff.issues.length}）</button>:null}
    {open&&diff?<Dialog title={title} onClose={()=>setOpen(false)} busy={busy} className="discovery-diff">
      <div className="modal-body">
        <p>{state==='current'?'上次清单 → 本次清单':'当前生效清单 → 所选清单'} · 未归组 {diff.unassigned_before} → {diff.unassigned_after} 条</p>
        <div className="discovery-diff-list">
          {!diff.issues.length?<p>问题归属及优先级没有变化。</p>:null}
          {diff.issues.map(row=><article key={row.key}>
            <header><span>{types[row.kind]}</span><strong>{row.label}</strong><b>{row.before} → {row.after} 条</b></header>
            {row.priority&&row.old_priority&&row.priority!==row.old_priority?
              <p>{priority[row.old_priority]} → {priority[row.priority]}</p>:null}
            {row.added.length?<p>加入 · {row.added.join('、')}</p>:null}
            {row.removed.length?<p>移出 · {row.removed.join('、')}</p>:null}
            {row.changed.length?<p>证据变化 · {row.changed.join('、')}</p>:null}
          </article>)}
        </div>
        {canApply?<p>确认后将切换版本清单，原报告仍可查看。受影响的建议需重新生成。</p>:null}
        {error?<p role="alert" className="error-inline">{error}</p>:null}
      </div>
      <footer><button className="secondary" disabled={busy} onClick={()=>setOpen(false)}>返回</button>
        {canApply?<button className="primary" disabled={busy} onClick={()=>void publish()}>{apply}</button>:null}</footer>
    </Dialog>:null}
  </div>
}
