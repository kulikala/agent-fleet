"""A command of the user's own that knows the URL of a place.

Settings:  {provider: command, root: <place>, command: <command line or list of words>,
            label: <text>, timeout: <seconds, default 10>, keep: <seconds an answer is kept, default 86400>}

The command runs once per place, with the path of the place on this machine as its last argument and the written form
in the environment variable AGENT_FLEET_PLACE. It prints either one https URL (the folder) or a JSON LinkSpec
({"folder": ..., "child": ..., "file": ..., "label": ...}). The answer is kept in the state folder of this machine; a
failure (a non-zero exit, the time limit, something that is not https) gives no link, a warning on stderr, and is
tried again after five minutes.
"""
import json
import os
import shlex
import subprocess
import sys
import time

from ... import config, names, places, shim
from ...i18n import t
from . import Provider

TIMEOUT, KEEP, RETRY = 10, 86400, 300


def _number(value, default):
    return value if isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0 else default


class Command(Provider):
    name = 'command'

    def link(self, place, setting):
        command = setting.get('command')
        words = shlex.split(command) if isinstance(command, str) else [str(word) for word in command] if isinstance(command, list) else []
        if not words:
            return None
        store = config.state_dir() / 'links' / (places.short_hash(json.dumps([words, setting.get("root"), place.written], ensure_ascii=False), 16) + '.json')
        now = time.time()
        try:
            kept = json.loads(store.read_text(encoding='utf-8'))
            if isinstance(kept, dict) and now - kept.get('at', 0) < (_number(setting.get('keep'), KEEP) if kept.get('found') else RETRY):
                return self._labelled(kept.get('found'), setting)
        except (OSError, ValueError):
            pass
        found = self._ask(words, place, _number(setting.get('timeout'), TIMEOUT))
        try:
            store.parent.mkdir(parents=True, exist_ok=True)
            temp = store.with_name(f'.{store.name}.{os.getpid()}')
            temp.write_text(json.dumps({'at': now, 'found': found}, ensure_ascii=False), encoding='utf-8')
            os.replace(temp, store)
        except OSError:
            pass
        return self._labelled(found, setting)

    @staticmethod
    def _labelled(found, setting):
        if not isinstance(found, dict):
            return None
        label = setting.get('label')
        return found | ({'label': label} if isinstance(label, str) and label and not found.get('label') else {})

    @staticmethod
    def _ask(words, place, timeout):
        def failed(why):
            print(f'{names.TOOL}: ' + t('cli.links.command.none', place=place.written, why=why), file=sys.stderr)
            return None
        try:
            done = subprocess.run(words + [str(place.path)], capture_output=True, text=True, timeout=timeout, stdin=subprocess.DEVNULL,
                                  env=shim.child_env(**{names.env('PLACE'): place.written}))
        except subprocess.TimeoutExpired:
            return failed(t('cli.links.command.timeout', seconds=f'{timeout:g}'))
        except OSError as exc:
            return failed(type(exc).__name__)
        if done.returncode != 0:
            return failed(t('cli.links.command.exit', code=done.returncode))
        text = done.stdout.strip()
        if text.startswith('{'):
            try:
                found = json.loads(text)
            except ValueError:
                return failed(t('cli.links.command.not_json'))
            if not isinstance(found, dict) or not str(found.get('folder') or '').startswith('https://'):
                return failed(t('cli.links.command.no_folder'))
            return {key: found.get(key) for key in ('folder', 'child', 'file', 'label') if found.get(key) is not None}
        if text.startswith('https://') and len(text.split()) == 1:
            return {'folder': text, 'child': None, 'file': None}
        return failed(t('cli.links.command.neither'))
