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


NOTE = '   <- '   # after a row's game word: why match.py marked the pair (a call's target, a loaded value), not an operand
VALUE = re.compile(r'loads (.{1,200}) where the original loads (.{1,200}?)(?: \(known: #\d{1,6}\))?')
NUMBER = re.compile(r'-?\d+(?:\.\d*)?(?:e[-+]?\d+)?')


def split_row(line):
    """(yours, the game's, match.py's reason or '') of one listing row. The reason is never part of the game's word."""
    a, _, b = line[13:].partition(' | ')
    b, _, why = b.partition(NOTE)
    return a.strip(), b.strip(), why.strip()


def loaded(why):
    """(yours, the game's) when match.py marked a load for the value it reads (#1629: a float or double constant, a string,
    data the file defines), else None. match.py says "loads <yours> where the original loads <the game's>"."""
    m = VALUE.fullmatch(why or '')
    return (m[1], m[2]) if m else None


def _single(v):
    """The shortest text a float reads back from when v is exactly one, else None."""
    try:
        if struct.unpack('>f', struct.pack('>f', v))[0] != v:
            return None
    except (OverflowError, struct.error):
        return None
    return next((t for t in ('%.*g' % (n, v) for n in range(1, 10)) if struct.unpack('>f', struct.pack('>f', float(t)))[0] == v),
                None)


def _value(off, op, ours, game):
    """One loaded value, and how to write the game's when it is a constant."""
    clip = lambda t: t if len(t) <= 48 else t[:45] + '...'
    if game[:1] in '\'"':   # match.py reads only as many of the game's bytes as yours has
        return "+0x%X yours %s, the game's starts %s" % (off, clip(ours), clip(game))
    text = "+0x%X yours %s, the game's %s" % (off, clip(ours), clip(game))
    if not NUMBER.fullmatch(game) or op not in ('lfs', 'lfsu', 'lfd', 'lfdu'):
        return text
    literal = lambda t: t + '.0' if re.fullmatch(r'-?\d+', t) else t
    if op.startswith('lfd'):
        single = _single(float(game))
        if single is not None and float(single) != float(game):   # 0.4000000059604645 is 0.4f, widened
            return text + ': a float widened, (double)%sf' % literal(single)
        return text + ': write %s' % literal(game)
    return text + ': write %sf' % literal(game)


def loaded_values(rows, most=4):
    """One line for the loads match.py marked for the value they read (#1629). Their instruction is the game's, so the
    constant, string or table is what to change. Of the C++ repo's near misses on 12-18, most such loads were a float one
    step off (0.01f where the game has 0.010000001f), a double that is a float widened, or a placeholder string."""
    found = []
    for i, line in enumerate(rows):
        a, b, why = split_row(line)
        if line.startswith('**') and (v := loaded(why)):
            found.append(_value(4*i, b.partition(' ')[0], *v))
    if not found:
        return ''
    more = ' (and %d more)' % (len(found) - most) if len(found) > most else ''
    return ("Loaded values (match.py reads what these loads get; the instructions are the game's): %s%s. Give each load the "
            "game's value and change nothing else." % ('; '.join(found[:most]), more))


def marked_targets(rows, most=4):
    """One line for the other pairs match.py marked with a reason: a call, branch or jump-table entry that goes elsewhere
    than the original's (#1709 added jump tables). aligned() says a reason only on a pair at the same place in both
    listings, so after one extra or missing instruction these went unsaid: on 12-19, 218 of the 287 jump-table reasons
    in the C++ repo's near misses."""
    found = ['+0x%X %s' % (4*i, why) for i, line in enumerate(rows)
             for _, _, why in [split_row(line)] if line.startswith('**') and why and not loaded(why)]
    if not found:
        return ''
    more = ' (and %d more)' % (len(found) - most) if len(found) > most else ''
    return ("Targets (match.py checks where each call, branch and jump-table entry goes; the instructions are the "
            "game's): %s%s." % (' | '.join(found[:most]), more))


def positional(rows):
    return [(4*i, *split_row(line)[:2]) for i, line in enumerate(rows) if line.startswith('**')]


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
    if i < len(rows) and loaded(split_row(rows[i])[2]):
        return '', ''   # the same load with another value: loaded_values() says which; a load-order guess would mislead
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
        mine, game = zip(*(split_row(l)[:2] for l in rows))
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


WORD = re.compile(r'^([0-9A-F]{8})  ([0-9a-f]{8})  (\S[^\n]*?)(?:  +|$)', re.M)   # gx.py's lines: address, word, instruction, note
GPR = re.compile(r'\br(\d+)\b')


def cannot_match(listing):
    """Why no compile can match the game's code at a row, or '': gx.py's lines (a packet holds them). Such a row is released
    without a model call."""
    listing = listing.split('\nMatched examples:')[0]   # (a packet: only the row's own words)
    return odd_word(listing) or inside(listing)


def odd_word(listing):
    """A word before the code's end that is no instruction at all (primary opcode 0, not zero), or ''. The 4-word vcall thunks
    at 0x82A74xxx-0x82A75xxx start so in the image (01010088 02010088 mtctr bctr): cl's thunk (lwz r12,0(r3); lwz r11,0x88(r12))
    can match 2 of 4 at best. 77 rows of batches 1-38 had such a word, none matched, they took 5,998 compiles; no team match has one."""
    for m in WORD.finditer(listing):
        w = int(m.group(2), 16)
        if w and not w >> 26:
            return 'the game image holds %08x at %s, which is no PowerPC instruction' % (w, m.group(1))
        if m.group(3).partition(' ')[0] in ('blr', 'bctr', 'b'):
            break
    return ''


def inside(listing):
    """Why the game's code at this row is the inside of another function, or '': gx.py's lines (a packet holds them). Such a
    row is a tail or a block that the function around it jumps to (a __finally's exit, a funclet, a switch case body): its
    first words read a register only that function sets (r14-r31, or r11 / r12 that only the parent threads through to the
    inside piece) or pop a stack frame they never pushed. A whole function only saves those. No compile of one function can
    match it: match.py compares the function it finds, from its first word. A row the function index has no size for gets
    64 bytes of words, and 70 of the 99 such rows of batches 1-38 were these: none matched. Their team matches name the
    containing function: Sub_8295C228+0x74. SEH funclets cl places after the function get its frame pointer in r12 and
    rebuild r31 from it (`addi r31, r12, -FRAME`); switch case bodies cl places after the jump table get the parent's `this`
    threaded through r11 (parent's first instruction `mr r11, r3`, case body's first instruction `mr r3, r11`). Starting
    without r11 and r12 set catches both: across the image's 38,731 rows only 34 read r11 or r12 before writing it, of
    which 15 are already matched as Sub_<parent>+0xOFF, 16 are in sdk_supplied.csv, and 3 are unmatched (the funclet
    82A0AD54 and the two case bodies 8260CF24/8260CF34 that this flag would route). No team match in batches 1-38 reads
    r11 or r12 first, so every hit is a funclet, a case body, or an SDK copy. r0 must stay in the initial set: as a base
    operand in forms like `lwz rX, offs(r0)` it is the literal 0, and dropping it would flag ~3,400 rows wrongly."""
    written, framed = set(range(14)) - {11, 12}, False
    for m in WORD.finditer(listing):
        op, _, rest = m.group(3).partition(' ')
        parts = [x.strip() for x in rest.split(',')] if rest.strip() else []
        regs = lambda ps: [int(r) for p in ps for r in GPR.findall(p)]
        if op.startswith('st'):
            base = re.search(r'\((r\d+)\)', rest)
            save = base and base.group(1) == 'r1' and op[:3] in ('stw', 'std')   # a register saved in the frame
            reads, writes = regs(parts[1:]) + ([] if save else regs(parts[:1])), []
            framed |= bool(base and base.group(1) == 'r1' and op in ('stwu', 'stdu', 'stwux', 'stdux'))
        elif op.startswith(('cmp', 'tw', 'td', 'mt', 'b', 'dcb', 'icb', '.long')) or op in ('sync', 'isync', 'eieio', 'lwsync', 'nop'):
            reads, writes = regs(parts), []
        else:
            reads, writes = regs(parts[1:]), regs(parts[:1])
        first = next((r for r in reads if r not in written), None)
        if first is not None:
            return 'its code at %s reads r%d, which only the function around it sets' % (m.group(1), first)
        if 1 in writes and not framed:
            return 'its code at %s (%s) pops a stack frame it never pushed' % (m.group(1), m.group(3).strip())
        written.update(writes)
        if op in ('blr', 'bctr', 'b'):
            break
    return ''


MOVE = re.compile(r"\+0x([0-9A-F]+): (extra in yours|missing from yours \(the game has\)): `(.*)`$")


def moved(diff, told='', most=4):
    """Lines for instructions that are in both listings but in another place (told: symptom()'s tag, which may name one):
    aligned() reports each as one extra and one missing word, far apart. In batches 15-38, 37 of the 132 misses at 80% or
    more differed only by such extra and missing words."""
    extra, missing = {}, {}
    for l in diff:
        if m := MOVE.match(l):
            (extra if m[2].startswith('extra') else missing).setdefault(m[3], m[1])
    return ['Moved: `%s` is at +0x%s in yours and +0x%s in the game\'s. Move the statement it comes from, or what it waits for.'
            % (t, extra[t], missing[t]) for t in extra if t in missing and 'yours +0x%s |' % extra[t] not in told][:most]


def in_place(diff):
    """diff without the extra and missing lines of one instruction at the same offset in both: aligned() lined up its
    neighbours another way, but the word itself is where the game has it, and the model can't act on the pair (Muse was
    told `missing addi r11, r11, 0x30` and `extra addi r11, r11, 0x30`, both at +0x50, beside the lis that really was
    missing)."""
    seen = {'extra': set(), 'missing': set()}
    for l in diff:
        if m := MOVE.match(l):
            seen[m[2].split()[0]].add((m[1], m[3]))
    both = seen['extra'] & seen['missing']
    return [l for l in diff if not ((m := MOVE.match(l)) and (m[1], m[3]) in both)]


REG = re.compile(r'\b(?:cr|r|f|v)\d+\b')
PAIR = re.compile(r"\+0x([0-9A-F]+): yours `(.*)` \| the game's `(.*)`$")


def renamed(diff, least=3, most=6):
    """(one line per register yours has where the game's has another, on least or more lines that differ in nothing
    else; diff without those lines). One allocation choice shows at every use: in a 218-instruction miss of Muse's,
    `your r28 | the game's r26` took 9 of the 40 lines shown, and 55 differences were cut off (alliebyte's #28)."""
    by = {}
    for k, l in enumerate(diff):
        m = PAIR.match(l)
        if m and REG.sub('#', m[2]) == REG.sub('#', m[3]):
            pairs = {(x, y) for x, y in zip(REG.findall(m[2]), REG.findall(m[3])) if x != y}
            if len(pairs) == 1:
                by.setdefault(pairs.pop(), []).append(k)
    drop, lines = set(), []
    for (x, y), ks in sorted(by.items(), key=lambda p: (-len(p[1]), p[1][0])):
        if len(ks) < least:
            continue
        drop.update(ks)
        at = ', '.join('+0x' + PAIR.match(diff[k])[1] for k in ks[:most]) + (', ...' if len(ks) > most else '')
        lines.append("Register: your %s is the game's %s on %d lines that differ in nothing else (%s). "
                     "Change what decides which value gets which register (declaration order, how long a value lives, "
                     "its type), not each use." % (x, y, len(ks), at))
    return lines, [l for k, l in enumerate(diff) if k not in drop]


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


def examples(wt, matched, addr, calls, words, image, frontier=False, sibling=None):
    """Reserve one example for a long shared sequence, then show callees and nearby matches."""
    def read(key):
        try:
            return (Path(wt) / 'src' / (key + '.cpp')).read_text(encoding='utf8', errors='replace')
        except OSError:
            return ''
    targets = list(dict.fromkeys(k for k in calls if k != addr and not 0x829FF700 <= int(k, 16) < 0x829FF840))
    anchors = ['Sub_' + k for k in targets]
    anchors += ['field_' + m.upper() for line in words for m in re.findall(r'0x([\da-f]+)\(r', line)]
    choices = {}
    if sibling:
        key, reason = sibling
        if key != addr and key in matched and (src := read(key)):
            choices[key] = reason, src
    callee_limit = len(choices) + (4 if frontier else 1)
    for key in targets:
        if key not in choices and key in matched and (src := read(key)):
            choices[key] = 'direct callee', src
            if len(choices) >= callee_limit:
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
    limit = 6 if frontier else 2
    for key, src, shared, sim in sorted(near, key=lambda r: (r[2], r[3]), reverse=True):
        if len(choices) >= limit:
            break
        if shared or sim >= .45:
            choices[key] = ('shared call' if shared else 'similar instructions'), src
        if not frontier or len(choices) >= limit:
            break
    for key, src, _, _ in near:
        if len(choices) >= 2:
            break
        choices.setdefault(key, ('nearby', src))
    parts, left = [], 20000
    for a, (why, src) in choices.items():
        body = src if frontier and len(src) <= 3600 else excerpt(src, a, anchors)
        block = '\n--- src/%s.cpp (matched, %s, %s) ---\n%s\n' % (a, matched[a], why, body)
        if frontier and len(block) > min(4800, left):
            if left < 300:
                break
            block = block[:min(4800, left)-10] + '\n// ...\n'
        parts.append(block)
        left -= len(block)
    return ''.join(parts)


def neighborhoods(rows, marks):
    """Keep positional context around separate mismatches, including unchanged instructions."""
    centers = []
    for off, _, _ in marks:
        i = off // 4
        if not centers or i - centers[-1] > 4:
            centers.append(i)
    if not centers:
        return ''
    selected = centers[:4] + (centers[-2:] if len(centers) > 6 else centers[4:])
    lines = ['By position, ** marks a mismatch (offset, yours | game):']
    for i in selected:
        for j in range(max(0, i-2), min(len(rows), i+3)):
            line = rows[j]
            lines.append('%s +0x%X %s' % (line[:2], 4*j, line[13:].rstrip()))
    return '\n'.join(lines)[:3600]
