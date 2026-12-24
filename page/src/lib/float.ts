// Opening, closing and placing dropdown lists (selection, filter, overflow menu). The list is moved to body (Teleport) and fixed to the viewport,
// so that side panels, table headers and scroll frames do not cover it.
// It opens upward when it does not fit below, and aligns its right edge to the button when it would overflow on the right. When neither side is tall enough it opens on the larger one and is shortened.
// While open, scrolling or resizing places it again next to the button. It closes when the button scrolls out of its frame. A press outside closes it; Esc closes it and returns focus to the button.
// The list is not next to the button in the DOM, so on opening, focus moves to the selected item (or the first one), and it closes when focus leaves both the button and the list
import { nextTick, onMounted, onUnmounted, ref, watch, type Ref } from 'vue'

const GAP = 4
const EDGE = 8
// On narrow screens an item is 40px high, so use a height that shows up to 8 items without scrolling
const maxH = () => window.innerWidth <= 800 ? 344 : 300

function place (b: HTMLElement, el: HTMLElement) {
  // From the filter bar of narrow screens (bottom edge), show the list from below as a full-width sheet
  if (window.innerWidth <= 800 && b.closest('.pane > .cbar')) {
    Object.assign(el.style, { position: 'fixed', top: 'auto', bottom: '64px', left: EDGE + 'px', right: EDGE + 'px', minWidth: '0', maxHeight: maxH() + 'px' })
    return
  }
  const r = b.getBoundingClientRect()
  // Measure after making the width depend on the content and the button (CSS min-width: 100% would be the viewport width)
  Object.assign(el.style, { maxHeight: maxH() + 'px', minWidth: r.width + 'px', left: '0px', right: 'auto' })
  const w = el.offsetWidth
  const below = window.innerHeight - r.bottom - GAP - EDGE
  const above = r.top - GAP - EDGE
  const want = Math.min(el.scrollHeight + 2, maxH())
  const up = want > below && above > below
  const h = Math.min(want, up ? above : below)
  // Right-aligned lists (such as the overflow menu) align their right edge to the button; on overflow to the left, move the left edge to the screen edge
  const right = el.classList.contains('right') || r.left + w > window.innerWidth - EDGE
  // Keep the list inside the screen even when the button is partly off screen
  const left = Math.min(Math.max(EDGE, right ? r.right - w : r.left), Math.max(EDGE, window.innerWidth - EDGE - w))
  Object.assign(el.style, { position: 'fixed', minWidth: r.width + 'px', maxHeight: h + 'px', top: (up ? r.top - GAP - h : r.bottom + GAP) + 'px', left: left + 'px', right: 'auto', bottom: 'auto' })
}

// Whether the centre of the button is visible within the screen and its scroll frames
function visible (b: HTMLElement) {
  const r = b.getBoundingClientRect()
  const x = r.left + r.width / 2
  const y = r.top + r.height / 2
  if (!r.width || x < 0 || y < 0 || x > window.innerWidth || y > window.innerHeight) return false
  for (let p = b.parentElement; p && p !== document.body; p = p.parentElement) {
    const { overflowX, overflowY } = getComputedStyle(p)
    if (overflowX === 'visible' && overflowY === 'visible') continue
    const c = p.getBoundingClientRect()
    if ((overflowX !== 'visible' && (x < c.left || x > c.right)) || (overflowY !== 'visible' && (y < c.top || y > c.bottom))) return false
  }
  return true
}

export function useFloat (root: Ref<HTMLElement | null>, btn: Ref<HTMLElement | null>, list: Ref<HTMLElement | null>) {
  const open = ref(false)
  let frame = 0
  const follow = () => {
    frame = 0
    if (!open.value || !btn.value || !list.value) return
    if (!visible(btn.value)) { open.value = false; return }
    const y = list.value.scrollTop
    place(btn.value, list.value)
    list.value.scrollTop = y
  }
  const onScroll = (e?: Event) => { if (e?.target instanceof Node && list.value?.contains(e.target)) return; frame ||= requestAnimationFrame(follow) }
  const inside = (t: EventTarget | null) => t instanceof Node && (!!root.value?.contains(t) || !!list.value?.contains(t))
  const onDoc = (e: Event) => { if (!inside(e.target)) open.value = false }
  const onFocus = (e: FocusEvent) => { if (open.value && !inside(e.target)) open.value = false }
  const focusFirst = (el: HTMLElement) => {
    const f = el.querySelector<HTMLElement>('[aria-selected="true"]:not([aria-disabled="true"])') || el.querySelector<HTMLElement>('button:not([disabled]):not([aria-disabled="true"]), input:not([disabled])')
    f?.focus({ preventScroll: true })
  }
  const unlisten = () => { cancelAnimationFrame(frame); frame = 0; window.removeEventListener('scroll', onScroll, true); window.removeEventListener('resize', onScroll) }
  watch(open, v => {
    if (v) {
      nextTick(() => { if (btn.value && list.value) { place(btn.value, list.value); focusFirst(list.value) } })
      window.addEventListener('scroll', onScroll, true); window.addEventListener('resize', onScroll)
    } else unlisten()
  })
  onMounted(() => { document.addEventListener('pointerdown', onDoc); document.addEventListener('focusin', onFocus) })
  onUnmounted(() => { document.removeEventListener('pointerdown', onDoc); document.removeEventListener('focusin', onFocus); unlisten() })
  const esc = (e: KeyboardEvent) => { if (open.value) { e.stopPropagation(); open.value = false; btn.value?.focus() } }
  return { open, esc }
}
