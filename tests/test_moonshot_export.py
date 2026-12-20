"""Offline checks for model-call termination telemetry and the sanitized exporter.
Run: python -I tests/test_moonshot_export.py. No provider, network, compiler or live state required."""
import contextlib, io, json, re, sys, tempfile, time, types, unittest, zipfile
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))   # the repo root
from lsc4fleet.core import config
STUBS = dict(workers=lambda s=None: {}, keys=lambda: {'example_1': 'a-saved-key'})
with patch.multiple(config, **STUBS):
    from lsc4fleet.matching import harness, model_calls, provider
import moonshot_export


def setUpModule():
    p = patch.multiple(config, **STUBS)
    p.start()
    unittest.addModuleCleanup(p.stop)


class Response:
    def __init__(self, body=None, lines=None, headers=None):
        self.body, self.lines, self.headers = body, lines, headers or {}

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def read(self):
        if isinstance(self.body, bytes):
            return self.body
        if isinstance(self.body, str):
            return self.body.encode()
        return json.dumps(self.body).encode()

    def __iter__(self):
        return iter(self.lines)


def sse(*events):
    out = []
    for event in events:
        data = event if isinstance(event, bytes) else json.dumps(event).encode()
        out.append(b'data: ' + data + b'\n')
    return out


def backend(**kw):
    d = dict(agent='example', connect='direct', api_model='m', key='invite', url='http://127.0.0.1/x',
             max_tokens=24000, effort='high')
    d.update(kw)
    return d


class TelemetryTests(unittest.TestCase):
    def run_ask(self, answers, backend_info=None, addr='82000000', size=156, variants=0):
        usage, requests = [0, 0], []
        b = backend_info or backend()

        def urlopen(req, timeout):
            requests.append(json.loads(req.data))
            item = answers.pop(0)
            if isinstance(item, BaseException):
                raise item
            return item

        fake = types.SimpleNamespace(time=time.time, sleep=lambda s: None, monotonic=time.monotonic,
                                     strftime=time.strftime)
        with tempfile.TemporaryDirectory() as d:
            Path(d, 'example/harness').mkdir(parents=True)
            with patch.dict(harness.BACKENDS, example=b), patch.object(harness, 'STATE_DIR', d), \
                    patch.object(model_calls, 'time', fake), patch.dict(model_calls.REST, clear=True), \
                    patch.object(model_calls.urllib.request, 'urlopen', urlopen), \
                    patch.object(model_calls.CALLER, 'addr', addr, create=True), \
                    patch.object(model_calls.CALLER, 'size', size, create=True), \
                    patch.object(model_calls.CALLER, 'variants', variants, create=True):
                error, result = None, None
                try:
                    result = model_calls.ask('example', [{'role': 'user', 'content': 'x'}], usage)
                except Exception as exc:
                    error = exc
                calls = [json.loads(line) for line in Path(d, 'example/harness/calls.jsonl').read_text().splitlines()]
        return result, error, usage, requests, calls

    def test_stream_nonstream_outcomes_and_variants(self):
        model = 'gpt-5.2-2026-12'
        plain = Response({'model': model, 'choices': [{'message': {'content': 'ok'}, 'finish_reason': 'stop'}],
                          'usage': {'prompt_tokens': 7, 'completion_tokens': 2,
                                    'completion_tokens_details': {'reasoning_tokens': 11}}})
        streamed = Response(lines=sse(
            {'model': model, 'choices': [{'index': 0, 'delta': {'content': 'ok'}, 'finish_reason': None}]},
            {'model': model, 'choices': [{'index': 0, 'delta': {}, 'finish_reason': 'length'}]},
            {'model': model, 'choices': [], 'usage': {'prompt_tokens': 7, 'completion_tokens': 2,
                                                      'completion_tokens_details': {'reasoning_tokens': 5}}},
            b'[DONE]'))
        for name, is_stream, variants, outcome, reasoning in (
                ('nonstream-single', False, 0, 'stop', 11),
                ('stream-variants', True, 3, 'length', 5)):
            with self.subTest(name):
                answer = streamed if is_stream else plain
                b = backend(stream=is_stream)
                result, error, usage, requests, calls = self.run_ask([answer], b, variants=variants)
                self.assertIsNone(error)
                self.assertEqual((result, usage), ('ok', [7, 2]))
                self.assertEqual(requests[0]['max_tokens'], 24000)
                self.assertEqual(requests[0]['reasoning_effort'], 'high')   # effort fixed
                self.assertEqual(bool(requests[0].get('stream')), is_stream)
                self.assertEqual([c['what'] for c in calls], ['ask', 'reply'])
                ask, reply = calls
                self.assertRegex(ask['attempt'], r'^[0-9a-f]{16}$')
                self.assertEqual(ask['attempt'], reply['attempt'])
                self.assertEqual((ask['limit'], ask['size'], ask['variants']), (24000, 156, variants))
                self.assertEqual((reply['limit'], reply['size'], reply['variants']), (24000, 156, variants))
                self.assertEqual(reply['outcome'], outcome)
                self.assertEqual(reply['reasoning'], reasoning)
                self.assertEqual(reply['revision'], model)
                self.assertEqual(reply['tok'], [7, 2])

    def test_missing_usage_and_unknown_outcome(self):
        cases = [
            ('missing-finish', {'choices': [{'message': {'content': 'ok'}}]}, 'unknown', [0, 0]),
            ('weird-finish', {'choices': [{'message': {'content': 'ok'}, 'finish_reason': 'provider_specific'}],
                              'usage': {'prompt_tokens': 3, 'completion_tokens': 4}}, 'unknown', [3, 4]),
            ('missing-usage', {'choices': [{'message': {'content': 'ok'}, 'finish_reason': 'stop'}]}, 'stop', [0, 0]),
            ('invalid-details', {'model': 'bad model sk-secret',
                                 'choices': [{'message': {'content': 'ok'}, 'finish_reason': 'stop'}],
                                 'usage': {'completion_tokens_details': {'reasoning_tokens': '5'}}}, 'stop', [0, 0]),
        ]
        for name, body, outcome, tok in cases:
            with self.subTest(name):
                result, error, usage, _, calls = self.run_ask([Response(body)])
                self.assertIsNone(error)
                self.assertEqual((result, usage), ('ok', tok))
                reply = calls[-1]
                self.assertEqual(reply['outcome'], outcome)
                self.assertEqual(reply['tok'], tok)
                self.assertNotIn('reasoning', reply)
                self.assertNotIn('revision', reply)
                self.assertNotIn('sk-secret', json.dumps(calls))

    def test_provider_errors_and_one_outcome_per_attempt(self):
        fail = model_calls.urllib.error.HTTPError(
            'u', 401, 'no', {}, io.BytesIO(b'bad key sk-proj-abcdefghijklmnop1234'))
        result, error, _, requests, calls = self.run_ask([fail])
        self.assertIsNone(result)
        self.assertIn('401', str(error))
        self.assertEqual([c['what'] for c in calls], ['ask', 'failed'])
        self.assertEqual(calls[1]['outcome'], 'error')
        self.assertEqual(calls[1]['code'], 401)
        self.assertEqual(calls[0]['attempt'], calls[1]['attempt'])
        self.assertRegex(calls[0]['attempt'], r'^[0-9a-f]{16}$')
        self.assertNotIn('abcdefghijklmnop', json.dumps(calls))
        self.assertNotIn('a-saved-key', json.dumps(calls))

        retry = model_calls.urllib.error.HTTPError('u', 502, 'bad gateway', {}, io.BytesIO(b'upstream'))
        ok = Response({'choices': [{'message': {'content': 'ok'}, 'finish_reason': 'stop'}],
                       'usage': {'prompt_tokens': 1, 'completion_tokens': 2}})
        result, error, usage, requests, calls = self.run_ask([retry, ok])
        self.assertIsNone(error)
        self.assertEqual((result, usage), ('ok', [1, 2]))
        self.assertEqual([c['what'] for c in calls], ['ask', 'failed', 'ask', 'reply'])
        attempts = [c['attempt'] for c in calls]
        self.assertNotEqual(attempts[0], attempts[2])
        self.assertEqual([attempts[0], attempts[2]], [attempts[1], attempts[3]])
        self.assertEqual([c.get('outcome') for c in calls], [None, 'error', None, 'stop'])
        self.assertEqual([(r['max_tokens'], r['reasoning_effort']) for r in requests],
                         [(24000, 'high'), (24000, 'high')])

        broken = Response(lines=sse({'error': 'provider stream failed'}))
        streamed = Response(lines=sse(
            {'model': 'm', 'choices': [{'index': 0, 'delta': {'content': 'ok'}, 'finish_reason': 'stop'}]},
            {'choices': [], 'usage': {'prompt_tokens': 1, 'completion_tokens': 2}}, b'[DONE]'))
        result, error, usage, _, calls = self.run_ask([broken, streamed], backend(stream=True))
        self.assertIsNone(error)
        self.assertEqual((result, calls[-1]['outcome']), ('ok', 'stop'))
        self.assertEqual([c.get('outcome') for c in calls], [None, 'error', None, 'stop'])

    def test_default_limit_is_unchanged(self):
        self.assertEqual(model_calls.MAX_TOKENS, 24000)

    def test_stream_preserves_model_revision(self):
        lines = sse({'model': 'rev-2', 'choices': [{'index': 0, 'delta': {'content': 'a'}, 'finish_reason': 'stop'}]},
                    {'choices': [], 'usage': {'completion_tokens': 1}}, b'[DONE]')
        reply = provider.read_stream(lines)
        self.assertEqual((reply['model'], reply['choices'][0]['message']['content']), ('rev-2', 'a'))


class ExporterTests(unittest.TestCase):
    def test_strict_validation_and_sanitized_archive(self):
        with tempfile.TemporaryDirectory() as d:
            root, state = Path(d), Path(d, 'state')
            worker = state / 'secret-worker-name' / 'harness'
            worker.mkdir(parents=True)
            (state / 'cpp').mkdir()
            (state / 'cpp' / 'targets.csv').write_text('address,size\n82100000,156\n', encoding='utf-8')
            events = [
                {'t': 100.04, 'worker': 'secret-worker-name', 'addr': '82100000', 'what': 'compile',
                 'eq': 3, 'tot': 9, 'best': 0.3, 'exact': False, 'tok': [10, 5], 'flags': '/O2'},
                {'t': 101.0, 'worker': 'secret-worker-name', 'addr': 'bad', 'what': 'compile'},
            ]
            a0, a1, a2, a4, a5 = '0' * 16, '1' * 16, '2' * 16, '4' * 16, '5' * 16
            calls = [
                {'t': 100.1, 'addr': '82100000', 'what': 'ask', 'attempt': a0, 'limit': 24000, 'size': 100,
                 'variants': 0},
                {'t': 100.2, 'addr': '82100000', 'what': 'reply', 'attempt': a0, 'outcome': 'length', 'limit': 24000,
                 'reasoning': 12, 'revision': 'bad revision sk-secret', 'size': 100, 'variants': 0, 'tok': [10, 5],
                 'secret': 'never-exported'},
                {'t': 101.1, 'addr': '82100000', 'what': 'ask', 'attempt': a1, 'limit': 24000, 'size': 100,
                 'variants': 3},
                {'t': 101.2, 'addr': '82100000', 'what': 'reply', 'attempt': a1, 'outcome': 'unknown', 'limit': 24000,
                 'size': 100, 'variants': 3, 'tok': [0, 0], 'revision': 'model-v1'},
                {'t': 102.0, 'addr': '82100000', 'what': 'ask', 'attempt': 'not-an-attempt', 'limit': 24000},
                {'t': 102.1, 'addr': '82100000', 'what': 'ask', 'attempt': a2, 'limit': 24000},
                {'t': 102.2, 'addr': '82100000', 'what': 'reply', 'attempt': a2, 'outcome': 'stop', 'limit': 24000},
                {'t': 102.3, 'addr': '82100000', 'what': 'reply', 'attempt': a2, 'outcome': 'stop', 'limit': 24000},
                {'t': 103.0, 'addr': '82100000', 'what': 'reply', 'attempt': '3' * 16, 'outcome': 'stop',
                 'limit': 24000},
                {'t': 104.0, 'addr': '82100000', 'what': 'ask', 'attempt': a4, 'limit': 24000},
                {'t': 105.0, 'addr': '82100000', 'what': 'ask', 'attempt': a5, 'limit': 24000},
                {'t': 105.1, 'addr': '82100000', 'what': 'reply', 'attempt': a5, 'outcome': 'weird',
                 'limit': 24000},
            ]
            calls.extend([{'t': 106, 'addr': '82100000', 'what': 'ask'},
                          {'t': 107, 'addr': '82100000', 'what': 'reply', 'tok': [50, 3], 'why': 'never-exported'}])
            (worker / 'events.jsonl').write_text(''.join(json.dumps(x) + '\n' for x in events), encoding='utf-8')
            (worker / 'calls.jsonl').write_text(''.join(json.dumps(x) + '\n' for x in calls) + '{"t":', encoding='utf-8')
            with patch.object(moonshot_export, 'root', root), patch.object(moonshot_export, 'state', state), \
                    contextlib.redirect_stdout(io.StringIO()):
                moonshot_export.main()
            zips = list(root.glob('moonshot-*.zip'))
            self.assertEqual(len(zips), 1)
            with zipfile.ZipFile(zips[0]) as archive:
                self.assertIsNone(archive.testzip())
                names = set(archive.namelist())
                self.assertEqual(names, {'manifest.json', 'w01/events.jsonl', 'w01/calls.jsonl'})
                manifest = json.loads(archive.read('manifest.json'))
                self.assertNotIn('secret-worker-name', archive.read('manifest.json').decode())
                self.assertEqual(manifest['w01/events.jsonl'], {'rows': 1, 'sized': 1, 'skipped': 1})
                call_counts = manifest['w01/calls.jsonl']
                self.assertEqual(call_counts['rows'], 10)
                self.assertEqual(call_counts['skipped'], 5)   # two malformed + three lifecycle/outcome rejections
                self.assertEqual(call_counts['rejected'], 2)
                self.assertEqual(call_counts['outcomes'], {'length': 1, 'stop': 1, 'unknown': 1})
                self.assertEqual(call_counts['unresolved'], 2)
                exported = [json.loads(line) for line in archive.read('w01/calls.jsonl').decode().splitlines()]
                self.assertEqual(len(exported), 10)
                self.assertEqual(call_counts['legacy_unpaired'], 2)
                self.assertTrue(exported[-1]['legacy_unpaired'])
                self.assertEqual(exported[-1]['outcome'], 'unknown')
                self.assertEqual(exported[-1]['tok'], [50, 3])
                first_ask, first_reply = exported[0], exported[1]
                self.assertEqual(first_ask['size'], 156)   # targets.csv is authoritative over the log
                self.assertEqual(first_reply['outcome'], 'length')
                self.assertEqual(first_reply['reasoning'], 12)
                self.assertNotIn('revision', first_reply)   # unsafe provider text is dropped
                self.assertEqual((first_reply['attempt'], first_reply['limit'], first_reply['variants']),
                                 (a0, 24000, 0))
                self.assertEqual(exported[3]['outcome'], 'unknown')
                self.assertEqual(exported[3]['revision'], 'model-v1')
                text = archive.read('w01/calls.jsonl').decode()
                self.assertNotIn('sk-secret', text)
                self.assertNotIn('never-exported', text)
                self.assertNotIn('secret-worker-name', text)
                event = json.loads(archive.read('w01/events.jsonl').decode())
                self.assertEqual((event['addr'], event['size'], event['tok']), ('82100000', 156, [10, 5]))


if __name__ == '__main__':
    unittest.main()
