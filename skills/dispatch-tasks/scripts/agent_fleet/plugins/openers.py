"""File openers: they turn a file the page cannot show into text, on the machine that builds the page, when the owner
opens it. files.py has refused withheld names and links before an opener sees anything.

A declared opener, <plugin folder>/openers/<name>.yaml:

    id: office                     # what the reply names in `via`
    label: Office documents        # a text, a message key of a language pack, or {<language code>: <text>} (default: the id)
    match: ['*.docx', '*.pdf']     # patterns on the file name, without regard to case
    command: markitdown            # the path of a copy of the file is added as the last word; no shell runs it.
                                   # A first word that starts with ./ is a file of the plugin folder
    as: markdown                   # or text (default)
    timeout: 20                    # seconds, at most what reading one file may take (files.READ_SECONDS)
    text_too: false                # true: also used for a file the page could show as it is

A Python opener subclasses `Opener` and is listed in `OPENERS` of a plugin file. Openers apply to the runs that the
folder's `runs` matches. The first one whose pattern matches is used; a later definition with the same id replaces an
earlier one.
"""
import fnmatch
import os
import re
import selectors
import shlex
import signal
import subprocess
import threading
import time

import yaml

from .. import names, shim
from ..i18n import t
from . import _matches, for_run, local_word, modules, warn

FORMATS = ('text', 'markdown')
TIMEOUT = 20                    # default seconds of one opener
MAX_OUTPUT = 1 << 20            # the size limit of a text file (files.MAX_BYTES)
MAX_INPUT = 50 << 20            # largest file handed to an opener
KEYS = {'id', 'label', 'match', 'command', 'as', 'timeout', 'text_too'}
_told = set()


class TooMuch(Exception):
    """The opener's output is over the limit."""


class Opener:
    """A Python opener: set `id`, and either `patterns` or override match(); open() returns {'text', 'format'}."""

    id = ''
    label = ''              # default: the id
    patterns = ()           # the page asks for a file it cannot show only when its name matches one of these
    text_too = False
    timeout = TIMEOUT
    source = ''             # set on loading: the file that defined it

    def match(self, name):
        return any(fnmatch.fnmatchcase(name.lower(), pattern.lower()) for pattern in self.patterns)

    def open(self, path):
        raise NotImplementedError

    def run(self, path, seconds):
        """open(path) within a time limit. TimeoutError when it takes longer; the thread is left behind."""
        result = []

        def work():
            try:
                result.append((True, self.open(path)))
            except BaseException as exc:
                result.append((False, exc))
        thread = threading.Thread(target=work, daemon=True)
        thread.start()
        thread.join(seconds)
        if not result:
            raise TimeoutError
        ok, value = result[0]
        if not ok:
            raise ValueError(f'{type(value).__name__}: {value}'[:200])
        if not (isinstance(value, dict) and isinstance(value.get('text'), str) and value.get('format', 'text') in FORMATS):
            raise ValueError('open() must return {"text": <string>, "format": "text" or "markdown"}')
        data = value['text'].encode('utf-8', 'replace')
        if len(data) > MAX_OUTPUT:
            raise TooMuch
        return data, value.get('format', 'text')


class Declared(Opener):
    def __init__(self, data, path, folder):
        self.id, self.label = data['id'], data.get('label') or data['id']
        self.patterns = tuple(data['match'])
        command = data['command']
        words = shlex.split(command) if isinstance(command, str) else list(command)
        self.words = [local_word(os.path.expanduser(words[0]), folder), *words[1:]]
        self.format = data.get('as') or 'text'
        self.timeout = data.get('timeout') or TIMEOUT
        self.text_too = bool(data.get('text_too'))
        self.source = str(path)

    def run(self, path, seconds):
        end, out = time.monotonic() + seconds, bytearray()
        with subprocess.Popen([*self.words, path], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                              cwd=os.path.dirname(path), env=shim.child_env(), start_new_session=True) as proc:
            try:
                with selectors.DefaultSelector() as waiting:
                    waiting.register(proc.stdout, selectors.EVENT_READ)
                    while True:
                        left = end - time.monotonic()
                        if left <= 0 or not waiting.select(left):
                            raise TimeoutError
                        block = os.read(proc.stdout.fileno(), 1 << 16)
                        if not block:
                            break
                        out += block
                        if len(out) > MAX_OUTPUT:
                            raise TooMuch
                try:
                    code = proc.wait(max(0, end - time.monotonic()))
                except subprocess.TimeoutExpired:
                    raise TimeoutError from None
            finally:
                try:
                    os.killpg(proc.pid, signal.SIGKILL)   # also whatever the command left behind
                except OSError:
                    pass
        if code != 0:
            raise ValueError(t('cli.openers.exit', code=code))
        return bytes(out), self.format


def load(path, folder):
    """The opener a YAML file declares. ValueError names what is wrong with the file."""
    try:
        data = yaml.safe_load(path.read_text(encoding='utf-8'))
    except yaml.YAMLError as exc:
        raise ValueError(t('cli.plugins.yaml.not_yaml', why=str(exc)[:200])) from None
    if not isinstance(data, dict):
        raise ValueError(t('cli.plugins.yaml.not_mapping'))
    label, match, command, timeout = data.get('label'), data.get('match'), data.get('command'), data.get('timeout')
    match = [match] if isinstance(match, str) else match
    text = lambda value: isinstance(value, str) and bool(value.strip())
    checks = (
        ('keys', not set(map(str, data)) - KEYS),
        ('id', isinstance(data.get('id'), str) and names_ok(data['id'])),
        ('label', label is None or text(label) or isinstance(label, dict) and label and all(isinstance(k, str) and isinstance(v, str) for k, v in label.items())),
        ('match', isinstance(match, list) and match and all(map(text, match))),
        ('command', text(command) or isinstance(command, list) and command and all(map(text, command))),
        ('as', data.get('as') in (None, *FORMATS)),
        ('timeout', timeout is None or isinstance(timeout, (int, float)) and not isinstance(timeout, bool) and timeout > 0),
        ('text_too', data.get('text_too') in (None, True, False)),
    )
    for key, good in checks:
        if not good:
            raise ValueError(t('cli.openers.key', field=key))
    try:
        if isinstance(command, str) and not shlex.split(command):
            raise ValueError
        return Declared(data | {'match': match}, path, folder)
    except ValueError:
        raise ValueError(t('cli.openers.key', field='command')) from None


def names_ok(value):
    return bool(re.fullmatch(names.ID_PATTERN, value))


def _say(path, why):
    if (str(path), why) not in _told:
        _told.add((str(path), why))
        warn(path, why)


def openers(job_name=None):
    """({id: opener}, {id: [sources it replaced]}) of the folders that apply to the job, in the order of the folders;
    within a folder the plugin files come first."""
    loaded = modules()
    found, replaced = {}, {}

    def take(opener):
        before = found.get(opener.id)
        if before is not None and before.source != opener.source:
            replaced.setdefault(opener.id, []).append(before.source)
        found[opener.id] = opener
    for folder in for_run(job_name):
        for path, module in loaded:
            if path.parent != folder.path:
                continue
            for opener in getattr(module, 'OPENERS', None) or []:
                if isinstance(opener, Opener) and isinstance(opener.id, str) and names_ok(opener.id):
                    opener.source = str(path)
                    take(opener)
                else:
                    _say(path, t('cli.openers.not_opener'))
        for path in _matches(folder.path, 'openers/*.yaml') + _matches(folder.path, 'openers/*.yml'):
            try:
                take(load(path, folder.path))
            except (OSError, ValueError) as exc:
                _say(path, str(exc)[:200])
    return found, replaced


def find(name, job_name):
    """The opener for a file of this name in a run of this job, or None."""
    for opener in openers(job_name)[0].values():
        try:
            if opener.match(name):
                return opener
        except Exception as exc:   # a broken plugin must not stop the tool
            _say(opener.source, f'{type(exc).__name__}: {exc}'[:200])
    return None


def public(job_name):
    """What a status tells the page about the openers of a run: which files to ask for and how to name the opener."""
    from ..uiitems import _label
    return [{'id': o.id, 'label': _label(o.label or o.id), 'match': list(o.patterns) or ['*'], 'text_too': bool(o.text_too)}
            for o in openers(job_name)[0].values()]


def listing(files):
    """The rows of `plugins list`: the opener files (rows of plugins.extras) under their ids, then the Python ones."""
    found, replaced = openers()
    by_source = {o.source: o.id for o in found.values()}
    taken = {source: name for name, sources in replaced.items() for source in sources}
    rows = []
    for row in files:
        ident = by_source.get(row['path']) or taken.get(row['path'])
        rows.append(row | ({'name': ident} if ident else {}))
    rows += [{'name': o.id, 'path': o.source, 'folder': os.path.dirname(o.source), 'runs': next((f.runs for f in for_run() if str(f.path) == os.path.dirname(o.source)), [])}
             for o in found.values() if o.source.endswith('.py')]
    for row in rows:
        winner = found.get(row['name'])
        if winner is not None and winner.source == row['path'] and row['name'] in replaced:
            row['replaced'] = replaced[row['name']]
    return rows
