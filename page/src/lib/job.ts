// The table of the job definition tab: turns the content of job.yaml into rows that describe each item
import { capName } from './caps'
import { t } from './i18n'
import { linkLabel, linkUrl, placePath } from './output'

export interface Place { root: 'in' | 'out', path: string, url: string, urlLabel: string }
export interface JobCtx { d: any, allCols: { key: string, label: string }[], stageNames: string[], stageLabel: (s: string) => string, activeRunners: any[], engineLabel: (r: any) => string }
export function describeJob ({ d, allCols, stageNames, stageLabel, activeRunners, engineLabel }: JobCtx) {
  const j = d?.job || {}
  const hasOut = !!placePath(d, 'out')
  const tasks = d?.tasks || []
  const ws = tasks.map(x => x.weight ?? 1)
  const out = []
  const add = (label, lines, places: Place[] = []) => { lines = lines.filter(l => l != null && l !== ''); if (lines.length) out.push({ label, lines, places }) }
  const js = v => (typeof v === 'string' ? v : JSON.stringify(v))
  const sortLabel = (s: string) => {
    if (s === 'priority desc') return t('ui.job.sort.priority_desc')
    if (s === 'priority asc') return t('ui.job.sort.priority_asc')
    const m = /^(.*?) (desc|asc)$/.exec(s)
    const field = m ? m[1] : s
    const name = field === 'priority' ? t('ui.job.sort.priority') : field === 'weight' ? t('ui.job.sort.weight') : field
    return !m ? name : m[2] === 'desc' ? t('ui.job.sort.desc', { name }) : t('ui.job.sort.asc', { name })
  }
  const dots = (items: string[]) => items.join(t('ui.job.list_dot'))
  const list = (items: any[]) => items.join(t('ui.common.list_sep'))
  add(t('ui.job.content.label'), [j.title, j.description])
  // Where the job definition is kept, as a place every machine can resolve ('' when it is outside the roots and the home folder)
  add(t('ui.job.folder.label'), [typeof j.def_dir === 'string' ? j.def_dir : ''])
  add(t('ui.job.places.label'), [
    j.publish === 'direct' ? t('ui.job.places.direct') : hasOut ? t('ui.job.places.copy') : '',
    hasOut && j.output_shared === false ? t('ui.job.places.local_only') : '',
    hasOut ? t('ui.job.places.per_task') : ''
  ], (['in', 'out'] as const).filter(root => placePath(d, root)).map(root => ({ root, path: placePath(d, root), url: linkUrl(d, root), urlLabel: linkLabel(d, root) })))
  const src = j.tasks_source
  add(t('ui.job.tasks.label'), [
    t('ui.job.tasks.count', { count: tasks.length }),
    ws.length ? t('ui.job.tasks.weight', { min: ws.reduce((a, b) => Math.min(a, b)), max: ws.reduce((a, b) => Math.max(a, b)), total: ws.reduce((a, b) => a + b, 0) }) : '',
    t('ui.job.tasks.vars', { vars: dots(allCols.map(c => c.label === c.key ? c.key : t('ui.job.tasks.var', { label: c.label, key: c.key }))) }),
    src?.command ? t('ui.job.tasks.command', { command: src.command }) : '',
    src?.glob ? t('ui.job.tasks.glob', { glob: js(src.glob) }) : '',
    src?.id_pattern || j.id_pattern ? t('ui.job.tasks.id_pattern', { pattern: src?.id_pattern || j.id_pattern }) : ''
  ])
  const afterN = tasks.filter(x => x.after && x.after.length).length
  add(t('ui.job.order.label'), [
    stageNames.length > 1 ? t('ui.job.order.stages', { stages: stageNames.map((s, i) => `${i + 1}. ${stageLabel(s)}`).join(' → ') }) : '',
    afterN ? t('ui.job.order.after', { count: afterN }) : '',
    j.order?.sort ? t('ui.job.order.sort', { order: list(j.order.sort.map(sortLabel)) }) : ''
  ])
  const p = j.parallel || {}
  add(t('ui.job.parallel.label'), [
    p.max_total != null ? t('ui.job.parallel.max_total', { max: p.max_total }) : '',
    p.default ? t('ui.job.parallel.engine_default', { values: dots(Object.entries(p.default).map(([k, v]) => `${k} ${v}`)) }) : '',
    t('ui.job.parallel.worker_total', { total: activeRunners.reduce((a, r) => a + (r.concurrency || 0), 0) })
  ])
  const a = j.assignment || {}
  add(t('ui.job.claim.label'), [
    a.claim_settle_seconds != null ? t('ui.job.claim.settle', { count: a.claim_settle_seconds }) : ''
  ])
  add(t('ui.job.prompt.label'), [j.prompt?.template ? t('ui.job.prompt.template', { template: j.prompt.template }) : ''])
  const dn = j.done || {}
  add(t('ui.job.done.label'), [
    dn.files?.length ? t('ui.job.done.files', { files: list(dn.files) }) : '',
    dn.command ? t('ui.job.done.command', { command: dn.command }) : '',
    dn.reported ? t('ui.job.done.reported') : ''
  ])
  add(t('ui.job.hooks.label'), [
    j.setup?.command ? t('ui.job.hooks.setup', { command: j.setup.command }) : '',
    j.finish?.command ? t('ui.job.hooks.finish', { command: j.finish.command }) : ''
  ])
  const l = j.limits || {}
  add(t('ui.job.limits.label'), [
    l.timeout_minutes != null ? t('ui.job.limits.timeout', { count: l.timeout_minutes }) : '',
    l.retries != null ? t('ui.job.limits.retries', { count: l.retries }) : '',
    l.quick_fail_seconds != null ? t('ui.job.limits.quick_fail', { seconds: l.quick_fail_seconds, count: l.quick_fail_limit ?? t('ui.common.undecided') }) : ''
  ])
  add(t('ui.job.workers.label'), activeRunners.map(r => t('ui.job.workers.line', { name: r.name, host: r.host, engine: engineLabel(r), concurrency: r.concurrency, cap: capName(r.usage_cap) })))
  const known = ['output_shared', 'input_dir', 'output_dir', 'publish', 'files', 'in_vars', 'name', 'title', 'description', 'stages', 'stage_labels', 'columns', 'column_labels', 'parallel', 'assignment', 'done', 'finish', 'limits', 'source', 'order', 'prompt', 'setup', 'tasks', 'tasks_source', 'id_pattern']
  for (const [k, v] of Object.entries(j)) if (!known.includes(k)) add(k, [js(v)])
  return out
}
