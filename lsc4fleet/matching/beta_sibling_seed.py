"""Conservative full-function donor retrieval for the combined beta. A proposal is never a match.

Use the retail TU8 bytes, two agreeing extent witnesses, and a single accepted source at an immutable Git
revision. Do not use the looser prompt-sibling masks, infer types, or replace immediates/field offsets.
"""
import csv
import hashlib
import os
import re
import struct
import subprocess
from collections import Counter
from functools import lru_cache

from lsc4fleet.batches import tools_hold
from lsc4fleet.core import config, pinning, runner, source_rules
from lsc4fleet.matching import siblings


# Independently checked against the frozen local retail benchmark's game_sha256. Pin bytes, not a file name.
TU8_SHA256 = 'f2ec1b4b1feb561b1ea2962c77801094dc28fb70774406813ab83a4914b5e8a5'
BASE = siblings.BASE
ADDR = re.compile('[0-9A-F]{8}')
OID = re.compile('[0-9a-f]{40}')
BLR = 0x4e800020


def pdata(image):
    """Exact, non-overlapping .pdata extents, in a flat memory image as used by the team's verifier."""
    if image[:2] != b'MZ':
        return {}
    pe, = struct.unpack_from('<I', image, 0x3c)
    if image[pe:pe+4] != b'PE\0\0':
        return {}
    count, opt = struct.unpack_from('<H12xH', image, pe+6)
    sections = [pe + 24 + opt + 40*i for i in range(count)]
    tables = [s for s in sections if image[s:s+8] == b'.pdata\0\0']
    if len(tables) != 1:
        return {}
    size, start = struct.unpack_from('<II', image, tables[0]+8)
    if not size or size % 8 or start + size > len(image):
        return {}
    extents = {}
    for a, bits in struct.iter_unpack('>II', image[start:start+size]):
        n = ((bits >> 8) & 0x3fffff) * 4
        if not n or a % 4 or a < BASE or a + n > BASE + len(image) or a in extents:
            return {}
        extents[a] = n
    end = 0
    for a in sorted(extents):
        if a < end:
            return {}
        end = a + extents[a]
    return extents


@lru_cache(maxsize=1)
def snapshot(path, stamp):
    # The cache holds the exact bytes that passed SHA-256. A file identity/size/time change forces a new read.
    with open(path, 'rb') as f:
        image = f.read(config.IMAGE_SIZE + 1)
    if len(image) != config.IMAGE_SIZE or hashlib.sha256(image).hexdigest() != TU8_SHA256:
        return None
    return image, pdata(image)


@lru_cache(maxsize=2)
def indexed(oid):
    """Hash-checked batch index: known external entries and independently corroborated non-leaf sizes."""
    starts, sizes, used = set(), {}, set()
    with tools_hold.batch_index((None, oid)) as f:
        for row in csv.DictReader(f):
            addr = (row['address'] or '').upper()
            if not ADDR.fullmatch(addr) or None in row.values() or None in row:
                return set(), {}
            a = int(addr, 16)
            if a in used:  # no ambiguous address->row binding
                return set(), {}
            used.add(a)
            if a % 4 or row['status'].startswith(('not code', 'part of')):
                continue
            if row['found_by'] in ('pdata', 'call', 'vtable', 'pointer'):
                starts.add(a)
            if row['found_by'] == 'pdata':
                sizes[a] = int(row['size'])
    return starts, sizes


def git(wt, *args):
    """Local objects only; a missing blob in a partial clone is not a reason to fetch during a row."""
    env = dict(os.environ, GIT_NO_LAZY_FETCH='1', GIT_ALLOW_PROTOCOL='', GIT_NO_REPLACE_OBJECTS='1')
    return subprocess.run([pinning.exe('git'), '-C', wt, *args], capture_output=True, timeout=30, env=env,
                          creationflags=config.NOWIN, check=True).stdout


@lru_cache(maxsize=2)
def donors(wt, rev):
    rows = tools_hold.csv_rows(git(wt, 'cat-file', 'blob', rev + ':matches.csv'))
    addresses, eligible = set(), {}
    for r in rows:
        addr = (r['address'] or '').upper()
        if not ADDR.fullmatch(addr) or addr in addresses or None in r.values() or None in r:
            return set(), {}
        addresses.add(addr)
        # Decorated names, member functions, flags outside the normal set, and multi-body aliases aren't donors.
        if r['symbol'] == 'Sub_' + addr and tools_hold.FLAGS.fullmatch(r['flags']):
            eligible[int(addr, 16)] = r['flags']
    return addresses, eligible


def shape(addr, raw):
    """Keep every non-control word and local edge literally. Return (shape, ordered direct external BL targets).

    The only omitted operand is the displacement of a PC-relative external BL. A non-linking external tail
    must land on the *same absolute address*, even if its instruction words happen to be identical.
    """
    if not raw or len(raw) % 4:
        return None
    key, calls = [], []
    for i, (w,) in enumerate(struct.iter_unpack('>I', raw)):
        op = w >> 26
        pc = addr + 4*i
        if op == 18:
            if w & 2:  # no absolute branch forms in this pilot
                return None
            dst = siblings.destination(pc, w)
            if addr <= dst < addr+len(raw):
                if w & 1:  # PC capture, local link or recursion
                    return None
                key.append(w)
            elif w & 1:
                calls.append(dst)
                key.append('bl')
            else:
                key.append(('tail', dst))
        elif op == 16:
            dst = pc + (w & 0xfffc) - (0x10000 if w & 0x8000 else 0)
            if w & 3 or not addr <= dst < addr+len(raw):
                return None
            key.append(w)
        elif w == BLR or op in PLAIN_OPS:
            key.append(w)
        else:
            return None  # indirect control, unsupported opcodes, inline data, etc.
    return (tuple(key), tuple(calls)) if calls else None


# Ordinary PPC arithmetic/logical/load/store majors. No normalization of registers, literals or stack slots.
PLAIN_OPS = frozenset((7, 8, 10, 11, 12, 13, 14, 15, 20, 21, 23, 30, 31, 58, 59, 62, 63, *range(24, 30),
                       *range(32, 56)))


def decoded(raw, a):
    """Final check only for the one shortlisted pair: a reserved XO in an ordinary major is not a known instruction."""
    try:
        import capstone
    except (ImportError, OSError):
        return False
    try:
        cs = capstone.Cs(capstone.CS_ARCH_PPC, capstone.CS_MODE_BIG_ENDIAN | capstone.CS_MODE_64)
        return len(raw) == 4 * sum(1 for _ in cs.disasm_lite(raw, a))
    except (capstone.CsError, OSError):
        return False


def substitutions(a, b, left, right, starts):
    """Bijection across *all* aligned call sites, including identities. Only change known entries."""
    if not left or not right or left[0] != right[0] or len(left[1]) != len(right[1]) or a == b:
        return None
    mapping, inverse = {}, {}
    for x, y in zip(left[1], right[1], strict=True):
        if (x in (a, b) or y in (a, b) or mapping.setdefault(x, y) != y or inverse.setdefault(y, x) != x
                or (x != y and (x not in starts or y not in starts))):
            return None
    return {x: y for x, y in mapping.items() if x != y} or None


LEX = re.compile(source_rules.CMT.pattern + r'|[A-Za-z_][A-Za-z_0-9]*|::|->|[^\s]', re.S)
TAG = re.compile(r'Sub_([0-9A-F]{8})')


def rewrite(src, donor, target, calls, changes):
    """Rename unqualified function identifier tokens, never text in strings/comments or a data/type/member name.

    Pilot subset: one plain standalone free-function definition, leading external prototypes, no preprocessor
    or local helper bodies. Each changed callee must have one declaration and as many source calls as retail
    direct call sites. Unusual C++ goes to the normal matcher instead of guessing what a token denotes.
    """
    src = src.replace('\r\n', '\n')
    header, nl, body = src.partition('\n')
    if (not nl or not re.fullmatch(r'[ \t]*//[ \t]*0x%08X:.*' % donor, header)
            or not src.isascii() or source_rules.banned(src) or not source_rules.includes_ok(src)
            or source_rules.spliced(src) != src or re.search(r'\b(?:u8|[LuU])?R"', body)):
        return None
    tokens = [m for m in LEX.finditer(body) if not m.group().startswith(('//', '/*'))]
    t = [m.group() for m in tokens]
    if any(k in t for k in ('#', '$', '\\', '"', "'", 'namespace', 'operator', 'new', 'delete', '__try', 'throw')):
        return None
    name = lambda a: 'Sub_%08X' % a
    owner = name(donor)
    if t.count(owner) != 1:
        return None
    pos = t.index(owner)
    # Find balanced delimiters, rejecting incomplete syntax and another body before/after the owner's.
    stack, pairs = [], {}
    closing = {')': '(', ']': '[', '}': '{'}
    for i, k in enumerate(t):
        if k in ('(', '[', '{'):
            stack.append(i)
        elif k in closing:
            if not stack or t[stack[-1]] != closing[k]:
                return None
            pairs[stack.pop()] = i
    if stack or t[pos+1:pos+2] != ['('] or (pos and t[pos-1] in ('.', '::', '->')):
        return None
    begin = pairs[pos+1] + 1
    if (t[begin:begin+1] != ['{'] or '{' in t[:begin] or pairs[begin] != len(t)-1
            or any(k in ('/', '*') and t[i+1:i+2] == ['*' if k == '/' else '/'] for i, k in enumerate(t))):
        return None
    mapping = {name(x): name(y) for x, y in changes.items()}
    mapping[owner] = name(target)
    if set(v.lower() for v in mapping.values()).intersection(k.lower() for k in t):
        return None  # includes swaps, source aliases, or an existing target declaration
    named = {name(a) for a in calls}
    declared, invoked = Counter(), Counter()
    control = {'if', 'else', 'for', 'while', 'switch', 'return', 'sizeof', 'do'}
    for i, k in enumerate(t):
        next_is_paren = t[i+1:i+2] == ['(']
        if i > begin and next_is_paren and (k in (')', ']') or re.fullmatch(r'[A-Za-z_]\w*', k)
                                             and k not in control and k not in named):
            return None  # no other explicit call, function pointer, or function-like macro
        if k == owner or not TAG.fullmatch(k):
            continue
        if not next_is_paren or k not in named or (i and t[i-1] in ('.', '::', '->', '&')):
            return None
        if i < pos and t[pairs[i+1]+1:pairs[i+1]+2] == [';']:
            declared[k] += 1
        elif i > begin:
            invoked[k] += 1
        else:
            return None
    counts = Counter(name(a) for a in calls)
    if any(declared[name(a)] != 1 or invoked[name(a)] != counts[name(a)] for a in changes):
        return None
    end, pieces = 0, []
    for m in tokens:
        if m.group() in mapping:
            pieces += [body[end:m.start()], mapping[m.group()]]
            end = m.end()
    pieces.append(body[end:])
    called = ', '.join(name(a) for a in sorted(set(changes.values()))[:3])
    return '// 0x%08X: calls %s.\n%s' % (target, called, ''.join(pieces))


def candidate(wt, addr, size, pin):
    """At most one eligible source (src, symbol, flags, donor address), or None. Optional evidence fails closed."""
    if (not ADDR.fullmatch(addr) or not isinstance(size, int) or size <= 0 or size % 4 or not pin
            or len(pin) != 2 or not all(isinstance(v, str) and OID.fullmatch(v) for v in pin)):
        return None
    try:
        path = runner.image()
        st = os.stat(path)
        frozen = snapshot(path, (st.st_dev, st.st_ino, st.st_mtime_ns, st.st_ctime_ns, st.st_size))
        if not frozen:
            return None
        image, extents = frozen
        starts, sizes = indexed(pin[1])
        a = int(addr, 16)
        if size != extents.get(a) or size != sizes.get(a):
            return None
        def at(p):
            return shape(p, image[p-BASE:p-BASE+size])
        target = at(a)
        if not target:
            return None
        rev = git(wt, 'rev-parse', '--verify', 'refs/remotes/origin/main^{commit}').decode('ascii').strip()
        if not OID.fullmatch(rev):
            return None
        published, eligible = donors(wt, rev)
        if addr in published:
            return None
        winner = None
        for d, flags in eligible.items():
            if sizes.get(d) != size or extents.get(d) != size:
                continue
            donor = at(d)
            changes = substitutions(d, a, donor, target, starts)
            if changes:
                if winner:
                    return None  # not an unambiguous donor; do not pick by address or CSV order
                winner = d, donor[1], changes, flags
        if winner:
            d, calls, changes, flags = winner
            if not all(decoded(image[p-BASE:p-BASE+size], p) for p in (d, a)):
                return None
            blob = git(wt, 'cat-file', 'blob', rev + ':src/%08X.cpp' % d)
            if len(blob) <= 64000 and (src := source_rules.plain(blob)):
                if result := rewrite(src, d, a, calls, changes):
                    return result, 'Sub_' + addr, flags, '%08X' % d
    except (OSError, KeyError, ValueError, RuntimeError, csv.Error, struct.error, subprocess.SubprocessError):
        pass
    return None
