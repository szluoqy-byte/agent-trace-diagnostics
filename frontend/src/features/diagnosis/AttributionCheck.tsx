import type {Evidence,Report,ReviewReason} from '../../types'

export default function AttributionCheck({check,reasons=check?.notes,onJump}:{
  check:Report['attribution_check'];reasons?:ReviewReason[];onJump?:(event:Evidence)=>void
}) {
  if(!reasons?.length)return null
  const link=(step:number,key:string)=>onJump
    ? <button type="button" key={key} className="text-button" onClick={()=>onJump({step,quote:''})}>#{step}</button>
    : <span key={key}>#{step}</span>
  return <section className="attribution-check" aria-label="归因核验">
    <strong>建议复核原因</strong>{check?.layer?<span>观察位置 · {check.layer}</span>:null}
    {reasons.map(note=>{
      const parts=note.message.split(/(#\d+)/)
      return <p key={note.code}>
        {parts.map((part,index)=>{
          if(index%2===0||!onJump)return part
          const step=Number(part.slice(1))
          return note.steps.includes(step)?link(step,'inline-'+index):part
        })}
        {note.steps.filter(step=>!parts.includes('#'+step)).map(step=>link(step,'step-'+step))}
      </p>
    })}
  </section>
}
