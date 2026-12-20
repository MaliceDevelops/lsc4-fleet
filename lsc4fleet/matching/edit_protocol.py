"""M05: an opt-in, edit-only reply protocol for search.py, used once a row has a valid baseline.

search.py's primary answer is a whole file. On a large row that repeats every declaration and can drop earlier work.
Here, after the row's first valid compile (the best source of the current attempt), the model is offered a compact
reply instead: ```edit blocks that name the exact source digest they change. This module owns the format, the digest
check, the edit application, the fallback and the counters. search.py only calls it at a few places and compiles what
comes back exactly as it compiles any other source: the same refusal rules, team checks, compile budget and match.py
verdict. Nothing here ranks, scores or accepts a source, and it never writes settings, claims or worker state.

Off unless LSC4_EDIT_PROTOCOL=1 or the agent has `edit_protocol: true` (not a moonshot default: a paired trial must
choose it, see MOONSHOT.html M05).

An edit block is JSON, one independent alternative:
    {"base": "<digest>", "why": "...", "replace": [["old text", "new text"], ...]}
- base: sha256 (16 hex) of the offered source, stripped. Anything else is refused: an older source's digest is
  stale, an unknown one is unknown. Alternatives never build on each other, only on the offered source.
- each old string occurs exactly once in the source (counted with overlaps, so "aa" in "aaa" is ambiguous), and the
  replacements of one block do not overlap. Any bad pair refuses its whole block; the other blocks stand.
- the result must change the source, keep the symbol, pass search.refused and not repeat another alternative.
A reply with no edit block is read as an ordinary full-file reply, so full-file mode is always available. After
FAILS replies in a row that gave nothing usable, edit offers stop for the row (full-file mode restored).

Tests: python -I tests/test_edit_protocol.py"""
import collections, hashlib, json, os, re

from lsc4fleet.matching import compile_compare

ENV = 'LSC4_EDIT_PROTOCOL'
EDIT = re.compile(r'```edit[ \t]*\n(.*?)```', re.S)
DIGEST = re.compile(r'[0-9a-f]{16}')
FAILS = 2            # replies in a row with nothing usable: back to full-file replies for the row
MAX_BLOCK = 32 * 1024   # bytes of one edit block's JSON
MAX_PAIRS = 12       # replacements in one alternative
VIEW_FROM = 2048     # a source shorter than this is shown whole in each offer; a larger one as an excerpt
VIEW_BYTES = 1400    # the lines nearest the differences, at most (after the declarations)
DECL_BYTES = 2000   # declarations shown, at most
CONTEXT = 2          # lines kept around a line that touches a difference

Base = collections.namedtuple('Base', 'digest src sym flags n')


def enabled(info=None):
    """Whether this row opts in: the environment variable, or the agent's own `edit_protocol: true`."""
    return os.environ.get(ENV, '1' if info and info.get('edit_protocol') is True else '0') == '1'


def digest(src):
    """16 hex of the source as the model was shown it (stripped)."""
    return hashlib.sha256(src.strip().encode('utf-8')).hexdigest()[:16]


def valid(trial):
    """A baseline is a source that compiled to a listing, whatever its rank."""
    return bool(trial and trial.src and trial.src.strip() and compile_compare.score(trial.out)[1])


def occurrences(text, old, cap=2):
    """How many places old occurs in text, overlaps included, stopping at cap."""
    n, at = 0, text.find(old)
    while at >= 0 and n < cap:
        n, at = n + 1, text.find(old, at + 1)
    return n


def apply(text, pairs, sym):
    """(edited text, '') or (None, why not). Every old string is located in the original text, never in a partly
    edited one, so the result cannot depend on the order of the replacements."""
    if not isinstance(pairs, list) or not 0 < len(pairs) <= MAX_PAIRS:
        return None, '"replace" must be a list of 1 to %d [old, new] pairs' % MAX_PAIRS
    spans = []
    for pair in pairs:
        if not (isinstance(pair, (list, tuple)) and len(pair) == 2 and all(isinstance(x, str) for x in pair)):
            return None, 'each replacement must be [old, new], both text'
        old, new = pair
        if not old:
            return None, 'an old string is empty'
        found = occurrences(text, old)
        if not found:
            return None, '"%s" is not in the source' % old[:60]
        if found > 1:
            return None, '"%s" occurs more than once in the source; add neighbouring text to name one place' % old[:50]
        at = text.find(old)
        spans.append((at, at + len(old), new))
    spans.sort()
    for (_, end, _), (start, _, _) in zip(spans, spans[1:]):
        if start < end:
            return None, 'two replacements overlap'
    out, last = [], 0
    for start, end, new in spans:
        out += [text[last:start], new]
        last = end
    result = ''.join(out) + text[last:]
    if result == text:
        return None, 'it changes nothing'
    # (a decorated name is not in the text at all, and then nothing is checked)
    word = re.compile(r'(?<![\w$])%s(?![\w$])' % re.escape(sym or '\0'))
    if word.search(text) and not word.search(result):
        return None, 'it removes the symbol %s' % sym
    return result, ''


def view(src, diff, sym, limit=VIEW_BYTES, floor=VIEW_FROM):
    """(text, complete): what the model is shown of the offered source. A source under `floor` bytes is shown whole.
    A larger one is shown as its declarations (everything up to the function's own line, at most DECL_BYTES), then the
    lines nearest the differences, up to `limit` bytes, with every gap marked; with no difference to go by, the first
    lines of the body. The nearness test is a heuristic: the address-like and offset-like numbers of the difference
    lines, looked up in the source's text. It only chooses what to show; edits are checked against the whole source."""
    text = src.strip()
    if len(text.encode('utf-8')) < floor:
        return text, True
    lines = text.splitlines()
    head = next((i for i, l in enumerate(lines) if sym and re.search(r'\b%s\s*\(' % re.escape(sym), l)
                 and not l.rstrip().endswith(';') and not l.startswith((' ', '\t'))), None)
    if head is None:
        head = next((i for i, l in enumerate(lines) if l.rstrip().endswith('{') and not l.startswith((' ', '\t'))), 0)
    keep, used = set(), 0
    for i in range(head + 1):   # the declarations, first lines first, as far as DECL_BYTES goes
        used += len(lines[i]) + 1
        if used > DECL_BYTES and keep:
            break
        keep.add(i)
    keep.add(head)
    terms = set()
    for d in diff:
        d = re.sub(r'^\+0x[0-9A-Fa-f]+:', '', d)   # the line's own offset in the function is not a field or value
        for t in re.findall(r'0x[0-9a-fA-F]+|\b[0-9A-Fa-f]{8}\b|\b\d{2,}\b', d):
            if t.lower().startswith('0x') or len(t) == 8 and not t.isdigit():
                terms.update((str(int(t, 16)), '%x' % int(t, 16), '0x%x' % int(t, 16)))   # as written in either base
            else:
                terms.add(t)
    word = '|'.join(map(re.escape, sorted(terms, key=len, reverse=True)))
    found = re.compile(r'(?<![0-9A-Za-z_])(?:%s)(?![0-9A-Za-z_])' % word, re.I) if terms else None
    body = range(head + 1, len(lines))
    hot = [i for i in body if found and found.search(lines[i])] or list(body)
    size = lambda idx: sum(len(lines[i]) + 1 for i in idx)
    budget = size(keep) + limit
    for i in hot:
        add = set(range(max(head + 1, i - CONTEXT), min(len(lines), i + CONTEXT + 1))) - keep
        if size(keep | add) > budget and len(keep) > head + 1:
            break
        keep |= add
    out, last = [], -1
    for i in sorted(keep):
        if i > last + 1:
            out.append('// ... lines %d-%d left out ...' % (last + 2, i))
        out.append(lines[i])
        last = i
    if last + 1 < len(lines):
        out.append('// ... lines %d-%d left out ...' % (last + 2, len(lines)))
    return '\n'.join(out), len(keep) == len(lines)


OFFER = """Edit mode: your best source of this attempt is run %(n)d, digest %(digest)s (symbol %(sym)s, flags %(flags)s). \
Send no cpp block, symbol or flags line. Send up to %(few)d alternative%(s)s, each as an edit block that changes only that source:
```edit
{"base": "%(digest)s", "why": "the one idea", "replace": [["old text", "new text"]]}
```
- "base" must be exactly %(digest)s. Digests in earlier turns are stale: the edit is refused.
- Each old string must occur exactly once in the source, so include neighbouring text; one block's pairs must not overlap.
- Blocks are applied separately to that source, not to each other. A block with any bad pair is refused whole.
- If an edit cannot express your idea, send a complete cpp file with symbol and flags as usual instead."""
WHOLE = 'The source, exactly as it will be edited:'
PART = ('An excerpt of the source, exactly as it will be edited: its declarations, then the lines nearest the differences. '
        'Lines marked as left out cannot be named in an edit; to change them send a complete file.')

class Session:
    """One row's protocol state. ordinary: search.candidates; refused: search.refused (the checks every source passes)."""
    def __init__(p, ordinary, refused):
        p.ordinary, p.refused = ordinary, refused
        p.base = p.parent = None
        p.known = {}              # digest -> run, for every source offered on this row (a stale digest says which)
        p.off, p.told = '', False   # why edit offers stopped (or ''), and whether the model has been told
        p.fails = 0
        p.usage0 = [0, 0]
        p.last = {}
        p.total = collections.Counter()

    def offer(p, s, few, usage, hold=False):
        """The reply instruction for this turn when edit-only replies are on, else ''. s: search.Search. hold: this turn
        has its own instruction (a challenger source to improve, a one-shot retry), so none is made."""
        p.base = p.parent = None
        p.usage0, p.last = list(usage), {}
        if hold:
            return ''
        if p.off:   # full-file mode restored: said once, and the stock instruction goes on from there
            told, p.told = p.told, True
            stock = 'Send one complete file, no variants.' if few == 1 else (
                'Send a complete file; up to %d variants are welcome.' % (few - 1))
            return '' if told else 'Edit-only replies are off for this row. ' + stock
        t = s.local
        if not valid(t):
            return ''
        p.base = Base(digest(t.src), t.src, t.sym, t.flags, t.n)
        p.known.setdefault(p.base.digest, t.n)
        p.total['offers'] += 1
        text = OFFER % dict(n=t.n, digest=p.base.digest, sym=t.sym, flags=t.flags, few=few, s='' if few == 1 else 's')
        shown, whole = view(t.src, compile_compare.aligned(t.out)[2], t.sym)
        p.total['excerpts'] += not whole
        return '%s\n%s\n```cpp\n%s\n```' % (text, WHOLE if whole else PART, shown)
    def candidates(p, reply, few, usage):
        """search.candidates' (alternatives, symbol, flags, notes) for this reply, from edits when edit mode was offered."""
        blocks = EDIT.findall(reply)
        used = bool(p.base and blocks)
        tried, sym, flags, notes = [], p.base.sym if p.base else None, p.base.flags if p.base else '/O2', []
        bad = 0
        if used:
            tried, bad, notes = p.edits(blocks, few)
            p.parent = p.base.src
            p.total['edits_ok'] += len(tried)
            p.total['edits_bad'] += bad
        else:
            if blocks:   # edit blocks while none were offered: not read, and not mistaken for code fences
                notes.append('Edit blocks are not accepted this turn; send a complete file.')
            tried, sym, flags, more = p.ordinary(EDIT.sub('', reply), few)
            notes += more
        if p.base:
            p.fails = 0 if tried else p.fails + 1
            if p.fails >= FAILS:
                p.off = 'edit replies gave nothing usable %d times in a row' % FAILS
        out = max(0, usage[1] - p.usage0[1])
        p.total['replies'] += 1
        p.total['edit_replies'] += used
        p.total['full_replies_in_edit_mode'] += bool(p.base) and not used
        p.total['out_tokens'] += out
        p.last = dict(edit_mode='edit' if used else 'full' if p.base else 'off', edit_blocks=len(blocks),
                      edit_ok=len(tried) if used else 0, edit_bad=bad, out_tokens=out)
        return tried, sym, flags, notes

    def edits(p, blocks, few):
        """([(source, why)], rejected count, notes for the model) from the reply's edit blocks, each on the offered base."""
        base, out, notes, seen, bad = p.base, [], [], {}, 0
        for k, block in enumerate(blocks, 1):
            if k > few:
                notes.append('Edit %d was not used: only %d alternatives are welcome.' % (k, few))
                bad += 1
                continue
            text, why = None, ''
            try:
                if len(block.encode('utf-8')) > MAX_BLOCK:
                    raise ValueError('it is longer than %d bytes' % MAX_BLOCK)
                item = json.loads(block)
                if not isinstance(item, dict):
                    raise ValueError('it is not a JSON object')
                json.dumps(item, ensure_ascii=False).encode('utf-8')  # reject unpaired surrogates before compiling
                got = item.get('base')
                if got != base.digest:
                    raise ValueError(
                        'its base %s is %s; the offered source is %s' % (str(got)[:20], p.name_digest(got), base.digest))
                text, why = apply(base.src, item.get('replace'), base.sym)
                if text is None:
                    raise ValueError(why)
                if p.refused(text):
                    raise ValueError(p.refused(text))
                if text.strip() in seen:
                    raise ValueError('it is the same source as edit %d' % seen[text.strip()])
                seen[text.strip()] = k
                reason = ' '.join(str(item.get('why') or 'edit %d' % k).split())[:140]
                out.append((text, 'edit of run %d: %s' % (base.n, reason)))
            except (ValueError, TypeError, KeyError, AttributeError, RecursionError) as e:
                bad += 1
                notes.append('Edit %d was not used: %s.' % (k, str(e)[:200].rstrip('.')))
        return out, bad, notes

    def name_digest(p, got):
        if isinstance(got, str) and got in p.known:
            return 'run %d, an older source' % p.known[got]
        if isinstance(got, str) and DIGEST.fullmatch(got):
            return 'not a digest offered on this row'
        return 'missing or not a digest'

    def counts(p):
        """Row totals for the result and the done event (empty when the row never reached edit mode)."""
        if not p.total:
            return {}
        return dict(edit_protocol=True, edit_offers=p.total['offers'], edit_replies=p.total['edit_replies'],
                    edits_ok=p.total['edits_ok'], edits_rejected=p.total['edits_bad'],
                    full_replies_in_edit_mode=p.total['full_replies_in_edit_mode'], excerpt_offers=p.total['excerpts'],
                    edit_out_tokens=p.total['out_tokens'], edit_off=p.off)


def session(info, ordinary, refused):
    return Session(ordinary, refused) if enabled(info) else None


def summarize(events):
    """Per-visit comparison figures from events.jsonl lines of one worker (dicts), for the M05 paired test. Rows are
    split by whether their `done` event carries edit_protocol. Valid distinct listings are `fresh` compiles
    (a new listing that compiled), per minute of the span of that row's events; output tokens per EXACT use each
    row's final cumulative `tok`. Rejected edits are `edits_rejected` on `done`. Descriptive only: no test of lift."""
    pending = collections.defaultdict(list)
    rows = []
    for e in events:
        if e.get('addr') is not None:
            addr = e['addr']
            if e.get('what') == 'start':
                pending[addr] = []
            pending[addr].append(e)
            if e.get('what') == 'done':
                rows.append(pending.pop(addr))
    groups = {name: dict(rows=0, exact=0, fresh=0, minutes=0.0, out_tokens=0, rejected=0, ok=0)
              for name in ('edit', 'full')}
    for evs in rows:
        done = next((e for e in reversed(evs) if e.get('what') == 'done'), None)
        if not done:
            continue
        g = groups['edit' if done.get('edit_protocol') else 'full']
        g['rows'] += 1
        g['exact'] += bool(done.get('exact'))
        g['fresh'] += sum(int(e.get('fresh') or 0) for e in evs if e.get('what') == 'compile')
        g['minutes'] += max(0.0, (max(e['t'] for e in evs) - min(e['t'] for e in evs)) / 60)
        g['out_tokens'] += int((done.get('tok') or [0, 0])[1])
        g['rejected'] += int(done.get('edits_rejected') or 0)
        g['ok'] += int(done.get('edits_ok') or 0)
    for g in groups.values():
        g['listings_per_min'] = round(g['fresh'] / g['minutes'], 3) if g['minutes'] else None
        g['out_tokens_per_exact'] = round(g['out_tokens'] / g['exact'], 1) if g['exact'] else None
    return groups
