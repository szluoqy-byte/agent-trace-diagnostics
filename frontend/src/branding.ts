import type {EngineName} from './types'

export const PRODUCT_NAME = '天罗智能轨迹诊断'
export const engines = ['trajdebug', 'agentdebugx', 'chief'] as const
const algorithmNames: Record<EngineName,string> = {trajdebug:'TrajDebug', agentdebugx:'AgentDebugX', chief:'CHIEF'}

export function engineForAlgorithm(algorithm?:string) {
  return engines.find(engine=>algorithmNames[engine]===algorithm)
}

export function engineLabel(engine:EngineName) {
  return algorithmNames[engine] + '-S'
}

export function uiText(value:string|null|undefined) {
  return (value??'').replace(/\b(TrajDebug|AgentDebugX|CHIEF)(?:-S)?\b/gi, (_match, name:string) => engineLabel(name.toLowerCase() as EngineName))
    .replace(/TraceLens/gi,PRODUCT_NAME)
    .replace(/官方反馈模块/g,'改进建议').replace(/官方反馈/g,'改进建议').replace(/官方版本/g,'诊断版本')
}

export function sourceLabel(value:string) {
  if(value.includes('/THU-KEG/TrajDebug/'))return '公开评测数据'
  if(value.startsWith('TraceLens 合成示例'))return '历史合成数据'
  return value
}
