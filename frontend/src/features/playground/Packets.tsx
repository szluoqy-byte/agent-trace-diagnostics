import {useState, type ReactNode} from 'react'
import {Download} from 'lucide-react'
import {Dialog} from '../../components/Dialog'
import {useResource} from '../../workspace'
import {formatJson, type Packet, type PacketBody} from './replayRequest'

function PacketDialog({title, body, offset, onClose, children, actions}: {
  title:string; body?:string; offset?:number; onClose:()=>void; children?:ReactNode; actions:ReactNode
}) {
  return <Dialog title={title} className="playground-packet" onClose={onClose}>
    {children}
    {body!=null?<pre key={offset} tabIndex={0} aria-label="报文内容">{body}</pre>:null}
    <footer>{actions}</footer>
  </Dialog>
}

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

  const body = packet.is_json ? formatJson(packet.body) ?? packet.body : packet.body
  return <PacketDialog title={packet.title} body={body} onClose={onClose}
    actions={<button type="button" className="primary" onClick={download}><Download size={15} aria-hidden="true"/>下载报文</button>}>
    <p className="playground-panel-note muted">{packet.description}</p>
  </PacketDialog>
}

export function CapturedPacket({path, title, onClose}: {path:string; title:string; onClose:()=>void}) {
  const [offset, setOffset] = useState(0)
  const {data, loading, error} = useResource<PacketBody & {next_offset:number|null}>(path + '&offset=' + offset)
  // The API formats the entire archive packet before splitting it into pages.
  return <PacketDialog offset={offset} title={title} body={data?.body} onClose={onClose}
    actions={<>
      <button type="button" className="secondary" disabled={loading || offset === 0}
        onClick={()=>setOffset(Math.max(0,offset-64000))}>上一段</button>
      <button type="button" className="secondary" disabled={loading || data?.next_offset == null}
        onClick={()=>setOffset(data?.next_offset ?? offset)}>下一段</button>
      <a className="primary" href={'/api' + path + '&download=true'} download><Download size={15} aria-hidden="true"/>下载完整报文</a>
    </>}>
    {loading ? <p className="playground-panel-note" role="status">正在读取报文…</p> : null}
    {error ? <p className="playground-panel-note" role="alert">{error}</p> : null}
    {data?<p className="playground-panel-note muted">第 {offset/64000+1} 段 · {data.next_offset?'可继续翻页':'当前为最后一段'} · 下载包含所有分段。</p>:null}
  </PacketDialog>
}
