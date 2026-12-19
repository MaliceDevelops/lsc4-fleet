"""Combined beta: what the search loop does when a row stops getting better, and which parts of the C++ repo's
REGALLOC-STUDY.md it shows then (its study of 1,606 near misses that later matched: which source change fixed which kind
of register or order difference).

A stall is STALL_COMPILES compiles and STALL_REPLIES replies, both since the best score last rose and since the last
step: a reply holds up to four sources, so compiles alone would call one reply a stall. Each stall takes the next step,
and a better score starts again from the first:
1. Fleet's own rewordings of the best source (search.preflight, when the agent rewords close misses), and the study's
   sections for the kind of difference left, each group of them once per row.
2. The kinds of change the model's `try:` lines show it has tried, and those it hasn't.
3. A new conversation from the best source, with the experiments and that list. On a big row whose difference isn't register choice alone, the agent's
   effort goes up to max for the rest of the row: the study's own effort policy (its #1711).
Then 1 again, until the budget, or the agent's Stop after stalled tries, ends the row."""
import os
import re
import subprocess
from lsc4fleet.core import config
from lsc4fleet.matching import compile_compare, harness_feedback


STUDY = 'REGALLOC-STUDY.md'   # in the C++ repo; tools_hold.STEER: it steers what the model is told, so it is OK'd too
STALL_COMPILES, STALL_REPLIES = 8, 2
REWORDINGS = 30   # builds of one rewording pass at a stall (about 0.4 s each in the sandbox)
BIG = 150         # instructions: where the study saw a deeper effort pay off (5 big matches against 1 in 3 hours)
MOST = 6000       # characters of the study in one note (the whole file is about 27,000)
LEVELS = ('low', 'medium', 'high', 'xhigh', 'max')
REG = re.compile(r'\b(?:r|f|v|vr|cr)\d+\b')

HEADS = {   # the study's sections, by the start of their headings
    'A': r'A\. ', 'B': r'B\. ', 'C': r'C\. ', 'D': r'D\. ', 'E': r'E\. ', 'F': r'F\. ', 'GH': r'G/H\. ', 'I': r'I\. ',
    'cross': r'Cross-cutting', 'rewrite': r'Rewrite bucket', 'never': r'What never worked', 'attack': r'Suggested order',
    'swapped': r"One instruction's operands", 'store': r'Store out of place', 'load': r'Load / address',
    'calls': r'Calls, branches', 'frame': r'Stack frame', 'exception': r'One exception'}
GROUPS = {   # for each kind of difference: what its first stall shows, then its next one
    'registers': (('A', 'B', 'C', 'D', 'swapped'), ('attack', 'never', 'cross', 'exception')),
    'order': (('E', 'F', 'GH', 'store', 'load', 'calls'), ('attack', 'never', 'cross')),
    'mixed': (('I', 'B', 'E', 'F', 'frame', 'calls'), ('attack', 'cross', 'never')),
    'other': (('rewrite', 'frame', 'calls', 'never'), ('attack', 'cross'))}
KINDS = {'registers': 'register choice alone', 'order': 'instruction order', 'mixed': 'order and registers together',
         'other': 'instructions that differ or are missing'}

FAMILIES = (   # kinds of change, as a `try:` line names them (a guide, not a rule: the model writes those lines)
    ('statement or declaration order', r'\b(order|reorder|mov(e|ed|ing)|swap|before|after|earlier|later|hoist)\b'),
    ('volatile', r'volatile'),
    ('__restrict', r'restrict'),
    ('a const reference to a cast temporary', r'const\s*\w*\s*&|const ref'),
    ('unused int locals', r'\b(unused|dummy|padding)\b'),
    ('types and signedness of locals, fields or a callee', r'\b(unsigned|signed|char|short|long|bool|type|cast|widen|'
                                                           r'narrow|signature|prototype|declar\w*)\b'),
    ('named temporaries, an expression split into steps', r'\b(temp\w*|named?|split|intermediate|step)\b'),
    ('a pointer to a field, address or index arithmetic', r'\b(pointer|address|index|subscript|offset)\b'),
    ('float constants and float evaluation order', r'\b(float|double|fmul\w*|fadd\w*|fsub\w*|constant|literal)\b'),
    ('control flow (if/else, loops, early return, switch)', r'\b(if|else|loop|while|for|goto|switch|ternary|return|'
                                                            r'branch\w*)\b'),
    ('an inline helper or a separate function', r'\b(inline|helper|__forceinline|macro)\b'),
    ('call arguments or global addresses in locals before a call', r'\b(arg\w*|call\w*|global|g_\w+)\b'))


def residual(out):
    """What still differs in a compile, from the words match.py marks: 'registers' (the same instructions but for
    register numbers), 'order' (the same instructions in other places), 'mixed' (the same once register numbers are set
    aside, in other places), 'other' (instructions that differ, or another length), or '' (EXACT, no listing, or only
    values match.py names: loaded_values says those)."""
    rows = [l for l in out.splitlines() if compile_compare.ROW.match(l)]
    if not rows or compile_compare.score(out)[2]:
        return ''
    pairs = [harness_feedback.split_row(l) for l in rows]
    if sum(bool(a) for a, _, _ in pairs) != sum(bool(b) for _, b, _ in pairs):
        return 'other'
    marked = [(a, b) for l, (a, b, why) in zip(rows, pairs) if l.startswith('**') and not why]
    if not marked:
        return ''
    mask = lambda x: REG.sub('_', x)
    if all(mask(a) == mask(b) for a, b in marked):
        return 'registers'
    mine, game = [a for a, _ in marked], [b for _, b in marked]
    if sorted(mine) == sorted(game):
        return 'order'
    return 'mixed' if sorted(map(mask, mine)) == sorted(map(mask, game)) else 'other'


def sections(text):
    """{HEADS key: that section, its heading line included} of the study."""
    out, key = {}, None
    for line in text.splitlines():
        if m := re.match(r'#{2,3} (.*)', line):
            key = next((k for k, p in HEADS.items() if re.match(p, m[1])), None)
            if key:
                out[key] = []
        if key:
            out[key].append(line)
    return {k: '\n'.join(v).strip() for k, v in out.items()}


READ = {}   # (worktree, main's commit) -> the study at it


def study(wt):
    """The study at the newest main fetched into the C++ worktree wt, as holds.current_guide() reads the guide (a batch's
    checkout can be older than the study); the file in wt when wt has no origin/main; '' when neither has one."""
    if not wt:
        return ''
    try:
        head = config.git('rev-parse', 'origin/main', cwd=wt, timeout=60).strip()
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError):
        head = ''
    if (wt, head) not in READ:
        try:
            text = config.git('show', head + ':' + STUDY, cwd=wt, timeout=60) if head else ''
        except (OSError, RuntimeError, ValueError, subprocess.SubprocessError):
            text = ''
        if not head:
            try:
                with open(os.path.join(wt, STUDY), encoding='utf-8') as f:
                    text = f.read()
            except OSError:
                text = ''
        READ.clear()
        READ[wt, head] = text
    return READ[wt, head]


def study_note(text, kind, sent):
    """The study's next group of sections for this kind of difference that this row hasn't been shown, at most MOST
    characters, or ''. sent: the (kind, group) already shown, added to."""
    groups = GROUPS.get(kind, ())
    found = sections(text) if text and groups else {}
    for g, keys in enumerate(groups):
        if (kind, g) in sent:
            continue
        sent.add((kind, g))
        parts, size = [], 0
        for k in keys:
            if k in found and size + len(found[k]) <= MOST:
                parts.append(found[k])
                size += len(found[k])
        if parts:
            return ("What's left is %s. This is what fixed that in the team's past near misses, from the C++ repo's "
                    "%s (a fix with several parts can score worse until all of them are in):\n\n%s"
                    % (KINDS[kind], STUDY, '\n\n'.join(parts)))
    return ''


def tried(ledger):
    """{family: how many of the model's experiments name it}, from the Search ledger ('N. /O2 why: result')."""
    counts = dict.fromkeys((name for name, _ in FAMILIES), 0)
    for entry in ledger:
        why = re.sub(r'^\d+\. (?:/O[12](?: /GR)? )?', '', entry).rpartition(': ')[0].lower()
        if not why or why.startswith(('cpu preflight', 'your best source', 'a rewording by fleet')):
            continue
        for name, pattern in FAMILIES:
            counts[name] += bool(re.search(pattern, why))
    return counts


def families_note(ledger, compiles, replies):
    counts = tried(ledger)
    done = ['%s (%d)' % (k, v) for k, v in sorted(counts.items(), key=lambda kv: -kv[1]) if v]
    left = [k for k, v in counts.items() if not v]
    return ('No better score in the last %d compiles (%d replies). Going by your `try:` lines, your changes so far were: '
            '%s. %s Start the `try:` line with the kind of change you make.'
            % (compiles, replies, '; '.join(done) or 'none named',
               'Not tried yet: %s. Make the next file one of those, not another of the kinds you tried.' % '; '.join(left)
               if left else 'You have tried every kind on this list: combine two that each got closer, or restructure '
                            'the function (another control flow, a helper, another signature).'))


class Ladder:
    """One row's stalls. base: the agent's effort ('' when it sets none); reword: whether it rewords close misses."""
    def __init__(self, wt, base='', reword=False):
        self.wt, self.base, self.reword = wt, base or '', reword
        # mark: (compiles, replies) at the last step; none yet. rose: (s.rose, replies) as last seen. After a restart of
        # the fleet s.rose is below 0 (search.work_row: the streak it had), and the first stall counts that streak in.
        self.step, self.mark, self.rose = 0, (-1 << 30, -1 << 30), (None, 0)
        self.sent, self.steps, self.deep, self.notes = set(), [], False, 0

    def stalled(self, s, replies):
        """(compiles, replies) since the best rose or the last step, when both are past the stall counts; else None."""
        if s.rose != self.rose[0]:   # a better score: the next stall starts from the first step again
            self.rose, self.step = (s.rose, replies), 0
        compiles, quiet = s.runs - max(s.rose, self.mark[0]), replies - max(self.rose[1], self.mark[1])
        return (compiles, quiet) if s.best and compiles >= STALL_COMPILES and quiet >= STALL_REPLIES else None

    def next(self, s, replies):
        """The step to take now (1, 2 or 3) with its counts, or (0, None)."""
        since = self.stalled(s, replies)
        if not since:
            return 0, None
        self.mark, self.step = (s.runs, replies), self.step % 3 + 1
        self.steps.append(self.step)
        return self.step, since

    def study_note(self, out):
        note = study_note(study(self.wt), residual(out), self.sent)
        self.notes += bool(note)
        return note

    def deepen(self, out):
        """At step 3: the effort goes to max for the rest of the row on a big row whose difference isn't register choice
        alone, when the agent sets a lower one. Returns whether it did now."""
        size, kind = compile_compare.aligned(out)[1], residual(out)
        if (not self.deep and self.base in LEVELS[:-1] and size >= BIG and kind and kind != 'registers'):
            self.deep = True
            return True
        return False

    def effort(self):
        return 'max' if self.deep else self.base

    def counts(self):
        return dict(stall_steps=self.steps, study_notes=self.notes, deep_effort=self.deep)
