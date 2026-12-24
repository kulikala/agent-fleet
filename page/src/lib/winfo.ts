// Information for worker tags (engine kind and icon name, colour, retired and display name, looked up by name). fleet.ts rebuilds it from the page data
import { reactive } from 'vue'

export interface WInfo { label: string; kind: string; icon: string | null; color: string; released: boolean; engine: string }
export const WINFO = reactive<Record<string, WInfo>>({})
// Display name of a worker: its label, else the internal name (name is used in record file names, so it does not change)
export const wname = (n: string): string => WINFO[n]?.label || n
