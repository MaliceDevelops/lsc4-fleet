"""Limits and spending, once a minute (the usage collector): Codex's and Claude's limits for each signed-in
account, the AWS plan, and Muse's tokens and what they cost after its free period."""
import json, os, subprocess, threading, time
from datetime import datetime, timezone
from lsc4fleet.core import config, pinning
from lsc4fleet.portal import page_state, sessions
from lsc4fleet.matching import claude_accounts, cli_agents, cli_limits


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


def usage():
    now, u, subs = time.time(), {}, []
    s = config.load()
    cuts = cli_limits.cutoffs(s)
    conns = {a.get('connect', '') for a in s.get('agents', []) if a.get('connect', '').endswith('-cli')}
    for name, home in sessions.CODEX_HOMES.items():
        if not os.path.exists(home + '/auth.json'):
            continue   # not used on this PC
        cut = cuts['codex-cli']
        try:
            hold = cli_limits.paused({'connect': 'codex-cli'})
            if hold:
                u[name] = {'err': hold}
                subs.append(_entry('codex-cli', 'Codex', None, 'Codex CLI', now, [], cut, hold, hold))
                continue
            c = codex_limits(home)
            u[name] = c
            subs.append(_entry('codex-cli', 'Codex', c.get('plan'), 'Codex CLI', now, _from_codex(c, cut, now), cut))
        except Exception as e:
            u[name] = {'err': str(e)}
            subs.append(_entry('codex-cli', 'Codex', None, 'Codex CLI', now, [], cut, error=str(e)))
    claudes = [(name, home, cfg, {}) for name, (home, cfg) in sessions.CLAUDE_HOMES.items()]
    claudes += [('Claude (%s)' % alias, home, home + '/.claude.json', {'claude_dir': home, 'claude_alias': alias})
                for home, alias in claude_accounts.named(s.get('agents', [])).items()]
    for name, home, cfg, extra in claudes:
        cut = cuts['claude-cli']
        try:
            cl = claude_limits(home, cfg)
        except FileNotFoundError:
            continue   # not used on this PC
        except Exception as e:
            u[name] = {'err': str(e)}
            subs.append(_entry('claude-cli', name, None, 'Claude Code', now, [], cut, error=str(e)))
            continue
        u[name] = cl
        hold = cli_limits.paused({'connect': 'claude-cli', **extra})
        at = cl.get('read') or now
        subs.append(_entry('claude-cli', name, cl.get('plan'), cl.get('src') or 'Claude Code', at,
                           _from_claude(cl, cut, now), cut, hold))
    if 'agy-cli' in conns:
        cut = cuts['agy-cli']
        hold = cli_limits.paused({'connect': 'agy-cli'})
        if hold:
            u['Antigravity'] = {'err': hold}
            subs.append(_entry('agy-cli', 'Antigravity', 'Google AI', 'agy usage', now, [], cut, hold, hold))
        else:
            model = next((a.get('api_model', '') for a in s.get('agents', []) if a.get('connect') == 'agy-cli'), '')
            try:
                q = cli_agents.quota({'connect': 'agy-cli', 'api_model': model})
                wins = _quota_windows(q or {}, cut, now)
                u['Antigravity'] = {'plan': 'Google AI', 'src': 'agy usage', 'windows':
                                    [{'pct': 100 - w['left'] if w['left'] is not None else None, 'resets': w['resets']}
                                     for w in wins], 'read': now}
                subs.append(_entry('agy-cli', 'Antigravity', 'Google AI', 'agy usage', now, wins, cut))
            except Exception as e:
                u['Antigravity'] = {'err': str(e)}
                subs.append(_entry('agy-cli', 'Antigravity', 'Google AI', 'agy usage', now, [], cut, error=str(e)))
    if 'opencode-cli' in conns:
        cut = cuts['opencode-cli']
        hold = cli_limits.paused({'connect': 'opencode-cli'})
        if hold:
            u['OpenCode'] = {'err': hold}
            subs.append(_entry('opencode-cli', 'OpenCode', 'OpenCode', 'OpenCode CLI', now, [], cut, hold, hold))
        else:
            try:
                q = cli_agents.quota({'connect': 'opencode-cli', 'api_model': ''})
                if q is None:
                    raise RuntimeError("OpenCode isn't signed in")
                wins = _quota_windows(q, cut, now, months=True)
                u['OpenCode'] = {'plan': q.get('plan') or 'OpenCode', 'src': q.get('src') or 'OpenCode CLI',
                                 'windows': [{'pct': 100 - w['left'] if w['left'] is not None else None,
                                              'resets': w['resets']} for w in wins], 'read': q.get('at') or now}
                subs.append(_entry('opencode-cli', 'OpenCode', q.get('plan') or 'OpenCode',
                                   q.get('src') or 'OpenCode CLI', q.get('at') or now, wins, cut))
            except Exception as e:
                u['OpenCode'] = {'err': str(e)}
                subs.append(_entry('opencode-cli', 'OpenCode', 'OpenCode', 'OpenCode CLI', now, [], cut, error=str(e)))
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
