"""Offline tests for picking and routing rows. Model calls and issue comments are fakes."""
import json, os, sys, tempfile, unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from lsc4fleet.batches import claiming, rolling_claims
from lsc4fleet.matching import stack_search
from lsc4fleet.core import common, config, function_sizes as sizes
from lsc4fleet.fleet import routing
from lsc4fleet.map import board_payload, map_commands, map_keylock
from lsc4fleet.matching import cli_agents, harness
from lsc4fleet.portal import settings_api, demo


class TestRouting(unittest.TestCase):
    def replace(self, module, name, value):
        stub = patch.object(module, name, value)
        stub.start()
        self.addCleanup(stub.stop)

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.replace(config, 'SETTINGS_FILE', str(self.root / 'settings.json'))
        self.replace(common, 'STATE_DIR', temp.name)
        self.replace(common, 'STOP', str(self.root / 'fleet.stop'))
        self.replace(common, 'save', Mock())
        self.replace(common, 'log', Mock())
        self.replace(config, 'line', lambda worker, info: worker)
        self.agents = [dict(name=n, connect='direct', jobs=1) for n in ('owner', 'first', 'last')]
        config.save(dict(agents=self.agents))
        self.replace(harness, 'BACKENDS', {a['name']: dict(agent=a['name'], port=None) for a in self.agents})
        self.ag = SimpleNamespace(name='owner', jobs=1, wait_until=0)
        self.args = SimpleNamespace(worker='owner', used=0, carry={})
        self.row = ['-', '82000000', 48, '']
        self.route = {'first': 'first', 'miss': 'last'}
        self.batch = dict(routes={self.row[1]: self.route}, running={})
        self.calls = []

    def visit(self, exact=None, fail=None):
        def work(args, guide, matched, row):
            self.calls.append(args.worker)
            if fail == args.worker:
                raise RuntimeError('simulated interruption')
            hit = args.worker == exact
            score = '12/12' if hit else '11/12' if args.worker == 'first' else '3/12'
            return dict(exact=hit, score=score, tokens=[10, 20], runs=2, secs=7, replies=1)
        with patch.object(harness, 'work', work):
            return routing.visit(self.ag, 'owner', self.batch, self.args, '', {}, self.row)

    def test_sharing_defaults_on_and_preserves_opt_out(self):
        self.replace(config, 'keys', lambda: {})
        self.agents[1].update(connect='claude-cli', api_model='claude-fable-5-2')
        self.agents[2].update(connect='codex-cli', rolling=True)
        settings_api.save_settings(dict(agents=self.agents))
        self.assertEqual([w['share_near'] for w in config.workers().values()], [True, True, True])
        settings_api.save_settings(dict(agent_updates=dict(first=dict(share_near=False, near_pct=90))))
        settings_api.save_settings(dict(agents=self.agents))
        self.assertEqual([w['share_near'] for w in config.workers().values()], [True, False, True])
        self.agents[1]['share_near'] = True
        settings_api.save_settings(dict(agents=self.agents))
        self.assertTrue(config.workers()['first']['share_near'])
        self.assertEqual(config.workers()['first']['near_pct'], 90)
        self.agents[1]['share_near'] = False
        settings_api.save_settings(dict(agents=self.agents))
        self.assertFalse(config.workers()['first']['share_near'])

    def test_near_priority_choices_and_preserves_non_default(self):
        self.replace(config, 'keys', lambda: {})
        settings_api.save_settings(dict(agents=self.agents))
        self.assertEqual(sizes.near_priority(sizes.for_agent('first')), 'near')
        settings_api.save_settings(dict(agent_updates=dict(first=dict(near_priority='no_near'))))
        self.assertEqual(sizes.near_priority(sizes.for_agent('first')), 'no_near')
        settings_api.save_settings(dict(agents=self.agents))
        self.assertEqual(sizes.near_priority(sizes.for_agent('first')), 'no_near')   # older client omits the select
        self.agents[1]['near_priority'] = 'normal'
        settings_api.save_settings(dict(agents=self.agents))
        self.assertEqual(sizes.near_priority(sizes.for_agent('first')), 'normal')
        with self.assertRaises(ValueError):
            settings_api.save_settings(dict(agent_updates=dict(first=dict(near_priority='invalid'))))

    def test_profile_resolution_and_settings(self):
        self.agents[0].update(api_model='openai/GPT-6.3-Astra', model='label', loop='search')
        self.agents[1].update(api_model='claude-fable-5-2', harness_profile='standard')
        self.agents[2].update(api_model='custom', harness_profile='frontier')
        settings_api.save_settings(dict(agents=self.agents))
        def profiles():
            with patch.object(config, 'keys', return_value={}):
                return [i['harness_profile'] for i in config.workers().values()]
        self.assertEqual(profiles(), ['standard', 'standard', 'frontier'])   # Astra gets no alpha profile unasked
        settings_api.save_settings(dict(agent_updates=dict(first=dict(harness_profile='auto'),
                                                          owner=dict(api_model='astral', model='fable'))))
        self.assertEqual(profiles(), ['standard', 'standard', 'frontier'])
        for profile in ('standard-rust', 'frontier-rust', 'combined-beta'):
            settings_api.save_settings(dict(agent_updates=dict(first=dict(harness_profile=profile))))
            self.assertEqual(profiles(), ['standard', profile, 'frontier'])
            settings_api.save_settings(dict(agents=config.load()['agents']))
            self.assertEqual(profiles()[1], profile)
        settings_api.save_settings(dict(agent_updates=dict(first=dict(harness_profile='auto'))))
        self.assertEqual(profiles()[1], 'standard')
        self.assertEqual(config.load()['agents'][0]['loop'], 'search')
        settings_api.save_settings(dict(agent_updates=dict(first=dict(cpu_preflight=True))))
        with patch.object(config, 'keys', return_value={}):
            self.assertEqual([w['cpu_preflight'] for w in config.workers().values()], [True, True, True])   # on by default
        settings_api.save_settings(dict(agents=config.load()['agents']))
        self.assertTrue(next(a for a in config.load()['agents'] if a['name'] == 'first')['cpu_preflight'])
        settings_api.save_settings(dict(agent_updates=dict(first=dict(cpu_preflight=False))))
        self.assertFalse(next(a for a in config.load()['agents'] if a['name'] == 'first')['cpu_preflight'])
        with patch.object(config, 'keys', return_value={}):
            self.assertFalse(any(w['cli_session'] for w in config.workers().values()))   # off by default
            settings_api.save_settings(dict(agent_updates=dict(first=dict(cli_session=True))))
            self.assertEqual([w['cli_session'] for w in config.workers().values()].count(True), 1)
        first = lambda: next(a for a in config.load()['agents'] if a['name'] == 'first')
        self.assertEqual(stack_search.level(first()), 'standard')   # the deep search is on until someone turns it off
        settings_api.save_settings(dict(agent_updates=dict(first=dict(stack_search='off'))))
        settings_api.save_settings(dict(agents=[{k: v for k, v in a.items() if k != 'stack_search'} for a in config.load()['agents']]))
        self.assertEqual(stack_search.level(first()), 'off')   # an older client omits the choice: it stays
        with self.assertRaisesRegex(ValueError, 'stack_search must be one of'):
            settings_api.save_settings(dict(agent_updates=dict(first=dict(stack_search='max'))))
        works = lambda: [w['register_search'] for w in config.workers().values()]
        self.assertNotIn(True, works())   # off until someone turns it on
        settings_api.save_settings(dict(agent_updates=dict(first=dict(register_search=True))))
        settings_api.save_settings(dict(agents=[{k: v for k, v in a.items() if k != 'register_search'} for a in config.load()['agents']]))
        self.assertIs(first()['register_search'], True)   # an older client omits it: it stays
        self.assertEqual(works().count(True), 1)
        with self.assertRaisesRegex(ValueError, 'register_search must be true or false'):
            settings_api.save_settings(dict(agent_updates=dict(first=dict(register_search='true'))))
        self.assertEqual(config.load()['stack_cpu'], 'auto')
        settings_api.save_settings(dict(stack_cpu='50'))
        self.assertEqual(config.load()['stack_cpu'], '50')
        with self.assertRaisesRegex(ValueError, 'CPU for deep search'):
            settings_api.save_settings(dict(stack_cpu='100'))
        self.assertIs(config.load()['record_fixes'], True)
        settings_api.save_settings(dict(record_fixes=False))
        settings_api.save_settings(dict(stack_cpu='auto'))   # an older page doesn't send it: the choice stays
        self.assertIs(config.load()['record_fixes'], False)
        with self.assertRaisesRegex(ValueError, 'must be true or false'):
            settings_api.save_settings(dict(record_fixes='false'))
        with self.assertRaisesRegex(ValueError, 'cpu_preflight must be true or false'):
            settings_api.save_settings(dict(agent_updates=dict(first=dict(cpu_preflight='true'))))
        for agent in (dict(api_model='claude-fable-5-2'), dict(api_model='claude-fable-5-2', harness_profile='auto'),
                      dict(connect='litellm', litellm_model='openai/gpt-6.3-astra')):
            self.assertEqual(config.harness_profile(agent), 'standard')
        with self.assertRaises(ValueError):
            settings_api.save_settings(dict(agent_updates=dict(first=dict(harness_profile='oops'))))

    def test_routed_miss_keeps_prior_on_resume(self):
        previous = dict(addr=self.row[1], exact=False, sym='MyClass::f', flags='/O1', src='int my_source;',
                        score='11/12', tokens=[1, 2], tried=['change signature'])
        self.batch['route_results'] = {self.row[1]: dict(best=previous, tried=['first'])}
        with patch.object(harness, 'work', return_value=dict(exact=True, tokens=[1, 2])) as call:
            routing.visit(self.ag, 'owner', self.batch, self.args, '', {}, self.row)
        self.assertEqual(call.call_args.args[0].prior, previous)

    def test_lower_score_keeps_new_notes(self):
        old = dict(exact=False, score='11/12', tokens=[1, 2], tried=['first', 'shared'])
        new = dict(old, score='9/12', tried=['shared', 'second'])
        best = routing.combine(old, new)
        self.assertEqual((best['score'], best['tried']), ('11/12', ['first', 'shared', 'second']))

    def test_first_can_solve_before_owner(self):
        r = self.visit(exact='first')
        self.assertEqual(self.calls, ['first'])
        self.assertEqual((r['key'], r['path'], r['tokens']), ('first', ['first'], [10, 20]))

    def test_miss_order_and_best_attribution(self):
        r = self.visit()
        self.assertEqual(self.calls, ['first', 'owner', 'last'])
        self.assertEqual(r['path'], self.calls)
        self.assertEqual((r['line'], r['score'], r['tokens'], r['runs'], r['secs']), ('first', '11/12', [30, 60], 6, 21))

    def test_owner_miss_goes_directly_to_fallback(self):
        del self.route['first']
        r = self.visit(exact='last')
        self.assertEqual(self.calls, ['owner', 'last'])
        self.assertEqual((r['key'], r['exact']), ('last', True))

    def test_retry_does_not_repeat_first_visit(self):
        with self.assertRaises(RuntimeError):
            self.visit(fail='owner')
        self.assertEqual(self.batch['route_results'][self.row[1]]['tried'], ['first'])
        r = self.visit(exact='owner')
        self.assertEqual(self.calls, ['first', 'owner', 'owner'])
        self.assertEqual((r['key'], r['runs'], r['path']), ('owner', 4, ['first', 'owner']))

    def test_unavailable_and_failing_destinations(self):
        self.agents[1]['enabled'] = False
        config.save(dict(agents=self.agents))
        r = self.visit(fail='last')
        self.assertEqual(self.calls, ['owner', 'last'])
        self.assertEqual(r['key'], 'owner')

    def test_disable_destination_while_waiting_for_a_slot(self):
        def disable(_):
            self.agents[1]['enabled'] = False
            config.save(dict(agents=self.agents))
        with routing.slot(['first'], 1), patch.object(routing.time, 'sleep', disable):
            result = self.visit(exact='owner')
        self.assertEqual((self.calls, result['path']), (['owner'], ['owner']))

    def test_disable_and_reenable_preserves_saved_destinations(self):
        self.agents[0].update(size_bands=['33-64'], routes={'33-64': self.route})
        settings_api.save_settings(dict(agents=self.agents))
        for enabled in (False, True):
            self.agents[1]['enabled'] = enabled
            settings_api.save_settings(dict(agents=self.agents))
            self.assertEqual(sizes.for_agent('owner')['routes']['33-64'], self.route)
            self.assertEqual('first' in sizes.targets(config.load()['agents']), enabled)

    def test_parallel_visits_share_a_slot(self):
        p = self.root / 'slot.lock'
        with p.open('a+b') as f, p.open('a+b') as g:
            self.assertTrue(routing._reserve(f, 0))
            self.assertFalse(routing._reserve(g, 0))
        with p.open('a+b') as g:
            self.assertTrue(routing._reserve(g, 0))

    def test_recovery_strips_comments_like_the_claim_picker(self):
        kept, returned = '82000000', '82000004'
        batch = dict(issue='123', queue=[kept, returned], released=[])
        agent = SimpleNamespace(name='owner', batches=[batch], matched={})
        comments = [('me', '\n claim: me/owner ' + kept + ' ' + returned),
                    ('me', '\t release ' + returned),
                    ('me', 'Ordinary discussion of ' + kept)]
        answer = '\n'.join(json.dumps(c) for c in comments)
        with patch.object(config, 'me', return_value='me'), patch.object(common, 'sh', return_value=answer):
            routing.recover_claims(agent)
        self.assertEqual(batch['queue'], [kept])
        self.assertEqual(batch['released'], [returned])

    def test_bands_and_old_settings(self):
        self.assertEqual(len(sizes.BANDS), 10)
        self.assertEqual(sizes.selected({}), list(sizes.BANDS)[:5])
        self.assertEqual(sizes.ranges(dict(min_bytes=40, max_bytes=90)), ((40, 90),))
        self.assertEqual(sizes.ranges(dict(size_bands=['4097+', '33-64'])), ((33, 64), (4097, None)))
        for key, (lo, hi, _) in sizes.BANDS.items():
            self.assertEqual(sizes.band(lo), key)
            self.assertEqual(sizes.band(hi or 100000), key)
        for bad in ('33-64', ['33-64', '33-64'], ['33-65'], [{}]):
            with self.assertRaises(ValueError):
                sizes.validate(bad)

    def test_no_sizes_suspends_new_claims(self):
        self.agents[0]['size_bands'] = []
        config.save(dict(agents=self.agents))
        self.assertFalse(rolling_claims.may_claim(self.ag))
        self.ag.wait_until = 10**12
        self.agents[0]['size_bands'] = ['4097+']
        config.save(dict(agents=self.agents))
        self.assertTrue(rolling_claims.may_claim(self.ag))

    def test_route_validation(self):
        self.agents.extend([dict(name='off', enabled=False), dict(name='helper', helps='owner')])
        for route in [{'first': x} for x in ('owner', 'absent', 'off', 'helper')] + [dict(first='last', miss='last'), {}, {'extra': 'last'}]:
            with self.assertRaises(ValueError):
                sizes.apply(self.agents[0], dict(size_bands=['33-64'], routes={'33-64': route}), self.agents)
        with self.assertRaises(ValueError):
            sizes.apply(self.agents[0], dict(size_bands=[], routes={'33-64': self.route}), self.agents)

    def test_save_keeps_other_agents_and_detects_stale_forms(self):
        old = sizes.rules(self.agents[0])
        self.agents[0]['routing_before'] = old
        request = dict(agent='owner', previous=old, size_bands=['33-64'], routes={'33-64': self.route})
        saved = settings_api.save_routing(request)
        self.assertEqual(config.load()['agents'][1:], self.agents[1:])
        with self.assertRaisesRegex(ValueError, 'changed'):
            settings_api.save_routing(request)
        self.agents[0]['jobs'] = 2
        settings_api.save_settings(dict(agents=self.agents))
        owner = sizes.for_agent('owner')
        self.assertEqual((sizes.rules(owner), owner['jobs']), (saved, 2))
        self.assertNotIn('routing_before', owner)
        self.agents[0]['size_bands'] = []
        with self.assertRaisesRegex(ValueError, 'changed'):
            settings_api.save_settings(dict(agents=self.agents))

    def test_rolling_refill_keeps_existing_plans_and_clears_stale_attempts(self):
        owner = SimpleNamespace(name='owner', batches=[])
        owner.cur = lambda: owner.batches[-1] if owner.batches else None
        a, b = '82000004', '82000008'
        index = self.root / 'rust/docs/function-index'
        index.mkdir(parents=True)
        (index / 'functions.csv').write_text('address,size\n82000004,36\n82000008,40\n', encoding='utf-8')
        (self.root / 'matches.csv').write_text('address,name,flags\n', encoding='utf-8')
        self.replace(common, 'RUST_CLONE', str(self.root))
        self.replace(common, 'CPP_CLONE', str(self.root))
        claiming.new_batch(owner, '123', [a, b], 'url1', routes={'33-64': {'first': 'first'}})
        batch = owner.cur()
        batch.update(queue=[a], results={b: {'exact': False}}, visits={b: ['first']},
                     released=[b], route_results={b: {'tried': ['first']}})
        claiming.new_batch(owner, '123', [b], 'url2', routes={'33-64': {'miss': 'last'}})
        self.assertIs(owner.cur(), batch)
        self.assertEqual(batch['routes'], {a: {'first': 'first'}, b: {'miss': 'last'}})
        self.assertEqual(batch['queue'], [a, b])
        for field in ('results', 'visits', 'released', 'route_results'):
            self.assertNotIn(b, batch[field])
        batch.update(queue=[b], released=[a], visits={a: ['first']})
        rolling_claims.split(owner, batch)
        self.assertEqual(owner.batches[0]['routes'], {a: {'first': 'first'}})
        self.assertEqual(batch['routes'], {b: {'miss': 'last'}})
        self.assertEqual(batch['visits'], {})

    def test_picker_limits_before_count(self):
        src = """INDEX = 'index'
NOT_YET = set()
def cpp_more():
    rows.append((z, int(f['size'] or 0), a))
def cpp_pick(todo, taken, matched, text, count):
    return [a for a in dict.fromkeys(todo) if a not in taken and a not in matched and a not in text][:count]
def main():
    if True:
        got = cpp_pick(todo + cpp_more(me, systems, local_csv(INDEX), skip), taken, matched, prs, a.count)
"""
        for ranges, expected in [(((33, 64), (4097, None)), ['B', 'E']), ((), [])]:
            patched, ok = claiming.picker_source(src, ranges=ranges)
            self.assertTrue(ok)
            ns = {}
            exec(patched, ns)
            ns['_SIZES'].update(A=32, B=64, C=65, D=4096, E=4100, F=44)
            self.assertEqual(ns['cpp_pick']('XABCDEF', [], [], [], 2), expected)

    def test_claim_guard_checks_pause_and_settings_immediately_before_post(self):
        src = """def post(n, CPP, comment):
    run('gh', 'issue', 'comment', n, '-R', CPP, '--body', comment)
"""
        ns = {'run': Mock()}
        stamp = claiming.settings_stamp()
        self.assertIsNone(claiming.guard_claim('unexpected source', stamp))
        exec(claiming.guard_claim(src, stamp), ns)
        ns['post']('n', 'cpp', 'claim')
        for p in (Path(common.STOP), self.root / 'regular.pause'):
            p.touch()
            with self.assertRaises(SystemExit):
                ns['post']('n', 'cpp', 'claim')
            p.unlink()
        os.utime(config.SETTINGS_FILE, ns=(stamp, stamp + 1000000000))
        with self.assertRaises(SystemExit):
            ns['post']('n', 'cpp', 'claim')
        ns['run'].assert_called_once()

    def test_two_models_share_the_claude_cli_login_and_route_by_agent(self):
        agents = [dict(name=n, preset='claude-cli', connect='claude-cli', api_model='claude-' + n + '-' + version, jobs=1)
                  for n, version in [('opus', '5-5'), ('fable', '5-2')]]
        agents[0].update(size_bands=['33-64', '65-128'], routes={'33-64': {'first': 'fable'}, '65-128': {'miss': 'fable'}})
        agents[1].update(size_bands=[])
        settings_api.save_settings(dict(agents=agents))
        with patch.object(config, 'keys', return_value={}):
            workers = config.workers()
        self.assertEqual(set(workers), {'opus', 'fable'})
        self.replace(harness, 'BACKENDS', workers)
        self.ag.name = self.args.worker = 'opus'
        routes = sizes.for_agent('opus')['routes']
        for size, expected in [(48, ['fable']), (80, ['opus', 'fable'])]:
            self.calls.clear()
            self.row[2] = size
            batch = dict(routes={self.row[1]: routes[sizes.band(size)]}, running={})
            def work(args, guide, matched, row):
                self.calls.append(args.worker)
                return dict(exact=args.worker == 'fable', score='1/2', tokens=[1, 1])
            with patch.object(harness, 'work', work):
                result = routing.visit(self.ag, 'opus', batch, self.args, '', {}, self.row)
            self.assertEqual((self.calls, result['key']), (expected, 'fable'))
        with patch.object(cli_agents.pinning, 'exe', return_value='claude'):
            opus, fable = [cli_agents.cli_cmd(workers[name], 'work', 'home') for name in ('opus', 'fable')]
        self.assertIn('--model=claude-opus-5-5', opus[0])
        self.assertIn('--model=claude-fable-5-2', fable[0])
        self.assertTrue(opus[2] == fable[2])   # same CLI environment, without printing any of it

    def test_new_cli_models_get_sizes_without_overriding_saved_rules(self):
        agents = [dict(name='worker%d' % i, connect=key, api_model=model, jobs=1)
                  for i, (key, model) in enumerate([
                      ('claude-cli', 'claude-haiku-5-5'), ('codex-cli', 'gpt-6.2-sol'), ('claude-cli', 'claude-opus-5-5'),
                      ('claude-cli', 'claude-fable-5-2'), ('codex-cli', 'gpt-6.3-astra'), ('agy-cli', 'gemini-4-neon-high'),
                      ('agy-cli', 'custom-flash'), ('codex-cli', '')])]
        settings_api.save_settings(dict(agents=agents))
        saved = config.load()['agents']
        bands = list(sizes.BANDS)
        self.assertEqual([a['size_bands'] for a in saved],
                         [bands[:6], bands[6:7], bands[7:8], bands[8:], bands[8:], bands[8:], bands[:6], bands[6:7]])
        self.assertEqual(sizes.ranges(saved[3]), ((2049, 4096), (4097, None)))
        settings_api.save_settings(dict(agent_updates=dict(worker0=dict(api_model='claude-fable-5-2'), worker1=dict(size_bands=[]))))
        self.assertEqual(sizes.for_agent('worker0')['size_bands'], bands[:6])
        self.assertEqual(sizes.ranges(sizes.for_agent('worker1')), ())

    def test_cli_suggestions_preserve_legacy_and_manual_limits(self):
        old = dict(name='original', connect='claude-cli', api_model='claude-fable-5-2')
        config.save(dict(agents=[old]))
        settings_api.save_settings(dict(agents=[old, dict(old, name='none', size_bands=[]), dict(old, name='some', max_bytes=88)]))
        self.assertEqual([sizes.ranges(a) for a in config.load()['agents']], [((1, 256),), (), ((1, 88),)])
        for key in ('claude-cli', 'codex-cli', 'agy-cli'):
            for model, _ in config.PRESETS[key]['models']:
                self.assertTrue(sizes.validate(sizes.suggested(dict(connect=key, api_model=model))))

    def test_named_edits_keep_other_agents_keys_and_routes(self):
        owner = self.agents[0]
        owner.update(keys=['saved'], custom=True, size_bands=['1-32', '33-64'], routes={'1-32': {'miss': 'last'}})
        config.save(dict(agents=self.agents))
        settings_api.save_settings(dict(max_prs=4, agent_updates=dict(owner=dict(api_model='new', routes={'33-64': self.route}))))
        saved = config.load()
        self.assertEqual(saved['max_prs'], 4)
        self.assertEqual(saved['agents'][1:], self.agents[1:])
        self.assertEqual(saved['agents'][0], dict(owner, api_model='new', routes={'1-32': {'miss': 'last'}, '33-64': self.route}))
        settings_api.save_settings(dict(agent_updates=dict(owner=dict(routes={'1-32': None}))))
        self.assertEqual(config.load()['agents'][0]['routes'], {'33-64': self.route})
        settings_api.save_settings(dict(agent_updates=dict(owner=dict(size_bands=['1-32']))))
        self.assertNotIn('routes', config.load()['agents'][0])

    def test_the_maps_key_asks_are_saved_under_the_settings_lock(self):
        self.replace(config, 'KEYS_FILE', str(self.root / 'keys.json'))
        self.replace(map_commands, 'WAIT', str(self.root / 'map_wait.json'))
        owner, locked = self.agents[0], []
        to = board_payload.dest(owner)
        self.replace(map_keylock, 'unseal', lambda kid, ct: dict(agent='owner', to=to, key='from-the-map'))
        for name in ('add_key', 'drop_key'):
            self.replace(config, name, lambda *a, real=getattr(config, name): (
                locked.append(settings_api.SETTINGS_LOCK.locked()), real(*a))[1])
        asks = dict(addkey_a=dict(agent='owner', model=board_payload.model(owner), to=to, kid='k', ct=['c']),
                    drop_owner_1=dict(agent='owner', key='owner_1'))
        map_commands.waits(asks)
        settings_api.map_wait('addkey_a', True, map_commands.shown(asks['addkey_a']))
        self.assertEqual((config.load()['agents'][0]['keys'], config.keys()), (['owner_1'], {'owner_1': 'from-the-map'}))
        settings_api.map_wait('drop_owner_1', True, map_commands.shown(asks['drop_owner_1']))
        self.assertEqual((config.load()['agents'][0]['keys'], config.keys()), ([], {}))
        self.assertEqual(locked, [True, True])

    def test_named_edits_support_two_models_on_one_login(self):
        settings_api.save_settings(dict(agent_updates={
            'owner': dict(connect='claude-cli', api_model='claude-opus-5-5', effort='xhigh', routes={'65-128': {'miss': 'last'}}),
            'last': dict(connect='claude-cli', api_model='claude-fable-5-2', size_bands=[]),
        }))
        owner, _, last = config.load()['agents']
        self.assertEqual((owner['effort'], owner['routes']['65-128']['miss'], last['size_bands']), ('xhigh', 'last', []))
        self.assertEqual((owner['api_model'], last['api_model']), ('claude-opus-5-5', 'claude-fable-5-2'))

    def test_named_edits_validate_together_before_saving(self):
        before = config.load()
        for change in [dict(agents=[], agent_updates={}), dict(agent_updates=None), dict(agent_updates=dict(missing={})),
                       dict(agent_updates=dict(owner=dict(api_model=[]))), dict(agent_updates=dict(owner=dict(enabled='false'))),
                       dict(agent_updates=dict(owner=dict(keys=[]))), dict(agent_updates=dict(owner=dict(routes=[]))),
                       dict(agent_updates=dict(owner=dict(routes={'33-64': self.route}), last=dict(enabled=False)))]:
            with self.assertRaises(ValueError):
                settings_api.save_settings(dict(change, max_prs=5))
            self.assertEqual(config.load(), before)

    def test_demo_uses_only_sample_data(self):
        with patch.object(config, 'load', side_effect=AssertionError('accessed live settings')):
            data = demo.snapshot()
        self.assertEqual({a['mode'] for a in data['/api/workers']['agents']}, {'Standard', 'Rolling'})
        self.assertEqual(len(data['/api/state']['sizes']), 10)
        self.assertNotIn('mikus', data['/api/settings']['presets'])
        first = data['/api/settings']['sizes'][0]
        self.assertEqual(first['total'], first['matched'] + first['sdk'])
        self.assertFalse(sum(first['held'].values()))
        self.assertTrue(all(r['bytes'] > first['hi'] for r in data['/api/workers']['rows']))
        agents = data['/api/workers']['agents']
        cards = data['/api/settings']['settings']['agents']
        self.assertEqual([(a['name'], a['api_model'], a['routes']) for a in cards],
                         [(a['name'], a['model'], a['rules']['routes']) for a in agents])
        self.assertEqual([a['name'] for a in agents if a['connect'] == 'claude-cli'], ['opus', 'fable'])
        paths = [r['path'] for r in data['/api/workers']['rows'] if r['agent'] == 'opus' and r['state'] == 'running']
        self.assertIn(['opus', 'fable'], paths)
        self.assertIn(['fable'], paths)


if __name__ == '__main__':
    unittest.main()
