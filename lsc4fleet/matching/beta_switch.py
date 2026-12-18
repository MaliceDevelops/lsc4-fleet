"""Optional, path-local PPC observations from the row's own words. Nothing here verifies a match."""
import re
from collections import defaultdict
from dataclasses import dataclass


IMAGE_BASE = 0x82000000
HEADER = re.compile(
    r'Function 0x([0-9A-F]{8}), ([1-9][0-9]{0,6}) bytes \(([1-9][0-9]{0,5}) instructions\)'
    r'(?:; issue name: [^\r\n]*)?\.'
)
TITLE = "The game's words (address, word, instruction, note):"
WORD = re.compile(r'([0-9A-F]{8})  ([0-9a-f]{8})  \S')
BCTR = 0x4e800420
MAX_WORDS = 65536
MAX_SLOTS = 512
SHOW_SLOTS = 6


def packet_words(packet):
    """Read only the checked row; never parse examples, gx annotations, or a second listing as evidence."""
    if not isinstance(packet, str):
        return None
    head = packet.split('\n', 2)
    if len(head) != 3 or head[1].rstrip('\r') != TITLE:
        return None
    match = HEADER.fullmatch(head[0].rstrip('\r'))
    if not match:
        return None
    start, size, count = int(match[1], 16), int(match[2]), int(match[3])
    if (start < IMAGE_BASE or start % 4 or size != 4 * count or count > MAX_WORDS
            or start + size > 1 << 32):
        return None
    lines = head[2].split('\n', count)
    if len(lines) < count or (len(lines) > count and lines[-1] and not lines[-1].startswith(('\n', '\r\n'))):
        return None
    words = []
    for i, line in enumerate(lines[:count]):
        found = WORD.match(line)
        if not found or int(found[1], 16) != start + 4 * i:
            return None
        words.append(int(found[2], 16))
    return start, tuple(words)


def _signed(value, bits):
    return value - (1 << bits) if value & (1 << (bits - 1)) else value


def _local_edges(start, words):
    """Direct relative and absolute b/bc edges, including link forms that could enter mid-sequence."""
    edges = defaultdict(set)
    for i, w in enumerate(words):
        op = w >> 26
        if op not in (16, 18):
            continue
        bits = 16 if op == 16 else 26
        disp = _signed(w & ((1 << bits) - 4), bits)
        target = ((0 if w & 2 else start + 4 * i) + disp) & 0xffffffff
        if start <= target < start + 4 * len(words):
            edges[(target - start) // 4].add(i)
    return edges


@dataclass(frozen=True)
class _Dispatch:
    cmp: int
    end: int
    index: int
    count: int
    table: int
    above: int | None


def _guard(words, setup):
    """Only a matching unsigned-word compare and GT escape (or LE over one unconditional escape)."""
    for length in (2, 3):
        i = setup - length
        if i < 0 or words[i] & 0xfc600000 != 10 << 26:  # cmplwi, not cmpldi, cmpwi or reserved encodings
            continue
        cmp, bc = words[i:i+2]
        bi = 4 * ((cmp >> 23) & 7) + 1                   # GT in exactly the CR field written
        if length == 2 and bc == (19 << 26 | 12 << 21 | bi << 16 | 16 << 1):
            return i, None, False                         # bgtlr; do not invent where LR points
        if length == 2 and bc & 0xffff0003 == (16 << 26 | 12 << 21 | bi << 16):
            return i, i + 1 + _signed(bc & 0xfffc, 16) // 4, False
        if length == 3 and bc == (16 << 26 | 4 << 21 | bi << 16 | 8):  # ble over b
            b = words[i+2]
            if b & 0xfc000003 == 18 << 26:
                return i, i + 2 + _signed(b & 0x3fffffc, 26) // 4, True
    return None


def _dispatch(words, end, edges):
    setup = end - 5
    guard = _guard(words, setup)
    if guard is None:
        return None
    cmp, above, split = guard
    if above is not None and (not 0 <= above < len(words) or cmp <= above <= end):
        return None
    if any(k in edges and not (split and k == setup and edges[k] == {cmp + 1}) for k in range(cmp + 1, end + 1)):
        return None
    idx = (words[cmp] >> 16) & 31
    count = (words[cmp] & 0xffff) + 1
    lis, addi, slwi, lwzx, mtctr = words[setup:end]
    base = (lis >> 21) & 31
    if not base or base == idx or lis & 0xfc1f0000 != 15 << 26 or count < 2:
        return None
    if addi >> 16 != (14 << 10 | base << 5 | base):
        return None
    scaled = (slwi >> 16) & 31
    if scaled == base or slwi != (21 << 26 | idx << 21 | scaled << 16 | 2 << 11 | 29 << 1):
        return None
    dest = (lwzx >> 21) & 31
    if lwzx != (31 << 26 | dest << 21 | base << 16 | scaled << 11 | 23 << 1):
        return None
    if mtctr != (0x7c0903a6 | dest << 21):
        return None
    address = (((lis & 0xffff) << 16) + _signed(addi & 0xffff, 16)) & 0xffffffff
    return _Dispatch(cmp, end, idx, count, address, above)


def _off(index):
    return f'+0x{4 * index:X}'


def _dispatch_notes(start, words, edges):
    found = [d for i, w in enumerate(words) if w == BCTR and i >= 7 and (d := _dispatch(words, i, edges))]
    data = bytearray(len(words))
    maps = {}
    for d in found:
        first = d.end + 1
        if d.table != start + 4 * first:                   # never follow an operand out of this packet
            continue
        stop = min(first + d.count, len(words))
        data[first:stop] = b'\x01' * (stop - first)
        if d.count > MAX_SLOTS or stop != first + d.count:
            continue
        offsets = [w - start for w in words[first:stop]]
        if all(off % 4 == 0 and 0 <= off < 4 * len(words) for off in offsets):
            maps[d] = [off // 4 for off in offsets]
    # Even a visible prefix of an incomplete table can disqualify a high-half inference at a known join.
    indirect = {(w - start) // 4 for i, w in enumerate(words)
                if data[i] and w % 4 == 0 and start <= w < start + 4 * len(words)}
    notes = []
    for d in found:
        if (any(data[d.cmp:d.end+1]) or (d.above is not None and data[d.above])
                or any(k in indirect for k in range(d.cmp + 1, d.end + 1))):
            continue
        above = 'LR (destination unknown)' if d.above is None else _off(d.above)
        note = (f'Bounded dispatch {_off(d.cmp)}..{_off(d.end)}: u32 r{d.index} index 0..{d.count - 1}; '
                f'upper-bound exit -> {above}; lwzx(base 0x{d.table:08X}, index * 4), mtctr, bctr.')
        slots = maps.get(d)
        enters_table = slots and any(k in edges for k in range(d.end + 1, d.end + 1 + len(slots)))
        if slots and not enters_table and all(not data[k] and not d.cmp <= k <= d.end for k in slots):
            shown = ', '.join(f'{i}->{_off(k)}' for i, k in enumerate(slots[:SHOW_SLOTS]))
            limit = f', first {SHOW_SLOTS} shown' if len(slots) > SHOW_SLOTS else ''
            note += (f' Inline table {_off(d.end + 1)} ({d.count} big-endian words checked{limit}); '
                     f'index->row destination: {shown}. Indices are not source case labels.')
        else:
            note += ' No validated inline ordinal map.'
        notes.append(note)
        if len(notes) == 2:
            break
    return notes, data, indirect


# Single non-update D-form accesses. Indexed, update, multi-register and vector forms have different semantics.
_ACCESS = {
    32: ('lwz', 4), 34: ('lbz', 1), 36: ('stw', 4), 38: ('stb', 1), 40: ('lhz', 2), 42: ('lha', 2),
    44: ('sth', 2), 48: ('lfs', 4), 50: ('lfd', 8), 52: ('stfs', 4), 54: ('stfd', 8),
}


def _operand_notes(words, edges, data, indirect):
    notes, seen = [], set()
    for i, w in enumerate(words[:-1]):
        if data[i] or w & 0xfc1f0000 != 15 << 26:
            continue
        reg = (w >> 21) & 31
        address = (w & 0xffff) << 16
        j = i + 1
        if reg and words[j] >> 26 == 14 and (words[j] >> 16) & 31 == reg:
            address += _signed(words[j] & 0xffff, 16)
            reg = (words[j] >> 21) & 31
            j += 1
        if (not reg or j >= len(words) or (words[j] >> 16) & 31 != reg
                or any(data[k] or k in edges or k in indirect for k in range(i + 1, j + 1))):
            continue
        access = words[j]
        op = access >> 26
        kind = _ACCESS.get(op)
        if op in (58, 62) and access & 3 == 0:              # ld/std, not their update forms
            kind = ('ld' if op == 58 else 'std', 8)
        if not kind:
            continue
        ea = (address + _signed(access & 0xffff, 16)) & 0xffffffff
        if ea < IMAGE_BASE or (kind, ea) in seen:
            continue
        seen.add((kind, ea))
        name, width = kind
        notes.append(f'Operand {_off(j)}: {name}, {width} bytes at 0x{ea:08X} on the adjacent path from {_off(i)}.')
        if len(notes) == 3:
            break
    if notes:
        notes.append('These are effective addresses and access widths, not image values or object sizes.')
    return notes


def format_switch_notes(packet_text):
    """A bounded optional prompt block, or empty when no local evidence qualifies."""
    row = packet_words(packet_text)
    if not row:
        return ''
    start, words = row
    edges = _local_edges(start, words)
    notes, data, indirect = _dispatch_notes(start, words, edges)
    notes.extend(_operand_notes(words, edges, data, indirect))
    if not notes:
        return ''
    end = start + 4 * len(words)
    return (f'Pinned row words [0x{start:08X}, 0x{end:08X}); listed span, not an inferred function boundary.\n'
            + '\n'.join(notes))
