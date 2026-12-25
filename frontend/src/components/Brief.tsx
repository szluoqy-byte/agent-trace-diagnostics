import {useState} from 'react'

export default function Brief({text,limit=160}: {text:string; limit?:number}) {
  const [expanded,setExpanded] = useState(false)
  if (text.length<=limit) return <>{text}</>
  const prefix = text.slice(0,limit).replace(/[\uD800-\uDBFF]$/, '')
  const boundary = Math.max(prefix.lastIndexOf('。'),prefix.lastIndexOf('. '),prefix.lastIndexOf('\n'))
  const preview = boundary>limit/3 ? prefix.slice(0,boundary+1) : prefix+'…'
  return <>{expanded ? text : preview}{' '}
    <button type="button" className="text-button" aria-expanded={expanded} onClick={()=>setExpanded(!expanded)}>
      {expanded ? '收起' : '展开全文'}
    </button>
  </>
}
