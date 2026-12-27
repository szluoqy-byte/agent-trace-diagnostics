import type {AnalysisTask} from '../../workspace'

export type TaskKind = Exclude<AnalysisTask['kind'], 'failure_patterns' | undefined>

export const taskKindNames = {
  inspection:'结果质检',
  diagnosis:'轨迹诊断',
  discovery:'共性挖掘',
  improvement:'改进建议',
} satisfies Record<TaskKind,string>

// Only these four kinds can be created. Historical failure patterns remain readable.
export const taskKinds = Object.keys(taskKindNames) as TaskKind[]
export function taskKindLabel(kind:AnalysisTask['kind']) {
  return kind==='failure_patterns'?'历史失败模式':taskKindNames[kind??'diagnosis']
}

// Only generated labels are shortened. User-entered names and original trace titles stay intact.
function subject(text:string) {
  const chars=Array.from(text.trim().replace(/\s+/g,' '))
  return chars.length>28 ? chars.slice(0,27).join('')+'…' : chars.join('')
}

export function diagnosisName(rows:{title:string}[],files:{name:string}[]=[]) {
  const file=files.length===1 ? files[0].name.replace(/\.[^.]+$/,'') : ''
  if(file.trim() && rows.length>1)return subject(file)
  const first=subject(rows[0]?.title || file)
  if(!first)return taskKindNames.diagnosis
  return rows.length>1 ? first+' 等 '+rows.length+' 条' : first
}

export function improvementName(origin?:string|null) {
  const name=subject(origin??'')
  const label=taskKindNames.improvement
  return !name ? label : name.endsWith(label) ? name : name+' · '+label
}

// Recognize the suffixes from the old creation forms. Keep the stored name for search and export.
function splitName(name:string, improvement:boolean) {
  const plain=name.replace(/(?: · 副本(?: \d{1,6})?)+$/, '')
  const base=improvement?plain.replace(/(?: ·)? 改进建议 · \d{4}-\d{2}-\d{2}$/, ' · 改进建议'):plain
  const suffixes=name.slice(plain.length).matchAll(/ · 副本(?: (\d+))?/g)
  let index=0
  for(const suffix of suffixes)index=suffix[1]?Number(suffix[1]):index+1
  return {base,index}
}

function copySuffix(index:number) {
  return index===0?'':index===1?' · 副本':' · 副本 '+index
}

export function displayTaskName(name:string, improvement=false) {
  const {base,index}=splitName(name,improvement)
  return base+copySuffix(index)
}

export function copyName(name:string, improvement=false) {
  const {base,index}=splitName(name,improvement)
  const suffix=copySuffix(index+1)
  return base.slice(0,100-suffix.length).replace(/[\uD800-\uDBFF]$/, '').trimEnd()+suffix
}
