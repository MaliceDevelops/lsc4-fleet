"""Pure helpers for the fleet harness. No worker settings, compiler or network required."""
import bisect
import collections
import difflib
import hashlib
import re
import struct
import threading
from pathlib import Path


REG = re.compile(r'\b[rfv]\d+\b')
TARGET = re.compile(r'-?(?:0x[\da-f]+|\d+)')


def branch_offset(text, pc, base):
    """match.py disassembles each compiled word at zero, each game word at its PC."""
    op, _, operands = text.partition(' ')
    target = operands.split(',')[-1].strip()
    if not op.startswith('b') or op in ('bl', 'bla') or not TARGET.fullmatch(target):
        return None
    n = int(target, 0)
    if base is not None:
        return n - base
    n &= 0xffffffff
    return pc + (n - 0x100000000 if n >= 0x80000000 else n)


def branch_difference(a, b, i, j, base, mapping, length):
    """Only local targets. A shifted but aligned destination is still the same block."""
    x = branch_offset(a, i * 4, None)
    y = branch_offset(b, j * 4, base)
    if x is None or y is None or not 0 <= y < length * 4:
        return ''
    if mapping.get(x // 4, x // 4) == y // 4:
        return ''
    return 'local branch at +0x%X | +0x%X goes to %+#x | %+#x' % (4*i, 4*j, x, y)


def positional(rows):
    return [(4*i, *(v.strip() for v in line[13:].partition(' | ')[::2]))
            for i, line in enumerate(rows) if line.startswith('**')]


def regs(text):
    """Destination and sources for common XDK instructions. Omit implicit operands."""
    op, _, args = text.partition(' ')
    found = REG.findall(args)
    if not found or op.startswith(('st', 'b', 'cmp', 'fcmp', 'mt', '.')):
        return '', found
    return found[0], found[1:]


def context(code, pos, reg, as_input=False):
    """Find one producer and the next consumer without crossing a redefinition."""
    start = pos if not as_input and regs(code[pos])[0] == reg else pos - 1
    producer = next((i for i in range(start, -1, -1) if regs(code[i])[0] == reg), None)
    parts = []
    if producer is not None:
        parts.append('def +0x%X %s' % (4*producer, code[producer]))
    for i in range(start+1, len(code)):
        dest, sources = regs(code[i])
        if reg in sources:
            parts.append('use +0x%X %s' % (4*i, code[i]))
            break
        if dest == reg:
            break
    return ', '.join(parts)


def symptom(rows, marks, literal_pcs=(), has_callee=False):
    """Describe the first connected group rather than treating its uses as separate edits."""
    if not marks:
        return '', ''
    off, a, b = marks[0]
    i = off // 4
    x, y = REG.findall(a), REG.findall(b)
    op = a.partition(' ')[0]
    same_shape = (REG.sub('_', a) == REG.sub('_', b) or (op == 'lis' and b.startswith('lis ')))
    if same_shape and x != y and len(x) == len(y):
        pairs = [(r, s) for r, s in zip(x, y) if r != s]
        r, s = pairs[0]
        reverse = len(pairs) == 2 and pairs[1] == (s, r) and regs(a)[0] == regs(b)[0]
        # A later use of the other register isn't proof of a second displaced definition.
        exchanged = (regs(a)[0] == r and regs(b)[0] == s and
                     any(regs(u)[0] == s and regs(v)[0] == r and REG.sub('_', u) == REG.sub('_', v)
                         for _, u, v in marks[1:]))
        tag = 'reversed inputs' if reverse else 'exchanged temporaries' if exchanged else 'register choice'
        mine, game = zip(*(tuple(x.strip() for x in l[13:].partition(' | ')[::2]) for l in rows))
        refs = ['yours ' + context(mine, i, r, reverse), 'game ' + context(game, i, s, reverse)]
        if reverse:
            refs.append('other input ' + context(mine, i, s, True))
        group = [hex(k) for k, u, v in marks if {r, s}.intersection(REG.findall(u + ' ' + v))]
        if op == 'lis':
            hint = 'Name the global address before the first use or loop (821CC0C0).'
        elif reverse and op == 'lwzx':
            hint = 'Trace base and index separately. Try ordering just the loop count read as in the lwzx guide.'
        elif reverse:
            hint = 'Name one input at its producer, keeping the other inline.'
        elif op in ('mr', 'fmr'):
            hint = ('Compare the shown callee signature with the call. Correct any missing or extra argument.'
                    if has_callee else 'Trace the saved argument across calls and check which values must stay live.')
        else:
            hint = 'Change the declaration order of just these temporaries, keeping their uses intact.'
        return '%s %s/%s at %s: %s' % (tag, r, s, ','.join(group[:8]), ' | '.join(refs)), hint
    moved = next((k for k, u, v in marks[1:] if a and a == v), None)
    ops = {v.partition(' ')[0] for _, u, w in marks[:6] for v in (u, w)}
    if moved is not None or ('lfs' in ops and ('lbz' in ops or 'addi' in ops)):
        tag = ('Moved instruction, yours +0x%X | game +0x%X' % (off, moved)
               if moved is not None else 'Load order at +0x%X' % off)
        for offset, _, game_op in marks[:6]:
            if game_op.startswith(('lfs ', 'lfd ')) and rows[offset//4][3:11].upper() in literal_pcs:
                return tag, 'Try the verified literal for the image load at +0x%X only.' % offset
        if 'li' in ops and any('li r5,' in u for _, u, _ in marks):
            return tag, 'For a fixed-size copy, try assignment of a struct with a byte array.'
        if a.startswith(('stw ', 'stfs ', 'stb ', 'sth ')) and b.startswith(('stw ', 'stfs ', 'stb ', 'sth ')):
            return tag, 'Check the order of the two field assignments and preserve the other stores.'
        if not any(s.startswith(('lis ', 'addi ', 'add ')) for _, u, v in marks[:2] for s in (u, v)):
            return tag, ''
        return tag, 'Name the address before its first use. Keep unrelated stores in place.'
    return '', ''


def fingerprint(rows):
    data = '\n'.join(l[13:].partition(' | ')[0].strip() for l in rows if l[13:].partition(' | ')[0].strip())
    return hashlib.sha256(data.encode()).hexdigest()[:12] if data else ''


def edit(before, after):
    if not before:
        return 'first source'
    if before.strip() == after.strip():
        return 'same source'
    # One-line comments and indentation churn hide the substantive change in a two-line summary.
    def code(src):
        return [line.strip() for line in src.splitlines()
                if line.strip() and not line.lstrip().startswith('//')]
    diff = difflib.unified_diff(code(before), code(after), n=0)
    parts = [l[:1] + l[1:].strip()[:54] for l in diff
             if l.startswith(('+', '-')) and not l.startswith(('+++', '---')) and l[1:].strip()]
    return ' '.join(parts[:2]) or 'format or comments'


def remember(seen, rows, previous, src, flags, where):
    key = fingerprint(rows)
    if not key:
        return
    count = seen.setdefault('lst', collections.Counter())
    count[key] += 1
    marks = positional(rows)
    left = ' '.join('+%X:%s/%s' % (k, u.split(' ')[0], v.split(' ')[0]) for k, u, v in marks[:2])
    entry = '%s %s %s => %s %s' % (where, flags, edit(previous, src), key, left)
    seen.setdefault('history', collections.deque(maxlen=6)).append((key, entry))


def history_note(seen, only=None):
    if not seen.get('history'):
        return ''
    lines = [entry + (' (same listing x%d)' % seen['lst'][key] if seen['lst'][key] > 1 else '')
             for key, entry in seen['history'] if only is None or key == only]
    return '\nPrevious edits, listing IDs and unresolved offsets. Avoid repeating these:\n' + '\n'.join(lines)


def compact_arm(addr, band):
    return hashlib.sha256(('muse-compact-v1:' + band + ':' + addr).encode()).digest()[0] < 128


def compact_retry(packet):
    """For the second conversation keep the actual callee and shared-call examples."""
    header, sep, rest = packet.partition('\nMatched examples:')
    examples, tail, instructions = rest.rpartition('\nName the function ')
    if not sep or not tail:
        return packet
    blocks = re.split(r'(?=\n--- src/[0-9A-F]{8}\.cpp )', examples)
    keep = ''.join(b for b in blocks if re.search(r', (direct callee|shared call)\) ---', b.split('\n', 2)[1] if '\n' in b else ''))
    return header + (sep + keep if keep else '') + tail + instructions


def experiment(addr, size, share, enabled):
    """Stable random assignment per address within a size and starting-score band."""
    band = '%d-%d' % ((size-1)//32, min(int(share*4), 3))
    if not enabled:
        return band, 'adaptive'
    coin = hashlib.sha256(('muse-seed-v1:' + band + ':' + addr).encode()).digest()[0]
    return band, 'always-seed' if coin < 128 else 'adaptive'


def image_notes(words, image):
    """Resolve D-form float loads conservatively within each straight-line block."""
    hi, notes, calls = {}, [], []
    for line in words:
        pc, raw, text = line.split(None, 2)
        w = int(raw, 16)
        op, rd, ra = w >> 26, (w >> 21) & 31, (w >> 16) & 31
        lo = (w & 0xffff) - (0x10000 if w & 0x8000 else 0)
        if op == 18 and w & 1:
            disp = (w & 0x3fffffc) - (0x4000000 if w & 0x2000000 else 0)
            calls.append('%08X' % (((0 if w & 2 else int(pc, 16)) + disp) & 0xffffffff))
        if op in (16, 18, 19):
            hi.clear()
        elif op == 15 and not ra:
            hi[rd] = lo << 16
        elif op == 14 and ra and ra in hi:
            hi[rd] = hi[ra] + lo
        elif op in (48, 50) and ra and ra in hi and image:
            va = (hi[ra] + lo) & 0xffffffff
            width = 4 if op == 48 else 8
            if va >= 0x82000000:
                image.seek(va - 0x82000000)
                raw = image.read(width)
                if len(raw) == width:
                    value = struct.unpack('>f' if width == 4 else '>d', raw)[0]
                    decoded = format(value, '.9g' if width == 4 else '.17g')
                    notes.append('%s loads %08X bits 0x%s = %s' % (pc, va, raw.hex(), decoded))
        else:
            dest, _ = regs(text[:34])
            if dest.startswith('r'):
                hi.pop(int(dest[1:]), None)
            if op in (33, 35, 37, 39, 41, 43, 45, 49, 51, 53, 55):
                hi.pop(ra, None)
    return calls, notes


_index_lock = threading.Lock()
_index = (None, ())


def closest(matched, addr):
    """The fleet replaces its matches dictionary as one unit on each checkout."""
    global _index
    with _index_lock:
        if matched is not _index[0] or len(matched) != len(_index[1]):
            _index = matched, sorted(matched)
        keys = _index[1]
    i = bisect.bisect_left(keys, addr)
    for a in sorted(keys[max(i-16, 0):i+16], key=lambda a: abs(int(a, 16) - int(addr, 16))):
        if a != addr:
            yield a


def excerpt(src, addr, anchors):
    """Keep the definition and a useful window even for long struct declarations."""
    lines = src.splitlines()
    if len(lines) <= 40:
        return src
    defs = list(re.finditer(r'\bSub_' + addr + r'\s*\([^;{}]*\)\s*(?:const\s*)?\{', src))
    start = src.count('\n', 0, defs[0].start()) if defs else next(
        (i for i, l in enumerate(lines) if re.search(r'\)\s*(?:const\s*)?\{', l)), 0)
    # Prefer a shared call over generic field offsets from unrelated accesses.
    hits = ((i, token) for i in range(start+1, len(lines)) for token in anchors if token in lines[i])
    hit = min(hits, key=lambda x: (not x[1].startswith('Sub_'), x[0]), default=(start+1, ''))[0]
    take = {0} | set(range(max(0, start-1), min(start+10, len(lines))))
    left = max(0, min(hit-10, len(lines)-27))
    take.update(range(left, min(left+27, len(lines))))
    return '\n'.join(('// ...\n' if i and i-1 not in take else '') + lines[i] for i in sorted(take))


def examples(wt, matched, addr, calls, words, image):
    """Prefer a real callee, then a nearby sibling sharing a call or opcode sequence."""
    def read(key):
        try:
            return (Path(wt) / 'src' / (key + '.cpp')).read_text(encoding='utf8', errors='replace')
        except OSError:
            return ''
    targets = list(dict.fromkeys(k for k in calls if k != addr and not 0x829FF700 <= int(k, 16) < 0x829FF840))
    anchors = ['Sub_' + k for k in targets]
    anchors += ['field_' + m.upper() for line in words for m in re.findall(r'0x([\da-f]+)\(r', line)]
    choices = {}
    for key in targets:
        if key in matched and (src := read(key)):
            choices[key] = 'direct callee', src
            break
    near = []
    ops = [int(line.split()[1], 16) >> 26 for line in words]
    windows = set(zip(ops, ops[1:], ops[2:], ops[3:]))
    for key in closest(matched, addr):
        if key in choices:
            continue
        src = read(key)
        if not src:
            continue
        shared = any('Sub_' + k in src for k in targets)
        similarity = 0
        if image and windows and int(key, 16) >= 0x82000000:
            image.seek(int(key, 16) - 0x82000000)
            buf = image.read(len(ops) * 4)
            other = [n >> 2 for n in buf[::4]]
            for j in range(0, len(buf), 4):
                if buf[j:j+4] == b'\x4e\x80\x00\x20':
                    other = other[:1+j//4]
                    break
            similarity = len(windows.intersection(zip(other, other[1:], other[2:], other[3:]))) / len(windows)
        near.append((key, src, shared, similarity))
        if len(near) >= 12:
            break
    if near:
        key, src, shared, sim = max(near, key=lambda r: (r[2], r[3]))
        if shared or sim >= .45:
            choices[key] = ('shared call' if shared else 'similar instructions'), src
    for key, src, _, _ in near:
        if len(choices) == 2:
            break
        choices.setdefault(key, ('nearby', src))
    return ''.join('\n--- src/%s.cpp (matched, %s, %s) ---\n%s\n' %
                   (a, matched[a], why, excerpt(src, a, anchors)) for a, (why, src) in choices.items())
