import {lazy,Suspense,useCallback,useEffect,useLayoutEffect,useRef,useState} from 'react'
import {ChartNoAxesCombined,CircleCheck,Layers3,Library,ListChecks,Settings,SquareTerminal,X} from 'lucide-react'
import {PRODUCT_NAME,uiText} from './branding'
import SystemSettings from './features/settings/SystemSettings'
import TraceMark from './components/TraceMark'
import type {Config} from './types'
import {WorkspaceContext,useResource} from './workspace'
import ImprovementCreate from './features/improvements/ImprovementCreate'
import ImprovementDetail, {ImprovementEvidence} from './features/improvements/ImprovementDetail'
import TaskList from './features/tasks/TaskList'
import TaskDetail from './features/tasks/TaskDetail'
import TrajectoryDetail from './features/traces/TrajectoryDetail'
import TraceLibrary from './features/traces/TraceLibrary'
import LibraryTraceDetail from './features/traces/LibraryTraceDetail'
import {releaseLink} from './features/traces/versions'
import {libraryFilterQuery,libraryPath} from './features/traces/libraryState'
import type {LibrarySelection} from './features/traces/libraryState'

const home = '/library'
const PatternDetail = lazy(()=>import('./features/patterns/PatternDetail'))
const FullAnalysis = lazy(()=>import('./features/full/FullAnalysis'))
const TaskCreate = lazy(()=>import('./features/tasks/TaskCreate'))
const InspectionCreate = lazy(()=>import('./features/inspections/InspectionCreate'))
const InspectionDetail = lazy(()=>import('./features/inspections/InspectionDetail'))
const Playground = lazy(()=>import('./features/playground/Playground'))
const DiscoveryCreate = lazy(()=>import('./features/discovery/DiscoveryCreate'))
const DiscoveryWorkspace = lazy(()=>import('./features/discovery/DiscoveryWorkspace'))
const QualityWorkspace = lazy(()=>import('./features/quality/QualityWorkspace'))

export default function App(){
  const [hash,setHash]=useState(()=>location.hash.slice(1)||home)
  const [librarySelection,setLibrarySelection]=useState<{filters:string; items:LibrarySelection[]}>({filters:'',items:[]})
  const [version,setVersion]=useState(0),[busy,setBusy]=useState(false),[error,setError]=useState(''),[notice,setNotice]=useState('')
  const {data:config,error:configError}=useResource<Config>('/config',version)
  useEffect(()=>{const changed=()=>{setHash(location.hash.slice(1)||home);setError('')};window.addEventListener('hashchange',changed);return()=>window.removeEventListener('hashchange',changed)},[])
  const go=useCallback((path:string,replace=false)=>{
    const state=history.state
    const origin=state?.inspection?.back??state?.improvement?.back??state?.inspectionBack
    const createdFromQuality=origin?.startsWith('/quality')&&(path.startsWith('/tasks/')||path.startsWith('/issues/'))
    if(!replace&&!createdFromQuality){location.hash=path;return}
    const keepOrigin=(state?.fullBack||state?.qualityBack||state?.discoveryBack||state?.adviceBack) && location.hash.split('?')[0]==='#'+path.split('?')[0]
    history.replaceState(createdFromQuality?{qualityBack:'#'+origin}:keepOrigin?state:null,'','#'+path)
    window.dispatchEvent(new Event('hashchange'))
  },[])
  const openSettings=useCallback(()=>{
    if(location.hash==='#/settings')return
    history.pushState({settingsBack:{hash:location.hash.slice(1)||home,state:history.state}}, '', '#/settings')
    window.dispatchEvent(new Event('hashchange'))
  },[])
  const submitting=useRef(false)
  const closeSettings=useCallback(()=>history.back(),[])
  const refresh=useCallback(()=>setVersion(v=>v+1),[])
  const action=useCallback(async<T,>(work:()=>Promise<T>,message?:string,onError?:(message:string)=>void)=>{if(submitting.current)return undefined;submitting.current=true;setBusy(true);setError('');setNotice('');try{const result=await work();refresh();if(message)setNotice(message);return result}catch(e){(onError??setError)((e as Error).message);return undefined}finally{submitting.current=false;setBusy(false)}},[refresh])
  const settingsPage=hash==='/settings'
  const settingsBack=settingsPage?history.state?.settingsBack:null
  const workspaceHash=settingsBack?.hash??hash
  const workspaceState=settingsPage?settingsBack?.state:history.state
  const url=new URL(workspaceHash,location.origin),parts=url.pathname.split('/').filter(Boolean),id=parts[1],traceId=parts[3]
  const planned=url.pathname==='/knowledge'?'诊断知识库':undefined
  const page=url.pathname==='/playground'?'playground':planned?'planned':parts[0]==='library'?(id?'library-detail':'library'):parts[0]!=='tasks'?'missing':id==='new'?'new':traceId?'trace':id?'task':'tasks'
  const inspections=parts[0]==='tasks'&&id==='inspections'
  const improvements=parts[0]==='tasks'&&id==='improvements'
  const patterns=parts[0]==='tasks'&&id==='patterns'
  const patternId=parts[2]
  const fromLibrary=page==='new'&&url.searchParams.get('from')==='library'
  const libraryActive=parts[0]==='library'
  const returnParams=new URLSearchParams(url.searchParams)
  returnParams.delete('from')
  const selection:LibrarySelection[]=fromLibrary?workspaceState?.librarySelection??[]:[]
  const inspectionBack=fromLibrary&&workspaceState?.inspectionBack
  const libraryFilters=libraryFilterQuery(url.searchParams)
  const clearLibrarySelection=useCallback(()=>setLibrarySelection({filters:'',items:[]}),[])
  const quality=url.pathname==='/quality'
  const issues=parts[0]==='issues'
  // Carry an explicitly selected release between the three live views. A saved task keeps its own evidence.
  function menuLink(target:'library'|'issues'|'quality'){
    const agent=url.searchParams.get('agent'),release=url.searchParams.get('agent_version')
    const live=libraryActive||quality||issues&&!id
    if(!live||!agent||release===null||parts[0]===target)return '#/'+target
    return releaseLink(target,agent,release)
  }
  const fitPage=settingsPage||issues||quality||page!=='missing'
  const menuPage=settingsPage||page==='library'||page==='tasks'||page==='playground'||quality||(issues&&!id)
  const mainClass='ws-main'+(fitPage?' ws-fit-main':'')+(menuPage?' ws-menu-page':'')
  const routeKey=settingsPage?'/settings':`${url.pathname}:${url.searchParams.get('tab')??''}`
  const main=useRef<HTMLElement>(null)
  useLayoutEffect(()=>{if(main.current)main.current.scrollTop=0},[routeKey])
  useEffect(()=>{
    if(!notice)return
    const timer=setTimeout(()=>setNotice(''),6000)
    return()=>clearTimeout(timer)
  },[notice])
  return <WorkspaceContext value={{openSettings,config,version,busy,action,notify:setNotice,refresh,go}}><div className="task-workbench"><header className="app-header"><a className="brand" href="#/library"><TraceMark/><strong>{PRODUCT_NAME}</strong></a></header><div className="ws-layout">
    <aside className="ws-sidebar"><nav className="ws-sidebar-nav" aria-label="工作台导航">
      <a href={menuLink('library')} aria-current={!settingsPage&&libraryActive?'page':undefined}>
        <Library size={18} aria-hidden="true"/><span>轨迹库</span></a>
      <a href="#/tasks" aria-current={!settingsPage&&parts[0]==='tasks'?'page':undefined}>
        <ListChecks size={18} aria-hidden="true"/><span>分析任务</span></a>
      <a href={menuLink('issues')} aria-current={!settingsPage&&issues?'page':undefined}>
        <Layers3 size={18} aria-hidden="true"/><span>共性问题</span></a>
      <a href={menuLink('quality')} aria-current={!settingsPage&&quality?'page':undefined}>
        <ChartNoAxesCombined size={18} aria-hidden="true"/><span>质量看板</span></a>
      <a href="#/playground" aria-current={!settingsPage&&url.pathname==='/playground'?'page':undefined}>
        <SquareTerminal size={18} aria-hidden="true"/><span>Playground</span></a>
      <div className="ws-sidebar-bottom">
        <a href="#/settings" aria-label="系统设置" aria-current={settingsPage?'page':undefined} onClick={event=>{
          if(event.metaKey||event.ctrlKey||event.shiftKey||event.altKey)return
          event.preventDefault();openSettings()
        }}><Settings size={18} aria-hidden="true"/><span>系统设置</span></a>
      </div>
    </nav></aside>
    <main ref={main} className={mainClass}>{error||configError?<div role="alert" className="alert error"><span>{uiText(error||configError)}</span>{error?<button aria-label="关闭错误" onClick={()=>setError('')}><X size={16}/></button>:<button onClick={refresh}>重试</button>}</div>:null}{notice?<div role="status" className="alert notice ws-toast"><CircleCheck size={16}/><span>{uiText(notice)}</span><button aria-label="关闭提示" onClick={()=>setNotice('')}><X size={16}/></button></div>:null}
  {settingsPage?<SystemSettings onBack={settingsBack?closeSettings:undefined} initialPurpose={page==='playground'?'playground':'diagnosis'}/>:null}
  {!settingsPage||settingsBack?<div hidden={settingsPage} className={!settingsPage&&fitPage?'ws-fit-route':undefined}>
  {workspaceState?.qualityBack?.startsWith('#/quality')?<div className="ws-breadcrumb"><a href={workspaceState.qualityBack}
    onClick={event=>{event.preventDefault();history.back()}}>← 返回质量看板</a></div>:null}
  {workspaceState?.adviceBack?.startsWith('#/tasks/improvements/')?<div className="ws-breadcrumb"><a href={workspaceState.adviceBack}
    onClick={event=>{event.preventDefault();history.back()}}>← 返回改进建议</a></div>:null}
  {workspaceState?.discoveryBack?.startsWith('#/issues')?<div className="ws-breadcrumb"><a href={workspaceState.discoveryBack}
    onClick={event=>{event.preventDefault();history.back()}}>← 返回共性问题</a></div>:null}
  {workspaceState?.fullBack?.startsWith('#/tasks/full/')?<div className="ws-breadcrumb"><a href={workspaceState.fullBack}
    onClick={event=>{
      if(event.ctrlKey||event.metaKey||event.shiftKey||event.altKey)return
      event.preventDefault();history.back()
    }}>← 返回完整分析</a></div>:null}
  {parts[0]==='tasks'&&id==='full'&&patternId?<Suspense fallback={<p role="status">正在读取完整分析…</p>}>
    <FullAnalysis key={patternId+url.search} id={patternId} params={url.searchParams} onCreated={clearLibrarySelection}/>
  </Suspense>:issues&&id==='new'?<Suspense fallback={<p role="status">正在加载共性挖掘…</p>}>
    <DiscoveryCreate key={url.search} params={url.searchParams}/></Suspense>:
    issues&&id&&parts[2]==='traces'&&parts[3]?<ImprovementEvidence discover id={id} traceId={parts[3]} params={url.searchParams}/>:
    issues?<Suspense fallback={<p role="status">正在读取共性问题…</p>}>
      <DiscoveryWorkspace id={id} params={url.searchParams}/>
    </Suspense>:quality?<Suspense fallback={<p role="status">正在加载质量看板…</p>}>
    <QualityWorkspace params={url.searchParams} ids={workspaceState?.qualitySelection??[]}/>
  </Suspense>:inspections&&patternId?<Suspense fallback={<p role="status">正在加载结果质检…</p>}>
    {patternId==='new'?<InspectionCreate key={url.search} source={url.searchParams.get('source')} selection={workspaceState?.inspection} onCreated={clearLibrarySelection}/>:
      <InspectionDetail key={patternId} id={patternId} params={url.searchParams}/>}
  </Suspense>:improvements&&patternId==='new'?<ImprovementCreate key={url.search} source={url.searchParams.get('source')} discovery={url.searchParams.get('discovery')} issue={url.searchParams.get('issue')} onCreated={clearLibrarySelection}/>
    :improvements&&patternId&&parts[3]==='traces'&&parts[4]?<ImprovementEvidence id={patternId} traceId={parts[4]} params={url.searchParams}/>
    :improvements&&patternId?<ImprovementDetail key={patternId} id={patternId} params={url.searchParams}/>
    :patterns&&patternId?<Suspense fallback={<p role="status">正在加载历史分析…</p>}><PatternDetail key={patternId} id={patternId} requestedRun={url.searchParams.get('run')} requestedPattern={url.searchParams.get('pattern_id')}/></Suspense>
    :page==='tasks'?<TaskList/>:page==='new'?<Suspense fallback={<p role="status">正在加载诊断配置…</p>}><TaskCreate key={fromLibrary?'new-library':'new-'+(url.searchParams.get('source')||'upload')} source={fromLibrary?null:url.searchParams.get('source')}
    library={fromLibrary?{items:selection,back:'#'+(inspectionBack||libraryPath(returnParams)),inspectionId:workspaceState?.inspectionId,
      onCreated:inspectionBack?undefined:clearLibrarySelection}:undefined}/></Suspense>
    :page==='task'?<TaskDetail key={id} id={id} params={url.searchParams}/>:page==='trace'?<TrajectoryDetail id={id} traceId={traceId} params={url.searchParams}/>
    :page==='library'?<TraceLibrary params={url.searchParams} selected={librarySelection.filters===libraryFilters?librarySelection.items:[]} onSelect={(items,filters=libraryFilters)=>setLibrarySelection({filters,items})}/>
    :page==='library-detail'?<LibraryTraceDetail key={id} id={id} params={url.searchParams} onDeleted={traceId=>setLibrarySelection(current=>({...current,items:current.items.filter(item=>item.id!==traceId)}))}/>
    :page==='playground'?<Suspense fallback={<p role="status">正在加载 Playground…</p>}>
      <Playground key={url.searchParams.get('trace')} traceId={url.searchParams.get('trace')} initialSpan={url.searchParams.get('span')}/>
    </Suspense>
    :planned?<><div className="ws-heading"><h1>{planned}</h1></div><section className="ws-surface empty"><p>诊断知识库尚未开放。</p><a href="#/tasks">查看已有分析任务</a></section></>
    :<div className="empty"><h1>页面不存在</h1><p>请检查链接，或返回轨迹库。</p><a href="#/library">返回轨迹库</a></div>}</div>:null}</main></div></div></WorkspaceContext>
}
