"""Calling a model over HTTP (ask): its token cap, a rest for the whole worker after a 429, and the two logs
the portal reads live: events.jsonl (one line per step of a row) and calls.jsonl (one per model call)."""
import contextlib, json, math, random, re, secrets, threading, time, urllib.error, urllib.request
from lsc4fleet.core import config
from lsc4fleet.matching import cli_agents, cli_limits, cli_process, compile_compare, harness, litellm_proxies, provider


MAX_TOKENS = 24000  # --max-tokens; a reply that spends it all on reasoning comes back empty
FINISH_OUTCOMES = frozenset(('stop', 'length', 'content_filter', 'tool_calls', 'function_call'))
OUTCOMES = FINISH_OUTCOMES | {'error', 'unknown'}
REVISION = re.compile(r'[A-Za-z0-9][A-Za-z0-9._:@/+-]{0,63}\Z')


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


CALLER = threading.local()   # .addr, .size, .variants: the row and request shape this thread works on


def new_attempt():
    """An opaque id joining one request's ask line to its single terminal outcome."""
    return secrets.token_hex(8)


def outcome_of(response):
    """Allowlisted finish_reason, or the explicit unknown bucket for a missing or unrecognized one."""
    choices = response.get('choices') if isinstance(response, dict) else None
    first = choices[0] if isinstance(choices, list) and choices and isinstance(choices[0], dict) else {}
    finish = first.get('finish_reason')
    return finish if isinstance(finish, str) and finish in FINISH_OUTCOMES else 'unknown'


def reported_reasoning(usage):
    """Reasoning tokens the provider reported, when any; absence stays absence, never zero."""
    if not isinstance(usage, dict):
        return None
    details = usage.get('completion_tokens_details')
    candidates = (details.get('reasoning_tokens') if isinstance(details, dict) else None,
                  usage.get('reasoning_tokens'))
    for value in candidates:
        if type(value) in (int, float) and 0 <= value < 10**12 and math.isfinite(value):
            return value
    return None


def model_revision(response):
    """The response's model revision when it is a short safe identifier, never arbitrary provider text."""
    value = response.get('model') if isinstance(response, dict) else None
    return value if isinstance(value, str) and REVISION.fullmatch(value) else None


def token_count(usage, key):
    value = usage.get(key) if isinstance(usage, dict) else None
    if type(value) in (int, float) and 0 <= value < 10**15 and math.isfinite(value):
        return value
    return 0


def caller_meta():
    """Validated row/request metadata shared by every calls.jsonl line on this thread."""
    out = {}
    size = getattr(CALLER, 'size', None)
    if type(size) is int and 0 < size < 10**8:
        out['size'] = size
    variants = getattr(CALLER, 'variants', None)
    if type(variants) is int and 0 <= variants <= 64:
        out['variants'] = variants
    return out


def log_call(worker, what, **more):
    """One line in state/<worker>/harness/calls.jsonl for the Agents page's live view (/api/workers). what: ask (a model call goes out),
    reply, failed (it is tried again, or the row is given up), hold (waiting for the spending limit), line (waiting for a
    call of the same key to end, provider.Pace)."""
    if getattr(CALLER, 'addr', None):
        if 'why' in more:   # an error can quote the key it was sent
            more['why'] = config.scrub(more['why'])[:200]
        for key, value in caller_meta().items():
            more.setdefault(key, value)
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
        metrics, before, aid = {}, list(usage), new_attempt()
        b = dict(b, metrics=metrics, deadline=deadline, cancel=cancel, schema=schema,
                 effort=effort or b.get('effort', ''))
        t0 = time.monotonic()
        log_call(worker, 'line', attempt=aid)
        try:
            with cli_limits.request(b, test_cli, gate=True):
                cli_process.check(b)
                now = time.monotonic()
                metrics['queue_secs'] = round(now - t0, 3)
                t0 = now
                log_call(worker, 'ask', attempt=aid)
                reply = cli_agents.ask_cli(b, messages, usage)
        except cli_limits.Paused as e:
            # Paused before or during the call: a usage hold, never counted as a failed model call.
            log_call(worker, 'hold', attempt=aid, why=str(e), secs=round(time.monotonic() - t0, 3))
            raise
        except Exception as e:
            log_call(worker, 'failed', attempt=aid, outcome='error', why=str(e),
                     secs=round(time.monotonic() - t0, 3),
                     tok=[usage[0] - before[0], usage[1] - before[1]], **metrics)
            raise
        log_call(worker, 'reply', attempt=aid, outcome='unknown', secs=round(time.monotonic() - t0, 3),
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
    limit = body.get('max_tokens')
    limit_meta = {'limit': limit} if type(limit) is int and 0 < limit < 10**7 else {}
    key = b['key'] if b['connect'] == 'direct' else litellm_proxies.proxy_key(worker)   # a LiteLLM proxy holds the real key itself
    pace = provider.pace(b)   # None: the agent has a fixed number of rows
    for attempt in range(4):
        if deadline and time.time() >= deadline:
            raise TimeoutError("the row's time is up")
        while (wait := REST.get(worker, 0) - time.time()) > 0:
            time.sleep(min(wait, 5) + random.random())   # not all at once when it ends
        provider.wait_for_budget(b, say)
        aid = new_attempt()
        meta = dict(limit_meta, attempt=aid)
        try:
            line_call = (lambda: log_call(worker, 'line', attempt=aid)) if pace else None
            with pace.call(line_call) if pace else contextlib.nullcontext({}) as out:
                t0 = time.time()
                log_call(worker, 'ask', **meta,
                         **({'effort': body['reasoning_effort']} if body.get('reasoning_effort') else {}))
                try:
                    req = urllib.request.Request(b['url'], json.dumps(body).encode(), {'Content-Type': 'application/json',
                                                                                       'Authorization': 'Bearer ' + key})
                    # shortcut: a reply that keeps trickling can still run past the deadline; one sent nothing for 15 min
                    resp = urllib.request.urlopen(req, timeout=max(5, min(900, deadline - time.time())) if deadline else 900)
                    RATE[worker] = {k.lower(): v for k, v in resp.headers.items() if 'ratelimit' in k.lower()} or None
                    r = provider.read_stream(resp) if b.get('stream') else json.load(resp)
                    u = r.get('usage') if isinstance(r, dict) and isinstance(r.get('usage'), dict) else {}
                    out.update(ok=True, tokens=token_count(u, 'completion_tokens'))
                except urllib.error.HTTPError as e:
                    if e.code in (408, 429) or e.code >= 500:   # (a bad request or key says nothing about how many calls it takes)
                        after = (e.headers or {}).get('Retry-After') or ''
                        out.update(status=e.code, retry_after=min(int(after), 900) if after.isdigit() else 0)
                    raise
                except Exception:
                    out.update(status=0)
                    raise
            prompt_tokens, completion_tokens = token_count(u, 'prompt_tokens'), token_count(u, 'completion_tokens')
            usage[0] += prompt_tokens; usage[1] += completion_tokens
            text = r['choices'][0]['message'].get('content') or ''
            terminal = {'outcome': outcome_of(r)}
            reasoning = reported_reasoning(u)
            if reasoning is not None:
                terminal['reasoning'] = reasoning
            revision = model_revision(r)
            if revision is not None:
                terminal['revision'] = revision
            log_call(worker, 'reply', secs=round(time.time() - t0, 1), tok=[prompt_tokens, completion_tokens],
                     **meta, **terminal)
            return text
        except urllib.error.HTTPError as e:
            err = http_error(e.code, e.read().decode('utf-8', 'replace'))
            log_call(worker, 'failed', code=e.code, outcome='error', **meta,
                     why=' '.join(re.sub(r'<[^>]*>', ' ', err).split()))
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
            log_call(worker, 'failed', outcome='error', why='%s: %s' % (type(e).__name__, e), **meta)
        time.sleep(20 * (attempt + 1))
    raise RuntimeError('model call failed: %s' % err)
