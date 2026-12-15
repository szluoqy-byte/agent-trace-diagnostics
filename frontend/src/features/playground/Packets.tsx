import {useState} from 'react'
import {Download} from 'lucide-react'
import {Dialog} from '../../components/Dialog'
import {useResource} from '../../workspace'
import type {Packet, PacketBody} from './replayRequest'

export function PacketPreview({packet, onClose}: {packet:Packet; onClose:()=>void}) {
  function download() {
    const url = URL.createObjectURL(new Blob([packet.body], {type:packet.is_json ? 'application/json' : 'text/plain;charset=utf-8'}))
    const link = document.createElement('a')
    link.href = url
    link.download = packet.filename + (packet.is_json ? '.json' : '.txt')
    document.body.append(link)
    link.click()
    link.remove()
    window.setTimeout(() => URL.revokeObjectURL(url), 1000)
  }

  return <Dialog title={packet.title} className="playground-packet" onClose={onClose}>
    <p className="playground-panel-note muted">{packet.description}</p>
    <pre tabIndex={0} aria-label="报文内容">{packet.body}</pre>
    <footer><button type="button" className="primary" onClick={download}><Download size={15} aria-hidden="true"/>下载报文</button></footer>
  </Dialog>
}

export function CapturedPacket({path, title, onClose}: {path:string; title:string; onClose:()=>void}) {
  const [offset, setOffset] = useState(0)
  const {data, loading, error} = useResource<PacketBody & {next_offset:number|null}>(path + '&offset=' + offset)
  return <Dialog title={title} className="playground-packet" onClose={onClose}>
    {loading ? <p role="status">正在读取报文…</p> : null}
    {error ? <p role="alert">{error}</p> : null}
    {data?<p className="playground-panel-note muted">第 {offset/64000+1} 段 · {data.next_offset?'可继续翻页':'当前为最后一段'} · 下载包含所有分段。</p>:null}
    <pre key={offset} tabIndex={0} aria-label="报文内容">{data?.body}</pre>
    <footer>
      <button type="button" className="secondary" disabled={loading || offset === 0}
        onClick={()=>setOffset(Math.max(0,offset-64000))}>上一段</button>
      <button type="button" className="secondary" disabled={loading || data?.next_offset == null}
        onClick={()=>setOffset(data?.next_offset ?? offset)}>下一段</button>
      <a className="primary" href={'/api' + path + '&download=true'} download><Download size={15} aria-hidden="true"/>下载完整报文</a>
    </footer>
  </Dialog>
}
