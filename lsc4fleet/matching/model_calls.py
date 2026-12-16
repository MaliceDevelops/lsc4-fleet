"""Calling a model over HTTP (ask): its token cap, a rest for the whole worker after a 429, and the two logs
the portal reads live: events.jsonl (one line per step of a row) and calls.jsonl (one per model call)."""
import contextlib, json, random, re, threading, time, urllib.error, urllib.request
from lsc4fleet.core import config
from lsc4fleet.matching import cli_agents, cli_limits, cli_process, compile_compare, harness, litellm_proxies, provider


MAX_TOKENS = 24000  # --max-tokens; a reply that spends it all on reasoning comes back empty


REST = {}   # worker -> when its calls may go on after a 429: one wait for all its rows, not a retry storm
RATE, LOG_LOCK = {}, threading.Lock()  # latest x-ratelimit-* response headers per worker; one writer at a time


def log_event(args, what, addr, n='', rnd=0, out='', best=(-1.0,), usage=(0, 0), flags='', **metrics):
    """Append one line to state/<worker>/harness/events.jsonl; the portal (server.py) reads it live.
    what: start (row begins), compile, empty / format / banned (a reply with nothing compiled), done (row ends),
    error (row abandoned: the model call failed for good)."""
    eq, tot, exact = compile_compare.score(out) if out else (0, 0, False)
    line = json.dumps(dict(t=round(time.time(), 1), worker=args.worker, issue=args.issue, n=n, addr=addr, what=what,
                           round=rnd, eq=eq, tot=tot, best=round(best[0], 4), exact=exact, flags=flags,
                           tok=list(usage), rl=RATE.get(args.worker), **metrics))
    with LOG_LOCK, open('%s/%s/harness/events.jsonl' % (harness.STATE_DIR, args.worker), 'a', encoding='utf-8') as f:
        f.write(line + '\n')


CALLER = threading.local()   # .addr: the row this thread works on, for log_call


def log_call(worker, what, **more):
    """One line in state/<worker>/harness/calls.jsonl for the Agents page's live view (/api/workers). what: ask (a model call goes out),
    reply, failed (it is tried again, or the row is given up), hold (waiting for the spending limit), line (waiting for a
    call of the same key to end, provider.Pace)."""
    if getattr(CALLER, 'addr', None):
        if 'why' in more:   # an error can quote the key it was sent
            more['why'] = config.scrub(more['why'])[:200]
        line = json.dumps(dict(t=round(time.time(), 1), addr=CALLER.addr, what=what, **more))
        with LOG_LOCK, open('%s/%s/harness/calls.jsonl' % (harness.STATE_DIR, worker), 'a', encoding='utf-8') as f:
            f.write(line + '\n')


def http_error(code, body):
    """A failed call's error: the body's start, plus `[reset <ms>]` when the body says when a rate limit resets
    (OpenRouter's daily free allowance), so the fleet can rest the worker until then."""
    m = re.search(r'"X-RateLimit-Reset"\s*:\s*"?(\d{10,13})', body)
    return '%s %s%s' % (code, body[:300], ' [reset %s]' % m.group(1) if m else '')


def ask(worker, messages, usage, effort=None, deadline=None, test_cli=False, *, schema=None, cancel=None):
    """The worker's reply, its tokens added to usage. effort: this call's reasoning effort, when the agent sets one."""
    b = harness.BACKENDS[worker]
    if b['connect'].endswith('-cli'):
        metrics, before = {}, list(usage)
        b = dict(b, metrics=metrics, deadline=deadline, cancel=cancel, schema=schema,
                 effort=effort or b.get('effort', ''))
        t0 = time.monotonic()
        log_call(worker, 'line')
        try:
            with cli_limits.request(b, test_cli, gate=True):
                cli_process.check(b)
                now = time.monotonic()
                metrics['queue_secs'] = round(now - t0, 3)
                t0 = now
                log_call(worker, 'ask')
                reply = cli_agents.ask_cli(b, messages, usage)
        except cli_limits.Paused as e:
            # Paused before or during the call: a usage hold, never counted as a failed model call.
            log_call(worker, 'hold', why=str(e), secs=round(time.monotonic() - t0, 3))
            raise
        except Exception as e:
            log_call(worker, 'failed', why=str(e), secs=round(time.monotonic() - t0, 3),
                     tok=[usage[0] - before[0], usage[1] - before[1]], **metrics)
            raise
        log_call(worker, 'reply', secs=round(time.monotonic() - t0, 3),
                 tok=[usage[0] - before[0], usage[1] - before[1]], **metrics)
        return reply
    if schema is not None or cancel is not None:
        raise ValueError('schema and cancel are supported for CLI requests only')

    def say(*a, **k):   # wait_for_budget's one line when it holds a call
        log_call(worker, 'hold')
        print(*a, **k)
    body = {'model': b['api_model'], 'messages': messages}
    if b.get('max_tokens', MAX_TOKENS):   # some providers cap it lower (settings: max_tokens, 0 = don't send)
        body['max_tokens'] = b.get('max_tokens', MAX_TOKENS)
    if b.get('effort'):
        body['reasoning_effort'] = effort or b['effort']
    if b.get('stream'):
        body.update(stream=True, stream_options={'include_usage': True})
    key = b['key'] if b['connect'] == 'direct' else litellm_proxies.proxy_key(worker)   # a LiteLLM proxy holds the real key itself
    pace = provider.pace(b)   # None: the agent has a fixed number of rows
    for attempt in range(4):
        if deadline and time.time() >= deadline:
            raise TimeoutError("the row's time is up")
        while (wait := REST.get(worker, 0) - time.time()) > 0:
            time.sleep(min(wait, 5) + random.random())   # not all at once when it ends
        provider.wait_for_budget(b, say)
        try:
            with pace.call(lambda: log_call(worker, 'line')) if pace else contextlib.nullcontext({}) as out:
                t0 = time.time()
                log_call(worker, 'ask', **({'effort': body['reasoning_effort']} if body.get('reasoning_effort') else {}))
                try:
                    req = urllib.request.Request(b['url'], json.dumps(body).encode(), {'Content-Type': 'application/json',
                                                                                       'Authorization': 'Bearer ' + key})
                    # shortcut: a reply that keeps trickling can still run past the deadline; one sent nothing for 15 min
                    resp = urllib.request.urlopen(req, timeout=max(5, min(900, deadline - time.time())) if deadline else 900)
                    RATE[worker] = {k.lower(): v for k, v in resp.headers.items() if 'ratelimit' in k.lower()} or None
                    r = provider.read_stream(resp) if b.get('stream') else json.load(resp)
                    u = r.get('usage') or {}
                    out.update(ok=True, tokens=u.get('completion_tokens') or 0)
                except urllib.error.HTTPError as e:
                    if e.code in (408, 429) or e.code >= 500:   # (a bad request or key says nothing about how many calls it takes)
                        after = (e.headers or {}).get('Retry-After') or ''
                        out.update(status=e.code, retry_after=min(int(after), 900) if after.isdigit() else 0)
                    raise
                except Exception:
                    out.update(status=0)
                    raise
            usage[0] += u.get('prompt_tokens', 0); usage[1] += u.get('completion_tokens', 0)
            text = r['choices'][0]['message'].get('content') or ''
            log_call(worker, 'reply', secs=round(time.time() - t0, 1), tok=[u.get('prompt_tokens', 0), u.get('completion_tokens', 0)])
            return text
        except urllib.error.HTTPError as e:
            err = http_error(e.code, e.read().decode('utf-8', 'replace'))
            log_call(worker, 'failed', code=e.code, why=' '.join(re.sub(r'<[^>]*>', ' ', err).split()))
            if e.code in (400, 422) and body.get('reasoning_effort') not in (None, b['effort']):
                body['reasoning_effort'] = b['effort']   # it doesn't know this call's effort: the agent's own
                continue
            if 400 <= e.code < 500 and e.code not in (408, 429):   # a bad request or key: retrying won't help
                break
            if e.code == 429 and pace:   # its line rests for everyone already
                continue
            if e.code == 429:
                after = (e.headers or {}).get('Retry-After') or ''
                REST[worker] = max(REST.get(worker, 0), time.time() + (min(int(after), 900) if after.isdigit() else 20 * (attempt + 1)))
                continue
        except Exception as e:  # rate limits and network hiccups: back off and retry
            err = e
            log_call(worker, 'failed', why='%s: %s' % (type(e).__name__, e))
        time.sleep(20 * (attempt + 1))
    raise RuntimeError('model call failed: %s' % err)
