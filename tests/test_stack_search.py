"""The C++ repo's stack.py as a row's last try: when it runs, what it may change, and what it never does."""
import contextlib
import io
import json
import os
import subprocess
import tempfile
import types
import unittest
from unittest.mock import patch

from tests import test_search as stock
from lsc4fleet.core import config, pinning, runner
from lsc4fleet.fleet import lifecycle
from lsc4fleet.matching import compile_compare, harness, sandbox, search, stack_search

ADDR = '82000004'
WANT = stock.GAME
NEAR = [*WANT[:3], 'li r6, 5', WANT[-1]]
SEED = 'void f() {\n    consume(1);\n}'
FIXED = 'void f() {\n    consume(2);\n}'
SWAPPED = 'next: saved registers (reg_saved 7) -> python tools/stack.py --registers --file 82000004 x.cpp'


def found(status='EXACT', text=FIXED, **more):
    return json.dumps(dict(addr=ADDR, status=status, start=9, best=0 if status == 'EXACT' else 4, compiles=700,
                           steps=[['constref a', 0]], text=text, **more))


class LastTry(unittest.TestCase):
    def setUp(self):
        self.state = tempfile.TemporaryDirectory()
        self.addCleanup(self.state.cleanup)
        self.wt = self.state.name.replace('\\', '/') + '/wt'
        os.makedirs(self.wt + '/tools')
        self.tool('ap.add_argument("--json")')
        self.runs, self.events = [], []

    def tool(self, text):
        with open(self.wt + '/tools/stack.py', 'w', encoding='utf-8') as f:
            f.write(text)

    def go(self, *answers, level='standard', src=SEED, verdict=True, was=NEAR, lock=None, flags='/O2', registers=None, swapped=False):
        answers = list(answers)

        def stack(wt, addr, text, args, cores, secs, s=None):
            self.runs.append(dict(zip(args[::2], args[1::2]), cores=cores, registers=args[-1] == '--registers'))
            return subprocess.CompletedProcess([], 0, answers.pop(0) + '\n', '')

        def build(wt, text, addr, sym, flags):
            return stock.compiled(stock.listing(WANT if verdict and 'consume(2)' in text else NEAR, WANT))
        listing = stock.listing(was, WANT)
        if swapped:   # match.py's advice stands just above its verdict
            listing = SWAPPED + '\n' + listing
        out = stock.compiled(listing)
        best = compile_compare.rank(out), src, 'Sub_' + ADDR, flags, out
        with (patch.object(config, 'STATE', self.state.name.replace('\\', '/')), patch.object(config, 'load', return_value={}),
              patch.object(pinning, 'compiler_changed', return_value=''), patch.object(runner, 'stack', stack),
              patch.object(pinning, 'locked', lock or (lambda *a: contextlib.nullcontext())),
              patch.object(compile_compare, 'compile_text', build),
              patch.object(compile_compare, 'team_refused', return_value=''),
              patch.object(stack_search.model_calls, 'log_event', lambda a, what, *r, **k: self.events.append(what))):
            return best, *stack_search.last_try(types.SimpleNamespace(wt=self.wt, worker='w', issue=1), ('1', ADDR, 64, ''),
                                                best, {k: v for k, v in (('stack_search', level), ('register_search', registers)) if v})

    def test_an_exact_source_that_fleet_confirms_wins(self):
        _, best, more = self.go(found())
        self.assertEqual(best[1], FIXED)
        self.assertTrue(compile_compare.score(best[4])[2])
        self.assertEqual(more, dict(stack=['constref a'], stack_compiles=700))
        self.assertEqual(self.events, ['stack_start', 'stack_result'])

    def test_its_word_alone_is_not_enough(self):
        was, best, more = self.go(found(), verdict=False)
        self.assertEqual(best, was)
        self.assertNotIn('stack', more)

    def test_a_source_fleet_refuses_never_wins(self):
        was, best, _ = self.go(found(text=FIXED + '\n__asm { nop }'))
        self.assertEqual(best, was)

    def test_a_closer_source_is_only_noted(self):
        was, best, more = self.go(found('no'))
        self.assertEqual(best, was)
        self.assertEqual(more['stack_note'], 'stack.py, 1 pass: not EXACT (its cost went from 9 to 4)')
        r = dict(exact=False, tried=['a'] * 12)
        harness.add_stacked(r, more)
        self.assertEqual((len(r['tried']), r['tried'][-1][:8], r['stack_compiles']), (12, 'stack.py', 700))

    def test_levels(self):
        for level, budgets in (('off', []), ('quick', ['1000']), ('standard', ['3000']), ('thorough', ['3000', '3000']),
                               ('', ['3000']), ('nonsense', ['3000'])):
            with self.subTest(level=level):
                self.runs.clear()
                self.go(found('no'), found('no'), level=level, src=SEED + '// ' + level)
                self.assertEqual([r['--budget'] for r in self.runs], budgets)
                self.assertEqual([r['--seed'] for r in self.runs], ['0', '1'][:len(budgets)])

    def test_the_same_source_is_not_searched_twice(self):
        self.go(found('no'))
        self.go()
        self.assertEqual(len(self.runs), 1)
        self.go(found('no'), level='thorough')   # only the pass it has not had
        self.assertEqual(self.runs[1]['--seed'], '1')
        self.tool('"--json" and new rules')   # another stack.py may find what this one did not
        self.go(found('no'))
        self.assertEqual(len(self.runs), 3)

    def test_better_rewordings_give_a_source_its_passes_again(self):
        os.makedirs(self.wt + '/tools/rewordings', exist_ok=True)
        kind, rules = self.wt + '/tools/rewordings/reread.py', self.wt + '/tools/rewordings/stack_rules.json'
        for path in (kind, rules, self.wt + '/tools/reword.py'):
            stack_search._passes(self.wt, ADDR, 'int f();', done=1)
            self.assertEqual(stack_search._passes(self.wt, ADDR, 'int f();'), 1)
            with open(path, 'w', encoding='utf-8') as f:
                f.write('changed')
            self.assertEqual(stack_search._passes(self.wt, ADDR, 'int f();'), 0, path)
        with open(self.wt + '/tools/unrelated.py', 'w', encoding='utf-8') as f:
            f.write('changed')
        stack_search._passes(self.wt, ADDR, 'int f();', done=1)
        self.assertEqual(stack_search._passes(self.wt, ADDR, 'int f();'), 1)

    def register_tool(self):
        self.tool('"--json" "--registers"')
        with open(self.wt + '/tools/stack_registers.py', 'w', encoding='utf-8') as f:
            f.write('one')

    @patch.object(stack_search, 'registers_off', lambda s=None: '')
    def test_a_register_search_follows_a_miss_when_it_is_on(self):
        self.register_tool()
        _, best, more = self.go(found('no'), found(), registers=True, swapped=True)
        self.assertEqual([r['registers'] for r in self.runs], [False, True])
        self.assertEqual(self.runs[1]['--budget'], str(stack_search.REGISTER_BUDGET))
        self.assertGreaterEqual(self.runs[1]['cores'], 2)
        self.assertEqual((best[1], more['stack'], more['stack_compiles']), (FIXED, ['constref a'], 1400))

    @patch.object(stack_search, 'registers_off', lambda s=None: '')
    def test_a_register_search_only_when_asked_and_only_for_swapped_registers(self):
        self.register_tool()
        for i, kw in enumerate((dict(swapped=True), dict(registers=True), dict(registers='yes', swapped=True))):
            with self.subTest(kw=kw):
                self.runs.clear()
                self.go(found('no'), src=SEED + '// %d' % i, **kw)
                self.assertEqual([r['registers'] for r in self.runs], [False])

    @patch.object(stack_search, 'registers_off', lambda s=None: '')
    def test_a_register_search_needs_no_deep_search(self):
        self.register_tool()
        far = [*WANT, *['nop'] * stack_search.MAX_COST]   # (match.py's advice decides here, not how far off it is)
        for level, was in (('off', NEAR), ('standard', far)):
            with self.subTest(level=level):
                self.runs.clear()
                _, _, more = self.go(found('no'), level=level, was=was, registers=True, swapped=True, src=SEED + '// ' + level)
                self.assertEqual([r['registers'] for r in self.runs], [True])
                self.assertIn('stack.py --registers', more['stack_note'])

    @patch.object(stack_search, 'registers_off', lambda s=None: '')
    def test_the_same_source_gets_one_register_search(self):
        self.register_tool()
        self.go(found('no'), found('no'), registers=True, swapped=True)
        self.go(registers=True, swapped=True)
        self.assertEqual(len(self.runs), 2)
        with open(self.wt + '/tools/stack_registers.py', 'w', encoding='utf-8') as f:
            f.write('two')
        self.go(found('no'), registers=True, swapped=True)   # a new register search, the same deep search
        self.assertEqual([r['registers'] for r in self.runs], [False, True, True])

    def test_where_a_register_search_cannot_run(self):
        self.register_tool()
        for why in ('nt', 'posix'):
            boxed = 'box' if why == 'nt' else ''
            with (self.subTest(why=why), patch.object(stack_search, 'WINDOWS', why == 'nt'),
                  patch.object(runner, 'boxed', return_value=boxed)):
                self.assertTrue(stack_search.registers_off({}))
                self.runs.clear()
                self.go(found('no'), registers=True, swapped=True, src=SEED + '// ' + why)
                self.assertEqual([r['registers'] for r in self.runs], [False])
        with patch.object(stack_search, 'WINDOWS', True), patch.object(runner, 'boxed', return_value=''):
            self.assertEqual(stack_search.registers_off({}), '')

    @patch.object(stack_search, 'registers_off', lambda s=None: '')
    def test_an_older_cpp_repo_has_no_register_search(self):
        self.go(found('no'), registers=True, swapped=True)
        self.assertEqual([r['registers'] for r in self.runs], [False])

    def test_a_source_with_all_its_passes_done_is_logged_as_skipped(self):
        self.go(found('no'))
        self.events.clear()
        self.go()
        self.assertEqual((len(self.runs), self.events), (1, ['stack_skip']))

    def test_too_far_off_gets_no_second_pass(self):
        self.go(found('too far'), level='thorough')
        self.assertEqual(len(self.runs), 1)

    def test_when_it_does_not_run(self):
        for kw in (dict(was=WANT), dict(src=''), dict(flags='/Fa')):
            with self.subTest(kw=kw):
                _, _, more = self.go(**kw)
                self.assertEqual(more, {})
        self.tool('no such option')
        self.assertEqual(self.go()[2], {})
        self.assertEqual(self.runs, [])

    def test_a_busy_pc_or_a_failure_costs_the_row_nothing(self):
        @contextlib.contextmanager
        def busy(*a):
            raise pinning.LockBusy('busy')
            yield
        was, best, more = self.go(lock=busy)
        self.assertEqual((best, more, self.events), (was, {}, ['stack_busy']))
        was, best, more = self.go('Traceback: no parser')
        self.assertEqual((best, more), (was, {}))

    def test_a_row_never_waits_for_the_search_slot(self):
        slot = pinning.locked(self.state.name.replace('\\', '/') + '/stack-search')
        waited = AssertionError('the row held its worker, waiting for the slot')
        with slot, patch.object(pinning.time, 'sleep', side_effect=waited):
            was, best, more = self.go(lock=pinning.locked)
        self.assertEqual((best, more, self.runs, self.events), (was, {}, [], ['stack_busy']))
        self.go(found('no'), lock=pinning.locked)   # the slot is free again
        self.assertEqual(len(self.runs), 1)

    def test_a_source_too_far_off_never_takes_the_slot(self):
        taken = []

        def lock(*a):
            taken.append(a)
            return contextlib.nullcontext()
        far = [*WANT, *['nop'] * (stack_search.MAX_COST // 3)]   # 3 for each extra instruction
        self.go(found('no'), was=far, lock=lock)
        self.assertEqual((len(taken), len(self.runs)), (1, 1))   # at MAX_COST: still searched
        self.events.clear()
        was, best, more = self.go(was=[*far, 'nop'], lock=lock)
        self.assertEqual((best, more, len(taken), self.events), (was, {}, 1, ['stack_far']))

    def test_cost_counts_as_stack_py_does(self):
        game = ['lwz r3, 4(r4)', 'cmpwi cr6, r3, 0', 'beq cr6, 0x82000018', 'bl 0x82001000', 'blr']
        for mine, want in ((game, 0), (['nop', *game], 3), (game[1:], 3),   # (one extra at the top is not every line after it)
                           (['lwz r5, 4(r4)', *game[1:]], 1), (['lwz r3, 8(r4)', *game[1:]], 2), (['lwz r5, 8(r4)', *game[1:]], 3),
                           (['lhz r3, 4(r4)', *game[1:]], 2), (['lwz r3, 0(r4)', *game[1:]], 0),   # (0: what the linker fills in)
                           ([*game[:2], 'beq cr6, 0x18', 'bl 0', 'blr'], 0)):
            with self.subTest(mine=mine):
                self.assertEqual(stack_search.cost(stock.listing(mine, game)), want)
        for ours in ('bl 0xfffffffffffffff4', 'bl 0xc', 'bl 0xa4', 'bl -0x24'):   # a right call is no difference
            self.assertEqual(stack_search.cost(stock.listing([ours], ['bl 0x82001000'])), 0, ours)
        self.assertEqual(stack_search.cost('** 82000010  bl 0                                 | bl 0x82001000   <- calls f, not g'), 2)

    def test_cores(self):
        for choice, have, want in (('auto', 24, 6), ('auto', 64, 8), ('auto', 2, 1), (None, 16, 4), ('50', 16, 8), ('25', 2, 1),
                                   ('75', 128, 60)):
            self.assertEqual(stack_search.cores(choice, have), want)


class NoParserInTheImage(unittest.TestCase):
    """stack.py and learn.py need tree-sitter in the Docker image. Without it every search ended at once (issue 108)."""
    BOX = dict(sandbox='box', sandbox_volume='v')
    GONE = "Traceback (most recent call last):\nModuleNotFoundError: No module named 'tree_sitter'"

    def setUp(self):
        sandbox.PARSER.clear()
        self.addCleanup(sandbox.PARSER.clear)

    def ask(self, *answers):
        """no_parser() once per answer (code, stderr); how many containers it took."""
        runs = [subprocess.CompletedProcess([], code, '', err) for code, err in answers]
        with patch.object(pinning, 'exe', return_value='docker'), patch.object(runner, 'run_tree', side_effect=runs) as tree:
            return [sandbox.no_parser(self.BOX) for _ in answers], tree

    def test_it_says_what_the_image_lacks(self):
        (why,), tree = self.ask((1, self.GONE))
        self.assertIn('tree-sitter==0.27.0', why)
        argv = tree.call_args[0][0]
        self.assertIn(['--network', 'none'], [argv[i:i + 2] for i in range(len(argv))])
        self.assertEqual(argv[-3:-1], ['box', '-c'])

    def test_a_good_image_is_asked_once(self):
        got, tree = self.ask((0, ''), (1, self.GONE))
        self.assertEqual((got, tree.call_count), (['', ''], 1))

    def test_a_rebuilt_image_is_noticed(self):
        self.assertTrue(self.ask((1, self.GONE))[0][0])
        self.assertTrue(self.ask((0, ''))[0][0])   # (not asked again for each miss)
        with patch.object(sandbox.time, 'time', return_value=sandbox.time.time() + sandbox.PARSER_SECS + 1):
            self.assertEqual(self.ask((0, ''))[0], [''])

    def test_docker_trouble_says_nothing_about_the_parser(self):
        self.assertEqual(self.ask((125, 'the daemon is not running'), (0, ''))[0], ['', ''])
        self.assertEqual(self.ask()[0], [])

    def test_nothing_is_asked_without_the_sandbox(self):
        with patch.object(runner, 'run_tree', side_effect=AssertionError('no container')):
            self.assertEqual(sandbox.no_parser({}), '')

    def test_a_miss_is_not_searched_and_the_log_says_so_once(self):
        t = LastTry('go')
        t.setUp()
        self.addCleanup(t.doCleanups)
        said = io.StringIO()
        with patch.object(sandbox, 'no_parser', return_value='no parser'), contextlib.redirect_stdout(said):
            for _ in range(2):
                was, best, more = t.go()
        self.assertEqual((best, more, t.runs, t.events), (was, {}, [], ['stack_no_parser'] * 2))
        self.assertEqual(said.getvalue().count('no parser'), 1)
        self.assertIn('error', said.getvalue())   # what fleet.py --status looks for
        t.go(found('no'))   # the image has it now: the source still has its pass
        self.assertEqual(len(t.runs), 1)

    def test_status_says_it_too(self):
        said = io.StringIO()
        with (patch.object(sandbox, 'no_parser', return_value='no parser'), patch.object(lifecycle, 'fleets', return_value=[]),
              patch.object(lifecycle.glob, 'glob', return_value=[]), patch.object(lifecycle, 'port_up', return_value=False),
              contextlib.redirect_stdout(said)):
            lifecycle.status()
        self.assertIn('no parser', said.getvalue())


class InBothLoops(unittest.TestCase):
    def test_after_the_last_reply(self):
        for loop in ('search', ''):
            with self.subTest(loop=loop or 'one file per reply'):
                def last_try(args, row, best, info):
                    out = stock.compiled(stock.listing(WANT, WANT))
                    return (compile_compare.rank(out), FIXED, best[2], best[3], out), dict(stack=['x'], stack_compiles=5)
                work = stock.harness.work

                def run(args, guide, matched, row):
                    stock.harness.BACKENDS['w']['loop'] = loop
                    return work(args, guide, matched, row)
                with patch.object(stock.harness, 'work', run), patch.object(stack_search, 'last_try', last_try):
                    r, messages, _ = stock.Tests.run_row(self, [stock.reply(SEED)], runs=1, rounds=1,
                                                         compiler=lambda *a: stock.listing(NEAR, WANT))
                self.assertTrue(messages)   # the model had its turn first
                self.assertEqual((r['exact'], r['src'], r['stack'], r['stack_compiles']), (True, FIXED, ['x'], 5))


class WhereItRuns(unittest.TestCase):
    def test_on_this_pc_at_low_priority_with_match_pys_environment(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = dict(TMP=tmp + '/cl')
            with (patch.object(runner, 'boxed', return_value=''), patch.object(runner, 'compile_env', return_value=env),
                  patch.object(runner, 'run_tree') as tree):
                runner.stack('C:/wt', ADDR, SEED, ['--seed', '0'], 6, 660, {})
        argv, secs = tree.call_args[0]
        self.assertEqual(argv[1:4], ['C:/wt/tools/stack.py', '--json', '--file'])
        self.assertEqual((argv[4], os.path.basename(argv[5]), argv[6:], secs), (ADDR, ADDR + '.cpp', ['-j', '6', '--seed', '0'], 660))
        self.assertTrue(tree.call_args[1]['low'])
        self.assertIs(tree.call_args[1]['env'], env)
        self.assertFalse(os.path.exists(argv[5]))   # its folder went with it

    def test_in_the_sandbox_the_same_walls_and_a_core_limit(self):
        s = dict(sandbox='box', sandbox_volume='v', image='C:/image.bin')
        done = subprocess.CompletedProcess([], 0, found(), '')
        with patch.object(pinning, 'exe', return_value='docker'), patch.object(runner, 'run_tree', return_value=done) as tree:
            runner.stack('C:/wt', ADDR, SEED, [], 6, 660, s)
        argv = tree.call_args[0][0]
        for pair in (['--network', 'none'], ['--cpus', '6'], ['-e', 'TOOL=stack.py']):
            self.assertIn(pair, [argv[i:i + 2] for i in range(len(argv))])
        self.assertEqual(argv[-6:], ['--json', '--file', ADDR, '/in/%s.cpp' % ADDR, '-j', '6'])
        self.assertTrue(all(argv[i + 1].endswith(':ro') for i, a in enumerate(argv) if a == '-v'))

    def test_match_py_runs_as_before(self):
        s = dict(sandbox='box', sandbox_volume='v', image='C:/image.bin')
        done = subprocess.CompletedProcess([], 0, '', '')
        with patch.object(pinning, 'exe', return_value='docker'), patch.object(runner, 'run_tree', return_value=done) as tree:
            sandbox.fresh(s, 'C:/wt', ['C:/tmp/%s.cpp' % ADDR, 'f', '/O2'])
        argv = tree.call_args[0][0]
        self.assertIn('TOOL=match.py', argv)
        self.assertNotIn('--cpus', argv)
        self.assertEqual(argv[-3:], ['/in/%s.cpp' % ADDR, 'f', '/O2'])


if __name__ == '__main__':
    unittest.main()
