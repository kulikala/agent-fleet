// Choose the rows that set the column widths. A table draws only the visible rows, so the row with the longest text in each column is kept aside to stop the widths changing on scroll
let ctx: CanvasRenderingContext2D | null = null
const real = (s: string) => {
  if (!ctx) { ctx = document.createElement('canvas').getContext('2d')!; ctx.font = '13px ' + getComputedStyle(document.body).fontFamily }
  return ctx.measureText(s).width
}
const rough = (s: string) => { let n = s.length; for (let i = 0; i < s.length; i++) if (s.charCodeAt(i) > 255) n++; return n }

// Make a function that chooses rows from the column texts (texts) of one table. Text lengths are remembered per row
export function widestBy (texts: (x: any) => (string | number | null | undefined)[]) {
  const known = new WeakMap<any, number[]>()
  const KEEP = 4   // number of candidates chosen by character count; one is picked among them by real width
  return (items: any[]): any[] => {
    const best: { n: number, x: any }[][] = []
    for (const x of items) {
      let w = known.get(x)
      if (!w) known.set(x, w = texts(x).map(s => rough(String(s ?? ''))))
      for (let c = 0; c < w.length; c++) {
        const top = best[c] ||= []
        if (!w[c] || (top.length === KEEP && w[c] <= top[KEEP - 1].n)) continue
        top.push({ n: w[c], x })
        top.sort((a, b) => b.n - a.n)
        if (top.length > KEEP) top.pop()
      }
    }
    return [...new Set(best.flatMap((top, c) => top.length ? [top.map(o => ({ x: o.x, w: real(String(texts(o.x)[c] ?? '')) })).reduce((a, b) => b.w > a.w ? b : a).x] : []))]
  }
}
