// Render only simple emphasis and well-formed pipe tables. Archive text never becomes active HTML.
function emphasis(text:string) {
  return text.split(/(\*\*[^*\n]+\*\*)/g).map((part,i)=>i%2 ? <strong key={i}>{part.slice(2,-2)}</strong> : part)
}

export default function ReplyText({text}:{text:string}) {
  return <>{text.split(/\n\s*\n/).map((chunk,index)=>{
    const rows = chunk.trim().split('\n')
    const cells = rows.map(line=>line.trim().slice(1,-1).split('|').map(value=>value.trim()))
    if (rows.length>2 && rows.every(line=>/^\s*\|.*\|\s*$/.test(line))
        && cells[1].every(value=>/^:?-{3,}:?$/.test(value)) && cells.every(row=>row.length===cells[0].length)) {
      return <div key={index} className="trace-reply-table"><table>
        <thead><tr>{cells[0].map((value,i)=><th key={i}>{emphasis(value)}</th>)}</tr></thead>
        <tbody>{cells.slice(2).map((row,i)=><tr key={i}>{row.map((cell,j)=><td key={j}>{emphasis(cell)}</td>)}</tr>)}</tbody>
      </table></div>
    }
    return <p key={index}>{emphasis(chunk)}</p>
  })}</>
}
