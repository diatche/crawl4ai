"""Build exact-pericope commentary notes from saved Azbyka verse Markdown.

Run with --pericope, --input-base and a new --output-dir (see README.md).
Offline and stdlib-only; never writes to the input captures. All spans are bytes.
"""

import argparse
from collections import defaultdict
from dataclasses import dataclass, field
import hashlib
import json
from pathlib import Path
import re
import sys
from tempfile import TemporaryDirectory
import unicodedata
from urllib.parse import urlsplit, urlunsplit


BIBLE = 'https://azbyka.ru/biblia/in/?'
BOOKS = {'Heb': 'Hebr', 'Hebr': 'Hebr'}
# The retained Hebr 13:20–21 pages establish this commentary's numbered homily.
KNOWN_ROOTS = {'/otechnik/Ioann_Zlatoust/tolkovanie-na-poslanie-k-evrejam'}
CREDIT = re.compile(r'\[([^\[\]]+)\]\((https://azbyka\.ru/otechnik/[^\s()<>]+)\)')
PEER = re.compile(r' {0,3}##(?:[ \t]+(.*)|$)')
LEMMA = re.compile(r'^(?:ст\.|vv?\.)\s*\d+(?:\s*[-–—]\s*\d+)?[.\s]*\*\*', re.I)
LANG = re.compile(r'^<!--\s*lang\s*:\s*([a-z]{2,8}(?:-[a-z0-9]{2,8})*)\s*-->$', re.I | re.M)
DATE = re.compile(r'(?<!\d)(?:\d{1,2}[./-]\d{1,2}[./-]\d{4}|\d{4}-\d{2}-\d{2}|'
                  r'\d{1,2}\s+[а-яёa-z]+\s+\d{4}|\d{4}\s*(?:г\.|года))(?!\d)', re.I)
COMPLEX = re.compile(rb'^ *(?:[-+*][ \t]|\d+[.)][ \t]|`{3,}|~{3,}|\||<|\[\^)|^(?:\t| {4})', re.M)
Span = tuple[int, int]


def digest(data):
    return hashlib.sha256(data).hexdigest()


def label(text):
    return ' '.join(unicodedata.normalize('NFC', text).split()).casefold()


def pericope(spec):
    """Expand exact sets and render a single canonical spelling for equivalent sets."""
    chapters = {}
    order = {}
    for segment in spec.split(';'):
        m = re.fullmatch(r'([A-Za-z0-9]{1,10})\.([1-9][0-9]{0,2}):(.+)', segment.strip())
        if not m:
            raise ValueError('Use book-qualified verses, e.g. Hebr.13:20-21 or Lk.1:39-49,56.')
        book, chapter, intervals = m.groups()
        book, chapter = BOOKS.get(book, book), int(chapter)
        if book in order and chapter < order[book]:
            raise ValueError('Chapters must be in forward order within each book.')
        coord = book, chapter
        if coord in chapters and next(reversed(chapters)) != coord:
            raise ValueError('Repeated chapter segments must be adjacent.')
        order[book] = chapter
        verses = chapters.setdefault(coord, [])
        for interval in intervals.split(','):
            m = re.fullmatch(r'([1-9][0-9]{0,2})(?:-([1-9][0-9]{0,2}))?', interval.strip())
            if not m:
                raise ValueError(f'Invalid verse interval: {interval!r}.')
            start, end = int(m[1]), int(m[2] or m[1])
            if end < start or (verses and start <= verses[-1]):
                raise ValueError('Verse intervals must be forward and non-overlapping.')
            verses.extend(range(start, end + 1))
    segments, refs = [], []
    for (book, chapter), verses in chapters.items():
        intervals = []
        start = end = verses[0]
        for v in verses[1:] + [None]:
            if v == end + 1:
                end = v
                continue
            intervals.append(str(start) if start == end else f'{start}-{end}')
            start = end = v
        segments.append(f'{book}.{chapter}:' + ','.join(intervals))
        refs.extend((book, chapter, v) for v in verses)
    return ';'.join(segments), refs


@dataclass
class Page:
    path: str
    ref: str
    url: str
    raw: bytes = b''
    meta: dict = field(default_factory=dict)

    def read(self, span):
        return self.raw[slice(*span)]


@dataclass
class Occurrence:
    page: Page
    span: Span
    heading: Span
    author: str
    credits: list
    body: Span | None = None
    reason: str | None = None
    id: int = -1
    paragraphs: tuple = ()
    keys: tuple = ()
    identity: tuple = ()
    locator: tuple = ()
    markers: tuple = ()

    def record(self):
        return dict(id=self.id, page=self.page.path, url=self.page.url, span=self.span,
                    heading_span=self.heading, author=self.author, credits=self.credits)


def named_author(text):
    # The selected div's peer headings are bylines, but bare ordinals, section
    # labels and anonymous/unknown bylines are not evidence for a named author.
    words = re.findall(r'[^\W\d_]+', text)
    return (len(words) >= 2 and sum(w[0].isupper() for w in words) >= 2
            and not re.match(r'^\W*(?:[\d#]|беседа\b|проповедь\b|глава\b|часть\b|'
                             r'неизвестн\w*\b|аноним\w*\b|без\s+автора\b|'
                             r'unknown\b|anonymous\b|chapter\b|sermon\b|section\b)', text, re.I))


def top_level(lines):
    """Yield indices outside fenced code, comments and indented/quoted lines."""
    fence, comment = '', False
    for i, line in enumerate(lines):
        if comment:
            comment = '-->' not in line
            continue
        m = re.match(r' {0,3}(`{3,}|~{3,})(.*)', line)
        if fence:
            if m and m[1].startswith(fence) and not m[2].strip():
                fence = ''
        elif m:
            fence = m[1]
        elif re.match(r' {0,3}<!--', line):
            comment = '-->' not in line
        elif not re.match(r' {4}|\t| {0,3}>', line):
            yield i
    if fence or comment:
        raise ValueError('Unclosed Markdown fence or comment makes page boundaries uncertain.')


def parse_page(page):
    # LF and CRLF keep their exact byte counts; decode for syntax only.
    raw_lines = re.findall(rb'[^\n]*\n|[^\n]+$', page.raw)
    lines = [line.decode('utf-8').removesuffix('\n').removesuffix('\r') for line in raw_lines]
    offsets = [0]
    for raw_line in raw_lines:
        offsets.append(offsets[-1] + len(raw_line))
    if (len(lines) < 4 or not re.fullmatch(r'# [^\s].*', lines[0])
            or lines[1] != f'<{page.url}>'):
        raise ValueError('Expected the fetcher title and exact verse URL.')
    page.meta.update(title=lines[0][2:], header_span=(0, offsets[2]))
    peers = [(i, m) for i in top_level(lines[2:]) if (m := PEER.fullmatch(lines[i + 2]))]
    peers = [(i + 2, m) for i, m in peers]
    if not peers:
        raise ValueError('No top-level commentary sections after the verse quote.')
    quote = [line for line in lines[2:peers[0][0]] if line.strip()]
    if not quote or not all(re.match(r'^ {0,3}>', line) for line in quote) or not any(
            line.lstrip(' >\t') for line in quote):
        raise ValueError('Missing leading verse quote or unexpected text before the first byline.')
    page.meta['quote_span'] = offsets[2], offsets[peers[0][0]]
    for (start, match), end in zip(peers, [i for i, _ in peers[1:]] + [len(lines)]):
        heading = offsets[start], offsets[start + 1]
        author = (match[1] or '').strip()
        credits = []
        for i in top_level(lines[start + 1:end]):
            i += start + 1
            if m := CREDIT.fullmatch(lines[i].strip()):
                parts = urlsplit(m[2])
                if (re.fullmatch(r'/otechnik/[^/]+/[^/]+(?:/[^/]+)*/?', parts.path)
                        and not set(parts.path.split('/')) & {'.', '..'}):
                    credits.append((i, dict(title=m[1], url=m[2], span=(offsets[i], offsets[i + 1]))))
        reason = None
        if not named_author(author):
            reason = 'ambiguous byline or peer heading'
        elif not credits:
            reason = 'missing standalone work credit'
        elif any(line.strip() for line in lines[credits[-1][0] + 1:end]):
            reason = 'uncredited tail after work citation'
        else:
            # Terminal credit + new explicit lemma proves a split; multiple
            # terminal citations or mere layout changes do not.
            cursor = start + 1
            for j, (i, _) in enumerate(credits):
                if not any(line.strip() for line in lines[cursor:i]):
                    reason = 'work citation without a distinct preceding body'
                    break
                if j and not LEMMA.match(next(line.strip() for line in lines[cursor:i] if line.strip())):
                    reason = 'multiple possible work assignments'
                    break
                cursor = i + 1
        if reason:
            yield Occurrence(page, (offsets[start], offsets[end]), heading, author,
                             [credit for _, credit in credits], reason=reason)
            continue
        cursor = start + 1
        for j, (i, credit) in enumerate(credits):
            stop = end if j == len(credits) - 1 else i + 1
            yield Occurrence(page, (offsets[cursor if j else start], offsets[stop]), heading,
                             author, [credit], (offsets[cursor], offsets[i]))
            cursor = i + 1


def page_candidates(book, chapter, verse):
    spellings = [book] + [alias for alias, canonical in BOOKS.items() if canonical == book and alias != book]
    return [Page(f'{b}/{b}.{chapter}/{b}.{chapter}.{verse}.md', f'{b}.{chapter}:{verse}',
                 f'{BIBLE}{b}.{chapter}:{verse}') for b in spellings]


def identify(url, roots):
    p = urlsplit(url)
    path = p.path.rstrip('/')
    parent, child = path.rsplit('/', 1)
    part = ''
    if parent in roots and re.fullmatch(r'[0-9]+', child):
        path, part = parent, child
    # Query parameters can identify an edition or translation. Do not strip them.
    return urlunsplit((p.scheme, p.netloc, path, p.query, '')), (part, p.fragment)


def paragraphs(raw, start):
    # Complex Markdown can contain internal blank lines without a safe split.
    separators = [] if COMPLEX.search(raw) else list(re.finditer(rb'\r?\n(?:[ \t]*\r?\n)+', raw))
    cursor = 0
    for a, b in [(m.start(), m.end()) for m in separators] + [(len(raw), len(raw))]:
        chunk = raw[cursor:a].rstrip(b'\r\n')
        if chunk.strip():
            yield start + cursor, start + cursor + len(chunk)
        cursor = b


def prepare(occ, roots):
    credit = occ.credits[0]
    work, occ.locator = identify(credit['url'], roots)
    raw = occ.page.read(occ.body)
    text = raw.decode().replace('\r\n', '\n')
    language = sorted(set(match.lower() for match in LANG.findall(text)))
    occ.identity = label(occ.author), label(credit['title']), work, next(iter(language), '')
    if len(language) > 1:
        occ.reason = 'conflicting language markers'
    # Explicit internal headings and dates distinguish sermons even when a
    # recurring paragraph is equal. A verse lemma is not an author heading.
    lines = text.split('\n')
    exposed = [lines[i].strip() for i in top_level(lines)]
    first = next((line for line in exposed if line), '')
    lemma = first if LEMMA.match(first) else ''
    headings = tuple(line for line in exposed if re.match(r'^#{1,6}\s', line))
    dates = tuple(sorted({m.group() for m in DATE.finditer(text)}))
    occ.markers = lemma, headings, dates
    occ.paragraphs = tuple(paragraphs(raw, occ.body[0]))
    occ.keys = tuple(key(occ.page.read(p)) for p in occ.paragraphs)
    if not occ.keys:
        occ.reason = 'missing commentary body'


def key(data):
    return data.replace(b'\r\n', b'\n')


@dataclass
class Block:
    # Chunks copy complete source spans, except that a join starts at the first
    # unmatched paragraph of the right witness and inserts a blank line if needed.
    chunks: list
    atoms: list
    mapped: list
    keys: tuple

    @classmethod
    def from_occurrence(cls, occ):
        return cls([(occ, occ.body)], [(occ, p) for p in occ.paragraphs], [(occ, 0, 'kept')], occ.keys)

    @property
    def order(self):
        return min(w.id for w, _, _ in self.mapped)


def compatible(a, b):
    for x, _, _ in a.mapped:
        for y, _, _ in b.mapped:
            if x.page.path == y.page.path or x.locator != y.locator:
                return False
            if any(p and q and p != q for p, q in zip(x.markers, y.markers)):
                return False
            # If only one side is dated or section-marked, don't assume the
            # unmarked excerpt belongs to it without a shared unit locator.
            if x.markers[1:] != y.markers[1:] and not any(x.locator):
                return False
    return True


def placements(needle, haystack):
    return [i for i in range(len(haystack) - len(needle) + 1) if haystack[i:i + len(needle)] == needle]


def absorb(target, other, offset, disposition):
    target.mapped.extend((w, i + offset, disposition if d == 'kept' else d) for w, i, d in other.mapped)


def contain(blocks, flags, *, after_join=False):
    # Longest original survivors first, so a shorter witness can be mapped
    # directly into a unique retained treatment, not a chain of discarded ones.
    retained = []
    for small in sorted(blocks, key=lambda b: (-len(b.keys), b.order)):
        fits = [(big, pos) for big in retained if len(big.keys) > len(small.keys)
                and (not after_join or len(big.chunks) > 1 and small.order > big.order)
                and compatible(big, small) for pos in placements(small.keys, big.keys)]
        if len(fits) == 1:
            big, offset = fits[0]
            absorb(big, small, offset, 'contained')
        else:
            if fits:
                flags.add('multiple containment placements')
            retained.append(small)
    return sorted(retained, key=lambda b: b.order)


def overlap(left, right):
    if not compatible(left, right):
        return 0, False
    sizes = [n for n in range(1, min(len(left.keys), len(right.keys))) if left.keys[-n:] == right.keys[:n]]
    if not sizes:
        return 0, False
    n = sizes[-1]
    anchor = left.keys[-n:]
    a, b = left.atoms[-1][0], right.atoms[0][0]
    evidence = any(a.locator) or bool(a.markers[0] and a.markers[0] == b.markers[0])
    prose = any(not LEMMA.match(p.decode()) and not re.match(rb'^[ \t]*(?:[*_#>\[<`~]|[-+]\s|\d+[.)]\s)', p)
                and any(c.isalpha() for c in p.decode()) for p in anchor)
    unique = (len(sizes) == 1 and len(placements(anchor, left.keys)) == 1
              and len(placements(anchor, right.keys)) == 1 and not any(
                  right.keys[-i:] == left.keys[:i] for i in range(1, min(len(left.keys), len(right.keys)))))
    return n, bool(evidence and prose and unique)


def reduce_group(occurrences):
    flags = set()
    blocks = []
    for occ in occurrences:
        candidate = Block.from_occurrence(occ)
        matches = [b for b in blocks if b.keys == candidate.keys and compatible(b, candidate)]
        if len(matches) == 1:
            absorb(matches[0], candidate, 0, 'equal')
        else:
            if matches:
                flags.add('multiple equal treatments')
            blocks.append(candidate)
    blocks = contain(blocks, flags)
    while True:
        edges = {(i, j): result for i, a in enumerate(blocks) for j in range(i + 1, len(blocks))
                 if (result := overlap(a, blocks[j]))[0]}
        for (i, j), (size, proven) in edges.items():
            left, right = blocks[i], blocks[j]
            combined = left.keys + right.keys[size:]
            # A later witness that fits the proposed join at exactly one offset
            # corroborates it rather than demanding a different continuation.
            rivals = {b if a == i else a for a, b in edges
                      if (a, b) != (i, j) and (a == i or b == j)}
            if not proven or j != i + 1 or any(
                    k <= j or not compatible(left, blocks[k]) or not compatible(right, blocks[k])
                    or len(placements(blocks[k].keys, combined)) != 1 for k in rivals):
                flags.add('ambiguous or unsupported paragraph overlap')
                continue
            tail_occ, tail = right.atoms[size]
            first = next(k for k, (occ, (a, b)) in enumerate(right.chunks)
                         if occ is tail_occ and a <= tail[0] < b)
            left.chunks.append((tail_occ, (tail[0], right.chunks[first][1][1])))
            left.chunks.extend(right.chunks[first + 1:])
            absorb(left, right, len(left.keys) - size, 'overlap')
            left.atoms.extend(right.atoms[size:])
            left.keys = combined
            blocks = contain(blocks[:j] + blocks[j + 1:], flags, after_join=True)
            break
        else:
            return blocks, sorted(flags)


def slug(text, limit):
    return re.sub(r'[^\w]+', '-', label(text)).strip('-')[:limit] or 'text'


def render(pericope_id, book, identity, group):
    blocks, flags = reduce_group(group)
    author = group[0].author
    work = group[0].credits[0]['title']
    hash_id = digest(json.dumps([pericope_id, *identity], ensure_ascii=False).encode())[:12]
    filename = f'{slug(author, 22)}--{slug(work, 26)}--{slug(pericope_id, 26)}--{hash_id}.md'
    path = f'{book}/{filename}'
    note = bytearray(f'# {author} — {work} — {pericope_id}\n\n'.encode())
    if flags:
        note.extend(b'Overlapping variants without a proven alignment are retained separately.\n\n')
    witness_map, block_map = [], []
    notes_payload = bytearray()
    for i, block in enumerate(blocks, 1):
        anchor = f'treatment-{i}'
        note.extend(f'## Treatment {i}\n\n<a id="{anchor}"></a>\n\n'.encode())
        start = len(note)
        pieces, atom_spans = [], []
        for occ, (a, b) in block.chunks:
            if pieces and not re.search(rb'\r?\n[ \t]*\r?\n$', note):
                note.extend(b'\n' if note.endswith(b'\n') else b'\n\n')
            offset = len(note)
            note.extend(occ.page.raw[a:b])
            pieces.append(dict(witness=occ.id, source_span=(a, b), note_span=(offset, len(note))))
            atom_spans.extend((s - a + offset, t - a + offset) for source, (s, t) in block.atoms
                              if source is occ and a <= s < t <= b)
        payload = note[start:]
        notes_payload.extend(payload)
        block_map.append(dict(anchor=anchor, payload_span=(start, len(note)), payload_sha256=digest(payload),
                              paragraph_spans=atom_spans, pieces=pieces))
        retained_ids = [source.id for source, _ in block.atoms]
        for occ, offset, disposition in block.mapped:
            end = offset + len(occ.keys)
            if tuple(key(note[a:b]) for a, b in atom_spans[offset:end]) != occ.keys:
                raise RuntimeError(f'Witness {occ.id} does not replay from {path}#{anchor}')
            witness_map.append(dict(occ.record(), body_span=occ.body, paragraph_spans=occ.paragraphs,
                                    disposition=disposition, anchor=anchor, paragraph_interval=(offset, end),
                                    retained_witnesses=list(dict.fromkeys(retained_ids[offset:end])),
                                    locator=occ.locator, unit_markers=occ.markers))
        note.extend(b'\n\n')
    note.extend(b'## Source witnesses\n\n')
    citations = {}
    for occ in group:
        heading = occ.page.read(occ.heading)
        credits = tuple(occ.page.read(c['span']) for c in occ.credits)
        citations.setdefault((heading, credits), {})[occ.page.url] = occ.page.meta['title']
    for (heading, credits), urls in citations.items():
        note.extend(heading)
        note.extend(b'\n')
        for credit in credits:
            note.extend(credit)
            note.extend(b'\n\n')
        for url, title in urls.items():
            note.extend(f'- <{url}> — {title}\n'.encode())
        note.extend(b'\n')
    witness_map.sort(key=lambda w: w['id'])
    return path, bytes(note), dict(path=path, sha256=digest(note), payload_sha256=digest(notes_payload),
                                  author=author, work=work, work_url=identity[2], language=identity[3] or None,
                                  pericope=pericope_id, blocks=block_map, witnesses=witness_map, ambiguities=flags)


def build(spec, input_base, output):
    pericope_id, refs = pericope(spec)
    if output.exists() or output.is_symlink():
        raise ValueError('Output directory already exists; choose a new directory for this run.')
    pages, occurrences, unresolved = [], [], []
    for book, chapter, verse in refs:
        candidates = page_candidates(book, chapter, verse)
        available = [p for p in candidates if (input_base / p.path).exists()]
        page = (available or candidates)[0]
        pages.append(page.meta)
        page.meta.update(path=page.path, ref=f'{book}.{chapter}:{verse}', url=page.url)
        try:
            if len(available) > 1:
                raise ValueError('Multiple alias captures for this verse; retain one verified spelling.')
            page.raw = (input_base / page.path).read_bytes()
            page.meta['sha256'] = digest(page.raw)
            if b'\x00' in page.raw or b'\r' in key(page.raw):
                raise ValueError('Unsupported control character or line ending in Markdown.')
            parsed = list(parse_page(page))
            # Check the complete section partition before considering any group.
            boundary = page.meta['quote_span'][1]
            for occ in parsed:
                if occ.span[0] != boundary:
                    raise RuntimeError(f'Section coverage failed in {page.path}')
                boundary = occ.span[1]
                occ.id = len(occurrences)
                occurrences.append(occ)
            if boundary != len(page.raw):
                raise RuntimeError(f'Section coverage failed at EOF in {page.path}')
        except (OSError, ValueError) as error:
            if isinstance(error, UnicodeDecodeError):
                reason = 'capture is not valid UTF-8'
            elif isinstance(error, FileNotFoundError):
                reason = 'missing requested verse capture'
            elif isinstance(error, OSError):
                reason = f'unreadable capture (errno {error.errno})'
            else:
                reason = str(error)
            unresolved.append(dict(page=page.path, url=page.url, disposition='unresolved', reason=reason,
                                   span=(0, len(page.raw)) if 'sha256' in page.meta else None))
    roots = KNOWN_ROOTS | {urlsplit(c['url']).path.rstrip('/') for o in occurrences if not o.reason
                           for c in o.credits if len(urlsplit(c['url']).path.strip('/').split('/')) == 3}
    groups = defaultdict(list)
    problems = []
    for occ in occurrences:
        if not occ.reason:
            prepare(occ, roots)
        if occ.reason:
            problems.append(occ)
        else:
            groups[occ.identity].append(occ)
    # A gap with a named byline but no credit could be any work by that author.
    # If there are credits, use only the proven candidate works for withholding.
    blocked = set()
    for occ in problems:
        author = label(occ.author) if named_author(occ.author) else ''
        works = {identify(credit['url'], roots)[0] for credit in occ.credits}
        blocked.update(g for g in groups if (author or works) and (not author or author == g[0])
                       and (not works or g[2] in works))
        unresolved.append(dict(occ.record(), disposition='unresolved', reason=occ.reason))
    notes, files = [], {}
    for identity, group in sorted(groups.items()):
        if identity in blocked:
            unresolved.extend(dict(o.record(), disposition='unresolved',
                                   reason='withheld: related witness has unresolved attribution or boundary') for o in group)
            continue
        path, data, note = render(pericope_id, refs[0][0], identity, group)
        if path in files:
            raise RuntimeError(f'Filename collision at {path}')
        files[path] = data
        notes.append(note)
    reported = [w['id'] for n in notes for w in n['witnesses']] + [g['id'] for g in unresolved if 'id' in g]
    if sorted(reported) != list(range(len(occurrences))):
        raise RuntimeError('Not every commentary occurrence has exactly one disposition.')
    inventory = dict(version=1, pericope=pericope_id, pages=pages, notes=notes, unresolved=unresolved)
    files['inventory.json'] = (json.dumps(inventory, ensure_ascii=False, indent=2) + '\n').encode()
    output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix='.azbyka-', dir=output.parent) as tmp:
        stage = Path(tmp) / 'output'
        for relative, data in files.items():
            dest = stage / relative
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(data)
        for relative, data in files.items():
            if (stage / relative).read_bytes() != data:
                raise RuntimeError(f'Staged artifact mismatch: {relative}')
        if output.exists() or output.is_symlink():
            raise ValueError('Output directory appeared during the build; use a new path.')
        stage.rename(output)
    print(output / 'inventory.json')
    if unresolved:
        print(f'{len(unresolved)} unresolved items; see inventory.json. Repair or verify the raw captures '
              'before treating the packet as complete.', file=sys.stderr)
    return 1 if unresolved else 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--pericope', required=True)
    parser.add_argument('--input-base', required=True, type=Path)
    parser.add_argument('--output-dir', required=True, type=Path)
    args = parser.parse_args(argv)
    try:
        return build(args.pericope, args.input_base, args.output_dir)
    except ValueError as error:
        parser.error(str(error))
    except OSError as error:
        parser.error(f'Could not publish the output: {error}. Check the destination and retry in a fresh directory.')


if __name__ == '__main__':
    raise SystemExit(main())
