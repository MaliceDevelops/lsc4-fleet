"""The title and text of a batch's PR."""
import collections, difflib, json, os, re
from lsc4fleet.core import config
from lsc4fleet.matching import harness, model_calls, seeds
from lsc4fleet.core import common
from lsc4fleet.batches import rolling_claims


def hist(runs):
    b = collections.Counter('1' if n <= 1 else '2-3' if n <= 3 else '4-8' if n <= 8 else '9-15' if n <= 15 else
                            '16-30' if n <= 30 else '31+' for n in runs)
    return ' · '.join('%s: %d' % (k, b[k]) for k in ('1', '2-3', '4-8', '9-15', '16-30', '31+'))


def describe(src):
    m = re.match(r'\s*//\s*0x[0-9A-Fa-f]+:\s*(.+)', src or '')
    return config.plain(m.group(1).strip() if m else '-').replace('|', '/').rstrip('.')   # the model's own words, in the PR


def near_miss(r):
    """The best score before the EXACT compile, from the key's events.jsonl."""
    ev = [json.loads(l) for l in open('%s/%s/harness/events.jsonl' % (common.STATE_DIR, r.get('helper') or r['key']), encoding='utf-8') if r['addr'] in l]
    ev = [e for e in ev if e['addr'] == r['addr']]
    last = max((i for i, e in enumerate(ev) if e['what'] == 'start'), default=0)
    c = [(e['eq'], e['tot']) for e in ev[last:] if e['what'] in ('start', 'compile') and e['tot'] and not e['exact']]
    eq, tot = max(c, key=lambda x: x[0] / x[1], default=(0, 0))
    return '%d/%d' % (eq, tot)


def change(r):
    """What the last step to EXACT changed: the previous different source in the conversation against the final one."""
    p = '%s/%s/harness/%s.json' % (common.STATE_DIR, r.get('helper') or r['key'], r['addr'])
    msgs = json.load(open(p, encoding='utf-8')) if os.path.exists(p) else []
    srcs = [harness.parse_reply(m['content'])[0] for m in msgs if m['role'] == 'assistant']
    prev = r.get('before') or next((s for s in reversed(srcs) if s and s.strip() != r['src'].strip()), None)
    if prev is None:
        return 'the same source, built with %s' % r['flags']
    d = [l for l in difflib.unified_diff(prev.splitlines(), r['src'].splitlines(), lineterm='', n=0)
         if l[:1] in '+-' and l[:3] not in ('+++', '---') and l[1:].strip()]
    side = lambda c: ' / '.join(['`%s`' % config.plain(l[1:].strip()) for l in d if l[0] == c][:2]) or 'nothing'
    return '%s in place of %s' % (side('+'), side('-'))


PR_BODY_MAX = 65536   # GitHub refuses a longer PR body ("Body is too long")


def pr_title(ag, b):
    return '%s: %s batch %d matches %d%s rows' % (b['issue'], ag.name.capitalize(), b['num'], len(b['pushed']),
                                                  '' if b.get('rolling') else ' of %d' % len(b['rows']))


def pr_body(ag, b):
    res = list(b['results'].values())
    ex = sorted((r for r in res if r['exact'] and r['addr'] in b['pushed']), key=lambda r: int(r['addr'], 16))
    miss = [r for r in res if not r['exact']]
    tin, tout = sum(r['tokens'][0] for r in res), sum(r['tokens'][1] for r in res)
    sizes = [x[2] for x in b['rows']]
    out = ['Part of #%s: %s batch %d, %d rows of %d-%d bytes handed out by `nextbatch.py --cpp` ([claim](%s)), run on %s. '
           '%d match so far.' % (b['issue'], ag.name.capitalize(), b['num'], len(b['rows']), min(sizes), max(sizes), b['claim'],
                                 '%d API keys at once' % len(ag.keys) if len(ag.keys) > 1 else 'one API key', len(ex))]
    if b.get('rolling'):
        more = (b.get('claims') or [])[1:][-10:]
        out[0] += ' It takes new rows as others finish%s, and goes for review at about %d matches.' % (
            ' (later claims: %s)' % ', '.join('[%d](%s)' % x for x in enumerate(more, 1)) if more else '', rolling_claims.pr_rows(ag))
    if b.get('carried'):
        out.append('It also carries %d rows that matched after an earlier batch\'s PR had closed: %s.'
                   % (len(b['carried']), ' '.join('`%s`' % x for x in b['carried'])))
    info = harness.BACKENDS[ag.keys[0]]
    if info.get('loop') == 'search':
        from lsc4fleet.matching import search
        local = [r['addr'] for r in ex if r.get('local')]
        out += ['', '**Cost** (MODEL-TIERS.md, "Record what each match cost"): %s through the compile harness\'s search loop, every '
                'row. Budget: %s; a %s-token reply budget. Every compile counts as a run. %d of the %d finished rows missed within '
                'it. The batch used %.1fM input and %.1fM output tokens.%s'
                % (ag.model, search.describe_budget(info), '{:,}'.format(info.get('max_tokens', model_calls.MAX_TOKENS)), len(miss), len(res),
                   tin / 1e6, tout / 1e6, ' A compiler barrier added without the model settled %s.' % ' '.join('`%s`' % a for a in local)
                   if local else ''), 'Runs until EXACT: ' + hist([r['runs'] for r in ex]) + '.', '', None]
    else:
        out += ['', '**Cost** (MODEL-TIERS.md, "Record what each match cost"): %s through the compile harness, every row. Budget: '
                '10 compile runs per conversation for rows up to 100 bytes, 12 up to 200, 15 above, and up to 8 rounds per '
                'conversation, plus up to %d more while its score is still rising; up to two fresh '
                'conversations per row, each from the best earlier source; a %s-token reply budget. %d of the %d finished '
                'rows missed within it. The batch used %.1fM input and %.1fM output tokens.'
                % (ag.model, harness.EXTRA, '{:,}'.format(harness.BACKENDS[ag.keys[0]].get('max_tokens', model_calls.MAX_TOKENS)),
                   len(miss), len(res), tin / 1e6, tout / 1e6),
                'Runs until EXACT: ' + hist([r['runs'] for r in ex]) + '.', '', None]   # None: the table, below
    if any(r.get('path') for r in res):
        visits = collections.Counter(name for r in res for name in r.get('path', [ag.name]))
        out[-4:-3] = ['**Cost** · ' + ', '.join('%s %d visits' % item for item in sorted(visits.items())) +
                      '. Each agent used its configured search budget. Total %.2fM input and %.2fM output tokens.' % (tin / 1e6, tout / 1e6)]
    other = [r for r in res if r['runs'] and (r.get('loop') == 'search') != (info.get('loop') == 'search')]
    if other and not any(r.get('path') for r in res):   # the agent's loop setting changed while the batch ran
        out.insert(-3, '%d of the rows ran on the harness\'s other loop, before this batch switched: %s.' % (
            len(other), ' '.join('`%s`' % r['addr'] for r in other)))
    stacked = [r for r in ex if r.get('stack')]
    later = any(r.get('stack') for r in res)   # matched, but not pushed yet: not None, and nothing to read here
    searched = sum(r.get('stack_compiles') or 0 for r in res)
    if searched:
        out += ['', '**Deep search:** after the model gave up, the C++ repo\'s `tools/stack.py` tried %s more compiles on this '
                'batch\'s misses, without a model (not in the runs above). %s' % ('{:,}'.format(searched), (
                    'It matched %s. **Please read these before merging:** it can reach EXACT with odd code.' % '; '.join(
                        '`%s` (%s)' % (r['addr'], ', '.join(r['stack'])) for r in stacked)) if stacked
                    else 'Its matches are not in this PR yet.' if later else 'None matched.')]
    by = lambda r: (' → '.join(x.title() for x in r['path']) if r.get('path')
                    else '%s after %s' % (r['helper'].capitalize(), ag.by(r['key'])) if r.get('helper') else ag.by(r['key']))
    tables = (['| Address | Bytes | Function | By | Runs |', '|---|---|---|---|---|'] +
              ['| `%s` | %d | %s | %s | %d |' % (r['addr'], r['size'], describe(r['src']), by(r), r['runs']) for r in ex],
              ['| Address | Bytes | By | Runs |', '|---|---|---|---|'] +
              ['| `%s` | %d | %s | %d |' % (r['addr'], r['size'], by(r), r['runs']) for r in ex],
              ['**Matched:** ' + ' '.join('`%s`' % r['addr'] for r in ex)])
    helped = [r for r in res if r.get('helped')]
    if helped:
        won = [r['addr'] for r in ex if r.get('helper')]
        out += ['', '**One more try:** %d rows that missed on %s got one more conversation on %s, from the best source so '
                'far; %d matched%s, and their commits carry its Agent line. Their Runs count both. It used %.2fM input and '
                '%.2fM output tokens.' % (len(helped), ag.model, ' or '.join(sorted({m for r in helped for m in r['helped'].split(' and ')})),
                                         len(won), ' (%s)' % ' '.join('`%s`' % x for x in won) if won else '',
                                         sum(r['helper_tokens'][0] for r in helped) / 1e6,
                                         sum(r['helper_tokens'][1] for r in helped) / 1e6)]
    hard = [r for r in ex if r['runs'] > 15]
    out += ['', '**Fix lines** (the rows over 15 runs):' if hard else '**Fix lines:** none; no row took over 15 runs.']
    out += ['- `%s` (%s -> EXACT, %d runs): %s.' % (r['addr'], near_miss(r), r['runs'], change(r)) for r in hard]
    called = [r['addr'] for r in ex if re.search(r'\bvolatile\b|#\s*pragma', r['src'])]
    out += ['', '**Called out:** %s. No inline asm.' % ('`volatile` or `#pragma` in %d: %s' % (len(called), ' '.join(
        '`%s`' % x for x in called)) if called else 'no `volatile` or `#pragma`')]
    if b['running'] or b['queue']:
        out += ['', ('**Still running**: %s. The ones that match are pushed to this branch, or go in the next batch\'s PR once '
                     'this one is full; the rest are released on #%s.' if b.get('rolling') else
                     '**Still running** when this opened: %s. The ones that match are pushed to this branch; the rest '
                     'are released on #%s.') % (' '.join(sorted(list(b['running']) + b['queue'])), b['issue'])]
    if waiting := sorted(r['addr'] for r in common.late(b)):   # matched since the last push: still held, so named here (see tell)
        out += ['', '**Matched, not pushed yet**: %s. They go up to this branch next%s.' % (
            ' '.join(waiting), ', or in the next batch\'s PR once this one is full' if b.get('rolling') else '')]
    if miss:
        out += ['', '**Misses:** %d, released on #%s with their best scores and the words that still differ%s.'
                % (len(miss), b['issue'], ' ([release](%s))' % b['release_urls'][-1] if b.get('release_urls') else '')]
    if b.get('near'):   # (how many, not which: nextbatch.py takes an address in a PR's text as that PR's)
        out += ['', '**Near misses:** the closest %d of the rows released so far are in `%s/`, each with its score and the last ideas that '
                'failed, so the next try starts from them.' % (b['near'], seeds.NEAR_DIR)]
    n, tot = b['check']
    out += ['', '**Check:** `match.py --all` on main %s gave %d of %d EXACT, and each new row was compiled again from its '
            'committed source.' % (b['base'][:8], n, tot), '', 'Agent: ' + ag.line]
    for t in tables:   # the first that fits: with each row's description, without, or the addresses alone
        body = '\n'.join(y for x in out for y in (t if x is None else [x]))
        if len(body) <= PR_BODY_MAX:
            break
    return body
