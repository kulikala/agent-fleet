// Run the scenes of the progress page (scenes.ts) in parallel, split into groups. Each group has its own mock server, test ledger and Chrome.
// Usage: run.sh [options]
//   --only <part of name>   only scenes whose name contains it (several with ",")
//   --group <group>         only scenes of that group (several with ",")
//   --jobs <n>              number of groups run at once (default: half the CPUs, at most 4)
//   --shots                 capture every intermediate screen (by default only failed scenes)
//   --repeat <n>            repeat the whole run
//   --keep                  do not stop at the end (stop with Ctrl+C)
//   --list                  print the groups and scenes
import { fork, type ChildProcess } from 'node:child_process'
import { mkdirSync, rmSync, writeFileSync } from 'node:fs'
import { availableParallelism, tmpdir } from 'node:os'
import { dirname, join } from 'node:path'
import { fileURLToPath } from 'node:url'
import { scenes } from './scenes.ts'

interface SceneInfo { group: string, name: string }
interface Result { name: string, ok: boolean, problems: string[], seq: unknown[], ms: number, spent: Record<string, number> }
// What a group process (scenes.ts) sends over IPC
type Message =
  | { kind: 'ready', ms: number }
  | { kind: 'result', result: Result }
  | { kind: 'log', log: unknown[] }
  | { kind: 'crash', text: string }
  | { kind: 'keep', url: string }
interface Group { name: string, names: string[] }
interface Outcome { group: string, results: Result[], log: unknown[], ready?: number, crash?: string, ms?: number }

const HERE = dirname(fileURLToPath(import.meta.url))
const OUT = process.env.AGENT_FLEET_MOCK_DIR || join(tmpdir(), 'agent-fleet-mock-check')
const SHOTS = join(OUT, 'shots')
const argv = process.argv.slice(2)
const FLAGS = ['--shots', '--keep', '--list']
const VALUES = ['--only', '--group', '--jobs', '--repeat']
for (let i = 0; i < argv.length; i++) {
  if (VALUES.includes(argv[i]) && argv[i + 1]) i++
  else if (!FLAGS.includes(argv[i])) { console.error('unknown option: ' + argv[i]); process.exit(2) }
}
const value = (name: string) => argv.includes(name) ? argv[argv.indexOf(name) + 1] : ''
const words = (name: string) => value(name).split(',').filter(Boolean)
const jobs = Math.max(1, +value('--jobs') || Math.min(Math.floor(availableParallelism() / 2), 4))
const seconds = (ms: number) => (ms / 1000).toFixed(1) + ' s'

const chosen = (scenes as SceneInfo[]).filter(s => (!words('--only').length || words('--only').some(w => s.name.includes(w))) && (!words('--group').length || words('--group').includes(s.group)))
const groups = [...new Set(chosen.map(s => s.group))].map(name => ({ name, names: chosen.filter(s => s.group === name).map(s => s.name) }))
if (argv.includes('--list')) {
  for (const g of groups) console.log(g.name + '\n' + g.names.map(n => '  - ' + n).join('\n'))
  process.exit(0)
}
if (!chosen.length) { console.error('no matching scene (--list prints the list)'); process.exit(2) }

const children = new Set<ChildProcess>()
let stopping = false
const stopAll = () => { stopping = true; for (const c of children) c.kill('SIGTERM') }
process.on('SIGINT', stopAll)
process.on('SIGTERM', stopAll)

const print = (g: string, r: Result) => console.log(`- [${g}] ${r.name} … ${r.ok ? 'OK' : 'NG'} (${seconds(r.ms)})${r.ok ? '' : '\n    ' + r.problems.join('\n    ')}`)
function runGroup (g: Group) {
  const dir = join(OUT, 'groups', g.name)
  const t0 = Date.now()
  const out: Outcome = { group: g.name, results: [], log: [] }
  return new Promise<Outcome>(resolve => {
    const c = fork(join(HERE, 'scenes.ts'), [], {
      stdio: ['inherit', 'inherit', 'pipe', 'ipc'],   // what the group process writes on failing to start is reported with its scenes
      env: { ...process.env, AGENT_FLEET_MOCK_GROUP: g.name, AGENT_FLEET_MOCK_GROUP_DIR: dir, AGENT_FLEET_MOCK_SCENES: JSON.stringify(g.names), AGENT_FLEET_MOCK_SHOTS: SHOTS, AGENT_FLEET_MOCK_ALL_SHOTS: argv.includes('--shots') ? '1' : '', AGENT_FLEET_MOCK_KEEP: argv.includes('--keep') ? '1' : '' }
    })
    children.add(c)
    let errors = ''
    c.stderr!.on('data', (b: Buffer) => { process.stderr.write(b); errors = (errors + b).slice(-600) })
    c.on('message', ((m: Message) => {
      if (m.kind === 'ready') out.ready = m.ms
      if (m.kind === 'result') { out.results.push(m.result); print(g.name, m.result) }
      if (m.kind === 'log') out.log = m.log
      if (m.kind === 'crash') out.crash = m.text
      if (m.kind === 'keep') { console.log(`[${g.name}] still running at ${m.url}`); out.ms = Date.now() - t0; resolve(out) }
    }) as (message: unknown) => void)
    c.on('close', (code, signal) => {
      children.delete(c)
      out.ms = Date.now() - t0
      // Scenes that did not run in a group that ended early also count as failures
      for (const name of g.names) {
        if (out.results.some(r => r.name === name)) continue
        const r: Result = { name, ok: false, problems: [stopping ? 'interrupted' : 'did not run: ' + (out.crash || `the group process ended (${signal || 'exit code ' + code})${errors.trim() ? ': ' + errors.trim() : ''}`)], seq: [], ms: 0, spent: {} }
        out.results.push(r)
        if (!stopping) print(g.name, r)
      }
      resolve(out)
    })
  })
}

async function runAll () {
  rmSync(SHOTS, { recursive: true, force: true })
  mkdirSync(SHOTS, { recursive: true })
  const t0 = Date.now()
  const waiting = [...groups]
  const done: Outcome[] = []
  await Promise.all(Array.from({ length: Math.min(jobs, waiting.length) }, async () => { while (waiting.length && !stopping) done.push(await runGroup(waiting.shift()!)) }))
  const results = done.flatMap(g => g.results.map(r => ({ group: g.group, ...r })))
  const ok = results.filter(r => r.ok).length
  const ms = Date.now() - t0
  const total: Record<string, number> = {}
  for (const r of results) for (const [k, v] of Object.entries(r.spent)) total[k] = (total[k] || 0) + v
  console.log(`\nTime per group (${Math.min(jobs, groups.length)} at once): ` + done.sort((a, b) => b.ms! - a.ms!).map(g => `${g.group} ${seconds(g.ms!)}`).join(', '))
  console.log('Slowest scenes: ' + [...results].sort((a, b) => b.ms - a.ms).slice(0, 5).map(r => `${r.name.split(': ')[0]} ${seconds(r.ms)}`).join(', '))
  // A chosen scene that did not run counts as failed above; a scene is never skipped silently
  const ran = results.filter(r => chosen.some(c => c.name === r.name) && !r.problems.some(p => p.startsWith('did not run'))).length
  console.log(`Scenes: ${chosen.length} chosen, ${ran} ran, ${chosen.length - ran} skipped (plus one end-of-group check per group)`)
  console.log(`${ok}/${results.length} OK (${seconds(ms)}). Screens of failed scenes are in ${SHOTS}, details in ${join(OUT, 'result.json')}`)
  writeFileSync(join(OUT, 'result.json'), JSON.stringify({ at: new Date().toISOString(), ms, jobs, spent: total, groups: done.map(({ group, ms, ready }) => ({ group, ms, ready })), results, log: Object.fromEntries(done.map(g => [g.group, g.log])) }, null, 1))
  return ok === results.length && !stopping
}

const times = +value('--repeat') || 1
let good = 0
for (let i = 0; i < times && !stopping; i++) {
  if (times > 1) console.log(`\n==== run ${i + 1}/${times}`)
  if (await runAll()) good++
}
if (times > 1) console.log(`${good} of ${times} runs were all OK`)
if (argv.includes('--keep') && children.size) await new Promise<void>(resolve => { const t = setInterval(() => { if (!children.size) { clearInterval(t); resolve() } }, 200) })
process.exit(good === times ? 0 : 1)
