"""Real pipes and scripted offline CLI events. No account or provider is needed."""
import contextlib, json, os, subprocess, sys, tempfile, threading, time, unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from lsc4fleet.matching import agy_acp, cli_agents, cli_capabilities, cli_process, harness, model_calls


class Transport(unittest.TestCase):
    def setUp(self):
        self.cwd = self.enterContext(tempfile.TemporaryDirectory())
        self.session = Path(self.cwd, 'antigravity-unified-session')
        self.enterContext(patch.object(cli_agents, 'agy_session_file', return_value=self.session))
        self.enterContext(patch.dict(os.environ, LSC4_AGY_TRANSPORT='auto', LSC4_CLI_MAX_BYTES='4194304'))

    def run_child(self, source, observe=lambda line: None, **options):
        return cli_process.run([sys.executable, '-I', '-c', source], cwd=self.cwd, input='hello',
                               options=options, env=os.environ, observe=observe)

    def test_stream_and_cancel_tree(self):
        cancel = threading.Event()
        lines = []

        def observe(line):
            lines.append(line.strip())
            cancel.set()

        source = """import subprocess, sys, time
child = subprocess.Popen([sys.executable, '-c', 'import time,pathlib;time.sleep(.7);pathlib.Path("alive").touch()'])
print(input(), flush=True)
time.sleep(10)
"""
        with self.assertRaises(InterruptedError):
            self.run_child(source, observe, cancel=cancel, timeout=4)
        self.assertEqual(lines, ['hello'])
        time.sleep(1)
        self.assertFalse(Path(self.cwd, 'alive').exists())

    def test_bounded_stdio_and_deadline(self):
        with self.assertRaises(TimeoutError):
            self.run_child('import time;time.sleep(5)', deadline=time.time() + .2)
        with patch.dict(os.environ, LSC4_CLI_MAX_BYTES='128'):
            for pipe in ('stdout', 'stderr'):
                with self.assertRaisesRegex(RuntimeError, 'MAX_BYTES'):
                    self.run_child("import sys;sys.%s.write('x'*1000000)" % pipe)
        r = self.run_child("import sys;sys.stdout.write(input());sys.stderr.write('err')")
        self.assertEqual((r.stdout, r.stderr, r.returncode), ('hello\n', 'err', 0))

    def test_check_replacement(self):
        with patch.object(cli_agents, 'CODEX_FEATURES', {}), patch.object(subprocess, 'run') as run:
            run.return_value = subprocess.CompletedProcess([], 0, 'code_mode_host stable false')
            for _ in range(2):
                cli_agents.codex_check(dict(CODEX_HOME=self.cwd), 'old')
            run.return_value = subprocess.CompletedProcess([], 0, 'code_mode_host stable true')
            with self.assertRaisesRegex(RuntimeError, 'code-mode'):
                cli_agents.codex_check(dict(CODEX_HOME=self.cwd), 'new')
            self.assertEqual(run.call_count, 2)

    def test_approval_and_probes(self):
        cli_capabilities.probe.cache_clear()
        self.addCleanup(cli_capabilities.probe.cache_clear)
        with patch.object(cli_capabilities.pinning, 'exe', return_value='new'), patch.object(subprocess, 'run') as run:
            run.side_effect = [subprocess.CompletedProcess([], 0, value, '') for value in
                               ('1.5.31', '  acp  Start\n--effort stream-json',
                                '--gemini-dir --app-data-dir --sandbox --disable-telemetry --include-default-customizations')]
            cli_capabilities.approved({'agy': 'old'}, {'exe': {'agy': 'new'}})
            version, caps = cli_capabilities.probe('agy', 'new')
            self.assertEqual(version, '1.5.31')
            self.assertTrue({'acp', '--effort', 'stream-json'} <= caps)
            self.assertEqual(run.call_count, 3)
            for call in run.call_args_list:
                self.assertEqual(call.kwargs['env']['AGY_CLI_DISABLE_AUTO_UPDATE'], 'true')

    def test_opencode_v2_uses_standalone_and_ordered_permissions(self):
        caps = {'--standalone', '--format', '--model'}
        b = {'connect': 'opencode-cli', 'api_model': 'opencode/muse-ember-1.1-free'}
        with tempfile.TemporaryDirectory() as home, patch.object(cli_agents.pinning, 'exe', return_value='opencode'), \
                patch.dict(os.environ, OPENCODE_PERMISSION='stale'):
            cmd, _, env = cli_agents.cli_cmd(dict(b), 'W', home, caps=caps)
            self.assertEqual(cmd[:3], ['opencode', 'run', '--standalone'])
            self.assertNotIn('--pure', cmd)
            self.assertIn('--format', cmd)
            self.assertIn('--model=opencode/muse-ember-1.1-free', cmd)
            self.assertNotIn('OPENCODE_PERMISSION', env)
            self.assertEqual(json.loads(env['OPENCODE_CONFIG_CONTENT'])['permissions'], [
                {'action': '*', 'resource': '*', 'effect': 'deny'},
                {'action': 'read', 'resource': '*', 'effect': 'allow'}])
            v1, _, v1_env = cli_agents.cli_cmd(dict(b), 'W', home, caps={'--pure'})
            self.assertIn('--pure', v1)
            self.assertNotIn('--standalone', v1)
            self.assertIn('OPENCODE_PERMISSION', v1_env)

    def test_opencode_v2_ask_cli(self):
        seen = {}

        def run(cmd, **kw):
            seen.update(cmd=cmd, env=kw['env'])
            out = ('{"type":"step_start"}\n'
                   '{"type":"text","part":{"text":"ok"}}\n'
                   '{"type":"step_finish","part":{"tokens":{"input":4,"output":2,"cache":{"read":3}}}}\n')
            return subprocess.CompletedProcess(cmd, 0, out, '')

        usage = [0, 0]
        with patch.object(cli_agents.pinning, 'exe', return_value='opencode'), \
                patch.object(cli_capabilities, 'probe', return_value=('2.5.1', {'--standalone', '--format'})), \
                patch.object(cli_process, 'run', side_effect=run):
            reply = cli_agents.ask_cli({'connect': 'opencode-cli', 'api_model': 'opencode/muse-ember-1.1-free'},
                                       [{'role': 'user', 'content': 'hi'}], usage)
        self.assertEqual((reply, usage), ('ok', [7, 2]))
        self.assertIn('--standalone', seen['cmd'])
        self.assertNotIn('--pure', seen['cmd'])
        self.assertIn('OPENCODE_CONFIG_CONTENT', seen['env'])

    def test_tool_events(self):
        for name, event in [
            ('codex', dict(item=dict(type='command_execution'))),
            ('claude', dict(event=dict(content_block=dict(type='tool_use')))),
            ('agy', dict(step_update=dict(step_type='tool'))),
            ('opencode', dict(type='tool_use')),
        ]:
            with self.subTest(name=name), self.assertRaisesRegex(RuntimeError, 'tool'):
                cli_agents.stream_event(name + '-cli', json.dumps(event), None, None)

    def test_argv_and_telemetry(self):
        schema = {'type': 'object', 'properties': {'x': {'type': 'integer'}}, 'required': ['x']}
        caps = {'--output-schema', '--json-schema', '--disable-slash-commands', 'stream-json', '--effort'}
        for name in ('codex', 'claude', 'agy'):
            def run(cmd, **kw):
                if name == 'codex':
                    self.assertEqual(cmd[-1], '-')
                    self.assertEqual(json.loads(Path(cmd[-2]).read_text()), schema)
                    self.assertIn('model_reasoning_effort="xhigh"', cmd)
                    Path(cmd[cmd.index('-o')+1]).write_text('{"x":1}')
                    events = [dict(item=dict(type='agent_message', text='hello')), dict(type='turn.completed', usage=u)]
                else:
                    self.assertIn('--disable-slash-commands', cmd)
                    self.assertIn('stream-json', cmd)
                    self.assertIn('--effort', cmd)
                    self.assertEqual(cmd[cmd.index('--effort')+1], 'xhigh' if name == 'agy' else 'max')
                    self.assertEqual(json.loads(cmd[cmd.index('--json-schema')+1]), schema)
                    if name == 'claude':
                        events = [dict(type='result', structured_output={'x': 1}, usage=u)]
                    else:
                        events = [dict(event='result', result=dict(status='SUCCESS', response='{"x":1}', usage=u))]
                out = list(map(json.dumps, events))
                for line in out:
                    kw['observe'](line)
                return subprocess.CompletedProcess(cmd, 0, '\n'.join(out), '')

            u, usage = dict(input_tokens=4, output_tokens=2), [0, 0]
            backend = dict(connect=name+'-cli', api_model='model', effort='low')
            with patch.object(cli_capabilities, 'probe', return_value=('1.2.3', caps)), \
                    patch.object(cli_agents.pinning, 'exe', return_value=name), patch.object(cli_agents, 'codex_check'), \
                    patch.object(cli_process, 'run', run), patch.dict(harness.BACKENDS, agent=backend), \
                    patch.object(model_calls, 'log_call') as log, patch.object(cli_agents.cli_limits, 'request', return_value=contextlib.nullcontext()):
                result = model_calls.ask('agent', [], usage, effort='max', schema=schema)
                self.assertEqual(json.loads(result), {'x': 1})
                self.assertEqual(usage, [4, 2])
                self.assertEqual(backend['effort'], 'low')
                self.assertTrue({'queue_secs', 'secs', 'first_output_secs', 'cli_version'} <= log.call_args.kwargs.keys())

    def test_acp(self):
        # Real subprocess verifies the order and fields on the wire, including a config refresh.
        script = Path(self.cwd, 'acp.py')
        script.write_text("""import json,sys
def send(**data):
    print(json.dumps(dict(jsonrpc='2.0', **data)),flush=True)
for method in ('initialize','session/new','session/set_config_option','session/set_config_option','session/prompt'):
    req=json.loads(input())
    assert req['method']==method
    p=req['params']
    result={}
    if method=='initialize': result=dict(protocolVersion=1)
    elif method=='session/new':
        assert p['mcpServers']==[]
        result=dict(sessionId='s',configOptions=[dict(id='model',options=[dict(value='m')])])
    elif method=='session/set_config_option':
        assert p['sessionId']=='s'
        if req['id']==3:
            assert p['value']=='m'
            result=dict(configOptions=[dict(id='effort',options=[dict(value='high')])])
        else: assert p['value']=='high'
    else:
        assert p['sessionId']=='s' and p['prompt'][0]['text']=='ask'
        for sid,chunk in [('other','discard'),('s','ok'),('s','!')]:
            send(method='session/update',params=dict(sessionId=sid,update=dict(sessionUpdate='agent_message_chunk',content=dict(type='text',text=chunk))))
        result=dict(stopReason='end_turn',usage=dict(inputTokens=5,outputTokens=3))
    send(id=req['id'],result=result)
""")
        channel = cli_process.channel

        def fake(cmd, cwd, env, options):
            self.assertIn('--sandbox', cmd)
            return channel([sys.executable, '-I', str(script)], cwd, env, options)

        with patch.object(cli_process, 'channel', fake), tempfile.TemporaryDirectory() as work:
            usage = [0, 0]
            opts = dict(api_model='m', effort='high', timeout=5, metrics={})
            reply = agy_acp.run('agy', work, cli_agents.agy_env(self.cwd), cli_agents.AGY_SETTINGS,
                                'ask', opts, usage, lambda: None, cli_agents.cli_failure)
            self.assertEqual((reply, usage), ('ok!', [5, 3]))

    def test_agy_model_effort_selection(self):
        with patch.object(cli_agents.pinning, 'exe', return_value='agy'):
            cases = (
                ('gemini-4-neon-high', 'medium', 'gemini-4-neon', 'medium'),
                ('gemini-4-neon-high', 'high', 'gemini-4-neon', 'high'),
                ('gemini-4-neon-high', 'max', 'gemini-4-neon', 'xhigh'),
                ('gemini-4-neon-high', '', 'gemini-4-neon-high', ''),
                ('claude-opus-5-5-medium', 'low', 'claude-opus-5-5', 'low'),
                ('gemini-x', 'medium', 'gemini-x', 'medium'),
            )
            for model, effort, want_model, want_effort in cases:
                argv = cli_agents.cli_cmd(dict(connect='agy-cli', api_model=model, effort=effort), 'W', 'H')[0]
                self.assertIn('--model=' + want_model, argv, model)
                if want_effort:
                    self.assertEqual(argv[argv.index('--effort') + 1], want_effort, (model, effort))
                else:
                    self.assertNotIn('--effort', argv)

        class Session:
            def __init__(self, current='gemini-4-carbon', thought='high'):
                self.sent = []
                self.options = [
                    dict(id='model', category='model', currentValue=current, options=[
                        dict(value=v) for v in ('gemini-4-neon', 'gemini-4-carbon', 'claude-opus-5-5')]),
                    dict(id='thought_level', category='thought_level', currentValue=thought, options=[
                        dict(value=v) for v in ('low', 'medium', 'high', 'xhigh')]),
                ]

            def __call__(self, method, **params):
                self.sent.append((method, params.get('configId'), params.get('value')))
                for option in self.options:
                    if option['id'] == params.get('configId'):
                        option['currentValue'] = params['value']
                return dict(configOptions=self.options)

        for model, effort, want in (
                ('gemini-4-neon-high', 'medium', ['model=gemini-4-neon', 'thought_level=medium']),
                ('claude-opus-5-5-medium', '', ['model=claude-opus-5-5', 'thought_level=medium']),
                ('gemini-4-neon-high', 'max', ['model=gemini-4-neon', 'thought_level=xhigh'])):
            session = Session()
            agy_acp.configure(session, dict(configOptions=session.options), model, effort)
            self.assertEqual(['%s=%s' % (cfg, value) for _, cfg, value in session.sent], want, (model, effort))

    def test_acp_rejects_actions_and_auth(self):
        class Fake:
            def __init__(self, event):
                self.sent = []
                self.event = event

            def send(self, message, **kw):
                self.sent.append(message['method'])

            def output(self):
                yield json.dumps(dict(id=1, result=dict(protocolVersion=1)))
                if 'error' not in self.event:
                    yield json.dumps(dict(id=2, result=dict(sessionId='s')))
                yield json.dumps(self.event)

        for event in [dict(id=2, error=dict(code=-32000, message='Authentication required')),
                      dict(method='session/request_permission', id=7),
                      dict(method='fs/read_text_file', id=8),
                      dict(method='session/update', params=dict(sessionId='s', update=dict(sessionUpdate='tool_call')))]:
            fake = Fake(event)
            auth = 'error' in event
            with patch.object(cli_process, 'channel', return_value=contextlib.nullcontext(fake)), \
                    self.assertRaises(agy_acp.Unavailable if auth else RuntimeError):
                agy_acp.run('agy', self.cwd, cli_agents.agy_env(self.cwd), cli_agents.AGY_SETTINGS, 'ask',
                            dict(api_model=''), [0, 0], lambda: None, cli_agents.cli_failure)
            self.assertEqual(fake.sent, ['initialize', 'session/new'] + ([] if auth else ['session/prompt', 'session/cancel']))

    def test_only_the_native_session_is_shared(self):
        self.session.write_text('fake')
        Path(self.cwd, 'settings.json').touch()
        with self.assertRaisesRegex(RuntimeError, 'interrupted'):
            with cli_agents.cli_home('agy-cli') as home:
                profile = Path(cli_agents.agy_env(home)['HOME'], '.gemini')
                self.assertEqual(list(profile.iterdir()), [profile / self.session.name])
                self.assertTrue((profile / self.session.name).samefile(self.session))
                raise RuntimeError('interrupted')
        self.assertFalse(profile.exists())
        self.assertEqual(self.session.stat().st_nlink, 1)
        self.assertEqual(self.session.read_text(), 'fake')
        with cli_agents.cli_home('claude-cli') as other:
            self.assertFalse(Path(other, 'profile', '.gemini', self.session.name).exists())

    def test_session_for_quota_and_routed_fallback(self):
        self.session.touch()
        profiles = []

        def check(env):
            self.assertEqual(env['AGY_CLI_DISABLE_AUTO_UPDATE'], 'true')
            profile = Path(env['HOME'], '.gemini')
            self.assertTrue((profile / self.session.name).samefile(self.session))
            profiles.append(profile)

        def usage(cmd, **kw):
            check(kw['env'])
            return subprocess.CompletedProcess(cmd, 0, 'fake', '')

        def unavailable(exe, work, env, *args):
            check(env)
            raise agy_acp.Unavailable('unsupported model')

        def headless(b, cmd, prompt, work, env, *args):
            check(env)
            return 'ok'

        b = dict(connect='agy-cli', api_model='m')
        with patch.object(cli_agents.pinning, 'exe', return_value='agy'), \
                patch.object(cli_capabilities, 'probe', return_value=('1', {'acp'})), \
                patch.object(agy_acp, 'run', unavailable), patch.object(cli_agents, 'headless', headless), \
                patch.object(subprocess, 'run', usage), patch.object(cli_agents, 'agy_quota', return_value={}):
            cli_agents.read_quota(b)
            self.assertEqual(cli_agents.ask_cli(b, [], [0, 0]), 'ok')
        self.assertEqual(len(set(profiles)), 3)
        self.assertFalse(any(p.exists() for p in profiles))
        self.assertEqual(self.session.stat().st_nlink, 1)

    def test_no_replay(self):
        b = dict(connect='agy-cli', api_model='m')
        with patch.object(cli_agents.pinning, 'exe', return_value='agy'), \
                patch.object(cli_capabilities, 'probe', return_value=('1', {'acp'})), \
                patch.object(agy_acp, 'run') as acp, patch.object(cli_agents, 'headless', return_value='ok') as plain:
            acp.side_effect = agy_acp.Unavailable('no session')
            self.assertEqual(cli_agents.ask_cli(b, [], [0, 0]), 'ok')
            with patch.dict(os.environ, LSC4_AGY_TRANSPORT='acp'), self.assertRaises(agy_acp.Unavailable):
                cli_agents.ask_cli(b, [], [0, 0])
            acp.side_effect = RuntimeError('tool attempt')
            with self.assertRaisesRegex(RuntimeError, 'tool'):
                cli_agents.ask_cli(b, [], [0, 0])
            self.assertEqual(plain.call_count, 1)


if __name__ == '__main__':
    unittest.main()
