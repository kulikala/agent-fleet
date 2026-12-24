"""Split the published status into parts that change at different speeds.

Each part becomes one artifact asset. The content of an asset never changes for its id, so only the parts that changed need
to become new assets.
  base   what changes every time: counts, workers, times, events not yet in a part, and rows that differ from the task parts
  job    the job definition (its source text is large and hardly changes)
  t<n>   the task rows, cut in the order of the job definition. Changed rows go into base, and only when base holds many rows
         are the parts with most changes rebuilt
  fin, fout    the whole listing of the input and output folders (files.py). The page reads them only when the listing is opened
  find, foutd  what changed since, and the time and state of the listing. When much changed, the whole listing is rebuilt
  e<n>   events cut from the oldest; n is the number of the range (EVENTS events each)
The page lays out the rows of the parts and then replaces them with the rows of base (page/src/lib/parts.ts).

Rows that differ from the task parts go into base, so one change sends only the base asset. In a run with few tasks all rows
fit into base.
"""
import json

from . import places

TASKS = 50              # rows in one task part; doubled as long as the number of parts would exceed TASK_PARTS
TASK_PARTS = 64
LOOSE_TASKS = 50        # most task rows put into base
EVENTS = 200            # size of an event range; newer events that do not fill a range go into base
EVENT_RUN = 64          # most ranges merged into one event part
TREE_LOOSE = 200        # most entries in a listing's "changed since"; 5% of the listing is used instead if that is more
EVENT_KEYS = ('at', 'runner', 'host', 'what', 'task', 'text')


def dump(value):
    # the text of every part goes to the page: no path of this machine may be in it
    return places.scrub(places.json_text(value))


def task_size(count):
    size = TASKS
    while count > size * TASK_PARTS:
        size *= 2
    return size


def event_ranges(count):
    """The ranges (first number, end number) of the event parts. They are cut in powers of two, the larger groups first, so when
    events are added only the small parts at the end change and the number of parts does not keep growing."""
    ranges, start, left = [], 0, count // EVENTS
    while left:
        size = min(EVENT_RUN, 1 << (left.bit_length() - 1))
        ranges.append((start * EVENTS, (start + size) * EVENTS))
        start, left = start + size, left - size
    return ranges


def _events(rows, start):
    return {'from': start, 'rows': [[row.get(key, '') for key in EVENT_KEYS] for row in rows]}


def _task_part(start, lines):
    """One task per line, so that the next comparison can compare the lines as strings without reading JSON."""
    return f'{{"from":{start},"rows":[\n' + ',\n'.join(lines) + '\n]}'


def _task_lines(text):
    """The first number of a part and its lines."""
    head, *lines, _ = text.split('\n')
    return int(head[len('{"from":'):head.index(',')]), [line.removesuffix(',') for line in lines]


def _cut_tasks(tasks, before):
    """The task parts (name → content; None for one unchanged) and the rows to put into base (number → line)."""
    lines, size = [dump(task) for task in tasks], task_size(len(tasks))
    parts, loose = {}, {}
    for start in range(0, len(lines), size):
        name, own = f't{start // size}', lines[start:start + size]
        text = before(name)
        old_start, old = _task_lines(text) if text else (start, [])
        if old_start != start or len(old) > len(own):
            old = []
        loose[name] = {start + i: line for i, line in enumerate(own) if i >= len(old) or old[i] != line}
        if old:
            parts[name] = None
    if sum(map(len, loose.values())) > LOOSE_TASKS:
        # over the limit, cut back to half (rebuilding a little every time would rebuild more often)
        for name in sorted(loose, key=lambda n: -len(loose[n])):
            if sum(map(len, loose.values())) <= LOOSE_TASKS // 2:
                break
            start = int(name[1:]) * size
            parts[name], loose[name] = _task_part(start, lines[start:start + size]), {}
    return parts, {i: line for rows in loose.values() for i, line in rows.items()}


def _cut_tree(name, tree, before):
    """The parts of a listing. With tree None (not looked at yet), keep the one in use."""
    text, loose = before(name), name + 'd'
    if tree is None:
        return {name: None, loose: None} if text and before(loose) else {}
    lines, parts = tree['lines'], {}
    old = text.split('\n')[1:-1] if text else None
    old = [line.removesuffix(',') for line in old if line] if old is not None else None
    if old != lines:
        key = lambda line: json.loads(line)[0]
        same = set(old or ()) & set(lines)
        fresh = [line for line in lines if line not in same]
        kept = {key(line) for line in fresh}
        gone = [path for line in old or () if line not in same and (path := key(line)) not in kept]
    else:
        fresh, gone = [], []
    if old is None or len(fresh) + len(gone) > max(TREE_LOOSE, len(lines) // 20):
        parts[name], fresh, gone = '{"rows":[\n' + ',\n'.join(lines) + '\n]}', [], []
    else:
        parts[name] = None
    head = dump({'at': tree['at'], 'state': tree['state'], 'more': tree['more'], 'count': len(lines), 'max': tree['max'], 'del': gone})
    parts[loose] = head[:-1] + ',"set":[' + ','.join(fresh) + ']}'
    return parts


def cut(public, before, trees=None):
    """Split the published status (status.public_status) into parts. before(name) is the content of the task or listing part in
    use (None if there is none). trees maps a place (in, out) → its listing (None if not looked at).
    Returns part name → content string (None for a part equal to the one in use), with base last."""
    tasks, events = public.get('tasks') or [], public.get('events') or []
    parts = {}
    ranges = event_ranges(len(events))
    for start, end in ranges:
        parts[f'e{start // EVENTS}'] = dump(_events(events[start:end], start))
    parts['job'] = dump(public.get('job') or {})
    if 'i18n' in public:   # the language packs are large and change rarely: their own part
        parts['i18n'] = dump(public['i18n'])
    task_parts, loose = _cut_tasks(tasks, before)
    parts |= task_parts
    for root, tree in (trees or {}).items():
        parts |= _cut_tree('f' + root, tree, before)
    tail = ranges[-1][1] if ranges else 0
    base = {k: v for k, v in public.items() if k not in ('job', 'i18n', 'tasks', 'events')} | {'events': _events(events[tail:], tail), 'count': len(tasks)}
    parts['base'] = dump(base)[:-1] + ',"tasks":{' + ','.join(f'"{i}":{line}' for i, line in loose.items()) + '}}'
    return parts
