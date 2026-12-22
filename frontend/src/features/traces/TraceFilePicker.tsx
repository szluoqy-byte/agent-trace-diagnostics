import {useId, useRef, useState} from 'react'
import {Upload} from 'lucide-react'
import {useTrajectoryFormats} from '../../workspace'

const uploadTemplates = [
  {format:'deepagent', file:'deepagent-template.json', suffix:' JSON'},
  {format:'otel_genai', file:'otel-genai-template.json'},
  {format:'otel_genai', file:'otel-genai-batch-template.json', suffix:' 批量'},
  {format:'gdeclaw', file:'gdeclaw-template.zip', suffix:' ZIP'},
  {format:'ams_noc_cowork', file:'ams-noc-cowork-template.json', suffix:' JSON'},
  {format:'ams_troubleshooting', file:'ams-troubleshooting-template.json', suffix:' JSON'},
]

export default function TraceFilePicker({target, onFiles, pending, disabled=false, hasFiles=false}: {
  target:'library'|'task'; onFiles:(files:File[])=>void; pending:boolean; disabled?:boolean; hasFiles?:boolean
}) {
  const {formats, formatLabel, uploadAccept} = useTrajectoryFormats()
  const templates = uploadTemplates.filter(template=>formats.some(({id})=>id===template.format))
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
      <span id={limitsId}>单个文件最多 10 MB，每次上传最多 20 MB，{library ? '每批最多 50 条轨迹' : '每个任务最多 500 条轨迹'}</span>
      <span className="primary">{buttonText}</span>
    </button>
    {templates.length ? <div className="ws-template-links" role="group" aria-label="下载轨迹模板">
      <span>没有轨迹文件？下载模板</span>
      {templates.map(({format,file,suffix})=><a key={file} href={'/templates/'+file} download>{formatLabel(format)}{suffix}</a>)}
    </div> : null}
  </div>
}
