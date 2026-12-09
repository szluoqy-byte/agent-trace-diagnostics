export function revealTraceItem(viewport: HTMLElement, item: HTMLElement, anchor: HTMLElement) {
  function align() {
    if (!viewport.clientHeight) return
    const offset = anchor.getBoundingClientRect().top - viewport.getBoundingClientRect().top
    if (Math.abs(offset - 12) > 1) {
      viewport.scrollTo({top:viewport.scrollTop + offset - 12, behavior:'instant'})
    }
  }

  let frame = requestAnimationFrame(() => {
    item.focus({preventScroll:true})
    align()
    // Scrolling can lay out previously skipped rows and change the target's offset.
    frame = requestAnimationFrame(align)
  })
  return () => cancelAnimationFrame(frame)
}
