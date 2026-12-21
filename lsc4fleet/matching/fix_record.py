"""What closed each match, for the C++ repo's fixes/ folder: its tools/learn.py shrinks the fix from the last draft to the match and
says which steps its own tools know. No model call. harness.work() makes the record in the row's own slot; commits.build() puts
it in the row's commit, and makes it there for a match that has none (a helper's)."""
import json, os, threading, time
from lsc4fleet.core import config, runner
from lsc4fleet.matching import harness

SECS = 180   # for shrinking, and as long again for the checks: on one core most fixes need less in all
MOST = 64 << 10   # bytes a record may have
BUSY = threading.BoundedSemaphore(max(1, (os.cpu_count() or 4) // 4))   # records made at once, one core each


def there(wt):
    """Whether this clone's C++ repo keeps such records."""
    return os.path.isfile(wt + '/tools/learn.py')


def draft(r, worker):
    """The last source before the match that differs from it, or None: learn.py then takes the shared near miss, if any."""
    if r.get('before'):
        return r['before']
    try:
        with open('%s/%s/harness/%s.json' % (harness.STATE_DIR, worker, r['addr']), encoding='utf-8') as f:
            msgs = json.load(f)
        srcs = [harness.parse_reply(m['content'])[0] for m in msgs if m['role'] == 'assistant']
    except (OSError, ValueError, KeyError, TypeError):
        return None
    return next((s for s in reversed(srcs) if s and s.strip() != r['src'].strip()), None)


def checked(addr, text):
    """learn.py's record from what it printed, or None: only this function's, small, and nothing that names this PC or a key."""
    for line in reversed(text.splitlines()):
        if line.startswith('{'):
            try:
                r = json.loads(line)
            except ValueError:
                return None
            ok = (r.get('addr') == addr and isinstance(r.get('status'), str) and isinstance(r.get('steps'), list)
                  and 'not EXACT' not in r['status'] and len(line) <= MOST and config.scrub(line) == line and not config.local(line))
            return r if ok else None
    return None


def make(wt, r, worker):
    """The record of one EXACT result; {} when this clone keeps none or the owner turned records off. It never costs the row its match: when learn.py fails,
    the record only says that the function matched."""
    if not there(wt):
        return {}
    bare = dict(addr=r['addr'], sym=r['sym'], flags=r['flags'].split(), status='not read', steps=[])
    try:
        if config.load().get('record_fixes') is False:   # (read each time: no restart)
            return {}
        with BUSY:
            out = runner.learn(wt, r['addr'], r['src'], draft(r, worker),
                               ['--sym', r['sym'], '--flags', r['flags'], '--secs', str(SECS)], 2 * SECS + 120)
        got = checked(r['addr'], out.stdout)
        if got:
            return got
        why = (out.stderr or out.stdout).strip().splitlines()[-1:] or ['no output']
    except Exception as e:
        why = [str(e)]
    print('%s %s: learn.py gave no record (%s)' % (time.strftime('%H:%M:%S'), r['addr'], config.scrub(why[0])[:160]), flush=True)
    return bare


def text(record):
    """fixes/ADDR.json as learn.py itself writes it."""
    return json.dumps(record, indent=1) + '\n'
