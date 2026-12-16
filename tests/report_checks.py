"""report.py's own checks, moved out of it. They swap its functions for stubs and point it at folders of their own, so they
run in a process of their own: tests/test_selftests.py starts this file.   python -I tests/report_checks.py"""
import base64, hashlib, hmac, json, os, re, secrets, subprocess, sys, threading, time, urllib.error, urllib.request
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))   # the repo root
from lsc4fleet.core import config, pinning
from lsc4fleet.batches import tools_hold
from lsc4fleet.map import board_payload, map_commands, map_keylock, map_pairing, report


def selftest():
    pinning.PINS = __import__('tempfile').mkdtemp() + '/pins.json'   # (never this PC's own)
    pinning.RUN = __import__('tempfile').mkdtemp().replace('\\', '/') + '/run'   # nor its copies: pin() removes every other copy there (12-14: this took the live XDK copy)
    got = board_payload.clean({'cwd': 'C:\\x', 'a': ['ran F:/Users/billy/x.py ok', 'https://github.com/a/b/pull/1', '/c/Users/b/y',
                                       'C:\\Users\\b\\z', 'at \\\\pc\\share\\q', '12:30 / 3:00', 'http://127.0.0.1:11434/v1']})
    assert board_payload.clean('cl at C:/Users/Jane Doe/xdk/cl.exe') == 'cl at [path]' and board_payload.clean('image D:\\My Games\\GTA IV\\a.bin') == 'image [path]'
    assert got == {'a': ['ran [path]', 'https://github.com/a/b/pull/1', '[path]', '[path]', 'at [path]', '12:30 / 3:00', 'http://127.0.0.1:11434/v1']}, got
    # the review's cases: a path right after a colon, and file: links
    assert board_payload.clean('code 2:/home/jane/k') == 'code 2:[path]'   # (after a colon)
    assert [board_payload.clean(s) for s in ('error:C:/Users/Jane/x.cpp', 'at ab:/home/jane/k', 'open file:///C:/Users/Jane/k.json', 'FILE://pc/share/k',
                               'see file:/tmp/x', 'https://a.b/file:/x', 'ok: 3/4 equal')] == \
        ['error:[path]', 'at a[path]', 'open [path]', '[path]', 'see [path]', 'https://a.b/[path]', 'ok: 3/4 equal']
    st = {'me': 'x', 'alerts': [{'id': 1, 'kind': 'merged', 'title': 'ran C:\\a\\b'}], 'near': [['82000000', .9, '9/10', 'w', '3']],
          'mycpp': {'fns': 1, 'bytes': 2}, 'sizes': [{'label': 'up to 32 B', 'total': 3, 'held': {'open': 2}}], 'prs': {'cpp': {'prs': [{'state': 'MERGED', 'mergedAt': str(i)} for i in range(30)]}}, 'at': {'x': 1}, 'now': 5}
    body, dg = board_payload.payload(json.loads(json.dumps(st)))
    got = json.loads(body)
    assert got['near'] == st['near'] and got['mycpp'] == st['mycpp'] and got['sizes'] == st['sizes'] and got['alerts'][0]['title'] == 'ran [path]', got
    assert len(got['prs']['cpp']['prs']) == 14 and 'feed' not in got, got
    assert board_payload.payload(dict(json.loads(json.dumps(st)), at={'x': 2}, now=9))[1] == dg != board_payload.payload(dict(json.loads(json.dumps(st)), me='y'))[1]
    row = lambda: {'addr': '82000000', 'compiles': [[i, 0, 9, 'compile', 0] for i in range(16)]}
    got = json.loads(board_payload.payload({'agents': [{'name': 'muse', 'kind': 'harness', 'active': [row()] * 24, 'recent': [row()] * 10}]})[0])['agents'][0]
    assert len(got['active']) == 24 and len(got['recent']) == 10 and [c[0] for c in got['active'][0]['compiles']] == [13, 14, 15], got
    for cmd, args in (('set', {'agent': 'claude', 'jobs': 3, 'enabled': False, 'api_model': 'gpt-6-luna', 'max_tokens': ''}),
                      ('set', {'agent': 'local', 'base_url': 'http://127.0.0.1:11434/v1', 'connect': 'direct'}), ('add', {'preset': 'custom'}),
                      ('files', {'cpp_repo': 'a/b', 'max_prs': 3}), ('path', {'kid': '0123456789abcdef', 'ct': ['A' * 512]}),
                      ('browse', {'field': 'xdk'}), ('job', {'kind': 'check'}), ('job', {'kind': 'test', 'agent': 'a'}),
                      ('dropkey', {'agent': 'muse', 'key': 'muse_1'}), ('key', {'agent': 'a', 'kid': '0123456789abcdef', 'ct': ['A' * 512]})):
        assert map_commands.check(cmd, args), (cmd, args)
    for cmd, args in (('rm', {}), ('start', {'x': 1}), ('set', {'agent': 'Claude', 'jobs': 1}), ('set', {'agent': 'a', 'jobs': 0}),
                      ('set', {'agent': 'a', 'jobs': True}), ('set', {'agent': 'a', 'model': 'x; rm -rf'}), ('restart', {}), ('stop', []),
                      ('set', {'agent': 'a'}), ('set', {'agent': 'a', 'base_url': 'file:///c:/x'}), ('files', {'xdk': 'C:/x'}), ('browse', {'field': 'xdk', 'pub': 'A' * 512}),
                      ('browse', {'field': 'cl', 'pub': 'A' * 512}), ('files', {'cpp_repo': 'a/b c'}), ('job', {'kind': 'test'}), ('job', {'kind': 'rm'}),
                      ('job', {'kind': 'check', 'agent': 'a'}), ('key', {'agent': 'a', 'kid': 'x', 'ct': ['A' * 512]}), ('dropkey', {'agent': 'a', 'key': '../k'}),
                      # the review's cases: a model a CLI would read as a switch (--share uploads the session), or an @mention
                      ('set', {'agent': 'a', 'api_model': '--share'}), ('set', {'agent': 'a', 'model': '-x'}), ('set', {'agent': 'a', 'litellm_model': '--help'}),
                      ('set', {'agent': 'a', 'model': '@octocat'}),
                      # round 9: a model LiteLLM would read as a secret of this PC's (its Test error quotes the model)
                      ('set', {'agent': 'a', 'api_model': 'os.environ/AWS_SECRET_ACCESS_KEY'}), ('set', {'agent': 'a', 'litellm_model': 'oidc/env/X'}),
                      ('set', {'agent': 'a', 'litellm_model': 'bedrock/OS.ENVIRON/X'}), ('set', {'agent': 'a', 'model': 'a/oidc/file/x'})):
        try:
            map_commands.check(cmd, args)
            assert False, (cmd, args)
        except ValueError:
            pass
    # the lock: a key sealed the way the browser seals it (RSA-OAEP, SHA-256) opens here, a changed byte doesn't
    import tempfile
    keep = map_keylock.KEYFILE
    with tempfile.TemporaryDirectory() as d:
        map_keylock.KEYFILE = d + '/k.json'
        map_keylock.PAIR.clear()
        n, e = map_keylock.keypair()[0], 65537
        msg = json.dumps({'agent': 'a', 'to': 'direct https://x/v1 ', 'key': 'sk-' + 'k' * 400, 't': 1}).encode()
        ct = [map_keylock.lock(n.to_bytes(384, 'big'), msg[i:i + 318]) for i in range(0, len(msg), 318)]   # as the browser locks: 318-byte blocks
        assert len(ct) == 2 and map_commands.check('key', {'agent': 'a', 'kid': map_keylock.public()['kid'], 'ct': ct})
        assert map_keylock.unseal(map_keylock.public()['kid'], ct)['key'] == 'sk-' + 'k' * 400
        assert map_keylock.fingerprint().replace(' ', '').lower()[:16] == map_keylock.public()['kid'] and len(map_keylock.fingerprint()) == 24   # what the board compares
        bad = map_keylock.unb64u(ct[0])
        for c in (map_keylock.b64u(bad[:-1] + bytes([bad[-1] ^ 1])), map_keylock.b64u(bad[:383])):
            try:
                map_keylock.unseal(map_keylock.public()['kid'], [c])
                assert False
            except ValueError:
                pass
        map_keylock.PAIR.clear()
        map_keylock.KEYFILE = keep
    old = [{'name': 'a', 'connect': 'direct', 'base_url': 'https://x/v1', 'keys': [{'name': 'a_1', 'set': True}]}, {'name': 'b', 'connect': 'direct', 'base_url': 'https://evil/v1'}]
    map_commands.guard(old, [dict(old[0], jobs=4), old[1]])
    for new in ([dict(old[0], base_url='https://evil/v1')], [dict(old[1], name='a'), dict(old[0], name='b')], [dict(old[0], connect='litellm')]):
        try:
            map_commands.guard(old, new)
            assert False, new
        except ValueError:
            pass
    selftest_wait()
    selftest_found()
    selftest_pair()
    selftest_tools()
    selftest_workers()
    print('report selftest ok')


def selftest_workers():
    """The Workers card: numbers and states only, and under MAX however many rows the batches have."""
    t, S = 1e9, board_payload.W_COLS.index('state')
    row = lambda a, st, **k: dict({'addr': a, 'bytes': 64, 'agent': 'muse', 'worker': 'muse', 'issue': '7', 'batch': 3, 'state': st}, **k)
    v = {'now': t, 'span': 300, 'machine': {'cpu': 12, 'free': 20.5, 'total': 32},
         'agents': [{'name': 'muse', 'model': 'm', 'up': True, 'batch': 3, 'slots': 8, 'key': 'sk-' + 'k' * 40, 'provider': {'codes': {'429': 3}}}],
         'rows': [row('82000000', 'exact', compiles=4, replies=5, tok=[10, 5], failed=None, last=t - 50.5),
                  row('82000004', 'running', phase='failed', why='429 Too Many Requests for org-SECRET at C:/Users/Jane/x', since=t - 3.2, start=t - 90,
                      last=t - 3, compiles=2, replies=2, failed=1, tok=[20, 9], best=[3, 9]),
                  row('82000008', 'queued')]}
    W = board_payload.workers_part(v)
    assert [r[0] for r in W['rows']] == ['82000004', '82000000', '82000008'] and W['rows'][2] == ['82000008', 64, 'muse', 'muse', 'queued'], W
    assert W['rows'][0][board_payload.W_COLS.index('since')] == t - 3 and W['tot']['muse'] == dict(dict.fromkeys(board_payload.W_ORDER, 0), running=1, exact=1, queued=1,
                                                                                     compiles=6, replies=7, tin=30, tout=14, failed=1, known=1), W
    body = board_payload.payload({}, None, v)[0]
    for never in ('Too Many', 'SECRET', 'Jane', 'kkkk', 'why', '"key"'):   # a failed call's message, a path, a key
        assert never not in body, never
    assert json.loads(body)['workers']['agents'][0]['provider'] == {'codes': {'429': 3}} and json.loads(board_payload.payload({})[0])['workers'] is None
    # 3000 rows come to ~250 KB: past MAX the rows go, running ones last, and the totals still count them all
    lots = dict(v, rows=[row('82%06X' % (4 * i), ('running', 'exact', 'queued')[i % 3], tok=[i, i], compiles=1, start=t - i, last=t - i,
                             best=[i % 9, 9], phase='ask', since=t) for i in range(3000)])
    body, dg = board_payload.payload({}, None, lots)
    W = json.loads(body)['workers']
    assert len(body.encode()) <= board_payload.MAX and W['cut'] > 0 and len(W['rows']) + W['cut'] == 3000 and W['tot']['muse']['running'] == 1000, (len(body), W['cut'])
    assert {r[S] for r in W['rows'][:1000]} == {'running'} and 'running' not in {r[S] for r in W['rows'][1000:]}
    assert board_payload.payload({}, None, dict(lots, now=t + 3, machine={'cpu': 99}))[1] == dg != board_payload.payload({}, None, v)[1]   # CPU or the time alone: no change
    assert json.loads(board_payload.payload({'agents': [{'kind': 'harness', 'name': 'x' * board_payload.MAX}]}, None, v)[0])['workers'] is False   # not even its totals fit


def selftest_found():
    """The board learns only whether a path is what its field needs: never whether anything else exists."""
    import tempfile
    d = tempfile.mkdtemp()
    os.makedirs(d + '/xdk/bin/win32')
    open(d + '/xdk/bin/win32/cl.exe', 'wb').close()
    with open(d + '/image.bin', 'wb') as f:
        f.write(b'MZ'); f.truncate(config.IMAGE_SIZE)
    with open(d + '/short.bin', 'wb') as f:
        f.write(b'MZ' + b'0' * 100)
    assert board_payload.found('xdk', d + '/xdk') == board_payload.found('xdk', d + '/xdk/') == board_payload.found('image', d + '/image.bin') == 'found'
    assert board_payload.found('xdk', '') == board_payload.found('image', '') == 'unset'
    for k, q in (('xdk', d), ('xdk', d + '/none'), ('xdk', d + '/image.bin'), ('image', d + '/short.bin'), ('image', d + '/none'),
                 ('image', d), ('image', d + '/xdk/bin/win32/cl.exe')):
        assert board_payload.found(k, q) == 'wrong', (k, q)   # there or not: the same answer


def selftest_tools():
    """The tools/ hold: Set up or Start records each repo's tools/ once; a later change on main holds the fleet
    (tools_hold.tools_held) and shows its commits, newest first, until this PC's page OKs that very tools/. Start again
    (which the map can press) OKs nothing."""
    import shutil, tempfile
    d, r, old = tempfile.mkdtemp(), tempfile.mkdtemp(), (config.CPP_CLONE, config.RUST_CLONE, tools_hold.TOOLS_SEEN)
    def commit(repo, path, text, msg):
        os.makedirs(os.path.dirname(repo + '/' + path), exist_ok=True)
        open(repo + '/' + path, 'w').write(text)
        for a in (['add', '-A'], ['-c', 'user.name=t', '-c', 'user.email=t@t', 'commit', '-qm', msg], ['update-ref', 'refs/remotes/origin/main', 'HEAD']):
            subprocess.run(['git', '-C', repo, *a], capture_output=True, check=True)
    try:
        config.CPP_CLONE, config.RUST_CLONE, tools_hold.TOOLS_SEEN = d, r, d + '/seen.json'
        for x in (d, r):
            subprocess.run(['git', 'init', '-q', x], capture_output=True, check=True)
            commit(x, 'tools/match.py', 'a', 'first')
        board_payload.TOOLS.clear()
        assert sorted(tools_hold.tools_held()) == ['cpp', 'rust'] and board_payload.tools_change({})['rust']['since'] == 0   # never recorded: held
        tools_hold.tools_record()   # Set up repos / Start fleet
        assert tools_hold.tools_held() == [] and board_payload.tools_change({}) == {}
        commit(d, 'src/x.cpp', 'b', 'not tools')
        assert tools_hold.tools_held() == [] and board_payload.tools_change({}) == {}
        commit(d, 'tools/match.py', 'c', 'match.py: runs more')
        commit(d, 'tools/sub/y.py', 'd', 'y.py added')
        commit(r, 'tools/nextbatch.py', 'e', 'nextbatch: new')
        assert tools_hold.tools_held() == ['cpp', 'rust']
        t = board_payload.tools_change({'cpp_repo': 'a/b'})
        assert [c[2] for c in t['cpp']['commits']] == ['y.py added', 'match.py: runs more'] and t['cpp']['repo'] == 'a/b' and t['cpp']['since'] > 0, t
        assert not t['cpp']['flags_only'] and not t['rust']['flags_only']
        tools_hold.tools_record()   # Start fleet again (the map can press it): OKs nothing
        assert tools_hold.tools_held() == ['cpp', 'rust']
        try:
            tools_hold.tools_record({'cpp': t['cpp']['tree'], 'rust': '0' * 40}); assert False   # not what main has now
        except ValueError as e:
            assert 'changed again' in str(e)
        tools_hold.tools_record({'cpp': t['cpp']['tree']})   # OK on this PC's page, for what it showed
        assert tools_hold.tools_held() == ['rust'] and list(board_payload.tools_change({})) == ['rust']
        tools_hold.tools_record({'rust': t['rust']['tree']})
        assert tools_hold.tools_held() == [] and board_payload.tools_change({}) == {}
        commit(d, 'HOW-TO-MATCH.md', 'match like this', 'guide: new rule')   # the guide the AI is told: held the same way
        assert tools_hold.tools_held() == ['cpp'] and [c[2] for c in board_payload.tools_change({})['cpp']['commits']] == ['guide: new rule']
        tools_hold.tools_record({'cpp': board_payload.tools_change({})['cpp']['tree']})
        commit(d, 'HOW-TO-MATCH.md', 'match like that', 'guide: changed')
        assert tools_hold.tools_held() == ['cpp']
        tools_hold.tools_record({'cpp': board_payload.tools_change({})['cpp']['tree']})
        assert tools_hold.tools_held() == []
        # the review's flags case: matches.csv rows with other flags wait for the same OK (match.py puts them on cl's line)
        commit(d, 'matches.csv', 'address,symbol,flags\n82000000,a,/O2\n82000010,b,/O2 /GR\n', 'rows')
        assert tools_hold.tools_held() == [] and tools_hold.flags_held(d) == '' and board_payload.tools_change({}) == {}
        commit(d, 'matches.csv', 'address,symbol,flags\r\n82000000,a,/O2\r\n82000010,b,/O2 /FA /Fa..\\..\\start.cmd\r\n', 'odd row')
        t = board_payload.tools_change({})
        assert tools_hold.tools_held() == ['cpp'] and t['cpp']['odd'] == [] and t['cpp']['never'][0][:2] == ['82000010', '/O2 /FA /Fa..\\..\\start.cmd'], t
        try:
            tools_hold.tools_record({'cpp': t['cpp']['tree']}); assert False   # no OK passes a row that names files
        except ValueError as e:
            assert 'no OK can pass' in str(e)
        assert 'no OK can pass' in tools_hold.flags_held(d)
        commit(d, 'matches.csv', 'address,symbol,flags\r\n82000000,a,/O2\r\n82000010,b,/O2 /Od /Oy-\r\n', 'odd row')
        t = board_payload.tools_change({})
        assert tools_hold.tools_held() == ['cpp'] and t['cpp']['odd'] == [['82000010', '/O2 /Od /Oy-']] and t['cpp']['never'] == [], t
        assert t['cpp']['flags_only']   # the page and board say matches.csv, not tools/
        assert "aren't /O1" in tools_hold.flags_held(d)   # the clone's own file, as match.py reads it
        os.remove(tools_hold.TOOLS_SEEN); tools_hold.tools_record()   # a first Set up or Start never OKs them
        assert tools_hold.tools_held() == ['cpp'] and tools_hold.flags_held(d)
        tools_hold.tools_record({'cpp': t['cpp']['tree']})   # this PC's page OKs what it showed
        assert tools_hold.tools_held() == [] and tools_hold.flags_held(d) == '' and board_payload.tools_change({}) == {}
        open(d + '/matches.csv', 'a').write('82000020,c,/O1 /FIx.h\n')   # one more in the clone's file: held again
        assert tools_hold.flags_held(d)
        long = '/O2' + ' /Oy' * 30   # the review's page case: every odd row, whole, as the file has it
        commit(d, 'matches.csv', 'address,symbol,flags\n' + ''.join('820000%02X,s,%s\n' % (i * 16, long) for i in range(12)), 'many odd rows')
        t = board_payload.tools_change({})
        assert len(t['cpp']['odd']) == 12 and t['cpp']['odd'][11] == ['820000B0', long] and t['cpp']['never'] == [], t
    finally:
        config.CPP_CLONE, config.RUST_CLONE, tools_hold.TOOLS_SEEN = old
        board_payload.TOOLS.clear()
        shutil.rmtree(d, ignore_errors=True); shutil.rmtree(r, ignore_errors=True)


def selftest_pair():
    """Pairing: only the board's one-time code goes, never gh's token; then only this PC's own token; signed out or not
    paired, nothing at all."""
    import tempfile, io
    keep, sent = (map_pairing.send, map_pairing.PAIRED), []
    map_pairing.PAIRED = tempfile.mkdtemp() + '/pc.json'
    def fake(path, body, tok=None):
        sent.append((path, body, tok))
        if path == '/pair' and json.loads(body)['code'] == 'MAQQRRYX':   # a code from someone else's board
            return {'token': 'lsc4pc_' + 'm' * 43, 'login': 'mallory'}
        if path == '/pair' and json.loads(body)['code'] == 'W8TQ2NNP':   # you have a PC paired already: this one waits for its OK
            return {'token': 'lsc4pc_' + 'w' * 43, 'login': 'alice', 'waiting': True}
        if path == '/pair':
            if json.loads(body) != {'code': 'K7QF3XPM', 'fp': map_keylock.fingerprint()}:
                raise urllib.error.HTTPError(map_pairing.URL + path, 401, 'no', {}, io.BytesIO(b'{"error":"that pairing code is wrong, used or expired"}'))
            return {'token': 'lsc4pc_' + 'a' * 43, 'login': 'alice'}
        if tok == 'lsc4pc_dead':
            raise urllib.error.HTTPError(map_pairing.URL + path, 401, 'out', {}, io.BytesIO(b'{"error":"signed out","out":true}'))
        if tok == 'lsc4pc_' + 'w' * 43:
            raise urllib.error.HTTPError(map_pairing.URL + path, 401, 'wait', {}, io.BytesIO(b'{"error":"this PC waits for an OK","waiting":true}'))
        return {'login': 'alice', 'cmds': [], 'next': 30}
    map_pairing.send, me = fake, config.me
    config.me = lambda: 'Alice'   # this PC's gh login
    try:
        for c in ('', 'K7QF', 'K7QF-3XP0', 'gho_' + 'x' * 36):   # not a code: nothing goes out
            try:
                map_pairing.pair(c); assert False, c
            except ValueError:
                pass
        assert not sent
        try:
            map_pairing.call('/pending'); assert False
        except RuntimeError as e:
            assert 'not paired' in str(e) and not sent   # not paired: nothing is sent at all
        try:
            map_pairing.pair('ZZZZ-ZZZZ'); assert False
        except ValueError as e:
            assert 'wrong, used or expired' in str(e) and not map_pairing.paired()
        try:
            map_pairing.pair('MAQQ-RRYX'); assert False   # another account's code: refused, and its token dropped at once
        except ValueError as e:
            assert '"mallory"' in str(e) and 'as Alice' in str(e) and not map_pairing.paired() and sent[-1] == ('/unpair', '{}', 'lsc4pc_' + 'm' * 43)
        assert map_pairing.pair(' k7qf-3xpm ') == 'alice' and sent[-1] == ('/pair', json.dumps({'code': 'K7QF3XPM', 'fp': map_keylock.fingerprint()}), None)   # no Authorization at all
        map_pairing.call('/pending'); map_pairing.call('/report', '{}')
        assert [t for _, _, t in sent[-2:]] == ['lsc4pc_' + 'a' * 43] * 2
        assert map_pairing.map_state()['paired'] and map_pairing.map_state()['login'] == 'alice' and 'token' not in map_pairing.map_state()
        map_pairing.paired({'token': 'lsc4pc_dead', 'login': 'alice'})   # "Sign out all my PCs" on the board
        try:
            map_pairing.call('/pending'); assert False
        except RuntimeError:
            pass
        assert map_pairing.paired()['out'] == 'signed out from the map' and not map_pairing.paired().get('token')
        n = len(sent)
        try:
            map_pairing.call('/pending'); assert False
        except RuntimeError as e:
            assert 'signed out' in str(e) and len(sent) == n   # signed out: nothing is sent at all
        map_pairing.pair('K7QF3XPM'); map_pairing.sign_out()
        assert sent[-1][0] == '/unpair' and sent[-1][2] == 'lsc4pc_' + 'a' * 43 and map_pairing.paired()['out'] == 'signed out on this PC'
        assert map_pairing.pair('W8TQ-2NNP') == 'alice' and map_pairing.map_state()['waiting'] and map_pairing.map_state()['paired']   # waits for the other PC's OK
        try:
            map_pairing.call('/pending'); assert False
        except RuntimeError as e:
            assert 'waits for an OK' in str(e) and map_pairing.paired().get('token') and not map_pairing.paired().get('out')   # kept, not signed out
        map_pairing.polled({'login': 'alice'})   # it was OK'd: the mailbox answers it now
        assert not map_pairing.map_state()['waiting'] and map_pairing.paired().get('token')
        keep_w, WAIT_ = map_commands.WAIT, tempfile.mkdtemp() + '/w.json'
        map_commands.WAIT = WAIT_
        try:   # the PCs paired as you after this one: each an ask on this PC's page, gone when the map drops it
            map_pairing.polled({'asks': [{'id': '0123456789ab', 'at': 5, 'fp': 'AB12 CD34 EF56 0789 ABCD'}, {'id': '../x', 'at': 1}, {'id': 'abcdefabcdef', 'at': '1'}, 'x',
                             {'id': '0123456789ac', 'at': 6, 'fp': '<b>AB12</b>'}]})   # each with the lock its PC sent, to compare
            assert map_commands.waits() == {'pair_0123456789ab': {'id': '0123456789ab', 'at': 5, 'fp': 'AB12 CD34 EF56 0789 ABCD'},
                               'pair_0123456789ac': {'id': '0123456789ac', 'at': 6, 'fp': ''}}, map_commands.waits()
            map_pairing.polled({'asks': [{'id': '0123456789ab', 'at': 5}]}); assert list(map_commands.waits()) == ['pair_0123456789ab']
            map_pairing.polled({}); assert map_commands.waits() == {}
            map_pairing.paired({'token': 'lsc4pc_' + 'a' * 43, 'login': 'alice'})   # (the stand-in mailbox still holds the w token back)
            map_pairing.pair_ok('0123456789ab', 'yes')
            assert sent[-1] == ('/pair-ok', '{"id": "0123456789ab", "ok": false}', map_pairing.paired()['token'])   # only True is an OK
        finally:
            map_commands.WAIT = keep_w
    finally:
        map_pairing.send, map_pairing.PAIRED = keep
        config.me = me


def selftest_wait():
    """From the map, what could send the work elsewhere or run tools here waits for an OK on this PC: an address that
    isn't a model port here or a provider's own, a repo that isn't the project's, the XDK folder or game image, and an
    AI app on this PC (*-cli). A key can't be env:NAME. Browse opens once a minute. Only the fleet's cards are posted."""
    P = {'openai': {'base_url': 'https://api.openai.com/v1', 'connect': 'direct', 'label': 'OpenAI'}, 'custom': {'base_url': '', 'connect': 'direct', 'label': 'Custom'},
         'opencode-free': {'connect': 'opencode-cli', 'label': 'OpenCode free models'}}
    assert map_commands.near('', P) and map_commands.near('http://127.0.0.1:11434/v1', P) and map_commands.near('http://localhost:1234/v1', P) and map_commands.near('http://127.0.0.1:4101/v1', P)
    assert map_commands.near('https://api.openai.com/v1/', P)
    for u in ('https://evil.example/v1', 'http://127.0.0.1@evil.example/v1', 'http://127.0.0.1.evil.example/v1', 'http://localhost#@evil/v1',
              'https://api.openai.com.evil/v1', 'http://localhost:80@evil/v1', 'http://[::1]@evil/v1',
              'http://localhost:8000', 'http://127.0.0.1:8787/api', 'http://127.0.0.1/v1', 'http://127.0.0.1:6379'):   # other services here
        assert not map_commands.near(u, P), u
    import tempfile
    keep, saved, ags = (board_payload.portal, map_commands.WAIT, map_keylock.unseal), [], [{'name': 'b', 'connect': 'direct', 'base_url': '', 'keys': []}]
    cfg = {'cpp_repo': 'LSC4Team/large-steal-car-4-cpp', 'rust_repo': 'LSC4Team/large-steal-car-4', 'xdk': 'C:/xdk', 'image': ''}
    board_payload.portal = lambda path, body=None: (body and saved.append(body)) or {'settings': dict(cfg, agents=ags), 'presets': P}
    map_commands.WAIT = tempfile.mkdtemp() + '/w.json'
    try:
        out = map_commands.run('set', {'agent': 'b', 'base_url': 'https://evil.example/v1', 'jobs': 2})
        assert 'waits for OK' in out and saved[-1]['agents'][0]['base_url'] == '' and saved[-1]['agents'][0]['jobs'] == 2, out
        assert map_commands.waits()['b']['base_url'] == 'https://evil.example/v1'
        map_commands.run('set', {'agent': 'b', 'base_url': 'http://127.0.0.1:11434/v1'})
        assert saved[-1]['agents'][0]['base_url'] == 'http://127.0.0.1:11434/v1' and map_commands.waits() == {}
        out = map_commands.run('files', {'cpp_repo': 'someone/evil', 'max_prs': 2})   # repos: only the project's own go through
        assert saved[-1] == {'max_prs': 2} and map_commands.waits()['cpp_repo']['value'] == 'someone/evil' and 'waits for OK' in out, out
        cfg['cpp_repo'] = 'someone/other'
        map_commands.run('files', {'cpp_repo': 'LSC4Team/large-steal-car-4-cpp'})   # back to the project's own: no ask, and the old ask goes
        assert saved[-1] == {'cpp_repo': 'LSC4Team/large-steal-car-4-cpp'}
        assert 'cpp_repo' not in map_commands.waits(), map_commands.waits()
        cfg['portal_port'] = 8787   # the review's port case: start.cmd opens this PC's page with its pass there, so a new one waits
        out = map_commands.run('files', {'portal_port': 8799, 'max_prs': 3})
        assert saved[-1] == {'max_prs': 3} and map_commands.waits()['portal_port']['value'] == 8799 and 'waits for OK' in out, out
        map_commands.run('files', {'portal_port': 8787})   # back to the one it has: no ask, and the old ask goes
        assert 'portal_port' not in map_commands.waits(), map_commands.waits()
        # an AI app on this PC: adding one, or switching an agent to one, waits; the rest of that save goes through
        n = len(saved)
        out = map_commands.run('add', {'preset': 'opencode-free'})
        assert 'waits for OK' in out and len(saved) == n and map_commands.waits()['add_opencode-free']['preset'] == 'opencode-free', out
        out = map_commands.run('set', {'agent': 'b', 'connect': 'codex-cli', 'api_model': 'gpt-5', 'jobs': 3})
        assert 'waits for OK' in out and saved[-1]['agents'][0]['connect'] == 'direct' and saved[-1]['agents'][0]['jobs'] == 3, out
        assert map_commands.waits()['cli_b']['connect'] == 'codex-cli'
        map_commands.run('set', {'agent': 'b', 'connect': 'direct'})   # a newer choice: the old ask goes
        assert 'cli_b' not in map_commands.waits()
        out = map_commands.run('set', {'agent': 'b', 'litellm_model': 'openai/x', 'jobs': 4})   # LiteLLM's model picks the provider: waits too
        assert 'LiteLLM route (none) waits for OK' in out and saved[-1]['agents'][0].get('litellm_model', '') == '' and saved[-1]['agents'][0]['jobs'] == 4, out
        assert map_commands.waits()['lm_b'] == {'litellm_model': 'openai/x', 'route': '', 'at': map_commands.waits()['lm_b']['at']}
        map_commands.run('set', {'agent': 'b', 'litellm_model': ''})   # a newer ask, for what it has now: the old ask goes
        assert 'lm_b' not in map_commands.waits()
        # the review's route case: litellm_proxies.litellm_config routes by api_model when litellm_model is empty. A switch to
        # LiteLLM waits with its route, and so does a new api_model once it's on LiteLLM; elsewhere api_model is a model name
        out = map_commands.run('set', {'agent': 'b', 'connect': 'litellm', 'api_model': 'vertex_ai/gemini-pro', 'jobs': 5})
        assert 'LiteLLM route vertex_ai/gemini-pro waits for OK' in out and saved[-1]['agents'][0]['connect'] == 'direct', out
        assert saved[-1]['agents'][0].get('api_model', '') == '' and saved[-1]['agents'][0]['jobs'] == 5
        assert map_commands.waits()['lm_b'] == {'connect': 'litellm', 'api_model': 'vertex_ai/gemini-pro', 'route': 'vertex_ai/gemini-pro', 'at': map_commands.waits()['lm_b']['at']}
        ags[0]['api_model'] = 'vertex_ai/x'   # set while it was direct, then a bare switch: waits with the route it gives
        map_commands.run('set', {'agent': 'b', 'connect': 'litellm'})
        assert saved[-1]['agents'][0]['connect'] == 'direct' and map_commands.waits()['lm_b'] == {'connect': 'litellm', 'route': 'vertex_ai/x', 'at': map_commands.waits()['lm_b']['at']}
        map_commands.run('set', {'agent': 'b', 'api_model': 'gpt-5'})   # still direct: a model name, saved; the switch's ask goes
        assert saved[-1]['agents'][0]['api_model'] == 'gpt-5' and 'lm_b' not in map_commands.waits()
        ags[:] = [{'name': 'b', 'connect': 'litellm', 'base_url': '', 'api_model': 'openrouter/x', 'keys': [{'name': 'b_1', 'set': True}]}]
        for ch in ({'api_model': 'bedrock/converse/y'}, {'litellm_model': 'bedrock/y'}, {'connect': 'direct'}):
            try:   # with keys: its route is where they go, so the map can't change it
                map_commands.run('set', dict(ch, agent='b')); assert False, ch
            except ValueError as e:
                assert 'has keys' in str(e)
        ags[0]['litellm_model'] = 'openrouter/x'
        out = map_commands.run('set', {'agent': 'b', 'api_model': 'y'})   # keys and a route of its own: the keys' model, which waits
        assert 'lm_b' not in map_commands.waits() and saved[-1]['agents'][0]['api_model'] == 'openrouter/x' and 'model y waits for OK' in out, out
        assert map_commands.waits()['model_b'] == {'api_model': 'y', 'was': 'openrouter/x', 'at': map_commands.waits()['model_b']['at']}
        map_commands.run('set', {'agent': 'b', 'api_model': 'openrouter/x'})   # set back: the ask goes
        assert 'model_b' not in map_commands.waits()
        del ags[0]['litellm_model']
        ags[0]['keys'] = []   # on LiteLLM with no keys: a new model id is a new route, and waits
        map_commands.run('set', {'agent': 'b', 'api_model': 'bedrock/converse/y'})
        assert saved[-1]['agents'][0]['api_model'] == 'openrouter/x' and map_commands.waits()['lm_b']['route'] == 'bedrock/converse/y' and 'connect' not in map_commands.waits()['lm_b']
        map_commands.waits({})
        assert board_payload.dest(ags[0]) == 'litellm  openrouter/x' and board_payload.dest(dict(ags[0], connect='direct')) == 'direct  ' and \
            board_payload.dest({'connect': 'direct', 'litellm_model': 'z'}) == 'direct  z'   # unchanged for an agent off LiteLLM
        ags[:] = [{'name': 'b', 'connect': 'direct', 'base_url': '', 'keys': []}]
        preset = dict(connect='direct', defaults=dict(loop='search', jobs=10, usd_per_hour=13, stream=True))
        new = map_commands.add_agent(ags, {'example': preset}, 'example')[0][-1]
        assert (new['loop'], new['jobs'], new['usd_per_hour'], new['stream']) == ('search', 10, 13, True), new
        assert map_commands.add_agent(ags, P, 'opencode-free')[1] == 'opencodefree' and map_commands.add_agent(ags, P, 'opencode-free')[0][-1]['connect'] == 'opencode-cli'
        # paths: typed on the map they wait; the board learns only that one waits, never the path
        opened = {}
        map_keylock.unseal = lambda k, ct: opened['o']
        map_commands.USED.clear()
        opened['o'] = {'f': 'image', 'p': 'D:\\x\\image.bin', 't': time.time()}
        n = len(saved)
        out = map_commands.run('path', {'kid': '0' * 16, 'ct': ['B' * 512]})
        assert 'waits for OK' in out and len(saved) == n and map_commands.waits()['path_image']['value'] == 'D:/x/image.bin', out
        v = {'settings': dict(cfg, agents=ags), 'presets': P, 'wait': map_commands.waits()}
        board_payload.portal = lambda path, body=None: v if path == '/api/settings' and body is None else (body and saved.append(body)) or v
        assert board_payload.setup()['wait']['path_image'] == '' and 'D:' not in json.dumps(board_payload.setup())
        tc, board_payload.tools_change = board_payload.tools_change, lambda s: {'cpp': {'commits': [['abc1234', '2026-12-13', 'match.py: x']],
                                                                         'odd': [['82000000', '/Od']] * 3, 'never': [['', '', 'x']]}}
        assert board_payload.setup()['tools']['cpp'] == {'commits': [['abc1234', '2026-12-13', 'match.py: x']], 'odd_n': 3, 'never_n': 1}   # counts only
        board_payload.tools_change = tc
        board_payload.portal = lambda path, body=None: (body and saved.append(body)) or {'settings': dict(cfg, agents=ags), 'presets': P}
        opened['o'] = {'f': 'xdk', 'p': '', 't': time.time()}   # emptying a path needs no OK
        map_commands.run('path', {'kid': '0' * 16, 'ct': ['C' * 512]})
        assert saved[-1] == {'xdk': ''}
        # a key from the map is never env:NAME
        ags[0].update(base_url='https://api.openai.com/v1')
        opened['o'] = {'agent': 'b', 'to': board_payload.dest(ags[0]), 'key': 'env:GH_TOKEN', 't': time.time()}
        try:
            map_commands.run('key', {'agent': 'b', 'kid': '0' * 16, 'ct': ['D' * 512]}); assert False
        except ValueError as e:
            assert 'env:NAME' in str(e) and not any(x.get('value') == 'env:GH_TOKEN' for x in saved)
        opened['o'] = dict(opened['o'], key=' ENV:aws_secret_access_key ')
        try:
            map_commands.run('key', {'agent': 'b', 'kid': '0' * 16, 'ct': ['E' * 512]}); assert False
        except ValueError:
            pass
        # the review's key case: a key from the map is saved only once this PC's page OKs it, for the agent, model and address shown
        n, ags[0]['api_model'] = len(saved), 'gpt-5'
        opened['o'] = {'agent': 'b', 'to': board_payload.dest(ags[0]), 'key': 'sk-test-0123456789', 't': time.time()}
        out = map_commands.run('key', {'agent': 'b', 'kid': '0' * 16, 'ct': ['F' * 512]})
        k = [x for x in map_commands.waits() if x.startswith('addkey_')]
        assert 'waits for OK' in out and len(saved) == n and len(k) == 1 and 'sk-test' not in json.dumps(map_commands.waits()), out
        assert map_commands.waits()[k[0]] == {'agent': 'b', 'model': 'gpt-5', 'to': board_payload.dest(ags[0]), 'kid': '0' * 16, 'ct': ['F' * 512], 'at': map_commands.waits()[k[0]]['at']}
        assert map_commands.shown(map_commands.waits()[k[0]]) == {x: y for x, y in map_commands.waits()[k[0]].items() if x != 'ct'}
        p, board_payload.portal = board_payload.portal, lambda path, body=None: {'settings': dict(cfg, agents=ags), 'presets': P,
                                                                  'wait': dict(map_commands.waits(), model_b={'api_model': 'y', 'at': 1}, portal_port={'value': 8790, 'at': 1})}
        assert {x: y for x, y in board_payload.setup()['wait'].items() if x in (k[0], 'model_b', 'portal_port')} == {k[0]: 'b', 'model_b': 'y', 'portal_port': 8790}
        board_payload.portal = p
        w = map_commands.waits(); w.pop(k[0]); map_commands.waits(w)
        # Browse: once a minute at most; the path stays on this PC
        map_commands.PICKED[0] = 0
        assert callable(map_commands.run('browse', {'field': 'xdk'}))
        try:
            map_commands.run('browse', {'field': 'image'}); assert False
        except ValueError as e:
            assert 'once a minute' in str(e)
        ags[0]['keys'] = [{'name': 'b_1', 'set': True}]   # an agent with keys: never held, refused (guard)
        try:
            map_commands.run('set', {'agent': 'b', 'base_url': 'https://evil.example/v1'}); assert False
        except ValueError as e:
            assert 'has keys' in str(e)
        n = len(saved)
        out = map_commands.run('dropkey', {'agent': 'b', 'key': 'b_1'})   # a key removed from the map: only once it's OK'd here
        assert 'waits for OK' in out and len(saved) == n and map_commands.waits()['drop_b_1']['agent'] == 'b' and map_commands.waits()['drop_b_1']['key'] == 'b_1', out
    finally:
        board_payload.portal, map_commands.WAIT, map_keylock.unseal = keep
        map_commands.PICKED[0] = 0
    # only the fleet's own agent cards go to the map: never another Codex or Claude session's text
    st = {'agents': [{'kind': 'harness', 'name': 'muse'}, {'kind': 'codex', 'name': 'Codex', 'threads': [{'said': 'the prod DB password is Hunter2Prod'}]},
                     {'kind': 'claude', 'name': 'Claude', 'said': 'x'}]}
    body = board_payload.payload(st)[0]
    assert json.loads(body)['agents'] == [{'kind': 'harness', 'name': 'muse'}] and 'Hunter2Prod' not in body
    got, keep = [], report.answer   # a poll that brings a flood of commands: CMDS_PER_POLL of them run, no more
    def fake(cid, fn):
        try:
            got.append((cid, fn.__name__ == 'refuse' and fn()))
        except ValueError as e:
            got.append((cid, str(e)))
    report.answer = fake
    try:
        report.RAN.clear()
        report.handle([{'id': 'c%d' % i, 'command': 'stop', 'args': {}} for i in range(25)])
        assert [c for c, _ in got] == ['c%d' % i for i in range(report.CMDS_PER_POLL)] and len(report.RAN) == report.CMDS_PER_POLL
        for p in range(3):   # the review's case: a map that hands out more than its own cap, poll after poll
            report.handle([{'id': 'p%d_%d' % (p, i), 'command': 'stop', 'args': {}} for i in range(report.CMDS_PER_POLL)])
        ran = [c for c, said in got if not said]
        assert len(ran) == report.CMDS_PER_10MIN and all('over 30 commands in 10 minutes' in said for c, said in got[report.CMDS_PER_10MIN:]), got
        report.RAN[:] = [x - 601 for x in report.RAN]   # 10 minutes on
        got.clear(); report.handle([{'id': 'n', 'command': 'stop', 'args': {}}])
        assert got == [('n', False)]
    finally:
        report.answer = keep
        report.RAN.clear()


if __name__ == '__main__':
    with config.scratch():
        selftest()
