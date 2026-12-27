import OptionalText from '../../components/OptionalText'

export default function OutcomeDeviationField({value,onChange,disabled,shared=false}: {
  value:string; onChange:(value:string)=>void; disabled?:boolean; shared?:boolean
}) {
  return <OptionalText label="业务结果偏差分析" value={value} onChange={onChange} maxLength={5000} disabled={disabled}
    placeholder="例如，验收要求图表标明来源，第 5 页缺少引用。"
    hint={(shared?'仅用于本次标为失败的轨迹。':'可记录验收标准与实际偏差。') +
      '填写后，结果质检将跳过相应轨迹。失败诊断时会将说明发送给诊断模型。最多 5000 字。'}/>
}
