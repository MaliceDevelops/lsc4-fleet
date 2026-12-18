"""Retrieve a matched example by a shared PowerPC instruction sequence, used only in prompts."""
import csv
import os
import struct
import threading
from functools import lru_cache

from lsc4fleet.batches import tools_hold


BASE = 0x82000000
ANCHOR = 16 * 4
MIN_RUN = 2 * ANCHOR
_lock = threading.Lock()


def destination(pc, word):
    disp = (word & 0x03fffffc) - (0x04000000 if word & 0x02000000 else 0)
    return ((0 if word & 2 else pc) + disp) & 0xffffffff


def normalized(raw):
    """Keep registers and local branches. Fields, literals and external targets can vary between siblings."""
    data = bytearray(raw)
    for i, (word,) in enumerate(struct.iter_unpack('>I', raw)):
        op = word >> 26
        pos = 4 * i
        if op in (14, 15) or 32 <= op <= 55:
            data[pos+2:pos+4] = b'\0\0'
        elif op == 18 and (word & 2 or destination(pos, word) >= len(raw)):
            struct.pack_into('>I', data, pos, word & 0xfc000003)
    return bytes(data)


@lru_cache(maxsize=1)
def index(path, stamp, length, oid):
    """Sample every 16th word. Any run of 32 words includes a complete sampled window.
    Check membership in matches.csv at lookup time so newly matched examples are available immediately.
    """
    anchors = {}
    with tools_hold.batch_index((None, oid)) as rows, open(path, 'rb') as image:
        for row in csv.DictReader(rows):
            addr = row['address'].upper()
            size = int(row['size'] or 0)
            offset = int(addr, 16) - BASE
            if size < MIN_RUN or size % 4 or offset < 0 or offset + size > length:
                continue
            if row.get('status', '').startswith(('not code', 'part of')):
                continue
            image.seek(offset)
            code = normalized(image.read(size))
            for pos in range(0, len(code) - ANCHOR + 1, ANCHOR):
                hits = anchors.setdefault(code[pos:pos+ANCHOR], [])
                if len(hits) <= 16:
                    hits.append((addr, size, pos))
    return anchors


def describe(raw, other, start, pos, length, addr, key):
    """Show differences in the operands ignored during retrieval, in example -> target order."""
    changes = []
    for off in range(0, length, 4):
        a = struct.unpack_from('>I', other, pos + off)[0]
        b = struct.unpack_from('>I', raw, start + off)[0]
        if a >> 26 == 18:
            a = destination(int(key, 16) + pos + off, a)
            b = destination(int(addr, 16) + start + off, b)
        else:
            a, b = a & 0xffff, b & 0xffff
        if a != b:
            changes.append('+0x%X: 0x%X -> 0x%X' % (start + off, a, b))
    note = '%d similar instructions at example +0x%X / target +0x%X' % (length // 4, pos, start)
    if changes:
        note += '. Check changed operands (target offsets, example -> target): ' + ', '.join(changes[:8])
        if len(changes) > 8:
            note += ' and %d more' % (len(changes) - 8)
    return note


def best(image, anchors, matched, addr, raw):
    target = normalized(raw)
    winner = None
    longest = MIN_RUN - 4
    cache = {}
    covered = {}
    for i in range(0, len(target) - ANCHOR + 1, 4):
        hits = anchors.get(target[i:i+ANCHOR], ())
        if len(hits) > 16:   # Common padding or repeated instructions give poor examples.
            continue
        for key, size, j in hits:
            if key == addr or key not in matched or size <= longest:
                continue
            if key not in cache:
                image.seek(int(key, 16) - BASE)
                data = image.read(size)
                cache[key] = data, normalized(data)
            data, code = cache[key]
            # Extend each run once, even when it contains many sampled anchors.
            if covered.get((key, i-j), 0) >= i + ANCHOR:
                continue
            left = 0
            while left < min(i, j) and target[i-left-4:i-left] == code[j-left-4:j-left]:
                left += 4
            right = ANCHOR
            while right < min(len(target) - i, size - j) and target[i+right:i+right+4] == code[j+right:j+right+4]:
                right += 4
            covered[key, i-j] = i + right
            if left + right > longest:
                longest = left + right
                winner = key, describe(raw, data, i-left, j-left, longest, addr, key)
                if longest == len(target):
                    return winner
    return winner


def find(image, pin, matched, addr, words):
    if image is None or not matched or len(words) * 4 < MIN_RUN:
        return None
    try:
        stat = os.fstat(image.fileno())
        with _lock:
            anchors = index(image.name, stat.st_mtime_ns, stat.st_size, pin[1])
        raw = b''.join(bytes.fromhex(line.split()[1]) for line in words)
        return best(image, anchors, matched, addr, raw)
    except (OSError, ValueError, KeyError, struct.error):
        return None   # Missing optional examples must not cost the row its normal prompt.
