"""A second way to search for one row's C++ (settings: an agent's `loop`: "search"). harness.py's own loop asks for one
file per reply; this one gets several compiles out of each reply, which pays when compiles are cheap (sandbox.py's open
containers) and the model's replies are what takes the time:

- a reply is one whole file plus up to three variants: JSON edits of that file, each testing another idea;
- every experiment goes into a ledger, so the model sees what it tried and which edits changed nothing;
- older turns are folded into a summary (the ledger, the best source, a different near miss), so prompts stay short;
- when the listings repeat or the score stands still it starts over, by turns from scratch and from the best source;
  in Combined beta a stalled score takes stall_ladder's steps instead (Fleet's rewordings and the C++ repo's
  REGALLOC-STUDY.md, the kinds of change not tried yet, then a new conversation from the best source);
- a row that ends a few instructions short can get local tries (`local_tries`, off by default): compiler barriers between
  its statements, no model call;
- a row no compile can match (harness_feedback.cannot_match: the inside of another function, or a word that is no
  instruction) is not tried.

harness.work() calls work_row() here for such an agent. It takes the same row and returns the same result, writes the
same files and events, and an EXACT is still match.py's verdict alone.

Tests: python -I tests/test_search.py"""
import collections, itertools, json, os, re, subprocess, sys, time
from lsc4fleet.core import config, runner, source_rules
from lsc4fleet.batches import tools_hold
from lsc4fleet.matching import compile_compare, model_calls, seeds, harness, moonshot
from lsc4fleet.matching import (adaptive_budget, beta_variants, beta_verifier, coverage_feedback, cpu_preflight,
                                edit_protocol, experiment_memory, harness_feedback, inverse_draft, one_shot_initial, regional_assembly,
                                stall_ladder, structural_challengers, tricks)

VARIANTS = 4         # sources per reply, the whole file included; 2 from harness.O1_FROM on, where each is also built /O1
KEEP, FOLD = 3, 4    # exchanges kept word for word, and how many are folded away at once (a stable prefix is cheaper)
REPEATS = 4          # this many known listings in a row: start over
STALE = 6            # this many replies in a row without a new listing: the row is done
STRETCH, RISING = 10, 6   # up to 10 compiles past the budget while the best rose within the last 6
CLOSE, LONGEST = 0.8, 5 * 3600   # with the agent's `early_stop`: a row this close keeps its whole budget, and none goes on longer (seconds)
GIVEUP = 100         # with `early_stop`: a row not yet CLOSE stops after this many compiles in all (or early_stop's, if more), rising or not
# local tries per row (the agent's `local_tries`), on sources at most 6 instructions from the game's. Off by default:
# in batches 15-38 the barrier tries ran 6,823 compiles on 203 rows and settled none (a local test of 1,557 earlier: none either).
# Swapping the sides of a commutative operation is no help: cl orders those operands itself (31 swaps of saved near misses
# compiled to the very listing they came from; 456 of them settled none).
LOCAL, GAP = 0, 6

FORMAT = """

Reply format, beyond the one ```cpp block, `symbol:` and `flags:`:
- Add a line `try: <the one idea this file tests>`.
- When you are told variants are welcome, you may add ```variant blocks after it. Each is JSON that edits your cpp block
  and tests a different idea on its own; each old string must occur exactly once in the block:
```variant
{"why": "widen the byte local", "replace": [["char c = str[0];", "int c = str[0];"]]}
```
- Every file and variant is compiled and reported back. Make them different explanations of the mismatch, not the same
  edit in other words. Keep the function's meaning and its symbol in all of them.
- Earlier turns are replaced by a list of your experiments. Don't repeat one that is on it."""

VARIANT = re.compile(r'```(?:variant|json)[ \t]*\n(.*?)```', re.S)


def budget(size, info, passes=2):
    """Compiles a row gets from the model's files: what harness.py's passes add up to, or the agent's `runs`."""
    return info.get('runs') or passes * harness.cap(size)


def most_replies(info, passes=2, rounds=8):
    """Replies a row gets: harness.py's rounds, or with the agent's own `runs` enough to use them (a reply often holds one new file)."""
    return max(passes * rounds, info.get('runs') or 0)


def describe_budget(info, passes=2, rounds=8):
    """The budget in the PR's words (MODEL-TIERS.md asks each PR to state it)."""
    runs = '%d compile runs per row' % info['runs'] if info.get('runs') else (
        '%d compile runs per row up to 100 bytes, %d up to 200, %d above' % tuple(budget(s, info, passes) for s in (100, 200, 201)))
    local = info.get('local_tries', LOCAL)
    if info.get('early_stop'):
        runs += (' (a row below %d%% stops after %d without a better score or %d in all, any row after %d hours)'
                 % (100 * CLOSE, info['early_stop'], max(GIVEUP, info['early_stop']), LONGEST // 3600))
    if info.get('cpu_preflight') is True and runner.boxed():
        runs += (' (and, on a close source, up to %d rewordings before the first reply and %d after the last)'
                 % (cpu_preflight.MAX_BUILDS, cpu_preflight.END_BUILDS))
    beta = config.combined_beta(config.harness_profile(info))
    sources = VARIANTS + (beta_variants.MAX_COMPOSITIONS + 1 if beta else 0)
    cap = adaptive_budget.setting(info)
    return (('%s, plus up to %d more while its score is still rising; up to %d sources per reply '
             'and %d replies per row%s%s%s')
            % (runs, STRETCH, sources, most_replies(info, passes, rounds),
               (' (combined beta: up to two reply compositions and one local alternative after ordinary sources, '
                'all within the row budget; when the best stops rising for %d compiles and %d replies, by turns: '
                'Fleet\'s rewordings of it and the C++ repo\'s REGALLOC-STUDY.md on what is left, the kinds of change '
                'not tried yet, a new conversation from it)' % (stall_ladder.STALL_COMPILES, stall_ladder.STALL_REPLIES))
               if beta else '',
               '; then, for a row at most %d instructions short, up to %d tries '
               'that only add compiler barriers, without the model' % (GAP, local) if local else '',
               ('; for rows of %d bytes and up M12 replaces that stretch with grants of %d compiles, at most %d more in all, each '
                'earned by a material gain or covered call or exit and fresh listings since the last grant'
                % (adaptive_budget.MIN_BYTES, adaptive_budget.GRANT, cap)) if cap else ''))


def hopeless(s, early, secs, before=0):
    """Whether a row stops before its budget is used (`early_stop`): the best is not close and either that many compiles in a
    row brought no better score or it has had GIVEUP compiles (before: those it had before the fleet restarted); or it ran for
    LONGEST. A close row's next gain is often the match itself, so it goes on.
    GIVEUP, from batches 15-38 (2,409 rows at 200 compiles): a row still below 80% lined up after 100 compiles matched 8 times
    in the end, while those rows took 15% of all compiles. Scores creep up a word at a time, so the streak rule alone seldom
    stopped them: 221 of the 279 rows that ended below half matched ran ~185 compiles."""
    if not early:
        return False
    if secs >= LONGEST:
        return True
    return not (s.best and max(near(s.best.out)) >= CLOSE) and (s.runs - s.rose >= early or s.runs + before >= max(GIVEUP, early))


def near(out):
    """The shares of a compile's instructions that are equal: lined up, and by position."""
    (a, at, _), (eq, tot, _) = compile_compare.aligned(out), compile_compare.score(out)
    return a / at if at else 0, eq / tot if tot else 0


def refused(src):
    """Why src is never compiled, in words for the model, or ''. harness.py's own rules: every source here passes them."""
    if source_rules.banned(src):
        return ('Inline asm, naked functions, __emit, __gregister_get/set, #pragma optimize, __pragma, _Pragma, ##, \\u or \\U escapes, '
                'trigraphs and %: are not allowed.')
    if not source_rules.includes_ok(src):
        return ('Only plain #include <name.h>, "common.h", "<ADDRESS>.cpp" or "structs/<folder>/<name>.h" lines are allowed, no other '
                'path, no #import, and each # line starts with # and its directive at the very start of the line.')
    return ''


def candidates(reply, limit):
    """([(source, why)], symbol, flags, what was wrong) from a reply. Variants are only ever text edits."""
    src, sym, flags = harness.parse_reply(reply)
    if not src or not sym:
        return [], sym, flags, ['I need one ```cpp block and a `symbol:` line.']
    m = re.search(r'^\W*try:\s*(.+)', VARIANT.sub('', reply), re.M | re.I)
    out, wrong = [(src, m.group(1).strip()[:160] if m else '')], []
    for k, block in enumerate(VARIANT.findall(reply)[:limit - 1], 1):
        try:
            v = json.loads(block)
            text = src
            for old, new in v['replace']:
                if text.count(old) != 1:
                    raise ValueError('"%s" occurs %d times in the file, not once' % (old[:60], text.count(old)))
                text = text.replace(old, new)
            if text == src:
                raise ValueError('it changes nothing')
            out.append((text, ' '.join(str(v.get('why') or 'variant %d' % k).split())[:160]))
        except (ValueError, KeyError, TypeError, AttributeError, RecursionError) as e:
            wrong.append('Variant %d was not used: %s' % (k, str(e)[:160]))
    wrong += dict.fromkeys(filter(None, (refused(s) for s, _ in out)))
    return [(s, w) for s, w in out if not refused(s)], sym, flags, wrong


PPC_ADD = re.compile(r'(add\.?) (r(?:[12]?\d|3[01])), (r(?:[12]?\d|3[01])), (r(?:[12]?\d|3[01]))')


def primitive_kind(out, sym, flags):
    """Route a near miss from measured, same-parent evidence only; this cannot rank or accept it."""
    verdict = compile_compare.score(out)
    s = compile_compare.beta_verifier.listing(out, verdict)
    if not s or (s.symbol, s.flags) != (sym, flags) or s.exact or not s.marks or len(s.mine) != len(s.game):
        return ''
    a, at, _ = compile_compare.aligned(out)
    if not 0 < at - a <= GAP:
        return ''
    # The entire instruction stream must have the same mnemonic at every position, and a terminal blr.
    # A positional pairing is not evidence of a local relationship across a control-flow boundary.
    if (s.mine[-1] != 'blr' or s.game[-1] != 'blr' or
            any(x.partition(' ')[0] != y.partition(' ')[0] or x.startswith(('.', 'b'))
                for x, y in zip(s.mine[:-1], s.game[:-1]))):
        return ''
    for i in s.marks:
        l, r = PPC_ADD.fullmatch(s.mine[i]), PPC_ADD.fullmatch(s.game[i])
        if (l and r and l.groups()[:2] == r.groups()[:2] and l[3] != l[4] and
                (l[3], l[4]) == (r[4], r[3])):
            return 'unsigned-add-shift'
    # M09: require a consistent one-to-one temporary register change across the whole
    # straight-line listing, with at least two changed instructions. Keep r0 through r3 and r13 fixed.
    if moonshot.enabled('LSC4_FOCUSED_VARIANTS') and len(s.marks) >= 2:
        reg = re.compile(r'\br(?:[4-9]|1[0-2]|1[4-9]|2[0-9]|3[01])\b')
        forward, reverse = {}, {}
        for left, right in zip(s.mine, s.game):
            if reg.split(left) != reg.split(right):
                break
            pairs = zip(reg.findall(left), reg.findall(right))
            if any(forward.setdefault(x, y) != y or reverse.setdefault(y, x) != x for x, y in pairs):
                break
        else:
            if any(x != y for x, y in forward.items()):
                return 'register-lifetime'
    # Strong conservative stack signal: only simple r1 loads/stores differ, same opcode and data
    # register. Skip SP writes and update forms rather than mixing two possibly different frames.
    stack = compile_compare.structural_feedback
    for i in s.marks:
        x, y = stack.stack_access(s.mine[i]), stack.stack_access(s.game[i])
        if not x or not y or x[:2] != y[:2] or x[2] == y[2]:
            return ''
    if any(re.match(r'\S+ r1(?:,|$)', x) or x.partition(' ')[0].endswith(('u', 'ux')) for x in s.mine):
        return ''
    if stack.stack_relations(s.mine, s.game, [('replace', 0, len(s.mine), 0, len(s.game))]):
        return 'declaration-order'
    return ''


def beta_extras(reply, few, ordinary, files, sym, options, veto):
    """Extra (source, reason, family) for this reply. Called *after* ordinary compiles on this reply.

    Only options in the existing row policy may be consulted (no alternate build just for evidence).
    Cached files and the normal per-flag compile accounting in work_row remain authoritative.
    """
    src = harness.parse_reply(reply)[0]
    if not ordinary or src != ordinary[0][0]:  # a legal variant that removed a refusal isn't the reply's base
        return
    seen = {s.strip() for s, _ in ordinary}
    if few >= 3:
        axes = []
        for m in itertools.islice(VARIANT.finditer(reply), few - 1):
            block = m.group(1)
            try:
                axes.append(json.loads(block) if len(block) <= 32 * 1024 else None)
            except (ValueError, RecursionError):
                axes.append(None)  # preserve variant indices without interpreting a malformed axis
        for text, why in beta_variants.compositions(src, axes, veto=veto):
            if text.strip() not in seen:
                seen.add(text.strip())
                yield text, why, 'composition'
    for option in options:
        kind = primitive_kind(files.get((src.strip(), sym, option), ''), sym, option)
        kinds = ('lifetime', 'typed-init') if kind == 'register-lifetime' else ((kind,) if kind else ())
        for op in kinds:
            for text, why in beta_variants.primitive_variants(src, kind=op, veto=veto):
                if text.strip() not in seen:
                    yield text, why, 'primitive'
                    return


Trial = collections.namedtuple('Trial', 'n rank src sym flags why out base')   # base: the file it was a variant of


def gap(out):
    """How many instructions a compile is from the game's, lined up."""
    a, at, _ = compile_compare.aligned(out)
    return at - a


class Search:
    """What was tried on one row: every file and listing seen, the best overall and since the last restart, the ledger."""
    def __init__(s, files, frontier=False, coverage=None, memory=None, challengers=None):
        s.frontier, s.coverage, s.memory = frontier, coverage, memory
        s.files, s.listings = files, {}   # (source, symbol, flags) -> match.py's output; listing id -> its first run
        s.best = s.local = None
        s.near, s.ledger = [], []
        s.runs = s.rose = s.flat = s.repeats = s.restarts = 0
        s.cov_80 = None
        use_challengers = structural_challengers.enabled() if challengers is None else bool(challengers)
        s.challengers = structural_challengers.ChallengerPool() if use_challengers else None

    def _ref_rank(s, base, sym, flags, prev_best):
        if base:
            b_key = (base.strip(), sym, flags)
            if b_key in s.files:
                return compile_compare.rank(s.files[b_key])
            for (b_src, _, _), b_out in s.files.items():
                if b_src == base.strip():
                    return compile_compare.rank(b_out)
        return prev_best

    def add(s, src, sym, flags, why, out, base=None, counts=True, record_memory=None):
        """Record one compile; returns (trial, the run that gave the same listing before)."""
        s.files[src.strip(), sym, flags] = out
        prev_best = s.best.rank if s.best else 0.0
        ref_rank = s._ref_rank(base, sym, flags, prev_best) if s.memory else prev_best
        s.runs += counts
        t = Trial(s.runs, compile_compare.rank(out), src, sym, flags, why or 'no reason given', out, base)
        key = harness_feedback.fingerprint([l for l in out.splitlines() if compile_compare.ROW.match(l)])
        s.flat += 1
        if not key:
            s.ledger.append('%d. %s: no listing (%s)' % (t.n, t.why, next(
                (l.strip()[-90:] for l in out.splitlines() if 'error' in l or 'no function' in l), 'did not compile')))
            if s.memory and (counts if record_memory is None else record_memory):
                s.memory.record(src=src, sym=sym, flags=flags, why=why, out=out, rank=t.rank,
                                score_delta=t.rank - ref_rank, best_delta=t.rank - prev_best,
                                listing_fp='', same_in_visit=False, base_src=base)
            return t, None
        first = s.listings.setdefault(key, t.n)
        same = first if first != t.n else None
        s.repeats = s.repeats + 1 if same is not None else 0
        if not s.best or t.rank > s.best.rank:
            s.best, s.rose = t, s.runs
        if not s.local or t.rank > s.local.rank:
            s.local, s.flat = t, 0
        if same is None:
            s.near = sorted(s.near + [t], key=lambda x: -x.rank)[:5]
            if s.challengers is not None:
                s.challengers.observe(t, s.best)
        s.ledger.append('%d. %s %s: %s' % (t.n, flags, t.why, 'same listing as %d' % same if same is not None else s.short(t)))
        if s.memory and (counts if record_memory is None else record_memory):
            s.memory.record(src=src, sym=sym, flags=flags, why=why, out=out, rank=t.rank,
                            score_delta=t.rank - ref_rank, best_delta=t.rank - prev_best,
                            listing_fp=key, same_in_visit=same is not None, base_src=base)
        return t, same

    @staticmethod
    def short(t):
        a, at, _ = compile_compare.aligned(t.out)
        return 'EXACT' if compile_compare.score(t.out)[2] else '%d of %d lined up' % (a, at)

    def summary(s, fresh=False):
        out = ['Your experiments on this function so far:'] + s.ledger[-24:]
        if s.best and not fresh:
            t = s.local or s.best
            out.append(shown(t, 'The best of this attempt' if t is not s.best else 'The best so far',
                             s.frontier, coverage=s.coverage))
            if s.challengers is not None:
                for x in s.challengers.alternatives():
                    if x is not t:
                        out.append('A structurally distinct alternative, run %d (%s; %s): %s' % (
                            x.n, x.why, structural_challengers.describe_signature(x.out),
                            '; '.join(compile_compare.aligned(x.out)[2][:6])))
            else:
                other = next((x for x in s.near if x is not t and
                              compile_compare.aligned(x.out)[2] != compile_compare.aligned(t.out)[2]), None)
                if other:
                    out.append('A different near miss, run %d (%s): %s' % (
                        other.n, other.why, '; '.join(compile_compare.aligned(other.out)[2][:6])))
        if fresh:
            out.append('None of these worked. Start again from the game\'s listing with a different structure: other types, '
                       'an inline helper, another signature or control flow.')
        return '\n'.join(out)


def shown(t, title, frontier=False, packet='', coverage=None):
    return '%s is run %d (%s):\n```cpp\n%s\n```\nsymbol: %s\nflags: %s\n%s' % (
        title, t.n, t.why, t.src.strip(), t.sym, t.flags,
        compile_compare.feedback(t.out, packet, frontier=frontier, coverage=coverage))


class Talk:
    """The conversation that is sent. log keeps every message for state/<worker>/harness/<ADDR>.json."""
    def __init__(t, system, packet):
        t.system, t.packet, t.head, t.tail = {'role': 'system', 'content': system}, packet, packet, []
        t.log = [t.system]
        t.full_feedback = None  # only the last retained user turn, and never a compact reference

    def messages(t, note):
        msgs = [t.system, {'role': 'user', 'content': t.head}, *t.tail]
        msgs[-1] = dict(msgs[-1], content=msgs[-1]['content'] + note)
        if t.tail:   # sent again as it was: the provider's prefix cache holds
            t.tail[-1] = msgs[-1]
        else:
            t.head = msgs[-1]['content']
        t.log.append(msgs[-1])
        return msgs

    def comparison(t, trial, packet, frontier, beta, coverage=None):
        """Only refer to a byte-identical disassembly already in an immediately preceding full turn."""
        full = compile_compare.feedback(trial.out, packet, frontier=frontier, coverage=coverage)
        score = compile_compare.score(trial.out)
        if not beta or not score[1] or score[2]:
            return full, None
        # Require the very same raw result as well as the scrubbed text, so even changes outside
        # feedback's own display limits cannot be mistaken for repeats.
        key = (trial.sym, trial.flags, trial.out, score, full)
        anchor = (key, trial.n)
        # Folding removes FOLD complete exchanges from the left. Don't let the full and short
        # pair straddle that boundary, now or on a later fold. Last user turn only: no chains.
        if (not t.tail or len(t.tail) // 2 % FOLD == 0 or t.full_feedback is None
                or t.full_feedback[0] != key or full not in t.tail[-1]['content']):
            return full, anchor
        if sum(row.startswith('** ') and bool(compile_compare.ROW.match(row)) for row in trial.out.splitlines()) < 5:
            return full, anchor
        lines = full.splitlines()
        # Header is three lines now: "Lined up: ...", match.py's SUMMARY line, then "Differences:".
        if (len(lines) < 4 or not lines[0].startswith('Lined up: ')
                or not compile_compare.SUMMARY.search(lines[1]) or lines[2] != 'Differences:'):
            return full, anchor
        lead = next((line for line in lines[3:] if line.startswith('First stock mismatch ')), None)
        if lead is None:
            return full, anchor
        compact = ('\n'.join((lines[0], lines[1], lead)) +
                   '\nSame disassembly feedback as run %d; see its full comparison in the previous feedback.' %
                   t.full_feedback[1])
        return (compact, None) if len(full.encode('utf-8')) - len(compact.encode('utf-8')) >= 128 else (full, anchor)

    def add(t, reply, note, search, *, full_feedback=None):
        t.log.append({'role': 'assistant', 'content': reply})
        t.tail += [t.log[-1], {'role': 'user', 'content': note}]
        t.full_feedback = full_feedback
        if len(t.tail) >= 2 * (KEEP + FOLD):
            t.head = t.packet + '\n\n' + search.summary()
            del t.tail[:2 * FOLD]

    def restart(t, reply, search, seeded):
        t.log.append({'role': 'assistant', 'content': reply})
        t.tail = []
        t.full_feedback = None
        t.head = t.packet + '\n\n' + search.summary(fresh=not seeded)


SECTIONS = (('stack frame', lambda d: '(r1)' in d), ('branches', lambda d: re.search(r'`b\w* ', d)),
            ('floats and vectors', lambda d: re.search(r'`(f|lf|stf|v)\w+', d)), ('extra or missing', lambda d: 'extra in' in d or 'missing from' in d),
            ('register choice', lambda d: 'yours `' in d), ('operand order', lambda d: 'yours `' in d))


def tips(guide, out, told, limit=900):
    """The guide's lines closest to what still differs, each given once: it is long, and the model gets it only at the start."""
    diff = compile_compare.aligned(out)[2]
    ops = {w.rstrip('.') for l in diff for w in re.findall(r'`([a-z][\w.]*)', l)}
    wanted = {name for name, test in SECTIONS if any(test(l) for l in diff)}
    section, ranked = '', []
    for k, l in enumerate(guide.splitlines()):
        if l.startswith('## '):
            section = l.lower()
        elif l.startswith('- ') and l not in told:
            hits = len(ops & set(re.findall(r'[a-z][a-z0-9]+', l.lower())))
            if hits:
                ranked.append((-4 * hits - 2 * any(w in section for w in wanted), k, l))
    got = []
    for _, _, l in sorted(ranked):
        if len(l) <= limit and len(got) < 4:
            got.append(l)
            limit -= len(l)
    told.update(got)
    return '\nFrom the guide, closest to these differences:\n' + '\n'.join(got) if got else ''


def barriers(src, out):
    """(source, what changed): src with a compiler barrier between two statements, then between two pairs of them. Only
    whole statements at the same place in a block are parted; nothing is moved, so the code means what it did."""
    lines = src.splitlines()
    places = []
    for i in range(1, len(lines)):
        last, line = lines[i - 1].partition('//')[0].strip(), lines[i].partition('//')[0]
        if (not last.endswith(';') or not line.rstrip().endswith(';') or not re.match(r'[ \t]+(?:\*|\w|\+\+|--)', line)
                or not re.search(r'=|->|\[|\breturn\b', line)
                or re.match(r'\s*(?:case|else|default|break|for|switch|if|while|do|extern|typedef|struct)\b', line)
                or re.search(r'\b(?:break|return|throw|goto|continue)\b', last) or 'Barrier(' in last + line
                or (i > 1 and re.match(r'\s*(?:\}\s*)?(?:for|while|else|if|do)\b', lines[i - 2]) and '{' not in lines[i - 2])):
            continue
        places.append(i)
    body = next((i for i, l in enumerate(lines) if l.strip() and not l.lstrip().startswith('//')), 0)   # below the first comment

    def put(op, at):
        new = list(lines)
        for i in sorted(at, reverse=True):
            new.insert(i, re.match(r'\s*', lines[i]).group() + op + '();')
        if not re.search(r'\bvoid\s+%s\s*\(' % op, src):
            new.insert(body, 'extern "C" void %s();' % op)
        return '\n'.join(new) + '\n', '%s() before line%s %s' % (op, 's' * (len(at) > 1), ' and '.join(str(i + 1) for i in at))
    for op in ('_ReadWriteBarrier', '_WriteBarrier', '_ReadBarrier'):
        for i in reversed(places):
            yield put(op, [i])
    if gap(out) > 1:
        for a, b in itertools.islice(itertools.combinations(places[::-1], 2), 12):
            yield put('_ReadWriteBarrier', [b, a])


def local_tries(args, addr, s, limit):
    """Barriers in the row's closest sources, until one is EXACT: the trial, or None. A barrier often settles the last
    swapped load or store, and costs a compile, not a reply."""
    near = [t for t in ([s.best] if s.best and s.best not in s.near else []) + s.near if compile_compare.score(t.out)[1] and 0 < gap(t.out) <= GAP]
    tries = [((b, why), t) for t in near[:3] for b, why in barriers(t.src, t.out)]
    done = 0
    for (src, why), t in tries:
        if done >= limit:
            break
        if (src.strip(), t.sym, t.flags) in s.files:
            continue
        done += 1
        new, _ = s.add(src, t.sym, t.flags, 'run %d with %s' % (t.n, why), compile_compare.compile_text(args.wt, src, addr, t.sym, t.flags), base=t.src)
        if compile_compare.score(new.out)[2]:
            return done, new
    return done, None


def write(path, text):
    with open(path, 'w', encoding='utf-8') as f:
        f.write(text)


def borrowed(wt, src):
    """cpu_preflight.forms() of the lines in wt's matched files that name a global or callee src declares, or {}."""
    addrs = cpu_preflight.declared(src)
    if not addrs:
        return {}
    try:
        text = config.git('grep', '-h', '-i', '-I', '--no-color', '-F', *('-e' + a for a in addrs), '--', 'src/*.cpp',
                          cwd=wt, timeout=60)
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError):   # (git grep finding none exits 1)
        return {}
    return cpu_preflight.forms(text)


def preflight(args, row, best, files, most=cpu_preflight.MAX_BUILDS):
    """Try the C++ repo's rewordings on a comparable close miss, up to most of them, without spending the model's compile
    budget: (best, whether any was tried, tries, builds). Both loops run it before the first reply and after the last.
    files: what the row has compiled, which isn't built again: a second pass on one source goes on from the first."""
    n, addr, _, _ = row
    _, src, sym, flags, out = best
    eq, tot, exact = compile_compare.score(out)
    summary = compile_compare.SUMMARY.search(out)
    if (not src or not sym or not tools_hold.FLAGS.fullmatch(flags or '') or not tot or exact or
            not summary or summary[3] != summary[4] or
            (max(near(out)) < CLOSE and not (tot - eq <= 8 and max(near(out)) >= .70)) or not runner.boxed()):
        return best, False, 0, 0
    attempts = builds = 0
    try:
        tries = list(cpu_preflight.candidates(src, sym, borrowed(args.wt, src), addr))
    except Exception:   # this optional pass cannot take over the stock loop (none in the C++ repo's 36,330 files)
        tries = []
    for variant, name in tries:
        if attempts >= most:
            break
        key = variant.strip(), sym, flags
        if key in files or refused(variant) or compile_compare.team_refused(args.wt, variant, addr):
            continue
        if attempts == 0:
            model_calls.log_event(args, 'cpu_preflight_start', addr, n, best=best)
        attempts += 1
        model_calls.log_event(args, 'cpu_preflight_attempt', addr, n, best=best)
        try:
            result = compile_compare.compile_bytes(args.wt, addr + '.cpp', variant.encode('utf-8'),
                                                   sym, flags, require_sandbox=True)
        except (OSError, RuntimeError):
            break  # this optional pass cannot take over the stock loop
        built = isinstance(result, compile_compare.Run)
        if built:
            builds += 1
            files[key] = result
            rank = compile_compare.rank(result)
            if rank > best[0]:
                best = rank, variant, sym, flags, result
        model_calls.log_event(args, 'cpu_preflight_result', addr, n, out=result, best=best, flags=flags,
                              builds=int(built), local=name)
        if compile_compare.score(result)[2]:
            break
    return best, bool(attempts), attempts, builds


def work_row(args, guide, matched, row):
    """One row from start to end: the same result as harness.work_row()."""
    info = moonshot.trial(harness.BACKENDS.get(args.worker, {}), row[1], row[2])
    profile = config.harness_profile(info)
    beta = config.combined_beta(profile)
    cov = coverage_feedback.enabled(info, args)
    mem = experiment_memory.enabled(info, args)
    challengers = structural_challengers.enabled(info, args)
    with (beta_verifier.row_scope(beta), coverage_feedback.row_scope(cov),
          structural_challengers.row_scope(challengers), experiment_memory.row_scope(mem)):
        return _work_row(args, guide, matched, row, info, profile, beta, cov, challengers, mem)


def _work_row(args, guide, matched, row, info, profile, beta, cov=False, challengers=None, mem=False):
    n, addr, size, hint = row
    d = '%s/%s/harness' % (harness.STATE_DIR, args.worker)
    done = '%s/%s.exact.json' % (d, addr)
    note = getattr(args, 'note', '')   # the fleet's: a review comment that holds this row in its PR (harness.work_row)
    if os.path.exists(done) and not note:   # matched by an earlier run that was stopped before it committed
        with open(done, encoding='utf-8') as f:
            r = json.load(f)
        if not refused(r['src']) and not compile_compare.team_refused(args.wt, r['src'], addr):
            return r
    os.makedirs(d, exist_ok=True)
    usage, t0, files = [0, 0], time.time(), {}
    frontier = profile in config.FRONTIER_PROFILES
    hints = tricks.Hints(frontier)
    seen = {'src': files}
    limit, most = budget(size, info, args.passes), most_replies(info, args.passes, args.rounds)
    used = min(getattr(args, 'used', 0), limit)   # compiles before a restart count, including for the optional sibling
    pin = getattr(args, 'row_pin', None)
    carry = getattr(args, 'carry', None) or {}   # fleet.history: what it had before a restart
    # The sibling probe is the same compile every time: one that ran before a restart is in `used` (fleet.history), and
    # isn't run or charged again.
    sibling = ({'sibling_row': (size, pin)} if beta and pin and used < limit and most > carry.get('replies', 0)
               and not carry.get('sibling_probes') else {})
    if sibling:
        seen['sibling_budget'] = min(3, limit - used)
    best = seeds.seed(args, addr, seen, **sibling) if args.seed else (-1.0, None, None, None, '')
    sibling_runs = seen.get('sibling_probes', 0)
    s = Search(files, frontier, cov, challengers=challengers)
    seed = best
    start, probes, told = best[0], len(files) - sibling_runs, set()
    extras_built = {'composition': 0, 'primitive': 0}
    prior = getattr(args, 'prior', None) or {}
    cpu_started = carry.get('cpu_preflight_started', False)
    cpu_attempts, cpu_builds = carry.get('cpu_preflight_attempts', 0), carry.get('cpu_preflight_builds', 0)
    assignment = {'trial_group': info['trial_group']} if 'trial_group' in info else {}
    model_calls.log_event(args, 'start', addr, n, best=best, out=best[4], **assignment,   # (the portal's counts go on from carried)
                          **({'carried': [getattr(args, 'used', 0), carry.get('replies', 0)]} if carry else {}))
    if sibling_runs:
        model_calls.log_event(args, 'sibling_probe', addr, n, best=best, builds=sibling_runs)
    # a big `runs` buys more fresh starts, not longer stuck ones, and more of them before the row counts as done
    stale = max(STALE, limit // 15)
    stall, per = max(5, min(limit, 30) // 3), 2 if int(addr, 16) >= harness.O1_FROM else VARIANTS
    # The restart floor must not turn a fresh one-build focused trial into a multi-build trial.
    floor = min(per, limit) if beta and moonshot.enabled('LSC4_FOCUSED_VARIANTS') else per
    limit, early = max(limit - used, floor), False
    replies = quiet = blank = visit_replies = 0
    if carry:   # a restart goes on where the row was: replies, streak without a better score (s.runs - s.rose), time
        replies, t0 = carry.get('replies', 0), t0 - carry.get('secs', 0)
    hardest = -4   # the last reply that was asked for at the highest effort
    # Combined beta: a stalled score takes stall_ladder's steps, and the effort stays as set (max only on a big row
    # that stalled with more than register choice left) instead of max every fourth reply on any close row
    ladder = stall_ladder.Ladder(args.wt, info.get('effort') or '', info.get('cpu_preflight') is True and not note) \
        if beta else None
    exact, talk, skipped, rust_chars, packet = inverse_draft.settled(best[4], best[1]), None, '', 0, ''
    if not exact:
        packet, skipped, rust_chars = harness.profile_packet(
            args.wt, row, matched, getattr(args, 'row_pin', None), profile)
        if (info.get('cpu_preflight') is True and not skipped and not note and not cpu_started
                and not prior.get('cpu_preflight_started') and not used and not replies):
            best, cpu_started, cpu_attempts, cpu_builds = preflight(args, row, best, files)
            exact = inverse_draft.settled(best[4], best[1])
        packet = re.sub(r' Base budget per pass: \d+ compiles\.', '', packet)
    memory = experiment_memory.RowMemory(harness.STATE_DIR, args.wt, addr, size, packet_text=packet, row_pin=pin) \
        if mem and not exact and not skipped else None
    s.memory = memory
    if best[1]:
        improved = best is not seed
        s.add(best[1], best[2], best[3], 'CPU preflight' if improved else 'your best source from before',
              best[4], base=seed[1] if improved else None, counts=False, record_memory=improved)
    # Ordinary historical seed recompiles retain baseline treatment. The opt-in speculative sibling is
    # NOT a free seed or an excuse to enter the rising-score stretch; charge its actual build exactly once.
    s.runs += sibling_runs
    if carry:
        s.rose = -carry.get('flat', 0)
    # M14 (opt-in): the listing translated to C++ that compiles, so the model starts from a whole file instead of none
    draft_stats, drafted = {}, None
    if (not exact and not skipped and inverse_draft.enabled(info)
            and inverse_draft.eligible(size, best, carry or used, note, replies)):
        drafted, draft_stats = inverse_draft.start(args, addr, packet, s, limit)
        if drafted is not None and drafted is s.best:
            best = (drafted.rank, drafted.src, drafted.sym, drafted.flags, drafted.out)
            write('%s/%s.cpp' % (d, addr), drafted.src)
        else:
            drafted = None
        model_calls.log_event(args, 'inverse_draft', addr, n, best=best, out=drafted.out if drafted else '',
                              builds=draft_stats['inverse_draft_builds'],
                              **{k: v for k, v in draft_stats.items() if k != 'inverse_draft_builds'})
    # M12 (opt-in; None leaves the stretch above as it always was): after the CPU preflight, so its gains aren't the plan's
    plan = adaptive_budget.plan_for(info, args, size, budget(size, info, args.passes), per, best[0] if best[1] else None, LONGEST)
    if plan:
        limit = min(limit, plan.base)
    regional_stats = {}
    one_shot_active, one_shot_target, one_shot_prompt_chars = False, None, 0
    one_shot_retries, one_shot_retry_prompt_chars, first_compile = 0, None, None
    pending_retry, one_shot_fallback, failed_build_rounds = False, False, 0
    if not exact:
        fruitless = memory.fruitless_note() if memory else ''
        regional = (not skipped and not drafted and regional_assembly.enabled(info, args)
                    and not (carry or prior or used or replies or sibling_runs or cpu_started))
        one_shot_cold = (not regional and one_shot_initial.enabled(info, args)
                         and one_shot_initial.eligible(size, best=best[1], carry=carry, prior=prior, used=used,
                                                       replies=replies, seeds=sibling_runs,
                                                       cpu_started=cpu_started, note=note))
        if one_shot_cold:
            one_shot_target = one_shot_initial.target_from_packet(packet, addr, size)
            built = one_shot_initial.first_prompt(one_shot_target, hint) if one_shot_target else None
            if built is not None:
                one_shot_active = True
                one_shot_prompt_chars = len(built.system) + len(built.user)
                talk = Talk(built.system, built.user + fruitless)
        if talk is None:
            talk = Talk(harness.RULES + guide + FORMAT, packet + note + seen.get('attempts', '') + fruitless)
        if s.best:
            talk.head += '\n\n' + shown(s.best, 'Your best source so far', frontier, packet, coverage=cov)
        if s.best and inverse_draft.mechanical(s.best.src):
            talk.head += inverse_draft.NOTE
        if regional:
            best, exact, replies, regional_stats = regional_assembly.run(
                args, row, info, packet, guide, s, talk, best, files, usage,
                limit=limit, most=most, replies=replies, used=used, t0=t0,
                frontier=frontier, cov=cov, note=note, out_dir=d,
                seen_attempts=seen.get('attempts', ''))
    # M05: None unless the row opted in. A one-shot (cold start) row keeps its own protocol, so it never edits.
    proto = None if one_shot_active else edit_protocol.session(info, candidates, refused)
    while not exact and not skipped and replies < most and quiet < stale and blank < 3:
        if early := hopeless(s, info.get('early_stop'), time.time() - t0, used):
            break
        if plan:   # M12: what is added past the budget is earned by progress, and bounded (adaptive_budget.py)
            left = plan.left(s.runs, limit, carried=getattr(args, 'used', 0), side=probes + cpu_builds, replies=replies, most=most,
                             secs=time.time() - t0)
            if left <= 0:
                break
        else:
            if s.runs >= limit and not (s.runs < limit + STRETCH and s.runs - s.rose < RISING and s.rose):
                break
            left = max(limit, min(s.rose + RISING, limit + STRETCH)) - s.runs
        retry_this = False
        if one_shot_active and pending_retry:
            built = one_shot_initial.retry_prompt(one_shot_target, best if best[1] else None, hint)
            previous_log = talk.log if talk else []
            talk = Talk(built.system, built.user)
            talk.log = previous_log + [talk.system]
            one_shot_retries += 1
            one_shot_retry_prompt_chars = len(built.system) + len(built.user)
            pending_retry, retry_this = False, True
        # the first real comparison comes before any variant; a one-shot retry is single-file too
        few = 1 if blank or not s.best or retry_this else min(per, left)
        before, effort = usage[0], {}
        if info.get('effort'):   # think hardest about a near miss, at most every fourth reply; least after a reply without a file
            close = s.best and compile_compare.score(s.best.out)[1] and gap(s.best.out) <= 3
            effort = dict(effort='low' if blank else ladder.effort() if ladder else
                          'max' if close and replies - hardest >= 4 else info['effort'])
            hardest = replies if effort['effort'] == 'max' else hardest
        routed, challenger_note = None, ''
        if s.challengers is not None and not retry_this:
            routed = s.challengers.select(visit_replies + 1)
            if routed is not None:
                pre_best_rank = s.best.rank if s.best else -1.0
                pre_group_rank = routed.trial.rank
                challenger_note = '\n\n' + structural_challengers.routing_note(
                    routed, visit_replies + 1, s.best,
                    lambda tr, title: shown(tr, title, frontier, packet, coverage=cov))
        # M05: edit-only replies, once there is a valid baseline; never on a challenger turn or a one-shot retry
        edit_ask = proto.offer(s, few, usage, hold=retry_this or routed is not None) if proto else ''
        messages = talk.messages(('' if retry_this else hints.before_reply(addr, best))
                                 + challenger_note + '\n\n%d compiles left. %s' % (left, edit_ask or (
            'Send one complete file, no variants.' if few == 1 else
            'Send a complete file; up to %d variants are welcome.' % (few - 1))))
        prior_variants = getattr(model_calls.CALLER, 'variants', None)
        model_calls.CALLER.variants = max(0, few - 1)   # 0: single file; >0: variants welcome
        try:
            reply = model_calls.ask(args.worker, messages, usage, **effort)
        finally:
            model_calls.CALLER.variants = prior_variants
        visit_replies += 1
        replies += 1
        tried, sym, flags, notes = proto.candidates(reply, few, usage) if proto else candidates(reply, few)
        new, fresh, top, round_avoided = 0, 0, None, 0
        turn_trials = []
        options = [flags, '/O1'] if flags == '/O2' and int(addr, 16) >= harness.O1_FROM else [flags]

        def sources():
            for src, why in tried:
                yield src, why, ''
            if beta and tried and new < left:
                veto = lambda x: compile_compare.team_refused(args.wt, x, addr) or source_rules.repo_reach(args.wt, x)
                yield from beta_extras(reply, few, tried, files, sym, options, veto)

        for k, (src, why, family) in enumerate(sources()):
            if family and new >= left:
                break
            for option in options:
                # an automatic proposal is charged as a compile, but it isn't the model's: its repeat and stall streaks
                # don't move for it (a known listing from one would restart the talk and blame the model)
                streaks = s.flat, s.repeats
                if (src.strip(), sym, option) in files:
                    if not family:  # a skipped automatic proposal isn't a repeated model idea
                        notes.append('`%s` is a file you sent before; it was not compiled again.' % (why or 'the file'))
                        s.flat, s.repeats = s.flat + 1, s.repeats + 1
                    continue
                if new >= left:
                    break
                parent = (proto and proto.parent) or (tried[0][0] if k else None)   # an edit's base is the source it was offered
                cached = memory.lookup_failed(src, sym, option) if memory else None
                if cached is not None:
                    round_avoided += 1
                    t, same = s.add(src, sym, option, why, cached, base=parent,
                                    counts=False, record_memory=False)
                    if family:
                        s.flat, s.repeats = streaks
                    else:
                        if same is None:
                            s.repeats += 1
                        notes.append('`%s` matched a previously failed source with identical pins; not compiled again.'
                                     % (why or 'the file'))
                    if s.best is t and t.rank > best[0]:
                        best = (t.rank, src, sym, option, t.out)
                        write('%s/%s.cpp' % (d, addr), src)
                    if not top or t.rank > top.rank:
                        if top:
                            notes.append('Run %d, %s %s: %s' % (top.n, top.flags, top.why, brief(top)))
                        top = t
                    else:
                        notes.append('Run %d, %s %s: %s' % (
                            t.n, option, t.why, 'same listing as run %d' % same if same is not None else brief(t)))
                    continue
                t, same = s.add(src, sym, option, why, compile_compare.compile_text(args.wt, src, addr, sym, option),
                                base=parent)
                turn_trials.append(t)
                new += 1
                if one_shot_active and first_compile is None and compile_compare.score(t.out)[1]:
                    first_compile = (s.runs, round(time.time() - t0, 4))
                if cov and s.cov_80 is None and compile_compare.score(t.out)[1]:
                    if compile_compare.coverage(t.out).get('covers_80_anchors'):
                        s.cov_80 = (s.runs, round(time.time() - t0, 4))
                if family:
                    extras_built[family] += 1
                    s.flat, s.repeats = 0 if s.local is t else streaks[0], streaks[1]
                fresh += same is None and bool(compile_compare.score(t.out)[1])
                if plan:
                    plan.note(s.runs, t.rank, same is None and bool(compile_compare.score(t.out)[1]), t.out)
                if s.best is t and t.rank > best[0]:
                    best = (t.rank, src, sym, option, t.out)
                    write('%s/%s.cpp' % (d, addr), src)
                if not top or t.rank > top.rank:
                    if top:
                        notes.append('Run %d, %s %s: %s' % (top.n, top.flags, top.why, brief(top)))
                    top = t
                else:
                    notes.append('Run %d, %s %s: %s' % (t.n, option, t.why, 'same listing as run %d' % same if same is not None else brief(t)))
                exact = inverse_draft.settled(t.out, src)
                if exact:
                    if inverse_draft.mechanical(best[1]):   # an EXACT draft ties with its renamed file: keep the latter
                        s.best, best = t, (t.rank, src, sym, option, t.out)
                        write('%s/%s.cpp' % (d, addr), src)
                    break
                if compile_compare.score(t.out)[2]:
                    notes.append(inverse_draft.RENAME)
            if exact:
                break
        if routed is not None:
            s.challengers.record_turn(routed.sig, turn_trials, pre_best_rank, pre_group_rank)
        quiet = 0 if fresh else quiet + 1
        blank = 0 if tried else blank + 1
        full_feedback = None
        if not reply.strip():
            notes = ['Your reply was empty: you ran out of tokens while thinking. Pick one small change and send the file.']
        elif top:
            comparison, full_feedback = talk.comparison(top, packet, frontier, beta, coverage=cov)
            notes.insert(0, 'Run %d, %s %s:\n%s' % (top.n, top.flags, top.why, comparison))
        if beta and top and fresh and not exact:
            # Contrast only an already-built, identical source/symbol under two *observed* flags.
            # A repeated reply gets no repeat note; don't issue a build to fill a missing side.
            notes.append(compile_compare.beta_flag_note(files, top.src, top.sym, top.flags, frontier=frontier))
        key = harness_feedback.fingerprint([l for l in top.out.splitlines() if compile_compare.ROW.match(l)]) if top else ''
        model_calls.log_event(args, 'compile' if new else 'repeat' if tried else 'empty' if not reply.strip()
                              else 'banned' if harness.parse_reply(reply)[0] and sym else 'format',
                    addr, rnd=replies, out=top.out if top else '', best=best, usage=usage, flags=top.flags if top else '',
                    pass_no=s.restarts + 1, input_tokens=usage[0] - before, listing_id=key, builds=new, fresh=fresh, loop='search',
                    **({'avoided_builds': round_avoided} if memory else {}),
                    **(proto.last if proto else {}))
        if (one_shot_active and not one_shot_fallback and not tried and not exact
                and not all(harness.parse_reply(reply)[:2])):
            talk.log.append({'role': 'assistant', 'content': reply})
            pending_retry = True
            continue
        if retry_this:
            # The single-file restriction lasted one turn. Restore the variant protocol for later comparisons.
            talk.system = {'role': 'system', 'content': one_shot_initial.COMPACT_SYSTEM}
        step, extra = 0, []
        if ladder and not exact:
            step, since = ladder.next(s, replies)
            if step == 1 and ladder.reword:   # Fleet's own rewordings of the best source: no reply, not the model's budget
                was = s.best
                got, began, n_tried, built = preflight(args, row, (was.rank, was.src, was.sym, was.flags, was.out), files,
                                                       stall_ladder.REWORDINGS)
                cpu_started, cpu_attempts, cpu_builds = cpu_started or began, cpu_attempts + n_tried, cpu_builds + built
                if got[1] != was.src:
                    t, _ = s.add(got[1], got[2], got[3], 'a rewording of run %d by Fleet' % was.n, got[4], base=was.src,
                                 counts=False, record_memory=True)
                    if s.best is t and t.rank > best[0]:
                        best = (t.rank, got[1], got[2], got[3], got[4])
                        write('%s/%s.cpp' % (d, addr), got[1])
                    exact = inverse_draft.settled(t.out, t.src)
                    extra.append(shown(t, 'Fleet reworded run %d by itself (%d tries), and this one got closer' % (
                        was.n, n_tried), frontier, packet, coverage=cov))
                elif n_tried:
                    extra.append('Fleet tried %d rewordings of run %d by itself (the C++ repo\'s reword.py kinds: '
                                 'named temporaries, const references, reread fields, split float constants...); '
                                 'none got closer.' % (n_tried, was.n))
            if step == 1 and not exact:
                extra.append(ladder.study_note(s.best.out))
            elif step in (2, 3):   # (3: the new conversation has the experiments, and this list of their kinds)
                extra.append(stall_ladder.families_note(s.ledger, *since))
            if step == 3 and ladder.deepen(s.best.out):
                model_calls.log_event(args, 'deep_effort', addr, n, rnd=replies, best=best, out=s.best.out)
            extra = [x for x in extra if x]
            if step:
                model_calls.log_event(args, 'stall', addr, n, rnd=replies, best=best, out=s.best.out, step=step,
                                      kind=stall_ladder.residual(s.best.out), since=list(since), notes=len(extra))
        if exact:
            talk.log.append({'role': 'assistant', 'content': reply})
            break
        if s.repeats >= REPEATS or blank == 2 or step == 3 or (not ladder and s.flat >= stall):
            s.restarts += 1
            seeded = blank == 2 or step == 3 or s.restarts % 2 == 0
            s.flat = s.repeats = 0
            s.local = s.best if seeded else None
            talk.restart(reply, s, seeded)
            if extra:
                talk.head += '\n\n' + '\n\n'.join(extra)
            continue
        if s.best and top is not s.best:
            notes.append('The best so far is still run %d (%s), %s.' % (s.best.n, s.best.why, s.short(s.best)))
        if s.repeats >= 2:
            notes.append('Your last %d files compiled to listings you already had. Change the structure, the types or the '
                         'callee\'s signature, not the line order.' % s.repeats)
        if top:
            notes.append(tips(guide, top.out, told).strip())
        notes += ['\n' + x for x in extra]
        if one_shot_active and not one_shot_fallback and first_compile is None and new:
            failed_build_rounds += 1
            if failed_build_rounds == 2:
                one_shot_fallback = True
                previous_log = talk.log
                talk = Talk(harness.RULES + guide + FORMAT, packet + note + seen.get('attempts', '') + fruitless)
                talk.log = previous_log + [talk.system]
                notes.append('Fix the compiler errors in the latest draft using the full guide and target context.')
        talk.add(reply, '\n'.join(x for x in notes if x), s, full_feedback=full_feedback)
    local = 0 if skipped else info.get('local_tries', LOCAL)
    tries, by_model, ideas = 0, s.runs, len(s.ledger)   # (the model's own ideas are what a shared near miss's `tried:` lines tell)
    if not exact and local:
        tries, won = local_tries(args, addr, s, local)
        if s.best and s.best.rank > best[0]:
            best = (s.best.rank, s.best.src, s.best.sym, s.best.flags, s.best.out)
            write('%s/%s.cpp' % (d, addr), s.best.src)
        exact = bool(won)
    if info.get('cpu_preflight') is True and not exact and not skipped and not note:
        last = best[1]
        best, began, tried, built = preflight(args, row, best, files, cpu_preflight.END_BUILDS)
        cpu_started, cpu_attempts, cpu_builds = cpu_started or began, cpu_attempts + tried, cpu_builds + built
        if best[1] != last:
            s.add(best[1], best[2], best[3], 'rewording', best[4], base=last, counts=False, record_memory=True)
            write('%s/%s.cpp' % (d, addr), best[1])
    stacked = {}
    if not skipped and not note:
        last = best[1]
        best, stacked = harness.deep_search(args, row, best)
        if best[1] != last:
            s.add(best[1], best[2], best[3], 'stack.py', best[4], base=last, counts=False, record_memory=True)
    if talk:
        with open('%s/%s.json' % (d, addr), 'w', encoding='utf-8') as f:
            json.dump(talk.log, f, indent=1)
    eq, tot, exact = compile_compare.score(best[4])
    if exact and (regional_assembly.contains_unresolved(best[1]) or inverse_draft.mechanical(best[1])):
        exact = False
    r = dict(n=n, addr=addr, exact=exact, score='%d/%d' % (eq, tot), rounds=replies, runs=s.runs + used + cpu_builds, sym=best[2], flags=best[3],
             src=best[1], tokens=usage, secs=int(time.time() - t0), start=round(start, 3), replies=replies, loop='search',
             harness_profile=profile, related_fixes=hints.picked, rust_chars=rust_chars,
             seed_probes=probes, restarts=s.restarts, local_runs=tries, local=bool(exact and s.runs > by_model),
             listings=len(s.listings), before=s.best.base if exact and s.best else None,
             diff=[l for l in best[4].splitlines() if l.startswith('**')][:3],
             early=early, tried=[] if exact else [re.sub(r'^\d+\. ', '', x) for x in s.ledger[:ideas][-12:]])
    beta_stats = dict(sibling_probes=sibling_runs + carry.get('sibling_probes', 0),
                      beta_composition_runs=extras_built['composition'],
                      beta_primitive_runs=extras_built['primitive'], **ladder.counts()) if beta else {}
    r.update(beta_stats)
    adaptive = {}
    if plan:
        r['adaptive_budget'] = plan.summary(s.runs, limit)
        adaptive = {'adaptive_extra': r['adaptive_budget']['extra']}
    if cov:
        r.update(coverage_feedback=True, cov_80_runs=s.cov_80[0] if s.cov_80 else None,
                 cov_80_secs=s.cov_80[1] if s.cov_80 else None)
    mem_counts = memory.metrics() if memory else {}
    r.update(mem_counts)
    if s.challengers is not None:
        r.update(s.challengers.stats())
    if regional_stats:
        r.update(regional_stats)
    r.update(draft_stats)
    if one_shot_active:
        r.update(one_shot_initial=True, one_shot_prompt_chars=one_shot_prompt_chars,
                 one_shot_retry_prompt_chars=one_shot_retry_prompt_chars, one_shot_retries=one_shot_retries,
                 one_shot_first_compile_runs=first_compile[0] if first_compile else None,
                 one_shot_first_compile_secs=first_compile[1] if first_compile else None,
                 one_shot_compile_fallback=one_shot_fallback)
    cpu_counts = (dict(cpu_preflight_started=cpu_started, cpu_preflight_attempts=cpu_attempts,
                       cpu_preflight_builds=cpu_builds) if info.get('cpu_preflight') is True or cpu_started else {})
    r.update(cpu_counts)
    edit_counts = proto.counts() if proto else {}
    r.update(edit_counts)
    r.update(assignment)
    harness.add_stacked(r, stacked)
    if skipped:
        r['skipped'] = skipped
    else:
        seeds.save_miss(d, r)
    model_calls.log_event(args, 'done', addr, n, replies, best[4], best, usage, best[3] or '',
                **beta_stats, **{k: r[k] for k in ('runs', 'replies', 'loop', 'harness_profile', 'related_fixes', 'rust_chars',
                                      'seed_probes', 'restarts',
                                      'local_runs', 'local', 'listings')}, **mem_counts, **cpu_counts, **adaptive,
                **edit_counts, **draft_stats, **assignment)
    if exact:
        with open(done, 'w', encoding='utf-8') as f:
            json.dump(r, f)
    return r


def brief(t):
    """A variant that was not the reply's best: its score and first differences."""
    a, at, diff = compile_compare.aligned(t.out)
    return compile_compare.feedback(t.out)[:400] if not at else '%d of %d instructions line up; %s' % (a, at, '; '.join(diff[:5]) or 'see the marked words')
