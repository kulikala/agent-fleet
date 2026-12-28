"""Texts in more than one language.

  t(key, **args)     the text in the language of this machine's settings (command output)
  msg(key, **args)   {"t": key, "a": args}: a text for shared records, translated only when it is shown
  render(value)      a plain string as it is, or a message object in a language

Keys for tool messages start with `msg.`, keys for command output with `cli.`, keys for the page with `ui.`; a
plugin's own texts start with `x.<plugin name>.` and go to the page like `ui.` and `msg.`.
Placeholders are {name}. A key `<key>.one` is used instead of `<key>` when the argument `count` is 1.
A text is looked up in the chosen language pack, then in `en`, and the key itself is the last resort.
Texts that instruct an agent (agent_only) are English in every language: a translation would change what the agent does.

Packs: the shipped ones are lang/<code>/*.json (every file of a language merged; flat {key: text}).
A user pack is <config folder>/lang/<code>.json = {"meta": {"code", "name"}, "messages": {...}}. It adds a language, or
overrides and adds texts of a shipped one (it may then be partial). <plugin folder>/lang/<code>.json has the same form.
A later pack wins: shipped, the plugin folders in their order, the user pack. A pack of a plugin or a user never
replaces a text that instructs an agent.
"""
import json
import re
from pathlib import Path

from . import config, names

SHIPPED = Path(__file__).parent / 'lang'
NAME_KEY = 'lang.name'          # the display name of a shipped pack
APP_KEY = 'ui.app.name'         # what texts call the tool, for {app}; a plugin's or a user's pack replaces it
PLUGIN_PREFIX = 'x.'            # the texts of plugins
PAGE_PREFIXES = ('ui.', 'msg.', PLUGIN_PREFIX)  # what the page needs from a pack
EMBEDDED = ('en', 'ja')         # the page embeds the `ui.` texts of these and needs to be told which are replaced
PLACEHOLDER = re.compile(r'\{([A-Za-z_][A-Za-z0-9_]*)\}')
OWN = ('app', 'tool')           # placeholders every text can use without an argument: the tool's name, and its command
_cache = {}
_finding = False                # looking for plugin folders, which may itself ask for a text
# cli.changes.*: the lines of what changed, which appear only in the notice to a session
AGENT_PREFIXES = ('cli.page.brief.', 'cli.prompt.', 'cli.live.notice.', 'cli.changes.')
AGENT_KEYS = {'cli.notify.prompt', 'cli.notify.quote_note', 'cli.page.stop.restart',
              'cli.page.take.write', 'cli.page.take.start', 'cli.page.take.agent'}


def agent_only(key):
    """Is this text an instruction for an agent (the updater's brief, a worker's prompt, a notice to a session)? Such a
    text exists in English only and is not part of a pack to translate."""
    key = key[:-len('.one')] if key.endswith('.one') else key
    if key in AGENT_KEYS or key.startswith('cli.page.stop.') and key.endswith('.report'):
        return True
    return key.startswith(AGENT_PREFIXES) and not key.endswith('.help')


def user_dir():
    return config.config_dir() / 'lang'


def _plugin_files():
    """The packs of the loaded plugin folders, in the order of the folders."""
    global _finding
    if _finding:   # a manifest that cannot be used is described with t(): that text comes without the plugin packs
        return []
    _finding = True
    try:
        from .plugins import manifest
        return [path for folder in manifest.configured() if folder.loaded for path in _folder_packs(folder.path)]
    except Exception:   # looking up a text must not fail, least of all the one that says what is wrong
        return []
    finally:
        _finding = False


def _folder_packs(folder):
    try:
        return sorted(p for p in folder.glob('lang/*.json') if not p.name.startswith(('.', '_')) and p.is_file())
    except OSError:
        return []


def _files():
    shipped = sorted(SHIPPED.glob('*/*.json')) if SHIPPED.is_dir() else []
    try:
        user = sorted(user_dir().glob('*.json'))
    except OSError:
        user = []
    return shipped, _plugin_files(), user


def _read(path):
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _added(path):
    """(name, texts) of a plugin's or a user's pack file, or None. `lang add` never installs a file that fails here;
    a hand-made one is ignored until `lang check` passes."""
    data = _read(path)
    meta = data.get('meta') if data else None
    if not isinstance(meta, dict) or meta.get('code') != path.stem or not isinstance(data.get('messages'), dict):
        return None
    name = meta.get('name')
    return name if isinstance(name, str) else '', {k: v for k, v in data['messages'].items()
                                                   if isinstance(k, str) and isinstance(v, str) and not agent_only(k)}


def packs():
    """{code: {'name', 'messages', 'source', 'plugins', 'replaced'}} for every registered language. source joins with + what
    the texts come from (shipped, plugin, user); plugins lists the pack files of plugin folders; replaced holds the keys
    that a plugin's or a user's pack gave."""
    shipped, plugin, user = _files()
    mark = []
    for path in shipped + plugin + user:
        try:
            mark.append((str(path), path.stat().st_mtime_ns))
        except OSError:
            continue
    if _cache.get('mark') == mark:
        return _cache['packs']
    found = {}
    for path in shipped:
        data = _read(path)
        if data is not None:
            pack = found.setdefault(path.parent.name, {'name': '', 'messages': {}, 'source': 'shipped', 'plugins': [], 'replaced': set()})
            pack['messages'].update({k: v for k, v in data.items() if isinstance(k, str) and isinstance(v, str)})
    for code, pack in found.items():
        pack['name'] = pack['messages'].get(NAME_KEY) or code
    for source, paths in (('plugin', plugin), ('user', user)):
        for path in paths:
            added = _added(path)
            if added is None:
                continue
            pack = found.setdefault(path.stem, {'name': '', 'messages': {}, 'source': '', 'plugins': [], 'replaced': set()})
            pack['messages'].update(added[1])
            pack['replaced'].update(added[1])
            pack['name'] = added[0] or pack['name'] or path.stem
            if source == 'plugin':
                pack['plugins'].append(str(path))
            if source not in pack['source']:
                pack['source'] = f"{pack['source']}+{source}" if pack['source'] else source
    _cache.update(mark=mark, packs=found)
    return found


def _lookup(key, args, lang):
    found = packs()
    one = isinstance(args.get('count'), (int, float)) and not isinstance(args.get('count'), bool) and args['count'] == 1
    for code in dict.fromkeys((lang, 'en')):
        messages = (found.get(code) or {}).get('messages') or {}
        if one and key + '.one' in messages:
            return messages[key + '.one']
        if key in messages:
            return messages[key]
    return None


def render(value, lang=None):
    """The text of a plain string or of a message object {"t", "a"} (arguments may be message objects themselves)."""
    lang = lang or config.language()
    if isinstance(value, dict) and isinstance(value.get('t'), str):
        args = value.get('a') if isinstance(value.get('a'), dict) else {}
        template = _lookup(value['t'], args, lang)
        if template is None:
            return value['t']
        own = {'app': lambda: _lookup(APP_KEY, {}, lang) or names.TOOL, 'tool': lambda: names.TOOL}
        return PLACEHOLDER.sub(lambda m: render(args[m[1]], lang) if m[1] in args else own[m[1]]() if m[1] in own else m[0], template)
    return '' if value is None else str(value)


def msg(key, **args):
    """A language-neutral text for shared records."""
    return {'t': key, 'a': args}


def t(key, **args):
    """The text in the language of this machine's settings (English for a text that instructs an agent)."""
    return render({'t': key, 'a': args}, 'en' if agent_only(key) else None)


def is_msg(value):
    """Is this a message object ({"t": key, "a": {...}})?"""
    return isinstance(value, dict) and isinstance(value.get('t'), str)


def key_of(value):
    """The key of a message object, or '' for anything else (a plain text has no key)."""
    return value['t'] if is_msg(value) else ''


def join(items, key='msg.list.join'):
    """Several record texts as one: a chain of message objects whose text has {first} and {rest}. None for no item."""
    items = [item for item in items if item not in ('', None)]
    if not items:
        return None
    out = items[-1]
    for item in reversed(items[:-1]):
        out = msg(key, first=item, rest=out)
    return out


def clip(value, limit):
    """A record text cut to a length: a plain text is cut, a message object is kept whole, nothing gives ''."""
    if is_msg(value):
        return value
    return '' if value is None else str(value)[:limit]


def status_i18n(run_languages=()):
    """The `i18n` object of a status: the default language and what the page needs of every registered pack. The
    default is the first language registered here of: the languages of the run (the one set by a request, then the one
    of the job definition), the language of this machine, en. `overrides` ({code: {key: text}}, only when there is one) holds the
    `ui.` texts that a plugin's or a user's pack gave for a language whose `ui.` texts the page embeds."""
    found = {code: {'name': pack['name'], 'messages': {k: v for k, v in pack['messages'].items() if k.startswith(PAGE_PREFIXES)}}
             for code, pack in sorted(packs().items())}
    found.setdefault('en', {'name': 'English', 'messages': {}})
    wanted = [run_languages] if isinstance(run_languages, str) else list(run_languages)
    default = next((code for code in (*wanted, config.language()) if code in found), 'en')
    overrides = {}
    for code in EMBEDDED:
        pack = packs().get(code) or {}
        texts = {k: pack['messages'][k] for k in sorted(pack.get('replaced') or ()) if k.startswith('ui.')}
        if texts:
            overrides[code] = texts
    return {'default': default, 'packs': found} | ({'overrides': overrides} if overrides else {})


# ---- language packs of the user ----

def _reference():
    """The keys a translation is compared with: every shipped en text except the pack's own name and the texts for agents."""
    return {k: v for k, v in ((packs().get('en') or {}).get('messages') or {}).items()
            if k != NAME_KEY and not agent_only(k) and not k.startswith(PLUGIN_PREFIX)}


def _plugin_reference(paths):
    """The `x.` keys that pack files of plugins define, each with the text its placeholders are compared with: the
    English one, else that of the first language."""
    found = {}
    for path in sorted(paths, key=lambda p: (p.stem != 'en', p.stem)):
        for key, text in ((_added(path) or ('', {}))[1]).items():
            if key.startswith(PLUGIN_PREFIX):
                found.setdefault(key, text)
    return found


def installed(code):
    """The pack a user registered for this language ({'meta', 'messages'}), or None."""
    if not isinstance(code, str) or not config.LANGUAGE.fullmatch(code):
        return None
    data = _read(user_dir() / f'{code}.json')
    if not data or not isinstance(data.get('meta'), dict) or not isinstance(data.get('messages'), dict):
        return None
    return data


def merged(data):
    """A pack laid over the one already registered for its language, so that a file with only the new texts can be
    checked and added. Returns (pack, {'kept', 'dropped'}); texts of keys the tool no longer has are dropped."""
    meta = data.get('meta') if isinstance(data, dict) else None
    messages = data.get('messages') if isinstance(data, dict) else None
    old = installed(meta.get('code')) if isinstance(meta, dict) else None
    if isinstance(messages, dict):   # texts for agents are English only: a pack made when they were translated may still hold them
        messages = {k: v for k, v in messages.items() if not (isinstance(k, str) and agent_only(k))}
        data = data | {'messages': messages}
    if old is None or not isinstance(messages, dict):
        return data, None
    reference = _reference()
    live = lambda key: key in reference or _base(key) in reference or key.startswith(PLUGIN_PREFIX)   # its plugin may be away
    kept = {k: v for k, v in old['messages'].items() if isinstance(k, str) and live(k) and k not in messages}
    dropped = sorted(k for k in old['messages'] if isinstance(k, str) and not live(k))
    name = meta.get('name') or old['meta'].get('name') or ''
    return {'meta': meta | {'name': name}, 'messages': kept | messages}, {'kept': len(kept), 'dropped': dropped}


def _base(key):
    return key[:-len('.one')] if key.endswith('.one') else ''


def check(data, merge=True):
    """Compare a user pack with the en texts. Returns {'code', 'name', 'keys', 'errors', 'warnings'}; each finding is
    {'kind', 'key', 'detail'}. kinds: form, missing, extra, placeholder, one-without-base.
    With merge, the pack is first laid over the one registered for its language (result: 'merged')."""
    result = _check(merged(data)[0] if merge else data)
    info = merged(data)[1] if merge else None
    return result | {'merged': info} if info else result


def _check(data, plugin_keys=None, prefix=None, complete=False):
    """A user pack, or with `prefix` (what the `x.` keys of this plugin start with) a pack of a plugin folder, whose
    `complete` says that the language has every text without it."""
    errors, warnings = [], []
    add = lambda box, kind, key='', detail='': box.append({'kind': kind, 'key': key, 'detail': detail})
    meta = data.get('meta') if isinstance(data, dict) else None
    messages = data.get('messages') if isinstance(data, dict) else None
    code = meta.get('code') if isinstance(meta, dict) else None
    name = meta.get('name') if isinstance(meta, dict) else None
    if not isinstance(code, str) or not config.LANGUAGE.fullmatch(code):
        add(errors, 'form', 'meta.code', t('cli.lang.check.code'))
    if not isinstance(name, str) or not name.strip():
        add(errors, 'form', 'meta.name', t('cli.lang.check.name'))
    if not isinstance(messages, dict) or not all(isinstance(k, str) and isinstance(v, str) for k, v in messages.items()):
        add(errors, 'form', 'messages', t('cli.lang.check.messages'))
        return {'code': code, 'name': name, 'keys': 0, 'errors': errors, 'warnings': warnings}
    translated = _reference()
    if plugin_keys is None:
        plugin_keys = _plugin_reference(_plugin_files())
    reference = translated | plugin_keys
    shipped = SHIPPED / code if isinstance(code, str) and config.LANGUAGE.fullmatch(code) else None
    partial = bool(shipped and shipped.is_dir())   # a pack for a shipped language may override only some texts
    known = plugin_keys | messages
    if partial:
        for path in sorted(shipped.glob('*.json')):
            known = (_read(path) or {}) | known
    for key in sorted(translated if prefix is None or not complete else ()):
        if key not in messages and not _base(key):
            add(warnings if partial else errors, 'missing', key)
    for key in sorted(messages):
        base = _base(key)
        if base and base not in known:
            add(errors, 'one-without-base', key, t('cli.lang.check.no_base', base=base))
        if prefix is not None and key.startswith(PLUGIN_PREFIX) and not (prefix and key.startswith(prefix)):
            add(errors, 'extra', key, t('cli.lang.check.prefix', prefix=prefix) if prefix else t('cli.lang.check.no_name'))
            continue
        if key not in reference and base not in reference:
            # a text of a plugin that is not here is kept, not refused
            add(warnings if key.startswith(PLUGIN_PREFIX) else errors, 'extra', key, t('cli.lang.check.agent') if agent_only(key) else '')
            continue
        want = set(PLACEHOLDER.findall(reference.get(key) or reference.get(base) or ''))
        if base:   # the singular form may leave out placeholders such as {count}
            want |= set(PLACEHOLDER.findall(reference.get(base) or ''))
        have = set(PLACEHOLDER.findall(messages[key]))
        if have - want - set(OWN) or (not base and want - have - {'app'}):   # a translation may write the name out
            add(errors, 'placeholder', key, t('cli.lang.check.placeholder', want=', '.join(sorted(want)) or '-', have=', '.join(sorted(have)) or '-'))
    return {'code': code, 'name': name, 'keys': len(messages), 'errors': errors, 'warnings': warnings}


def check_plugin(path):
    """Check the packs of a plugin folder. Returns {'folder', 'plugin', 'packs': [result of each file, with 'file']}."""
    from .plugins import manifest
    target = config.expand(str(path)).resolve()
    if not target.is_dir():
        raise ValueError(t('cli.plugins.add.no_folder', path=str(target)))
    files = _folder_packs(target)
    if not files:
        raise ValueError(t('cli.lang.check.no_packs', folder=str(target)))
    registered = [f for f in manifest.configured() if f.path.resolve() == target]
    name = manifest.folder(target).name or next((f.entry for f in registered if f.entry), '')
    prefix = f'{PLUGIN_PREFIX}{name}.' if name else ''
    keys = _plugin_reference(files)
    english = _plugin_reference([p for p in files if p.stem == 'en'])
    elsewhere = [p for p in _plugin_files() if p.parent.parent.resolve() != target] + [user_dir() / f'{p.stem}.json' for p in files]
    translated = _reference()
    results = []
    for file in files:
        data = read_pack(file)
        have = {k for p in elsewhere if p.stem == file.stem for k in (_added(p) or ('', {}))[1]}
        complete = (SHIPPED / file.stem).is_dir() or all(k in have for k in translated if not _base(k))
        result = _check(data, keys, prefix, complete)
        add = lambda box, kind, key, detail: result[box].append({'kind': kind, 'key': key, 'detail': detail})
        if result['code'] != file.stem:
            add('errors', 'form', 'meta.code', t('cli.lang.check.file_name', code=file.stem))
        messages = data.get('messages') if isinstance(data, dict) else None
        if isinstance(messages, dict):
            for key in sorted(k for k in keys if prefix and k.startswith(prefix) and not _base(k)):
                if key not in english:   # without English, every other language would show the key itself
                    add('errors', 'missing', key, t('cli.lang.check.no_english'))
                elif key not in messages:
                    add('warnings', 'missing', key, '')
        results.append({'file': str(file)} | result)
    return {'folder': str(target), 'plugin': name, 'packs': results}


def check_shipped(code):
    """Check a language that ships with the tool: all of its files together, where a missing text is an error."""
    folder = SHIPPED / code if config.LANGUAGE.fullmatch(code or '') else None
    if not folder or not folder.is_dir():
        raise ValueError(t('cli.lang.not_shipped', code=code))
    messages = {}
    for path in sorted(folder.glob('*.json')):
        messages |= {k: v for k, v in (_read(path) or {}).items() if k != NAME_KEY and not agent_only(k)}
    result = check({'meta': {'code': code, 'name': (packs().get(code) or {}).get('name') or code}, 'messages': messages}, merge=False)
    return result | {'errors': result['errors'] + result['warnings'], 'warnings': []}


def template(code):
    """A pack to translate: every en key with its en text."""
    if not config.LANGUAGE.fullmatch(code or ''):
        raise ValueError(t('cli.lang.check.code'))
    return {'meta': {'code': code, 'name': ''}, 'messages': dict(sorted(_reference().items()))}


def missing(code):
    """A pack with only the en texts that the pack registered for this language lacks, to translate and add."""
    old = installed(code)
    if old is None:
        raise ValueError(t('cli.lang.not_installed_user', code=code))
    reference, have = _reference(), old['messages']
    lacks = lambda key: key not in have and (not _base(key) or _base(key) not in have)   # a singular form goes with its base
    return {'meta': {'code': code, 'name': old['meta'].get('name') or ''}, 'messages': {k: v for k, v in sorted(reference.items()) if lacks(k)}}


def read_pack(path):
    try:
        return json.loads(Path(path).read_text(encoding='utf-8'))
    except (OSError, ValueError) as exc:
        raise ValueError(t('cli.lang.unreadable', file=str(path), reason=str(exc))) from None


def add(path):
    """Check a pack and install it as <config folder>/lang/<code>.json, laid over the one already registered."""
    data = read_pack(path)
    result = check(data)
    data = merged(data)[0]
    if result['errors']:
        return result | {'installed': False}
    target = user_dir() / f'{result["code"]}.json'
    target.parent.mkdir(parents=True, exist_ok=True)
    temp = target.with_name(f'.{target.name}.tmp')
    temp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    temp.replace(target)
    return result | {'installed': True, 'file': str(target)}


def remove(code):
    path = user_dir() / f'{code}.json'
    if not config.LANGUAGE.fullmatch(code or '') or not path.is_file():
        raise ValueError(t('cli.lang.not_installed', code=code))
    path.unlink()
    return {'removed': code}


def listing():
    reference = _reference()
    rows = []
    for code, pack in sorted(packs().items()):
        lacking = sum(key not in pack['messages'] and not _base(key) for key in reference)
        row = {'code': code, 'name': pack['name'], 'source': pack['source'], 'keys': len(pack['messages']), 'missing': lacking}
        if pack['plugins']:
            row['plugins'] = pack['plugins']
        if lacking and pack['source'].endswith('user') and 'shipped' not in pack['source']:   # texts the tool gained after the pack was made: shown in English until translated
            row['next'] = t('cli.lang.list.update', count=lacking, tool=names.TOOL, code=code)
        rows.append(row)
    return rows
