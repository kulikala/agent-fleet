"""Every text key used in the source exists in the English and Japanese packs with the same placeholders, and no key is left unused.

The scan is static: a key is any string literal of the package that looks like a key (`cli.…` or `msg.…`), so tables of
keys count as uses. Keys are never built from parts, which is what makes this scan complete."""
import ast
import json
import re
from pathlib import Path

from agent_fleet import i18n

PACKAGE = Path(i18n.__file__).parent
KEY = re.compile(r'(cli|msg)\.[a-z0-9_]+(\.[a-z0-9_]+)*')
FILES = ('cli', 'messages')
# Keys that the source reaches without writing them out: none. A key that is built at run time must be listed here,
# with a comment that says where it is built.
DYNAMIC = set()


def pack(code):
    out = {}
    for name in FILES:
        out |= json.loads((PACKAGE / 'lang' / code / f'{name}.json').read_text(encoding='utf-8'))
    return {k: v for k, v in out.items() if KEY.fullmatch(k)}


def sources():
    return sorted(p for p in PACKAGE.rglob('*.py') if '__pycache__' not in p.parts)


def literals():
    """key -> the places that write it, for every string literal that is a key."""
    found = {}
    for path in sources():
        for node in ast.walk(ast.parse(path.read_text(encoding='utf-8'))):
            if isinstance(node, ast.Constant) and isinstance(node.value, str) and KEY.fullmatch(node.value):
                found.setdefault(node.value, []).append(f'{path.relative_to(PACKAGE)}:{node.lineno}')
    return found


def calls():
    """(key, argument names, place) of each t('key', name=...) and msg('key', name=...) whose arguments are all written out."""
    out = []
    for path in sources():
        for node in ast.walk(ast.parse(path.read_text(encoding='utf-8'))):
            if not isinstance(node, ast.Call) or not node.args:
                continue
            name = node.func.attr if isinstance(node.func, ast.Attribute) else getattr(node.func, 'id', '')
            first = node.args[0]
            if name in ('t', 'msg') and isinstance(first, ast.Constant) and isinstance(first.value, str) and KEY.fullmatch(first.value):
                if all(k.arg for k in node.keywords):                      # no **args
                    out.append((first.value, {k.arg for k in node.keywords}, f'{path.relative_to(PACKAGE)}:{node.lineno}'))
    return out


def test_every_key_in_the_source_is_in_both_packs():
    used = literals()
    for code in ('en', 'ja'):
        # a text that instructs an agent exists in English only
        missing = {key: places[0] for key, places in used.items() if key not in pack(code) and not (code != 'en' and i18n.agent_only(key))}
        assert not missing, f'{code}: {missing}'
    assert not [key for key in pack('ja') if i18n.agent_only(key)]


def test_english_and_japanese_have_the_same_keys_and_placeholders():
    en, ja = pack('en'), pack('ja')
    assert {k for k in set(en) ^ set(ja) if not k.endswith('.one') and not i18n.agent_only(k)} == set()      # a singular form is the language's own
    different = {k: (en[k], ja[k]) for k in set(en) & set(ja)
                 if set(i18n.PLACEHOLDER.findall(en[k])) != set(i18n.PLACEHOLDER.findall(ja[k]))}
    assert not different


def test_calls_give_the_placeholders_of_the_text():
    en = pack('en')
    wrong = {}
    for key, given, place in calls():
        want = set(i18n.PLACEHOLDER.findall(en.get(key, ''))) - set(i18n.OWN)
        if want != given - set(i18n.OWN):
            wrong[place] = (key, sorted(want), sorted(given))
    assert not wrong


def test_no_key_in_the_packs_is_unused():
    used = set(literals()) | DYNAMIC
    for code in ('en', 'ja'):
        unused = sorted(k for k in pack(code) if k not in used and not (k.endswith('.one') and k[:-4] in used))
        assert not unused, f'{code}: {unused}'


def test_the_shipped_languages_pass_the_check(capsys):
    from agent_fleet import dispatcher
    for code in ('en', 'ja'):
        result = i18n.check_shipped(code)
        assert result['errors'] == [] and result['keys'] > 500, (code, result['errors'][:5])
        assert dispatcher.main(['lang', 'check', code]) == 0
        assert json.loads(capsys.readouterr().out)['code'] == code
