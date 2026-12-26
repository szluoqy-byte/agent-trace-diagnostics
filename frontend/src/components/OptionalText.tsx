import {useId,useState} from 'react'
import {ChevronDown} from 'lucide-react'

type Props = {
  label:string; value:string; onChange:(value:string)=>void; maxLength:number
  placeholder?:string; hint?:string; disabled?:boolean
}

export default function OptionalText({label,value,onChange,maxLength,placeholder,hint,disabled}:Props) {
  const [expanded,setExpanded]=useState(()=>!!value.trim())
  const id=useId()
  return <div className="optional-text">
    <button type="button" className="text-button" aria-expanded={expanded} aria-controls={id}
      disabled={disabled} onClick={()=>setExpanded(!expanded)}>
      <ChevronDown size={14} aria-hidden="true"/>{label}（{value.trim()?'已填写':'选填'}）
    </button>
    <div hidden={!expanded} id={id}>
      <textarea rows={3} value={value} disabled={disabled} maxLength={maxLength} aria-label={label}
        aria-describedby={hint?id+'-hint':undefined} placeholder={placeholder} onChange={e=>onChange(e.target.value)}/>
      {hint?<small id={id+'-hint'}>{hint}</small>:null}
    </div>
  </div>
}
