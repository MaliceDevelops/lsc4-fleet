"""Who holds each unmatched function with code, as the team's own picker (nextbatch.py) sees it. Prints JSON
address -> one of: yours (a fleet batch runs it, a first-list queues it, or you claimed it), claimed (someone else's
live claim), pr (named in an open pull request), network (JOIN.md: not handed out yet), not_out (sdk_supplied.csv or
the README's not-here-yet list), handout (in another manager's hand-out table), open (free for you to claim, tried or
not). Read-only: gh reads, posts nothing. The portal's By size table runs it."""
import datetime, glob, json, os, sys
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import config  # noqa: E402


def classify(rows, matched, mine, taken, me, text, network, nothing, others):
    """rows: (address, system) of every function with code. taken: address -> (login, agent, when)."""
    out = {}
    for a, system in rows:
        if a in matched:
            continue
        out[a] = ('yours' if a in mine or a in taken and taken[a][0].lower() == me.lower() else 'claimed' if a in taken
                  else 'pr' if a in text else 'network' if system in network else 'not_out' if a in nothing
                  else 'handout' if a in others else 'open')
    return out


def main():
    os.chdir(HERE)   # (not the clone, as the fleet runs it: nextbatch finds its files from __file__, and runs git and gh by name)
    if len(sys.argv)!=2:
        raise RuntimeError('A verified picker snapshot is required')
    ns = {'__name__': 'nb', '__file__': sys.argv[1] + '/tools/nextbatch.py'}
    with open(ns['__file__'], encoding='utf-8') as src:
        exec(compile(src.read(), 'nb', 'exec'), ns)
    CPP, me, rows_of = ns['CPP'], config.me(), lambda i: {m.group(1).upper() for m in ns['ANY_ROW'].finditer(i['body'] or '')}
    issues = ns['full_comments'](CPP, ns['gh_json']('issue', 'list', '-R', CPP, '--state', 'open', '--limit', '200',
                                                    '--json', 'number,title,body,comments,author'))
    h = ns['first_each'](issues).get(me) or {'number': None}
    text = ns['pr_text'](ns['gh_json']('pr', 'list', '-R', CPP, '--state', 'open', '--limit', '200', '--json', 'number,title,body,author,files'))
    matched = {x.upper() for x in ns['HEX'].findall(ns['raw']('matches.csv'))}
    nothing = ({x.upper() for x in ns['HEX'].findall(ns['raw']('sdk_supplied.csv'))} |
               {x.upper() for x in ns['not_here_yet'](ns['raw']('README.md'))})
    now = datetime.datetime.now(datetime.timezone.utc)
    taken = {k: c for i in issues for k, c in ns['cpp_claims'](i['comments'], now).items()}
    others = {a for i in issues if i['number'] != h['number'] and (i.get('author') or {}).get('login') in ns['MANAGERS']
              for a in rows_of(i) - ns['cpp_released'](i)}
    mine = set()   # rows a fleet batch runs now or a first-list queues for its next claim
    for f in glob.glob(config.STATE + '/fleet-state-*.json'):
        for k, batches in json.load(open(f, encoding='utf-8')).items():
            mine |= {a.upper() for b in batches if not k.startswith('_') and not b.get('settled') for a in list(b.get('queue', [])) + list(b.get('running', []))}
    for f in glob.glob(config.STATE + '/*-first.txt'):
        mine |= {l.strip().upper() for l in open(f, encoding='utf-8') if l.strip()}
    rows = [(f['address'].upper(), f['system']) for f in ns['local_csv'](ns['INDEX'])
            if f['status'] != 'not code' and not f['status'].startswith('part of')]
    print(json.dumps(classify(rows, matched, mine, taken, me, text, ns['NOT_YET'], nothing, others)))


def selftest():
    rows = [('A', 'audio'), ('B', 'audio'), ('C', 'audio'), ('D', 'audio'), ('E', 'network'), ('F', 'audio'),
            ('G', 'audio'), ('H', 'audio'), ('I', 'network')]
    taken = {'B': ('MaliceDevelops', 'muse', 't'), 'C': ('vexel-ac', '', 't'), 'I': ('pixlflip', '', 't')}
    v = classify(rows, {'A'}, {'H'}, taken, 'malicedevelops', 'D PR', {'network'}, {'F'}, {'G', 'H'})
    assert v == {'B': 'yours', 'C': 'claimed', 'D': 'pr', 'E': 'network', 'F': 'not_out', 'G': 'handout', 'H': 'yours',
                 'I': 'claimed'}, v
    print('selftest ok')


if __name__ == '__main__':
    selftest() if sys.argv[1:] == ['--selftest'] else main()
