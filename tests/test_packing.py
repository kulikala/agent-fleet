"""The packed form of the status: "fdz1:" + base64(zlib(JSON as UTF-8))."""
import base64
import json
import zlib

import pytest

from agent_fleet import packing, status


def test_round_trip_keeps_every_character():
    value = {'x': '</script><script>alert(1)</script>&', '\u65e5\u672c\u8a9e': ['\u30ef\u30fc\u30ab\u30fc', '\U0001f600', 'line\nbreak', 1.5, None, True]}
    packed = packing.pack(value)
    assert packed.startswith('fdz1:') and '<' not in packed and '\n' not in packed
    assert packing.unpack(packed) == value
    assert packing.unpack_text(packing.pack_text('plain \u00e9')) == 'plain \u00e9'


def test_the_form_is_the_one_in_the_contract():
    packed = packing.pack({'a': 1})
    raw = zlib.decompress(base64.b64decode(packed[len('fdz1:'):]))
    assert json.loads(raw.decode('utf-8')) == {'a': 1}                       # the JSON itself, with no wrapper
    other = 'fdz1:' + base64.b64encode(zlib.compress('{"b": "\u3042"}'.encode('utf-8'), 6)).decode('ascii')
    assert packing.unpack(other) == {'b': '\u3042'}


@pytest.mark.parametrize('text', ['', '{"a": 1}', 'fdz2:abc', 'fdz1:not base64!', 'fdz1:' + base64.b64encode(b'not zlib').decode()])
def test_other_text_is_refused(text):
    with pytest.raises(ValueError):
        packing.unpack(text)


def test_status_in_the_page_is_packed_this_way():
    data = {'schema': 'agent-fleet.status/1', 'tasks': [{'id': 'a', 'memo': '</script>'}]}
    page = status.replace_status_data('<script type="text/plain" id="status-data"></script><p>keep</p>', data)
    inside = page[page.index('>') + 1:page.index('</script>')]
    assert packing.unpack(inside) == data and page.endswith('<p>keep</p>')
