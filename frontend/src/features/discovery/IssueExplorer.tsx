import {useLayoutEffect,useRef,type ReactNode} from 'react'
import {ArrowLeft,ChevronRight,Files,Layers3,Search} from 'lucide-react'

const rank={high:0,medium:1,low:2}
export const priority={high:'高优先级',medium:'中优先级',low:'低优先级'}

type Row={key:string;label:string;count:number;priority:keyof typeof priority;meta?:string}

function SingleEntry({rows,open}:{rows:Row[];open:()=>void}){
  if(!rows.length)return null
  const high=rows.filter(i=>i.priority==='high').length
  return <button type="button" className="discovery-single-entry" onClick={open}>
    <Files size={17} aria-hidden="true"/>
    <strong>{rows.length} 个单例</strong>
    {high?<span>其中 {high} 个高优先级</span>:null}
    <span>查看单例 <ChevronRight size={16} aria-hidden="true"/></span>
  </button>
}

// Both a live version and a saved discovery use the counts in their own scope.
// A link to a specific issue takes precedence over the default common-issue view.
export default function IssueExplorer<T extends Row>({issues,params,update,detail}:{
  issues:T[];params:URLSearchParams;update:(changes:Record<string,string>)=>void;detail:(row:T)=>ReactNode
}){
  const common=issues.filter(i=>i.count>1).sort((a,b)=>b.count-a.count||rank[a.priority]-rank[b.priority])
  const single=issues.filter(i=>i.count===1).sort((a,b)=>rank[a.priority]-rank[b.priority])
  const target=issues.find(i=>i.key===params.get('issue'))
  const singles=target?target.count===1:!!single.length&&params.get('view')==='single'
  const search=params.get('q')??''
  const query=search.trim().toLowerCase()
  const level=params.get('priority')??''
  const shown=singles?single.filter(i=>(!level||i.priority===level)&&i.label.toLowerCase().includes(query)):common
  const active=target&&shown.includes(target)?target:shown[0]
  const selected=useRef<HTMLButtonElement>(null)
  useLayoutEffect(()=>{selected.current?.scrollIntoView?.({block:'nearest'})},[active?.key])
  const previous=common.find(i=>i.key===params.get('common'))
  const filter=(changes:Record<string,string>)=>update({view:'single',issue:'',...changes})
  const entry=<SingleEntry rows={single} open={()=>filter({common:target?.key??'',q:'',priority:''})}/>
  const back=()=>update({view:'',issue:previous?.key??'',common:'',q:'',priority:''})

  if(!singles&&!common.length)return <section className="ws-surface discovery-no-common" aria-label="共性挖掘结果">
    <div className="discovery-finding">
      <div className="discovery-symbol"><Layers3 size={34} strokeWidth={1.6} aria-hidden="true"/></div>
      <h2>暂未发现共性问题</h2>
      <p>已归组的 {single.length} 条失败轨迹中，每个问题只出现了 1 次。</p>
      <p>同一 Agent 版本中，至少 2 条失败轨迹指向同一原因时，才会归为共性问题。</p>
    </div>
    {entry}
  </section>

  return <div className="discovery-panels">
    <section className="ws-surface discovery-list" aria-label="问题列表">
      <div className="discovery-filter">
        {singles?<><h2><Files size={18}/>单例 {query||level?shown.length+' / ':''}{single.length}</h2>
          <button className="text-button" onClick={back}><ArrowLeft size={15}/>返回共性问题</button></>:
          <><h2><Layers3 size={19}/>{common.length} 个共性问题</h2>
            <span>覆盖 {common.reduce((n,i)=>n+i.count,0)} 条失败轨迹</span></>}
      </div>
      {singles?<div className="discovery-search">
        <label><Search size={16} aria-hidden="true"/>
          <input type="search" aria-label="搜索单例" placeholder="搜索单例标题" value={search}
            onChange={e=>filter({q:e.target.value})}/></label>
        <select aria-label="单例优先级" value={level} onChange={e=>filter({priority:e.target.value})}>
          <option value="">全部优先级</option>
          {Object.entries(priority).map(([value,label])=><option key={value} value={value}>{label}</option>)}
        </select>
      </div>:null}
      <div className="discovery-scroll" key={singles?'single':'common'}>
        {shown.map(i=><button type="button" key={i.key} ref={i===active?selected:undefined}
          className="discovery-choice" aria-pressed={active===i}
          onClick={()=>update({issue:i.key,view:singles?'single':''})}>
          <span><strong>{i.label}</strong>
            <small><i className={i.priority}/>{priority[i.priority]}{i.meta?' · '+i.meta:''}</small>
          </span>
          {!singles?<b>{i.count} 条</b>:null}<ChevronRight size={16} aria-hidden="true"/>
        </button>)}
      </div>
      {!singles?entry:null}
    </section>
    {active?detail(active):<div className="ws-surface empty">
      <h3>没有符合筛选条件的单例</h3>
      <button className="text-button" onClick={()=>filter({q:'',priority:''})}>清除筛选</button>
    </div>}
  </div>
}
