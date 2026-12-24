// What a viewer opened in the file lists, remembered while the page stays open, so that a panel shows the same view when the viewer returns to it.
import { reactive } from 'vue'

const folders = new Map<string, Set<string>>()
// The opened folders of a file list
export function opened (key: string): Set<string> { let s = folders.get(key); if (!s) folders.set(key, s = new Set()); return s }

export const FEW = 10   // with more files than this, only the count is shown and the list is folded
const lists = new Map<string, { shown: boolean, open: Set<string>, last: string, field: string }>()
// Whether a task's output list is folded, its opened folders, and the output and field files opened last. `first` gives the folders to open at first, or null to start folded
export function remembered (key: string, first: () => string[] | null) { let s = lists.get(key); if (!s) { const dirs = first(); lists.set(key, s = reactive({ shown: !!dirs, open: new Set(dirs || []), last: '', field: '' })) } return s }
