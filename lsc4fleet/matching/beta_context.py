"""Read-only evidence for the combined beta. Nothing here scores a match or changes a declaration.

Only the known mapped TU8 image and the caller's batch index are eligible. The index suggests a class;
it does not certify a physical vtable. Caller words and reconstruction-source declarations have separate labels.
"""
import csv
import hashlib
import io
import os
import re
import struct
import subprocess
import threading
from bisect import bisect_left
from collections import defaultdict
from functools import lru_cache
from itertools import accumulate
from pathlib import Path

from lsc4fleet.batches import tools_hold
from lsc4fleet.core import config, pinning, runner
from lsc4fleet.matching import siblings


BASE = siblings.BASE
# SHA-256 of the locally validated, mapped retail TU8 image, not of a disc, XEX or alternate build.
TU8_SHA256 = 'f2ec1b4b1feb561b1ea2962c77801094dc28fb70774406813ab83a4914b5e8a5'
MAX_IMAGE, MAX_INDEX, MAX_ROWS = 32 << 20, 16 << 20, 65000
MAX_SPAN, MAX_FACTS, MAX_CHARS = 65536, 5, 1250
ADDR = re.compile('[0-9A-Fa-f]{8}')
OID = re.compile('[0-9a-f]{40}')
ID = r'[A-Za-z_][A-Za-z_0-9]*'
CLASS = re.compile(ID + '(?:::' + ID + ')*')
LOCK = threading.Lock()


def pe_sections(img):
    """Virtual spans in a mapped PowerPC BE PE image; never use file-section offsets."""
    pe = struct.unpack_from('<I', img, 60)[0]
    if img[:2] != b'MZ' or img[pe:pe+4] != b'PE\0\0' or struct.unpack_from('<H', img, pe+4)[0] != 0x1f2:
        raise ValueError('not a mapped Xenon image')
    count, opt = struct.unpack_from('<H12xH', img, pe+6)
    if not 1 <= count <= 96 or opt < 32 or struct.unpack_from('<I', img, pe+52)[0] != BASE:
        raise ValueError('wrong image base or section table')
    areas = {}
    for i in range(count):
        h = pe + 24 + opt + i * 40
        name = img[h:h+8].rstrip(b'\0')
        size, off = struct.unpack_from('<II', img, h+8)
        flags, = struct.unpack_from('<I', img, h+36)
        if name in areas or off + size > len(img):
            raise ValueError('ambiguous section')
        areas[name] = off, off + size, flags
    return areas


def intersecting(spans):
    """Reject overlapping .pdata extents (including nested spans); do not guess at ownership."""
    bad, end, owner = set(), 0, 0
    for start, size in sorted(spans.items()):
        if start < end:
            bad.update((owner, start))
        if start + size > end:
            end, owner = start + size, start
    return bad


@lru_cache(maxsize=1)
def catalog(img, oid):
    """Read the pinned census once per verified image/index pair. Keep only bounded candidate call sites."""
    areas = pe_sections(img)
    text = [(lo + BASE, hi + BASE) for lo, hi, flags in areas.values() if flags & 0x20000000 and not flags & 0x80000000]
    lo, hi, _ = areas[b'.pdata']
    if (hi-lo) % 8 or (hi-lo) // 8 > MAX_ROWS:
        raise ValueError('unusable .pdata')
    spans, duplicates = {}, set()
    for start, bits in struct.iter_unpack('>II', memoryview(img)[lo:hi]):
        size = ((bits >> 8) & 0x3fffff) * 4
        if start in spans:
            duplicates.add(start)
        spans[start] = size
    bad = duplicates | intersecting(spans)
    starts = sorted(a for a in spans if spans[a])
    ends = list(accumulate((a+spans[a] for a in starts), max))
    entries, slots = {}, defaultdict(dict)
    with tools_hold.batch_index((None, oid)) as file:
        if file.seek(0, 2) > MAX_INDEX:
            raise ValueError('index too large')
        file.seek(0)
        reader = csv.DictReader(file)
        if not {'address', 'size', 'class', 'slot', 'status'} <= set(reader.fieldnames or ()):
            raise ValueError('incomplete index')
        for i, row in enumerate(reader):
            if i >= MAX_ROWS or not ADDR.fullmatch(row['address'] or ''):
                raise ValueError('malformed index')
            a = int(row['address'], 16)
            if a in entries:
                raise ValueError('duplicate index entry')
            size = int(row['size'] or 0)
            cls = row['class'] or ''
            slot = int(row['slot']) if re.fullmatch(r'[0-9]{1,4}', row['slot'] or '') else -1
            before_end = bisect_left(starts, a+size)
            span_ok = (spans[a] == size if a in spans else
                       ((not before_end or ends[before_end-1] <= a) and row.get('found_by') != 'pdata'))
            ok = (a not in bad and not a % 4 and 0 < size <= MAX_SPAN and not size % 4
                  and span_ok and any(l <= a and a+size <= h for l, h in text)
                  and row['status'] in ('checked', 'ported', 'noted', 'not started'))
            entries[a] = (size if ok else 0), cls, slot
            if ok and cls and len(cls) <= 96 and CLASS.fullmatch(cls) and 0 <= slot < 1024:
                # Even an otherwise plausible class is unusable when the index names two targets for one slot.
                slots[cls][slot] = a if slot not in slots[cls] else None
    xrefs = defaultdict(list)
    for a, size in sorted(spans.items()):
        if not size or entries.get(a, (0,))[0] != size:
            continue
        raw = memoryview(img)[a-BASE:a-BASE+size]
        for i, (w,) in enumerate(struct.iter_unpack('>I', raw)):
            if w >> 26 == 18 and w & 1:
                pc = a + 4*i
                dest = siblings.destination(pc, w)
                if not a <= dest < a + size and dest in entries and len(xrefs[dest]) < 12:
                    xrefs[dest].append((a, pc))
    return img, entries, slots, spans, xrefs, areas


def snapshot(oid):
    # Hash each read, but return the *shared* verified bytes. Parallel workers should not retain an image copy each.
    with LOCK, open(runner.image(), 'rb') as image:
        img = image.read(MAX_IMAGE+1)
        if len(img) > MAX_IMAGE or hashlib.sha256(img).hexdigest() != TU8_SHA256:
            return None
        return catalog(img, oid)


def word(img, pc):
    return struct.unpack_from('>I', img, pc-BASE)[0]


def reachable(img, start, size):
    """Intraprocedural conservative reachability. Never invent a successor for indirect jumps or data tables."""
    queue, visited = [start], set()
    while queue and len(visited) < 8192:
        pc = queue.pop()
        while start <= pc < start+size and pc not in visited and len(visited) < 8192:
            visited.add(pc)
            w = word(img, pc)
            op = w >> 26
            if op == 18 and not w & 1:
                pc = siblings.destination(pc, w)
                continue
            if op == 16:
                disp = (w & 0xfffc) - (0x10000 if w & 0x8000 else 0)
                dst = ((0 if w & 2 else pc) + disp) & 0xffffffff
                if not w & 1:
                    queue.append(dst)
                    if (w >> 21) & 20 == 20:
                        break
            elif op == 19:
                xo = (w >> 1) & 1023
                if xo in (16, 528):  # bclr/bcctr; a linked call may return, but its target is unknown
                    if not w & 1 and (w >> 21) & 20 == 20:
                        break
                elif xo not in (0, 33, 129, 150, 193, 225, 257, 289, 417, 449):
                    break
            elif op in (0, 1, 2, 3, 17):
                break  # reserved/trap/system; no ordinary successor established here
            pc += 4
    return visited


def d_offset(w):
    return (w & 0xffff) - (0x10000 if w & 0x8000 else 0)


def arg_setup(w):
    """Recognized writes in immediately preceding words, not an argument count or reaching-def claim."""
    op, rt, ra, rb = w >> 26, (w >> 21) & 31, (w >> 16) & 31, (w >> 11) & 31
    if 3 <= rt <= 10:
        if op == 14:
            return f'addi r{rt},r{ra},{d_offset(w)}' if ra else f'li r{rt},{d_offset(w)}'
        if op in (32, 34, 40, 42) and ra:
            name = {32: 'lwz', 34: 'lbz', 40: 'lhz', 42: 'lha'}[op]
            return f'{name} r{rt},{d_offset(w)}(r{ra})'
    if 3 <= ra <= 10 and w & 0xfc0007ff == 0x7c000378 and rt == rb:
        return f'mr r{ra},r{rt}'
    return ''


def caller_facts(img, target, entries, xrefs):
    facts, used = [], set()
    for start, pc in xrefs.get(target, ()):
        if start in used or pc not in reachable(img, start, entries[start][0]):
            continue
        used.add(start)
        prefix = []
        for p in (pc-4, pc-8):
            if p < start or not (ins := arg_setup(word(img, p))):
                break
            prefix.insert(0, f'{p:08X} {ins}')
        lead = '; adjacent words: ' + ', '.join(prefix) if prefix else ''
        facts.append(f'[retail bl] caller {start:08X}, site {pc:08X} -> {target:08X}{lead}.')
        if len(facts) == 2:
            break
    return facts


def slot_fact(img, a, entry, slots, areas):
    """Check a unique, aligned read-only table candidate and independently named nearby target addresses."""
    _, cls, slot = entry
    group = slots.get(cls, {})
    if group.get(slot) != a or b'.rdata' not in areas:
        return ''
    lo, hi, flags = areas[b'.rdata']
    if flags & 0xa0000000 or not flags & 0x40000000:
        return ''
    near = [(n, v) for n, v in group.items() if 0 < abs(n-slot) <= 4]
    if any(v is None for _, v in near) or len({v for _, v in near} - {a}) < 2:
        return ''
    found, pos = [], lo
    needle = struct.pack('>I', a)
    for _ in range(512):
        pos = img.find(needle, pos, hi)
        if pos < 0:
            break
        base = pos - slot*4
        if not pos % 4 and base >= lo and all(base + n*4 + 4 <= hi and word(img, BASE+base+n*4) == v for n, v in near):
            found.append(base + BASE)
            if len(found) > 1:
                return ''
        pos += 1
    else:
        return ''
    if len(found) == 1:
        return (f'[index + retail table] {cls} slot {slot}: [{found[0]:08X}+0x{4*slot:X}] = {a:08X}; '
                f'{len(near)} nearby indexed slots agree. Not a dynamic receiver type.')
    return ''


def dispatch_fact(start, words, live):
    """A contiguous load/load/mtctr/bctrl on the same registers, not a named vtable or resolved implementation."""
    for i in range(len(words)-3):
        a, b, c, d = words[i:i+4]
        pc = start + 4*i
        vr, fr = (a >> 21) & 31, (b >> 21) & 31
        ra, off = (a >> 16) & 31, d_offset(b)
        if (pc in live and a >> 26 == b >> 26 == 32 and ra and vr and d_offset(a) == 0 and (b >> 16) & 31 == vr
                and 0 <= off <= 4092 and not off % 4 and c == 0x7c0903a6 | fr << 21 and d == 0x4e800421):
            return (f'[retail pattern] {pc:08X}: pointer read at 0(r{ra}), then +0x{off:X} from that pointer, '
                    f'mtctr/bctrl at {pc+8:08X}/{pc+12:08X}. Vtable-shaped; owner and destination unknown.')
    return ''


def entry_fact(start, words):
    """A load/store directly through still-unmodified incoming r3; stop at ANY unmodelled instruction."""
    memory = {32: ('read', 4), 34: ('read', 1), 36: ('write', 4), 38: ('write', 1), 40: ('read', 2),
              42: ('read', 2), 44: ('write', 2), 48: ('read', 4), 50: ('read', 8), 52: ('write', 4), 54: ('write', 8)}
    for i, w in enumerate(words[:16]):
        op, rt, ra = w >> 26, (w >> 21) & 31, (w >> 16) & 31
        if op in memory and ra == 3:
            action, width = memory[op]
            return (f'[retail entry] {start+4*i:08X}: {width}-byte {action} at incoming r3{d_offset(w):+#x}; '
                    'object ownership, C++ field type and size not established.')
        if op in (14, 15, 32, 34, 40, 42) or w & 0xfc1fffff == 0x7c0802a6:  # incl. mflr
            if rt == 3:
                break
        elif op not in (36, 38, 44, 48, 50, 52, 54) and w != 0x60000000:
            break
    return ''


def git_read(wt, *args):
    env = dict(os.environ, GIT_NO_LAZY_FETCH='1', GIT_ALLOW_PROTOCOL='', GIT_TERMINAL_PROMPT='0',
               GIT_NO_REPLACE_OBJECTS='1')
    cmd = [pinning.exe('git'), '-C', wt, *args]
    return subprocess.run(cmd, env=env, stdin=subprocess.DEVNULL, capture_output=True, check=True,
                          timeout=2, creationflags=config.NOWIN).stdout


def tree_oids(wt, paths):
    # One local commit snapshot for the manifest and every source; git_read disables all transports.
    raw = git_read(wt, 'ls-tree', '-z', 'HEAD', '--', *paths)
    result = {}
    for line in raw.decode('ascii').split('\0'):
        if m := re.fullmatch(r'100(?:644|755) blob ([0-9a-f]{40})\t(.+)', line):
            result[m[2]] = m[1]
    return result


def local_file(wt, rel, limit):
    root = Path(wt).resolve()
    path = (root / rel).resolve(strict=True)
    if path != root / rel or not path.is_relative_to(root) or not path.is_file():
        return b''
    with path.open('rb') as file:
        raw = file.read(limit + 1)
    return raw if len(raw) <= limit else b''


def checked_blob(raw, oid):
    for data in (raw, raw.replace(b'\r\n', b'\n')):
        if hashlib.sha1(b'blob %d\0' % len(data) + data).hexdigest() == oid:
            return data
    return b''  # locally edited, missing or not the tagged committed file


@lru_cache(maxsize=2)
def symbols(raw):
    result = {}
    reader = csv.DictReader(io.StringIO(raw.decode('utf-8-sig'), newline=''))
    if reader.fieldnames != tools_hold.HEADER:
        return result
    for i, row in enumerate(reader):
        if i >= MAX_ROWS:
            return {}
        a = (row['address'] or '').upper()
        if a in result or None in row or not ADDR.fullmatch(a):
            return {}
        result[a] = row['symbol'], row['flags']
    return result


@lru_cache(maxsize=2)
def committed_symbols(wt, oid):
    if not OID.fullmatch(oid) or not 0 < int(git_read(wt, 'cat-file', '-s', oid)) <= 4 << 20:
        return {}
    return symbols(checked_blob(git_read(wt, 'cat-file', 'blob', oid), oid))


def prototype(src, a, sym):
    if not re.fullmatch(ID, sym or '') or len(sym) > 72 or not re.match(r'//\s*0x' + a + ':', src, re.I):
        return ''
    # Match one plain top-level function definition only; ignore declarations, literals, and commented-out examples.
    if '\\\n' in src or re.search(r'^\s*#\s*(?:if|define|undef)', src, re.M):
        return ''
    src = re.sub(r'''/\*[\s\S]*?\*/|//[^\n]*|"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*' ''', ' ', src, flags=re.X)
    pattern = r'^([A-Za-z_]\w*(?:[\w:*& \t]{0,72})[ \t*&])(' + re.escape(sym) + r'\s*\([^();{}\n]{0,150}\))\s*\{'
    hits = list(re.finditer(pattern, src, re.M | re.ASCII))
    if len(hits) != 1 or src[:hits[0].start()].count('{') != src[:hits[0].start()].count('}'):
        return ''
    sig = ' '.join(''.join(hits[0].groups()).split())
    return sig if len(sig) <= 180 and re.fullmatch(r'[\w *&:,()]+', sig, re.ASCII) else ''


ERRORS = (OSError, ValueError, UnicodeError, KeyError, TypeError, IndexError, ImportError, csv.Error,
          RuntimeError, struct.error, subprocess.SubprocessError)


def declaration(wt, matched, calls):
    if not wt or not calls:
        return ''
    paths = ['src/%08X.cpp' % dest for dest in calls]
    try:
        oids = tree_oids(wt, ['matches.csv', *paths])
        raw = local_file(wt, 'matches.csv', 4 << 20)
        if not raw or 'matches.csv' not in oids:
            return ''
        syms = symbols(raw)
        # A replay can hold out rows in its local manifest. Do not require unrelated records to be identical,
        # but the exact symbol+flags for this address must exist BOTH locally and at the source blob's commit.
        oid = oids['matches.csv']
        original = syms if checked_blob(raw, oid) else committed_symbols(wt, oid)
        for (dest, pc), path in zip(calls.items(), paths):
            key = '%08X' % dest
            sym, flags = syms.get(key, (None, None))
            if (not sym or original.get(key) != (sym, flags) or flags != matched.get(key)
                    or not tools_hold.FLAGS.fullmatch(flags or '') or path not in oids):
                continue
            src = checked_blob(local_file(wt, path, 65536), oids[path]).decode('utf-8-sig')
            if sig := prototype(src, key, sym):
                return (f'[retail bl + matched source] {pc:08X} -> {key}; {path}@{oids[path][:12]} '
                        f'defines `{sig}`. Reconstruction declaration, not proof of retail C++ types.')
    except ERRORS:
        pass  # missing or changed project source does not suppress independent retail evidence
    return ''


def format_context(wt, addr, size, matched, pin, packet_text):
    """Return a bounded sample or nothing. Never re-pin a row or accept a mutable index/alternate game image."""
    try:
        from lsc4fleet.matching.beta_switch import packet_words
        if not (pin and len(pin) == 2 and all(isinstance(p, str) and OID.fullmatch(p) for p in pin)
                and 0 < size <= MAX_SPAN and not size % 4):
            return ''
        parsed = packet_words(packet_text)
        if not parsed:
            return ''
        a, words = parsed
        if a != int(addr, 16) or a < BASE or len(words)*4 != size:
            return ''
        frozen = snapshot(pin[1])
        if not frozen:
            return ''
        img, entries, slots, spans, xrefs, areas = frozen
        if img[a-BASE:a-BASE+size] != struct.pack('>%dI' % len(words), *words):
            return ''
        if a not in entries or entries[a][0] != size:
            return ''  # the existing row check is authoritative; enrich only on exact agreement
        live = reachable(img, a, size)
        callers = caller_facts(img, a, entries, xrefs)
        calls = {}
        for i, w in enumerate(words):
            pc = a + i*4
            if pc in live and w >> 26 == 18 and w & 1:
                dst = siblings.destination(pc, w)
                if not a <= dst < a+size and entries.get(dst, (0,))[0] and '%08X' % dst in matched:
                    calls.setdefault(dst, pc)
                    if len(calls) == 3:
                        break
        facts = (slot_fact(img, a, entries[a], slots, areas), *callers[:1], declaration(wt, matched, calls),
                 dispatch_fact(a, words, live), entry_fact(a, words), *callers[1:])
        extent = '.pdata + index' if a in spans else 'index estimate only; no .pdata extent'
        head = (f'Local evidence sample (TU8 SHA-256 {TU8_SHA256[:12]}; index {pin[1][:12]}; extent: {extent}). '
                'Omissions are not evidence of absence:')
        lines = [head]
        for fact in filter(None, facts):
            if len(lines) <= MAX_FACTS and sum(map(len, lines)) + len(lines) + len(fact) <= MAX_CHARS:
                lines.append(fact)
        return '\n'.join(lines) if len(lines) > 1 else ''
    except ERRORS:
        return ''
