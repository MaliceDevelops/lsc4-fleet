"""C++ ownership for the portal's size chart. Read claims, hand-outs and open PRs without posting.
The Rust index supplies addresses. Its system restrictions do not apply to C++.
"""
import datetime, glob, json, os, sys, time
# the app's folder (this file is in lsc4fleet/batches/)
HERE = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, HERE)
from lsc4fleet.core import config  # noqa: E402


def classify(addresses, matched, mine, taken, me, own_prs, all_prs, others):
    """Prefer live claims over PR mentions and PRs over hand-out tables."""
    out = {}
    for a in addresses:
        if a in matched:
            continue
        if a in mine or a in taken and taken[a][0].lower() == me.lower():
            out[a] = 'yours'
        elif a in taken:
            out[a] = 'claimed'
        elif a in own_prs:
            out[a] = 'yours'
        elif a in all_prs:
            out[a] = 'pr'
        elif a in others:
            out[a] = 'handout'
        else:
            out[a] = 'open'
    return out


def retrying(run, waits=(5, 15)):
    """nextbatch's run, a failed command tried again after each wait: GitHub sometimes cuts gh's read of every open issue
    short ("unexpected end of JSON input", 12-15). Safe only because holders.py reads and posts nothing."""
    def again(*a, **k):
        for w in waits:
            try:
                return run(*a, **k)
            except SystemExit:
                time.sleep(w)
        return run(*a, **k)
    return again


def main():
    os.chdir(HERE)   # (not the clone, as the fleet runs it: nextbatch finds its files from __file__, and runs git and gh by name)
    if len(sys.argv)!=2:
        raise RuntimeError('A verified picker snapshot is required')
    ns = {'__name__': 'nb', '__file__': sys.argv[1] + '/tools/nextbatch.py'}
    with open(ns['__file__'], encoding='utf-8') as src:
        exec(compile(src.read(), 'nb', 'exec'), ns)
    ns['run'] = retrying(ns['run'])   # gh_json and the rest look run up here at call time
    CPP, me, rows_of = ns['CPP'], config.me(), lambda i: {m.group(1).upper() for m in ns['ANY_ROW'].finditer(i['body'] or '')}
    issues = ns['full_comments'](CPP, ns['gh_json']('issue', 'list', '-R', CPP, '--state', 'open', '--limit', '200',
                                                    '--json', 'number,title,body,comments,author,createdAt'))
    h = ns['first_each'](issues).get(me) or {'number': None}
    prs = ns['gh_json']('pr', 'list', '-R', CPP, '--state', 'open', '--limit', '200',
                        '--json', 'number,title,body,author,files')
    own_prs = ns['pr_text']([p for p in prs if (p.get('author') or {}).get('login', '').lower() == me.lower()])
    all_prs = ns['pr_text'](prs)   # classify checks your own PRs first
    matched = {x.upper() for x in ns['HEX'].findall(ns['raw']('matches.csv'))}
    now = datetime.datetime.now(datetime.timezone.utc)
    taken = {k: c for i in issues for k, c in ns['cpp_claims'](i['comments'], now).items()}
    others = {a for i in issues if i['number'] != h['number'] and (i.get('author') or {}).get('login') in ns['MANAGERS']
              and ('holds_rows' not in ns or ns['holds_rows'](i, now))
              for a in rows_of(i) - ns['cpp_released'](i)}
    mine = set()   # rows a fleet batch runs now or a first-list queues for its next claim
    for f in glob.glob(config.STATE + '/fleet-state-*.json'):
        for k, batches in json.load(open(f, encoding='utf-8')).items():
            mine |= {a.upper() for b in batches if not k.startswith('_') and not b.get('settled')
                     for a in list(b.get('queue', [])) + list(b.get('running', []))}
    for f in glob.glob(config.STATE + '/*-first.txt'):
        mine |= {l.strip().upper() for l in open(f, encoding='utf-8') if l.strip()}
    addresses = (f['address'].upper() for f in ns['local_csv'](ns['INDEX'])
                 if f['status'] != 'not code' and not f['status'].startswith('part of'))
    print(json.dumps(classify(addresses, matched, mine, taken, me, own_prs, all_prs, others)))


def selftest():
    taken = {'B': ('MaliceDevelops', 'muse', 't'), 'C': ('vexel-ac', '', 't'), 'I': ('pixlflip', '', 't')}
    v = classify('ABCDEFGHI', {'A'}, {'H'}, taken, 'malicedevelops', 'F', 'D F I', {'G', 'H'})
    assert v == {'B': 'yours', 'C': 'claimed', 'D': 'pr', 'E': 'open', 'F': 'yours', 'G': 'handout',
                 'H': 'yours', 'I': 'claimed'}, v
    calls = []
    def flaky(*a, **k):   # nextbatch's run: sys.exit on a failed command
        calls.append(a)
        if len(calls) < 3:
            sys.exit('gh issue list -R failed: unexpected end of JSON input')
        return '[]'
    assert retrying(flaky, (0, 0))('gh', 'issue', 'list') == '[]' and len(calls) == 3
    def down(*a, **k):
        calls.append(a)
        sys.exit('gh: 401')
    calls.clear()
    try:   # fails every time: the third failure is the answer
        retrying(down, (0, 0))('gh')
        raise AssertionError('no error')
    except SystemExit:
        assert len(calls) == 3
    print('selftest ok')


def cli():
    """The command line: scripts/holders.py runs this."""
    selftest() if sys.argv[1:] == ['--selftest'] else main()
