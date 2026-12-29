import {useLayoutEffect,useRef,type ReactNode} from 'react'
import {ChevronRight,Files,Layers3,Search} from 'lucide-react'
import Tabs from '../../components/Tabs'
import IssueEmpty from './IssueEmpty'
import {filterIssues,pageSize,priority} from './issueList'
export {priority} from './issueList'

type Row={key:string;label:string;count:number;priority:keyof typeof priority;meta?:string}
type Selection={issue:string;q:string;priority:string}

// Both a live version and a saved discovery use the counts in their own scope.
export default function IssueExplorer<T extends Row>({issues,params,update,detail}:{
  issues:T[];params:URLSearchParams;update:(changes:Record<string,string>)=>void;detail:(row:T)=>ReactNode
}){
  const common=issues.filter(i=>i.count>1)
  const single=issues.filter(i=>i.count===1)
  const tabs=[{id:'common',label:'共性问题（'+common.length+'个）'},{id:'single',label:'单例问题（'+single.length+'个）'}]
  const target=issues.find(i=>i.key===params.get('issue'))
  const singles=target?target.count===1:params.get('view')==='single'
  const view=singles?'single':'common'
  const rows=singles?single:common
  const search=params.get('q')??''
  const level=params.get('priority')??''
  const shown=filterIssues(rows,search,level)

  // The selected issue anchors the page, including links from a report or a recommendation.
  const index=target?Math.max(0,shown.indexOf(target)):0
  const active=shown[index]
  const page=Math.floor(index/pageSize)
  const pages=Math.ceil(shown.length/pageSize)
  const searchInput=useRef<HTMLInputElement>(null)
  const selected=useRef<HTMLButtonElement>(null)
  useLayoutEffect(()=>{selected.current?.scrollIntoView?.({block:'nearest'})},[active?.key,page])
  const saved=useRef<Record<string,Selection>>({})
  function switchTab(next:string){
    if(next===view)return
    saved.current[view]={issue:target?.key??'',q:search,priority:level}
    const previous=saved.current[next]
    const key=previous?.issue??(next==='common'?params.get('common')??'':'')
    const available=next==='common'?common:single
    update({view:next==='common'?'':next,common:'',signal:'',issue:available.some(i=>i.key===key)?key:'',
      q:previous?.q??'',priority:previous?.priority??''})
  }
  const filter=(changes:Record<string,string>)=>update({view,issue:'',...changes})
  const select=(row:T)=>update({issue:row.key,view:singles?'single':''})
  function emptyList(){
    if(rows.length)return <IssueEmpty icon={Search} title={'没有符合筛选条件的'+(singles?'单例问题':'共性问题')}>
      <button type="button" className="secondary" onClick={()=>{
        filter({q:'',priority:''})
        searchInput.current?.focus()
      }}>清除筛选</button>
    </IssueEmpty>
    const next=singles?'common':'single'
    const count=singles?common.length:single.length
    return <IssueEmpty icon={singles?Files:Layers3} title={singles?'暂无单例问题':'暂未发现共性问题'}
      description={singles?'当前已归组的问题均有至少 2 条轨迹支持。':
        '同一 Agent 版本中，至少 2 条不同轨迹有相同触发条件、问题行为和干预位置，才会归为共性问题。'}>
      {count?<button type="button" className="secondary" onClick={()=>{
        switchTab(next)
        document.getElementById('issue-type-tab-'+next)?.focus()
      }}>查看 {count} 个{singles?'共性问题':'单例问题'}<ChevronRight size={16} aria-hidden="true"/></button>:null}
    </IssueEmpty>
  }
  return <div className="discovery-panels">
    <section className="ws-surface discovery-list" aria-label="问题列表">
      <Tabs id="issue-type" label="问题分类" className="ws-tabs discovery-type-tabs" items={tabs}
        active={view} onChange={switchTab}/>
      <div className="discovery-results" role="tabpanel" id={'issue-type-panel-'+view} aria-labelledby={'issue-type-tab-'+view}>
        {rows.length?<div className="discovery-search">
          <label><Search size={16} aria-hidden="true"/>
            <input ref={searchInput} type="search" aria-label="搜索问题标题" placeholder="搜索问题标题" value={search}
              onChange={e=>filter({q:e.target.value})}/></label>
          <select aria-label="问题优先级" value={level} onChange={e=>filter({priority:e.target.value})}>
            <option value="">全部优先级</option>
            {Object.entries(priority).map(([value,label])=><option key={value} value={value}>{label}</option>)}
          </select>
        </div>:null}
        {active?<><div className="discovery-scroll" key={view+page}>
          {shown.slice(page*pageSize,(page+1)*pageSize).map(i=><button type="button" key={i.key}
            ref={i===active?selected:undefined} className="discovery-choice" aria-pressed={active===i}
            onClick={()=>select(i)}>
            <span><strong>{i.label}</strong>
              <small><i className={i.priority}/>{priority[i.priority]}{i.meta?' · '+i.meta:''}</small>
            </span>
            {!singles?<b>{i.count} 条</b>:null}<ChevronRight size={16} aria-hidden="true"/>
          </button>)}
        </div>
        <footer className="discovery-list-footer">
          <span aria-live="polite">{search.trim()||level?'匹配 '+shown.length+' 个问题':singles?
            '高优先级 '+shown.filter(i=>i.priority==='high').length+' 个':
            '共 '+shown.length+' 个问题 · 每个问题按轨迹去重'}</span>
          {pages>1?<nav aria-label="问题分页">
            <button type="button" className="secondary small" disabled={!page}
              onClick={()=>select(shown[(page-1)*pageSize])}>上一页</button>
            <span aria-live="polite">{page+1} / {pages}</span>
            <button type="button" className="secondary small" disabled={page+1===pages}
              onClick={()=>select(shown[(page+1)*pageSize])}>下一页</button>
          </nav>:null}
        </footer></>:emptyList()}
      </div>
    </section>
    {active?detail(active):null}
  </div>
}
