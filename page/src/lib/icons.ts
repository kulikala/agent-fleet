// The Lucide icons of the page. They are registered globally by name, so both template tags (<triangle-alert>)
// and name strings in data (such as `ic` of STATES, <component :is="'CircleCheck'">) resolve
import type { App, Component } from 'vue'
import * as lucide from '@lucide/vue'
import {
  ArrowDown, ArrowLeft, ArrowUp, Ban, ChartArea, Check, ChevronDown, ChevronRight, ChevronUp, Circle, CircleCheck, ClipboardCopy, CircleMinus, CirclePause, CirclePlay,
  CircleStop, CodeXml, Coins, ExternalLink, EyeOff, File, FileQuestion, FileSymlink, FileText, FilterX, Folder, FolderOpen, FolderX, History, Hourglass, Info, KeyRound, LayoutDashboard, ListChecks, ListPlus, LoaderCircle,
  MessageSquare, Monitor, MoreHorizontal, MousePointerClick, OctagonX, Pencil, Pin, Play, Plus, RefreshCw, RotateCcw, ScrollText, Send, Settings,
  SlidersHorizontal, Sparkles, SquareTerminal, TriangleAlert, Undo2, Upload, UserMinus, UserPlus, Users, X
} from '@lucide/vue'

const ICONS = {
  ArrowDown, ArrowLeft, ArrowUp, Ban, ChartArea, Check, ChevronDown, ChevronRight, ChevronUp, Circle, CircleCheck, ClipboardCopy, CircleMinus, CirclePause, CirclePlay,
  CircleStop, CodeXml, Coins, ExternalLink, EyeOff, File, FileQuestion, FileSymlink, FileText, FilterX, Folder, FolderOpen, FolderX, History, Hourglass, Info, KeyRound, LayoutDashboard, ListChecks, ListPlus, LoaderCircle,
  MessageSquare, Monitor, MoreHorizontal, MousePointerClick, OctagonX, Pencil, Pin, Play, Plus, RefreshCw, RotateCcw, ScrollText, Send, Settings,
  SlidersHorizontal, Sparkles, SquareTerminal, TriangleAlert, Undo2, Upload, UserMinus, UserPlus, Users, X
}

// The icon of an engine: the Lucide icon the status names (`engines[].icon`), or a generic one when the status names
// none or one that does not exist
export const namedIcon = (name: unknown): Component | null => (typeof name === 'string' && /^[A-Z][A-Za-z0-9]*$/.test(name) && (lucide as Record<string, any>)[name]) || null
export const engineIcon = (name: unknown): Component => namedIcon(name) || lucide.Bot

export const icons = { install (app: App) { for (const [n, c] of Object.entries(ICONS)) app.component(n, c) } }
