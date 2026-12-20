"""Close-miss helpers: an agent whose settings say `helps: <agent>` and `close: <n>` claims nothing. It takes the functions
that agent used all its tries on and got within n instructions, or at least `close_pct` % of them matched (a big function can be
close with more left), several per conversation (`group`), for up to `turns`
replies, while the claim is still held. Made for a strong model on a subscription: it stops while less than `keep` % of the
5-hour limit or `keep_week` % of the weekly one is left (cli_agents.quota; a connection that can't say is never asked).

A row that waits here stays in its batch's `running`, so every part of the fleet (the draft PR that names it, the claim, the
batch's end) sees a row still at work. Its miss waits beside it in the batch's `line`, saved with the rest: a restart loses
at most the conversation that ran. Whatever goes wrong here, the row ends as the miss it already was: no helper, or all of
them resting; waiting longer than WAIT; a batch that has nothing else left to wait for.

fleet.py starts one run() per helper worker.   Tests: python -m unittest tests.test_helper"""
import concurrent.futures as cf, json, os, re, sys, time, types
from lsc4fleet.core import config
from lsc4fleet.matching import beta_verifier, cli_agents, compile_compare, harness, model_calls
from lsc4fleet.matching import cli_limits, search, seeds, tricks
from lsc4fleet.core import common   # the running fleet's lock, log and state
from lsc4fleet.batches import holds

SOURCES = 5                # per function and reply: the whole file and up to four variants
STALL = 4                  # this many replies in a row with no function closer: the conversation ends
GATHER, WAIT = 900, 7200   # seconds: how long the first rows wait for a full group, and the most any row waits for a helper
ALONE = 900                # ... and the most, a conversation included, once its batch has nothing else left to wait for (only_line)
TALK, HUNG = 7200, 14400    # a conversation asks for no new reply after this long; one past HUNG is taken for dead, its rows go on
MOST = 40                  # rows waiting at once; a miss past that goes out as before
PCT = 95                   # `close_pct` when it isn't set: a miss this much matched waits however many instructions it's short
                           # (827B8198 at 566/584, 97% but 18 short, never got a helper; 0 turns it off)
SOON = 3600                # a helper back from its rest within this still counts as there
REST = {}                  # helper worker -> when it may go on
FAILS = {}                 # helper worker -> conversations in a row that an error ended
LIMIT = re.compile(r'(?i)usage limit|quota|rate.?limit|too many requests|\b429\b|exhausted|limit reached|out of credits')

INTRO = """You are the last step for functions another model nearly matched: each is only a few instructions away after many
compiles. Think hard about WHY the compiler picked the game's registers, order or form (declaration order and lifetimes, which
expression is evaluated first, signed or unsigned types, member or local, parameter types and order, an inline helper, loop
form, what the callee's signature keeps alive), then test real explanations, not reworded lines. Write what the game's authors
could have written: no padding arrays, dummy functions or unused variables only there to move a register.
You have no tools and need none: answer in text only. Each file you send is compiled and reported back.

You work on several functions at once. In each reply, for EVERY function still open, write a section that starts with a line
`### <ADDRESS>` followed by its answer in the reply format above: a whole file, plus up to %d ```variant blocks, always
different ideas. Keep your text around the code short.""" % (SOURCES - 1)


# ---- who helps, and which rows ---------------------------------------------------------------------------------------

def helpers(name):
    """The workers that take agent name's close misses."""
    return [w for w, i in harness.BACKENDS.items() if i.get('helps') == name and i.get('close')]


def there(w):
    return time.time() + SOON >= REST.get(w, 0)


def short(r):
    """How many instructions a miss is from the game's; 0 when it has no score or no source to go on from."""
    eq, _, tot = (r.get('score') or '').partition('/')
    return int(tot) - int(eq) if eq.isdigit() and tot.isdigit() and r.get('src') and r.get('sym') else 0


def matched(r):
    """The share of a miss's instructions that match the game's, in percent; 0 when it has no score."""
    eq, _, tot = (r.get('score') or '').partition('/')
    return 100 * int(eq) / int(tot) if eq.isdigit() and tot.isdigit() and int(tot) else 0


def takes(w, r):
    """Whether helper w is for miss r: one with a source to go on from, at most `close` instructions short or at least
    `close_pct` % matched."""
    i, n = harness.BACKENDS[w], short(r)
    return 0 < n and (n <= i['close'] or 0 < i.get('close_pct', PCT) <= matched(r))


def left(ag, x):
    """The helpers that may still try the waiting row x."""
    return [w for w in helpers(ag.name) if there(w) and harness.BACKENDS[w]['agent'] not in x['tried'] and takes(w, x['r'])]


def wait_for(ag, b, r):
    """A miss that just ended, put in line for a helper (the caller holds fleet.LOCK); False: it goes out as a miss."""
    x = dict(r=r, since=time.time(), tried=[])
    if (r['exact'] or r.get('early') or r.get('error') or r.get('skipped') or not short(r) or r['addr'] in b.get('released', [])
            or not (ws := left(ag, x))):   # (skipped: harness_feedback.cannot_match, no compile can match it)
        return False
    if sum(len(y.get('line') or {}) for y in ag.batches) >= MOST:
        return False
    b.setdefault('line', {})[r['addr']] = x
    b['running'][r['addr']] = ws[0]
    return True


def end(b, a, r):
    """Row a leaves the line with r as its result (the caller holds fleet.LOCK)."""
    b['line'].pop(a, None)
    b['running'].pop(a, None)
    b['results'][a] = r


def sweep(ag):
    """Rows no helper will take any more end as the misses they were. fleet.tick calls it too, each minute: a helper in a
    conversation, or one that hangs, can't. A match that comes after its row ended is kept in the helper's harness folder
    (Row.keep), where the function's next try starts."""
    with common.LOCK:
        n = 0
        for b in ag.batches:
            if not only_line(b):
                b.pop('alone', None)
            over = time.time() - b.setdefault('alone', time.time()) > ALONE if only_line(b) else False   # (from when it was left alone)
            for a, x in list((b.get('line') or {}).items()):
                if over or (time.time() - x.get('at', 0) > HUNG if x.get('by') else
                            a in b.get('released', []) or time.time() - x['since'] > WAIT or not left(ag, x)):
                    end(b, a, x['r'])
                    n += 1
        if n:
            common.save()
            common.LOCK.notify_all()
    return n


def restore(ag, b):
    """After a restart: the rows in line stay there, or end as misses when no helper is set up now. Returns the batch's running."""
    line = {a: {k: v for k, v in x.items() if k not in ('by', 'at')} for a, x in (b.get('line') or {}).items()
            if a not in b['results'] and a not in b.get('released', []) and a not in b['queue']}   # (queued: a fleet from before this file ran)
    if line and not helpers(ag.name):
        b['results'].update({a: x['r'] for a, x in line.items()})
        line = {}
    b.pop('alone', None)
    if line or 'line' in b:
        b['line'] = line
    return {a: (left(ag, x) or helpers(ag.name))[0] for a, x in line.items()}


def only_line(b):
    """Whether nothing but rows in line keeps the batch, and it has no PR or match to go on with: no claim may follow until
    they end (nextbatch refuses one over rows held in no open PR), so they don't wait long."""
    return bool(b.get('line')) and not b['pr'] and not b['queue'] and set(b['running']) <= set(b['line']) and not any(
        r['exact'] for r in b['results'].values())


def pick(ag, w, take=True):
    """Up to `group` rows for helper w, those that hold up their batch (only_line) first, then untried and closest first:
    [(address, its row, its place in line, issue)]; [] while a fuller group may still come. take=False only looks."""
    me, want = harness.BACKENDS[w]['agent'], harness.BACKENDS[w]['group']
    with common.LOCK:
        free = [(not only_line(b), len(x['tried']), short(x['r']), a, b, x) for b in ag.batches for a, x in (b.get('line') or {}).items()
                if not x.get('by') and me not in x['tried'] and a not in b.get('released', []) and takes(w, x['r'])]
        if not free:
            return []
        more = any(b['queue'] or set(b['running']) - set(b.get('line') or {}) for b in ag.batches)   # the agent still works: more may miss
        if len(free) < want and more and all(f[0] for f in free) and time.time() - min(x['since'] for *_, x in free) < GATHER:
            return []
        got = []
        for *_, a, b, x in sorted(free, key=lambda f: f[:4])[:want]:
            if take:
                x['by'], x['at'] = w, time.time()
                b['running'][a] = w
                common.touch(ag)
            got.append((a, next(tuple(r) for r in b['rows'] if r[1] == a), x, b['issue']))
        if take:
            common.save()
        return got


# ---- the subscription ------------------------------------------------------------------------------------------------

def too_little(w):
    """None while helper w has enough of its subscription left for another conversation; else (when to look again, why)."""
    i, q = harness.BACKENDS[w], None
    for go in range(3):
        try:
            q = cli_agents.quota(i)
            break
        except cli_limits.Paused as e:
            return time.time() + 30, str(e)
        except Exception as e:
            common.log('%s: its quota could not be read (%d): %s' % (w, go + 1, config.scrub(config.paths(str(e)))[:200]))
            if go == 2:
                return failed(w), "its quota can't be read"   # (longer each time: then no row waits for it)
            time.sleep(10)
    if q is None:
        return None
    windows = (('month', 'monthly', 'month_resets', 'keep_month', 10),
               ('week', 'weekly', 'week_resets', 'keep_week', 10),
               ('five', '5-hour', 'resets', 'keep', 20))
    now = time.time()
    for k, name, at, setting, default in windows:
        left = q.get(k)
        if left is None:
            continue   # a plan without this window (or an older quota mock)
        reset = q.get(at) or 0
        if reset and reset <= now:
            continue   # a reading from before its reset says nothing about the quota now
        keep = i.get(setting, default)
        if left <= keep:
            return max(reset + 60 if reset else now + 3600, now + 300), \
                '%d%% of its %s limit is left, and %d%% is kept' % (left, name, keep)
    return None


def rest(w, until, why):
    REST[w] = until
    note(w, 'resting until %s: %s' % (time.strftime('%H:%M' if until - time.time() < 43200 else '%b %d %H:%M', time.localtime(until)), why))


def failed(w):
    """When a helper that an error stopped may go on: 10 minutes, then twice as long each time, to 5 hours. From the fourth
    on that is past SOON, so the rows don't wait for it."""
    FAILS[w] = FAILS.get(w, 0) + 1
    return time.time() + min(600 * 2 ** (FAILS[w] - 1), 18000)


def note(w, text):
    """The helper's line on the portal, and in the log when it changes."""
    if common.ACTIVITY.get(harness.BACKENDS[w]['agent'], [''])[0] != text:
        common.log('%s: %s' % (w, text))
        common.helper_note(w, text)


# ---- one conversation ------------------------------------------------------------------------------------------------

class Row:
    """One function in a conversation."""
    def __init__(s, w, wt, row, x, issue, matched):
        s.n, s.a, s.size, s.hint = row
        s.x, s.r, s.exact, s.talk = x, x['r'], None, []
        s.args = types.SimpleNamespace(worker=w, issue=issue)
        s.profile = config.harness_profile(harness.BACKENDS.get(w, {}))
        with beta_verifier.row_scope(config.combined_beta(s.profile)):
            s._prepare(wt, row, matched)

    def _prepare(s, wt, row, matched):
        frontier = s.profile in config.FRONTIER_PROFILES
        packet, why, s.rust_chars = harness.profile_packet(wt, row, matched, None, s.profile)
        s.packet = re.sub(r' Base budget per pass: \d+ compiles\.', '', packet)
        if why:
            raise RuntimeError('%s: not tried: %s' % (s.a, why))
        s.s, flags = search.Search({}, frontier), s.r.get('flags') or '/O2'
        s.s.add(s.r['src'], s.r['sym'], flags, "the earlier model's best", compile_compare.compile_text(wt, s.r['src'], s.a, s.r['sym'], flags), counts=False)
        if not s.s.best:
            raise RuntimeError('%s: its best source gave no listing' % s.a)
        if compile_compare.score(s.s.best.out)[2]:
            s.exact = s.s.best
        tried = seeds.attempts(s.r.get('tried'), seeds.near_shared(wt, s.a)[3])
        s.hints = tricks.Hints(frontier)
        b = s.s.best
        fixes = s.hints.before_reply(s.a, (b.rank, b.src, b.sym, b.flags, b.out))
        s.text = '### %s\n%s\n\n%s%s%s' % (s.a, s.packet, search.shown(b, 'The best source so far', frontier, s.packet),
                                           tried, fixes)
        s.event('start')

    def event(s, what, turn=0, usage=(0, 0), **more):
        b = s.exact or s.s.best
        model_calls.log_event(s.args, what, s.a, s.n, turn, b.out, (b.rank,), usage, b.flags, **more)

    def trial(s, wt, text):
        """Compile one function's section of a reply; what to tell the model about it."""
        with beta_verifier.row_scope(config.combined_beta(s.profile)):
            return s._trial(wt, text)

    def _trial(s, wt, text):
        tried, sym, flags, notes = search.candidates(text, SOURCES)
        top = None
        for k, (src, why) in enumerate(tried):
            if (src.strip(), sym, flags) in s.s.files:
                notes.append('`%s` is a file you sent before.' % (why or 'the file'))
                continue
            t, same = s.s.add(src, sym, flags, why, compile_compare.compile_text(wt, src, s.a, sym, flags), base=tried[0][0] if k else None)
            if compile_compare.score(t.out)[2]:
                s.exact = t
                return ''
            if not top or t.rank > top.rank:
                if top:
                    notes.append('Run %d, %s: %s' % (top.n, top.why, s.s.short(top)))
                top = t
            else:
                notes.append('Run %d, %s: %s' % (t.n, t.why, 'same listing as run %d' % same if same is not None else s.s.short(t)))
        if top:
            notes.insert(0, 'Run %d, %s %s:\n%s' % (top.n, top.flags, top.why,
                         compile_compare.feedback(top.out, s.packet, frontier=s.s.frontier)))
        if top is not s.s.best:
            notes.append('The best so far is still run %d (%s), %s.' % (s.s.best.n, s.s.best.why, s.s.short(s.s.best)))
        return '\n'.join(n for n in notes if n)

    def keep(s, w):
        """Its best source where seeds.seed looks, so a later try of the function, by any agent, starts there."""
        b = s.exact or s.s.best
        if b.rank > compile_compare.rank(s.first) or s.exact:
            with open('%s/%s/harness/%s.cpp' % (harness.STATE_DIR, w, s.a), 'w', encoding='utf-8') as f:
                f.write(b.src)

    def result(s, w, usage):
        """The row's result now: its own match, or the miss with the better of the two sources."""
        i, b, r = harness.BACKENDS[w], s.exact or s.s.best, s.r
        eq, tot, exact = compile_compare.score(b.out)
        models = [m for m in (r.get('helped') or '').split(' and ') if m and m != i['model']] + [i['model']]
        spent = [a + c for a, c in zip(r.get('helper_tokens') or [0, 0], usage)]
        out = dict(r, runs=r['runs'] + s.s.runs, helped=' and '.join(models), helper_tokens=spent)
        if exact or b.rank > compile_compare.rank(s.first):
            out.update(exact=exact, score='%d/%d' % (eq, tot), src=b.src, sym=b.sym, flags=b.flags,
                       diff=[l for l in b.out.splitlines() if l.startswith('**')][:3])
        if exact:
            out.update(helper=w, line=config.line(w, i), before=r['src'])   # its commit carries the helper's own Agent line
        else:
            out['tried'] = ((r.get('tried') or []) + s.s.ledger[1:])[-12:]
            seeds.save_miss('%s/%s/harness' % (harness.STATE_DIR, w), out)
        return out

    @property
    def first(s):
        return next(iter(s.s.files.values()))   # the listing it came with


def sections(reply, open_):
    """address -> that function's part of a reply; a lone open function may go without its heading."""
    parts = re.split(r'(?m)^#{2,4}\s*`?(?:0x)?(8[0-9A-Fa-f]{7})`?.*$', reply)
    got = {parts[i].upper(): parts[i + 1] for i in range(1, len(parts) - 1, 2)}
    return got if got or len(open_) != 1 else {open_[0].a: reply}


def ask(w, msgs, usage):
    """One reply; a call that fails is tried once more, unless the subscription's limit is why."""
    try:
        return model_calls.ask(w, msgs, usage)
    except Exception as e:
        common.log('%s: a call failed: %s' % (w, config.scrub(config.paths(str(e)))[:200]))
        if isinstance(e, cli_limits.Paused) or LIMIT.search(str(e)):
            raise
    time.sleep(30)
    return model_calls.ask(w, msgs, usage)


def talk(w, wt, picked, guide, matched, won):
    """One conversation about the picked rows. won(row) is called as soon as a row matches. Returns (rows, what stopped it
    early or None); a row whose source doesn't compile today is left out."""
    i, xs, usage, why = harness.BACKENDS[w], [], [0, 0], None
    with cf.ThreadPoolExecutor(3) as ex:
        for f in [ex.submit(Row, w, wt, row, x, issue, matched) for _, row, x, issue in picked]:
            try:
                xs.append(f.result())
            except Exception as e:
                common.log('%s: left out: %s' % (w, config.scrub(config.paths(str(e)))[:200]))
        if not xs:
            return [], None
        share = lambda: [u // len(xs) for u in usage]
        msgs = [{'role': 'system', 'content': '\n\n'.join([harness.RULES + guide + search.FORMAT, INTRO])},
                {'role': 'user', 'content': '\n\n'.join([x.text for x in xs] + ['Now answer for: ' + ' '.join(x.a for x in xs)])}]
        for x in [x for x in xs if x.exact]:
            won(x, share())
        stall, t0 = 0, time.time()
        for turn in range(1, i['turns'] + 1):
            open_ = [x for x in xs if not x.exact]
            if not open_ or stall >= STALL or time.time() - t0 > TALK:
                break
            common.helper_note(w, 'reply %d of %d on %s' % (turn, i['turns'], ' '.join(x.a for x in open_)))
            model_calls.CALLER.addr = open_[0].a   # (log_call: the Agents page's live view)
            model_calls.CALLER.size = open_[0].size
            model_calls.CALLER.variants = SOURCES - 1
            try:
                reply = ask(w, msgs, usage)
            except Exception as e:
                why = str(e) or type(e).__name__
                break
            finally:
                model_calls.CALLER.addr = model_calls.CALLER.size = model_calls.CALLER.variants = None
            got, was = sections(reply, open_), {x.a: (x.s.best.rank, x.s.runs) for x in open_}
            notes = dict(zip([x.a for x in open_], ex.map(
                lambda x: x.trial(wt, got[x.a]) if x.a in got else 'Your reply had no section for this function.', open_)))
            for x in open_:
                if not x.exact and turn < i['turns']:
                    best = x.s.best
                    notes[x.a] += x.hints.before_reply(x.a, (best.rank, best.src, best.sym, best.flags, best.out))
                x.talk += [{'role': 'assistant', 'content': got.get(x.a, '')}, {'role': 'user', 'content': notes[x.a]}]
                x.event('compile' if x.s.runs > was[x.a][1] else 'format', turn, share(), builds=x.s.runs - was[x.a][1], loop='search')
                if x.exact or x.s.best.rank > was[x.a][0]:
                    x.keep(w)
                if x.exact:
                    won(x, share())
            stall = 0 if any(x.exact or x.s.best.rank > was[x.a][0] for x in open_) else stall + 1
            common.log('%s reply %d: %s' % (w, turn, ', '.join('%s %s' % (x.a, 'EXACT' if x.exact else x.s.short(x.s.best)) for x in open_)))
            now = [x for x in open_ if not x.exact]
            msgs += [{'role': 'assistant', 'content': reply}, {'role': 'user', 'content': '\n\n'.join(
                ['### %s\n%s' % (x.a, notes[x.a]) for x in now] +
                [('Matched, drop them: %s. ' % ' '.join(x.a for x in open_ if x.exact) if len(now) < len(open_) else '') +
                 'Next round, for: %s. A whole file and up to %d variants each; new explanations, not repeats.' % (' '.join(x.a for x in now), SOURCES - 1)])}]
        for x in xs:
            x.usage = share()
            x.event('done', 0, x.usage, runs=x.s.runs, replies=len(x.talk) // 2, loop='search',
                    harness_profile=x.profile, related_fixes=x.hints.picked, rust_chars=x.rust_chars)
            with open('%s/%s/harness/%s.json' % (harness.STATE_DIR, w, x.a), 'w', encoding='utf-8') as f:
                json.dump(x.talk, f, indent=1)
    return xs, why


# ---- the helper's thread ---------------------------------------------------------------------------------------------

def deliver(ag, x, r):
    """Row x's result where its batch is now (a PR sent out meanwhile moves running rows to a new number, not to a new dict)."""
    with common.LOCK:
        b = next((b for b in ag.batches if (b.get('line') or {}).get(r['addr']) is x), None)
        if b:
            end(b, r['addr'], r)
            common.touch(ag)
            common.save()
            common.LOCK.notify_all()


def step(ag, w):
    """One look at the line, and a conversation when there is a group for it; seconds to wait before the next look."""
    if ag.name in common.IDLE:   # its rows are being released (idle_release)
        return 15
    sweep(ag)
    if time.time() < REST.get(w, 0):
        return 30
    if REST.pop(w, None):
        note(w, 'waiting for a close miss of %s' % ag.name.capitalize())
    if holds.on_hold() or not pick(ag, w, take=False):
        return 15
    if pause := cli_limits.paused(harness.BACKENDS[w]):
        note(w, pause)
        return 30
    if low := too_little(w):
        rest(w, *low)
        return 5
    picked, me, why = pick(ag, w), harness.BACKENDS[w]['agent'], 'it stopped on an error'
    if not picked:   # (another helper took them meanwhile)
        return 15
    common.log('%s takes %s' % (w, ' '.join('%s (%s)' % (a, x['r']['score']) for a, _, x, _ in picked)))

    def won(row, usage):
        common.log('%s %s EXACT in %s compiles' % (w, row.a, row.s.runs))
        deliver(ag, row.x, row.result(w, usage))
    try:
        rows, why = talk(w, common.CPP_CLONE, picked, holds.current_guide(), ag.matched, won)
        with common.LOCK:
            for row in rows:
                if not row.exact:   # the next helper, if any, goes on from the better source
                    row.x['r'] = row.result(w, row.usage)
        common.log('%s: %d of %d matched' % (w, sum(bool(r.exact) for r in rows), len(picked)))
    finally:
        with common.LOCK:
            for _, _, x, _ in picked:
                x.pop('by', None), x.pop('at', None)
                if not why:   # (one it stopped on keeps its place: WAIT counts from when it came)
                    x['since'] = time.time()
                    x['tried'].append(me)
            common.save()
    if why:
        m, until = re.search(r'\[reset (\d{10,13})\]', why), 0
        if m:
            until = int(m[1]) / (1000 if len(m[1]) == 13 else 1) + 60
        elif LIMIT.search(why) and not cli_limits.paused(harness.BACKENDS[w]):
            try:
                until = ((cli_agents.quota(harness.BACKENDS[w]) or {}).get('resets') or 0) + 60
            except Exception:
                pass
        rest(w, until if until > time.time() else failed(w), 'its calls failed (%s)' % config.scrub(config.paths(why))[:90])
        sweep(ag)
        return 5
    FAILS.pop(w, None)
    note(w, 'waiting for a close miss of %s' % ag.name.capitalize())
    sweep(ag)
    return 1


def look(ag, w):
    """step, whatever happens in it: an error rests the helper, and sweep hands its rows on."""
    try:
        return step(ag, w)
    except Exception as e:
        common.log('%s error: %s' % (w, config.scrub(config.paths(str(e)))[:300]))
        REST[w] = failed(w)
        return 30


def run(ag, w):
    while True:
        time.sleep(5 if common.regular_paused() else look(ag, w))
