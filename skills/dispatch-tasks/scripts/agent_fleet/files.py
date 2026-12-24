"""The listings (trees) of the input and output folders that the page shows, and the contents of files.

- Listing: only names, sizes and modification times are looked at; contents are not read (reading an online-only file in a synced folder starts a download).
  Scanning 10,000 entries can take about 15 seconds on a synced folder, so it runs in a process separate from the updater's wait and the result is saved on this machine. The interval grows with the time a scan took.
- Contents: only files that the page's owner opened are read. Only files inside the input and output folders of the job definition can be read, and links are followed neither on the way nor at the end.
  Files that may hold keys or connection details are not sent. A file the page cannot show can be turned into text by an
  opener of a plugin folder (plugins/openers.py).
"""
import codecs
import errno
import fcntl
import fnmatch
import hashlib
import json
import os
import re
import stat
import subprocess
import tempfile
import threading
import time
from collections import deque

from . import config
from .i18n import msg, render
from .plugins import openers
from .queue import read_json, write_json

ROOTS = ('in', 'out')          # input folder, output folder
MAX_ENTRIES = 50_000           # entries listed; beyond this, shallow folders are listed first and the page says that there is more
MAX_BYTES = 1 << 20            # largest file whose content is shown
MAX_TARGET = 1000              # longest target of a request (<place>:<relative path>)
SCAN = 30                      # shortest interval between scans (seconds)
SCAN_CHANGED = 10              # shortest interval when the ledger changed (a task finished, for example), in seconds
SCAN_REST, SCAN_REST_CHANGED = 20, 5   # wait before the next scan as a multiple of the time the last one took (second: when the ledger changed)
READ_SECONDS = 20              # time limit for reading one file; an online-only file is waited for while it downloads
WITHHELD = ('*.pem', '*.key', '*.pfx', '*.p12', '*.jks', '*.keystore', '*.kdbx', '*.ppk', '*.env', '*.env.*', 'id_rsa*', 'id_ed25519*', 'id_ecdsa*',
            'credentials*', 'secrets*', 'secret.*', '*.credentials', 'auth.json', 'token.json', 'tokens.json')
PRIVATE_KEY = re.compile(rb'-----BEGIN [A-Z ]*PRIVATE KEY')


def enabled(job):
    """Has the job definition not turned off showing files on the page? (page.files; shown by default)"""
    return (job.get('page') or {}).get('files', True) is not False


def withheld(relative):
    """A file whose content is not sent: a name starting with "." (and everything below it), and names of keys, credentials and environment variables."""
    parts = relative.split('/')
    return any(p.startswith('.') for p in parts) or any(fnmatch.fnmatchcase(parts[-1].lower(), pattern) for pattern in WITHHELD)


# ---- listing ----

def _name(entry):
    return entry.name.encode('utf-8', 'surrogateescape').decode('utf-8', 'replace')


def walk(root, limit=MAX_ENTRIES):
    """The listing below a folder (state, more, lines). lines are JSON strings, one per entry, [relative path, size, modification time(, kind)], in path order.
    A folder is listed, with a trailing /, only when it is empty or what is below was not looked at. kind: e = empty folder, h = content not sent, l = link, x = unreadable."""
    rows, more, queue = [], False, deque([('', str(root))])
    while queue:
        prefix, place = queue.popleft()
        try:
            with os.scandir(place) as entries:
                empty = True
                for entry in entries:
                    empty = False
                    if len(rows) >= limit:
                        more = True
                        break
                    name = prefix + _name(entry)
                    try:
                        if entry.is_symlink():
                            rows.append((name, 0, 0, 'l'))
                        elif entry.is_dir(follow_symlinks=False):
                            if entry.name.startswith('.'):
                                rows.append((name + '/', 0, 0, 'h'))
                            else:
                                queue.append((name + '/', entry.path))
                        else:
                            info = entry.stat(follow_symlinks=False)
                            row = (name, info.st_size, int(info.st_mtime))
                            rows.append((*row, 'h') if withheld(name) else row if stat.S_ISREG(info.st_mode) else (*row, 'x'))
                    except OSError:
                        rows.append((name, 0, 0, 'x'))
        except FileNotFoundError:
            if not prefix:
                return {'state': 'missing', 'more': False, 'lines': []}
            continue
        except NotADirectoryError:
            return {'state': 'missing', 'more': False, 'lines': []}
        except OSError as exc:
            if not prefix:
                return {'state': 'missing' if exc.errno == errno.ENOENT else 'error', 'more': False, 'lines': []}
            rows.append((prefix, 0, 0, 'x'))
            continue
        if empty and prefix:
            rows.append((prefix, 0, 0, 'e'))
        if more:
            break
    rows.sort()
    return {'state': 'ok', 'more': more, 'lines': [json.dumps(row, ensure_ascii=False, separators=(',', ':')) for row in rows]}


def _digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False).encode()).hexdigest()[:20]


def _place(run_id, ext):
    return config.state_dir() / 'live' / f'tree-{run_id}.{ext}'


def folder_of(q, root):
    """The input or output folder on this machine; None when there is none."""
    return {'in': q.in_dir, 'out': q.output_dir}.get(root)


def scan(q):
    """Scan the input and output folders and save the result. Does nothing when a scan of the same run is in progress."""
    lock = _place(q.run_id, 'lock')
    lock.parent.mkdir(parents=True, exist_ok=True)
    with open(lock, 'w') as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return None
        before, begun = load(q.run_id) or {'roots': {}}, time.time()
        roots = {}
        for root in ROOTS if enabled(q.job) else ():
            folder, old = folder_of(q, root), before['roots'].get(root)
            if folder is None:
                continue
            found = walk(folder)
            if found['state'] == 'error' and old:
                roots[root] = old       # when it cannot be read for the moment, keep the previous listing
                continue
            found |= {'names': _digest([found['state'], found['more'], [json.loads(line)[::3] for line in found['lines']]]), 'all': _digest([found['state'], found['more'], found['lines']])}
            # at: when a change of the content was noticed. Unchanged content keeps the previous value, so that the same part is not sent again
            found['at'] = old['at'] if old and old['all'] == found['all'] else int(begun)
            roots[root] = found
        now = time.time()
        write_json(_place(q.run_id, 'json'), {'at': now, 'took': now - begun, 'roots': roots})
    return {'run_id': q.run_id, 'seconds': round(now - begun, 2), **{root: len(found['lines']) for root, found in roots.items()}}


def load(run_id):
    """The saved listing; None when nothing has been scanned yet."""
    try:
        return read_json(_place(run_id, 'json'))
    except (OSError, ValueError):
        return None


def mark(run_id):
    """A mark that tells whether the saved listing was rewritten."""
    try:
        return _place(run_id, 'json').stat().st_mtime_ns
    except OSError:
        return 0


def forget(run_id):
    for ext in ('json', 'start', 'lock'):
        _place(run_id, ext).unlink(missing_ok=True)


def refresh(q, at, took, changed, command):
    """Start a scan when the listing is old. at and took are when the previous scan ended and how many seconds it took; changed says whether the ledger changed since. Returns without waiting.
    The interval follows the time a scan took, so that a slow folder is not scanned all the time."""
    mode = os.environ.get('AGENT_FLEET_PAGE_SCAN_MODE', 'spawn')
    if mode == 'off' or not enabled(q.job):
        return
    start = _place(q.run_id, 'start')
    try:
        last = start.stat().st_mtime
    except OSError:
        last = 0
    gap = max(float(os.environ.get('AGENT_FLEET_PAGE_SCAN', SCAN)), took * SCAN_REST)
    if changed:
        gap = min(gap, max(float(os.environ.get('AGENT_FLEET_PAGE_SCAN_CHANGED', SCAN_CHANGED)), took * SCAN_REST_CHANGED))
    if time.time() - max(last, at) < gap:
        return
    start.parent.mkdir(parents=True, exist_ok=True)
    start.touch()
    if mode == 'inline':
        scan(q)
    else:
        subprocess.Popen([*command, q.run_id], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)


# ---- contents ----

class Unreadable(Exception):
    """Why the content cannot be sent. why is the code by which the page chooses what to show; message is the text (a message object) that the reply carries."""

    def __init__(self, why, message):
        super().__init__(render(message))
        self.why, self.message = why, message


def split_target(target):
    """Split the target of a request (<place>:<relative path>). Forms that point outside the place are refused."""
    root, sep, relative = target.partition(':') if isinstance(target, str) and len(target) <= MAX_TARGET else ('', '', '')
    if not sep or root not in ROOTS or not relative or '\x00' in relative or any(p in ('', '.', '..') for p in relative.split('/')):
        raise Unreadable('denied', msg('msg.files.bad_target'))
    return root, relative


def _open_inside(folder, relative):
    """Open a file inside a place one level at a time without following links. A file outside is not opened even if something is swapped between the check of the name and the open."""
    *folders, name = relative.split('/')
    here = os.open(os.path.realpath(folder), os.O_RDONLY | os.O_DIRECTORY)
    try:
        for part in folders:
            inner = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=here)
            os.close(here)
            here = inner
        return os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=here)   # O_NONBLOCK so that a named pipe does not block
    finally:
        os.close(here)


def decode(data):
    """Turn bytes into a string: (text, name of the encoding). Unreadable when it is not text. The extension is not looked at."""
    for bom, name, label in ((codecs.BOM_UTF8, 'utf-8-sig', 'UTF-8 (BOM)'), (codecs.BOM_UTF16_LE, 'utf-16', 'UTF-16'), (codecs.BOM_UTF16_BE, 'utf-16', 'UTF-16')):
        if data.startswith(bom):
            try:
                return data.decode(name), label
            except UnicodeDecodeError:
                break
    binary = Unreadable('binary', msg('msg.files.not_text'))
    if b'\x00' in data or data.startswith((b'%PDF-', b'PK\x03\x04')):
        raise binary
    found = []
    for name, label in (('iso2022_jp', 'ISO-2022-JP'),) if b'\x1b$' in data or b'\x1b(' in data else ():
        found.append((name, label))
    for name, label in [*found, ('utf-8', 'UTF-8')]:
        try:
            text = data.decode(name)
            break
        except UnicodeDecodeError:
            pass
    else:
        # CP932 and EUC-JP can both read some data. The wrong one shows a run of half-width kana, so take the one with fewer
        choices = []
        for name, label in (('cp932', 'Shift_JIS (CP932)'), ('euc_jp', 'EUC-JP')):
            try:
                text = data.decode(name)
            except UnicodeDecodeError:
                continue
            choices.append((sum('\uff61' <= c <= '\uff9f' for c in text), len(choices), text, label))
        if not choices:
            raise binary
        _, _, text, label = min(choices)
    if sum(c < ' ' and c not in '\t\n\r\f\x1b' for c in text) > len(text) // 100:
        raise binary
    return text, label


def _looks_binary(data):
    """Would a file too large to show be binary? Only its beginning is looked at, cut at a line end."""
    head = data[:1 << 16]
    try:
        decode(head[:head.rfind(b'\n') + 1] or head)
    except Unreadable:
        return True
    return False


def _convert(opener, name, data, seconds):
    """Run an opener on a private copy of what was read, so that it cannot be led elsewhere by a link swapped in later."""
    with tempfile.TemporaryDirectory() as folder:
        copy = os.path.join(folder, name)
        with open(copy, 'xb') as out:
            out.write(data)
        try:
            output, form = opener.run(copy, seconds)
        except openers.TooMuch:
            raise Unreadable('large', msg('msg.files.opener_large')) from None
        except TimeoutError:
            raise Unreadable('error', msg('msg.files.opener_timeout', opener=opener.id)) from None
        except Exception as exc:   # a broken plugin must not stop the tool; what it said can hold a path, so it stays here
            openers.warn(opener.source, str(exc)[:200])
            raise Unreadable('error', msg('msg.files.opener_failed', opener=opener.id)) from None
    if PRIVATE_KEY.search(output):
        raise Unreadable('withheld', msg('msg.files.private_key'))
    text, encoding = decode(output)
    return {'text': text, 'encoding': encoding, 'format': form, 'via': opener.id}


def _read(folder, relative, opener=None, until=0):
    limit = openers.MAX_INPUT if opener else MAX_BYTES
    try:
        handle = _open_inside(folder, relative)
    except (FileNotFoundError, NotADirectoryError):
        raise Unreadable('gone', msg('msg.files.not_found')) from None
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            raise Unreadable('denied', msg('msg.files.link')) from None
        raise Unreadable('error', msg('msg.files.unreadable')) from None   # the error text can contain a path of this machine, so it is not shown
    try:
        info = os.fstat(handle)
        if stat.S_ISDIR(info.st_mode):
            raise Unreadable('dir', msg('msg.files.is_folder'))
        if not stat.S_ISREG(info.st_mode):
            raise Unreadable('denied', msg('msg.files.not_regular'))
        size = {'size': info.st_size, 'mtime': int(info.st_mtime)}
        if info.st_size > limit:
            raise Unreadable('large', msg('msg.files.too_large'))
        data = bytearray()
        while len(data) <= limit and (block := os.read(handle, 1 << 20)):
            data += block
    except OSError:
        raise Unreadable('error', msg('msg.files.unreadable')) from None
    finally:
        os.close(handle)
    data = bytes(data)
    if len(data) > limit:   # it grew while being read
        raise Unreadable('large', msg('msg.files.too_large'))
    if PRIVATE_KEY.search(data):
        raise Unreadable('withheld', msg('msg.files.private_key'))
    if opener is None or not opener.text_too:
        if len(data) > MAX_BYTES:   # only with an opener, which is for what the page cannot show
            if not _looks_binary(data):
                raise Unreadable('large', msg('msg.files.too_large'))
        else:
            try:
                text, encoding = decode(data)
                return {'text': text, 'encoding': encoding, **size}
            except Unreadable:
                if opener is None:
                    raise
    seconds = max(0.1, min(opener.timeout, until - time.monotonic()))
    return _convert(opener, relative.rsplit('/', 1)[-1], data, seconds) | size


def read(q, target, seconds=READ_SECONDS):
    """The content of a file opened on the page (text, encoding, size, mtime; with an opener also format and via).
    Unreadable when it cannot be read."""
    if not enabled(q.job):
        raise Unreadable('off', msg('msg.files.off'))
    root, relative = split_target(target)
    if withheld(relative):
        raise Unreadable('withheld', msg('msg.files.withheld'))
    folder = folder_of(q, root)
    if folder is None:
        raise Unreadable('gone', msg('msg.files.no_input'))
    opener = openers.find(relative.rsplit('/', 1)[-1], q.job['name'])
    result, until = [], time.monotonic() + max(1, seconds)

    def work():
        try:
            result.append(_read(folder, relative, opener, until))
        except Unreadable as exc:
            result.append(exc)
    thread = threading.Thread(target=work, daemon=True)
    thread.start()
    thread.join(max(1, seconds) + (2 if opener else 0))   # an opener stops itself at `until`
    if not result:
        raise Unreadable('error', msg('msg.files.timed_out'))
    if isinstance(result[0], Unreadable):
        raise result[0]
    return result[0]
