"""Packed data shared with the page: the prefix, then base64 of zlib-compressed UTF-8 JSON.

The page decodes it with DecompressionStream('deflate'). The text has no '<', so it can sit inside a script element.
"""
import base64
import json
import zlib

from .names import PACK_PREFIX


def pack_text(text):
    """Pack a JSON text."""
    return PACK_PREFIX + base64.b64encode(zlib.compress(text.encode('utf-8', 'replace'), 6)).decode('ascii')


def pack(value):
    """Pack a value as compact JSON."""
    return pack_text(json.dumps(value, ensure_ascii=False, separators=(',', ':')))


def unpack_text(packed):
    if not isinstance(packed, str) or not packed.startswith(PACK_PREFIX):
        raise ValueError(f'packed data must start with {PACK_PREFIX}')
    try:
        return zlib.decompress(base64.b64decode(packed[len(PACK_PREFIX):], validate=True)).decode('utf-8')
    except (ValueError, zlib.error) as exc:
        raise ValueError(f'packed data cannot be read: {exc}') from None


def unpack(packed):
    return json.loads(unpack_text(packed))
