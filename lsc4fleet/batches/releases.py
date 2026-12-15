"""Rows handed back on the claim issue: misses, with what was tried, and rows not finished."""
import os, re
from lsc4fleet.core import config
from lsc4fleet.matching import harness
from lsc4fleet.core import common


def words(diff):
    """'** addr  ours | theirs' lines as `ours` | `theirs` pairs, made inert (config.plain): a model's #pragma message can
    print a line that starts with ** too, and the repo's match.py prints them, so neither can close the code span, @mention
    or link in the comment."""
    out = []
    for l in diff:
        p = l[2:].strip().split(None, 1)
        ours, _, theirs = (p[1] if len(p) > 1 else '').partition('|')
        out.append('`%s` | `%s`' % (config.plain(config.paths(ours.strip())), config.plain(config.paths(theirs.strip()))))
    # A release comment is also machine input. Preserve each hex value but
    # prevent the claim parser from collecting branch targets as new rows.
    return re.sub(r'\b(0x)?(8[0-9a-f]{3})([0-9a-f]{4})\b', r'\1\2_\3', '; '.join(out), flags=re.I)


def hand_back(ag):
    """state/<agent>-hand-back, written by hand: at this start, the current batch's rows not finished (a restart has put
    the running ones back in its queue) go back on the issue, the file's text their reason; its matches stay and open
    its PR. The file goes, so the next start keeps its batch. For a batch of rows not worth running."""
    f, b = '%s/%s-hand-back' % (common.STATE_DIR, ag.name), ag.cur()
    if not os.path.exists(f) or not b:
        return
    why = ' '.join(open(f, encoding='utf-8').read().split())
    left, b['queue'] = b['queue'], []
    release(ag, b, [dict(addr=a, untried=True) for a in left],
            ('%s batch %d hands these %d rows back unfinished: %s' % (ag.name.capitalize(), b['num'], len(left), why),
             'other: handed back unfinished: ' + why))
    with common.LOCK:
        common.save()
    os.remove(f)
    common.log('%s batch %d: handed back %d unfinished rows (%s)' % (ag.name, b['num'], len(left), why))


def spent(ag, misses):
    """The budget the missed rows had, in words: each of the two loops has its own, and a batch can hold rows of both."""
    from lsc4fleet.matching import search
    by = {r.get('loop') == 'search' for r in misses if r.get('runs')} or {harness.BACKENDS.get(ag.keys[0], {}).get('loop') == 'search'}
    own = ('up to two fresh conversations of up to 8 rounds each (plus up to %d more while the score still rises) and 10-15 '
           'compile runs, each from the best earlier source' % harness.EXTRA)
    return '; or, on the harness\'s other loop, '.join([own] * (False in by) + [
        search.describe_budget(harness.BACKENDS.get(ag.keys[0], {}))] * (True in by))


def release(ag, b, misses, why=None):
    """why: (the comment's opening line, the gave-up line after "gave up: ", reason first) when these rows didn't simply miss."""
    if not misses:
        return
    misses = sorted(misses, key=lambda r: int(r['addr'], 16))
    inside = [r for r in misses if r.get('skipped')] if not why else []
    if inside:   # (harness_feedback.cannot_match: no model call was spent on them)
        release(ag, b, inside, ('%s batch %d did not try these %d rows: no compile of one function can match the game\'s words at '
                                'them, for the reason given. The inside of another function is matched as that function\'s source, '
                                'with its symbol as Sub_<its address>+0x<offset> (as Sub_8295C228+0x74 is).'
                                % (ag.name.capitalize(), b['num'], len(inside)), 'other: no compile can match it, not tried'))
        misses = [r for r in misses if not r.get('skipped')]
        if not misses:
            return
    if common.routed(ag) and not why:
        excluded=[r for r in misses if r.get('excluded')]
        if excluded:
            release(ag,b,excluded,('Batch %d recovery. No validated eligible boundary in the current function index.'%b['num'],
                'other: excluded during index validation, no new attempt'))
            misses=[r for r in misses if not r.get('excluded')]
            if not misses:
                return
        why=('Batch %d. Best comparisons after the available solver attempts.'%b['num'],
             'out-of-budget: no verified EXACT within the available experiments')
    out = ['release ' + ' '.join(r['addr'] for r in misses), '',
           why[0] if why else
           '%s batch %d missed these %d rows within the harness budget: %s. '
           'Their best sources stay on %s\'s machine. Differing words are written as ours | the game\'s.'
           % (ag.name.capitalize(), b['num'], len(misses), spent(ag, misses), config.me()), '']
    for r in misses:
        out.append('- %s: %s' % (r['addr'], 'not tried: ' + r['skipped'] if r.get('skipped') else 'not started' if r.get('untried') else
                                 'still running on %s, not finished' % r['stopped'] if r.get('stopped') else
                                 'the model calls kept failing; not tried' if r.get('error') else
                                 'best %s.%s%s' % (r['score'], ' First differing words: ' + words(r['diff']) if r.get('diff') else '',
                                                   ' Also given one more conversation on %s.' % r['helped'] if r.get('helped') else '')))
    out += ['', 'gave up: ' + (why[1] if why else 'out-of-budget: missed within the harness budget above'),
            '', 'Agent: ' + ag.line]
    url = common.gh_body(['issue', 'comment', b['issue'], '-R', common.CPP], '\n'.join(out))
    with common.LOCK:   # saved as it posts: a restart before some later save posted the same release again
        b['released'] += [r['addr'] for r in misses]
        b.setdefault('release_urls', []).append(url)
        if common.routed(ag):
            b.setdefault('pending_notes',[]).append((url,len(misses),why[1]))
        common.save()
    common.log('%s batch %d: released %d (%s)' % (ag.name, b['num'], len(misses), url))
    if common.routed(ag):
        release_notes(ag,b)


def release_notes(ag,b):
    while b.get('pending_notes'):
        url,n,reason=b['pending_notes'][0]
        common.gh_body(['issue','comment',b['issue'],'-R',common.CPP],
                'Batch %d · [Returned %d rows](%s) · %s.\n\nAgent: %s'%(b['num'],n,url,reason,ag.line))
        with common.LOCK:
            b['pending_notes'].pop(0)
            common.save()
