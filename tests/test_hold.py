"""A C++ PR the team's checker holds. Prevention: the harness refuses what the C++ repo's tools/match.py refuses, with
the rules read from the match.py this PC OK'd (compile_compare.team_rules). Repair: the fleet tries the rows a hold
comment names again and fixes or takes them out of the PR (pull_requests.fix_hold), in a real git repo of its own.
python -I tests/test_hold.py"""
import contextlib, io, json, os, shutil, subprocess, sys, tempfile, types, unittest
from unittest.mock import patch
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))   # the repo root
from lsc4fleet.core import common, pinning, runner
from lsc4fleet.matching import compile_compare as cc, harness, model_calls
from lsc4fleet.batches import claiming, commits, holds, pr_text, pull_requests as prs, releases, tools_hold

# match.py's rule part as the C++ repo has it (12-15), lists cut short
MATCH = r'''import csv, os, re
HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DECOMP = (r'param_\d+|local_(?:res)?(?:[0-9a-f]{1,2}|[0-9a-f]*\d[0-9a-f]*)|[a-z]{1,5}(?:Var\d+|Stack_[0-9a-f]+)'
          r'|(?:thunk_)?FUN_[0-9a-fA-F]{8}|_?DAT_[0-9a-fA-F]{8}|(?:LAB|PTR)_\w+|undefined\d?|(?:extraout|unaff)_\w+'
          r'|in_(?:[rfv]\d+|cr\d|ctr|lr|xer|stack_\w+)')
ASM_OK = {int(a, 16) for a in """821F1D80 821FE170""".split()}
OLD_NAMES = {int(a, 16) for a in """
    82226820 8223DC10""".split()}
OLD_PRAGMA = {int(a, 16) for a in """821DA748""".split()}
RULES = (('decompiler name ', re.compile(r'\b(?:%s)\b' % DECOMP), OLD_NAMES),
         ('', re.compile(r'^[ \t]*#[ \t]*pragma\b.*|\b(?:__pragma|_Pragma)\b', re.M), OLD_PRAGMA),
         ('inline asm ', re.compile(r'\b(?:__asm__|__asm|_asm|asm|__emit|__gregister_get|__gregister_set)\b'), ASM_OK))
def refused(text, addr):
    return ''
'''
BAD = '// 0x82000010: adds\n#pragma intrinsic(_ReadWriteBarrier)\nint Sub_82000010(int a) { int local_58 = a; return local_58 + 1; }\n'
OK = cc.Run('82000010 x /O2: 2/2 equal, mine 2, theirs 2, same order 100% -> EXACT')
OK.verdict = (2, 2, True)


def put(path, text):
    with open(path, 'w', encoding='utf-8', newline='\n') as f:
        f.write(text)


def gitc(at, *a):
    return subprocess.run([pinning.exe('git'), '-C', at, '-c', 'user.name=t', '-c', 'user.email=t@t', '-c', 'core.autocrlf=false', *a],
                          capture_output=True, text=True, encoding='utf-8', check=True).stdout


class Prevent(unittest.TestCase):
    def setUp(t):
        t.rules = cc.rules_of(MATCH)
        t.on = [patch.object(cc, 'team_rules', lambda wt: t.rules)]
        [p.start() for p in t.on]

    def tearDown(t):
        [p.stop() for p in t.on]

    def test_rules_read_as_data(t):
        t.assertEqual([(r[0], len(r[2])) for r in t.rules], [('decompiler name ', 2), ('', 1), ('inline asm ', 2)])
        t.assertEqual(cc.rules_of('import re\nB = 1\n'), ())   # a match.py from before the rule
        with t.assertRaises(ValueError):   # RULES the fleet can't read as data: said, never run
            cc.rules_of(MATCH.replace("OLD_PRAGMA = {", "OLD_PRAGMA = set(open('x')) or {"))

    def test_refused_as_match_py_says(t):
        t.assertEqual(cc.team_refused('', BAD, '82000010'),
                      'decompiler name local_58 (line 3); #pragma intrinsic(_ReadWriteBarrier) (line 2)')   # (rule by rule, as match.py)
        t.assertEqual(cc.team_refused('', BAD, '821DA748'), 'decompiler name local_58 (line 3)')   # listed: its #pragma passes
        t.assertEqual(cc.team_refused('', '// local_58 #pragma\nconst char *s = "FUN_82000000 __asm";\nint local_count;\n', '82000010'), '')
        t.assertEqual(cc.team_refused('', 'void f() { __emit(0x60000000); }\r\n', '82000010'), 'inline asm __emit (line 1)')

    def test_compile_refused_never_runs_match_py(t):
        with patch.object(runner, 'match', lambda *a, **k: t.fail('compiled a refused source')):
            out = cc.compile_text(tempfile.gettempdir(), BAD, '82000010', 'Sub_82000010', '/O2')
        t.assertEqual(cc.score(out), (0, 0, False))
        t.assertIn('REFUSED', out); t.assertIn('local_58 (line 3)', out)
        t.assertIn('local_58 (line 3)', cc.feedback(out))   # what the model reads of it

    def test_model_told_without_a_compile(t):
        args, msgs = types.SimpleNamespace(worker='w', wt=''), [{'role': 'user', 'content': 'p'}]
        with patch.object(model_calls, 'ask', lambda *a: '```cpp\n%s```\nsymbol: Sub_82000010\n' % BAD), \
             patch.object(cc, 'compile_text', lambda *a: t.fail('compiled')), patch.object(model_calls, 'log_event', lambda *a, **k: None):
            best, exact, used, blank = harness.one_round(args, '', '82000010', msgs, [0, 0], (-1.0, None, None, None, ''), 1, 5)
        t.assertEqual((exact, used), (False, 0))
        t.assertIn("checker (tools/match.py) refuses this source", msgs[-1]['content'])
        t.assertIn('decompiler name local_58 (line 3)', msgs[-1]['content'])

    def test_note_and_no_refused_shortcut(t):
        d = tempfile.mkdtemp()
        try:
            os.makedirs(d + '/w/harness')
            put(d + '/w/harness/82000010.exact.json', json.dumps(dict(src=BAD, exact=True)))   # matched before the rule
            seen, good = [], BAD.replace('#pragma intrinsic(_ReadWriteBarrier)\n', '').replace('local_58', 'v')
            with patch.object(harness, 'STATE_DIR', d), patch.object(harness, 'packet', lambda *a: 'PACKET'), \
                 patch.object(model_calls, 'ask', lambda w, m, u: seen.append(m[-1]['content']) or '```cpp\n%s```\nsymbol: Sub_82000010\n' % good), \
                 patch.object(cc, 'compile_text', lambda *a: OK), patch.object(model_calls, 'log_event', lambda *a, **k: None):
                a = types.SimpleNamespace(worker='w', wt='', seed=False, passes=1, rounds=8)
                r = harness.work_row(a, '', {}, ('1', '82000010', 8, ''))
                t.assertTrue(r['exact'] and r['src'] == good and len(seen) == 1)   # the old file, now refused, isn't taken
                a.note = '\n\nNOTE: the review says rename local_58'
                r = harness.work_row(a, '', {}, ('1', '82000010', 8, ''))   # with a note: asked again, past the new exact file
                t.assertEqual(len(seen), 2); t.assertIn('PACKET\n\nNOTE: the review says rename local_58', seen[-1])
        finally:
            shutil.rmtree(d, ignore_errors=True)

    def test_rules_from_the_ok_d_tools_only(t):
        [p.stop() for p in t.on]; t.on = []
        d = tempfile.mkdtemp()
        try:
            os.makedirs(d + '/tools')
            put(d + '/tools/match.py', MATCH)
            gitc(d, 'init', '-q'); gitc(d, 'add', '-A'); gitc(d, 'commit', '-qm', 'x')
            tree = gitc(d, 'rev-parse', 'HEAD:tools').strip()
            with patch.object(tools_hold, 'tools_seen', lambda: {}):   # nothing OK'd: no rules of the repo's
                t.assertEqual(cc.team_rules(d), ())
            with patch.object(tools_hold, 'tools_seen', lambda: {'cpp': {'tree': tree + ' - odd-1'}}):
                t.assertEqual(len(cc.team_rules(d)), 3)
                t.assertIn('local_58', cc.team_refused(d, BAD, '82000010'))
            put(d + '/tools/match.py', 'RULES = make()\n')   # a shape it can't read: said once, then none
            gitc(d, 'add', '-A'); gitc(d, 'commit', '-qm', 'y')
            tree2, said = gitc(d, 'rev-parse', 'HEAD:tools').strip(), io.StringIO()
            with patch.object(tools_hold, 'tools_seen', lambda: {'cpp': {'tree': tree2}}), contextlib.redirect_stdout(said):
                t.assertEqual((cc.team_rules(d), cc.team_rules(d)), ((), ()))
            t.assertEqual(said.getvalue().count('could not be read'), 1)
        finally:
            shutil.rmtree(d, ignore_errors=True)


HEAD = {'matches.csv': 'address,symbol,flags\n', 'README.md': '# Matches\n\n| Address | What | Flags |\n|---|---|---|\n'}
ROW = {'matches.csv': '%s,Sub_%s,/O2\n', 'README.md': '| %s | does %s | /O2 |\n'}


class Repair(unittest.TestCase):
    def setUp(t):
        t.d = tempfile.mkdtemp()
        t.wt, t.logged, t.gh, t.released, t.work = t.d + '/wt', [], [], [], []
        os.makedirs(t.wt); os.makedirs(t.d + '/o.git')
        gitc(t.d + '/o.git', 'init', '-q', '--bare'); gitc(t.wt, 'init', '-q'); gitc(t.wt, 'remote', 'add', 'origin', t.d + '/o.git')
        main = t.commit(['82000000'], {})
        t.pr_rows = ['82000010', '82000020', '82000030']
        tip = t.commit(['82000000'] + t.pr_rows, {'src/%s.cpp' % a: BAD.replace('82000010', a) for a in t.pr_rows})
        gitc(t.wt, 'push', '-q', 'origin', main + ':refs/heads/main', tip + ':refs/heads/work')
        res = {a: dict(addr=a, exact=True, size=8, src=BAD, sym='Sub_' + a, flags='/O2', score='2/2', runs=1, key='muse', tokens=[0, 0], diff=[])
               for a in t.pr_rows}
        t.b = dict(num=3, issue='100', pr=9, branch='work', tip=tip, pushed=list(t.pr_rows), released=[], results=res,
                   rows=[['1', a, 8, ''] for a in t.pr_rows], running={}, queue=[], claim='c')
        t.ag = types.SimpleNamespace(name='muse', keys=['muse'], model='m', line='tester/muse (m)', batches=[t.b], busy={'muse': 0}, matched={})
        t.comment = dict(author={'login': 'reviewer'}, authorAssociation='MEMBER', createdAt='2099-01-01T00:00:00Z', url='c1',
                         body='Two rows are refused: `src/82000010.cpp` (line 2) and 82000020 use #pragma; 82000099 is fine; 20261215.')
        t.p = dict(number=9, isDraft=False, mergeable='MERGEABLE', headRefOid=tip, author={'login': 'me'},
                   commits=[{'committedDate': '2026-12-15T00:00:00Z'}], comments=[t.comment])
        real = common.sh
        fixed = BAD.replace('#pragma intrinsic(_ReadWriteBarrier)\n', '').replace('local_58', 'sum')

        def sh(cmd, **k):
            if cmd[0] != 'gh':
                return real(cmd, **k)
            t.gh.append(cmd)
            return json.dumps([t.p]) if cmd[1:3] == ['pr', 'list'] else ''

        def work(a, guide, matched, row):   # 82000010 comes back fixed; 82000020 the same file again
            t.work.append((row[1], a.note, a.seed))
            src = fixed if row[1] == '82000010' else gitc(t.wt, 'show', '%s:src/%s.cpp' % (tip, row[1]))
            return dict(addr=row[1], exact=True, src=src, sym='Sub_' + row[1], flags='/O2', score='2/2', runs=3, diff=[])
        env = {k: 't' for k in ('GIT_AUTHOR_NAME', 'GIT_AUTHOR_EMAIL', 'GIT_COMMITTER_NAME', 'GIT_COMMITTER_EMAIL')}
        t.on = [patch.object(common, 'CPP_CLONE', t.wt), patch.object(common, 'STATE_DIR', t.d), patch.object(common, 'save', lambda: None),
                patch.dict(prs.LOOKED, {}, clear=True),
                patch.object(common, 'log', lambda *a: t.logged.append(' '.join(map(str, a)))), patch.object(common, 'sh', sh),
                patch.object(holds, 'on_hold', lambda now=False: []), patch.object(claiming, 'past_stop', lambda ag: False),
                patch.object(holds, 'current_guide', lambda: ''), patch.object(common, 'CRED', []),
                patch.object(pr_text, 'pr_body', lambda ag, b: 'body'), patch.object(pr_text, 'pr_title', lambda ag, b: 'title'),
                patch.object(releases, 'release', lambda ag, b, misses, why=None: t.released.append(([r['addr'] for r in misses], why))),
                patch.object(harness, 'work', work), patch.object(cc, 'compile_text', lambda *a: OK),
                patch.dict(os.environ, env)]
        [p.start() for p in t.on]

    def tearDown(t):
        [p.stop() for p in t.on]
        shutil.rmtree(t.d, ignore_errors=True)

    def commit(t, rows, files):
        for f in HEAD:
            files[f] = HEAD[f] + ''.join(ROW[f] % (a, a) for a in sorted(rows))
        for f, text in files.items():
            os.makedirs(os.path.dirname(t.wt + '/' + f), exist_ok=True)
            with open(t.wt + '/' + f, 'w', newline='\n') as h:
                h.write(text)
        gitc(t.wt, 'add', '-A'); gitc(t.wt, 'commit', '-qm', 'x')
        return gitc(t.wt, 'rev-parse', 'HEAD').strip()

    def again(t):
        prs.LOOKED.clear()
        prs.unblock(t.ag)

    def test_fixed_and_taken_out_once(t):
        prs.unblock(t.ag)
        t.assertEqual([(a, s) for a, _, s in t.work], [('82000010', False), ('82000020', False)])   # named rows of the PR only, from scratch
        t.assertIn(t.comment['body'], t.work[0][1]); t.assertIn('#pragma intrinsic(_ReadWriteBarrier)', t.work[0][1])   # the comment, and its file
        tip = gitc(t.d + '/o.git', 'rev-parse', 'work').strip()
        t.assertEqual(tip, t.b['tip'])
        t.assertEqual(gitc(t.wt, 'ls-tree', '-r', '--name-only', tip).split(), ['README.md', 'matches.csv', 'src/82000010.cpp', 'src/82000030.cpp'])
        t.assertNotIn('local_58', gitc(t.wt, 'show', tip + ':src/82000010.cpp'))
        t.assertEqual(gitc(t.wt, 'show', tip + ':matches.csv'), HEAD['matches.csv'] + ''.join(
            ROW['matches.csv'] % (a, a) for a in ('82000000', '82000010', '82000030')))
        t.assertEqual(gitc(t.wt, 'show', tip + ':README.md'), HEAD['README.md'] + ''.join(
            ROW['README.md'] % (a, a) for a in ('82000000',)) + '| 82000010 | adds | /O2 |\n' + ROW['README.md'] % ('82000030', '82000030'))
        t.assertTrue(commits.ours(t.p['headRefOid'], tip))   # its commits: the fleet's own
        t.assertEqual(t.b['pushed'], ['82000010', '82000030'])
        t.assertEqual([x[0] for x in t.released], [['82000020']])
        t.assertNotIn('reviewer', ' '.join(t.logged + [str(t.released)]))   # the commenter is never named
        t.assertEqual(t.b['holds'], ['c1'])
        t.assertTrue(any(c[1:3] == ['pr', 'edit'] for c in t.gh))
        n = len(t.work)
        t.again()   # the same comment: never acted on twice
        t.assertEqual(len(t.work), n)

    def test_outsider_or_no_row_named(t):
        t.comment['authorAssociation'] = 'NONE'   # anyone on GitHub may comment: only the team holds a PR
        prs.unblock(t.ag)
        t.assertEqual((t.work, t.b.get('holds')), ([], None))
        t.comment.update(authorAssociation='MEMBER', body='Please explain the volatile in 82000099.')
        t.again()
        t.assertEqual(t.work, []); t.assertEqual(t.b['holds'], ['c1'])
        t.assertTrue(any('names none of its rows' in x for x in t.logged))
        t.assertEqual(gitc(t.d + '/o.git', 'rev-parse', 'work').strip(), t.p['headRefOid'])   # nothing pushed

    def test_held_but_on_hold_or_draft(t):
        with patch.object(holds, 'on_hold', lambda now=False: ['cpp']):   # tools/ waits for an OK: nothing compiles, comment kept for later
            prs.unblock(t.ag)
        t.assertEqual((t.work, t.b.get('holds')), ([], None))
        t.p['isDraft'] = True
        t.again()
        t.assertEqual(t.work, [])


if __name__ == '__main__':
    unittest.main()
