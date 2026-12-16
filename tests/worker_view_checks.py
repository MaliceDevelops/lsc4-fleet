"""worker_view.py's own checks, moved out of it. They swap its functions for stubs and point it at folders of their own, so they
run in a process of their own: tests/test_selftests.py starts this file.   python -I tests/worker_view_checks.py"""
import collections, ctypes, glob, json, os, re, statistics, sys, threading, time
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))   # the repo root
from lsc4fleet.core import config
from lsc4fleet.portal import worker_view


def selftest():
    import tempfile
    ev = lambda t, a, what, **k: dict({'t': t, 'addr': a, 'what': what, 'best': -1.0, 'tok': [0, 0]}, **k)
    t = 1e9
    events = [ev(t - 900, 'A', 'start'), ev(t - 800, 'A', 'error'),                     # an earlier try, forgotten
              ev(t - 400, 'A', 'start', best=.5, eq=3, tot=9), ev(t - 350, 'A', 'compile', builds=3, best=.8, eq=7, tot=9, tok=[10, 5], loop='search', pass_no=2),
              ev(t - 100, 'A', 'compile', builds=1, best=.8, eq=2, tot=9, tok=[20, 9]), ev(t - 90, 'A', 'empty', best=.8, tok=[30, 9]),
              ev(t - 50, 'B', 'start'), ev(t - 40, 'B', 'error'), ev(t - 60, 'C', 'start'), ev(t - 5000, 'F', 'start'), ev(t - 6000, 'G', 'start')]
    calls = [ev(t - 80, 'A', 'ask'), ev(t - 70, 'A', 'failed', code=502, why='502 Bad Gateway'), ev(t - 30, 'A', 'ask'),
             ev(t - 55, 'C', 'ask'), ev(t - 20, 'C', 'reply', secs=35, tok=[100, 500])]
    r = worker_view.fold(events, calls)
    a = r['A']
    assert (a['compiles'], a['replies'], a['empty'], a['failed'], a['restarts'], a['best'], a['tok']) == (4, 3, 1, 1, 1, [7, 9], [30, 9]), a
    assert a['phase'] == 'ask' and a['since'] == t - 30 and a['start'] == t - 400 and r['C']['phase'] == 'reply' and r['B']['error'] and r['B']['failed'] is None
    on = worker_view.fold([ev(t - 50, 'H', 'start', carried=[57, 12]), ev(t - 40, 'H', 'compile', builds=2)], [])['H']
    # (a restart: its counts go on)
    assert (on['compiles'], on['replies']) == (59, 13), on
    with tempfile.TemporaryDirectory() as d:
        os.mkdir(d + '/x')
        a = {'name': 'x', 'jobs': 10, 'adaptive': True, 'keys': ['x_1', 'x_2']}
        assert worker_view.paces(a, d) == [] and worker_view.per_key(a, d) == 10   # nothing known before its first call
        with open(d + '/x/pace1.json', 'w') as f:
            json.dump(dict(at=t, limit=12, rows=15, running=11, waiting=2, note='it kept up', last={}), f)
        assert worker_view.paces(a, d) == [dict(limit=12, rows=15, running=11, waiting=2, note='it kept up')] and worker_view.per_key(a, d) == 15
        assert worker_view.paces(dict(a, adaptive=False), d) is None and worker_view.per_key(dict(a, adaptive=False), d) == 10
    b = {'num': 2, 'issue': '1', 'final': False, 'pr': None, 'rows': [['-', x, 64, ''] for x in 'ABCDEFG'], 'released': [],
         'running': {'A': 'x', 'F': 'x', 'G': 'x'}, 'queue': ['B', 'C', 'E'],   # saved before C began; G ran before a restart
         'results': {'D': {'exact': True, 'score': '9/9', 'runs': 4, 'replies': 2, 'tokens': [7, 8], 'secs': 60, 'key': 'x'}}}
    got = {x['addr']: x for x in worker_view.batch_rows('x', b, {'x': r}, t - 5500, t)}
    assert {k: v['state'] for k, v in got.items()} == dict(A='running', B='error', C='running', D='exact', E='queued', F='running', G='queued')
    assert got['F']['phase'] == 'quiet' and got['D']['best'] == [9, 9] and got['D']['secs'] == 60 and got['E']['worker'] is None
    assert {x['state'] for x in worker_view.batch_rows('x', b, {'x': r}, None, t) if x['addr'] in 'AFG'} == {'stopped'}
    again = worker_view.fold([ev(t - 5000, 'E', 'start'), ev(t - 4900, 'E', 'compile', builds=4, best=.9, eq=9, tot=10), ev(t - 4800, 'E', 'done', runs=200)], [])
    e = next(x for x in worker_view.batch_rows('x', b, {'x': again}, t - 5500, t) if x['addr'] == 'E')
    assert e['state'] == 'queued' and e.get('phase') is None and e['worker'] is None   # missed in an earlier batch, claimed again: waiting, not quiet
    p = worker_view.provider(calls, events, t)
    assert (p['replies'], p['empty'], p['codes'], p['median'], p['out_tpm'], p['compiles']) == (2, 1, {502: 1}, 35, 100, 1), p
    assert worker_view.provider([], [], t)['median'] is None
    with tempfile.TemporaryDirectory() as d:
        os.makedirs(d + '/x/harness')
        with open(d + '/x/harness/events.jsonl', 'w', encoding='utf-8') as f:
            f.write(''.join(json.dumps(e) + '\n' for e in events) + '{"t": 1')   # a line still being written
        config.write(d + '/fleet-state-x.json', {'x': [b], '_activity': {'x': ['busy', t]}})
        config.write(d + '/x/spending1.json', [[t - 4000, 10], [t - 3700, 11], [t - 100, 14.5]])
        s = {'agents': [{'name': 'x', 'connect': 'direct', 'api_model': 'm', 'jobs': 4, 'keys': ['x_1'], 'usd_per_hour': 13}]}
        v = worker_view.view({'x': t - 5500}, d, s, t)
        assert v['agents'][0]['mode'] == 'Standard'
        config.write(d + '/fleet-state-y.json', {'y': [dict(b, num=1, final=True), dict(b, pr=123, draft=True, pushed=['D'])]})
        mixed = dict(agents=s['agents'] + [dict(s['agents'][0], name='y', rolling=True, pr_rows=35),
                                          dict(s['agents'][0], name='muse', rolling=True, overnight=True)])
        snapshot = worker_view.view({'x': 0, 'y': 0, 'muse': 0}, d, mixed, t)
        assert [a['mode'] for a in snapshot['agents']] == ['Standard', 'Rolling', 'Rolling']
        assert snapshot['agents'][1]['prRows'] == 35
        matches = {(r['agent'], r['batch']): r for r in snapshot['rows'] if r['addr'] == 'D'}
        assert set(matches) == {('x', 2), ('y', 1), ('y', 2)}
        assert matches['y', 2]['draft'] and matches['y', 2]['pushed'] and matches['y', 2]['pr'] == 123
        assert not matches['x', 2]['pushed']
        assert len(v['rows']) == 7 and v['agents'][0]['spending'] == {'usd': 3.5, 'limit': 13, 'at': t - 100} and v['agents'][0]['slots'] == 4
        with open(d + '/x/harness/events.jsonl', 'a', encoding='utf-8') as f:
            f.write('}\n' + json.dumps(ev(t - 10, 'E', 'start')) + '\n')
        assert next(x for x in worker_view.view({'x': 0}, d, s, t)['rows'] if x['addr'] == 'E')['start'] == t - 10   # only the new lines were read
        assert 'x_1' not in json.dumps(v)
        # A routed worker can be active without any personal claims. Count its model calls just once.
        os.makedirs(d + '/expert/harness')
        with open(d + '/expert/harness/events.jsonl', 'w', encoding='utf-8') as f:
            for e in (ev(t - 20, 'A', 'start'), ev(t - 2, 'A', 'compile', builds=4)):
                f.write(json.dumps(e) + '\n')
        b.update(routes={'A': {'first': 'expert'}}, visits={'A': ['expert']})
        b['running']['A'] = 'expert'
        config.write(d + '/fleet-state-x.json', {'x': [b]})
        expert = dict(name='expert', connect='claude-cli', size_bands=[], jobs=1)
        routed = worker_view.view({'x': 0, 'expert': 0}, d, dict(agents=s['agents'] + [expert]), t)
        assert routed['agents'][0]['provider'] == v['agents'][0]['provider']
        assert routed['agents'][1]['provider']['compiles'] == 4
        active = next(r for r in routed['rows'] if r['addr'] == 'A')
        assert (active['actor'], active['path'], active['agent'], active['state']) == ('expert', ['expert'], 'x', 'running')
    print('selftest ok')


if __name__ == '__main__':
    selftest()
