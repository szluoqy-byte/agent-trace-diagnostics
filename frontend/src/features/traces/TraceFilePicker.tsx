import {useId, useRef, useState} from 'react'
import {Upload} from 'lucide-react'
import {useTrajectoryFormats} from '../../workspace'

export default function TraceFilePicker({target, onFiles, pending, disabled=false, hasFiles=false}: {
  target:'library'|'task'; onFiles:(files:File[])=>void; pending:boolean; disabled?:boolean; hasFiles?:boolean
}) {
  const {formats, uploadAccept} = useTrajectoryFormats()
  const extensions=Array.from(new Set(formats.flatMap(format=>format.extensions))).map(ext=>ext.slice(1).toUpperCase())
  const templates = formats.flatMap(({id,template}) => template ? [{id,...template}] : [])
  const input = useRef<HTMLInputElement>(null)
  const limitsId = useId()
  const [dragging, setDragging] = useState(false)
  const library = target === 'library'
  const locked = pending || disabled
  const buttonText = hasFiles ? '添加文件' : '选择文件'
  const progress = library ? '正在导入轨迹…' : '正在校验轨迹文件…'

  function select(files:FileList | null) {
    if (!locked && files?.length) onFiles(Array.from(files))
  }

  return <div className="trace-file-picker">
    <input ref={input} type="file" hidden multiple accept={uploadAccept} disabled={locked}
      aria-label={library ? '选择要导入的轨迹文件' : '选择轨迹文件'}
      onChange={event => {
        select(event.currentTarget.files)
        event.currentTarget.value = ''
      }}/>
    <button type="button" className={dragging && !locked ? 'ws-upload dragging' : 'ws-upload'}
      aria-label={pending ? progress : buttonText} aria-describedby={limitsId} aria-busy={pending} disabled={locked}
      onClick={() => input.current?.click()}
      onDragOver={event => {
        event.preventDefault()
        if (!event.dataTransfer?.types?.includes('Files')) return
        event.dataTransfer.dropEffect = locked ? 'none' : 'copy'
        if (!locked) setDragging(true)
      }}
      onDragLeave={() => setDragging(false)}
      onDrop={event => {
        event.preventDefault()
        setDragging(false)
        select(event.dataTransfer.files)
      }}>
      <Upload size={26} aria-hidden="true"/>
      <strong aria-live="polite">{pending ? progress : dragging ? '松开以添加文件' : '将轨迹文件拖到此处'}</strong>
      <span id={limitsId}>{extensions.length?extensions.join(' / ')+' · ':null}单文件 10 MB，单次共 20 MB，{library ? '每批最多 50 条轨迹' : '每个任务最多 500 条轨迹'}</span>
      <span className="primary">{buttonText}</span>
    </button>
    {templates.length ? <div className="ws-template-links" role="group" aria-label="下载轨迹模板">
      <span>下载模板</span>
      {templates.map(({id,file,label})=><a key={id} href={'/templates/'+encodeURIComponent(file)} download>{label}</a>)}
    </div> : null}
  </div>
}
