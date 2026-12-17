export function playgroundLink(traceId: string, spanId?: string) {
  const params = new URLSearchParams({trace:traceId})
  if (spanId) params.set('span', spanId)
  return '#/playground?' + params
}

export const responseLabels: Record<string,string> = {
  content:'返回内容', refusal:'拒绝原因', tool_calls:'工具调用', function_call:'函数调用', error:'错误',
}

export function display(value:unknown) {
  return typeof value === 'string' ? value : JSON.stringify(value, null, 2)
}

export function formatJson(text:string):string|null {
  try {
    const value = JSON.parse(text, (_key, item)=>{
      if (typeof item==='number' && Number.isInteger(item) && !Number.isSafeInteger(item)) {
        throw new RangeError('Preserve the original number in the preview')
      }
      return item
    })
    return JSON.stringify(value, null, 2)
  } catch {
    return null
  }
}

export interface PlaygroundModel {id:string; name:string; model:string; is_default:boolean; request_parameters?:Record<string,unknown>}
export interface TraceInput {
  title:string
  calls:{id:string; label:string}[]
  selected_span:string | null
  parameters:Parameters
  capture?:{mode:'captured'|'reconstructed'|'partial'; unsupported:string[]; original_model?:string; request_packet:boolean; finish_reason?:string}
  original_output:({format:string; message:Record<string,unknown>; partial?:boolean;
    reconstructed?:boolean; finish_reason?:string} & PacketBody) | null
}
export interface ModelResult {
  model:string
  duration_seconds:number
  finish_reason?:string
  usage:{prompt_tokens?:number; completion_tokens?:number; total_tokens?:number}
  message:Record<string,unknown>
  raw_response:string
  effective_parameters:Record<string,unknown>
}

export interface PacketBody {body:string; is_json:boolean}
export type Packet = PacketBody & {title:string; description:string; filename:string}
export type Message = Record<string, unknown> & {role:string;content?:unknown}
export type Parameters = Record<string,unknown> & {messages:Message[]}
export type Run = ModelResult & {
  id:number; span:string; input:string; connectionId:string; connectionName:string; defaults:string; time:string
}
export const emptyRequest = JSON.stringify({messages:[{role:'user', content:''}]}, null, 2)
export const historyLimit=6

export function parseRequest(text:string):{value:Parameters|null;error:string} {
  let value
  try {
    value=JSON.parse(text)
  } catch (e) {
    const message=(e as Error).message
    const offset=/position (\d+)/.exec(message)
    const lines=text.slice(0,offset?Number(offset[1]):text.length).split('\n')
    return {value:null,error:'JSON 格式有误，请检查第 '+lines.length+' 行第 '+(lines.at(-1)!.length+1)+' 列附近。'}
  }
  if(!value || !Array.isArray(value.messages)||!value.messages.length){
    return {value:null,error:'请求需要包含非空的 messages 数组。'}
  }
  const missing=value.messages.findIndex((item:unknown)=>!item||typeof item!=='object'||!('role' in item)||typeof item.role!=='string')
  if(missing>=0)return {value:null,error:'messages['+missing+'] 需要包含 role。'}
  return {value,error:''}
}

export function requestError(body:Parameters) {
  if(body.max_tokens!=null && body.max_completion_tokens!=null)return 'max_tokens 和 max_completion_tokens 只能填写其中一项。'
  for(const [key,max] of [['temperature',2],['top_p',1],['max_tokens',131072],['max_completion_tokens',131072]] as const){
    const val=body[key]
    if(val==null)continue
    if(max>2){
      if(typeof val!=='number'||!Number.isInteger(val)||val<1||val>max)return key+' 需要 1 至 131072 的整数。'
    }else if(typeof val!=='number'||val<0||val>max)return key+' 需要 0 至 '+max+' 的数值。'
  }
  if(!body.messages.some(m=>m.function_call||m.tool_calls||m.refusal||(typeof m.content==='string'?m.content.trim():m.content))){
    return '请至少填写一条有内容的消息。'
  }
  const last=body.messages.at(-1)
  if(last?.role==='user'&&!(typeof last.content==='string'?last.content.trim():Array.isArray(last.content)&&last.content.length)){
    return '请填写最后一条用户消息。'
  }
  return ''
}
