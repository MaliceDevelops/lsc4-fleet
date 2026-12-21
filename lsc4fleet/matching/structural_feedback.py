"""Optional PPC mismatch observations; nothing here decides whether a function matches."""
import re
from collections import Counter, defaultdict
from lsc4fleet.matching import beta_verifier, harness_feedback


STACK_WIDTH = {
    'lbz': 1, 'stb': 1, 'lha': 2, 'lhz': 2, 'sth': 2, 'lwz': 4, 'lwa': 4, 'stw': 4,
    'ld': 8, 'std': 8, 'lfs': 4, 'stfs': 4, 'lfd': 8, 'stfd': 8,
}
STACK = re.compile(r'([a-z]+)\s+([rf](?:[12]?\d|3[01])),\s*(-?(?:0x[0-9a-f]+|\d+))\(r1\)')
MNEMONIC = re.compile(r'[a-z][a-z0-9]{0,14}[.+-]?')
SLOT_LIMIT = 3
MNEMONIC_LIMIT = 4
MIN_INVENTORY_DIFFS = 3
DIAGNOSTIC_CHARS = 1350  # new treatment text across *all* lines, independent of listing length
_REG = re.compile(r'\b(?:r|f|v|cr)\d+\b')
_COND = re.compile(r'b(?:c|dnz|dz|eq|ne|lt|le|gt|ge|so|ns|un|nu|t|f)(?:a|l|la)?[+-]?')
_CALLEE_EXAMPLE = re.compile(r'^--- src/([0-9A-F]{8})\.cpp \(matched, /O[12](?: /GR)?, direct callee\) ---$', re.M)


def stack_access(insn):
    """A recognized single-width, non-update memory operation directly relative to r1."""
    match = STACK.fullmatch(insn)
    if not match:
        return None
    op, reg, disp = match.groups()
    if op not in STACK_WIDTH or reg == 'r1' or (reg[0] == 'f') != (op in ('lfs', 'stfs', 'lfd', 'stfd')):
        return None
    offset = int(disp, 16 if '0x' in disp else 10)
    return (op, reg, offset) if -0x8000 <= offset <= 0x7fff else None


def stack_relations(mine, game, edits):
    """Report repeated displacement relations, not inferred frame layout or variable identities."""
    forward, reverse, widths = defaultdict(set), defaultdict(set), defaultdict(set)
    support = Counter()
    for op, i, stop, j, end in edits:
        # Unequal replacement spans have no reliable one-to-one pairing.
        if op not in ('equal', 'replace') or stop - i != end - j:
            continue
        for x, y in zip(mine[i:stop], game[j:end]):
            a, b = stack_access(x), stack_access(y)
            if not a or not b or a[0] != b[0]:
                continue
            left, right = a[2], b[2]
            forward[left].add(right)
            reverse[right].add(left)
            widths[left, right].add(STACK_WIDTH[a[0]])
            if a[1] == b[1]:  # changes to the data register do not support the relation
                support[left, right] += 1
    candidates = [(n, x, y) for (x, y), n in support.items()
                  if n >= 2 and x != y and len(forward[x]) == len(reverse[y]) == len(widths[x, y]) == 1]
    pairs = [f'yours {x:+#x} | game {y:+#x} ({n} paired {next(iter(widths[x, y]))}-byte accesses)'
             for n, x, y in sorted(candidates, key=lambda item: (-item[0], item[1], item[2]))[:SLOT_LIMIT]]
    return 'Observed r1 stack offsets: ' + '; '.join(pairs) + '. Not variable identities.' if pairs else ''


def mnemonic_inventory(mine, game):
    """Summarize both full listings before truncation; movement alone cancels in the counts."""
    def ops(code):
        words = [insn.split(maxsplit=1)[0] if insn else '' for insn in code]
        return [word if MNEMONIC.fullmatch(word) else '' for word in words]

    def top(counts):
        ranked = sorted(counts.items(), key=lambda item: (-item[1], item[0]))
        shown = ', '.join(f'{word} x{n}' for word, n in ranked[:MNEMONIC_LIMIT])
        if len(ranked) > MNEMONIC_LIMIT:
            shown += f' (+{len(ranked) - MNEMONIC_LIMIT} more types)'
        return shown or 'none'

    left, right = ops(mine), ops(game)
    counts_left = Counter(word for word in left if word)
    counts_right = Counter(word for word in right if word)
    missing, extra = counts_right - counts_left, counts_left - counts_right
    if missing or extra:
        tag = 'Decoded mnemonic inventory' if '' in left or '' in right else 'Mnemonic inventory'
        return f'{tag} (yours vs. game): missing {top(missing)}; extra {top(extra)}. Counts are not equivalence.'
    if left != right and '' not in left and '' not in right:
        return 'Mnemonic order differs with the same counts. This says nothing about operands, targets, or equivalence.'
    return ''


def describe(mine, game, edits, diff_size):
    lines = [stack_relations(mine, game, edits)]
    if diff_size >= MIN_INVENTORY_DIFFS:
        lines.append(mnemonic_inventory(mine, game))
    return [line for line in lines if line]


def direct_links(code):
    """This is a count of decoded unconditional linked branches, not a set of proven C++ callees."""
    return {i: branch[1] for i, insn in enumerate(code)
            if (branch := beta_verifier.direct(insn)) and branch[0] in ('bl', 'bla')}


def _control(insn, game=None):
    op, _, args = insn.partition(' ')
    if op == 'blr':
        return 'return form'
    if op.startswith('b') and op.rstrip('+-').endswith(('ctr', 'ctrl', 'lr', 'lrl')):
        return 'indirect/conditional transfer'
    branch = beta_verifier.direct(insn)
    if branch and branch[0] in ('bl', 'bla'):
        return 'direct link'
    if branch or (_COND.fullmatch(op) and re.fullmatch(r'-?(?:0x[0-9a-f]{1,16}|\d{1,10})', args.split(',')[-1].strip())):
        if game is not None:
            target = branch[1] if branch else int(args.split(',')[-1].strip(), 0) & 0xffffffff
            return ('branch into' if game[0] <= target < game[1] else 'branch outside') + ' printed range'
        return 'immediate branch'
    return ''


def _family(a, b, s):
    if not a or not b:
        return 'length'
    if a.startswith('.') or b.startswith('.'):
        return 'undecoded word; cause unknown'
    left, right = _control(a), _control(b, (s.base, s.base + len(s.game)*4))
    if left or right:
        return '%s vs %s' % (left or 'non-branch', right or 'non-branch')
    if a.split()[0] == b.split()[0]:
        if a.startswith(('stwu r1,', 'stdu r1,')) and a.endswith('(r1)') and b.endswith('(r1)'):
            return 'stack-pointer adjustment'
        if _REG.sub('_', a) == _REG.sub('_', b) and a != b:
            return 'register operands'
        x, y = stack_access(a), stack_access(b)
        return 'r1 displacement' if x and y and x[:2] == y[:2] and x[2] != y[2] else 'operands'
    return 'different mnemonics'


def _brief(insn):
    # A note is illustrative. Don't add unbounded text to a prompt.
    return (insn[:52] + '...' if len(insn) > 55 else insn) or '<no word>'


def frontier(s, visible, edits, diff_size, packet):
    """First *stock-marked* divergence, then the aligned hunk touching that offset.

    Equal alignment keys can still hide a rejected target. Show the verifier's
    evidence first and never interpret a hunk or an equal inventory as a verdict.
    The call anchor is lexical (not a recovered CFG, scope or inline boundary).
    """
    if not s.marks or s.exact:
        return []
    k = s.marks[0]
    mine, game = visible.mine, visible.game   # VMX can be decoded; shadow must see original stock words
    a = mine[k] if k < len(mine) else ''
    b = game[k] if k < len(game) else ''
    evidence = beta_verifier.shadow(s)
    value = harness_feedback.loaded(s.notes.get(k, ''))   # the same load reading another value (#1629): not an operand guess
    lines = ['First stock mismatch +0x%X (%s, %s): yours %s | game %s.' %
             (4*k, s.flags, 'loaded value' if value else _family(a, b, s), _brief(a), _brief(b))]
    if value:
        lines.append("It loads %s; the game's loads %s. Give that load the game's value." % tuple(_brief(v) for v in value))
    lines.append(beta_verifier.reason_note(evidence))
    hunk = next(((i, end, j, stop) for op, i, end, j, stop in edits
                 if op != 'equal' and (i <= k < end or j <= k < stop)), None)
    left, right = direct_links(mine), direct_links(game)
    # A game pointer/table word can itself disassemble as a branch. Do not
    # present it as call evidence when the verifier accepted a candidate zero word.
    marked = set(s.marks)
    right = {i: addr for i, addr in right.items() if i >= len(s.mine) or i in marked
             or s.mine[i] != '.long 0x00000000'}
    i, end, j, stop = hunk or (k, min(k+1, len(mine)), k, min(k+1, len(game)))
    if hunk:
        prior = next((p for p in range(j-1, max(-1, j-65), -1) if p in right), None)
        anchor = ('; preceding retail bl/bla +0x%X -> %08X (listing order)' % (4*prior, right[prior])
                  if prior is not None else '')
        lines.append('Aligned hunk touching this offset: yours +0x%X (%d words), game +0x%X (%d)%s.' %
                     (4*i, end-i, 4*j, stop-j, anchor))
    lhs, rhs = [p for p in left if i <= p < end], [p for p in right if j <= p < stop]
    if len(left) != len(right) or len(lhs) != len(rhs) or k in s.notes:
        sample = ''
        if rhs:
            p = rhs[0]
            address = '%08X' % right[p]
            example = '; see its packet direct-callee example' if address in _CALLEE_EXAMPLE.findall(packet) else ''
            sample = '; retail +0x%X -> %s%s' % (4*p, address, example)
        lines.append('Decoded direct-link residual (bl/bla; counts, not identities): yours/game %d/%d, '
                     'here %d/%d%s. Indirect and undecoded sites excluded.' %
                     (len(left), len(right), len(lhs), len(rhs), sample))
    lines += describe(mine, game, edits, diff_size)
    kept, used = [], 0
    for line in lines:
        if line and used + len(line) + 1 <= DIAGNOSTIC_CHARS:
            kept.append(line)
            used += len(line) + 1
    return kept
