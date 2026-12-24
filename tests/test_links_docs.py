"""Every relative Markdown link and anchor in the repository resolves."""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SKIP = {'plan', '.handoff', 'node_modules', '.git', '.pytest_cache', '.venv'}
LINK = re.compile(r'\[(?:[^\[\]]|\[[^\]]*\])*\]\(\s*<?([^)\s>]+)>?[^)]*\)')


def markdown_files():
    return sorted(p for p in ROOT.rglob('*.md') if not SKIP & set(p.relative_to(ROOT).parts))


def prose(text):
    """The text without fenced code blocks and code spans, where brackets are not links."""
    out, fence = [], None
    for line in text.splitlines():
        mark = re.match(r'\s*(`{3,}|~{3,})', line)
        if fence:
            if mark and mark.group(1).startswith(fence):
                fence = None
        elif mark:
            fence = mark.group(1)
        else:
            out.append(line)
    return re.sub(r'`[^`\n]*`', 'code', '\n'.join(out))


def anchors(path):
    """The anchors GitHub gives the headings of a file."""
    seen, found, fence = {}, set(), None
    for line in path.read_text(encoding='utf-8').splitlines():
        mark = re.match(r'\s*(`{3,}|~{3,})', line)
        if mark:
            if fence is None:
                fence = mark.group(1)
            elif mark.group(1).startswith(fence):
                fence = None
            continue
        heading = None if fence else re.match(r'#{1,6}\s+(.*?)\s*#*$', line)
        if not heading:
            continue
        title = re.sub(r'\[([^\]]*)\]\([^)]*\)', r'\1', heading.group(1))
        slug = re.sub(r'[^\w\- ]', '', title.lower()).replace(' ', '-')
        count = seen.get(slug, 0)
        seen[slug] = count + 1
        found.add(f'{slug}-{count}' if count else slug)
    return found


def test_relative_links_and_anchors_resolve():
    dead = []
    for source in markdown_files():
        for target in LINK.findall(prose(source.read_text(encoding='utf-8'))):
            if re.match(r'[a-z][a-z0-9+.-]*:', target, re.I):
                continue
            path, _, anchor = target.partition('#')
            file = (source.parent / path).resolve() if path else source
            where = f'{source.relative_to(ROOT)}: {target}'
            if not file.exists():
                dead.append(f'{where} (no such file)')
            elif anchor and file.suffix == '.md' and anchor not in anchors(file):
                dead.append(f'{where} (no such heading)')
    assert not dead, '\n'.join(dead)


def test_skills_do_not_link_into_each_other():
    """Skills name each other, so that a partial install fails with a clear name."""
    skills = ROOT / 'skills'
    outside = []
    for source in skills.rglob('*.md'):
        own = skills / source.relative_to(skills).parts[0]
        for target in LINK.findall(prose(source.read_text(encoding='utf-8'))):
            path = target.partition('#')[0]
            if path and not re.match(r'[a-z][a-z0-9+.-]*:', path, re.I) \
                    and not (source.parent / path).resolve().is_relative_to(own):
                outside.append(f'{source.relative_to(ROOT)}: {target}')
    assert not outside, '\n'.join(outside)
