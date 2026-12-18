"""Read-only evidence from the *stock listing*, not an object-file verifier.

The checker prints a retail call operand and explicit reasons for rejecting some
relocated branches and, since the C++ repo's #1629, loads that read another value
than the game's (float/double constants, strings, data the file defines). On
success it does not print the COFF type, binding, addend or pointed-to data, and
it doesn't check an extern global's value. Neither a zero placeholder nor a matched
example supplies those facts. No value from this module is an input to ranking or acceptance.
"""
import hashlib
import os
import re
from contextlib import contextmanager
from contextvars import ContextVar
from typing import NamedTuple

from lsc4fleet.matching import harness_feedback


_ROW_BETA = ContextVar('matching_row_beta', default=None)


@contextmanager
def row_scope(enabled_for_row):
    """Keep nested compiler and feedback helpers on this row's profile, even in parallel workers."""
    token = _ROW_BETA.set(enabled_for_row)
    try:
        yield
    finally:
        _ROW_BETA.reset(token)


def enabled():
    active = _ROW_BETA.get()
    return os.environ.get('LSC4_COMBINED_BETA') == '1' if active is None else active


def source_id(name, raw, includes):
    """Spot changed source bytes (even whitespace affecting __LINE__) or staged headers in one row cache."""
    return (name, hashlib.sha256(raw).digest(),
            tuple((n, hashlib.sha256(data).digest()) for n, data in sorted(includes.items())
                  if os.path.normcase(n) != os.path.normcase(name)))


_SUMMARY = re.compile(
    r'([0-9A-F]{8}) (\S+) (/O[12](?: /GR)?): (\d{1,8})/(\d{1,8}) equal, mine (\d{1,8}), '
    r'theirs (\d{1,8}), same order \d{1,3}% -> (NOT EXACT|EXACT)(?: \([^\r\n]*\))*')
_ROW = re.compile(r'(  |\*\*) ([0-9a-f]{8})  ')
_KNOWN = re.compile(r' \(known: #\d{1,6}\)')   # an accepted row match.py still notes: matched before its value check
_NUMBER = r'-?(?:0x[0-9a-f]{1,16}|[0-9]{1,10})'
_DIRECT = re.compile(r'(b|ba|bl|bla) (' + _NUMBER + r')')
_WORD = re.compile(r'\.long 0x([0-9a-f]{8})')
_HEX = r'([0-9a-fA-F]{8})'
_NAMED = re.compile(r'calls [Ss]ub_' + _HEX + '; the original goes to ' + _HEX)
_LOCAL = re.compile(r'branches to ' + _HEX + '; the original goes to ' + _HEX)
_OUTSIDE = re.compile(r'calls \S+ out of the function; the original branches within it, to ' + _HEX)
_REG = r'r(?:[12]?\d|3[01])'
_ARG = r'[rf](?:[12]?\d|3[01])'
_HALVES = (
    re.compile(r'(lis ' + _REG + r', )(' + _NUMBER + ')'),
    re.compile(r'((?:addi|ori) ' + _REG + ', ' + _REG + r', )(' + _NUMBER + ')'),
    re.compile(r'((?:lwz|stw|lbz|stb|lha|lhz|sth|ld|std|lfs|stfs|lfd|stfd) ' +
               _ARG + r', )(' + _NUMBER + r')(\(' + _REG + r'\))'),
)


class Listing(NamedTuple):
    address: str                 # entry printed in the canonical summary (may be a body within a function)
    symbol: str
    flags: str
    base: int                    # actual PC of the first printed word
    mine: tuple
    game: tuple
    marks: tuple
    notes: dict                  # checker annotations, *not* part of the instruction
    equal: int
    exact: bool


def listing(out, verdict):
    """Require a successful verifier parse, its final summary, and the entire contiguous listing.

    Listing completeness isn't independent evidence of function extent. A leaf
    comparison can use the candidate length; those bounds must not bind a symbol.
    """
    eq, total, exact = verdict
    if not total:
        return None
    lines = out.splitlines()
    summary = _SUMMARY.fullmatch(lines[-1].strip()) if lines else None
    if not summary:
        return None
    addr, sym, flags = summary.groups()[:3]
    equal, denom, nm, ng = map(int, summary.groups()[3:7])
    if (eq, total, exact) != (equal, max(nm, ng), summary[8] == 'EXACT') or denom != ng:
        return None
    mine, game, marks, notes = [], [], [], {}
    base = None
    n = 0
    for line in lines[:-1]:
        row = _ROW.match(line)
        if not row:
            continue
        pc = int(row[2], 16)
        if base is None:
            base = pc
        a, sep, rhs = line[row.end():].partition(' | ')
        b, annotation, reason = rhs.partition('   <- ')
        a, b = a.strip(), b.strip()
        known = annotation and row[1] == '  ' and harness_feedback.loaded(reason) and _KNOWN.search(reason)
        if (not sep or pc != base + 4*n or n >= total or bool(a) != (n < nm)
                or bool(b) != (n < ng) or (row[1] == '  ' and (not a or not b or (annotation and not known)))):
            return None
        if a:
            mine.append(a)
        if b:
            game.append(b)
        if row[1] == '**':
            marks.append(n)
        if annotation and not known:
            notes[n] = reason if len(reason) <= 512 else ''  # an opaque name is not evidence
        n += 1
    if n != total or n - len(marks) != eq or (exact and not nm == ng == eq):
        return None
    return Listing(addr, sym, flags, base, tuple(mine), tuple(game), tuple(marks), notes, eq, exact)


def _number(s):
    return int(s, 16 if '0x' in s else 10)


def direct(insn):
    """Decoded unconditional immediate b/ba/bl/bla only; no guesses from arbitrary .long data."""
    m = _DIRECT.fullmatch(insn)
    return (m[1], _number(m[2]) & 0xffffffff) if m else None


def _noted_branch(insn, pc):
    result = direct(insn)
    if result or not (m := _WORD.fullmatch(insn)):
        return result
    # Only for an explicit stock branch rejection when capstone was absent.
    w = int(m[1], 16)
    if w >> 26 != 18:
        return None
    displacement = (w & 0x03fffffc) - (0x04000000 if w & 0x02000000 else 0)
    return ('b' + ('l' if w & 1 else '') + ('a' if w & 2 else ''),
            ((0 if w & 2 else pc) + displacement) & 0xffffffff)


def _conflict(s, i, why):
    """Positive evidence of a *rejection*, never infer positive binding from silence."""
    a = _noted_branch(s.mine[i], 0) if i < len(s.mine) else None
    b = _noted_branch(s.game[i], s.base + i*4) if i < len(s.game) else None
    if not a or not b or a[0] != b[0]:
        return None
    for kind, pat in (('named', _NAMED), ('same-section', _LOCAL), ('external-vs-local', _OUTSIDE)):
        if m := pat.fullmatch(why):
            expected = int(m.groups()[-1], 16)
            actual = int(m[1], 16) if kind != 'external-vs-local' else None
            if expected != b[1] or actual == expected:
                return None
            return {'kind': kind, 'offset': i*4, 'candidate_target': actual, 'retail_target': expected}
    return None


def _half(a, b):
    for pat in _HALVES:
        x = pat.fullmatch(a)
        if x and _number(x[2]) == 0 and (y := pat.fullmatch(b)):
            return (x[1] == y[1] and x.groups()[2:] == y.groups()[2:] and _number(y[2]) != 0)
    return False


def shadow(s):
    """A small JSON-ready audit, suitable for exacts as well as misses; counts are not scores.

    Unchanged-looking raw operands may also carry relocations, so these shapes
    are *not* a census. Data payload/addend and paired high/low proof are absent.
    """
    conflicts, conflict_count, opaque, values = [], 0, 0, 0
    for i, why in s.notes.items():
        c = _conflict(s, i, why)
        if c:
            conflict_count += 1
            if len(conflicts) < 2:
                conflicts.append(c)
        elif harness_feedback.loaded(why):
            values += 1
        else:
            opaque += 1
    marked = set(s.marks)
    zeros = halves = links_without_binding = 0
    first_data = None
    for i, (a, b) in enumerate(zip(s.mine, s.game)):
        if i in marked:
            continue
        x, y = direct(a), direct(b)
        if x and y and x[0] == y[0] and x[0] in ('bl', 'bla'):
            links_without_binding += 1
        if a == b:
            continue
        zero = a == '.long 0x00000000'
        half = not zero and _half(a, b)
        if zero or half:
            zeros += int(zero)
            halves += int(half)
            if first_data is None:
                first_data = 4*i
    return dict(target_conflicts=conflict_count, conflict_samples=conflicts, loaded_value_conflicts=values,
                unclassified_notes=opaque,
                accepted_direct_link_pairs_without_printed_binding=links_without_binding,
                accepted_zero_word_shapes=zeros, accepted_zero_half_shapes=halves, first_data_offset=first_data,
                typed_data_binding='unknown: stock listing lacks COFF type, symbol/addend and referent bytes')


def reason_note(e):
    parts = []
    if e['target_conflicts']:
        c = e['conflict_samples'][0]
        actual = 'external' if c['candidate_target'] is None else '%08X' % c['candidate_target']
        parts.append('stock checker rejected %d target(s); +0x%X %s %s vs retail %08X' %
                     (e['target_conflicts'], c['offset'], c['kind'], actual, c['retail_target']))
    if e.get('loaded_value_conflicts'):
        parts.append("stock checker found %d load(s) reading another value than the game's" % e['loaded_value_conflicts'])
    if e['first_data_offset'] is not None:
        parts.append('accepted zero-word/zero-field shapes %d/%d (first +0x%X); data referents unknown, no COFF '
                     'type/symbol/addend in listing' % (e['accepted_zero_word_shapes'], e['accepted_zero_half_shapes'],
                                                        e['first_data_offset']))
    return 'Relocation observations: ' + '; '.join(parts) + '.' if parts else ''
