"""SharePoint: a folder that a sync client keeps on this machine, and the URL of the same folder in the browser.

Settings:  {provider: sharepoint, root: <place of the synced folder>, url: <https URL of that folder>}

    folder   the URL of the place below `url`
    child    {base}/{path}
    file     the document library's viewer:  <library>/Forms/AllItems.aspx?id=<file>&parent=<its folder>
             (the library is the first three parts of the URL's path below /sites/ or /teams/, else the first part)
"""
from urllib.parse import quote, unquote, urlsplit

from ... import places
from . import Provider, encode, https_base


class SharePoint(Provider):
    name = 'sharepoint'
    label = 'SharePoint'

    def link(self, place, setting):
        if not places.shared_form(setting.get('root')):
            return None
        base = https_base(setting.get('url'))
        if not base:
            return None
        below = [part for part in place.relative.parts if part != '.']
        folder = '/'.join([base, encode(below)]) if below else base
        split = urlsplit(base)
        parts = [unquote(part) for part in split.path.split('/') if part] + below
        library = parts[:3] if parts and parts[0] in ('sites', 'teams') else parts[:1]
        viewer = None
        if library and (len(library) == 3 or parts[0] not in ('sites', 'teams')):
            here = quote('/' + '/'.join(parts), safe='')   # the folder's path on the server, as a query value
            viewer = f'https://{split.netloc}/{encode(library)}/Forms/AllItems.aspx?id={here}%2F{{path}}&parent={here}{{/parent}}'   # a file directly in the folder: the folder itself, no trailing slash
        return {'folder': folder, 'child': '{base}/{path}', 'file': viewer}
