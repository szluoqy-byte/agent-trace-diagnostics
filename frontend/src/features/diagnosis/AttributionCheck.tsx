import type {Evidence,Report} from '../../types'

export default function AttributionCheck({check,onJump}:{
  check:Report['attribution_check'];onJump:(event:Evidence)=>void
}) {
  if(!check?.notes.length)return null
  return <section className="attribution-check" aria-label="归因核验">
    <strong>先核对归因依据</strong>{check.layer?<span>观察位置 · {check.layer}</span>:null}
    {check.notes.map(note=><p key={note.code}>{note.message}
      {note.steps.map(step=><button className="text-button" key={step} onClick={()=>onJump({step,quote:''})}>#{step}</button>)}
    </p>)}
  </section>
}
