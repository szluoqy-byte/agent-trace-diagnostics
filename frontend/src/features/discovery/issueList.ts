export const priority={high:'高优先级',medium:'中优先级',low:'低优先级'}
const rank={high:0,medium:1,low:2}
export const pageSize=10

export function filterIssues<T extends {priority:keyof typeof priority;label:string;count:number}>(
  rows:T[],search:string,level:string,
){
  const query=search.trim().toLowerCase()
  return rows.filter(i=>(!level||i.priority===level)&&i.label.toLowerCase().includes(query))
    .sort((a,b)=>rank[a.priority]-rank[b.priority]||b.count-a.count)
}
