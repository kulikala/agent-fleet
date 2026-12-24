"""Usage windows: the shape every engine's readings are brought to, how readings are merged, and the caps.

Engines build a window with `_window` and a reading with `_combine`, whose docstring gives the shape of both.
"""
import datetime as dt
import json
import time
from pathlib import Path


def _lines(path):
    try:
        return path.read_text(encoding='utf-8', errors='replace').splitlines()
    except OSError:
        return []


def _timestamp(value, fallback):
    try:
        return dt.datetime.fromisoformat(value.replace('Z', '+00:00')).timestamp()
    except (ValueError, TypeError, AttributeError):
        return fallback


def _iso(epoch):
    return dt.datetime.fromtimestamp(epoch, dt.timezone.utc).isoformat() if epoch else None


def _epoch(value):
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value)
    try:
        return dt.datetime.fromisoformat(str(value).replace('Z', '+00:00')).timestamp()
    except (ValueError, TypeError):
        return 0


def _window(used_percent, resets, status, observed):
    return {'used_percent': None if used_percent is None else round(float(used_percent), 1), 'resets_at': _iso(_epoch(resets)) if resets else None,
            'status': status if isinstance(status, str) else None, 'observed_at': _iso(observed)}


def _unified(info, observed):
    """Every window that a rate_limit_info of Claude Code returned (five_hour, seven_day, seven_day_overage_included, ...)."""
    windows = info.get('unifiedWindows') if isinstance(info, dict) else None
    if not isinstance(windows, dict) or not windows:
        kind = info.get('rateLimitType') if isinstance(info, dict) else None
        windows = {kind: info} if isinstance(kind, str) else {}
    out = {}
    for kind, w in windows.items():
        u = w.get('utilization') if isinstance(w, dict) else None
        if isinstance(kind, str) and isinstance(u, (int, float)) and not isinstance(u, bool):
            out[kind] = _window(u * 100, w.get('resetsAt'), w.get('status'), observed)
    extra = info.get('isUsingOverage') if isinstance(info, dict) else None
    return out, extra if isinstance(extra, bool) else None


def merge_windows(*groups):
    """Per window, keep the value with the newest reading time (observed_at). A window that one run did not return keeps
    its earlier value."""
    out = {}
    for group in groups:
        for kind, w in (group or {}).items():
            if isinstance(w, dict) and (kind not in out or (w.get('observed_at') or '') >= (out[kind].get('observed_at') or '')):
                out[kind] = dict(w)
    return out


def _combine(records, now):
    """The reading of `records`, a list of (reading time in epoch seconds, {kind: window}, using_extra_usage), or None
    when none of them has a window. It is:

        {'at': str|None,                    time of the latest record, ISO 8601 (as all times below that are str)
         'windows': {kind: {'used_percent': float|None,        0 to 100; 0 once resets_at is past
                            'resets_at': str|None, 'status': str|None, 'observed_at': str|None}},
         'using_extra_usage': bool|None,    of the latest record
         'five_hour': {'pct': float|None,   the window's used_percent
                       'resets': int},      epoch seconds of its resets_at, 0 when unknown
         'seven_day': {'pct': float|None, 'resets': int}}

    Every window is kept, the newest reading of each."""
    records = [r for r in records if r[1]]
    if not records:
        return None
    records.sort(key=lambda r: r[0])
    windows = merge_windows(*(r[1] for r in records))
    for w in windows.values():
        if w.get('resets_at') and _epoch(w['resets_at']) <= now:
            w['used_percent'] = 0
    latest = records[-1]
    result = {'at': _iso(latest[0]), 'windows': windows, 'using_extra_usage': latest[2]}
    for kind in ('five_hour', 'seven_day'):
        w = windows.get(kind) or {}
        result[kind] = {'pct': w.get('used_percent'), 'resets': int(_epoch(w['resets_at'])) if w.get('resets_at') else 0}
    return result


def merge_readings(*readings):
    """Merge readings from several sources."""
    readings = [r for r in readings if r]
    if not readings:
        return None
    records = [(_epoch(r.get('at')), r.get('windows') or {}, r.get('using_extra_usage')) for r in readings]
    return _combine(records, time.time())


def usage_stream(paths, now=None):
    """Read only the rate_limit_event records in the output these runs wrote."""
    now = time.time() if now is None else now
    records = []
    for file in map(Path, paths):
        try:
            modified = file.stat().st_mtime
        except OSError:
            continue
        if modified < now - 5 * 3600:
            continue
        for line in _lines(file):
            if 'rate_limit_event' not in line:
                continue
            try:
                record = json.loads(line)
                observed = _timestamp(record.get('written_at') or record.get('timestamp'), modified)
                windows, extra = _unified(record['rate_limit_info'], observed)
                records.append((observed, windows, extra))
            except (ValueError, KeyError, TypeError, AttributeError):
                continue
    return _combine(records, now)


def _weekday_seconds(start, end):
    total = 0
    while start < end:
        day = dt.datetime.fromtimestamp(start)
        edge = min(end, (day.replace(hour=0, minute=0, second=0, microsecond=0) + dt.timedelta(days=1)).timestamp())
        if day.weekday() < 5:
            total += edge - start
        start = edge
    return total


CAP_SCOPES = ('default', 'engines', 'accounts')


def valid_cap(cap):
    """Is this a usage cap as a job definition writes it: none, weekly-spread, 90, 95, or {five_hour, seven_day}?"""
    if isinstance(cap, dict):
        number = lambda x: not isinstance(x, bool) and isinstance(x, (int, float)) and 0 < x <= 100
        return bool(cap) and set(cap) <= {'five_hour', 'seven_day'} and all(
            x == 'none' or (k == 'seven_day' and x == 'spread') or number(x) for k, x in cap.items())
    return str(cap) in {'none', 'weekly-spread', '90', '95'} and not isinstance(cap, bool)


def scoped(setting):
    """Is this machine's usage_cap setting written by scope ({default, engines, accounts}) rather than as one cap?"""
    return isinstance(setting, dict) and bool(setting) and set(setting) <= set(CAP_SCOPES)


def valid_setting(setting):
    if not scoped(setting):
        return valid_cap(setting)
    groups = [setting.get(key, {}) for key in ('engines', 'accounts')]
    return ('default' not in setting or valid_cap(setting['default'])) and all(
        isinstance(group, dict) and all(isinstance(name, str) and valid_cap(cap) for name, cap in group.items()) for group in groups)


def local_cap(setting, runner):
    """The cap this machine's owner set for a worker: the one for its account, else for its engine, else the default.
    'none' when nothing applies."""
    if setting in (None, ''):
        return 'none'
    if not scoped(setting):
        return setting
    for group, name in (('accounts', runner.get('account')), ('engines', runner.get('engine'))):
        if name and name in (setting.get(group) or {}):
            return setting[group][name]
    return setting.get('default', 'none')


def stricter(policies, now=None, reset=0):
    """The caps of several policies together: for each window the lowest."""
    pairs = [caps(policy, now, reset) for policy in policies]
    return min(pair[0] for pair in pairs), min(pair[1] for pair in pairs)


def caps(policy, now=None, reset=0):
    now = time.time() if now is None else now
    if policy in (None, 'none'):
        return 100., 100.
    if isinstance(policy, dict):
        # The five-hour and the seven-day cap are set separately. none: no cap. spread (seven days): the cap rises as the week passes.
        five, seven = policy.get('five_hour', 'none'), policy.get('seven_day', 'none')
        return (100. if five in (None, 'none') else float(five),
                _spread(now, reset) if seven == 'spread' else 100. if seven in (None, 'none') else float(seven))
    if str(policy) in ('90', '95'):
        return float(policy), 95.
    hour = dt.datetime.fromtimestamp(now).hour
    c5 = 80. if hour >= 22 or hour < 6 else 60.
    return c5, _spread(now, reset)


def _spread(now, reset):
    """The spread cap of the seven-day window: 20 % at the start of the week, 80 % one day before the reset, rising with
    the weekdays that have passed. No cap while the reset time is unknown."""
    if not reset or reset <= now:
        return 100.
    start, last = reset - 7 * 86400, reset - 86400
    whole = _weekday_seconds(start, last) or last - start
    part = _weekday_seconds(start, min(now, last))
    return round(20 + 60 * max(0, min(1, part / whole)), 1)
