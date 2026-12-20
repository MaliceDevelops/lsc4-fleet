"""Conservative full-function donor retrieval for the combined beta. A proposal is never a match.

Use the retail TU8 bytes, two agreeing extent witnesses, and a single accepted source at an immutable Git
revision. Straight-line family retrieval up to 128 bytes binds observed offsets, widths, signedness,
immediates, and callees while rejecting ambiguous side effects.
"""
import csv
import hashlib
import os
import re
import struct
import subprocess
from collections import Counter, defaultdict
from functools import lru_cache
from typing import NamedTuple

from lsc4fleet.batches import tools_hold
from lsc4fleet.core import config, pinning, runner, source_rules
from lsc4fleet.matching import siblings


# Independently checked against the frozen local retail benchmark's game_sha256. Pin bytes, not a file name.
TU8_SHA256 = 'f2ec1b4b1feb561b1ea2962c77801094dc28fb70774406813ab83a4914b5e8a5'
BASE = siblings.BASE
ADDR = re.compile('[0-9A-F]{8}')
OID = re.compile('[0-9a-f]{40}')
BLR = 0x4e800020
MAX_TINY_BYTES = 128
MAX_CANDIDATES = 3
O1_FROM = 0x82A00000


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


MEM_OPS = {
    34: ('lbz', 'load', 1, False, 'unsigned char'),
    40: ('lhz', 'load', 2, False, 'unsigned short'),
    42: ('lha', 'load', 2, True, 'short'),
    32: ('lwz', 'load', 4, False, 'int'),
    48: ('lfs', 'load', 4, 'float', 'float'),
    50: ('lfd', 'load', 8, 'double', 'double'),
    38: ('stb', 'store', 1, None, 'unsigned char'),
    44: ('sth', 'store', 2, None, 'unsigned short'),
    36: ('stw', 'store', 4, None, 'int'),
    52: ('stfs', 'store', 4, 'float', 'float'),
    54: ('stfd', 'store', 8, 'double', 'double'),
}
DS_OPS = {
    (58, 0): ('ld', 'load', 8, False, 'unsigned long long'),
    (58, 2): ('lwa', 'load', 4, True, 'long long'),
    (62, 0): ('std', 'store', 8, None, 'unsigned long long'),
}
SAFE_OP31_XOS = frozenset((
    0, 8, 10, 11, 19, 24, 26, 28, 32, 40, 58, 60, 75, 104, 124, 136, 138, 200, 202,
    232, 234, 235, 266, 284, 316, 339, 412, 444, 459, 467, 476, 491, 536, 792, 824,
    922, 954, 986,
))
LITERAL_OPS = frozenset((7, 8, 10, 11, 12, 13, 20, 21, 23, 24, 25, 26, 27, 28, 29, 30, 59, 63))
INT_LIT = re.compile(r'^(?:0[xX][0-9A-Fa-f]+|[0-9]+)[uUlL]{0,2}$')
FAM_LEX = re.compile(
    source_rules.CMT.pattern
    + r'|0[xX][0-9A-Fa-f]+[uUlL]*|[0-9]+[uUlL]*|[A-Za-z_][A-Za-z_0-9]*|::|->|[^\s]',
    re.S,
)
PAD_TYPES = {'char', 'u8', 'unsigned'}
RHS_PREV = frozenset(('=', '(', ',', ':', '?', 'return', '==', '!=', '<', '>', '<=', '>='))
CONTROL_WORDS = frozenset(('if', 'else', 'for', 'while', 'switch', 'return', 'sizeof', 'do'))
BAD_CPP_TOKENS = frozenset((
    '#', '$', '\\', '"', "'", 'namespace', 'operator', 'new', 'delete', '__try', 'throw',
    'volatile', 'static', '__declspec', '__asm',
))


class FamilySig(NamedTuple):
    op_key: tuple
    roles: tuple
    has_overlap: bool


def _signed(value, bits):
    return value - (1 << bits) if value & (1 << (bits - 1)) else value


def _has_overlap(intervals):
    ordered = sorted(intervals)
    for i in range(len(ordered) - 1):
        s1, w1 = ordered[i]
        for s2, w2 in ordered[i + 1:]:
            if s2 >= s1 + w1:
                break
            if (s1, w1) != (s2, w2):
                return True
    return False


def family_shape(addr, raw):
    """Opcode-and-role signature for straight-line functions up to 128 bytes, or None."""
    if not raw or len(raw) > MAX_TINY_BYTES or len(raw) % 4 or addr % 4:
        return None
    words = [w for (w,) in struct.iter_unpack('>I', raw)]
    last = len(words) - 1
    op_key, roles, intervals = [], [], defaultdict(set)
    for i, w in enumerate(words):
        op = w >> 26
        pc = addr + 4 * i
        if w == BLR:
            if i != last:
                return None
            op_key.append(('blr',))
        elif op == 18:
            if w & 2:
                return None
            dst = siblings.destination(pc, w)
            if addr <= dst < addr + len(raw):
                return None
            if w & 1:
                op_key.append(('bl',))
                roles.append(('callee', 'bl', dst))
            else:
                if i != last:
                    return None
                op_key.append(('tail',))
                roles.append(('callee', 'tail', dst))
        elif op in MEM_OPS or (op in (58, 62) and (op, w & 3) in DS_OPS):
            info = MEM_OPS[op] if op in MEM_OPS else DS_OPS[op, w & 3]
            mnem, kind, width, signedness, _ = info
            r_d, r_a = (w >> 21) & 31, (w >> 16) & 31
            if r_a in (0, 13):
                return None
            disp = _signed(w & (0xfffc if op in (58, 62) else 0xffff), 16)
            if r_a == 1:
                op_key.append(('stack', mnem, r_d, disp))
            else:
                op_key.append(('mem', mnem, kind, width, signedness, r_d, r_a))
                roles.append(('off', r_a, disp, width, signedness, kind))
                intervals[r_a].add((disp, width))
        elif op == 14:
            r_d, r_a = (w >> 21) & 31, (w >> 16) & 31
            if r_a == 13:
                return None
            simm = _signed(w & 0xffff, 16)
            if r_a == 0:
                op_key.append(('li', r_d))
                roles.append(('imm', r_d, simm))
            elif r_a == 1:
                op_key.append(('stack_addi', r_d, simm))
            else:
                op_key.append(('addi', r_d, r_a))
                roles.append(('off', r_a, simm, 0, 'addr', 'addr'))
        elif op == 37:
            r_s, r_a = (w >> 21) & 31, (w >> 16) & 31
            disp = _signed(w & 0xffff, 16)
            if r_s != 1 or r_a != 1 or disp >= 0:
                return None
            op_key.append(('raw', w))
        elif op == 31:
            xo = (w >> 1) & 0x3ff
            if xo not in SAFE_OP31_XOS:
                return None
            if xo in (339, 467) and ((w >> 11) & 0x3ff) != 0x100:
                return None
            op_key.append(('raw', w))
        elif op in LITERAL_OPS:
            op_key.append(('raw', w))
        else:
            return None
        if i == last and op_key[-1][0] not in ('blr', 'tail'):
            return None
    if any(_has_overlap(iv) for iv in intervals.values()):
        return None
    return FamilySig(tuple(op_key), tuple(roles), False)


def bind_family(d, a, donor_sig, target_sig, starts):
    """Bind callee, offset, and immediate roles bijectively; reject ambiguous side effects."""
    if not donor_sig or not target_sig or d == a or donor_sig.op_key != target_sig.op_key:
        return None
    if len(donor_sig.roles) != len(target_sig.roles):
        return None
    callee_map, callee_inv, calls = {}, {}, []
    off_map, off_inv = {}, {}
    imm_map, imm_inv = {}, {}
    d_intervals, t_intervals = defaultdict(set), defaultdict(set)
    for dr, tr in zip(donor_sig.roles, target_sig.roles):
        if dr[0] != tr[0]:
            return None
        if dr[0] == 'callee':
            _, kd, x = dr
            _, kt, y = tr
            if kd != kt or x in (d, a) or y in (d, a):
                return None
            if callee_map.setdefault(x, y) != y or callee_inv.setdefault(y, x) != x:
                return None
            if x != y and (x not in starts or y not in starts):
                return None
            calls.append(x)
        elif dr[0] == 'off':
            _, reg_d, off_d, w_d, s_d, k_d = dr
            _, reg_t, off_t, w_t, s_t, k_t = tr
            if (reg_d, w_d, s_d, k_d) != (reg_t, w_t, s_t, k_t):
                return None
            rmap, rinv = off_map.setdefault(reg_d, {}), off_inv.setdefault(reg_d, {})
            if rmap.setdefault(off_d, off_t) != off_t or rinv.setdefault(off_t, off_d) != off_d:
                return None
            if w_d > 0:
                d_intervals[reg_d].add((off_d, w_d))
                t_intervals[reg_d].add((off_t, w_t))
        elif dr[0] == 'imm':
            _, reg_d, val_d = dr
            _, reg_t, val_t = tr
            if reg_d != reg_t:
                return None
            if imm_map.setdefault(val_d, val_t) != val_t or imm_inv.setdefault(val_t, val_d) != val_d:
                return None
    for r in d_intervals:
        if _has_overlap(d_intervals[r]) or _has_overlap(t_intervals[r]):
            return None
    flat_offs, flat_off_inv = {}, {}
    for rmap in off_map.values():
        for k, v in rmap.items():
            if flat_offs.setdefault(k, v) != v or flat_off_inv.setdefault(v, k) != k:
                return None
    return {
        'calls': tuple(calls),
        'callee_changes': {x: y for x, y in callee_map.items() if x != y},
        'offsets': flat_offs,
        'offset_changes': {x: y for x, y in flat_offs.items() if x != y},
        'imms': imm_map,
        'imm_changes': {x: y for x, y in imm_map.items() if x != y},
    }


def _parse_int(tok):
    if not INT_LIT.fullmatch(tok):
        return None
    suffix = ''
    core = tok
    while core and core[-1] in 'uUlL':
        suffix = core[-1] + suffix
        core = core[:-1]
    base = 16 if core.lower().startswith('0x') else 8 if len(core) > 1 and core.startswith('0') else 10
    try:
        return int(core, base), suffix
    except ValueError:
        return None


def _signedness_ok(t, target_sig):
    joined = ' '.join(t)
    has_extsb = any(k[0] == 'raw' and (k[1] >> 26) == 31 and ((k[1] >> 1) & 0x3ff) == 954
                    for k in target_sig.op_key)
    for r in target_sig.roles:
        if r[0] != 'off' or r[3] == 0:
            continue
        _, _, _, width, sgn, kind = r
        if kind != 'load':
            continue
        if width == 2 and sgn is True:
            if ('unsigned short' in joined or 'u16' in t) and 'short' not in [
                    x for i, x in enumerate(t) if x == 'short' and (i == 0 or t[i - 1] != 'unsigned')]:
                return False
        elif width == 2 and sgn is False:
            if any(x == 'short' and (i == 0 or t[i - 1] != 'unsigned') for i, x in enumerate(t)):
                return False
        elif width == 1 and sgn is False:
            if has_extsb and ('unsigned char' in joined or 'u8' in t):
                return False
            if not has_extsb and 'signed char' in joined:
                return False
        elif sgn == 'float' and 'float' not in t:
            return False
        elif sgn == 'double' and 'double' not in t:
            return False
    return True


def _balanced_pairs(t):
    stack, pairs = [], {}
    closing = {')': '(', ']': '[', '}': '{'}
    for i, k in enumerate(t):
        if k in ('(', '[', '{'):
            stack.append(i)
        elif k in closing:
            if not stack or t[stack[-1]] != closing[k]:
                return None
            pairs[stack.pop()] = i
    return None if stack else pairs


def _split_preamble(src, donor):
    lines = src.replace('\r\n', '\n').split('\n')
    idx, inc_common = 0, False
    while idx < len(lines) and (not lines[idx].strip() or re.match(r'[ \t]*//', lines[idx])):
        if idx == 0 and (m := re.match(r'[ \t]*//[ \t]*0x([0-9A-Fa-f]{8})\b', lines[idx])):
            if int(m[1], 16) != donor:
                return None
        idx += 1
    if idx < len(lines) and re.fullmatch(r'[ \t]*#include[ \t]+"common\.h"[ \t]*(?://.*)?', lines[idx]):
        inc_common = True
        idx += 1
    return inc_common, '\n'.join(lines[idx:])


def _fmt_offset(val):
    return ('-0x%X' % -val) if val < 0 else ('0x%X' % val if val >= 10 else str(val))


def family_rewrite(src, donor, target, donor_sig, target_sig, binding):
    """Rewrite a straight-line approved donor C++ file safely, or return None."""
    if (not src.isascii() or source_rules.banned(src) or not source_rules.includes_ok(src)
            or source_rules.spliced(src) != src or re.search(r'\b(?:u8|[LuU])?R"', src)):
        return None
    pre = _split_preamble(src, donor)
    if pre is None:
        return None
    inc_common, body = pre
    tokens = [m for m in FAM_LEX.finditer(body) if not m.group().startswith(('//', '/*'))]
    t = [m.group() for m in tokens]
    if any(k in BAD_CPP_TOKENS for k in t) or any(k.startswith('g_') for k in t):
        return None
    pairs = _balanced_pairs(t)
    name = lambda x: 'Sub_%08X' % x
    owner = name(donor)
    if pairs is None or t.count(owner) != 1:
        return None
    pos = t.index(owner)
    if t[pos + 1:pos + 2] != ['('] or (pos and t[pos - 1] in ('.', '::', '->')):
        return None
    begin = pairs[pos + 1] + 1
    if (t[begin:begin + 1] != ['{'] or pairs[begin] != len(t) - 1
            or any(i > 0 and t[i - 1] == ')' for i in range(begin) if t[i] == '{')
            or any(k in ('/', '*') and t[i + 1:i + 2] == ['*' if k == '/' else '/'] for i, k in enumerate(t))):
        return None
    # Reject extern data globals (only function prototypes may use extern before owner).
    for i, k in enumerate(t[:pos]):
        if k == 'extern' and not (t[i + 1:i + 2] == ['"'] or any(
                t[j] == '(' and t[pairs[j] + 1:pairs[j] + 2] == [';'] for j in range(i + 1, pos) if t[j] == '(')):
            return None
    if not _signedness_ok(t, target_sig):
        return None
    changes = binding['callee_changes']
    mapping = {name(x): name(y) for x, y in changes.items()}
    mapping[owner] = name(target)
    if set(v.lower() for v in mapping.values()).intersection(k.lower() for k in t):
        return None
    named = {name(x) for x in binding['calls']}
    declared, invoked = Counter(), Counter()
    for i, k in enumerate(t):
        next_is_paren = t[i + 1:i + 2] == ['(']
        if i > begin and next_is_paren and k not in CONTROL_WORDS and k not in named:
            if k == ')' and i >= 2 and t[i - 1] in ('*', 'int', 'unsigned', 'short', 'char', 'float', 'double',
                                                    'void', 'u8', 'u16', 'u32', 's16'):
                continue  # C-style type cast before parenthesized pointer expression
            if k in (')', ']') or re.fullmatch(r'[A-Za-z_]\w*', k):
                return None
        if k == owner or not TAG.fullmatch(k):
            continue
        if not next_is_paren or k not in named or (i and t[i - 1] in ('.', '::', '->', '&')):
            return None
        if i < pos and t[pairs[i + 1] + 1:pairs[i + 1] + 2] == [';']:
            declared[k] += 1
        elif i > begin:
            invoked[k] += 1
        else:
            return None
    counts = Counter(name(x) for x in binding['calls'])
    if any(declared[name(x)] != 1 or invoked[name(x)] != counts[name(x)] for x in changes):
        return None
    off_chg, imm_chg = binding['offset_changes'], binding['imm_changes']
    if off_chg.keys() & imm_chg.keys():
        return None
    unchanged_vals = ({r[2] for r in donor_sig.roles if r[0] == 'off' and r[2] not in off_chg}
                      | {r[2] for r in donor_sig.roles if r[0] == 'imm' and r[2] not in imm_chg})
    if (off_chg.keys() | imm_chg.keys()) & unchanged_vals:
        return None
    span_edits = []
    for m, k in zip(tokens, t):
        if k in mapping:
            span_edits.append((m.start(), m.end(), mapping[k]))
    if off_chg or imm_chg:
        pad_spans = []
        expr_nums = []
        # Locate single-struct-head pad[N] only when directly after '{' and 1-byte typed.
        for i in range(1, begin - 5):
            if (t[i - 1] == '{' and t[i] in PAD_TYPES and (
                    (t[i] != 'unsigned' and t[i + 2:i + 3] == ['['] and t[i + 4:i + 6] == [']', ';'])
                    or (t[i] == 'unsigned' and t[i + 1] == 'char' and t[i + 3:i + 4] == ['[']
                        and t[i + 5:i + 7] == [']', ';']))):
                n_idx = i + 4 if t[i] == 'unsigned' else i + 3
                parsed = _parse_int(t[n_idx])
                if parsed:
                    pad_spans.append((parsed[0], tokens[n_idx].start(), tokens[n_idx].end()))
        if len(pad_spans) > 1:
            return None
        i = begin + 1
        while i < len(t) - 1:
            prev = t[i - 1] if i > begin + 1 else None
            if t[i] == '-' and prev in RHS_PREV and (parsed := _parse_int(t[i + 1])):
                expr_nums.append((-parsed[0], parsed[1], tokens[i].start(), tokens[i + 1].end(), prev))
                i += 2
                continue
            if (parsed := _parse_int(t[i])) and prev != ':':
                expr_nums.append((parsed[0], parsed[1], tokens[i].start(), tokens[i].end(), prev))
            i += 1
        donor_off_counts = Counter(r[2] for r in donor_sig.roles if r[0] == 'off')
        donor_imm_counts = Counter(r[2] for r in donor_sig.roles if r[0] == 'imm')
        for d_off, t_off in off_chg.items():
            pads = [p for p in pad_spans if p[0] == d_off]
            nums = [e for e in expr_nums if e[0] == d_off]
            if pads and not nums and t_off > 0 and len(off_chg) == 1:
                span_edits.append((pads[0][1], pads[0][2], _fmt_offset(t_off)))
            elif not pads and len(nums) == donor_off_counts[d_off]:
                for _, sfx, lo, hi, _ in nums:
                    span_edits.append((lo, hi, _fmt_offset(t_off) + sfx))
            else:
                return None
        for d_imm, t_imm in imm_chg.items():
            if any(p[0] == d_imm for p in pad_spans):
                return None
            nums = [e for e in expr_nums if e[0] == d_imm]
            if not nums:
                return None
            if len(nums) != donor_imm_counts[d_imm] and not (
                    donor_imm_counts[d_imm] == 1 and all(e[4] in ('=', 'return') for e in nums)):
                return None
            for _, sfx, lo, hi, _ in nums:
                span_edits.append((lo, hi, str(t_imm) + sfx))
    span_edits.sort(key=lambda item: item[0])
    for j in range(len(span_edits) - 1):
        if span_edits[j][1] > span_edits[j + 1][0]:
            return None
    end, pieces = 0, []
    for lo, hi, rep in span_edits:
        pieces += [body[end:lo], rep]
        end = hi
    pieces.append(body[end:])
    inc = '#include "common.h"\n' if inc_common else ''
    return '// 0x%08X: family match from 0x%08X.\n%s%s' % (target, donor, inc, ''.join(pieces))


def _canonical_candidates(target, target_sig, donor, donor_src, flags, binding):
    """Grounded canonical C++ templates for proven tiny straight-line families."""
    op_key, roles = target_sig.op_key, target_sig.roles
    t_name = 'Sub_%08X' % target
    head = '// 0x%08X: family match from 0x%08X.\n' % (target, donor)
    out = []
    if op_key == (('blr',),):
        out.append((head + 'void %s() {}\n' % t_name, flags))
    elif op_key == (('li', 3), ('blr',)):
        val = roles[0][2]
        out.append((head + 'int %s() { return %d; }\n' % (t_name, val), flags))
        if val in (0, 1) and 'bool ' in donor_src:
            out.append((head + 'bool %s() { return %s; }\n' % (t_name, 'true' if val else 'false'), flags))
    elif len(op_key) == 2 and op_key[0][0] == 'mem' and op_key[0][2] == 'load' and op_key[1] == ('blr',):
        _, mnem, _, _, sgn, r_d, r_a = op_key[0]
        want_r = 1 if sgn in ('float', 'double') else 3
        if r_d == want_r and r_a == 3:
            off = _fmt_offset(roles[0][2])
            ctype = next(v[4] for v in (*MEM_OPS.values(), *DS_OPS.values()) if v[0] == mnem)
            types = ['void*', 'int', 'unsigned int'] if mnem == 'lwz' else [ctype]
            if mnem == 'lwz' and 'void*' in donor_src:
                types = ['void*', 'int', 'unsigned int']
            elif mnem == 'lwz' and 'unsigned' in donor_src:
                types = ['unsigned int', 'int', 'void*']
            elif mnem == 'lwz':
                types = ['int', 'unsigned int', 'void*']
            for tp in types:
                out.append((head + '%s %s(char* self) { return *(%s*)(self + %s); }\n' % (tp, t_name, tp, off), flags))
    elif (len(op_key) == 3 and op_key[0][:2] == ('mem', 'lbz') and op_key[0][5:] == (3, 3)
          and op_key[1] == ('raw', 0x7c630774) and op_key[2] == ('blr',)):
        off = _fmt_offset(roles[0][2])
        out.append((head + 'signed char %s(char* self) { return *(signed char*)(self + %s); }\n' % (t_name, off), flags))
    elif op_key == (('addi', 3, 3), ('blr',)):
        off = _fmt_offset(roles[0][2])
        out.append((head + 'char* %s(char* self) { return self + %s; }\n' % (t_name, off), flags))
    elif len(op_key) == 2 and op_key[0][0] == 'mem' and op_key[0][2] == 'store' and op_key[1] == ('blr',):
        _, mnem, _, _, sgn, r_s, r_a = op_key[0]
        want_r = 1 if sgn in ('float', 'double') else 4
        if r_s == want_r and r_a == 3:
            off = _fmt_offset(roles[0][2])
            ctype = next(v[4] for v in (*MEM_OPS.values(), *DS_OPS.values()) if v[0] == mnem)
            out.append((head + 'void %s(char* self, %s val) { *(%s*)(self + %s) = val; }\n'
                        % (t_name, ctype, ctype, off), flags))
    elif len(op_key) >= 3 and op_key[-1] == ('blr',) and all(
            k[0] == 'li' or (k[0] == 'mem' and k[2] == 'store' and k[6] == 3 and k[4] is None) for k in op_key[:-1]):
        consts, stmts, r_idx = {}, [], 0
        ok = True
        for k in op_key[:-1]:
            if k[0] == 'li':
                consts[k[1]] = roles[r_idx][2]
                r_idx += 1
            else:
                _, mnem, _, _, _, r_s, _ = k
                if r_s not in consts:
                    ok = False
                    break
                ctype = next(v[4] for v in (*MEM_OPS.values(), *DS_OPS.values()) if v[0] == mnem)
                stmts.append('    *(%s*)(self + %s) = %d;' % (ctype, _fmt_offset(roles[r_idx][2]), consts[r_s]))
                r_idx += 1
        if ok and stmts:
            out.append((head + 'void %s(char* self) {\n%s\n}\n' % (t_name, '\n'.join(stmts)), flags))
    elif len(op_key) == 2 and op_key[1] == ('tail',) and len(roles) == 2:
        callee = 'Sub_%08X' % roles[1][2]
        if op_key[0][:2] == ('mem', 'lwz') and op_key[0][5:] == (3, 3):
            off = _fmt_offset(roles[0][2])
            out.append((head + 'int %s(void*);\nint %s(char* self) { return %s(*(void**)(self + %s)); }\n'
                        % (callee, t_name, callee, off), flags))
        elif op_key[0] == ('addi', 3, 3):
            off = _fmt_offset(roles[0][2])
            out.append((head + 'int %s(void*);\nint %s(char* self) { return %s(self + %s); }\n'
                        % (callee, t_name, callee, off), flags))
    return out


@lru_cache(maxsize=2)
def family_index(wt, rev, pin_decoder, pin_index, image_path, stamp):
    """Index approved pinned straight-line examples <= 128 bytes by opcode and operand roles."""
    frozen = snapshot(image_path, stamp)
    if not frozen:
        return set(), {}
    image, extents = frozen
    starts, sizes = indexed(pin_index)
    published, eligible = donors(wt, rev)
    buckets = defaultdict(list)
    for d, flags in eligible.items():
        sz = sizes.get(d)
        if not sz or sz > MAX_TINY_BYTES or extents.get(d) != sz:
            continue
        if sig := family_shape(d, image[d - BASE:d - BASE + sz]):
            buckets[sig.op_key].append((d, flags, sig))
    return published, dict(buckets)


def _rank_match(d, binding, target_a, donor_flags):
    o1_penalty = 0 if (target_a >= O1_FROM) == (donor_flags == '/O1') else 1
    changes = len(binding['callee_changes']) + len(binding['offset_changes']) + len(binding['imm_changes'])
    return (o1_penalty, changes, abs(d - target_a), d)


def family_candidates(wt, addr, size, pin, limit=MAX_CANDIDATES, *, exclude=(), allow_published_target=False):
    """Up to `limit` (<= 3) tiny straight-line candidates from approved pinned family examples."""
    cap = min(limit, MAX_CANDIDATES)
    if (cap <= 0 or not ADDR.fullmatch(addr) or not isinstance(size, int) or size <= 0
            or size > MAX_TINY_BYTES or size % 4 or not pin or len(pin) != 2
            or not all(isinstance(v, str) and OID.fullmatch(v) for v in pin)):
        return []
    out, seen = [], set()
    excluded = {int(x, 16) if isinstance(x, str) else x for x in exclude}
    try:
        path = runner.image()
        st = os.stat(path)
        stamp = (st.st_dev, st.st_ino, st.st_mtime_ns, st.st_ctime_ns, st.st_size)
        frozen = snapshot(path, stamp)
        if not frozen:
            return []
        image, extents = frozen
        starts, sizes = indexed(pin[1])
        a = int(addr, 16)
        excluded.add(a)
        if size != extents.get(a) or size != sizes.get(a):
            return []
        raw_target = image[a - BASE:a - BASE + size]
        target_sig = family_shape(a, raw_target)
        if not target_sig:
            return []
        rev = git(wt, 'rev-parse', '--verify', 'refs/remotes/origin/main^{commit}').decode('ascii').strip()
        if not OID.fullmatch(rev):
            return []
        published, buckets = family_index(wt, rev, pin[0], pin[1], path, stamp)
        if not allow_published_target and addr in published:
            return []
        matches = buckets.get(target_sig.op_key, ())
        if not matches:
            return []
        ranked = []
        for d, flags, donor_sig in matches:
            if d in excluded:
                continue
            if binding := bind_family(d, a, donor_sig, target_sig, starts):
                ranked.append((_rank_match(d, binding, a, flags), d, flags, donor_sig, binding))
        if not ranked:
            return []
        if not decoded(raw_target, a):
            return []
        ranked.sort(key=lambda item: item[0])
        sym = 'Sub_' + addr
        fallback = []
        # A common getter may have thousands of donors. Each blob costs a git subprocess,
        # even when all rewrites deduplicate or only a canonical fallback is available.
        for _, d, flags, donor_sig, binding in ranked[:4 * cap]:
            if len(out) >= cap:
                break
            if not decoded(image[d - BASE:d - BASE + size], d):
                continue
            blob = git(wt, 'cat-file', 'blob', rev + ':src/%08X.cpp' % d)
            if len(blob) > 64000 or not (src := source_rules.plain(blob)):
                continue
            if rewritten := family_rewrite(src, d, a, donor_sig, target_sig, binding):
                key = (rewritten.strip(), sym, flags)
                if key not in seen and not source_rules.banned(rewritten) and source_rules.includes_ok(rewritten):
                    seen.add(key)
                    out.append((rewritten, sym, flags, '%08X' % d))
                    if a >= O1_FROM and flags == '/O2' and len(out) < cap:
                        alt_key = (rewritten.strip(), sym, '/O1')
                        if alt_key not in seen:
                            seen.add(alt_key)
                            out.append((rewritten, sym, '/O1', '%08X' % d))
            for cand_src, cand_flags in _canonical_candidates(a, target_sig, d, src, flags, binding):
                fallback.append((cand_src, cand_flags, '%08X' % d))
        for cand_src, cand_flags, donor_hex in fallback:
            if len(out) >= cap:
                break
            key = (cand_src.strip(), sym, cand_flags)
            if key not in seen and not source_rules.banned(cand_src) and source_rules.includes_ok(cand_src):
                seen.add(key)
                out.append((cand_src, sym, cand_flags, donor_hex))
    except (OSError, KeyError, ValueError, RuntimeError, csv.Error, struct.error, subprocess.SubprocessError):
        return []
    return out[:cap]


def candidates(wt, addr, size, pin, limit=MAX_CANDIDATES, *, exclude=(), allow_published_target=False):
    """Up to `limit` (<= 3) eligible candidates: exact-shape direct-call seed first, then tiny family index."""
    cap = min(limit, MAX_CANDIDATES)
    if cap <= 0:
        return []
    out, seen = [], set()
    if not exclude and not allow_published_target:
        if first := candidate(wt, addr, size, pin):
            out.append(first)
            seen.add((first[0].strip(), first[1], first[2]))
    if len(out) < cap and isinstance(size, int) and 0 < size <= MAX_TINY_BYTES:
        for item in family_candidates(wt, addr, size, pin, limit=cap, exclude=exclude,
                                      allow_published_target=allow_published_target):
            if len(out) >= cap:
                break
            key = (item[0].strip(), item[1], item[2])
            if key not in seen:
                seen.add(key)
                out.append(item)
    return out[:cap]
