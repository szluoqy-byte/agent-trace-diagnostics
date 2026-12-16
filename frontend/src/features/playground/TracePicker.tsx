import {useState} from 'react'
import {Search} from 'lucide-react'
import {Dialog} from '../../components/Dialog'
import Pagination from '../../components/Pagination'
import {useTrajectoryFormats,useResource,useWorkspace} from '../../workspace'
import {dateLabel} from '../../api'
import type {LibraryPage} from '../traces/libraryState'

export default function TracePicker({onClose,onSelect,current}:{
  onClose:()=>void;onSelect:(id:string)=>void;current:string|null
}){
  const {formatLabel} = useTrajectoryFormats()
  const {refresh,version}=useWorkspace()
  const [text,setText]=useState('')
  const [search,setSearch]=useState('')
  const [page,setPage]=useState(1)
  const [size,setSize]=useState(10)
  const {data,loading,error}=useResource<LibraryPage>(
    '/trace-library?'+new URLSearchParams({search,page:String(page),page_size:String(size)}),version)
  return <Dialog title="从轨迹库选择" className="wide pg-picker" onClose={onClose}>
    <div className="modal-body">
      <form className="ws-filters" onSubmit={e=>{e.preventDefault();setSearch(text.trim());setPage(1)}}>
        <input type="search" aria-label="搜索轨迹" placeholder="轨迹名称、Agent 或轨迹 ID" value={text}
          maxLength={200} onChange={e=>setText(e.target.value)}/>
        <button className="secondary"><Search size={15}/>搜索</button>
      </form>
      <div className="ws-table-frame ws-surface">
        <div className="ws-table-scroll" key={search+'-'+page+'-'+size}>
          <table><thead><tr><th>轨迹</th><th>Agent</th><th>格式</th><th>入库时间</th><th>操作</th></tr></thead>
            <tbody>{data?.items.map(item=><tr key={item.id}>
              <td>{item.title}<small title={item.id}>{item.steps} 步 · {item.id.slice(0,8)}</small></td>
              <td>{item.agent_name||'—'}</td><td>{formatLabel(item.input_format??'')}</td>
              <td>{dateLabel(item.created_at)}</td>
              <td><button className="text-button" disabled={item.id===current} onClick={()=>onSelect(item.id)}>
                {item.id===current?'当前轨迹':'带入请求'}
              </button></td>
            </tr>)}</tbody>
          </table>
          {error?<p role="alert" className="error-inline">{error} <button className="text-button" onClick={refresh}>重试</button></p>
            :!data?.items.length?<div className="empty" role="status">{loading?'正在加载轨迹…':'未找到轨迹。'}</div>:null}
        </div>
        <Pagination page={page} pages={Math.max(1,data?.pages??1)} total={data?.total??0} pageSize={size}
          loading={loading} onPage={setPage} onSize={n=>{setSize(n);setPage(1)}}/>
      </div>
    </div>
    <footer><a className="secondary" href="#/library">前往轨迹库导入</a><button className="secondary" onClick={onClose}>取消</button></footer>
  </Dialog>
}
