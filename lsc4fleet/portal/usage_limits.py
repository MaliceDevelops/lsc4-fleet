"""Limits and spending, once a minute (the usage collector): Codex's and Claude's limits for each signed-in
account, the AWS plan, and Muse's tokens and what they cost after its free period."""
import json, os, subprocess, threading, time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from lsc4fleet.core import config, pinning
from lsc4fleet.portal import page_state, sessions
from lsc4fleet.matching import claude_accounts, claude_usage, cli_agents, cli_limits


MUSE_FREE_UNTIL = datetime(2026, 12, 16, 7, 59, tzinfo=timezone.utc).timestamp()  # muse-ember-1.1 free until 2026-12-15 23:59 PT
MUSE_PRICE = (0.07, 0.35)  # $ per 1M tokens in / out after that (dev.meta.ai pricing, muse-ember-1.1)


def codex_limits(home):
    """Live limits for the account signed in at home, from `codex app-server` (JSON-RPC account/rateLimits/read)."""
    p = subprocess.Popen([pinning.exe('codex'), 'app-server'], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                         text=True, encoding='utf-8', env=dict(os.environ, CODEX_HOME=home), creationflags=page_state.NOWIN)
    timer = threading.Timer(30, p.kill)
    timer.start()
    try:
        for o in ({'id': 1, 'method': 'initialize', 'params': {'clientInfo': {'name': 'lsc4-portal', 'version': '1'}}},
                  {'method': 'initialized'}, {'id': 2, 'method': 'account/rateLimits/read'}):
            p.stdin.write(json.dumps(dict(o, jsonrpc='2.0')) + '\n')
        p.stdin.flush()
        for line in p.stdout:
            o = json.loads(line)
            if o.get('id') == 2:
                if 'error' in o:
                    raise RuntimeError(o['error'].get('message'))
                rl = (o.get('result') or {}).get('rateLimits') or {}
                win = lambda w: w and {'pct': w.get('usedPercent'), 'resets': w.get('resetsAt'),
                                       'mins': w.get('windowDurationMins')}
                return {'plan': rl.get('planType'), 'windows': [win(rl.get('primary')), win(rl.get('secondary'))],
                        'credits': rl.get('credits'), 'reached': rl.get('rateLimitReachedType')}
        raise RuntimeError('codex app-server gave no answer')
    finally:
        timer.cancel()
        p.kill()


AWS = {'at': 0, 'v': None}


def aws_plan():
    if time.time() - AWS['at'] > 600:
        AWS['at'] = time.time()
        try:
            r = json.loads(page_state.run(['aws', 'freetier', 'get-account-plan-state', '--region', 'us-east-1', '--output', 'json'],
                               timeout=40))
            c = r.get('accountPlanRemainingCredits') or {}
            AWS['v'] = {'type': r.get('accountPlanType'), 'status': r.get('accountPlanStatus'),
                        'credits': c.get('amount'), 'unit': c.get('unit'), 'expires': r.get('accountPlanExpirationDate')}
        except Exception as e:
            AWS['v'] = {'err': str(e)}
        AWS['v']['read'] = AWS['at']
    return AWS['v']


def claude_limits(home, cfg):
    """One Claude account's 5 h / week use: its newer status line reading, else Claude Code's cached utilization."""
    a = cli_agents.claude_account(home, cfg)
    win = lambda w: w and {'pct': w['used'], 'resets': w['resets'] or None}
    out = {'plan': a['plan'], 'src': a['src'], 'read': a['read'],
           'windows': [win(a['windows']['five']), win(a['windows']['week'])]}
    if 'model' in a:
        out.update(model=a['model'], cost=a['cost'])
    return out


def _window(id_, label, left, resets, limited, cutoff, now):
    resets = (resets / 1000 if resets and resets > 1e12 else resets) or 0
    stale = bool(resets and resets <= now)
    return {'id': id_, 'label': label, 'left': None if left is None else max(0.0, min(100.0, float(left))),
            'resets': resets or 0, 'limited': bool(limited), 'cutoff': int(cutoff or 0), 'stale': stale}


def _from_codex(c, cut, now):
    """Classify Codex's primary/secondary readings into 5-hour and weekly; missing window stays absent."""
    found = {'five': [], 'week': []}
    for w in c.get('windows') or []:
        if not w:
            continue
        mins = w.get('mins')
        if mins is None or mins <= 1440:
            found['five'].append(w)
        if mins is None or mins > 1440:
            found['week'].append(w)
    out = []
    for key, label in (('five', '5-hour session'), ('week', 'Weekly')):
        if not found[key]:
            continue
        w = max(found[key], key=lambda x: x.get('pct') or 0)
        used = w.get('pct')
        left = None if used is None else max(0.0, min(100.0, 100.0 - float(used)))
        out.append(_window(key, label, left, w.get('resets'), False, cut.get(key), now))
    return out


def _from_claude(c, cut, now):
    out = []
    for key, label, w in (('five', '5-hour session', (c.get('windows') or [None, None])[0]),
                          ('week', 'Weekly', (c.get('windows') or [None, None])[1])):
        if not w:
            continue
        used = w.get('pct')
        left = None if used is None else max(0.0, min(100.0, 100.0 - float(used)))
        out.append(_window(key, label, left, w.get('resets'), False, cut.get(key), now))
    return out


def _entry(id_, name, plan, src, at, windows, cutoffs, paused='', error=''):
    return {'id': id_, 'name': name, 'plan': plan, 'src': src, 'at': at or time.time(),
            'windows': windows, 'cutoffs': cutoffs, 'paused': paused or '', 'error': error or ''}


def _quota_windows(q, cut, now, months=False):
    out, limited = [], q.get('limited') if isinstance(q.get('limited'), dict) else {}
    for key, label in (('five', '5-hour session'), ('week', 'Weekly'), ('month', 'Monthly')):
        if key == 'month' and not months:
            continue
        left = q.get(key)
        if left is None:
            continue
        reset = q.get('resets' if key == 'five' else key + '_resets') or 0
        out.append(_window(key, label, left, reset, limited.get(key), cut.get(key), now))
    return out


def _held(name, connect, plan, src, now, cut, hold):
    """(state entry, card) of a paused CLI: with its last reading when it is paused for its usage, else only why."""
    q = cli_agents.last_reading(connect) if cli_limits.usage_held({'connect': connect}) else None
    wins = _quota_windows(q or {}, cut, now, months=connect == 'opencode-cli')
    at = q['at'] if wins else now
    return {'err': hold}, _entry(connect, name, plan, src, at, wins, cut, hold, '' if wins else hold)


def _codex(name, home, cut, now):
    hold = cli_limits.recheck({'connect': 'codex-cli'})
    if hold and not cli_limits.usage_held({'connect': 'codex-cli'}):   # never ask after a refusal or a sign-in error
        return {'err': hold}, _entry('codex-cli', 'Codex', None, 'Codex CLI', now, [], cut, hold, hold)
    try:
        c = codex_limits(home)
    except Exception as e:
        why = hold or str(e)
        return {'err': why}, _entry('codex-cli', 'Codex', None, 'Codex CLI', now, [], cut, hold, why)
    return {'err': hold} if hold else c, _entry('codex-cli', 'Codex', c.get('plan'), 'Codex CLI', now,
                                                _from_codex(c, cut, now), cut, hold)


def _claude(name, home, cfg, info, live, cut, now):
    hold = cli_limits.recheck(info)
    if live and (not hold or cli_limits.usage_held(info)):
        claude_usage.refresh(info.get('claude_dir'))
    try:
        cl = claude_limits(home, cfg)
    except FileNotFoundError:
        return None   # not used on this PC
    except Exception as e:
        return {'err': str(e)}, _entry('claude-cli', name, None, 'Claude Code', now, [], cut, error=str(e))
    return cl, _entry('claude-cli', name, cl.get('plan'), cl.get('src') or 'Claude Code', cl.get('read') or now,
                      _from_claude(cl, cut, now), cut, hold)


def _agy(name, model, cut, now):
    if hold := cli_limits.recheck({'connect': 'agy-cli', 'api_model': model}):
        return _held(name, 'agy-cli', 'Google AI', 'agy usage', now, cut, hold)
    try:
        q = cli_agents.quota({'connect': 'agy-cli', 'api_model': model}, wait=False) or {}
    except Exception as e:
        return {'err': str(e)}, _entry('agy-cli', name, 'Google AI', 'agy usage', now, [], cut, error=str(e))
    wins, at = _quota_windows(q, cut, now), q.get('at') or now
    return ({'plan': 'Google AI', 'src': 'agy usage', 'windows': _used(wins), 'read': at},
            _entry('agy-cli', name, 'Google AI', 'agy usage', at, wins, cut))


def _opencode(name, cut, now):
    if hold := cli_limits.recheck({'connect': 'opencode-cli', 'api_model': ''}):
        return _held(name, 'opencode-cli', 'OpenCode', 'OpenCode CLI', now, cut, hold)
    try:
        q = cli_agents.quota({'connect': 'opencode-cli', 'api_model': ''}, wait=False)
        if q is None:
            raise RuntimeError("OpenCode isn't signed in")
    except Exception as e:
        return {'err': str(e)}, _entry('opencode-cli', name, 'OpenCode', 'OpenCode CLI', now, [], cut, error=str(e))
    wins, at = _quota_windows(q, cut, now, months=True), q.get('at') or now
    plan, src = q.get('plan') or 'OpenCode', q.get('src') or 'OpenCode CLI'
    return ({'plan': plan, 'src': src, 'windows': _used(wins), 'read': at},
            _entry('opencode-cli', name, plan, src, at, wins, cut))


def _used(wins):
    return [{'pct': 100 - w['left'] if w['left'] is not None else None, 'resets': w['resets']} for w in wins]


def usage():
    """Every signed-in account's limits. Each is read on its own thread, so a slow CLI doesn't hold up the others."""
    now, u, subs = time.time(), {}, []
    s = config.load()
    cuts = cli_limits.cutoffs(s)
    on = [a for a in s.get('agents', []) if a.get('enabled', True)]
    conns = {a.get('connect', '') for a in s.get('agents', []) if a.get('connect', '').endswith('-cli')}
    reads = [(name, _codex, home, cuts['codex-cli'], now) for name, home in sessions.CODEX_HOMES.items()
             if os.path.exists(home + '/auth.json')]   # (else not used on this PC)
    # Claude Code is asked only about an account that an enabled agent uses
    live = any(a.get('connect') == 'claude-cli' and not a.get('claude_dir') for a in on)
    reads += [(name, _claude, home, cfg, {'connect': 'claude-cli'}, live, cuts['claude-cli'], now)
              for name, (home, cfg) in sessions.CLAUDE_HOMES.items()]
    reads += [('Claude (%s)' % alias, _claude, home, home + '/.claude.json',
               {'connect': 'claude-cli', 'claude_dir': home, 'claude_alias': alias}, True, cuts['claude-cli'], now)
              for home, alias in claude_accounts.named(s.get('agents', [])).items()]
    if 'agy-cli' in conns:
        model = next((a.get('api_model', '') for a in s.get('agents', []) if a.get('connect') == 'agy-cli'), '')
        reads.append(('Antigravity', _agy, model, cuts['agy-cli'], now))
    if 'opencode-cli' in conns:
        reads.append(('OpenCode', _opencode, cuts['opencode-cli'], now))
    with ThreadPoolExecutor(max(1, len(reads))) as pool:
        for (name, *_), got in zip(reads, list(pool.map(lambda r: r[1](r[0], *r[2:]), reads))):
            if got:
                u[name] = got[0]
                subs.append(got[1])
    tok = lambda ws, k: [sum(sessions.harness_view(sessions.EVENTS.get(w, []), now)[k]['tok'][i] for w in ws) for i in (0, 1)]
    ws, agents_ = config.workers(s), []
    for a in dict.fromkeys(i['agent'] for i in ws.values()):
        mine = [w for w, i in ws.items() if i['agent'] == a]
        i = ws[mine[0]]
        box = {'name': a, 'model': i['model'], 'connect': i['connect'], 'logo': i['logo'], 'keys': len(mine),
               'today': tok(mine, 'today'), 'week': tok(mine, 'week'),
               'rl': {w: sessions.harness_view(sessions.EVENTS.get(w, []), now)['rl'] for w in mine}}
        if 'api.meta.ai' in (i.get('url') or ''):   # Muse: free for a while, then priced
            paid = [sum(sessions.harness_view(sessions.EVENTS.get(w, []), now)['week']['tok_paid'][k] for w in mine) for k in (0, 1)]
            box.update(free_until=MUSE_FREE_UNTIL, billing='https://dev.meta.ai/billing',
                       cost_week=round((paid[0] * MUSE_PRICE[0] + paid[1] * MUSE_PRICE[1]) / 1e6, 4))
        if 'bedrock/' in json.dumps(i['litellm']):
            box['aws'] = aws_plan()
        agents_.append(box)
    u['agents'] = agents_
    u['subscriptions'] = subs
    u['cutoffs'] = cuts
    return u
