import {useId} from 'react'

const maxDeviationLength = 5000

export default function OutcomeDeviationField({value,onChange,disabled,shared=false}: {
  value:string; onChange:(value:string)=>void; disabled?:boolean; shared?:boolean
}) {
  const id = useId()
  return <label className="outcome-deviation-field">
    业务结果偏差分析（可选，最多 {maxDeviationLength} 个字符）
    <textarea rows={4} maxLength={maxDeviationLength} value={value} disabled={disabled} aria-describedby={id}
      placeholder="例如：验收要求 PPT 每张图表标明来源，第 5 页缺少引用。"
      onChange={event=>onChange(event.target.value)}/>
    <small className="muted" id={id}>{shared
      ? '仅应用于本次标为失败的轨迹，并发送给诊断模型。各轨迹偏差不同时，可在轨迹详情逐条填写。'
      : '可填写验收标准、实际偏差和可核对的线索。说明会作为事后验收上下文发送给诊断模型。'}</small>
  </label>
}
