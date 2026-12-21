"""server.py's own checks, moved out of it. They swap its functions for stubs and point it at folders of their own, so they
run in a process of their own: tests/test_selftests.py starts this file.   python -I tests/server_checks.py"""
import argparse, collections, contextlib, csv, glob, hashlib, hmac, http.server, io, json, os, re, shutil, socket, statistics, subprocess, sys, threading, time, urllib.request
from datetime import datetime, timedelta, timezone
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))   # the repo root
from lsc4fleet.core import acls, config, pinning, runner
from lsc4fleet.matching import litellm_proxies
from lsc4fleet.portal import batch_views, page_state, pr_alerts, server
from lsc4fleet.map import board_payload, map_commands, map_keylock, map_pairing
from lsc4fleet.batches import tools_hold
from lsc4fleet.portal import sessions, settings_api, standing, usage_limits, worker_view


def selftest():
    pinning.PINS = __import__('tempfile').mkdtemp() + '/pins.json'   # (never this PC's own)
    kx = pinning.exe   # the review's case: git, gh and powershell run only by their checked full path
    pinning.exe = lambda n: (_ for _ in ()).throw(RuntimeError('%s changed' % n))
    try:
        page_state.run(['gh', 'api', 'user']); assert False
    except RuntimeError as e:
        assert str(e) == 'gh changed'
    finally:
        pinning.exe = kx
    # the review's PowerShell case: the process list and the toast load modules from Windows' own folder only
    envs, kr, kp, kx, km = [], page_state.run, subprocess.Popen, pinning.exe, os.environ['PSModulePath']
    page_state.run = lambda cmd, timeout=60, env=None: envs.append(env) or ''
    subprocess.Popen, pinning.exe = (lambda *a, **k: envs.append(k['env'])), (lambda n: n)
    os.environ['PSModulePath'] = 'F:\\User Folders\\Documents\\WindowsPowerShell\\Modules'   # (whatever this process has)
    try:
        sessions.processes(); pr_alerts.toast('t', 'x')
    finally:
        page_state.run, subprocess.Popen, pinning.exe, os.environ['PSModulePath'] = kr, kp, kx, km
    assert [e['PSModulePath'] for e in envs] == [pinning.PS_MODULES] * 2 and envs[1]['PORTAL_T1'] == 't', envs
    import tempfile
    # rows by size: totals and matches over the whole list, and Muse's record per size (latest try of each row)
    idx = ('address,size,status\n82000000,16,checked\n82000004,30,not started\n82000008,100,noted\n'
           '8200000C,5000,ported\n82000010,40,not code\n82000014,8,part of 82000000\n')
    res = [{'82000004': {'exact': False, 'runs': 9}}, {'82000004': {'exact': True, 'runs': 3}, '82000008': {'exact': False, 'runs': 5}}]
    spans = {'82000004': 120.0, '82000008': 600.0}
    v = standing.by_size(idx, {'82000000'}, res, spans)
    assert [r['label'] for r in v][:2] == ['up to 32 B', '33-64 B'] and v[-1]['label'] == 'over 4 KB'
    assert v[0]['total'] == 2 and v[0]['bytes'] == 46 and v[0]['matched'] == 1 and v[0]['matched_bytes'] == 16
    assert v[0]['muse'] == {'tried': 1, 'exact': 1, 'compiles': 3, 'minutes': 2.0}
    assert v[2]['total'] == 1 and v[2]['muse'] == {'tried': 1, 'exact': 0, 'compiles': 5, 'minutes': 10.0}
    assert v[1]['total'] == 0 and v[1]['muse'] is None and v[-1]['total'] == 1 and sum(r['total'] for r in v) == 4
    assert v[0]['held'] is None   # holders.py not read yet
    # who holds each row left (holders.py): counted per size, matched rows never
    v = standing.by_size(idx, {'82000000'}, res, spans, {'82000000': 'open', '82000004': 'yours', '82000008': 'pr', '8200000C': 'open'})
    assert v[0]['held'] == {'yours': 1} and v[1]['held'] == {} and v[2]['held'] == {'pr': 1} and v[-1]['held'] == {'open': 1}
    # SDK or linker (sdk_supplied.csv): no C++ to write, so counted on its own and held by no one; matched stays matched
    v = standing.by_size(idx, {'82000000'}, res, spans, {'82000004': 'open', '8200000C': 'open'},
                         sdk={'82000004', '82000000'})
    assert (v[0]['sdk'], v[0]['sdk_bytes'], v[0]['held'], v[0]['matched']) == (1, 30, {}, 1) and v[-1]['sdk'] == 0, v[0]
    assert v[-1]['held'] == {'open': 1} and standing.by_size(idx, set(), [], {})[0]['sdk'] == 0
    # your matches: every file you added to C++ main that is still matched, from git history (a PR's file list stops at 100)
    g, kw, kr, km = tempfile.mkdtemp().replace('\\', '/'), config.CPP_CLONE, config.RUST_CLONE, config.me
    git = lambda *a, who='Tester': page_state.run(['git', '-C', g, *a], env=dict(os.environ, GIT_AUTHOR_NAME='T', GIT_COMMITTER_NAME='T',
                                       GIT_AUTHOR_EMAIL='1+%s@x' % who, GIT_COMMITTER_EMAIL='c@x'))
    os.makedirs(g + '/src'); os.makedirs(g + '/rust/docs/function-index')
    page_state.run(['git', 'init', '-q', g])
    for name, text in (('rust/docs/function-index/functions.csv', 'address,size,status\n82000000,16,x\n82000004,8,x\n'),
                       ('matches.csv', 'address,symbol,flags\n82000000,a,/O2\n82000008,b,/O2\n82000010,c,/O2\n'),
                       ('src/82000000.cpp', ''), ('src/82000004.cpp', ''), ('src/82000010.cpp', '')):
        open(g + '/' + name, 'w').write(text)
    git('add', '.'); git('commit', '-qm', 'mine')
    open(g + '/src/82000008.cpp', 'w').write('')
    git('add', '.'); git('commit', '-qm', 'theirs', who='NotTester')
    git('update-ref', 'refs/remotes/origin/main', 'HEAD')
    config.CPP_CLONE = config.RUST_CLONE = g
    config.me = lambda: 'Tester'
    try:   # 82000004 left matches.csv; 82000008 is someone else's; 82000010 has no size yet
        assert standing.my_cpp_code() == {'fns': 2, 'bytes': 16, 'unsized': 1}, standing.my_cpp_code()
    finally:
        config.CPP_CLONE, config.RUST_CLONE, config.me = kw, kr, km
    assert pr_alerts.pr_issues('105, 68: match rows', '') == [68, 105] and pr_alerts.pr_issues('x', 'Closes #2780\nfixes SuperSloppers/a#9') == [9, 2780]
    assert pr_alerts.pr_issues('no issue here', None) == []
    seen = {}
    assert pr_alerts.pr_changes(seen, 'cpp', [{'number': 1, 'state': 'MERGED'}, {'number': 2, 'state': 'OPEN'}]) == []
    ch = pr_alerts.pr_changes(seen, 'cpp', [{'number': 1, 'state': 'MERGED'}, {'number': 2, 'state': 'MERGED'}])
    assert [(k, p['number']) for k, p in ch] == [('merged', 2)]
    assert pr_alerts.pr_changes(seen, 'cpp', [{'number': 2, 'state': 'MERGED'}]) == []
    p = {'url': 'u', 'commits': [{'committedDate': '2026-12-15T05:00:00Z'}], 'comments': [
        {'author': {'login': 'me'}, 'createdAt': '2026-12-15T06:00:00Z', 'body': 'Note: #3 opens', 'url': 'a'},
        {'author': {'login': 'PVCPC'}, 'createdAt': '2026-12-15T04:00:00Z', 'body': 'fixed since', 'url': 'b'}]}
    assert pr_alerts.held(p, 'me') is None   # your own note, and one older than your last push: nothing waits on you
    p['comments'].append({'author': {'login': 'PVCPC'}, 'createdAt': '2026-12-15T06:30:00Z', 'body': 'Two rows are refused\nmore', 'url': 'c'})
    assert pr_alerts.held(p, 'me') == {'text': 'Two rows are refused\nmore', 'url': 'c'}   # in full, naming no one
    import urllib.error   # the pass: kept over restarts where only this user can read it; /api/* needs it
    td, kt = tempfile.mkdtemp(), config.token_file
    config.token_file = lambda port: td + '/lsc4-fleet/portal-%d.token' % port
    try:
        server.TOKEN[0] = config.new_token(1)
        assert len(server.TOKEN[0]) >= 40 and config.portal_token(1) == server.TOKEN[0] and config.new_token(1) != server.TOKEN[0] and config.portal_token(2) == ''
        kept = config.portal_token(1)   # a start reuses the pass already there: open tabs keep working (#29)
        assert config.portal_pass(1) == kept and config.portal_token(1) == kept
        p2 = config.portal_pass(2)   # none there, or one too short to be a pass: a new one
        assert len(p2) >= 40 and config.portal_token(2) == p2
        open(config.token_file(2), 'w').write('short')
        assert config.portal_pass(2) not in ('short', p2) and len(config.portal_token(2)) >= 40
        server.TOKEN[0] = config.portal_token(1)
        srv = http.server.ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
        threading.Thread(target=srv.serve_forever, daemon=True).start()

        def call(path, hdr, body=None):
            try:
                with urllib.request.urlopen(urllib.request.Request('http://127.0.0.1:%d%s' % (srv.server_port, path), headers=hdr, data=body), timeout=10) as r:
                    return r.status
            except urllib.error.HTTPError as e:
                return e.code

        def answer(path, hdr, body=None, code=200):
            url = 'http://127.0.0.1:%d%s' % (srv.server_port, path)
            try:
                response = urllib.request.urlopen(urllib.request.Request(url, headers=hdr, data=body), timeout=10)
            except urllib.error.HTTPError as e:
                response = e
            with response:
                assert response.code == code, (response.code, response.read())
                return json.load(response)
        post = {'X-Portal': '1', 'Content-Type': 'application/json'}
        for h in ({}, {'X-Portal-Token': ''}, {'X-Portal-Token': server.TOKEN[0][:-1]}, {'X-Portal-Token': server.TOKEN[0] + 'x'}):   # the review's case: no pass
            assert call('/api/state', h) == 403 and call('/api/workers', h) == 403 and call('/api/settings', h) == 403 and call('/api/settings', dict(h, **post), b'{"max_prs": 1}') == 403
        assert call('/api/state', {'X-Portal-Token': server.TOKEN[0]}) == 200
        assert call('/css/base.css', {}) == 200   # its own files hold no secret
        assert call('/api/nothing', dict(post, **{'X-Portal-Token': server.TOKEN[0]}), b'{}') == 404
        kp, board_payload.PORT = board_payload.PORT, srv.server_port   # the PC's own calls (the map's commands) carry it
        try:
            config.token_file = lambda port: td + '/lsc4-fleet/portal-%d.token' % (1 if port == srv.server_port else port)
            assert 'now' in board_payload.portal('/api/state')
            assert config.ours(srv.server_port)   # the review's port case: the portal proves it holds the pass; none is sent
            n = '0123456789abcdef' * 2
            r = json.load(urllib.request.urlopen('http://127.0.0.1:%d/api/hello?n=%s' % (srv.server_port, n), timeout=10))
            assert r == {'proof': config.hello(server.TOKEN[0], n)} and server.TOKEN[0] not in json.dumps(r) and call('/api/hello?n=x', {}) == 200
            seen = []   # another program on the port: it answers anything, and is sent no pass and no body

            class Stranger(http.server.BaseHTTPRequestHandler):
                def do_GET(self):
                    seen.append(dict(self.headers)); b = json.dumps({'proof': 'f' * 64, 'now': 1}).encode()
                    self.send_response(200); self.send_header('Content-Length', str(len(b))); self.end_headers(); self.wfile.write(b)
                do_POST = do_GET

                def log_message(self, *a):
                    pass
            st = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Stranger)
            threading.Thread(target=st.serve_forever, daemon=True).start()
            config.token_file = lambda port: td + '/lsc4-fleet/portal-1.token'   # even with this start's pass in the file for its port
            board_payload.PORT = st.server_port
            assert not config.ours(st.server_port)
            try:
                board_payload.portal('/api/key', {'agent': 'x', 'value': 'sk-x'}); assert False
            except RuntimeError as e:
                assert "isn't this app's own" in str(e)
            assert seen and all('X-Portal-Token' not in h and server.TOKEN[0] not in json.dumps(h) for h in seen), seen
            st.shutdown()
        finally:
            board_payload.PORT = kp
        # Folder warnings are advisory. Only program changes hold Windows starts and jobs.
        g = vars(settings_api)
        ran, jobs, approvals = [], [], []
        folders = [('C:/x/lsc4-fleet', ['Authenticated Users'])]
        programs, policies = [], []
        saved_acl, saved_pending, saved_ok = acls.acl_open, pinning.pending, pinning.pin_ok
        saved_tools = tools_hold.tools_record
        saved_api = {k: g[k] for k in ('HIDDEN', 'STOP', 'fleet_cmd', 'settings_view', 'run_job')}
        acls.acl_open = lambda: folders
        pinning.pending = lambda: (programs, policies)
        pinning.pin_ok = approvals.append
        tools_hold.tools_record = lambda trees=None: None
        g.update(HIDDEN=td + '/hidden.json', STOP=td + '/fleet.stop', fleet_cmd=lambda *a: ran.append(a) or 'started',
                 settings_view=lambda: {}, run_job=lambda name, fn: jobs.append(name))
        try:
            ok = dict(post, **{'X-Portal-Token': server.TOKEN[0]})
            pause = '/api/regular/pause'
            assert call(pause, post, b'{"paused":true}') == 403
            assert call(pause, ok, b'{"paused":"false"}') == 400
            assert answer(pause, ok, b'{"paused":true}') == {'paused': True}
            assert os.path.isfile(td + '/regular.pause')
            assert answer(pause, ok, b'{"paused":false}') == {'paused': False}
            assert not os.path.exists(td + '/regular.pause')
            assert call('/api/acl', {}) == 403
            view = answer('/api/acl', ok)
            assert view['open'] == [['C:/x/lsc4-fleet', ['Authenticated Users']]]
            assert not view['programs'] and not view['policy_changes']
            hide = json.dumps({'box': 'acl', 'key': view['keys']['acl'], 'hide': True}).encode()
            assert answer('/api/hide', ok, hide)['hidden'] == ['acl'] and not approvals
            folders.append(('C:/x/lsc4-fleet/state', ['INTERACTIVE']))
            assert answer('/api/acl', ok)['hidden'] == []
            assert call('/api/hide', ok, hide) == 400
            assert call('/api/acl-fix', ok, b'{}') == 404 and call('/api/acl-ok', ok, b'{}') == 404
            rows = [('git', None, ''), ('git', True, ''), ('git', False, '100% gone')]
            assert [settings_api.check_line(r) for r in rows] == ['\u2026 git', 'ok git  ', 'NO git  100% gone']
            actions = [('up', '--up'), ('restart', '--restart')]
            kinds = ('check', 'setup', 'test', 'dryrun')
            for act, _ in actions:
                assert call('/api/fleet', ok, json.dumps({'action': act}).encode()) == 200
            for kind in kinds:
                assert call('/api/job', ok, json.dumps({'kind': kind}).encode()) == 200
            assert ran == [(arg,) for _, arg in actions] and jobs == list(kinds)
            for route in ('/api/programs-ok', '/api/cli-settings-ok'):
                assert call(route, post, b'{}') == 403
                assert call(route, ok, b'{"seen": []}') == 400
            programs.append(('C:/x/git.exe', ['(changed: sha256 abc)']))
            policies.append(('C:/ProgramData/OpenAI/Codex', ['(machine-wide settings changed)']))
            view = answer('/api/acl', ok)
            program_ok = json.dumps({'seen': view['programs']}).encode()
            policy_ok = json.dumps({'seen': view['policy_changes']}).encode()
            assert call('/api/programs-ok', ok, policy_ok) == 400
            assert call('/api/cli-settings-ok', ok, program_ok) == 400
            programs[0] = ('C:/x/git.exe', ['(changed: sha256 def)'])
            assert call('/api/programs-ok', ok, program_ok) == 400 and not approvals
            if os.name == 'nt':
                for act, _ in actions:
                    assert call('/api/fleet', ok, json.dumps({'action': act}).encode()) == 400
                for kind in kinds:
                    assert call('/api/job', ok, json.dumps({'kind': kind}).encode()) == 400
                assert len(ran) == len(actions) and jobs == list(kinds)
            assert call('/api/fleet', ok, b'{"action": "stop"}') == 200 and ran[-1] == ('--stop',)
            view = answer('/api/acl', ok)
            program_ok = json.dumps({'seen': view['programs']}).encode()

            def cannot_write(*args):
                raise PermissionError(13, 'Permission denied', 'state/pins.json.lock')

            pinning.pin_ok = cannot_write
            error = answer('/api/programs-ok', ok, program_ok, code=500)['error']
            assert 'Permission denied' in error and 'pins.json.lock' in error
            pinning.pin_ok = approvals.append
            assert call('/api/programs-ok', ok, program_ok) == 200
            assert call('/api/cli-settings-ok', ok, policy_ok) == 200
            assert approvals == [view['programs'], view['policy_changes']]
            programs.clear()
            assert call('/api/job', ok, b'{"kind": "check"}') == 200
            g['run_job'] = cannot_write
            error = answer('/api/job', ok, b'{"kind": "check"}', code=500)['error']
            assert 'PermissionError' in error and 'pins.json.lock' in error
        finally:
            acls.acl_open, pinning.pending, pinning.pin_ok = saved_acl, saved_pending, saved_ok
            tools_hold.tools_record = saved_tools
            g.update(saved_api)
        srv.shutdown()
    finally:
        config.token_file, server.TOKEN[0] = kt, ''
    d = tempfile.mkdtemp()
    open(d + '/rows.tsv', 'w', encoding='utf-8').write('1\tA\t8\n2\tb\t8\n3\tC\t8\nbad line\n')
    ev = [{'t': 5, 'addr': 'A', 'what': 'done', 'exact': True},   # an earlier pass: before the process started
          {'t': 20, 'addr': 'A', 'what': 'start'}, {'t': 30, 'addr': 'A', 'what': 'done', 'exact': True},
          {'t': 21, 'addr': 'B', 'what': 'start'}, {'t': 31, 'addr': 'B', 'what': 'done', 'exact': False},
          {'t': 22, 'addr': 'C', 'what': 'start'}, {'t': 23, 'addr': 'C', 'what': 'compile'}]
    assert batch_views.claim_progress('python harness.py --rows %s/rows.tsv --worker muse --passes 2' % d, 10, ev) == \
        {'total': 3, 'done': 2, 'exact': 1, 'running': 1, 'rounds': 8, 'passes': 2}
    assert batch_views.claim_progress('python harness.py --rows %s/rows.tsv --rounds 5' % d, 10, ev[:1]) == \
        {'total': 3, 'done': 0, 'exact': 0, 'running': 0, 'rounds': 5, 'passes': 1}
    assert batch_views.claim_progress('python harness.py --worker muse', 10, ev) is None and batch_views.claim_progress('--rows nope.tsv', 0, ev) is None
    assert sessions.created_at({'CreationDate': '/Date(1765465200000)/'}) == 1765465200 and sessions.created_at({}) == 0
    json.dump({'muse': [{'num': 1, 'final': True, 'rows': [['-', 'A', 4, '']], 'results': {}, 'running': {}},
                        {'num': 2, 'final': False, 'rows': [['-', a, 4, ''] for a in ('D', 'C', 'B', 'A')],
                         'running': {'C': 'muse2'},
                         'results': {'A': {'exact': True, 'key': 'muse'}, 'B': {'exact': False, 'key': 'muse2'}}}]},
              open(d + '/fl.json', 'w'))
    fc = 'python fleet.py --fleet muse=muse,muse2:200:3 --fleet ergo=ergo:60:2'
    assert batch_views.fleet_progress(fc, 'muse2', d + '/fl.json') == \
        {'total': 4, 'done': 1, 'exact': 0, 'running': 1, 'mine': True, 'cells': 'mr', 'rowof': {'C': 3}, 'rounds': 8, 'passes': 2, 'batch': 2}
    assert batch_views.fleet_progress(fc, 'muse', d + '/fl.json') == \
        {'total': 4, 'done': 1, 'exact': 1, 'running': 0, 'mine': True, 'cells': 'e', 'rowof': {}, 'rounds': 8, 'passes': 2, 'batch': 2}
    sessions.EVENTS['t-muse'] = [{'t': 1.0, 'addr': 'A', 'what': 'start'}, {'t': 2.0, 'addr': 'D', 'what': 'start'},   # batch 1's tries: not this clock
                        {'t': 5.0, 'addr': 'A', 'what': 'start'}, {'t': 9.0, 'addr': 'A', 'what': 'done'},
                        {'t': 3.0, 'addr': 'Z', 'what': 'start'},   # Z: not in the batch
                        {'t': time.time() - 60, 'addr': 'Y', 'what': 'done', 'exact': True}]   # Y: an earlier batch's, 1 min ago
    setup = {'muse': dict(keys=2, jobs=4, claim=200, stop_at=9e9, workers=['t-muse'])}
    assert batch_views.fleet_timeline(d + '/fl.json', setup) == [{'keys': 2, 'jobs': 4, 'adaptive': None, 'claim': 200, 'stop_at': 9e9, 'pace': 2, 'pace_exact': 2,
                                               'agent': 'muse', 'started': 5.0, 'ended': None, 'batch': 2, 'issue': None, 'pr': None, 'final': False,
                                               'cells': 'emrq', 'tips': [['A', 4, 'muse', None], ['B', 4, 'muse2', None],
                                                                                 ['C', 4, 'muse2', None], ['D', 4, None, None]],
                                               'activity': None, 'bytes': 16, 'exact_bytes': 4}]
    del sessions.EVENTS['t-muse']
    assert batch_views.fleet_progress(fc, 'ergo', d + '/fl.json') is None and batch_views.fleet_progress(fc, 'muse9', d + '/fl.json') is None
    json.dump({'ergo': [{'num': 9, 'final': True, 'pr': None, 'rows': [['-', 'A', 4, '']], 'running': {}, 'results': {}}]},
              open(d + '/fl.json', 'w'))
    assert batch_views.fleet_timeline(d + '/fl.json', {}) == []   # released with nothing to PR: no strip
    json.dump({'opencode': [{'num': 1, 'final': True, 'settled': True, 'pr': 523, 'rows': [['-', 'A', 4, '']],
                             'running': {}, 'results': {}}]}, open(d + '/fl.json', 'w'))
    assert batch_views.fleet_timeline(d + '/fl.json', {}) == []   # settled: its matches are in the PR and the rest released
    json.dump({'_activity': {'ergo': ['claiming 60 rows', 100.0]}, 'ergo': []}, open(d + '/fl.json', 'w'))
    assert batch_views.fleet_progress(fc, 'ergo', d + '/fl.json') == {'activity': 'claiming 60 rows', 'since': 100.0}
    json.dump({'muse': [], '_activity': {'muse': ['a', 1.0]}}, open(d + '/fleet-state-muse.json', 'w'))
    json.dump({'ergo': [], '_activity': {'ergo': ['b', 2.0]}}, open(d + '/fleet-state-ergo.json', 'w'))
    assert batch_views.fleet_state(d + '/fleet-state-*.json') == {'muse': [], 'ergo': [], '_activity': {'muse': ['a', 1.0], 'ergo': ['b', 2.0]}}
    assert batch_views.helper_activity('ergo', d + '/fleet-state-*.json') == {'activity': 'b', 'since': 2.0}
    assert batch_views.helper_activity('big', d + '/fleet-state-*.json') is None and batch_views.helper_activity('x', d + '/none-*.json') is None
    p = d + '/events.jsonl'
    now = time.time()
    with open(p, 'w', encoding='utf-8') as fh:
        fh.write(json.dumps({'t': now - 50, 'addr': 'A', 'n': '3', 'what': 'start', 'best': -1.0}) + '\n')
        fh.write(json.dumps({'t': now - 40, 'addr': 'A', 'what': 'compile', 'round': 1, 'eq': 3, 'tot': 9, 'best': 0.33, 'tok': [10, 5]}) + '\n')
        fh.write('{"t": %s, "addr": "A", "what": "comp' % now)  # half written
    fo = sessions.Follow(p)
    ev = sessions.jsonl(fo.read())
    hv = sessions.harness_view(ev, now)
    assert len(hv['active']) == 1 and hv['active'][0]['compiles'][0][1:3] == [3, 9] and hv['today']['tok'] == [10, 5]
    assert sessions.harness_view(ev, now, born=now - 45)['active'] == []   # started before the running process: a stopped run
    assert sessions.harness_view(ev + [{'t': now, 'addr': 'A', 'what': 'error'}], now)['active'] == []   # abandoned
    with open(p, 'a', encoding='utf-8') as fh:
        fh.write('ile", "round": 2, "eq": 9, "tot": 9, "best": 1.0, "exact": true, "tok": [20, 9]}\n')
        fh.write(json.dumps({'t': now, 'addr': 'A', 'what': 'done', 'eq': 9, 'tot': 9, 'best': 1.0, 'exact': True, 'tok': [20, 9]}) + '\n')
    ev += sessions.jsonl(fo.read())
    hv = sessions.harness_view(ev, now)
    assert hv['active'] == [] and hv['recent'][0]['exact'] and len(hv['recent'][0]['compiles']) == 2
    assert hv['today'] == {'rows': 1, 'exact': 1, 'tok': [20, 9]}
    assert sessions.harness_view([], now)['last'] is None and sessions.Follow(d + '/missing').read() == []
    cv = sessions.codex_view([json.dumps({'type': 'session_meta', 'payload': {'cwd': 'C:\\w', 'id': 'i'}}),
                     json.dumps({'type': 'event_msg', 'payload': {'type': 'task_started'}}),
                     json.dumps({'type': 'response_item', 'payload': {'type': 'custom_tool_call', 'input': '// x\nawait tools.exec_command({cmd: "python tools/match.py src/A.cpp"})'}}),
                     json.dumps({'type': 'response_item', 'payload': {'type': 'custom_tool_call_output', 'output': [{'text': 'a\nA ?f /O2: 5/7 equal, mine 7, theirs 7\nb'}]}}),
                     'not json'])
    assert cv['busy'] and cv['cwd'] == 'C:\\w' and cv['cmd'] == 'python tools/match.py src/A.cpp' and '5/7 equal' in cv['result']
    assert sessions.codex_view([json.dumps({'type': 'event_msg', 'payload': {'type': 'task_complete'}})], cv)['busy'] is False
    cl = sessions.claude_view([json.dumps({'type': 'assistant', 'timestamp': 't', 'message': {'id': 'm', 'model': 'x', 'usage': {'input_tokens': 1, 'output_tokens': 2},
                                  'content': [{'type': 'tool_use', 'name': 'Bash', 'input': {'description': 'List files'}}]}})] * 2)
    assert cl['tool'] == 'Bash: List files' and list(cl['usage'].values()) == [[1, 0, 2]]
    w = lambda a, n, of, port, model: dict(agent=a, n=n, of=of, port=port, model=model, logo=None)
    hw = sessions.harness_workers({'muse': w('muse', 1, 2, None, 'muse-ember-1.1'), 'muse2': w('muse', 2, 2, None, 'muse-ember-1.1'),
                          'ergo': w('ergo', 1, 1, 4100, 'amazon-ergo-1.0')})
    assert list(hw) == ['muse', 'muse2', 'ergo'] and hw['muse2'] == ('Muse', 'key 2', None, 'muse-ember-1.1', None)
    assert hw['ergo'] == ('Ergo', '', 4100, 'amazon-ergo-1.0', None) and sessions.port_open(None)
    keep = config.SETTINGS_FILE, config.KEYS_FILE
    config.SETTINGS_FILE, config.KEYS_FILE = d + '/s.json', d + '/k.json'
    try:
        settings_api.save_settings({'xdk': ' "C:\\x\\XDK" ', 'agents': [{'name': 'Muse', 'connect': 'direct', 'jobs': '3', 'api_model': 'm'}]})
        config.add_key('muse', 'sk-secret')
        settings_api.save_settings({'agents': [{'name': 'muse', 'connect': 'direct', 'jobs': 4, 'max_tokens': '', 'keys': ['forged']}], 'max_prs': ''})
        st = config.load()
        assert st['xdk'] == 'C:/x/XDK' and st['agents'][0]['keys'] == ['muse_1'] and st['agents'][0]['jobs'] == 4
        st['agents'][0]['stop_at'] = 123
        config.save(st)
        for on, connect, want in ((True, 'direct', True), ('yes', 'direct', None), (True, 'claude-cli', None)):
            settings_api.save_settings({'agents': [{'name': 'muse', 'connect': connect, 'jobs': 4, 'adaptive': on}]})
            assert config.load()['agents'][0].get('adaptive') is want, (on, connect)
        for sent, runs in (({'runs': '200', 'rolling': True}, 200), ({}, 200), ({'runs': ''}, None)):   # (a page from before `runs` keeps it)
            settings_api.save_settings({'agents': [dict({'name': 'muse', 'connect': 'direct', 'jobs': 4}, **sent)]})
            a = config.load()['agents'][0]
            assert (a.get('runs'), a.get('rolling')) == (runs, sent.get('rolling')), sent
        try:
            settings_api.save_settings({'agents': [{'name': 'muse', 'connect': 'direct', 'runs': '9999'}]})
            assert False, 'too many tries'
        except ValueError:
            pass
        for sent, want in (({'max_bytes': '20000'}, 20000), ({}, 20000), ({'max_bytes': ''}, None)):
            settings_api.save_settings({'agents': [dict({'name': 'muse', 'connect': 'direct', 'jobs': 4}, **sent)]})
            assert config.load()['agents'][0].get('max_bytes') == want, sent
        for sent, want in (({'near_pct': '50'}, 50), ({}, 50), ({'near_pct': 100}, 100), ({'near_pct': ''}, None)):   # share near misses at or above
            settings_api.save_settings({'agents': [dict({'name': 'muse', 'connect': 'direct', 'jobs': 4}, **sent)]})
            assert config.load()['agents'][0].get('near_pct') == want, sent
        for bad in ('0', '101', '55.5', 'x', True, 55.0, '-5'):   # a whole percent from 1 to 100, nothing else
            try:
                settings_api.save_settings({'agents': [{'name': 'muse', 'connect': 'direct', 'near_pct': bad}]})
                assert False, bad
            except ValueError as e:
                assert 'whole percent' in str(e), (bad, e)
        for sent, want in (({'pr_rows': '30'}, 30), ({}, 30), ({'pr_rows': ''}, None)):
            settings_api.save_settings({'agents': [dict({'name': 'muse', 'connect': 'direct', 'jobs': 4}, **sent)]})
            assert config.load()['agents'][0].get('pr_rows') == want, sent
        for sent, want in (({'ramp': '0'}, 0), ({}, 0), ({'ramp': '10'}, 10), ({'ramp': ''}, None)):   # 0 stays 0 (off); empty: config.RAMP
            settings_api.save_settings({'agents': [dict({'name': 'muse', 'connect': 'direct', 'jobs': 4}, **sent)]})
            assert config.load()['agents'][0].get('ramp') == want, sent
            assert config.workers()['muse']['ramp'] == (config.RAMP if want is None else want), sent
        try:
            settings_api.save_settings({'agents': [{'name': 'muse', 'connect': 'direct', 'ramp': '61'}]}); assert False
        except ValueError as e:
            assert 'ramp up on start' in str(e), e
        for sent, want in (({'close': '5', 'keep': '0', 'keep_week': ''}, (5, 0, None)), ({}, (5, 0, None)), ({'close': '', 'keep': ''}, (None, None, None))):
            settings_api.save_settings({'agents': [{'name': 'muse', 'connect': 'direct', 'jobs': 4}, dict({'name': 'big', 'connect': 'agy-cli', 'helps': 'muse'}, **sent)]})
            a = config.load()['agents'][1]
            assert tuple(a.get(k) for k in ('close', 'keep', 'keep_week')) == want, (sent, a)
            assert (w := config.workers()['big'])['close'] == (want[0] or 0) and w['keep'] == (20 if want[1] is None else want[1]) and w['keep_week'] == 10, w
        for sent, want in (({'close': '5', 'close_pct': '90'}, 90), ({'close': '5', 'close_pct': '0'}, 0), ({'close': '5', 'close_pct': ''}, 95)):
            settings_api.save_settings({'agents': [{'name': 'muse', 'connect': 'direct', 'jobs': 4}, dict({'name': 'big', 'connect': 'agy-cli', 'helps': 'muse'}, **sent)]})
            assert config.workers()['big']['close_pct'] == want and config.load()['agents'][1].get('close_pct', 95) == want, (sent, config.load()['agents'][1])
        for bad in ({'close': '0'}, {'close': '99'}, {'group': '11'}, {'keep': '96'}, {'turns': '-1'}, {'close_pct': '100'}, {'close_pct': '-5'}):
            try:
                settings_api.save_settings({'agents': [dict({'name': 'big', 'connect': 'agy-cli', 'helps': 'muse'}, **bad)]})
                assert False, bad
            except ValueError as e:
                assert 'takes a number from' in str(e)
        settings_api.save_settings({'agents': [{'name': 'muse', 'connect': 'direct', 'jobs': 4}]})
        assert config.load()['agents'][0]['stop_at'] == 123   # the page never sends it; saving keeps it
        assert st['report_to_map'] is True   # a new install starts with it on
        settings_api.save_settings({'report_to_map': 'yes'}); assert config.load()['report_to_map'] is False
        settings_api.save_settings({'report_to_map': True}); assert config.load()['report_to_map'] is True
        f = config.SETTINGS_FILE; config.SETTINGS_FILE = d + '/old.json'; config.write(config.SETTINGS_FILE, {'xdk': ''})
        assert config.load()['report_to_map'] is False; config.SETTINGS_FILE = f   # an older settings.json without it: stays off
        config.ME[:] = ['tester']
        keep_w, map_commands.WAIT = map_commands.WAIT, d + '/w.json'   # the map's asks: done only on an OK here
        try:
            map_commands.waits({'path_xdk': {'value': 'D:/xdk', 'at': 1}, 'add_opencode-free': {'preset': 'opencode-free', 'label': 'x', 'at': 1},
                          'cli_muse': {'connect': 'codex-cli', 'at': 1}, 'cpp_repo': {'value': 'a/b', 'at': 1}})
            map_commands.waits(dict(map_commands.waits(), cli_gone={'connect': 'codex-cli', 'at': 1}))
            assert set(settings_api.settings_view()['wait']) == {'path_xdk', 'add_opencode-free', 'cli_muse', 'cpp_repo'}   # not a gone agent's
            ok = lambda n: settings_api.map_wait(n, True, settings_api.settings_view()['wait'][n])   # the OK carries the ask as the page showed it
            shown = settings_api.settings_view()['wait']['cpp_repo']   # the review's swap: the page shows a/b, then the map asks for another
            map_commands.waits(dict(map_commands.waits(), cpp_repo={'value': 'evil/fork', 'at': 2}))
            for seen in (shown, None, {}):
                try:
                    settings_api.map_wait('cpp_repo', True, seen); assert False
                except ValueError as e:
                    assert 'changed since' in str(e) and config.load()['cpp_repo'] != 'evil/fork' and map_commands.waits()['cpp_repo']['value'] == 'evil/fork'
            settings_api.map_wait('path_xdk', False)
            assert config.load()['xdk'] == 'C:/x/XDK' and 'path_xdk' not in map_commands.waits()   # No: nothing changes
            ok('add_opencode-free')
            assert config.load()['agents'][-1]['connect'] == 'opencode-cli' and 'add_opencode-free' not in map_commands.waits()
            try:
                ok('cli_muse'); assert False
            except ValueError as e:
                assert 'has keys' in str(e) and config.load()['agents'][0]['connect'] == 'direct'   # muse has a key now: refused
            map_commands.waits({'cli_opencodefree': {'connect': 'codex-cli', 'at': 1}, 'lm_opencodefree': {'litellm_model': 'openai/x', 'at': 1}})
            ok('cli_opencodefree'); ok('lm_opencodefree')
            assert config.load()['agents'][-1]['litellm_model'] == 'openai/x'
            assert config.load()['agents'][-1]['connect'] == 'codex-cli'
            # the review's route case: a switch to LiteLLM waits with the route it gives; OK'd only while it still gives it
            map_commands.waits({'lm_opencodefree': {'connect': 'litellm', 'route': 'openai/x', 'at': 1}})
            shown = settings_api.settings_view()['wait']['lm_opencodefree']
            settings_api.save_settings({'agents': [dict(b, litellm_model='', api_model='vertex_ai/y') if b['name'] == 'opencodefree' else b for b in config.load()['agents']]})
            try:
                settings_api.map_wait('lm_opencodefree', True, shown); assert False
            except ValueError as e:
                assert 'would not be openai/x' in str(e) and config.load()['agents'][-1]['connect'] == 'codex-cli'
            map_commands.waits({'lm_opencodefree': {'connect': 'litellm', 'api_model': 'openai/x', 'route': 'openai/x', 'at': 1}})
            ok('lm_opencodefree')
            assert (config.load()['agents'][-1]['connect'], config.load()['agents'][-1]['api_model']) == ('litellm', 'openai/x')
            # the review's key case: a key from the map opens and is saved only on this OK, for the agent, model and address shown
            mu = config.load()['agents'][0]
            ku, opened = map_keylock.unseal, {'agent': 'muse', 'to': board_payload.dest(mu), 'key': 'sk-map-0123456789', 't': 1}
            map_keylock.unseal = lambda k, ct: opened
            try:
                map_commands.waits({'addkey_aaaaaaaaaaaa': {'agent': 'muse', 'model': 'm', 'to': board_payload.dest(mu), 'kid': '0' * 16, 'ct': ['Z' * 512], 'at': 1}})
                shown = settings_api.settings_view()['wait']['addkey_aaaaaaaaaaaa']
                assert 'ct' not in shown and shown['model'] == 'm' and 'Z' * 512 not in json.dumps(settings_api.settings_view())
                setm = lambda m: settings_api.save_settings({'agents': [dict(b, api_model=m) if b['name'] == 'muse' else b for b in config.load()['agents']]})
                setm('other')   # the agent's model changed since the page showed the ask
                try:
                    settings_api.map_wait('addkey_aaaaaaaaaaaa', True, shown); assert False
                except ValueError as e:
                    assert 'changed since the map sent' in str(e) and config.load()['agents'][0]['keys'] == ['muse_1']
                setm('m')
                settings_api.map_wait('addkey_aaaaaaaaaaaa', True, shown)
                assert config.load()['agents'][0]['keys'] == ['muse_1', 'muse_2'] and config.keys()['muse_2'] == 'sk-map-0123456789'
                assert 'addkey_aaaaaaaaaaaa' not in map_commands.waits()
                map_commands.waits({'addkey_bbbbbbbbbbbb': {'agent': 'muse', 'model': 'm', 'to': board_payload.dest(mu), 'kid': '0' * 16, 'ct': ['Y' * 512], 'at': 1}})
                settings_api.map_wait('addkey_bbbbbbbbbbbb', False)   # No: nothing saved
                assert config.load()['agents'][0]['keys'] == ['muse_1', 'muse_2'] and map_commands.waits() == {}
            finally:
                map_keylock.unseal = ku
            # an agent with keys: a new model from the map only on this OK, and never one that sends them elsewhere
            map_commands.waits({'model_muse': {'api_model': 'm2', 'was': 'm', 'at': 1}})
            ok('model_muse')
            assert config.load()['agents'][0]['api_model'] == 'm2' and config.load()['agents'][0]['keys'] == ['muse_1', 'muse_2']
            settings_api.save_settings({'agents': [dict(b, connect='litellm', litellm_model='') if b['name'] == 'muse' else b for b in config.load()['agents']]})
            map_commands.waits({'model_muse': {'api_model': 'bedrock/x', 'was': 'm2', 'at': 1}})
            try:
                ok('model_muse'); assert False
            except ValueError as e:
                assert 'elsewhere' in str(e) and config.load()['agents'][0]['api_model'] == 'm2'
            settings_api.save_settings({'agents': [dict(b, connect='direct') if b['name'] == 'muse' else b for b in config.load()['agents']]})
            map_commands.waits({'portal_port': {'value': 8799, 'at': 1}})   # the review's port case
            assert settings_api.settings_view()['wait'] == {'portal_port': {'value': 8799, 'at': 1}}
            ok('portal_port')
            assert config.load()['portal_port'] == 8799
            config.drop_key('muse', 'muse_2')   # as the tests below expect it
        finally:
            map_commands.WAIT = keep_w
        assert 'sk-secret' not in json.dumps(settings_api.settings_view()) and settings_api.settings_view()['settings']['agents'][0]['keys'] == [{'name': 'muse_1', 'set': True}]
        keep_w, map_commands.WAIT = map_commands.WAIT, d + '/w3.json'   # a PC paired as you after this one: OK or No goes to the map
        kp, said = map_pairing.pair_ok, []
        map_pairing.pair_ok = lambda i, ok: said.append((i, ok))
        try:
            map_commands.waits({'pair_0123456789ab': {'id': '0123456789ab', 'at': 5}, 'pair_abcdefabcdef': {'id': 'abcdefabcdef', 'at': 6}})
            assert set(settings_api.settings_view()['wait']) == {'pair_0123456789ab', 'pair_abcdefabcdef'}
            settings_api.map_wait('pair_0123456789ab', True, settings_api.settings_view()['wait']['pair_0123456789ab'])
            settings_api.map_wait('pair_abcdefabcdef', False)
            assert said == [('0123456789ab', True), ('abcdefabcdef', False)] and map_commands.waits() == {}
            map_commands.waits({'pair_0123456789ab': {'id': '0123456789ab', 'at': 5}})
            map_pairing.pair_ok = lambda i, ok: (_ for _ in ()).throw(RuntimeError('the mailbox said 500'))
            try:
                settings_api.map_wait('pair_0123456789ab', True, {'id': '0123456789ab', 'at': 5}); assert False
            except ValueError as e:
                assert 'mailbox' in str(e) and 'pair_0123456789ab' in map_commands.waits()   # not lost: OK again
        finally:
            map_commands.WAIT, map_pairing.pair_ok = keep_w, kp
        keep_w, map_commands.WAIT = map_commands.WAIT, d + '/w2.json'   # a key removed from the map: only on an OK here
        try:
            map_commands.waits({'drop_muse_1': {'agent': 'muse', 'key': 'muse_1', 'at': 1}, 'drop_gone_1': {'agent': 'gone', 'key': 'gone_1', 'at': 1}})
            assert set(settings_api.settings_view()['wait']) == {'drop_muse_1'} and config.load()['agents'][0]['keys'] == ['muse_1']
            settings_api.map_wait('drop_muse_1', True, map_commands.waits()['drop_muse_1'])
            assert config.load()['agents'][0]['keys'] == [] and 'muse_1' not in config.keys() and not map_commands.waits().get('drop_muse_1')
        finally:
            map_commands.WAIT = keep_w
        import types
        from lsc4fleet.core import common
        common.STATE_DIR = os.path.dirname(pinning.PINS)   # never wait on or release the live fleet's Rust lock
        kw = tools_hold.tools_held, config.git, config.workers, subprocess.run   # Dry-run runs the Rust repo's nextbatch: not while its tools/ is held
        said, gits = [], []
        tools_hold.tools_held, config.git, config.workers = lambda: ['rust'], lambda *a, **k: gits.append(a) or '', lambda: {'muse': {'agent': 'muse', 'model': 'm'}}
        subprocess.run = lambda *a, **k: gits.append(a + (k.get('cwd'),) + ((k['env']['PATH'],) if k.get('env') else ())) or types.SimpleNamespace(stdout='', stderr='', returncode=0)
        try:
            assert settings_api.dry_run('muse', said.append) is False and gits == [('fetch', '-q', 'origin', 'main')] and "OK them at the top" in said[-1], said
            # the review's race: Dry run's fetch and checkout wait while a fleet claim holds the Rust clone
            said[:], gits[:] = [], []
            with common.flock('fleet-rn', 60):
                th = threading.Thread(target=settings_api.dry_run, args=('muse', said.append))
                th.start(); time.sleep(1)
                assert gits == [] and "waiting for the fleet's claim" in said[0], (gits, said)
            th.join(30)
            assert gits[0] == ('fetch', '-q', 'origin', 'main') and not os.path.exists(common.STATE_DIR + '/fleet-rn.lock')
            tools_hold.tools_held, gits[:] = (lambda: []), []   # the review's case: nextbatch runs from this app's folder, not the clone
            import contextlib, tempfile
            from unittest.mock import patch
            from lsc4fleet.batches import claiming
            with tempfile.TemporaryDirectory() as root:
                os.makedirs(root + '/tools')
                open(root + '/tools/nextbatch.py', 'w').close()
                stage = contextlib.nullcontext((root, pinning.tool_env(), None))
                with patch.object(tools_hold, 'rust_stage', return_value=stage), patch.object(claiming, 'picker_source', return_value=('', True)):
                    settings_api.dry_run('muse', said.append)
            nb = [x for x in gits if isinstance(x[0], list)]
            assert len(nb) == 1 and nb[0][0][2] == root + '/tools/.nextbatch-fleet.py' and nb[0][1] == config.HERE, nb
            assert nb[0][2] == pinning.safe_path() and config.SYS_PATH[0] in nb[0][2]   # gh and git by name: only where you OK'd them
        finally:
            tools_hold.tools_held, config.git, config.workers, subprocess.run = kw
        kr, ran = page_state.run, []   # By size's holders.py runs nextbatch.py too: the same hold, lock and PATH
        page_state.run = lambda cmd, timeout=60, env=None: ran.append((cmd, env and env['PATH'])) or '{"82000000": "open"}'
        ks, staged = tools_hold.rust_stage, []   # it runs from the verified snapshot of the OK'd commit, as a claim does
        tools_hold.rust_stage = lambda: staged.append(1) or contextlib.nullcontext(('SNAP', pinning.tool_env(), None))
        try:
            tools_hold.tools_held, standing.HELD['t'] = (lambda: ['rust']), 0
            assert standing.holders() is None and ran == [] and staged == []
            tools_hold.tools_held = lambda: []   # once you OK the tools, the next refresh runs it: no 15-minute wait for the hold
            assert standing.holders() == {'82000000': 'open'} and ran[0][0][-2].endswith('/holders.py') and ran[0][0][-1] == 'SNAP'
            assert ran[0][1] == pinning.safe_path() and staged == [1]
            with common.flock('fleet-rn', 60):
                standing.HELD['t'], th = 0, threading.Thread(target=standing.holders)
                th.start(); time.sleep(1)
                assert len(ran) == 1   # waits while a claim holds the clone
            th.join(30)
            assert len(ran) == 2
            # a failed read keeps by size going without it, and says why until a read works (not only for a minute)
            page_state.run, standing.HELD['t'] = (lambda *a, **k: (_ for _ in ()).throw(RuntimeError('no snapshot'))), 0
            assert standing.holders() is None and standing.holders() is None and page_state.LATEST['err']['holders'] == 'RuntimeError: no snapshot'
            page_state.run, standing.HELD['t'] = (lambda *a, **k: '{}'), 0
            assert standing.holders() == {} and 'holders' not in page_state.LATEST['err']
            # _holders_tick is the collector-side entry: no internal TTL (page_state.every handles the 300 s cadence),
            # raises on error so every reports it under LATEST['err']['holders'], and keeps HELD in sync so a later
            # synchronous holders() returns the same answer without re-running the walk.
            page_state.run = lambda cmd, timeout=60, env=None: ran.append((cmd, env and env['PATH'])) or '{"82AB0000": "pr"}'
            tools_hold.tools_held = lambda: ['rust']
            assert standing._holders_tick() is None   # same tools-hold guard as holders(): no walk while Rust tools wait
            tools_hold.tools_held, before = (lambda: []), len(ran)
            assert standing._holders_tick() == {'82AB0000': 'pr'} and standing.HELD['v'] == {'82AB0000': 'pr'}
            assert ran[before][0][-2].endswith('/holders.py') and ran[before][0][-1] == 'SNAP'   # the walk ran this time
            page_state.run = lambda *a, **k: (_ for _ in ()).throw(RuntimeError('relay down'))
            try:
                standing._holders_tick()
                assert False, 'expected RuntimeError to propagate out for page_state.every to catch'
            except RuntimeError as e:
                assert str(e) == 'relay down'   # every writes this into LATEST['err']['holders']
            # sizes() now reads holders from LATEST instead of calling the walk inline, so no held = held = None path
            with page_state.LOCK:
                page_state.LATEST.pop('holders', None)
                assert page_state.LATEST.get('holders') is None   # by_size(..., held=None, ...) is the cold-start path
        finally:
            tools_hold.tools_held, page_state.run, tools_hold.rust_stage = kw[0], kr, ks
            standing.HELD.update(t=0, v=None)
            with page_state.LOCK:
                page_state.LATEST.pop('holders', None)
        for bad in ({'agents': [{'name': 'a b', 'connect': 'direct'}]}, {'agents': [{'name': 'x', 'connect': 'telnet'}]},
                    {'agents': [{'name': 'x', 'connect': 'direct'}, {'name': 'x', 'connect': 'direct'}]}):
            try:
                settings_api.save_settings(bad)
                assert False, bad
            except ValueError:
                pass
    finally:
        config.SETTINGS_FILE, config.KEYS_FILE = keep
        config.ME.clear()
    import tempfile
    with tempfile.TemporaryDirectory() as tmp:
        cfg = tmp + '/.claude.json'
        json.dump({'oauthAccount': {'organizationType': 'claude_pro'}, 'cachedUsageUtilization': {'fetchedAtMs': 1000, 'utilization': {
            'five_hour': {'utilization': 0, 'resets_at': None}, 'seven_day': {'utilization': 19, 'resets_at': '2026-12-13T01:59:59.650016+00:00'}}}},
            open(cfg, 'w'))
        cl = usage_limits.claude_limits(tmp, cfg)
        assert cl['plan'] == 'Pro' and cl['src'] == 'cache' and cl['windows'][0] == {'pct': 0, 'resets': None}
        assert cl['windows'][1]['pct'] == 19 and int(cl["windows"][1]["resets"]) == 1797127199
        json.dump({'rate_limits': {'five_hour': {'used_percentage': 42, 'resets_at': 1796700000}}}, open(tmp + '/portal-statusline.json', 'w'))
        cl = usage_limits.claude_limits(tmp, cfg)
        assert cl['src'] == 'status line' and cl['windows'][0]['pct'] == 42 and cl['windows'][1] is None
        json.dump({}, open(cfg, 'w'))
        try:
            usage_limits.claude_limits(tmp, cfg)
            assert False, 'a config with no account should read as not signed in'
        except FileNotFoundError:
            pass
    kf, kp, kl, kh = pinning.find, acls.policy, config.load, settings_api.HIDDEN   # review 11's case: the page shows what Codex and OpenCode
    d = tempfile.mkdtemp().replace('\\', '/')   # each wait for (an admin's step or your OK), with each installed (here: an empty file)
    for x in ('codex', 'opencode'):
        open('%s/%s.exe' % (d, x), 'w').close()
    why = {'codex': 'why codex', 'opencode': 'why opencode'}
    pinning.find, acls.policy = (lambda n: '%s/%s.exe' % (d, n) if n in ('codex', 'opencode') else kf(n)), (lambda n: why.get(n, ''))
    agents = [{'name': 'cx', 'connect': 'codex-cli', 'enabled': False}, {'name': 'oc', 'connect': 'opencode-cli'}, {'name': 'm', 'connect': 'direct'}]
    config.load = lambda *a, **k: dict(kl(), agents=[dict(x, keys=[]) for x in agents])
    g = vars(settings_api)
    g['HIDDEN'] = d + '/hidden.json'
    try:   # billy's case: only a box for a program an enabled agent uses (Codex installed, its agent off: none for it)
        assert 'acl' not in settings_api.settings_view()   # its own read: /api/acl
        v = settings_api.acl_view(config.load())
        assert v['policy'] == {'opencode': 'why opencode'} and v['hidden'] == [] and 'opencode' in v['keys'] and 'codex' not in v['keys'], v
        settings_api.hide('opencode', v['keys']['opencode'], True)   # hidden: kept on this PC, for what it says
        assert settings_api.acl_view(config.load())['hidden'] == ['opencode']
        why['opencode'] = 'why opencode, now another'   # what it says changed: it shows again
        assert settings_api.acl_view(config.load())['hidden'] == []
        agents[0]['enabled'] = True
        assert settings_api.acl_view(config.load())['policy'] == why
    finally:
        pinning.find, acls.policy, config.load, g['HIDDEN'] = kf, kp, kl, kh
    print('selftest ok')


if __name__ == '__main__':
    with config.scratch():
        selftest()
