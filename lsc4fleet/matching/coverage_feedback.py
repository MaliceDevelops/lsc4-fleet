"""Optional stock-listing coverage observations for incomplete or mismatched builds.

Everything here is read-only telemetry/feedback derived strictly from match.py's
stock listing. Nothing here decides EXACT, overrides pinned tools, or alters
ranking/verdict scores.
"""
from contextlib import contextmanager
from contextvars import ContextVar
import difflib
import os
import re

from lsc4fleet.matching import beta_verifier, harness_feedback


_ROW_COVERAGE = ContextVar('matching_row_coverage', default=None)

_STORE_OPS = frozenset({
    'stb', 'stbu', 'stbx', 'stbux',
    'sth', 'sthu', 'sthx', 'sthux', 'sthbrx',
    'stw', 'stwu', 'stwx', 'stwux', 'stwbrx', 'stwcx.',
    'std', 'stdu', 'stdx', 'stdux', 'stdcx.',
    'stfs', 'stfsu', 'stfsx', 'stfsux',
    'stfd', 'stfdu', 'stfdx', 'stfdux',
    'stvx', 'stvx128', 'stvlx', 'stvlx128', 'stvrx', 'stvrx128',
    'stvebx', 'stvehx', 'stvewx', 'stvewx128',
})
_STACK_STORE = re.compile(r'\S+\s+([rfv]\d+),\s*(-?(?:0x[0-9a-f]+|\d+))\(r1\)$')
_LONG_WORD = re.compile(r'\.long\s+0x([0-9a-fA-F]{8})$')
_COND_BRANCH = re.compile(r'b(?:c|dnz|dz|eq|ne|lt|le|gt|ge|so|ns|un|nu|t|f)(?:a|l|la)?[+-]?')

MAX_CALLS_SHOWN = 6
MAX_EXITS_SHOWN = 4
MAX_STORES_SHOWN = 4
MAX_SWITCHES_SHOWN = 2
STORE_GAP = 4


@contextmanager
def row_scope(enabled_for_row):
    """Keep nested feedback helpers on this row's coverage opt-in setting."""
    token = _ROW_COVERAGE.set(enabled_for_row)
    try:
        yield
    finally:
        _ROW_COVERAGE.reset(token)


def enabled(info=None, args=None):
    """Whether opt-in coverage feedback is enabled for the current row or context."""
    if info is not None or args is not None:
        if getattr(args, 'coverage_feedback', False):
            return True
        if info and info.get('coverage_feedback') is True:
            return True
        return os.environ.get('LSC4_COVERAGE_FEEDBACK') == '1'
    active = _ROW_COVERAGE.get()
    return os.environ.get('LSC4_COVERAGE_FEEDBACK') == '1' if active is None else bool(active)


def _table_word_target(insn, table_re):
    text = insn.partition('   <- ')[0]
    if m := table_re.match(text):
        return 0x80000000 | int(m[1]) << 21 | int(m[3]) << 16 | (int(m[2], 0) & 0xffff)
    if m := _LONG_WORD.fullmatch(text):
        return int(m[1], 16)
    return None


def _inline_switch_tables(game, base, table_re):
    """Identify inline jump-table words in game even when mine has no EMPTY placeholder yet."""
    found = set()
    if base is None:
        return found
    n = len(game)
    for k, insn in enumerate(game):
        if insn.partition(' ')[0].rstrip('+-') != 'bctr':
            continue
        if not any(game[p].startswith('mtctr ') for p in range(max(0, k - 3), k)):
            continue
        entries = []
        j = k + 1
        while j < n:
            target = _table_word_target(game[j], table_re)
            if target is None or not (base <= target < base + 4 * n) or target % 4 != 0:
                break
            entries.append(j)
            j += 1
        if len(entries) >= 2:
            found.update(entries)
    return found


def _local_targets(game, base):
    """Instruction indices in game targeted by direct local branches."""
    targets = set()
    if base is None:
        return targets
    n = len(game)
    for j, insn in enumerate(game):
        op = insn.partition(' ')[0]
        if not op.startswith('b') or op in ('bl', 'bla') or op.rstrip('+-').endswith(('lr', 'lrl', 'ctr', 'ctrl')):
            continue
        off = harness_feedback.branch_offset(insn, j * 4, base)
        if off is not None and 0 <= off < 4 * n and off % 4 == 0:
            targets.add(off // 4)
    return targets


def _is_behavioral_store(insn, index, game):
    """True for behavioral stores; excludes frame allocation and prologue register saves."""
    op = insn.partition(' ')[0]
    if op not in _STORE_OPS:
        return False
    m = _STACK_STORE.fullmatch(insn)
    if not m:
        return True
    reg, disp = m[1], int(m[2], 0)
    if reg == 'r1' or disp < 0:
        return False
    if reg[0] in 'rf' and int(reg[1:]) >= 14 and index < 24:
        if not any(beta_verifier.direct(game[k]) for k in range(index)):
            return False
    return True


def _is_control_barrier(insn):
    op = insn.partition(' ')[0].rstrip('+-')
    return op.startswith('b') or op in ('mtctr', 'sc', 'td', 'tw', 'tdi', 'twi') or insn.startswith('.')


def _store_groups(game, tables, local_targets):
    """Group nearby behavioral stores within the same basic block."""
    groups = []
    current = []
    for j, insn in enumerate(game):
        if j in tables or not _is_behavioral_store(insn, j, game):
            continue
        if current:
            prev = current[-1]
            same_block = (
                j - prev <= STORE_GAP
                and j not in local_targets
                and not any(k in tables or k in local_targets or _is_control_barrier(game[k])
                            for k in range(prev + 1, j))
            )
            if same_block:
                current.append(j)
                continue
            groups.append(tuple(current))
        current = [j]
    if current:
        groups.append(tuple(current))
    return groups


def _is_switch_dispatch(game, index, tables):
    op = game[index].partition(' ')[0].rstrip('+-')
    if op != 'bctr':
        return False
    if index + 1 in tables:
        return True
    window = game[max(0, index - 6):index]
    return any(w.startswith('mtctr ') for w in window) and any(w.startswith('lwzx ') for w in window)


def _exit_label(insn, index, game, base):
    """Return exit description if insn is a function exit, else None."""
    op = insn.partition(' ')[0].rstrip('+-')
    if op == 'blr' or (op.startswith('b') and op.endswith('lr') and op != 'blrl'):
        return op if op == 'blr' else insn
    branch = beta_verifier.direct(insn)
    if branch and branch[0] in ('b', 'ba'):
        if branch[1] == 0 or base is None:
            return None
        if not (base <= branch[1] < base + 4 * len(game)):
            return '%s %08X' % (branch[0], branch[1])
        return None
    if _COND_BRANCH.fullmatch(op) and base is not None:
        off = harness_feedback.branch_offset(insn, index * 4, base)
        if off is not None and not (0 <= off < 4 * len(game)):
            return insn
    return None


def _align_coverage(mine, game, accepted_rows, marked, notes, tables, compile_compare):
    """Align mine to game while locking any leading contiguous accepted prefix."""
    mk, _ = compile_compare.global_keys(mine)
    tk, _ = compile_compare.global_keys(game)
    if tables:
        mk = [compile_compare.EMPTY if t == compile_compare.EMPTY else k for t, k in zip(mine, mk)]
        tk = [compile_compare.EMPTY if j in tables else k for j, k in enumerate(tk)]
    # A candidate instruction explicitly rejected at index i by match.py (e.g. wrong callee)
    # must never slide onto another call/branch in game.
    for i in marked:
        if i < len(mk) and i in notes:
            mk[i] = '__rejected_%d' % i
    locked = 0
    limit = min(len(mine), len(game))
    while locked < limit and locked in accepted_rows:
        locked += 1
    edits = ([('equal', 0, locked, 0, locked)] if locked else []) + [
        (tag, i + locked, i2 + locked, j + locked, j2 + locked)
        for tag, i, i2, j, j2 in difflib.SequenceMatcher(None, mk[locked:], tk[locked:], autojunk=False).get_opcodes()
    ]
    covered = set()
    reg_only = set()
    pure_missing = set()
    for op, i1, i2, j1, j2 in edits:
        if op == 'equal':
            for k in range(i2 - i1):
                i, j = i1 + k, j1 + k
                if i == j and i in marked and i in notes:
                    continue
                covered.add(j)
        elif op == 'insert':
            pure_missing.update(range(j1, j2))
        elif op == 'replace':
            matched_len = min(i2 - i1, j2 - j1)
            for k in range(matched_len):
                i, j = i1 + k, j1 + k
                if i == j and i in marked and i in notes:
                    continue
                if harness_feedback.REG.sub('#', mine[i]) == harness_feedback.REG.sub('#', game[j]):
                    reg_only.add(j)
            pure_missing.update(range(j1 + matched_len, j2))
    for i in marked:
        if i in notes:
            covered.discard(i)
            reg_only.discard(i)
    return covered, reg_only, pure_missing


def _earliest_uncovered(game, tables, covered, pure_missing, anchor_indices):
    """Find the earliest uncovered code span, skipping isolated 1-word non-anchor tweaks."""
    spans = []
    start = None
    for j in range(len(game)):
        if j in tables:
            continue
        if j not in covered:
            if start is None:
                start = j
        elif start is not None:
            spans.append((start, j))
            start = None
    if start is not None:
        spans.append((start, len(game)))

    for s, e in spans:
        code_indices = [j for j in range(s, e) if j not in tables]
        if not code_indices:
            continue
        has_anchor = any(j in anchor_indices for j in code_indices)
        has_missing = any(j in pure_missing for j in code_indices)
        if len(code_indices) >= 2 or has_anchor or has_missing:
            return (4 * code_indices[0], 4 * code_indices[-1], len(code_indices))
    return None


def _unknown_report(emitted=0, target=None):
    return {
        'known_target': False,
        'emitted': emitted,
        'target': target,
        'length_pct': None,
        'calls_covered': 0,
        'calls_total': 0,
        'missing_calls': [],
        'exits_covered': 0,
        'exits_total': 0,
        'missing_exits': [],
        'covers_80_anchors': False,
        'store_groups_covered': 0,
        'store_groups_total': 0,
        'missing_store_groups': [],
        'earliest_uncovered': None,
        'below_half_gate': False,
        'unknown_words': 0,
        'indirect_calls': 0,
        'missing_indirect_calls': [],
        'table_words': 0,
        'missing_switches': [],
    }


def analyze(out):
    """Analyze a stock match.py listing and return structured coverage observations."""
    from lsc4fleet.matching import compile_compare

    summ = [l for l in out.splitlines() if compile_compare.SUMMARY.search(l)]
    rows = [l for l in out.splitlines() if compile_compare.ROW.match(l)]
    if not summ or not rows:
        return _unknown_report()
    summary = compile_compare.SUMMARY.search(summ[-1])
    mine_count, theirs_count = int(summary[3]), int(summary[4])

    mine, game, accepted_rows, marked, notes = [], [], set(), set(), {}
    base = None
    for row_idx, line in enumerate(rows):
        if base is None:
            base = int(line[3:11], 16)
        a, b, why = harness_feedback.split_row(line)
        if line[:2] == '  ' and a and b:
            accepted_rows.add(row_idx)
        if line.startswith('**'):
            marked.add(row_idx)
        if why and a and b and not (line[:2] == '  ' and harness_feedback.loaded(why)):
            notes[row_idx] = why
        if a:
            mine.append(a)
        if b:
            game.append(b)

    if base is None or theirs_count <= 0 or len(game) != theirs_count or len(mine) != mine_count:
        return _unknown_report(emitted=len(mine) or mine_count, target=theirs_count or None)

    tables = set(compile_compare.table_rows(mine, game, base)) | _inline_switch_tables(
        game, base, compile_compare.TABLE)
    covered, reg_only, pure_missing = _align_coverage(
        mine, game, accepted_rows, marked, notes, tables, compile_compare)
    struct_covered = covered | reg_only

    calls, missing_calls = [], []
    exits, missing_exits = [], []
    switches, missing_switches = [], []
    indirect_calls, missing_indirect = [], []
    unknown_words = 0

    for j, insn in enumerate(game):
        if j in tables:
            continue
        if insn.startswith('.'):
            unknown_words += 1
            continue
        op = insn.partition(' ')[0].rstrip('+-')
        branch = beta_verifier.direct(insn)
        if branch and branch[0] in ('bl', 'bla'):
            if branch[1] == 0:
                unknown_words += 1
            else:
                calls.append((j, '%08X' % branch[1]))
                if j not in covered:
                    missing_calls.append((4 * j, '%08X' % branch[1]))
            continue
        if op in ('bctrl', 'blrl'):
            indirect_calls.append(4 * j)
            if j not in covered:
                missing_indirect.append(4 * j)
            continue
        if _is_switch_dispatch(game, j, tables):
            switches.append(4 * j)
            if j not in covered:
                missing_switches.append(4 * j)
            continue
        if exit_desc := _exit_label(insn, j, game, base):
            exits.append((j, exit_desc))
            if j not in covered:
                missing_exits.append((4 * j, exit_desc))

    local_targets = _local_targets(game, base)
    groups = _store_groups(game, tables, local_targets)
    missing_store_groups = []
    for grp in groups:
        if not any(j in struct_covered for j in grp):
            missing_store_groups.append((4 * grp[0], 4 * grp[-1], len(grp)))

    anchor_indices = (
        {j for j, _ in calls if j not in covered}
        | {j for j, _ in exits if j not in covered}
        | {off // 4 for off in missing_switches}
        | {j for grp in groups if not any(idx in struct_covered for idx in grp) for j in grp}
    )
    earliest = _earliest_uncovered(game, tables, struct_covered, pure_missing, anchor_indices)

    calls_total = len(calls)
    calls_covered = calls_total - len(missing_calls)
    exits_total = len(exits)
    exits_covered = exits_total - len(missing_exits)
    groups_total = len(groups)
    groups_covered = groups_total - len(missing_store_groups)

    anchor_total = calls_total + exits_total
    anchor_covered = calls_covered + exits_covered
    covers_80 = anchor_total > 0 and (anchor_covered * 5 >= anchor_total * 4)

    missing_anchor_count = len(missing_calls) + len(missing_exits) + len(missing_store_groups) + len(missing_switches)
    below_half = mine_count * 2 < theirs_count and missing_anchor_count > 0
    length_pct = round(100.0 * mine_count / theirs_count, 1)

    return {
        'known_target': True,
        'emitted': mine_count,
        'target': theirs_count,
        'length_pct': length_pct,
        'calls_covered': calls_covered,
        'calls_total': calls_total,
        'missing_calls': missing_calls,
        'exits_covered': exits_covered,
        'exits_total': exits_total,
        'missing_exits': missing_exits,
        'covers_80_anchors': covers_80,
        'store_groups_covered': groups_covered,
        'store_groups_total': groups_total,
        'missing_store_groups': missing_store_groups,
        'earliest_uncovered': earliest,
        'below_half_gate': below_half,
        'unknown_words': unknown_words,
        'indirect_calls': len(indirect_calls),
        'missing_indirect_calls': missing_indirect,
        'table_words': len(tables),
        'missing_switches': missing_switches,
    }


def _bounded(items, limit):
    shown = items[:limit]
    extra = len(items) - len(shown)
    return ', '.join(shown) + (' (+%d more)' % extra if extra > 0 else '')


def format_lines(report):
    """Format concise, bounded coverage lines for compile_compare.feedback()."""
    if not report or not report.get('known_target'):
        return ['Coverage: target listing or extent unknown; skipping length and anchor coverage checks.']

    emitted = report['emitted']
    target = report['target']
    pct = int(round(100.0 * emitted / target)) if target else 0
    notes = []
    if report['table_words']:
        notes.append('%d switch-table words' % report['table_words'])
    if report['unknown_words']:
        notes.append('%d undecoded target word(s) unknown' % report['unknown_words'])
    if report['indirect_calls']:
        notes.append('%d indirect call(s) with unknown target' % report['indirect_calls'])
    suffix = (' (%s)' % '; '.join(notes)) if notes else ''

    lines = [
        'Coverage: emitted %d vs target %d instructions (%d%%); anchored calls %d/%d, exits %d/%d, '
        'store groups %d/%d%s.' % (
            emitted, target, pct,
            report['calls_covered'], report['calls_total'],
            report['exits_covered'], report['exits_total'],
            report['store_groups_covered'], report['store_groups_total'],
            suffix,
        )
    ]

    if report['below_half_gate']:
        start_note = (' starting at +0x%X' % report['earliest_uncovered'][0]) if report['earliest_uncovered'] else ''
        lines.append(
            'Complete missing behavior%s before tuning registers or instruction order '
            '(below 50%% target length with missing anchors).' % start_note
        )

    if report['missing_calls']:
        items = ['+0x%X Sub_%s' % (off, addr) for off, addr in report['missing_calls']]
        lines.append('Missing anchored calls (%d): %s.' % (
            len(report['missing_calls']), _bounded(items, MAX_CALLS_SHOWN)))

    if report['missing_exits']:
        items = ['+0x%X %s' % (off, desc) for off, desc in report['missing_exits']]
        lines.append('Missing exits (%d): %s.' % (
            len(report['missing_exits']), _bounded(items, MAX_EXITS_SHOWN)))

    if report['missing_switches']:
        items = ['+0x%X bctr' % off for off in report['missing_switches']]
        lines.append('Missing switch dispatch (%d): %s.' % (
            len(report['missing_switches']), _bounded(items, MAX_SWITCHES_SHOWN)))

    if report['missing_indirect_calls']:
        items = ['+0x%X bctrl (target unknown)' % off for off in report['missing_indirect_calls']]
        lines.append('Missing indirect calls (%d): %s.' % (
            len(report['missing_indirect_calls']), _bounded(items, MAX_EXITS_SHOWN)))

    if report['missing_store_groups']:
        items = [
            ('+0x%X..+0x%X (%d stores)' % (s, e, n)) if s != e else ('+0x%X (1 store)' % s)
            for s, e, n in report['missing_store_groups']
        ]
        lines.append('Missing store groups (%d): %s.' % (
            len(report['missing_store_groups']), _bounded(items, MAX_STORES_SHOWN)))

    if report['earliest_uncovered']:
        s, e, count = report['earliest_uncovered']
        span = ('+0x%X..+0x%X' % (s, e)) if s != e else ('+0x%X' % s)
        lines.append('Earliest uncovered region: %s (%d target %s).' % (
            span, count, 'instruction' if count == 1 else 'instructions'))

    return lines
