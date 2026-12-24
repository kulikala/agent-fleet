"""Link providers: they turn a place into URLs that open it in a browser (the `links` object of a status).

A LinkSpec is {"provider", "label", "folder", "child", "file"}:

    folder   the https URL of the place's folder
    child    a template for the URL of a folder below it, or None
    file     a template for the URL of a file below it, or None

Templates are filled by the page: {base} is the folder URL, {path} the path below the folder (each part URL-encoded,
joined with "/"), {name} the URL-encoded name of the last part, {parent} the encoded path of its parent folder (empty
for what lies directly in the folder), {/parent} the same with a "/" before it, and empty when the parent is the folder
itself: <folder>{/parent} is the parent folder without a trailing "/". Only https URLs are used.

Settings:  links: [{provider: <name>, root: <place>, ...}, ...]
The first entry whose root contains the place decides the link. Without one, the page offers only "copy path".

A provider is an object of a class derived from `Provider`. The built-in ones are `local` (no link), `sharepoint` and
`command`; a plugin file adds others with `LINK_PROVIDERS = [MyProvider(), ...]`.

The path of a place on this machine is for the provider alone: it never goes into a status or a shared record.
"""
import re
import sys
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from urllib.parse import quote, urlsplit

from ... import config, names, places
from ...i18n import t
from .. import generation, modules, warn

TEMPLATE_WORDS = {'base', 'path', 'name', 'parent', '/parent'}
_cache = {}


@dataclass
class Place:
    """The place a link is asked for.

    written    the form shared by every machine (~/<relative> or <root>:<relative>)
    path       the path on this machine
    relative   the path below the root of the settings entry, as a POSIX path ('.' for the root itself)
    """
    written: str
    path: Path
    relative: PurePosixPath


class Provider:
    name = ''              # what the settings write in `provider:`
    label = ''             # the default label of the links: a string or a message object
    source = 'built-in'    # 'built-in' or the file that defined it

    def link(self, place, setting):
        """The LinkSpec of a place for one entry of the settings, or None when there is no link.
        `provider` and `label` may be left out. Anything that is not https is dropped by the caller."""
        return None


def https_base(url):
    """A URL from the settings with spaces and non-ASCII characters encoded, without the trailing "/". Anything that is
    not a plain https URL (another scheme, a query or a fragment) gives ''."""
    if not isinstance(url, str):
        return ''
    parts = urlsplit(url.strip())
    if parts.scheme != 'https' or not parts.hostname or parts.query or parts.fragment:
        return ''
    return f'https://{parts.netloc}' + quote(parts.path.rstrip('/'), safe='/%')


def encode(parts):
    return '/'.join(quote(part, safe='') for part in parts)


def _https(url):
    if not isinstance(url, str) or not re.fullmatch(r'https://[^\s<>"\']+', url):
        return ''
    try:
        return url if urlsplit(url).hostname else ''
    except ValueError:
        return ''


def _template(value):
    """A template that can only give an https URL: it starts with {base} or https://, and uses the known words."""
    if not isinstance(value, str) or not re.fullmatch(r'(\{base\}|https://)[^\s<>"\']*', value):
        return None
    if set(re.findall(r'\{([^{}]*)\}', value)) - TEMPLATE_WORDS:
        return None
    return value


def clean(found, provider):
    """What a provider returned, as a LinkSpec that is safe to show, or None."""
    if not isinstance(found, dict):
        return None
    folder = _https(found.get('folder'))
    if not folder:
        return None
    label = found.get('label')
    if not (isinstance(label, str) and label) and not (isinstance(label, dict) and isinstance(label.get('t'), str)):
        label = provider.label or provider.name
    return {'provider': provider.name, 'label': label, 'folder': folder, 'child': _template(found.get('child')), 'file': _template(found.get('file'))}


def providers():
    """{name: provider}: the built-in ones, then those of the plugin files (a later one of the same name wins)."""
    from . import command, local, sharepoint
    loaded = modules()
    mark = generation()
    if _cache.get('mark') == mark:
        return _cache['providers']
    found = {p.name: p for p in (local.Local(), sharepoint.SharePoint(), command.Command())}
    taken_over = {}
    for path, module in loaded:
        for provider in getattr(module, 'LINK_PROVIDERS', None) or []:
            if isinstance(provider, Provider) and re.fullmatch(names.ID_PATTERN, provider.name or ''):
                provider.source = str(path)
                before = found.get(provider.name)
                if before is not None and before.source != provider.source:
                    taken_over.setdefault(provider.name, []).append(before.source)
                found[provider.name] = provider
            else:
                warn(path, t('cli.plugins.not_provider'))
    _cache.update(mark=mark, providers=found, replaced=taken_over)
    return found


def replaced():
    """{name: [sources]} of the providers that a later one of the same name replaced."""
    providers()
    return _cache['replaced']


def spec(place):
    """The LinkSpec for a written place, or None."""
    settings = config.get('links') or []
    if not place or not isinstance(place, str) or not isinstance(settings, list):
        return None
    try:
        target = places.resolve(place)
    except ValueError:
        return None
    known = providers()
    for setting in settings:
        if not isinstance(setting, dict) or not isinstance(setting.get('root'), str):
            continue
        try:
            relative = target.resolve().relative_to(places.resolve(setting['root']).resolve(strict=True))
        except (OSError, ValueError, RuntimeError):
            continue   # the root is not on this machine, or the place is outside it
        provider = known.get(setting.get('provider'))
        if provider is None:
            print(f'{names.TOOL}: ' + t('cli.links.unknown_provider', provider=str(setting.get('provider'))), file=sys.stderr)
            return None
        try:
            found = provider.link(Place(place, target, PurePosixPath(relative.as_posix())), dict(setting))
        except Exception as exc:   # a provider of a plugin must not stop the status
            print(f'{names.TOOL}: ' + t('cli.links.failed', provider=provider.name, why=type(exc).__name__), file=sys.stderr)
            return None
        return clean(found, provider)
    return None


def for_job(job):
    """The `links` object of a status: {"input": LinkSpec|None, "output": LinkSpec|None}."""
    return {'input': spec((job.get('input') or {}).get('dir', '')), 'output': spec((job.get('output') or {}).get('dir', ''))}
