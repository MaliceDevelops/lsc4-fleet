"""M13: opt-in compact first prompt and shorter single-file retry for cold 2 KiB+ Search rows.

Everything here is read-only prompt shaping from the checked gx target packet. It does not parse a
model reply, compile source, decide EXACT, change pins, or spend a compile/token of its own. Search
keeps ownership of source checks, candidate parsing, compilation and the stock match.py verdict. If
the checked target is incomplete, inconsistent, below 2 KiB, or the row is not cold, `first_prompt`
returns None and Search uses its existing prompt byte for byte.
"""
from collections import namedtuple
import os
import re

from lsc4fleet.matching import coverage_feedback, moonshot


FLAG = 'LSC4_ONE_SHOT_INITIAL'
MIN_SIZE = 2048
MAX_WORDS = 65536
IMAGE_BASE = 0x82000000
BCTR = 0x4e800420
BCTRL = 0x4e800421

MAX_CALLS = 32
MAX_EXITS = 16
MAX_BRANCH_REGIONS = 12
MAX_BRANCH_EDGES = 6
MAX_SWITCHES = 8
MAX_SWITCH_ENTRIES = 8
MAX_STORES = 12
MAX_UNKNOWNS = 8
MAX_DECL_CHARS = 3000
STORE_GAP = 4

Row = namedtuple('Row', 'pc word text note')
Switch = namedtuple('Switch', 'offset table entries')
Anchors = namedtuple('Anchors', 'calls exits branches switches stores unknown')
Target = namedtuple('Target', 'start size rows anchors literals')
Prompt = namedtuple('Prompt', 'system user')

HEADER = re.compile(
    r'Function 0x([0-9A-F]{8}), ([1-9][0-9]{0,6}) bytes '
    r'\(([1-9][0-9]{0,5}) instructions\)(?:; issue name: [^\r\n]*)?\.'
)
TITLE = "The game's words (address, word, instruction, note):"
ROW_LINE = re.compile(r'^([0-9A-F]{8})  ([0-9a-f]{8})  (\S.*)$')
ADDRESS = re.compile(r'[0-9A-Fa-f]{8}')
DECIMAL_OR_ADDR = re.compile(r'-?(?:0x[\da-f]+|\d+)', re.I)
STACK_STORE = re.compile(r'\S+\s+([rfv]\d+),\s*(-?(?:0x[0-9a-f]+|\d+))\(r1\)$')
STORE_OPS = frozenset({
    'stb', 'stbu', 'stbx', 'stbux',
    'sth', 'sthu', 'sthx', 'sthux', 'sthbrx',
    'stw', 'stwu', 'stwx', 'stwux', 'stwbrx', 'stwcx.',
    'std', 'stdu', 'stdx', 'stdux', 'stdcx.',
    'stfs', 'stfsu', 'stfsx', 'stfsux',
    'stfd', 'stfdu', 'stfdx', 'stfdux',
    'stvx', 'stvx128', 'stvlx', 'stvlx128', 'stvrx', 'stvrx128',
    'stvebx', 'stvehx', 'stvewx', 'stvewx128',
})

COMPACT_SYSTEM = (
    "You write one complete C++ source file that the Xbox 360 XDK compiler (cl 14.00, PowerPC) turns into "
    "exactly the checked game machine code. Reply with exactly one ```cpp block holding the whole file, then "
    "`symbol: <the function name; Sub_<ADDRESS> when unknown>` and `flags: /O2` (or `/O1`).\n\n"
    "Requirements:\n"
    "- Write the complete function in this reply. No planning call, no questions, no placeholder code, "
    "no stub, no TODO, no ellipsis and no omitted body or branch.\n"
    "- Start the file with one comment line: // 0x<ADDRESS>: <what the function does, in plain words>\n"
    "- Declare everything used (structs, externs, called functions) in the file. Unknown callees are "
    "Sub_<eight hex digits>; unknown data g_<address> and field_<offset>. Calls and global addresses are "
    "relocated; use the image bits shown for literals.\n"
    "- Preserve the target's call and exit order, branch or switch structure, and behavioral store order.\n"
    "- Pure C++ only: no __asm, __declspec(naked), __emit, __gregister_get/__gregister_set, "
    "#pragma optimize, __pragma, _Pragma or ##, and no backslash-u or backslash-U escapes, "
    "trigraphs (??=) or %:.\n"
    "- No #pragma of any kind and no decompiler names (param_1, local_50, uVar3, iStack_10, "
    "FUN_<address>, DAT_<address>). No volatile unless needed for exact machine code.\n"
    "- Use only headers known to exist in the supplied context or the XDK. Do not invent project headers.\n"
    "- Includes only plain `#include <name.h>` or `#include \"name.h\"` (a shared struct may use its path "
    "under src/); each # directive starts at column 1.\n"
    "- Core library code at 0x82A0xxxx and up is often /O1: if /O2 gives `cmplwi cr6` where the target has "
    "`clrlwi.`, `rlwinm.` or `rotlwi.`, use flags: /O1.\n"
    "- Bitfields pack from the top bit down. Match the target's branch and store order.\n"
    "- Later turns may invite variants: after the single ```cpp block add up to three ```variant blocks "
    "containing JSON {\"why\": \"...\", \"replace\": [[\"old text\", \"new text\"]]}; each old text must "
    "occur once. Until invited, send one complete file only."
)

RETRY_SYSTEM = (
    "Reply with exactly one ```cpp block holding the complete C++ source file, then `symbol: ...` and "
    "`flags: /O2` (or `/O1`). No plan, questions, variants, placeholder code, stub, TODO, ellipsis or "
    "omitted body.\n\n"
    "Start with `// 0x<ADDRESS>: ...`. Declare everything used: unknown callees Sub_<address>, globals "
    "g_<address>, fields field_<offset>. Preserve the checked target's call/exit order, branch or switch "
    "structure and store order. Pure C++ only: no asm, naked functions, __emit, #pragma, decompiler names, "
    "trigraphs or backslash-u escapes; only plain #include lines starting at column 1. "
    "Send the complete source now."
)


def enabled(info=None, args=None):
    """Opt-in: explicit environment override wins, then worker/args choice, then the moonshot row default."""
    env = os.environ.get(FLAG)
    if env is not None:
        return env == '1'
    if getattr(args, 'one_shot_initial', False):
        return True
    if info and info.get('one_shot_initial') is True:
        return True
    return moonshot.enabled(FLAG)


def eligible(size, *, best=None, carry=None, prior=None, used=0, replies=0, seeds=0, cpu_started=False, note=''):
    """True only for a cold, unseeded 2 KiB+ row with no prior work or review note."""
    return (int(size) >= MIN_SIZE and best is None and not carry and not prior and not used
            and not replies and not seeds and not cpu_started and not note)


def _signed(value, bits):
    return value - (1 << bits) if value & (1 << (bits - 1)) else value


def _op_text(row):
    return row.text.partition(' ')[0].rstrip('+-')


def _direct(word, pc):
    """Decode an I-form relative/absolute b/ba/bl/bla instruction from its checked raw word."""
    if word >> 26 != 18:
        return None
    aa, lk = bool(word & 2), bool(word & 1)
    li = _signed(word & 0x03fffffc, 26)
    target = ((0 if aa else pc) + li) & 0xffffffff
    return ('bla' if aa and lk else 'bl' if lk else 'ba' if aa else 'b'), target


def _cond_target(word, pc):
    """Decode a bc conditional immediate branch; None for linked or non-bc forms."""
    if word >> 26 != 16 or word & 1:
        return None
    bd = _signed(word & 0xfffc, 16)
    aa = bool(word & 2)
    return ((0 if aa else pc) + bd) & 0xffffffff


def _is_mtctr(word, op):
    return op == 'mtctr' or (word & 0xfc1fffff) == 0x7c0903a6


def _is_lwzx(word, op):
    return op == 'lwzx' or (word >> 26 == 31 and ((word >> 1) & 0x3ff) == 23)


def _switches(start, size, rows):
    switches, tables = [], set()
    end = start + size
    n = len(rows)
    for i, row in enumerate(rows):
        op = _op_text(row)
        if row.word != BCTR and op != 'bctr':
            continue
        if row.text.startswith('.long'):
            continue
        prev6 = rows[max(0, i - 6):i]
        prev3 = rows[max(0, i - 3):i]
        mtctr = any(_is_mtctr(r.word, _op_text(r)) for r in prev3)
        indexed = any(_is_lwzx(r.word, _op_text(r)) for r in prev6)
        entries = []
        j = i + 1
        while j < n:
            value = rows[j].word
            if value % 4 == 0 and start <= value < end:
                entries.append((j, value))
                j += 1
            else:
                break
        if not mtctr or not (indexed or len(entries) >= 2):
            continue
        if len(entries) >= 2:
            tables.update(idx for idx, _ in entries)
            mapping = tuple((k, value - start) for k, (_, value) in enumerate(entries))
            table = 4 * entries[0][0]
        else:
            mapping, table = (), None
        switches.append(Switch(4 * i, table, mapping))
    return switches, tables


def _store(row, index, rows):
    op = _op_text(row)
    if op not in STORE_OPS:
        return False
    found = STACK_STORE.fullmatch(row.text)
    if not found:
        return True
    reg, disp = found[1], int(found[2], 0)
    if reg == 'r1' or disp < 0:
        return False
    if reg[0] in 'rf' and int(reg[1:]) >= 14 and index < 24:
        if not any(_op_text(r).startswith('b') for r in rows[:index]):
            return False
    return True


def _store_groups(rows, tables, sites, targets):
    def barrier(k):
        text = rows[k].text
        op = _op_text(rows[k])
        return k in tables or k in sites or op.startswith('b') or op in ('mtctr', 'sc', 'td', 'tw', 'tdi', 'twi') \
            or text.startswith('.')

    groups, current = [], []
    for j, row in enumerate(rows):
        if j in tables or not _store(row, j, rows):
            continue
        if current:
            prev = current[-1]
            same = (j - prev <= STORE_GAP and j not in targets
                    and not any(k in tables or k in targets or barrier(k) for k in range(prev + 1, j)))
            if same:
                current.append(j)
                continue
            groups.append(tuple(current))
        current = [j]
    if current:
        groups.append(tuple(current))
    return tuple((4 * g[0], 4 * g[-1], len(g)) for g in groups)


def _branch_offset(text, start):
    op, _, operands = text.partition(' ')
    target = operands.split(',')[-1].strip() if operands else ''
    if not op.startswith('b') or op.rstrip('+-') in ('bl', 'bla') or not DECIMAL_OR_ADDR.fullmatch(target):
        return None
    try:
        return int(target, 0) - start
    except ValueError:
        return None


def _anchors(start, size, rows):
    end = start + size
    switches, tables = _switches(start, size, rows)
    switch_offsets = {s.offset for s in switches}
    calls, exits, branches = [], [], []
    indirect, unresolved, unknown_words = [], [], 0
    for i, row in enumerate(rows):
        if i in tables:
            continue
        off, op = 4 * i, _op_text(row)
        if row.text.startswith('.long'):
            unknown_words += 1
            continue
        if op in ('bctrl', 'blrl') or (row.word == BCTRL and op not in ('bctrl', 'blrl')):
            indirect.append(off)
            continue
        if op == 'bctr' or row.word == BCTR:
            if off not in switch_offsets:
                unresolved.append((off, 'bctr target unknown'))
            continue
        direct = _direct(row.word, row.pc)
        if op in ('bl', 'bla') or (direct and direct[0] in ('bl', 'bla')):
            if direct and direct[0] in ('bl', 'bla') and direct[1] != 0:
                calls.append((off, '%08X' % direct[1]))
            else:
                unresolved.append((off, 'direct call target unknown'))
            continue
        if op == 'blr' or (op.startswith('b') and op.endswith('lr') and op != 'blrl'):
            exits.append((off, row.text))
            continue
        if op.startswith('b'):
            target = direct[1] if direct and direct[0] in ('b', 'ba') else None
            if target is None:
                target = _cond_target(row.word, row.pc)
            if target is None:
                mapped = _branch_offset(row.text, start)
                if mapped is not None:
                    target = (start + mapped) & 0xffffffff
            if target is None:
                unresolved.append((off, '%s target unknown' % op))
            elif target == 0:
                unresolved.append((off, 'branch target unknown'))
            elif start <= target < end and (target - start) % 4 == 0:
                branches.append((off, target - start))
            else:
                exits.append((off, row.text))
            continue
    sites = {off // 4 for off, _ in branches}
    targets = {tgt // 4 for _, tgt in branches}
    stores = _store_groups(rows, tables, sites, targets)
    unknown = []
    if unknown_words:
        unknown.append('%d undecoded target word(s)' % unknown_words)
    events = sorted([(off, 'indirect call (target unknown)') for off in indirect]
                    + unresolved)
    shown = events[:MAX_UNKNOWNS]
    unknown.extend('+0x%X %s' % event for event in shown)
    if len(events) > len(shown):
        unknown.append('(+%d more unknown sites in checked target)' % (len(events) - len(shown)))
    return Anchors(tuple(calls), tuple(exits), tuple(branches), tuple(switches), stores, tuple(unknown))


def target_from_packet(packet, addr=None, size=None):
    """Parse one complete checked gx target packet; None on any gap, mismatch, truncation or extra row."""
    if not isinstance(packet, str):
        return None
    lines = packet.splitlines()
    if len(lines) < 2:
        return None
    head = HEADER.fullmatch(lines[0])
    if not head or lines[1] != TITLE:
        return None
    start, psize, count = int(head[1], 16), int(head[2]), int(head[3])
    if (start < IMAGE_BASE or start % 4 or psize != 4 * count or count > MAX_WORDS
            or start + psize > 1 << 32):
        return None
    if addr is not None:
        if not ADDRESS.fullmatch(str(addr)) or int(str(addr), 16) != start:
            return None
    if size is not None and int(size) != psize:
        return None
    if len(lines) < 2 + count or (len(lines) > 2 + count and lines[2 + count].strip()):
        return None
    rows = []
    for i in range(count):
        line = lines[2 + i]
        found = ROW_LINE.fullmatch(line)
        if not found:
            return None
        pc, word = int(found[1], 16), int(found[2], 16)
        rest = line[20:]
        if len(rest) <= 34 or rest[34] == ' ':
            text, note = rest[:34].rstrip(), (rest[35:] if len(rest) > 35 else '').strip()
        else:
            text, note = rest.strip(), ''
        if pc != start + 4 * i or not text:
            return None
        rows.append(Row(pc, word, text, note))
    # harness.packet appends checked image reads before the unneeded example section.
    suffix = '\n'.join(lines[2 + count:]).partition('\nMatched examples:')[0].strip()
    literals = suffix if suffix.startswith('Image reads (') else ''
    return Target(start, psize, tuple(rows), _anchors(start, psize, rows), literals)


def _bounded(items, limit, suffix='in checked target'):
    shown = items[:limit]
    if len(items) <= limit:
        return ', '.join(shown)
    return ', '.join(shown) + ' (+%d more %s)' % (len(items) - len(shown), suffix)


def _branch_regions(branches):
    if not branches:
        return 'none'
    groups = []
    for off, target in sorted(branches):
        if groups and off - groups[-1][-1][0] <= 0x10:
            groups[-1].append((off, target))
        else:
            groups.append([(off, target)])
    parts = []
    for group in groups[:MAX_BRANCH_REGIONS]:
        first, last = group[0][0], group[-1][0] + 4
        edges = ['+0x%X->+0x%X' % edge for edge in group]
        label = 'branch' if len(group) == 1 else 'branches'
        parts.append('+0x%X..+0x%X (%d %s: %s)' % (
            first, last, len(group), label, _bounded(edges, MAX_BRANCH_EDGES, 'edges in region')))
    if len(groups) > MAX_BRANCH_REGIONS:
        parts.append('(+%d more regions in checked target)' % (len(groups) - MAX_BRANCH_REGIONS))
    return '; '.join(parts)


def _switch_text(switches):
    if not switches:
        return 'none'
    items = []
    for sw in switches:
        text = '+0x%X bctr dispatch' % sw.offset
        if sw.entries:
            maps = ['%d->+0x%X' % entry for entry in sw.entries]
            text += '; inline table +0x%X: %s' % (
                sw.table, _bounded(maps, MAX_SWITCH_ENTRIES, 'entries in table'))
        else:
            text += '; mtctr dispatch, table targets not inline or unverified'
        items.append(text)
    return _bounded(items, MAX_SWITCHES, 'switch regions in checked target')


def _stores_text(stores):
    if not stores:
        return 'none'
    items = [('+0x%X..+0x%X (%d stores)' % (s, e, n)) if s != e else ('+0x%X (1 store)' % s)
             for s, e, n in stores]
    return _bounded(items, MAX_STORES, 'store groups in checked target')


def _header(target, hint=''):
    hint = ' '.join(str(hint or '').split())[:120]
    return 'Function 0x%08X, %d bytes (%d instructions)%s.' % (
        target.start, target.size, len(target.rows), '; issue name: ' + hint if hint else '')


def _target_lines(target):
    lines = ['Checked target (original checked listing):']
    for row in target.rows:
        line = '%08X  %08x  %s' % (row.pc, row.word, row.text)
        lines.append(line + ('  ; ' + row.note if row.note else ''))
    if target.literals:
        lines.append(target.literals)
    return lines


def _anchor_lines(target):
    a = target.anchors
    calls = ['+0x%X Sub_%s' % item for item in a.calls]
    exits = ['+0x%X %s' % item for item in a.exits]
    lines = [
        'Proven target anchors (derived only from the checked target):',
        'Calls in order: %s.' % (_bounded(calls, MAX_CALLS) or 'none'),
        'Exits in order: %s.' % (_bounded(exits, MAX_EXITS) or 'none'),
        'Branch regions: %s.' % _branch_regions(a.branches),
        'Switch regions: %s.' % _switch_text(a.switches),
        'Stores: %s.' % _stores_text(a.stores),
        'Unknown or indirect: %s.' % (_bounded(list(a.unknown), MAX_UNKNOWNS) or 'none'),
    ]
    return lines


def first_prompt(target, hint=''):
    """Compact first-turn prompt for a cold 2 KiB+ target, or None when it is not eligible."""
    if not isinstance(target, Target) or target.size < MIN_SIZE:
        return None
    task = ("Send the one complete source now as exactly one ```cpp block holding the whole file, "
            "then `symbol: Sub_%08X` (or the exact symbol) and `flags: /O2` (or `/O1`). "
            "No placeholder code, no stub, no TODO, no ellipsis, no omitted body and no variants; "
            "do not ask questions and do not send a plan." % target.start)
    lines = [_header(target, hint), ''] + _anchor_lines(target) + [''] + _target_lines(target) \
        + ['', task]
    return Prompt(COMPACT_SYSTEM, '\n'.join(lines))


def _brace_delta(line):
    line = re.sub(r'//.*', '', line)
    line = re.sub(r'/\*.*?\*/', '', line)
    line = re.sub(r'"(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\'', '', line)
    return line.count('{') - line.count('}')


def _declarations(src):
    """Top-level declarations from a source, bounded; the full source is still included separately."""
    out, depth, block = [], 0, False
    for raw in src.splitlines():
        line = raw.rstrip()
        text = line.strip()
        delta = _brace_delta(line)
        if block:
            out.append(line)
            depth += delta
            if depth <= 0:
                block, depth = False, 0
            continue
        if not text or text.startswith(('//', '/*', '*')):
            continue
        if re.match(r'#\s*(?:include|define)\b', text):
            out.append(line)
            continue
        if depth == 0 and re.match(r'(?:typedef|struct|class|union|enum|extern|using|template|namespace)\b', text):
            out.append(line)
            depth += delta
            if depth > 0 and not text.endswith(';'):
                block = True
            continue
        if depth == 0 and not re.match(r'(?:if|for|while|switch|return|case|else|do)\b', text):
            if text.endswith(';'):
                out.append(line)
                continue
            if re.search(r'\)\s*(?:const\s*)?\{', text):
                depth = max(0, depth + delta)   # skip a function body; the full best source still carries it
                continue
        depth = max(0, depth + delta)
    joined = '\n'.join(line for line in out if line.strip()).strip()
    if len(joined) > MAX_DECL_CHARS:
        joined = joined[:MAX_DECL_CHARS].rstrip() + '\n// ... (declarations truncated; best source below is complete)'
    return joined


def _declaration_requirement(anchors):
    callees = []
    for _, addr in anchors.calls:
        name = 'Sub_' + addr
        if name not in callees:
            callees.append(name)
    if callees:
        return ('Declare every struct and callee used; unknown callees are Sub_<address>, globals g_<address>, '
                'fields field_<offset>. Target callees: %s.' % _bounded(callees, MAX_CALLS))
    return ('Declare every struct, global and callee the file uses; unknown callees Sub_<address>, '
            'globals g_<address>, fields field_<offset>.')


def _anchors_summary(anchors):
    a = anchors
    parts = []
    if a.calls:
        parts.append('calls ' + _bounded(['Sub_' + addr for _, addr in a.calls], MAX_CALLS))
    if a.exits:
        parts.append('exits ' + _bounded([desc for _, desc in a.exits], MAX_EXITS))
    if a.switches:
        parts.append('switch dispatch at ' + _bounded(['+0x%X' % s.offset for s in a.switches], MAX_SWITCHES))
    if a.stores:
        parts.append('store groups ' + _bounded(
            [('+0x%X..+0x%X' % (s, e)) if s != e else ('+0x%X' % s) for s, e, _ in a.stores], MAX_STORES))
    summary = '; '.join(parts) if parts else 'all target instructions and behavior'
    if a.unknown:
        summary += '; plus ' + ', '.join(a.unknown)
    return summary


def _all_missing(anchors):
    return ['No compiling source yet. Cover all target anchors: %s.' % _anchors_summary(anchors)]


def _missing_lines(target, best):
    if best and best[1]:
        out = best[4] if len(best) > 4 else ''
        from lsc4fleet.matching import compile_compare
        if out and compile_compare.score(out)[1]:
            report = coverage_feedback.analyze(compile_compare.decoded(out))
            if report.get('known_target'):
                lines = [line for line in coverage_feedback.format_lines(report) if line]
                if lines:
                    return lines
        return ['Best source has not compiled yet. Cover all target anchors: %s.' % _anchors_summary(target.anchors)]
    return _all_missing(target.anchors)


def retry_prompt(target, best=None, hint=''):
    """Shorter single-file retry prompt keeping declarations, checked target, best source and missing behavior."""
    if not isinstance(target, Target) or target.size < MIN_SIZE:
        return None
    src = best[1] if best and len(best) > 1 else None
    sym = best[2] if best and len(best) > 2 else None
    flags = best[3] if best and len(best) > 3 else None
    out = best[4] if best and len(best) > 4 else ''
    lines = [_header(target, hint), '', 'Essential declarations:']
    declared = _declarations(src) if src else ''
    if declared:
        lines.append('```cpp\n' + declared + '\n```')
    else:
        lines.append(_declaration_requirement(target.anchors))
    lines.append('')
    lines.extend(_target_lines(target))
    lines.append('')
    if src:
        from lsc4fleet.matching import compile_compare
        eq, total, _ = compile_compare.score(out)
        lines.append('Best source so far (%d/%d, symbol: %s, flags: %s):' % (
            eq, total, sym or ('Sub_%08X' % target.start), flags or '/O2'))
        lines.append('```cpp\n' + src.strip() + '\n```')
        lines.append('symbol: %s' % (sym or ('Sub_%08X' % target.start)))
        lines.append('flags: %s' % (flags or '/O2'))
    else:
        lines.append('Best source so far: none yet.')
    lines.append('')
    lines.append('Missing behavior:')
    lines.extend(_missing_lines(target, best))
    lines.append('')
    lines.append("Send the complete single-file correction now: exactly one ```cpp block with the whole source, "
                 "then `symbol:` and `flags:` lines. No variants, placeholder code, stubs, TODOs, ellipses, "
                 "omitted code, plan or questions.")
    return Prompt(RETRY_SYSTEM, '\n'.join(lines))
