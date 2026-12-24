// Mark the ends of horizontally scrolling blocks that have more content (data-fl, data-fr). CSS applies a fade according to the marks
import type { Directive } from 'vue'

type XEl = HTMLElement & { _xf?: () => void; _xro?: ResizeObserver }

export const xfade: Directive<XEl> = {
  mounted (el) {
    const f = () => { const m = el.scrollWidth - el.clientWidth; el.dataset.fl = el.scrollLeft > 2 ? '1' : ''; el.dataset.fr = el.scrollLeft < m - 2 ? '1' : '' }
    el._xf = f
    el.addEventListener('scroll', f, { passive: true })
    el._xro = new ResizeObserver(f)
    el._xro.observe(el)
    if (el.firstElementChild) el._xro.observe(el.firstElementChild)
    requestAnimationFrame(f)
  },
  updated (el) { requestAnimationFrame(() => el._xf?.()) },
  unmounted (el) { if (el._xf) el.removeEventListener('scroll', el._xf); el._xro?.disconnect() }
}
